#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The lite API serves the routes the Lite UI calls, as clones of the v1 ones."""

from __future__ import annotations

import sys
from datetime import datetime, timezone

import fakeredis
import pytest
from fastapi.testclient import TestClient
from neo4j.exceptions import ServiceUnavailable

from scope.api import app
from scope.api.api_lite.endpoints import (
    applications,
    helpers,
    metrics,
    sessions,
    ui,
)
from scope.connectors import graphqlite as graphqlite_connector
from scope.connectors.graphqlite_cypher import translate
from scope.dependencies import get_neo4j_db, get_redis

LITE = "/api/lite"

# Every route the Lite UI calls, relative to the version prefix.
ROUTES = [
    ("GET", "/ui/applications"),
    ("GET", "/metrics/applications/{application_id}/summary"),
    ("GET", "/metrics/sessions/{session_id}"),
    ("GET", "/applications/{application_id}/sessions_with_stateful_eval"),
    ("GET", "/applications/{application_id}/sessions-with-cognition-protocols"),
    ("GET", "/applications/{application_id}/protocol-impact"),
    ("GET", "/applications/{application_id}/topology"),
    ("GET", "/applications/{application_id}/agent-tools"),
    ("GET", "/sessions/{session_id}/cognition-protocols"),
    ("GET", "/sessions/{session_id}/conversation"),
    ("GET", "/sessions/{session_id}/execution-graph"),
    ("GET", "/sessions/{session_id}/timeline"),
]

# The explanation of the benefits of the protocols is served by SCOPE Lite, not by the v1 API.
PROTOCOL_BENEFITS_ROUTES = [
    ("GET", "/applications/{application_id}/protocol-benefits"),
    ("POST", "/applications/{application_id}/protocol-benefits"),
]

# Lite-only routes over the second (GraphQLite) database.
GRAPHQLITE_ROUTES = [
    ("POST", "/graphqlitedb-clone-from-neo4j"),
    ("GET", "/graphqlitedb-list-sessions"),
    ("POST", "/graphqlitedb-erase"),
]


class _FakeClient:
    """Answers each call with its own name and arguments."""

    def __getattr__(self, name: str):
        return lambda **kwargs: {"called": name, **kwargs}


@pytest.fixture
def client():
    fake = _FakeClient()
    app.dependency_overrides[get_redis] = lambda: fakeredis.FakeRedis()
    for module in (applications, sessions, ui):
        app.dependency_overrides[module._kg_client] = lambda: fake
    app.dependency_overrides[applications._client] = lambda: fake
    app.dependency_overrides[metrics._client] = lambda: fake
    yield TestClient(app)
    app.dependency_overrides.clear()


def _paths(prefix: str) -> set[tuple[str, str]]:
    return {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith(prefix)
        for method in operations
    }


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_route_is_served_under_lite_and_v1(method, path):
    assert (method, LITE + path) in _paths(LITE)
    assert (method, "/api/v1" + path) in _paths("/api/v1")


def test_lite_serves_only_the_lite_ui_routes():
    served = {path for _, path in _paths(LITE)}
    assert served == (
        {LITE + path for _, path in ROUTES}
        | {LITE + path for _, path in PROTOCOL_BENEFITS_ROUTES}
        | {LITE + path for _, path in GRAPHQLITE_ROUTES}
        | {LITE + "/healthz"}
    )


def test_healthz(client):
    assert client.get(f"{LITE}/healthz").status_code == 200


@pytest.mark.parametrize(
    ("path", "called"),
    [
        ("/metrics/applications/app1/summary", "get_application_metrics_summary"),
        (
            "/applications/app1/topology",
            "get_application_structural_topology",
        ),
    ],
)
def test_handlers_call_the_same_client_method_as_v1(client, path, called):
    response = client.get(LITE + path)
    # The fake client has no declared topology, so topology falls back to the KG.
    assert response.status_code == 200, response.text
    assert response.json()["called"] == called


# ── GraphQLite database ──────────────────────────────────────────────────────


