#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Cognitive health and detected patterns derived from session failure reports."""

from math import floor

from scope.client.applications import _build_cognitive_failures
from scope.connectors.base import Connector
from scope.core.exceptions import DatabaseError, ValidationError
from scope.models.otel_traces import (
    CognitiveFailurePattern,
    CognitiveFailureProtocolResponse,
    CognitiveHealthDetails,
    SessionWithCognitionProtocolsItem,
)
from scope.query_builders.ui import neo4j_application_cognitive_health_query

_CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}
_FAILURE_WEIGHTS = {"low": 1 / 3, "medium": 2 / 3, "high": 1.0}
_TOTAL_FAILURE_PATTERNS = 19
_STATUSES = ((80, "Healthy"), (60, "Fair"), (40, "Weak"), (0, "Critical"))

# Product guidance migrated from Lite UI; absence is explicit, not a fabricated mitigation.
_PROTOCOL_RESPONSES = {
    "IR-1": (
        "ACCORD",
        "Lock the shared request",
        "Accord turns the traveler's request into a shared intent contract so each agent keeps the same destinations, dates, and constraints. The final response is checked against the locked request before it is returned.",
    ),
    "IC-1": (
        "ACCORD",
        "Keep commitments visible",
        "Accord records each commitment as an open obligation and reminds the agent of it until it is fulfilled or explicitly cancelled.",
    ),
    "IE-1": (
        "CONCORD",
        "Require evidence for claims",
        "Concord asks the agent to attach the source of each factual claim and flags answers that are not backed by a tool result.",
    ),
    "IC-2": (
        "ACCORD",
        "Re-plan on changed context",
        "Accord detects changes to the locked request and triggers a plan revision before the next step is executed.",
    ),
    "DR-1": (
        "CONCORD",
        "Share a common vocabulary",
        "Concord attaches shared definitions to the terms exchanged between agents so that both sides resolve them the same way.",
    ),
    "DC-4": (
        "CONCORD",
        "Advertise agent capabilities",
        "Concord keeps a verified capability registry so tasks are delegated to the peer that can actually perform them.",
    ),
    "DE-1": (
        "CONCORD",
        "Route by knowledge ownership",
        "Concord tracks which agent owns which knowledge and routes queries, and weighs replies, accordingly.",
    ),
    "DC-3": (
        "ACCORD",
        "Turn positions into proposals",
        "Accord requires negotiations to end in an explicit proposal that both agents accept or reject.",
    ),
    "CR-1": (
        "ACCORD",
        "Agree on the task first",
        "Accord has the team confirm a single task definition before any agent starts working on it.",
    ),
    "CC-2": (
        "ACCORD",
        "Hold the goal together",
        "Accord maintains a shared goal state that every agent reads and updates, so sub-goals stay aligned with the collective goal.",
    ),
    "CC-3": (
        "CONCORD",
        "Reconcile before committing",
        "Concord blocks the final answer until conflicts between sub-agent results are resolved or surfaced.",
    ),
    "CE-1": (
        "CONCORD",
        "Verify as a team",
        "Concord adds a collective verification step that checks the final output against every agent's findings.",
    ),
}


def _protocol_response(code: str) -> CognitiveFailureProtocolResponse:
    if code not in _PROTOCOL_RESPONSES:
        return CognitiveFailureProtocolResponse(
            protocol="NONE",
            title="No protocol guidance configured",
            description=f"No Cognition protocol guidance is configured for {code}.",
        )
    protocol, title, description = _PROTOCOL_RESPONSES[code]
    return CognitiveFailureProtocolResponse(
        protocol=protocol, title=title, description=description
    )


def compute_cognitive_health_score(
    sessions: list[SessionWithCognitionProtocolsItem],
) -> int:
    if not sessions:
        return 0
    weight = sum(
        max(
            (_FAILURE_WEIGHTS[f.confidence] for f in session.cognitiveFailures),
            default=0.0,
        )
        for session in sessions
    )
    return floor(100 * (1 - weight / len(sessions)) + 0.5)


def build_cognitive_health_details(
    application_id: str, sessions: list[SessionWithCognitionProtocolsItem]
) -> CognitiveHealthDetails:
    by_code: dict[str, list[SessionWithCognitionProtocolsItem]] = {}
    for session in sorted(sessions, key=lambda s: (-float(s.timestamp), s.sessionId)):
        for code in {failure.name for failure in session.cognitiveFailures}:
            by_code.setdefault(code, []).append(session)

    patterns = []
    for code, impacted in by_code.items():
        # max keeps the first (newest) report on a confidence tie.
        failure = max(
            (
                failure
                for session in impacted
                for failure in session.cognitiveFailures
                if failure.name == code
            ),
            key=lambda failure: _CONFIDENCE_RANK[failure.confidence],
        )
        if code.startswith("I"):
            agents = 1
        elif code.startswith("D"):
            agents = 2
        else:
            agents = max(
                2, *(len({a for a in session.agents if a}) for session in impacted)
            )
        patterns.append(
            CognitiveFailurePattern(
                code=code,
                confidence=failure.confidence,
                agentsInvolved=agents,
                totalAlerts=len(impacted),
                impactedSessionCount=len(impacted),
                whyItHappened=failure.reasoning,
                protocolResponse=_protocol_response(code),
            )
        )
    patterns.sort(
        key=lambda p: (-_CONFIDENCE_RANK[p.confidence], -p.impactedSessionCount, p.code)
    )
    impacted_count = sum(bool(s.cognitiveFailures) for s in sessions)
    score = compute_cognitive_health_score(sessions)
    if not sessions:
        description = "There are no sessions in this period."
    elif not impacted_count:
        description = f"No cognitive failure was detected in the {len(sessions)} sessions of this period."
    else:
        top = patterns[0]
        unit = "session" if top.impactedSessionCount == 1 else "sessions"
        description = (
            f"{impacted_count} of {len(sessions)} sessions have a cognitive failure. "
            f"The most serious pattern is {top.code}, seen in {top.impactedSessionCount} {unit}."
        )
    return CognitiveHealthDetails(
        applicationName=application_id,
        score=score,
        status=next(status for minimum, status in _STATUSES if score >= minimum)
        if sessions
        else "No data",
        detectedFailurePatterns=len(patterns),
        totalFailurePatterns=_TOTAL_FAILURE_PATTERNS,
        description=description,
        failurePatterns=patterns,
    )


def _get_application_cognitive_health_details(
    db: Connector,
    *,
    application_id: str,
    start_time: int | None = None,
    end_time: int | None = None,
) -> CognitiveHealthDetails:
    if start_time is not None and end_time is not None and start_time > end_time:
        raise ValidationError("start_time must not exceed end_time")
    query, params = neo4j_application_cognitive_health_query(
        application_id=application_id, start_time=start_time, end_time=end_time
    )
    try:
        rows = db.execute(query, params)
    except Exception as exc:
        raise DatabaseError(
            f"Failed to get cognitive health for '{application_id}': {exc}"
        ) from exc
    sessions = [
        SessionWithCognitionProtocolsItem(
            sessionId=str(row["sessionId"]),
            timestamp=str(row["startTime"]),
            agents=row.get("agents") or [],
            cognitiveFailures=_build_cognitive_failures(row.get("failures")),
        )
        for row in rows
    ]
    return build_cognitive_health_details(application_id, sessions)
