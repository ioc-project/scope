#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Cognitive health arithmetic, report aggregation and cached HTTP contracts."""

from unittest.mock import Mock

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scope.api import scope_error_handler
from scope.api.api_v1.endpoints import metrics
from scope.client import LocalClient
from scope.client.cognitive_health import build_cognitive_health_details
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.core.exceptions import SCOPEError
from scope.dependencies import get_redis
from scope.models.otel_traces import (
    ApplicationItem,
    ApplicationMetricsSummary,
    ApplicationsResponse,
    CognitiveFailure,
    SessionWithCognitionProtocolsItem,
)


@pytest.fixture
def db():
    db = Mock(spec=Connector)
    db.execute.return_value = [
        {
            "sessionId": "old",
            "startTime": 100,
            "agents": ["a", "b"],
            "failures": [
                {"name": "IR-1", "confidence": "low", "reasoning": "low"},
                {"name": "IR-1", "confidence": "medium", "reasoning": "medium"},
                {"code": "DC-4", "confidence": "HIGH", "reasoning": "wrong peer"},
                {"name": "invalid", "confidence": "certain"},
            ],
        },
        {
            "sessionId": "new",
            "startTime": 300,
            "agents": ["a"],
            "failures": [
                {"name": "IR-1", "confidence": "high", "reasoning": "newest evidence"},
            ],
        },
        {
            "sessionId": "middle",
            "startTime": 200,
            "agents": ["a", "b", "c"],
            "failures": [
                {"name": "IR-1", "confidence": "high", "reasoning": "older evidence"},
                {
                    "name": "CC-3",
                    "confidence": "medium",
                    "level": "risk",
                    "reasoning": "conflict",
                },
            ],
        },
        {"sessionId": "healthy", "startTime": 400, "agents": [], "failures": []},
    ]
    return db


@pytest.fixture
def local_client(db):
    return LocalClient(db=db, metrics_provider=Mock())


@pytest.fixture
def http_client(local_client, monkeypatch):
    app = FastAPI()
    app.include_router(metrics.router, prefix="/api/v1/metrics")
    app.add_exception_handler(SCOPEError, scope_error_handler)
    app.dependency_overrides[metrics._client] = lambda: local_client
    redis = fakeredis.FakeRedis(decode_responses=True)
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(settings, "CACHE_ENABLED", True)
    with TestClient(app) as client:
        yield client


PATH = "/api/v1/metrics/applications/trip-planner/cognitive-health"


def test_summary_and_details_shapes_scores_and_real_patterns(http_client):
    summary = http_client.get(PATH)
    details = http_client.get(PATH + "/details")
    assert summary.status_code == details.status_code == 200
    data = details.json()
    assert set(summary.json()) == {"applicationName", "score", "description"}
    assert summary.json() == {key: data[key] for key in summary.json()}
    assert set(data) == {
        "applicationName",
        "score",
        "description",
        "status",
        "detectedFailurePatterns",
        "totalFailurePatterns",
        "failurePatterns",
    }
    assert (
        data["score"],
        data["status"],
        data["detectedFailurePatterns"],
        data["totalFailurePatterns"],
    ) == (25, "Critical", 3, 19)
    assert "3 of 4 sessions" in data["description"]
    patterns = data["failurePatterns"]
    assert [p["code"] for p in patterns] == ["IR-1", "DC-4", "CC-3"]
    assert set(patterns[0]) == {
        "code",
        "confidence",
        "agentsInvolved",
        "totalAlerts",
        "impactedSessionCount",
        "whyItHappened",
        "protocolResponse",
    }
    assert patterns[0] == {
        **patterns[0],
        "confidence": "high",
        "agentsInvolved": 1,
        "totalAlerts": 3,
        "impactedSessionCount": 3,
        "whyItHappened": "newest evidence",
    }
    assert patterns[0]["protocolResponse"]["protocol"] == "ACCORD"
    assert patterns[0]["protocolResponse"]["title"] == "Lock the shared request"
    assert patterns[1]["agentsInvolved"] == 2
    assert patterns[2]["agentsInvolved"] == 3


