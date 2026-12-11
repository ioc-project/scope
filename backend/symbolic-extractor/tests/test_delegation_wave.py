"""``process`` sends the requests that read the delegation briefs of a session together, after the claims
(the decision to read a brief needs the claims its caller generated), and records them as if the nodes
had been done one after the other."""

from __future__ import annotations

import threading
import time
import zlib

from symbolic_extractor import SymbolicExtractor
from symbolic_extractor.concurrency import LLMExecutor
from symbolic_extractor.extractors import (
    ClaimExtractionPrompt,
    DelegationClaimExtractor,
    ElementExtractor,
)
from symbolic_extractor.llm import LLMReply
from symbolic_extractor.models import SessionData, SessionTrajectory
from symbolic_extractor.usage import LLMUsage

RELAY = "The deploy was bad. Upstream is healthy."  # the two claims of the caller, as the brief restates them
FIRST, SECOND = "The deploy was bad.", "Upstream is healthy."


class SentenceLLM:
    """One claim per sentence of the text after the marker (the output of a call, or a brief). With a ``barrier``
    a request only goes on when that many requests are in flight at once; ``fail_on`` makes the requests whose
    text has that string fail."""

    def __init__(self, barrier=None, fail_on=None):
        self.barrier = barrier
        self.fail_on = fail_on
        self.lock = threading.Lock()
        self.texts: list[str] = []

    def complete_json(self, system, user):
        text = user.split("(extract claims from this) ===\n")[1].split("\n===")[0].strip()
        with self.lock:
            self.texts.append(text)
        if self.barrier is not None:
            self.barrier.wait(timeout=5)
        time.sleep(0.002 * (zlib.crc32(text.encode()) % 5))  # finish out of order
        if self.fail_on and self.fail_on in text:
            raise RuntimeError("proxy down")
        sentences = [s.strip() for s in text.replace(".", ".\n").splitlines() if s.strip()]
        claims = [
            {
                "claim_text": s,
                "claim_force": "assertive",
                "claim_kind": "factual",
                "verbatim_source": s,
            }
            for s in sentences
        ]
        return LLMReply(
            data={"claims": claims}, usage=LLMUsage(calls=1, prompt_tokens=10 * len(sentences))
        )


def agent_step(call_id, agent, start, output):
    return {
        "call_id": call_id,
        "kind": "agent",
        "agent_id": agent,
        "parent_id": "",
        "start_time": start,
        "duration_ms": 500,
        "output_text": output,
    }


def llm_step(call_id, parent, start):
    return {
        "call_id": call_id,
        "kind": "llm",
        "agent_id": "sre",
        "parent_id": parent,
        "start_time": start,
        "duration_ms": 500,
    }


# sre says two things in two LLM calls and delegates to three agents: the brief of the first restates both
# claims (nothing new to read), the other two carry their own text.
STEPS = [
    agent_step("a_sre", "sre", 0.0, "output:sre:delegate_to_telemetry"),
    llm_step("l1", "a_sre", 0.1),
    llm_step("l2", "a_sre", 1.0),
    agent_step("a_tel", "telemetry", 2.0, "output:telemetry:findings"),
    agent_step("a_back", "backend", 5.0, "output:backend:findings"),
    agent_step("a_db", "db", 6.0, "output:db:findings"),
]


def agent_span(call_id, agent, start, text):
    return {
        "id": call_id,
        "startTime": start,
        "agentName": agent,
        "inputContent": f"input:{agent}:{text}",
        "outputContent": f"output:{agent}:findings",
    }


def llm_span(call_id, start, completion):
    return {"id": call_id, "startTime": start, "prompt": "question", "completion": completion}


def session():
    return SessionData(
        session_id="s1",
        agent_spans=[
            agent_span("a_sre", "sre", 0.0, "the user request"),
            agent_span("a_tel", "telemetry", 2.0, f"{RELAY} Assess the risk."),
            agent_span("a_back", "backend", 5.0, "Latency is high. Check the database."),
            agent_span("a_db", "db", 6.0, "The disk is full. Check the logs."),
        ],
        llm_spans=[llm_span("l1", 0.1, FIRST), llm_span("l2", 1.0, SECOND)],
        tool_spans=[],
    )


def trajectory():
    return SessionTrajectory(session_id="s1", steps=STEPS)


def pipeline(claim_llm, brief_llm, workers=1):
    return SymbolicExtractor(
        [
            ElementExtractor(claim_llm, ClaimExtractionPrompt()),
            DelegationClaimExtractor(brief_llm),
        ],
        executor=LLMExecutor(workers),
    )


