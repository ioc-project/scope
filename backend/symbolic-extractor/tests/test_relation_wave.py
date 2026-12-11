"""The relation judgements of a node sent as one wave: the requests are in flight together, the result does
not depend on the executor, and a request that fails is skipped, reported and still paid for."""

import json
import logging
import re
import threading
import time
import zlib

import pytest
from relation_fakes import group_reply, pair_reply, text_of

from symbolic_extractor import ExtractionRequest, SymbolicExtractor
from symbolic_extractor.comparison import annotate_same_claims
from symbolic_extractor.concurrency import LLMExecutor
from symbolic_extractor.embeddings import TextEmbedder
from symbolic_extractor.extractors import (
    ClaimExtractionPrompt,
    ElementExtractor,
    ToolResultFactExtractor,
)
from symbolic_extractor.llm import LLMReply
from symbolic_extractor.models import (
    AgentCapability,
    AnnotatedNode,
    Claim,
    ExtractionResult,
    KGNode,
    SessionData,
    SessionTrajectory,
    Task,
)
from symbolic_extractor.relations import (
    SUPPORTED_BY,
    SUPPORTS,
    CapabilityTaskRelationExtractor,
    ClaimRelationExtractor,
    FactClaimLinker,
)
from symbolic_extractor.store import HAS_CAPABILITY, SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage

SYSTEM = json.dumps([{"type": "text", "content": "system prompt"}])
REQUEST = ExtractionRequest(session_id="s1")
FARE, TAX = "Fare: $75", "Tax: $5"
FARE_CLAIM, TAX_CLAIM = "The fare is $75.", "The tax is $5."


def llm_input(*texts, tool_responses=()):
    messages = [{"role": "user", "parts": [{"type": "text", "content": t}]} for t in texts]
    messages += [
        {"role": "tool", "parts": [{"type": "tool_call_response", "id": "x", "response": r}]}
        for r in tool_responses
    ]
    return f"{SYSTEM}\n\n{json.dumps(messages)}"


# Agent a1: l1 states a claim, two tools give a fact each, l2 states two claims (one per sentence).
L1 = KGNode(
    node_type="LLMCall",
    node={
        "id": "l1",
        "startTime": 1.0,
        "prompt": llm_input("q"),
        "completion": "Hotel Alfama is free.",
    },
)
T1 = KGNode(
    node_type="ToolCall", node={"id": "t1", "startTime": 2.0, "outputContent": json.dumps(FARE)}
)
T2 = KGNode(
    node_type="ToolCall", node={"id": "t2", "startTime": 2.5, "outputContent": json.dumps(TAX)}
)
L2 = KGNode(
    node_type="LLMCall",
    node={
        "id": "l2",
        "startTime": 3.0,
        "prompt": llm_input("q", "Hotel Alfama is free.", tool_responses=[FARE, TAX]),
        "completion": f"{FARE_CLAIM} {TAX_CLAIM}",
    },
)
NODES = [L1, T1, T2, L2]
STEPS = [
    {"call_id": "a1", "kind": "agent", "agent_id": "a", "parent_id": "", "start_time": 0.5},
    {"call_id": "l1", "kind": "llm", "parent_id": "a1", "start_time": 1.0, "duration_ms": 100.0},
    {"call_id": "t1", "kind": "tool", "parent_id": "a1", "start_time": 2.0, "duration_ms": 100.0},
    {"call_id": "t2", "kind": "tool", "parent_id": "a1", "start_time": 2.5, "duration_ms": 100.0},
    {"call_id": "l2", "kind": "llm", "parent_id": "a1", "start_time": 3.0, "duration_ms": 100.0},
]


def trajectory():
    return SessionTrajectory(session_id="s1", steps=STEPS)


def session():
    return SessionData(session_id="s1", llm_spans=[L1.node, L2.node], tool_spans=[T1.node, T2.node])


class SentenceLLM:
    """The claim extractor: one claim per sentence of the output of the call."""

    def complete_json(self, system, user):
        output = user.split("(extract claims from this) ===\n")[1].strip()
        claims = [
            {
                "claim_text": sentence,
                "claim_force": "assertive",
                "claim_kind": "factual",
                "verbatim_source": sentence,
            }
            for sentence in (s.strip() + "." for s in output.split(".") if s.strip())
        ]
        return LLMReply(data={"claims": claims}, usage=LLMUsage(calls=1, prompt_tokens=10))