class _FakeNeo4j:
    """Streams a small knowledge graph the way ``Neo4JConnector.iter_rows`` does."""

    def __init__(self, sessions: list[str]):
        self.sessions = sessions

    def iter_rows(self, query, params=None):
        if query == graphqlite_connector.NEO4J_NODES_QUERY:
            yield {"eid": "e:mas", "labels": ["MAS"], "props": {"id": "app1"}}
            for sid in self.sessions:
                yield {
                    "eid": f"e:{sid}",
                    "labels": ["Session", "ExecutionElement"],
                    "props": {
                        "id": f"node-{sid}",
                        "sessionId": sid,
                        "startTime": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                        "tokens": 7,
                        "score": 0.5,
                        "done": True,
                        "tags": ["a", "b"],
                        "missing": None,
                    },
                }
        elif query == graphqlite_connector.NEO4J_EDGES_QUERY:
            for sid in self.sessions:
                yield {
                    "src": "e:mas",
                    "dst": f"e:{sid}",
                    "type": "executesSession",
                    "props": {"order": 1},
                }
            # An edge whose endpoint was written after the nodes were read is skipped.
            yield {
                "src": "e:mas",
                "dst": "e:late",
                "type": "executesSession",
                "props": {},
            }


@pytest.fixture
def graphqlite_db(tmp_path):
    connector = graphqlite_connector.GraphQLiteConnector(tmp_path / "graph.db")
    connector.connect()
    app.dependency_overrides[helpers.graphqlite_db] = lambda: connector
    yield connector
    app.dependency_overrides.clear()
    connector.close()


def _clone(neo4j) -> dict:
    app.dependency_overrides[get_neo4j_db] = lambda: neo4j
    response = TestClient(app).post(f"{LITE}/graphqlitedb-clone-from-neo4j")
    assert response.status_code == 200, response.text
    return response.json()


def test_graphqlite_clone_list_and_erase(graphqlite_db):
    api = TestClient(app)
    assert api.get(f"{LITE}/graphqlitedb-list-sessions").json() == []

    cloned = _clone(_FakeNeo4j(["s2", "s1"]))
    assert (cloned["nodes"], cloned["edges"]) == (3, 2)
    assert api.get(f"{LITE}/graphqlitedb-list-sessions").json() == ["s1", "s2"]

    # Labels, the node's own id, typed properties and relationships survive the copy.
    [row] = graphqlite_db.execute(
        "MATCH (m:MAS {id: 'app1'})-[r:executesSession]->(s:Session:ExecutionElement {sessionId: 's1'}) "
        "RETURN s.id AS id, s.startTime AS start, s.tokens AS tokens, s.score AS score, "
        "s.done AS done, s.tags AS tags, s.missing AS missing, r.order AS ord"
    )
    assert row == {
        "id": "node-s1",
        "start": "2026-01-02T03:04:05+00:00",
        "tokens": 7,
        "score": 0.5,
        "done": True,
        "tags": ["a", "b"],
        "missing": None,
        "ord": 1,
    }

    # A clone replaces the content rather than adding to it.
    _clone(_FakeNeo4j(["s3"]))
    assert api.get(f"{LITE}/graphqlitedb-list-sessions").json() == ["s3"]

    erased = api.post(f"{LITE}/graphqlitedb-erase")
    assert erased.status_code == 200, erased.text
    assert erased.json()["deleted"]["nodes"] == 2
    assert api.get(f"{LITE}/graphqlitedb-list-sessions").json() == []

    # Cypher writes still store the right properties after the tables were rewritten with SQL.
    graphqlite_db.execute_command("CREATE (:Session {sessionId: 's4', tokens: 2})")
    assert graphqlite_db.execute(
        "MATCH (s:Session) RETURN s.sessionId AS sid, s.tokens AS t"
    ) == [{"sid": "s4", "t": 2}]


def test_graphqlite_clone_failure_keeps_previous_content(graphqlite_db):
    _clone(_FakeNeo4j(["s1"]))

    class _Broken(_FakeNeo4j):
        def iter_rows(self, query, params=None):
            yield from super().iter_rows(query, params)
            if query == graphqlite_connector.NEO4J_EDGES_QUERY:
                raise ServiceUnavailable("neo4j went away")

    app.dependency_overrides[get_neo4j_db] = lambda: _Broken(["s9"])
    response = TestClient(app).post(f"{LITE}/graphqlitedb-clone-from-neo4j")
    assert response.status_code == 503
    assert graphqlite_db.list_session_ids() == ["s1"]


