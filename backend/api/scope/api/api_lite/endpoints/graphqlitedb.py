#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""FastAPI router for the lite GraphQLite database: a second, file-based copy of the knowledge graph.

Endpoints
---------
POST /graphqlitedb-clone-from-neo4j
    Replace the content of the GraphQLite database with a copy of the Neo4j graph.
GET  /graphqlitedb-list-sessions
    The session ids present in the GraphQLite database.
POST /graphqlitedb-erase
    Delete the content of every table of the GraphQLite database.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from neo4j.exceptions import DriverError, Neo4jError
from pydantic import BaseModel, Field

from scope.connectors.graphqlite import GraphQLiteConnector
from scope.dependencies import get_graphqlite_db, get_neo4j_db

logger = logging.getLogger(__name__)

router = APIRouter()


class GraphQLiteCloneResponse(BaseModel):
    path: str = Field(description="The GraphQLite database file.")
    nodes: int = Field(description="Nodes copied from Neo4j.")
    edges: int = Field(description="Relationships copied from Neo4j.")
    duration_seconds: float


class GraphQLiteEraseResponse(BaseModel):
    path: str = Field(description="The GraphQLite database file.")
    deleted: dict[str, int] = Field(description="Rows deleted, per table.")


def _graphqlite() -> GraphQLiteConnector:
    try:
        return get_graphqlite_db()
    except Exception as exc:
        logger.exception("GraphQLite database unavailable")
        raise HTTPException(
            status_code=503, detail=f"GraphQLite database unavailable: {exc}"
        ) from exc


@router.post("/graphqlitedb-clone-from-neo4j", response_model=GraphQLiteCloneResponse)
def clone_from_neo4j(
    graphqlite_db: GraphQLiteConnector = Depends(_graphqlite),  # noqa: B008
    neo4j_db=Depends(get_neo4j_db),  # noqa: B008
) -> GraphQLiteCloneResponse:
    """Replace the content of the GraphQLite database with every node and relationship of Neo4j.

    The copy runs in one transaction: if it fails, the GraphQLite database keeps its previous content.
    """
    try:
        result = graphqlite_db.clone_from_neo4j(neo4j_db)
    except (Neo4jError, DriverError) as exc:
        logger.exception("Neo4j read failed while cloning into GraphQLite")
        raise HTTPException(
            status_code=503, detail=f"Neo4j unavailable: {exc}"
        ) from exc
    return GraphQLiteCloneResponse(
        path=graphqlite_db.path,
        nodes=result.nodes,
        edges=result.edges,
        duration_seconds=result.duration_seconds,
    )


@router.get("/graphqlitedb-list-sessions", response_model=list[str])
def list_sessions(
    graphqlite_db: GraphQLiteConnector = Depends(_graphqlite),  # noqa: B008
) -> list[str]:
    """Return the ``sessionId`` of every ``Session`` node in the GraphQLite database, sorted."""
    return graphqlite_db.list_session_ids()


@router.post("/graphqlitedb-erase", response_model=GraphQLiteEraseResponse)
def erase(
    graphqlite_db: GraphQLiteConnector = Depends(_graphqlite),  # noqa: B008
) -> GraphQLiteEraseResponse:
    """Delete the content of every table of the GraphQLite database (the tables themselves are kept)."""
    return GraphQLiteEraseResponse(
        path=graphqlite_db.path, deleted=graphqlite_db.erase()
    )
