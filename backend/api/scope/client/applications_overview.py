# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Application overview scores, matching the Lite UI's detail-page gauges."""

from __future__ import annotations

from math import floor

from scope.models.otel_traces import (
    ApplicationItem,
    ApplicationMetricsSummary,
    ApplicationMetricsTimeline,
    ApplicationOverview,
)


def _metric_average(metric: ApplicationMetricsTimeline) -> float:
    return (
        sum(value for _, value in metric.values) / len(metric.values)
        if metric.values
        else 0.0
    )


def build_application_overview(
    application: ApplicationItem,
    summary: ApplicationMetricsSummary,
    cognitive_health: int,
    *,
    detections: int,
    risks: int,
) -> ApplicationOverview:
    """Preserve application fields and add counts and the mean of the three gauges.

    Cognitive health is the score from the cognitive-health metrics source.
    Empty quality/performance categories score zero. Round halves upward,
    like JavaScript's Math.round, including each gauge.
    """
    quality = (
        floor(
            sum(_metric_average(metric) for metric in summary.quality)
            / len(summary.quality)
            * 100
            + 0.5
        )
        if summary.quality
        else 0
    )

    performance = 0
    if summary.performance:
        averages = {
            metric.metric_name: _metric_average(metric)
            for metric in summary.performance
        }
        performance = floor(
            (
                1
                - averages.get("LLMErrorRate", 0)
                + (1 - averages.get("ToolErrorRate", 0))
                + averages.get("WorkflowEfficiency", 0)
                + 1 / (1 + averages.get("CyclesCount", 0))
            )
            / 4
            * 100
            + 0.5
        )

    return ApplicationOverview(
        **application.model_dump(exclude_unset=True),
        detections=detections,
        risks=risks,
        healthScore=floor((quality + performance + cognitive_health) / 3 + 0.5),
    )
