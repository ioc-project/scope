#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Coding-harness telemetry (Claude Code, Codex): from the spool to the graph and the follow-up jobs."""

import json
from pathlib import Path

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from otlp_helpers import kvs

from scope_lite import otlp
from scope_lite.config import LiteConfig
from scope_lite.ingest import SessionTracker
from scope_lite.jobs import is_harness_span, normalize_session
from scope_lite.pipeline import Pipeline
from scope_lite.retention import Retention
from scope_lite.scheduler import Job, Scheduler
from scope_lite.spool import Spool

FIXTURES = Path(__file__).resolve().parents[2] / "norm" / "tests" / "fixtures"


def rows(name):
    return [json.loads(line) for line in (FIXTURES / name).read_text().splitlines() if line.strip()]


CLAUDE_SPANS, CLAUDE_LOGS = rows("harness_claude_traces.jsonl"), rows("harness_claude_logs.jsonl")


def spool_with_claude(tmp_path):
    spool = Spool(tmp_path / "spool")
    spool.append("native-claude", CLAUDE_SPANS)
    spool.append_logs("native-claude", CLAUDE_LOGS)
    return spool


def graph_session_ids(nodes):
    return [n["id"] for n in nodes if n.get("node_type") == "Session"]


# --- which spans are the harness's ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "span, expected",
    [
        ({"ServiceName": "claude-code"}, True),
        ({"ServiceName": "codex-app-server"}, True),
        ({"ServiceName": "harness-tap"}, True),
        ({"ServiceName": "agentbridge", "SpanName": "agentbridge.a2a.send"}, True),
        ({"ServiceName": "my-app", "SpanName": "x.agent"}, False),
        ({"ServiceName": "my-agent", "SpanName": "claude_code.llm_request"}, True),
        ({"ResourceAttributes": {"service.name": "claude_code"}}, True),
    ],
)
def test_harness_spans_are_told_from_the_applications(span, expected):
    assert is_harness_span(span) is expected


# --- normalization -------------------------------------------------------------------------------------------------


def test_a_harness_session_is_normalized_with_its_logs_and_recorded_under_its_graph_id(tmp_path):
    spool = spool_with_claude(tmp_path)
    pushed = []
    assert normalize_session("native-claude", spool, lambda n, e, run, ov: pushed.append((n, e, run)) or True)
    ((nodes, edges, run_id),) = pushed
    types = {n["node_type"] for n in nodes}
    assert {"Session", "AgentCall", "LLMCall", "ToolCall"} <= types and edges
    (graph_id,) = graph_session_ids(nodes)
    assert graph_id.startswith("harness:session:") and graph_id != "native-claude"  # not the spool key
    assert spool.graph_ids("native-claude") == [graph_id]
    assert spool.owners_of(graph_id) == ["native-claude"]
    assert spool.state("native-claude") == "done"


def test_the_logs_enrich_the_graph(tmp_path):
    with_logs, without = spool_with_claude(tmp_path), Spool(tmp_path / "other")
    without.append("native-claude", CLAUDE_SPANS)
    graphs = {}
    for name, spool in (("with", with_logs), ("without", without)):
        normalize_session(
            "native-claude", spool, lambda n, e, run, ov, name=name: graphs.setdefault(name, (n, e)) and True
        )
    assert json.dumps(graphs["with"], sort_keys=True) != json.dumps(graphs["without"], sort_keys=True)


def test_the_content_of_a_harness_is_left_out_unless_asked(tmp_path):
    texts = {}
    for flag in (False, True):
        spool = Spool(tmp_path / str(flag))
        spool.append("native-claude", CLAUDE_SPANS)
        spool.append_logs("native-claude", CLAUDE_LOGS)
        normalize_session(
            "native-claude", spool, lambda n, e, run, ov, flag=flag: texts.setdefault(flag, n) and True, False, flag
        )
    assert len(texts[True]) >= len(texts[False])


def test_a_session_of_the_sdk_keeps_its_own_id_and_has_no_sidecar(tmp_path):
    spool = Spool(tmp_path / "spool")
    spool.append("s1", [{"ServiceName": "my-app", "SpanName": "noise", "Timestamp": "2026-01-01 00:00:00.000000000"}])
    normalize_session("s1", spool, lambda *a: True)
    assert spool.graph_ids("s1") == ["s1"]


def test_a_session_of_both_kinds_is_pushed_once(tmp_path):
    spool = spool_with_claude(tmp_path)
    export = Path(__file__).resolve().parents[2] / "norm" / "data" / "otel_traces_export.jsonl"
    sdk = [json.loads(line) for line in export.read_text().splitlines() if line.strip()]
    spool.append("native-claude", sdk)
    pushed = []
    assert normalize_session("native-claude", spool, lambda n, e, run, ov: pushed.append(n) or True)
    assert len(pushed) == 1
    ids = spool.graph_ids("native-claude")
    assert ids[0] == "native-claude" and len(ids) == 2 and ids[1].startswith("harness:session:")


# --- the jobs that follow run on the graph's ids ---------------------------------------------------------------------