@pytest.mark.parametrize(
    ("failures", "score", "status"),
    [
        ([], 0, "No data"),
        ([[]], 100, "Healthy"),
        ([["high"], ["high"]], 0, "Critical"),
        ([["medium", "low"], []], 67, "Fair"),
        ([["low"]], 67, "Fair"),
        ([["medium"]], 33, "Critical"),
        ([["high"]] * 2 + [[]] * 8, 80, "Healthy"),
        ([["high"]] * 2 + [[]] * 3, 60, "Fair"),
        ([["high"]] * 3 + [[]] * 2, 40, "Weak"),
        ([["high"]] * 3 + [[]] * 5, 63, "Fair"),
    ],
)
def test_score_weights_one_worst_failure_per_session_and_matches_ui_rounding(
    failures, score, status
):
    sessions = [
        SessionWithCognitionProtocolsItem(
            sessionId=str(i),
            timestamp=str(i),
            cognitiveFailures=[
                CognitiveFailure(name=f"IR-{j}", confidence=confidence, level="risk")
                for j, confidence in enumerate(confidences)
            ],
        )
        for i, confidences in enumerate(failures)
    ]
    details = build_cognitive_health_details("app", sessions)
    assert (details.score, details.status) == (score, status)
    if not sessions:
        assert details.failurePatterns == []
        assert details.description == "There are no sessions in this period."
    elif all(not s.cognitiveFailures for s in sessions):
        assert "No cognitive failure was detected" in details.description


def test_unknown_patterns_are_visible_without_invented_protocol_guidance(
    http_client, db
):
    db.execute.return_value = [
        {
            "sessionId": "s1",
            "startTime": 1,
            "agents": [],
            "failures": [
                {"code": "ZZ-9", "confidence": "high", "reasoning": "Reported failure"},
            ],
        }
    ]
    pattern = http_client.get(PATH + "/details").json()["failurePatterns"][0]
    assert pattern["code"] == "ZZ-9"
    assert pattern["whyItHappened"] == "Reported failure"
    assert pattern["protocolResponse"] == {
        "protocol": "NONE",
        "title": "No protocol guidance configured",
        "description": "No Cognition protocol guidance is configured for ZZ-9.",
    }


def test_cache_isolates_summary_details_apps_and_ranges_and_preserves_epoch_zero(
    http_client, db
):
    params = {"start_time": 0, "end_time": 400}
    for suffix in ("", "/details"):
        first = http_client.get(PATH + suffix, params=params)
        assert http_client.get(PATH + suffix, params=params).json() == first.json()
    assert db.execute.call_count == 2
    assert db.execute.call_args.args[1] == {
        "application_id": "trip-planner",
        "start_time": 0,
        "end_time": 400,
    }
    assert http_client.get(PATH, params={"start_time": 200}).status_code == 200
    assert http_client.get(PATH.replace("trip-planner", "other")).status_code == 200
    assert db.execute.call_count == 4
    assert db.execute.call_args.args[1] == {
        "application_id": "other",
        "start_time": None,
        "end_time": None,
    }


@pytest.mark.parametrize("suffix", ["", "/details"])
@pytest.mark.parametrize(
    "params",
    [
        {"start_time": "invalid"},
        {"end_time": "invalid"},
        {"start_time": 2, "end_time": 1},
    ],
)
def test_invalid_ranges_are_reported_before_database_access(
    http_client, db, suffix, params
):
    assert http_client.get(PATH + suffix, params=params).status_code == 422
    db.execute.assert_not_called()


@pytest.mark.parametrize("suffix", ["", "/details"])
def test_database_failure_is_not_an_empty_healthy_response_or_cached(
    http_client, db, suffix
):
    db.execute.side_effect = RuntimeError("unavailable")
    response = http_client.get(PATH + suffix)
    assert response.status_code == 500
    assert response.json() == {
        "detail": "Failed to get cognitive health for 'trip-planner': unavailable"
    }
    db.execute.side_effect = None
    db.execute.return_value = []
    empty = http_client.get(PATH + suffix)
    assert empty.status_code == 200
    assert empty.json()["score"] == 0
    assert db.execute.call_count == 2


def test_applications_overview_uses_the_same_cognitive_health_source(
    local_client, monkeypatch
):
    monkeypatch.setattr(
        local_client,
        "get_applications",
        Mock(
            return_value=ApplicationsResponse(
                applications=[ApplicationItem(applicationName="trip-planner")]
            )
        ),
    )
    monkeypatch.setattr(
        local_client, "get_applications_with_stateful_eval", Mock(return_value=[])
    )
    monkeypatch.setattr(
        local_client,
        "get_application_metrics_summary",
        Mock(
            return_value=ApplicationMetricsSummary(
                quality=[{"metric_name": "Groundedness", "values": [[100, 0.6]]}],
                performance=[
                    {"metric_name": "WorkflowEfficiency", "values": [[100, 1]]}
                ],
            )
        ),
    )
    health = local_client.get_application_cognitive_health(
        application_id="trip-planner"
    )
    overview = local_client.get_applications_overview().applications[0]
    assert health.score == 25
    assert overview.healthScore == 62
