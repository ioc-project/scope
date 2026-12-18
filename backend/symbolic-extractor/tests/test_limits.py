# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""``limits``: the bounds on the LLM work of a session, and where the extractors apply them."""

import dataclasses
import logging

import pytest
from relation_fakes import pair_reply

from symbolic_extractor import SymbolicSessionStore
from symbolic_extractor.extractors import (
    ClaimExtractionPrompt,
    ElementExtractor,
    SystemCapabilityExtractor,
    SystemConstraintExtractor,
    SystemTaskExtractor,
)
from symbolic_extractor.limits import Bounds, ExtractionLimits, bounded
from symbolic_extractor.llm import LLMReply
from symbolic_extractor.models import AgentSystemPrompt, Claim, Fact, Goal, KGNode, Task
from symbolic_extractor.pipeline import build_pipeline
from symbolic_extractor.relations import (
    ClaimRelationExtractor,
    FactClaimLinker,
    GoalClaimRelationExtractor,
    TaskClaimRelationExtractor,
)
from symbolic_extractor.usage import LLMUsage


class JsonLLM:
    """Answers the same data to every request and records the user prompts."""

    def __init__(self, data):
        self.data = data
        self.prompts = []

    def complete_json(self, system, user):
        self.prompts.append(user)
        return LLMReply(data=self.data, usage=LLMUsage(calls=1))


def claim(cid):
    text = f"Fact number {cid}."
    return Claim(
        id=cid, claim_text=text, claim_force="assertive", claim_kind="factual", verbatim_source=text
    )


# --- bounded / Bounds ---------------------------------------------------------------------


def test_bounded_keeps_the_first_or_the_last_items_and_counts_the_rest():
    assert bounded([1, 2, 3, 4, 5], 2) == ([1, 2], 3)
    assert bounded([1, 2, 3, 4, 5], 2, keep="last") == ([4, 5], 3)
    assert bounded([1, 2], 2) == ([1, 2], 0)
    assert bounded([1, 2], None) == ([1, 2], 0)


def test_bounded_returns_a_new_list():
    items = [1, 2, 3]
    kept, _ = bounded(items, None)
    kept.append(4)
    assert items == [1, 2, 3]


def test_a_limit_below_one_is_refused():
    with pytest.raises(ValueError, match="items_per_call"):
        ExtractionLimits(items_per_call=0)
    ExtractionLimits(
        items_per_call=None, claims_per_prompt=None, fact_requests_per_node=None
    )  # no bound


def test_a_cut_is_logged_and_counted_and_a_list_within_the_limit_is_not(caplog):
    bounds = Bounds(ExtractionLimits(items_per_call=2))

    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.limits"):
        assert bounds.cap([1, 2, 3], "items_per_call", subject="claims of l1") == [1, 2]
        assert bounds.cap([1, 2], "items_per_call") == [1, 2]
        assert bounds.cap([1, 2, 3, 4], "items_per_call") == [1, 2]

    assert bounds.dropped == {"items_per_call": 3}
    assert bounds.summary() == "items_per_call: 3"
    assert len(caplog.records) == 2
    assert "claims of l1: 1 of 3 dropped" in caplog.records[0].getMessage()
    assert "items_per_call=2" in caplog.records[0].getMessage()


def test_nothing_cut_means_an_empty_summary():
    bounds = Bounds()
    assert bounds.cap([1, 2, 3], "items_per_call") == [1, 2, 3]
    assert bounds.dropped == {} and bounds.summary() == ""


def test_a_limit_shared_by_several_items_allows_a_share_of_it_and_at_least_one(caplog):
    bounds = Bounds(ExtractionLimits(fact_requests_per_node=10))

    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.limits"):
        assert bounds.cap(list(range(9)), "fact_requests_per_node", per=4, keep="last") == [7, 8]
        assert bounds.cap([1, 2, 3], "fact_requests_per_node", per=50) == [1]
        assert bounds.cap([1, 2], "fact_requests_per_node", per=5) == [1, 2]  # 10 // 5

    assert bounds.dropped == {"fact_requests_per_node": 7 + 2}
    assert "fact_requests_per_node=10 shared by 4" in caplog.records[0].getMessage()
    assert "2 allowed" in caplog.records[0].getMessage()


