"""``process`` sends the relation requests of all the nodes of a session together (no request reads what
another one records), and records the answers in node order, as if the nodes had been done one by one."""

from __future__ import annotations

import logging
import threading
import time
import zlib

from symbolic_extractor import SymbolicExtractor, SymbolicSessionStore
from symbolic_extractor.concurrency import LLMExecutor
from symbolic_extractor.llm import LLMReply
from symbolic_extractor.models import AnnotatedNode, Claim, ExtractionResult
from symbolic_extractor.relations import CONFLICTS_WITH, ClaimRelationExtractor
from symbolic_extractor.usage import LLMUsage

NODES = ["l1", "l2", "l3"]


def claim(cid: str, text: str) -> Claim:
    return Claim(
        id=cid, claim_text=text, claim_force="assertive", claim_kind="factual", verbatim_source=text
    )


def session() -> tuple[SymbolicSessionStore, ExtractionResult]:
    """Each node has two claims, the second one conflicts with the first."""
    store = SymbolicSessionStore("s1")
    nodes = []
    for node_id in NODES:
        ids = [f"{node_id}a", f"{node_id}b"]
        for cid in ids:
            store.add("claims", claim(cid, f"claim {cid}"), node_id)
        nodes.append(
            AnnotatedNode(
                node_type="LLMCall",
                node={"id": node_id},
                symbolic_state_elements={"claims": [{"id": cid} for cid in ids]},
            )
        )
    return store, ExtractionResult(session_id="s1", nodes=nodes)


class RelationLLM:
    """Says the second new claim conflicts with the first, after a delay that depends on the prompt. With a
    ``barrier`` a request only goes on when all the requests are in flight; ``fail_on`` makes the requests
    whose prompt has that text fail."""

    def __init__(self, barrier=None, fail_on=None):
        self.barrier = barrier
        self.fail_on = fail_on
        self.lock = threading.Lock()
        self.requests = 0

    def complete_json(self, system, user):
        with self.lock:
            self.requests += 1
        if self.barrier is not None:
            self.barrier.wait(timeout=5)
        time.sleep(0.002 * (zlib.crc32(user.encode()) % 5))  # finish out of order
        if self.fail_on and self.fail_on in user:
            raise RuntimeError("proxy down")
        return LLMReply(
            data={"relations": [{"new": "N2", "other": "N1", "relation": "conflict"}]},
            usage=LLMUsage(calls=1, prompt_tokens=10),
        )


def run(llm, workers=1):
    store, result = session()
    extractor = SymbolicExtractor(
        relation_extractors=[ClaimRelationExtractor(llm)], executor=LLMExecutor(workers)
    )
    extractor.store = store
    extractor._extract_relations(result, store)
    return extractor, store, result


def test_the_relation_requests_of_all_the_nodes_are_in_flight_together():
    # The barrier opens only when the 3 requests wait at once: one node after the other would time out
    llm = RelationLLM(barrier=threading.Barrier(3))
    extractor, store, result = run(llm, workers=3)
    assert extractor._failures == []
    for node_id in NODES:
        assert store.related(CONFLICTS_WITH, f"{node_id}b") == [f"{node_id}a"]
    assert [n.symbolic_state_elements["claims"][1]["conflicts_with"] for n in result.nodes] == [
        [f"{node_id}a"] for node_id in NODES
    ]


def test_the_result_is_the_same_with_one_worker_and_with_several():
    _, one_store, one = run(RelationLLM(), workers=1)
    _, many_store, many = run(RelationLLM(), workers=6)
    assert many.model_dump(mode="json") == one.model_dump(mode="json")
    assert many_store.edges() == one_store.edges()


def test_each_request_is_sent_once_and_counted():
    llm = RelationLLM()
    _, _, result = run(llm, workers=4)
    assert llm.requests == 3
    assert result.llm_usage.calls == 3
    assert result.llm_usage_by_stage["ClaimRelationExtractor"].calls == 3
    assert result.llm_usage_by_element["relations"].calls == 3


def test_a_failed_request_costs_its_node_only(caplog):
    with caplog.at_level(logging.DEBUG):
        extractor, store, result = run(RelationLLM(fail_on="claim l2a"), workers=3)
    assert [(f.stage, f.node_id) for f in extractor._failures] == [("ClaimRelationExtractor", "l2")]
    by_node = {n.node_id: n.symbolic_state_elements["claims"] for n in result.nodes}
    assert "conflicts_with" not in by_node["l2"][1]
    assert by_node["l1"][1]["conflicts_with"] == ["l1a"]
    assert by_node["l3"][1]["conflicts_with"] == ["l3a"]
    assert store.related(CONFLICTS_WITH, "l2b") == []