class Waiting:
    """What the relation LLMs have in common: an optional barrier that only opens when all the requests of
    the wave are in flight, and a delay that depends on the request so that they finish out of order."""

    def __init__(self, barrier=None):
        self.barrier = barrier
        self.lock = threading.Lock()
        self.prompts = []

    def _wait(self, user):
        with self.lock:
            self.prompts.append(user)
        if self.barrier is not None:
            self.barrier.wait()
        time.sleep(0.002 * (zlib.crc32(user.encode()) % 7))


class PairLLM(Waiting):
    """The fact-claim linker: YES or NO from the prompt; ``fail_on`` makes the requests about a claim fail."""

    def __init__(self, barrier=None, fail_on=None):
        super().__init__(barrier)
        self.fail_on = fail_on

    def complete_structured_output(self, llm_input, structured_output_schema):
        _, user = text_of(llm_input)
        self._wait(user)
        if self.fail_on and self.fail_on in user:
            raise RuntimeError("proxy down")
        return pair_reply(zlib.crc32(user.encode()) % 2 == 1)


class RelationLLM(Waiting):
    """The claim relation extractor: the first new claim derives from the first earlier one, or an unusable
    reply when ``broken``."""

    def __init__(self, barrier=None, broken=False):
        super().__init__(barrier)
        self.broken = broken

    def complete_json(self, system, user):
        self._wait(user)
        data = (
            {"nope": 1}
            if self.broken
            else {"relations": [{"new": "N1", "other": "E1", "relation": "contributes"}]}
        )
        return LLMReply(data=data, usage=LLMUsage(calls=1, prompt_tokens=50, completion_tokens=5))


def pipeline(pair_llm, relation_llm, executor=None, embedder=None, claims_per_request=1):
    return SymbolicExtractor(
        [ElementExtractor(SentenceLLM(), ClaimExtractionPrompt()), ToolResultFactExtractor()],
        embedder=embedder,
        relation_extractors=[
            FactClaimLinker(pair_llm, max_claims_per_request=claims_per_request),
            ClaimRelationExtractor(relation_llm),
        ],
        executor=executor,
    )


def replay(extractor):
    return [extractor.live_process(node, REQUEST, trajectory()) for node in NODES]


def l2_claims(result):
    return {c["claim_text"]: c for c in result.nodes[0].symbolic_state_elements["claims"]}


# --- the wave -----------------------------------------------------------------------------


def test_the_requests_of_a_node_are_in_flight_together():
    # l2 has two claims and two facts in their context: 4 pairs, and one request for the claims. They wait for
    # each other at a barrier of 5: it opens only if all of them run at the same time
    barrier = threading.Barrier(5, timeout=10)
    pairs, relations = PairLLM(barrier), RelationLLM(barrier)
    executor = LLMExecutor(5)
    try:
        last = replay(pipeline(pairs, relations, executor))[-1]
    finally:
        executor.shutdown()
    assert len(pairs.prompts) == 4 and len(relations.prompts) == 1
    assert last.llm_usage_by_element["relations"].calls == 5
    assert all("supported_by" in c for c in l2_claims(last).values())


def test_capabilities_are_judged_in_the_same_wave_as_each_other():
    barrier = threading.Barrier(2, timeout=10)

    class SupportsLLM(Waiting):
        def complete_json(self, system, user):
            self._wait(user)
            return LLMReply(
                data={"supports": ["C1"], "reasoning": "a route"}, usage=LLMUsage(calls=1)
            )

    llm = SupportsLLM(barrier)
    store = SymbolicSessionStore("s1")
    store.add(
        "capabilities",
        AgentCapability(
            id="c1",
            capability_text="Find routes.",
            agent_id="a",
            system_prompt_id="p1",
            read_from="l1",
        ),
        "l1",
    )
    for call in ("a1", "a2"):
        store.link(HAS_CAPABILITY, call, "c1")
        store.add("tasks", Task(id=f"t-{call}", task_text=f"Route {call}", owned_by=call), call)
    executor = LLMExecutor(2)
    extractor = SymbolicExtractor(
        relation_extractors=[CapabilityTaskRelationExtractor(llm)], executor=executor
    )
    result = ExtractionResult(
        session_id="s1", nodes=[AnnotatedNode(node_type="AgentCall", node={"id": "a1"})]
    )
    try:
        extractor._evaluate_capabilities(result, store)
    finally:
        executor.shutdown()

    assert [e.task_id for e in extractor.capability_evaluations] == ["t-a1", "t-a2"]
    assert store.related(SUPPORTS, "c1") == ["t-a1", "t-a2"]
    assert result.llm_usage.calls == 2


