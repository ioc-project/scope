#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""FastAPI router for the lite /metrics endpoint.

Starts as a clone of the v1 handler used by the Lite UI.

Endpoints
---------
GET  /metrics/applications/{application_id}/summary
    Category-level metrics summary of an application.
"""

from __future__ import annotations

from typing import Any

import redis as redis_lib
from fastapi import APIRouter, Depends, Query

from scope.api.api_v1.endpoints.helpers import get_client

# Reuse the v1 metrics provider wiring (a process-wide Neo4j-backed singleton).
from scope.api.api_v1.endpoints.metrics import _require_provider
from scope.cache import cached, make_cache_key
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.dependencies import get_neo4j_db, get_redis

router = APIRouter()


def _client(db: Connector = Depends(get_neo4j_db)):  # noqa: B008
    """Resolve a Neo4j-backed client with the active metrics provider."""
    return get_client(api_client=db, metrics_provider=_require_provider())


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