def briefs(result):
    return {
        n.node_id: [c["claim_text"] for c in n.symbolic_state_elements["delegation_claims"]]
        for n in result.nodes
        if n.node_type == "AgentCall"
    }


def test_the_briefs_that_have_something_to_read_are_in_flight_together():
    # The barrier opens only when two requests wait at once: one brief after the other would time out
    brief_llm = SentenceLLM(barrier=threading.Barrier(2))
    result = pipeline(SentenceLLM(), brief_llm, workers=4).process(
        session(), trajectory=trajectory()
    )
    assert result.failures == []
    assert briefs(result) == {
        "a_sre": [],
        "a_tel": [],  # relay: its claims are the ones sre already made
        "a_back": ["Latency is high.", "Check the database."],
        "a_db": ["The disk is full.", "Check the logs."],
    }
    assert sorted(brief_llm.texts) == [
        "Latency is high. Check the database.",
        "The disk is full. Check the logs.",
    ]


def test_the_decision_to_read_a_brief_uses_the_claims_of_the_caller():
    # One of the two claims of sre is lost (its request fails): the other one is still in the brief, a relay
    one_left = SentenceLLM()
    result = pipeline(SentenceLLM(fail_on="healthy"), one_left, workers=4).process(
        session(), trajectory=trajectory()
    )
    assert briefs(result)["a_tel"] == [] and len(one_left.texts) == 2

    # Both are lost: the caller made no claim, so the brief is not a relay and is read
    reading = SentenceLLM()
    result = pipeline(SentenceLLM(fail_on="."), reading, workers=4).process(
        session(), trajectory=trajectory()
    )
    assert len(reading.texts) == 3
    assert briefs(result)["a_tel"] == [
        "The deploy was bad.",
        "Upstream is healthy.",
        "Assess the risk.",
    ]


def test_the_result_is_the_same_with_one_worker_and_with_several():
    one = pipeline(SentenceLLM(), SentenceLLM(), workers=1).process(
        session(), trajectory=trajectory()
    )
    many = pipeline(SentenceLLM(), SentenceLLM(), workers=6).process(
        session(), trajectory=trajectory()
    )
    assert many.model_dump(mode="json") == one.model_dump(mode="json")


def test_the_result_is_the_same_when_requests_fail():
    for failing in ("Latency", "deploy"):
        one = pipeline(SentenceLLM(fail_on=failing), SentenceLLM(fail_on=failing), workers=1)
        many = pipeline(SentenceLLM(fail_on=failing), SentenceLLM(fail_on=failing), workers=6)
        expected = one.process(session(), trajectory=trajectory())
        got = many.process(session(), trajectory=trajectory())
        assert got.model_dump(mode="json") == expected.model_dump(mode="json")
        assert got.failures


def test_a_failed_brief_costs_its_node_only_and_its_usage_is_counted():
    result = pipeline(SentenceLLM(), SentenceLLM(fail_on="Latency"), workers=4).process(
        session(), trajectory=trajectory()
    )
    assert briefs(result)["a_back"] == [] and len(briefs(result)["a_db"]) == 2
    assert [(f.stage, f.node_id) for f in result.failures] == [
        ("extract:delegation_claims", "a_back")
    ]


def test_each_brief_is_sent_once_and_counted_on_its_node():
    brief_llm = SentenceLLM()
    extractor = pipeline(SentenceLLM(), brief_llm, workers=4)
    result = extractor.process(session(), trajectory=trajectory())
    assert len(brief_llm.texts) == 2
    per_node = {
        n.node_id: n.llm_usage["delegation_claims"].prompt_tokens
        for n in result.nodes
        if "delegation_claims" in n.llm_usage
    }
    assert per_node == {"a_back": 20, "a_db": 20}
    assert result.llm_usage_by_stage["extract:delegation_claims"].calls == 2
    assert extractor._extractors[1].usage.calls == 2  # the cumulative usage lost none of them


def test_a_failed_claim_request_is_not_hidden_by_the_wave():
    result = pipeline(SentenceLLM(fail_on="healthy"), SentenceLLM(), workers=4).process(
        session(), trajectory=trajectory()
    )
    assert [(f.stage, f.node_id) for f in result.failures] == [("extract:claims", "l2")]


def test_live_mode_still_reads_one_brief_at_a_time():
    brief_llm = SentenceLLM()
    extractor = DelegationClaimExtractor(brief_llm)
    node = next(n for n in session().nodes() if n.node_id == "a_back")
    claims = extractor.extract(node, None, trajectory=trajectory())
    assert [c.claim_text for c in claims] == ["Latency is high.", "Check the database."]
    assert extractor.last_usage.calls == 1 and extractor.usage.calls == 1
