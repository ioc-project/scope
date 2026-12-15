# SCOPE API

Unified DB access layer across SCOPE. It consolidates the fragmented data access patterns currently spread across scope-backend, DAL, and workflow components into one single library and provides an optional REST API, for use by the downstream components.

## Tech stack

- **Python 3.13+**
- **SQLAlchemy** — ORM / database toolkit (SQLite & ClickHouse backends)
- **clickhouse-connect** — native ClickHouse driver
- **FastAPI** + **Uvicorn** — async HTTP server

## Quick start

```bash
# 1. Create a virtual environment & install dependencies
uv venv
source .venv/bin/activate
uv sync
```

# 2. Run the server
```bash
export CLICKHOUSE_HOST=localhost
export CLICKHOUSE_PORT=8123
export CLICKHOUSE_USERNAME=scopeclickhouseuser
export CLICKHOUSE_PASSWORD=scopeclickhousepassword
export CLICKHOUSE_DATABASE=scope
uv run dev
```

The API will be available at **http://127.0.0.1:8000**.

OpenAPI specification docs are available at **http://127.0.0.1:8000/docs**.

## Applications overview

`GET /api/v1/ui/applications-overview` returns the same applications and existing fields as
`GET /api/v1/ui/applications`, plus:

- `detections` and `risks`: respectively `totalFatal` and `totalMinor` from the stateful-evaluation
  application totals. Applications without stateful evaluations have zero counts.
- `healthScore`: the rounded mean of quality, performance and cognitive health (0–100).
  Quality averages the per-metric means from the metrics summary and multiplies by 100. Performance averages
  `1 - LLMErrorRate`, `1 - ToolErrorRate`, `WorkflowEfficiency` and `1 / (1 + CyclesCount)`,
  each using its metric's mean value, then multiplies by 100. Cognitive health subtracts the mean
  session failure weight from 1, then multiplies by 100; the highest-confidence failure in each session
  supplies its weight (`low`: 1/3, `medium`: 2/3, `high`: 1; no failures: 0).
  The three category scores are rounded before their mean, matching the Lite UI gauges.
  An empty quality/performance category or no cognitive sessions scores zero.

The endpoint accepts optional `start_time` and `end_time` (epoch seconds), `limit` (default 50)
and `offset` (default 0). Application selection, stateful totals and cognitive sessions use the
requested range; quality/performance use the same all-time data as the existing summary endpoint.
It reads Neo4j directly through the existing clients and uses the configured Redis cache; no
per-application summary requests from the browser are needed. The existing applications endpoint
is unchanged.

## Session summaries

`GET /api/v1/applications/{application_id}/sessions-summary` returns an unwrapped list of all
matching sessions for the UI's Quality, Performance and failure-pattern impacted-session tables.
Each item has `sessionId`, `timestamp` (epoch seconds as a string), `cost` (USD),
`agents`, `llms`, `tokens`, `duration` (milliseconds) and `cognitionProtocols`.
It does not load or return stateful evaluations, session metrics or aggregate success/error rates.

Optional `start_time` and `end_time` are inclusive epoch-second bounds; omitted bounds are
unbounded. Optional `failure_code` selects only sessions with that taxonomy code in their
`CognitiveFailureReport` data (for example `IR-1`), using the same recognized confidence levels
as the cognitive-health view. No pagination or arbitrary session limit is applied.

Protocol statuses come from the latest session `CognitionProtocolReport`, with execution-report
evidence used when a protocol has no status entry. Protocol names use the `L9-` prefix; a session
with no protocol reports has an empty list. Results are ordered newest first, then by session ID,
and cached separately for each application, range and failure code.

The legacy `sessions_with_stateful_eval` endpoint is unchanged.

## Cognitive health metrics

- `GET /api/v1/metrics/applications/{application_id}/cognitive-health` returns
  `applicationName`, integer `score` (0–100), and `description` for the application overview arc.
