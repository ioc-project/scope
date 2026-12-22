#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Groundedness is judged claim by claim when the neurosymbolic layer extracted the final answer's claims."""

from mce.providers.native.metrics.quality.groundedness import (
    Groundedness,
    answer_claims,
)

CONTEXT = {
    "conversation_text": "User: fastest route Paris-Lyon?\nAssistant: A6, 4h35.",
    "tool_spans": [
        {"toolName": "route", "inputContent": "Paris-Lyon", "outputContent": "A6: 4h35"}
    ],
    "answer_claims": ["The fastest route is the A6.", " ", "It takes 4h35."],
}


def test_the_claims_of_the_answer_are_listed_after_the_tool_calls():
    text = Groundedness().conversation_text(CONTEXT)

    assert "[Tool call 1: route]" in text
    assert "1. The fastest route is the A6.\n2. It takes 4h35." in text
    assert text.index("Tool calls made") < text.index("Claims of the final answer")


def test_without_claims_the_text_is_what_it_was():
    text = Groundedness().conversation_text(
        {k: v for k, v in CONTEXT.items() if k != "answer_claims"}
    )

    assert "Claims of the final answer" not in text
    assert "Tool calls made during the conversation" in text


def test_blank_claims_are_ignored():
    assert answer_claims({"answer_claims": ["", "  "]}) == []
    assert answer_claims({}) == []
