#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Span rows -> spool, and the decision that a session is over.

A session is closed when its ``session.end`` span has arrived and no span has followed for ``grace`` seconds (the
SDK exports in batches, so a few spans can trail the end), or when it has been quiet for ``idle_timeout`` seconds
(an application that crashed never sends the end). A span for a session already normalized reopens it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, defaultdict
from typing import Any, Callable, Iterable

from scope_lite.jobs import is_harness_span
from scope_lite.otlp import DEFAULT_LOG_SESSION_KEYS
from scope_lite.spool import Spool

logger = logging.getLogger(__name__)

SESSION_END = "session.end"
MAX_TRACES = 50_000  # trace -> session links kept, to place the records that carry no session id of their own
MAX_ORPHANS = 10_000  # records waiting for the session of their trace to be known


class SessionTracker:
    def __init__(
        self,
        spool: Spool,
        on_closed: Callable[[str], bool],
        grace_seconds: float = 3.0,
        idle_timeout_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        log_session_keys: tuple[str, ...] = DEFAULT_LOG_SESSION_KEYS,
    ):
        self.spool, self.on_closed = spool, on_closed
        self.grace, self.idle_timeout, self._clock = grace_seconds, idle_timeout_seconds, clock
        self._last_seen: dict[str, float] = {}
        self._ended: set[str] = set()
        self._lock = threading.Lock()
        self.log_session_keys = log_session_keys
        self._traces: OrderedDict[str, str] = OrderedDict()
        self._alias: dict[str, str] = {}  # a session that is part of another one (the same run seen by two harnesses)
        self._harness: set[str] = set()  # the sessions known to hold harness records
        self._shared: dict[str, str] = {}  # a harness's own session id -> the shared id of the run it belongs to
        self._orphans: dict[str, OrderedDict[str, list[dict[str, Any]]]] = {"span": OrderedDict(), "log": OrderedDict()}
        self.dropped = 0  # spans without a session id
        self.dropped_logs = 0  # log records without a session id
        self.metrics_ignored = 0  # metric exports accepted and discarded

    def _canonical(self, session_id: str) -> str:
        while session_id in self._alias:
            session_id = self._alias[session_id]
        return session_id

    def _link(self, source: str, target: str, grouped: dict[str, list[dict[str, Any]]]) -> None:
        """Make ``source`` part of ``target``: the same run seen by two harnesses. Called with the lock held.

        What the source already spooled moves to the target, which is normalized again with it. A source that is no
        longer open (its normalization was queued) is left as it is: the records that follow go to the target.
        """
        self._alias[source] = target
        grouped.setdefault(target, []).extend(grouped.pop(source, []))
        if source in self._last_seen:
            self.spool.merge(source, target)
            self.spool.clear_state(target)
            self._last_seen[target] = max(self._last_seen.pop(source), self._last_seen.get(target, 0.0))
            if source in self._ended:
                self._ended.discard(source)
                self._ended.add(target)
        logger.info("Session %s is part of the run of %s: their records are normalized together", source, target)

    def _by_session(self, rows: Iterable[dict[str, Any]], kind: str) -> dict[str, list[dict[str, Any]]]:
        """Group the rows by session.

        - A record names its run (``ioc.session.id`` on the resource) or its harness session; a harness session whose
          other records named the run keeps that run.
        - A record with no session id takes that of its trace, when it is known. The harnesses export part of a turn
          (a permission wait, a tool execution) without the session attribute, but in the trace of a span that has it.
          A record whose trace is not yet linked waits for it, within a bound; the ones that never find a session are
          counted as dropped.
        - Two *harness* sessions that share a trace are one run: a harness launched by another one inherits its trace
          (``TRACEPARENT``). Their records are filed together, which is what the normalization needs to link the hop.
        """
        rows = list(rows)
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        waiting = self._orphans[kind]
        with self._lock:
            dropped = 0
            for row in rows:
                native, shared = row.get("session_id") or "", row.get("shared_session_id") or ""
                if native and shared:
                    self._shared[native] = shared
                    if len(self._shared) > MAX_TRACES:
                        self._shared.pop(next(iter(self._shared)))
                session_id = self._canonical(shared or self._shared.get(native, native))
                trace = row.get("TraceId") or ""
                if session_id and trace:
                    owner = self._traces.get(trace)
                    owner = self._canonical(owner) if owner else None
                    if owner and owner != session_id and is_harness_span(row) and owner in self._harness:
                        self._link(session_id, owner, grouped)
                        session_id = owner
                    self._traces[trace] = session_id
                    self._traces.move_to_end(trace)
                if session_id and is_harness_span(row):
                    self._harness.add(session_id)
                row["session_id"] = session_id
                if not session_id and trace in self._traces:
                    row["session_id"] = self._canonical(self._traces[trace])
                if row["session_id"]:
                    grouped[row["session_id"]].append(row)
                elif trace:
                    waiting.setdefault(trace, []).append(row)
                else:
                    dropped += 1
            while len(self._traces) > MAX_TRACES:
                self._traces.popitem(last=False)
            for trace in [t for t in waiting if t in self._traces]:  # their trace is now known
                for row in waiting.pop(trace):
                    row["session_id"] = self._canonical(self._traces[trace])
                    grouped[row["session_id"]].append(row)
            while sum(len(v) for v in waiting.values()) > MAX_ORPHANS:
                dropped += len(waiting.pop(next(iter(waiting))))
        if kind == "span":
            self.dropped += dropped
        else:
            self.dropped_logs += dropped
        return grouped

    def add(self, rows: Iterable[dict[str, Any]]) -> int:
        """Spool the rows by session; returns how many were kept."""
        by_session = self._by_session(rows, "span")
        ended = {
            s for s, session_rows in by_session.items() if any(r.get("SpanName") == SESSION_END for r in session_rows)
        }
        now = self._clock()
        kept = 0
        for session_id, session_rows in by_session.items():
            if self.spool.state(session_id) is not None:
                self.spool.clear_state(session_id)  # late spans: the session is normalized again...
                ended.add(session_id)  # ...once they stop coming: it had already ended
            kept += self.spool.append(session_id, session_rows)
            with self._lock:
                self._last_seen[session_id] = now
                if session_id in ended:
                    self._ended.add(session_id)
        return kept

    def add_logs(self, rows: Iterable[dict[str, Any]]) -> int:
        """Spool log records by session. They never open or close a session: only spans decide when it is over."""
        by_session = self._by_session(rows, "log")
        return sum(self.spool.append_logs(session_id, records) for session_id, records in by_session.items())

    def sweep(self) -> list[str]:
        """Close the sessions that are over. A session the pipeline refuses (a run is active) is tried again."""
        now = self._clock()
        with self._lock:
            due = [
                s
                for s, seen in self._last_seen.items()
                if now - seen >= (self.grace if s in self._ended else self.idle_timeout)
            ]
        closed = []
        for session_id in due:
            if self.on_closed(session_id):
                closed.append(session_id)
                with self._lock:
                    self._last_seen.pop(session_id, None)
                    self._ended.discard(session_id)
        return closed

    def open_ids(self) -> set[str]:
        with self._lock:
            return set(self._last_seen)

    def open_sessions(self) -> int:
        with self._lock:
            return len(self._last_seen)
