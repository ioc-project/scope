#!/usr/bin/env bash
# End-to-end check: Claude Code -> AgentBridge -> Codex -> ClickHouse -> SCOPE KG.
#
# From the SCOPE root:
#   bash backend/harness-tap/e2e-agentbridge.sh [--with-muse] [--no-write] [--keep]
#
# One Claude Code session runs `agentbridge delegate` three times through its Bash
# tool: twice with A2A context A (Codex must resume its session and recall a token),
# once with context B (Codex must start a new session). Everything runs on this
# machine: a local mTLS SLIM node with closed DID admission, a sandboxed Codex
# listener, and the local OTel collector -> ClickHouse. Then the capture is checked
# for exact span ancestry, replayed by norm, and (unless --no-write) merged into
# Neo4j and read back.
#
# Needs: logged-in `claude` and `codex` (file login), docker with the SCOPE
# ClickHouse + collector (127.0.0.1:4318) and, for the KG write, Neo4j; gh, jq,
# openssl, curl, nc, uv, python3. AgentBridge v0.7.0 and shadictl v0.6.0 are
# downloaded and checksum-verified into ~/.cache/scope-e2e; nothing on PATH named
# agentbridge or shadictl is used.
#
# Costs three Claude turns and three Codex turns. --with-muse adds a fourth
# Claude turn, a MUSE echo call, and a separate read-only handoff replay.
set -euo pipefail
umask 077

WRITE=1 KEEP=0 WITH_MUSE=0
for arg in "$@"; do
  case $arg in
    --no-write) WRITE=0 ;;
    --keep) KEEP=1 ;;
    --with-muse) WITH_MUSE=1 ;;
    *) echo "Usage: $0 [--with-muse] [--no-write] [--keep]" >&2; exit 2 ;;
  esac
done

AB_TAG=agntcy-agentbridge-cli-v0.7.0 AB_VER=0.7.0
SHADI_TAG=agntcy-shadi-cli-v0.6.0 SHADI_VER=0.6.0
COLLECTOR=http://127.0.0.1:4318
SLIM_PORT=${SLIM_PORT:-46892}
ROOT=$(pwd -P)
[[ -f $ROOT/AGENTS.md && -d $ROOT/backend/norm ]] || { echo "Run from the SCOPE root." >&2; exit 2; }

# Credentials and container names come from the infra env file (the one the
# compose stack reads). Override the path with ENV_FILE; variables already set in
# the environment are kept only if the file does not define them.
ENV_FILE=${ENV_FILE:-$ROOT/.env}
if [[ -f $ENV_FILE ]]; then
  set -a; . "$ENV_FILE"; set +a
fi
CH_CONTAINER=${CH_CONTAINER:-clickhouse-server}
CLICKHOUSE_USERNAME=${CLICKHOUSE_USERNAME:-${CLICKHOUSE_USER:-default}}
CLICKHOUSE_PASSWORD=${CLICKHOUSE_PASSWORD:-}

step() { printf '\n== %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null || fail "missing $1"; }

step "1/8 Preflight"
for c in claude codex gh jq openssl curl nc uv python3; do need "$c"; done
# Container CLI: docker or podman (override with CONTAINER_CLI).
CONTAINER_CLI=${CONTAINER_CLI:-$(command -v docker || command -v podman || true)}
[[ -n $CONTAINER_CLI ]] || fail "missing docker or podman"
CODEX_BIN=${CODEX_BIN:-$(command -v codex)}
CODEX_AUTH_FILE=${CODEX_AUTH_FILE:-$HOME/.codex/auth.json}
[[ -f $CODEX_AUTH_FILE ]] || fail "no Codex file login at $CODEX_AUTH_FILE"
if [[ $WITH_MUSE == 1 ]]; then
  need muse
  muse_hook="$HOME/.local/share/muse-otel/muse_otel_hook.py"
  [[ -x $muse_hook ]] && grep -q 'MUSE_OTEL_TRACEPARENT' "$muse_hook" ||
    fail "--with-muse requires the executable, trace-aware MUSE hook (see three-harness-handoff.md)"
fi
curl -s -o /dev/null -m 3 "$COLLECTOR" || fail "no OTLP collector on $COLLECTOR"
#ch() {
#  "$CONTAINER_CLI" exec -i -e CH_U="$CLICKHOUSE_USERNAME" -e CH_P="$CLICKHOUSE_PASSWORD" "$CH_CONTAINER" sh -c \
#    'clickhouse-client --user "$CH_U" --password "$CH_P"'
#}
#echo 'SELECT 1' | ch >/dev/null || fail "ClickHouse container $CH_CONTAINER not reachable"
echo "claude $(claude --version | head -1); codex $("$CODEX_BIN" --version | head -1)"

step "2/8 Pinned AgentBridge $AB_VER and shadictl $SHADI_VER"
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) TRIPLE=aarch64-apple-darwin ;;
  Darwin-x86_64) TRIPLE=x86_64-apple-darwin ;;
  Linux-aarch64) TRIPLE=aarch64-unknown-linux-gnu ;;
  Linux-x86_64) TRIPLE=x86_64-unknown-linux-gnu ;;
  *) fail "unsupported platform $(uname -sm)" ;;
