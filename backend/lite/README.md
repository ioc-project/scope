# SCOPE Lite

One host daemon instead of the Docker stack. It receives OTLP/HTTP spans, spools them per session on
disk, normalizes a finished session into Neo4j, then runs the MCE metrics, the cognition-protocols detection and the cognitive-failure
detection on a bounded thread pool, and serves the SCOPE API and the Lite UI (`lite-ui`, built with yarn) on one port. No RabbitMQ, ClickHouse or OTel collector.

```bash
uv sync --package ioc-scope-lite
scope-lite init              # ~/.scope-lite/.env (+ failures config); SCOPE_LITE_HOME moves it
scope-lite run               # OTLP/HTTP :4318 (+ GET /healthz) and OTLP/gRPC :4317 on 127.0.0.1
scope-lite status
scope-lite prune --max-age-days 30 --dry-run   # retention: see what would be removed
scope-lite install-service --start   # launchd (macOS) / systemd user unit (Linux)
```

Guide and settings: [docs/tutorials/scope-lite.md](../../docs/tutorials/scope-lite.md).

## Layout

| Module | Role |
|---|---|
| `otlp.py` | OTLP request → the span rows `norm` reads and the log rows (same shape as the collector's ClickHouse tables) |
| `receiver.py` | Threaded stdlib HTTP server: `POST /v1/traces`, `/v1/logs`, `/v1/metrics` (dropped), `GET /healthz` |
| `receiver_grpc.py` | OTLP/gRPC `TraceService`, `LogsService`, `MetricsService` (dropped), into the same tracker |
| `ingest.py` | `SessionTracker`: spool the spans, decide a session is over (`session.end` + grace, or idle) |
| `spool.py` | Per-session span JSONL, log records (`.logs`) and `done`/`failed` markers; what restart recovery reads |
| `scheduler.py` | Two thread pools, retries with backoff, follow-up jobs, drain on shutdown |
| `jobs.py`, `analysis.py` | Normalization, MCE and failure-detection jobs |
| `retention.py` | Memory manager: sets the `scope_retention` policy from the settings, protects sessions in use, cleans the spool |
| `pipeline.py`, `daemon.py` | Wiring, recovery, start/stop |
| `cli.py`, `service.py` | `scope-lite` command, launchd/systemd units |

How a session goes from spans to the graph and the analysis jobs: [docs/how-it-works.md](docs/how-it-works.md).

## Reuse, not copy

The logic lives in the libraries the workers use: `norm`, `mce.client.MCEWorkerService`, and
`symbolic_extractor` and `failure_detection` (cognitive failures), `cognition_protocols_worker.{kg,detectors,evaluators,reports}`. Lite does not import `worker_base` or RabbitMQ.
The glue the workers keep in their `BaseWorker` subclasses (the symbolic extraction and its write, the rules run
and the report write of the failure detector, the MCE service setup) is re-implemented in `analysis.py`:
if the workers' glue changes, check it. `data/cognitive_failure_config.yaml` is a copy of
`backend/cognitive_failure_config.yaml`; a test fails if they differ. In Lite its `failures` list only narrows
the reports to those codes (empty: every rule reports).

## Tests

```bash
uv run --package ioc-scope-lite pytest lite
```

They need no Neo4j or model: the graph push and the model are replaced. The replay and receiver tests
check that spans sent over OTLP normalize to the same graph (173 nodes, 572 edges) as the sample
export of `backend/norm/data`.
