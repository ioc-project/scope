#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Where the engine keeps what it knows between rows: small facts and the graph.

A fact is a small JSON value under a key (a span's parent, the spans that name a turn, the
nodes a session last emitted). Facts hold no raw row stream: only what a later row needs to
join to. ``MemoryFacts`` is for tests; ``Neo4jFacts`` keeps facts and graph in Neo4j.
"""

from __future__ import annotations

import json
import re
from typing import Any, Protocol
from urllib.parse import unquote

Row = dict[str, Any]
SAFE_TYPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class Facts(Protocol):
    def get(self, key: str, default: Any = None) -> Any: ...

    def put(self, key: str, value: Any, shared: str = "") -> None: ...

    def apply(
        self,
        upsert_nodes: list[Row],
        upsert_edges: list[Row],
        delete_nodes: list[str],
        delete_edges: list[tuple[str, str, str]],
    ) -> None: ...

    def delete(self, key: str) -> None: ...

    def scan(self, prefix: str) -> list[tuple[str, Any]]: ...

    def node_content(self, ids: list[str]) -> dict[str, str]: ...

    def has_node(self, node_id: str) -> bool: ...

    def sessions(self) -> set[str]: ...

    def set_status(self, node_ids: list[str], status: str) -> None: ...

    def drop(self, prefix: str = "") -> None: ...


class MemoryFacts:
    def __init__(self) -> None:
        self.facts: dict[str, Any] = {}
        self.graph_nodes: dict[str, Row] = {}
        self.graph_edges: dict[tuple[str, str, str], Row] = {}

    def get(self, key: str, default: Any = None) -> Any:
        value = self.facts.get(key)
        return default if value is None else json.loads(value)

    def put(self, key: str, value: Any, shared: str = "") -> None:
        self.facts[key] = json.dumps(value, sort_keys=True)

    def apply(self, upsert_nodes, upsert_edges, delete_nodes, delete_edges) -> None:
        for edge in delete_edges:
            self.graph_edges.pop(edge, None)
        for node_id in delete_nodes:
            self.graph_nodes.pop(node_id, None)
        for node in upsert_nodes:
            self.graph_nodes[node["id"]] = node
        for edge in upsert_edges:
            self.graph_edges[edge["edge_type"], edge["from_id"], edge["to_id"]] = edge

    def delete(self, key: str) -> None:
        self.facts.pop(key, None)

    def node_content(self, ids: list[str]) -> dict[str, str]:
        return {
            i: self.graph_nodes[i].get("content") for i in ids if i in self.graph_nodes
        }

    def scan(self, prefix: str) -> list[tuple[str, Any]]:
        return [
            (k, json.loads(v)) for k, v in self.facts.items() if k.startswith(prefix)
        ]

    def has_node(self, node_id: str) -> bool:
        return node_id in self.graph_nodes

    def sessions(self) -> set[str]:
        return {
            unquote(k[3:].split("/", 1)[0]) for k in self.facts if k.startswith("rn:")
        }

    def set_status(self, node_ids: list[str], status: str) -> None:
        for node_id in node_ids:
            if node_id in self.graph_nodes:
                self.graph_nodes[node_id]["status"] = status

    def drop(self, prefix: str = "") -> None:
        for key in [k for k in self.facts if k.startswith(prefix)]:
            del self.facts[key]


class Neo4jFacts:
    """Facts are RnFact nodes, separate from the graph nodes; graph writes go through the
    conservative upsert and delete: only edges this engine wrote are removed, and a node only
    when nothing else points at it (a Processing node, for one, is shared between captures)."""

    LABEL = "RnFact"

    def __init__(self, connector: Any) -> None:
        self.db = connector
        self.db.execute_command(
            f"CREATE INDEX rn_fact_key IF NOT EXISTS FOR (f:{self.LABEL}) ON (f.key)"
        )

    def get(self, key: str, default: Any = None) -> Any:
        rows = self.db.execute(
            f"MATCH (f:{self.LABEL} {{key: $key}}) RETURN f.json AS json", {"key": key}
        )
        return json.loads(rows[0]["json"]) if rows else default

    def put(self, key: str, value: Any, shared: str = "") -> None:
        self.db.execute_command(
            f"MERGE (f:{self.LABEL} {{key: $key}}) SET f.json = $json"
            + (", f.shared = $shared" if shared else ""),
            {"key": key, "json": json.dumps(value, sort_keys=True), "shared": shared},
        )

    def delete(self, key: str) -> None:
        self.db.execute_command(
            f"MATCH (f:{self.LABEL} {{key: $key}}) DELETE f", {"key": key}
        )

    def node_content(self, ids: list[str]) -> dict[str, str]:
        rows = self.db.execute(
            "MATCH (n) WHERE n.id IN $ids RETURN n.id AS id, n.content AS content",
            {"ids": ids},
        )
        return {r["id"]: r["content"] for r in rows if r["content"] is not None}

    def link_rows(self, session_id) -> int:
        """(Session)-[:HAS_RAW_ROW]->(RnFact) for every fact that names a session whose Session
        node exists."""
        sessions = self.db.execute(
            f"MATCH (f:{self.LABEL}) WHERE f.shared IS NOT NULL RETURN DISTINCT f.shared AS shared"
        )
        linked = 0
        for record in sessions:
            result = self.db.execute(
                f"MATCH (s:Session {{id: $sid}}) MATCH (f:{self.LABEL} {{shared: $shared}}) "
                "MERGE (s)-[:HAS_RAW_ROW]->(f) RETURN count(f) AS n",
                {"sid": session_id(record["shared"]), "shared": record["shared"]},
            )
            linked += result[0]["n"] if result else 0
        return linked

    def apply(self, upsert_nodes, upsert_edges, delete_nodes, delete_edges) -> None:
        from scope.client.dal import ingest_normalized_kg

        for edge_type, source, target in delete_edges:
            if SAFE_TYPE.match(edge_type):
                self.db.execute_command(
                    f"MATCH (a {{id: $a}})-[r:{edge_type}]->(b {{id: $b}}) DELETE r",
                    {"a": source, "b": target},
                )
        if delete_nodes:
            self.db.execute_command(
                "MATCH (n) WHERE n.id IN $ids AND NOT (n)--() DELETE n",
                {"ids": delete_nodes},
            )
        if (upsert_nodes or upsert_edges) and not ingest_normalized_kg(
            self.db, upsert_nodes, upsert_edges, override=False
        ):
            raise RuntimeError("Neo4j write did not succeed.")

    def scan(self, prefix: str) -> list[tuple[str, Any]]:
        rows = self.db.execute(
            f"MATCH (f:{self.LABEL}) WHERE f.key STARTS WITH $prefix "
            "RETURN f.key AS key, f.json AS json",
            {"prefix": prefix},
        )
        return [(r["key"], json.loads(r["json"])) for r in rows]

    def has_node(self, node_id: str) -> bool:
        rows = self.db.execute(
            "MATCH (n {id: $id}) RETURN count(n) AS n", {"id": node_id}
        )
        return bool(rows and rows[0]["n"])

    def sessions(self) -> set[str]:
        rows = self.db.execute(
            f"MATCH (f:{self.LABEL}) WHERE f.key STARTS WITH 'rn:' "
            "RETURN DISTINCT split(substring(f.key, 3), '/')[0] AS session"
        )
        return {unquote(r["session"]) for r in rows}

    def set_status(self, node_ids: list[str], status: str) -> None:
        if node_ids:
            self.db.execute_command(
                "MATCH (n:Session) WHERE n.id IN $ids SET n.status = $status",
                {"ids": node_ids, "status": status},
            )

    def drop(self, prefix: str = "") -> None:
        self.db.execute_command(
            f"MATCH (f:{self.LABEL}) WHERE f.key STARTS WITH $prefix DETACH DELETE f",
            {"prefix": prefix},
        )
