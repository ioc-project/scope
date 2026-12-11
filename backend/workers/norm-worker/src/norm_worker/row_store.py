#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Neo4j-backed RowStore: staged rows and the manifest live in Neo4j, next to the graph."""

from __future__ import annotations

import json
import re
from typing import Any

from norm.harness.rows import Manifest, Row

SAFE_TYPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RAW, CAPTURE = "HarnessRawRow", "HarnessCapture"


class Neo4jRowStore:
    """Staging nodes (HarnessRawRow, HarnessCapture) are separate from the graph nodes and
    are removed by ``drop``. Deleting is conservative: only edges this capture wrote, and
    only nodes nothing else points at, because a node such as a Processing type is shared
    between captures."""

    def __init__(self, connector: Any) -> None:
        self.db = connector
        self.db.execute_command(
            f"CREATE INDEX harness_raw_key IF NOT EXISTS FOR (r:{RAW}) ON (r.capture, r.key)"
        )
        self.db.execute_command(
            f"CREATE INDEX harness_capture_id IF NOT EXISTS FOR (c:{CAPTURE}) ON (c.id)"
        )

    def stage(self, capture: str, kind: str, key: str, row: Row) -> None:
        self.db.execute_command(
            f"MERGE (c:{CAPTURE} {{id: $cap}}) "
            "ON CREATE SET c.next = 0, c.manifest = '{}' "
            f"WITH c MERGE (r:{RAW} {{capture: $cap, key: $key}}) "
            "ON CREATE SET r.seq = c.next, r.kind = $kind, c.next = c.next + 1 "
            "SET r.json = $json",
            {"cap": capture, "key": key, "kind": kind, "json": json.dumps(row, sort_keys=True)},
        )

    def staged(self, capture: str) -> tuple[list[Row], list[Row]]:
        records = self.db.execute(
            f"MATCH (r:{RAW} {{capture: $cap}}) RETURN r.kind AS kind, r.json AS json ORDER BY r.seq",
            {"cap": capture},
        )
        return (
            [json.loads(r["json"]) for r in records if r["kind"] == "trace"],
            [json.loads(r["json"]) for r in records if r["kind"] == "log"],
        )

    def manifest(self, capture: str) -> Manifest:
        records = self.db.execute(
            f"MATCH (c:{CAPTURE} {{id: $cap}}) RETURN c.manifest AS manifest", {"cap": capture}
        )
        saved = json.loads(records[0]["manifest"]) if records else {}
        return {"nodes": saved.get("nodes", {}), "edges": saved.get("edges", {})}

    def save_manifest(self, capture: str, manifest: Manifest) -> None:
        self.db.execute_command(
            f"MERGE (c:{CAPTURE} {{id: $cap}}) SET c.manifest = $manifest",
            {"cap": capture, "manifest": json.dumps(manifest)},
        )

    def apply(
        self,
        upsert_nodes: list[Row],
        upsert_edges: list[Row],
        delete_nodes: list[str],
        delete_edges: list[tuple[str, str, str]],
    ) -> None:
        from scope.client.dal import ingest_normalized_kg

        for edge_type, source, target in delete_edges:
            if SAFE_TYPE.match(edge_type):
                self.db.execute_command(
                    f"MATCH (a {{id: $a}})-[r:{edge_type}]->(b {{id: $b}}) DELETE r",
                    {"a": source, "b": target},
                )
        if delete_nodes:
            self.db.execute_command(
                "MATCH (n) WHERE n.id IN $ids AND NOT (n)--() DELETE n", {"ids": delete_nodes}
            )
        if (upsert_nodes or upsert_edges) and not ingest_normalized_kg(
            self.db, upsert_nodes, upsert_edges, override=False
        ):
            raise RuntimeError("Neo4j write did not succeed.")

    def drop(self, capture: str) -> None:
        self.db.execute_command(f"MATCH (r:{RAW} {{capture: $cap}}) DETACH DELETE r", {"cap": capture})
        self.db.execute_command(f"MATCH (c:{CAPTURE} {{id: $cap}}) DETACH DELETE c", {"cap": capture})


class SourcedRowStore(Neo4jRowStore):
    """Rows are read from a source, never copied: staging is a no-op.

    ``source.rows()`` returns the (traces, logs) that have arrived so far. Only the graph and
    the manifest (node ids and hashes, no content) are written to Neo4j.
    """

    def __init__(self, connector: Any, source: Any) -> None:
        super().__init__(connector)
        self.source = source

    def stage(self, capture: str, kind: str, key: str, row: Row) -> None:
        return None

    def staged(self, capture: str) -> tuple[list[Row], list[Row]]:
        return self.source.rows()
