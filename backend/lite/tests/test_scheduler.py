#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import threading

from scope_lite.scheduler import Job, Scheduler


def make(**kw):
    return Scheduler(max_workers=2, llm_workers=1, max_retries=2, backoff_seconds=0.01, **kw)


def test_runs_and_drains():
    s, ran = make(), []
    s.submit(Job("a", "k", lambda: ran.append(1) or True))
    assert s.drain(2) and ran == [1]
    s.shutdown()


def test_retries_then_succeeds():
    s, calls = make(), []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("boom")
        return True

    s.submit(Job("a", "k", flaky))
    assert s.drain(2) and len(calls) == 3
    s.shutdown()


def test_gives_up_and_calls_on_giveup():
    s, gave_up = make(), []
    s.submit(Job("a", "k", lambda: False, on_giveup=lambda: gave_up.append(1)))
    assert s.drain(2) and gave_up == [1]
    s.shutdown()


def test_follow_ups_run_only_after_success():
    s, order = make(), []
    ok = Job(
        "n", "k", lambda: order.append("n") or True, then=[lambda: Job("m", "k", lambda: order.append("m") or True)]
    )
    bad = Job("n2", "k", lambda: False, then=[lambda: Job("m2", "k", lambda: order.append("m2") or True)])
    s.submit(ok)
    s.submit(bad)
    assert s.drain(2)
    assert order == ["n", "m"]
    s.shutdown()


def test_duplicate_active_job_is_not_queued():
    s, gate = make(), threading.Event()
    assert s.submit(Job("a", "k", lambda: gate.wait(2) or True))
    assert not s.submit(Job("a", "k", lambda: True))
    assert s.submit(Job("a", "other", lambda: True))
    gate.set()
    assert s.drain(2)
    s.shutdown()


def test_pool_bound_limits_concurrency():
    s = Scheduler(max_workers=2, llm_workers=1, max_retries=0)
    lock, now, peak = threading.Lock(), [0], [0]

    def work():
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        threading.Event().wait(0.05)
        with lock:
            now[0] -= 1
        return True

    for i in range(6):
        s.submit(Job("a", str(i), work))
    assert s.drain(5) and peak[0] == 2
    s.shutdown()


def test_shutdown_cancels_waiting_retry():
    s = Scheduler(max_workers=1, llm_workers=1, max_retries=3, backoff_seconds=30)
    s.submit(Job("a", "k", lambda: False))
    threading.Event().wait(0.1)  # first attempt failed, retry is waiting 30s
    assert s.shutdown(2) and s.active() == 0
