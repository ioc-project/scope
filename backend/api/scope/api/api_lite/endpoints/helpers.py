#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Dependencies shared by the lite endpoint modules."""

from __future__ import annotations

import logging

from fastapi import HTTPException

from scope.connectors.graphqlite import GraphQLiteConnector
from scope.dependencies import get_graphqlite_db

logger = logging.getLogger(__name__)


def graphqlite_db() -> GraphQLiteConnector:
    """The shared GraphQLite connector the lite endpoints read; 503 when it cannot be opened."""
    try:
        return get_graphqlite_db()
    except Exception as exc:
        logger.exception("GraphQLite database unavailable")
        raise HTTPException(
            status_code=503, detail=f"GraphQLite database unavailable: {exc}"
        ) from exc
