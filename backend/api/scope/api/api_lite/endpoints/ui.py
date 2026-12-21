#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""FastAPI router for the lite /ui endpoint.

Starts as a clone of the v1 handler used by the Lite UI, but reads the GraphQLite copy of the
knowledge graph (``GRAPHQLITE_PATH``) instead of Neo4j: fill it with
``POST /graphqlitedb-clone-from-neo4j``.

Endpoints
---------
GET  /ui/applications
    The MAS applications from the knowledge graph that have sessions in range.
"""

from __future__ import annotations

from typing import Any

import redis as redis_lib
from fastapi import APIRouter, Depends, Query

from scope.api.api_lite.endpoints.helpers import graphqlite_db
from scope.api.api_v1.endpoints.helpers import get_client
from scope.cache import cached, make_cache_key
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.dependencies import get_redis
from scope.models.otel_traces import ApplicationsResponse

router = APIRouter()


def _kg_client(db: Connector = Depends(graphqlite_db)):  # noqa: B008
    """Resolve a client backed by the GraphQLite copy of the knowledge graph."""
    return get_client(api_client=db)


@router.get("/applications", response_model=ApplicationsResponse)
def get_applications(
    start_time: str = Query(""),
    end_time: str = Query(""),
    limit: int = Query(50),
    offset: int = Query(0),
    ui_client=Depends(_kg_client),  # noqa: B008
    redis_client: redis_lib.Redis = Depends(get_redis),  # noqa: B008
) -> Any:
    """Return the MAS applications from the KG that have sessions in range (cached)."""
    key = make_cache_key(
        "lite:ui:applications",
        {"start": start_time, "end": end_time, "limit": limit, "offset": offset},
    )
    return cached(
        redis_client=redis_client,
        key=key,
        fetch=lambda: ui_client.get_applications(
            start_time=start_time or None,
            end_time=end_time or None,
            limit=limit,
            offset=offset,
        ),
        ttl=settings.CACHE_TTL_SECONDS,
        enabled=settings.CACHE_ENABLED,
    )
