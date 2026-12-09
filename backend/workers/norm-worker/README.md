# norm-worker

Normalization worker that converts telemetry sessions into a Knowledge Graph using [`mas-library-kg`](../../norm/README.md).

Built on the reusable [worker-base](../../worker-base/README.md) framework.

## Pipeline

```
RabbitMQ input queue
        ↓
NormWorker (extends BaseWorker)
        ↓
_fetch_spans()              — direct scope LocalClient.get_session_spans() by session_id
        ↓
_inject_mas_boundaries()    — maps ioa_observe / traceloop attrs → mas.* attrs
        ↓
convert_spans_to_events()   — OTel spans → events list   [mas-library-kg]
        ↓
_patch_events()             — fills prompt, token counts, session I/O gaps
        ↓
normalize_events()          — events → annotated event list with ontology metadata
extract_graph()             — annotated events → (nodes, edges)
        ↓
_patch_kg_nodes()           — injects inputQuery / finalResponse on Session nodes
        ↓
denormalize()               — stamps appId, sessionId, source on every node/edge
        ↓
Neo4j (bolt)
        ↓
RabbitMQ output queues
```

## Dependencies

```
norm-worker
├── mas-library-kg       OTel → events → KG normalization + Neo4j push
├── worker-base          RabbitMQ worker lifecycle and message handling
├── scope-api           LocalClient + DAL helpers (shared API access layer)
├── scope-ontology      TTL files for MAS ontology (optional, preferred)
├── pydantic             Data validation
├── python-dotenv        Environment configuration
├── click                CLI framework
└── aio_pika / pika      RabbitMQ client
```

## Configuration

The CLI loads `.env` from `workers/norm-worker/` directory.

### Environment variables

```env
# ClickHouse
CLICKHOUSE_HOST=localhost
CLICKHOUSE_PORT=8123
CLICKHOUSE_USER=default
CLICKHOUSE_PASSWORD=
CLICKHOUSE_DATABASE=default

# Neo4j
NEO4J_HOST=localhost
NEO4J_PORT=7687
NEO4J_USER=neo4j                      # or NEO4J_USERNAME
NEO4J_PASSWORD=
NEO4J_DB_AGENT=neo4j                  # or NEO4J_DATABASE

# RabbitMQ
RABBITMQ_URL=amqp://guest:guest@localhost/

# Worker tuning (optional)
NORM_INPUT_QUEUE=new_session_in
NORM_OUTPUT_QUEUE=new_session_to_mce,new_session_to_embedding
NORM_FEEDBACK_QUEUE=
NORM_MAX_INFLIGHT_MESSAGES=10
```

## Usage

### Manual harness replay

Use the separate replay command to preview one capture without RabbitMQ or
database access. From `backend/`:

```bash
uv run --package norm-worker norm-worker-replay \
  --capture-id capture-001 --traces /path/to/traces.jsonl --logs /path/to/logs.jsonl
```

Provide either or both inputs. The command accepts JSONEachRow (JSONL), a JSON
array, or a ClickHouse JSON export with a `data` array. Use the same non-sensitive
capture ID when replaying the same export. `--include-content` is only for
approved sanitized captures; the default emits no captured I/O. `--write`
explicitly merges the graph into the configured Neo4j via the Scope DAL, without
override or publishing a session notification. Writes are merge-only, not
retractions or a way to scrub previous content; use a clean database to verify
a sanitized backfill. Malformed input, a capture with no normalizable rows, or a
failed write returns a nonzero status.

Export just the time window and services for one capture from `otel_traces`
and/or `otel_logs` using `FORMAT JSONEachRow`. Retain `Timestamp`, `ServiceName`,
`ResourceAttributes`, `TraceId`, `SpanId`, and the corresponding attribute map
(`SpanAttributes` or `LogAttributes`). For traces also retain `SpanName`,
`ParentSpanId`, `Duration`, `StatusCode`, and event and link columns for evidence
review; for logs retain `EventName` when present. Remove log bodies, user
details, credentials, and captured payloads before sharing. Pseudonymize
correlation IDs consistently across exports; keep empty IDs empty. Metrics
are not replay inputs and are not attributed to calls.

