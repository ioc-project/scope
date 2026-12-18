# SCOPE — Tutorial: SCOPE Lite

<p class="eyebrow">One daemon on your machine instead of the Docker or Kubernetes stack</p>

## What it is

SCOPE Lite runs the normalization, metric (MCE), cognitive-failure and cognition-protocols workers as threads of **one
host process**. It receives OpenTelemetry spans itself, so it replaces the OTel collector, ClickHouse,
RabbitMQ and the session-end trigger of the full deployment. The only service it needs is **Neo4j**,
which holds the knowledge graph.

```
your app ──OTLP/HTTP :4318 or gRPC :4317──► scope-lite ──► Neo4j
                              ├─ spool (per-session JSONL on disk)
                              ├─ normalize ─► MCE metrics
                              ├─ normalize ─► cognitive failures
                              └─ normalize ─► cognition protocols

your browser ──HTTP :8088──► scope-lite (SCOPE API + Lite UI) ──► Neo4j
```

Use it to try SCOPE on a laptop or to analyse a handful of agent runs. It is not a substitute for the
full deployment when you need the embedding, grouping, anomaly or intelligence workers: it does not
run them.

## Install and start

SCOPE Lite is the `ioc-scope-lite` package of the backend workspace.

```bash
cd backend
uv sync --package ioc-scope-lite
uv run scope-lite init        # creates ~/.scope-lite with a .env template and the failures config
```

