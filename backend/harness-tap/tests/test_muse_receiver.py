#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import json
import shlex

import pytest

from harness_tap.muse_receiver import HOOK, receiver_command


def test_context_is_scoped_to_the_configured_telemetry_hook(tmp_path, monkeypatch):
    home = tmp_path / "home with spaces"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    hook = home / ".local/share/muse-otel/muse_otel_hook.py"
    hook.parent.mkdir(parents=True)
    hook.touch()
    settings = tmp_path / "muse/settings.json"
    settings.parent.mkdir()
    telemetry = {"type": "command", "command": HOOK}
    unrelated = {"type": "command", "command": "other-hook"}
    original = {
        "hooks": {
            "UserPromptSubmit": [{"hooks": [telemetry]}],
            "Stop": [{"hooks": [unrelated, telemetry]}],
        }
    }
    settings.write_text(json.dumps(original))

    for digit in ("1", "2"):
        parent = f"00-{digit * 32}-{digit * 16}-01"
        monkeypatch.setenv("TRACEPARENT", parent)
        command = receiver_command(["--provider", "echo"], "--synthetic-prompt")
        assert command[:4] == ["muse", "exec", "--provider", "echo"]
        assert command[-2:] == ["--", "--synthetic-prompt"]
        hooks = json.loads(command[-3].removeprefix("hooks="))
        for event, index in (("UserPromptSubmit", 0), ("Stop", 1)):
            launch = hooks[event][0]["hooks"][index]["command"]
            assert shlex.split(launch) == ["env", f"MUSE_OTEL_TRACEPARENT={parent}", str(hook)]
        assert hooks["Stop"][0]["hooks"][0] == unrelated
    assert json.loads(settings.read_text()) == original


def test_an_override_hook_is_launched_where_settings_name_the_installed_one(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    hook = tmp_path / "home/.local/share/muse-otel/muse_otel_hook.py"
    hook.parent.mkdir(parents=True)
    hook.touch()
    copy = tmp_path / "run/muse-otel/muse_otel_hook.py"
    copy.parent.mkdir(parents=True)
    copy.touch()
    settings = tmp_path / "muse/settings.json"
    settings.parent.mkdir()
    telemetry = {"type": "command", "command": HOOK}
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [{"hooks": [telemetry]}],
                    "Stop": [{"hooks": [telemetry]}],
                }
            }
        )
    )
    parent = f"00-{'1' * 32}-{'1' * 16}-01"
    monkeypatch.setenv("TRACEPARENT", parent)
    monkeypatch.setenv("MUSE_OTEL_HOOK", str(copy))
    hooks = json.loads(receiver_command([], "p")[-3].removeprefix("hooks="))
    for event in ("UserPromptSubmit", "Stop"):
        launch = hooks[event][0]["hooks"][0]["command"]
        assert shlex.split(launch) == ["env", f"MUSE_OTEL_TRACEPARENT={parent}", str(copy)]
    monkeypatch.setenv("MUSE_OTEL_HOOK", str(tmp_path / "missing.py"))
    with pytest.raises(ValueError, match="MUSE_OTEL_HOOK hook not found"):
        receiver_command([], "p")


def test_receiver_requires_a_valid_incoming_parent(monkeypatch):
    monkeypatch.delenv("TRACEPARENT", raising=False)
    with pytest.raises(ValueError, match="valid version-00 TRACEPARENT"):
        receiver_command([], "prompt")
    monkeypatch.setenv("TRACEPARENT", f"00-{'1' * 32}-{'0' * 16}-01")
    with pytest.raises(ValueError, match="valid version-00 TRACEPARENT"):
        receiver_command([], "prompt")
