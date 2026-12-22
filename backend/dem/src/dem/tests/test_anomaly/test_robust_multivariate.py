#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A group is flagged for what several metrics say together, and a clean group flags nothing."""

import numpy as np
import pytest
from sklearn.covariance import EllipticEnvelope

from dem.anomaly.robust_multivariate import (
    DEFAULT_ALPHA,
    MultivariateMetricAnomalyDetector,
    flag_evidence,
    fuse_evidence,
    layer_evidence,
)

METRICS = [
    "cost",
    "duration",
    "tokens",
    "intent",
    "accuracy",
    "completeness",
    "relevance",
    "clarity",
]
COST, DURATION, TOKENS, INTENT, ACCURACY, COMPLETENESS = range(6)


def group(seed, n=11, atlantis=False, decoys=False):
    """Sessions x metrics of noise; tokens follow cost. The anomaly is wrong on accuracy, completeness
    and duration; the decoys are a little off on one metric each."""
    rng = np.random.default_rng(seed)
    values = rng.normal(0, 1, (n, len(METRICS)))
    values[:, TOKENS] = values[:, COST] * 0.97 + rng.normal(0, 0.1, n)
    if atlantis:
        values[0, [ACCURACY, COMPLETENESS, DURATION]] += [-8, -7.5, 6]
    if decoys:
        values[1, COST] += 3
        values[2, INTENT] -= 3
    return values


def test_a_clean_group_flags_nothing_nearly_always():
    detector = MultivariateMetricAnomalyDetector()
    flagged = [
        bool(detector.detect_outliers(group(seed)).outliers_indices)
        for seed in range(60)
    ]
    # about alpha of them, never all of them (a detector that is told 10% are anomalous flags every group)
    assert sum(flagged) <= 8


def test_the_current_per_metric_detection_flags_sessions_of_a_clean_group_every_time():
    """What this replaces: each metric flags a share of the sessions however normal they are."""
    values = group(0)
    flagged = set()
    for j in range(values.shape[1]):
        flagged |= set(
            np.where(EllipticEnvelope().fit_predict(values[:, [j]]) == -1)[0]
        )
    assert len(flagged) >= 3


def test_a_session_wrong_on_several_metrics_is_flagged_and_the_decoys_are_not():
    detector = MultivariateMetricAnomalyDetector()
    caught, decoys = 0, 0
    for seed in range(40):
        result = detector.detect_outliers(group(seed, atlantis=True, decoys=True))
        caught += 0 in result.outliers_indices
        decoys += len({1, 2} & set(result.outliers_indices))
    assert caught >= 34  # the anomaly is found
    assert decoys <= 5  # the sessions with one mildly unusual metric are (almost) never


def test_the_anomaly_ranks_first_and_comes_with_the_metrics_behind_it():
    detector = MultivariateMetricAnomalyDetector()
    result = detector.detect_outliers(group(5, atlantis=True, decoys=True))
    assert int(np.argmax(result.scores)) == 0
    behind = {METRICS[j] for j in detector.contributing_metrics(result, 0)}
    assert {"accuracy", "completeness", "duration"} <= behind
    # the session with one unusual metric is explained by that one only
    assert len(detector.contributing_metrics(result, 1)) <= 2


def test_p_values_and_scores_have_one_value_per_session():
    result = MultivariateMetricAnomalyDetector().detect_outliers(group(1, n=9))
    assert len(result.scores) == len(result.p_values) == len(result.z_scores) == 9
    assert sorted(result.inliers_indices + result.outliers_indices) == list(range(9))
    assert all(0 < p <= 1 for p in result.p_values)


def test_small_groups_are_not_flagged():
    result = MultivariateMetricAnomalyDetector().detect_outliers(
        group(1, n=5, atlantis=True)
    )
    assert result.outliers_indices == []
    assert result.inliers_indices == [0, 1, 2, 3, 4]


def test_no_sessions_or_no_metrics():
    detector = MultivariateMetricAnomalyDetector()
    assert detector.detect_outliers([]).outliers_indices == []
    assert detector.detect_outliers([[]] * 8).outliers_indices == []


def test_a_metric_without_spread_is_left_out():
    values = group(2, atlantis=True)
    values[:, INTENT] = 0.7
    result = MultivariateMetricAnomalyDetector().detect_outliers(values)
    assert INTENT in result.skipped_metrics and INTENT not in result.used_metrics
    assert 0 in result.outliers_indices


