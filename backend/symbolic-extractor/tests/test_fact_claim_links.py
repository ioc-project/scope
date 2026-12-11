# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

import pytest
from relation_fakes import REFUTES, SUPPORTS, UNRELATED, pair_reply, text_of

from symbolic_extractor.extractors import Claim, Fact
from symbolic_extractor.llm import TextReply
from symbolic_extractor.relations.fact_claim_links import (
    CONFLICTS_WITH,
    SUPPORTED_BY,
    SYSTEM_PROMPT_SUPPORTS_CONTRADICTS_OR_NOT_RELATED,
    FactClaimLinker,
    FactClaimOutputModel,
    parse_yes_no,
    render_prompt,
)
from symbolic_extractor.relations.semantic_relations import SemanticRelationExtractor
from symbolic_extractor.store import SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage


class StructuredLLM:
    """Answers the structured requests for a pair in order: a relationship, YES/NO, or None for an output that
    could not be parsed."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.schemas = []

    def complete_structured_output(self, llm_input, structured_output_schema):
        self.calls.append(text_of(llm_input))
        self.schemas.append(structured_output_schema)
        return pair_reply(
            self.replies[len(self.calls) - 1],
            usage=LLMUsage(calls=1, prompt_tokens=100, completion_tokens=2, cost_usd=0.001),
        )


class SequenceLLM:
    """Returns the given replies in order."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def complete_text(self, system, user):
        self.calls.append((system, user))
        return TextReply(
            text=self.replies[len(self.calls) - 1],
            usage=LLMUsage(calls=1, prompt_tokens=100, completion_tokens=2, cost_usd=0.001),
        )


FACT = "Celestia to Luminos (Direct): 425 km, 5 hours"
CLAIM = "The direct train from Celestia to Luminos takes 5 hours."


@pytest.mark.parametrize(
    "text, expected",
    [
        ("YES", True),
        ("NO", False),
        ("yes", True),
        (" No \n", False),
        ("Yes.", True),
        ('"NO"', False),
        ("**YES**", True),
        ("Yes, the fact states it.", True),
        ("No - the fact does not say.", False),
        ("", None),
        ("maybe", None),
        ("Not sure", None),
        ("Yesterday", None),
        ("Nothing", None),
    ],
)
def test_parse_yes_no(text, expected):
    assert parse_yes_no(text) is expected


def test_answer_is_a_yes_no():
    assert FactClaimLinker(SequenceLLM("YES")).is_derived(FACT, CLAIM)[0] is True
    assert FactClaimLinker(SequenceLLM("NO")).is_derived(FACT, CLAIM)[0] is False


def test_prompt_holds_the_fact_and_the_claim():
    llm = SequenceLLM("YES")
    FactClaimLinker(llm).is_derived(FACT, CLAIM)

    _, user = llm.calls[0]
    assert user == render_prompt(FACT, CLAIM)
    assert FACT in user and CLAIM in user


def test_claim_is_the_default_subject():
    llm = StructuredLLM(SUPPORTS)
    FactClaimLinker(llm).supports_refutes_or_unrelated(FACT, CLAIM)
    system, user = llm.calls[0]
    assert system == SYSTEM_PROMPT_SUPPORTS_CONTRADICTS_OR_NOT_RELATED
    assert user == render_prompt(FACT, CLAIM) and "=== CLAIM ===" in user
    assert llm.schemas == [FactClaimOutputModel]


def test_invalid_reply_is_retried_and_usage_is_summed():
    llm = SequenceLLM("maybe", "NO")
    derived, usage = FactClaimLinker(llm).is_derived(FACT, CLAIM)

    assert derived is False
    assert len(llm.calls) == 2
    assert usage.calls == 2 and usage.prompt_tokens == 200
    assert usage.cost_usd == pytest.approx(0.002)


def test_gives_up_after_the_attempts():
    llm = SequenceLLM("maybe", "")
    with pytest.raises(ValueError, match="No valid answer"):
        FactClaimLinker(llm).is_derived(FACT, CLAIM)
    assert len(llm.calls) == 2


