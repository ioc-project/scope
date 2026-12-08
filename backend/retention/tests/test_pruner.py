#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import threading

from scope_retention import PeriodicPruner, RetentionPolicy, SessionInfo, prune

DAY = 86400.0


class FakeGraph:
    def __init__(self, sessions, fail=()):
        self.sessions, self.fail, self.deleted = list(sessions), set(fail), []

    def list_sessions(self):
        return list(self.sessions)

    def delete_session(self, session_id):
        if session_id in self.fail:
            raise RuntimeError("boom")
        self.deleted.append(session_id)
        self.sessions = [s for s in self.sessions if s.id != session_id]
        return 10


def graph(*ages, **kw):
    return FakeGraph([SessionInfo(f"s{i}", 100 * DAY - a * DAY) for i, a in enumerate(ages)], **kw)


def test_prune_deletes_what_the_policy_chooses():
    g = graph(1, 30, 20)
    report = prune(g, RetentionPolicy.from_days(10), now=100 * DAY)
    assert g.deleted == ["s1", "s2"] and report.deleted == ["s1", "s2"]
    assert report.nodes_deleted == 20 and report.sessions_before == 3 and not report.errors
    assert report.summary()["deleted"] == 2


def test_dry_run_plans_but_deletes_nothing():
    g = graph(1, 30)
    report = prune(g, RetentionPolicy.from_days(10, dry_run=True), now=100 * DAY)
    assert [p.session.id for p in report.planned] == ["s1"] and report.deleted == [] and g.deleted == []


def test_a_failing_session_is_reported_and_the_others_go_on():
    g = graph(30, 40, 50, fail={"s1"})
    report = prune(g, RetentionPolicy.from_days(10), now=100 * DAY)
    assert report.deleted == ["s2", "s0"] and list(report.errors) == ["s1"] and "boom" in report.errors["s1"]


def test_disabled_policy_does_not_even_list():
    class Untouchable:
        def list_sessions(self):
            raise AssertionError("listed")

    assert prune(Untouchable(), RetentionPolicy()).deleted == []


def test_protected_sessions_are_asked_at_each_run_and_kept():
    g = graph(30, 40)
    pruner = PeriodicPruner(g, RetentionPolicy.from_days(10), protected=lambda: {"s1"})
    report = pruner.run_once()
    assert report.deleted == ["s0"] and pruner.last_report is report


def test_periodic_pruner_runs_on_its_timer_and_stops():
    g = graph(30)
    done = threading.Event()
    reports = []
    pruner = PeriodicPruner(
        g,
        RetentionPolicy.from_days(10),
        interval_seconds=0.05,
        initial_delay_seconds=0.01,
        on_report=lambda r: (reports.append(r), done.set()),
    )
    pruner.start()
    assert done.wait(5)
    pruner.stop()
    n = len(reports)
    threading.Event().wait(0.2)
    assert len(reports) == n and g.deleted == ["s0"]  # stopped: no more runs


def test_a_disabled_policy_starts_no_thread():
    pruner = PeriodicPruner(graph(30), RetentionPolicy())
    pruner.start()
    assert pruner._thread is None


def test_a_failing_run_does_not_kill_the_timer():
    class Flaky(FakeGraph):
        calls = 0

        def list_sessions(self):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise RuntimeError("database down")
            return super().list_sessions()

    g = Flaky([SessionInfo("old", 0.0)])
    done = threading.Event()
    pruner = PeriodicPruner(
        g,
        RetentionPolicy(max_age_seconds=1),
        interval_seconds=0.05,
        initial_delay_seconds=0.01,
        on_report=lambda r: done.set(),
    )
    pruner.start()
    assert done.wait(5)
    pruner.stop()
    assert g.deleted == ["old"] and Flaky.calls >= 2


def wait_for(condition, timeout=3.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end and not condition():
        time.sleep(0.01)
    return condition()


def test_the_session_limit_triggers_a_run_when_it_is_passed():
    g = graph(5, 4, 3)  # three sessions, limit 3
    runs = []
    pruner = PeriodicPruner(g, RetentionPolicy(max_sessions=3), trigger_gap_seconds=0, on_report=runs.append)
    assert pruner.session_added()  # the count is not known yet: the first call runs
    assert wait_for(lambda: len(runs) == 1) and g.deleted == []
    g.sessions.append(SessionInfo("new", 100 * DAY))  # a fourth session reaches the graph
    assert pruner.session_added()  # 3 known + 1 = 4 > 3
    assert wait_for(lambda: len(runs) == 2)
    assert g.deleted == ["s0"] and runs[1].sessions_before == 4  # the oldest went


def test_below_the_limit_nothing_runs():
    g = graph(5, 4)
    runs = []
    pruner = PeriodicPruner(g, RetentionPolicy(max_sessions=5), trigger_gap_seconds=0, on_report=runs.append)
    pruner.run_once()
    assert not pruner.session_added() and len(runs) == 1  # 2 + 1 = 3 <= 5


def test_triggers_are_spaced_by_the_gap_and_never_overlap():
    g = graph(*range(1, 6))
    runs = []
    pruner = PeriodicPruner(g, RetentionPolicy(max_sessions=2), trigger_gap_seconds=3600, on_report=runs.append)
    pruner.run_once()
    assert not pruner.session_added()  # over the limit, but a run just happened
    release, started = threading.Event(), threading.Event()
    real = g.list_sessions

    def slow():
        started.set()
        release.wait(2)
        return real()

    g.list_sessions = slow
    pruner.trigger_gap = 0
    assert pruner.session_added()
    assert started.wait(2)
    assert not pruner.session_added()  # a run is in progress
    release.set()
    assert wait_for(lambda: len(runs) == 2)


def test_no_session_limit_means_no_trigger():
    pruner = PeriodicPruner(graph(1), RetentionPolicy.from_days(10), trigger_gap_seconds=0)
    assert not pruner.session_added()
