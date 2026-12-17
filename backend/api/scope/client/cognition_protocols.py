"""Cognition protocol implementations for :class:`UIClient`.

Cognition protocols are stored in the KG as (see ``scope.query_builders.cognition_protocol_graph``):

* one ``CognitionProtocolReport`` per session, listing the protocols enabled and those activated;
* one ``CognitionProtocolExecutionReport`` per activated protocol and session: the agents and skills
  that had / used the protocol, plus the protocol's evaluation metrics, stored as
  ``MetricResult`` nodes that measure the report.

The API returns the metrics as a generic list, so that a new protocol or metric needs no API
change. A name-to-section map only groups the metrics for display.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from scope.client.applications import (
    _build_cognitive_failures,
    _build_cognitive_metrics,
    _build_session_metrics_single_query,
)
from scope.client.constants import TASK_STATUS_DONE
from scope.client.utils import parse_epoch_range
from scope.connectors.base import Connector
from scope.core.exceptions import DatabaseError, NotFoundError
from scope.models.otel_traces import (
    ApplicationProtocolCount,
    ApplicationProtocolImpactMetric,
    ApplicationProtocolImpactResponse,
    SessionCognitionProtocolsResponse,
    SessionsWithCognitionProtocolsResponse,
    SessionWithCognitionProtocolsItem,
)
from scope.query_builders import ui as ui_queries
from scope.query_builders.types import Dialect

logger = logging.getLogger(__name__)

# Section of the metrics that are not listed.
_OTHER_SECTION = "other"

# Section of each metric, by name. Extensible: an unlisted metric goes to ``other``.
_METRIC_SECTIONS = {
    # Convergence and quality of the lock.
    "AccordConverged": "convergence",
    "AccordPhaseCoverage": "convergence",
    "AccordLockedTerms": "convergence",
    "AccordLockPrecision": "convergence",
    "AccordLockRecall": "convergence",
    "AccordFabricatedLock": "convergence",
    "AccordOverSelected": "convergence",
    "AccordUnderSelected": "convergence",
    "AccordTermUtilization": "convergence",
    # Validity of the intent contract.
    "AccordCanonicalValid": "contract",
    "AccordRelayedValid": "contract",
    "AccordContractWarnings": "contract",
    # Token cost of the protocol.
    "AccordProtocolPromptTokens": "cost",
    "AccordProtocolFreshTokens": "cost",
    "AccordProtocolCachedTokens": "cost",
    "AccordProtocolCompletionTokens": "cost",
    "AccordContractOverheadTokens": "cost",
    "AccordContractOverheadShare": "cost",
    "AccordContractOverheadPerCall": "cost",
    # What the protocol brings to the agents.
    "AccordGlossaryInfluence": "benefits",
    "AccordGlossaryUptake": "benefits",
    # CONCORD: did the run reach a commit, following the protocol.
    "ConcordCommitted": "convergence",
    "ConcordReachedEnd": "convergence",
    "ConcordAllSteps": "convergence",
    "ConcordUsedAllCandidates": "convergence",
    "ConcordRounds": "convergence",
    "ConcordRepairRounds": "convergence",
    "ConcordRepairsAfterMarkMissing": "convergence",
    "ConcordBudgetUsed": "convergence",
    # CONCORD: how satisfied and fairly treated the agents are.
    "ConcordWorstOffSatisfaction": "benefits",
    "ConcordWorstOffAboveTau": "benefits",
    "ConcordMeanSatisfaction": "benefits",
    "ConcordSatisfiedAgents": "benefits",
    "ConcordOutcomeSatisfied": "benefits",
    "ConcordScoreFair": "benefits",
    "ConcordUnfairScoreShare": "benefits",
    "ConcordSelfPreferenceGap": "benefits",
    # CONCORD: token cost of the run and of each phase.
    "ConcordRunTokens": "cost",
    "ConcordProtocolTokens": "cost",
    "ConcordProtocolShare": "cost",
    "ConcordTokensBeforeConcord": "cost",
    "ConcordTokensAnchors": "cost",
    "ConcordTokensSeeds": "cost",
    "ConcordTokensScores": "cost",
    "ConcordTokensRepair": "cost",
    "ConcordTokensAfterCommit": "cost",
}


def _normalize_protocol(name: object) -> str:
    """``accord`` / ``COGNITION_ACCORD`` / ``L9-ACCORD`` -> ``ACCORD``."""
    text = str(name).strip().upper().replace("_", "-").replace(" ", "-")
    for prefix in ("L9-", "COGNITION-"):
        text = text.removeprefix(prefix)
    return text


def _names(raw: object) -> set[str]:
    """Normalized protocol names of a list property."""
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {_normalize_protocol(n) for n in raw if n}


def _protocol_statuses(
    cognition_protocol_reports: object,
) -> dict[str, dict[str, bool]]:
    """``{protocol: {enabled, activated}}`` from the session's ``CognitionProtocolReport`` (latest wins)."""
    reports = [r for r in (cognition_protocol_reports or []) if isinstance(r, dict)]
    reports.sort(key=lambda r: str(r.get("reportedAt") or ""))
    statuses: dict[str, dict[str, bool]] = {}
    for report in reports:
        enabled = _names(report.get("protocolsEnabled"))
        activated = _names(report.get("protocolsActivated"))
        statuses = {
            name: {
                "enabled": name in enabled or name in activated,
                "activated": name in activated,
            }
            for name in sorted(enabled | activated)
        }
    return statuses


