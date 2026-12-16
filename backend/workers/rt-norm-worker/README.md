# rt-norm-worker

An OTLP endpoint (HTTP and gRPC) that normalizes every span and log the OpenTelemetry collector sends and
keeps the Neo4j graph up to date. It is the live counterpart of `row-norm-worker`: the same
row engine, fed by the collector instead of a file.

```
 harness / agent ──OTLP──▶ OpenTelemetry collector ──┬──▶ ClickHouse   (clickhouse exporter)
 (Claude Code, Codex,                                 └──▶ rt-norm      (otlphttp exporter) ──▶ Neo4j
  agentbridge, muse)
```

## 1. Configure the collector

`rt-norm` is one more exporter. Add an `otlphttp` exporter and list it in the `traces` and
`logs` pipelines. Both are needed: spans make the calls, and the logs carry the prompts,
responses and tool results that fill the State nodes.

```yaml
exporters:
  otlphttp/rt-norm:
    endpoint: http://localhost:4320     # where rt-norm listens, see "Where is rt-norm"
    encoding: proto                     # proto (default) or json: both work
    compression: gzip                   # gzip, deflate or none. NOT zstd or snappy (415)
    timeout: 30s
    retry_on_failure:
      enabled: true                     # rt-norm answers 503 when Neo4j is down: retried
      initial_interval: 5s
      max_interval: 30s
      max_elapsed_time: 120s
    sending_queue:
      num_consumers: 1                  # rt-norm handles one request at a time

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [clickhouse, otlphttp/rt-norm]
    logs:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [clickhouse, otlphttp/rt-norm]
    # metrics: leave as is. rt-norm accepts /v1/metrics and ignores it, so it need not be
    # listed there.
```

The repo's collector configs that already have the `clickhouse` exporter and the `batch`
processor are `deploy/docker-compose-infra/otel-collector-config.yaml`,
`deploy/docker-compose/config/otel-collector-config.yaml` and the Helm
`otel-collector-configmap.yaml`. Add the exporter and the two pipeline entries to the one you
use.

### Or use gRPC

The collector's standard `otlp` exporter is gRPC. `rt-norm` listens for it on `--grpc-port`
(default 4321; `0` turns it off). Use one transport or the other, not both for the same data.

```yaml
exporters:
  otlp/rt-norm:
    endpoint: localhost:4321            # no scheme for gRPC
    tls:
      insecure: true                    # rt-norm has no TLS
    compression: gzip                   # gzip is on by default in the otlp exporter
    retry_on_failure:
      enabled: true                     # UNAVAILABLE / RESOURCE_EXHAUSTED are retried
    sending_queue:
      num_consumers: 1
```

List `otlp/rt-norm` in the `traces` and `logs` pipelines the same way. Answers: `OK` is
normalized; `INVALID_ARGUMENT` is a bad payload (not retried); `UNAVAILABLE` is a Neo4j failure
and `RESOURCE_EXHAUSTED` a full `--queue` (both retried). The metrics service is accepted and
ignored. gRPC and HTTP share the same queue and the same engine, so rows are still
normalized one request at a time.

What `rt-norm` needs from the collector, and why:

| Setting | Why |
|---|---|
| `compression`: `gzip`, `deflate` or `none` | These are the encodings `rt-norm` decodes. Anything else gets `415`, which the collector treats as permanent and drops the batch. |
| `encoding`: `proto` or `json` | Both are decoded. `proto` is smaller. |
| `sending_queue.num_consumers: 1` | The server handles one request at a time on purpose (the fact store is written without locks). More consumers only queue up behind each other. |
| `retry_on_failure` on | `503` means Neo4j was unreachable. It is the only answer meant to be retried. A row sent twice is ignored, so a retry is safe. |
| `traces` **and** `logs` pipelines | Spans alone give calls with empty States and no Claude turn text. |
| The `batch` processor | Optional. A request may hold many spans; they are sorted children first by end time. |

The answers `rt-norm` gives, and what the collector does with them:

| Answer | Meaning | Collector |
|---|---|---|
| `200` | Normalized. | Done. |
| `400` | The body is not valid OTLP. | Permanent error, dropped. |
| `404` / `415` | Wrong path, or an unsupported `Content-Encoding`. | Permanent error. |
| `503` | The Neo4j write failed. | Retried. |

## 2. Configure what sends to the collector

