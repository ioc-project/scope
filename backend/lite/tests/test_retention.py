#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import json
import os
import time

import pytest
from scope_retention import SessionInfo

from scope_lite import cli, retention
from scope_lite.config import LiteConfig
from scope_lite.daemon import Daemon
from scope_lite.retention import Retention, policy_from
from scope_lite.scheduler import Job, Scheduler
from scope_lite.spool import Spool

DAY = 86400.0


class FakeGraph:
    def __init__(self, sessions):
        self.sessions, self.deleted = list(sessions), []

    def list_sessions(self):
        return list(self.sessions)

    def delete_session(self, session_id):
        self.deleted.append(session_id)
        return 3


def old(session_id, days):
    return SessionInfo(session_id, time.time() - days * DAY)


def age(spool, session_id, days):
    """Make every file of a session look ``days`` old."""
    when = time.time() - days * DAY
    for path in spool.root.iterdir():
        if path.name.startswith(session_id + "."):
            os.utime(path, (when, when))


def test_retention_settings_from_the_environment(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith("SCOPE_LITE_RETENTION")]:
        monkeypatch.delenv(name)
    config = LiteConfig.from_env()
    assert not policy_from(config).enabled  # nothing is removed unless the user asks
    assert config.retention_max_delete == 100 and config.retention_interval_seconds == 3600

    monkeypatch.setenv("SCOPE_LITE_RETENTION_MAX_AGE_DAYS", "14")
    monkeypatch.setenv("SCOPE_LITE_RETENTION_MAX_SESSIONS", "500")
    monkeypatch.setenv("SCOPE_LITE_RETENTION_MIN_SESSIONS", "10")
    monkeypatch.setenv("SCOPE_LITE_RETENTION_MAX_DELETE", "25")
    monkeypatch.setenv("SCOPE_LITE_RETENTION_INTERVAL_SECONDS", "5")  # floored: a run lists every session
    monkeypatch.setenv("SCOPE_LITE_RETENTION_DRY_RUN", "yes")
    policy = policy_from(LiteConfig.from_env())
    assert (policy.max_age_seconds, policy.max_sessions, policy.min_sessions) == (14 * DAY, 500, 10)
    assert policy.max_delete_per_run == 25 and policy.dry_run and LiteConfig.from_env().retention_interval_seconds == 60

    monkeypatch.setenv("SCOPE_LITE_RETENTION_MAX_AGE_DAYS", "never")
    assert LiteConfig.from_env().retention_max_age_days is None


def test_spool_prune_older_than(tmp_path):
    spool = Spool(tmp_path)
    for sid in ("finished", "failed", "waiting", "fresh", "logs-only", "protected"):
        spool.append(sid, [{"x": 1}]) if sid != "logs-only" else spool.append_logs(sid, [{"Body": "b"}])
    spool.mark("finished", "done")
    spool.mark("failed", "failed")
    spool.mark("protected", "done")
    spool.mark("fresh", "done")
    for sid in ("finished", "failed", "waiting", "logs-only", "protected"):
        age(spool, sid, 30)
    gone = spool.prune_older_than(time.time() - 7 * DAY, protect={"protected"})
    assert sorted(gone) == ["failed", "finished", "logs-only"]
    assert sorted({p.name.split(".")[0] for p in tmp_path.iterdir()}) == [
        "fresh",
        "protected",
        "waiting",
    ]  # waiting: pending


def test_cleanup_removes_pruned_sessions_from_the_spool(tmp_path):
    spool = Spool(tmp_path / "spool")
    for sid in ("a", "b"):
        spool.append(sid, [{"x": 1}])
        spool.mark(sid, "done")
    graph = FakeGraph([old("a", 40), old("b", 1)])
    r = Retention(LiteConfig(home=tmp_path, retention_max_sessions=1), spool, graph=graph)
    report = r.run_once()
    assert report.deleted == ["a"] and graph.deleted == ["a"]
    assert spool.sessions() == ["b"]


def test_dry_run_changes_neither_graph_nor_spool(tmp_path):
    spool = Spool(tmp_path / "spool")
    spool.append("a", [{"x": 1}])
    spool.mark("a", "done")
    age(spool, "a", 90)
    graph = FakeGraph([old("a", 90)])
    r = Retention(LiteConfig(home=tmp_path, retention_max_age_days=7, retention_dry_run=True), spool, graph=graph)
    report = r.run_once()
    assert [p.session.id for p in report.planned] == ["a"] and graph.deleted == [] and spool.sessions() == ["a"]


