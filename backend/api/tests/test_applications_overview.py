# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Applications overview aggregation and HTTP contract, without external services."""

from unittest.mock import Mock

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scope.api import scope_error_handler
from scope.api.api_v1.endpoints import ui
from scope.client import LocalClient
from scope.client.applications_overview import build_application_overview
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.core.exceptions import DatabaseError, SCOPEError
from scope.dependencies import get_redis
from scope.models.otel_traces import (
    ApplicationItem,
    ApplicationMetricsSummary,
    ApplicationsResponse,
    SessionsWithCognitionProtocolsResponse,
    SingleValueData,
)


@pytest.fixture
def overview_client(monkeypatch):
    client = LocalClient(db=Mock(spec=Connector), metrics_provider=Mock())
    applications = ApplicationsResponse(
        applications=[
            ApplicationItem(
                applicationName="trip-planner",
                displayName="Trip Planner",
                version=3,
                description="Plans trips",
                cost=1500,
                costDollars=0.15,
                timestamp="100",
                agents=["planner"],
                llms=["model"],
                overallPerformance=SingleValueData(value=42, unit="PERCENTAGE"),
            ),
            ApplicationItem(
                applicationName="empty",
                overallPerformance=SingleValueData(value=0, unit="PERCENTAGE"),
            ),
        ]
    )
    summary = ApplicationMetricsSummary(
        quality=[
            {"metric_name": "Groundedness", "values": [[100, 0.4], [200, 0.8]]},
            {"metric_name": "AnswerRelevancy", "values": [[100, 0.9]]},
            {"metric_name": "ResponseCompleteness", "values": []},
        ],
        performance=[
            {"metric_name": "LLMErrorRate", "values": [[100, 0.1], [200, 0.3]]},
            {"metric_name": "ToolErrorRate", "values": [[100, 0.2]]},
            {"metric_name": "WorkflowEfficiency", "values": [[100, 0.4], [200, 0.8]]},
            {"metric_name": "CyclesCount", "values": [[100, 1], [200, 3]]},
        ],
    )
    sessions = SessionsWithCognitionProtocolsResponse(
        sessions=[
            {
                "sessionId": "a",
                "timestamp": "100",
                "cognitiveFailures": [
                    {"name": "IE-1", "confidence": "high"},
                    {"name": "DC-4", "confidence": "medium"},
                ],
            },
            {
                "sessionId": "b",
                "timestamp": "100",
                "cognitiveFailures": [
                    {"name": "IE-1", "confidence": "low"},
                ],
            },
            {
                "sessionId": "c",
                "timestamp": "100",
                "cognitiveFailures": [
                    {"name": "IE-1", "confidence": "medium", "level": "risk"},
                ],
            },
            {"sessionId": "d", "timestamp": "100"},
        ]
    )
    methods = {
        "get_applications": Mock(return_value=applications),
        "get_applications_with_stateful_eval": Mock(
            return_value=[
                {"applicationName": "trip-planner", "totalFatal": 7, "totalMinor": 11},
                {
                    "applicationName": "not-in-page",
                    "totalFatal": 100,
                    "totalMinor": 200,
                },
            ]
        ),
        "get_application_metrics_summary": Mock(
            side_effect=lambda application_id: (
                summary
                if application_id == "trip-planner"
                else ApplicationMetricsSummary()
            )
        ),
        "get_application_sessions_with_cognition_protocols": Mock(
            side_effect=lambda **kwargs: (
                sessions
                if kwargs["application_id"] == "trip-planner"
                else SessionsWithCognitionProtocolsResponse()
            )
        ),
    }
    for name, method in methods.items():
        monkeypatch.setattr(client, name, method)
    return client, methods


