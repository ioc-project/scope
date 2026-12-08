# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Link a claim to a fact: is the claim supported by (derived from) the fact?

For one (fact, claim) pair an LLM answers a yes/no question: does the fact support the claim,
directly or with trivial reasoning? Anything else (the fact says nothing about it, contradicts
it, or is only related to it) is "no". The reply is plain text, YES or NO, no JSON.

``FactClaimLinker`` judges one pair per request.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from enum import StrEnum
from functools import partial
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from symbolic_extractor.llm import StructuredOutputReply, TextLLMClient
from symbolic_extractor.models import Claim, Fact, SymbolicStateElement
from symbolic_extractor.relations.constants import CONFLICTS_WITH, SUPPORTED_BY
from symbolic_extractor.relations.jobs import RelationJob, UsageMeter
from symbolic_extractor.relations.semantic_relations import SemanticRelationExtractor
from symbolic_extractor.store import ANNOUNCES, SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage

logger = logging.getLogger(__name__)


ATTEMPTS = 2  # the reply must be YES or NO

#: Added to every prompt: how to read a fact that comes with the tool, its arguments and the reason.
FACT_CONTEXT_NOTE = """\
The fact may start with the tool that was called, its arguments, and the reason the agent gave \
for calling it, followed by the output. The tool and its arguments say what the output answers \
(for example which values a bare number results from) and may be used to read it. The reason is \
the agent's own words: it is context only, never evidence. What the fact states is its output.
"""

SYSTEM_PROMPT = (
    """\
You are given a FACT (the output of a tool call) and a CLAIM made by an agent. Decide whether \
the claim is derived from the fact: the fact states it, or it follows from the fact with at \
most trivial reasoning (a rewording, a sum, a comparison, a count), and every part of the \
claim is covered.

Use only the fact. Do not use outside knowledge, and do not judge whether the claim is true in \
general. Answer NO when the fact says nothing about the claim, contradicts it, or does not \
decide it (it is about the same subject but needs information the fact does not contain).

"""
    + FACT_CONTEXT_NOTE
    + """
Reply with a single word: YES or NO. Nothing else.
"""
)

SYSTEM_PROMPT_SUPPORTS_CONTRADICTS_OR_NOT_RELATED = (
    """\
You are given a FACT (the output of a tool call) and a CLAIM made by an agent. Decide whether \
the claim is derived from the fact: the fact states it, or it follows from the fact with at \
most trivial reasoning (a rewording, a sum, a comparison, a count), and every part of the \
claim is covered.

Use only the fact. Do not use outside knowledge, and do not judge whether the claim is true in \
general. You will decide whether the facts "SUPPORTS" the claim, "REFUTES" it or they are "UNRELATED" .

"""
    + FACT_CONTEXT_NOTE
    + """
Reply as explained in the structured output.
"""
)

#: What is compared with the fact: a ``"claim"`` (one extracted statement) or a ``"text"`` (a
#: longer passage, the source a claim is extracted from, with several statements). The
#: question differs, so each has its own prompts; the pair is labelled CLAIM or TEXT.
Subject = Literal["claim", "text"]

TEXT_SYSTEM_PROMPT = (
    """\
You are given a FACT (the output of a tool call) and a TEXT written by an agent. The text may \
contain several statements, most of them about other things than the fact. Decide whether the \
text contains a statement that is derived from the fact: the fact states it, or it follows \
from the fact with at most trivial reasoning (a rewording, a sum, a comparison, a count), and \
every part of that statement is covered.

Use only the fact. Do not use outside knowledge, and do not judge whether the text is true in \
general. Statements of the text that the fact does not address are ignored. Answer NO when no \
statement of the text is derived from the fact: the fact says nothing about them, contradicts \
them, or does not decide them (they are about the same subject but need information the fact \
does not contain).

"""
    + FACT_CONTEXT_NOTE
    + """
Reply with a single word: YES or NO. Nothing else.
"""
)


