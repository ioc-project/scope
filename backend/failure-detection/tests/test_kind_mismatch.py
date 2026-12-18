# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""A conflict between two claims of different kinds is dropped (`kind_mismatch`)."""

import pytest
from helpers import call, claim, edge, fact, ids
from test_conflicts import hub, stale_graph

from failure_detection import Delta, Engine, dropped_conflicts


def detect(delta):
    """The engine after the whole delta and the end of the session, and what it found."""
    engine = Engine()
    findings = engine.process(delta) + engine.finalize()
    return engine, findings


def with_kinds(delta, **kinds):
    """The claims of `delta` with the given kinds (claim id -> kind)."""
    delta.claims = [c.model_copy(update={"kind": kinds.get(c.id, c.kind)}) for c in delta.claims]
    return delta


def test_a_conflict_between_two_kinds_is_dropped_with_its_reason():
    engine, findings = detect(with_kinds(hub(), a="factual", b="evaluative"))

    assert dropped_conflicts(engine.graph) == (("a", "b", "kind_mismatch"),)
    assert ids(findings, rule="CC-3") == []
    assert ids(findings, level="risk", rule="CE-1 unreconciled contradiction") == []
    assert ids(findings, rule="CE-1 unreconciled contradiction") == []


def test_the_same_kind_keeps_the_conflict():
    engine, findings = detect(with_kinds(hub(), a="factual", b="factual"))

    assert dropped_conflicts(engine.graph) == ()
    assert ids(findings, rule="CC-3") == [("a", "b")]
    assert ids(findings, level="risk", rule="CE-1 unreconciled contradiction") == [("a", "b")]


@pytest.mark.parametrize(
    "kinds", [{"a": "factual"}, {"b": "evaluative"}, {}], ids=["a only", "b only", "neither"]
)
def test_a_claim_with_no_kind_keeps_the_conflict(kinds):
    engine, findings = detect(with_kinds(hub(), **kinds))

    assert dropped_conflicts(engine.graph) == ()
    assert ids(findings, rule="CC-3") == [("a", "b")]


def test_any_two_different_kinds_are_dropped():
    engine, _ = detect(with_kinds(hub(), a="recommendation", b="factual"))

    assert dropped_conflicts(engine.graph) == (("a", "b", "kind_mismatch"),)


def test_the_raw_edge_stays_in_the_graph():
    engine, _ = detect(with_kinds(hub(), a="factual", b="evaluative"))

    assert engine.graph.out("a", "contradicts") == ["b"]


def test_a_kind_that_arrives_later_drops_the_conflict():
    engine = Engine()
    engine.process(hub())  # no kind yet: the conflict stands
    assert dropped_conflicts(engine.graph) == ()

    engine.process(with_kinds(Delta(claims=hub().claims), a="factual", b="evaluative"))

    assert dropped_conflicts(engine.graph) == (("a", "b", "kind_mismatch"),)
    assert ids(engine.finalize(), rule="CC-3") == []


def test_cc4_a_missed_update_of_another_kind_is_dropped():
    kept = detect(with_kinds(stale_graph(), x="factual", b="factual"))[1]
    dropped = detect(with_kinds(stale_graph(), x="factual", b="evaluative"))[1]

    assert ids(kept, rule="CC-4") == [("b", "x")]
    assert ids(dropped, rule="CC-4") == []


def test_ic1_a_commitment_has_no_kind_so_it_keeps_its_conflicts():
    d = Delta(
        calls=[
            call("A", agent="a", start=0, end=1, input_facts=("f",)),
            call("B", agent="a", start=2, end=3, input_facts=("f",)),
        ],
        claims=[claim("k", "A", force="committing"), claim("c", "B", kind="factual")],
        edges=[edge("k", "contradicts", "c")],
    )

    assert ids(detect(d)[1], rule="IC-1") == [("k", "c")]


def test_a_claim_contradicted_by_a_fact_is_never_dropped():
    d = Delta(
        calls=[call("L", final=True, agent="a", start=1, end=2), call("T", "tool", agent="a")],
        claims=[claim("c", "L", kind="evaluative")],
        facts=[fact("f", "T")],
        edges=[edge("f", "contradicts", "c")],
    )
    engine, findings = detect(d)

    assert dropped_conflicts(engine.graph) == ()
    assert ids(findings, rule="CE-1 contradicted by evidence") == [("c", "f")]
