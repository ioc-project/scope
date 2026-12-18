#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Unit tests for the Cognition protocols client logic."""

import json

import pytest

from scope.client.cognition_protocols import (
    _build_metric,
    _get_application_sessions_with_cognition_protocols,
    _get_session_cognition_protocols,
)
from scope.core.exceptions import NotFoundError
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
                "name": "AccordTermUtilization",
                "result": 0.5,
            },
            {
                "sessionId": "s2",
                "protocol": "ACCORD",
                "name": "AccordTermUtilization",
                "result": 1.0,
            },
            {
                "sessionId": "s1",
                "protocol": "ACCORD",
                "name": "AccordLockPrecision",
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
        "accord-lock-precision",
        "accord-term-utilization",
        "concord-mean-satisfaction",
        "concord-score-fairness",
    ]
    assert (
        by_id["accord-term-utilization"].value,
        by_id["accord-term-utilization"].sessions,
    ) == (75.0, 2)
    assert by_id["accord-lock-precision"].value == 25.0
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
                "name": "AccordTermUtilization",
                "result": 1.0,
            },
            {
                "sessionId": "s1",
                "protocol": "ACCORD",
                "name": "AccordTermUtilization",
                "result": 1.0,
            },
            {
                "sessionId": "s2",
                "protocol": "ACCORD",
                "name": "AccordTermUtilization",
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
            "name": "AccordTermUtilization",
            "result": None,
        },
        {
            "sessionId": "s1",
            "protocol": "ACCORD",
            "name": "AccordTermUtilization",
            "result": "n/a",
        },
        {
            "sessionId": "s1",
            "protocol": "ACCORD",
            "name": "AccordTermUtilization",
            "result": float("nan"),
        },
        {
            "sessionId": "",
            "protocol": "ACCORD",
            "name": "AccordTermUtilization",
            "result": 1.0,
        },
        {
            "sessionId": "s1",
            "protocol": "CONCORD",
            "name": "AccordTermUtilization",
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


def test_protocol_impact_counts_the_sessions_where_each_protocol_is_enabled_and_activated():
    rows = [
        {"sessionId": "s1", "cognitionProtocolReports": [COGNITION_PROTOCOL_REPORT]},
        {
            "sessionId": "s2",
            "cognitionProtocolReports": [
                {"protocolsEnabled": ["concord"], "protocolsActivated": ["concord"]}
            ],
        },
        {"sessionId": "s3", "cognitionProtocolReports": []},
        {"sessionId": "s3", "cognitionProtocolReports": []},  # a session counts once
    ]
    resp = _impact(rows)
    assert resp.totalSessions == 3
    assert {(p.protocol, p.enabled, p.activated) for p in resp.protocols} == {
        ("ACCORD", 1, 1),
        ("CONCORD", 2, 1),
    }


def test_protocol_status_query_filters_the_application_and_the_range():
    from scope.query_builders import ui as ui_queries

    query, params = ui_queries.neo4j_application_protocol_status_query(
        application_id="app", start_epoch=1.0, end_epoch=2.0
    )
    assert "ma.id = $application_id" in query and "CognitionProtocolReport" in query
    assert params == {"application_id": "app", "start_epoch": 1.0, "end_epoch": 2.0}


# ── Explanation of the benefits of the protocols ──────────────────────────────


def test_a_benefits_explanation_is_validated_and_keeps_every_session_it_covers():
    from scope.query_builders import cognition_protocol_graph as g

    props = g.protocol_benefits_explanation_properties(
        "app",
        "Text.",
        ["s2", "s1", "s1"],
        summary="Short.",
        by_protocol={"ACCORD": {"summary": "S.", "analysis": "A."}},
        model="claude-x",
        turns=4,
        cost_usd=0.05,
    )
    assert props["explanation"] == "Text." and props["explanationSummary"] == "Short."
    assert json.loads(props["explanationByProtocol"]) == {
        "ACCORD": {"summary": "S.", "analysis": "A."}
    } and props["explainedSessions"] == ["s1", "s2"]
    assert (
        props["explainedByModel"],
        props["explanationTurns"],
        props["explanationCostUsd"],
    ) == ("claude-x", 4, 0.05)
    assert props["id"].startswith("protocolbenefitsexplanation:")

    query, params = g.write_protocol_benefits_explanation_query("app", props)
    assert (
        "MATCH (m:MAS {id: $application_id})" in query
        and "explainsApplication" in query
    )
    # the explanation the MAS already has is deleted, in the same query, before the new one is written
    assert query.index("DETACH DELETE old") < query.index(
        "MERGE (e:ProtocolBenefitsExplanation"
    )
    assert params["application_id"] == "app"
    latest, lparams = g.latest_protocol_benefits_explanation_query("app")
    assert (
        "ORDER BY e.reportedAt DESC" in latest
        and "LIMIT 1" in latest
        and lparams == {"application_id": "app"}
    )


def test_the_provider_stores_and_reads_back_an_explanation():
    from scope.providers.cognition_protocols import SCOPECognitionProtocolReportProvider

    class DB:
        def __init__(self):
            self.queries = []

        def ensure_connected(self):
            return None

        def execute(self, query, params=None):
            self.queries.append((query, params))
            return (
                [{"explanation": {"explanation": "Text."}}]
                if "RETURN properties(e)" in query
                else [{"id": "x"}]
            )

    db = DB()
    provider = SCOPECognitionProtocolReportProvider(db=db)
    assert (
        provider.save_protocol_benefits_explanation("app", "Text.", ["s1"], model="m")
        is True
    )
    assert provider.latest_protocol_benefits_explanation("app") == {
        "explanation": "Text."
    }

    class Missing(DB):
        def execute(self, query, params=None):
            return []

    empty = SCOPECognitionProtocolReportProvider(db=Missing())
    assert (
        empty.save_protocol_benefits_explanation("nope", "Text.", []) is False
    )  # the MAS is not in the graph
    assert empty.latest_protocol_benefits_explanation("nope") is None
