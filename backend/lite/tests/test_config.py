#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

from scope_lite import config as cfg
from scope_lite.config import BUNDLED_FAILURE_CONFIG, LiteConfig, load_env_file


def test_home_defaults_and_override(monkeypatch, tmp_path):
    monkeypatch.delenv("SCOPE_LITE_HOME", raising=False)
    assert cfg.default_home() == Path.home() / ".scope-lite"
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path / "elsewhere"))
    assert LiteConfig.from_env().spool_dir == tmp_path / "elsewhere" / "spool"


def test_bundled_failure_config_matches_the_repo_default():
    repo = Path(__file__).resolve().parents[2] / "cognitive_failure_config.yaml"
    assert BUNDLED_FAILURE_CONFIG.read_text() == repo.read_text()


def test_failure_config_resolution(monkeypatch, tmp_path):
    monkeypatch.delenv("COGNITIVE_FAILURE_CONFIG_PATH", raising=False)
    assert LiteConfig(home=tmp_path).resolved_failure_config() == BUNDLED_FAILURE_CONFIG
    (tmp_path / "cognitive_failure_config.yaml").write_text("failures: [IR-1]\n")
    assert LiteConfig(home=tmp_path).resolved_failure_config() == tmp_path / "cognitive_failure_config.yaml"
    explicit = tmp_path / "mine.yaml"
    explicit.write_text("failures: []\n")
    assert LiteConfig(home=tmp_path, failure_config=explicit).resolved_failure_config() == explicit


def test_failures_auto_needs_a_model(monkeypatch, tmp_path):
    for var in ("OPENAI_API_KEY", "LLM_BASE_MODEL_URL_MCE"):
        monkeypatch.delenv(var, raising=False)
    assert not LiteConfig(home=tmp_path).failures_enabled()
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert LiteConfig(home=tmp_path).failures_enabled()
    assert not LiteConfig(home=tmp_path, failures="off").failures_enabled()
    monkeypatch.delenv("OPENAI_API_KEY")
    assert LiteConfig(home=tmp_path, failures="on").failures_enabled()


def test_env_file_does_not_override_the_environment(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("# secrets\nSL_A=from_file\nexport SL_B='quoted'\nSL_C=from_file\nnot a line\n")
    monkeypatch.setenv("SL_C", "from_env")
    monkeypatch.delenv("SL_A", raising=False)
    monkeypatch.delenv("SL_B", raising=False)
    assert sorted(load_env_file(env)) == ["SL_A", "SL_B"]
    import os

    assert (os.environ["SL_A"], os.environ["SL_B"], os.environ["SL_C"]) == ("from_file", "quoted", "from_env")
    monkeypatch.delenv("SL_A")
    monkeypatch.delenv("SL_B")
    assert load_env_file(tmp_path / "missing") == []


def test_grpc_defaults_on_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("SCOPE_LITE_GRPC", raising=False)
    monkeypatch.delenv("SCOPE_LITE_OTLP_GRPC_PORT", raising=False)
    assert LiteConfig(home=tmp_path).grpc_port is None
    assert LiteConfig.from_env().grpc_port == 4317
    monkeypatch.setenv("SCOPE_LITE_OTLP_GRPC_PORT", "5317")
    assert LiteConfig.from_env().grpc_port == 5317
    monkeypatch.setenv("SCOPE_LITE_GRPC", "off")
    assert LiteConfig.from_env().grpc_port is None
