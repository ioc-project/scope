#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The jobs of the pipeline. Each is a plain function over the spool and the graph, so it is testable alone."""

from __future__ import annotations

import logging
from typing import Any, Callable

from norm import normalize

from scope_lite.spool import Spool

logger = logging.getLogger(__name__)

# ingest(nodes, edges, run_id, override) -> bool: the push of a knowledge graph to the graph database
Ingest = Callable[[list[dict[str, Any]], list[dict[str, Any]], str, bool], bool]


def neo4j_ingest() -> Ingest:
    """The Neo4j push of the SCOPE DAL, on the shared connector (NEO4J_* variables). Imported when first needed."""
    from scope.client.dal import ingest_normalized_kg
    from scope.dependencies import get_neo4j_connector

    def ingest(nodes, edges, run_id, override):
        return ingest_normalized_kg(
            db=get_neo4j_connector(), nodes=nodes, edges=edges, run_id=run_id, override=override, batch_size=200
        )

    return ingest


def normalize_session(session_id: str, spool: Spool, ingest: Ingest, override: bool = False) -> bool:
    """Spooled spans of a session -> knowledge graph -> graph database. Marks the session done on success."""
    spans = spool.read(session_id)
    if not spans:
        logger.warning("No spooled spans for session %s", session_id)
        return False
    # The spool holds the spans in the order they arrived, and an exporter sends a span when it ends: a tool or an LLM
    # call before the agent that owns it. The normalization resolves that link (and the order of the states) in the
    # order it is given, so it needs the spans by start time, as the span store of the full deployment returns them.
    # Timestamps have one fixed width, so the text sorts as time; equal ones keep their arrival order.
    spans.sort(key=lambda span: str(span.get("Timestamp") or ""))
    nodes, edges = normalize(spans)
    logger.info("Session %s: %d spans -> %d nodes, %d edges", session_id, len(spans), len(nodes), len(edges))
    if not ingest(nodes, edges, session_id, override):
        return False
    spool.mark(session_id, "done")
    return True