- `GET /api/v1/metrics/applications/{application_id}/cognitive-health/details` additionally returns
  `status`, `detectedFailurePatterns`, `totalFailurePatterns` (19 on the map), and `failurePatterns`.

Both use optional inclusive `start_time` / `end_time` epoch-second bounds, with omitted bounds
unbounded. They query session `CognitiveFailureReport` data, not stateful-evaluation scores.
Each session contributes only its highest-confidence failure weight (`low`: 1/3, `medium`: 2/3,
`high`: 1; healthy: 0). The score is `round(100 * (1 - mean_weight))`, with halves rounded upward.
An empty period returns score 0, status `No data` and no patterns; a nonempty healthy period scores 100.
Status thresholds are Healthy >=80, Fair >=60, Weak >=40 and Critical below 40.
Applications overview uses this same cognitive-health source in its three-score average.

Patterns are deduplicated by code per session. `totalAlerts` and `impactedSessionCount` count
impacted sessions, not repeated reports within a session. The highest-confidence report supplies
`confidence` and `whyItHappened`, with the newest session winning a confidence tie.
`agentsInvolved` retains the UI's locus convention: 1 for individual, 2 for dyadic, and the maximum
distinct-agent count of impacted sessions (at least 2) for collective patterns.
Patterns sort by confidence, then impacted-session count (both descending), then code.

Static titles, summaries, levels and categories stay in the UI taxonomy. Existing protocol guidance
is returned in the required `protocolResponse` object. When no guidance is configured,
`protocol: "NONE"` explicitly marks its absence; the UI hides that guidance card rather than
inventing a mitigation. Unknown reported codes remain visible with the UI's existing taxonomy fallback.
Summary and details responses are cached separately by application and range.

## Protocol impact

`GET /api/v1/metrics/applications/{application_id}/protocol-impact` supplies the Protocol Impact
cards on Application details. It returns `applicationName` and `metrics`; each metric has `id`,
`protocol`, `name`, `value` (0–100), and optional nullable `description`, without session counts.

The endpoint reuses the existing protocol-impact calculation over Neo4j
`CognitionProtocolExecutionReport` metric results: ACCORD Glossary Uptake / Glossary Influence
and CONCORD Mean Satisfaction / Score Fairness. A session contributes once per metric.
Values are the per-session mean multiplied by 100, rounded to one decimal place; boolean results
count as 0 or 1. Metrics without numeric results are omitted. An application or period with no
protocol metric data returns `metrics: []`, not fabricated zero-valued cards.

Optional `start_time` / `end_time` are inclusive epoch-second bounds; omitted bounds are unbounded,
and an inverted range returns HTTP 422. Responses are cached by application and bounds under a
separate metrics cache key. The legacy `GET /api/v1/applications/{application_id}/protocol-impact`
route, its time defaults and its additional per-metric `sessions` field remain unchanged.

## Cognition Fabric endpoints

`SCOPE_ENABLE_COGNITION_FABRIC_ENDPOINTS` is read at startup and defaults to `false`.
When disabled, the following routes are not registered or included in OpenAPI,
and startup does not initialize the Cognition Store database.

When enabled, `/api/v1/realtime` reads normalized events from ClickHouse by
session ID, span ID, or event ID. It also provides
`GET /api/v1/realtime/sessions/{session_id}/application-ids`: pass the `session.id`
from an event to get a sorted JSON array of distinct, non-empty `application_id`
values from `otel_traces` (for example, `["app-a", "app-b"]`). If no matching
traces have an application ID, the endpoint returns `200 OK` with `[]`.

`/api/v1/cognition-store` provides item,
subscription, and finding operations backed by Postgres. Set `POSTGRES_URL`
(or `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`,
and `POSTGRES_DB`) to a database where the app can initialize its tables.

To run locally from `backend/api`:

```bash
SCOPE_ENABLE_COGNITION_FABRIC_ENDPOINTS=true SCOPE_API_PORT=8081 \
  uv run --locked --package ioc-scope-api --extra cognition-fabric dev
```

