#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Unit tests for the Cognition protocols client logic."""

from unittest.mock import Mock

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scope.api import scope_error_handler
from scope.api.api_v1.endpoints import metrics
from scope.client import LocalClient
from scope.client.cognition_protocols import (
    _build_metric,
    _get_application_sessions_with_cognition_protocols,
    _get_session_cognition_protocols,
)
from scope.connectors.base import Connector
from scope.core.config import settings
from scope.core.exceptions import NotFoundError, SCOPEError
from scope.dependencies import get_redis
from scope.query_builders.types import Dialect


class _StubDB:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, query, params=None):
        return self.rows


COGNITION_PROTOCOL_REPORT = {
    "protocolsEnabled": ["accord", "concord"],
    "protocolsActivated": ["accord"],
    "reportedAt": "2026-10-18T18:41:59Z",
}
ACCORD_REPORT = {
    "report": {
        "protocol": "accord",
        "enabledEvidence": "system_prompt",
        "agentsEnabled": ["a", "b"],
        "agentsActivated": ["a"],
        "skillsEnabled": [],
        "reportedAt": "2026-10-18T18:42:23Z",
    },
    "metrics": [
        {
            "name": "AccordConverged",
            "result": 1.0,
            "reasoning": "",
            "provider": "Accord",
        },
        {
            "name": "AccordLockedTerms",
            "result": 4.0,
            "reasoning": '[{"term": "x", "locked": true}]',
        },
        {"name": "AccordLockRecall", "result": 0.0, "reasoning": "threshold 0.72"},
        {"name": "SomethingNew", "result": 3},
        {"result": 1},
    ],
}


def test_session_cognition_protocols_mapping():
    db = _StubDB(
        [
            {
                "found": True,
                "cognitionProtocolReports": [COGNITION_PROTOCOL_REPORT],
                "executionReports": [ACCORD_REPORT],
            }
        ]
    )
    resp = _get_session_cognition_protocols(db, Dialect.NEO4J, session_id="s1")

    assert resp.sessionId == "s1"
    assert [(p["protocol"], p["enabled"], p["activated"]) for p in resp.protocols] == [
        ("ACCORD", True, True),
        ("CONCORD", True, False),
    ]
    accord, concord = resp.protocols
    assert accord["agentsActivated"] == ["a"]
    assert accord["enabledEvidence"] == "system_prompt"
    assert "skillsEnabled" not in accord  # empty lists are left out
    assert "metrics" not in concord  # not activated: no execution report

    by_name = {m["name"]: m for m in accord["metrics"]}
    assert len(by_name) == 4  # the nameless metric is dropped
    assert by_name["AccordConverged"]["section"] == "convergence"
    assert by_name["AccordConverged"]["value"] == 1.0
    assert "reasoning" not in by_name["AccordConverged"]  # empty
    assert by_name["AccordLockedTerms"]["details"] == [{"term": "x", "locked": True}]
    assert by_name["AccordLockRecall"]["value"] == 0.0  # zero is a value, not "no data"
    assert by_name["AccordLockRecall"]["reasoning"] == "threshold 0.72"
    assert by_name["SomethingNew"]["section"] == "other"
    assert (
        _build_metric({"name": "AccordGlossaryUptake", "result": 1.0})["section"]
        == "benefits"
    )
    assert (
        _build_metric({"name": "AccordGlossaryInfluence", "result": 0.5})["section"]
        == "benefits"
    )


def test_session_cognition_protocols_execution_report_without_cognition_protocol_report():
    db = _StubDB(
        [
            {
                "found": True,
                "cognitionProtocolReports": [],
                "executionReports": [ACCORD_REPORT],
            }
        ]
    )
    resp = _get_session_cognition_protocols(db, Dialect.NEO4J, session_id="s1")

    assert [(p["protocol"], p["enabled"], p["activated"]) for p in resp.protocols] == [
        ("ACCORD", True, True)
    ]


