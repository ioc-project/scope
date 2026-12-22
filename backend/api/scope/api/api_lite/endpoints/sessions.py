#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""FastAPI router for the lite /sessions endpoint.

Starts as a clone of the v1 handlers used by the Lite UI, but reads the GraphQLite copy of the
knowledge graph (``GRAPHQLITE_PATH``) instead of Neo4j: fill it with
``POST /graphqlitedb-clone-from-neo4j``.

Endpoints
---------
GET  /sessions/{session_id}/cognition-protocols
    The Cognition protocols of a session, with the metrics of each activated protocol.
GET  /sessions/{session_id}/conversation
    The ordered agent-level turns of a session.
GET  /sessions/{session_id}/execution-graph
    The execution graph of a session.
GET  /sessions/{session_id}/timeline
    The state-machine timeline of a session, optionally restricted to some levels.
"""

from __future__ import annotations

from typing import Any, Optional

import redis as redis_lib
from fastapi import APIRouter, Depends, Query

from scope.api.api_lite.endpoints.helpers import graphqlite_db
from scope.api.api_v1.endpoints.helpers import get_client
from scope.cache import cached, make_cache_key
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.dependencies import get_redis
from scope.models.otel_traces import (
    AgentConversationResponse,
    GraphResponse,
    SessionCognitionProtocolsResponse,
)

router = APIRouter()


def _kg_client(db: Connector = Depends(graphqlite_db)):  # noqa: B008
    """Resolve a client backed by the GraphQLite copy of the knowledge graph."""
    return get_client(api_client=db)


@router.get(
    "/{session_id}/cognition-protocols",
    response_model=SessionCognitionProtocolsResponse,
)
def get_session_cognition_protocols(
    session_id: str,
    kg_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return the Cognition protocols of a session, with the metrics of each activated protocol."""
    key = make_cache_key("lite:sessions:cognition_protocols", {"session": session_id})
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: kg_client.get_session_cognition_protocols(session_id=session_id),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{session_id}/conversation", response_model=AgentConversationResponse)
def get_session_conversation(
    session_id: str,
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return the ordered list of agent-level turns (the agent conversation) for a session."""
    key = make_cache_key("lite:sessions:conversation", {"session": session_id})
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_session_conversation(session_id=session_id),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{session_id}/execution-graph", response_model=GraphResponse)
def get_session_execution_graph(
    session_id: str,
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Build an execution graph for a session."""
    key = make_cache_key("lite:sessions:execution_graph", {"session": session_id})
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_session_execution_graph(session_id=session_id),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/{session_id}/timeline", response_model=GraphResponse)
def get_session_timeline(
    session_id: str,
    level: Optional[str] = Query(None),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Build a state-machine timeline graph for a session."""
    key = make_cache_key(
        "lite:sessions:timeline", {"session": session_id, "level": level}
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_session_timeline(
            session_id=session_id, level=level
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )
