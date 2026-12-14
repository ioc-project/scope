#!/usr/bin/env python3
"""Normalize a children-first JSON Lines file row by row, keeping all state outside the process.

The input is read one line at a time: an optional {"run_id": ...} line, then one span or log
per line. Every span should appear before its parent (children first), siblings ordered by
Timestamp; the script reports any span that does not.

The input file is the only source of rows. Nothing is copied to a database and ClickHouse
is not used. For every row, a new norm.RowNormalizer:
  1. reads the file again and takes its first N rows, N being the position reached
     (rows that have not arrived yet are never read);
  2. normalizes those rows with norm's harness normalizer;
  3. compares the graph with the manifest of what was last written (node ids and hashes,
     kept in Neo4j) and writes only the difference: new nodes are created, changed nodes
     are updated in place (a placeholder filled once its parent span or payload arrives),
     and nodes or edges the larger input no longer produces are deleted;
  4. saves the manifest.
At the end the manifest node is removed, so only the normalized graph is left in Neo4j.

Run it from the backend environment so `norm` and `scope` import:

    uv run --directory backend --package norm-worker \\
        python harness-tap/read_children_first.py ../FILE.jsonl [--every N]

Neo4j settings come from the repo-root .env (NEO4J_USERNAME / NEO4J_PASSWORD),
with NEO4J_HOST / NEO4J_PORT defaulting to localhost:7687.
"""

from __future__ import annotations

import argparse
import os
from collections import Counter
from pathlib import Path
from typing import Any

Row = dict[str, Any]


class ChildrenFirstCheck:
    """Counts spans that arrive after their parent (0 means the order holds)."""

    def __init__(self) -> None:
        self.seen: set[tuple[str, str]] = set()
        self.violations = 0

    def feed(self, row: Row) -> None:
        if (row["TraceId"], row.get("ParentSpanId") or "") in self.seen:
            self.violations += 1
        self.seen.add((row["TraceId"], row["SpanId"]))


def load_neo4j_env() -> None:
    """Read the repo-root .env, then default the Neo4j host, port and auth."""
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
    os.environ.setdefault("NEO4J_HOST", "localhost")
    os.environ.setdefault("NEO4J_PORT", "7687")
    user, password = os.environ.get("NEO4J_USERNAME"), os.environ.get("NEO4J_PASSWORD")
    if user and password:
        os.environ.setdefault("NEO4J_AUTH", f"{user}/{password}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path)
    parser.add_argument("--capture-id", help="capture id (default: e2e-<run_id in the file>)")
    parser.add_argument(
        "--every", type=int, default=1, help="reconcile after every N rows (default 1)"
    )
    args = parser.parse_args()

    from norm import JsonlRowSource, RowNormalizer, read_jsonl
    from norm_worker.row_store import SourcedRowStore
    from scope.dependencies import close_all, get_neo4j_connector

    run_id, rows = read_jsonl(args.file)
    capture = args.capture_id or f"e2e-{run_id}"
    print(f"run {run_id}")

    load_neo4j_env()
    source = JsonlRowSource(args.file, upto=0)
    store = SourcedRowStore(get_neo4j_connector(), source)
    stats, check, fed = Counter(), ChildrenFirstCheck(), 0
    try:
        for fed, (kind, row) in enumerate(rows, 1):
            if kind == "trace":
                check.feed(row)
            source.upto = fed  # the position reached: the file's first `fed` rows have arrived
            # A new RowNormalizer per row: nothing but Neo4j carries over between rows.
            RowNormalizer(capture, store, stats=stats).feed(
                kind, row, reconcile=fed % max(1, args.every) == 0
            )
            if fed % 500 == 0:
                print(f"  fed {fed}")
        RowNormalizer(capture, store, stats=stats).finish()
    finally:
        close_all()

    print(f"rows read: {fed} ({stats['traces_staged']} spans, {stats['logs_staged']} logs)")
    print(f"spans that arrived after their parent: {check.violations}")
    print(f"final graph: {stats['final_nodes']} nodes, {stats['final_edges']} edges")
    print(
        f"nodes created {stats['nodes_created']}, updated in place {stats['nodes_updated']}, "
        f"removed {stats['nodes_removed']}; edges written {stats['edges_written']}, "
        f"removed {stats['edges_removed']}"
    )
    print("no rows copied: read from the input file")


if __name__ == "__main__":
    main()
