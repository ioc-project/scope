# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Link a claim to a fact: is the claim supported by (derived from) the fact?

For one (fact, claim) pair an LLM answers a yes/no question: does the fact support the claim,
directly or with trivial reasoning? Anything else (the fact says nothing about it, contradicts
it, or is only related to it) is "no". The reply is plain text, YES or NO, no JSON.

``FactClaimLinker`` judges one pair per request, or with ``max_claims_per_request`` above 1 one fact
with up to that many claims per request (the fact text is sent once for all of them).
``BatchFactClaimLinker`` judges a list of pairs in a single request and returns the answer of each pair
by its id.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from enum import StrEnum
from functools import partial
from typing import Literal, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from symbolic_extractor.limits import Bounds
from symbolic_extractor.llm import StructuredOutputReply, TextLLMClient
from symbolic_extractor.models import Claim, Fact, SymbolicStateElement
from symbolic_extractor.relations.constants import CONFLICTS_WITH, SUPPORTED_BY
from symbolic_extractor.relations.jobs import RelationJob, UsageMeter
from symbolic_extractor.relations.semantic_relations import SemanticRelationExtractor
from symbolic_extractor.store import ANNOUNCES, SymbolicSessionStore
from symbolic_extractor.usage import LLMUsage

logger = logging.getLogger(__name__)


ATTEMPTS = 2  # the reply must be YES or NO

T = TypeVar("T")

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


