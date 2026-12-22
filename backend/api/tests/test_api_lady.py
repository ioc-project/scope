#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The lady API serves the Lite UI routes from a LadybugDB copy of the knowledge graph."""

from __future__ import annotations

import sys
from datetime import datetime, timezone

import fakeredis
import pytest
from fastapi.testclient import TestClient
from neo4j.exceptions import ServiceUnavailable

from scope.api import app
from scope.api.api_lady.endpoints import applications, helpers
from scope.connectors import ladybug as ladybug_connector
from scope.connectors.ladybug_cypher import (
    LadybugSchema,
    LadybugTranslationError,
    translate,
)
from scope.dependencies import get_neo4j_db, get_redis

LADY = "/api/lady"

UI_ROUTES = [
    "/ui/applications",
    "/metrics/applications/{application_id}/summary",
    "/metrics/sessions/{session_id}",
    "/applications/{application_id}/sessions_with_stateful_eval",
    "/applications/{application_id}/sessions-with-cognition-protocols",
    "/applications/{application_id}/protocol-impact",
    "/applications/{application_id}/topology",
    "/applications/{application_id}/agent-tools",
    "/sessions/{session_id}/cognition-protocols",
    "/sessions/{session_id}/conversation",
    "/sessions/{session_id}/execution-graph",
    "/sessions/{session_id}/timeline",
]

# The explanation of the benefits of the protocols is served by SCOPE Lite, not by the v1 API.
PROTOCOL_BENEFITS_ROUTES = [
    ("GET", "/applications/{application_id}/protocol-benefits"),
    ("POST", "/applications/{application_id}/protocol-benefits"),
]

LADYBUG_ROUTES = [
    ("POST", "/ladybugdb-clone-from-neo4j"),
    ("GET", "/ladybugdb-list-sessions"),
    ("POST", "/ladybugdb-erase"),
]


def _paths(prefix: str) -> set[tuple[str, str]]:
    return {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith(prefix)
        for method in operations
    }


def test_lady_serves_the_lite_ui_routes_and_its_database_routes():
    assert _paths(LADY) == (
        {("GET", LADY + path) for path in UI_ROUTES}
        | {(method, LADY + path) for method, path in PROTOCOL_BENEFITS_ROUTES}
        | {(method, LADY + path) for method, path in LADYBUG_ROUTES}
        | {("GET", LADY + "/healthz")}
    )


class _FakeNeo4j:
    """Streams a small knowledge graph the way ``Neo4JConnector.iter_rows`` does."""

    def __init__(self, sessions: list[str]):
        self.sessions = sessions

    def iter_rows(self, query, params=None):
        if query == ladybug_connector.NEO4J_NODES_QUERY:
            yield {"eid": "e:mas", "labels": ["MAS"], "props": {"id": "app1"}}
            for i, sid in enumerate(self.sessions):
                yield {
                    "eid": f"e:{sid}",
                    "labels": ["Session", "ExecutionElement"],
                    "props": {
                        "id": f"node-{sid}",
                        "sessionId": sid,
                        "startTime": 1700000000.0 + i,
                        "createdAt": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                        "tokens": 7,
                        "score": 0.5,
                        "done": True,
                        "tags": ["a", "b"],
                        "missing": None,
                    },
                }
        elif query == ladybug_connector.NEO4J_EDGES_QUERY:
            for sid in self.sessions:
                yield {
                    "src": f"e:{sid}",
                    "dst": "e:mas",
                    "type": "executesSession",
                    "props": {"source_id": sid},
                }
            # An edge whose endpoint was written after the nodes were read is skipped.
            yield {
                "src": "e:late",
                "dst": "e:mas",
                "type": "executesSession",
                "props": {},
            }


@pytest.fixture
def ladybug_db(tmp_path):
    connector = ladybug_connector.LadybugConnector(tmp_path / "graph.lbug")
    connector.connect()
    app.dependency_overrides[helpers.ladybug_db] = lambda: connector
    app.dependency_overrides[get_redis] = lambda: fakeredis.FakeRedis()
    yield connector
    app.dependency_overrides.clear()
    connector.close()


def _clone(neo4j) -> dict:
    app.dependency_overrides[get_neo4j_db] = lambda: neo4j
    response = TestClient(app).post(f"{LADY}/ladybugdb-clone-from-neo4j")
    assert response.status_code == 200, response.text
    return response.json()


