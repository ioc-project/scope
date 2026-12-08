#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

from scope_lite.config import LiteConfig
from scope_lite.pipeline import Pipeline
from scope_lite.scheduler import Job, Scheduler
from scope_lite.spool import Spool

EXPORT = Path(__file__).resolve().parents[2] / "norm" / "data" / "otel_traces_export.jsonl"
BASELINE = (173, 572)  # nodes, edges of normalize() on the whole export


def load():
    return [json.loads(line) for line in EXPORT.read_text().splitlines() if line.strip()]


def build(tmp_path, ingest, follow_ups=()):
    cfg = LiteConfig(home=tmp_path, max_retries=1, retry_backoff_seconds=0.01)
    spool = Spool(cfg.spool_dir)
    sched = Scheduler(cfg.max_workers, cfg.llm_workers, cfg.max_retries, cfg.retry_backoff_seconds)
    return spool, sched, Pipeline(cfg, spool, sched, ingest, follow_ups)


def test_replay_matches_normalize_baseline(tmp_path):
    pushed = []
    spool, sched, pipe = build(tmp_path, lambda n, e, run, ov: pushed.append((n, e, run, ov)) or True)
    spans = load()
    sessions = {s["session_id"] for s in spans}
    assert len(sessions) == 1
    (sid,) = sessions
    spool.append(sid, spans)

    assert pipe.session_closed(sid)
    assert sched.drain(30)
    sched.shutdown()

    ((nodes, edges, run_id, override),) = pushed
    assert (len(nodes), len(edges)) == BASELINE
    assert run_id == sid and override is False
    assert spool.state(sid) == "done" and spool.pending() == []


def follow_up_into(seen):
    def follow(sid):
        return Job("mce", sid, lambda: seen.append(sid) or True)

    return follow


def test_follow_up_runs_after_normalization(tmp_path):
    seen = []
    follow = follow_up_into(seen)
    spool, sched, pipe = build(tmp_path, lambda *a: True, (follow,))
    spool.append("s1", load())
    pipe.session_closed("s1")
    assert sched.drain(30) and seen == ["s1"]
    sched.shutdown()


def test_failed_ingest_marks_failed_and_skips_follow_up(tmp_path):
    seen = []
    follow = follow_up_into(seen)
    spool, sched, pipe = build(tmp_path, lambda *a: False, (follow,))
    spool.append("s1", load())
    pipe.session_closed("s1")
    assert sched.drain(30)
    sched.shutdown()
    assert seen == [] and spool.state("s1") == "failed"


def test_recover_requeues_only_unfinished_sessions(tmp_path):
    pushed = []
    spool, sched, pipe = build(tmp_path, lambda n, e, run, ov: pushed.append(run) or True)
    spool.append("crashed", load())
    spool.append("finished", load())
    spool.mark("finished", "done")
    assert pipe.recover() == 1
    assert sched.drain(30)
    sched.shutdown()
    assert pushed == ["crashed"]


def test_spans_are_normalized_by_start_time_whatever_their_arrival_order(tmp_path):
    """A child span ends, so is exported, before its parent: the links to the parent must not depend on that."""
    from collections import Counter

    from scope_lite.jobs import normalize_session

    spool = Spool(tmp_path / "spool")
    spans = sorted(load(), key=lambda s: s["Timestamp"])
    spool.append("in-order", spans)
    spool.append("children-first", list(reversed(spans)))  # the worst arrival order: every child before its parent

    shapes = {}
    for sid in ("in-order", "children-first"):
        pushed = []
        assert normalize_session(sid, spool, lambda n, e, run, ov: pushed.append((n, e)) or True)
        nodes, edges = pushed[0]
        shapes[sid] = (len(nodes), Counter(e["edge_type"] for e in edges))

    assert shapes["children-first"] == shapes["in-order"]
    assert shapes["in-order"][1]["hasToolCall"] > 0
