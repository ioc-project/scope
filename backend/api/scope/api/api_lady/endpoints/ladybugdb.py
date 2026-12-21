#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""FastAPI router for the lady LadybugDB database: a second, file-based copy of the knowledge graph.

Endpoints
---------
POST /ladybugdb-clone-from-neo4j
    Replace the content of the LadybugDB database with a copy of the Neo4j graph.
GET  /ladybugdb-list-sessions
    The session ids present in the LadybugDB database.
POST /ladybugdb-erase
    Drop every table of the LadybugDB database.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from neo4j.exceptions import DriverError, Neo4jError
from pydantic import BaseModel, Field

from scope.api.api_lady.endpoints.helpers import ladybug_db as _ladybug
from scope.connectors.ladybug import LadybugConnector
from scope.dependencies import get_neo4j_db

logger = logging.getLogger(__name__)

router = APIRouter()


class LadybugCloneResponse(BaseModel):
    path: str = Field(description="The LadybugDB database file.")
    nodes: int = Field(description="Nodes copied from Neo4j.")
    edges: int = Field(description="Relationships copied from Neo4j.")
    duration_seconds: float


class LadybugEraseResponse(BaseModel):
    path: str = Field(description="The LadybugDB database file.")
    deleted: dict[str, int] = Field(description="Rows deleted, per table.")


@router.post("/ladybugdb-clone-from-neo4j", response_model=LadybugCloneResponse)
def clone_from_neo4j(
    ladybug_db: LadybugConnector = Depends(_ladybug),  # noqa: B008
    neo4j_db=Depends(get_neo4j_db),  # noqa: B008
) -> LadybugCloneResponse:
    """Replace the content of the LadybugDB database with every node and relationship of Neo4j.

    The copy is built in a separate file and swapped in at the end: if it fails, the LadybugDB
    database keeps its previous content, and reads continue while it runs.
    """
    try:
        result = ladybug_db.clone_from_neo4j(neo4j_db)
    except (Neo4jError, DriverError) as exc:
        logger.exception("Neo4j read failed while cloning into LadybugDB")
        raise HTTPException(
            status_code=503, detail=f"Neo4j unavailable: {exc}"
        ) from exc
    return LadybugCloneResponse(
        path=ladybug_db.path,
        nodes=result.nodes,
        edges=result.edges,
        duration_seconds=result.duration_seconds,
    )


@router.get("/ladybugdb-list-sessions", response_model=list[str])
def list_sessions(
    ladybug_db: LadybugConnector = Depends(_ladybug),  # noqa: B008
) -> list[str]:
    """Return the ``sessionId`` of every ``Session`` node in the LadybugDB database, sorted."""
    return ladybug_db.list_session_ids()


@router.post("/ladybugdb-erase", response_model=LadybugEraseResponse)
def erase(
    ladybug_db: LadybugConnector = Depends(_ladybug),  # noqa: B008
) -> LadybugEraseResponse:
    """Delete the content of the LadybugDB database.

    LadybugDB has a typed schema built from the cloned data, so its tables are dropped as well;
    the next clone recreates them.
    """
    return LadybugEraseResponse(path=ladybug_db.path, deleted=ladybug_db.erase())
