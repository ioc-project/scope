#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The jobs of the pipeline. Each is a plain function over the spool and the graph, so it is testable alone."""

from __future__ import annotations

import logging
from typing import Any, Callable

from norm import normalize, normalize_harness
from norm.harness.replay import BRIDGE_SPANS, NATIVE_SOURCES, TAP_SERVICE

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


# AgentBridge exports spans of its own around the hop (``run``, ``create_session``, ...): the replay follows the
# ancestry through them, so they go with the harnesses'.
BRIDGE_SERVICE = "agentbridge"
HARNESS_SERVICES = frozenset(NATIVE_SOURCES) | {TAP_SERVICE, BRIDGE_SERVICE}


def is_harness_span(span: dict[str, Any]) -> bool:
    """A span of a coding harness (Claude Code, Codex, MUSE, harness-tap) or of the bridge between two of them."""
    service = span.get("ServiceName") or (span.get("ResourceAttributes") or {}).get("service.name")
    # A listener agent (``ioc-join listen``) renames its service after the agent, but the spans keep Claude's names.
    native = str(span.get("SpanName") or "").startswith("claude_code.")
    return service in HARNESS_SERVICES or native or span.get("SpanName") in BRIDGE_SPANS


def as_run(rows: list[dict[str, Any]], run_id: str) -> list[dict[str, Any]]:
    """The rows with ``ioc.session.id`` on their resource: the session of the run that holds them.

    The harness normalization keeps one ``Session`` per harness session, and joins them into one only for the
    records that name a shared session. What SCOPE Lite filed together is one run, so it names it, unless the
    harness was given an id already.
    """
    tagged = []
    for row in rows:
        resource = dict(row.get("ResourceAttributes") or {})
        resource.setdefault("ioc.session.id", run_id)
        tagged.append({**row, "ResourceAttributes": resource})
    return tagged


def normalize_session(
    session_id: str, spool: Spool, ingest: Ingest, override: bool = False, harness_content: bool = False
) -> bool:
    """Spooled spans of a session -> knowledge graph -> graph database. Marks the session done on success.

    The spans of an application instrumented with the Observe SDK and those of a coding harness are two sources
    with their own normalization. A session holds either, or both: each is normalized on its own and the graphs are
    pushed together. A harness session is in the graph under ids the normalization derives, not under the session id:
    they are recorded in the spool for the jobs that follow.
    """
    spans = spool.read(session_id)
    if not spans:
        logger.warning("No spooled spans for session %s", session_id)
        return False
    # The spool holds the spans in the order they arrived, and an exporter sends a span when it ends: a tool or an LLM
    # call before the agent that owns it. The normalization resolves that link (and the order of the states) in the
    # order it is given, so it needs the spans by start time, as the span store of the full deployment returns them.
    # Timestamps have one fixed width, so the text sorts as time; equal ones keep their arrival order.
    spans.sort(key=lambda span: str(span.get("Timestamp") or ""))
    harness = [span for span in spans if is_harness_span(span)]
    observed = [span for span in spans if not is_harness_span(span)]
    nodes, edges = normalize(observed) if observed else ([], [])
    # the session is in the graph under its own id only if the SDK spans made a ``Session`` (the other spans of a
    # session are skipped, and an id the graph does not hold would send the follow-up jobs to nothing)
    graph_ids = [session_id] if any(n.get("node_type") == "Session" for n in nodes) else []
    if harness:
        replay = normalize_harness(
            session_id,
            traces=as_run(harness, session_id),
            logs=as_run(spool.read_logs(session_id), session_id),
            include_content=harness_content,
        )
        nodes, edges = [*nodes, *replay.nodes], [*edges, *replay.edges]
        graph_ids += [n["id"] for n in replay.nodes if n.get("node_type") == "Session"]
        logger.info(
            "Session %s: %d harness spans -> %d nodes, %d edges (coverage: %s)",
            session_id,
            len(harness),
            len(replay.nodes),
            len(replay.edges),
            replay.coverage.get("counts"),
        )
    logger.info("Session %s: %d spans -> %d nodes, %d edges", session_id, len(spans), len(nodes), len(edges))
    if not ingest(nodes, edges, session_id, override):
        return False
    if harness:
        spool.set_graph_ids(session_id, graph_ids)
    spool.mark(session_id, "done")
    return True