# --- items per call -----------------------------------------------------------------------


def test_the_claims_of_one_llm_call_are_cut_to_the_limit():
    node = KGNode(
        node_type="LLMCall", node={"id": "l1", "completion": "Many facts.", "prompt": "q"}
    )
    reply = {
        "claims": [
            {"claim_text": f"Claim {i}.", "claim_force": "assertive", "claim_kind": "factual"}
            for i in range(5)
        ]
    }
    bounds = Bounds(ExtractionLimits(items_per_call=3))
    extractor = ElementExtractor(JsonLLM(reply), ClaimExtractionPrompt(), bounds)

    claims = extractor.extract(node)

    assert [c.claim_text for c in claims] == ["Claim 0.", "Claim 1.", "Claim 2."]
    assert bounds.dropped == {"items_per_call": 2}


def test_the_default_limit_applies_without_any_configuration():
    node = KGNode(
        node_type="LLMCall", node={"id": "l1", "completion": "Many facts.", "prompt": "q"}
    )
    reply = {
        "claims": [
            {"claim_text": f"Claim {i}.", "claim_force": "assertive", "claim_kind": "factual"}
            for i in range(100)
        ]
    }

    claims = ElementExtractor(JsonLLM(reply), ClaimExtractionPrompt()).extract(node)

    assert len(claims) == ExtractionLimits().items_per_call


ROLE = "You are an itinerary specialist."


def _store_with_prompt():
    store = SymbolicSessionStore("s1")
    prompt = AgentSystemPrompt(
        id="p1", agent_id="itinerary", system_prompt=ROLE, truncated=False, read_from="l1"
    )
    store.add("system_prompts", prompt, "l1")
    return store


@pytest.mark.parametrize(
    ("extractor_class", "key", "item", "limit"),
    [
        (
            SystemCapabilityExtractor,
            "capabilities",
            lambda i: {"capability_text": f"Skill {i}."},
            "items_per_call",
        ),
        (
            SystemConstraintExtractor,
            "constraints",
            lambda i: {"constraint_text": f"Rule {i}."},
            "items_per_call",
        ),
        (
            SystemTaskExtractor,
            "tasks",
            lambda i: {"task_text": f"Task {i}."},
            "tasks_per_call",
        ),
    ],
)
def test_the_system_extractors_cut_what_the_llm_returns(extractor_class, key, item, limit):
    llm = JsonLLM({key: [item(i) for i in range(5)]})
    bounds = Bounds(ExtractionLimits(**{limit: 2}))
    extractor = extractor_class(llm, bounds)

    elements = extractor.extract(
        KGNode(node_type="LLMCall", node={"id": "l1"}), _store_with_prompt()
    )

    assert len(elements) == 2
    assert bounds.dropped == {limit: 3}


# --- claims per prompt --------------------------------------------------------------------


def test_only_the_most_recent_earlier_claims_are_put_in_the_relation_prompt():
    store = SymbolicSessionStore("s1")
    earlier = [claim(f"e{i}") for i in range(6)]
    new = claim("n1")
    for c in earlier:
        store.add("claims", c, "l1")
        store.link("input_claim", "l2", c.id)
    store.add("claims", new, "l2")
    llm = JsonLLM({"relations": []})
    bounds = Bounds(ExtractionLimits(claims_per_prompt=2))

    ClaimRelationExtractor(llm, bounds).extract(store, [new])

    (prompt,) = llm.prompts
    assert "Fact number e5." in prompt and "Fact number e4." in prompt
    assert "Fact number e3." not in prompt and "Fact number e0." not in prompt
    assert bounds.dropped == {"claims_per_prompt": 4}


def test_only_the_most_recent_claims_of_a_task_are_judged_and_reported():
    task = Task(id="t1", task_text="Find a hotel.", owned_by="a1")
    claims = [
        Claim(id=f"c{i}", claim_text=f"Claim {i}.", claim_force="committing", generated_by="l1")
        for i in range(5)
    ]
    llm = JsonLLM({"fulfils": ["C1"], "reasoning": ""})
    bounds = Bounds(ExtractionLimits(claims_per_prompt=2))

    evaluation = TaskClaimRelationExtractor(llm, bounds).evaluate(task, claims)

    assert evaluation.claim_ids == ["c3", "c4"]
    assert evaluation.fulfils == ["c3"]  # C1 of the prompt is the first claim kept
    assert "Claim 3." in llm.prompts[0] and "Claim 2." not in llm.prompts[0]
    assert bounds.dropped == {"claims_per_prompt": 3}