def test_link_carries_the_ids_of_the_fact_and_the_claim():
    fact = Fact(id="f1", fact_text=FACT, verbatim_source=FACT, grounded_in="t1")
    claim = Claim(id="c1", claim_text=CLAIM, claim_force="assertive", claim_kind="factual")

    link, usage = FactClaimLinker(StructuredLLM(SUPPORTS)).link(fact, claim)

    assert (link.fact_id, link.claim_id, link.relationship) == ("f1", "c1", SUPPORTS)
    assert usage.calls == 1


def test_extract_judges_every_fact_claim_pair_and_records_the_backed_ones_in_the_store():
    fact = Fact(id="f1", fact_text=FACT, verbatim_source=FACT, grounded_in="t1")
    c1 = Claim(id="c1", claim_text=CLAIM, claim_force="assertive", claim_kind="factual")
    c2 = Claim(
        id="c2",
        claim_text="It is raining.",
        claim_force="assertive",
        claim_kind="factual",
    )
    c3 = Claim(
        id="c3",
        claim_text="The train takes 9 hours.",
        claim_force="assertive",
        claim_kind="factual",
    )
    store = SymbolicSessionStore("s1")
    llm = StructuredLLM(SUPPORTS, UNRELATED, REFUTES)
    linker = FactClaimLinker(llm)

    assert isinstance(linker, SemanticRelationExtractor)
    links = linker.extract(store, [c1, fact, c2, c3])

    assert [(k.fact_id, k.claim_id, k.relationship) for k in links] == [
        ("f1", "c1", SUPPORTS),
        ("f1", "c2", UNRELATED),
        ("f1", "c3", REFUTES),
    ]
    assert store.related(SUPPORTED_BY, "c1") == ["f1"]
    assert store.related(SUPPORTED_BY, "c2") == [] and store.related(SUPPORTED_BY, "c3") == []
    assert store.related(CONFLICTS_WITH, "c3") == ["f1"]
    assert store.related(CONFLICTS_WITH, "c1") == [] and store.related(CONFLICTS_WITH, "c2") == []
    assert linker.last_usage.calls == 3 and linker.last_usage.cost_usd == pytest.approx(
        0.003
    )


def test_an_output_that_cannot_be_parsed_is_asked_again_and_then_reported():
    fact = Fact(id="f1", fact_text=FACT, verbatim_source=FACT, grounded_in="t1")
    claim = Claim(
        id="c1", claim_text=CLAIM, claim_force="assertive", claim_kind="factual"
    )

    retried = FactClaimLinker(StructuredLLM(None, SUPPORTS))
    (link,) = retried.extract(SymbolicSessionStore("s1"), [fact, claim])
    assert link.relationship == SUPPORTS and retried.last_usage.calls == 2

    hopeless = FactClaimLinker(StructuredLLM(None, None))
    with pytest.raises(ValueError, match="No valid answer"):
        hopeless.extract(SymbolicSessionStore("s1"), [fact, claim])
    assert hopeless.last_usage.calls == 2  # both replies were paid for


def test_extract_without_a_fact_or_a_claim_does_nothing():
    claim = Claim(id="c1", claim_text=CLAIM, claim_force="assertive", claim_kind="factual")
    llm = SequenceLLM()
    linker = FactClaimLinker(llm)
    assert linker.extract(SymbolicSessionStore("s1"), [claim]) == []
    assert linker.extract(SymbolicSessionStore("s1"), []) == []
    assert llm.calls == [] and linker.last_usage.calls == 0


def test_the_base_extractor_finds_no_relation():
    claim = Claim(id="c1", claim_text=CLAIM, claim_force="assertive", claim_kind="factual")
    store = SymbolicSessionStore("s1")
    assert SemanticRelationExtractor().extract(store, [claim]) == []
    assert store.related(SUPPORTED_BY, "c1") == []


# --- Batch ---------------------------------------------------------------------------------