class FactClaimLink(BaseModel):
    """A fact-to-claim link: whether ``claim_id`` is backed by ``fact_id``."""

    fact_id: str
    claim_id: str
    relationship: FactClaimRelationship


class FactClaimRelationship(StrEnum):
    SUPPORTS = "SUPPORTS"
    REFUTES = "REFUTES"
    UNRELATED = "UNRELATED"


class FactClaimOutputModel(BaseModel):
    relationship: FactClaimRelationship = Field(
        description="Answer `SUPPORTS` if fact supports claim, `REFUTES` if it refutes it and `UNRELATED` otherwise"
    )
    # reasoning: str = Field(description="justification of your answer.")


def describe_fact(fact: Fact, store: SymbolicSessionStore | None = None) -> str:
    """The text shown to the model for ``fact``: its output, preceded by what makes it readable when
    known: the tool, its arguments, and the claim(s) of the agent that announced the call (``announces``
    in ``store``: "I will calculate the total travel time"). A bare ``5`` then reads as the result of
    ``calculate({"expression": "3 + 2"})``. A fact with none of it is just its text.
    """
    lines: list[str] = []
    if fact.tool_name:
        lines.append(f"Tool: {fact.tool_name}")
    if fact.tool_arguments:
        lines.append(f"Arguments: {json.dumps(fact.tool_arguments, ensure_ascii=False)}")
    if store is not None:
        for claim_id in store.related_from(ANNOUNCES, fact.grounded_in):
            announcing = store.get(claim_id)
            if announcing is not None and isinstance(announcing.element, Claim):
                lines.append(f"Reason given by the agent: {announcing.element.claim_text}")
    if not lines:
        return fact.fact_text
    return "\n".join([*lines, "Output:", fact.fact_text])


def render_prompt(fact_text: str, claim_text: str, subject: Subject = "claim") -> str:
    return f"=== FACT ===\n{fact_text}\n\n=== {subject.upper()} ===\n{claim_text}\n"


def parse_yes_no(text: str) -> bool | None:
    """True for YES, False for NO, None when the reply is neither.

    The reply should be the bare word; case, surrounding whitespace, quotes, markdown and a
    final period are ignored, and so is anything after the first word ("Yes, because ...").
    """
    match = re.match(r"[\s\W_]*(yes|no)\b", text, flags=re.IGNORECASE)
    if match is None:
        return None
    return match.group(1).lower() == "yes"


