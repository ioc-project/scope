#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Session summary HTTP contract and client mapping without external services."""

from unittest.mock import Mock

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scope.api import scope_error_handler
from scope.api.api_v1.endpoints import applications
from scope.client import LocalClient
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.core.exceptions import SCOPEError
from scope.dependencies import get_redis


@pytest.fixture
def db():
    connector = Mock(spec=Connector)
    connector.execute.return_value = [
        {
            "sessionId": "s1",
            "startTime": 100.5,
            "cost": 0.125,
            "duration": 2500.5,
            "tokens": 123,
            "agents": ["planner", None],
            "llms": ["model", None],
            "detections": 2,
            "risks": 1,
            "sessionMetrics": [
                {"name": "Groundedness", "result": 0.85},
                {"name": "AnswerRelevancy", "result": 0.92},
                {"name": "CyclesCount", "result": 2.0},
            ],
            "cognitionProtocolReports": [
                {
                    "protocolsEnabled": ["accord", "L9-CONCORD"],
                    "protocolsActivated": ["accord"],
                }
            ],
        },
        {
            "sessionId": "s2",
            "startTime": 99,
            "cost": None,
            "duration": None,
            "tokens": None,
            "agents": None,
            "llms": None,
            "detections": 0,
            "risks": 0,
            "sessionMetrics": [],
        },
    ]
    return connector


@pytest.fixture
def http_client(db, monkeypatch):
    client = LocalClient(db=db, metrics_provider=Mock())
    app = FastAPI()
    app.include_router(applications.router, prefix="/api/v1/applications")
    app.add_exception_handler(SCOPEError, scope_error_handler)
    app.dependency_overrides[applications._kg_client] = lambda: client
    redis = fakeredis.FakeRedis(decode_responses=True)
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(settings, "CACHE_ENABLED", True)
    with TestClient(app) as http:
        yield http


PATH = "/api/v1/applications/trip-planner/sessions-summary"


def test_summary_returns_only_table_fields_and_real_protocol_statuses(http_client, db):
    response = http_client.get(
        PATH, params={"start_time": 0, "end_time": 200, "failure_code": "IR-1"}
    )
    assert response.status_code == 200
    assert response.json() == [
        {
            "sessionId": "s1",
            "timestamp": "100.5",
            "cost": 0.125,
            "duration": 2500.5,
            "tokens": 123,
            "agents": ["planner", None],
            "llms": ["model", None],
            "detections": 2,
            "risks": 1,
            "metrics": {
                "Groundedness": 0.85,
                "AnswerRelevancy": 0.92,
                "CyclesCount": 2.0,
            },
            "cognitionProtocols": [
                {"protocol": "L9-ACCORD", "enabled": True, "activated": True},
                {"protocol": "L9-CONCORD", "enabled": True, "activated": False},
            ],
        },
        {
            "sessionId": "s2",
            "timestamp": "99",
            "cost": 0.0,
            "duration": 0.0,
            "tokens": 0,
            "agents": None,
            "llms": None,
            "detections": 0,
            "risks": 0,
            "metrics": {},
            "cognitionProtocols": [],
        },
    ]
    assert db.execute.call_args.args[1] == {
        "application_id": "trip-planner",
        "start_time": 0,
        "end_time": 200,
        "failure_code": "IR-1",
        "session_id": None,
    }


def test_summary_is_unpaged_and_does_not_invent_date_bounds(http_client, db):
    row = db.execute.return_value[0]
    db.execute.return_value = [{**row, "sessionId": f"s{i}"} for i in range(125)]
    response = http_client.get(PATH)
    assert response.status_code == 200
    assert len(response.json()) == 125
    assert db.execute.call_args.args[1] == {
        "application_id": "trip-planner",
        "start_time": None,
        "end_time": None,
        "failure_code": None,
        "session_id": None,
    }


def test_cache_separates_failure_codes_ranges_and_applications(http_client, db):
    filtered = {"start_time": 0, "end_time": 200, "failure_code": "IR-1"}
    first = http_client.get(PATH, params=filtered)
    assert http_client.get(PATH, params=filtered).json() == first.json()
    assert db.execute.call_count == 1
    assert http_client.get(PATH).status_code == 200
    assert (
        http_client.get(PATH, params={**filtered, "failure_code": "CC-3"}).status_code
        == 200
    )
    assert (
        http_client.get(PATH, params={**filtered, "end_time": 300}).status_code == 200
    )
    assert (
        http_client.get(
            PATH.replace("trip-planner", "other"), params=filtered
        ).status_code
        == 200
    )
    assert db.execute.call_count == 5


@pytest.mark.parametrize(
    "params",
    [
        {"start_time": 200, "end_time": 100},
        {"start_time": "invalid"},
        {"end_time": "invalid"},
        {"failure_code": ""},
    ],
)
def test_invalid_filters_are_reported_before_querying(http_client, db, params):
    assert http_client.get(PATH, params=params).status_code == 422
    db.execute.assert_not_called()


def test_database_errors_surface_and_are_not_cached(http_client, db):
    db.execute.side_effect = RuntimeError("database unavailable")
    response = http_client.get(PATH)
    assert response.status_code == 500
    assert response.json() == {
        "detail": "Failed to get session summaries for 'trip-planner': database unavailable"
    }
    db.execute.side_effect = None
    db.execute.return_value = []
    assert http_client.get(PATH).json() == []
    assert db.execute.call_count == 2


def test_session_id_parameter_is_passed_to_query(http_client, db):
    response = http_client.get(PATH, params={"session_id": "my-session-123"})
    assert response.status_code == 200
    assert db.execute.call_args.args[1] == {
        "application_id": "trip-planner",
        "start_time": None,
        "end_time": None,
        "failure_code": None,
        "session_id": "my-session-123",
    }


@pytest.mark.parametrize(
    ("reports", "executions", "expected"),
    [
        ([], [], []),
        (
            [
                {
                    "reportedAt": "2026-01-02",
                    "protocolsEnabled": ["accord"],
                    "protocolsActivated": [],
                },
                {
                    "reportedAt": "2026-01-01",
                    "protocolsEnabled": ["concord"],
                    "protocolsActivated": ["concord"],
                },
            ],
            [],
            [{"protocol": "L9-ACCORD", "enabled": True, "activated": False}],
        ),
        (
            [],
            [{"report": {"protocol": "COGNITION_CONCORD"}}],
            [{"protocol": "L9-CONCORD", "enabled": True, "activated": True}],
        ),
    ],
)
def test_latest_protocol_report_and_execution_evidence(
    http_client, db, reports, executions, expected
):
    db.execute.return_value = [
        {
            **db.execute.return_value[0],
            "cognitionProtocolReports": reports,
            "executionReports": executions,
        }
    ]
    assert http_client.get(PATH).json()[0]["cognitionProtocols"] == expected
