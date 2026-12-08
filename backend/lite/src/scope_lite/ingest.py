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
from collections import defaultdict
from typing import Any, Callable, Iterable

from scope_lite.otlp import DEFAULT_LOG_SESSION_KEYS
from scope_lite.spool import Spool

logger = logging.getLogger(__name__)

SESSION_END = "session.end"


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
        self.dropped = 0  # spans without a session id
        self.dropped_logs = 0  # log records without a session id
        self.metrics_ignored = 0  # metric exports accepted and discarded

    def add(self, rows: Iterable[dict[str, Any]]) -> int:
        """Spool the rows by session; returns how many were kept."""
        by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
        ended: set[str] = set()
        for row in rows:
            session_id = row.get("session_id") or ""
            if not session_id:
                self.dropped += 1
                continue
            by_session[session_id].append(row)
            if row.get("SpanName") == SESSION_END:
                ended.add(session_id)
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
        by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            session_id = row.get("session_id") or ""
            if not session_id:
                self.dropped_logs += 1
                continue
            by_session[session_id].append(row)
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
