"""``process`` sends the claim requests of all the LLM calls of a session together (they depend on their
node alone), and records the result as if the nodes had been done one after the other."""

from __future__ import annotations

import json
import logging
import threading
import time
import zlib

import pytest

from symbolic_extractor import SymbolicExtractor
from symbolic_extractor.concurrency import LLMExecutor
from symbolic_extractor.extractors import ClaimExtractionPrompt, ElementExtractor
from symbolic_extractor.llm import LLMReply
from symbolic_extractor.models import KGNode, SessionData
from symbolic_extractor.usage import LLMUsage

SYSTEM = json.dumps([{"type": "text", "content": "system prompt"}])


def call(index: int, completion: str) -> KGNode:
    messages = [{"role": "user", "parts": [{"type": "text", "content": f"question {index}"}]}]
    return KGNode(
        node_type="LLMCall",
        node={
            "id": f"l{index}",
            "startTime": float(index),
            "prompt": f"{SYSTEM}\n\n{json.dumps(messages)}",
            "completion": completion,
        },
    )


CALLS = [call(1, "Alpha is up."), call(2, "Beta is up. Gamma is down."), call(3, "Delta is up.")]


def session() -> SessionData:
    return SessionData(session_id="s1", llm_spans=[c.node for c in CALLS], tool_spans=[])


class ClaimLLM:
    """One claim per sentence of the output. With a ``barrier`` a request only goes on when all the
    requests of the session are in flight; ``fail_on`` makes the requests whose output has that text fail."""

    def __init__(self, barrier=None, fail_on=None):
        self.barrier = barrier
        self.fail_on = fail_on
        self.lock = threading.Lock()
        self.requests = 0

    def complete_json(self, system, user):
        with self.lock:
            self.requests += 1
        output = user.split("(extract claims from this) ===\n")[1].strip()
        if self.barrier is not None:
            self.barrier.wait(timeout=5)
        time.sleep(0.002 * (zlib.crc32(output.encode()) % 5))  # finish out of order
        if self.fail_on and self.fail_on in output:
            raise RuntimeError("proxy down")
        sentences = [s.strip() + "." for s in output.split(".") if s.strip()]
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


def extractor(llm, workers=1):
    return SymbolicExtractor(
        [ElementExtractor(llm, ClaimExtractionPrompt())], executor=LLMExecutor(workers)
    )


def texts(result):
    return {
        n.node_id: [c["claim_text"] for c in n.symbolic_state_elements["claims"]]
        for n in result.nodes
    }


def test_the_claim_requests_of_all_the_calls_are_in_flight_together():
    # The barrier opens only when the 3 requests wait at once: one node after the other would time out
    llm = ClaimLLM(barrier=threading.Barrier(3))
    result = extractor(llm, workers=3).process(session())
    assert result.failures == []
    assert texts(result) == {
        "l1": ["Alpha is up."],
        "l2": ["Beta is up.", "Gamma is down."],
        "l3": ["Delta is up."],
    }


def test_the_result_is_the_same_with_one_worker_and_with_several():
    one = extractor(ClaimLLM(), workers=1).process(session())
    many = extractor(ClaimLLM(), workers=6).process(session())
    assert many.model_dump(mode="json") == one.model_dump(mode="json")


def test_each_request_is_sent_once_and_counted_on_its_node():
    llm = ClaimLLM()
    result = extractor(llm, workers=4).process(session())
    assert llm.requests == 3
    assert {n.node_id: n.llm_usage["claims"].prompt_tokens for n in result.nodes} == {
        "l1": 10,
        "l2": 20,
        "l3": 10,
    }
    assert result.llm_usage.calls == 3
    assert result.llm_usage_by_stage["extract:claims"].calls == 3


def test_a_failed_request_costs_its_node_only(caplog):
    with caplog.at_level(logging.WARNING):
        result = extractor(ClaimLLM(fail_on="Gamma"), workers=3).process(session())
    assert texts(result) == {"l1": ["Alpha is up."], "l2": [], "l3": ["Delta is up."]}
    assert [(f.stage, f.node_id) for f in result.failures] == [("extract:claims", "l2")]
    assert "RuntimeError: proxy down" in result.failures[0].error


def test_the_extractor_can_serve_several_calls_at_once():
    extracted = ElementExtractor(ClaimLLM(), ClaimExtractionPrompt())
    results = []

    def run(node):
        results.append(extracted.extract_with_usage(node))

    threads = [threading.Thread(target=run, args=(node,)) for node in CALLS]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(len(claims) for claims, _ in results) == [1, 1, 2]
    assert sorted(usage.prompt_tokens for _, usage in results) == [10, 10, 20]
    assert extracted.usage.calls == 3  # the cumulative usage lost none of them


def test_a_fatal_error_stops_before_anything_is_recorded(monkeypatch):
    class Refused(Exception):
        pass

    monkeypatch.setattr(
        "symbolic_extractor.extractor.is_fatal_error", lambda e: isinstance(e, Refused)
    )

    class RefusingLLM(ClaimLLM):
        def complete_json(self, system, user):
            raise Refused("401")

    ex = extractor(RefusingLLM(), workers=3)
    with pytest.raises(Refused):
        ex.process(session())
    assert ex.store.by_kind("claims") == []
