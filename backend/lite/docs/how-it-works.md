# How SCOPE Lite works

<p class="eyebrow">From an exported span to a node in Neo4j, and what runs after it</p>

This page describes the SCOPE Lite daemon as it is today. To install and configure it, see the
[SCOPE Lite tutorial](../../../docs/tutorials/scope-lite.md).

## The big picture

One host process, `scope-lite run`, holds everything. The only external service is Neo4j.

```
                 ┌────────────────────────── scope-lite (one process) ──────────────────────────┐
your app         │                                                                               │
 ─ OTLP/HTTP ──► │ receivers ─► session tracker ─► spool ─► normalize ─► Neo4j                   │
 ─ OTLP/gRPC ──► │ (4318,4317)   (open / closed)  (disk)    (local pool)   │                     │
                 │                                                          └─► follow-up jobs    │
                 │                                                              (llm pool):       │
                 │ sweeper thread ─ closes sessions         retention thread     MCE metrics      │
                 │                                                               cognitive failures│
                 │                                                               cognition protocols│
                 └───────────────────────────────────────────────────────────────────────────────┘
```

The threads are: the two receivers, a sweeper that closes finished sessions, a retention thread, and
two job pools (a *local* one for normalization and an *llm* one for the jobs that may call a model).

## 1. Receive

The daemon listens for OTLP on HTTP (`/v1/traces`, `/v1/logs`, `/v1/metrics`, port 4318) and,
unless switched off, on gRPC (port 4317). Bodies may be protobuf or JSON, gzip-compressed or not.

- **Spans** are turned into rows shaped like the ClickHouse table of the full deployment
  (`Timestamp`, `SpanName`, `SpanAttributes`, `ResourceAttributes`, ...), so the same normalization
  code runs unchanged. The session id is the `session.id` attribute, without its `<app>_` prefix.
- **Spans without a session id are dropped** and counted (`dropped_spans` in `/healthz`).
- **Logs** (Claude Code, Codex CLI) are filed by `session.id` or `conversation.id`. They never
  open or close a session. Today they are only kept next to the session's spans: nothing reads them
  yet.
- **Metrics** are accepted and discarded, so exporters stay quiet.

## 2. Spool

Each span row is appended to `~/.scope-lite/spool/<session>.jsonl` **before** anything else
happens. Next to it, an empty `<session>.done` or `<session>.failed` file records the outcome. A session
with spans and no marker is *pending*.

This is what makes a crash harmless: at start, the daemon queues every pending session again, and
the ones marked `failed` too (for instance because Neo4j was down).

## 3. Decide that a session is over

The tracker remembers when it last saw each open session. The sweeper checks once a second and closes
a session when either:

- its `session.end` span arrived and nothing followed for `SCOPE_LITE_GRACE_SECONDS` (3 s: the SDK
  exports in batches, so a few spans trail the end); or
- it was silent for `SCOPE_LITE_IDLE_TIMEOUT_SECONDS` (300 s): an application that crashed never
  sends `session.end`.

A span for a session already normalized reopens it. The marker is removed, and the whole session is
normalized again once the spans stop.

## 4. Normalize

The `normalize` job (local pool) does three things:

1. reads the session's spans from the spool;
2. sorts them by start time. Exporters send a span when it *ends*, so a tool call arrives before the
   agent that owns it, and the normalization resolves those links in the order it is given;
3. runs `norm.normalize`, the same code as the full deployment, to get the knowledge graph (MAS,
   agents, agent calls, tool and LLM calls, states, sessions), and pushes it to Neo4j with `MERGE`.

On success the session is marked `done`. With `SCOPE_LITE_OVERRIDE=true`, the graph of a session
that is normalized again replaces the old one.

Only spans that follow the AGNTCY Observe SDK conventions (`session.start`, `*.agent`, `*.tool`, ...)
produce nodes; see [Instrument your app](../../../docs/tutorials/instrument-your-app.md).

## 5. Follow-up jobs

After a successful normalization, one job per analysis is queued in the **llm pool**
(`SCOPE_LITE_LLM_WORKERS`). They read the session from the graph and write their results back to it.

| Job | Enabled by | What it writes |
|---|---|---|
| `mce` | `SCOPE_LITE_MCE` (on) | The MCE metrics of the session, its agents and its calls. The ones a judge model scores need a model, or `SCOPE_LITE_MCE_JUDGE=on`. A metric that errors or does not apply is not stored |
| `failures` | `SCOPE_LITE_FAILURES` (auto: on when a model is configured) | A model investigates the session's trajectory for the configured cognitive failures, one report per failure found |
| `protocols` | `SCOPE_LITE_PROTOCOLS` (on) | See below |

### Cognition protocols

For each protocol (ACCORD and CONCORD are built in; others plug in through entry points), a
detector reads the session's spans and decides two things:

- **enabled**: the agents were given the protocol's skills;
- **activated**: the agents actually called them.

The findings are stored in the session's `CognitionProtocolReport`, and, per activated protocol, in
an execution report that lists the agents and skills that had and used it. Then every **activated**
protocol that has an evaluator has its metrics computed and attached to that report. A protocol that
was only enabled is recorded but not evaluated.

## 6. Failures and retries

A job that raises or returns false is retried with exponential backoff, up to
`SCOPE_LITE_MAX_RETRIES`. A job for the same session and the same step is never queued twice.

- If **normalization** gives up, the session is marked `failed`, and it is run again at the next start.
- A **follow-up** that gives up is logged. The session stays `done`, and its graph is intact.
- Failure detection that gets no usable answer from the model is not retried, because a retry costs
  another model call.

## 7. Retention

Off until you set a limit. A thread prunes the oldest sessions from Neo4j every
`SCOPE_LITE_RETENTION_INTERVAL_SECONDS`, and also as soon as the count of sessions passes
`SCOPE_LITE_RETENTION_MAX_SESSIONS`. Sessions that are open or still being analysed are never removed.
See [Keep the graph small](../../../docs/tutorials/scope-lite.md#keep-the-graph-small).

## 8. Stopping and observing

- **Stop.** On SIGINT or SIGTERM the receivers stop first, then the running jobs get up to 30 s to
  finish. Whatever did not finish is still in the spool and runs again at the next start.
- **Health.** `GET /healthz` on the HTTP port returns the version, uptime, session counts by
  state, open sessions, active jobs, dropped spans and logs, retention status and the spool size.
  `scope-lite status` shows the same.

## What it does not do

- It serves **no API or dashboard**. Browse the graph in the Neo4j browser.
- It does not run the embedding, grouping, anomaly or intelligence workers.
- It reads no logs yet, it only spools them.
- It depends on Neo4j alone: no ClickHouse, so none of the API routes that read spans from it exist here.