def test_ladybug_clone_list_and_erase(ladybug_db):
    api = TestClient(app)
    assert api.get(f"{LADY}/ladybugdb-list-sessions").json() == []

    cloned = _clone(_FakeNeo4j(["s2", "s1"]))
    assert (cloned["nodes"], cloned["edges"]) == (3, 2)
    assert api.get(f"{LADY}/ladybugdb-list-sessions").json() == ["s1", "s2"]

    # Multiple labels, typed properties and relationships survive the copy.
    [row] = ladybug_db.execute(
        "MATCH (s:Session:ExecutionElement {sessionId: 's1'})-[r:executesSession]->(m:MAS {id: 'app1'}) "
        "RETURN s.id AS id, s.createdAt AS created, s.tokens AS tokens, s.score AS score, "
        "s.done AS done, s.tags AS tags, s.missing AS missing, r.source_id AS src, "
        "properties(m) AS mas"
    )
    assert row == {
        "id": "node-s1",
        "created": "2026-01-02T03:04:05+00:00",
        "tokens": 7,
        "score": 0.5,
        "done": True,
        "tags": ["a", "b"],
        "missing": None,
        "src": "s1",
        "mas": {"id": "app1"},
    }

    # A clone replaces the content rather than adding to it.
    _clone(_FakeNeo4j(["s3"]))
    assert api.get(f"{LADY}/ladybugdb-list-sessions").json() == ["s3"]

    erased = api.post(f"{LADY}/ladybugdb-erase")
    assert erased.status_code == 200, erased.text
    assert erased.json()["deleted"]["ExecutionElement__Session"] == 1
    assert api.get(f"{LADY}/ladybugdb-list-sessions").json() == []


def test_ladybug_clone_failure_keeps_previous_content(ladybug_db):
    _clone(_FakeNeo4j(["s1"]))

    class _Broken(_FakeNeo4j):
        def iter_rows(self, query, params=None):
            yield from super().iter_rows(query, params)
            if query == ladybug_connector.NEO4J_EDGES_QUERY:
                raise ServiceUnavailable("neo4j went away")

    app.dependency_overrides[get_neo4j_db] = lambda: _Broken(["s9"])
    response = TestClient(app).post(f"{LADY}/ladybugdb-clone-from-neo4j")
    assert response.status_code == 503
    assert ladybug_db.list_session_ids() == ["s1"]


def test_lady_ui_routes_read_the_ladybug_database(ladybug_db):
    _clone(_FakeNeo4j(["s1", "s2"]))

    def _no_neo4j():
        raise AssertionError("the lady UI routes must not read Neo4j")

    class _NoDeclaredTopology:
        def get_application_topology(self, application_id):
            return None

    app.dependency_overrides[get_neo4j_db] = _no_neo4j
    app.dependency_overrides[applications._client] = _NoDeclaredTopology
    api = TestClient(app)

    apps = api.get(f"{LADY}/ui/applications").json()["applications"]
    assert [a["applicationName"] for a in apps] == ["app1"]
    assert apps[0]["llms"] == []
    response = api.get(f"{LADY}/applications/app1/sessions_with_stateful_eval")
    assert [s["sessionId"] for s in response.json()["sessionList"]] == ["s2", "s1"]
    # Every route runs on a graph that lacks most labels and relationship types of a real one.
    for path in UI_ROUTES[1:]:
        url = LADY + path.format(application_id="app1", session_id="s1")
        assert api.get(url).status_code == 200, (url, api.get(url).text)
    assert api.get(f"{LADY}/sessions/s9/cognition-protocols").status_code == 404


