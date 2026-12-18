# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""The whole pipeline against a hostile session: an LLM that always returns far more than it may, and a
session with many agent calls, LLM calls and tool calls with huge outputs. What is checked is the cost, not
the content: how many requests are made, and how big the biggest prompt is."""

from __future__ import annotations

import json
import logging
import re
import threading
from collections import Counter

from relation_fakes import pair_reply

from symbolic_extractor import SessionData, SessionTrajectory
from symbolic_extractor.limits import ExtractionLimits
from symbolic_extractor.llm import LLMReply, StructuredOutputReply
from symbolic_extractor.pipeline import build_pipeline
from symbolic_extractor.relations.common_knowledge import (
    DEFAULT_CLAIMS_PER_REQUEST,
    ClaimCheck,
    CommonKnowledgeOutputModel,
)
from symbolic_extractor.usage import LLMUsage

OVERFLOW = 100  # items the LLM returns whatever it was asked
BIG_OUTPUT = "x" * 200_000  # a tool result of 200 kB


def otel(system: str, *texts: str) -> str:
    parts = json.dumps([{"type": "text", "content": system}])
    messages = [{"role": "user", "parts": [{"type": "text", "content": t}]} for t in texts]
    return f"{parts}\n\n{json.dumps(messages)}"


class HostileLLM:
    """Answers every JSON request with ``OVERFLOW`` items of every kind (each extractor reads its own key) and
    no relation; every pair request gets "unrelated". Records the requests."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests: list[tuple[str, int]] = []  # (what, size of the prompt in characters)
        self.counter = 0

    def _record(self, system: str, size: int) -> None:
        with self.lock:
            self.requests.append((system.strip().splitlines()[0][:70], size))
            self.counter += 1

    def _items(self, key: str) -> list[dict]:
        with self.lock:
            n = self.counter
        texts = {
            "claims": lambda i: {
                "claim_text": f"Claim {n}-{i}.",
                "claim_force": "assertive",
                "claim_kind": "factual",
            },
            "tasks": lambda i: {"task_text": f"Task {n}-{i}."},
            "constraints": lambda i: {"constraint_text": f"Rule {n}-{i}."},
            "capabilities": lambda i: {"capability_text": f"Skill {n}-{i}."},
            "goals": lambda i: {"goal_text": f"Goal {n}-{i}.", "success_criteria": ["Done."]},
        }
        return [texts[key](i) for i in range(OVERFLOW)]

    def complete_json(self, system, user):
        self._record(system, len(user))
        data = {key: self._items(key) for key in ("claims", "tasks", "constraints", "capabilities")}
        data.update(
            goals=self._items("goals"),
            relations=[],
            implements=[],
            achieves=[],
            supports=[],
            arguments=[],
            fulfils=[],
            satisfied=False,
            status="set",
            reasoning="",
        )
        return LLMReply(data=data, usage=LLMUsage(calls=1, prompt_tokens=len(user) // 4))

    def complete_structured_output(self, llm_input, structured_output_schema):
        system, user = llm_input[0].content, llm_input[1].content
        self._record(system, len(user))
        if structured_output_schema is CommonKnowledgeOutputModel:
            # every claim answered, plus far more verdicts than there are claims
            numbers = range(1, len(re.findall(r"^C\d+\. ", user, re.MULTILINE)) + OVERFLOW)
            checks = [ClaimCheck(claim_number=n, verdict="unknown") for n in numbers]
            return StructuredOutputReply(
                raw_output=None,
                parsed_output=CommonKnowledgeOutputModel(checks=checks),
                parsing_error=None,
                usage=LLMUsage(),
            )
        return pair_reply("NO")


def hostile_session(agents: int, llm_per_agent: int, tools_per_agent: int):
    """A chain of ``agents`` agent calls. Each runs its ``tools_per_agent`` tools first, then its LLM calls,
    so every LLM call has all the tool results of its agent call in context."""
    agent_spans, llm_spans, tool_spans, steps = [], [], [], []
    clock = 0.0
    for a in range(agents):
        agent_id = f"a{a}"
        agent_spans.append(
            {
                "id": agent_id,
                "startTime": clock,
                "inputContent": f"input:user:Do the part {a} of the work.",
                "outputContent": f"output:agent{a}:done {a}",
            }
        )
        steps.append(
            {
                "call_id": agent_id,
                "kind": "agent",
                "agent_id": f"agent{a}",
                "parent_id": "",
                "start_time": clock,
            }
        )
        clock += 1
        for t in range(tools_per_agent):
            call_id = f"{agent_id}t{t}"
            tool_spans.append(
                {
                    "id": call_id,
                    "startTime": clock,
                    "toolName": "search",
                    "toolArguments": json.dumps({"query": f"q{t}"}),
                    "outputContent": json.dumps(f"{BIG_OUTPUT}{a}-{t}"),
                }
            )
            steps.append(
                {
                    "call_id": call_id,
                    "kind": "tool",
                    "parent_id": agent_id,
                    "start_time": clock,
                    "duration_ms": 100.0,
                }
            )
            clock += 1
        for n in range(llm_per_agent):
            call_id = f"{agent_id}l{n}"
            llm_spans.append(
                {
                    "id": call_id,
                    "startTime": clock,
                    "prompt": otel(f"You are agent{a}, a specialist.", "question"),
                    "completion": f"Answer {a}-{n}.",
                }
            )
            steps.append(
                {
                    "call_id": call_id,
                    "kind": "llm",
                    "parent_id": agent_id,
                    "start_time": clock,
                    "duration_ms": 100.0,
                }
            )
            clock += 1
    data = SessionData(
        session_id="s1",
        agent_spans=agent_spans,
        llm_spans=llm_spans,
        tool_spans=tool_spans,
        input_text="Plan the whole trip, under 1000 euros.",
        output_text="Here is the plan.",
    )
    return data, SessionTrajectory(session_id="s1", steps=steps)


def run(agents, llm_per_agent, tools_per_agent, limits=None):
    llm = HostileLLM()
    # one request per pair: the ceiling counts pairs, and the hostile LLM answers pair requests only
    pipeline = build_pipeline(
        llm, limits=limits, match_input_facts=False, fact_claims_per_request=1
    )
    data, trajectory = hostile_session(agents, llm_per_agent, tools_per_agent)
    result = pipeline.process(data, trajectory=trajectory)
    return llm, pipeline, result


def stages(llm):
    return Counter(what for what, _ in llm.requests)


def ceiling(agents, llm_per_agent, limits=None):
    """The most requests the limits allow: for each LLM call, its pairs, one claim extraction, one claim
    relation and a task-claim request per task; for each agent call, a task extraction and, per task, a
    relation to the tasks before it and one to the capabilities; and what is done once for the session or
    for each agent (goal, constraints, system tasks, constraints, capabilities)."""
    limits = limits or ExtractionLimits()
    checks = -(-limits.items_per_call // DEFAULT_CLAIMS_PER_REQUEST)
    per_llm_call = limits.fact_requests_per_node + 2 + limits.tasks_per_call + checks
    per_agent_call = 1 + 2 * limits.tasks_per_call + 3
    return agents * (llm_per_agent * per_llm_call + per_agent_call) + 2


SHAPES = [(3, 2, 3), (6, 2, 3), (12, 2, 3)]


def test_requests_and_prompts_stay_under_the_ceiling_whatever_the_llm_returns():
    for shape in SHAPES:
        llm, pipeline, result = run(*shape)
        assert not result.failures
        assert len(llm.requests) <= ceiling(shape[0], shape[1])
        # a tool output of 200 kB never reaches a prompt whole
        assert max(size for _, size in llm.requests) <= ExtractionLimits().fact_chars + 1000


def test_requests_grow_with_the_size_of_the_session_and_no_faster():
    totals = [len(run(*shape)[0].requests) for shape in SHAPES]

    # each shape doubles the number of agent calls: twice the requests, not more
    assert totals[1] <= 2.1 * totals[0]
    assert totals[2] <= 2.1 * totals[1]


def test_the_limits_make_a_difference():
    none = ExtractionLimits(
        items_per_call=None,
        tasks_per_call=None,
        claims_per_prompt=None,
        tasks_per_prompt=None,
        fact_chars=None,
        fact_requests_per_node=None,
    )
    bounded_llm, _, _ = run(2, 1, 1)
    unbounded_llm, _, _ = run(2, 1, 1, limits=none)

    # with the default limits of 50 a small session is cut less than with the old ones: 608 requests against 148
    assert len(unbounded_llm.requests) > 3 * len(bounded_llm.requests)
    assert max(s for _, s in unbounded_llm.requests) >= 200_000


def test_every_drop_is_warned_and_the_count_of_the_warnings_is_the_count_of_the_drops(caplog):
    caplog.set_level(logging.WARNING, logger="symbolic_extractor.limits")
    _, pipeline, _ = run(6, 2, 3)

    warned = Counter()
    for record in caplog.records:
        if record.name != "symbolic_extractor.limits":
            continue
        match = re.search(
            r"(\d+) of \d+ (?:characters )?dropped, over the limit (\w+)=", record.getMessage()
        )
        assert match, record.getMessage()
        warned[match.group(2)] += int(match.group(1))

    dropped = pipeline.bounds.dropped
    assert dropped and dict(warned) == dropped
    # what an LLM over-returns, the tool output and the tasks are all cut here
    assert {"items_per_call", "tasks_per_call", "fact_chars"} <= dropped.keys()
