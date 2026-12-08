#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Apply a policy to a graph, once (``prune``) or on a timer (``PeriodicPruner``)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Protocol

from scope_retention.planner import Planned, SessionInfo, plan
from scope_retention.policy import RetentionPolicy

logger = logging.getLogger(__name__)


class SessionGraph(Protocol):
    def list_sessions(self) -> list[SessionInfo]: ...

    def delete_session(self, session_id: str) -> int: ...


@dataclass
class PruneReport:
    dry_run: bool
    sessions_before: int = 0
    planned: list[Planned] = field(default_factory=list)  # what the policy chose, oldest first
    deleted: list[str] = field(default_factory=list)  # ids actually removed (empty on a dry run)
    nodes_deleted: int = 0
    errors: dict[str, str] = field(default_factory=dict)  # session id -> why it was not removed
    started_at: float = 0.0

    def summary(self) -> dict:
        return {
            "dry_run": self.dry_run,
            "sessions_before": self.sessions_before,
            "planned": len(self.planned),
            "deleted": len(self.deleted),
            "nodes_deleted": self.nodes_deleted,
            "errors": len(self.errors),
            "at": self.started_at,
        }


def prune(
    graph: SessionGraph,
    policy: RetentionPolicy,
    now: float | None = None,
    protected: Collection[str] = (),
) -> PruneReport:
    """Remove the sessions the policy chooses. A session that fails to be removed is reported, the others go on."""
    now = time.time() if now is None else now
    report = PruneReport(dry_run=policy.dry_run, started_at=now)
    if not policy.enabled:
        return report
    sessions = graph.list_sessions()
    report.sessions_before = len(sessions)
    report.planned = plan(sessions, policy, now, protected)
    for item in report.planned:
        if policy.dry_run:
            logger.info("Retention (dry run): would remove session %s (%s)", item.session.id, "+".join(item.reasons))
            continue
        try:
            report.nodes_deleted += graph.delete_session(item.session.id)
            report.deleted.append(item.session.id)
            logger.info("Retention: removed session %s (%s)", item.session.id, "+".join(item.reasons))
        except Exception as exc:  # noqa: BLE001 - one bad session must not stop the others
            logger.exception("Retention: could not remove session %s", item.session.id)
            report.errors[item.session.id] = str(exc)
    return report


class PeriodicPruner:
    """Runs ``prune`` every ``interval_seconds`` in a daemon thread, the first time after ``initial_delay_seconds``.

    ``protected`` is asked at each run for the sessions that must not be removed now; ``on_report`` gets every report
    (to remove what lives next to the graph, to publish counters).

    With a session limit, ``session_added`` makes the pruner run as soon as the graph holds more sessions than the limit,
    without waiting for the next tick. It counts from the last run, so a run happens at the first call (the count is
    not known yet) and then only when the limit is passed, at most once per ``trigger_gap_seconds``.
    """

    def __init__(
        self,
        graph: SessionGraph,
        policy: RetentionPolicy,
        interval_seconds: float = 3600.0,
        initial_delay_seconds: float = 30.0,
        protected: Callable[[], Collection[str]] | None = None,
        on_report: Callable[[PruneReport], None] | None = None,
        trigger_gap_seconds: float = 30.0,
    ):
        self.graph, self.policy = graph, policy
        self.trigger_gap = trigger_gap_seconds
        self._known: int | None = None  # sessions in the graph after the last run, plus those added since
        self._last_started = float("-inf")
        self._run_lock = threading.Lock()
        self._count_lock = threading.Lock()
        self.interval, self.initial_delay = interval_seconds, initial_delay_seconds
        self.protected, self.on_report = protected, on_report
        self.last_report: PruneReport | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self, reason: str = "scheduled") -> PruneReport:
        with self._run_lock:  # a tick and a trigger never prune at the same time
            with self._count_lock:
                self._last_started = time.monotonic()
            report = prune(self.graph, self.policy, protected=self.protected() if self.protected else ())
            with self._count_lock:
                if report.sessions_before or self._known is None:
                    self._known = max(0, report.sessions_before - len(report.deleted))
            self.last_report = report
            if self.on_report:
                self.on_report(report)
            logger.info(
                "Retention (%s): checked %d session(s), %s %d (%d node(s)), %d error(s)",
                reason,
                report.sessions_before,
                "would remove" if report.dry_run else "removed",
                len(report.planned) if report.dry_run else len(report.deleted),
                report.nodes_deleted,
                len(report.errors),
            )
            return report

    def session_added(self) -> bool:
        """Tell the pruner a session was added to the graph. True if this started a run (in its own thread)."""
        limit = self.policy.max_sessions
        if limit is None or not self.policy.enabled or self._stop.is_set():
            return False
        with self._count_lock:
            if self._known is not None:
                self._known += 1
            counted = self._known is not None
            over = not counted or self._known > limit
            due = time.monotonic() - self._last_started >= self.trigger_gap
            if not over or not due or self._run_lock.locked():
                return False
            self._last_started = time.monotonic()  # claimed: concurrent calls do not start a second run
        reason = "session limit passed" if counted else "first count"
        threading.Thread(target=self._triggered, args=(reason,), name="retention-trigger", daemon=True).start()
        return True

    def _triggered(self, reason: str) -> None:
        try:
            self.run_once(reason)
        except Exception:
            logger.exception("Retention run failed")

    def start(self) -> None:
        if self._thread or not self.policy.enabled:
            return
        self._thread = threading.Thread(target=self._loop, name="retention", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        wait = self.initial_delay
        while not self._stop.wait(wait):
            try:
                self.run_once()
            except Exception:
                logger.exception("Retention run failed")
            wait = self.interval

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