def test_sessions_with_a_job_or_open_spans_are_kept(tmp_path):
    spool = Spool(tmp_path / "spool")
    scheduler = Scheduler(1, 1, 0)
    import threading

    gate = threading.Event()
    scheduler.submit(Job("mce", "busy", lambda: gate.wait(5) or True))
    from scope_lite.ingest import SessionTracker

    tracker = SessionTracker(spool, lambda s: True)
    tracker.add([{"session_id": "streaming", "SpanName": "x"}])
    graph = FakeGraph([old("busy", 90), old("streaming", 90), old("idle", 90)])
    r = Retention(LiteConfig(home=tmp_path, retention_max_age_days=7), spool, scheduler, tracker, graph=graph)
    assert r.protected() == {"busy", "streaming"}
    assert r.run_once().deleted == ["idle"]
    gate.set()
    scheduler.shutdown(5)


def test_old_spool_entries_go_with_the_age_limit_even_without_a_graph_session(tmp_path):
    spool = Spool(tmp_path / "spool")
    spool.append_logs("logs-only", [{"Body": "b"}])
    age(spool, "logs-only", 60)
    r = Retention(LiteConfig(home=tmp_path, retention_max_age_days=30), spool, graph=FakeGraph([]))
    r.run_once()
    assert spool.read_logs("logs-only") == []


def test_daemon_runs_retention_and_reports_it(tmp_path):
    graph = FakeGraph([old("gone", 90), old("kept", 1)])
    config = LiteConfig(home=tmp_path, port=0, retention_max_age_days=7)
    daemon = Daemon(config, ingest=lambda *a: True, follow_ups=(), retention_graph=graph)
    daemon.spool.append("gone", [{"x": 1}])
    daemon.spool.mark("gone", "done")
    assert daemon.stats()["retention"] == {"enabled": True, "dry_run": False, "last_run": None}
    daemon.retention.run_once()
    last = daemon.stats()["retention"]["last_run"]
    assert graph.deleted == ["gone"] and last["deleted"] == 1 and last["nodes_deleted"] == 3
    assert daemon.spool.sessions() == []
    daemon.scheduler.shutdown(1)


def test_a_daemon_without_limits_has_no_retention_thread(tmp_path):
    daemon = Daemon(LiteConfig(home=tmp_path, port=0), ingest=lambda *a: True, follow_ups=())
    daemon.start()
    try:
        assert daemon.stats()["retention"]["enabled"] is False and daemon.retention.pruner._thread is None
    finally:
        daemon.stop(5)


def test_prune_command(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path))
    for name in [n for n in os.environ if n.startswith("SCOPE_LITE_RETENTION")]:
        monkeypatch.delenv(name)
    assert cli.main(["prune"]) == 2 and "No retention limit" in capsys.readouterr().out

    graph = FakeGraph([old("a", 90), old("b", 1)])
    monkeypatch.setattr(retention, "LazyGraph", lambda: graph)
    assert cli.main(["prune", "--max-age-days", "7", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert (
        "would remove a (age)" in out and json.loads(out[: out.index("}") + 1])["planned"] == 1 and graph.deleted == []
    )
    assert cli.main(["prune", "--max-age-days", "7"]) == 0
    assert graph.deleted == ["a"]
    with pytest.raises(SystemExit):
        cli.main(["prune", "--max-age-days", "soon"])


def test_a_session_stored_over_the_limit_prunes_without_waiting_for_the_tick(tmp_path):
    import time

    graph = FakeGraph([old("a", 3), old("b", 2), old("c", 1)])
    config = LiteConfig(home=tmp_path, port=0, retention_max_sessions=3, retention_trigger_gap_seconds=0)
    daemon = Daemon(config, ingest=lambda *a: True, follow_ups=(), retention_graph=graph)
    daemon.spool.append("d", [{"x": 1}])
    daemon.pipeline.on_ingested("d")  # the first session after start: the count is unknown, so it runs
    end = time.monotonic() + 3
    while time.monotonic() < end and not daemon.stats()["retention"]["last_run"]:
        time.sleep(0.01)
    assert daemon.stats()["retention"]["last_run"]["sessions_before"] == 3
    graph.sessions.append(old("d", 0))
    daemon.pipeline.on_ingested("d")  # 3 + 1 > 3
    while time.monotonic() < end and not graph.deleted:
        time.sleep(0.01)
    assert graph.deleted == ["a"]
    daemon.scheduler.shutdown(1)


def test_a_failing_hook_does_not_fail_the_normalization(tmp_path):
    from scope_lite.pipeline import Pipeline

    spool = Spool(tmp_path / "spool")
    spool.append("s", [{"Timestamp": "2026-01-01T00:00:00Z", "SpanName": "x"}])
    pipeline = Pipeline(LiteConfig(home=tmp_path), spool, Scheduler(1, 1, 0), lambda *a: True)
    pipeline.on_ingested = lambda sid: 1 / 0
    import scope_lite.pipeline as module

    module_normalize = module.normalize_session
    module.normalize_session = lambda *a: True
    try:
        assert pipeline._normalize("s") is True
    finally:
        module.normalize_session = module_normalize
