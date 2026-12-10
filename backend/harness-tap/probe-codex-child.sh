#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $# == 0 ]]
out=${PROBE_OUT:?}
sidfile="$out/codex.session"
if [[ -f $sidfile ]]; then
  step=2
  resume=(resume "$(cat "$sidfile")")
  prompt='Use no tools. Reply only with the synthetic token from the previous turn, or UNKNOWN if absent.'
else
  step=1
  resume=()
  prompt='Use no tools. Remember the synthetic token mint-7219 for this conversation. Reply only OK.'
fi
parent=${TRACEPARENT:-}
if [[ ! $parent =~ ^00-[a-f0-9]{32}-[a-f0-9]{16}-[a-f0-9]{2}$ ]]; then
  parent=missing-or-invalid
fi
printf '%s\t%s\n' "$step" "$parent" >>"$out/handoffs.tsv"
# This is an explicit test label, not a propagated trace parent.
run=$(cat "$out/run-id")
export OTEL_RESOURCE_ATTRIBUTES="test.run.id=$run,ioc.session.id=harness-probe-$run"
cd "$out/codex"
"${CODEX_BIN:?}" exec --dangerously-bypass-hook-trust --skip-git-repo-check --json \
  ${resume[@]+"${resume[@]}"} -- "$prompt" </dev/null \
  >"$out/child-$step.pending" 2>"$out/child-$step.stderr"
sid=$(jq -er 'select(.type=="thread.started").thread_id' "$out/child-$step.pending")
if [[ $step == 1 ]]; then
  printf '%s\n' "$sid" >"$sidfile"
else
  [[ $sid == "$(cat "$sidfile")" ]] || { echo "Codex thread changed" >&2; exit 1; }
fi
mv "$out/child-$step.pending" "$out/child-$step.jsonl"
jq -er 'select(.item.type=="agent_message").item.text' "$out/child-$step.jsonl"
