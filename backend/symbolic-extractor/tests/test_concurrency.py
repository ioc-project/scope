"""``LLMExecutor`` and the concurrent extraction of the extractors of one node."""

import json
import logging
import threading
import time
import zlib

import httpx
import pytest
from openai import AuthenticationError

from symbolic_extractor import SymbolicExtractor
from symbolic_extractor.concurrency import CONCURRENCY_ENV, LLMExecutor
from symbolic_extractor.extractors import (
    AgentSystemPromptExtractor,
    ClaimExtractionPrompt,
    ElementExtractor,
    SystemCapabilityExtractor,
    SystemConstraintExtractor,
    SystemTaskExtractor,
)
from symbolic_extractor.llm import LLMReply
from symbolic_extractor.models import (
    ExtractionRequest,
    KGNode,
    SessionData,
    SessionTrajectory,
)
from symbolic_extractor.usage import LLMUsage

# --- the executor -------------------------------------------------------------------------


def test_results_come_back_in_submission_order_whatever_the_finish_order():
    def job(i, delay):
        def run():
            time.sleep(delay)
            return i

        return run

    executor = LLMExecutor(4)
    try:
        jobs = [job(0, 0.12), job(1, 0.0), job(2, 0.06), job(3, 0.0)]
        assert executor.run_all_or_raise(jobs) == [0, 1, 2, 3]
        assert [o.unwrap() for o in executor.run_all(jobs)] == [0, 1, 2, 3]
    finally:
        executor.shutdown()


@pytest.mark.parametrize("workers", [1, 3])
def test_run_all_keeps_the_error_of_a_job_without_affecting_the_others(workers):
    def boom():
        raise RuntimeError("boom")

    executor = LLMExecutor(workers)
    try:
        ok1, bad, ok2 = executor.run_all([lambda: 1, boom, lambda: 3])
    finally:
        executor.shutdown()
    assert (ok1.value, ok2.value) == (1, 3) and ok1.ok and ok2.ok
    assert not bad.ok and isinstance(bad.error, RuntimeError)
    with pytest.raises(RuntimeError, match="boom"):
        bad.unwrap()


def test_run_all_or_raise_raises_the_first_error_in_submission_order():
    def late_failure():
        time.sleep(0.1)
        raise ValueError("first")

    def early_failure():
        raise KeyError("second")

    executor = LLMExecutor(2)
    try:
        with pytest.raises(ValueError, match="first"):
            executor.run_all_or_raise([late_failure, early_failure])
    finally:
        executor.shutdown()


def test_without_a_pool_the_jobs_run_in_order_in_the_calling_thread_and_stop_at_the_first_error():
    ran = []

    def job(name, fail=False):
        def run():
            ran.append((name, threading.current_thread()))
            if fail:
                raise RuntimeError(name)

        return run

    executor = LLMExecutor(1)
    with pytest.raises(RuntimeError, match="b"):
        executor.run_all_or_raise([job("a"), job("b", fail=True), job("c")])
    assert [name for name, _ in ran] == ["a", "b"]
    assert all(thread is threading.current_thread() for _, thread in ran)


def test_the_number_of_jobs_in_flight_is_capped_by_the_pool():
    lock, state = threading.Lock(), {"now": 0, "max": 0}

    def job():
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.03)
        with lock:
            state["now"] -= 1

    executor = LLMExecutor(3)
    try:
        executor.run_all_or_raise([job] * 9)
    finally:
        executor.shutdown()
    assert 2 <= state["max"] <= 3


def test_the_size_comes_from_the_environment_and_defaults_to_sequential(monkeypatch):
    monkeypatch.delenv(CONCURRENCY_ENV, raising=False)
    assert LLMExecutor.from_env().max_workers == 1
    monkeypatch.setenv(CONCURRENCY_ENV, " 4 ")
    executor = LLMExecutor.from_env()
    assert executor.max_workers == 4
    executor.shutdown()
    for bad in ("many", "0", "-2"):
        monkeypatch.setenv(CONCURRENCY_ENV, bad)
        with pytest.raises(ValueError):
            LLMExecutor.from_env()


