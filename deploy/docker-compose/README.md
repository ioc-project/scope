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
| `ingestion` (norm, embedding), `semantic-analysis` (grouping, hierarchical-grouping, analysis, intelligence), `eval` (mce, stateful-eval), `cognitive-failure`, `cognition-protocols` (see below) | `worker-*.yaml` |

Kubernetes-only concerns (ingress, HPA, cert-manager, ExternalSecrets, resource limits) have no
equivalent here.

## Requirements

- Docker with Compose v2.17+ and BuildKit.
- A checkout of the whole repository: the images are built from `../../backend`, `../../ontology`
  and `../../ui`.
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

### Pilot: build the knowledge graph while a session is running

The optional Compose overlay adds a second collector destination for traces and logs. ClickHouse
still receives both signals; the realtime worker also writes recognized telemetry to Neo4j
without waiting for `session.end`. The pilot disables the API cache so Inspect can show updates.

From this directory, use a **separate Compose project** and start only the listed services. Do
not start the session-end trigger, ingestion or analysis workers in this project: the completion
policy is not part of the pilot, and the batch worker must not write to the same graph.

```bash
export LLM_MODEL_NAME=unused EMBEDDING_MODEL_NAME=unused  # required for Compose parsing only
export SCOPE_PORT=18080 OTLP_GRPC_PORT=14317 OTLP_HTTP_PORT=14318
export CLICKHOUSE_HTTP_PORT=18123 CLICKHOUSE_NATIVE_PORT=19000
export NEO4J_HTTP_PORT=17474 NEO4J_BOLT_PORT=17687
docker compose -p scope-rt-pilot -f docker-compose.yml -f docker-compose.realtime.yml \
  up -d --build gateway clickhouse-setup
```

From `examples/currency-demo` in another terminal, run the Observe-instrumented demo but keep
the session open after its agent and tool spans finish:

```bash
OBSERVE_LOGGING_ENABLED=true OTLP_HTTP_ENDPOINT=http://localhost:14318 uv run python - <<'PY'
import os

from main import Observe, run, session_start

Observe.init("currency-demo", api_endpoint=os.environ["OTLP_HTTP_ENDPOINT"])
with session_start():
    print(run(100), flush=True)
    print("Session is open. Check SCOPE Inspect, then press Enter to end it.", flush=True)
    with open("/dev/tty") as terminal:
        terminal.readline()
PY
```

At <http://localhost:18080>, open **Applications → currency-demo → Inspect** before pressing
Enter. After the collector exports its batch, verify that the session and its agent/tool calls
are visible. End the session and verify that the same session updates. This demo sends both
lifecycle log events and completed child spans before session completion. The existing session
list's status is not a readiness indicator; it can say `done` while the session is still open.

To stop the pilot, run `docker compose -p scope-rt-pilot -f docker-compose.yml -f
docker-compose.realtime.yml down` from this directory. Its data volumes are retained.

## Configuration

- `.env`: image tag, LLM settings, credentials, published ports and UI feature flags (see
  `.env.template`).
- `config/mce_config.yaml`, `config/stateful_eval_config.yaml`, `config/cognitive_failure_config.yaml`: the
  worker configs, mirroring `workers.mce.config`, `workers.stateful-eval.config` and
  `workers.cognitive-failure.config` of the chart's `values.yaml`.
- The `cognitive-failure` worker makes a judge-model call for each session. To turn it off, run
  `docker compose stop cognitive-failure` and set `EMBEDDING_OUTPUT_QUEUE` in `.env` without its queue (see
  `.env.template`).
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
