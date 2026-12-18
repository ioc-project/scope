# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Is a claim that no fact backs general knowledge, and is it true?

An agent states things a tool never returned ("Paris is the capital of France"). The detection of claims with no
support would flag them all, although no tool call could back them. ``CommonKnowledgeChecker`` looks at those
claims, after the claims are linked to the facts: the ones that would need a fact (``needs_support``) and have
none. It asks a model, with no source, whether each is general knowledge and true, and records the answer in
``Claim.common_knowledge_check`` (``mas:commonKnowledgeCheck``):

* ``correct``: general knowledge and true, so no fact is needed to back it;
* ``incorrect``: it reads like general knowledge but is false;
* ``unknown``: not general knowledge (specific, recent, changing, about this session), or the model is not sure.
  The claim still needs a fact.

Nothing is recorded as a relation: the answer is an attribute of the claim. The claims of one node are checked
in groups (``max_claims_per_request`` of them in one request, split evenly): a claim is a short sentence, so
the instructions, most of the tokens of a request, are sent once for the group.

The check is only as good as the model's own knowledge: a model that is wrong about a claim can be wrong about
the check. That is why the default answer is ``unknown`` and the prompt asks for it when in doubt.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from functools import partial

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from symbolic_extractor.llm import StructuredOutputReply, TextLLMClient
from symbolic_extractor.models import Claim, CommonKnowledgeCheck, SymbolicStateElement
from symbolic_extractor.relations.constants import SUPPORTED_BY
from symbolic_extractor.relations.fact_claim_links import ATTEMPTS, split_evenly
from symbolic_extractor.relations.jobs import RelationJob, UsageMeter
from symbolic_extractor.relations.semantic_relations import SemanticRelationExtractor
from symbolic_extractor.store import SymbolicSessionStore

logger = logging.getLogger(__name__)

#: How many claims one request holds by default.
DEFAULT_CLAIMS_PER_REQUEST = 10

SYSTEM_PROMPT = """\
You are given numbered CLAIMS (C1, C2, ...) made by an agent in a multi-agent system. No source is available \
for them. For each claim, decide whether it is GENERAL KNOWLEDGE and, if it is, whether it is true.

General knowledge is a stable fact about the world that any well-informed person knows without looking it up, \
and that does not depend on the situation: geography ("Paris is the capital of France"), basic science, \
well-known history, definitions, arithmetic.

Answer, for each claim:
- "correct": it is general knowledge and it is true.
- "incorrect": it reads like general knowledge but it is false.
- "unknown": anything else. In particular answer "unknown" when the claim is about this conversation, its \
tools, documents or data; when it gives a specific or changing value (a price, a date, a schedule, an \
availability, a status, a count, a measurement, a statistic); when it concerns a particular person, company, \
product or place of this task; when it is recent; or when you are not sure that it is true.

"incorrect" needs positive knowledge: use it only when you know the claim is false, because it contradicts \
something you know for sure. A claim you cannot verify, or about something you do not recognise or know \
nothing about, is "unknown", never "incorrect": not being able to confirm a claim does not make it false.

When in doubt, answer "unknown". Judge every claim on its own: the other claims are not evidence for it.

Reply as explained in the structured output: one entry per claim, with the number of the claim (1 for C1, 2 for \
C2, ...) and its verdict.
"""


class ClaimCheck(BaseModel):
    claim_number: int = Field(
        description="Number of the claim, as in its label: 1 for C1, 2 for C2, ..."
    )
    verdict: CommonKnowledgeCheck = Field(
        description='"correct" if general knowledge and true, "incorrect" only if you know it is false, '
        '"unknown" otherwise: not general knowledge, not verifiable, not recognised, or not sure'
    )


class CommonKnowledgeOutputModel(BaseModel):
    checks: list[ClaimCheck] = Field(description="One entry per claim of the request")


class CommonKnowledgeResult(BaseModel):
    """What the check of one claim found."""

    claim_id: str
    verdict: CommonKnowledgeCheck


def needs_support(claim: Claim) -> bool:
    """Would the claim need a fact to back it? An assertive claim that is not a judgment. Committing and
    directive claims state no fact, and an evaluative one has no checkable core. The same rule as
    ``failure_detection.primitives.needs_support``, which decides what is reported as unsupported."""
    return claim.claim_force == "assertive" and claim.claim_kind != "evaluative"


def is_backed(store: SymbolicSessionStore, claim: Claim) -> bool:
    """Does a fact back the claim (``supported_by`` from the claim to a fact)?"""
    return bool(store.related(SUPPORTED_BY, claim.id))


def render_claims_prompt(claim_texts: Sequence[str]) -> str:
    """The claims, labelled C1, C2, ... (short labels are easier to copy back than ids)."""
    claims = "\n".join(f"C{i}. {text}" for i, text in enumerate(claim_texts, start=1))
    return f"=== CLAIMS ===\n{claims}\n"