def test_missing_values_are_ignored():
    values = group(4, atlantis=True)
    values[3, COST] = np.nan
    rows = [[None if np.isnan(v) else v for v in row] for row in values.tolist()]
    rows[5][INTENT] = None
    result = MultivariateMetricAnomalyDetector().detect_outliers(rows)
    assert 0 in result.outliers_indices
    assert result.z_scores[3][COST] is None


def test_values_that_are_not_numbers_are_missing():
    rows = group(4).tolist()
    rows[0][0] = "high"
    rows[1][1] = float("inf")
    result = MultivariateMetricAnomalyDetector().detect_outliers(rows)
    assert result.z_scores[0][0] is None and result.z_scores[1][1] is None


def test_one_session_off_a_flat_baseline_needs_help_to_be_flagged():
    """Ten sessions complete, one does not: not enough on its own, enough with another metric."""
    values = group(6)
    values[:, COMPLETENESS] = 1.0
    values[0, COMPLETENESS] = 0.0
    alone = MultivariateMetricAnomalyDetector().detect_outliers(values)
    assert 0 not in alone.outliers_indices
    values[0, ACCURACY] -= 6
    values[0, DURATION] += 6
    together = MultivariateMetricAnomalyDetector().detect_outliers(values)
    assert 0 in together.outliers_indices


def test_the_result_does_not_change_between_runs():
    values = group(8, atlantis=True)
    detector = MultivariateMetricAnomalyDetector()
    assert (
        detector.detect_outliers(values).p_values
        == detector.detect_outliers(values).p_values
    )


def test_a_stricter_alpha_flags_less():
    values = group(9, atlantis=True, decoys=True)
    strict = MultivariateMetricAnomalyDetector(alpha=0.0011).detect_outliers(values)
    lax = MultivariateMetricAnomalyDetector(alpha=0.5).detect_outliers(values)
    assert len(strict.outliers_indices) <= len(lax.outliers_indices)


class TestLayerEvidence:
    def test_a_session_far_from_the_others_in_its_layer_is_evidence(self):
        rng = np.random.default_rng(0)
        scores = rng.gamma(9, 0.05, 11)
        scores[4] = 3.0
        evidence = layer_evidence(scores)
        assert int(np.argmax(evidence)) == 4
        assert evidence[4] >= flag_evidence(1)
        assert evidence[np.arange(11) != 4].max() < flag_evidence(1)

    def test_it_counts_only_where_the_layers_own_detector_flagged(self):
        scores = np.full(11, 0.4)
        scores[4] = 3.0
        scores += np.random.default_rng(0).normal(0, 0.01, 11)
        flags = [False] * 11
        assert layer_evidence(scores, flags).max() == 0
        flags[4] = True
        assert layer_evidence(scores, flags)[4] > 0

    def test_skewed_scores_of_a_clean_group_are_rarely_evidence(self):
        rng = np.random.default_rng(1)
        hits = sum(
            layer_evidence(rng.lognormal(0, 0.5, 11)).max() >= flag_evidence(1)
            for _ in range(100)
        )
        assert hits <= 15

    def test_scores_that_are_not_positive_are_handled(self):
        scores = np.linspace(-1, 1, 11)
        scores[0] = -9
        assert layer_evidence(-scores).shape == (11,)

    def test_small_or_flat_groups_give_none(self):
        assert layer_evidence([1, 2, 3]).tolist() == [0, 0, 0]
        assert layer_evidence([0.5] * 11).max() == 0


class TestFusion:
    def test_the_strongest_layer_counts_fully_and_the_others_half(self):
        fused = fuse_evidence([[4.0, 0.0], [2.0, 0.0], [0.0, 1.0]])
        assert fused.tolist() == pytest.approx([5.0, 1.0])

    def test_one_layer_is_its_own_evidence(self):
        assert fuse_evidence([[0.5, 3.0]]).tolist() == [0.5, 3.0]

    def test_flat_evidence_needs_more_with_more_layers(self):
        assert flag_evidence(1) == pytest.approx(-np.log10(DEFAULT_ALPHA))
        assert flag_evidence(3) > flag_evidence(1)

    def test_no_layers(self):
        assert fuse_evidence([]).size == 0
