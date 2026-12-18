#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Bounded job runner: two thread pools, retries with backoff, follow-up jobs, and a drain for shutdown."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

logger = logging.getLogger(__name__)

LOCAL = "local"  # normalization and other jobs that do not call a model
LLM = "llm"  # jobs that call a model


@dataclass
class Job:
    """``fn`` returns truthy on success. A falsy result or an exception is a failure and is retried.

    ``then`` callables build a job (or a list of them) that is submitted after a success; ``on_giveup`` is called once the retries are used up.
    """

    name: str
    key: str  # what the job is about (a session id): a job already active for (name, key) is not queued twice
    fn: Callable[[], object]
    pool: str = LOCAL
    then: list[Callable[[], "Job | list[Job]"]] = field(default_factory=list)
    on_giveup: Callable[[], None] | None = None


class Scheduler:
    def __init__(self, max_workers: int = 4, llm_workers: int = 2, max_retries: int = 3, backoff_seconds: float = 2.0):
        self._pools = {
            LOCAL: ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="lite-local"),
            LLM: ThreadPoolExecutor(max_workers=max(1, llm_workers), thread_name_prefix="lite-llm"),
        }
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self._active: set[tuple[str, str]] = set()
        self._timers: dict[threading.Timer, Job] = {}  # retries waiting for their delay
        self._cond = threading.Condition()
        self._closed = False

    def submit(self, job: Job) -> bool:
        """Queue ``job``. False if it is a duplicate of an active job or the scheduler is stopping."""
        with self._cond:
            ident = (job.name, job.key)
            if self._closed or ident in self._active:
                return False
            self._active.add(ident)
        self._enqueue(job, attempt=0)
        return True

    def _enqueue(self, job: Job, attempt: int) -> None:
        try:
            self._pools[job.pool].submit(self._run, job, attempt)
        except RuntimeError:  # pool already shut down
            self._finish(job)

    def _run(self, job: Job, attempt: int) -> None:
        ok = False
        try:
            ok = bool(job.fn())
        except Exception:
            logger.exception("job %s[%s] raised (attempt %d)", job.name, job.key, attempt + 1)
        if ok:
            try:  # queued before the job is finished, so that a drain never sees a gap between the two
                for make in job.then:
                    try:
                        made = make()
                        for follow_up in made if isinstance(made, list) else [made]:
                            self.submit(follow_up)
                    except Exception:
                        logger.exception("could not queue a follow-up of %s[%s]", job.name, job.key)
            finally:
                self._finish(job)
            return
        if attempt < self.max_retries and not self._closed:
            delay = self.backoff_seconds * (2**attempt)
            logger.warning(
                "job %s[%s] failed, retry %d/%d in %.1fs", job.name, job.key, attempt + 1, self.max_retries, delay
            )
            timer = threading.Timer(delay, self._retry, args=(job, attempt + 1))
            timer.daemon = True
            with self._cond:
                self._timers[timer] = job
            timer.start()
            return
        logger.error("job %s[%s] gave up after %d attempt(s)", job.name, job.key, attempt + 1)
        try:
            if job.on_giveup:
                job.on_giveup()
        finally:
            self._finish(job)

    def _retry(self, job: Job, attempt: int) -> None:
        with self._cond:
            self._timers.pop(threading.current_thread(), None)  # type: ignore[call-overload]
        self._enqueue(job, attempt)

    def _finish(self, job: Job) -> None:
        with self._cond:
            self._active.discard((job.name, job.key))
            self._cond.notify_all()

    def active(self) -> int:
        with self._cond:
            return len(self._active)

    def active_keys(self) -> set[str]:
        """The keys (session ids) of the jobs that are queued, running or waiting to retry."""
        with self._cond:
            return {key for _, key in self._active}

    def drain(self, timeout: float | None = None) -> bool:
        """Wait until no job is queued, running or waiting to retry. False on timeout."""
        with self._cond:
            return self._cond.wait_for(lambda: not self._active, timeout)

    def shutdown(self, timeout: float = 30.0) -> bool:
        """Stop taking jobs, drop the pending retries, wait up to ``timeout`` for the running ones. True if all ended."""
        with self._cond:
            self._closed = True
            waiting, self._timers = self._timers, {}
        for timer, job in waiting.items():
            timer.cancel()
            self._finish(job)  # it will not run again; the spool still has the session for the next start
        done = self.drain(timeout)
        for pool in self._pools.values():
            pool.shutdown(wait=done, cancel_futures=True)
        return done
