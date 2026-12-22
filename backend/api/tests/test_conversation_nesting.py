#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent conversation nests a delegate's turn inside the turn that delegated to it."""

from __future__ import annotations

from scope.client.sessions import fetch_agent_conversation


class FakeDb:
    """Answers each of the conversation's four Cypher queries with canned rows."""

    def __init__(self, agents, llms=(), tools=(), handoffs=(), failures=()):
        self.failures = list(failures)
        self.rows = {
            "(ac:AgentCall)\n": list(agents),
            "(lc:LLMCall)": list(llms),
            "(tc:ToolCall)": list(tools),
            "(pc:ProcessingCall)": list(handoffs),
        }

    def execute(self, query, params=None):
        if "CognitiveFailureReport" in query:
            return self.failures
        for marker, rows in self.rows.items():
            if f"-[:representsExecution]->{marker}" in query:
                return rows
        raise AssertionError(f"unexpected query: {query}")


def agent(tid, name, at, exec_id, delegated_by=None):
    return {
        "transitionId": tid,
        "agentName": name,
        "timestamp": at,
        "duration": 10,
        "executionId": exec_id,
        "delegatedByExecId": delegated_by,
        "inputContent": f"{name} in",
        "outputContent": f"{name} out",
    }


def llm(tid, at, parent, name="model"):
    return {
        "transitionId": tid,
        "timestamp": at,
        "duration": 1,
        "modelName": name,
        "executionId": tid,
        "parentAgentExecId": parent,
    }


def handoff(tid, at, parent, kind):
    return {
        "transitionId": tid,
        "timestamp": at,
        "duration": 1,
        "processingName": kind,
        "executionId": tid,
        "parentAgentExecId": parent,
    }


def shape(calls):
    return [(c.call_type, c.name, shape(c.calls)) for c in calls]


def test_delegate_nests_in_the_delegator_between_the_handoffs():
    db = FakeDb(
        agents=[
            agent("t-claude", "claude", 1, "claude-call"),
            agent("t-codex", "codex", 5, "codex-call", delegated_by="claude-call"),
        ],
        llms=[
            llm("l-claude", 2, "claude-call", "sonnet"),
            llm("l-codex", 6, "codex-call", "gpt"),
        ],
        handoffs=[
            handoff("h-out", 4, "claude-call", "handoff"),
            handoff("h-back", 9, "claude-call", "handoff-return"),
        ],
    )
    response = fetch_agent_conversation(db, session_id="s")
    assert [m.agent_name for m in response.messages] == ["claude"]
    assert shape(response.messages[0].calls) == [
        ("llm", "sonnet", []),
        ("processing", "handoff", []),
        ("agent", "codex", [("llm", "gpt", [])]),
        ("processing", "handoff-return", []),
    ]
    codex = response.messages[0].calls[2]
    assert (codex.input, codex.output) == ("codex in", "codex out")
    assert response.metadata["message_count"] == 1


def test_a_delegator_outside_the_session_leaves_the_turn_at_the_top_level():
    db = FakeDb(
        agents=[
            agent("t-claude", "claude", 1, "claude-call"),
            agent("t-codex", "codex", 5, "codex-call", delegated_by="elsewhere"),
        ]
    )
    response = fetch_agent_conversation(db, session_id="s")
    assert [m.agent_name for m in response.messages] == ["claude", "codex"]


def test_a_handoff_owned_by_the_mas_call_is_not_a_turn_of_its_own():
    db = FakeDb(
        agents=[
            agent("t-a", "alpha", 1, "a-call"),
            agent("t-b", "beta", 9, "b-call"),
        ],
        handoffs=[handoff("h", 5, None, "handoff")],
    )
    response = fetch_agent_conversation(db, session_id="s")
    assert [m.agent_name for m in response.messages] == ["alpha", "beta"]