# --- the extractors of one node -----------------------------------------------------------

ROLE = "You are an itinerary specialist. Find routes and report their travel times."


def otel(system=ROLE):
    parts = json.dumps([{"type": "text", "content": system}])
    return (
        f"{parts}\n\n{json.dumps([{'role': 'user', 'parts': [{'type': 'text', 'content': 'q'}]}])}"
    )


STEPS = [
    {"call_id": "a1", "kind": "agent", "agent_id": "itinerary", "parent_id": "", "start_time": 0.5},
    {"call_id": "l1", "kind": "llm", "agent_id": "itinerary", "parent_id": "a1", "start_time": 1.0},
    {"call_id": "a2", "kind": "agent", "agent_id": "moderator", "parent_id": "", "start_time": 1.5},
    {"call_id": "l2", "kind": "llm", "agent_id": "moderator", "parent_id": "a2", "start_time": 2.0},
    {"call_id": "a3", "kind": "agent", "agent_id": "itinerary", "parent_id": "", "start_time": 3.0},
    {"call_id": "l3", "kind": "llm", "agent_id": "itinerary", "parent_id": "a3", "start_time": 3.5},
]


def trajectory():
    return SessionTrajectory(session_id="s1", steps=STEPS)


def session():
    def agent(call_id, start):
        return {
            "id": call_id,
            "startTime": start,
            "inputContent": "input:x:do it",
            "outputContent": "output:x:done",
        }

    return SessionData(
        session_id="s1",
        agent_spans=[agent("a1", 0.5), agent("a2", 1.5), agent("a3", 3.0)],
        llm_spans=[
            {
                "id": "l1",
                "startTime": 1.0,
                "prompt": otel(ROLE),
                "completion": "Hotel Alfama is free.",
            },
            {
                "id": "l2",
                "startTime": 2.0,
                "prompt": otel("You are a moderator."),
                "completion": "The route is 10 km.",
            },
            {"id": "l3", "startTime": 3.5, "prompt": otel(ROLE), "completion": "Done, thank you."},
        ],
    )


class KindLLM:
    """Answers each kind of request from its prompt, whatever the order, with a delay that varies by
    request so that concurrent requests finish out of order. ``barrier`` (optional) makes each request
    wait for the others of the same node: it only passes if they really are in flight together."""

    def __init__(self, barrier=None):
        self.barrier = barrier
        self.lock = threading.Lock()
        self.calls = []

    def complete_json(self, system, user):
        with self.lock:
            self.calls.append(user)
        if self.barrier is not None:
            self.barrier.wait()
        time.sleep(0.002 * (zlib.crc32(user.encode()) % 7))
        agent = next((line[7:] for line in user.splitlines() if line.startswith("Agent: ")), "?")
        if '{"claims"' in system:
            data = {
                "claims": [
                    {
                        "claim_text": f"A claim about call {user.splitlines()[0]}.",
                        "claim_force": "assertive",
                        "claim_kind": "factual",
                        "verbatim_source": None,
                        "tool_call_ids": [],
                    }
                ]
            }
        elif '{"tasks"' in system:
            data = {"tasks": [{"task_text": f"Do the work of {agent}.", "acceptance_criteria": []}]}
        elif '{"capabilities"' in system:
            data = {"capabilities": [{"capability_text": f"{agent} can find routes."}]}
        else:
            data = {"constraints": [{"constraint_text": f"{agent} must be concise."}]}
        return LLMReply(data=data, usage=LLMUsage(calls=1, prompt_tokens=10, completion_tokens=2))


def pipeline(llm, executor=None):
    return SymbolicExtractor(
        extractors=[
            ElementExtractor(llm, ClaimExtractionPrompt()),
            AgentSystemPromptExtractor(),
            SystemTaskExtractor(llm),
            SystemConstraintExtractor(llm),
            SystemCapabilityExtractor(llm),
        ],
        executor=executor,
    )