def test_overview_preserves_fields_and_uses_real_counts_and_gauge_scores(
    overview_client,
):
    client, methods = overview_client
    result = client.get_applications_overview(
        start_time=100, end_time=200, limit=2, offset=3
    )
    originals = methods["get_applications"].return_value.applications

    assert [app.applicationName for app in result.applications] == [
        "trip-planner",
        "empty",
    ]
    for original, overview in zip(originals, result.applications, strict=True):
        assert (
            overview.model_dump(exclude={"detections", "risks", "healthScore"})
            == original.model_dump()
        )
    trip, empty = result.applications
    # Quality: 50; performance: 63; cognitive health: 50 (each session weighs once).
    assert (trip.detections, trip.risks, trip.healthScore) == (7, 11, 54)
    assert (empty.detections, empty.risks, empty.healthScore) == (0, 0, 0)
    methods["get_applications"].assert_called_once_with(
        start_time="100", end_time="200", limit=2, offset=3
    )
    methods["get_applications_with_stateful_eval"].assert_called_once_with(
        start_time=100, end_time=200
    )
    assert methods["get_application_metrics_summary"].call_count == 2
    assert methods["get_application_sessions_with_cognition_protocols"].call_args_list[
        0
    ].kwargs == {
        "application_id": "trip-planner",
        "start_time": "100",
        "end_time": "200",
    }


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        # Preserve the UI's floating-point behavior: 54.49999999999999 rounds down.
        (
            {
                "quality": [{"metric_name": "Groundedness", "values": [[100, 0.125]]}],
                "performance": [
                    {"metric_name": "LLMErrorRate", "values": [[100, 1]]},
                    {"metric_name": "ToolErrorRate", "values": [[100, 0.4]]},
                    {"metric_name": "WorkflowEfficiency", "values": [[100, 0.58]]},
                    {"metric_name": "CyclesCount", "values": [[100, 0]]},
                ],
            },
            22,
        ),
        # Round each gauge like Math.round: 37.5 -> 38 and 62.5 -> 63, then average.
        (
            {
                "quality": [{"metric_name": "Groundedness", "values": [[100, 0.375]]}],
                "performance": [{"metric_name": "CyclesCount", "values": [[100, 1]]}],
            },
            34,
        ),
        # Missing performance metrics use the same zero averages as the UI: 62.5 -> 63.
        ({"performance": [{"metric_name": "CyclesCount", "values": [[100, 1]]}]}, 21),
        ({}, 0),
    ],
)
def test_empty_and_partial_metrics_and_half_up_rounding(summary, expected):
    overview = build_application_overview(
        ApplicationItem(applicationName="app"),
        ApplicationMetricsSummary.model_validate(summary),
        [],
        detections=0,
        risks=0,
    )
    assert overview.healthScore == expected


def test_empty_application_page_does_not_query_metrics_or_counts(overview_client):
    client, methods = overview_client
    methods["get_applications"].return_value = ApplicationsResponse(applications=[])
    assert client.get_applications_overview().applications == []
    methods["get_applications_with_stateful_eval"].assert_not_called()
    methods["get_application_metrics_summary"].assert_not_called()
    methods["get_application_sessions_with_cognition_protocols"].assert_not_called()


@pytest.fixture
def http_client(overview_client, monkeypatch):
    client, _ = overview_client
    app = FastAPI()
    app.include_router(ui.router, prefix="/api/v1/ui")
    app.add_exception_handler(SCOPEError, scope_error_handler)
    app.dependency_overrides[ui._kg_client] = lambda: client
    redis = fakeredis.FakeRedis(decode_responses=True)
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(settings, "CACHE_ENABLED", True)
    with TestClient(app) as http:
        yield http


def test_http_overview_contract_cache_and_unchanged_legacy_endpoint(
    http_client, overview_client
):
    _, methods = overview_client
    params = {"start_time": 100, "end_time": 200, "limit": 2, "offset": 3}
    path = "/api/v1/ui/applications-overview"
    first = http_client.get(path, params=params)
    second = http_client.get(path, params=params)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["applications"][0]["healthScore"] == 54
    methods["get_applications"].assert_called_once_with(
        start_time="100", end_time="200", limit=2, offset=3
    )
    legacy = http_client.get("/api/v1/ui/applications", params=params)
    assert legacy.status_code == 200
    assert legacy.json() == methods["get_applications"].return_value.model_dump()
    different_page = http_client.get(path, params={**params, "offset": 4})
    assert different_page.status_code == 200
    assert methods["get_applications_with_stateful_eval"].call_count == 2


def test_database_failure_is_not_replaced_with_mock_scores(
    http_client, overview_client
):
    _, methods = overview_client
    methods["get_application_metrics_summary"].side_effect = DatabaseError(
        "metrics unavailable"
    )
    response = http_client.get("/api/v1/ui/applications-overview")
    assert response.status_code == 500
    assert response.json() == {"detail": "metrics unavailable"}


@pytest.mark.parametrize(
    "params",
    [
        {"start_time": "not-a-time"},
        {"start_time": 200, "end_time": 100},
        {"offset": -1},
        {"limit": -1},
    ],
)
def test_invalid_filters_are_reported(http_client, overview_client, params):
    _, methods = overview_client
    assert (
        http_client.get("/api/v1/ui/applications-overview", params=params).status_code
        == 422
    )
    methods["get_applications"].assert_not_called()