def test_session_cognition_protocols_no_reports():
    db = _StubDB(
        [{"found": True, "cognitionProtocolReports": [], "executionReports": []}]
    )
    assert (
        _get_session_cognition_protocols(db, Dialect.NEO4J, session_id="s1").protocols
        == []
    )


def test_session_cognition_protocols_unknown_session():
    with pytest.raises(NotFoundError):
        _get_session_cognition_protocols(
            _StubDB(
                [
                    {
                        "found": False,
                        "cognitionProtocolReports": [],
                        "executionReports": [],
                    }
                ]
            ),
            Dialect.NEO4J,
            session_id="x",
        )


def test_sessions_with_cognition_protocols_status():
    row = {
        "sessionId": "s1",
        "startTime": 1790938228.5,
        "sessionMetrics": [],
        "failures": [],
        "cognitionProtocolReports": [COGNITION_PROTOCOL_REPORT],
    }
    empty = {**row, "sessionId": "s2", "cognitionProtocolReports": []}
    resp = _get_application_sessions_with_cognition_protocols(
        _StubDB([row, empty]), Dialect.NEO4J, application_id="app"
    )

    s1, s2 = resp.sessions
    assert [(p.protocol, p.enabled, p.activated) for p in s1.cognitionProtocols] == [
        ("ACCORD", True, True),
        ("CONCORD", True, False),
    ]
    assert s2.cognitionProtocols == []


def test_build_metric_splits_text_and_json_reasoning():
    fair = _build_metric(
        {
            "name": "ConcordScoreFair",
            "result": 1.0,
            "reasoning": 'FAIR; {"a": {"checked": 3}}',
        }
    )
    assert fair["section"] == "benefits"
    assert fair["reasoning"] == "FAIR"
    assert fair["details"] == {"a": {"checked": 3}}

    only_json = _build_metric(
        {"name": "ConcordRounds", "result": 1, "reasoning": '{"budget": 8}'}
    )
    assert only_json["details"] == {"budget": 8}
    assert "reasoning" not in only_json

    # A ``; `` that is not followed by JSON keeps the text whole.
    text = _build_metric({"name": "X", "result": 1, "reasoning": "a; b"})
    assert text["reasoning"] == "a; b"
    assert "details" not in text


# ── Application-level protocol impact ─────────────────────────────────────────


def _impact(rows, **kwargs):
    from scope.client.cognition_protocols import _get_application_protocol_impact

    return _get_application_protocol_impact(
        _StubDB(rows), Dialect.CLICKHOUSE, application_id="app", **kwargs
    )


def test_protocol_impact_is_the_mean_over_the_sessions():
    resp = _impact(
        [
            {
                "sessionId": "s1",
                "protocol": "accord",
                "name": "AccordGlossaryUptake",
                "result": 0.5,
            },
            {
                "sessionId": "s2",
                "protocol": "ACCORD",
                "name": "AccordGlossaryUptake",
                "result": 1.0,
            },
            {
                "sessionId": "s1",
                "protocol": "ACCORD",
                "name": "AccordGlossaryInfluence",
                "result": 0.25,
            },
            {
                "sessionId": "s1",
                "protocol": "CONCORD",
                "name": "ConcordMeanSatisfaction",
                "result": 0.8,
            },
            {
                "sessionId": "s1",
                "protocol": "CONCORD",
                "name": "ConcordScoreFair",
                "result": True,
            },
            {
                "sessionId": "s2",
                "protocol": "CONCORD",
                "name": "ConcordScoreFair",
                "result": 0.0,
            },
        ]
    )
    by_id = {m.id: m for m in resp.metrics}
    assert resp.applicationName == "app"
    assert [m.id for m in resp.metrics] == [
        "accord-glossary-uptake",
        "accord-glossary-influence",
        "concord-mean-satisfaction",
        "concord-score-fairness",
    ]
    assert (
        by_id["accord-glossary-uptake"].value,
        by_id["accord-glossary-uptake"].sessions,
    ) == (75.0, 2)
    assert by_id["accord-glossary-influence"].value == 25.0
    assert by_id["concord-mean-satisfaction"].value == 80.0
    assert (
        by_id["concord-score-fairness"].value,
        by_id["concord-score-fairness"].sessions,
    ) == (50.0, 2)
    assert (
        by_id["concord-score-fairness"].protocol == "CONCORD"
        and by_id["concord-score-fairness"].description
    )


