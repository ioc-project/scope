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
- **Logs** are kept as context: each record is stored with the spans of its session, in
  `~/.scope-lite/spool/<session>.logs`, but nothing reads them yet and they are not part of the
  knowledge graph. The session of a record is the first of `SCOPE_LITE_LOG_SESSION_KEYS` set on the
  record or on its resource (`session.id`, then `conversation.id`: the attributes that Claude Code and
  Codex CLI put on their events), with the same `<app>_` prefix rule as spans. A record without one is
  dropped and counted in `scope-lite status`. A log never opens or closes a session.
- **Metrics** are accepted and discarded, so that an exporter configured for all three signals does not
  report errors.

Verify as for
any SCOPE deployment: the session appears in the graph, and `scope-lite status` counts it under
`done`.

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
- **No dashboard yet.** Browse the graph in the Neo4j browser. The UI is planned as another thread of
  the daemon.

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
| `SCOPE_LITE_PROTOCOLS` | `on` | `on` or `off`: detect which Cognition protocols (ACCORD, CONCORD, ...) a session used and evaluate the ones it activated. Detection makes no model call; the protocols' metrics may, through the same model settings as the MCE judge metrics |
| `SCOPE_LITE_FAILURE_CONFIG` | `<home>/cognitive_failure_config.yaml` | Cognitive failures to look for |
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