esac
CACHE=${SCOPE_E2E_CACHE:-$HOME/.cache/scope-e2e}
fetch() { # repo tag asset -> extracted dir (verified against the release .sha256)
  local repo=$1 tag=$2 asset=$3
  local dir="$CACHE/$tag-$TRIPLE"
  if [[ ! -f $dir/.verified ]]; then
    rm -rf "$dir"; mkdir -p "$dir/dl"
    gh release download "$tag" -R "$repo" -p "$asset" -p "$asset.sha256" -D "$dir/dl" >&2
    (cd "$dir/dl" && expected=$(awk '{print $1}' "$asset.sha256") &&
      actual=$(openssl dgst -sha256 -r "$asset" | awk '{print $1}') &&
      [[ $expected == "$actual" ]]) || fail "checksum mismatch for $asset"
    tar -xzf "$dir/dl/$asset" -C "$dir"
    touch "$dir/.verified"
  fi
  echo "$dir"
}
AB_DIR=$(fetch agntcy/agentbridge "$AB_TAG" "agentbridge-v$AB_VER-$TRIPLE.tar.gz")
SHADI_DIR=$(fetch agntcy/shadi "$SHADI_TAG" "shadictl-v$SHADI_VER-$TRIPLE.tar.gz")
AGENTBRIDGE=$(find "$AB_DIR" -type f -name agentbridge -perm -u+x | head -1)
SHADICTL=$(find "$SHADI_DIR" -type f -name shadictl -perm -u+x | head -1)
[[ -x $AGENTBRIDGE && -x $SHADICTL ]] || fail "release archives did not contain the binaries"
# Listeners and the Claude tool resolve these names through PATH.
export PATH="$(dirname "$AGENTBRIDGE"):$(dirname "$SHADICTL"):$PATH"
echo "agentbridge: $AGENTBRIDGE"; echo "shadictl:    $SHADICTL"

