#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Forward AgentBridge's trace context to the local MUSE telemetry hook."""

import json
import os
import shlex
import sys
from pathlib import Path

from .ids import parse_traceparent

HOOK = "~/.local/share/muse-otel/muse_otel_hook.py"
# Launch this hook instead of HOOK where MUSE's settings name HOOK. A test run points it at a
# copy of the hook whose config.json exports to another endpoint (the hook reads the
# config.json next to it first); MUSE's settings and the installed hook stay untouched.
HOOK_OVERRIDE = "MUSE_OTEL_HOOK"


def receiver_command(options: list[str], prompt: str) -> list[str]:
    parent = os.environ.get("TRACEPARENT", "").strip().lower()
    if not parent.startswith("00-") or parse_traceparent(parent) is None:
        raise ValueError("expected AgentBridge to supply a valid version-00 TRACEPARENT")

    hook = Path(HOOK).expanduser()
    if not hook.is_file():
        raise ValueError(f"MUSE telemetry hook not found: {hook}")
    settings = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    config = json.loads((settings / "muse" / "settings.json").read_text(encoding="utf-8"))
    hooks = config.get("hooks") if isinstance(config, dict) else None
    if not isinstance(hooks, dict):
        raise ValueError("MUSE settings must define a hooks object")

    launched = Path(os.environ.get(HOOK_OVERRIDE) or hook).expanduser()
    if not launched.is_file():
        raise ValueError(f"{HOOK_OVERRIDE} hook not found: {launched}")
    launch = shlex.join(["env", f"MUSE_OTEL_TRACEPARENT={parent}", str(launched)])
    matched = set()
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            raise ValueError(f"expected a list of MUSE hook groups for {event}")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError(f"invalid MUSE hook group for {event}")
            for step in group["hooks"]:
                if (
                    isinstance(step, dict)
                    and step.get("type") == "command"
                    and step.get("command") in (HOOK, str(hook), shlex.quote(str(hook)))
                ):
                    step["command"] = launch
                    matched.add(event)
    if not {"UserPromptSubmit", "Stop"} <= matched:
        raise ValueError(f"configure {hook} for MUSE UserPromptSubmit and Stop")

    return ["muse", "exec", *options, "-c", f"hooks={json.dumps(hooks)}", "--", prompt]


def main() -> None:
    args = sys.argv[1:]
    if len(args) < 2 or args[-2] != "--":
        sys.exit("usage: python -m harness_tap.muse_receiver [muse exec options] -- PROMPT")
    try:
        command = receiver_command(args[:-2], args[-1])
        os.execvp(command[0], command)
    except (OSError, ValueError) as exc:
        sys.exit(f"MUSE receiver: {exc}")


if __name__ == "__main__":
    main()