def _parse_json_container(raw: str) -> dict[str, Any] | list[Any] | None:
    """The JSON object or array in *raw*, None if it is anything else."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _split_reasoning(reasoning: str) -> tuple[str, dict[str, Any] | list[Any] | None]:
    """Split a reasoning into its text and its structured part.

    The reasoning is free text, a JSON document, or a text followed by one
    (``"FAIR; {...}"``).
    """
    whole = _parse_json_container(reasoning)
    if whole is not None:
        return "", whole
    head, sep, tail = reasoning.partition("; ")
    parsed = _parse_json_container(tail) if sep else None
    if parsed is not None:
        return head.strip(), parsed
    return reasoning, None


def _build_metric(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Map one ``MetricResult`` row to a UI metric.

    ``reasoning`` is the text explaining the value; the structured data some metrics add to
    it (a JSON document) is returned parsed as ``details``.
    """
    name = raw.get("name")
    if not name:
        return None
    metric: dict[str, Any] = {
        "name": str(name),
        "section": _METRIC_SECTIONS.get(str(name), _OTHER_SECTION),
        "value": raw.get("result"),
    }
    for key in ("provider", "unit", "timestamp"):
        if raw.get(key):
            metric[key] = str(raw[key])
    reasoning = raw.get("reasoning")
    if isinstance(reasoning, str) and reasoning.strip():
        text, details = _split_reasoning(reasoning)
        if details is not None:
            metric["details"] = details
        if text:
            metric["reasoning"] = text
    return metric


def _build_protocols(
    cognition_protocol_reports: object, execution_reports: object
) -> list[dict[str, Any]]:
    """One protocol per name, sorted by name: its status and, if executed, its report."""
    protocols = {
        name: {"protocol": name, **status}
        for name, status in _protocol_statuses(cognition_protocol_reports).items()
    }
    for item in execution_reports or []:
        report = item.get("report") if isinstance(item, dict) else None
        if not isinstance(report, dict) or not (
            report.get("protocol") or report.get("name")
        ):
            continue
        name = _normalize_protocol(report.get("protocol") or report.get("name"))
        # A protocol with an execution report ran, even if the CognitionProtocolReport is missing.
        protocol = protocols.setdefault(
            name, {"protocol": name, "enabled": True, "activated": True}
        )
        for key in (
            "enabledEvidence",
            "skillsEnabled",
            "skillsActivated",
            "agentsEnabled",
            "agentsActivated",
            "reportedAt",
        ):
            if report.get(key) not in (None, "", []):
                protocol[key] = (
                    str(report[key])
                    if key in {"enabledEvidence", "reportedAt"}
                    else report[key]
                )
        metrics = (_build_metric(m) for m in item.get("metrics") or [])
        protocol["metrics"] = sorted(
            (m for m in metrics if m), key=lambda m: (m["section"], m["name"])
        )
    return [protocols[n] for n in sorted(protocols)]


