# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Generic building blocks shared by every symbolic state element extractor.

An extractor is split in two:

* ``ExtractionPrompt``: everything specific to one element kind (which node types it
  applies to, the prompt text, the schema of the LLM output, how to turn an LLM item
  into the final element). One subclass per element kind (claims, goals, tasks, ...).
* ``ElementExtractor``: the generic runner. It renders the prompt for a node, calls the
  LLM, validates the reply and returns typed elements.
"""

from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any, Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from symbolic_extractor.limits import Bounds, LimitName
from symbolic_extractor.llm import LLMClient
from symbolic_extractor.models import KGNode, SymbolicStateElement
from symbolic_extractor.store import SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage

logger = logging.getLogger(__name__)

ItemT = TypeVar("ItemT", bound=BaseModel)
ElementT = TypeVar("ElementT", bound=SymbolicStateElement)


class Extractor(Protocol):
    """What ``SymbolicExtractor`` needs from an extractor, with or without an LLM."""

    last_usage: LLMUsage

    @property
    def element_key(self) -> str: ...

    def applies_to(self, node: KGNode) -> bool: ...

    def extract(
        self, node: KGNode, store: SymbolicSessionStore | None = None
    ) -> Sequence[SymbolicStateElement]:
        """Elements of ``node``. ``store`` holds what was extracted before in the session (the
        nodes are processed in time order); an extractor may use it as context.

        An extractor that needs to know which agent made a call sets ``uses_trajectory = True`` and
        accepts ``trajectory`` (a ``SessionTrajectory``, None when there is none) as a third,
        keyword argument; ``SymbolicExtractor`` then passes it. See ``AgentSystemPromptExtractor``.

        The extractors of one node run at the same time (see ``SymbolicExtractor._extract_node``), so
        ``extract`` must not depend on what another extractor extracts from the same node: it only
        reads ``store`` (the elements of earlier nodes) and writes nothing to it. An extractor with no LLM
        request whose elements the others read from the same node sets ``runs_first = True``: it runs
        before them, in the caller's thread, and its elements are in the store when they start.

        An extractor whose elements depend on the node alone (no store, no trajectory) sets
        ``independent = True`` and has ``extract_with_usage(node)``, which returns ``(elements, usage)``
        without keeping anything on the extractor, so it can run for several nodes at the same time.
        ``SymbolicExtractor.process`` then sends the requests of all the nodes together.

        An extractor whose request is independent of the other nodes but whose decision to make it reads
        the claims of earlier nodes (``DelegationClaimExtractor``) sets ``plans_ahead = True`` and has
        ``plan(node, store, trajectory)``, which returns the request to make (a callable that returns
        ``(elements, usage)``) or None when there is nothing to ask. ``process`` plans them once the first
        wave has given the claims, and sends all the requests together."""
        ...


class ExtractionPrompt(ABC, Generic[ItemT, ElementT]):
    """Prompt and output contract for one kind of symbolic state element."""

    #: Key under which the elements are stored (``symbolic_state_elements[element_key]``) and
    #: under which the LLM is asked to return its list, e.g. ``"claims"``.
    element_key: str
    #: KG node types (``KGNode.node_type``) this prompt can extract from.
    node_types: frozenset[str]
    #: Schema each item of the LLM's list must satisfy.
    item_model: type[ItemT]
    system_prompt: str
    #: Key of the list in the LLM reply when it is not ``element_key`` (a second prompt that extracts
    #: claims under another element key still asks for ``"claims"``).
    reply_key: str | None = None
    #: True when the prompt is built from the node alone (``render_in_session`` is not overridden and the
    #: prompt reads no other element of the session), so the request of a node can be sent before the
    #: ones of the nodes that come before it.
    independent: bool = False

    def __init__(self, bounds: Bounds | None = None) -> None:
        #: Where the cuts of the texts of the prompt (``prompt_chars``) are reported.
        self._bounds = bounds if bounds is not None else Bounds()

    def applies_to(self, node: KGNode) -> bool:
        return node.node_type in self.node_types

    @abstractmethod
    def render(self, node: KGNode) -> str | None:
        """User prompt for ``node``, or None when the node has nothing to extract from."""

    def render_in_session(self, node: KGNode, store: SymbolicSessionStore | None) -> str | None:
        """``render`` with the elements already extracted in the session (``store``) available as
        context. By default the prompt does not use them."""
        return self.render(node)

    def build_element(self, item: ItemT, node: KGNode) -> ElementT:
        """Turn a validated LLM item into the final element (add ids, KG links, ...)."""
        return item  # type: ignore[return-value]


class ElementExtractor(Generic[ItemT, ElementT]):
    """Runs an ``ExtractionPrompt`` against the LLM for one node. At most the limit ``limit`` of ``bounds``
    (``items_per_call``, ``tasks_per_call`` for tasks) items of a reply are used (the first ones); the rest is
    dropped and reported by ``bounds``."""

    def __init__(
        self,
        llm: LLMClient,
        prompt: ExtractionPrompt[ItemT, ElementT],
        bounds: Bounds | None = None,
        limit: LimitName = "items_per_call",
    ) -> None:
        self._llm = llm
        self._prompt = prompt
        self._bounds = bounds if bounds is not None else Bounds()
        self._limit: LimitName = limit
        #: Usage of the last ``extract`` call (zero when the node was skipped).
        self.last_usage = LLMUsage()
        #: Cumulative usage of this extractor.
        self.usage = LLMUsage()
        self._usage_lock = threading.Lock()

    @property
    def element_key(self) -> str:
        return self._prompt.element_key

    @property
    def independent(self) -> bool:
        return self._prompt.independent

    def applies_to(self, node: KGNode) -> bool:
        return self._prompt.applies_to(node)

    def extract(self, node: KGNode, store: SymbolicSessionStore | None = None) -> list[ElementT]:
        self.last_usage = LLMUsage()
        elements, usage = self.extract_with_usage(node, store)
        self.last_usage = usage
        return elements

    def extract_with_usage(
        self, node: KGNode, store: SymbolicSessionStore | None = None
    ) -> tuple[list[ElementT], LLMUsage]:
        """``extract`` that returns the usage of its request instead of keeping it in ``last_usage``: several
        calls can run at the same time on one extractor (only the cumulative ``usage`` is shared)."""
        user_prompt = self._prompt.render_in_session(node, store)
        if user_prompt is None:
            return [], LLMUsage()

        # Transport / API errors are not caught: a failed LLM call must not be silently
        # mistaken for "no elements found".
        reply = self._llm.complete_json(self._prompt.system_prompt, user_prompt)
        with self._usage_lock:
            self.usage = self.usage + reply.usage

        elements: list[ElementT] = []
        for raw in self._raw_items(reply.data, node):
            try:
                item = self._prompt.item_model.model_validate(raw)
            except ValidationError as exc:
                logger.warning(
                    "Dropping invalid %s item from %s %s: %s",
                    self.element_key,
                    node.node_type,
                    node.node_id,
                    exc.errors(include_url=False),
                )
                continue
            elements.append(self._prompt.build_element(item, node))
        return elements, reply.usage

    def _raw_items(self, reply: dict[str, Any], node: KGNode) -> list[Any]:
        items = reply.get(self._prompt.reply_key or self.element_key, [])
        if not isinstance(items, list):
            logger.warning(
                "LLM reply for %s %s: '%s' is not a list, ignoring",
                node.node_type,
                node.node_id,
                self._prompt.reply_key or self.element_key,
            )
            return []
        return self._bounds.cap(
            items,
            self._limit,
            subject=f"{self.element_key} of {node.node_type} {node.node_id}",
        )
