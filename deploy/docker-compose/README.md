# SCOPE on Docker Compose

Runs the whole SCOPE stack on one machine, with the same components as the
[`k8s/charts/scope`](../k8s/charts/scope) umbrella chart.

| Compose service | Chart equivalent |
|---|---|
| `gateway` | `gateway` (nginx, routes `/gql` and `/api/*` to the API, the rest to the UI) |
| `ui`, `api`, `redis` | `scope-ui`, `scope-api` subcharts and the API cache |
| `otel-collector` | `opentelemetry-collector` subchart + `otel-collector-configmap.yaml` |
| `clickhouse`, `clickhouse-setup` | `clickhouse.yaml`, `clickhouse-init-job.yaml` |
| `session-end-trigger` | `session-end-trigger.yaml` |
| `rabbitmq`, `neo4j` | `rabbitmq.yaml`, `neo4j` subchart |
| `ingestion` (norm, embedding, symbolic-extractor), `semantic-analysis` (grouping, hierarchical-grouping, analysis, intelligence), `eval` (mce, stateful-eval), `failure-detection`, `cognition-protocols` (see below) | `worker-*.yaml` |

Kubernetes-only concerns (ingress, HPA, cert-manager, ExternalSecrets, resource limits) have no
equivalent here.

## Requirements

- Docker with Compose v2.17+ and BuildKit.
- A checkout of the whole repository: the images are built from `../../backend`, `../../ontology`
  `../../ui` and `../../lite-ui`.
- Memory: give Docker at least 6 GB. The whole stack uses about 4.5 GB once a few dozen sessions are processed, and
  Neo4j and ClickHouse grow with the data.
- An OpenAI-compatible LLM endpoint and a text-embedding model.

## Run

```bash
cd deploy/docker-compose
cp .env.template .env      # set LLM_MODEL_NAME, EMBEDDING_MODEL_NAME, LLM_GATEWAY_* and the passwords
docker compose up -d --build
```

`--build` builds the images from this checkout. Without it Compose pulls
`ghcr.io/ioc-project/container-images/scope-*:${SCOPE_VERSION}`, so those tags must exist in the
registry (override `SCOPE_IMAGE_REGISTRY` / `SCOPE_VERSION` / `SCOPE_UI_VERSION` in `.env` otherwise;
`SCOPE_UI_VERSION` sets the `scope-ui` tag).

### Full or lite UI

Two UIs can sit behind the gateway, chosen with a Compose profile: the full UI (`ui`, profile `full`, built from
`../../ui`) and the lite UI (`ui-lite`, profile `lite`, built from `../../lite-ui`). `.env.template` sets
`COMPOSE_PROFILES=full`, so a plain `docker compose up -d` runs the full UI. For the lite one:

```bash
docker compose rm -sf ui                     # only if the full UI is running: both would answer to the name `ui`
docker compose --profile lite up -d --build
```

`--profile` replaces `COMPOSE_PROFILES` for that command; set `COMPOSE_PROFILES=lite` in `.env` to make it the
default. Without either, no UI starts. The lite UI is a separate image (`scope-lite-ui`, tag `SCOPE_LITE_UI_VERSION`)
with its own feature flags (`LITE_FF_*`, the OSS defaults). Both are reached on the same address, and the rest of the
stack is shared. After switching the UI, restart the gateway (`docker compose restart gateway`): it resolves the UI's
address at startup.

| What | Where |
|---|---|
| UI and API | http://localhost:8080 (`SCOPE_PORT`) |
| OTLP ingestion | `localhost:4317` (gRPC), `localhost:4318` (HTTP) |
| RabbitMQ management | http://localhost:15672 |
| Neo4j browser | http://localhost:7474 |

Only the gateway and the OTLP ports listen on all interfaces; RabbitMQ, Neo4j and ClickHouse
(HTTP `8123`, native `9000`) are bound to `127.0.0.1` (change the host ports in `.env` if they
clash). You can also use `docker compose exec clickhouse clickhouse-client`.

The Compose project is named `scope-compose` so it does not collide with the `scope` project of
`backend/docker-compose.yml`. Both publish the same infrastructure ports by default, so stop one before
starting the other or change the ports in `.env`.

Point your instrumented application at the collector, for example
`OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318`. When a session ends, the `session-end-trigger`
publishes it to the `norm` worker (in the `ingestion` service) and the pipeline takes over.

## Configuration

- `.env`: image tag, LLM settings, credentials, published ports and UI feature flags (see
  `.env.template`).
- `config/mce_config.yaml`, `config/stateful_eval_config.yaml`: the worker configs, mirroring
  `workers.mce.config` and `workers.stateful-eval.config` of the chart's `values.yaml`.
- Cognitive failures are detected in two steps: norm feeds the `symbolic-extractor` worker (in the `ingestion`
  service), which reads the session from the knowledge graph, extracts its symbolic state (claims, facts, goals,
  tasks, constraints) with an LLM and writes it back, and feeds the `failure-detection` service, which runs
  deterministic rules over that state and writes the `CognitiveFailureReport`s (no model call). To turn them off,
  run `docker compose stop failure-detection`, set `INGESTION_WORKERS=norm,embedding` and set `NORM_OUTPUT_QUEUE` in
  `.env` to `new_session_to_mce,new_session_to_emb` (see `.env.template`). The metrics (`mce`) run after the
  symbolic extractor, which feeds them, so that they read the goal and the answer claims it extracted.
- Queue names and worker tuning (inflight messages, grouping distances, trigger intervals) are set
  in `docker-compose.yml` with the chart's default values. The `ingestion`, `semantic-analysis` and `eval`
  services each run several workers in one process, so a worker's settings carry its prefix
  (`NORM_MAX_INFLIGHT_MESSAGES`, `HIERARCHICAL_GROUPING_PERIODIC_TRIGGER_INTERVAL_SECONDS`, ...) and
  `ANALYSIS_ARGS` adds command line options to one of them. `INGESTION_WORKERS`, `SEMANTIC_ANALYSIS_WORKERS` and
  `EVAL_WORKERS` run only some of a service's workers: `EVAL_WORKERS=mce` leaves out the stateful evaluation.
- `scripts/` holds the two shell scripts that the chart inlines in its Job and Deployment; keep
  them in sync with the chart when it changes.

### Cognition protocols worker

The `cognition-protocols` worker detects which Cognition protocols (ACCORD, CONCORD) a session used, and
evaluates the ones it used. It is part of the stack by default.

To run the stack without it, stop the service (`docker compose stop cognition-protocols`), and set
`EMBEDDING_OUTPUT_QUEUE` in `.env` without `new_session_to_cognition_protocols` (see `.env.template`).

Data lives in the named volumes `clickhouse-data`, `rabbitmq-data`, `neo4j-data` and `neo4j-logs`.
`docker compose down -v` deletes it.
