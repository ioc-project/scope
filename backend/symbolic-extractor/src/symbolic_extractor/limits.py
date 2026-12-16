# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Bounds on the LLM work of one session, so it grows with the session but cannot explode.

Three kinds of bound, enforced in the code that knows what it is cutting:

* output size: what an LLM may return for one call (``items_per_call``, and ``tasks_per_call`` for tasks, each of
  which makes several requests later);
* input size: what is listed in one prompt (``claims_per_prompt``, ``source_claims``, ``earlier_tasks``,
  ``argument_candidates``, ``task_candidates``) and how long a text of a prompt is (``fact_chars``,
  ``prompt_chars``);
* request count: how many requests one node can make (``pairs_per_node``, the fact x claim pairs).

``bounded`` does a cut and ``Bounds.cap`` does it and reports it. A cut is never silent: ``Bounds.cap`` logs it (what, where, how many) and counts it in ``dropped``, which
  the caller can read at the end of the session.

``ExtractionLimits`` holds the numbers (one field per bound, ``None`` for no bound) and ``Bounds`` holds
them together with the counts, so one object is passed to every extractor of a pipeline and the drops of a
session are in one place. The counts are kept under a lock: extractors run on several threads.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, fields
from typing import Literal, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: Which items to keep when a list is cut: the first ones (a model lists the most important first) or the last
#: ones (the most recent, for what accumulates over a session).
Keep = Literal["first", "last"]

DEFAULT_ITEMS_PER_CALL = 30
DEFAULT_CLAIMS_PER_PROMPT = 40
DEFAULT_PAIRS_PER_NODE = 50
#: Tasks make requests afterwards (relations to tasks, capabilities and the claims of each LLM call), so a call
#: gets fewer than other elements. Usually an agent call has one or two.
DEFAULT_TASKS_PER_CALL = 10
#: Claims a delegation brief could restate (``source_claims``), the most recent ones.
DEFAULT_SOURCE_CLAIMS = 30
#: Tasks of other agent calls shown to a task extraction to reuse their wording.
DEFAULT_EARLIER_TASKS = 10
#: Claims the arguments of a tool call are compared with.
DEFAULT_ARGUMENT_CANDIDATES = 40
#: Tasks of the preceding agent calls a task is compared with (``implements``).
DEFAULT_TASK_CANDIDATES = 10
#: Characters of a fact (a tool output) in a prompt of the ``FactClaimLinker``. The instrumentation already caps
#: what it records for a tool call, so this is only a safety net for outputs that were not capped.
DEFAULT_FACT_CHARS = 20_000
#: Characters of one text (an input, an output, a brief, a system prompt) in an extraction prompt, so a single
#: node cannot blow the context window.
DEFAULT_PROMPT_CHARS = 12_000
#: Characters of one argument value of a tool call in the prompt that traces where the arguments come from.
DEFAULT_VALUE_CHARS = 500

LimitName = Literal[
    "items_per_call",
    "tasks_per_call",
    "claims_per_prompt",
    "source_claims",
    "earlier_tasks",
    "argument_candidates",
    "task_candidates",
    "fact_chars",
    "prompt_chars",
    "value_chars",
    "pairs_per_node",
]


