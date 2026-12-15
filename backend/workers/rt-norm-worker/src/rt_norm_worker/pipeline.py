#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One received row at a time into norm's row engine."""

from __future__ import annotations

import logging
import threading
from collections import Counter
from typing import Any

from norm.harness.replay import _Replay, _text

from .engine import RowEngine
from .expiry import IdleExpiry
from .store import Facts

log = logging.getLogger("rt_norm")
Row = dict[str, Any]


class Pipeline:
    """Every row gets its own ``RowEngine``: the only state is the fact store."""

    def __init__(self, capture: str, facts: Facts, *, idle: float = 0) -> None:
        """``idle``: seconds a session may stay silent before its working facts are deleted
        (0 keeps them)."""
        self.capture, self.facts = capture, facts
        self.stats: Counter[str] = Counter()
        self.lock = threading.RLock()  # rows, and the timers' deletes, go one at a time
        self.expiry = (
            IdleExpiry(facts, idle, self.lock, on_close=self._close)
            if idle > 0
            else None
        )
        if self.expiry:
            self.expiry.start()

    def handle(self, kind: str, rows: list[Row]) -> None:
        with self.lock:
            for row in rows:
                self._note_late(row)
                engine = RowEngine(self.capture, self.facts)
                try:
                    engine.process(kind, row)
                except (
                    ValueError
                ) as error:  # a malformed row is skipped, it does not stop the feed
                    self.stats["malformed"] += 1
                    log.warning("skipped a %s row: %s", kind, error)
                    continue
                self.stats.update(engine.stats)
                self.stats[f"{kind}s"] += 1
                if self.expiry:
                    self.expiry.touch(engine.part)

    def _close(self, session: str) -> bool:
        """Before a session's facts are deleted: its Session node becomes ``done``, unless a
        placeholder shows that a span is still missing."""
        return RowEngine(self.capture, self.facts).close(session)

    def _note_late(self, row: Row) -> None:
        """A span of a session whose facts expired is placed with only what it says itself, so
        it is counted and logged: ``late_spans``, and once per reopening ``reopened_sessions``."""
        if self.expiry is None or not isinstance(row.get("ResourceAttributes"), dict):
            return
        session = _text(row["ResourceAttributes"].get("ioc.session.id"))
        if session not in self.expiry.timers and session not in self.expiry.reopened:
            node = _Replay(self.capture, [], [], False).identity(
                "session", "shared", session
            )
            if not self.facts.has_node(node):
                return  # a session never seen before, not one that expired
            self.expiry.reopened.add(session)
            self.facts.set_status(
                [node], "running"
            )  # it is running again until it expires
            self.stats["reopened_sessions"] += 1
            log.warning(
                "session %r sent a span after its working facts were deleted (idle %ss): "
                "the span is placed without its earlier spans; the graph may be incomplete "
                "or duplicated for it",
                session,
                self.expiry.idle,
            )
        if session in self.expiry.reopened:
            self.stats["late_spans"] += 1

    def close(self) -> None:
        if self.expiry:
            self.expiry.stop()
