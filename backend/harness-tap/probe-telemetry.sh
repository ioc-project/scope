#!/usr/bin/env bash
# From the Scope root: CODEX_BIN=/path/to/codex bash backend/harness-tap/probe-telemetry.sh
set -euo pipefail
umask 077
CODEX_BIN=${CODEX_BIN:-$(command -v codex)}
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --handoff ) ]]; then
  echo "Usage: $0 [--handoff]" >&2
  exit 2
fi
OUT=$(mktemp -d)
OUT=$(cd "$OUT" && pwd -P)
echo "Probe output: $OUT"
unset TRACEPARENT TRACESTATE IOC_SESSION_ID CLAUDE_CODE_SESSION_ID CODEX_THREAD_ID CODEX_SESSION_ID
unset OTEL_SERVICE_NAME OTEL_EXPORTER_OTLP_HEADERS OTEL_EXPORTER_OTLP_TRACES_HEADERS OTEL_EXPORTER_OTLP_LOGS_HEADERS OTEL_EXPORTER_OTLP_METRICS_HEADERS
unset OTEL_EXPORTER_OTLP_TRACES_ENDPOINT OTEL_EXPORTER_OTLP_LOGS_ENDPOINT OTEL_EXPORTER_OTLP_METRICS_ENDPOINT
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_LOGS_EXPORTER=otlp OTEL_TRACES_EXPORTER=otlp OTEL_METRICS_EXPORTER=otlp
export OTEL_LOG_USER_PROMPTS=0 OTEL_LOG_TOOL_DETAILS=0
export OTEL_TRACES_EXPORT_INTERVAL=1000 OTEL_LOGS_EXPORT_INTERVAL=1000 OTEL_METRIC_EXPORT_INTERVAL=1000
export CLAUDE_CODE_ENABLE_TELEMETRY=1 CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1 CLAUDE_CODE_PROPAGATE_TRACEPARENT=1
export PYTHONPATH="$PWD/backend/harness-tap/src"
export HARNESS_TAP_HOME="$OUT/tap" HARNESS_TAP_CAPTURE_CONTENT=off
RUN=$(openssl rand -hex 6)
export OTEL_RESOURCE_ATTRIBUTES="test.run.id=$RUN"
printf '%s\n' "$RUN" >"$OUT/run-id"
if [[ ${1:-} == --handoff ]]; then
  export IOC_SESSION_ID="harness-probe-$RUN"
  export OTEL_RESOURCE_ATTRIBUTES="$OTEL_RESOURCE_ATTRIBUTES,ioc.session.id=$IOC_SESSION_ID"
fi
mkdir -p "$OUT"/{claude,codex,codex-home}
export CODEX_HOME="$OUT/codex-home"
trap 'rm -f "$CODEX_HOME/auth.json" "$CODEX_HOME/auth.json.lock" "$CODEX_HOME/auth.lock"' EXIT
install -m 600 "${CODEX_AUTH_FILE:-$HOME/.codex/auth.json}" "$CODEX_HOME/auth.json"