@dataclass(frozen=True)
class ExtractionLimits:
    """The numbers; ``None`` removes a bound.

    ``items_per_call``: elements kept from the list an LLM returns for one call (claims, tasks, constraints,
    capabilities, ...), the first ones. ``claims_per_prompt``: claims listed in one relation, task or goal
    prompt, the most recent ones. ``pairs_per_node``: (fact, claim) pairs the ``FactClaimLinker`` judges for
    the claims of one LLM call, so that many requests at most (fewer when claims are batched); it is met by
    keeping the most recent facts. ``tasks_per_call``: tasks (and standing tasks) kept from the reply for one call,
    the first ones. ``source_claims``, ``earlier_tasks``, ``argument_candidates`` and ``task_candidates``: how many
    of the claims or tasks (the most recent ones) a delegation brief, a task extraction, a tool call and a task
    are compared with. ``fact_chars``: characters of a fact in a pair prompt, the beginning is kept.
    ``prompt_chars``: characters of one text (input, output, brief, system prompt) in an extraction prompt, the
    beginning is kept. ``value_chars``: characters of one argument value of a tool call in the prompt that
    traces where the arguments come from, the beginning is kept."""

    items_per_call: int | None = DEFAULT_ITEMS_PER_CALL
    tasks_per_call: int | None = DEFAULT_TASKS_PER_CALL
    claims_per_prompt: int | None = DEFAULT_CLAIMS_PER_PROMPT
    source_claims: int | None = DEFAULT_SOURCE_CLAIMS
    earlier_tasks: int | None = DEFAULT_EARLIER_TASKS
    argument_candidates: int | None = DEFAULT_ARGUMENT_CANDIDATES
    task_candidates: int | None = DEFAULT_TASK_CANDIDATES
    fact_chars: int | None = DEFAULT_FACT_CHARS
    prompt_chars: int | None = DEFAULT_PROMPT_CHARS
    value_chars: int | None = DEFAULT_VALUE_CHARS
    pairs_per_node: int | None = DEFAULT_PAIRS_PER_NODE

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if value is not None and value < 1:
                raise ValueError(f"{field.name} must be at least 1 or None, got {value}")


def bounded(items: Sequence[T], limit: int | None, *, keep: Keep = "first") -> tuple[list[T], int]:
    """``items`` cut to ``limit`` (``keep`` says which end stays), and how many were dropped.
    No ``limit`` (None) keeps everything. Always a new list."""
    kept = list(items)
    if limit is None or len(kept) <= limit:
        return kept, 0
    dropped = len(kept) - limit
    return (kept[:limit] if keep == "first" else kept[-limit:]), dropped


class Bounds:
    """The limits of a pipeline and the count of what they cut. Share one between the extractors of a pipeline."""

    def __init__(self, limits: ExtractionLimits | None = None) -> None:
        self.limits = limits if limits is not None else ExtractionLimits()
        self._lock = threading.Lock()
        self._dropped: dict[str, int] = {}

    def cap(
        self,
        items: Sequence[T],
        name: LimitName,
        *,
        subject: str = "",
        keep: Keep = "first",
        per: int = 1,
    ) -> list[T]:
        """``items`` cut to the limit ``name``. A cut is logged as a warning (``subject`` says where) and
        counted in ``dropped``. With ``per`` above 1 the limit is shared by that many items for each one kept
        (``pairs_per_node`` over ``per`` claims allows ``pairs_per_node // per`` facts, at least one)."""
        limit: int | None = getattr(self.limits, name)
        shown = f"{name}={limit}"
        if limit is not None and per > 1:
            limit, shown = max(limit // per, 1), f"{name}={limit} shared by {per}"
        kept, dropped = bounded(items, limit, keep=keep)
        if dropped:
            logger.warning(
                "%s: %d of %d dropped, over the limit %s, %d allowed (the %s ones are kept)",
                subject or "list",
                dropped,
                len(items),
                shown,
                limit,
                keep,
            )
            with self._lock:
                self._dropped[name] = self._dropped.get(name, 0) + dropped
        return kept

    def clip(self, text: str, name: LimitName, *, subject: str = "") -> str:
        """``text`` cut to the limit ``name`` characters (the beginning is kept), with a marker where it was
        cut. A cut is logged as a warning and counted in ``dropped`` in characters."""
        limit: int | None = getattr(self.limits, name)
        if limit is None or len(text) <= limit:
            return text
        dropped = len(text) - limit
        logger.warning(
            "%s: %d of %d characters dropped, over the limit %s=%d",
            subject or "text",
            dropped,
            len(text),
            name,
            limit,
        )
        with self._lock:
            self._dropped[name] = self._dropped.get(name, 0) + dropped
        return text[:limit] + "\n[... truncated ...]"

    @property
    def dropped(self) -> dict[str, int]:
        """Limit name -> how many items (characters for ``fact_chars``, ``prompt_chars`` and ``value_chars``) it cut so far (only
        the limits that cut something)."""
        with self._lock:
            return dict(self._dropped)

    def summary(self) -> str:
        """``"claims_per_prompt: 3, items_per_call: 12"`` of what was cut, empty when nothing was."""
        return ", ".join(f"{name}: {count}" for name, count in sorted(self.dropped.items()))
