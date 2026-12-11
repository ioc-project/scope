"""``FactClaimLinker`` with ``max_claims_per_request`` above 1: one fact and a group of its claims in a request."""

import pytest
from relation_fakes import pair_reply, text_of

from symbolic_extractor.extractors import Claim, Fact
from symbolic_extractor.llm import StructuredOutputReply, TextReply
from symbolic_extractor.relations.fact_claim_links import (
    CONFLICTS_WITH,
    FACT_CLAIMS_SYSTEM_PROMPT,
    SUPPORTED_BY,
    SYSTEM_PROMPT_SUPPORTS_CONTRADICTS_OR_NOT_RELATED,
    ClaimRelationship,
    FactClaimLinker,
    FactClaimRelationship,
    FactClaimsOutputModel,
    group_relationships,
    render_fact_claims_prompt,
    split_evenly,
)
from symbolic_extractor.store import SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage


class SequenceLLM:
    """Returns the given replies in order."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def complete_text(self, system, user):
        self.calls.append((system, user))
        return TextReply(
            text=self.replies[len(self.calls) - 1],
            usage=LLMUsage(calls=1, prompt_tokens=100, completion_tokens=2),
        )


SUPPORTS = FactClaimRelationship.SUPPORTS
REFUTES = FactClaimRelationship.REFUTES
UNRELATED = FactClaimRelationship.UNRELATED


class GroupLLM:
    """Answers the structured requests of a group in order. A reply is a list of (claim number,
    relationship), or None for an output that could not be parsed."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.schemas = []

    def complete_structured_output(self, llm_input, structured_output_schema):
        system, user = llm_input[0].content, llm_input[1].content
        self.calls.append((system, user))
        self.schemas.append(structured_output_schema)
        reply = self.replies[len(self.calls) - 1]
        parsed = (
            None
            if reply is None
            else FactClaimsOutputModel(
                relationships=[
                    ClaimRelationship(claim_number=n, relationship=r) for n, r in reply
                ]
            )
        )
        return StructuredOutputReply(
            raw_output=None,
            parsed_output=parsed,
            parsing_error=None,
            usage=LLMUsage(calls=1, prompt_tokens=100, completion_tokens=2),
        )


FACT = Fact(id="f1", fact_text="Fare: $75", verbatim_source="Fare: $75", grounded_in="t1")


def claims(*texts):
    return [
        Claim(id=f"c{i}", claim_text=t, claim_force="assertive", claim_kind="factual")
        for i, t in enumerate(texts, start=1)
    ]


@pytest.mark.parametrize(
    "size, limit, expected",
    [
        (0, 8, []),
        (3, 8, [3]),
        (8, 8, [8]),
        (9, 8, [5, 4]),
        (17, 8, [6, 6, 5]),
        (17, 5, [5, 4, 4, 4]),
        (4, 1, [1, 1, 1, 1]),
    ],
)
def test_the_claims_of_a_fact_are_split_in_even_groups(size, limit, expected):
    groups = split_evenly(list(range(size)), limit)
    assert [len(g) for g in groups] == expected
    assert [i for g in groups for i in g] == list(range(size))  # in order, nothing lost


def test_the_prompt_holds_the_fact_once_and_labels_the_claims():
    prompt = render_fact_claims_prompt("Fare: $75", ["The fare is $75.", "It is raining."])
    assert prompt == (
        "=== FACT ===\nFare: $75\n\n=== CLAIMS ===\nC1. The fare is $75.\nC2. It is raining.\n"
    )


def test_a_group_of_claims_is_one_structured_request_with_a_relationship_per_claim():
    llm = GroupLLM([(1, SUPPORTS), (2, UNRELATED), (3, REFUTES)])
    store = SymbolicSessionStore("s1")
    linker = FactClaimLinker(llm, max_claims_per_request=5)

    links = linker.extract(
        store, [*claims("The fare is $75.", "It is raining.", "Fares: $80."), FACT]
    )

    assert len(llm.calls) == 1
    assert llm.schemas == [FactClaimsOutputModel]
    system, user = llm.calls[0]
    assert system == FACT_CLAIMS_SYSTEM_PROMPT
    assert user == render_fact_claims_prompt(
        "Fare: $75", ["The fare is $75.", "It is raining.", "Fares: $80."]
    )
    assert [(k.claim_id, k.relationship) for k in links] == [
        ("c1", SUPPORTS),
        ("c2", UNRELATED),
        ("c3", REFUTES),
    ]
    assert store.related(SUPPORTED_BY, "c1") == ["f1"] and store.related(SUPPORTED_BY, "c2") == []
    assert store.related(SUPPORTED_BY, "c3") == []
    assert store.related(CONFLICTS_WITH, "c3") == ["f1"] and store.related(CONFLICTS_WITH, "c1") == []
    assert linker.last_usage.calls == 1


