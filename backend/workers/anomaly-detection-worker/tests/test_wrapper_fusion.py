#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The wrapper detects the anomalies of a group of sessions from all their metrics and layers together."""

import json

import numpy as np
from worker_base.queue_message import SessionDetail

from anomaly_detection_worker.wrapper.anomaly_detection_wrapper import (
    DEFAULT_LAYERS,
    AnomalyDetectionWrapper,
)

NAMES = ["Cost", "Duration", "Accuracy", "Completeness", "Relevance", "Clarity", "Intent"]


def group(atlantis=True):
    rng = np.random.default_rng(3)
    sessions = []
    for i in range(11):
        values = rng.normal(0, 1, len(NAMES))
        weird = atlantis and i == 0
        if weird:
            values[[1, 2, 3]] += [6, -8, -7.5]
        sessions.append(
            SessionDetail.model_validate(
                {
                    "session_id": f"s{i}",
                    "metrics": dict(zip(NAMES, map(float, values))),
                    "input_content": "q",
                    "input_embedding": [0.0, 0.0],
                    "output_content": "a",
                    "output_embedding": list(rng.normal(0, 1, 16) + (6 if weird else 0)),
                    "execution_graph": {},
                }
            )
        )
    return sessions


def test_by_default_the_metrics_and_the_text_are_fused():
    assert DEFAULT_LAYERS["metric"]["model_name"] == "robust_multivariate"
    reports = AnomalyDetectionWrapper().process_group(group())
    flagged = {(r.layer, r.metadata.get("metric", "")) for r in reports if r.outlier_sessions == ["s0"]}
    assert ("text", "") in flagged
    assert {("metric", "Accuracy"), ("metric", "Completeness"), ("metric", "Duration")} <= flagged
    # no other session is anomalous
    assert all(set(r.outlier_sessions) <= {"s0"} for r in reports)


def test_a_clean_group_has_no_outlier():
    reports = AnomalyDetectionWrapper().process_group(group(atlantis=False))
    assert not any(r.outlier_sessions for r in reports)


def test_the_reports_can_be_stored():
    """The KG keeps the metadata and the scores as JSON."""
    for report in AnomalyDetectionWrapper().process_group(group()):
        json.dumps(report.metadata)
        json.dumps(report.scores)
        assert report.threshold is None or isinstance(report.threshold, float)


def test_the_per_metric_detection_is_still_there_when_asked_for():
    wrapper = AnomalyDetectionWrapper(layers={"metric": {"model_name": "elliptic_envelop"}})
    reports = wrapper.process_group(group())
    assert {r.layer for r in reports} == {"metric"}
    assert sorted(r.metadata["metric"] for r in reports) == sorted(NAMES)
    assert "fused_scores" not in reports[0].metadata