The [Cognition Fabric Compose stack](../../integrations/cognition-fabric)
enables these endpoints on port `8081`. See the [Python client guide](clients/README.md)
for generated client and CLI usage.

## Running tests

```bash
# Recreate a dedicated test environment from the project metadata
uv venv .venv_tests
source .venv_tests/bin/activate
uv sync --active --dev

# Run the test suites
python -m pytest tests/ -v
```

The `uv sync --active --dev` step installs both the main project dependencies
and the test-only dependencies declared in `pyproject.toml`, including vendored
wheel dependencies such as `mce-core`, `mce-provider-native`, and
`mce-provider-sdk`.

No additional `uv pip install` commands are required for metric compute in local
dev or CI when syncing with `--group dev`.

### Vendored wheel maintenance (important for Docker builds)

The API image build uses Docker `context: api`, so `uv.lock` cannot contain
sources outside that directory (for example `../mce/...`). Keep
`[tool.uv.sources]` and `api/uv.lock` pointing to `api/vendor/*.whl` paths.

When updating `mce-core` or MCE providers:

```bash
# From repo root
uv build mce/mce-core
uv build mce/mce-provider-native
uv build mce/mce-provider-sdk

cp mce/dist/mce_core-2.0.0rc1-py3-none-any.whl api/vendor/
cp mce/dist/mce_provider_native-0.1.0-py3-none-any.whl api/vendor/
cp mce/dist/mce_provider_sdk-0.1.0-py3-none-any.whl api/vendor/

uv lock --project ./api
```

## Docker

### Build the image

```bash
docker build -t scope-api -f Dockerfile .
```

or use `docker compose` to build as part of the full stack:

```bash
docker compose -f deploy/docker-compose.yml --build scope-api
```

### Run the container standalone

```bash
docker run --rm -p 8000:8000 \
  -e CLICKHOUSE_HOST=host.docker.internal \
  -e CLICKHOUSE_PORT=8123 \
  -e CLICKHOUSE_USERNAME=scopeclickhouseuser \
  -e CLICKHOUSE_PASSWORD=scopeclickhousepassword \
  -e CLICKHOUSE_DATABASE=default \
  scope-api
```
The init script ([data/clickhouse/otel_traces.sql](data/clickhouse/otel_traces.sql)) runs automatically on first startup, creating the `scope` database.

| Service | URL |
|---------|-----|
| SCOPE API | `http://localhost:8000` |
| ClickHouse HTTP | `http://localhost:8123` |
| ClickHouse TCP | `localhost:9000` |

## Test HTTP REST API

```bash
make test-rest-api
```

## Using as a Python library

Besides running as a REST server, `scope-api` can be imported directly into any Python project as a library.

### Quick example

```python
from scope import LocalClient

with LocalClient() as client:
    apps     = client.get_application_names()
    sessions = client.get_sessions(app_name="my-app", limit=10)
```

### Specifying database credentials