def test_only_the_most_recent_answer_claims_of_a_goal_are_judged_and_reported():
    goal = Goal(id="g1", goal_text="Plan the trip.", success_criteria=["A plan"])
    claims = [
        Claim(id=f"c{i}", claim_text=f"Claim {i}.", claim_force="committing", generated_by="l1")
        for i in range(5)
    ]
    llm = JsonLLM({"satisfied": True, "fulfils": ["C2"], "reasoning": ""})
    bounds = Bounds(ExtractionLimits(claims_per_prompt=3))

    evaluation = GoalClaimRelationExtractor(llm, bounds).evaluate(goal, claims)

    assert evaluation.claim_ids == ["c2", "c3", "c4"]
    assert evaluation.fulfils == ["c3"]
    assert bounds.dropped == {"claims_per_prompt": 2}


# --- fact x claim pairs -------------------------------------------------------------------


def fact(fid):
    return Fact(id=fid, fact_text=f"Fact {fid}", verbatim_source=f"Fact {fid}", grounded_in="t1")


def test_the_facts_judged_against_the_claims_of_a_node_are_cut_to_the_pairs_limit():
    facts = [fact(f"f{i}") for i in range(5)]
    claims = [claim(f"c{i}") for i in range(3)]
    bounds = Bounds(ExtractionLimits(fact_requests_per_node=6))
    linker = FactClaimLinker(JsonLLM({}), bounds=bounds)

    jobs = linker.jobs(SymbolicSessionStore("s1"), [*facts, *claims])

    assert len(jobs) == 6  # 2 facts (the most recent) x 3 claims, one request per pair
    assert all("f3" in j.label or "f4" in j.label for j in jobs)
    assert bounds.dropped == {"fact_requests_per_node": 3}


def test_the_default_pairs_limit_keeps_a_node_under_its_number_of_requests():
    facts = [fact(f"f{i}") for i in range(50)]
    claims = [claim(f"c{i}") for i in range(30)]

    jobs = FactClaimLinker(JsonLLM({})).jobs(SymbolicSessionStore("s1"), [*facts, *claims])

    assert len(jobs) <= ExtractionLimits().fact_requests_per_node


def test_one_fact_is_always_kept_whatever_the_number_of_claims(caplog):
    bounds = Bounds(ExtractionLimits(fact_requests_per_node=2))
    linker = FactClaimLinker(JsonLLM({}), bounds=bounds)

    with caplog.at_level(logging.WARNING):
        jobs = linker.jobs(
            SymbolicSessionStore("s1"),
            [fact("f1"), fact("f2"), *(claim(f"c{i}") for i in range(5))],
        )

    assert len(jobs) == 5  # f2 against the 5 claims, more than the limit but never zero facts
    assert all("f2" in j.label for j in jobs)
    # the dropped fact is counted, and going over the limit is warned about (not counted: nothing is dropped)
    assert bounds.dropped == {"fact_requests_per_node": 1}
    assert any(
        "5 claims need 5 request(s) for each fact" in r.getMessage()
        and "fact_requests_per_node=2" in r.getMessage()
        and "5 requests" in r.getMessage()
        for r in caplog.records
    )


def test_every_claim_is_judged_against_a_fact_when_there_are_more_claims_than_the_limit(caplog):
    bounds = Bounds(ExtractionLimits(fact_requests_per_node=20))
    linker = FactClaimLinker(JsonLLM({}), bounds=bounds)

    with caplog.at_level(logging.WARNING):
        jobs = linker.jobs(
            SymbolicSessionStore("s1"), [fact("f1"), *(claim(f"c{i}") for i in range(30))]
        )

    assert {j.subject_id for j in jobs} == {f"c{i}" for i in range(30)}
    assert bounds.dropped == {}  # one fact, none dropped: only the warning
    assert any("fact_requests_per_node=20" in r.getMessage() for r in caplog.records)


