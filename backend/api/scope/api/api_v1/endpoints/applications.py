#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""FastAPI router for the /applications endpoint."""

from __future__ import annotations

import logging
from typing import Any

import redis as redis_lib
from fastapi import APIRouter, Depends, Query

from scope.api.api_v1.endpoints.helpers import get_client
from scope.cache import cached, make_cache_key
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.dependencies import get_db, get_neo4j_db, get_redis
from scope.models.otel_traces import (
    ApplicationAgentToolsResponse,
    CollectByApplicationResponse,
    ImpactAssessmentResponse,
    MonitorApplicationLevelData,
    SingleValueData,
    MonitorByApplicationResponse,
    SemanticgroupsResponse,
    SessionsWithCognitiveObservabilityResponse,
    ApplicationProtocolImpactResponse,
    SessionsWithCognitionProtocolsResponse,
    SessionSummary,
)

logger = logging.getLogger(__name__)

router = APIRouter()


class CognitionFabricApplicationDetails(MonitorApplicationLevelData):
    traces: SingleValueData


def _client(db: Connector = Depends(get_db)):  # noqa: B008
    """Lazily resolve the UI client from the current DB dependency."""
    return get_client(api_client=db)


def _kg_client(db: Connector = Depends(get_neo4j_db)):  # noqa: B008
    """Resolve a client backed by Neo4j for KG-only endpoints."""
    return get_client(api_client=db)


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("/{application_id}/agents", response_model=MonitorByApplicationResponse)
def application_agents(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return per-agent monitoring data for an application."""
    key = make_cache_key(
        "applications:agents",
        {"app": application_id, "start": start_time, "end": end_time},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_agents(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{application_id}/sessions", response_model=CollectByApplicationResponse)
def application_sessions(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return session-level data for an application."""
    key = make_cache_key(
        "applications:sessions",
        {"app": application_id, "start": start_time, "end": end_time},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_sessions(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{application_id}/sessions-summary", response_model=list[SessionSummary])
def application_sessions_summary(
    application_id: str,
    start_time: int | None = Query(None),
    end_time: int | None = Query(None),
    failure_code: str | None = Query(None, min_length=1),
    session_id: str | None = Query(None),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> list[SessionSummary]:
    """Return session table rows, optionally restricted to a session or failure code."""
    key = make_cache_key(
        "applications:sessions-summary",
        {
            "app": application_id,
            "start": start_time,
            "end": end_time,
            "failure": failure_code,
            "session": session_id,
        },
    )
    result = cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: [
            session.model_dump(mode="json")
            for session in ui_client.get_application_sessions_summary(
                application_id=application_id,
                start_time=start_time,
                end_time=end_time,
                failure_code=failure_code,
                session_id=session_id,
            )
        ],
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )
    return [SessionSummary.model_validate(session) for session in result]


@router.get(
    "/{application_id}/sessions_with_stateful_eval_multi_query",
    response_model=CollectByApplicationResponse,
)
def application_sessions_with_stateful_eval_multi_query(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return session-level data for an application including statefulEval metric."""
    key = make_cache_key(
        "applications:sessions_with_stateful_eval_multi_query",
        {"app": application_id, "start": start_time, "end": end_time},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_sessions_with_stateful_eval_multi_query(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get(
    "/{application_id}/sessions_with_stateful_eval",
    response_model=CollectByApplicationResponse,
)
def application_sessions_with_stateful_eval(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    semantic_group_id: str = Query(""),
    limit: int = Query(100, ge=1, le=1000),
    session_id: str = Query(""),
    offset: int = Query(0, ge=0),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return session-level data using one query for statefulEval + metrics."""
    key = make_cache_key(
        "applications:sessions_with_stateful_eval",
        {
            "app": application_id,
            "start": start_time,
            "end": end_time,
            "semantic_group": semantic_group_id,
            "limit": limit,
            "session": session_id,
            "offset": offset,
        },
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_sessions_with_stateful_eval(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
            semantic_group_id=semantic_group_id,
            limit=limit,
            session_id=session_id,
            offset=offset,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get(
    "/{application_id}/sessions-with-cognitive-observability",
    response_model=SessionsWithCognitiveObservabilityResponse,
)
def application_sessions_with_cognitive_observability(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    session_id: str = Query(""),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return sessions with their cognitive metrics and failures from the KG."""
    key = make_cache_key(
        "applications:sessions_with_cognitive_observability",
        {
            "app": application_id,
            "start": start_time,
            "end": end_time,
            "session": session_id,
        },
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_sessions_with_cognitive_observability(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
            session_id=session_id,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get(
    "/{application_id}/sessions-with-cognition-protocols",
    response_model=SessionsWithCognitionProtocolsResponse,
)
def application_sessions_with_cognition_protocols(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return sessions with their Cognition protocol status from the KG."""
    key = make_cache_key(
        "applications:sessions_with_cognition_protocols",
        {"app": application_id, "start": start_time, "end": end_time},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_sessions_with_cognition_protocols(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get(
    "/{application_id}/protocol-impact",
    response_model=ApplicationProtocolImpactResponse,
)
def application_protocol_impact(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return what the Cognition protocols bring to an application: their metrics, averaged over its sessions."""
    key = make_cache_key(
        "applications:protocol_impact",
        {"app": application_id, "start": start_time, "end": end_time},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_protocol_impact(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{application_id}/agent/{agent_id}/charts")
def application_charts(
    application_id: str,
    agent_id: str,
    chart_type: str = Query(...),
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return chart data for an application by chart type."""
    key = make_cache_key(
        "applications:charts",
        {
            "app": application_id,
            "agent": agent_id,
            "chart": chart_type,
            "start": start_time,
            "end": end_time,
        },
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_charts(
            application_id=application_id,
            agent_id=agent_id,
            chart_type=chart_type,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{application_id}/topology")
def application_topology(
    application_id: str,
    ui_client=Depends(_client),  # noqa: B008
    kg_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return the topology for an application.

    The graph the application declared (the ``gen_ai.ioa.graph`` attribute of its
    graph span) when it has one, otherwise its structural agents from the
    knowledge graph.
    """
    key = make_cache_key(
        "applications:topology",
        {"app": application_id},
    )

    def fetch() -> Any:
        declared = ui_client.get_application_topology(application_id=application_id)
        if declared and declared.get("nodes"):
            return declared
        return kg_client.get_application_structural_topology(
            application_id=application_id,
        )

    return cached(
        redis_client=redis_client,
        key=key,
        fetch=fetch,
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get(
    "/{application_id}/agent-tools", response_model=ApplicationAgentToolsResponse
)
def application_agent_tools(
    application_id: str,
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return each agent's tools for an application.

    Sourced from the knowledge graph's structural ``Agent -[:usesTool]->
    Tool`` edges rather than the topology endpoint's self-reported
    ``gen_ai.ioa.graph`` span attribute, which is not guaranteed to
    include tool nodes.
    """
    key = make_cache_key(
        "applications:agent_tools",
        {"app": application_id},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_agent_tools(
            application_id=application_id,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get(
    "/{application_id}/semanticgroups/table", response_model=SemanticgroupsResponse
)
def get_application_semanticgroups_table(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return application-level monitoring data."""
    key = make_cache_key(
        "applications:semanticgroups:table",
        {"app": application_id, "start": start_time, "end": end_time},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_semanticgroups_table(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{application_id}/semanticgroups", response_model=SemanticgroupsResponse)
def get_application_semanticgroups(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return application-level monitoring data."""
    key = make_cache_key(
        "applications:semanticgroups",
        {"app": application_id, "start": start_time, "end": end_time},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_semanticgroups(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get(
    "/{application_id}/semanticgroups/{semanticgroup_id}/impact_assessment",
    response_model=ImpactAssessmentResponse,
)
def get_application_semanticgroup_impact_assessment(
    application_id: str,
    semanticgroup_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return impact assessment for a semantic group."""
    key = make_cache_key(
        "applications:semanticgroups:impact",
        {
            "app": application_id,
            "sg": semanticgroup_id,
            "start": start_time,
            "end": end_time,
        },
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_semanticgroup_impact_assessment(
            application_id=application_id,
            semanticgroup_id=semanticgroup_id,
            start_time=start_time,
            end_time=end_time,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


def application_details(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    ui_client=Depends(_client),  # noqa: B008
    kg_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return application-level monitoring data.

    Read from the knowledge graph: the ``totalTokens`` / ``totalCost`` timelines,
    ``sessions``, ``sessionDuration``, the per-session averages ``llmCalls`` /
    ``toolCalls`` / ``totalActionCount`` / ``errorCount``,
    ``totalConversationCount`` and ``mostActiveAgent`` (by self time).
    Everything else still comes from the span store.
    """
    key = make_cache_key(
        "applications:details",
        {"app": application_id, "start": start_time, "end": end_time},
    )

    def fetch() -> MonitorApplicationLevelData:
        details = ui_client.get_application_details(
            application_id=application_id,
            start_time=start_time,
            end_time=end_time,
        )
        try:
            details.totalTokens, details.totalCost = (
                kg_client.get_application_cost_timeline(
                    application_id=application_id,
                    start_time=start_time,
                    end_time=end_time,
                )
            )
        except Exception:
            # Keep the rest of the monitoring page usable if the KG is down.
            logger.exception("Failed to read the cost timeline from the KG")
        try:
            stats = kg_client.get_application_session_stats(
                application_id=application_id,
                start_time=start_time,
                end_time=end_time,
            )
            details.sessions.value = stats["sessions"]
            details.sessionDuration.value = stats["avgDurationMs"]
            details.llmCalls.value = stats["avgLlmCalls"]
            details.toolCalls.value = stats["avgToolCalls"]
            details.totalActionCount.value = (
                details.llmCalls.value + details.toolCalls.value
            )
            details.errorCount.value = stats["avgErrors"]
        except Exception:
            logger.exception("Failed to read the session stats from the KG")
        try:
            details.totalConversationCount.value = (
                kg_client.get_application_conversation_count(
                    application_id=application_id,
                    start_time=start_time,
                    end_time=end_time,
                )
            )
        except Exception:
            logger.exception("Failed to read the conversation count from the KG")
        try:
            agent_name, agent_share = kg_client.get_application_most_active_agent(
                application_id=application_id,
                start_time=start_time,
                end_time=end_time,
            )
            details.mostActiveAgent.agentName = agent_name
            details.mostActiveAgent.activity.value = agent_share
        except Exception:
            logger.exception("Failed to read the most active agent from the KG")
        return details

    return cached(
        redis_client=redis_client,
        key=key,
        fetch=fetch,
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


def _cognition_fabric_application_details(
    details: Any = Depends(application_details),  # noqa: B008
) -> CognitionFabricApplicationDetails:
    if isinstance(details, MonitorApplicationLevelData):
        details = details.model_dump()
    return CognitionFabricApplicationDetails.model_validate(
        {**details, "traces": {"value": 0, "unit": "SCALAR"}}
    )


def details_router(cognition_fabric_enabled: bool) -> APIRouter:
    details = APIRouter()
    details.add_api_route(
        "/{application_id}",
        _cognition_fabric_application_details
        if cognition_fabric_enabled
        else application_details,
        methods=["GET"],
        name="application_details",
        description=application_details.__doc__,
        response_model=(
            CognitionFabricApplicationDetails
            if cognition_fabric_enabled
            else MonitorApplicationLevelData
        ),
    )
    return details
