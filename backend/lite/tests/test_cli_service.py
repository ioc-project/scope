#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import json
import plistlib

import pytest

from scope_lite import cli, service
from scope_lite.config import LiteConfig
from scope_lite.daemon import Daemon


def test_init_creates_state_and_keeps_existing_files(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path / "home"))
    assert cli.main(["init"]) == 0
    env = tmp_path / "home" / ".env"
    assert "NEO4J_PASSWORD" in env.read_text() and oct(env.stat().st_mode)[-3:] == "600"
    assert (tmp_path / "home" / "cognitive_failure_config.yaml").is_file()
    env.write_text("NEO4J_PASSWORD=mine\n")
    cli.main(["init"])
    assert env.read_text() == "NEO4J_PASSWORD=mine\n"


def test_init_template_turns_on_content_and_sets_the_idle_timeout_and_retention(monkeypatch, tmp_path):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path / "home"))
    cli.main(["init"])
    lines = (tmp_path / "home" / ".env").read_text().splitlines()
    for line in (line for line in lines if line and not line.startswith("#")):
        key, _, value = line.partition("=")
        monkeypatch.setenv(key, value)
    config = LiteConfig.from_env()
    assert config.harness_content_enabled()
    assert config.idle_timeout_seconds == 120
    assert (config.retention_max_age_days, config.retention_max_sessions) == (21, 100)


def test_status_reports_a_running_daemon_and_a_stopped_one(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path))
    daemon = Daemon(LiteConfig(home=tmp_path, port=0), ingest=lambda *a: True, follow_ups=())
    daemon.start()
    try:
        monkeypatch.setenv("SCOPE_LITE_OTLP_PORT", str(daemon.port))
        assert cli.main(["status"]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "ok"
    finally:
        daemon.stop(5)
    assert cli.main(["status"]) == 1


def test_env_file_reaches_the_config(monkeypatch, tmp_path):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path))
    monkeypatch.delenv("SCOPE_LITE_OTLP_PORT", raising=False)
    (tmp_path / ".env").write_text("SCOPE_LITE_OTLP_PORT=4999\n")
    args = cli.build_parser().parse_args(["status"])
    assert cli._load_config(args).port == 4999
    monkeypatch.delenv("SCOPE_LITE_OTLP_PORT")


def test_launchd_plist_has_no_secrets_and_runs_the_module(monkeypatch, tmp_path):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path))
    monkeypatch.setenv("NEO4J_PASSWORD", "hunter2")
    plist = plistlib.loads(service.launchd_plist(tmp_path))
    assert plist["ProgramArguments"][1:] == ["-m", "scope_lite", "run"]
    assert plist["EnvironmentVariables"] == {"SCOPE_LITE_HOME": str(tmp_path)}
    assert plist["KeepAlive"] and plist["RunAtLoad"] and b"hunter2" not in service.launchd_plist(tmp_path)


def test_systemd_unit(monkeypatch, tmp_path):
    monkeypatch.delenv("SCOPE_LITE_HOME", raising=False)
    unit = service.systemd_unit()
    assert "-m scope_lite run" in unit and "Restart=on-failure" in unit and "Environment=" not in unit


@pytest.mark.parametrize("system", ["darwin", "linux"])
def test_install_and_uninstall_write_only_the_unit(monkeypatch, tmp_path, system):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path / "home"))
    target = tmp_path / "unit"
    assert service.install(start=False, system=system, path=target) == target and target.exists()
    assert service.uninstall(system=system, path=target) and not target.exists()
    assert not service.uninstall(system=system, path=target)


def test_unsupported_platform(tmp_path):
    with pytest.raises(RuntimeError):
        service.install(system="win32", path=tmp_path / "x")
