#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from norm import normalize_harness
from rt_norm_worker import MemoryFacts, RowEngine

CAP = "c"
SESSION = "sess-1"


def span(span_id, parent, name, *, attrs=None, native=True, start=100.0):
    resource = {
        "ioc.session.id": SESSION,
        "ioc.agent.id": "agent-x",
        "service.name": "codex_exec",
    }
    attributes = {"turn_id": "t1", **(attrs or {})}
    if native:
        attributes["conversation.id"] = "conv-1"
    return {
        "Timestamp": f"2026-12-11 13:10:{int(start) % 60:02d}.000000000",
        "ServiceName": "codex_exec",
        "ResourceAttributes": resource,
        "TraceId": "trace-1",
        "SpanId": span_id,
        "ParentSpanId": parent,
        "SpanName": name,
        "Duration": "1000000",
        "StatusCode": "Unset",
        "SpanAttributes": attributes,
    }


# Children first: usage span, then the model request, then the turn that owns them.
ROWS = [
    span(
        "u1",
        "m1",
        "sse_usage",
        attrs={"gen_ai.usage.input_tokens": "11", "gen_ai.usage.output_tokens": "5"},
        start=101,
    ),
    span("m1", "r1", "run_sampling_request", attrs={"model": "gpt-x"}, start=102),
    span("r1", "t1s", "run_turn", native=False, start=103),
    span("t1s", "", "session_task.turn", native=False, start=104),
]


def stream(rows, facts):
    for row in rows:
        RowEngine(CAP, facts).process("trace", row)  # a new engine per row


def batch(rows):
    replay = normalize_harness(CAP, traces=rows, logs=[], include_content=True)
    # A live feed says "running"; the batch says "done" (see test_expiry for the switch).
    for node in replay.nodes:
        if node["node_type"] == "Session":
            node["status"] = "running"
    return {n["id"]: n for n in replay.nodes}, {
        (e["edge_type"], e["from_id"], e["to_id"]): e for e in replay.edges
    }


def test_row_by_row_equals_batch():
    facts = MemoryFacts()
    stream(ROWS, facts)
    nodes, edges = batch(ROWS)
    assert nodes and facts.graph_nodes == nodes
    assert facts.graph_edges == edges


def test_a_call_gets_a_placeholder_turn_until_the_real_turn_arrives():
    facts = MemoryFacts()
    stream(ROWS[:2], facts)  # usage span and model request only: no turn span yet
    kinds = {n["node_type"] for n in facts.graph_nodes.values()}
    assert {
        "Session",
        "AgentCall",
        "LLMCall",
    } <= kinds  # placeholders up to the Session
    (placeholder,) = [
        n for n in facts.graph_nodes.values() if n["node_type"] == "AgentCall"
    ]

    stream(ROWS[2:], facts)  # the turn spans arrive and fill the same node
    (turn,) = [n for n in facts.graph_nodes.values() if n["node_type"] == "AgentCall"]
    assert turn["id"] == placeholder["id"] and turn != placeholder
    nodes, edges = batch(ROWS)
    assert facts.graph_nodes == nodes and facts.graph_edges == edges


def test_a_late_usage_span_updates_the_call_in_place():
    facts = MemoryFacts()
    stream(ROWS[1:], facts)  # everything but the usage span
    (call,) = [n for n in facts.graph_nodes.values() if n["node_type"] == "LLMCall"]
    assert "promptTokenCount" not in call

    stream(ROWS[:1], facts)
    (after,) = [n for n in facts.graph_nodes.values() if n["node_type"] == "LLMCall"]
    assert after["id"] == call["id"] and after["promptTokenCount"] == 11


def test_spans_without_a_session_id_wait_until_the_trace_has_one():
    facts = MemoryFacts()
    stream(
        list(reversed(ROWS)), facts
    )  # turn spans first, before any span names the session
    nodes, edges = batch(ROWS)
    assert facts.graph_nodes == nodes and facts.graph_edges == edges


def test_nothing_is_kept_about_rows_that_are_not_entities():
    facts = MemoryFacts()
    stream([span("x1", "", "fs.read_file")], facts)
    assert facts.graph_nodes == {}


def test_finish_removes_the_working_facts_and_keeps_the_graph():
    facts = MemoryFacts()
    stream(ROWS, facts)
    RowEngine(CAP, facts).finish()
    assert not [k for k in facts.facts if k.startswith("rn:")]
    assert facts.graph_nodes


def test_a_plain_span_between_two_entities_is_kept_and_places_what_hangs_below_it():
    mid = span(
        "mid", "m1", "build_prompt", start=100.5
    )  # not an entity: usage -> mid -> m1
    below = span(
        "u2", "mid", "sse_usage", attrs={"gen_ai.usage.input_tokens": "7"}, start=100
    )
    stray = span("z1", "", "fs.read_file", start=99)

    rows = [below, mid, *ROWS[1:]]  # children first; the usage span hangs under `mid`
    facts = MemoryFacts()
    stream([*rows, stray], facts)  # stray adds no new session pairing
    nodes, edges = batch(rows)
    assert facts.graph_nodes == nodes and facts.graph_edges == edges
    kept = [m for k, v in facts.scan("rn:") if "/row:" in k for m in v]
    assert (
        len(kept) == len(rows) + 1
    )  # every span is kept: `mid` links the usage, `stray` is spare


def muse(span_id, name, session="muse-session", **attrs):
    return {
        "ServiceName": "muse-code",
        "ResourceAttributes": {"service.name": "muse-code", "ioc.session.id": "shared"},
        "TraceId": "muse-trace" if session == "muse-session" else "other",
        "SpanId": span_id,
        "SpanName": name,
        "Timestamp": "2026-01-01 00:00:00.000000000",
        "Duration": "10000000",
        "StatusCode": "Ok",
        "SpanAttributes": {"session.id": session, "turn.id": "turn-1", **attrs},
    }


def test_muse_spans_row_by_row_equal_batch():
    rows = [
        muse("tool", "execute_tool read_file", **{"gen_ai.tool.name": "read_file"}),
        muse(
            "chat",
            "chat muse-test",
            **{
                "gen_ai.request.model": "muse-test",
                "gen_ai.usage.input_tokens": "7",
                "gen_ai.input.messages": "Synthetic input",
            },
        ),
        muse("detached", "chat muse-test", session="other"),
        muse("turn", "turn"),
    ]
    facts = MemoryFacts()
    for row in rows:
        RowEngine(CAP, facts).process("trace", row)
    nodes, edges = batch(rows)
    assert nodes and facts.graph_nodes == nodes and facts.graph_edges == edges


def test_a_feed_in_any_order_works_when_children_are_not_promised_first():
    import random

    shuffled = list(ROWS)
    random.Random(7).shuffle(shuffled)
    facts = MemoryFacts()
    for row in shuffled:
        RowEngine(CAP, facts).process("trace", row)
    nodes, edges = batch(ROWS)
    assert facts.graph_nodes == nodes and facts.graph_edges == edges