`LocalClient` accepts an optional `db` argument — a **Connector** instance that
you configure with explicit credentials. When `db` is omitted, the backend is
chosen automatically through the `SCOPE_LOCAL` environment variable (see
[Environment-variable mode](#environment-variable-mode) below).

#### Option A — ClickHouse (via `clickhouse-connect`)

```python
from scope import LocalClient
from scope.connectors.clickhouse import ClickHouseConnector

db = ClickHouseConnector(
    host="clickhouse.example.com",
    port=8123,
    username="scope_user",
    password="s3cret",
    database="scope",
)

with LocalClient(db=db) as client:
    apps = client.get_applications()
```

#### Option B —  PostgreSQL (via SQLAlchemy)

```python
from scope import LocalClient
from scope.connectors.sqlalchemy import SQLAlchemyConnector

# PostgreSQL
db = SQLAlchemyConnector(url="postgresql://user:pass@host:5432/scope")

with LocalClient(db=db) as client:
    sessions = client.list_sessions(limit=20)
```

#### Option C — Neo4j (for KG, metrics, and concepts operations)

KG, metrics, and concepts methods require a Neo4j-backed connector:

```python
from scope import LocalClient
from scope.connectors.neo4j import Neo4JConnector

db = Neo4JConnector(
    host="neo4j.example.com",
    port=7687,
    username="neo4j",
    password="s3cret",
    database="neo4j",
)

with LocalClient(db=db) as client:
    state  = client.get_state_by_session_id("session-abc")
    metrics = client.get_session_metrics("session-abc", hops=2)
    concepts = client.get_app_concepts("my-app")
```

#### Environment-variable mode

When you create `LocalClient()` **without** a `db` argument, the backend is
selected by the `SCOPE_LOCAL` environment variable:

| `SCOPE_LOCAL`             | Backend    | Credentials read from             |
|----------------------------|------------|-----------------------------------|
| `true` / `1` / `yes` *(default)* | SQLite     | Uses `scope.db` in the working directory |
| Any other value            | ClickHouse | `CLICKHOUSE_HOST`, `CLICKHOUSE_PORT`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_DATABASE` |

Neo4j settings (used by the REST server's dependency injection) are read from:

| Variable           | Default     |
|--------------------|-------------|
| `NEO4J_HOST`       | `localhost` |
| `NEO4J_PORT`       | `7687`      |
| `NEO4J_USERNAME`   | `neo4j`     |
| `NEO4J_PASSWORD`   | *(empty)*   |
| `NEO4J_DATABASE`   | `neo4j`     |

Example:

```bash
export SCOPE_LOCAL=false
export CLICKHOUSE_HOST=clickhouse.example.com
export CLICKHOUSE_PORT=8123
export CLICKHOUSE_USERNAME=scope_user
export CLICKHOUSE_PASSWORD=s3cret
export CLICKHOUSE_DATABASE=scope
```

```python
from scope import LocalClient

# Automatically connects to the ClickHouse instance above
client = LocalClient()
```

### Available client methods

| Domain | Method | Description |
|--------|--------|-------------|
| **Applications** | `get_application_names(...)` | List known application IDs |
| | `get_applications(...)` | Applications with agents, LLMs, cost, perf |
| | `get_application_details(...)` | Application-level monitoring data |
| | `get_application_agents(...)` | Per-agent monitoring for an app |
| **Sessions** | `get_sessions(...)` | Session/trace summaries |
| | `list_sessions(...)` | Flat session listing |
| | `get_session_agents(...)` | Agents within a session |
| | `get_session_agent_details(...)` | Detailed agent info in a session |
| | `_get_session_timeline(...)` | Waterfall span tree |
| | `get_session_spans(...)` | Span attributes for session(s) |
| **Spans** | `get_spans(...)` | Single span details |
| **KG** | `get_state_by_session_id(...)` | Session state from knowledge graph |
| | `get_embedding_by_session_id(...)` | Embedding vector for a session |
| | `get_neighbors(...)` | Similar sessions by embedding distance |
| **Metrics** | `get_session_metrics(...)` | KG metrics for a session |
| | `get_span_metrics(...)` | KG metrics for a span |
| **Concepts** | `get_app_concepts(...)` | Neurosymbolic concepts for an app |
| | `get_span_concepts(...)` | Concepts scoped to a specific span |

### Type hints & return types

All methods return **Pydantic models** (e.g. `TracesResponse`,
`ApplicationsResponse`, `SpanDetailsResponse`) defined in
`scope.models.otel_traces`. Results are fully typed and serializable:

```python
from scope import LocalClient

with LocalClient() as client:
    resp = client.get_applications()
    for app in resp.applications:
        print(app.applicationName, app.cost)

    # Serialize to dict / JSON
    print(resp.model_dump_json(indent=2))
```

For dependency injection or testing, type-hint against the abstract base class:

```python
from scope import SCOPEAPIClient, LocalClient

def analyze(client: SCOPEAPIClient):
    ...

analyze(LocalClient())
```