@pytest.mark.parametrize("embedder", [False, True])
def test_the_result_does_not_depend_on_the_executor(embedder):
    class Backend:
        model_id = "fake"

        def encode(self, sentences):
            return [[1.0, 0.0] if "Alfama" in s else [0.0, 1.0] for s in sentences]

    def run(executor):
        extractor = pipeline(
            PairLLM(), RelationLLM(), executor, TextEmbedder(Backend()) if embedder else None
        )
        live = [r.model_dump(mode="json") for r in replay(extractor)]
        whole = pipeline(
            PairLLM(), RelationLLM(), executor, TextEmbedder(Backend()) if embedder else None
        ).process(session(), trajectory=trajectory())
        return live, whole.model_dump(mode="json")

    sequential = run(None)
    executor = LLMExecutor(8)
    try:
        concurrent = run(executor)
    finally:
        executor.shutdown()
    assert concurrent == sequential
    assert any(
        "supported_by" in c
        for r in sequential[0]
        for n in r["nodes"]
        for c in n["symbolic_state_elements"].get("claims", [])
    )


# --- a request that fails ----------------------------------------------------------------


@pytest.mark.parametrize("workers", [1, 4])
def test_a_failed_pair_costs_the_claim_its_supported_by_and_nothing_else(workers, caplog):
    executor = LLMExecutor(workers)
    extractor = pipeline(PairLLM(fail_on=TAX_CLAIM), RelationLLM(), executor)
    try:
        with caplog.at_level(logging.WARNING):
            *_, last = replay(extractor)
    finally:
        executor.shutdown()

    claims = l2_claims(last)
    assert "supported_by" in claims[FARE_CLAIM] and "supported_by" not in claims[TAX_CLAIM]
    assert "derived_from" in claims[FARE_CLAIM]  # the claim relations did not suffer from it
    # one failure for each of the two facts compared with the claim that failed, all named in one warning
    assert [(f.stage, f.node_id, f.target) for f in last.failures] == [
        ("FactClaimLinker", "l2", claims[TAX_CLAIM]["id"])
    ] * 2
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "2 requests failed" in warnings[0].getMessage()
    # the failed requests made no reply: 2 pairs + 1 for the claims
    assert last.llm_usage_by_element["relations"].calls == 3
    store = extractor.store
    fare = store.claims_for_node("l2")[0]
    assert fare.element.claim_text == FARE_CLAIM
    assert set(store.related(SUPPORTED_BY, fare.id)) <= {s.id for s in store.by_kind("facts")}


@pytest.mark.parametrize("workers", [1, 6])
@pytest.mark.parametrize("session_mode", ["live", "process"])
def test_the_usage_counts_every_request_that_got_a_reply(workers, session_mode):
    """The totals of the result equal the replies the LLMs sent, in a pool or not, also when a relation reply
    is unusable (asked twice) and when a pair request fails without a reply (not counted: nothing was billed)."""

    class CountingSentenceLLM(SentenceLLM):
        replies = 0

        def complete_json(self, system, user):
            reply = super().complete_json(system, user)
            type(self).replies += 1
            return reply

    class CountingPairLLM(PairLLM):
        replies = 0

        def complete_structured_output(self, llm_input, structured_output_schema):
            reply = super().complete_structured_output(llm_input, structured_output_schema)
            type(self).replies += 1
            return reply

    class CountingRelationLLM(RelationLLM):
        replies = 0

        def complete_json(self, system, user):
            reply = super().complete_json(system, user)
            type(self).replies += 1
            return reply

    executor = LLMExecutor(workers)
    extractor = SymbolicExtractor(
        [
            ElementExtractor(CountingSentenceLLM(), ClaimExtractionPrompt()),
            ToolResultFactExtractor(),
        ],
        relation_extractors=[
            FactClaimLinker(CountingPairLLM(fail_on=TAX_CLAIM)),
            ClaimRelationExtractor(CountingRelationLLM(broken=True)),
        ],
        executor=executor,
    )
    try:
        if session_mode == "live":
            results = replay(extractor)
        else:
            results = [extractor.process(session(), trajectory=trajectory())]
    finally:
        executor.shutdown()

    replies = CountingSentenceLLM.replies + CountingPairLLM.replies + CountingRelationLLM.replies
    assert (
        replies == 2 + 2 + 2
    )  # two claim extractions, the 2 pairs of the claim that did not fail, 2 replies
    assert sum(r.llm_usage.calls for r in results) == replies
    by_element = {}
    for r in results:
        for key, usage in r.llm_usage_by_element.items():
            by_element[key] = by_element.get(key, 0) + usage.calls
    assert by_element == {"claims": 2, "relations": 4}  # the by-element parts add up to the total
    by_stage = {}
    for r in results:
        assert sum(u.calls for u in r.llm_usage_by_stage.values()) == r.llm_usage.calls
        for stage, usage in r.llm_usage_by_stage.items():
            by_stage[stage] = by_stage.get(stage, 0) + usage.calls
    assert by_stage == {  # the relations split by the extractor that asked
        "extract:claims": 2,
        "FactClaimLinker": 2,
        "ClaimRelationExtractor": 2,
    }


def test_a_request_that_failed_after_replying_is_still_in_the_usage():
    relations = RelationLLM(broken=True)
    extractor = pipeline(PairLLM(), relations)
    *_, last = replay(extractor)

    assert len(relations.prompts) == 2  # asked again, then given up
    assert [(f.stage, f.target) for f in last.failures] == [("ClaimRelationExtractor", "l2")]
    assert "ValueError" in last.failures[0].error
    assert last.llm_usage_by_element["relations"].calls == 4 + 2  # the 4 pairs and both replies
    claims = l2_claims(last)
    assert all("conflicts_with" not in c and "derived_from" not in c for c in claims.values())
    assert all("supported_by" in c for c in claims.values())  # the pairs were judged


def test_the_session_goes_on_with_the_failures_in_the_result():
    extractor = pipeline(PairLLM(fail_on=FARE_CLAIM), RelationLLM(broken=True))
    result = extractor.process(session(), trajectory=trajectory())

    assert [f.stage for f in result.failures] == ["FactClaimLinker"] * 2 + [
        "ClaimRelationExtractor"
    ]
    nodes = {n.node_id: n for n in result.nodes}
    assert len(nodes["l2"].symbolic_state_elements["claims"]) == 2  # nothing was lost
    # a new step starts without the failures of the last one
    assert (
        pipeline(PairLLM(), RelationLLM()).process(session(), trajectory=trajectory()).failures
        == []
    )


def test_a_refused_credential_ends_the_extraction():
    import httpx
    from openai import AuthenticationError

    class Refused(PairLLM):
        def complete_structured_output(self, llm_input, structured_output_schema):
            raise AuthenticationError(
                "bad key",
                response=httpx.Response(401, request=httpx.Request("POST", "http://llm")),
                body=None,
            )

    extractor = pipeline(Refused(), RelationLLM())
    with pytest.raises(AuthenticationError):
        replay(extractor)
    # nothing of the wave was recorded
    assert [e for e in extractor.store.edges() if e.edge_type == SUPPORTED_BY] == []


# --- a fact with a group of claims in one request -----------------------------------------


class AmountLLM(Waiting):
    """The fact-claim linker, for a pair or for a fact with a group of claims: a claim is derived from a fact
    when every amount of money it states is in the fact. ``skip`` leaves the claims that contain that text
    out of the reply to a group; ``fail_on`` makes every request that holds that text fail."""

    def __init__(self, barrier=None, skip=None, fail_on=None):
        super().__init__(barrier)
        self.skip, self.fail_on = skip, fail_on

    @staticmethod
    def _derived(fact, claim):
        return all(
            re.search(re.escape(amount) + r"(?!\d)", fact) for amount in re.findall(r"\$\d+", claim)
        )

    def complete_structured_output(self, llm_input, structured_output_schema):
        _, user = text_of(llm_input)
        self._wait(user)
        if self.fail_on and self.fail_on in user:
            raise RuntimeError("proxy down")
        fact = user.split("=== FACT ===\n")[1].split("\n\n=== CLAIM")[0]
        if "=== CLAIMS ===" in user:
            lines = user.split("=== CLAIMS ===\n")[1].strip().splitlines()
            labelled = [line.split(". ", 1) for line in lines]
            return group_reply(
                [
                    (int(label.removeprefix("C")), self._derived(fact, claim))
                    for label, claim in labelled
                    if not (self.skip and self.skip in claim)
                ]
            )
        claim = user.split("=== CLAIM ===\n")[1]
        return pair_reply(self._derived(fact, claim))


def supported(result):
    return {t: len(c["supported_by"]) for t, c in l2_claims(result).items() if "supported_by" in c}


@pytest.mark.parametrize("workers", [1, 6])
def test_a_fact_with_its_claims_in_one_request_gives_the_links_of_a_request_for_each_pair(workers):
    executor = LLMExecutor(workers)
    one_by_one, grouped = AmountLLM(), AmountLLM()
    try:
        single = replay(pipeline(one_by_one, RelationLLM(), executor))[-1]
        group = replay(pipeline(grouped, RelationLLM(), executor, claims_per_request=2))[-1]
    finally:
        executor.shutdown()

    assert supported(single) == {FARE_CLAIM: 1, TAX_CLAIM: 1}  # each claim by its own fact
    assert supported(group) == supported(single)
    assert [c["supported_by"] for c in l2_claims(group).values()] == [
        c["supported_by"] for c in l2_claims(single).values()
    ]
    assert len(one_by_one.prompts) == 4 and len(grouped.prompts) == 2  # one request for each fact
    assert all(FARE_CLAIM in p and TAX_CLAIM in p for p in grouped.prompts)
    assert single.llm_usage_by_stage["FactClaimLinker"].calls == 4
    assert group.llm_usage_by_stage["FactClaimLinker"].calls == 2
    assert group.failures == []


def test_the_result_with_groups_does_not_depend_on_the_executor():
    def run(executor):
        live = replay(pipeline(AmountLLM(), RelationLLM(), executor, claims_per_request=2))
        whole = pipeline(AmountLLM(), RelationLLM(), executor, claims_per_request=2).process(
            session(), trajectory=trajectory()
        )
        return [r.model_dump(mode="json") for r in live], whole.model_dump(mode="json")

    sequential = run(None)
    executor = LLMExecutor(8)
    try:
        concurrent = run(executor)
    finally:
        executor.shutdown()
    assert concurrent == sequential


def test_a_claim_left_out_of_a_reply_is_not_judged_and_the_others_are_kept():
    pairs = AmountLLM(skip=TAX_CLAIM)
    *_, last = replay(pipeline(pairs, RelationLLM(), claims_per_request=2))

    claims = l2_claims(last)
    assert "supported_by" in claims[FARE_CLAIM] and "supported_by" not in claims[TAX_CLAIM]
    # for each fact: the group, then the claim left out asked again alone
    assert len(pairs.prompts) == 4 and pairs.prompts[1].count("\nC") == 1
    assert [(f.stage, f.node_id, f.target) for f in last.failures] == [
        ("FactClaimLinker", "l2", claims[TAX_CLAIM]["id"])
    ] * 2
    assert all("ValueError" in f.error for f in last.failures)
    assert last.llm_usage_by_stage["FactClaimLinker"].calls == 4  # every request got a reply


def test_a_failed_request_for_a_group_holds_against_all_its_claims():
    *_, last = replay(pipeline(AmountLLM(fail_on=TAX_CLAIM), RelationLLM(), claims_per_request=2))

    claims = l2_claims(last)
    assert all("supported_by" not in c for c in claims.values())
    assert all("derived_from" in c for c in claims.values())  # the claim relations did not suffer
    both = ", ".join(c["id"] for c in claims.values())
    # a request for each fact, both claims in it: 2 failed requests
    assert [(f.stage, f.target) for f in last.failures] == [("FactClaimLinker", both)] * 2
    assert "FactClaimLinker" not in last.llm_usage_by_stage  # no reply, nothing billed


# --- the embeddings of a step ------------------------------------------------------------


def test_same_claims_compare_with_the_input_claims_read_before_a_brief_or_a_reply_was_added():
    class Always:
        def same_probability(self, a, b):
            return 1.0

    store = SymbolicSessionStore("s1")

    for cid in ("a", "b", "c"):
        store.add(
            "claims",
            Claim(
                id=cid,
                claim_text=cid,
                claim_force="assertive",
                claim_kind="factual",
                generated_by="l1" if cid == "c" else "l0",
            ),
            "l1" if cid == "c" else "l0",
        )
    node = AnnotatedNode(
        node_type="LLMCall",
        node={"id": "l1"},
        symbolic_state_elements={"claims": [{"id": "c"}]},
        input_claims=["a", "b"],  # "b" was added after the claims were read
    )
    result = ExtractionResult(session_id="s1", nodes=[node])

    annotate_same_claims(result, store, Always(), input_claims={"l1": ["a"]})

    assert node.symbolic_state_elements["claims"][0]["same_claims"] == ["a"]
