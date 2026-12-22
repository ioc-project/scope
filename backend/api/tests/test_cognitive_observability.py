#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Unit tests for the sessions-with-cognitive-observability client logic."""

from scope.client.applications import (
    _build_cognitive_failures,
    _get_application_sessions_with_cognitive_observability,
)
from scope.query_builders.types import Dialect


class _StubDB:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return self.rows


def _row():
    return {
        "sessionId": "s1",
        "startTime": 1790938228.5,
        "duration": 10.0,
        "cost": 0.1,
        "agents": ["a"],
        "tokens": 5,
        "sessionMetrics": [
            {"name": "Policy Safety", "result": 0.9, "metric_id": "x"},
            {"name": "task_completion", "result": '{"value": 0.5}'},
            {"name": "Cost", "result": 0.1},
            {"name": "Goal Alignment", "result": None, "value": None},
        ],
        "failures": [
            {
                "name": "IR-1",
                "code": "IR-1",
                "confidence": "medium",
                "reasoning": "lost it",
            },
            {
                "name": "IR-1",
                "code": "IR-1",
                "confidence": "high",
                "reasoning": "lost it again",
                "level": "detection",
            },
            {
                "name": "CC-3",
                "code": "CC-3",
                "confidence": "low",
                "reasoning": "weak",
                "level": "risk",
            },
            {"code": "DC-4", "confidence": "HIGH", "reasoning": "no name"},
            {"name": "No confidence", "code": "X"},
            {"name": "Bad confidence", "code": "Y", "confidence": "sure"},
        ],
    }


def test_sessions_with_cognitive_observability_mapping():
    db = _StubDB([_row()])
    resp = _get_application_sessions_with_cognitive_observability(
        db, Dialect.NEO4J, application_id="app", session_id="s1"
    )

    assert db.calls[0][1]["application_id"] == "app"
    assert db.calls[0][1]["session_id"] == "s1"
    (session,) = resp.sessions
    assert session.sessionId == "s1"
    assert [
        (m.name, m.value.value, m.value.unit)
        for m in session.cognitiveObservabilityMetrics
    ] == [
        ("Policy Safety", 0.9, "PERCENTAGE"),
        ("Task Completion", 0.5, "PERCENTAGE"),
    ]
    assert [
        (f.name, f.confidence, f.reasoning, f.level) for f in session.cognitiveFailures
    ] == [
        ("IR-1", "high", "lost it again", "detection"),
        ("DC-4", "high", "no name", None),
        ("CC-3", "low", "weak", "risk"),
    ]


def test_sessions_with_cognitive_observability_empty():
    resp = _get_application_sessions_with_cognitive_observability(
        _StubDB([]), Dialect.NEO4J, application_id="app"
    )
    assert resp.sessions == []


def test_cognitive_failures_count_every_finding():
    # one failure is shown once per session, but all its findings are counted
    failures = _build_cognitive_failures(_row()["failures"])
    assert {f.name: (f.detections, f.risks) for f in failures} == {
        "IR-1": (2, 0),  # one without a level counts as a detection
        "DC-4": (1, 0),
        "CC-3": (0, 1),
    }
    # findings that are not valid are not counted
    assert (
        _build_cognitive_failures(
            [{"name": "X", "confidence": "sure"}, {"confidence": "low"}]
        )
        == []
    )


def test_agent_cognitive_counts_map_the_rows_and_query_the_application():
    from scope.client.applications import _get_application_agents_cognitive_counts

    db = _StubDB(
        [
            {"agent": "planner", "detections": 3, "risks": 1},
            {"agent": "coder", "detections": 0, "risks": 2},
            {"agent": None, "detections": 9, "risks": 9},
        ]
    )
    response = _get_application_agents_cognitive_counts(
        db, Dialect.NEO4J, application_id="app", start_time="10", end_time="20"
    )
    assert [(a.agent, a.detections, a.risks) for a in response.agents] == [
        ("planner", 3, 1),
        ("coder", 0, 2),
    ]
    query, params = db.calls[0]
    assert params["application_id"] == "app"
    assert (params["start_epoch"], params["end_epoch"]) == (10.0, 20.0)
    assert ":atCall" in query and ":executesAgent" in query