def test_batched_claims_cost_one_request_per_group_so_more_facts_are_kept(caplog):
    # 10 claims in groups of 4 are 3 requests per fact: 50 // 3 = 16 facts (48 requests), not 50 // 10 = 5
    facts = [fact(f"f{i}") for i in range(20)]
    claims = [claim(f"c{i}") for i in range(10)]
    bounds = Bounds(ExtractionLimits(fact_requests_per_node=50))
    linker = FactClaimLinker(JsonLLM({}), max_claims_per_request=4, bounds=bounds)

    with caplog.at_level(logging.WARNING):
        jobs = linker.jobs(SymbolicSessionStore("s1"), [*facts, *claims])

    assert len(jobs) == 16 * 3
    assert {j.label.split(" ")[1] for j in jobs} == {
        f"f{i}" for i in range(4, 20)
    }  # the most recent
    assert {cid for j in jobs for cid in j.subject_ids} == {c.id for c in claims}
    assert bounds.dropped == {"fact_requests_per_node": 4}
    assert "3 request(s) each" in caplog.records[0].getMessage()


def test_without_batching_the_same_node_keeps_fewer_facts():
    facts = [fact(f"f{i}") for i in range(20)]
    claims = [claim(f"c{i}") for i in range(10)]
    bounds = Bounds(ExtractionLimits(fact_requests_per_node=50))

    jobs = FactClaimLinker(JsonLLM({}), bounds=bounds).jobs(
        SymbolicSessionStore("s1"), [*facts, *claims]
    )

    assert len(jobs) == 5 * 10
    assert bounds.dropped == {"fact_requests_per_node": 15}


def test_a_batched_node_stays_under_the_limit_for_any_number_of_claims_it_can_afford():
    for n_claims in range(1, 41):
        facts = [fact(f"f{i}") for i in range(40)]
        claims = [claim(f"c{i}") for i in range(n_claims)]
        linker = FactClaimLinker(JsonLLM({}), max_claims_per_request=4)

        jobs = linker.jobs(SymbolicSessionStore("s1"), [*facts, *claims])

        assert len(jobs) <= ExtractionLimits().fact_requests_per_node
        assert {cid for j in jobs for cid in j.subject_ids} == {c.id for c in claims}


def test_batched_claims_over_the_limit_keep_one_fact_and_warn(caplog):
    # 9 claims in groups of 4 are 3 requests per fact, a limit of 2 allows none: one fact is kept anyway
    bounds = Bounds(ExtractionLimits(fact_requests_per_node=2))
    linker = FactClaimLinker(JsonLLM({}), max_claims_per_request=4, bounds=bounds)

    with caplog.at_level(logging.WARNING):
        jobs = linker.jobs(
            SymbolicSessionStore("s1"),
            [fact("f1"), fact("f2"), *(claim(f"c{i}") for i in range(9))],
        )

    assert len(jobs) == 3 and all("f2" in j.label for j in jobs)
    assert any(
        "9 claims need 3 request(s) for each fact" in r.getMessage()
        and "so 3 requests are made" in r.getMessage()
        for r in caplog.records
    )


def test_no_warning_when_the_pairs_fit_the_limit_or_there_is_no_limit(caplog):
    store = SymbolicSessionStore("s1")
    elements = [fact("f1"), fact("f2"), *(claim(f"c{i}") for i in range(3))]

    with caplog.at_level(logging.WARNING):
        FactClaimLinker(
            JsonLLM({}), bounds=Bounds(ExtractionLimits(fact_requests_per_node=6))
        ).jobs(store, elements)
        FactClaimLinker(
            JsonLLM({}), bounds=Bounds(ExtractionLimits(fact_requests_per_node=None))
        ).jobs(store, elements)

    assert not caplog.records


