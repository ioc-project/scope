# harness-tap

A small, local tap for coding-agent harnesses (Codex, Claude Code). It turns
hook events and Codex rollout files into OpenTelemetry spans and ships them
over OTLP/HTTP to the same collector that feeds SCOPE's ClickHouse, so `norm`
gets evidence the harnesses' native telemetry does not carry.

Status: trial. Stdlib-only Python ≥ 3.9; no install step required.

See the [Claude Code / Codex telemetry verification](./agentbridge-telemetry.md)
for reproducible capture and replay steps, including AgentBridge v0.7.0
compatibility gaps.
For the current Claude Code, Codex, and MUSE status and setup, see the
[three-harness handoff runbook](three-harness-handoff.md).

## When to use it

**Optional fallback. Not part of the default setup.** With Codex CLI 0.172,
Claude Code 2.1.333 and AgentBridge v0.7.0, native telemetry covers what the
tap was built for. In every capture in
[agentbridge-telemetry.md](./agentbridge-telemetry.md), replay matched each tap
span to native evidence and used the native one (`tap_matched_native`,
`superseded_tap_*`); the tap added no nodes or edges.

| Original gap | Status with the versions above |
|---|---|
| Codex model calls had no request ID, so no `LLMCall` or tokens | Native Codex spans produce the LLM calls and usage |
| Codex per-request tokens had no trace context | Native spans carry it |
| A bridge hop could not reach the receiving harness | AgentBridge passes `TRACEPARENT` to Codex's native `turn/start`; for Claude, `norm` links the receive span through Claude's own prompt logs |
| Claude Code tool arguments absent when content capture is off | Still a gap; only the opt-in `full` mode covers it |

Turn it on when native telemetry is unavailable: a harness without OTLP
configured, an exporter a sandbox blocks, or an older harness version.
`norm` still builds turns, tool calls and LLM calls from tap spans alone.
Install it in **one** scope only (user or project). `install` warns and
`doctor` reports `overlapping_hook_installs` when both are present, because
both sets of hooks fire and export the same spans twice.

## Design

```
 harness hook ──stdin──▶ harness-tap hook ──▶ spool/pending.jsonl ─┐
                          │ (Codex Stop)                           │  flush (background)
                          └──▶ reconcile ◀── ~/.codex/sessions/…    ├──▶ OTLP/HTTP JSON /v1/traces
                                  rollout-*.jsonl                  │    → collector → ClickHouse
                                                                    └──▶ dump (rows norm can load)
```

### Span model

```
ioc.session <harness>      zero-length anchor; parent = inherited TRACEPARENT, if any
  invoke_agent <harness>   one per turn            (turn.id / ioc.turn.id)
    chat <model>           one per model request   (gen_ai.response.id = request_id = response_id)
    execute_tool <tool>    one per tool call       (gen_ai.tool.call.id = call_id / tool_use_id)
    invoke_agent <type>    one per subagent        (gen_ai.agent.id)
```

* Resource: `service.name=harness-tap`, `ioc.agent.harness=codex|claude-code`, plus any
  `ioc.*` you configure (`ioc.agent.id`, `ioc.mas.id`, `ioc.session.id`). Scope name
  `ioc.harness_tap`, so norm can tell tap evidence from native harness telemetry.
* Each span also carries the harness's own session key (`conversation.id` for Codex,
  `session.id` for Claude) so existing native joins line up.
* IDs are deterministic (`sha256(harness, session, kind, native id)`), so the hook path
  and the reconciler name the same entity identically and the spool never emits it twice.
* Codex turn spans keep Codex's own trace as `ioc.codex.trace_id` (from `task_started`),
  which matches the `TraceId` on Codex's native OTel log events for that turn.

### Codex rollout fields used (observed on CLI 0.167)

`session_meta` (id, session_id, originator, source, cli_version, model_provider),
`turn_context` (turn_id, model, approval_policy, sandbox_policy.type),
`event_msg/task_started` (turn_id, trace_id, started_at, turn_attribution.*),
`event_msg/task_complete` (completed_at, duration_ms, time_to_first_token_ms),
`token_usage_record` (response_id, turn_id, usage.*). Older rollouts without
`token_usage_record` fall back to `event_msg/token_count` `last_token_usage`.

## Trial

```bash
cd scope/backend/harness-tap
export PYTHONPATH=$PWD/src

# 1. point at the hub collector, tag the agent, register hooks for both harnesses
python3 -m harness_tap install --endpoint http://localhost:4318 \
    --resource ioc.agent.id=codex-dev --harness codex claude-code
#    Codex: open the TUI once and run /hooks to trust them (codex exec skips untrusted hooks)

# 2. use the harnesses as usual, then check
python3 -m harness_tap doctor
python3 -m harness_tap dump > /tmp/tap_rows.jsonl     # unsent spans, ClickHouse row shape

# 3. backfill existing Codex sessions without hooks
python3 -m harness_tap reconcile --flush

# remove
python3 -m harness_tap uninstall --harness codex claude-code
```