Edit `~/.scope-lite/.env`: the Neo4j credentials and, for LLM metrics and failure detection, a model
(`OPENAI_API_KEY`, `LLM_MODEL_NAME`, `LLM_BASE_MODEL_URL_MCE`). Then start Neo4j (see
[Neo4j without Docker](#neo4j-without-docker); with Docker:
`docker run -p 7687:7687 -e NEO4J_AUTH=neo4j/<password> neo4j`) and the daemon:

```bash
uv run scope-lite run
uv run scope-lite status      # from another terminal
```

To keep it running in the background, install it as a user service (a launchd agent on macOS, a
systemd user unit on Linux):

```bash
uv run scope-lite install-service --start
uv run scope-lite uninstall-service
```

The unit files hold no credentials: the daemon reads `~/.scope-lite/.env` itself.

## Neo4j without Docker

Lite only needs a Bolt endpoint (`bolt://localhost:7687`) and credentials; Community Edition is
enough. Set the same password in `NEO4J_PASSWORD` in `~/.scope-lite/.env`.

**Homebrew (macOS)**

```bash
brew install neo4j
neo4j-admin dbms set-initial-password '<password>'   # before the first start
brew services start neo4j                            # or `neo4j console` in the foreground
```

**Tarball (any OS, no root)**: download Community Edition from the
[Neo4j download center](https://neo4j.com/download-center/), unpack it, and with a JDK 21 on the path:

```bash
bin/neo4j-admin dbms set-initial-password '<password>'
bin/neo4j console             # or `bin/neo4j start` to run in the background
```

**Linux packages**: Neo4j publishes apt and yum repositories; the package installs a
`neo4j` systemd service that starts at boot.

**Hosted**: an AuraDB instance works if you set `NEO4J_URI` to its `neo4j+s://` address. Spans and
their content then leave your machine.

Neo4j's JVM uses more memory than the daemon. On a laptop, lower it in `conf/neo4j.conf`, for
example `server.memory.heap.max_size=512m` and `server.memory.pagecache.size=512m`.

The server editions above are the same software as the Docker image; the Docker image is the one
this page was tested against.

## Send traces

Instrument the application as described in [Instrument your app](instrument-your-app.md) and point
the SDK at the daemon:

```bash
OTLP_HTTP_ENDPOINT=http://localhost:4318 uv run main.py 100
```

The receiver accepts OTLP/HTTP on port 4318 (`POST /v1/traces`, `/v1/logs`, `/v1/metrics`; protobuf or
JSON, gzip allowed) and OTLP/gRPC on port 4317, like the collector of the full deployment, so an
application's endpoint does not change.

- **Traces** are what SCOPE analyses. A session is normalized a few seconds after its `session.end`
  span, or after `SCOPE_LITE_IDLE_TIMEOUT_SECONDS` of silence for an application that never ends it.
- **Logs** are stored with the spans of their session, in `~/.scope-lite/spool/<session>.logs`. They
  matter for [coding harnesses](#coding-harnesses), whose logs enrich the graph; for an application
  instrumented with the SDK they are kept but not used. The session of a record is the first of
  `SCOPE_LITE_LOG_SESSION_KEYS` set on the record or on its resource (`session.id`, then
  `conversation.id`), with the same `<app>_` prefix rule as spans. Spans use the same keys. A record
  without one takes the session of its trace, when another record of that trace has one; otherwise it
  is dropped and counted in `scope-lite status`. A log never opens or closes a session.
- **Metrics** are accepted and discarded, so that an exporter configured for all three signals does not
  report errors.

Verify as for
any SCOPE deployment: the session appears in the [dashboard](#dashboard), and `scope-lite status`
counts it under `done`.

## Dashboard

`scope-lite run` also serves the SCOPE API (the one of the full deployment, on the same Neo4j) and the
[Lite UI](https://github.com/ioc-project/scope/tree/main/lite-ui) from **one port**, by default
<http://127.0.0.1:8088>: applications, their sessions, quality and performance metrics, cognitive
failures, the cognition protocols and the knowledge graph of a session. The address is logged at start
and shown by `scope-lite status`.

The page is the *built* app, which is not part of the Python package. From a checkout of the repository:

```bash
cd lite-ui
corepack enable
yarn install --immutable
yarn build        # writes lite-ui/dist, which the daemon finds on its own
```

A released wheel carries the dashboard already (built by the `lite-v*` release workflow, which runs
`backend/lite/scripts/bundle_ui.sh`); only a checkout or a `git+https` install needs the build above.
Without a build the daemon logs how to make one and serves the API alone (`/api/v1`). Point
`SCOPE_LITE_UI_DIR` at a `dist` folder kept elsewhere. If the port is taken the daemon keeps running
without the dashboard and says so; change `SCOPE_LITE_UI_PORT`, or turn the dashboard off with
`SCOPE_LITE_UI=off`.

- **No ClickHouse, no Redis.** The routes the Lite UI calls read the graph. `GET /api/v1/sessions/`
  lists normalized sessions from Neo4j, newest first, with optional time bounds on their start time.
  The routes of the full dashboard that read spans from ClickHouse (`ui/info`, `spans`) answer with an
  error here, and the responses are not cached. The topology of an application is the structure of the
  knowledge graph (its agents and how they call each other), not the graph the application declared in
  its spans.
- **Local only.** The server listens on `127.0.0.1`, and the API refuses browsers on other origins
  (the page is served from the API's own address). A prompt and a reply are in the graph when you turn
  harness content on, so do not expose the port. To develop the UI against it (`yarn dev`, port 3000), allow
  that origin with `SCOPE_LITE_UI_ORIGINS=http://localhost:3000` and set `VITE_REST_API_URL=http://127.0.0.1:8088/api/v1`.

## Coding harnesses

Claude Code and Codex CLI export their own telemetry, and SCOPE Lite turns it into the same graph
(agent calls, model calls, tool calls, states and transitions) without any instrumentation, with
the harness normalization of `norm` (the one behind `norm-worker-replay`). MUSE traces and the
spans of [harness-tap](https://github.com/ioc-project/scope/tree/main/backend/harness-tap) are
recognized too. Point the harness at the daemon:

```bash
# Claude Code
export CLAUDE_CODE_ENABLE_TELEMETRY=1 CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1
export CLAUDE_CODE_PROPAGATE_TRACEPARENT=1   # lets a harness that Claude launches join its session
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_TRACES_EXPORTER=otlp OTEL_LOGS_EXPORTER=otlp
```

```toml
# Codex CLI: ~/.codex/config.toml
[otel]
exporter = { otlp-http = { endpoint = "http://127.0.0.1:4318/v1/logs", protocol = "binary" } }
trace_exporter = { otlp-http = { endpoint = "http://127.0.0.1:4318/v1/traces", protocol = "binary" } }
```

Send **both traces and logs**: the traces give the turns and calls, the logs add request ids,
cost and, when you opt in, the content. What each harness version maps is listed in the
[norm-worker README](https://github.com/ioc-project/scope/blob/main/backend/workers/norm-worker/README.md#manual-harness-replay).

- **When a session ends.** A harness sends no `session.end`: the session is normalized after
  `SCOPE_LITE_IDLE_TIMEOUT_SECONDS` of silence (300 s by default; 60 is comfortable for a trial).
  A later prompt of the same session reopens it and merges into the same graph.
- **Content is off by default.** Prompts, replies and tool input and output stay out of the graph
  unless you set `SCOPE_LITE_HARNESS_CONTENT=on` *and* the harness exports them (see the README above).
- **Session ids.** A harness session is in the graph as `harness:session:<hash>`, not under the
  harness's own session id. This is the id you will see in Neo4j and in the analysis logs.
- **Mixing.** A session can hold both SDK spans and harness spans; each is normalized with its own
  rules and the graphs are pushed together.
- **One run, several harnesses.** Each harness has its own session id, but a harness launched by
  another one (Codex started from a Claude Code tool, an AgentBridge delegation) inherits its trace.
  SCOPE Lite files the harness sessions that share a trace together, and the run is **one session**
  in the graph, with the hop from caller to callee. Nothing needs to be set before the run: it needs
  trace propagation (`CLAUDE_CODE_PROPAGATE_TRACEPARENT=1` for Claude Code). If you do tag the harnesses of
  a run with the same `ioc.session.id` resource attribute, that id is used instead.
- **Limit.** The link is made when the second harness's first span arrives. A harness session that
  was already sent to normalization (silent for the idle timeout) stays a separate session, and
  is not merged afterwards.

## How it behaves

- **Spool.** Every span is appended to `~/.scope-lite/spool/<session>.jsonl` before anything runs. A
  stop or a crash loses nothing: at the next start the daemon runs again the sessions that were not
  finished, and the ones that gave up (for instance because Neo4j was down).
- **Late spans.** A span for a session that was already normalized reopens it and the session is
  normalized again once the spans stop.
- **Threads.** Normalization uses `SCOPE_LITE_MAX_WORKERS` threads. The jobs that call a model (MCE,
  failure detection) have their own pool of `SCOPE_LITE_LLM_WORKERS`, so they cannot starve
  normalization. Failed jobs retry with backoff (`SCOPE_LITE_MAX_RETRIES`).
- **Judge metrics.** MCE metrics that a judge model scores run only when a model is configured, or
  when you set `SCOPE_LITE_MCE_JUDGE=on`. With `off` (or `auto` and no model) the daemon computes only the
  metrics derived from the graph and logs which ones it left out. Which metrics need a judge is read
  from MCE itself (the ones it declares stochastic), so a metric you add is classified without a
  change here. Your `mce_config.yaml` is never edited: the daemon reads a filtered copy,
  `~/.scope-lite/mce_config.generated.yaml`, rewritten at each start.
- **Retention.** Off until you set a limit. See [Keep the graph small](#keep-the-graph-small).
- **Dashboard.** The daemon also serves the SCOPE API and the Lite UI. See [Dashboard](#dashboard).

## Keep the graph small

Left alone, the graph and the spool grow with every session. Set a limit and the daemon removes the sessions
that are too old or too many from Neo4j and from the spool: once an hour, and at once when a session reaches
the graph and the number of sessions passes `SCOPE_LITE_RETENTION_MAX_SESSIONS`. Nothing is removed unless you set
`SCOPE_LITE_RETENTION_MAX_AGE_DAYS` or `SCOPE_LITE_RETENTION_MAX_SESSIONS`.

```bash
scope-lite prune --max-age-days 30 --dry-run   # what would go, nothing removed
scope-lite prune --max-age-days 30             # remove it now
```

```bash
# ~/.scope-lite/.env: keep 30 days, at most 5000 sessions, never fewer than the 20 newest
SCOPE_LITE_RETENTION_MAX_AGE_DAYS=30
SCOPE_LITE_RETENTION_MAX_SESSIONS=5000
SCOPE_LITE_RETENTION_MIN_SESSIONS=20
```

- **When it runs:** every `SCOPE_LITE_RETENTION_INTERVAL_SECONDS`, the first time 30 seconds after the
  start; and, with a session limit, right after a session is stored if the graph then holds more sessions than
  the limit (counted from the last run, and at most once per `SCOPE_LITE_RETENTION_TRIGGER_GAP_SECONDS`). Two
  runs never overlap. A session stored again (after a restart, say) counts once more until the next run
  recounts, which at worst starts a run that finds nothing to remove.
- **What goes with a session:** its nodes (the session, its calls, states and transitions), its metric results
  and its cognitive failure reports. The definitions shared by all sessions (the MAS, its agents, tools,
  models and processing steps, and the metric definitions) stay.
- **Age** is the session's own time, its `endTime` (else `startTime`), not the time it reached SCOPE. Sending
  an old trace again therefore gets it removed at the next run. A session without a time is never removed.
- **Safety:** a session that a job is working on, or that is still receiving spans, is never removed. At most
  `SCOPE_LITE_RETENTION_MAX_DELETE` sessions (100) go per run, oldest first, so a wrong limit cannot empty the
  graph at once, and `SCOPE_LITE_RETENTION_MIN_SESSIONS` keeps the newest ones whatever else is set.
- **Spool:** the files of a removed session go with it, and with an age limit so does any finished session
  (or session with only logs) whose files are older than the limit. A session still waiting to be normalized
  is kept.
- `scope-lite status` shows the last run under `retention`.

The removal itself is the `ioc-scope-retention` library (`backend/retention`), which does not depend on
SCOPE Lite and can be used on its own.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `SCOPE_LITE_HOME` | `~/.scope-lite` | State directory: spool, `.env`, configs, logs |
| `SCOPE_LITE_OTLP_HOST`, `SCOPE_LITE_OTLP_PORT` | `127.0.0.1`, `4318` | Where the OTLP/HTTP receiver listens; also serves `GET /healthz` |
| `SCOPE_LITE_GRPC`, `SCOPE_LITE_OTLP_GRPC_PORT` | `on`, `4317` | The OTLP/gRPC receiver, on the same host; `off` leaves it out. The daemon does not start if the port is taken (a collector already on 4317, say) |
| `SCOPE_LITE_LOG_SESSION_KEYS` | `session.id,conversation.id` | Attributes (comma separated, in order) that say which session a log record belongs to |
| `SCOPE_LITE_GRACE_SECONDS` | `3` | Wait after `session.end` for trailing spans |
| `SCOPE_LITE_IDLE_TIMEOUT_SECONDS` | `300` | Close a session that went quiet without ending |
| `SCOPE_LITE_MAX_WORKERS`, `SCOPE_LITE_LLM_WORKERS` | `4`, `2` | Thread pools |
| `SCOPE_LITE_MAX_RETRIES` | `3` | Retries of a failed job |
| `SCOPE_LITE_MCE` | `on` | `on` or `off`: compute the metrics |
| `SCOPE_LITE_MCE_JUDGE` | `auto` | `on`, `off`, or `auto` (on when a model is configured): the metrics a judge model scores (AnswerRelevancy, GoalSuccessRate, Groundedness, ...). `off` computes only the metrics derived from the graph (Duration, Cost, ToolErrorRate, ...) and makes no model call for MCE |
| `SCOPE_LITE_MCE_CONFIG` | `<home>/mce_config.yaml`, else the MCE default | Metrics to compute |
| `SCOPE_LITE_FAILURES` | `auto` | `on`, `off`, or `auto` (on when a model is configured) |
| `SCOPE_LITE_HARNESS_CONTENT` | `off` | `on` keeps the prompts, replies and tool I/O of a coding harness in its graph, when the harness exports them |
| `SCOPE_LITE_UI` | `on` | `on` or `off`: serve the API and the Lite UI |
| `SCOPE_LITE_UI_HOST` / `SCOPE_LITE_UI_PORT` | `127.0.0.1` / `8088` | Where the dashboard listens |
| `SCOPE_LITE_UI_DIR` | the UI in the wheel, else `lite-ui/dist` of the checkout | The built Lite UI |
| `SCOPE_LITE_UI_ORIGINS` | none | Other sites allowed to call the API from a browser, comma separated |
| `SCOPE_LITE_PROTOCOLS` | `on` | `on` or `off`: detect which Cognition protocols (ACCORD, CONCORD, ...) a session used and evaluate the ones it activated. Detection makes no model call; the protocols' metrics may, through the same model settings as the MCE judge metrics |
| `SCOPE_LITE_FAILURE_CONFIG` | `<home>/cognitive_failure_config.yaml` | Cognitive failures to report (empty: all the rules) |
| `SCOPE_LITE_RETENTION_MAX_AGE_DAYS` | unset | Remove sessions older than this (by their own end time) |
| `SCOPE_LITE_RETENTION_MAX_SESSIONS` | unset | Keep at most this many sessions: the oldest beyond it are removed |
| `SCOPE_LITE_RETENTION_MIN_SESSIONS` | `0` | The newest sessions that are never removed |
| `SCOPE_LITE_RETENTION_MAX_DELETE` | `100` | Most sessions removed per run |
| `SCOPE_LITE_RETENTION_INTERVAL_SECONDS` | `3600` | Time between runs (at least 60) |
| `SCOPE_LITE_RETENTION_TRIGGER_GAP_SECONDS` | `30` | Least time between two runs started by the session limit |
| `SCOPE_LITE_RETENTION_DRY_RUN` | off | Report what would be removed, remove nothing |
| `SCOPE_LITE_OVERRIDE` | off | Replace the graph of a session that is normalized again |
| `SCOPE_LITE_LOG_LEVEL` | `INFO` | Logging level |
| `NEO4J_URI` (or `NEO4J_HOST`/`NEO4J_PORT`), `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE` | `bolt://localhost:7687` | The graph database, as for the API and the workers |

Variables already set in the environment win over `~/.scope-lite/.env`.
