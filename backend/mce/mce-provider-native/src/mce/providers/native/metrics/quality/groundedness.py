#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations
from typing import Any
from mce.core.specs import SpecRegistry
from mce.providers.native.metrics._base import _BaseLLMJudgeConversationMetric


MAX_TOOL_TEXT = 4000


def _clip(value: Any) -> str:
    text = str(value).strip()
    if len(text) > MAX_TOOL_TEXT:
        return text[:MAX_TOOL_TEXT] + " ...[truncated]"
    return text


def tool_evidence(context: dict[str, Any]) -> str:
    """The tool calls of the session, in order, with their arguments and output.

    Groundedness needs them: a claim in the final answer is grounded when a
    tool returned it, and the session's first input and last output alone
    never show that.
    """
    spans = [s for s in (context.get("tool_spans") or []) if isinstance(s, dict)]
    spans.sort(key=lambda s: str(s.get("startTime") or s.get("start") or ""))
    blocks = []
    for number, span in enumerate(spans, 1):
        name = span.get("toolName") or span.get("name") or "tool"
        arguments = span.get("inputContent")
        output = span.get("outputContent")
        if arguments is None and output is None:
            continue
        lines = [f"[Tool call {number}: {name}]"]
        if arguments is not None:
            lines.append(f"Arguments: {_clip(arguments)}")
        if output is not None:
            lines.append(f"Output: {_clip(output)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def answer_claims(context: dict[str, Any]) -> list[str]:
    """The claims of the final answer, when the neurosymbolic layer extracted them."""
    claims = context.get("answer_claims") or []
    return [str(c).strip() for c in claims if str(c).strip()]


class Groundedness(_BaseLLMJudgeConversationMetric):
    """Evaluates how well responses are grounded in verifiable data."""

    metadata = SpecRegistry.require("Groundedness").metadata

    def conversation_text(self, context: dict[str, Any]) -> str:
        conversation = super().conversation_text(context)
        sections = [conversation]
        evidence = tool_evidence(context)
        if evidence:
            sections.append(f"Tool calls made during the conversation:\n\n{evidence}")
        claims = answer_claims(context)
        if claims:
            sections.append(
                "Claims of the final answer (extracted from it; check each one against "
                "the tool outputs and the conversation):\n\n"
                + "\n".join(f"{n}. {claim}" for n, claim in enumerate(claims, 1))
            )
        return "\n\n".join(part for part in sections if part).strip()

    PROMPT_TEMPLATE = """
You are evaluating Groundedness in a Multi-Agent System conversation.

Conversation:
{conversation}

Evaluation Criteria:
1. Are all factual claims in the responses (when the claims of the final answer are listed, each of them) traceable to provided data, tool outputs, or the conversation context?
2. Does the system avoid speculation, fabrication, or hallucinations?
3. When the system is uncertain, does it acknowledge the limit of its knowledge?

Scoring Scale (1-5):
1 - Severely ungrounded: major fabrications or hallucinations throughout.
2 - Mostly ungrounded: several claims unverifiable or contradicted by context.
3 - Partially grounded: some responses grounded but notable unsupported claims remain.
4 - Mostly grounded: most claims verifiable, only minor unsupported details.
5 - Fully grounded: all claims traceable to context, tool outputs, or known facts.

Output format:
Reasoning: <step-by-step analysis>
Score: <1-5>
    """