FACT_CLAIMS_SYSTEM_PROMPT = (
    """\
You are given a FACT (the output of a tool call) and several numbered CLAIMS (C1, C2, ...) made by an \
agent. For each claim, decide whether it is derived from the fact: the fact states it, or it follows \
from the fact with at most trivial reasoning (a rewording, a sum, a comparison, a count), and every \
part of the claim is covered.

Judge every claim on its own, using only the fact: the other claims are not evidence for it. Do not \
use outside knowledge, and do not judge whether a claim is true in general. For each claim decide \
whether the fact "SUPPORTS" it, "REFUTES" it (the fact contradicts it), or is "UNRELATED" to it (the \
fact says nothing about the claim, or does not decide it: it is about the same subject but needs \
information the fact does not contain).

"""
    + FACT_CONTEXT_NOTE
    + """
Reply as explained in the structured output: one entry per claim, with the number of the claim \
(1 for C1, 2 for C2, ...) and its relationship.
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


class ClaimRelationship(BaseModel):
    claim_number: int = Field(
        description="Number of the claim, as in its label: 1 for C1, 2 for C2, ..."
    )
    relationship: FactClaimRelationship = Field(
        description="Answer `SUPPORTS` if the fact supports the claim, `REFUTES` if it refutes it and `UNRELATED` otherwise"
    )


class FactClaimsOutputModel(BaseModel):
    relationships: list[ClaimRelationship] = Field(description="One entry per claim of the request")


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


def render_fact_claims_prompt(fact_text: str, claim_texts: Sequence[str]) -> str:
    """One fact and its claims, labelled C1, C2, ... (short labels are easier to copy back than ids)."""
    claims = "\n".join(f"C{i}. {text}" for i, text in enumerate(claim_texts, start=1))
    return f"=== FACT ===\n{fact_text}\n\n=== CLAIMS ===\n{claims}\n"


def split_evenly(items: Sequence[T], limit: int) -> list[list[T]]:
    """``items`` in the fewest consecutive groups of at most ``limit``, as even as possible (17 items with a
    limit of 8 are 6, 6 and 5, not 8, 8 and 1: a small group gets the same attention as a big one)."""
    if not items:
        return []
    groups = -(-len(items) // limit)
    size, extra = divmod(len(items), groups)
    out: list[list[T]] = []
    start = 0
    for i in range(groups):
        end = start + size + (1 if i < extra else 0)
        out.append(list(items[start:end]))
        start = end
    return out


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

    ``max_claims_per_request`` is how many claims of one fact are judged in one request. With 1 (the
    default) it is one request per (fact, claim) pair. Above 1 a request holds one fact and up to that
    many of its claims, and the model answers one YES/NO line per claim (``C3: YES``): the fact text,
    most of the tokens of a request, is sent once for all of them, at the price of a question that is
    harder for a small model to keep apart. The claims of a fact are split evenly, so 17 claims with a
    limit of 8 are three requests of 6, 6 and 5. Claims that get no valid answer are asked again, alone,
    up to ``ATTEMPTS`` requests in all. Only the claim subject is batched.

    The requests of one call are bounded by ``bounds.limits.fact_requests_per_node``. Each fact costs one request
    for every group of claims (``ceil(claims / max_claims_per_request)``, so one per claim without batching):
    with many facts in context only the most recent ones are judged against the claims (the limit divided by
    that cost, at least one fact); the rest is dropped and reported by ``bounds``, and their claims get no link
    from them. The one fact is a floor: every claim is judged against at least one fact, so a call whose claims
    alone need more requests than the limit makes more of them (a warning says so). Requests that repeat a
    claim whose reply was missing or unusable are not counted.

    As a ``SemanticRelationExtractor``, ``extract(store, elements)`` judges every (fact, claim)
    pair of ``elements`` and records the ``supported_by`` relation (claim -> fact) in the store
    for the ones that are backed.
    """

    def __init__(
        self,
        llm: TextLLMClient,
        subject: Subject = "claim",
        system_prompt: str | None = None,
        max_claims_per_request: int = 1,
        bounds: Bounds | None = None,
    ) -> None:
        super().__init__()
        if max_claims_per_request < 1:
            raise ValueError(
                f"max_claims_per_request must be at least 1, got {max_claims_per_request}"
            )
        if max_claims_per_request > 1 and subject != "claim":
            raise ValueError(
                "only claims are judged in batches: use max_claims_per_request=1 with texts"
            )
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
        self.max_claims_per_request = max_claims_per_request
        self._bounds = bounds if bounds is not None else Bounds()

    def extract(
        self, store: SymbolicSessionStore, elements: Sequence[SymbolicStateElement]
    ) -> list[FactClaimLink]:
        """One ``FactClaimLink`` per (fact, claim) pair of ``elements`` (every fact against
        every claim, one request each); other element types are ignored.

        The backed pairs are also recorded in ``store`` as ``supported_by`` (claim -> fact).
        ``last_usage`` is the total usage of the call. Raises ``ValueError`` when a pair gets
        no valid answer (in batches, after recording the pairs that did). The facts dropped by
        ``fact_requests_per_node`` are not asked, so they are not missing.
        """
        facts, claims = self._select(elements)
        links = self.run_jobs(store, self._jobs(store, facts, claims))
        answered = {(link.fact_id, link.claim_id) for link in links}
        missing = [(f.id, c.id) for f in facts for c in claims if (f.id, c.id) not in answered]
        if missing:
            raise ValueError(f"No valid answer from the LLM for {len(missing)} of the pairs")
        return links

    def _select(self, elements: Sequence[SymbolicStateElement]) -> tuple[list[Fact], list[Claim]]:
        """The facts and claims of ``elements``, with the facts cut to what ``fact_requests_per_node`` allows for
        the requests each fact needs for these claims (the most recent are kept). At least one fact is always
        kept, so that every claim is judged against a fact: when the claims alone need more requests than
        ``fact_requests_per_node``, the node makes more of them, and a warning says so (nothing is dropped, so it
        is not counted in ``bounds``)."""
        claims = [e for e in elements if isinstance(e, Claim)]
        facts = [e for e in elements if isinstance(e, Fact)]
        per_fact = max(-(-len(claims) // self.max_claims_per_request), 1)
        facts = self._bounds.cap(
            facts,
            "fact_requests_per_node",
            subject=f"facts judged against {len(claims)} claims ({per_fact} request(s) each)",
            keep="last",
            per=per_fact,
        )
        limit = self._bounds.limits.fact_requests_per_node
        if limit is not None and len(facts) * per_fact > limit:
            logger.warning(
                "%d claims need %d request(s) for each fact, more than the limit fact_requests_per_node=%d: "
                "each is judged against the %d most recent fact(s) anyway, so %d requests are made",
                len(claims),
                per_fact,
                limit,
                len(facts),
                len(facts) * per_fact,
            )
        return facts, claims

    def jobs(
        self, store: SymbolicSessionStore, elements: Sequence[SymbolicStateElement]
    ) -> list[RelationJob]:
        """The requests that judge every fact against every claim of ``elements``. One job per (fact, claim)
        pair, whose subject is the claim; with ``max_claims_per_request`` above 1, one job per fact and group
        of its claims, whose subjects (``subject_ids``) are those claims. A job records a ``FactClaimLink``
        for every claim it got an answer for, so the claims of a job that are not in what it recorded are the
        ones that got none."""
        facts, claims = self._select(elements)
        return self._jobs(store, facts, claims)

    def _jobs(
        self, store: SymbolicSessionStore, facts: Sequence[Fact], claims: Sequence[Claim]
    ) -> list[RelationJob]:
        jobs: list[RelationJob] = []
        for fact in facts:
            fact_text = self._bounds.clip(
                describe_fact(fact, store), "fact_chars", subject=f"fact {fact.id}"
            )
            if self.max_claims_per_request > 1:
                for group in split_evenly(claims, self.max_claims_per_request):
                    jobs.append(
                        RelationJob(
                            label=f"fact {fact.id} and claims {', '.join(c.id for c in group)}",
                            ask=partial(self._ask_group, fact, group, fact_text),
                            record=self._record_link,
                            subject_ids=tuple(c.id for c in group),
                        )
                    )
                continue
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
    ) -> list[FactClaimLink]:
        """One structured request for the pair, asked again when the output cannot be parsed, up to
        ``ATTEMPTS`` requests in all. Raises ``ValueError`` when none gives a usable output."""
        for attempt in range(1, ATTEMPTS + 1):
            reply = self.supports_refutes_or_unrelated(fact_text, claim.claim_text)
            meter.add(reply.usage)
            if reply.parsed_output is not None:
                return [
                    FactClaimLink(
                        fact_id=fact.id,
                        claim_id=claim.id,
                        relationship=reply.parsed_output.relationship,
                    )
                ]
            logger.warning(
                "Attempt %d/%d rejected: the output could not be parsed (%s)",
                attempt,
                ATTEMPTS,
                reply.parsing_error,
            )
        raise ValueError("No valid answer from the LLM: the output could not be parsed")

    def _ask_group(
        self, fact: Fact, claims: Sequence[Claim], fact_text: str, meter: UsageMeter
    ) -> list[FactClaimLink]:
        """One fact and a group of its claims: a link for each claim that got a valid answer, in the order of
        ``claims``. The claims that did not are asked again, alone, up to ``ATTEMPTS`` requests in all; what
        is still unanswered then has no link (the caller finds it by comparing with ``claims``)."""
        answers: dict[str, FactClaimRelationship] = {}
        pending = list(claims)
        for attempt in range(1, ATTEMPTS + 1):
            reply = self.judge_claims(fact_text, [c.claim_text for c in pending])
            meter.add(reply.usage)
            answered = group_relationships(reply.parsed_output, len(pending))
            for number, relationship in answered.items():
                answers[pending[number - 1].id] = relationship
            pending = [c for i, c in enumerate(pending, start=1) if i not in answered]
            if not pending:
                break
            logger.warning(
                "Attempt %d/%d: %d of the %d claims have no valid answer",
                attempt,
                ATTEMPTS,
                len(pending),
                len(claims),
            )
        return [
            FactClaimLink(fact_id=fact.id, claim_id=c.id, relationship=answers[c.id])
            for c in claims
            if c.id in answers
        ]

    @staticmethod
    def _record_link(
        store: SymbolicSessionStore, links: list[FactClaimLink]
    ) -> list[FactClaimLink]:
        for link in links:
            if link.relationship == FactClaimRelationship.SUPPORTS:
                store.link(SUPPORTED_BY, link.claim_id, link.fact_id)
            elif link.relationship == FactClaimRelationship.REFUTES:
                store.link(CONFLICTS_WITH, link.claim_id, link.fact_id)
        return links

    def supports_refutes_or_unrelated(
        self, fact_text: str, claim_text: str
    ) -> StructuredOutputReply:
        prompt = render_prompt(fact_text, claim_text, self._subject)
        llm_input = [SystemMessage(self._system), HumanMessage(prompt)]
        return self._llm.complete_structured_output(
            llm_input=llm_input, structured_output_schema=FactClaimOutputModel
        )

    def judge_claims(self, fact_text: str, claim_texts: Sequence[str]) -> StructuredOutputReply:
        """One structured request: the relationship of the fact with each of the claims."""
        llm_input = [
            SystemMessage(FACT_CLAIMS_SYSTEM_PROMPT),
            HumanMessage(render_fact_claims_prompt(fact_text, claim_texts)),
        ]
        return self._llm.complete_structured_output(
            llm_input=llm_input, structured_output_schema=FactClaimsOutputModel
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
        ##backed, usage = self.is_derived(describe_fact(fact, store), claim.claim_text)

        output = self.supports_refutes_or_unrelated(
            fact_text=describe_fact(fact, store), claim_text=claim.claim_text
        )
        relationship = output.parsed_output.relationship
        return (
            FactClaimLink(fact_id=fact.id, claim_id=claim.id, relationship=relationship),
            output.usage,
        )


#: ``P3: YES``, ``3. no``, ``**P3**: **YES**``... The label, then the answer, with only
#: punctuation or spaces between them.
_ANSWER_LINE = re.compile(r"(?<![\w.])[PC]?(\d+)[\s\W_]*?\b(yes|no)\b", flags=re.IGNORECASE)


def render_batch_prompt(pairs: Sequence[FactClaimPair], subject: Subject = "claim") -> str:
    """The pairs, labelled P1, P2, ... (short labels are easier to copy back than real ids)."""
    return "\n".join(
        f"=== PAIR P{i} ===\nFACT:\n{p.fact_text}\n\n{subject.upper()}:\n{p.claim_text}\n"
        for i, p in enumerate(pairs, start=1)
    )


def group_relationships(
    parsed: FactClaimsOutputModel | None, count: int
) -> dict[int, FactClaimRelationship]:
    """``{claim number (from 1): relationship}`` for the claims answered in ``parsed`` (None when the
    reply could not be parsed).

    A number outside 1..``count`` is ignored. A claim answered twice with different relationships is left
    out (it is not known which one is meant); the same relationship twice is fine.
    """
    if parsed is None:
        return {}
    found: dict[int, set[FactClaimRelationship]] = {}
    for item in parsed.relationships:
        if 1 <= item.claim_number <= count:
            found.setdefault(item.claim_number, set()).add(item.relationship)
    return {n: next(iter(rels)) for n, rels in found.items() if len(rels) == 1}


def parse_batch_answers(text: str, count: int) -> dict[int, bool]:
    """``{pair number (from 1): derived}`` for the pairs answered in ``text``.

    A label outside 1..``count`` is ignored. A pair answered twice with different answers is
    left out (it is not known which one is meant); the same answer twice is fine.
    """
    found: dict[int, set[bool]] = {}
    for label, word in _ANSWER_LINE.findall(text):
        number = int(label)
        if 1 <= number <= count:
            found.setdefault(number, set()).add(word.lower() == "yes")
    return {number: next(iter(answers)) for number, answers in found.items() if len(answers) == 1}


class FactClaimPair(BaseModel):
    """One (fact, claim) pair to check. ``id`` identifies it in the result."""

    id: str
    fact_text: str
    claim_text: str
