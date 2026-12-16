#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One idle timer per SCOPE session. When a session has sent nothing for ``idle`` seconds,
its working facts (the RnFact nodes) are deleted. The graph it built stays."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from typing import Callable

from .engine import session_prefix
from .store import Facts

log = logging.getLogger("rt_norm")


class IdleExpiry:
    def __init__(
        self,
        facts: Facts,
        idle: float,
        lock: threading.RLock,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_close: Callable[[str], bool] | None = None,
    ) -> None:
        self.facts, self.idle, self.lock, self.clock = facts, idle, lock, clock
        # Called with the session just before its facts are deleted: marks it done.
        self.on_close = on_close
        self.timers: dict[str, threading.Timer] = {}
        self.deadline: dict[str, float] = {}
        self.stats: Counter[str] = Counter()
        self.reopened: set[str] = (
            set()
        )  # sessions that sent spans after their facts expired

    def start(self) -> None:
        """After a restart: a session whose facts are still stored gets its timer again."""
        with self.lock:
            for session in self.facts.sessions():
                self.touch(session)
                self.stats["resumed"] += 1

    def touch(self, session: str) -> None:
        """A span of ``session`` arrived: its countdown starts again from the full idle time.
        The session keeps one timer; it is only created when there is none."""
        with self.lock:
            self.deadline[session] = self.clock() + self.idle
            if session not in self.timers:
                self._arm(session, self.idle)

    def _arm(self, session: str, delay: float) -> None:
        timer = threading.Timer(delay, self._fire, args=(session,))
        timer.daemon = True
        self.timers[session] = timer
        timer.start()

    def _fire(self, session: str) -> None:
        with self.lock:  # never while a batch is being normalized
            if session not in self.timers:
                return  # stopped
            remaining = self.deadline.get(session, 0) - self.clock()
            if remaining > 0:  # a span arrived meanwhile: wait out the rest
                self._arm(session, remaining)
                return
            try:
                done = self.on_close(session) if self.on_close else None
                self.facts.drop(session_prefix(session))
            except Exception:
                log.exception(
                    "could not delete the facts of session %r; will retry", session
                )
                self.deadline[session] = self.clock() + self.idle
                self._arm(session, self.idle)
                return
            self.timers.pop(session, None)
            self.deadline.pop(session, None)
            self.reopened.discard(session)
            self.stats["expired"] += 1
            self.stats["done" if done else "kept_running"] += bool(self.on_close)
            log.info(
                "session %r idle for %ss: working facts deleted%s",
                session,
                self.idle,
                {
                    True: ", status done",
                    False: ", status kept running (a parent span or a turn is missing)",
                }.get(done, ""),
            )

    def stop(self) -> None:
        with self.lock:
            for timer in self.timers.values():
                timer.cancel()
            self.timers.clear()