| Capture / signal | Mapped evidence | Not inferred |
| --- | --- | --- |
| Claude Code R01 (`2.1.322`) traces | `claude_code.interaction`, `claude_code.llm_request`, `claude_code.tool`; async subagent ownership uses ancestry and `agent_id`. Tool execution and permission evidence do not create extra calls. | `gen_ai.conversation.id` is not a Claude session key; title generation and prompt suggestions are housekeeping. |
| Claude Code `2.1.322` logs | Accepts bare and `claude_code.`-prefixed names for supported events. Unique native-session `request_id` and `tool_use_id` enrich traced calls. Observed joined USD cost is reported outside the graph. Turn I/O joins use ancestry or a unique scoped `prompt.id`. | Logs alone do not reconstruct Claude turns in this version. Redacted content and tool sizes are not I/O. Housekeeping responses (including away summaries) are not turn output. |
| Codex Desktop R02 (`0.167.0-alpha.4.1`) logs | `conversation.id` plus `turn.id` or a unique scoped trace association; `tool_result` with `call_id` identifies a tool call. | R02 WebSocket requests and SSE completions lack a shared request key. They do not become model calls or attributed usage. Dollar cost is unknown. `/models` polling and startup/filesystem spans are not calls. |
| MUSE (`muse-code`) traces | `turn`, `chat <model>`, and `execute_tool <tool>` spans join by native `session.id` and `turn.id`. A turn with call spans but no `turn` span uses the observed call time window. Model/provider, input/output/cache-read token usage, finish reason, tool name, and span status are mapped when present. | No inferred turn outcome for a derived turn. Session markers and diagnostic pings are not calls. MUSE logs are not mapped. |
| Bridge spans | Exact trace ancestry can establish a bridge-only or end-to-end hop in coverage. Resource `ioc.session.id` is the explicit shared session key. See the [three-harness runbook](../../harness-tap/three-harness-handoff.md) for verified paths and local reproduction. | `a2a.context_id`, `a2a.task_id`, and timestamps are not delegation join keys. |

#### Opt in to conversation content

Content is off by default at both the harness and replay. Use an approved
collector and a scratch session with synthetic messages. These settings go on
the harness process (including the AgentBridge-launched process), not the
SCOPE gateway or Helm chart:

* **Claude Code:** With [enhanced telemetry](https://code.claude.com/docs/en/monitoring-usage)
  enabled and OTLP pointed at the collector, set `OTEL_LOGS_EXPORTER=otlp`,
  `OTEL_LOG_USER_PROMPTS=1`, and `OTEL_LOG_ASSISTANT_RESPONSES=1` before launching
  Claude. Export `claude_code.user_prompt` and `claude_code.assistant_response`
  logs alongside the related traces. The prompt flag can also export system
  prompts in detailed tracing; do not enable it in a sensitive workspace.
* **Codex:** In the effective `CODEX_HOME/config.toml`, set
  `[otel]` → `log_user_prompt = true` and `log_agent_responses = true`.
  Set `exporter = { otlp-http = { endpoint = "http://127.0.0.1:4318/v1/logs", protocol = "binary" } }`
  (adjust the address) alongside your existing trace exporter. The two native
  [log options](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/otel/README.md#agent-response-logs)
  work in Codex CLI 0.172.0; the response event carries final answers, not
  commentary or streaming deltas. Export `codex.user_prompt` and
  `codex.agent_response` alongside the traces. If your version lacks native
  response logging, [harness-tap](../../harness-tap/README.md#trial) can capture
  turn I/O with `--capture-content on`; replay fills missing Codex turn content
  only when the tap turn matches the native turn.
* **MUSE:** If your external `muse_otel_hook.py` supports content capture,
  add `"capture_content": true` to its existing configuration (typically
  `~/.local/share/muse-otel/config.json`, or `~/.config/muse-otel/config.json`
  when there is no colocated config). The hook emits `gen_ai.input.messages`
  and `gen_ai.output.messages` on the `turn` span from `UserPromptSubmit` and
  `Stop`, not from model history or tool payloads. It temporarily stores the
  prompt in a private turn marker until the turn ends. SCOPE does not ship
  this hook; older hooks that emit only metadata cannot capture messages.
  Retain the two attributes when exporting approved content-bearing traces.

Then preview a fresh export with `norm-worker-replay ... --include-content`
and verify the expected synthetic text on the turn's `hasInitialState` and
`hasFinalState` nodes. Add `--write` only if approved to store the preview in
Neo4j. An older capture with missing or redacted messages cannot be recovered
by enabling replay content.

#### Capturing MUSE telemetry

Start a fresh session in a scratch directory with the MUSE OTLP export enabled.
For example, prompt MUSE to create a small CSV with synthetic data, write a script
that summarizes it, and actually run the script. Have it run one check that
fails against a deliberately incorrect expectation, then correct the check and
rerun it. Ask a follow-up in the same session and exit normally. This exercises
multiple turns, model calls, file tools, and shell tool outcomes without needing
real data. A prompt alone cannot turn on additional instrumentation.

Export the run from the ClickHouse database that receives MUSE's OTLP spans.
Replace the time bounds with the run's UTC window. This query retains
correlation and execution metadata while excluding prompt and tool payloads:

```sql
SELECT Timestamp, TraceId, SpanId, ParentSpanId, SpanName, ServiceName,
       ScopeName, Duration, StatusCode,
       mapFilter((k, v) -> k IN ('service.name', 'surface', 'ioc.agent.id',
                                 'ioc.session.id'), ResourceAttributes) AS ResourceAttributes,
       mapFilter((k, v) -> k IN (
           'session.id', 'turn.id', 'ioc.agent.id', 'muse.model', 'muse.turn.outcome',
           'muse.llm.status', 'muse.llm.attempt', 'muse.tool.status',
           'gen_ai.operation.name', 'gen_ai.request.model', 'gen_ai.provider.name',
           'gen_ai.response.id', 'gen_ai.response.finish_reasons',
           'gen_ai.usage.input_tokens', 'gen_ai.usage.output_tokens',
           'gen_ai.usage.cache_read.input_tokens', 'gen_ai.usage.reasoning.output_tokens',
           'gen_ai.tool.name', 'gen_ai.tool.call.id'
       ), SpanAttributes) AS SpanAttributes
FROM scope.otel_traces
WHERE ServiceName = 'muse-code'
  AND Timestamp >= toDateTime64('2026-01-01 10:00:00', 9, 'UTC')
  AND Timestamp <  toDateTime64('2026-01-01 10:10:00', 9, 'UTC')
ORDER BY Timestamp, TraceId, SpanId
FORMAT JSONEachRow
```

For cross-harness verification, run an actual delegation over your configured
bridge and export both sides and the bridge spans for the same window. Retain
propagated trace IDs, parent span IDs, and any resource `ioc.session.id`.
The [MUSE receiver profile](../../harness-tap/README.md#muse-receiver-for-agentbridge)
forwards the bridge's incoming W3C `TRACEPARENT` as `MUSE_OTEL_TRACEPARENT`
in the trace-aware hook's per-run command. This keeps
it separate from the trace context MUSE generates for its own hooks. The MUSE
`turn` span is then a child of the bridge receive span; without the explicit
override, standalone turns remain roots.
For content-level analysis, an approved synthetic-only capture needs the
exporter to emit `gen_ai.input.messages`, `gen_ai.output.messages`,
`gen_ai.tool.call.arguments`, and `gen_ai.tool.call.result`; those fields are
not present in the metadata-only query or recovered from absent telemetry.

The test fixtures are synthetic ClickHouse rows based on the R01/R02 inventory,
not the original capture. Live harness ingestion and automatic backfill are
outside this replay path.

### Worker mode (RabbitMQ)

```bash
uv run --package norm-worker norm-worker-cli

# Custom queues
uv run --package norm-worker norm-worker-cli \
  --rabbitmq-url amqp://user:pass@rabbitmq:5672/ \
  --input-queue my_input \
  --output-queue queue1 \
  --output-queue queue2 \
  --max-inflight-messages 16
```

### Run-once mode (no RabbitMQ, process a single message)

```bash
# Normalize and push to Neo4j
uv run --package norm-worker norm-worker-cli \
  --run-once \
  --input input.json \
  --output /tmp/output.json

# Dump the KG to a file instead of pushing to Neo4j
uv run --package norm-worker norm-worker-cli \
  --run-once \
  --input input.json \
  --output /tmp/output.json \
  --kg-output /tmp/kg.json

# Dump the KG to a file AND push to Neo4j
uv run --package norm-worker norm-worker-cli \
  --run-once \
  --input input.json \
  --output /tmp/output.json \
  --kg-dump /tmp/kg.json
```

### Smoke test

```bash
uv run --package norm-worker norm-worker-cli --test
# → I'm Alive
```

### Input / output message format

**`input.json`**
```json
{ "session_id": "e9815583-76e1-479b-9098-ba0c3f066bc8" }
```

**`output.json`** (written by the worker on success)
```json
{ "session_id": "e9815583-76e1-479b-9098-ba0c3f066bc8" }
```

## CLI reference

| Option | Default | Description |
|---|---|---|
| `--rabbitmq-url` | `$RABBITMQ_URL` | RabbitMQ connection URL |
| `--input-queue` | `new_session_in` | Input queue name |
| `--output-queue` | mce + embedding queues | Output queue(s), repeatable |
| `--feedback-queue` | — | Optional feedback queue |
| `--max-sessions` | `-1` (unlimited) | Stop after N sessions |
| `--max-inflight-messages` | `10` | Max concurrent sessions |
| `--debug` | `False` | Verbose logging + `/tmp/` file dumps |
| `--override` | `False` | Delete existing Neo4j data before pushing |
| `--run-once` | `False` | Single-message mode (requires `--input` + `--output`) |
| `--input` | — | Input JSON file path (run-once) |
| `--output` | — | Output JSON file path (run-once) |
| `--kg-output` | — | Dump KG as JSON to this path, skip Neo4j |
| `--kg-dump` | — | Dump KG as JSON to this path and push to Neo4j |
| `--test` | `False` | Print `I'm Alive` and exit |

## Debug output

When `--debug` is set the worker writes to `/tmp/`:

| File | Contents |
|---|---|
| `norm_worker_events_<session_id>.jsonl` | Events after `_patch_events()` |
| `norm_worker_kg_<session_id>.json` | KG before Neo4j push (when no `--kg-dump`) |

## File structure

```
norm-worker/
├── pyproject.toml
├── README.md
├── input.json                          # example input for --run-once
└── src/norm_worker/
    ├── worker.py                       # NormWorker class (extends BaseWorker)
    ├── cli.py                          # CLI entry point
    ├── queues.py                       # Queue name constants
    └── wrapper/
        ├── __init__.py
        └── norm_wrapper.py         # MasLabWrapper — full normalization pipeline
```

## Key components

| Component | File | Responsibility |
|---|---|---|
| `NormWorker` | `worker.py` | Extends `BaseWorker`, dispatches to `MasLabWrapper` |
| `MasLabWrapper` | `wrapper/norm_wrapper.py` | Fetches spans, normalizes, pushes to Neo4j |
| `cli` | `cli.py` | Canonical CLI entrypoint used by `norm-worker-cli` |
| `mas-library-kg` | `../../norm/` | OTel → events → KG pipeline + Neo4j push |

## Default queue names

| Queue | Name |
|---|---|
| Input | `new_session_in` |
| Output → MCE worker | `new_session_to_mce` |
| Output → Embedding worker | `new_session_to_embedding` |
