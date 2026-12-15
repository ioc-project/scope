#!/usr/bin/env bash
# End-to-end check of rt-norm-worker: Claude Code -> AgentBridge -> Codex -> rt-norm -> Neo4j.
#
# From the SCOPE root:
#   bash backend/harness-tap/e2e-agentbridge-rt.sh [--keep]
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
# Costs three Claude turns and three Codex turns.
set -euo pipefail
umask 077

KEEP=0
for arg in "$@"; do
  case $arg in
    --keep) KEEP=1 ;;
    *) echo "Usage: $0 [--keep]" >&2; exit 2 ;;
  esac
done

AB_TAG=agntcy-agentbridge-cli-v0.7.0 AB_VER=0.7.0
SHADI_TAG=agntcy-shadi-cli-v0.6.0 SHADI_VER=0.6.0
RT_PORT=${RT_PORT:-4320}
RT=http://127.0.0.1:$RT_PORT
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

# The receiver: every producer below exports straight to it. The idle timeout is off so
# no timer deletes the working facts while the run is still going.
(cd "$ROOT/backend" && RT_NORM_DUMP="$OUT/received.jsonl" exec uv run --quiet --package rt-norm-worker rt-norm \
  --host 127.0.0.1 --port "$RT_PORT" --capture-id "e2e-$RUN" --idle-timeout 0 --queue 100000) \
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
case \$step in
  1) ctx="$RUN-A"; prompt="Use no tools. Remember the synthetic token $TOKEN. Reply only OK." ;;
  2) ctx="$RUN-A"; prompt="Use no tools. Reply only with the earlier synthetic token, or UNKNOWN." ;;
  3) ctx="$RUN-B"; prompt="Use no tools. Reply only with the earlier synthetic token, or UNKNOWN." ;;
  *) exit 2 ;;
esac
parent=\${TRACEPARENT:-}
[[ \$parent =~ ^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}\$ ]] || {
  echo "Claude Bash did not supply a valid TRACEPARENT" >&2; exit 1;
}
printf '%s\t%s\t%s\n' "\$step" "\$ctx" "\$parent" >>"$OUT/handoffs.tsv"
export PATH="$PATH"
export OTEL_EXPORTER_OTLP_ENDPOINT="$RT" OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_RESOURCE_ATTRIBUTES="$CALLER_RESOURCE"
export AGENTBRIDGE_TMP_DIR="$OUT" POLIS_AUTH=did POLIS_HUMAN_SEED="\$(cat "$OUT/.seed")"
export SLIM_MEMBER_DIDS="$SLIM_MEMBER_DIDS" SLIM_TLS_CA="$SLIM_TLS_CA"
export SLIM_TLS_CERT="$SLIM_TLS_CERT" SLIM_TLS_KEY="$SLIM_TLS_KEY"
agentbridge delegate --agent-id e2e-caller --to e2e-codex --endpoint "$SLIM_ENDPOINT" \
  --context-id "\$ctx" "\$prompt" | tee "$OUT/delegate-\$step.out"
EOF
chmod 700 "$OUT/caller/delegate"
(umask 077; printf '%s' "$POLIS_HUMAN_SEED" >"$OUT/.seed") # read by the wrapper, removed below
resume=()
run_claude() {
  local step=$1
  echo "$step" >"$OUT/step"
  (cd "$OUT/caller" && OTEL_RESOURCE_ATTRIBUTES="$CALLER_RESOURCE" claude -p --output-format json \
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
  run_claude "$call"
  echo "call $call: Codex replied: $(tr '\n' ' ' <"$OUT/delegate-$call.out" | cut -c1-120)"
  resume=(--resume "$sid")
done
rm -f "$OUT/.seed"
grep -Fq "$TOKEN" "$OUT/delegate-3.out" && fail "context B recalled the token"
grep -Fq "$TOKEN" "$OUT/delegate-2.out" ||
  echo "note: Codex did not recall the token on the resumed call (the graph check below is the proof)"

step "6/6 Reading the graph back from Neo4j"
# The session this run created: the newest Session that started after the script did.
sid=""
for _ in $(seq 60); do
  sid=$(cypher 'MATCH (s:Session) WHERE s.startTime >= $t0 RETURN s.sessionId ORDER BY s.startTime DESC LIMIT 1' \
    "{\"t0\": $T0}") || fail "Neo4j query failed"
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

# The receiver's own bookkeeping: spans accepted, none dropped for a malformed body.
for p in $(lsof -ti "tcp:$RT_PORT" -sTCP:LISTEN 2>/dev/null || true); do kill -TERM "$p" 2>/dev/null || true; done
sleep 2
grep -E '^rows ' "$OUT/rt-norm.log" | tail -1 || true
if grep -q 'ERROR' "$OUT/rt-norm.log"; then fail "rt-norm logged errors (see $OUT/rt-norm.log)"; fi

# The working facts are only the receiver's scratch space; the graph stays.
cypher 'MATCH (f:RnFact) WHERE f.key STARTS WITH $p DETACH DELETE f RETURN 0' \
  "{\"p\": \"rn:$SESSION/\"}" >/dev/null || true

printf '\nPASS run %s\n  capture: %s\n' "$RUN" "$OUT"
cat <<EOF
  View it at http://localhost:7474:
    MATCH (s:Session {sessionId: "$sid"})-[:hasMASCall]->(:MASCall)-[:hasAgentCall]->(a)-[:executesAgent]->(g)
    OPTIONAL MATCH (t:Task)-[d:createdBy|ownedBy]->(a)
    OPTIONAL MATCH (a)-[:hasLLMCall|hasToolCall]->(c)
    RETURN s, a, g, t, d, c
  Not checked here: the SCOPE dashboard. Look for the session before calling it a live pass.
EOF