def test_lite_ui_routes_read_the_graphqlite_database(graphqlite_db):
    def _no_neo4j():
        raise AssertionError("the lite UI routes must not read Neo4j")

    app.dependency_overrides[get_neo4j_db] = _no_neo4j
    app.dependency_overrides[get_redis] = lambda: fakeredis.FakeRedis()
    graphqlite_db.execute_command(
        "CREATE (:MAS {id: 'app1'})<-[:executesSession]-"
        "(:Session {sessionId: 's1', startTime: 1700000000.0})"
    )
    api = TestClient(app)

    applications_ = api.get(f"{LITE}/ui/applications").json()["applications"]
    assert [a["applicationName"] for a in applications_] == ["app1"]
    response = api.get(f"{LITE}/applications/app1/sessions_with_stateful_eval")
    assert [s["sessionId"] for s in response.json()["sessionList"]] == ["s1"]
    assert api.get(f"{LITE}/sessions/s1/cognition-protocols").status_code == 200
    # Found through an OPTIONAL MATCH with a parameter map, which GraphQLite ignores unless translated.
    assert api.get(f"{LITE}/sessions/s9/cognition-protocols").status_code == 404


def _seed_session(db) -> None:
    """A session of ``app1`` with two states, an agent call between them, and a metric result."""
    db.execute_command(
        "CREATE (m:MAS {id: 'app1'}), "
        "(m)<-[:executesSession]-(:Session {sessionId: 's1', startTime: 1700000000.0}), "
        "(m)<-[:executesSession]-(:Session {sessionId: 's2', startTime: 1700000100.0})"
    )
    db.execute_command(
        "MATCH (s:Session {sessionId: 's1'}) "
        "CREATE (s)-[:hasInitialState]->(a:State {id: 'st1', content: 'hello'}), "
        "(s)-[:hasFinalState]->(b:State {id: 'st2', content: 'world'}), "
        "(a)-[:inputTo]->(t:Transition {id: 't1', sessionId: 's1'})-[:leadsTo]->(b), "
        "(t)-[:representsExecution]->(:AgentCall {id: 'c1', spanId: 'sp1', duration: 5})"
        "-[:executesAgent]->(:Agent {name: 'planner'}), "
        "(:MetricResult {result: 2.5, reasoning: 'cheap'})-[:measures]->(s)"
    )
    db.execute_command(
        "MATCH (r:MetricResult) CREATE (r)-[:ofMetricType]->"
        "(:Metric {name: 'Cost', metricProvider: 'scope'})"
    )


def test_lite_session_routes_read_the_graphqlite_database(graphqlite_db):
    def _no_neo4j():
        raise AssertionError("the lite UI routes must not read Neo4j")

    app.dependency_overrides[get_neo4j_db] = _no_neo4j
    app.dependency_overrides[get_redis] = lambda: fakeredis.FakeRedis()
    _seed_session(graphqlite_db)
    api = TestClient(app)

    # The transition query names a variable ``to``, an SQL keyword GraphQLite cannot take as a name.
    timeline = api.get(f"{LITE}/sessions/s1/timeline").json()
    assert [(n["id"], n["data"]["semantic_type"]) for n in timeline["nodes"]] == [
        ("st1", "initial"),
        ("st2", "final"),
    ]
    [edge] = timeline["edges"]
    assert (edge["source"], edge["target"], edge["label"]) == ("st1", "st2", "planner")
    only_tools = api.get(f"{LITE}/sessions/s1/timeline", params={"level": "tool"})
    assert only_tools.json()["edges"] == []
    assert api.get(f"{LITE}/sessions/s9/timeline").json()["nodes"] == []

    graph = api.get(f"{LITE}/sessions/s1/execution-graph").json()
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
    assert api.get(f"{LITE}/metrics/sessions/s1").json() == {
        "session_id": "s1",
        "metrics": [cost],
        "subgraph": None,
    }
    assert api.get(f"{LITE}/metrics/sessions/s2").json()["metrics"] == []
    # Only the named metrics, in the order asked for; one that is not stored is missing data, as in v1.
    named = api.get(
        f"{LITE}/metrics/sessions/s1",
        params=[("metric_names", "Latency, Cost"), ("metric_names", "Cost")],
    ).json()
    assert [(m["name"], m["value"], m["error"]) for m in named["metrics"]] == [
        ("Latency", None, "missing data"),
        ("Cost", 2.5, None),
    ]