def test_extract_does_not_report_the_dropped_facts_as_missing():
    class PairLLM:
        def __init__(self):
            self.calls = 0

        def complete_structured_output(self, llm_input, structured_output_schema):
            self.calls += 1
            return pair_reply("YES")

    llm = PairLLM()
    bounds = Bounds(ExtractionLimits(fact_requests_per_node=2))

    links = FactClaimLinker(llm, bounds=bounds).extract(
        SymbolicSessionStore("s1"), [fact("f1"), fact("f2"), claim("c1"), claim("c2")]
    )

    assert llm.calls == 2 and {link.fact_id for link in links} == {"f2"}
    assert bounds.dropped == {"fact_requests_per_node": 1}


# --- the pipeline -------------------------------------------------------------------------


def test_the_pipeline_shares_one_bounds_with_its_extractors():
    pipeline = build_pipeline(JsonLLM({}), limits=ExtractionLimits(items_per_call=1))

    assert pipeline.bounds.limits.items_per_call == 1
    assert pipeline.bounds.dropped == {}


# --- the caps that were silent -------------------------------------------------------------


def test_a_text_is_cut_to_the_characters_limit_logged_and_counted(caplog):
    bounds = Bounds(ExtractionLimits(fact_chars=10))

    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.limits"):
        assert bounds.clip("short", "fact_chars") == "short"
        cut = bounds.clip("x" * 25, "fact_chars", subject="fact f1")

    assert cut.startswith("x" * 10) and "truncated" in cut and "x" * 11 not in cut
    assert bounds.dropped == {"fact_chars": 15}
    (record,) = caplog.records
    assert "fact f1: 15 of 25 characters dropped" in record.getMessage()


def test_a_fact_is_cut_in_the_prompt_of_each_pair_and_reported():
    prompts = []

    class PairLLM:
        def complete_structured_output(self, llm_input, structured_output_schema):
            prompts.append(llm_input[1].content)
            return pair_reply("NO")

    big = Fact(id="f1", fact_text="y" * 5000, verbatim_source="y", grounded_in="t1")
    bounds = Bounds(ExtractionLimits(fact_chars=100))

    FactClaimLinker(PairLLM(), bounds=bounds).extract(
        SymbolicSessionStore("s1"), [big, claim("c1"), claim("c2")]
    )

    assert len(prompts) == 2 and all(len(p) < 400 for p in prompts)
    assert bounds.dropped == {"fact_chars": 4900}  # the fact is cut once, not for each pair


def _task_node(call_id):
    return KGNode(
        node_type="AgentCall",
        node={"id": call_id, "inputContent": "input:user:Do the work.", "outputContent": "done"},
    )


def test_the_tasks_of_one_call_are_cut_to_the_tasks_limit_not_the_items_limit():
    from symbolic_extractor.extractors import TaskExtractionPrompt

    reply = {"tasks": [{"task_text": f"Task {i}."} for i in range(8)]}
    bounds = Bounds(ExtractionLimits(items_per_call=30, tasks_per_call=3))
    extractor = ElementExtractor(
        JsonLLM(reply), TaskExtractionPrompt(bounds), bounds, limit="tasks_per_call"
    )

    tasks = extractor.extract(_task_node("a1"))

    assert [t.task_text for t in tasks] == ["Task 0.", "Task 1.", "Task 2."]
    assert bounds.dropped == {"tasks_per_call": 5}


def test_the_earlier_tasks_shown_for_reuse_are_cut_and_reported(caplog):
    from symbolic_extractor.extractors import TaskExtractionPrompt

    store = SymbolicSessionStore("s1")
    for i in range(6):
        store.add("tasks", Task(id=f"t{i}", task_text=f"Task {i}.", owned_by=f"a{i}"), f"a{i}")
    bounds = Bounds(ExtractionLimits(tasks_per_prompt=2))
    llm = JsonLLM({"tasks": []})

    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.limits"):
        ElementExtractor(llm, TaskExtractionPrompt(bounds), bounds).extract(_task_node("a9"), store)

    assert "Task 5." in llm.prompts[0] and "Task 4." in llm.prompts[0]
    assert "Task 3." not in llm.prompts[0]
    assert bounds.dropped == {"tasks_per_prompt": 4}
    assert "tasks_per_prompt=2" in caplog.records[0].getMessage()


