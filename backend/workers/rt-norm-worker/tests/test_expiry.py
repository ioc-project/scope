#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import threading
import time

from rt_norm_worker import MemoryFacts, Pipeline
from rt_norm_worker.engine import session_prefix

from test_receiver import ROWS, span


def of_session(facts, session):
    return [k for k in facts.facts if k.startswith(session_prefix(session))]


def other_session(row_span, session):
    row = dict(row_span)
    row["ResourceAttributes"] = {**row["ResourceAttributes"], "ioc.session.id": session}
    row["TraceId"] = "ff" * 16
    return row


def wait_until(condition, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def test_facts_of_a_silent_session_are_deleted_and_the_graph_stays():
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=0.3)
    pipeline.handle("trace", ROWS)
    assert of_session(facts, "sess-1")
    nodes = dict(facts.graph_nodes)
    assert wait_until(lambda: not of_session(facts, "sess-1"))
    assert facts.graph_nodes == nodes and nodes
    assert pipeline.expiry.stats["expired"] == 1
    pipeline.close()


def test_a_new_span_restarts_the_countdown():
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=0.5)
    pipeline.handle("trace", ROWS[:2])
    for _ in range(4):  # keeps the session alive for longer than one idle period
        time.sleep(0.25)
        pipeline.handle("trace", [span(f"00000000000000a{_}", "", "fs.read_file")])
    assert of_session(facts, "sess-1")  # 1.0 s have passed, the idle time is 0.5 s
    assert wait_until(lambda: not of_session(facts, "sess-1"))
    pipeline.close()


def test_each_session_has_one_timer_and_its_own_countdown():
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=0.4)
    other = [other_session(r, "sess-2") for r in ROWS]
    pipeline.handle("trace", ROWS)
    pipeline.handle("trace", other)
    for _ in range(5):  # many spans of sess-1 still make one timer
        pipeline.handle("trace", [span(f"00000000000000b{_}", "", "fs.read_file")])
    assert sorted(pipeline.expiry.timers) == ["sess-1", "sess-2"]
    assert (
        len([t for t in threading.enumerate() if isinstance(t, threading.Timer)]) <= 2
    )
    assert wait_until(
        lambda: not of_session(facts, "sess-1") and not of_session(facts, "sess-2")
    )
    pipeline.close()


def test_after_a_restart_stored_facts_get_their_timers_back():
    facts = MemoryFacts()
    Pipeline("c", facts).handle("trace", ROWS)  # a first run, with no expiry
    assert of_session(facts, "sess-1")
    again = Pipeline(
        "c", facts, idle=0.3
    )  # the application starts again on the same store
    assert "sess-1" in again.expiry.timers and again.expiry.stats["resumed"] == 1
    assert wait_until(lambda: not of_session(facts, "sess-1"))
    again.close()


def test_a_span_after_expiry_is_counted_and_logged(caplog):
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=0.2)
    pipeline.handle("trace", ROWS[:2])
    assert (
        pipeline.stats["late_spans"] == 0 and pipeline.stats["reopened_sessions"] == 0
    )
    assert wait_until(lambda: not of_session(facts, "sess-1"))

    with caplog.at_level("WARNING", logger="rt_norm"):
        pipeline.handle("trace", ROWS[2:3])  # a late span of the expired session
        pipeline.handle("trace", ROWS[3:4])
    assert pipeline.stats["reopened_sessions"] == 1  # logged once per reopening
    assert pipeline.stats["late_spans"] == 2  # but every late span is counted
    assert (
        sum("after its working facts were deleted" in r.message for r in caplog.records)
        == 1
    )
    assert "sess-1" in pipeline.expiry.reopened
    assert wait_until(lambda: not of_session(facts, "sess-1"))  # it expires again
    assert "sess-1" not in pipeline.expiry.reopened
    pipeline.close()


def test_a_new_session_and_an_ongoing_one_are_not_late():
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=5)
    pipeline.handle("trace", ROWS)
    pipeline.handle("trace", [span("00000000000000c1", "", "fs.read_file")])
    assert pipeline.stats["late_spans"] == 0
    pipeline.close()


def session_status(facts):
    return {
        n["status"] for n in facts.graph_nodes.values() if n["node_type"] == "Session"
    }


def test_a_session_is_running_until_its_facts_expire_then_done():
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=0.3)
    pipeline.handle("trace", ROWS)
    assert session_status(facts) == {"running"}
    assert wait_until(lambda: not of_session(facts, "sess-1"))
    assert session_status(facts) == {"done"}
    assert pipeline.expiry.stats["done"] == 1
    pipeline.close()


def test_a_placeholder_turn_keeps_the_session_running():
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=0.3)
    pipeline.handle(
        "trace", ROWS[:2]
    )  # the turn spans never arrive: a placeholder stands in
    assert session_status(facts) == {"running"}
    assert wait_until(lambda: not of_session(facts, "sess-1"))
    assert session_status(facts) == {"running"}
    assert pipeline.expiry.stats["kept_running"] == 1
    pipeline.close()


def test_a_missing_parent_span_keeps_the_session_running():
    # Every turn span is here, so there is no placeholder, but the turn names a parent that
    # never arrived (still open, or lost): the graph is known to be incomplete.
    child = dict(ROWS[3], ParentSpanId="00000000000000ff")
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=0.3)
    pipeline.handle("trace", [*ROWS[:3], child])
    assert any("/wanted:" in k for k in facts.facts)
    assert wait_until(lambda: not of_session(facts, "sess-1"))
    assert session_status(facts) == {"running"}
    assert pipeline.expiry.stats["kept_running"] == 1
    pipeline.close()


def test_a_new_span_after_expiry_makes_the_session_running_again():
    facts = MemoryFacts()
    pipeline = Pipeline("c", facts, idle=0.3)
    pipeline.handle("trace", ROWS)
    assert wait_until(lambda: session_status(facts) == {"done"})
    pipeline.handle("trace", [span("00000000000000b1", "", "fs.read_file")])
    assert session_status(facts) == {"running"}
    # the late span's own facts expire too, and the session closes again
    assert wait_until(lambda: session_status(facts) == {"done"})
    pipeline.close()
