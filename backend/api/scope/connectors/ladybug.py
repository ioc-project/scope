#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""LadybugDB connector: an embedded, Cypher-speaking graph database stored in one file.

LadybugDB (https://ladybugdb.com, the KùzuDB lineage) has a typed schema, so a copy of the Neo4j graph
is laid out as:

- one node table per combination of labels (``Session``; ``A__B`` for a node labelled ``A`` and ``B``),
  keyed by ``_eid`` (the Neo4j element id). Every node table has a column for every node property of
  the graph (``NULL`` where a node does not have it), so a property reads the same on any variable,
  and ``_props``: the node's own properties as JSON, for ``properties(n)``;
- one relationship table per relationship type, with the (from, to) table pairs it connects and a
  column for every relationship property.

A column's type is inferred from the values: ``INT64``, ``DOUBLE``, ``BOOLEAN``, ``STRING`` or a list
of one of them; a property with values of incompatible types is stored as ``STRING``. Temporal values
are stored as ISO strings, as in the GraphQLite copy. Queries written for Neo4j are rewritten by
:mod:`scope.connectors.ladybug_cypher`.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, Optional

from scope.connectors.base import Connector
from scope.connectors.graphqlite import NEO4J_EDGES_QUERY, NEO4J_NODES_QUERY
from scope.connectors.ladybug_cypher import (
    EID_COLUMN,
    INTERNAL_COLUMNS,
    LABEL_SEPARATOR,
    PROPS_COLUMN,
    LadybugSchema,
    quote,
    table_name_for,
    translate,
)

if TYPE_CHECKING:
    import ladybug

    from scope.connectors.neo4j import Neo4JConnector

logger = logging.getLogger(__name__)

BATCH_SIZE = 2000

# Prefix of a ``_props`` value, so that :meth:`LadybugConnector.execute` can turn it back into a map.
PROPS_MARKER = "\u241eladybug-props:"

_SCALAR_TYPES = ("BOOLEAN", "INT64", "DOUBLE", "STRING")


@dataclass
class CloneResult:
    nodes: int
    edges: int
    duration_seconds: float


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date, dt_time)):
        return value.isoformat()
    return str(value)


def _scalar_type(value: Any) -> str:
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, int):
        return "INT64"
    if isinstance(value, float):
        return "DOUBLE"
    return "STRING"


def _merge_scalar_types(types: set[str]) -> str | None:
    """The column type for values of *types*, or None when there were no values."""
    if not types:
        return None
    if len(types) == 1:
        return next(iter(types))
    if types == {"INT64", "DOUBLE"}:
        return "DOUBLE"
    return "STRING"


