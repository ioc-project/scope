#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""API lady router — composes the Lite UI sub-routers under ``/api/lady``."""

from __future__ import annotations

from fastapi import APIRouter

from scope.api.api_lady.endpoints import (
    applications,
    ladybugdb,
    metrics,
    sessions,
    ui,
)
from scope.health import healthz as _healthz

router = APIRouter(prefix="/api/lady", tags=["lady"])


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
router.include_router(ladybugdb.router, tags=["ladybugdb"])
