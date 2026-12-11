#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Where the engine keeps what it knows between rows: small facts and the graph.

A fact is a small JSON value under a key (a span's parent, the spans that name a turn, the
nodes a session last emitted). Facts hold no raw row stream: only what a later row needs to
join to. ``MemoryFacts`` is for tests; ``Neo4jFacts`` keeps facts and graph in Neo4j.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

Row = dict[str, Any]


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
        return {i: self.graph_nodes[i].get("content") for i in ids if i in self.graph_nodes}

    def scan(self, prefix: str) -> list[tuple[str, Any]]:
        return [(k, json.loads(v)) for k, v in self.facts.items() if k.startswith(prefix)]

    def drop(self, prefix: str = "") -> None:
        for key in [k for k in self.facts if k.startswith(prefix)]:
            del self.facts[key]


class Neo4jFacts:
    """Facts are RnFact nodes, separate from the graph nodes; graph writes go through the
    same conservative upsert and delete as norm_worker's Neo4jRowStore."""

    LABEL = "RnFact"

    def __init__(self, connector: Any) -> None:
        from norm_worker.row_store import Neo4jRowStore

        self.db = connector
        self.graph = Neo4jRowStore(connector)
        self.db.execute_command(
            f"CREATE INDEX rn_fact_key IF NOT EXISTS FOR (f:{self.LABEL}) ON (f.key)"
        )

    def get(self, key: str, default: Any = None) -> Any:
        rows = self.db.execute(
            f"MATCH (f:{self.LABEL} {{key: $key}}) RETURN f.json AS json", {"key": key}
        )
        return json.loads(rows[0]["json"]) if rows else default

    def put(self, key: str, value: Any, shared: str = "") -> None:
        if not shared and key.startswith("rn:row:"):  # the session the row names
            shared = str(value[0][1].get("ResourceAttributes", {}).get("ioc.session.id") or "")
        self.db.execute_command(
            f"MERGE (f:{self.LABEL} {{key: $key}}) SET f.json = $json"
            + (", f.shared = $shared" if shared else ""),
            {"key": key, "json": json.dumps(value, sort_keys=True), "shared": shared},
        )

    def delete(self, key: str) -> None:
        self.db.execute_command(f"MATCH (f:{self.LABEL} {{key: $key}}) DELETE f", {"key": key})

    def node_content(self, ids: list[str]) -> dict[str, str]:
        rows = self.db.execute(
            "MATCH (n) WHERE n.id IN $ids RETURN n.id AS id, n.content AS content", {"ids": ids}
        )
        return {r["id"]: r["content"] for r in rows if r["content"] is not None}

    def link_rows(self, session_id) -> int:
        """(Session)-[:HAS_RAW_ROW]->(RnFact) for every fact that names a session whose Session
        node exists. A fact that belongs to no one session (the manifest) is linked to all."""
        self.db.execute_command(
            f"MATCH (f:{self.LABEL}) WHERE f.key = 'rn:manifest' SET f.shared = '*'"
        )
        sessions = self.db.execute(
            f"MATCH (f:{self.LABEL}) WHERE f.shared IS NOT NULL RETURN DISTINCT f.shared AS shared"
        )
        linked = 0
        for record in sessions:
            if record["shared"] == "*":
                result = self.db.execute(
                    f"MATCH (s:Session) WHERE s.id STARTS WITH 'harness:session:' "
                    f"MATCH (f:{self.LABEL} {{shared: '*'}}) "
                    "MERGE (s)-[:HAS_RAW_ROW]->(f) RETURN count(f) AS n"
                )
                linked += result[0]["n"] if result else 0
                continue
            result = self.db.execute(
                f"MATCH (s:Session {{id: $sid}}) MATCH (f:{self.LABEL} {{shared: $shared}}) "
                "MERGE (s)-[:HAS_RAW_ROW]->(f) RETURN count(f) AS n",
                {"sid": session_id(record["shared"]), "shared": record["shared"]},
            )
            linked += result[0]["n"] if result else 0
        return linked

    def apply(self, upsert_nodes, upsert_edges, delete_nodes, delete_edges) -> None:
        self.graph.apply(upsert_nodes, upsert_edges, delete_nodes, delete_edges)

    def scan(self, prefix: str) -> list[tuple[str, Any]]:
        rows = self.db.execute(
            f"MATCH (f:{self.LABEL}) WHERE f.key STARTS WITH $prefix "
            "RETURN f.key AS key, f.json AS json",
            {"prefix": prefix},
        )
        return [(r["key"], json.loads(r["json"])) for r in rows]

    def drop(self, prefix: str = "") -> None:
        self.db.execute_command(
            f"MATCH (f:{self.LABEL}) WHERE f.key STARTS WITH $prefix DELETE f", {"prefix": prefix}
        )