def test_follow_ups_run_for_the_session_id_the_graph_holds(tmp_path):
    cfg = LiteConfig(home=tmp_path, max_retries=1, retry_backoff_seconds=0.01)
    spool, seen = spool_with_claude(tmp_path), []
    sched = Scheduler(cfg.max_workers, cfg.llm_workers, 1, 0.01)

    def follow(session_id):
        return Job("mce", session_id, lambda: seen.append(session_id) or True)

    pipe = Pipeline(cfg, spool, sched, lambda *a: True, (follow,))
    assert pipe.session_closed("native-claude")
    assert sched.drain(30)
    sched.shutdown()
    assert seen == spool.graph_ids("native-claude") and seen[0].startswith("harness:session:")


def test_retention_removes_the_spool_of_a_harness_session_by_its_graph_id(tmp_path):
    spool = spool_with_claude(tmp_path)
    normalize_session("native-claude", spool, lambda *a: True)
    (graph_id,) = spool.graph_ids("native-claude")

    class Report:
        dry_run, deleted = False, [graph_id]

    retention = Retention.__new__(Retention)
    retention.spool, retention.config = spool, LiteConfig(home=tmp_path)
    retention.cleanup(Report())
    assert spool.sessions() == [] and spool.read_logs("native-claude") == []


# --- placing the records in a session --------------------------------------------------------------------------------


def row(trace, session="", name="span", **kw):
    return {
        "TraceId": trace,
        "SpanId": kw.pop("span", name),
        "session_id": session,
        "SpanName": name,
        "ServiceName": kw.pop("service", "claude-code"),
        **kw,
    }