`rt-norm` places spans in a session by the **`ioc.session.id` resource attribute**. Every
process that belongs to one multi-agent run should carry the same value, plus
`ioc.agent.id` to name each agent. Without `ioc.session.id` a row is handled on its own,
apart from the session, and bridges and delegations between agents are not linked.

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318      # the collector, not rt-norm
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_TRACES_EXPORTER=otlp OTEL_LOGS_EXPORTER=otlp
export OTEL_LOG_USER_PROMPTS=1 OTEL_LOG_ASSISTANT_RESPONSES=1   # Claude Code: text in the logs
export OTEL_RESOURCE_ATTRIBUTES="ioc.session.id=my-run-1,ioc.agent.id=planner"
```

`backend/harness-tap/e2e-agentbridge.sh` shows a complete setup for Claude Code, Codex,
agentbridge and muse: it sets `ioc.session.id=e2e-<run>` for every process and a different
`ioc.agent.id` for each agent.

Services `rt-norm` understands: `claude-code`, `codex`/`codex_exec` (and the app-server and
CLI names), `muse-code`, `agentbridge`, and `harness-tap`. Spans of other services are
accepted and kept as plain spans, but make no nodes.

## 3. Run it

```bash
uv run --directory backend --package rt-norm-worker rt-norm --port 4320 --capture-id live
```

| Option | Default | Meaning |
|---|---|---|
| `--host` | `0.0.0.0` | Address to listen on. |
| `--port` | `4320` | OTLP/HTTP port. It does not clash with the collector's 4317 and 4318. |
| `--grpc-port` | `4321` | OTLP/gRPC port. `0` turns gRPC off. |
| `--capture-id` | `otel` | The node ids are built from it. **Keep it the same between runs**, or the same spans get new ids and the graph is written twice. |
| `--idle-timeout` | `300` | Seconds a session may send nothing before its `RnFact` nodes are deleted. `0` never deletes. |
| `--queue` | `0` | `0` answers after the span is normalized (503 on a Neo4j failure, so the sender retries). `N` answers 200 once a request is queued (up to `N` waiting, then 503) and normalizes in the background, in order. Use it when a sender exports straight to rt-norm and gives up fast (Codex waits 1 s and does not retry). A queued batch that then fails is logged and lost. Behind a collector, leave it at `0`. |
| `--memory` | off | Keep the working facts in this process instead of Neo4j. Not stateless: a restart forgets them. |

Neo4j comes from the repo-root `.env`, the same file the other workers use:
`NEO4J_USERNAME` and `NEO4J_PASSWORD`, plus `NEO4J_HOST` and `NEO4J_PORT` (default
`localhost:7687`). `NEO4J_URI` also works.

### Where is rt-norm (the `endpoint` above)

| `rt-norm` runs | The collector runs | `endpoint` |
|---|---|---|
| on the host | on the host | `http://localhost:4320` |
| on the host | in Docker | `http://host.docker.internal:4320` (on Linux add `extra_hosts: ["host.docker.internal:host-gateway"]` to the collector service) |
| in a container on the collector's network | in Docker | `http://<service-name>:4320` |
| in a pod | in the same cluster | `http://<service>.<namespace>.svc:4320` |

There is no image or Helm chart for `rt-norm` yet, so the last two rows need one you build.
`rt-norm` must reach Neo4j on bolt (`7687`).

### Check that it works

```bash
curl -s localhost:4320/healthz                     # {"status":"ok"}
```

Then run any instrumented application. After a few seconds the Neo4j browser shows the
session:

```cypher
MATCH (s:Session) RETURN s
```

The log of `rt-norm` prints a line for each expired session and a warning for each
session that sends spans after it expired. When it stops it prints its counts.

## How it behaves

- Each span or log is normalized on its own. A new `RowEngine` handles every row, and the only
  state is the `RnFact` nodes in Neo4j, kept per `ioc.session.id`.
- Spans inside one export request are sorted children first (by end time).
- Every span is kept, because the order is not guaranteed to be perfect: a late child can
  still need any ancestor. Children that arrive before their parent are folded into the
  parent's fact, so the usual order costs few facts. Each span also keeps a small parent link
  (empty for a root), which records that the span is here.
- A span whose parent has not arrived leaves a `wanted` marker on the parent; the marker goes
  when the parent arrives. Markers still left at expiry mean the graph is incomplete.
- Payload text (prompts, responses, tool output) is held in the session's facts until they are
  deleted, because the same text can belong to two nodes, for example one prompt sent to two
  turns.
- The server handles one request at a time. If Neo4j is unreachable it answers 503 and the
  collector retries; a row sent twice is ignored.
- While a session is running, the graph is the graph of the spans seen so far. Some nodes
  (bridges between calls, boundary States, placeholder turns) are replaced as later spans
  arrive, so a query mid-run can see a chain that is later rewritten.

## Expiry of the working facts

Each session (`ioc.session.id`) has one idle timer, set with `--idle-timeout`. Every span or
log of the session restarts it. When it runs out, the session's `RnFact` nodes are deleted;
the graph it built stays. After a restart the application finds the sessions whose
`RnFact` nodes are still in Neo4j and starts their timers again with the full idle time.

Choose a timeout longer than the longest silence inside one session, for example a long tool
call or a user who pauses.

A span that arrives after its session expired is placed with only what it says itself: a
parent that arrived before the expiry is no longer known, and the manifest of what was
written is gone. It can overwrite a turn with a thinner one or add a duplicate. `rt-norm`
counts these as `late_spans`, and logs a warning once each time a session reopens.

### Session status

Every Session node has a `status`. rt-norm writes `running` when it creates the session and on
every rebuild. When the idle timer fires, just before the `RnFact` nodes are deleted, the status
becomes `done`, unless the graph is known to be incomplete, and then the session stays
`running`. It is incomplete when a span named as a parent never arrived (a `wanted` marker is
left), or when a placeholder turn still stands in for a Codex span that never arrived. A span
that arrives after the session was marked `done` sets it back to `running` until the next
expiry. With `--idle-timeout 0` nothing ever marks a session done. A whole capture normalized by
`norm` (or `row-norm`) is `done`.

## Limits

- A row without `ioc.session.id` is handled on its own, apart from its session.
- No authentication or TLS, on HTTP or gRPC. Do not expose the port beyond the
  collector.
- Not tested behind a real collector: it was tested by sending OTLP requests built from a
  recorded capture, in file order and shuffled.