def test_lite_protocol_benefits_without_claude(graphqlite_db, monkeypatch):
    monkeypatch.delenv("SCOPE_LITE_CLAUDE_EXPLAIN", raising=False)
    api = TestClient(app)

    # What SCOPE Lite answers when Claude is not enabled, and the same refusal to write.
    body = api.get(f"{LITE}/applications/app1/protocol-benefits").json()
    assert (body["enabled"], body["explanation"], body["newSessions"]) == (
        False,
        None,
        0,
    )
    assert "SCOPE_LITE_CLAUDE_EXPLAIN" in body["reason"]
    refused = api.post(f"{LITE}/applications/app1/protocol-benefits")
    assert (refused.status_code, refused.json()["detail"]) == (409, body["reason"])


def test_lite_protocol_benefits_reads_the_explanation_of_the_copy(
    graphqlite_db, monkeypatch
):
    monkeypatch.setenv("SCOPE_LITE_CLAUDE_EXPLAIN", "on")
    monkeypatch.setenv("SCOPE_LITE_CLAUDE_BIN", sys.executable)
    _seed_session(graphqlite_db)
    api = TestClient(app)
    url = f"{LITE}/applications/app1/protocol-benefits"

    assert api.get(url).json() == {
        "enabled": True,
        "reason": None,
        "explanation": None,
        "newSessions": 0,
    }

    graphqlite_db.execute_command(
        "MATCH (m:MAS {id: 'app1'}) CREATE (:ProtocolBenefitsExplanation {id: 'x1', "
        "reportedAt: '2026-01-02T03:04:05+00:00', explanation: 'All good', "
        "explanationSummary: 'Good', "
        'explanationByProtocol: \'{"ACCORD": {"summary": "s", "analysis": "a"}}\', '
        "explainedSessions: ['s1']})-[:explainsApplication]->(m)"
    )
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