def group_verdicts(
    parsed: CommonKnowledgeOutputModel | None, count: int
) -> dict[int, CommonKnowledgeCheck]:
    """``{claim number (from 1): verdict}`` for the claims answered in ``parsed`` (None when the reply could
    not be parsed). A number outside 1..``count`` is ignored. A claim answered twice with different verdicts
    is left out (it is not known which one is meant); the same verdict twice is fine."""
    if parsed is None:
        return {}
    found: dict[int, set[CommonKnowledgeCheck]] = {}
    for item in parsed.checks:
        if 1 <= item.claim_number <= count:
            found.setdefault(item.claim_number, set()).add(item.verdict)
    return {n: next(iter(verdicts)) for n, verdicts in found.items() if len(verdicts) == 1}


class CommonKnowledgeChecker(SemanticRelationExtractor):
    """Checks, with no source, the claims that need a fact and have none. See the module docstring.

    ``jobs(store, elements)`` plans the requests for the claims among ``elements`` that ``needs_support`` and
    that no fact backs in ``store``: the facts must already be linked (run it after the ``FactClaimLinker``).
    Each job holds up to ``max_claims_per_request`` claims and records ``common_knowledge_check`` on the claims it
    got an answer for. A claim left out of a reply is asked again, up to ``ATTEMPTS`` requests in all; what is
    still unanswered stays unchecked (the caller finds it by comparing with the subjects of the job).
    """

    def __init__(
        self, llm: TextLLMClient, max_claims_per_request: int = DEFAULT_CLAIMS_PER_REQUEST
    ) -> None:
        super().__init__()
        if max_claims_per_request < 1:
            raise ValueError(
                f"max_claims_per_request must be at least 1, got {max_claims_per_request}"
            )
        self._llm = llm
        self.max_claims_per_request = max_claims_per_request

    def extract(
        self, store: SymbolicSessionStore, elements: Sequence[SymbolicStateElement]
    ) -> list[CommonKnowledgeResult]:
        """The checks of the claims among ``elements`` that need a fact and have none, recorded on the claims.
        Raises the error of the first request that fails (the ones before it stay recorded)."""
        return self.run_jobs(store, self.jobs(store, elements))

    def jobs(
        self, store: SymbolicSessionStore, elements: Sequence[SymbolicStateElement]
    ) -> list[RelationJob]:
        claims = [
            e
            for e in elements
            if isinstance(e, Claim) and needs_support(e) and not is_backed(store, e)
        ]
        return [
            RelationJob(
                label=f"common knowledge of claims {', '.join(c.id for c in group)}",
                ask=partial(self._ask_group, group),
                record=self._record,
                subject_ids=tuple(c.id for c in group),
            )
            for group in split_evenly(claims, self.max_claims_per_request)
        ]

    def _ask_group(self, claims: Sequence[Claim], meter: UsageMeter) -> list[CommonKnowledgeResult]:
        """One request for the group: a result for each claim that got a valid answer, in the order of
        ``claims``. The claims that did not are asked again, up to ``ATTEMPTS`` requests in all."""
        answers: dict[str, CommonKnowledgeCheck] = {}
        pending = list(claims)
        for attempt in range(1, ATTEMPTS + 1):
            reply = self.check_claims([c.claim_text for c in pending])
            meter.add(reply.usage)
            answered = group_verdicts(reply.parsed_output, len(pending))
            for number, verdict in answered.items():
                answers[pending[number - 1].id] = verdict
            pending = [c for i, c in enumerate(pending, start=1) if i not in answered]
            if not pending:
                break
            logger.warning(
                "Attempt %d/%d: %d of the %d claims have no valid common knowledge check",
                attempt,
                ATTEMPTS,
                len(pending),
                len(claims),
            )
        return [
            CommonKnowledgeResult(claim_id=c.id, verdict=answers[c.id])
            for c in claims
            if c.id in answers
        ]

    def check_claims(self, claim_texts: Sequence[str]) -> StructuredOutputReply:
        """One structured request: the verdict on each of the claims."""
        llm_input = [
            SystemMessage(SYSTEM_PROMPT),
            HumanMessage(render_claims_prompt(claim_texts)),
        ]
        return self._llm.complete_structured_output(
            llm_input=llm_input, structured_output_schema=CommonKnowledgeOutputModel
        )

    @staticmethod
    def _record(
        store: SymbolicSessionStore, results: list[CommonKnowledgeResult]
    ) -> list[CommonKnowledgeResult]:
        for result in results:
            stored = store.get(result.claim_id)
            if stored is not None and isinstance(stored.element, Claim):
                stored.element.common_knowledge_check = result.verdict
        return results