def test_chains_nest_and_a_delegation_cycle_cannot_hide_every_turn():
    chain = FakeDb(
        agents=[
            agent("t-a", "a", 1, "a"),
            agent("t-b", "b", 2, "b", delegated_by="a"),
            agent("t-c", "c", 3, "c", delegated_by="b"),
        ]
    )
    (top,) = fetch_agent_conversation(chain, session_id="s").messages
    assert shape(top.calls) == [("agent", "b", [("agent", "c", [])])]

    cycle = FakeDb(
        agents=[
            agent("t-a", "a", 1, "a", delegated_by="b"),
            agent("t-b", "b", 2, "b", delegated_by="a"),
        ]
    )
    messages = fetch_agent_conversation(cycle, session_id="s").messages
    assert len(messages) >= 1


def report(rid, code, call_id, level="detection", reasoning=None, rule="r1"):
    return {
        "report": {
            "id": rid,
            "name": code,
            "code": code,
            "confidence": "high",
            "level": level,
            "reasoning": reasoning or f"why {rid}",
            "rule": rule,
        },
        "callId": call_id,
    }


def test_failures_go_on_the_call_they_happened_at():
    db = FakeDb(
        agents=[agent("t-a", "a", 1, "a-call")],
        llms=[llm("l1", 2, "a-call"), llm("l2", 3, "a-call")],
        failures=[
            report("r1", "CE-1", "l1", reasoning="no check"),
            report("r2", "CE-1", "l2"),
            report("r3", "IR-1", "a-call"),
        ],
    )
    [turn] = fetch_agent_conversation(db, session_id="s").messages
    assert [f.name for f in turn.cognitive_failures] == ["IR-1"]
    first, second = turn.calls
    assert [(f.id, f.reasoning) for f in first.cognitive_failures] == [
        ("r1", "no check")
    ]
    # the same failure at another call is its own finding, not merged
    assert [f.id for f in second.cognitive_failures] == ["r2"]


def test_a_call_lists_its_detections_before_its_risks():
    db = FakeDb(
        agents=[agent("t-a", "a", 1, "a-call")],
        llms=[llm("l1", 2, "a-call")],
        failures=[
            report("r1", "AA-1", "l1", level="risk"),
            report("r2", "ZZ-1", "l1", level="detection"),
            report("r3", "BB-1", "l1", level="detection"),
        ],
    )
    [turn] = fetch_agent_conversation(db, session_id="s").messages
    assert [(f.name, f.level) for f in turn.calls[0].cognitive_failures] == [
        ("BB-1", "detection"),
        ("ZZ-1", "detection"),
        ("AA-1", "risk"),
    ]


def test_failures_of_a_delegate_are_on_its_nested_calls():
    db = FakeDb(
        agents=[
            agent("t-claude", "claude", 1, "claude-call"),
            agent("t-gpt", "gpt", 3, "gpt-call", delegated_by="claude-call"),
        ],
        llms=[llm("l-gpt", 4, "gpt-call")],
        failures=[report("r1", "DC-4", "l-gpt"), report("r2", "CC-3", "gpt-call")],
    )
    [claude] = fetch_agent_conversation(db, session_id="s").messages
    [gpt] = [c for c in claude.calls if c.call_type == "agent"]
    assert [f.name for f in gpt.cognitive_failures] == ["CC-3"]
    assert [f.name for f in gpt.calls[0].cognitive_failures] == ["DC-4"]


def test_findings_without_a_call_or_matching_one_are_left_out():
    db = FakeDb(
        agents=[agent("t-a", "a", 1, "a-call")],
        failures=[report("r1", "CE-1", None), report("r2", "CE-1", "unknown-call")],
    )
    [turn] = fetch_agent_conversation(db, session_id="s").messages
    assert turn.cognitive_failures == []


def test_a_failing_failures_query_does_not_fail_the_conversation():
    class Broken(FakeDb):
        def execute(self, query, params=None):
            if "CognitiveFailureReport" in query:
                raise RuntimeError("boom")
            return super().execute(query, params)

    db = Broken(agents=[agent("t-a", "a", 1, "a-call")])
    [turn] = fetch_agent_conversation(db, session_id="s").messages
    assert turn.cognitive_failures == []
