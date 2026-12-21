#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""GraphQLite connector: a property graph stored in one SQLite file and queried with Cypher.

GraphQLite (https://github.com/colliery-io/graphqlite) is a SQLite extension. It keeps the graph in
plain tables (``nodes``, ``node_labels``, ``edges``, ``property_keys`` and one ``*_props_<type>`` table
per value type), which this connector writes directly for bulk copies.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, Optional

from scope.connectors.base import Connector
from scope.connectors.graphqlite_cypher import translate

if TYPE_CHECKING:
    import graphqlite

    from scope.connectors.neo4j import Neo4JConnector

logger = logging.getLogger(__name__)

BATCH_SIZE = 5000

# Children first, so that a delete never leaves a row pointing at a deleted parent.
_GRAPH_TABLES_IN_DELETE_ORDER = (
    "node_props_text",
    "node_props_int",
    "node_props_real",
    "node_props_bool",
    "node_props_json",
    "edge_props_text",
    "edge_props_int",
    "edge_props_real",
    "edge_props_bool",
    "edge_props_json",
    "node_labels",
    "edges",
    "nodes",
    "property_keys",
)

NEO4J_NODES_QUERY = (
    "MATCH (n) RETURN elementId(n) AS eid, labels(n) AS labels, properties(n) AS props"
)
NEO4J_EDGES_QUERY = (
    "MATCH (a)-[r]->(b) "
    "RETURN elementId(a) AS src, elementId(b) AS dst, type(r) AS type, properties(r) AS props"
)


@dataclass
class CloneResult:
    nodes: int
    edges: int
    duration_seconds: float


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date, dt_time)):
        return value.isoformat()
    return str(value)