class _FakeSession(_FakeNeo4j):
    """Adds to session ``s1`` two states with an agent call between them, a metric result, and an explanation."""

    NODES = [
        ("e:st1", "State", {"id": "st1", "content": "hello"}),
        ("e:st2", "State", {"id": "st2", "content": "world"}),
        ("e:t1", "Transition", {"id": "t1", "sessionId": "s1"}),
        ("e:c1", "AgentCall", {"id": "c1", "spanId": "sp1", "duration": 5}),
        ("e:ag", "Agent", {"name": "planner"}),
        ("e:r1", "MetricResult", {"result": 2.5, "reasoning": "cheap"}),
        ("e:m1", "Metric", {"name": "Cost", "metricProvider": "scope"}),
        (
            "e:x1",
            "ProtocolBenefitsExplanation",
            {
                "id": "x1",
                "reportedAt": "2026-01-02T03:04:05+00:00",
                "explanation": "All good",
                "explanationSummary": "Good",
                "explanationByProtocol": '{"ACCORD": {"summary": "s", "analysis": "a"}}',
                "explainedSessions": ["s1"],
            },
        ),
    ]
    EDGES = [
        ("e:s1", "e:st1", "hasInitialState"),
        ("e:s1", "e:st2", "hasFinalState"),
        ("e:st1", "e:t1", "inputTo"),
        ("e:t1", "e:st2", "leadsTo"),
        ("e:t1", "e:c1", "representsExecution"),
        ("e:c1", "e:ag", "executesAgent"),
        ("e:r1", "e:s1", "measures"),
        ("e:r1", "e:m1", "ofMetricType"),
        ("e:x1", "e:mas", "explainsApplication"),
    ]

    def iter_rows(self, query, params=None):
        yield from super().iter_rows(query, params)
        if query == ladybug_connector.NEO4J_NODES_QUERY:
            for eid, label, props in self.NODES:
                yield {"eid": eid, "labels": [label], "props": props}
        elif query == ladybug_connector.NEO4J_EDGES_QUERY:
            for src, dst, type_ in self.EDGES:
                yield {"src": src, "dst": dst, "type": type_, "props": {}}


def test_lady_session_routes_read_the_ladybug_database(ladybug_db):
    _clone(_FakeSession(["s1", "s2"]))

    def _no_neo4j():
        raise AssertionError("the lady UI routes must not read Neo4j")

    app.dependency_overrides[get_neo4j_db] = _no_neo4j
    api = TestClient(app)

    timeline = api.get(f"{LADY}/sessions/s1/timeline").json()
    assert [(n["id"], n["data"]["semantic_type"]) for n in timeline["nodes"]] == [
        ("st1", "initial"),
        ("st2", "final"),
    ]
    [edge] = timeline["edges"]
    assert (edge["source"], edge["target"], edge["label"]) == ("st1", "st2", "planner")
    only_tools = api.get(f"{LADY}/sessions/s1/timeline", params={"level": "tool"})
    assert only_tools.json()["edges"] == []
    assert api.get(f"{LADY}/sessions/s9/timeline").json()["nodes"] == []

    graph = api.get(f"{LADY}/sessions/s1/execution-graph").json()
    assert [(n["type"], n["id"]) for n in graph["nodes"]] == [
        ("session", "session-s1"),
        ("agent", "t1"),
    ]

    cost = {
        "name": "Cost",
        "value": 2.5,
        "metric_id": "Cost",
        "source": "scope",
        "reasoning": "cheap",
        "error": None,
    }
    assert api.get(f"{LADY}/metrics/sessions/s1").json() == {
        "session_id": "s1",
        "metrics": [cost],
        "subgraph": None,
    }
    assert api.get(f"{LADY}/metrics/sessions/s2").json()["metrics"] == []
    # Only the named metrics, in the order asked for; one that is not stored is missing data, as in v1.
    named = api.get(
        f"{LADY}/metrics/sessions/s1",
        params=[("metric_names", "Latency, Cost"), ("metric_names", "Cost")],
    ).json()
    assert [(m["name"], m["value"], m["error"]) for m in named["metrics"]] == [
        ("Latency", None, "missing data"),
        ("Cost", 2.5, None),
    ]


def test_lady_protocol_benefits_without_claude(ladybug_db, monkeypatch):
    monkeypatch.delenv("SCOPE_LITE_CLAUDE_EXPLAIN", raising=False)
    api = TestClient(app)

    # What SCOPE Lite answers when Claude is not enabled, and the same refusal to write.
    body = api.get(f"{LADY}/applications/app1/protocol-benefits").json()
    assert (body["enabled"], body["explanation"], body["newSessions"]) == (
        False,
        None,
        0,
    )
    assert "SCOPE_LITE_CLAUDE_EXPLAIN" in body["reason"]
    refused = api.post(f"{LADY}/applications/app1/protocol-benefits")
    assert (refused.status_code, refused.json()["detail"]) == (409, body["reason"])


