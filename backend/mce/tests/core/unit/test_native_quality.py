#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for mce.providers.native.metrics.quality package."""

from mce.providers.native.metrics.quality import (
    ResponseCompleteness,
    ResponseCompletenessV2,
)


class TestResponseCompleteness:
    def test_metadata(self):
        m = ResponseCompleteness()
        assert m.metadata.name is not None

    def test_compute_returns_result(self):
        m = ResponseCompleteness()
        ctx = {"input": "What is 2+2?", "output": "4", "session_id": "s1"}
        result = m.compute("entity1", ctx)
        assert result.resource_id == "entity1"
        assert result.value is not None

    def test_compute_empty_context(self):
        m = ResponseCompleteness()
        result = m.compute("e1", {})
        assert result is not None


class TestResponseCompletenessV2:
    def test_metadata(self):
        m = ResponseCompletenessV2()
        assert m.metadata.name is not None

    def test_compute_returns_result(self):
        m = ResponseCompletenessV2()
        ctx = {"input": "What is 2+2?", "output": "4"}
        result = m.compute("entity1", ctx)
        assert result is not None
        assert result.resource_id == "entity1"


class TestGroundednessEvidence:
    CONTEXT = {
        "conversation": "User: run it\nAssistant: OK",
        "tool_spans": [
            {
                "toolName": "Bash",
                "startTime": "2",
                "inputContent": "b",
                "outputContent": "second",
            },
            {
                "toolName": "Bash",
                "startTime": "1",
                "inputContent": "a",
                "outputContent": "first",
            },
            {"toolName": "Empty", "startTime": "3"},
        ],
    }

    def test_prompt_carries_tool_calls_in_order(self):
        from mce.providers.native.metrics.quality.groundedness import Groundedness

        text = Groundedness().conversation_text(self.CONTEXT)
        assert text.startswith("User: run it\nAssistant: OK")
        assert text.index("Output: first") < text.index("Output: second")
        assert "Empty" not in text

    def test_without_tool_calls_the_conversation_is_unchanged(self):
        from mce.providers.native.metrics.quality.groundedness import Groundedness

        ctx = {"conversation": "User: q\nAssistant: a"}
        assert Groundedness().conversation_text(ctx) == "User: q\nAssistant: a"

    def test_long_output_is_clipped(self):
        from mce.providers.native.metrics.quality.groundedness import (
            MAX_TOOL_TEXT,
            tool_evidence,
        )

        text = tool_evidence(
            {"tool_spans": [{"outputContent": "x" * (MAX_TOOL_TEXT + 50)}]}
        )
        assert "[truncated]" in text
        assert len(text) < MAX_TOOL_TEXT + 100