def test_the_tasks_a_task_is_compared_with_are_cut_to_the_most_recent_and_reported():
    from symbolic_extractor.relations import TaskRelationExtractor
    from symbolic_extractor.store import PRECEDED_BY

    store = SymbolicSessionStore("s1")
    for i in range(6):
        store.add("tasks", Task(id=f"p{i}", task_text=f"Earlier {i}.", owned_by="a0"), "a0")
    mine = Task(id="t1", task_text="Mine.", owned_by="a1")
    store.add("tasks", mine, "a1")
    for i in range(6):
        store.link(PRECEDED_BY, "t1", f"p{i}")
    llm = JsonLLM({"implements": []})
    bounds = Bounds(ExtractionLimits(tasks_per_prompt=2))

    TaskRelationExtractor(llm, bounds).extract(store, [mine])

    (prompt,) = llm.prompts
    assert "Earlier 5." in prompt and "Earlier 4." in prompt and "Earlier 3." not in prompt
    assert bounds.dropped == {"tasks_per_prompt": 4}


def _trajectory(*steps):
    from symbolic_extractor.models import SessionTrajectory

    return SessionTrajectory(
        session_id="s1",
        steps=[
            {"call_id": cid, "kind": kind, "parent_id": parent, "start_time": start}
            for cid, kind, parent, start in steps
        ],
    )


def test_the_source_claims_of_a_brief_are_cut_to_the_most_recent_and_reported(caplog):
    from symbolic_extractor.extractors.delegation_claims import Caller, source_claims

    store = SymbolicSessionStore("s1")
    for i in range(10):
        store.add("claims", claim(f"x{i}"), "l0")
    trajectory = _trajectory(("a0", "agent", "", 0), ("l0", "llm", "a0", 1), ("l1", "llm", "a1", 5))
    bounds = Bounds(ExtractionLimits(claims_per_prompt=4))

    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.limits"):
        found = source_claims(store, trajectory, Caller("l1", "a1", "agent"), bounds)

    assert [c.id for c in found] == ["x6", "x7", "x8", "x9"]
    assert bounds.dropped == {"claims_per_prompt": 6}
    assert "source claims" in caplog.records[0].getMessage()


def test_the_claims_the_arguments_of_a_tool_call_are_compared_with_are_cut_and_reported():
    from symbolic_extractor.relations.argument_origin_relations import candidate_claims

    store = SymbolicSessionStore("s1")
    for i in range(7):
        store.add("claims", claim(f"c{i}"), "l1")
    trajectory = _trajectory(
        ("a1", "agent", "", 0), ("l1", "llm", "a1", 1), ("t1", "tool", "a1", 2)
    )
    bounds = Bounds(ExtractionLimits(claims_per_prompt=3))

    found = candidate_claims(store, trajectory, "t1", bounds=bounds)

    assert [c.id for c in found] == ["c4", "c5", "c6"]
    assert bounds.dropped == {"claims_per_prompt": 4}
    # without bounds the module default applies and nothing is reported
    assert len(candidate_claims(store, trajectory, "t1")) == 7


def test_one_claims_limit_and_one_tasks_limit_serve_every_prompt_that_lists_them():
    from symbolic_extractor.extractors.delegation_claims import Caller, source_claims
    from symbolic_extractor.relations.argument_origin_relations import candidate_claims

    store = SymbolicSessionStore("s1")
    for i in range(10):
        store.add("claims", claim(f"x{i}"), "l1")
    trajectory = _trajectory(
        ("a1", "agent", "", 0),
        ("l1", "llm", "a1", 1),
        ("t1", "tool", "a1", 2),
        ("l2", "llm", "a2", 5),
    )
    bounds = Bounds(ExtractionLimits(claims_per_prompt=4))

    source_claims(store, trajectory, Caller("l2", "a2", "agent"), bounds)
    candidate_claims(store, trajectory, "t1", bounds=bounds)

    # the two cuts of 6 are counted under the same name
    assert bounds.dropped == {"claims_per_prompt": 12}
    assert not {"source_claims", "argument_candidates", "earlier_tasks", "task_candidates"} & {
        field.name for field in dataclasses.fields(ExtractionLimits)
    }