def _typed_value(value: Any) -> tuple[str, Any] | None:
    """Return ``(table suffix, stored value)`` for a property value, or *None* to skip it (Cypher null)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "bool", 1 if value else 0
    if isinstance(value, int):
        return "int", value
    if isinstance(value, float):
        # SQLite stores NaN as NULL, which the NOT NULL value columns reject.
        return ("real", value) if math.isfinite(value) else ("text", str(value))
    if isinstance(value, (list, tuple, dict)):
        return "json", json.dumps(value, default=_json_default)
    if isinstance(value, (datetime, date, dt_time)):
        return "text", value.isoformat()
    if isinstance(value, timedelta):
        return "text", str(value)
    return "text", str(value)


class GraphQLiteConnector(Connector):
    """Manages one GraphQLite (SQLite + Cypher) database file.

    The connection is shared by the request threads, so every call holds a lock.
    """

    def __init__(self, path: str | Path, extension_path: Optional[str] = None):
        self._path = str(path)
        self._extension_path = extension_path
        self._db: "graphqlite.Connection | None" = None
        self._lock = threading.RLock()

    @property
    def path(self) -> str:
        return self._path

    # ── lifecycle ─────────────────────────────────────────────────────────

    def connect(self) -> None:
        with self._lock:
            if self._path != ":memory:":
                Path(self._path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            import graphqlite

            # isolation_level=None: transactions are opened explicitly (BEGIN IMMEDIATE) where needed.
            conn = sqlite3.connect(
                str(Path(self._path).expanduser())
                if self._path != ":memory:"
                else self._path,
                check_same_thread=False,
                isolation_level=None,
            )
            self._db = graphqlite.wrap(conn, self._extension_path)

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def is_connected(self) -> bool:
        return self._db is not None

    def _reconnect(self) -> None:
        # The extension caches property-key ids per connection, so after the tables were written with
        # plain SQL a fresh connection is needed before the next Cypher write.
        if self._path == ":memory:":
            raise RuntimeError("an in-memory GraphQLite database cannot be reopened")
        self.close()
        self.connect()

    # ── query execution ───────────────────────────────────────────────────

    def execute(self, query: str, params: Optional[Dict[str, Any]] = None) -> Any:
        """Run a Cypher query (written for Neo4j, see :func:`translate`) and return its rows as dicts."""
        with self._lock:
            self.ensure_connected()
            return self._db.cypher(translate(query), params or None).to_list()

    def execute_command(
        self, command: str, params: Optional[Dict[str, Any]] = None
    ) -> None:
        """Run a Cypher write (CREATE, MERGE, SET, DELETE, …)."""
        with self._lock:
            self.ensure_connected()
            self._db.cypher(translate(command), params or None)

    # ── bulk operations ───────────────────────────────────────────────────

    def list_session_ids(self) -> list[str]:
        """Return the distinct ``sessionId`` of every ``:Session`` node, sorted."""
        rows = self.execute(
            "MATCH (s:Session) WHERE s.sessionId IS NOT NULL "
            "RETURN DISTINCT s.sessionId AS session_id ORDER BY session_id"
        )
        return [str(row["session_id"]) for row in rows]

    def _user_tables(self, conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        names = {row[0] for row in rows}
        ordered = [t for t in _GRAPH_TABLES_IN_DELETE_ORDER if t in names]
        # Tables this connector does not know (added by a later GraphQLite) are emptied first.
        return sorted(names - set(ordered)) + ordered

    def _delete_all(self, conn: sqlite3.Connection) -> dict[str, int]:
        deleted: dict[str, int] = {}
        for table in self._user_tables(conn):
            deleted[table] = conn.execute(f'DELETE FROM "{table}"').rowcount
        has_sequence = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
        ).fetchone()
        if has_sequence:
            conn.execute("DELETE FROM sqlite_sequence")
        return deleted

    def erase(self) -> dict[str, int]:
        """Delete every row of every table; return the number of rows deleted per table."""
        with self._lock:
            self.ensure_connected()
            conn = self._db.sqlite_connection
            conn.execute("BEGIN IMMEDIATE")
            try:
                deleted = self._delete_all(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            self._reconnect()
            return deleted

    def replace_graph(
        self,
        nodes: Iterable[Dict[str, Any]],
        edges: Iterable[Dict[str, Any]],
    ) -> tuple[int, int]:
        """Replace the whole graph, in one transaction, with *nodes* then *edges*.

        A node is ``{"eid", "labels", "props"}``; an edge is ``{"src", "dst", "type", "props"}``, where
        ``src`` and ``dst`` are node ``eid`` values. The ``eid`` is only used to wire the edges and is
        not stored. On any error nothing changes. Returns ``(nodes, edges)`` written.
        """
        with self._lock:
            self.ensure_connected()
            conn = self._db.sqlite_connection
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._delete_all(conn)
                key_ids: dict[str, int] = {}
                node_ids = self._insert_nodes(conn, nodes, key_ids)
                edge_count = self._insert_edges(conn, edges, node_ids, key_ids)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            self._reconnect()
            self._db.sqlite_connection.execute("ANALYZE")
            return len(node_ids), edge_count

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
            "Cloned Neo4j into GraphQLite %s: %d nodes, %d edges in %.2fs",
            self._path,
            result.nodes,
            result.edges,
            result.duration_seconds,
        )
        return result

    @staticmethod
    def _key_id(conn: sqlite3.Connection, key_ids: dict[str, int], key: str) -> int:
        if key not in key_ids:
            key_ids[key] = conn.execute(
                "INSERT INTO property_keys (key) VALUES (?)", (key,)
            ).lastrowid
        return key_ids[key]

    def _flush(
        self,
        conn: sqlite3.Connection,
        entity: str,
        rows: list[tuple],
        props: dict[str, list[tuple]],
        labels: list[tuple] | None = None,
    ) -> None:
        if entity == "node":
            conn.executemany("INSERT INTO nodes (id) VALUES (?)", rows)
            conn.executemany(
                "INSERT OR IGNORE INTO node_labels (node_id, label) VALUES (?, ?)",
                labels or [],
            )
        else:
            conn.executemany(
                "INSERT INTO edges (id, source_id, target_id, type) VALUES (?, ?, ?, ?)",
                rows,
            )
        for suffix, values in props.items():
            if values:
                conn.executemany(
                    f"INSERT OR REPLACE INTO {entity}_props_{suffix} "
                    f"({entity}_id, key_id, value) VALUES (?, ?, ?)",
                    values,
                )
        rows.clear()
        props.clear()
        if labels is not None:
            labels.clear()

    def _collect_props(
        self,
        conn: sqlite3.Connection,
        key_ids: dict[str, int],
        entity_id: int,
        properties: Dict[str, Any] | None,
        props: dict[str, list[tuple]],
    ) -> None:
        for key, value in (properties or {}).items():
            typed = _typed_value(value)
            if typed is not None:
                suffix, stored = typed
                props.setdefault(suffix, []).append(
                    (entity_id, self._key_id(conn, key_ids, key), stored)
                )

    def _insert_nodes(
        self,
        conn: sqlite3.Connection,
        nodes: Iterable[Dict[str, Any]],
        key_ids: dict[str, int],
    ) -> dict[str, int]:
        node_ids: dict[str, int] = {}
        rows: list[tuple] = []
        labels: list[tuple] = []
        props: dict[str, list[tuple]] = {}
        for node in nodes:
            node_id = len(node_ids) + 1
            node_ids[str(node["eid"])] = node_id
            rows.append((node_id,))
            labels.extend((node_id, label) for label in node.get("labels") or [])
            self._collect_props(conn, key_ids, node_id, node.get("props"), props)
            if len(rows) >= BATCH_SIZE:
                self._flush(conn, "node", rows, props, labels)
        self._flush(conn, "node", rows, props, labels)
        return node_ids

    def _insert_edges(
        self,
        conn: sqlite3.Connection,
        edges: Iterable[Dict[str, Any]],
        node_ids: dict[str, int],
        key_ids: dict[str, int],
    ) -> int:
        count = 0
        rows: list[tuple] = []
        props: dict[str, list[tuple]] = {}
        for edge in edges:
            source = node_ids.get(str(edge["src"]))
            target = node_ids.get(str(edge["dst"]))
            if source is None or target is None:
                # Written to Neo4j between the node read and the edge read.
                logger.warning(
                    "Skipping %s edge: endpoint %s or %s was not copied",
                    edge.get("type"),
                    edge["src"],
                    edge["dst"],
                )
                continue
            count += 1
            rows.append((count, source, target, edge["type"]))
            self._collect_props(conn, key_ids, count, edge.get("props"), props)
            if len(rows) >= BATCH_SIZE:
                self._flush(conn, "edge", rows, props)
        self._flush(conn, "edge", rows, props)
        return count
