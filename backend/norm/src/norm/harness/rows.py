#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Row-by-row harness normalization with all state in a store.

``normalize_harness`` turns a whole capture into a graph. ``RowNormalizer`` runs the
same normalizer one row at a time against a ``RowStore`` (Neo4j in production), so a
process holds nothing between rows:

1. ``feed`` stages the row in the store (idempotent on the row's key);
2. ``reconcile`` reads the staged rows back, normalizes them, compares the result with
   the manifest of what was last written, and applies only the difference;
3. a node whose content changed is updated in place under the same id (a placeholder
   filled by a later row), and a node or edge the larger input no longer produces is
   deleted (a placeholder replaced by the real one under another id).

The graph in the store after any number of rows is the graph ``normalize_harness``
returns for those rows, whatever their order. The harness rules join rows to each other
and some are non-monotonic (a join with two candidates is ambiguous, so a later row can
change an earlier node), which is why each reconcile derives the graph from every staged
row instead of patching it row by row.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, Protocol

from .replay import normalize_harness

Row = dict[str, Any]
Manifest = dict[str, dict[str, str]]  # {"nodes": {id: hash}, "edges": {"type|from|to": hash}}


class RowStore(Protocol):
    """Everything a RowNormalizer remembers lives behind this interface."""

    def stage(self, capture: str, kind: str, key: str, row: Row) -> None:
        """Keep the row; staging the same key again replaces it, keeping its position."""

    def staged(self, capture: str) -> tuple[list[Row], list[Row]]:
        """Return (traces, logs) staged for the capture, in arrival order."""

    def manifest(self, capture: str) -> Manifest: ...

    def save_manifest(self, capture: str, manifest: Manifest) -> None: ...

    def apply(
        self,
        upsert_nodes: list[Row],
        upsert_edges: list[Row],
        delete_nodes: list[str],
        delete_edges: list[tuple[str, str, str]],
    ) -> None:
        """Write the difference. An edge's endpoint nodes are always in upsert_nodes."""

    def drop(self, capture: str) -> None:
        """Remove the staged rows and the manifest, keeping the graph."""


@dataclass
class Delta:
    nodes_created: int = 0
    nodes_updated: int = 0
    nodes_removed: int = 0
    edges_written: int = 0
    edges_removed: int = 0
    nodes: int = 0
    edges: int = 0

    @property
    def changed(self) -> bool:
        return bool(
            self.nodes_created
            or self.nodes_updated
            or self.nodes_removed
            or self.edges_written
            or self.edges_removed
        )


@dataclass
class MemoryStore:
    """In-memory RowStore, for tests and for dry runs."""

    rows: dict[str, dict[str, tuple[int, str, Row]]] = field(default_factory=dict)
    manifests: dict[str, Manifest] = field(default_factory=dict)
    graph_nodes: dict[str, Row] = field(default_factory=dict)
    graph_edges: dict[tuple[str, str, str], Row] = field(default_factory=dict)

    def stage(self, capture: str, kind: str, key: str, row: Row) -> None:
        staged = self.rows.setdefault(capture, {})
        seq = staged[key][0] if key in staged else len(staged)
        staged[key] = (seq, kind, row)

    def staged(self, capture: str) -> tuple[list[Row], list[Row]]:
        ordered = sorted(self.rows.get(capture, {}).values(), key=lambda item: item[0])
        return (
            [row for _, kind, row in ordered if kind == "trace"],
            [row for _, kind, row in ordered if kind == "log"],
        )

    def manifest(self, capture: str) -> Manifest:
        return self.manifests.get(capture, {"nodes": {}, "edges": {}})

    def save_manifest(self, capture: str, manifest: Manifest) -> None:
        self.manifests[capture] = manifest

    def apply(self, upsert_nodes, upsert_edges, delete_nodes, delete_edges) -> None:
        for edge in delete_edges:
            self.graph_edges.pop(edge, None)
        for node_id in delete_nodes:
            self.graph_nodes.pop(node_id, None)
        for node in upsert_nodes:
            self.graph_nodes[node["id"]] = node
        for edge in upsert_edges:
            self.graph_edges[edge["edge_type"], edge["from_id"], edge["to_id"]] = edge

    def drop(self, capture: str) -> None:
        self.rows.pop(capture, None)
        self.manifests.pop(capture, None)


def digest(value: Any) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def row_key(kind: str, row: Row) -> str:
    """A span is identified by its trace and span ids; a log by its whole content."""
    if kind == "trace":
        return f"{row.get('TraceId', '')}/{row.get('SpanId', '')}"
    return digest(row)


class RowNormalizer:
    """Stateless between calls: construct one per row if you like."""

    def __init__(
        self,
        capture: str,
        store: RowStore,
        *,
        include_content: bool = True,
        stats: Counter[str] | None = None,
    ) -> None:
        self.capture, self.store, self.include_content = capture, store, include_content
        self.stats = stats if stats is not None else Counter()

    def feed(self, kind: str, row: Row, *, reconcile: bool = True) -> Delta | None:
        if kind not in {"trace", "log"}:
            raise ValueError("kind must be 'trace' or 'log'")
        self.store.stage(self.capture, kind, row_key(kind, row), row)
        self.stats[f"{kind}s_staged"] += 1
        return self.reconcile() if reconcile else None

    def reconcile(self) -> Delta:
        traces, logs = self.store.staged(self.capture)
        replay = normalize_harness(
            self.capture, traces=traces, logs=logs, include_content=self.include_content
        )
        nodes = {n["id"]: n for n in replay.nodes}
        edges = {f"{e['edge_type']}|{e['from_id']}|{e['to_id']}": e for e in replay.edges}
        node_hash = {i: digest(n) for i, n in nodes.items()}
        edge_hash = {k: digest(e) for k, e in edges.items()}

        before = self.store.manifest(self.capture)
        created = [i for i in nodes if i not in before["nodes"]]
        updated = [i for i in nodes if i in before["nodes"] and before["nodes"][i] != node_hash[i]]
        removed = [i for i in before["nodes"] if i not in nodes]
        new_edges = [k for k in edges if before["edges"].get(k) != edge_hash[k]]
        gone_edges = [tuple(k.split("|")) for k in before["edges"] if k not in edges]
        delta = Delta(
            len(created),
            len(updated),
            len(removed),
            len(new_edges),
            len(gone_edges),
            len(nodes),
            len(edges),
        )
        if delta.changed:
            send = {i: nodes[i] for i in created + updated}
            for key in new_edges:  # an edge needs both endpoints in the same batch
                for end in (edges[key]["from_id"], edges[key]["to_id"]):
                    send.setdefault(end, nodes[end])
            self.store.apply(
                list(send.values()), [edges[k] for k in new_edges], removed, gone_edges
            )
            self.store.save_manifest(self.capture, {"nodes": node_hash, "edges": edge_hash})
            for name in (
                "nodes_created",
                "nodes_updated",
                "nodes_removed",
                "edges_written",
                "edges_removed",
            ):
                self.stats[name] += getattr(delta, name)
        self.stats["final_nodes"], self.stats["final_edges"] = delta.nodes, delta.edges
        return delta

    def finish(self, *, drop: bool = True) -> Delta:
        delta = self.reconcile()
        if drop:
            self.store.drop(self.capture)
        return delta


def read_jsonl(path: Path) -> tuple[str, Iterator[tuple[str, Row]]]:
    """Return (run_id, rows): the rows are read one line at a time, never all at once.

    Input is JSON Lines: an optional first line {"run_id": "..."}, then one span or log
    per line, in the order they should be processed. A line with a SpanName is a span and
    a line with a LogAttributes is a log. A file holding the older single JSON object
    {"run_id", "traces", "logs"} is still accepted, but it has to be loaded whole.
    """
    handle = path.open(encoding="utf-8")
    first = handle.readline()
    try:
        head = json.loads(first)
    except json.JSONDecodeError:
        head = None
    if not isinstance(head, dict) or "traces" in head or "logs" in head:
        handle.close()
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = [("trace", r) for r in data.get("traces", [])] + [
            ("log", r) for r in data.get("logs", [])
        ]
        return data.get("run_id", ""), iter(rows)

    run_id, pending = "", [first]
    if "run_id" in head and "SpanName" not in head and "LogAttributes" not in head:
        run_id, pending = head["run_id"], []

    def lines() -> Iterator[tuple[str, Row]]:
        with handle:
            for line in [*pending, *handle]:
                if line.strip():
                    row = json.loads(line)
                    yield ("trace" if "SpanName" in row else "log"), row

    return run_id, lines()


@dataclass
class JsonlRowSource:
    """The input file itself is the source of earlier rows: nothing is copied anywhere.

    ``upto`` is the position in the file (the number of rows that have arrived, like a
    stream offset). ``rows`` reads the file again from the start and returns only those.
    """

    path: Path
    upto: int | None = None

    def rows(self) -> tuple[list[Row], list[Row]]:
        _, rows = read_jsonl(self.path)
        taken = list(islice(rows, self.upto))
        return (
            [row for kind, row in taken if kind == "trace"],
            [row for kind, row in taken if kind == "log"],
        )
