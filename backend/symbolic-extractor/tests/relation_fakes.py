# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Replies of a fake structured-output LLM for the ``FactClaimLinker`` (a pair, or a fact with a group of claims)."""

from __future__ import annotations

from collections.abc import Sequence

from symbolic_extractor.llm import StructuredOutputReply
from symbolic_extractor.relations.fact_claim_links import (
    ClaimRelationship,
    FactClaimOutputModel,
    FactClaimRelationship,
    FactClaimsOutputModel,
)
from symbolic_extractor.usage import LLMUsage

SUPPORTS = FactClaimRelationship.SUPPORTS
REFUTES = FactClaimRelationship.REFUTES
UNRELATED = FactClaimRelationship.UNRELATED

DEFAULT_USAGE = LLMUsage(calls=1, prompt_tokens=100, completion_tokens=2)


def relationship_of(answer: bool | str | FactClaimRelationship) -> FactClaimRelationship:
    """``True``/``"YES"`` is SUPPORTS, ``False``/``"NO"`` is UNRELATED; a relationship is itself."""
    if isinstance(answer, FactClaimRelationship):
        return answer
    if isinstance(answer, str):
        return SUPPORTS if answer.upper() == "YES" else UNRELATED
    return SUPPORTS if answer else UNRELATED


def text_of(llm_input) -> tuple[str, str]:
    """The system and the user message of a structured request."""
    return llm_input[0].content, llm_input[1].content


def pair_reply(answer, usage: LLMUsage | None = None) -> StructuredOutputReply:
    """The reply to the request for one pair; ``None`` is an output that could not be parsed."""
    parsed = None if answer is None else FactClaimOutputModel(relationship=relationship_of(answer))
    return StructuredOutputReply(
        raw_output=None,
        parsed_output=parsed,
        parsing_error=None,
        usage=usage or DEFAULT_USAGE,
    )


def group_reply(
    answers: Sequence[tuple[int, object]] | None, usage: LLMUsage | None = None
) -> StructuredOutputReply:
    """The reply to the request for a fact and a group of claims: ``(claim number, answer)`` for each claim
    answered; ``None`` is an output that could not be parsed."""
    parsed = (
        None
        if answers is None
        else FactClaimsOutputModel(
            relationships=[
                ClaimRelationship(claim_number=n, relationship=relationship_of(a))
                for n, a in answers
            ]
        )
    )
    return StructuredOutputReply(
        raw_output=None,
        parsed_output=parsed,
        parsing_error=None,
        usage=usage or DEFAULT_USAGE,
    )