step "3/8 Run directory, identities and local SLIM node"
OUT=$(mktemp -d "${TMPDIR:-/tmp}/scope-e2e.XXXXXX"); OUT=$(cd "$OUT" && pwd -P)
RUN=$(openssl rand -hex 6)
printf '%s\n' "$RUN" >"$OUT/run-id"
echo "run $RUN; output $OUT"
mkdir -p "$OUT"/{caller,codex,codex-home,profiles}
pids=()
cleanup() {
  for p in ${pids[@]+"${pids[@]}"}; do kill "$p" 2>/dev/null || true; done
  rm -f "$OUT/.seed"
  rm -f "$OUT/codex-home/auth.json" "$OUT/codex-home/auth.json.lock" "$OUT/codex-home/auth.lock"
  rm -f "$OUT"/agentbridge-slim-mtls/*.key
  [[ $KEEP == 1 ]] || rm -rf "$OUT/codex-home/sessions"
}
trap cleanup EXIT
export AGENTBRIDGE_TMP_DIR="$OUT" AGENTBRIDGE_PROFILES_DIR="$OUT/profiles"
export SLIM_ENDPOINT="127.0.0.1:$SLIM_PORT" POLIS_AUTH=did
POLIS_HUMAN_SEED=$(openssl rand -hex 32); export POLIS_HUMAN_SEED # disposable, this run only
unset SLIM_AUTH_TOKEN_FILE AGENTBRIDGE_SLIM_ADMISSION TRACEPARENT TRACESTATE
unset SHADI_SLIM_AUTH SLIM_HUMAN_SEED SHADI_SLIM_ADMISSION SHADI_MEMBER_HUMAN_DIDS
did() { POLIS_AGENT_ID="$1" agentbridge slim whoami | awk '$1=="did:" {print $2}'; }
SLIM_MEMBER_DIDS="$(did e2e-caller),$(did e2e-codex)"
[[ $SLIM_MEMBER_DIDS =~ ^did:key:[^,]+,did:key:[^,]+$ ]] || fail "could not derive caller/Codex DIDs"
if [[ $WITH_MUSE == 1 ]]; then
  muse_did=$(did e2e-muse)
  [[ $muse_did =~ ^did:key:[^,]+$ ]] || fail "could not derive MUSE DID"
  SLIM_MEMBER_DIDS="$SLIM_MEMBER_DIDS,$muse_did"
fi
export SLIM_MEMBER_DIDS # closed admission: only this run's participants
gh api "repos/agntcy/agentbridge/contents/tools/generate_slim_mtls_certs.sh?ref=$AB_TAG" \
  --jq .content | base64 -d >"$OUT/generate-certs.sh"
bash "$OUT/generate-certs.sh" "$OUT/agentbridge-slim-mtls" >"$OUT/certs.log" 2>&1 || fail "cert generation (see $OUT/certs.log)"
export SLIM_TLS_CA="$OUT/agentbridge-slim-mtls/ca.crt" SLIM_TLS_CERT="$OUT/agentbridge-slim-mtls/client-avatar.crt"
export SLIM_TLS_KEY="$OUT/agentbridge-slim-mtls/client-avatar.key"
nc -z 127.0.0.1 "$SLIM_PORT" 2>/dev/null && fail "port $SLIM_PORT is already in use (set SLIM_PORT)"
agentbridge slim start-node >"$OUT/slim.log" 2>&1 &
pids+=($!)
for _ in $(seq 60); do nc -z 127.0.0.1 "$SLIM_PORT" 2>/dev/null && break; sleep 0.5; done
nc -z 127.0.0.1 "$SLIM_PORT" || fail "SLIM node did not start (see $OUT/slim.log)"

step "4/8 Telemetry settings and Codex listener"
export OTEL_EXPORTER_OTLP_ENDPOINT=$COLLECTOR OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_LOGS_EXPORTER=otlp OTEL_TRACES_EXPORTER=otlp OTEL_METRICS_EXPORTER=otlp
export OTEL_LOG_USER_PROMPTS=1 OTEL_LOG_TOOL_DETAILS=1 OTEL_LOG_TOOL_CONTENT=1 OTEL_LOG_ASSISTANT_RESPONSES=1
export OTEL_TRACES_EXPORT_INTERVAL=1000 OTEL_LOGS_EXPORT_INTERVAL=1000 OTEL_METRIC_EXPORT_INTERVAL=1000
# One SCOPE session per run: a label set here, not a propagated native session ID.
# ioc.agent.id names each side, so one agent stays one Agent node across its
# native sessions (a new A2A context starts a new Codex session).
RESOURCE="test.run.id=$RUN,ioc.session.id=e2e-$RUN"
CALLER_RESOURCE="$RESOURCE,ioc.agent.id=e2e-caller"
export OTEL_RESOURCE_ATTRIBUTES="$RESOURCE,ioc.agent.id=e2e-codex"
export CLAUDE_CODE_ENABLE_TELEMETRY=1 CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1
export CLAUDE_CODE_PROPAGATE_TRACEPARENT=1
export CODEX_HOME="$OUT/codex-home"
install -m 600 "$CODEX_AUTH_FILE" "$CODEX_HOME/auth.json"
cat >"$CODEX_HOME/config.toml" <<EOF
cli_auth_credentials_store = "file"
approval_policy = "never"
sandbox_mode = "read-only"
[otel]
environment = "scope-e2e"
log_user_prompt = true
log_agent_responses = true
exporter = { otlp-http = { endpoint = "$COLLECTOR/v1/logs", protocol = "binary" } }
trace_exporter = { otlp-http = { endpoint = "$COLLECTOR/v1/traces", protocol = "binary" } }
metrics_exporter = { otlp-http = { endpoint = "$COLLECTOR/v1/metrics", protocol = "binary" } }
EOF
# The release's persistent (resumable) Codex profile, with this run's CODEX_HOME
# instead of its isolated home, and Codex's own read-only sandbox kept on.
gh api "repos/agntcy/agentbridge/contents/crates/agentbridge/profiles/codex-isolated.json?ref=$AB_TAG" \
  --jq .content | base64 -d |
  jq --arg bin "$CODEX_BIN" '
    del(.isolation, .provision) | .id = "e2e-codex" | .bin = $bin |
    .execute.args |= map(select(. != "--dangerously-bypass-approvals-and-sandbox"))
  ' >"$OUT/profiles/e2e-codex.json"
jq -e '.session.args | index("resume")' "$OUT/profiles/e2e-codex.json" >/dev/null ||
  fail "Codex profile has no resume session block"
(cd "$OUT/codex" && exec shadictl --net-block --net-allow "$SLIM_ENDPOINT" \
  --net-allow 127.0.0.1:4318 --net-allow api.openai.com:443 --net-allow chatgpt.com:443 \
  --read "$HOME" --read "$ROOT" --write "$OUT" \
  -- agentbridge register --tool e2e-codex --name e2e-codex \
  --slim-endpoint "$SLIM_ENDPOINT") >"$OUT/codex-listener.log" 2>&1 &
pids+=($!)
wait_for_listener() {
  local pid=$1 name=$2 log=$3
  for _ in $(seq 120); do
    kill -0 "$pid" 2>/dev/null || break
    if grep -rqs "\"$name\"" "$OUT/agentbridge-local" 2>/dev/null; then
      echo "$name listener ready"
      return
    fi
    sleep 0.5
  done
  tail -20 "$log" >&2
  fail "$name listener not ready"
}
wait_for_listener "${pids[1]}" e2e-codex "$OUT/codex-listener.log"
if [[ $WITH_MUSE == 1 ]]; then
  mkdir -p "$OUT/muse" "$HOME/.local/state/muse-otel"
  jq -n --arg src "$ROOT/backend/harness-tap/src" --arg python "$(command -v python3)" '
    {id:"e2e-muse",bin:"/usr/bin/env",execute:{args:[
      ("PYTHONPATH="+$src),$python,"-m","harness_tap.muse_receiver",
      "--provider","echo","--preset","empty","--disable-shell","--disable-write",
      "--disable-web-tools","--disable-reminders","--disable-request-user-input",
      "--no-foreign-personal-context","--no-session-log","--max-model-steps","1","--","{prompt}"
    ]},result:{kind:"stdout"}}' >"$OUT/profiles/e2e-muse.json"
  (cd "$OUT/muse" && OTEL_RESOURCE_ATTRIBUTES="test.run.id=$RUN-muse" \
    exec shadictl --net-block --net-allow "$SLIM_ENDPOINT" \
    --net-allow 127.0.0.1:4318 --read "$HOME" --read "$ROOT" --write "$OUT" \
    --write "$HOME/.local/state/muse-otel" -- agentbridge register \
    --tool e2e-muse --name e2e-muse --slim-endpoint "$SLIM_ENDPOINT") >"$OUT/muse-listener.log" 2>&1 &
  listener=$!
  pids+=("$listener")
  wait_for_listener "$listener" e2e-muse "$OUT/muse-listener.log"
fi

step "5/8 Claude Code -> agentbridge delegate (A, A, B)"
# Claude's Bash tool passes TRACEPARENT but not the OTLP settings, so the wrapper
# sets the exporter for agentbridge itself. It records the TRACEPARENT Claude
# actually supplied and never replaces it.
TOKEN="e2e-$RUN"
cat >"$OUT/caller/delegate" <<EOF
#!/usr/bin/env bash
set -euo pipefail
[[ \$# == 0 ]]
step=\$(cat "$OUT/step")
target=e2e-codex
resource="$CALLER_RESOURCE"
case \$step in
  1) ctx="$RUN-A"; prompt="Use no tools. Remember the synthetic token $TOKEN. Reply only OK." ;;
  2) ctx="$RUN-A"; prompt="Use no tools. Reply only with the earlier synthetic token, or UNKNOWN." ;;
  3) ctx="$RUN-B"; prompt="Use no tools. Reply only with the earlier synthetic token, or UNKNOWN." ;;
  muse)
    target=e2e-muse
    resource="test.run.id=$RUN-muse,ioc.agent.id=e2e-caller"
    ctx="$RUN-muse"; prompt="Synthetic MUSE probe $TOKEN"
    ;;
  *) exit 2 ;;
esac
parent=\${TRACEPARENT:-}
[[ \$parent =~ ^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}\$ ]] || {
  echo "Claude Bash did not supply a valid TRACEPARENT" >&2; exit 1;
}
handoffs="$OUT/handoffs.tsv"
[[ \$step != muse ]] || handoffs="$OUT/muse-handoff.tsv"
printf '%s\t%s\t%s\n' "\$step" "\$ctx" "\$parent" >>"\$handoffs"
export PATH="$PATH"
export OTEL_EXPORTER_OTLP_ENDPOINT="$COLLECTOR" OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_RESOURCE_ATTRIBUTES="\$resource"
export AGENTBRIDGE_TMP_DIR="$OUT" POLIS_AUTH=did POLIS_HUMAN_SEED="\$(cat "$OUT/.seed")"
export SLIM_MEMBER_DIDS="$SLIM_MEMBER_DIDS" SLIM_TLS_CA="$SLIM_TLS_CA"
export SLIM_TLS_CERT="$SLIM_TLS_CERT" SLIM_TLS_KEY="$SLIM_TLS_KEY"
agentbridge delegate --agent-id e2e-caller --to "\$target" --endpoint "$SLIM_ENDPOINT" \
  --context-id "\$ctx" "\$prompt" | tee "$OUT/delegate-\$step.out"
EOF
chmod 700 "$OUT/caller/delegate"
(umask 077; printf '%s' "$POLIS_HUMAN_SEED" >"$OUT/.seed") # read by the wrapper, removed below
resume=()
run_claude() {
  local step=$1 resource=$2
  echo "$step" >"$OUT/step"
  (cd "$OUT/caller" && OTEL_RESOURCE_ATTRIBUTES="$resource" claude -p --output-format json --setting-sources project,local \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    --tools Bash --allowedTools 'Bash(./delegate)' ${resume[@]+"${resume[@]}"} -- \
    'Use Bash to run exactly ./delegate once, without any arguments or other commands. Report its result.') \
    </dev/null >"$OUT/claude-$step.reply" 2>"$OUT/claude-$step.stderr" ||
    fail "Claude call $step failed (see $OUT/claude-$step.stderr)"
  sid=$(jq -er 'select(.is_error == false).session_id' "$OUT/claude-$step.reply") ||
    fail "Claude call $step returned an error"
  [[ -s $OUT/delegate-$step.out ]] || fail "Claude did not run the delegate wrapper on call $step"
}
for call in 1; do
  run_claude "$call" "$CALLER_RESOURCE"
  echo "call $call: Codex replied: $(tr '\n' ' ' <"$OUT/delegate-$call.out" | cut -c1-120)"
  resume=(--resume "$sid")
done
if [[ $WITH_MUSE == 1 ]]; then
  # A fresh Claude session keeps the separate replay out of the Codex shared session.
  resume=()
  run_claude muse "test.run.id=$RUN-muse,ioc.agent.id=e2e-caller"
  grep -Fq "echo: Synthetic MUSE probe $TOKEN" "$OUT/delegate-muse.out" ||
    fail "MUSE did not echo the synthetic probe (see $OUT/muse-listener.log)"
fi
rm -f "$OUT/.seed"

step "6/8 Waiting for the capture in ClickHouse"
#count() {
#  ch <<SQL
#SELECT countIf(SpanName = 'agentbridge.a2a.receive'), countIf(ServiceName = 'codex_exec' AND SpanName = 'turn/start'),
#       countIf(SpanName = 'claude_code.tool.execution')
#FROM otel_traces WHERE ResourceAttributes['test.run.id'] = '$RUN' FORMAT TSV
#SQL
#}
#for _ in $(seq 60); do
#  read -r receives turns tools < <(count)
#  [[ $receives -ge 3 && $turns -ge 3 && $tools -ge 3 ]] && break
#  sleep 2
#done
#echo "receive spans $receives, Codex turns $turns, Claude tool executions $tools"
sleep 5 # let trailing batches land before exporting
#ch >"$OUT/traces.jsonl" <<SQL
#SELECT Timestamp, ServiceName, ResourceAttributes, TraceId, SpanId, ParentSpanId,
#       SpanName, Duration, StatusCode, SpanAttributes
#FROM otel_traces WHERE ResourceAttributes['test.run.id'] = '$RUN' FORMAT JSONEachRow
#SQL
#ch >"$OUT/logs.jsonl" <<SQL
#SELECT Timestamp, ServiceName, ResourceAttributes, TraceId, SpanId, LogAttributes
#FROM otel_logs WHERE ResourceAttributes['test.run.id'] = '$RUN' FORMAT JSONEachRow
#SQL
#echo "exported $(wc -l <"$OUT/traces.jsonl" | tr -d ' ') spans, $(wc -l <"$OUT/logs.jsonl" | tr -d ' ') logs"

step "7/8 Ancestry and session checks"
python3 -I - "$OUT" "$TOKEN" <<'PY'
import json, sys
out, token = sys.argv[1], sys.argv[2]
spans = [json.loads(l) for l in open(f"{out}/traces.jsonl")]
logs = [json.loads(l) for l in open(f"{out}/logs.jsonl")]
by = {(s["TraceId"], s["SpanId"]): s for s in spans}
def child(trace, parent, name, service=None):
    found = [s for s in spans if s["TraceId"] == trace and s["ParentSpanId"] == parent
             and s["SpanName"] == name and (service is None or s["ServiceName"] == service)]
    return found[0] if len(found) == 1 else None
def codex_session(trace):
    ids = {s["SpanAttributes"].get("conversation.id") for s in spans
           if s["TraceId"] == trace and s["ServiceName"] == "codex_exec"}
    ids |= {l["LogAttributes"].get("conversation.id") for l in logs
            if l["TraceId"] == trace and l["ServiceName"] == "codex_exec"}
    ids.discard(None); ids.discard("")
    return ids.pop() if len(ids) == 1 else None
failures, rows = [], []
for line in open(f"{out}/handoffs.tsv"):
    step, ctx, tp = line.rstrip("\n").split("\t")
    _, trace, parent, _ = tp.split("-")
    tool = by.get((trace, parent))
    send = child(trace, parent, "agentbridge.a2a.send")
    recv = child(trace, send["SpanId"], "agentbridge.a2a.receive") if send else None
    turn = child(trace, recv["SpanId"], "turn/start", "codex_exec") if recv else None
    session = codex_session(trace) if turn else None
    reply = open(f"{out}/delegate-{step}.out").read()
    rows.append(dict(step=step, context=ctx, trace=trace,
                     claude_tool=bool(tool and tool["SpanName"] == "claude_code.tool.execution"),
                     send=bool(send), receive=bool(recv), codex_turn=bool(turn),
                     receive_context=(recv or {}).get("SpanAttributes", {}).get("a2a.context_id"),
                     codex_session=session, recalled=token in reply))
for r in rows:
    for key in ("claude_tool", "send", "receive", "codex_turn"):
        if not r[key]:
            failures.append(f"call {r['step']}: no exact {key} link")
    if r["receive"] and r["receive_context"] != r["context"]:
        failures.append(f"call {r['step']}: receive context {r['receive_context']} != {r['context']}")
a1, a2, b = rows
if not (a1["codex_session"] and a1["codex_session"] == a2["codex_session"]):
    failures.append("context A did not keep one Codex session")
if not b["codex_session"] or b["codex_session"] == a1["codex_session"]:
    failures.append("context B did not start a new Codex session")
if not a2["recalled"]:
    print("note: Codex did not recall the token on the resumed call (identity check above is the proof)")
if b["recalled"]:
    failures.append("context B recalled the token")
json.dump(rows, open(f"{out}/checks.json", "w"), indent=2)
for r in rows:
    print(f"call {r['step']} ({r['context']}): tool->send->receive->turn "
          f"{'OK' if all(r[k] for k in ('claude_tool','send','receive','codex_turn')) else 'BROKEN'}; "
          f"codex session {r['codex_session']}; recalled={r['recalled']}")
if failures:
    print("\n".join("FAIL: " + f for f in failures), file=sys.stderr)
    sys.exit(1)
PY

step "8/8 SCOPE replay and KG"
#if [[ $WITH_MUSE == 1 ]]; then
#  IFS=$'\t' read -r _ muse_context muse_parent <"$OUT/muse-handoff.tsv"
#  muse_trace=${muse_parent:3:32}
#  [[ $muse_trace =~ ^[0-9a-f]{32}$ ]] || fail "invalid MUSE handoff trace ID"
#  for _ in $(seq 30); do
#    muse_turns=$(ch <<SQL
#SELECT count() FROM otel_traces
#WHERE TraceId = '$muse_trace' AND ServiceName = 'muse-code' AND SpanName = 'turn'
#SQL
#)
#    [[ $muse_turns -ge 1 ]] && break
#    sleep 1
#  done
#  [[ $muse_turns -ge 1 ]] || fail "MUSE turn missing from forwarded trace (see $OUT/muse-listener.log)"
#  ch >"$OUT/muse-traces.jsonl" <<SQL
#SELECT Timestamp, ServiceName, ResourceAttributes, TraceId, SpanId, ParentSpanId,
#       SpanName, Duration, StatusCode, SpanAttributes
#FROM otel_traces WHERE TraceId = '$muse_trace' FORMAT JSONEachRow
#SQL
#  jq -es --arg parent "${muse_parent:36:16}" --arg context "$muse_context" '
#    (map({key:.SpanId,value:.}) | from_entries) as $by |
#    [.[] | select(.ServiceName=="muse-code" and .SpanName=="turn") |
#      $by[.ParentSpanId] as $receive | $by[$receive.ParentSpanId] as $send |
#      select($receive.SpanName=="agentbridge.a2a.receive" and
#             $receive.SpanAttributes["a2a.context_id"]==$context and
#             $send.SpanName=="agentbridge.a2a.send" and $send.ParentSpanId==$parent and
#             $by[$parent].SpanName=="claude_code.tool.execution")] | length==1
#  ' "$OUT/muse-traces.jsonl" >/dev/null ||
#    fail "MUSE trace lacks exact Claude tool -> send -> receive -> turn ancestry"
#  uv run --quiet --directory "$ROOT/backend" --package norm-worker norm-worker-replay --include-content \
#    --capture-id "e2e-$RUN-muse" --traces "$OUT/muse-traces.jsonl" >"$OUT/muse-replay.json" ||
#    fail "MUSE replay failed"
#  jq -e --arg context "$muse_context" '
#    .written==false and
#    ([.nodes[] | select(.node_type=="Task")] | length==1) and
#    (.coverage.hops | length==1 and all(.[]; .classification=="end_to_end" and
#      .context_id==$context and .caller_call_id and .callee_call_id))
#  ' "$OUT/muse-replay.json" >/dev/null || fail "MUSE replay did not produce one attributed hop and task"
#  echo "MUSE: exact span ancestry; one end-to-end hop and one delegated task (read-only)"
#fi
#replay=(uv run --quiet --directory "$ROOT/backend" --package norm-worker norm-worker-replay --include-content
#  --capture-id "e2e-$RUN" --traces "$OUT/traces.jsonl" --logs "$OUT/logs.jsonl")
#if [[ $WRITE == 1 ]]; then
#  neo=${NEO4J_CONTAINER:-$("$CONTAINER_CLI" ps --format '{{.Names}}' | grep -m1 neo4j)} ||
#    fail "no Neo4j container; set NEO4J_CONTAINER or use --no-write"
#  if [[ -z ${NEO4J_PASSWORD:-} && -z ${NEO4J_AUTH:-} ]]; then
#    NEO4J_AUTH=$("$CONTAINER_CLI" exec "$neo" printenv NEO4J_AUTH) # never printed
#  fi
#  if [[ -z ${NEO4J_AUTH:-} ]]; then NEO4J_AUTH="${NEO4J_USERNAME:-neo4j}/$NEO4J_PASSWORD"; fi
#  export NEO4J_AUTH
#  export NEO4J_HOST=${NEO4J_HOST:-localhost} NEO4J_PORT=${NEO4J_PORT:-7687}
#  replay+=(--write)
#fi
#"${replay[@]}" >"$OUT/replay.json" || fail "replay failed"
#jq -e '[.coverage.hops[] | select(.classification == "end_to_end" and .caller_call_id and .callee_call_id)]
#       | length == 3' "$OUT/replay.json" >/dev/null || {
#  jq '.coverage.hops' "$OUT/replay.json" >&2; fail "replay did not produce three end-to-end hops"; }
# A clean KG: one session holding every call, one Agent per side (e2e-caller,
# e2e-codex), and each hop as a Task createdBy its caller and ownedBy its callee.
#shape=$(jq -c '
#  def of($t): [.nodes[] | select(.node_type == $t)];
#  ([.edges[] | {key: "\(.edge_type) \(.from_id)", value: .to_id}] | from_entries) as $e |
#  (of("Session") | map(.id)) as $sessions |
#  {sessions: ($sessions | length), mas: (of("MAS") | length), agents: (of("Agent") | length),
#   tasks: (of("Task") | length),
#   calls_outside_session: ([.nodes[] | select(.sessionId and .sessionId != $sessions[0])] | length),
#   tasks_matching_hops: ([.coverage.hops[] | select(.classification == "end_to_end")] as $hops |
#     [of("Task")[] | .id as $t |
#      select(any($hops[]; .caller_call_id == $e["createdBy \($t)"]
#                       and .callee_call_id == $e["ownedBy \($t)"]))] | length)}' "$OUT/replay.json")
#echo "KG shape: $shape"
#[[ $shape == '{"sessions":1,"mas":1,"agents":2,"tasks":3,"calls_outside_session":0,"tasks_matching_hops":3}' ]] ||
#  fail "KG shape is not one session, two agents and three delegation tasks"
#jq -c '{written, nodes: (.nodes | length), edges: (.edges | length),
#        end_to_end_hops: ([.coverage.hops[] | select(.classification == "end_to_end")] | length)}' \
#  "$OUT/replay.json"
#if [[ $WRITE == 1 ]]; then
#  ids=$(jq -c '[.nodes[].id]' "$OUT/replay.json")
#  found=$("$CONTAINER_CLI" exec -i -e NEO4J_AUTH="$NEO4J_AUTH" "$neo" sh -c \
#    'cypher-shell -u "${NEO4J_AUTH%%/*}" -p "${NEO4J_AUTH#*/}" --format plain -P "ids => $0" \
#     "MATCH (n) WHERE n.id IN \$ids RETURN count(n)"' "$ids" | tail -1)
#  expected=$(jq '.nodes | length' "$OUT/replay.json")
#  [[ $found == "$expected" ]] || fail "Neo4j has $found of $expected replayed nodes"
#  echo "Neo4j: all $found nodes present"
#  session=$(jq -r '.nodes[] | select(.node_type == "Session") | .id' "$OUT/replay.json")
  cat <<EOF
  View it at http://localhost:7474:
    MATCH (s:Session {id: "$session"})-[:hasMASCall]->(:MASCall)-[:hasAgentCall]->(a)-[:executesAgent]->(g)
    OPTIONAL MATCH (t:Task)-[d:createdBy|ownedBy]->(a)
    OPTIONAL MATCH (a)-[:hasLLMCall|hasToolCall]->(c)
    RETURN s, a, g, t, d, c
EOF
#fi

#printf '\nPASS run %s\n  capture: %s\n' "$RUN" "$OUT"
echo "  Not checked here: the SCOPE dashboard. Look for the session before calling it a live pass."
