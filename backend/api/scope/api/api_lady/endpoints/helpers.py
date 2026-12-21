#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Dependencies shared by the lady endpoint modules."""

from __future__ import annotations

import logging

from fastapi import HTTPException

from scope.connectors.ladybug import LadybugConnector
from scope.dependencies import get_ladybug_db

logger = logging.getLogger(__name__)


def ladybug_db() -> LadybugConnector:
    """The shared LadybugDB connector the lady endpoints read; 503 when it cannot be opened."""
    try:
        return get_ladybug_db()
    except Exception as exc:
        logger.exception("LadybugDB database unavailable")
        raise HTTPException(
            status_code=503, detail=f"LadybugDB database unavailable: {exc}"
        ) from exc
