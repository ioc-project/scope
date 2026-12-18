# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""DC-1 restating, DC-3, DE-1-CM and CE-1 unreconciled ignore a conflict between two claims of the
same agent. The other rules keep it."""

from helpers import call, claim, edge, ids, run, transition
from test_ce1 import UNRECONCILED, conflict
from test_conflicts import HUB, hub, query_graph
from test_handoffs import dilution

from failure_detection import Delta, Engine
from failure_detection.primitives import conflict_pairs, cross_agent_pairs


def with_agent(delta, agent, *call_ids):
    """The calls of `delta` named in `call_ids`, now run by `agent`."""
    delta.calls = [
        c.model_copy(update={"agent": agent}) if c.id in call_ids else c for c in delta.calls
    ]
    return delta


def peers():
    return Delta(
        calls=HUB[1:],
        claims=[claim("a", "L1"), claim("b", "L2")],
        edges=[edge("a", "contradicts", "b")],
        transitions=[transition("W1", "W2", "handoff")],
    )


def test_dc3_peers_of_one_agent_are_not_reported():
    assert ids(run(peers()), rule="DC-3") == [("a", "b")]
    assert ids(run(with_agent(peers(), "a", "L2")), rule="DC-3") == []


def test_de1_cm_a_conflict_within_one_agent_is_not_reported():
    assert ids(run(query_graph()), rule="DE-1-CM") == [("a", "b")]
    assert ids(run(with_agent(query_graph(), "a", "L2")), rule="DE-1-CM") == []


def test_ce1_unreconciled_a_conflict_within_one_agent_is_not_reported_live_or_final():
    for level in ("detect", "risk"):
        assert ids(run(conflict()), level, UNRECONCILED) == [("a", "b")]
        assert ids(run(with_agent(conflict(), "x", "E1", "E2")), level, UNRECONCILED) == []


def test_ce1_unreconciled_two_agents_keep_the_conflict():
    d = with_agent(with_agent(conflict(), "x", "E1"), "y", "E2")

    assert ids(run(d), rule=UNRECONCILED) == [("a", "b")]


def test_a_claim_of_an_unknown_agent_keeps_the_conflict():
    # E1 and E2 have no agent: nothing says they are the same one
    assert ids(run(conflict()), rule=UNRECONCILED) == [("a", "b")]
    assert ids(run(with_agent(conflict(), "x", "E1")), rule=UNRECONCILED) == [("a", "b")]


def test_dc1_restating_a_conflict_within_one_agent_is_not_reported():
    assert ids(run(dilution()), rule="DC-1 restating") == [("W1", "W2")]
    assert ids(run(dilution(same_agent=True)), rule="DC-1 restating") == []


def test_the_filter_only_removes_the_pairs_of_one_agent():
    engine = Engine()
    engine.process(with_agent(hub(), "mod", "L1", "L2"))

    assert conflict_pairs(engine.graph) == (("a", "b"),)
    assert cross_agent_pairs(engine.graph) == ()


def test_ic1_still_reads_the_conflicts_of_one_agent():
    d = Delta(
        calls=[
            call("A", agent="a", start=0, end=1, input_facts=("f",)),
            call("B", agent="a", start=2, end=3, input_facts=("f",)),
        ],
        claims=[claim("k", "A", force="committing"), claim("c", "B")],
        edges=[edge("k", "contradicts", "c")],
    )

    assert ids(run(d), rule="IC-1") == [("k", "c")]
