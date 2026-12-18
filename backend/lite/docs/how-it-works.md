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
the dashboard, and two job pools (a *local* one for normalization and an *llm* one for the jobs that may call a model).

## 1. Receive

The daemon listens for OTLP on HTTP (`/v1/traces`, `/v1/logs`, `/v1/metrics`, port 4318) and,
unless switched off, on gRPC (port 4317). Bodies may be protobuf or JSON, gzip-compressed or not.

- **Spans** are turned into rows shaped like the ClickHouse table of the full deployment
  (`Timestamp`, `SpanName`, `SpanAttributes`, `ResourceAttributes`, ...), so the same normalization
  code runs unchanged. The session id is the `session.id` attribute, without its `<app>_` prefix.
- **The run.** Two *harness* sessions that share a trace are one run: a harness launched by another
  inherits its trace (`TRACEPARENT`). The tracker keeps a trace-to-session map. When a harness
  record arrives in a trace that already belongs to another harness session, the two are linked: what
  the newcomer already spooled moves to the older session, and its later records go there. A session
  that was already queued for normalization is not merged. If the resource carries `ioc.session.id`,
  that value names the run instead.
- **The session** otherwise is the first of `session.id` and `conversation.id` (Codex's name for it) on the
  span or its resource. A span with none takes the session of its trace, when another record of the
  trace has one (the harnesses export a permission wait or a tool execution without it); until then it
  waits, within a bound. **Spans that never find a session are dropped** and counted (`dropped_spans`
  in `/healthz`).
- **Logs** (Claude Code, Codex CLI) are filed the same way. They never open or close a session.
  They are read when the session is a coding harness's.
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

The `normalize` job (local pool) does this:

1. reads the session's spans from the spool;
2. splits them: the spans of a coding harness (services `claude-code`, `codex*`, `muse-code`,
   `harness-tap`, and the AgentBridge hop spans) go to the harness normalization, with the
   session's logs; all the others go to the normalization of the Observe SDK. Either part may be
   empty. The harness part is described below;
3. sorts the SDK spans by start time. Exporters send a span when it *ends*, so a tool call arrives before the
   agent that owns it, and the normalization resolves those links in the order it is given;
4. runs `norm.normalize`, the same code as the full deployment, to get the knowledge graph (MAS,
   agents, agent calls, tool and LLM calls, states, sessions), and pushes it to Neo4j with `MERGE`.

On success the session is marked `done`. With `SCOPE_LITE_OVERRIDE=true`, the graph of a session
that is normalized again replaces the old one.

### Harness sessions

The harness normalization keeps one `Session` per harness session, and joins them only for records that
name a shared session (`ioc.session.id` on the resource). Lite names its own session on every harness
record that has no such id, so the harnesses of a run end up in one `Session`, and the hop between
them (from the trace ancestry) is kept.

`norm.normalize_harness` (the code behind `norm-worker-replay`) reads the spans and the logs of the
session together and builds the graph: agent calls from the turns, model calls, tool calls, with
their states and transitions. The session id of the spool is the *capture id*, so a session that is
normalized again produces the same node ids and merges into its earlier graph.

The graph does not hold that session under the spool's id: the `Session` node is
`harness:session:<hash>`. The ids are written next to the spool files (`<session>.graph`), and the
follow-up jobs and the retention use them: a follow-up is queued for each graph id, and removing a
session from the graph removes its spool files. A session with only SDK spans has no such file and keeps
its own id. Prompts, replies and tool I/O are left out of the graph unless
`SCOPE_LITE_HARNESS_CONTENT=on`.

Only spans that follow the AGNTCY Observe SDK conventions (`session.start`, `*.agent`, `*.tool`, ...)
produce nodes; see [Instrument your app](../../../docs/tutorials/instrument-your-app.md).

## 5. Follow-up jobs

After a successful normalization, one job per analysis is queued in the **llm pool**
(`SCOPE_LITE_LLM_WORKERS`). They read the session from the graph and write their results back to it.

| Job | Enabled by | What it writes |
|---|---|---|
| `mce` | `SCOPE_LITE_MCE` (on) | The MCE metrics of the session, its agents and its calls. The ones a judge model scores need a model, or `SCOPE_LITE_MCE_JUDGE=on`. A metric that errors or does not apply is not stored |
| `symbolic` then `failures` | `SCOPE_LITE_FAILURES` (auto: on when a model is configured) | `symbolic` has the model extract the session's symbolic state (claims, facts, goals, tasks, constraints, capabilities), written back to the graph. `failures` then runs the deterministic rules over it, no model, one report per finding (`failures` in the settings file narrows them to some codes) |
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
- The symbolic extraction is retried like any job, and each attempt calls the model again; a new extraction replaces
  the symbolic state an earlier one wrote. The rules that follow it call no model.

## 7. Retention

Off until you set a limit. A thread prunes the oldest sessions from Neo4j every
`SCOPE_LITE_RETENTION_INTERVAL_SECONDS`, and also as soon as the count of sessions passes
`SCOPE_LITE_RETENTION_MAX_SESSIONS`. Sessions that are open or still being analysed are never removed.
See [Keep the graph small](../../../docs/tutorials/scope-lite.md#keep-the-graph-small).

## 8. Dashboard

A thread runs `uvicorn` with the API of the full deployment (`scope.api`) on the Neo4j the daemon writes to,
and the built Lite UI (`lite-ui/dist`) under it, on `SCOPE_LITE_UI_PORT`. The page is served with
`window.restApiUrl="/api/v1"` added, which is what the nginx of the `lite-ui` image does, and any path that is
not a file gets the page, since the app's routes are its own. The API's start-up (which creates ClickHouse
tables and pings Redis) is not run, and its response cache is off. Its CORS rule is narrowed from every
origin to `SCOPE_LITE_UI_ORIGINS`: the data is the user's, and a page of another site must not read it.

The topology route first looks for the graph an application declared in its spans (a ClickHouse query) and
falls back to the graph's structure. Lite answers the first lookup with nothing, so the fallback is what is shown.
The fallback draws recorded task delegations between agents in the same application, even across sessions.
In sessions without recorded delegations it labels edges based on consecutive agent calls as **Inferred**.


If the UI is not built, only the API is served. If the port is taken, the daemon logs it and goes on.

## 9. Stopping and observing

- **Stop.** On SIGINT or SIGTERM the receivers stop first, then the running jobs get up to 30 s to
  finish. Whatever did not finish is still in the spool and runs again at the next start.
- **Health.** `GET /healthz` on the HTTP port returns the version, uptime, session counts by
  state, open sessions, active jobs, dropped spans and logs, retention status and the spool size.
  `scope-lite status` shows the same.

## What it does not do

- Its dashboard shows what the graph holds, and no more: the routes that read spans from ClickHouse do not answer,
  and the topology of an application is the structure of the graph, not the graph the application declared.
- It does not run the embedding, grouping, anomaly or intelligence workers.
- It links no hop between two harness sessions unless they share a trace, or the run is tagged with a shared `ioc.session.id`.
- It depends on Neo4j alone: no ClickHouse, so none of the API routes that read spans from it exist here.
