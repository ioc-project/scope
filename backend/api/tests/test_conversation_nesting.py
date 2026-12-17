#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent conversation nests a delegate's turn inside the turn that delegated to it."""

from __future__ import annotations

from scope.client.sessions import fetch_agent_conversation


class FakeDb:
    """Answers each of the conversation's four Cypher queries with canned rows."""

    def __init__(self, agents, llms=(), tools=(), handoffs=()):
        self.rows = {
            "(ac:AgentCall)\n": list(agents),
            "(lc:LLMCall)": list(llms),
            "(tc:ToolCall)": list(tools),
            "(pc:ProcessingCall)": list(handoffs),
        }

    def execute(self, query, params=None):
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