def test_the_claims_are_split_over_the_requests_of_a_fact():
    llm = GroupLLM([(1, SUPPORTS), (2, SUPPORTS), (3, SUPPORTS)], [(1, UNRELATED), (2, REFUTES)])

    links = FactClaimLinker(llm, max_claims_per_request=3).extract(
        SymbolicSessionStore("s1"), [FACT, *claims("a", "b", "c", "d", "e")]
    )

    assert [c[1].count("\nC") for c in llm.calls] == [3, 2]  # 3 + 2, not 3 + 1 + 1
    assert [(k.claim_id, k.relationship) for k in links] == [
        ("c1", SUPPORTS),
        ("c2", SUPPORTS),
        ("c3", SUPPORTS),
        ("c4", UNRELATED),
        ("c5", REFUTES),
    ]


def test_the_claims_without_an_answer_are_asked_again_alone():
    llm = GroupLLM([(1, SUPPORTS), (3, UNRELATED)], [(1, SUPPORTS)])

    links = FactClaimLinker(llm, max_claims_per_request=3).extract(
        SymbolicSessionStore("s1"), [FACT, *claims("a", "b", "c")]
    )

    assert len(llm.calls) == 2
    assert "C1. b" in llm.calls[1][1] and "C2." not in llm.calls[1][1]  # only the missing one
    assert [(k.claim_id, k.relationship) for k in links] == [
        ("c1", SUPPORTS),
        ("c2", SUPPORTS),
        ("c3", UNRELATED),
    ]


def test_the_group_answers_that_cannot_be_used_are_left_out():
    def parsed(*pairs):
        return FactClaimsOutputModel(
            relationships=[ClaimRelationship(claim_number=n, relationship=r) for n, r in pairs]
        )

    assert group_relationships(None, 3) == {}  # the output could not be parsed
    assert group_relationships(parsed((0, SUPPORTS), (4, SUPPORTS)), 3) == {}  # outside 1..3
    assert group_relationships(parsed((1, SUPPORTS), (1, REFUTES)), 3) == {}  # contradicts itself
    assert group_relationships(parsed((2, REFUTES), (2, REFUTES)), 3) == {2: REFUTES}


def test_a_claim_that_never_gets_an_answer_is_reported_and_the_others_are_kept():
    llm = GroupLLM([(1, SUPPORTS)], None)
    store = SymbolicSessionStore("s1")
    linker = FactClaimLinker(llm, max_claims_per_request=3)

    with pytest.raises(ValueError, match="No valid answer .* 1 of the pairs"):
        linker.extract(store, [FACT, *claims("a", "b")])

    assert store.related(SUPPORTED_BY, "c1") == ["f1"]  # recorded before the error
    assert linker.last_usage.calls == 2  # the first request and the retry of the second claim


def test_a_job_names_the_claims_it_judges():
    group = FactClaimLinker(SequenceLLM(), max_claims_per_request=2)
    jobs = group.jobs(SymbolicSessionStore("s1"), [FACT, *claims("a", "b", "c")])
    assert [j.subjects for j in jobs] == [("c1", "c2"), ("c3",)]

    single = FactClaimLinker(SequenceLLM()).jobs(
        SymbolicSessionStore("s1"), [FACT, *claims("a", "b", "c")]
    )
    assert [j.subjects for j in single] == [("c1",), ("c2",), ("c3",)]


def test_the_group_size_is_checked():
    with pytest.raises(ValueError, match="at least 1"):
        FactClaimLinker(SequenceLLM(), max_claims_per_request=0)
    with pytest.raises(ValueError, match="only claims"):
        FactClaimLinker(SequenceLLM(), subject="text", max_claims_per_request=2)


def test_a_request_for_each_pair_is_still_the_default():
    class PairLLM:
        def __init__(self):
            self.calls = []

        def complete_structured_output(self, llm_input, structured_output_schema):
            self.calls.append(text_of(llm_input))
            return pair_reply("YES")

    llm = PairLLM()
    FactClaimLinker(llm).extract(SymbolicSessionStore("s1"), [FACT, *claims("a", "b")])
    assert [c[0] for c in llm.calls] == [SYSTEM_PROMPT_SUPPORTS_CONTRADICTS_OR_NOT_RELATED] * 2
