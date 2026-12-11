#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The daemon: OTLP receiver, session tracker, scheduler and pipeline, started and stopped together."""

from __future__ import annotations

import logging
import threading
import time
from importlib import metadata
from typing import Callable

from scope_lite import ui as ui_module  # noqa: F401  (first: it sets the API's cache off before the API is imported)
from scope_lite.analysis import follow_ups as build_follow_ups
from scope_lite.config import LiteConfig
from scope_lite.ingest import SessionTracker
from scope_lite.jobs import Ingest, neo4j_ingest
from scope_lite.pipeline import FollowUp, Pipeline
from scope_lite.receiver import Receiver
from scope_lite.receiver_grpc import GrpcReceiver
from scope_lite.retention import Retention
from scope_lite.scheduler import Scheduler
from scope_lite.spool import Spool
from scope_lite.ui import UiServer

logger = logging.getLogger(__name__)


def version() -> str:
    try:
        return metadata.version("ioc-scope-lite")
    except metadata.PackageNotFoundError:
        return "unknown"


class Daemon:
    def __init__(
        self,
        config: LiteConfig,
        ingest: Ingest | None = None,
        follow_ups: tuple[FollowUp, ...] | None = None,
        retry_failed_on_start: bool = True,
        retention_graph: object | None = None,
    ):
        self.config = config
        self.spool = Spool(config.spool_dir)
        self.scheduler = Scheduler(
            config.max_workers, config.llm_workers, config.max_retries, config.retry_backoff_seconds
        )
        self.pipeline = Pipeline(
            config,
            self.spool,
            self.scheduler,
            ingest or neo4j_ingest(),
            build_follow_ups(config) if follow_ups is None else follow_ups,
        )
        self.tracker = SessionTracker(
            self.spool,
            self.pipeline.session_closed,
            config.grace_seconds,
            config.idle_timeout_seconds,
            log_session_keys=config.log_session_keys,
        )
        self.receiver = Receiver(self.tracker, config.host, config.port, health=self.stats)
        self.grpc = GrpcReceiver(self.tracker, config.host, config.grpc_port) if config.grpc_port is not None else None
        self.retention = Retention(config, self.spool, self.scheduler, self.tracker, graph=retention_graph)
        self.pipeline.on_ingested = self.retention.session_ingested
        self.ui = UiServer(config)
        self.retry_failed_on_start = retry_failed_on_start
        self._stop = threading.Event()
        self._sweeper: threading.Thread | None = None
        self._started = time.monotonic()

    @property
    def port(self) -> int:
        return self.receiver.address[1]

    def stats(self) -> dict:
        return {
            "status": "ok",
            "version": version(),
            "uptime_seconds": round(time.monotonic() - self._started),
            "otlp": "%s:%d" % self.receiver.address,
            "ui": self.ui.url(),
            "otlp_grpc": "%s:%d" % self.grpc.address if self.grpc else None,
            "sessions": self.spool.counts(),
            "open_sessions": self.tracker.open_sessions(),
            "jobs_active": self.scheduler.active(),
            "dropped_spans": self.tracker.dropped,
            "retention": self.retention.stats(),
            "dropped_logs": self.tracker.dropped_logs,
            "metrics_ignored": self.tracker.metrics_ignored,
            "spool_bytes": self.spool.size_bytes(),
        }

    def start(self) -> None:
        self._started = time.monotonic()
        self.pipeline.recover(retry_failed=self.retry_failed_on_start)
        self.receiver.start()
        if self.grpc:
            self.grpc.start()
        self.retention.start()
        self.ui.start()
        self._sweeper = threading.Thread(target=self._sweep_loop, name="lite-sweeper", daemon=True)
        self._sweeper.start()

    def _sweep_loop(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.tracker.sweep()
            except Exception:
                logger.exception("session sweep failed")

    def stop(self, timeout: float = 30.0) -> bool:
        """Stop taking spans, then let the running jobs finish (up to ``timeout``). Unfinished sessions stay in the spool."""
        self._stop.set()
        self.retention.stop()
        self.ui.stop()
        self.receiver.stop()
        if self.grpc:
            self.grpc.stop()
        if self._sweeper:
            self._sweeper.join(timeout=5)
        finished = self.scheduler.shutdown(timeout)
        if not finished:
            logger.warning("Stopped with jobs still running; their sessions run again at the next start")
        return finished

    def run_forever(self, on_signal: Callable[[], None] | None = None) -> None:
        import signal

        def handler(signum, frame):  # noqa: ARG001
            logger.info("Signal %s: stopping", signum)
            self._stop.set()
            if on_signal:
                on_signal()

        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGINT, handler)
        self.start()
        logger.info("SCOPE Lite %s running, state in %s", version(), self.config.home)
        self._stop.wait()
        self.stop()