Useful options: `--capture-content on` (prompts, responses, tool I/O; off by default),
`--claude-mode full` (Claude tool spans from hooks; default `anchor` because Claude
already exports tool spans natively), `--no-async` (if your Codex rejects `async: true`).
Environment overrides: `HARNESS_TAP_HOME`, `HARNESS_TAP_ENDPOINT` / `OTEL_EXPORTER_OTLP_ENDPOINT`,
`OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_RESOURCE_ATTRIBUTES`, `IOC_AGENT_ID`, `IOC_MAS_ID`,
`IOC_SESSION_ID`, `HARNESS_TAP_CAPTURE_CONTENT`.

Query the result in ClickHouse:

```sql
SELECT SpanName, SpanAttributes['turn.id'] AS turn, SpanAttributes['request_id'] AS req,
       SpanAttributes['gen_ai.usage.input_tokens'] AS input_tokens, ParentSpanId
FROM otel_traces WHERE ServiceName = 'harness-tap' ORDER BY Timestamp;
```

## MUSE receiver for AgentBridge

The receiver runs one `muse exec` per delegation. It requires the trace-aware
MUSE OTLP hook at `~/.local/share/muse-otel/muse_otel_hook.py` configured for
`UserPromptSubmit` and `Stop` in MUSE user settings. It passes AgentBridge's
incoming `TRACEPARENT` only to that hook's per-run command as
`MUSE_OTEL_TRACEPARENT`. It doesn't rewrite user settings or change unrelated hooks.

Save this custom profile as `muse-receiver.json` in `AGENTBRIDGE_PROFILES_DIR`.
Point `bin` at a Python environment with `ioc-harness-tap` installed:

```json
{
  "id": "muse-receiver",
  "bin": "/absolute/path/to/venv/bin/python",
  "execute": {
    "args": ["-m", "harness_tap.muse_receiver", "--", "{prompt}"]
  },
  "result": {"kind": "stdout"}
}
```

In the configured AgentBridge sandbox, with `muse` on `PATH` and access to
the hook and OTLP collector, start the listener with
`agentbridge register --tool muse-receiver --name muse-receiver --slim-endpoint "$SLIM_ENDPOINT"`.
For a synthetic local probe, add `--provider`, `echo`, `--preset`, `empty`,
`--disable-shell`, and `--disable-write` before `--` in the profile's `args`.
The profile doesn't implement AgentBridge session resume; it correlates each
delegated turn with the caller that sent it. See [manual replay](../workers/norm-worker/README.md#manual-harness-replay)
to verify an `end_to_end` hop.

## Not yet verified — check during the trial

* **Codex hook payloads** (`PreModelRequest`/`PostModelRequest` `token_usage`,
  `SubagentStart`/`SubagentStop`) follow the current Codex hooks reference; confirm your
  Codex version fires them.
* **Codex hook `session_id` vs rollout `session_meta.id`**: assumed equal. `doctor` lists
  sessions by harness; a mismatch shows up as two sessions for one run.
* **Rollout tool lines** (`function_call` / `custom_tool_call` + `*_output` by `call_id`)
  were absent from the inspected rollouts; parsing follows public descriptions.
* **Hook `tool_use_id` == rollout `call_id`** for Codex is assumed (it is what dedupes a
  hooked tool against the rollout).
* **Codex matcher**: hooks are registered without a matcher (all tools). Confirm in `/hooks`.
* **`TRACEPARENT` inheritance**: only works if the process that launches the harness
  sets it. AgentBridge v0.7.0 includes the upstream handoff fix; the tap's
  session anchor still uses the first parent when the session resumes.

## Next steps

1. Run the trial for S3 (Codex), S2 (Claude subagent) and S6 (agentbridge) and add the
   tap spans to the signal inventory.
2. ~~Add a `harness-tap` source to `norm.harness`~~ Done: `invoke_agent` → AgentCall,
   `chat` → LLMCall, `execute_tool` → ToolCall. Native evidence wins: a Codex tap turn or
   tool call with the native ID becomes an alias, tap `chat` fills only turns without
   native model calls, and Claude tap turns are used only for sessions with no native
   Claude evidence. The tap anchor's ancestry feeds `coverage.trace_hops`.
3. Verify the `TRACEPARENT` handoff on the hosted relay with both harnesses.

## Tests

```bash
python3 -m pytest        # 17 tests, fixtures use the observed rollout field names
```
