# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Semantic relations between symbolic state elements (claim derived from a fact, ...).

A ``SemanticRelationExtractor`` looks at a set of symbolic state elements, in the context of the
session store, and finds relations between them. The base class is only the interface and
finds nothing; subclasses bring the method (an LLM judgement, embeddings, rules, ...).

An extractor that judges with LLM requests plans its judgements as ``RelationJob``s (``jobs``): the
requests of the jobs are independent of each other and of the store, so ``SymbolicExtractor`` can send
them at the same time. Its ``extract`` is then ``run_jobs(store, self.jobs(store, elements))``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TypeVar

from pydantic import BaseModel

from symbolic_extractor.models import SymbolicStateElement
from symbolic_extractor.relations.jobs import RelationJob, UsageMeter
from symbolic_extractor.store import SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage

T = TypeVar("T")


class SemanticRelationExtractor:
    """Finds semantic relations among symbolic state elements. The base class does nothing."""

    def __init__(self) -> None:
        #: LLM usage of the last ``extract`` call (zero when no LLM is involved).
        self.last_usage = LLMUsage()

    def extract(
        self, store: SymbolicSessionStore, elements: Sequence[SymbolicStateElement]
    ) -> Sequence[BaseModel]:
        """Relations found among ``elements``, with ``store`` (the session's elements and
        relations so far) as context. A subclass also records them in ``store``.

        The base class finds none.
        """
        self.last_usage = LLMUsage()
        return []

    def jobs(
        self, store: SymbolicSessionStore, elements: Sequence[SymbolicStateElement]
    ) -> list[RelationJob]:
        """The judgements ``extract`` would make on ``elements``, one job each, in the order ``extract``
        makes them. Everything the requests need is read from ``store`` here, so the jobs can be asked
        later and in any order; recording them is what changes the store. The base class has none."""
        return []

    def run_jobs(self, store: SymbolicSessionStore, jobs: Sequence[RelationJob]) -> list:
        """Ask and record ``jobs`` one after the other, and return what they recorded. ``last_usage`` is
        the total usage, the failed request included. The first job that fails raises its error (the
        ones before it stay recorded)."""
        self.last_usage = LLMUsage()
        recorded: list = []
        for job in jobs:
            judged = job.run()
            self.last_usage = self.last_usage + judged.usage
            if judged.error is not None:
                raise judged.error
            recorded.extend(job.record(store, judged.value))
        return recorded

    def _counted(self, ask: Callable[[UsageMeter], T]) -> T:
        """Call ``ask`` with a meter and add the usage it measured to ``last_usage``, also when it
        raises. For the public methods that make one judgement (``relate``, ``evaluate``, ...)."""
        meter = UsageMeter()
        try:
            return ask(meter)
        finally:
            self.last_usage = self.last_usage + meter.usage
