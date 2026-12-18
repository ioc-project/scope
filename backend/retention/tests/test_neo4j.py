#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import os
import re

import pytest

from scope_retention import Neo4jSessionGraph, SessionInfo


class Recorder:
    def __init__(self, replies=()):
        self.calls, self.replies = [], list(replies)

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return self.replies.pop(0) if self.replies else []


def test_list_sessions_parses_the_string_times():
    db = Recorder([[{"id": "a", "ts": 1790260859.78}, {"id": "b", "ts": None}, {"id": None, "ts": 1}]])
    assert Neo4jSessionGraph(db).list_sessions() == [SessionInfo("a", 1790260859.78), SessionInfo("b", None)]
    query = db.calls[0][0]
    assert "toFloat(s.endTime), toFloat(s.startTime)" in query and "MATCH (s:Session)" in query


def test_delete_session_removes_dependents_first_and_the_session_node_last():
    db = Recorder()
    Neo4jSessionGraph(db).delete_session("sess-1")
    queries = [q for q, _ in db.calls]
    assert all(p == {"sid": "sess-1", "batch": 5000} for _, p in db.calls)
    first_session_level = next(i for i, q in enumerate(queries) if "DETACH DELETE n" in q)
    assert all("<-[:" in q for q in queries[:first_session_level]) and first_session_level > 0
    assert any("MetricResult" in q and "measures" in q for q in queries)
    assert any("CognitiveFailureReport" in q and "reportsOn" in q for q in queries)
    assert "(n:Session {sessionId: $sid})" in queries[-1] and "Session" not in "".join(queries[first_session_level:-1])
    deleted_from = {m for q in queries for m in re.findall(r"\(n:(\w+) \{sessionId", q)}
    assert deleted_from == {
        "Session",
        "MASCall",
        "AgentCall",
        "LLMCall",
        "ToolCall",
        "ProcessingCall",
        "State",
        "Transition",
    }
    assert not {"Agent", "Tool", "LLM", "MAS", "Processing", "Metric"} & deleted_from  # shared definitions stay


def test_delete_is_batched_until_a_batch_is_not_full():
    replies = [[{"removed": 2}], [{"removed": 2}], [{"removed": 1}]]
    db = Recorder([[]] * 16 + replies)  # 16 dependent queries find nothing; then the first label drains in 3 batches
    removed = Neo4jSessionGraph(db, batch_size=2).delete_session("s")
    assert removed == 5 and sum("(n:MASCall {sessionId: $sid}) WITH n" in q for q, _ in db.calls) == 3


def test_identifiers_are_checked_because_they_go_into_the_query():
    with pytest.raises(ValueError):
        Neo4jSessionGraph(Recorder(), session_labels=["State) DETACH DELETE (x"])
    with pytest.raises(ValueError):
        Neo4jSessionGraph(Recorder(), dependents=[("MetricResult", "measures]->()//")])


def test_ensure_indexes_creates_only_the_missing_ones():
    present = [
        {"labelsOrTypes": ["Session"], "properties": ["sessionId"]},
        {"labelsOrTypes": ["State"], "properties": ["id"]},
    ]
    db = Recorder([present])
    created = Neo4jSessionGraph(db).ensure_indexes()
    assert "Session" not in created and "State" in created  # a State index on id is not one on sessionId
    assert len(created) == 7 and db.calls[0][0].startswith("SHOW INDEXES")
    assert all("CREATE INDEX" in q and "IF NOT EXISTS" in q for q, _ in db.calls[1:])


NEO4J = os.getenv("SCOPE_RETENTION_TEST_NEO4J")  # "bolt://host:port,user,password"


@pytest.mark.skipif(not NEO4J, reason="set SCOPE_RETENTION_TEST_NEO4J=bolt://host:port,user,password")
def test_against_a_real_neo4j():
    from neo4j import GraphDatabase

    uri, user, password = NEO4J.split(",")
    driver = GraphDatabase.driver(uri, auth=(user, password))

    class Real:
        def execute(self, query, params=None):
            with driver.session() as s:
                return [r.data() for r in s.run(query, params or {})]

    db = Real()
    db.execute("MATCH (n) DETACH DELETE n")
    for sid, end in (("old", "1000.5"), ("new", "9000.5"), ("odd", "not-a-time")):
        db.execute(
            "MERGE (s:Session {id: $sid, sessionId: $sid}) SET s.endTime = $end "
            "MERGE (c:LLMCall {id: $sid + '-c', sessionId: $sid}) MERGE (s)-[:hasLLMCall]->(c) "
            "MERGE (m:MetricResult {id: $sid + '-m'}) MERGE (m)-[:measures]->(s) "
            "MERGE (f:CognitiveFailureReport {id: $sid + '-f'}) MERGE (f)-[:reportsOn]->(s) MERGE (f)-[:atCall]->(c) "
            "MERGE (d:Metric {id: 'duration'}) MERGE (m)-[:ofMetricType]->(d) "
            "MERGE (a:Agent {id: 'agent-1'}) MERGE (c)-[:executesAgent]->(a)",
            {"sid": sid, "end": end},
        )
    graph = Neo4jSessionGraph(db)
    graph.ensure_indexes()
    assert {s.id: s.timestamp for s in graph.list_sessions()} == {"old": 1000.5, "new": 9000.5, "odd": None}
    assert graph.delete_session("old") == 4  # session, call, result, report
    left = {r["l"]: r["c"] for r in db.execute("MATCH (n) RETURN labels(n)[0] AS l, count(*) AS c")}
    assert left["Session"] == 2 and left["MetricResult"] == 2 and left["CognitiveFailureReport"] == 2
    assert left["Agent"] == 1 and left["Metric"] == 1  # shared: kept
    assert db.execute("MATCH (n {sessionId: 'old'}) RETURN count(n) AS c")[0]["c"] == 0
    db.execute("MATCH (n) DETACH DELETE n")
    driver.close()
