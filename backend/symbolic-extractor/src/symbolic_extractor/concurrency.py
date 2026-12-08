"""Bounded concurrency for the LLM requests of the extraction.

``LLMExecutor`` runs independent jobs (each one makes LLM requests and returns a result) on a thread
pool and hands the results back **in the order the jobs were submitted**, whatever the order they
finished in. The caller applies the results to the store from its own thread, one after the other, so
the output (elements, relations, usage) does not depend on the timing of the requests.

The pool is the only limit on the requests in flight: share one executor between pipelines (a worker
holds one for all its sessions) to cap what the LLM endpoint sees. With ``max_workers`` 1, the default,
there is no pool: the jobs run one after the other in the thread of the caller, as if there were no
executor at all.

A job must not submit jobs itself: the pool is flat, a job that waited for another one could use up
all the threads and block.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Generic, TypeVar

#: Environment variable with the maximum number of LLM requests in flight (default 1: sequential).
CONCURRENCY_ENV = "SYMBOLIC_LLM_CONCURRENCY"

T = TypeVar("T")


@dataclass(frozen=True)
class Outcome(Generic[T]):
    """What one job gave: its ``value``, or the ``error`` it raised."""

    value: T | None = None
    error: Exception | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def unwrap(self) -> T:
        """The value, or raise the error of the job."""
        if self.error is not None:
            raise self.error
        return self.value  # type: ignore[return-value]


class LLMExecutor:
    """Runs jobs on a pool of ``max_workers`` threads (none for 1: inline), results in submission order."""

    def __init__(self, max_workers: int = 1) -> None:
        if max_workers < 1:
            raise ValueError(f"max_workers must be at least 1, got {max_workers}")
        self.max_workers = max_workers
        self._pool = (
            ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="symbolic-llm")
            if max_workers > 1
            else None
        )

    @classmethod
    def from_env(cls) -> LLMExecutor:
        """An executor sized by ``SYMBOLIC_LLM_CONCURRENCY`` (1 when it is not set)."""
        raw = os.getenv(CONCURRENCY_ENV, "").strip()
        if not raw:
            return cls(1)
        try:
            return cls(int(raw))
        except ValueError:
            raise ValueError(
                f"{CONCURRENCY_ENV} must be a whole number >= 1, got {raw!r}"
            ) from None

    def run_all(self, jobs: Sequence[Callable[[], T]]) -> list[Outcome[T]]:
        """Run every job, wait for all of them, and return one ``Outcome`` per job, in submission order.
        A job that raises gives an ``Outcome`` with its error; the others are not affected."""
        if self._pool is None:
            return [_run(job) for job in jobs]
        futures = [self._pool.submit(_run, job) for job in jobs]
        return [future.result() for future in futures]

    def run_all_or_raise(self, jobs: Sequence[Callable[[], T]]) -> list[T]:
        """Run every job and return their values in submission order. When jobs fail, the error of the
        first one in submission order is raised (the ones that had not started are cancelled; the ones
        already running finish unobserved). Inline, the jobs stop at the first failure like a plain loop."""
        if self._pool is None:
            return [job() for job in jobs]
        futures = [self._pool.submit(_run, job) for job in jobs]
        values: list[T] = []
        for future in futures:
            outcome = future.result()
            if not outcome.ok:
                for pending in futures:
                    pending.cancel()
                outcome.unwrap()
            values.append(outcome.value)  # type: ignore[arg-type]
        return values

    def shutdown(self) -> None:
        """Stop the pool once the running jobs are done (nothing to do without one)."""
        if self._pool is not None:
            self._pool.shutdown(wait=True)


def _run(job: Callable[[], T]) -> Outcome[T]:
    try:
        return Outcome(value=job())
    except Exception as exc:
        return Outcome(error=exc)