def test_lady_protocol_benefits_reads_the_explanation_of_the_copy(
    ladybug_db, monkeypatch
):
    monkeypatch.setenv("SCOPE_LITE_CLAUDE_EXPLAIN", "on")
    monkeypatch.setenv("SCOPE_LITE_CLAUDE_BIN", sys.executable)
    api = TestClient(app)
    url = f"{LADY}/applications/app1/protocol-benefits"

    # The application was cloned but nothing explained it yet.
    _clone(_FakeNeo4j(["s1", "s2"]))
    assert api.get(url).json() == {
        "enabled": True,
        "reason": None,
        "explanation": None,
        "newSessions": 0,
    }

    _clone(_FakeSession(["s1", "s2"]))
    body = api.get(url).json()
    assert body["explanation"] == {
        "summary": "Good",
        "text": "All good",
        "protocols": {"ACCORD": {"summary": "s", "analysis": "a"}},
        "generatedAt": "2026-01-02T03:04:05+00:00",
        "sessions": 1,
        "model": None,
        "turns": None,
        "costUsd": None,
    }
    # Session s2 arrived after the explanation was written.
    assert body["newSessions"] == 1

    # The copy is read-only: the explanation is written on Neo4j.
    refused = api.post(url)
    assert refused.status_code == 501
    assert "read-only copy" in refused.json()["detail"]


# ── Neo4j Cypher on LadybugDB ────────────────────────────────────────────────

_SCHEMA = LadybugSchema(
    node_tables=(
        ("Session", frozenset({"Session"})),
        ("Agent__Element", frozenset({"Agent", "Element"})),
    ),
    rel_tables=frozenset({"executesSession"}),
    node_columns=frozenset({"id", "sessionId", "startTime", "tags", "order"}),
    rel_columns=frozenset({"source_id"}),
)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "MATCH (s:Session) RETURN [x IN s.tags WHERE x <> ''] AS t",
            "MATCH (s:Session) RETURN (CASE WHEN size(s.tags) = 0 THEN [] "
            "ELSE list_filter(s.tags, x -> x <> '') END) AS t",
        ),
        (
            "MATCH (s:Session) RETURN head(collect(s.id)) AS h",
            "MATCH (s:Session) RETURN (CASE WHEN size(collect(s.id)) = 0 THEN NULL "
            "ELSE list_extract(collect(s.id), 1) END) AS h",
        ),
        (
            "MATCH (s:Session) RETURN s.tags[0] AS f",
            "MATCH (s:Session) RETURN s.tags[(0) + 1] AS f",
        ),
        (
            "MATCH (s:Session) WITH s ORDER BY s.startTime RETURN s.id AS id",
            "MATCH (s:Session) WITH s ORDER BY s.startTime SKIP 0 RETURN s.id AS id",
        ),
        (
            "MATCH (s:Session) WHERE $a IS NULL OR s.sessionId = $a RETURN s.id AS id",
            "MATCH (s:Session) WHERE NULL IS NULL OR s.sessionId = NULL RETURN s.id AS id",
        ),
        (
            "MATCH (s:Session) RETURN s.nope AS n, s.order AS o, toFloat(s.startTime) AS f",
            "MATCH (s:Session) RETURN NULL AS n, s.`order` AS o, to_double(s.startTime) AS f",
        ),
        (
            "MATCH (s:Session) RETURN collect(DISTINCT s.nope) AS c",
            "MATCH (s:Session) RETURN collect(DISTINCT CAST(NULL AS STRING)) AS c",
        ),
        (
            "MATCH (a:Element) RETURN a.id AS id",
            "MATCH (a:Agent__Element) RETURN a.id AS id",
        ),
    ],
)
def test_translate_to_ladybug(query, expected):
    translation = translate(query, _SCHEMA, frozenset({"a"}))
    assert " ".join(translation.query.split()) == expected
    assert (translation.missing_labels, translation.missing_rel_types) == ((), ())


def test_translate_reports_labels_and_types_without_a_table():
    translation = translate(
        "MATCH (a:Agent)-[:usesTool]->(t:Tool) RETURN t.id AS id", _SCHEMA, frozenset()
    )
    assert translation.missing_labels == (("Tool",),)
    assert translation.missing_rel_types == ("usesTool",)


def test_translate_rejects_unknown_call_subqueries():
    with pytest.raises(LadybugTranslationError):
        translate(
            "MATCH (s:Session) CALL (s) { RETURN 1 AS x } RETURN x",
            _SCHEMA,
            frozenset(),
        )
