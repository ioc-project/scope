#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The session-level metrics of a session, read from a copy of the knowledge graph.

The answer of ``GET /api/v1/metrics/sessions/{session_id}`` for the metrics that are stored. v1 also computes, through
MCE, a requested metric that is not stored; a copy of the graph never computes, so that metric comes back as missing
data, as in v1 with ``compute=false``.
"""

from __future__ import annotations

from typing import Any

from scope.client._metrics import _metric_results_to_items
from scope.interfaces.models import MetricResult
from scope.models.otel_traces import SessionMetricsResponse


def normalize_metric_names(metric_names: list[str] | None) -> list[str] | None:
    """The requested metric names, each parameter possibly a comma-separated list, without blanks or repeats."""
    names = [name.strip() for item in metric_names or [] for name in item.split(",")]
    return list(dict.fromkeys(name for name in names if name)) or None


def read(
    client: Any, session_id: str, metric_names: list[str] | None
) -> SessionMetricsResponse:
    """The stored metrics of *session_id*; with *metric_names*, exactly those, in that order."""
    # hops=0: the sub-graph that v1 can add (hops >= 1) is not in its response, and its query is not one the
    # copies run.
    results = client.metrics_provider.get_metrics(session_id, hops=0)
    if metric_names:
        stored = {
            result.metric_id: result
            for result in results
            if result.metric_id in metric_names
        }
        results = [
            stored.get(name)
            or MetricResult(
                metric_id=name,
                resource_id=session_id,
                provider="scope",
                error="missing data",
            )
            for name in metric_names
        ]
    return SessionMetricsResponse(
        session_id=session_id,
        metrics=_metric_results_to_items(results, metric_names),
    )
