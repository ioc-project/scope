#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The explanation of the benefits of the protocols, read from a copy of the knowledge graph.

SCOPE Lite serves ``/applications/{id}/protocol-benefits`` itself, on Neo4j (``scope_lite.ui``): the page shows whether
Claude may be used, the stored explanation, and how many sessions arrived after it was written. The lite and lady APIs
answer the same request from their copy of the graph, with the code SCOPE Lite runs (``scope_lite.explain``), so the
answer is the one SCOPE Lite gives. Without ``scope_lite`` installed, the answer is that Claude is not available.

The explanation is only read here. Claude writes it into Neo4j, from SCOPE Lite, and a clone brings it to the copy.
"""

from __future__ import annotations

from importlib.util import find_spec
from typing import Any, NoReturn

from fastapi import HTTPException

from scope.api.api_v1.endpoints.helpers import get_client
from scope.connectors.base import Connector
from scope.providers import SCOPECognitionProtocolReportProvider

UNAVAILABLE = (
    "Claude is not available in this API: the explanation of the benefits of the protocols is written by SCOPE "
    "Lite (the scope_lite package, which is not installed here), on Neo4j."
)
WRITE_UNSUPPORTED = (
    "This API serves a read-only copy of the knowledge graph, which every clone from Neo4j replaces, so it cannot "
    "store the explanation. Ask SCOPE Lite (on Neo4j) to write it, then clone again."
)


def current(
    db: Connector, application_id: str, *, start_time: str = "", end_time: str = ""
) -> dict[str, Any]:
    """Whether Claude may be used (and if not, why), the stored explanation of the application, and the number
    of sessions in the time range that arrived after it was written."""
    if find_spec("scope_lite") is None:
        return {
            "enabled": False,
            "reason": UNAVAILABLE,
            "explanation": None,
            "newSessions": 0,
        }
    from scope_lite import explain
    from scope_lite.config import LiteConfig

    return explain.current(
        LiteConfig.from_env(),
        get_client(api_client=db),
        SCOPECognitionProtocolReportProvider(db=db),
        application_id,
        start_time=start_time,
        end_time=end_time,
    )


def refuse_to_write() -> NoReturn:
    """Answer the request to write the explanation, which a read-only copy cannot serve: 409 when Claude may not be
    used (as SCOPE Lite answers), 501 otherwise."""
    if find_spec("scope_lite") is None:
        raise HTTPException(status_code=501, detail=UNAVAILABLE)
    from scope_lite import explain
    from scope_lite.config import LiteConfig

    state = explain.status(LiteConfig.from_env())
    if not state["enabled"]:
        raise HTTPException(status_code=409, detail=state["reason"])
    raise HTTPException(status_code=501, detail=WRITE_UNSUPPORTED)
