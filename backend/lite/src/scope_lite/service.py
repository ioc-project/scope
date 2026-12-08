#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Run the daemon as a user service: a launchd agent on macOS, a systemd user unit on Linux.

The unit files hold no credentials; the daemon reads them from ``<home>/.env``.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from scope_lite.config import default_home

LABEL = "io.scope.lite"
UNIT = "scope-lite.service"


def _command() -> list[str]:
    return [sys.executable, "-m", "scope_lite", "run"]


def _environment() -> dict[str, str]:
    """Only the home is carried over, and only when it is not the default."""
    return {"SCOPE_LITE_HOME": os.environ["SCOPE_LITE_HOME"]} if os.getenv("SCOPE_LITE_HOME") else {}


def launchd_plist(home: Path) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": _command(),
            "EnvironmentVariables": _environment(),
            "RunAtLoad": True,
            "KeepAlive": True,
            "ProcessType": "Background",
            "StandardOutPath": str(home / "logs" / "scope-lite.log"),
            "StandardErrorPath": str(home / "logs" / "scope-lite.log"),
        }
    )


def systemd_unit() -> str:
    environment = "".join(f"Environment={k}={v}\n" for k, v in _environment().items())
    return (
        "[Unit]\nDescription=SCOPE Lite\nAfter=network-online.target\n\n"
        f"[Service]\nExecStart={' '.join(_command())}\n{environment}Restart=on-failure\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def unit_path(system: str | None = None) -> Path:
    system = system or sys.platform
    if system == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    return Path.home() / ".config" / "systemd" / "user" / UNIT


def _run(*cmd: str, check: bool = True) -> None:
    subprocess.run(cmd, check=check)


def install(start: bool = False, system: str | None = None, path: Path | None = None) -> Path:
    system = system or sys.platform
    if system not in ("darwin",) and not system.startswith("linux"):
        raise RuntimeError(f"No service support for {system}: run 'python -m scope_lite run' yourself")
    home = default_home()
    (home / "logs").mkdir(parents=True, exist_ok=True)
    target = path or unit_path(system)
    target.parent.mkdir(parents=True, exist_ok=True)
    if system == "darwin":
        target.write_bytes(launchd_plist(home))
    else:
        target.write_text(systemd_unit(), encoding="utf-8")
    if start:
        if system == "darwin":
            _run("launchctl", "bootstrap", f"gui/{os.getuid()}", str(target))
        else:
            _run("systemctl", "--user", "daemon-reload")
            _run("systemctl", "--user", "enable", "--now", UNIT)
    return target


def uninstall(system: str | None = None, path: Path | None = None) -> bool:
    system = system or sys.platform
    target = path or unit_path(system)
    if not target.exists():
        return False
    if path is None and shutil.which("launchctl" if system == "darwin" else "systemctl"):
        if system == "darwin":
            _run("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}", check=False)
        else:
            _run("systemctl", "--user", "disable", "--now", UNIT, check=False)
    target.unlink()
    return True
