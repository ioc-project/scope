#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Anomalous sessions of a group, from the text, the graph and the metrics of its sessions together.

Each layer (the metrics, together, see ``robust_multivariate``; the text of the output; the graph
of the execution) says how surprising each session is as *evidence*: ``-log10`` of the probability
that a group of noise of the same size would have a session that surprising. The evidence of the
layers is fused into one score per session, and a session is anomalous from a fused evidence that
a clean group reaches in about ``alpha`` of the cases.

The reports it returns keep the shape of the per-layer detectors (one per metric, one for the text,
one for the graph), but their outliers are the anomalous sessions *and* the layers or metrics that
make them so, instead of the sessions that are a little off in some metric.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from ..utils.graph_utils import execution_graph_to_nx_graph
from .graph_detector import GraphAnomalyDetector
from .robust_multivariate import (
    CONTRIBUTION_Z,
    DEFAULT_ALPHA,
    MAX_EVIDENCE,
    MultivariateMetricAnomalyDetector,
    flag_evidence,
    fuse_evidence,
    layer_evidence,
)
from .textual_detector import TextualAnomalyDetector
from .utils import AnomalyDetectionResult, AnomalyDetectionSessions

logger = logging.getLogger(__name__)

#: Name of the model of the metric layer that does this fusion.
ROBUST_MULTIVARIATE = "robust_multivariate"
#: A layer is said to be behind the anomaly of a session from this evidence (a p-value of 0.1).
REPORTED_EVIDENCE = 1.0
_DEFAULT_MODELS = {"text": "isolation_forest", "graph": "isolation_forest"}


def uses_fusion(layers: Optional[Dict[str, Any]]) -> bool:
    """Whether the layers ask for the metrics to be detected with ``robust_multivariate``."""
    return ((layers or {}).get("metric") or {}).get("model_name") == ROBUST_MULTIVARIATE


def detect_group_anomalies(
    sessions: Sequence[Any],
    layers: Optional[Dict[str, Any]] = None,
    alpha: float = DEFAULT_ALPHA,
) -> List[AnomalyDetectionSessions]:
    """The anomaly reports of a group of sessions.

    ``sessions`` need ``session_id``, ``metrics`` (name -> value), ``output_embedding`` and
    ``execution_graph``. ``layers`` is the layer configuration of the anomaly detection wrapper
    (``text``, ``graph``, ``metric``, each with its ``model_name``).
    """
    layers = layers or {}
    alpha = float((layers.get("metric") or {}).get("alpha", alpha))
    ids = [s.session_id for s in sessions]
    n = len(ids)
    if n == 0:
        return []

    evidence: Dict[str, np.ndarray] = {}
    # per layer: what its reports need
    metric_info: Optional[dict] = None
    layer_info: Dict[str, dict] = {}

    # --- metrics ----------------------------------------------------------
    if "metric" in layers:
        names = sorted({m for s in sessions for m in (s.metrics or {})})
        if names:
            matrix = [[(s.metrics or {}).get(m) for m in names] for s in sessions]
            detector = MultivariateMetricAnomalyDetector(alpha=alpha)
            result = detector.detect_outliers(matrix)
            evidence["metric"] = np.minimum(
                -np.log10(np.asarray(result.p_values)), MAX_EVIDENCE
            )
            contributing = {
                i: {names[j] for j in detector.contributing_metrics(result, i)}
                for i in range(n)
            }
            metric_info = {
                "names": names,
                "result": result,
                "contributing": contributing,
                "model_name": ROBUST_MULTIVARIATE,
            }

    # --- text and graph -----------------------------------------------------
    for layer in ("text", "graph"):
        if layer not in layers:
            continue
        model = (layers.get(layer) or {}).get("model_name") or _DEFAULT_MODELS[layer]
        rows, inputs = [], []
        for i, s in enumerate(sessions):
            if layer == "text" and s.output_embedding:
                rows.append(i)
                inputs.append(s.output_embedding)
            elif layer == "graph" and s.execution_graph:
                rows.append(i)
                inputs.append(execution_graph_to_nx_graph(s.execution_graph))
        if not rows:
            continue
        detector_result: AnomalyDetectionResult = (
            TextualAnomalyDetector(model_name=model)
            if layer == "text"
            else GraphAnomalyDetector(model_name=model)
        ).detect_outliers(inputs)
        flags = np.zeros(len(rows), dtype=bool)
        flags[detector_result.outliers_indices] = True
        if len(detector_result.scores) != len(rows):
            # the model could not score the sessions: this layer says nothing
            logger.info("The %s layer has no scores, it is left out.", layer)
            continue
        full = np.zeros(n)
        full[rows] = layer_evidence(detector_result.scores, flags)
        evidence[layer] = full
        layer_info[layer] = {
            "rows": set(rows),
            "ordered_rows": rows,
            "result": detector_result,
            "model_name": model,
        }

    if not evidence:
        return []

    fused = fuse_evidence([evidence[name] for name in evidence])
    flagged = fused >= flag_evidence(len(evidence), alpha)
    anomalous = {i for i in range(n) if flagged[i]}

    shared = {
        "method": "robust_multivariate_fusion",
        "alpha": alpha,
        "fused_scores": {ids[i]: round(float(fused[i]), 3) for i in sorted(anomalous)},
        "layer_evidence": {
            ids[i]: {
                name: round(float(values[i]), 3) for name, values in evidence.items()
            }
            for i in sorted(anomalous)
        },
    }

    reports: List[AnomalyDetectionSessions] = []

    # --- one report per metric ---------------------------------------------
    if metric_info is not None:
        result = metric_info["result"]
        for j, name in enumerate(metric_info["names"]):
            if not any((s.metrics or {}).get(name) is not None for s in sessions):
                continue
            outliers = [
                ids[i]
                for i in sorted(anomalous)
                if name in metric_info["contributing"][i]
            ]
            reports.append(
                AnomalyDetectionSessions(
                    inlier_sessions=[sid for sid in ids if sid not in outliers],
                    outlier_sessions=outliers,
                    reason=f"Anomalies detected in metric {name}",
                    layer="metric",
                    scores=[
                        0.0 if row[j] is None else float(row[j])
                        for row in result.z_scores
                    ],
                    threshold=CONTRIBUTION_Z,
                    metadata={
                        "model_name": metric_info["model_name"],
                        "metric": name,
                        "layer": "metric",
                        "session_ids": ids,
                        **shared,
                    },
                )
            )

    # --- one report for the text, one for the graph ---------------------------
    for layer, info in layer_info.items():
        rows = info["rows"]
        layer_ids = [ids[i] for i in info["ordered_rows"]]
        outliers = [
            ids[i]
            for i in sorted(anomalous)
            if i in rows and evidence[layer][i] >= REPORTED_EVIDENCE
        ]
        reports.append(
            AnomalyDetectionSessions(
                inlier_sessions=[sid for sid in layer_ids if sid not in outliers],
                outlier_sessions=outliers,
                reason=(
                    "Anomalies detected in text embeddings"
                    if layer == "text"
                    else "Anomalies detected in graph structure"
                ),
                layer=layer,
                scores=info["result"].scores,
                threshold=info["result"].threshold,
                metadata={
                    "model_name": info["model_name"],
                    "layer": layer,
                    "session_ids": layer_ids,
                    **shared,
                },
            )
        )

    return reports
