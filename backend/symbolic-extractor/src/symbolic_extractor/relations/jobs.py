"""A relation judgement split in two: the requests, and what is done with the answer.

A ``RelationJob`` is one judgement (one pair of a fact and a claim, one task, one tool call, ...). It has
two parts that are kept apart on purpose:

* ``ask``: the LLM request(s). It works only on what the extractor read from the store when it planned the
  job (prompt, candidates), never on the store itself, so any number of jobs can run at the same time in
  other threads. It reports the usage of its requests to the ``UsageMeter`` it is given, also when it ends
  with an error, so a failed request is still paid for in the totals.
* ``record``: writes the relations in the store, from the value ``ask`` returned. It runs in the thread of
  the caller, one job after the other, in the order the jobs were planned.

``SemanticRelationExtractor.jobs`` plans the jobs of an extractor; ``SemanticRelationExtractor.extract``
runs them one after the other (ask, record, ask, record, ...), and ``SymbolicExtractor`` runs the jobs of
several extractors together (all the requests at the same time, then all the records in order).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from symbolic_extractor.store import SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage


class UsageMeter:
    """Adds up the usage of the requests of one judgement (one meter per job, never shared)."""

    def __init__(self) -> None:
        self.usage = LLMUsage()

    def add(self, usage: LLMUsage) -> None:
        self.usage = self.usage + usage


@dataclass
class Judged:
    """What a job's requests gave: the ``value`` to record, or the ``error`` that ended them, and in both
    cases the ``usage`` of the requests that were made."""

    value: Any = None
    usage: LLMUsage = field(default_factory=LLMUsage)
    error: Exception | None = None


@dataclass
class RelationJob:
    """One judgement, see the module docstring."""

    #: What is judged, for the report of a failure.
    label: str
    #: The requests. Gets the meter to report the usage to, returns the value for ``record``.
    ask: Callable[[UsageMeter], Any]
    #: Writes the relations of the value in the store, returns what ``extract`` returns for this job.
    record: Callable[[SymbolicSessionStore, Any], list]
    #: Id of the element the judgement is about, when a failure has to be held against it (a claim whose
    #: pair of fact and claim failed, a task that could not be compared).
    subject_id: str | None = None
    #: Ids of the elements, for a job that judges several at once (a fact against a group of claims) and
    #: has no single ``subject_id``.
    subject_ids: tuple[str, ...] = ()

    @property
    def subjects(self) -> tuple[str, ...]:
        """Every element the judgement is about: ``subject_ids``, else ``subject_id`` if there is one."""
        if self.subject_ids:
            return self.subject_ids
        return (self.subject_id,) if self.subject_id else ()

    def run(self) -> Judged:
        """Make the requests. Never raises: a failure is in ``Judged.error``."""
        meter = UsageMeter()
        try:
            value = self.ask(meter)
        except Exception as exc:
            return Judged(usage=meter.usage, error=exc)
        return Judged(value=value, usage=meter.usage)