def test_a_span_without_a_session_takes_that_of_its_trace(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([row("t1", name="permission"), row("t1", "s1", name="tool")])  # same batch, orphan first
    tracker.add([row("t1", name="execution")])  # a later batch, the trace is known
    assert sorted(r["SpanName"] for r in spool.read("s1")) == ["execution", "permission", "tool"]
    assert tracker.dropped == 0


def test_a_span_waits_for_the_session_of_its_trace(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([row("t1", name="early")])
    assert spool.sessions() == []
    tracker.add([row("t1", "s1", name="late")])
    assert [r["SpanName"] for r in spool.read("s1")] == ["late", "early"]


def test_spans_that_cannot_be_placed_are_dropped_or_bounded(tmp_path, monkeypatch):
    from scope_lite import ingest

    monkeypatch.setattr(ingest, "MAX_ORPHANS", 3)
    tracker = SessionTracker(Spool(tmp_path), lambda s: True)
    tracker.add([row("", name="nothing to go by")])
    assert tracker.dropped == 1
    tracker.add([row(f"t{i}") for i in range(5)])
    assert tracker.dropped == 3  # the oldest traces gave way


def test_logs_are_placed_through_the_trace_of_a_span(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([row("t1", "s1")])
    tracker.add_logs([row("t1", name="log")])
    assert [r["SpanName"] for r in spool.read_logs("s1")] == ["log"]


def trace_request(attrs, resource):
    request = ExportTraceServiceRequest()
    resource_spans = request.resource_spans.add()
    resource_spans.resource.attributes.extend(kvs(resource))
    span = resource_spans.scope_spans.add().spans.add(name="s", start_time_unix_nano=1, end_time_unix_nano=2)
    span.attributes.extend(kvs(attrs))
    return request


@pytest.mark.parametrize(
    "attrs, resource, expected",
    [
        ({"session.id": "s-1"}, {}, "s-1"),
        ({"conversation.id": "c-1"}, {"service.name": "codex"}, "c-1"),  # Codex names its session this way
        ({}, {"session.id": "r-1"}, "r-1"),
        ({}, {}, ""),
    ],
)
def test_a_span_finds_its_session_in_the_attributes_of_the_harnesses(attrs, resource, expected):
    (found,) = otlp.span_rows(trace_request(attrs, resource))
    assert found["session_id"] == expected


# --- a run that crosses harnesses is one session ----------------------------------------------------------------------


def test_the_harnesses_of_one_run_share_a_session(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([row("t1", "claude-1", shared_session_id="run-7"), row("t2", "codex-1", shared_session_id="run-7")])
    assert spool.sessions() == ["run-7"] and len(spool.read("run-7")) == 2


def test_a_record_without_the_run_id_follows_its_harness_session(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([row("t1", "claude-1", shared_session_id="run-7")])
    tracker.add([row("t3", "claude-1", name="later")])  # the same harness session, exported without the tag
    tracker.add_logs([row("", "claude-1", name="log")])
    assert [r["SpanName"] for r in spool.read("run-7")] == ["span", "later"]
    assert len(spool.read_logs("run-7")) == 1 and spool.sessions() == ["run-7"]


def test_the_run_id_is_read_from_the_resource():
    request = trace_request({"session.id": "native"}, {"ioc.session.id": "run-7"})
    (found,) = otlp.span_rows(request)
    assert found["session_id"] == "native" and found["shared_session_id"] == "run-7"


def test_two_harnesses_of_one_run_make_one_session_in_the_graph(tmp_path):
    claude = [{**r, "ResourceAttributes": {**r["ResourceAttributes"], "ioc.session.id": "run-7"}} for r in CLAUDE_SPANS]
    codex_logs = [
        {**r, "ResourceAttributes": {**r["ResourceAttributes"], "ioc.session.id": "run-7"}}
        for r in rows("harness_codex_logs.jsonl")
    ]
    spool = Spool(tmp_path)
    spool.append("run-7", claude)
    spool.append_logs("run-7", [*CLAUDE_LOGS, *codex_logs])
    pushed = []
    assert normalize_session("run-7", spool, lambda n, e, run, ov: pushed.append(n) or True)
    assert len(graph_session_ids(pushed[0])) == 1


# --- a harness launched by another one is the same run -----------------------------------------------------------------


def test_a_harness_that_inherits_the_trace_of_another_is_in_its_session(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([row("t1", "claude-1", name="bash tool")])
    tracker.add(
        [
            row("t1", "codex-1", name="turn", service="codex-cli"),
            row("t9", "codex-1", name="later turn", service="codex-cli"),
        ]
    )
    assert spool.sessions() == ["claude-1"]
    assert sorted(r["SpanName"] for r in spool.read("claude-1")) == ["bash tool", "later turn", "turn"]
    tracker.add([row("t10", "codex-1", name="next", service="codex-cli")])  # the harness session stays in the run
    assert spool.sessions() == ["claude-1"] and len(spool.read("claude-1")) == 4


def test_what_a_harness_session_already_spooled_moves_to_the_run(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([row("t1", "claude-1", name="bash tool")])
    tracker.add([row("t5", "codex-1", name="early", service="codex-cli")])  # no link yet: its own session
    spool.append_logs("codex-1", [{"session_id": "codex-1", "Body": "log"}])
    assert sorted(spool.sessions()) == ["claude-1", "codex-1"]
    tracker.add([row("t1", "codex-1", name="turn", service="codex-cli")])  # now it shares the trace
    assert spool.sessions() == ["claude-1"]
    assert sorted(r["SpanName"] for r in spool.read("claude-1")) == ["bash tool", "early", "turn"]
    assert len(spool.read_logs("claude-1")) == 1
    assert tracker.open_ids() == {"claude-1"}


def test_sessions_of_the_sdk_that_share_a_trace_stay_apart(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([row("t1", "a", service="my-app"), row("t1", "b", service="my-app")])
    assert sorted(spool.sessions()) == ["a", "b"]


def test_a_session_that_was_sent_to_normalization_is_not_merged(tmp_path):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True, grace_seconds=0, idle_timeout_seconds=0)
    tracker.add([row("t5", "codex-1", name="own", service="codex-cli")])
    tracker.sweep()  # codex-1 is closed
    tracker.add([row("t1", "claude-1", name="bash tool")])
    tracker.add([row("t1", "codex-1", name="turn", service="codex-cli")])
    assert [r["SpanName"] for r in spool.read("codex-1")] == ["own"]  # untouched
    assert [r["SpanName"] for r in spool.read("claude-1")] == ["bash tool", "turn"]


def test_codex_launched_by_claude_is_one_session_with_the_hop(tmp_path):
    """The shape `norm` links with a trace hop: Codex's spans inherit Claude's trace (TRACEPARENT), under a tool."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("norm_harness_tests", Path(FIXTURES).parent / "test_harness.py")
    norm_tests = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(norm_tests)
    codex = norm_tests.codex_spans(parent="claude-execution")
    for span in codex:
        span["TraceId"] = "trace-claude"
    for span in [*CLAUDE_SPANS, *codex]:  # what the receiver adds: the session of the record
        attrs = span.get("SpanAttributes") or {}
        span["session_id"] = attrs.get("session.id") or attrs.get("conversation.id") or ""
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True)
    tracker.add(CLAUDE_SPANS)
    tracker.add(codex)
    (session,) = spool.sessions()
    pushed = []
    assert normalize_session(session, spool, lambda n, e, run, ov: pushed.append((n, e)) or True)
    nodes, _ = pushed[0]
    assert len(graph_session_ids(nodes)) == 1  # one run, not one session per harness
    harnesses = {n.get("name", "") for n in nodes if n.get("node_type") == "Agent"}
    assert any("codex" in h for h in harnesses) and any("claude" in h for h in harnesses)


def test_spans_that_make_no_session_do_not_put_the_spool_id_among_the_graph_ids(tmp_path):
    """AgentBridge's own spans (`run`, `create_session`) are skipped by the SDK normalization: the graph has no such session."""
    spool = spool_with_claude(tmp_path)
    spool.append(
        "native-claude",
        [{"ServiceName": "my-app", "SpanName": "noise", "Timestamp": "2026-01-01 00:00:00.000000000"}],
    )
    normalize_session("native-claude", spool, lambda *a: True)
    ids = spool.graph_ids("native-claude")
    assert len(ids) == 1 and ids[0].startswith("harness:session:")


def test_the_spans_of_agentbridge_go_to_the_harness_normalization():
    assert is_harness_span({"ServiceName": "agentbridge", "SpanName": "create_session"})