def test_protocol_impact_counts_a_session_once_per_metric():
    resp = _impact(
        [
            {
                "sessionId": "s1",
                "protocol": "ACCORD",
                "name": "AccordGlossaryUptake",
                "result": 1.0,
            },
            {
                "sessionId": "s1",
                "protocol": "ACCORD",
                "name": "AccordGlossaryUptake",
                "result": 1.0,
            },
            {
                "sessionId": "s2",
                "protocol": "ACCORD",
                "name": "AccordGlossaryUptake",
                "result": 0.0,
            },
        ]
    )
    (metric,) = resp.metrics
    assert (metric.value, metric.sessions) == (50.0, 2)


def test_protocol_impact_leaves_out_what_has_no_value():
    assert _impact([]).metrics == []
    rows = [
        {
            "sessionId": "s1",
            "protocol": "ACCORD",
            "name": "AccordGlossaryUptake",
            "result": None,
        },
        {
            "sessionId": "s1",
            "protocol": "ACCORD",
            "name": "AccordGlossaryUptake",
            "result": "n/a",
        },
        {
            "sessionId": "s1",
            "protocol": "ACCORD",
            "name": "AccordGlossaryUptake",
            "result": float("nan"),
        },
        {
            "sessionId": "",
            "protocol": "ACCORD",
            "name": "AccordGlossaryUptake",
            "result": 1.0,
        },
        {
            "sessionId": "s1",
            "protocol": "CONCORD",
            "name": "AccordGlossaryUptake",
            "result": 1.0,
        },  # not its protocol
    ]
    assert _impact(rows).metrics == []


def test_protocol_impact_rejects_a_reversed_time_range_and_wraps_database_errors():
    from scope.client.cognition_protocols import _get_application_protocol_impact
    from scope.core.exceptions import DatabaseError

    with pytest.raises(ValueError):
        _impact([], start_time="200", end_time="100")

    class Broken:
        def execute(self, query, params=None):
            raise RuntimeError("down")

    with pytest.raises(DatabaseError):
        _get_application_protocol_impact(
            Broken(), Dialect.CLICKHOUSE, application_id="app"
        )


def test_protocol_impact_query_filters_the_application_and_the_metrics():
    from scope.query_builders import ui as ui_queries

    query, params = ui_queries.neo4j_application_protocol_metrics_query(
        application_id="app", metric_names=["A", "B"], start_epoch=1.0, end_epoch=2.0
    )
    assert "ma.id = $application_id" in query and "name IN $metric_names" in query
    assert params == {
        "application_id": "app",
        "metric_names": ["A", "B"],
        "start_epoch": 1.0,
        "end_epoch": 2.0,
    }


@pytest.fixture
def protocol_impact_http(monkeypatch):
    db = Mock(spec=Connector)
    db.execute.return_value = []
    local_client = LocalClient(db=db, metrics_provider=Mock())
    app = FastAPI()
    app.include_router(metrics.router, prefix="/api/v1/metrics")
    app.add_exception_handler(SCOPEError, scope_error_handler)
    app.dependency_overrides[metrics._client] = lambda: local_client
    app.dependency_overrides[get_redis] = lambda: redis
    redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(settings, "CACHE_ENABLED", True)
    with TestClient(app) as client:
        yield client, db, local_client


IMPACT_PATH = "/api/v1/metrics/applications/trip-planner/protocol-impact"


