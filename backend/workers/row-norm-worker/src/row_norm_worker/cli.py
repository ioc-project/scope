#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""row-norm FILE.jsonl: normalize a JSON Lines file one row at a time into Neo4j."""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

import click


def _neo4j_env() -> None:
    from dotenv import load_dotenv

    load_dotenv(Path.cwd() / ".env", override=False)
    load_dotenv(Path(__file__).resolve().parents[5] / ".env", override=False)
    os.environ.setdefault("NEO4J_HOST", "localhost")
    os.environ.setdefault("NEO4J_PORT", "7687")
    user, password = os.environ.get("NEO4J_USERNAME"), os.environ.get("NEO4J_PASSWORD")
    if user and password:
        os.environ.setdefault("NEO4J_AUTH", f"{user}/{password}")


@click.command("row-norm")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--capture-id", help="Capture id (default: e2e-<run_id in the file>).")
@click.option(
    "--keep-facts", is_flag=True, help="Leave the RnFact support nodes in Neo4j."
)
def main(file: Path, capture_id: str | None, keep_facts: bool) -> None:
    """Read FILE one line at a time; each row updates the graph on its own."""
    from norm import read_jsonl
    from scope.dependencies import close_all, get_neo4j_connector

    from .engine import RowEngine
    from .store import Neo4jFacts

    run_id, rows = read_jsonl(file)
    capture = capture_id or f"e2e-{run_id}"
    _neo4j_env()
    facts, stats = Neo4jFacts(get_neo4j_connector()), Counter()
    try:
        for n, (kind, row) in enumerate(rows, 1):
            engine = RowEngine(capture, facts)  # nothing but the store carries over
            engine.process(kind, row)
            stats.update(engine.stats)
            if n % 500 == 0:
                click.echo(f"  rows {n}")
        if keep_facts:
            click.echo(
                f"linked {RowEngine(capture, facts).attach()} row facts to their Session"
            )
        else:
            RowEngine(capture, facts).finish()
    finally:
        close_all()
    click.echo(f"rows {stats['rows']}, graph writes {stats['writes']}")