def _get_session_cognition_protocols(
    db: Connector, dialect: Dialect, *, session_id: str
) -> SessionCognitionProtocolsResponse:
    """Return the Cognition protocols (with their metrics) of one session."""
    del dialect  # Neo4j-only query.
    query, params = ui_queries.neo4j_session_cognition_protocol_reports_query(
        session_id=session_id
    )
    try:
        rows = db.execute(query, params)
    except Exception as exc:
        raise DatabaseError(
            f"Failed to get Cognition protocols for session '{session_id}': {exc}"
        ) from exc

    row = rows[0] if rows else {}
    if not row.get("found"):
        raise NotFoundError(f"Session '{session_id}' not found.")
    return SessionCognitionProtocolsResponse(
        sessionId=session_id,
        protocols=_build_protocols(
            row.get("cognitionProtocolReports"), row.get("executionReports")
        ),
    )


def _get_application_sessions_with_cognition_protocols(
    db: Connector,
    dialect: Dialect,
    *,
    application_id: str,
    start_time: str = "",
    end_time: str = "",
) -> SessionsWithCognitionProtocolsResponse:
    """Return the sessions of an application with their Cognition protocol status."""
    del dialect  # Neo4j-only query.
    start_epoch, end_epoch = parse_epoch_range(start_time, end_time)
    if start_epoch > end_epoch:
        raise ValueError("invalid time range")

    query, params = ui_queries.neo4j_sessions_with_cognitive_observability_query(
        application_id=application_id, start_epoch=start_epoch, end_epoch=end_epoch
    )
    try:
        rows = db.execute(query, params)
    except Exception as exc:
        raise DatabaseError(
            f"Failed to get Cognition protocols for '{application_id}': {exc}"
        ) from exc

    sessions: list[SessionWithCognitionProtocolsItem] = []
    for row in rows or []:
        statuses = _protocol_statuses(row.get("cognitionProtocolReports"))
        sessions.append(
            SessionWithCognitionProtocolsItem(
                sessionId=str(row["sessionId"]),
                timestamp=str(row["startTime"]),
                agents=row.get("agents") or [],
                llms=[],
                tokens=row.get("tokens") or 0,
                status=TASK_STATUS_DONE,
                cost=row.get("cost") or 0.0,
                duration=row.get("duration") or 0.0,
                session_metrics=_build_session_metrics_single_query(
                    row.get("sessionMetrics")
                ),
                cognitionProtocols=[
                    {"protocol": n, **st} for n, st in statuses.items()
                ],
                cognitiveObservabilityMetrics=_build_cognitive_metrics(
                    row.get("sessionMetrics")
                ),
                cognitiveFailures=_build_cognitive_failures(row.get("failures")),
            )
        )
    return SessionsWithCognitionProtocolsResponse(sessions=sessions)


# The metrics that say what a Cognition protocol brings to an application: (protocol, metric, label, description).
# Each is a 0-1 value per session (a yes/no counts as 1 or 0), so its mean over the sessions is a share.
PROTOCOL_IMPACT_METRICS = (
    (
        "ACCORD",
        "AccordConverged",
        "Converged",
        "Share of the sessions where the ACCORD kernel locked an intent contract.",
    ),
    (
        "ACCORD",
        "AccordLockPrecision",
        "Lock Precision",
        "Share of the locked terms that the agents had genuinely defined differently (justified locks).",
    ),
    (
        "ACCORD",
        "AccordLockRecall",
        "Lock Recall",
        "Share of the terms the agents defined differently that ended up locked.",
    ),
    (
        "ACCORD",
        "AccordTermUtilization",
        "Term Utilization",
        "Share of the locked terms that the agents mention again after the lock.",
    ),
    (
        "ACCORD",
        "AccordContractOverheadShare",
        "Contract Overhead",
        "Estimated share of the prompt tokens of the calls carrying the contract that the contract itself accounts for.",
    ),
    (
        "CONCORD",
        "ConcordOutcomeSatisfied",
        "Outcome Satisfied",
        "Share of the sessions where the committed outcome satisfied every agent.",
    ),
    (
        "CONCORD",
        "ConcordMeanSatisfaction",
        "Mean Satisfaction",
        "Average satisfaction of the agents with the outcome, over the sessions where CONCORD ran.",
    ),
    (
        "CONCORD",
        "ConcordWorstOffSatisfaction",
        "Worst-off Satisfaction",
        "Average satisfaction of the least satisfied agent with the outcome. A good mean can hide an agent left out.",
    ),
    (
        "CONCORD",
        "ConcordScoreFair",
        "Score Fairness",
        "Share of the sessions where the scores the agents gave were fair across candidates.",
    ),
    (
        "CONCORD",
        "ConcordProtocolShare",
        "Protocol Share",
        "Average share of the run's tokens spent from the start to the end of the protocol. A reference, not an overhead.",
    ),
)