def test_metrics_protocol_impact_returns_slim_averages_and_caches_by_app_and_range(
    protocol_impact_http,
):
    client, db, local_client = protocol_impact_http
    db.execute.return_value = [
        {
            "sessionId": session,
            "protocol": protocol,
            "name": name,
            "result": value,
        }
        for session, protocol, name, value in [
            ("s1", "accord", "AccordGlossaryUptake", 0.25),
            ("s1", "accord", "AccordGlossaryUptake", 0.25),
            ("s2", "ACCORD", "AccordGlossaryUptake", 0.75),
            ("s1", "CONCORD", "ConcordScoreFair", True),
            ("s2", "CONCORD", "ConcordScoreFair", False),
        ]
    ]
    response = client.get(IMPACT_PATH, params={"start_time": 0, "end_time": 200})
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"applicationName", "metrics"}
    assert body["applicationName"] == "trip-planner"
    assert [
        (m["id"], m["protocol"], m["name"], m["value"]) for m in body["metrics"]
    ] == [
        ("accord-glossary-uptake", "ACCORD", "Glossary Uptake", 50.0),
        ("concord-score-fairness", "CONCORD", "Score Fairness", 50.0),
    ]
    for metric in body["metrics"]:
        assert set(metric) == {"id", "protocol", "name", "value", "description"}
        assert metric["description"]
    assert (
        client.get(IMPACT_PATH, params={"start_time": 0, "end_time": 200}).json()
        == body
    )
    assert db.execute.call_count == 1
    assert client.get(IMPACT_PATH, params={"end_time": 201}).status_code == 200
    assert client.get(IMPACT_PATH.replace("trip-planner", "other")).status_code == 200
    assert db.execute.call_count == 3

    legacy = local_client.get_application_protocol_impact(
        application_id="trip-planner", start_time="0", end_time="200"
    )
    assert [(m.value, m.sessions) for m in legacy.metrics] == [(50.0, 2), (50.0, 2)]


@pytest.mark.parametrize(
    "params",
    [{}, {"start_time": 0}, {"end_time": 200}, {"start_time": 0, "end_time": 200}],
)
def test_metrics_protocol_impact_preserves_unbounded_ranges_and_empty_data(
    protocol_impact_http, params
):
    client, db, _ = protocol_impact_http
    response = client.get(IMPACT_PATH, params=params)
    assert response.status_code == 200
    assert response.json() == {"applicationName": "trip-planner", "metrics": []}
    query, bound = db.execute.call_args.args
    assert bound["start_epoch"] == params.get("start_time")
    assert bound["end_epoch"] == params.get("end_time")
    assert bound["application_id"] == "trip-planner"
    assert "toFloat(s.startTime) >= $start_epoch" in query
    assert "toFloat(s.startTime) <= $end_epoch" in query


@pytest.mark.parametrize(
    "params",
    [
        {"start_time": "invalid"},
        {"end_time": "invalid"},
        {"start_time": 2, "end_time": 1},
    ],
)
def test_metrics_protocol_impact_rejects_bad_bounds_before_database_access(
    protocol_impact_http, params
):
    client, db, _ = protocol_impact_http
    assert client.get(IMPACT_PATH, params=params).status_code == 422
    db.execute.assert_not_called()


def test_metrics_protocol_impact_surfaces_database_failure_without_caching_it(
    protocol_impact_http,
):
    client, db, _ = protocol_impact_http
    db.execute.side_effect = RuntimeError("unavailable")
    response = client.get(IMPACT_PATH)
    assert response.status_code == 500
    assert response.json() == {
        "detail": "Failed to get the Cognition protocol impact of 'trip-planner': unavailable"
    }
    db.execute.side_effect = None
    assert client.get(IMPACT_PATH).json() == {
        "applicationName": "trip-planner",
        "metrics": [],
    }
    assert db.execute.call_count == 2
