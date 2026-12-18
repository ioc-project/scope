#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Glue: a closed session is normalized, then the follow-up jobs run. Also the recovery after a restart."""

from __future__ import annotations

import logging
from functools import partial
from typing import Callable

from scope_lite.config import LiteConfig
from scope_lite.jobs import Ingest, normalize_session
from scope_lite.scheduler import Job, Scheduler
from scope_lite.spool import FAILED, Spool

logger = logging.getLogger(__name__)

# builds the follow-up job of a normalized session (MCE, cognitive failures)
FollowUp = Callable[[str], Job]


class Pipeline:
    def __init__(
        self,
        config: LiteConfig,
        spool: Spool,
        scheduler: Scheduler,
        ingest: Ingest,
        follow_ups: tuple[FollowUp, ...] = (),
        on_ingested: Callable[[str], None] | None = None,
    ):
        self.config, self.spool, self.scheduler, self.ingest = config, spool, scheduler, ingest
        self.follow_ups = follow_ups
        self.on_ingested = on_ingested  # called with the session id once its graph is stored

    def session_closed(self, session_id: str) -> bool:
        """Queue the normalization of a session whose spans are in the spool."""
        job = Job(
            name="normalize",
            key=session_id,
            fn=partial(self._normalize, session_id),
            then=[partial(self._follow_up_jobs, follow_up, session_id) for follow_up in self.follow_ups],
            on_giveup=partial(self.spool.mark, session_id, FAILED),
        )
        return self.scheduler.submit(job)

    def _follow_up_jobs(self, follow_up: FollowUp, session_id: str) -> list[Job]:
        """The follow-up for each id the session has in the graph (a harness session's are not its own)."""
        return [follow_up(graph_id) for graph_id in self.spool.graph_ids(session_id)]

    def _normalize(self, session_id: str) -> bool:
        ok = normalize_session(
            session_id, self.spool, self.ingest, self.config.override, self.config.harness_content_enabled()
        )
        if ok and self.on_ingested:
            try:
                self.on_ingested(session_id)
            except Exception:  # a hook must not turn a stored session into a retry
                logger.exception("on_ingested hook failed for session %s", session_id)
        return ok

    def recover(self, retry_failed: bool = False) -> int:
        """Queue the sessions the spool holds without a state: the work a stop or a crash interrupted.

        ``retry_failed`` also runs again the sessions that gave up (the graph database was down, say).
        """
        if retry_failed:
            for session_id in self.spool.failed():
                self.spool.clear_state(session_id)
        pending = self.spool.pending()
        queued = sum(self.session_closed(session_id) for session_id in pending)
        if pending:
            logger.info("Recovered %d pending session(s)", queued)
        return queued
