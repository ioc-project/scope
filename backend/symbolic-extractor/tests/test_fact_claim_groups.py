"""``FactClaimLinker`` with ``max_claims_per_request`` above 1: one fact and a group of its claims in a request."""

import pytest

from symbolic_extractor.extractors import Claim, Fact
from symbolic_extractor.llm import TextReply
from symbolic_extractor.relations.fact_claim_links import (
    FACT_CLAIMS_SYSTEM_PROMPT,
    SUPPORTED_BY,
    SYSTEM_PROMPT,
    FactClaimLinker,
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


def test_a_group_of_claims_is_one_request_with_one_line_per_claim():
    llm = SequenceLLM("C1: YES\nC2: NO\nC3: YES")
    store = SymbolicSessionStore("s1")
    linker = FactClaimLinker(llm, max_claims_per_request=5)

    links = linker.extract(
        store, [*claims("The fare is $75.", "It is raining.", "Fares: $75."), FACT]
    )

    assert len(llm.calls) == 1
    system, user = llm.calls[0]
    assert system == FACT_CLAIMS_SYSTEM_PROMPT
    assert user == render_fact_claims_prompt(
        "Fare: $75", ["The fare is $75.", "It is raining.", "Fares: $75."]
    )
    assert [(k.claim_id, k.backed) for k in links] == [("c1", True), ("c2", False), ("c3", True)]
    assert store.related(SUPPORTED_BY, "c1") == ["f1"] and store.related(SUPPORTED_BY, "c2") == []
    assert store.related(SUPPORTED_BY, "c3") == ["f1"]
    assert linker.last_usage.calls == 1


def test_the_claims_are_split_over_the_requests_of_a_fact():
    llm = SequenceLLM("C1: YES\nC2: YES\nC3: YES", "C1: NO\nC2: NO")

    links = FactClaimLinker(llm, max_claims_per_request=3).extract(
        SymbolicSessionStore("s1"), [FACT, *claims("a", "b", "c", "d", "e")]
    )

    assert [c[1].count("\nC") for c in llm.calls] == [3, 2]  # 3 + 2, not 3 + 1 + 1
    assert [(k.claim_id, k.backed) for k in links] == [
        ("c1", True),
        ("c2", True),
        ("c3", True),
        ("c4", False),
        ("c5", False),
    ]


def test_the_claims_without_an_answer_are_asked_again_alone():
    llm = SequenceLLM("C1: YES\nC3: NO", "C1: YES")

    links = FactClaimLinker(llm, max_claims_per_request=3).extract(
        SymbolicSessionStore("s1"), [FACT, *claims("a", "b", "c")]
    )

    assert len(llm.calls) == 2
    assert "C1. b" in llm.calls[1][1] and "C2." not in llm.calls[1][1]  # only the missing one
    assert [(k.claim_id, k.backed) for k in links] == [("c1", True), ("c2", True), ("c3", False)]


def test_a_claim_that_never_gets_an_answer_is_reported_and_the_others_are_kept():
    llm = SequenceLLM("C1: YES", "nothing useful")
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
    llm = SequenceLLM("YES", "NO")
    FactClaimLinker(llm).extract(SymbolicSessionStore("s1"), [FACT, *claims("a", "b")])
    assert [c[0] for c in llm.calls] == [SYSTEM_PROMPT] * 2


@pytest.mark.parametrize("value, expected", [(None, 1), ("", 1), ("4", 4), (" 8 ", 8)])
def test_the_group_size_of_the_pipeline_comes_from_the_environment(monkeypatch, value, expected):
    from symbolic_extractor.pipeline import (
        FACT_CLAIMS_PER_REQUEST_ENV,
        fact_claims_per_request_from_env,
    )

    monkeypatch.delenv(FACT_CLAIMS_PER_REQUEST_ENV, raising=False)
    if value is not None:
        monkeypatch.setenv(FACT_CLAIMS_PER_REQUEST_ENV, value)
    assert fact_claims_per_request_from_env() == expected


@pytest.mark.parametrize("value", ["0", "-2", "many"])
def test_a_bad_group_size_in_the_environment_is_refused(monkeypatch, value):
    from symbolic_extractor.pipeline import (
        FACT_CLAIMS_PER_REQUEST_ENV,
        fact_claims_per_request_from_env,
    )

    monkeypatch.setenv(FACT_CLAIMS_PER_REQUEST_ENV, value)
    with pytest.raises(ValueError, match=FACT_CLAIMS_PER_REQUEST_ENV):
        fact_claims_per_request_from_env()