class _ColumnTypes:
    """Collects the type of every value of each property, then picks one column type per property."""

    def __init__(self) -> None:
        self._scalars: dict[str, set[str]] = defaultdict(set)
        self._elements: dict[str, set[str]] = defaultdict(set)
        self._lists: set[str] = set()
        self._order: dict[str, None] = {}

    def add(self, props: Dict[str, Any] | None) -> None:
        for key, value in (props or {}).items():
            if value is None or key in INTERNAL_COLUMNS:
                continue
            self._order.setdefault(key, None)
            if isinstance(value, (list, tuple)):
                self._lists.add(key)
                self._elements[key].update(
                    _scalar_type(v) for v in value if v is not None
                )
            else:
                self._scalars[key].add(_scalar_type(value))

    def columns(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for key in self._order:
            if key in self._lists and not self._scalars[key]:
                out[key] = f"{_merge_scalar_types(self._elements[key]) or 'STRING'}[]"
            elif key in self._lists:
                out[key] = "STRING"  # lists and scalars: stored as text
            else:
                out[key] = _merge_scalar_types(self._scalars[key]) or "STRING"
        return out


def _to_scalar(value: Any, column_type: str) -> Any:
    if value is None:
        return None
    if column_type == "DOUBLE":
        return float(value)
    if column_type == "INT64":
        return int(value)
    if column_type == "BOOLEAN":
        return bool(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, default=_json_default)
    if isinstance(value, (datetime, date, dt_time)):
        return value.isoformat()
    return str(value)


def _to_column(value: Any, column_type: str) -> Any:
    if value is None:
        return None
    if column_type.endswith("[]"):
        element = column_type[:-2]
        return [_to_scalar(v, element) for v in value]
    return _to_scalar(value, column_type)


def _props_json(props: Dict[str, Any] | None) -> str:
    return PROPS_MARKER + json.dumps(props or {}, default=_json_default, sort_keys=True)


def _decode(value: Any) -> Any:
    if isinstance(value, str):
        if value.startswith(PROPS_MARKER):
            return json.loads(value[len(PROPS_MARKER) :])
        return value
    if isinstance(value, Decimal):
        # sum() of INT64 values is an INT128, returned as a Decimal; Neo4j returns an integer.
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [_decode(v) for v in value]
    if isinstance(value, dict):
        return {k: _decode(v) for k, v in value.items()}
    return value


def _column_defs(columns: dict[str, str]) -> str:
    return "".join(
        f", {quote(name)} {column_type}" for name, column_type in columns.items()
    )


def _remove_database_files(path: str) -> None:
    for suffix in ("", ".wal", ".lock", ".shadow", ".tmp"):
        candidate = Path(path + suffix)
        if candidate.is_dir():
            import shutil

            shutil.rmtree(candidate)
        elif candidate.exists():
            candidate.unlink()


def _run(
    conn: "ladybug.Connection", query: str, params: Optional[Dict[str, Any]] = None
) -> list[dict]:
    result = conn.execute(query, params or {})
    if isinstance(result, list):  # several statements
        result = result[-1]
    columns = result.get_column_names()
    rows = []
    while result.has_next():
        rows.append(dict(zip(columns, result.get_next())))
    result.close()
    return rows


def _read_schema(
    conn: "ladybug.Connection",
) -> tuple[LadybugSchema, dict[str, str], dict[str, str]]:
    """The schema of the database, and the node and relationship column types."""
    node_tables: list[tuple[str, frozenset[str]]] = []
    rel_tables: set[str] = set()
    node_columns: dict[str, str] = {}
    rel_columns: dict[str, str] = {}
    for row in _run(conn, "CALL show_tables() RETURN name, type"):
        name, kind = row["name"], row["type"]
        info = _run(conn, f"CALL table_info('{name}') RETURN name, type")
        columns = {
            r["name"]: r["type"] for r in info if r["name"] not in INTERNAL_COLUMNS
        }
        if kind == "NODE":
            node_tables.append((name, frozenset(name.split(LABEL_SEPARATOR))))
            node_columns.update(columns)
        elif kind == "REL":
            rel_tables.add(name)
            rel_columns.update(columns)
    schema = LadybugSchema(
        node_tables=tuple(sorted(node_tables)),
        rel_tables=frozenset(rel_tables),
        node_columns=frozenset(node_columns),
        rel_columns=frozenset(rel_columns),
    )
    return schema, node_columns, rel_columns


class LadybugConnector(Connector):
    """Manages one LadybugDB database file.

    The connection is shared by the request threads, so every call holds a lock.
    """

    def __init__(self, path: str | Path):
        self._path = (
            str(Path(path).expanduser()) if str(path) != ":memory:" else ":memory:"
        )
        self._db: "ladybug.Database | None" = None
        self._conn: "ladybug.Connection | None" = None
        self._lock = threading.RLock()
        # Serializes clones, which build into the same ``.building`` file without holding ``_lock``.
        self._replace_lock = threading.Lock()
        self._schema: LadybugSchema | None = None
        self._node_column_types: dict[str, str] = {}
        self._rel_column_types: dict[str, str] = {}

    @property
    def path(self) -> str:
        return self._path

    # ── lifecycle ─────────────────────────────────────────────────────────

    def connect(self) -> None:
        with self._lock:
            import ladybug

            if self._path != ":memory:":
                Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            self._db = ladybug.Database(self._path)
            self._conn = ladybug.Connection(self._db)
            self._schema = None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            if self._db is not None:
                self._db.close()
                self._db = None
            self._schema = None

    def is_connected(self) -> bool:
        return self._conn is not None

    def _load_schema(self) -> LadybugSchema:
        if self._schema is None:
            self._schema, self._node_column_types, self._rel_column_types = (
                _read_schema(self._conn)
            )
        return self._schema

    # ── query execution ───────────────────────────────────────────────────

    def _prepare(
        self, query: str, params: Optional[Dict[str, Any]]
    ) -> tuple[str, dict]:
        params = dict(params or {})
        null_params = frozenset(k for k, v in params.items() if v is None)
        translation = translate(query, self._load_schema(), null_params)
        if translation.missing_labels or translation.missing_rel_types:
            self._create_empty_tables(
                translation.missing_labels, translation.missing_rel_types
            )
            translation = translate(query, self._load_schema(), null_params)
        return translation.query, {k: v for k, v in params.items() if v is not None}

    def execute(self, query: str, params: Optional[Dict[str, Any]] = None) -> Any:
        """Run a Cypher query (written for Neo4j, see :func:`translate`) and return its rows as dicts."""
        with self._lock:
            self.ensure_connected()
            text, values = self._prepare(query, params)
            return [_decode(row) for row in _run(self._conn, text, values)]

    def execute_command(
        self, command: str, params: Optional[Dict[str, Any]] = None
    ) -> None:
        """Run a Cypher write (CREATE, MERGE, SET, DELETE, …)."""
        with self._lock:
            self.ensure_connected()
            text, values = self._prepare(command, params)
            _run(self._conn, text, values)

    def _create_empty_tables(
        self, labels: Iterable[tuple[str, ...]], rel_types: Iterable[str]
    ) -> None:
        """Create the tables a query names but the graph does not have (in Neo4j they match nothing)."""
        columns = _column_defs(self._node_column_types)
        for label_set in labels:
            _run(
                self._conn,
                f"CREATE NODE TABLE IF NOT EXISTS {quote(table_name_for(label_set))}"
                f"({EID_COLUMN} STRING PRIMARY KEY, {PROPS_COLUMN} STRING{columns})",
            )
        self._schema = None
        rel_types = list(rel_types)
        if rel_types:
            tables = [name for name, _ in self._load_schema().node_tables]
            if not tables:
                tables = [table_name_for(("_Empty",))]
                _run(
                    self._conn,
                    f"CREATE NODE TABLE IF NOT EXISTS {quote(tables[0])}"
                    f"({EID_COLUMN} STRING PRIMARY KEY, {PROPS_COLUMN} STRING)",
                )
            anchor = quote(tables[0])
            rel_columns = _column_defs(self._rel_column_types)
            for rel_type in rel_types:
                _run(
                    self._conn,
                    f"CREATE REL TABLE IF NOT EXISTS {quote(rel_type)}"
                    f"(FROM {anchor} TO {anchor}{rel_columns})",
                )
        self._schema = None

    # ── bulk operations ───────────────────────────────────────────────────

    def list_session_ids(self) -> list[str]:
        """Return the distinct ``sessionId`` of every ``:Session`` node, sorted."""
        with self._lock:
            self.ensure_connected()
            if not self._load_schema().tables_for(("Session",)):
                return []
            rows = self.execute(
                "MATCH (s:Session) WHERE s.sessionId IS NOT NULL "
                "RETURN DISTINCT s.sessionId AS session_id ORDER BY session_id"
            )
        return [str(row["session_id"]) for row in rows]

    def erase(self) -> dict[str, int]:
        """Drop every table (the schema is derived from the data); return the rows each one held."""
        with self._lock:
            self.ensure_connected()
            schema = self._load_schema()
            deleted: dict[str, int] = {}
            for rel_type in sorted(schema.rel_tables):
                deleted[rel_type] = _run(
                    self._conn,
                    f"MATCH ()-[r:{quote(rel_type)}]->() RETURN count(r) AS c",
                )[0]["c"]
            for name, _ in schema.node_tables:
                deleted[name] = _run(
                    self._conn, f"MATCH (n:{quote(name)}) RETURN count(n) AS c"
                )[0]["c"]
            for rel_type in sorted(schema.rel_tables):
                _run(self._conn, f"DROP TABLE {quote(rel_type)}")
            for name, _ in schema.node_tables:
                _run(self._conn, f"DROP TABLE {quote(name)}")
            self._schema = None
            return deleted

    def replace_graph(
        self,
        nodes: Iterable[Dict[str, Any]],
        edges: Iterable[Dict[str, Any]],
    ) -> tuple[int, int]:
        """Replace the whole graph with *nodes* then *edges*.

        A node is ``{"eid", "labels", "props"}``; an edge is ``{"src", "dst", "type", "props"}``, where
        ``src`` and ``dst`` are node ``eid`` values. The new graph is built in a separate file that
        replaces the current one only when complete: on any error nothing changes, and reads go on
        while it is built. Returns ``(nodes, edges)`` written.
        """
        if self._path == ":memory:":
            with self._lock:
                self.ensure_connected()
                self.erase()
                counts = _build_graph(self._conn, nodes, edges)
                self._schema = None
                return counts

        with self._replace_lock:
            return self._replace_file(nodes, edges)

    def _replace_file(
        self,
        nodes: Iterable[Dict[str, Any]],
        edges: Iterable[Dict[str, Any]],
    ) -> tuple[int, int]:
        import ladybug

        building = f"{self._path}.building"
        _remove_database_files(building)
        db = ladybug.Database(building)
        try:
            conn = ladybug.Connection(db)
            try:
                counts = _build_graph(conn, nodes, edges)
            finally:
                conn.close()
        except Exception:
            db.close()
            _remove_database_files(building)
            raise
        db.close()
        with self._lock:
            was_connected = self.is_connected()
            self.close()
            _remove_database_files(self._path)
            os.replace(building, self._path)
            for suffix in (".wal", ".shadow"):
                if Path(building + suffix).exists():
                    os.replace(building + suffix, self._path + suffix)
            _remove_database_files(building)
            if was_connected:
                self.connect()
        return counts

    def clone_from_neo4j(self, neo4j: "Neo4JConnector") -> CloneResult:
        """Replace the content of this database with a copy of every node and relationship in *neo4j*."""
        started = time.monotonic()
        node_count, edge_count = self.replace_graph(
            neo4j.iter_rows(NEO4J_NODES_QUERY),
            neo4j.iter_rows(NEO4J_EDGES_QUERY),
        )
        result = CloneResult(
            nodes=node_count,
            edges=edge_count,
            duration_seconds=round(time.monotonic() - started, 3),
        )
        logger.info(
            "Cloned Neo4j into LadybugDB %s: %d nodes, %d edges in %.2fs",
            self._path,
            result.nodes,
            result.edges,
            result.duration_seconds,
        )
        return result


def _build_graph(
    conn: "ladybug.Connection",
    nodes: Iterable[Dict[str, Any]],
    edges: Iterable[Dict[str, Any]],
) -> tuple[int, int]:
    """Create the tables for *nodes* and *edges* in an empty database and load them."""
    # The column types depend on every value, so the graph is read once before any table is made.
    node_types, rel_types = _ColumnTypes(), _ColumnTypes()
    by_table: dict[str, list[Dict[str, Any]]] = defaultdict(list)
    table_of: dict[str, str] = {}
    for node in nodes:
        labels = [str(label) for label in node.get("labels") or []] or ["_Unlabelled"]
        table = table_name_for(labels)
        eid = str(node["eid"])
        table_of[eid] = table
        by_table[table].append(node)
        node_types.add(node.get("props"))

    edges_by_key: dict[tuple[str, str, str], list[Dict[str, Any]]] = defaultdict(list)
    for edge in edges:
        source = table_of.get(str(edge["src"]))
        target = table_of.get(str(edge["dst"]))
        if source is None or target is None:
            # Written to Neo4j between the node read and the edge read.
            logger.warning(
                "Skipping %s edge: endpoint %s or %s was not copied",
                edge.get("type"),
                edge["src"],
                edge["dst"],
            )
            continue
        edges_by_key[(str(edge["type"]), source, target)].append(edge)
        rel_types.add(edge.get("props"))

    node_columns = node_types.columns()
    rel_columns = rel_types.columns()
    node_defs = _column_defs(node_columns)
    for table in sorted(by_table):
        _run(
            conn,
            f"CREATE NODE TABLE {quote(table)}"
            f"({EID_COLUMN} STRING PRIMARY KEY, {PROPS_COLUMN} STRING{node_defs})",
        )
    pairs: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for rel_type, source, target in edges_by_key:
        pairs[rel_type].append((source, target))
    rel_defs = _column_defs(rel_columns)
    for rel_type in sorted(pairs):
        ends = ", ".join(
            f"FROM {quote(s)} TO {quote(t)}" for s, t in sorted(pairs[rel_type])
        )
        _run(conn, f"CREATE REL TABLE {quote(rel_type)}({ends}{rel_defs})")

    node_count = 0
    for table, table_nodes in by_table.items():
        present = [
            c
            for c in node_columns
            if any(c in (n.get("props") or {}) for n in table_nodes)
        ]
        assignments = ", ".join(
            [f"{EID_COLUMN}: row.{EID_COLUMN}", f"{PROPS_COLUMN}: row.{PROPS_COLUMN}"]
            + [
                f"{quote(c)}: {_cast(f'row.{quote(c)}', node_columns[c])}"
                for c in present
            ]
        )
        statement = f"UNWIND $rows AS row CREATE (:{quote(table)} {{{assignments}}})"
        for start in range(0, len(table_nodes), BATCH_SIZE):
            rows = []
            for node in table_nodes[start : start + BATCH_SIZE]:
                props = node.get("props") or {}
                row = {EID_COLUMN: str(node["eid"]), PROPS_COLUMN: _props_json(props)}
                for c in present:
                    row[c] = _to_column(props.get(c), node_columns[c])
                rows.append(row)
            _run(conn, statement, {"rows": rows})
        node_count += len(table_nodes)

    edge_count = 0
    for (rel_type, source, target), rel_edges in edges_by_key.items():
        present = [
            c
            for c in rel_columns
            if any(c in (e.get("props") or {}) for e in rel_edges)
        ]
        assignments = ", ".join(
            f"{quote(c)}: {_cast(f'row.{quote(c)}', rel_columns[c])}" for c in present
        )
        props_map = f" {{{assignments}}}" if assignments else ""
        statement = (
            f"UNWIND $rows AS row "
            f"MATCH (a:{quote(source)} {{{EID_COLUMN}: row.src}}), (b:{quote(target)} {{{EID_COLUMN}: row.dst}}) "
            f"CREATE (a)-[:{quote(rel_type)}{props_map}]->(b)"
        )
        for start in range(0, len(rel_edges), BATCH_SIZE):
            rows = []
            for edge in rel_edges[start : start + BATCH_SIZE]:
                props = edge.get("props") or {}
                row = {"src": str(edge["src"]), "dst": str(edge["dst"])}
                for c in present:
                    row[c] = _to_column(props.get(c), rel_columns[c])
                rows.append(row)
            _run(conn, statement, {"rows": rows})
        edge_count += len(rel_edges)
    return node_count, edge_count


def _cast(expression: str, column_type: str) -> str:
    # A batch whose values are all null (or empty lists) has no type of its own.
    return f"CAST({expression} AS {column_type})"
