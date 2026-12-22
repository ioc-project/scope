#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The anomaly reports of a group of sessions, from their metrics, text and graph together."""

from types import SimpleNamespace

import numpy as np

from dem.anomaly import detect_group_anomalies, uses_fusion

NAMES = [
    "cost",
    "duration",
    "tokens",
    "intent",
    "accuracy",
    "completeness",
    "relevance",
    "clarity",
]
LAYERS = {
    "text": {"model_name": "isolation_forest"},
    "metric": {"model_name": "robust_multivariate"},
}


def sessions(seed=2, atlantis=False, with_text=True):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(11):
        values = rng.normal(0, 1, len(NAMES))
        values[2] = values[0] * 0.97 + rng.normal(0, 0.1)
        weird = atlantis and i == 0
        if weird:
            values[[4, 5, 1]] += [-8, -7.5, 6]
        embedding = (
            list(rng.normal(0, 1, 16) + (6 if weird else 0)) if with_text else None
        )
        out.append(
            SimpleNamespace(
                session_id=f"s{i}",
                metrics=dict(zip(NAMES, map(float, values))),
                output_embedding=embedding,
                execution_graph=None,
            )
        )
    return out


def by_layer(reports):
    return {(r.layer, (r.metadata or {}).get("metric", "")): r for r in reports}


def test_the_anomalous_session_is_reported_with_the_layers_and_metrics_behind_it():
    reports = by_layer(detect_group_anomalies(sessions(atlantis=True), LAYERS))
    assert reports[("text", "")].outlier_sessions == ["s0"]
    for metric in ("accuracy", "completeness", "duration"):
        assert reports[("metric", metric)].outlier_sessions == ["s0"]
    # the metrics that are normal for it are not listed
    assert reports[("metric", "clarity")].outlier_sessions == []


def test_a_clean_group_has_no_outlier_in_any_report():
    flagged = 0
    for seed in range(15):
        reports = detect_group_anomalies(sessions(seed=seed), LAYERS)
        flagged += any(r.outlier_sessions for r in reports)
    assert flagged <= 3


def test_one_report_per_metric_and_per_text_layer_with_every_session_in_it():
    reports = detect_group_anomalies(sessions(atlantis=True), LAYERS)
    assert sorted(
        r.metadata["metric"] for r in reports if r.layer == "metric"
    ) == sorted(NAMES)
    for r in reports:
        members = set(r.inlier_sessions) | set(r.outlier_sessions)
        assert members == {f"s{i}" for i in range(11)}
        assert not set(r.inlier_sessions) & set(r.outlier_sessions)


def test_the_reports_say_how_anomalous_the_sessions_are_and_why():
    reports = detect_group_anomalies(sessions(atlantis=True), LAYERS)
    meta = reports[0].metadata
    assert meta["method"] == "robust_multivariate_fusion"
    assert set(meta["fused_scores"]) == {"s0"}
    assert meta["fused_scores"]["s0"] > 0
    assert set(meta["layer_evidence"]["s0"]) == {"metric", "text"}
    assert set(meta["session_ids"]) == {f"s{i}" for i in range(11)}
    metric = by_layer(reports)[("metric", "accuracy")]
    assert (
        len(metric.scores) == 11 and metric.scores[0] < -2
    )  # the z-score of the anomaly


def test_without_text_the_metrics_decide_alone():
    reports = detect_group_anomalies(
        sessions(seed=4, atlantis=True, with_text=False), LAYERS
    )
    assert not [r for r in reports if r.layer == "text"]
    assert any(r.outlier_sessions == ["s0"] for r in reports if r.layer == "metric")


def test_a_group_without_metrics_or_embeddings_has_no_report():
    empty = [
        SimpleNamespace(
            session_id=f"s{i}",
            metrics=None,
            output_embedding=None,
            execution_graph=None,
        )
        for i in range(8)
    ]
    assert detect_group_anomalies(empty, LAYERS) == []
    assert detect_group_anomalies([], LAYERS) == []


def test_only_the_layers_that_are_configured_are_used():
    reports = detect_group_anomalies(
        sessions(atlantis=True), {"metric": {"model_name": "robust_multivariate"}}
    )
    assert {r.layer for r in reports} == {"metric"}


def test_fusion_is_used_when_the_metric_layer_asks_for_it():
    assert uses_fusion(LAYERS)
    assert not uses_fusion({"metric": {"model_name": "elliptic_envelop"}})
    assert not uses_fusion({"text": {"model_name": "isolation_forest"}})
    assert not uses_fusion(None)
