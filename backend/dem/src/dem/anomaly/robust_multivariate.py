#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Multivariate anomaly detection for the few sessions of a group, from several metrics at once.

Why not one detector per metric: a detector that is told a share of the sessions is anomalous
(``contamination``) flags that share of every metric, however normal the metric is, and a session
with one slightly unusual metric then looks like one with three very unusual ones. A group of 11
sessions has too few samples to estimate a covariance between 10 metrics either, so the usual
multivariate tools (Mahalanobis distance, ``EllipticEnvelope``) do not apply.

What is done instead:

1. Each metric is standardised inside the group with a robust z-score (median and MAD, so the
   anomaly itself does not move the baseline). Constant metrics carry no information and are skipped.
2. A session's score is the sum of its squared z-scores (each capped): several unusual metrics add up,
   one slightly unusual metric does not. This is the Mahalanobis distance with a diagonal covariance.
3. The score is turned into a p-value by Monte Carlo: how often a group of the same size, with the
   same missing values, made of nothing but noise, would have *some* session scoring that high. A
   session is flagged only when this is below ``alpha``, so a clean group flags nothing (in more than
   ``1 - alpha`` of the cases) instead of always flagging its 10% most extreme sessions.

``layer_evidence`` applies the same calibration to a single score per session (for example the
anomaly score of the text or the graph layer), and ``fuse_evidence`` combines the layers.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

import numpy as np
from pydantic import BaseModel, Field

#: A z-score counts for at most this much: one extreme value must not hide the others.
Z_CAP = 8.0
#: ... and for at most this much when the metric has no spread among the typical sessions, so that
#: one session off a flat baseline needs support from another metric (or layer) to be flagged.
Z_CAP_FLAT = 5.0
#: Below this many sessions (or values of a metric), a group is too small to tell what is typical.
MIN_SESSIONS = 6
#: MAD -> standard deviation of a normal distribution.
MAD_TO_STD = 1.4826
#: Qn (Rousseeuw & Croux) is as robust as the MAD but much steadier on a handful of values: up to
#: this many values it is the scale, above it the MAD is (Qn compares all the pairs of values).
QN_MAX_VALUES = 40
#: Qn -> standard deviation of a normal distribution.
QN_TO_STD = 2.2219
#: finite-sample correction of Qn for 2..9 values; from 10, n / (n + 1.4) (odd n) or n / (n + 3.8) (even n)
_QN_CORRECTION = {
    2: 0.399,
    3: 0.994,
    4: 0.512,
    5: 0.844,
    6: 0.611,
    7: 0.857,
    8: 0.669,
    9: 0.872,
}
#: mean absolute deviation -> standard deviation of a normal distribution.
MEANAD_TO_STD = 1.2533
_EPS = 1e-12

#: A metric contributes to the anomaly of a session when its |z| reaches this.
CONTRIBUTION_Z = 2.0

#: Evidence of a layer: -log10 of its p-value, at most this.
MAX_EVIDENCE = 6.0
#: Probability that a group of noise has a session flagged (the p-value below which a session is
#: anomalous).
DEFAULT_ALPHA = 0.05

#: How much of the evidence of the layers other than the strongest adds to it.
CORROBORATION = 0.5


class MultivariateAnomalyResult(BaseModel):
    """Result of :meth:`MultivariateMetricAnomalyDetector.detect_outliers`."""

    #: sessions (rows of the input) that are anomalous, and those that are not
    outliers_indices: List[int] = Field(default_factory=list)
    inliers_indices: List[int] = Field(default_factory=list)
    #: combined score of each session (sum of squared capped z-scores): higher is more anomalous
    scores: List[float] = Field(default_factory=list)
    #: probability that a group of noise of the same size has a session scoring at least that high
    p_values: List[float] = Field(default_factory=list)
    #: robust z-score of each session for each metric (``None``: missing, or metric not used)
    z_scores: List[List[Optional[float]]] = Field(default_factory=list)
    #: columns of the input that were used, and why the others were not
    used_metrics: List[int] = Field(default_factory=list)
    skipped_metrics: dict[int, str] = Field(default_factory=dict)
    #: a session is anomalous when its p-value is below this
    alpha: float = DEFAULT_ALPHA


# ---------------------------------------------------------------------------
# Robust standardisation
# ---------------------------------------------------------------------------


def _qn_correction(m: int) -> float:
    if m in _QN_CORRECTION:
        return _QN_CORRECTION[m]
    return m / (m + 1.4) if m % 2 else m / (m + 3.8)


