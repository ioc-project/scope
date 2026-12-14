#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""rt-norm: receive OTLP/HTTP from the OpenTelemetry collector and normalize each span."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import click


def _neo4j_env() -> None:
    """Neo4j settings from the repo-root .env (NEO4J_USERNAME / NEO4J_PASSWORD)."""
    from dotenv import load_dotenv

    load_dotenv(Path.cwd() / ".env", override=False)
    load_dotenv(Path(__file__).resolve().parents[5] / ".env", override=False)
    os.environ.setdefault("NEO4J_HOST", "localhost")
    os.environ.setdefault("NEO4J_PORT", "7687")
    user, password = os.environ.get("NEO4J_USERNAME"), os.environ.get("NEO4J_PASSWORD")
    if user and password:
        os.environ.setdefault("NEO4J_AUTH", f"{user}/{password}")


@click.command("rt-norm")
@click.option("--host", default="0.0.0.0", show_default=True)
@click.option("--port", default=4320, show_default=True, type=int)
@click.option(
    "--capture-id",
    default="otel",
    show_default=True,
    help="Identity the node ids are built from; keep it fixed to keep ids stable.",
)
@click.option(
    "--idle-timeout",
    default=300.0,
    show_default=True,
    type=float,
    help="Seconds a session may send nothing before its RnFact nodes are deleted "
    "(0 never deletes). Each new span restarts its timer.",
)
@click.option(
    "--memory",
    is_flag=True,
    help="Keep the working facts in this process instead of Neo4j (not stateless).",
)
def main(
    host: str, port: int, capture_id: str, idle_timeout: float, memory: bool
) -> None:
    """Serve /v1/traces and /v1/logs. Point the collector's otlphttp exporter here."""
    from .pipeline import Pipeline
    from .server import make_server
    from .store import MemoryFacts, Neo4jFacts

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    if memory:
        facts = MemoryFacts()
    else:
        from scope.dependencies import get_neo4j_connector

        _neo4j_env()
        facts = Neo4jFacts(get_neo4j_connector())
    pipeline = Pipeline(capture_id, facts, idle=idle_timeout)
    server = make_server(host, port, pipeline)
    click.echo(f"rt-norm listening on {host}:{port} (capture {capture_id})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        pipeline.close()
        click.echo(f"rows {dict(pipeline.stats)}")
