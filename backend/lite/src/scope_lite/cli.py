#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``scope-lite``: run the daemon, ask it how it is, set it up as a service."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import urllib.error
import urllib.request
from dataclasses import replace

from scope_lite import service
from scope_lite.analysis import neo4j_uri
from scope_lite.config import BUNDLED_FAILURE_CONFIG, LiteConfig, default_home, load_env_file

ENV_TEMPLATE = """\
# Read by scope-lite at startup; variables already set in the environment win.
# The graph database (SCOPE Lite keeps the knowledge graph in Neo4j):
NEO4J_URI=bolt://localhost:7687
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=change-me
# The model used by the LLM metrics and by cognitive-failure detection (any OpenAI-compatible endpoint):
# OPENAI_API_KEY=
# LLM_MODEL_NAME=gpt-4o
# LLM_BASE_MODEL_URL_MCE=https://api.openai.com/v1
# Or use the Claude Code installed on this machine (its login, no API key; one `claude -p` process per call):
# SCOPE_LITE_LLM=claude-cli
# SCOPE_LITE_CLAUDE_MODEL=sonnet
# MCE metrics scored by a judge model (AnswerRelevancy, GoalSuccessRate, ...): on, off, or auto (on when a model is set):
# SCOPE_LITE_MCE_JUDGE=auto
# Keep the prompts, replies and tool I/O of Claude Code and Codex in the graph (they must also export them): on or off:
SCOPE_LITE_HARNESS_CONTENT=on
# A session that has been silent this long (seconds) is closed and analysed:
SCOPE_LITE_IDLE_TIMEOUT_SECONDS=120
# Remove sessions older than this many days, and keep at most this many sessions (oldest go first):
SCOPE_LITE_RETENTION_MAX_AGE_DAYS=21
SCOPE_LITE_RETENTION_MAX_SESSIONS=100
# The dashboard (the SCOPE API and the Lite UI) listens here; SCOPE_LITE_UI=off turns it off:
# SCOPE_LITE_UI_PORT=8088
"""


def _load_config(args: argparse.Namespace) -> LiteConfig:
    load_env_file(default_home() / ".env")
    config = LiteConfig.from_env()
    overrides = {k: v for k, v in (("host", getattr(args, "host", None)), ("port", getattr(args, "port", None))) if v}
    return replace(config, **overrides)


def cmd_run(args: argparse.Namespace) -> int:
    config = _load_config(args)
    logging.basicConfig(
        level=os.getenv("SCOPE_LITE_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from scope_lite.daemon import Daemon

    try:
        daemon = Daemon(config)
    except (ValueError, OSError) as exc:  # a bad config file, a port already in use
        logging.getLogger("scope_lite").error("Cannot start: %s", exc)
        return 1
    try:
        from scope.dependencies import get_neo4j_connector

        reachable = get_neo4j_connector().is_connected()
    except Exception:  # noqa: BLE001
        reachable = False
    if not reachable:  # the daemon still takes spans: sessions are normalized once the database is back
        logging.getLogger("scope_lite").warning(
            "Graph database not reachable at %s: sessions wait in the spool and are retried at the next start",
            neo4j_uri(),
        )
    daemon.run_forever()
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    config = _load_config(args)
    try:
        with urllib.request.urlopen(config.health_url, timeout=3) as response:
            print(json.dumps(json.load(response), indent=2))
        return 0
    except (urllib.error.URLError, OSError) as exc:
        print(f"SCOPE Lite is not running at {config.health_url} ({exc})", file=sys.stderr)
        return 1


def cmd_prune(args: argparse.Namespace) -> int:
    """One retention run now, with the configured limits (or the ones given). Use --dry-run to see first."""
    config = _load_config(args)
    overrides = {
        k: v
        for k, v in (
            ("retention_max_age_days", args.max_age_days),
            ("retention_max_sessions", args.max_sessions),
            ("retention_dry_run", True if args.dry_run else None),
        )
        if v is not None
    }
    config = replace(config, **overrides)
    logging.basicConfig(level="INFO", format="%(levelname)s %(name)s: %(message)s")
    from scope_lite.retention import Retention
    from scope_lite.spool import Spool

    retention = Retention(config, Spool(config.spool_dir))
    if not retention.enabled:
        print(
            "No retention limit is set: use --max-age-days / --max-sessions, or SCOPE_LITE_RETENTION_MAX_AGE_DAYS / _MAX_SESSIONS."
        )
        return 2
    report = retention.run_once()
    print(json.dumps(report.summary(), indent=2))
    for item in report.planned:
        print(("would remove " if report.dry_run else "planned ") + f"{item.session.id} ({'+'.join(item.reasons)})")
    for session_id, why in report.errors.items():
        print(f"could not remove {session_id}: {why}", file=sys.stderr)
    return 1 if report.errors else 0


def cmd_init(args: argparse.Namespace) -> int:
    home = default_home()
    home.mkdir(parents=True, exist_ok=True)
    env = home / ".env"
    if not env.exists():
        env.write_text(ENV_TEMPLATE, encoding="utf-8")
        env.chmod(0o600)
        print(f"Wrote {env}: set the Neo4j credentials (and a model) in it.")
    failures = home / "cognitive_failure_config.yaml"
    if not failures.exists():
        shutil.copy(BUNDLED_FAILURE_CONFIG, failures)
        print(f"Wrote {failures}: the cognitive failures to look for.")
    print(f"State directory: {home}")
    return 0


def cmd_install_service(args: argparse.Namespace) -> int:
    target = service.install(start=args.start)
    print(f"Installed {target}" + ("" if args.start else " (not started; use --start, or load it yourself)"))
    return 0


def cmd_uninstall_service(args: argparse.Namespace) -> int:
    print("Removed the service" if service.uninstall() else "No service was installed")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scope-lite", description="SCOPE Lite: one daemon for normalization and analysis."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the daemon in the foreground")
    run.add_argument("--host", help="address of the OTLP/HTTP receiver (SCOPE_LITE_OTLP_HOST, default 127.0.0.1)")
    run.add_argument("--port", type=int, help="port of the OTLP/HTTP receiver (SCOPE_LITE_OTLP_PORT, default 4318)")
    run.set_defaults(func=cmd_run)
    status = sub.add_parser("status", help="ask a running daemon how it is")
    status.set_defaults(func=cmd_status)
    prune = sub.add_parser("prune", help="remove old or surplus sessions from the graph now (retention)")
    prune.add_argument("--dry-run", action="store_true", help="say what would be removed, remove nothing")
    prune.add_argument(
        "--max-age-days", type=float, help="remove sessions older than this (SCOPE_LITE_RETENTION_MAX_AGE_DAYS)"
    )
    prune.add_argument(
        "--max-sessions", type=int, help="keep at most this many sessions (SCOPE_LITE_RETENTION_MAX_SESSIONS)"
    )
    prune.set_defaults(func=cmd_prune)
    init = sub.add_parser("init", help="create the state directory with a .env template and the failures config")
    init.set_defaults(func=cmd_init)
    install = sub.add_parser("install-service", help="install a launchd agent (macOS) or systemd user unit (Linux)")
    install.add_argument("--start", action="store_true", help="also start it now")
    install.set_defaults(func=cmd_install_service)
    uninstall = sub.add_parser("uninstall-service", help="stop and remove the service")
    uninstall.set_defaults(func=cmd_uninstall_service)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