# ── Neo4j Cypher on GraphQLite ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "MATCH (a) CALL (a) { MATCH (a)-->(b) RETURN count(b) AS n } RETURN n",
            "MATCH (a) CALL { WITH a MATCH (a)-->(b) RETURN count(b) AS n } RETURN n",
        ),
        ("CALL () { RETURN 1 AS x } RETURN x", "CALL { RETURN 1 AS x } RETURN x"),
        (
            "MATCH (s) WITH s.t AS t WHERE t > 1 ORDER BY t RETURN t",
            "MATCH (s) WITH s.t AS t WHERE t > 1 WITH * ORDER BY t RETURN t",
        ),
        (
            "OPTIONAL MATCH (s:Session {sessionId: $sid}) RETURN s",
            "OPTIONAL MATCH (s:Session) WHERE s.sessionId = $sid RETURN s",
        ),
        (
            "OPTIONAL MATCH (r)-[:measures]->(s), (r)-[:ofMetricType]->(m) "
            "WHERE m.name = 'Cost' RETURN r",
            "OPTIONAL MATCH (s)<-[:measures]-(r)-[:ofMetricType]->(m) "
            "WHERE (m.name = 'Cost') RETURN r",
        ),
        (
            "CALL { WITH id MATCH (s {id: id}) RETURN [v IN collect(s.v) WHERE v > 1] AS l } RETURN l",
            "CALL { WITH id MATCH (s {id: id}) WITH collect(s.v) AS __gqlite_agg0 "
            "RETURN [v IN __gqlite_agg0 WHERE v > 1] AS l } RETURN l",
        ),
        # Left as they are: a named path, unrelated patterns, a property called like a keyword.
        (
            "OPTIONAL MATCH p = (a)-->(b), (c)-->(d) WHERE a.x = 1 RETURN p",
            "OPTIONAL MATCH p = (a)-->(b), (c)-->(d) WHERE a.x = 1 RETURN p",
        ),
        (
            "OPTIONAL MATCH (a)-->(b), (c)-->(d) WHERE a.x = 1 RETURN a",
            "OPTIONAL MATCH (a)-->(b), (c)-->(d) WHERE a.x = 1 RETURN a",
        ),
        (
            "MATCH (n) RETURN n.limit AS limit ORDER BY limit",
            "MATCH (n) RETURN n.limit AS limit ORDER BY limit",
        ),
        # A variable called like an SQL keyword, which GraphQLite copies unquoted into its SQL, is renamed.
        (
            "MATCH (from:State)-[:leadsTo]->(to:State) RETURN DISTINCT to.id AS id ORDER BY to.id",
            "MATCH (from:State)-[:leadsTo]->(__gqlite_kw_to:State) "
            "RETURN DISTINCT __gqlite_kw_to.id AS id ORDER BY __gqlite_kw_to.id",
        ),
        (
            "MATCH (a)-[:next]->(into) WITH into WHERE into.x > 1 RETURN into.x AS x ORDER BY x",
            "MATCH (a)-[:next]->(__gqlite_kw_into) WITH __gqlite_kw_into WHERE __gqlite_kw_into.x > 1 "
            "RETURN __gqlite_kw_into.x AS x ORDER BY x",
        ),
        # Not variables, so left alone: a label, a relationship type, a property, a map key, a parameter.
        (
            "MATCH (n:to)-[r:to]->(m {to: 1}) WHERE n.to = $to RETURN type(r) AS t",
            "MATCH (n:to)-[r:to]->(m {to: 1}) WHERE n.to = $to RETURN type(r) AS t",
        ),
        # An alias cannot be renamed without changing the column of the result.
        (
            "MATCH (n) RETURN n.id AS to",
            "MATCH (n) RETURN n.id AS to",
        ),
    ],
)
def test_translate_rewrites_only_what_graphqlite_cannot_run(query, expected):
    assert " ".join(translate(query).split()) == expected


def test_neo4j_cypher_gives_the_neo4j_answer_on_graphqlite(graphqlite_db):
    graphqlite_db.execute_command(
        "CREATE (:MAS {id: 'app1'})<-[:executesSession]-(s:Session {sessionId: 's1'})"
        "<-[:measures]-(:MetricResult {result: 2})-[:ofMetricType]->(:Metric {name: 'Cost'})"
    )
    graphqlite_db.execute_command(
        "MATCH (m:MAS {id: 'app1'}) CREATE (m)<-[:executesSession]-(s:Session {sessionId: 's2'})"
        "<-[:measures]-(:MetricResult {result: 9})-[:ofMetricType]->(:Metric {name: 'Latency'})"
    )

    assert graphqlite_db.execute(
        "MATCH (s:Session) OPTIONAL MATCH (r:MetricResult)-[:measures]->(s), "
        "(r)-[:ofMetricType]->(m:Metric) WHERE m.name = 'Cost' "
        "RETURN s.sessionId AS sid, collect(r.result) AS costs ORDER BY sid"
    ) == [{"sid": "s1", "costs": [2]}, {"sid": "s2", "costs": []}]
    assert graphqlite_db.execute(
        "UNWIND ['s1', 's2'] AS id CALL { WITH id MATCH (s:Session {sessionId: id})"
        "<-[:measures]-(r:MetricResult) RETURN [v IN collect(r.result) WHERE v > 5] AS big } "
        "RETURN id, big ORDER BY id"
    ) == [{"id": "s1", "big": []}, {"id": "s2", "big": [9]}]
    assert graphqlite_db.execute(
        "MATCH (m:MAS) CALL (m) { MATCH (m)<-[:executesSession]-(s) RETURN count(s) AS n } "
        "RETURN n"
    ) == [{"n": 2}]
    assert graphqlite_db.execute(
        "MATCH (s:Session) WITH s.sessionId AS id WHERE id <> 'x' ORDER BY id DESC RETURN id"
    ) == [{"id": "s2"}, {"id": "s1"}]
