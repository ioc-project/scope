#!/usr/bin/env bash
# End-to-end check of rt-norm-worker: Claude Code -> AgentBridge -> Codex -> rt-norm -> Neo4j.
#
# From the SCOPE root:
#   bash backend/harness-tap/e2e-agentbridge-rt.sh [--with-muse] [--late] [--keep]
#
# Same scenario as e2e-agentbridge.sh (one Claude Code session runs `agentbridge delegate`
# three times: twice with A2A context A, once with context B), but nothing goes through
# the OTel collector or ClickHouse. A local rt-norm receiver is the OTLP endpoint of every
# producer, so each span is normalized into Neo4j as it arrives. The script then reads
# the graph back and checks it.
#
# Nothing is written to ClickHouse. Neo4j gets this run's graph (capture id e2e-<run>);
# the receiver's working RnFact nodes are deleted at the end.
#
# Needs: logged-in `claude` and `codex` (file login), a reachable Neo4j (credentials in
# the repo-root .env, HTTP API on port 7474), gh, jq, openssl, curl, nc, uv, python3.
# AgentBridge v0.7.0 and shadictl v0.6.0 are downloaded and checksum-verified into
# ~/.cache/scope-e2e; nothing on PATH named agentbridge or shadictl is used.
#
# Costs three Claude turns and three Codex turns. --with-muse adds a fourth Claude turn
# (a new Claude session) that delegates to a MUSE echo listener, as e2e-agentbridge.sh
# does, and checks that rt-norm links it: one hop, one Task owned by the MUSE call.
#
# --late runs rt-norm with an idle timeout (IDLE seconds, default 45) instead of none, then
# checks what happens when a session goes quiet and speaks again: the Session is `running`
# during the run; once the timeout expires its RnFact nodes are deleted and it becomes
# `done` while the graph stays as it was; a span that then arrives (a probe span, sent by
# curl) is accepted, logged as late, and puts the session back to `running`; the next
# expiry makes it `done` again, with the same graph. It adds about two idle periods. Keep
# IDLE longer than the quietest gap of the run, or the timer fires mid-run.
#
# MUSE: its telemetry hook (~/.local/share/muse-otel) exports to the endpoint in its own
# config.json, not to OTEL_EXPORTER_OTLP_ENDPOINT. The run uses a copy of the hook whose
# config.json points at rt-norm (MUSE_OTEL_HOOK, read by harness_tap.muse_receiver); the
# installed hook and its config are not changed. The hook sets no ioc.session.id, so the
# whole MUSE leg (its Claude call, AgentBridge, MUSE) goes without one, as in
# e2e-agentbridge.sh. rt-norm keeps such rows in one session-less partition (RnFact keys
# "rn:/"): it must be empty before the run, and it is deleted after it.
set -euo pipefail
umask 077

KEEP=0 WITH_MUSE=0 LATE=0 IDLE=${IDLE:-45}
for arg in "$@"; do
  case $arg in
    --keep) KEEP=1 ;;
    --with-muse) WITH_MUSE=1 ;;
    --late) LATE=1 ;;
    *) echo "Usage: $0 [--with-muse] [--late] [--keep]" >&2; exit 2 ;;
  esac
done

AB_TAG=agntcy-agentbridge-cli-v0.7.0 AB_VER=0.7.0
SHADI_TAG=agntcy-shadi-cli-v0.6.0 SHADI_VER=0.6.0
SLIM_PORT=${SLIM_PORT:-46892}
ROOT=$(pwd -P)
[[ -f $ROOT/AGENTS.md && -d $ROOT/backend/norm ]] || { echo "Run from the SCOPE root." >&2; exit 2; }

# Neo4j credentials come from the infra env file. Override the path with ENV_FILE.
ENV_FILE=${ENV_FILE:-$ROOT/.env}
if [[ -f $ENV_FILE ]]; then
  set -a; . "$ENV_FILE"; set +a
