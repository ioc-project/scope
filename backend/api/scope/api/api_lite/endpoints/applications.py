#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""FastAPI router for the lite /applications endpoint.

Starts as a clone of the v1 handlers used by the Lite UI, but reads the GraphQLite copy of the
knowledge graph (``GRAPHQLITE_PATH``) instead of Neo4j: fill it with
``POST /graphqlitedb-clone-from-neo4j``.
The declared topology of an application still comes from ClickHouse.

Endpoints
---------
GET  /applications/{application_id}/sessions_with_stateful_eval
GET  /applications/{application_id}/sessions-with-cognition-protocols
GET  /applications/{application_id}/protocol-impact
GET  /applications/{application_id}/topology
GET  /applications/{application_id}/agent-tools
GET  /applications/{application_id}/protocol-benefits
    The explanation of the benefits of the protocols, as SCOPE Lite serves it (``scope.api.protocol_benefits``).
POST /applications/{application_id}/protocol-benefits
    Refused: the copy is read-only, so the explanation cannot be written here.
"""

from __future__ import annotations

from typing import Any

import redis as redis_lib
from fastapi import APIRouter, Depends, Query

from scope.api import protocol_benefits
from scope.api.api_lite.endpoints.helpers import graphqlite_db
from scope.api.api_v1.endpoints.helpers import get_client
from scope.cache import cached, make_cache_key
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.dependencies import get_db, get_redis
from scope.models.otel_traces import (
    ApplicationAgentToolsResponse,
    ApplicationProtocolImpactResponse,
    CollectByApplicationResponse,
    SessionsWithCognitionProtocolsResponse,
)

router = APIRouter()


def _client(db: Connector = Depends(get_db)):  # noqa: B008
    """Lazily resolve the UI client from the current DB dependency."""
    return get_client(api_client=db)


def _kg_client(db: Connector = Depends(graphqlite_db)):  # noqa: B008
    """Resolve a client backed by the GraphQLite copy of the knowledge graph."""
    return get_client(api_client=db)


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
        "lite:applications:sessions_with_stateful_eval",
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
        "lite:applications:sessions_with_cognition_protocols",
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
        "lite:applications:protocol_impact",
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
    key = make_cache_key("lite:applications:topology", {"app": application_id})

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
    key = make_cache_key("lite:applications:agent_tools", {"app": application_id})
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_application_agent_tools(
            application_id=application_id,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{application_id}/protocol-benefits")
def application_protocol_benefits(
    application_id: str,
    start_time: str = Query(""),
    end_time: str = Query(""),
    db: Connector = Depends(graphqlite_db),  # noqa: B008
) -> Any:
    """Return whether Claude may be used, the stored explanation of the benefits of the protocols, and the
    sessions that arrived after it. Not cached: whether Claude may be used depends on the environment."""
    return protocol_benefits.current(
        db, application_id, start_time=start_time, end_time=end_time
    )


@router.post("/{application_id}/protocol-benefits")
def write_application_protocol_benefits(application_id: str) -> Any:
    """Refuse to write the explanation: this API reads a copy of the knowledge graph, which is only ever replaced."""
    protocol_benefits.refuse_to_write()
