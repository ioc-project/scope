#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A metric with nothing to measure returns no result: it is not stored, not reported, and not a failure."""

from unittest.mock import MagicMock

import pytest
from mce.core.types import MetricResult
from mce.engine.caching import CacheManager
from mce.providers.native.metrics.safety.llm_error_rate import LLMErrorRate
from mce.providers.native.metrics.safety.tool_error_rate import ToolErrorRate
from mce.providers.native.metrics.uncertainty.llm_confidence import LLMAverageConfidence
from mce.providers.native.metrics.workflow.graph_determinism_score import (
    GraphDeterminismScore,
)


def test_has_result_only_without_error_and_skip():
    assert MetricResult("m", "r", "p").has_result
    assert not MetricResult("m", "r", "p", error="boom").has_result
    assert not MetricResult("m", "r", "p", skipped="nothing").has_result


@pytest.mark.parametrize(
    "metric, context",
    [
        (ToolErrorRate(), {"tool_spans": []}),
        (ToolErrorRate(), {}),
        (LLMErrorRate(), {"llm_spans": []}),
        (LLMAverageConfidence(), {"llm_spans": []}),
        (GraphDeterminismScore(), {}),
        (GraphDeterminismScore(), {"sessions": []}),
    ],
)
def test_no_input_means_skipped_not_a_zero_or_a_sentinel(metric, context):
    result = metric.compute("s1", context)
    assert result.skipped and result.error is None and not result.has_result
    assert (
        result.reasoning == ""
    )  # the reason is not passed off as the metric's reasoning


def test_a_real_zero_is_still_a_result():
    result = ToolErrorRate().compute("s1", {"tool_spans": [{"status": "ok"}]})
    assert (
        result.has_result
        and result.value == 0.0
        and result.reasoning == "0/1 tool calls failed."
    )


def test_the_cache_manager_stores_no_skipped_result():
    backend = MagicMock()
    manager = CacheManager([backend])
    manager.store(
        MetricResult("ToolErrorRate", "s1", "Native", skipped="No tool spans found")
    )
    backend.store.assert_not_called()
    manager.store(MetricResult("ToolErrorRate", "s1", "Native", value=0.5))
    backend.store.assert_called_once()