fi
export NEO4J_HOST=${NEO4J_HOST:-localhost} NEO4J_PORT=${NEO4J_PORT:-7687}
NEO4J_HTTP=${NEO4J_HTTP:-http://$NEO4J_HOST:7474}
NEO4J_DB=${NEO4J_DATABASE:-neo4j}

step() { printf '\n== %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null || fail "missing $1"; }

# cypher STATEMENT [JSON-PARAMETERS] -> the first column of the first row ("" if none).
cypher() {
  local params=${2:-'{}'} body
  body=$(jq -n --arg s "$1" --argjson p "$params" '{statements:[{statement:$s,parameters:$p}]}')
  curl -s -m 30 -u "$NEO4J_USERNAME:$NEO4J_PASSWORD" -H 'Content-Type: application/json' \
    "$NEO4J_HTTP/db/$NEO4J_DB/tx/commit" -d "$body" |
    jq -er 'if (.errors | length) > 0 then error(.errors[0].message) else (.results[0].data[0].row[0] // "") end'
}

step "1/6 Preflight"
for c in claude codex gh jq openssl curl nc uv python3; do need "$c"; done
CODEX_BIN=${CODEX_BIN:-$(command -v codex)}
CODEX_AUTH_FILE=${CODEX_AUTH_FILE:-$HOME/.codex/auth.json}
[[ -f $CODEX_AUTH_FILE ]] || fail "no Codex file login at $CODEX_AUTH_FILE"
[[ -n ${NEO4J_USERNAME:-} && -n ${NEO4J_PASSWORD:-} ]] ||
  fail "set NEO4J_USERNAME and NEO4J_PASSWORD (in $ENV_FILE)"
cypher 'RETURN 1' >/dev/null || fail "Neo4j HTTP API not reachable at $NEO4J_HTTP"
if [[ $WITH_MUSE == 1 ]]; then
  need muse
  muse_hook="$HOME/.local/share/muse-otel/muse_otel_hook.py"
  [[ -x $muse_hook ]] && grep -q 'MUSE_OTEL_TRACEPARENT' "$muse_hook" ||
    fail "--with-muse requires the executable, trace-aware MUSE hook (see three-harness-handoff.md)"
  # The hook's config: the first of these files it finds (its own lookup order).
  muse_config=""
  for f in "$(dirname "$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$muse_hook")")/config.json" \
           "$HOME/.config/muse-otel/config.json"; do
    [[ -f $f ]] && { muse_config=$f; break; }
  done
  stale=$(cypher "MATCH (f:RnFact) WHERE f.key STARTS WITH 'rn:/' RETURN count(f)")
  [[ $stale == 0 ]] || fail "$stale session-less RnFact nodes (key rn:/) are left from an earlier run; \
delete them first: MATCH (f:RnFact) WHERE f.key STARTS WITH 'rn:/' DETACH DELETE f"
fi
RT_PORT=${RT_PORT:-4320}
RT=http://127.0.0.1:$RT_PORT
nc -z 127.0.0.1 "$RT_PORT" 2>/dev/null && fail "port $RT_PORT is already in use (set RT_PORT)"
echo "claude $(claude --version | head -1); codex $("$CODEX_BIN" --version | head -1)"

step "2/6 Pinned AgentBridge $AB_VER and shadictl $SHADI_VER"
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

step "3/6 Run directory, rt-norm receiver, identities and local SLIM node"
OUT=$(mktemp -d "${TMPDIR:-/tmp}/scope-e2e-rt.XXXXXX"); OUT=$(cd "$OUT" && pwd -P)
RUN=$(openssl rand -hex 6)
SESSION=e2e-$RUN
T0=$(python3 -c 'import time; print(time.time())')
printf '%s\n' "$RUN" >"$OUT/run-id"
echo "run $RUN; output $OUT"
mkdir -p "$OUT"/{caller,codex,codex-home,profiles}
pids=()
cleanup() {
  for p in ${pids[@]+"${pids[@]}"}; do kill "$p" 2>/dev/null || true; done
  # `uv run` does not always pass the signal to the receiver: stop whatever still
  # listens on the port this script checked was free.
  for p in $(lsof -ti "tcp:$RT_PORT" -sTCP:LISTEN 2>/dev/null || true); do kill "$p" 2>/dev/null || true; done
  rm -f "$OUT/.seed"
  rm -f "$OUT/codex-home/auth.json" "$OUT/codex-home/auth.json.lock" "$OUT/codex-home/auth.lock"
  rm -f "$OUT"/agentbridge-slim-mtls/*.key
  [[ $KEEP == 1 ]] || rm -rf "$OUT/codex-home/sessions"
}
trap cleanup EXIT

# The receiver: every producer below exports straight to it. The idle timeout is off (0)
# so no timer deletes the working facts while the run is still going, except with --late.
RT_IDLE=0
[[ $LATE == 0 ]] || RT_IDLE=$IDLE
(cd "$ROOT/backend" && RT_NORM_DUMP="$OUT/received.jsonl" exec uv run --quiet --package rt-norm-worker rt-norm \
  --host 127.0.0.1 --port "$RT_PORT" --capture-id "e2e-$RUN" --idle-timeout "$RT_IDLE" --queue 100000) \
  >"$OUT/rt-norm.log" 2>&1 &
pids+=($!)
for _ in $(seq 120); do
  nc -z 127.0.0.1 "$RT_PORT" 2>/dev/null && break
  kill -0 "${pids[0]}" 2>/dev/null || break
  sleep 0.5
done
nc -z 127.0.0.1 "$RT_PORT" || { tail -20 "$OUT/rt-norm.log" >&2; fail "rt-norm did not start (see $OUT/rt-norm.log)"; }
echo "rt-norm listening on $RT_PORT (capture e2e-$RUN)"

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

step "4/6 Telemetry settings and Codex listener"
export OTEL_EXPORTER_OTLP_ENDPOINT=$RT OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_LOGS_EXPORTER=otlp OTEL_TRACES_EXPORTER=otlp OTEL_METRICS_EXPORTER=otlp
export OTEL_LOG_USER_PROMPTS=1
export OTEL_LOG_ASSISTANT_RESPONSES=1
export OTEL_TRACES_EXPORT_INTERVAL=1000 OTEL_LOGS_EXPORT_INTERVAL=1000 OTEL_METRIC_EXPORT_INTERVAL=1000
# One SCOPE session per run: a label set here, not a propagated native session ID.
# ioc.agent.id names each side, so one agent stays one Agent node across its
# native sessions (a new A2A context starts a new Codex session).
RESOURCE="test.run.id=$RUN,ioc.session.id=$SESSION"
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
exporter = { otlp-http = { endpoint = "$RT/v1/logs", protocol = "binary" } }
trace_exporter = { otlp-http = { endpoint = "$RT/v1/traces", protocol = "binary" } }
metrics_exporter = { otlp-http = { endpoint = "$RT/v1/metrics", protocol = "binary" } }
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
  --net-allow "127.0.0.1:$RT_PORT" --net-allow api.openai.com:443 --net-allow chatgpt.com:443 \
  --read "$HOME" --read "$ROOT" --write "$OUT" \
  -- agentbridge register --tool e2e-codex --name e2e-codex \
  --slim-endpoint "$SLIM_ENDPOINT") >"$OUT/codex-listener.log" 2>&1 &
pids+=($!)
for _ in $(seq 120); do
  kill -0 "${pids[2]}" 2>/dev/null || break
  if grep -rqs '"e2e-codex"' "$OUT/agentbridge-local" 2>/dev/null; then
    echo "e2e-codex listener ready"
    break
  fi
  sleep 0.5
done
grep -rqs '"e2e-codex"' "$OUT/agentbridge-local" 2>/dev/null || {
  tail -20 "$OUT/codex-listener.log" >&2; fail "e2e-codex listener not ready"; }
if [[ $WITH_MUSE == 1 ]]; then
  # The same echo listener as e2e-agentbridge.sh. Its resource has no ioc.session.id (see
  # the header): the MUSE hook cannot set one, so the whole MUSE leg goes without.
  mkdir -p "$OUT/muse" "$OUT/muse-otel" "$HOME/.local/state/muse-otel"
  # A copy of the installed hook, unchanged, next to a config.json that exports to rt-norm.
  install -m 700 "$muse_hook" "$OUT/muse-otel/muse_otel_hook.py"
  { [[ -n $muse_config ]] && cat "$muse_config" || echo '{}'; } |
    jq --arg e "$RT" '.endpoint = $e' >"$OUT/muse-otel/config.json"
  jq -n --arg src "$ROOT/backend/harness-tap/src" --arg python "$(command -v python3)" \
    --arg hook "$OUT/muse-otel/muse_otel_hook.py" '
    {id:"e2e-muse",bin:"/usr/bin/env",execute:{args:[
      ("PYTHONPATH="+$src),("MUSE_OTEL_HOOK="+$hook),$python,"-m","harness_tap.muse_receiver",
      "--provider","echo","--preset","empty","--disable-shell","--disable-write",
      "--disable-web-tools","--disable-reminders","--disable-request-user-input",
      "--no-foreign-personal-context","--no-session-log","--max-model-steps","1","--","{prompt}"
    ]},result:{kind:"stdout"}}' >"$OUT/profiles/e2e-muse.json"
  (cd "$OUT/muse" && OTEL_RESOURCE_ATTRIBUTES="test.run.id=$RUN-muse" \
    exec shadictl --net-block --net-allow "$SLIM_ENDPOINT" \
    --net-allow "127.0.0.1:$RT_PORT" --read "$HOME" --read "$ROOT" --write "$OUT" \
    --write "$HOME/.local/state/muse-otel" -- agentbridge register \
    --tool e2e-muse --name e2e-muse --slim-endpoint "$SLIM_ENDPOINT") >"$OUT/muse-listener.log" 2>&1 &
  muse_listener=$!
  pids+=("$muse_listener")
  for _ in $(seq 120); do
    kill -0 "$muse_listener" 2>/dev/null || break
    grep -rqs '"e2e-muse"' "$OUT/agentbridge-local" 2>/dev/null && break
    sleep 0.5
  done
  grep -rqs '"e2e-muse"' "$OUT/agentbridge-local" 2>/dev/null || {
    tail -20 "$OUT/muse-listener.log" >&2; fail "e2e-muse listener not ready"; }
  echo "e2e-muse listener ready (MUSE hook copy exports to $RT)"
fi

step "5/6 Claude Code -> agentbridge delegate (A, A, B)"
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
export OTEL_EXPORTER_OTLP_ENDPOINT="$RT" OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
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
  (cd "$OUT/caller" && OTEL_RESOURCE_ATTRIBUTES="$resource" claude -p --output-format json \
    --setting-sources project,local --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    --tools Bash --allowedTools 'Bash(./delegate)' ${resume[@]+"${resume[@]}"} -- \
    'Use Bash to run exactly ./delegate once, without any arguments or other commands. Report its result.') \
    </dev/null >"$OUT/claude-$step.reply" 2>"$OUT/claude-$step.stderr" ||
    fail "Claude call $step failed (see $OUT/claude-$step.stderr)"
  sid=$(jq -er 'select(.is_error == false).session_id' "$OUT/claude-$step.reply") ||
    fail "Claude call $step returned an error"
  [[ -s $OUT/delegate-$step.out ]] || fail "Claude did not run the delegate wrapper on call $step"
}
for call in 1 2 3; do
  run_claude "$call" "$CALLER_RESOURCE"
  echo "call $call: Codex replied: $(tr '\n' ' ' <"$OUT/delegate-$call.out" | cut -c1-120)"
  resume=(--resume "$sid")
done
if [[ $WITH_MUSE == 1 ]]; then
  # A new Claude session keeps the MUSE leg out of the Codex session, as in e2e-agentbridge.sh.
  resume=()
  run_claude muse "test.run.id=$RUN-muse,ioc.agent.id=e2e-caller"
  grep -Fq "echo: Synthetic MUSE probe $TOKEN" "$OUT/delegate-muse.out" ||
    fail "MUSE did not echo the synthetic probe (see $OUT/muse-listener.log)"
  echo "muse: MUSE replied: $(tr '\n' ' ' <"$OUT/delegate-muse.out" | cut -c1-120)"
fi
rm -f "$OUT/.seed"
grep -Fq "$TOKEN" "$OUT/delegate-3.out" && fail "context B recalled the token"
grep -Fq "$TOKEN" "$OUT/delegate-2.out" ||
  echo "note: Codex did not recall the token on the resumed call (the graph check below is the proof)"

step "6/6 Reading the graph back from Neo4j"
# The Session id is derived from the capture id and ioc.session.id, as rt-norm derives it.
# (Not "the newest Session": with --with-muse the MUSE leg makes a newer one.)
want_sid=$(cd "$ROOT/backend" && uv run --quiet --package rt-norm-worker python -c '
import sys; from norm.harness.replay import _Replay
print(_Replay(sys.argv[1], [], [], False).identity("session", "shared", sys.argv[2]))' "e2e-$RUN" "$SESSION")
sid=""
for _ in $(seq 60); do
  sid=$(cypher 'MATCH (s:Session {id: $id}) RETURN s.sessionId' "{\"id\": \"$want_sid\"}") ||
    fail "Neo4j query failed"
  [[ -n $sid ]] && break
  sleep 2
done
[[ -n $sid ]] || { tail -20 "$OUT/rt-norm.log" >&2; fail "no Session reached Neo4j (see $OUT/rt-norm.log)"; }
P="{\"sid\": \"$sid\"}"
tasks_q='MATCH (t:Task)-[:createdBy]->(c), (t)-[:ownedBy]->(o)
  WHERE c.sessionId = $sid AND o.sessionId = $sid AND c <> o RETURN count(DISTINCT t)'
agents_q='MATCH (c:AgentCall {sessionId: $sid})-[:executesAgent]->(g) RETURN count(DISTINCT g)'
sessions_q='MATCH (s:Session {sessionId: $sid}) RETURN count(s)'
calls_q='MATCH (s:Session {sessionId: $sid})-[:hasMASCall]->(m:MASCall)-[:hasAgentCall]->(c:AgentCall)
  RETURN count(DISTINCT c)'
# Spans keep arriving for a few seconds after the last call returns.
tasks=0
for _ in $(seq 30); do
  tasks=$(cypher "$tasks_q" "$P")
  [[ $tasks -ge 3 ]] && break
  sleep 2
done
agents=$(cypher "$agents_q" "$P")
sessions=$(cypher "$sessions_q" "$P")
echo "session $sid: sessions $sessions, agents $agents, delegation tasks $tasks"
[[ $sessions == 1 ]] || fail "expected one Session, found $sessions"
[[ $agents == 2 ]] || fail "expected two Agents (e2e-caller, e2e-codex), found $agents"
[[ $tasks == 3 ]] || fail "expected three delegation Tasks (createdBy caller, ownedBy Codex), found $tasks"
echo "agent calls linked to the Session: $(cypher "$calls_q" "$P")"

if [[ $WITH_MUSE == 1 ]]; then
  # The MUSE leg, as e2e-agentbridge.sh checks it, but from what rt-norm received and the
  # graph it wrote: exact Claude tool -> send -> receive -> MUSE turn ancestry in the
  # handoff's trace, then one Task created by the Claude call and owned by the MUSE call.
  IFS=$'\t' read -r _ muse_context muse_parent <"$OUT/muse-handoff.tsv"
  muse_trace=${muse_parent:3:32}
  [[ $muse_trace =~ ^[0-9a-f]{32}$ ]] || fail "invalid MUSE handoff trace ID"
  muse_turn=""
  for _ in $(seq 30); do # the MUSE hook exports from a detached process: give it time
    muse_turn=$(jq -rs --arg trace "$muse_trace" --arg parent "${muse_parent:36:16}" --arg context "$muse_context" '
      [.[] | select(.kind == "trace") | .rows[] | select(.TraceId == $trace)] |
      (map({key: .SpanId, value: .}) | from_entries) as $by |
      [.[] | select(.ServiceName == "muse-code" and .SpanName == "turn") |
        $by[.ParentSpanId] as $receive | $by[$receive.ParentSpanId] as $send |
        select($receive.SpanName == "agentbridge.a2a.receive" and
               $receive.SpanAttributes["a2a.context_id"] == $context and
               $send.SpanName == "agentbridge.a2a.send" and $send.ParentSpanId == $parent and
               $by[$parent].SpanName == "claude_code.tool.execution") | .SpanId] |
      if length == 1 then .[0] else "" end' "$OUT/received.jsonl")
    [[ -n $muse_turn ]] && break
    sleep 1
  done
  [[ -n $muse_turn ]] ||
    fail "rt-norm did not receive a MUSE turn with exact Claude tool -> send -> receive -> turn ancestry"
  muse_q='MATCH (t:Task)-[:ownedBy]->(o:AgentCall {spanId: $turn})-[:executesAgent]->(m:Agent)
    MATCH (t)-[:createdBy]->(c:AgentCall)-[:executesAgent]->(a:Agent)
    WHERE m.name STARTS WITH "muse-code" AND a.name STARTS WITH "claude-code"
    RETURN count(DISTINCT t)'
  muse_tasks=0
  for _ in $(seq 15); do
    muse_tasks=$(cypher "$muse_q" "{\"turn\": \"$muse_turn\"}")
    [[ $muse_tasks -ge 1 ]] && break
    sleep 2
  done
  [[ $muse_tasks == 1 ]] ||
    fail "expected one MUSE Task (createdBy the Claude call, ownedBy the MUSE turn), found $muse_tasks"
  echo "MUSE: exact span ancestry; one Task createdBy the Claude call, ownedBy the MUSE turn $muse_turn"
fi

if [[ $LATE == 1 ]]; then
  step "Late span after the idle timeout (${IDLE}s)"
  status_q='MATCH (s:Session {sessionId: $sid}) RETURN s.status'
  nodes_q='MATCH (n {sessionId: $sid}) RETURN count(n)'
  edges_q='MATCH ({sessionId: $sid})-[r]->() RETURN count(r)'
  facts_q='MATCH (f:RnFact) WHERE f.key STARTS WITH $p RETURN count(f)'
  FP="{\"p\": \"rn:$SESSION/\"}"
  wait_for() { # seconds, then a command that succeeds when the wait is over
    local end=$((SECONDS + $1)); shift
    while ((SECONDS < end)); do "$@" && return 0; sleep 2; done
    "$@"
  }
  facts_gone() { [[ $(cypher "$facts_q" "$FP") == 0 ]]; }
  status_is() { [[ $(cypher "$status_q" "$P") == "$1" ]]; }
  [[ $(cypher "$status_q" "$P") == running || $(cypher "$status_q" "$P") == done ]] ||
    fail "the Session has no status"
  nodes_before=$(cypher "$nodes_q" "$P"); edges_before=$(cypher "$edges_q" "$P")
  echo "graph of the session: $nodes_before nodes, $edges_before edges; status $(cypher "$status_q" "$P")"

  echo "waiting for the first expiry..."
  wait_for $((IDLE + 90)) facts_gone || fail "the working facts were not deleted after the idle timeout"
  status_is done || fail "after expiry the status is '$(cypher "$status_q" "$P")', expected done (placeholders left? see $OUT/rt-norm.log)"
  [[ $(cypher "$nodes_q" "$P") == "$nodes_before" && $(cypher "$edges_q" "$P") == "$edges_before" ]] ||
    fail "expiry changed the graph of the session"
  echo "expired: facts deleted, status done, graph unchanged"

  # A span of the same session, after its facts are gone. A plain span: it makes no node
  # of its own, so a changed graph would mean the late span damaged what was there.
  now=$(python3 -c 'import time; print(int(time.time() * 1e9))')
  jq -n --arg s "$SESSION" --arg run "$RUN" --arg t "$(openssl rand -hex 16)" --arg id "$(openssl rand -hex 8)" \
    --argjson now "$now" '
    def attr($k; $v): {key: $k, value: {stringValue: $v}};
    {resourceSpans: [{
      resource: {attributes: [attr("service.name"; "claude-code"), attr("ioc.session.id"; $s),
                              attr("ioc.agent.id"; "e2e-caller"), attr("test.run.id"; $run)]},
      scopeSpans: [{scope: {name: "e2e.late"}, spans: [{
        traceId: $t, spanId: $id, name: "late.probe", kind: 1,
        startTimeUnixNano: ($now | tostring), endTimeUnixNano: (($now + 1000000) | tostring)}]}]}]}' |
    curl -s -m 10 -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -d @- "$RT/v1/traces" |
    grep -q 200 || fail "rt-norm did not accept the late span"
  wait_for 30 status_is running || fail "a late span did not put the session back to running (status '$(cypher "$status_q" "$P")')"
  grep -q "sent a span after its working facts were deleted" "$OUT/rt-norm.log" ||
    fail "rt-norm did not log the late span"
  [[ $(cypher "$nodes_q" "$P") == "$nodes_before" && $(cypher "$edges_q" "$P") == "$edges_before" ]] ||
    fail "the late span changed the graph of the session"
  echo "late span: accepted and logged, status running again, graph unchanged"

  echo "waiting for the second expiry..."
  wait_for $((IDLE + 90)) facts_gone || fail "the facts of the late span were not deleted"
  wait_for 30 status_is done || fail "after the second expiry the status is '$(cypher "$status_q" "$P")', expected done"
  [[ $(cypher "$nodes_q" "$P") == "$nodes_before" && $(cypher "$edges_q" "$P") == "$edges_before" ]] ||
    fail "the second expiry changed the graph of the session"
  echo "second expiry: status done, graph unchanged ($nodes_before nodes, $edges_before edges)"
fi

# The receiver's own bookkeeping: spans accepted, none dropped for a malformed body.
for p in $(lsof -ti "tcp:$RT_PORT" -sTCP:LISTEN 2>/dev/null || true); do kill -TERM "$p" 2>/dev/null || true; done
sleep 2
grep -E '^rows ' "$OUT/rt-norm.log" | tail -1 || true
if grep -q 'ERROR' "$OUT/rt-norm.log"; then fail "rt-norm logged errors (see $OUT/rt-norm.log)"; fi

# The working facts are only the receiver's scratch space; the graph stays.
cypher 'MATCH (f:RnFact) WHERE f.key STARTS WITH $p DETACH DELETE f RETURN 0' \
  "{\"p\": \"rn:$SESSION/\"}" >/dev/null || true
if [[ $WITH_MUSE == 1 ]]; then # the session-less partition, checked empty at the start
  cypher "MATCH (f:RnFact) WHERE f.key STARTS WITH 'rn:/' DETACH DELETE f RETURN 0" >/dev/null || true
fi

printf '\nPASS run %s\n  capture: %s\n' "$RUN" "$OUT"
cat <<EOF
  View it at http://localhost:7474:
    MATCH (s:Session {sessionId: "$sid"})-[:hasMASCall]->(:MASCall)-[:hasAgentCall]->(a)-[:executesAgent]->(g)
    OPTIONAL MATCH (t:Task)-[d:createdBy|ownedBy]->(a)
    OPTIONAL MATCH (a)-[:hasLLMCall|hasToolCall]->(c)
    RETURN s, a, g, t, d, c
  Not checked here: the SCOPE dashboard. Look for the session before calling it a live pass.
EOF