class FactClaimLinker(SemanticRelationExtractor):
    """Infers whether a claim is derived from a fact, with one LLM request per pair.

    ``subject="text"`` compares the fact with a longer passage instead of a claim (is some
    statement of the passage derived from the fact?); the argument is then named ``claim_text``
    all the same.

    As a ``SemanticRelationExtractor``, ``extract(store, elements)`` judges every (fact, claim)
    pair of ``elements`` and records the ``supported_by`` relation (claim -> fact) in the store
    for the ones that are backed.
    """

    def __init__(
        self,
        llm: TextLLMClient,
        subject: Subject = "claim",
        system_prompt: str | None = None,
    ) -> None:
        super().__init__()
        self._llm = llm
        self._subject = subject
        if system_prompt is None:
            _system = (
                TEXT_SYSTEM_PROMPT
                if subject == "text"
                else SYSTEM_PROMPT_SUPPORTS_CONTRADICTS_OR_NOT_RELATED
            )
        else:
            _system = system_prompt
        self._system = _system

    def extract(
        self, store: SymbolicSessionStore, elements: Sequence[SymbolicStateElement]
    ) -> list[FactClaimLink]:
        """One ``FactClaimLink`` per (fact, claim) pair of ``elements`` (every fact against
        every claim, one request each); other element types are ignored.

        The backed pairs are also recorded in ``store`` as ``supported_by`` (claim -> fact).
        ``last_usage`` is the total usage of the call. Raises ``ValueError`` when a pair gets
        no valid answer.
        """
        return self.run_jobs(store, self.jobs(store, elements))

    def jobs(
        self, store: SymbolicSessionStore, elements: Sequence[SymbolicStateElement]
    ) -> list[RelationJob]:
        """One job per (fact, claim) pair of ``elements``, every fact against every claim. The subject of a
        job is the claim."""
        facts = [e for e in elements if isinstance(e, Fact)]
        claims = [e for e in elements if isinstance(e, Claim)]
        jobs: list[RelationJob] = []
        for fact in facts:
            fact_text = describe_fact(fact, store)
            for claim in claims:
                jobs.append(
                    RelationJob(
                        label=f"fact {fact.id} and claim {claim.id}",
                        ask=partial(self._ask_pair, fact, claim, fact_text),
                        record=self._record_link,
                        subject_id=claim.id,
                    )
                )
        return jobs

    def _ask_pair(
        self, fact: Fact, claim: Claim, fact_text: str, meter: UsageMeter
    ) -> FactClaimLink:
        backed = self._derived(fact_text, claim.claim_text, meter)
        return FactClaimLink(fact_id=fact.id, claim_id=claim.id, backed=backed)

    @staticmethod
    def _record_link(store: SymbolicSessionStore, link: FactClaimLink) -> list[FactClaimLink]:
              
        if link.relationship == FactClaimRelationship.SUPPORTS:
            store.link(SUPPORTED_BY, claim.id, fact.id)
        elif link.relationship == FactClaimRelationship.REFUTES:
            store.link(CONFLICTS_WITH, claim.id, fact.id)
        return [link]

    def supports_refutes_or_unrelated(
        self, fact_text: str, claim_text: str
    ) -> StructuredOutputReply:
        prompt = render_prompt(fact_text, claim_text, self._subject)
        llm_input = [SystemMessage(self._system), HumanMessage(prompt)]
        return self._llm.complete_structured_output(
            llm_input=llm_input, structured_output_schema=FactClaimOutputModel
        )

    def is_derived(self, fact_text: str, claim_text: str) -> tuple[bool, LLMUsage]:
        """Whether the claim is derived from the fact, retried when the reply is not YES/NO.
        Raises ``ValueError`` when no attempt gives a valid reply."""
        meter = UsageMeter()
        answer = self._derived(fact_text, claim_text, meter)
        return answer, meter.usage

    def _derived(self, fact_text: str, claim_text: str, meter: UsageMeter) -> bool:
        """``is_derived``, with the usage of the requests added to ``meter``, also when it raises."""
        prompt = render_prompt(fact_text, claim_text, self._subject)
        problem = ""
        for attempt in range(1, ATTEMPTS + 1):
            reply = self._llm.complete_text(self._system, prompt)
            meter.add(reply.usage)
            answer = parse_yes_no(reply.text)
            if answer is not None:
                return answer
            problem = f"expected YES or NO, got {reply.text[:100]!r}"
            logger.warning("Attempt %d/%d rejected: %s", attempt, ATTEMPTS, problem)
        raise ValueError(f"No valid answer from the LLM: {problem}")

    def link(
        self, fact: Fact, claim: Claim, store: SymbolicSessionStore | None = None
    ) -> tuple[FactClaimLink, LLMUsage]:
        """The link between an extracted fact and an extracted claim. With a ``store`` the fact is shown
        with the claim(s) that announced its tool call (see ``describe_fact``)."""
        output = self.supports_refutes_or_unrelated(
            fact_text=describe_fact(fact, store), claim_text=claim.claim_text
        )
        relationship = output.parsed_output.relationship
        return (
            FactClaimLink(fact_id=fact.id, claim_id=claim.id, relationship=relationship),
            output.usage,
        )


class FactClaimPair(BaseModel):
    """One (fact, claim) pair to check. ``id`` identifies it in the result."""

    id: str
    fact_text: str
    claim_text: str
