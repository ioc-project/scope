#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""API lite router — composes the Lite UI sub-routers under ``/api/lite``."""

from __future__ import annotations

from fastapi import APIRouter

from scope.api.api_lite.endpoints import (
    applications,
    graphqlitedb,
    metrics,
    sessions,
    ui,
)
from scope.health import healthz as _healthz

router = APIRouter(prefix="/api/lite", tags=["lite"])


@router.get("/healthz")
def healthz() -> dict:
    """Version-scoped health check."""
    return _healthz()


# ── Include domain sub-routers ────────────────────────────────────────────────

router.include_router(ui.router, prefix="/ui", tags=["ui"])
router.include_router(metrics.router, prefix="/metrics", tags=["metrics"])
router.include_router(sessions.router, prefix="/sessions", tags=["sessions"])
router.include_router(
    applications.router, prefix="/applications", tags=["applications"]
)
router.include_router(graphqlitedb.router, tags=["graphqlitedb"])
