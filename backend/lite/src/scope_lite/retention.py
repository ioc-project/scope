#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Memory manager: remove the sessions that are too old or too many from the graph, and from the spool with them.

The policy and the removal are those of ``scope_retention``; this module sets the policy from the configuration, keeps
sessions that are being processed out of reach, and cleans the spool of what the graph no longer holds.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from scope_retention import Neo4jSessionGraph, PeriodicPruner, PruneReport, RetentionPolicy

from scope_lite.config import LiteConfig
from scope_lite.ingest import SessionTracker
from scope_lite.reply_cache import forget_sessions
from scope_lite.scheduler import Scheduler
from scope_lite.spool import Spool

logger = logging.getLogger(__name__)


def policy_from(config: LiteConfig) -> RetentionPolicy:
    return RetentionPolicy.from_days(
        config.retention_max_age_days,
        max_sessions=config.retention_max_sessions,
        min_sessions=config.retention_min_sessions,
        max_delete_per_run=config.retention_max_delete,
        dry_run=config.retention_dry_run,
    )


class LazyGraph:
    """The Neo4j graph, connected at the first run (the database may start after the daemon)."""

    def __init__(self) -> None:
        self._graph: Neo4jSessionGraph | None = None

    def _get(self) -> Neo4jSessionGraph:
        if self._graph is None:
            from scope.dependencies import get_neo4j_connector

            graph = Neo4jSessionGraph(get_neo4j_connector())
            graph.ensure_indexes()
            self._graph = graph
        return self._graph

    def list_sessions(self):
        return self._get().list_sessions()

    def delete_session(self, session_id: str) -> int:
        return self._get().delete_session(session_id)


class Retention:
    def __init__(
        self,
        config: LiteConfig,
        spool: Spool,
        scheduler: Scheduler | None = None,
        tracker: SessionTracker | None = None,
        graph: Any = None,
    ):
        self.config, self.spool, self.scheduler, self.tracker = config, spool, scheduler, tracker
        self.policy = policy_from(config)
        self.pruner = PeriodicPruner(
            graph or LazyGraph(),
            self.policy,
            interval_seconds=config.retention_interval_seconds,
            protected=self.protected,
            on_report=self.cleanup,
            trigger_gap_seconds=config.retention_trigger_gap_seconds,
        )

    @property
    def enabled(self) -> bool:
        return self.policy.enabled

    def protected(self) -> set[str]:
        """Sessions that must stay now: a job is working on them, or spans are still coming."""
        keys = self.scheduler.active_keys() if self.scheduler else set()
        return keys | (self.tracker.open_ids() if self.tracker else set())

    def cleanup(self, report: PruneReport) -> None:
        """Remove from the spool what left the graph, and what is older than the age limit."""
        if report.dry_run:
            return
        forget_sessions(self.config.llm_cache_file, report.deleted)  # the model answers cached for them
        for session_id in report.deleted:
            for owner in self.spool.owners_of(session_id):  # a harness session is in the graph under its own id
                self.spool.delete(owner)
            self.spool.delete(session_id)
        if self.config.retention_max_age_days is not None:
            cutoff = time.time() - self.config.retention_max_age_days * 86400.0
            gone = self.spool.prune_older_than(cutoff, protect=self.protected())
            if gone:
                logger.info("Retention: removed %d old session(s) from the spool", len(gone))

    def run_once(self) -> PruneReport:
        return self.pruner.run_once()

    def session_ingested(self, session_id: str) -> None:  # noqa: ARG002
        """A session reached the graph: with a session limit, prune now if the limit is passed."""
        if self.enabled:
            self.pruner.session_added()  # logs its own run, if it starts one

    def start(self) -> None:
        if self.enabled:
            self.pruner.start()
            logger.info("Retention on: %s", self.policy)

    def stop(self) -> None:
        self.pruner.stop()

    def stats(self) -> dict:
        last = self.pruner.last_report
        return {"enabled": self.enabled, "dry_run": self.policy.dry_run, "last_run": last.summary() if last else None}