def test_a_long_prompt_text_is_cut_with_a_warning(caplog):
    from symbolic_extractor.extractors.claims import MAX_CHARS, _clip

    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.limits"):
        assert _clip("short") == "short"
        cut = _clip("z" * (MAX_CHARS + 5))

    assert len(cut) < MAX_CHARS + 50
    (record,) = caplog.records
    assert "5 of" in record.getMessage() and "prompt_chars" in record.getMessage()


def test_the_texts_of_the_prompts_are_cut_to_prompt_chars_and_reported():
    from symbolic_extractor.extractors import UserConstraintPrompt

    bounds = Bounds(ExtractionLimits(prompt_chars=50))
    llm = JsonLLM({"claims": []})
    node = KGNode(
        node_type="LLMCall", node={"id": "l1", "prompt": "q" * 200, "completion": "a" * 300}
    )

    ElementExtractor(llm, ClaimExtractionPrompt(bounds), bounds).extract(node)
    (prompt,) = llm.prompts

    assert "q" * 51 not in prompt and "a" * 51 not in prompt
    assert bounds.dropped == {"prompt_chars": 150 + 250}

    conversation = KGNode(node_type="Conversation", node={"id": "c1", "query": "r" * 120})
    assert UserConstraintPrompt(bounds).render(conversation) is not None
    assert bounds.dropped == {"prompt_chars": 150 + 250 + 70}


def test_the_texts_of_the_other_prompts_are_cut_and_reported():
    from symbolic_extractor.extractors import TaskExtractionPrompt
    from symbolic_extractor.extractors.capabilities import render_capability_prompt
    from symbolic_extractor.extractors.constraints import render_system_constraint_prompt
    from symbolic_extractor.extractors.delegation_claims import Caller, DelegationClaimPrompt
    from symbolic_extractor.extractors.system_tasks import render_system_task_prompt

    bounds = Bounds(ExtractionLimits(prompt_chars=10))
    agent_prompt = AgentSystemPrompt(
        id="p1", agent_id="x", system_prompt="s" * 30, truncated=False, read_from="l1"
    )
    task_node = KGNode(
        node_type="AgentCall",
        node={"id": "a1", "inputContent": "i" * 25, "outputContent": "o" * 15},
    )

    for render in (
        render_system_task_prompt,
        render_system_constraint_prompt,
        render_capability_prompt,
    ):
        assert "s" * 11 not in render(agent_prompt, bounds)
    assert "i" * 11 not in TaskExtractionPrompt(bounds).render(task_node)

    brief_node = KGNode(
        node_type="AgentCall", node={"id": "a2", "inputContent": "input:x:" + "b" * 25}
    )
    assert "b" * 11 not in DelegationClaimPrompt(Caller("l0", "a0", "boss"), bounds).render(
        brief_node
    )

    assert bounds.dropped == {"prompt_chars": 3 * 20 + 15 + 5 + 15}


def test_a_long_argument_value_is_cut_in_the_prompt_and_reported(caplog):
    from symbolic_extractor.relations.argument_origin_relations import render_prompt

    long_fact = Fact(
        id="f1",
        fact_text="out",
        verbatim_source="out",
        grounded_in="t1",
        tool_name="search",
        tool_arguments={"query": "q" * 800, "n": 3},
    )
    bounds = Bounds(ExtractionLimits(value_chars=100))

    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.limits"):
        prompt = render_prompt(long_fact, [claim("c1")], bounds=bounds)

    assert "q" * 101 not in prompt and "- n = 3" in prompt
    assert bounds.dropped == {"value_chars": 702}  # the JSON text is 802 characters with its quotes
    assert "argument query of tool call t1" in caplog.records[0].getMessage()


def test_the_goal_prompt_cuts_its_texts_with_the_shared_bounds():
    from symbolic_extractor.extractors import GoalExtractionPrompt

    bounds = Bounds(ExtractionLimits(prompt_chars=20))
    node = KGNode(
        node_type="Conversation",
        node={"id": "c1", "query": "r" * 50, "response": "a" * 35},
    )

    prompt = GoalExtractionPrompt(bounds).render(node)

    assert "r" * 21 not in prompt and "a" * 21 not in prompt
    assert bounds.dropped == {"prompt_chars": 30 + 15}