def _robust_scale(x: np.ndarray) -> np.ndarray:
    """Robust estimate of the standard deviation along the last axis (no missing values)."""
    m = x.shape[-1]
    if m > QN_MAX_VALUES:
        return MAD_TO_STD * np.median(
            np.abs(x - np.median(x, axis=-1, keepdims=True)), axis=-1
        )
    h = m // 2 + 1
    k = h * (h - 1) // 2
    rows, cols = np.triu_indices(m, 1)
    distances = np.abs(x[..., rows] - x[..., cols])
    kth = np.partition(distances, k - 1, axis=-1)[..., k - 1]
    return QN_TO_STD * _qn_correction(m) * kth


def _robust_z_column(values: np.ndarray) -> tuple[np.ndarray, bool] | None:
    """Robust z-scores of one metric over the sessions (NaN: missing).

    Returns ``(z, flat)`` or ``None`` when the metric cannot be standardised (too few values or no
    spread at all). ``flat`` tells that most sessions share a value (the robust scale is 0) and the
    scale comes from the mean absolute deviation instead.
    """
    finite = np.isfinite(values)
    if finite.sum() < MIN_SESSIONS:
        return None
    center = np.median(values[finite])
    scale = float(_robust_scale(values[finite]))
    flat = False
    if scale < _EPS:
        scale = MEANAD_TO_STD * float(np.mean(np.abs(values[finite] - center)))
        flat = True
    if scale < _EPS:
        return None
    return (values - center) / scale, flat


def _capped(z: np.ndarray, flat: bool) -> np.ndarray:
    cap = Z_CAP_FLAT if flat else Z_CAP
    return np.clip(z, -cap, cap)


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------