def _numeric(value: object) -> float | None:
    """A metric result as a number (a yes/no is 1 or 0), None when it is not one."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)) and value == value:  # not NaN
        return float(value)
    return None


def _application_protocol_counts(
    db: Connector, *, application_id: str, start_epoch: float, end_epoch: float
) -> tuple[int, list[ApplicationProtocolCount]]:
    """The sessions of the application in the range, and per protocol how many had it enabled / activated."""
    query, params = ui_queries.neo4j_application_protocol_status_query(
        application_id=application_id, start_epoch=start_epoch, end_epoch=end_epoch
    )
    try:
        rows = db.execute(query, params)
    except Exception as exc:
        raise DatabaseError(
            f"Failed to count the Cognition protocols of '{application_id}': {exc}"
        ) from exc

    sessions: set[str] = set()
    counts: dict[str, dict[str, int]] = {}
    for row in rows or []:
        session_id = str(row.get("sessionId") or "")
        if not session_id or session_id in sessions:
            continue
        sessions.add(session_id)
        for name, status in _protocol_statuses(
            row.get("cognitionProtocolReports")
        ).items():
            count = counts.setdefault(name, {"enabled": 0, "activated": 0})
            count["enabled"] += int(status["enabled"])
            count["activated"] += int(status["activated"])
    return len(sessions), [
        ApplicationProtocolCount(protocol=name, **counts[name])
        for name in sorted(counts)
    ]


def _get_application_protocol_impact(
    db: Connector,
    dialect: Dialect,
    *,
    application_id: str,
    start_time: str = "",
    end_time: str = "",
) -> ApplicationProtocolImpactResponse:
    """The mean of the protocol impact metrics over an application's sessions, one entry per metric that has a value.

    A session counts once per metric, whatever the number of results it holds for it. A metric no session has a value
    for is left out, so an application that does not use a protocol shows nothing for it.
    """
    del dialect  # Neo4j-only query.
    start_epoch, end_epoch = parse_epoch_range(start_time, end_time)
    if start_epoch > end_epoch:
        raise ValueError("invalid time range")

    query, params = ui_queries.neo4j_application_protocol_metrics_query(
        application_id=application_id,
        metric_names=[name for _, name, _, _ in PROTOCOL_IMPACT_METRICS],
        start_epoch=start_epoch,
        end_epoch=end_epoch,
    )
    try:
        rows = db.execute(query, params)
    except Exception as exc:
        raise DatabaseError(
            f"Failed to get the Cognition protocol impact of '{application_id}': {exc}"
        ) from exc

    values: dict[tuple[str, str], dict[str, float]] = {}
    for row in rows or []:
        value = _numeric(row.get("result"))
        if value is None or not row.get("sessionId"):
            continue
        key = (_normalize_protocol(row.get("protocol") or ""), str(row.get("name")))
        values.setdefault(key, {})[str(row["sessionId"])] = value

    metrics = []
    for protocol, name, label, description in PROTOCOL_IMPACT_METRICS:
        per_session = values.get((protocol, name))
        if not per_session:
            continue
        metrics.append(
            ApplicationProtocolImpactMetric(
                id=f"{protocol.lower()}-{label.lower().replace(' ', '-')}",
                protocol=protocol,
                name=label,
                value=round(100 * sum(per_session.values()) / len(per_session), 1),
                description=description,
                sessions=len(per_session),
            )
        )
    total_sessions, protocol_counts = _application_protocol_counts(
        db,
        application_id=application_id,
        start_epoch=start_epoch,
        end_epoch=end_epoch,
    )
    return ApplicationProtocolImpactResponse(
        applicationName=application_id,
        metrics=metrics,
        totalSessions=total_sessions,
        protocols=protocol_counts,
    )