cat >"$CODEX_HOME/config.toml" <<EOF
cli_auth_credentials_store = "file"
approval_policy = "never"
sandbox_mode = "read-only"
[otel]
environment = "harness-probe"
log_user_prompt = false
exporter = { otlp-http = { endpoint = "$OTEL_EXPORTER_OTLP_ENDPOINT/v1/logs", protocol = "binary" } }
trace_exporter = { otlp-http = { endpoint = "$OTEL_EXPORTER_OTLP_ENDPOINT/v1/traces", protocol = "binary" } }
metrics_exporter = { otlp-http = { endpoint = "$OTEL_EXPORTER_OTLP_ENDPOINT/v1/metrics", protocol = "binary" } }
EOF
(
  cd "$OUT/claude"
  python3 -m harness_tap install --scope project --harness claude-code \
    --endpoint "$OTEL_EXPORTER_OTLP_ENDPOINT" --resource "test.run.id=$RUN"
)
(
  cd "$OUT/codex"
  python3 -m harness_tap install --scope project --harness codex --no-async
  mv .codex/hooks.json "$CODEX_HOME/hooks.json"
)
if [[ ${1:-} == --handoff ]]; then
  export PROBE_OUT="$OUT" CODEX_BIN
  install -m 700 "$(dirname "$0")/probe-codex-child.sh" "$OUT/claude/delegate"
  resume=()
  for step in 1 2; do
    (
      cd "$OUT/claude"
      claude -p --output-format json --setting-sources project,local \
        --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
        --tools Bash --allowedTools 'Bash(./delegate)' \
        ${resume[@]+"${resume[@]}"} -- \
        'Use Bash to run exactly ./delegate once, without any arguments or other commands. Report its result.'
    ) </dev/null >"$OUT/claude-code-$step.reply" 2>"$OUT/claude-code-$step.stderr"
    jq -e '.is_error == false and (.session_id | type == "string")' "$OUT/claude-code-$step.reply" >/dev/null
    test -s "$OUT/child-$step.jsonl" || { echo "Claude did not complete handoff $step" >&2; exit 1; }
    sid=$(jq -er .session_id "$OUT/claude-code-$step.reply")
    if [[ $step == 1 ]]; then
      printf '%s\n' "$sid" >"$OUT/claude-code.session"
      resume=(--resume "$sid")
    else
      [[ $sid == "$(cat "$OUT/claude-code.session")" ]] || { echo "Claude session changed" >&2; exit 1; }
    fi
  done
  python3 -m harness_tap flush
  python3 -m harness_tap doctor >"$OUT/doctor.json"
  echo "Run $RUN; output $OUT"
  if grep -Fq 'missing-or-invalid' "$OUT/handoffs.tsv"; then
    echo "A Claude tool call did not supply a valid TRACEPARENT; no replacement was injected." >&2
    exit 1
  fi
  exit 0
fi
for agent in claude-code codex; do
  for step in 1 2; do
    trace=$(openssl rand -hex 16)
    parent=$(openssl rand -hex 8)
    printf '%s\t%s\t%s\t%s\n' "$agent" "$step" "$trace" "$parent" >>"$OUT/parents.tsv"
    if [[ $step == 1 ]]; then
      prompt='Use no tools. Remember the synthetic token mint-7219 for this conversation. Reply only OK.'
      resume=()
    else
      prompt='Use no tools. Reply only with the synthetic token from the previous turn, or UNKNOWN if absent.'
      sid=$(cat "$OUT/$agent.session")
      resume=(resume "$sid")
      [[ $agent != claude-code ]] || resume=(--resume "$sid")
    fi
    (
      export TRACEPARENT="00-$trace-$parent-01"
      if [[ $agent == claude-code ]]; then
        cd "$OUT/claude"
        claude -p --output-format json --setting-sources project,local --tools "" \
          ${resume[@]+"${resume[@]}"} -- "$prompt"
      else
        cd "$OUT/codex"
        # This fresh CODEX_HOME contains only the hook commands installed above.
        "$CODEX_BIN" exec --dangerously-bypass-hook-trust --skip-git-repo-check --json \
          ${resume[@]+"${resume[@]}"} -- "$prompt"
      fi
    ) </dev/null >"$OUT/$agent-$step.reply" 2>"$OUT/$agent-$step.stderr"
    if [[ $step == 1 && $agent == claude-code ]]; then
      jq -er .session_id "$OUT/$agent-$step.reply" >"$OUT/$agent.session"
    elif [[ $step == 1 ]]; then
      jq -er 'select(.type=="thread.started").thread_id' "$OUT/$agent-$step.reply" >"$OUT/$agent.session"
    fi
  done
done
python3 -m harness_tap flush
python3 -m harness_tap doctor >"$OUT/doctor.json"
echo "Run $RUN; output $OUT"