def _null_repetitions(n_sessions: int, n_metrics: int) -> int:
    return int(np.clip(400_000 // max(1, n_sessions * n_metrics), 200, 2000))


def _null_max_scores(
    present: np.ndarray, upper_only: bool = False, seed: int = 0
) -> np.ndarray:
    """Best score of a group of noise, many times over.

    ``present`` (sessions x metrics, bool) says which values exist, so that the noise has the same
    holes as the real data. The scores are those of the real data: the sum, over the metrics, of
    the squared capped robust z-score (``upper_only``: only the positive side counts, for a score
    where high means anomalous).
    """
    n, k = present.shape
    reps = _null_repetitions(n, k)
    rng = np.random.default_rng(seed)
    z = np.full((reps, n, k), np.nan)
    for j in range(k):
        rows = np.where(present[:, j])[0]
        if len(rows) < MIN_SESSIONS:
            continue
        noise = rng.standard_normal((reps, len(rows)))
        center = np.median(noise, axis=-1, keepdims=True)
        scale = _robust_scale(noise)[:, None]
        z[:, rows, j] = (noise - center) / scale
    z = np.clip(z, -Z_CAP, Z_CAP)
    if upper_only:
        z = np.maximum(z, 0.0)
    return np.nanmax(np.nansum(z**2, axis=2), axis=1)


def _family_wise_p(scores: np.ndarray, null_max: np.ndarray) -> np.ndarray:
    """P(the best session of a group of noise scores at least ``score``), never 0."""
    exceed = (null_max[None, :] >= scores[:, None]).sum(axis=1)
    return (exceed + 1) / (len(null_max) + 1)


# ---------------------------------------------------------------------------
# Detectors
# ---------------------------------------------------------------------------


class MultivariateMetricAnomalyDetector:
    """Finds the sessions of a group that are unusual on several metrics together."""

    def __init__(
        self,
        alpha: float = DEFAULT_ALPHA,
        contribution_z: float = CONTRIBUTION_Z,
        seed: int = 0,
    ):
        self.alpha = alpha
        self.contribution_z = contribution_z
        self.seed = seed

    def detect_outliers(
        self, values: Sequence[Sequence[Optional[float]]]
    ) -> MultivariateAnomalyResult:
        """``values``: one row per session, one column per metric (``None`` or NaN: no value)."""
        matrix = _as_matrix(values)
        n, k = matrix.shape
        if n == 0:
            return MultivariateAnomalyResult(alpha=self.alpha)

        def not_flagged(**extra) -> MultivariateAnomalyResult:
            return MultivariateAnomalyResult(
                inliers_indices=list(range(n)),
                scores=[0.0] * n,
                p_values=[1.0] * n,
                z_scores=[[None] * k for _ in range(n)],
                alpha=self.alpha,
                **extra,
            )

        if n < MIN_SESSIONS:
            return not_flagged(
                skipped_metrics={j: "too few sessions" for j in range(k)}
            )

        # 1. robust z-scores of the metrics that can have some
        z = np.full((n, k), np.nan)
        flat = np.zeros(k, dtype=bool)
        skipped: dict[int, str] = {}
        for j in range(k):
            column = _robust_z_column(matrix[:, j])
            if column is None:
                skipped[j] = "no spread or too few values"
                continue
            z[:, j], flat[j] = column

        used = [j for j in range(k) if j not in skipped]
        if not used:
            return not_flagged(skipped_metrics=skipped)

        # 2. score and calibrate
        capped = np.full((n, k), np.nan)
        for j in used:
            capped[:, j] = _capped(z[:, j], bool(flat[j]))
        scores = np.nansum(capped[:, used] ** 2, axis=1)
        present = np.isfinite(z[:, used])
        p_values = _family_wise_p(scores, _null_max_scores(present, seed=self.seed))

        outliers = [i for i in range(n) if p_values[i] < self.alpha]
        inliers = [i for i in range(n) if p_values[i] >= self.alpha]
        return MultivariateAnomalyResult(
            outliers_indices=outliers,
            inliers_indices=inliers,
            scores=[float(s) for s in scores],
            p_values=[float(p) for p in p_values],
            z_scores=[
                [None if not np.isfinite(v) else float(v) for v in row] for row in z
            ],
            used_metrics=used,
            skipped_metrics=skipped,
            alpha=self.alpha,
        )

    def contributing_metrics(
        self, result: MultivariateAnomalyResult, session: int
    ) -> List[int]:
        """The metrics (columns) on which the session is unusual, the most unusual first."""
        row = result.z_scores[session]
        found = [
            (abs(row[j]), j)
            for j in result.used_metrics
            if row[j] is not None and abs(row[j]) >= self.contribution_z
        ]
        return [j for _, j in sorted(found, reverse=True)]


def layer_evidence(
    anomaly_scores: Sequence[float],
    detector_flags: Optional[Sequence[bool]] = None,
    seed: int = 0,
) -> np.ndarray:
    """How strongly one score per session (higher: more anomalous) singles out sessions, as evidence.

    The score is log-transformed (anomaly scores and distances are skewed to the right: left as they
    are, an ordinary group would often look anomalous), standardised inside the group, calibrated like the metrics (the best score of a
    group of noise), and only counts for the sessions that the layer's own detector flagged
    (``detector_flags``), when given. The evidence is ``-log10`` of the p-value: 2 is a p-value
    of 0.01. Groups under ``MIN_SESSIONS`` sessions give none.
    """
    scores = np.asarray(anomaly_scores, dtype=float)
    n = len(scores)
    evidence = np.zeros(n)
    if n < MIN_SESSIONS:
        return evidence
    column = _robust_z_column(_symmetric(scores))
    if column is None:
        return evidence
    z, flat = column
    stat = np.maximum(_capped(z, flat), 0.0) ** 2
    p_values = _family_wise_p(
        stat, _null_max_scores(np.ones((n, 1), dtype=bool), upper_only=True, seed=seed)
    )
    evidence = np.minimum(-np.log10(p_values), MAX_EVIDENCE)
    if detector_flags is not None:
        evidence = np.where(np.asarray(detector_flags, dtype=bool), evidence, 0.0)
    return evidence


def _symmetric(scores: np.ndarray) -> np.ndarray:
    """The log of the scores (shifted when they are not all positive): right skew becomes symmetry."""
    finite = scores[np.isfinite(scores)]
    if finite.size == 0:
        return scores
    low = finite.min()
    positive = scores if low > 0 else scores - low + max(float(finite.std()), _EPS)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.log(positive)


def flag_evidence(n_layers: int, alpha: float = DEFAULT_ALPHA) -> float:
    """Fused evidence from which a session is anomalous, with ``n_layers`` layers looking at it.

    Each layer is calibrated to ``alpha``; the more layers are looked at, the more chances there are to
    flag a session of a clean group, so ``alpha`` is shared among them (Bonferroni).
    """
    return -float(np.log10(alpha / max(1, n_layers)))


def fuse_evidence(evidence: Sequence[Sequence[float]]) -> np.ndarray:
    """One anomaly score per session from the evidence of several layers (layers x sessions).

    The strongest layer counts fully and the others add half of theirs: a session that stands out
    in one layer is anomalous, and one that stands out a little in several is too. A session is
    flagged from ``flag_evidence(layers)``.
    """
    layers = np.asarray(evidence, dtype=float)
    if layers.size == 0:
        return np.zeros(0)
    layers = np.atleast_2d(layers)
    strongest = layers.max(axis=0)
    return strongest + CORROBORATION * (layers.sum(axis=0) - strongest)


def _as_matrix(values: Sequence[Sequence[Optional[float]]]) -> np.ndarray:
    rows = []
    for row in values:
        rows.append([_number(v) for v in row])
    if not rows:
        return np.zeros((0, 0))
    return np.asarray(rows, dtype=float)


def _number(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float("nan")
    return number if np.isfinite(number) else float("nan")
