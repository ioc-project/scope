# Anomaly Detection Worker

Standalone worker that detects anomalies (outlier sessions) within a semantic group.

## Usage

### Run-once mode (Argo Workflows compatible)
```bash
anomaly-detection-worker-cli \
  --run-once \
  --config-file /tmp/anomaly-detection-config.yaml \
  --input /tmp/input-message.json \
  --output /tmp/anomaly-detection-output-message.json
```

### Queue mode
```bash
anomaly-detection-worker-cli \
  --embedding-model azure/text-embedding-3-small \
  --config-file /tmp/anomaly-detection-config.yaml
```

## Config file format

```yaml
text:
  model_name: "isolation_forest"
graph:
  model_name: "isolation_forest"
metric:
  model_name: "robust_multivariate"
```

## How anomalies are found

With `metric.model_name: robust_multivariate` (the default) the metrics, the text and the graph of the
sessions of a group are looked at **together** (`dem.anomaly.fused_detection`):

1. The metrics are standardised inside the group with a robust z-score and scored together: several unusual
   metrics add up, one slightly unusual metric does not. Constant metrics are skipped.
2. Each layer (the metrics, the text, the graph) gives each session an *evidence*: `-log10` of the probability
   that a group of noise of the same size has a session that unusual (calibrated by simulation, so a clean group
   flags a session in about `alpha` of the cases, not in every case).
3. The evidence of the layers is fused (the strongest layer counts fully, the others half) and a session is
   anomalous from the fused evidence that `alpha` (default 0.05, `metric.alpha`) shares among the layers.

The reports keep the shape of the per-layer ones: one per metric, one for the text, one for the graph. Their
outliers are the anomalous sessions, in the metrics (`|z| >= 2`) and layers that make them so. The metadata of a
report has `fused_scores` (how anomalous the anomalous sessions are) and `layer_evidence`; groups under 6
sessions are not flagged.

`elliptic_envelop` (or any other model name) on the `metric` layer gives the previous behaviour: each metric is
detected on its own and flags a share of the sessions, whatever their values.

## Input message

```json
{
  "session_id": "...",
  "group_id": "...",
  "group_hash": "...",
  "sessions": [...]
}
```

## Output message

```json
{
  "session_id": "...",
  "group_id": "...",
  "sessions": [...],
  "anomalies": [
    {
      "layer": "text",
      "reason": "...",
      "inlier_sessions": [...],
      "outlier_sessions": [...],
      "scores": [...],
      "threshold": 0.5,
      "metadata": {}
    }
  ]
}
```

## Build & Run

```bash
# Build a wheel (run from the monorepo root)
uv build workers/anomaly-detection-worker

# Run the CLI (syncs dependencies automatically)
uv run --directory workers/anomaly-detection-worker anomaly-detection-worker-cli --test
```
