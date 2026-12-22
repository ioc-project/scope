#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The anomaly report of a semantic group covers the metrics, the text and the graph."""

from scope.query_builders.semanticgroups import get_anomaly_report


def test_the_text_and_graph_reports_are_read_with_the_metric_ones():
    query, params = get_anomaly_report("group-1")
    assert params == {"semantic_group_id": "group-1"}
    for data_type in ("metric", "text", "graph"):
        assert f'"{data_type}"' in query


def test_reports_without_outliers_are_left_out():
    query, _ = get_anomaly_report("group-1")
    assert 'r.outliersValues <> "[]"' in query