def test_a_pool_gives_the_same_result_as_sequential_requests():
    sequential = pipeline(KindLLM()).process(session(), trajectory=trajectory())
    executor = LLMExecutor(8)
    try:
        concurrent = pipeline(KindLLM(), executor).process(session(), trajectory=trajectory())
    finally:
        executor.shutdown()

    assert concurrent.model_dump(mode="json") == sequential.model_dump(mode="json")
    first = {n.node_id: n for n in concurrent.nodes}["l1"]
    assert list(first.symbolic_state_elements) == [
        "claims",
        "system_prompts",
        "system_tasks",
        "constraints",
        "capabilities",
    ]  # the order of the extractors, not of the requests
    assert (
        concurrent.llm_usage.calls == 3 + 2 * 3
    )  # claims of 3 calls, 3 requests for each of 2 agents


def test_the_extractors_of_a_node_have_their_requests_in_flight_together():
    # claims, system tasks, constraints and capabilities of the first call of an agent: 4 requests
    # that wait for each other, so they pass the barrier only when they run at the same time
    barrier = threading.Barrier(4, timeout=10)
    llm = KindLLM(barrier)
    executor = LLMExecutor(4)
    try:
        node = KGNode(
            node_type="LLMCall",
            node={
                "id": "l1",
                "startTime": 1.0,
                "prompt": otel(ROLE),
                "completion": "Hotel Alfama is free.",
            },
        )
        result = pipeline(llm, executor).live_process(
            node, ExtractionRequest(session_id="s1"), trajectory()
        )
    finally:
        executor.shutdown()

    elements = result.nodes[0].symbolic_state_elements
    assert [
        len(elements[k]) for k in ("claims", "system_tasks", "constraints", "capabilities")
    ] == [1] * 4
    assert len(llm.calls) == 4


def test_a_failing_request_of_the_second_wave_is_skipped_and_reported(caplog):
    class Failing(KindLLM):
        def complete_json(self, system, user):
            if '{"capabilities"' in system:
                raise RuntimeError("endpoint down")
            return super().complete_json(system, user)

    executor = LLMExecutor(4)
    p = pipeline(Failing(), executor)
    try:
        node = KGNode(
            node_type="LLMCall",
            node={
                "id": "l1",
                "startTime": 1.0,
                "prompt": otel(ROLE),
                "completion": "Hotel Alfama is free.",
            },
        )
        with caplog.at_level(logging.WARNING):
            result = p.live_process(node, ExtractionRequest(session_id="s1"), trajectory())
    finally:
        executor.shutdown()

    elements = result.nodes[0].symbolic_state_elements
    assert elements["capabilities"] == []  # the one that failed
    assert [len(elements[k]) for k in ("claims", "system_tasks", "constraints")] == [1] * 3
    assert {s.kind for s in p.store} == {"system_prompts", "claims", "system_tasks", "constraints"}
    assert [(f.stage, f.node_id) for f in result.failures] == [("extract:capabilities", "l1")]
    assert "RuntimeError: endpoint down" in result.failures[0].error
    assert "1 requests failed" in caplog.text and "extract:capabilities" in caplog.text
    assert result.llm_usage.calls == 3  # the failed request made no reply, the others are counted


def test_a_refused_credential_is_not_skipped():
    class Refused(KindLLM):
        def complete_json(self, system, user):
            if '{"tasks"' in system:
                raise AuthenticationError(
                    "bad key",
                    response=httpx.Response(401, request=httpx.Request("POST", "http://llm")),
                    body=None,
                )
            return super().complete_json(system, user)

    executor = LLMExecutor(4)
    p = pipeline(Refused(), executor)
    try:
        node = KGNode(
            node_type="LLMCall",
            node={
                "id": "l1",
                "startTime": 1.0,
                "prompt": otel(ROLE),
                "completion": "Hotel Alfama is free.",
            },
        )
        with pytest.raises(AuthenticationError):
            p.live_process(node, ExtractionRequest(session_id="s1"), trajectory())
    finally:
        executor.shutdown()
    assert [s.kind for s in p.store] == ["system_prompts"]  # nothing of the second wave is recorded
