#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""FastAPI router for the lite /metrics endpoint.

Starts as a clone of the v1 handler used by the Lite UI, but reads the GraphQLite copy of the
knowledge graph (``GRAPHQLITE_PATH``) instead of Neo4j: fill it with
``POST /graphqlitedb-clone-from-neo4j``.

Endpoints
---------
GET  /metrics/applications/{application_id}/summary
    Category-level metrics summary of an application.
GET  /metrics/sessions/{session_id}
    The stored metrics of a session (optionally only the named ones). ``hops``, ``compute``, ``persist``,
    ``recursive`` and ``use_cache`` of v1 are not parameters here: the copy is read, never computed into or written.
"""

from __future__ import annotations

from typing import Any

import redis as redis_lib
from fastapi import APIRouter, Depends, Query

from scope.api import session_metrics
from scope.api.api_lite.endpoints.helpers import graphqlite_db
from scope.api.api_v1.endpoints.helpers import get_client
from scope.cache import cached, make_cache_key
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.dependencies import get_redis
from scope.models.otel_traces import SessionMetricsResponse

router = APIRouter()


def _client(db: Connector = Depends(graphqlite_db)):  # noqa: B008
    """Resolve a client backed by the GraphQLite copy of the knowledge graph."""
    return get_client(api_client=db)


@router.get("/applications/{application_id}/summary")
def get_metrics_summary(
    application_id: str,
    start_time: str | None = Query(None, description="ISO-8601 start time filter"),
    end_time: str | None = Query(None, description="ISO-8601 end time filter"),
    metrics_client=Depends(_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    key = make_cache_key(
        "lite:metrics:app_summary",
        {"app": application_id, "start": start_time, "end": end_time},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: metrics_client.get_application_metrics_summary(
            application_id=application_id
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )


@router.get("/sessions/{session_id}", response_model=SessionMetricsResponse)
def get_session_metrics(
    session_id: str,
    metric_names: list[str] | None = Query(
        None,
        description="Optional list of metric names to return; repeated or comma-separated",
    ),
    metrics_client=Depends(_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return the session-level metrics stored in the knowledge graph copy."""
    names = session_metrics.normalize_metric_names(metric_names)
    key = make_cache_key(
        "lite:metrics:session", {"session": session_id, "metric_names": names}
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: session_metrics.read(metrics_client, session_id, names),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )
