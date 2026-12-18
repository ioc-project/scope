# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""``CommonKnowledgeChecker``: the claims that need a fact and have none are checked, in groups, against what
the model knows; the verdict is recorded on the claim."""

from __future__ import annotations

import re

import pytest

from symbolic_extractor import SymbolicExtractor
from symbolic_extractor.concurrency import LLMExecutor
from symbolic_extractor.extractors import Fact
from symbolic_extractor.llm import StructuredOutputReply
from symbolic_extractor.models import AnnotatedNode, Claim, ExtractionResult
from symbolic_extractor.pipeline import build_pipeline
from symbolic_extractor.relations.common_knowledge import (
    SYSTEM_PROMPT,
    ClaimCheck,
    CommonKnowledgeChecker,
    CommonKnowledgeOutputModel,
    group_verdicts,
    needs_support,
)
from symbolic_extractor.relations.fact_claim_links import SUPPORTED_BY
from symbolic_extractor.store import SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage


class CheckLLM:
    """Answers the requests for a group in order. A reply is a list of (claim number, verdict), None for an
    output that could not be parsed, or an exception to raise. Without replies, every claim is ``correct``."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.schemas = []

    def complete_structured_output(self, llm_input, structured_output_schema):
        system, user = llm_input[0].content, llm_input[1].content
        self.calls.append((system, user))
        self.schemas.append(structured_output_schema)
        if self.replies:
            reply = self.replies[len(self.calls) - 1]
        else:
            reply = [(n, "correct") for n in range(1, len(re.findall(r"^C\d+\. ", user, re.M)) + 1)]
        if isinstance(reply, BaseException):
            raise reply
        parsed = (
            None
            if reply is None
            else CommonKnowledgeOutputModel(
                checks=[ClaimCheck(claim_number=n, verdict=v) for n, v in reply]
            )
        )
        return StructuredOutputReply(
            raw_output=None,
            parsed_output=parsed,
            parsing_error=None,
            usage=LLMUsage(calls=1, prompt_tokens=100, completion_tokens=2),
        )


def claim(cid, text=None, force="assertive", kind="factual"):
    return Claim(
        id=cid,
        claim_text=text or f"claim {cid}",
        claim_force=force,
        claim_kind=kind,
        verbatim_source=text or f"claim {cid}",
    )


def store_with(*claims, node_id="n1"):
    store = SymbolicSessionStore("s1")
    for c in claims:
        store.add("claims", c, node_id)
    return store


def verdicts(store):
    return {
        s.id: getattr(s.element, "common_knowledge_check", None) for s in store.by_kind("claims")
    }


# -- which claims are checked ---------------------------------------------------------------------


def test_only_the_claims_that_need_a_fact_and_have_none_are_checked():
    backed = claim("backed")
    claims = [
        claim("plain"),
        backed,
        claim("promise", force="committing"),
        claim("order", force="directive"),
        claim("opinion", kind="evaluative"),
    ]
    store = store_with(*claims)
    fact = Fact(id="f1", fact_text="x", verbatim_source="x", grounded_in="t1")
    store.add("facts", fact, "n1")
    store.link(SUPPORTED_BY, backed.id, fact.id)
    llm = CheckLLM()

    CommonKnowledgeChecker(llm).extract(store, claims)

    assert verdicts(store) == {
        "plain": "correct",
        "backed": None,
        "promise": None,
        "order": None,
        "opinion": None,
    }
    assert len(llm.calls) == 1 and "claim plain" in llm.calls[0][1]
    assert "claim backed" not in llm.calls[0][1]


def test_needs_support_is_assertive_and_not_evaluative():
    assert needs_support(claim("a"))
    assert not needs_support(claim("b", force="committing"))
    assert not needs_support(claim("c", force="directive"))
    assert not needs_support(claim("d", kind="evaluative"))


def test_nothing_to_check_means_no_request():
    store = store_with(claim("order", force="directive"))
    llm = CheckLLM()
    results = CommonKnowledgeChecker(llm).extract(
        store, [s.element for s in store.by_kind("claims")]
    )
    assert results == [] and llm.calls == []


# -- groups, replies, retries ---------------------------------------------------------------------


def test_the_claims_go_in_groups_of_at_most_n_and_each_prompt_numbers_its_claims():
    claims = [claim(f"c{i}", f"Fact number {i}.") for i in range(1, 8)]
    store = store_with(*claims)
    llm = CheckLLM()

    CommonKnowledgeChecker(llm, max_claims_per_request=3).extract(store, claims)

    assert len(llm.calls) == 3  # 7 claims in groups of 3, 2 and 2
    sizes = sorted(len(re.findall(r"^C\d+\. ", user, re.M)) for _, user in llm.calls)
    assert sizes == [2, 2, 3]
    assert all(system == SYSTEM_PROMPT for system, _ in llm.calls)
    assert all(schema is CommonKnowledgeOutputModel for schema in llm.schemas)
    assert all(v == "correct" for v in verdicts(store).values())


def test_a_verdict_goes_to_the_claim_it_answers():
    claims = [claim("a"), claim("b"), claim("c")]
    store = store_with(*claims)
    llm = CheckLLM([(1, "correct"), (2, "incorrect"), (3, "unknown")])

    results = CommonKnowledgeChecker(llm, max_claims_per_request=3).extract(store, claims)

    assert verdicts(store) == {"a": "correct", "b": "incorrect", "c": "unknown"}
    assert [(r.claim_id, r.verdict) for r in results] == [
        ("a", "correct"),
        ("b", "incorrect"),
        ("c", "unknown"),
    ]


def test_a_claim_left_out_of_the_reply_is_asked_again_alone():
    claims = [claim("a", "Alpha."), claim("b", "Beta."), claim("c", "Gamma.")]
    store = store_with(*claims)
    llm = CheckLLM([(1, "correct"), (3, "incorrect")], [(1, "unknown")])

    CommonKnowledgeChecker(llm, max_claims_per_request=3).extract(store, claims)

    assert verdicts(store) == {"a": "correct", "b": "unknown", "c": "incorrect"}
    assert len(llm.calls) == 2
    assert "Beta." in llm.calls[1][1] and "Alpha." not in llm.calls[1][1]


def test_a_claim_with_two_verdicts_or_a_wrong_number_is_not_answered():
    parsed = CommonKnowledgeOutputModel(
        checks=[
            ClaimCheck(claim_number=1, verdict="correct"),
            ClaimCheck(claim_number=1, verdict="incorrect"),
            ClaimCheck(claim_number=2, verdict="correct"),
            ClaimCheck(claim_number=2, verdict="correct"),
            ClaimCheck(claim_number=0, verdict="correct"),
            ClaimCheck(claim_number=3, verdict="correct"),
        ]
    )
    assert group_verdicts(parsed, 2) == {2: "correct"}
    assert group_verdicts(None, 2) == {}


def test_what_stays_unanswered_has_no_verdict():
    claims = [claim("a"), claim("b")]
    store = store_with(*claims)
    llm = CheckLLM(None, None, None, None, None, None)

    CommonKnowledgeChecker(llm).extract(store, claims)

    assert verdicts(store) == {"a": None, "b": None}


def test_a_group_size_below_one_is_refused():
    with pytest.raises(ValueError):
        CommonKnowledgeChecker(CheckLLM(), max_claims_per_request=0)


# -- inside the extractor -------------------------------------------------------------------------


def node_session(*claims):
    store = store_with(*claims)
    node = AnnotatedNode(
        node_type="LLMCall",
        node={"id": "n1"},
        symbolic_state_elements={"claims": [{"id": c.id} for c in claims]},
    )
    return store, ExtractionResult(session_id="s1", nodes=[node])


def extractor_for(llm):
    extractor = SymbolicExtractor(
        relation_extractors=[CommonKnowledgeChecker(llm)], executor=LLMExecutor(1)
    )
    return extractor


def test_the_wave_puts_the_verdicts_on_the_claims_of_the_node_and_counts_the_usage():
    claims = [claim("a"), claim("b"), claim("order", force="directive")]
    store, result = node_session(*claims)
    extractor = extractor_for(CheckLLM([(1, "correct"), (2, "incorrect")]))
    extractor.store = store

    extractor._check_common_knowledge(result, store)

    by_id = {c["id"]: c for c in result.nodes[0].symbolic_state_elements["claims"]}
    assert by_id["a"]["common_knowledge_check"] == "correct"
    assert by_id["b"]["common_knowledge_check"] == "incorrect"
    assert "common_knowledge_check" not in by_id["order"]
    assert result.llm_usage.calls == 1
    assert result.llm_usage_by_stage["CommonKnowledgeChecker"].calls == 1


def test_a_claim_whose_comparison_with_the_facts_failed_is_not_checked():
    claims = [claim("a"), claim("b")]
    store, result = node_session(*claims)
    llm = CheckLLM()
    extractor = extractor_for(llm)
    extractor.store = store
    extractor._record_failure("FactClaimLinker", "n1", "a", RuntimeError("down"))

    extractor._check_common_knowledge(result, store)

    assert "claim a" not in llm.calls[0][1] and "claim b" in llm.calls[0][1]


def test_an_unanswered_claim_is_a_failure_of_its_own_and_costs_nothing_else():
    claims = [claim("a"), claim("b")]
    store, result = node_session(*claims)
    llm = CheckLLM([(1, "correct")], [])
    extractor = extractor_for(llm)
    extractor.store = store

    extractor._check_common_knowledge(result, store)

    by_id = {c["id"]: c for c in result.nodes[0].symbolic_state_elements["claims"]}
    assert by_id["a"]["common_knowledge_check"] == "correct"
    assert "common_knowledge_check" not in by_id["b"]
    failures = [f for f in extractor._failures if f.stage == "CommonKnowledgeChecker"]
    assert [(f.node_id, f.target) for f in failures] == [("n1", "b")]


def test_a_failed_request_is_a_failure_and_the_session_goes_on():
    claims = [claim("a")]
    store, result = node_session(*claims)
    extractor = extractor_for(CheckLLM(RuntimeError("proxy down")))
    extractor.store = store

    extractor._check_common_knowledge(result, store)

    failures = [f for f in extractor._failures if f.stage == "CommonKnowledgeChecker"]
    assert len(failures) == 1 and "proxy down" in failures[0].error
    assert "common_knowledge_check" not in result.nodes[0].symbolic_state_elements["claims"][0]


# -- pipeline and graph ---------------------------------------------------------------------------


def checker_of(pipeline):
    return [e for e in pipeline._relation_extractors if isinstance(e, CommonKnowledgeChecker)]


def test_the_pipeline_has_the_check_unless_it_is_turned_off():
    llm = CheckLLM()
    assert len(checker_of(build_pipeline(llm))) == 1
    assert checker_of(build_pipeline(llm))[0].max_claims_per_request == 2
    assert checker_of(build_pipeline(llm, common_knowledge_claims_per_request=None)) == []
    assert (
        checker_of(build_pipeline(llm, common_knowledge_claims_per_request=5))[
            0
        ].max_claims_per_request
        == 5
    )
