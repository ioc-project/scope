#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The `claude -p` adapters, against a fake `claude` executable (no Claude Code and no model needed)."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from scope_lite.claude_cli import ClaudeChatClient, ClaudeCLI, ClaudeCLIError, make_llm_service

FAKE = """#!{python}
import json, os, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
log = os.environ["FAKE_CLAUDE_LOG"]
open(log, "w").write(json.dumps({{"args": args, "prompt": prompt, "key": os.environ.get("ANTHROPIC_API_KEY")}}))
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
if mode == "max_turns":
    print(json.dumps({{"is_error": False, "subtype": "error_max_turns", "num_turns": 2}}))
    sys.exit(0)
if mode == "fail":
    print(json.dumps({{"is_error": True, "result": "not logged in"}}))
    sys.exit(1)
body = {{"is_error": False, "result": os.environ.get("FAKE_CLAUDE_TEXT", "hello"),
        "usage": {{"input_tokens": 2, "cache_creation_input_tokens": 10, "cache_read_input_tokens": 3, "output_tokens": 5}},
        "total_cost_usd": 0.01, "modelUsage": {{"claude-test": {{}}}}}}
if "--json-schema" in args:
    body["structured_output"] = json.loads(os.environ["FAKE_CLAUDE_STRUCTURED"])
print(json.dumps(body))
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    path = tmp_path / "claude"
    path.write_text(FAKE.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "log.json"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-must-not-reach-the-command")
    cli = ClaudeCLI(str(path), model="sonnet", timeout=30, workdir=tmp_path / "work")
    cli.log = lambda: json.loads(log.read_text())
    return cli


def test_the_prompt_goes_through_stdin_and_the_command_has_no_tools_or_session(fake):
    reply = fake.run("the question", "the system")
    seen = fake.log()
    assert seen["prompt"] == "the question"
    args = seen["args"]
    assert args[:1] == ["-p"] and "--no-session-persistence" in args
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--max-turns") + 1] == "1"  # a single model call
    assert args[args.index("--system-prompt") + 1] == "the system"
    assert args[args.index("--model") + 1] == "sonnet"
    assert seen["key"] is None  # the login of the host is used, not an API account
    assert (reply.text, reply.prompt_tokens, reply.completion_tokens, reply.cost_usd) == ("hello", 15, 5, 0.01)
    assert reply.model == "claude-test"


def test_each_call_is_logged_with_its_model_and_usage(fake, caplog):
    with caplog.at_level("INFO", logger="scope_lite.claude_cli"):
        fake.run("q")
    assert any(
        "claude call: model=claude-test, 15 prompt + 5 completion token(s), cost=$0.0100" in m for m in caplog.messages
    )


def test_a_failing_command_raises(fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "fail")
    with pytest.raises(ClaudeCLIError, match="not logged in"):
        fake.run("q")


def test_a_missing_command_says_how_to_set_it(tmp_path):
    with pytest.raises(ClaudeCLIError, match="SCOPE_LITE_CLAUDE_BIN"):
        ClaudeCLI(str(tmp_path / "nope")).run("q")


def test_complete_json_asks_for_json_and_parses_a_fenced_reply(fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_TEXT", '```json\n{"claims": []}\n```')
    reply = ClaudeChatClient(fake).complete_json("sys", "user")
    assert reply.data == {"claims": []}
    assert "JSON object" in fake.log()["args"][fake.log()["args"].index("--system-prompt") + 1]
    assert (reply.usage.calls, reply.usage.prompt_tokens, reply.usage.cost_usd) == (1, 15, 0.01)


def test_complete_json_on_prose_raises_unusable_reply_with_the_usage(fake, monkeypatch):
    from symbolic_extractor.llm import UnusableReply

    monkeypatch.setenv("FAKE_CLAUDE_TEXT", "I cannot do that")
    with pytest.raises(UnusableReply) as caught:
        ClaudeChatClient(fake).complete_json("sys", "user")
    assert caught.value.usage.calls == 1


def test_complete_text(fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_TEXT", "YES")
    assert ClaudeChatClient(fake).complete_text("sys", "user").text == "YES"


class Verdict(BaseModel):
    relationship: str


def test_structured_output_is_validated_against_the_pydantic_schema(fake, monkeypatch):
    from langchain_core.messages import HumanMessage, SystemMessage

    monkeypatch.setenv("FAKE_CLAUDE_STRUCTURED", '{"relationship": "SUPPORTS"}')
    reply = ClaudeChatClient(fake).complete_structured_output(
        [SystemMessage("be exact"), HumanMessage("fact?")], Verdict
    )
    assert reply.parsed_output == Verdict(relationship="SUPPORTS") and reply.parsing_error is None
    seen = fake.log()
    assert seen["prompt"] == "fact?"
    assert json.loads(seen["args"][seen["args"].index("--json-schema") + 1])["properties"]["relationship"]

    monkeypatch.setenv("FAKE_CLAUDE_STRUCTURED", '{"nope": 1}')
    bad = ClaudeChatClient(fake).complete_structured_output([SystemMessage("s"), HumanMessage("u")], Verdict)
    assert bad.parsed_output is None and bad.parsing_error is not None


def test_the_mce_service_returns_a_completion_without_logprobs(fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_TEXT", "Score: 4")
    service = make_llm_service(fake)
    result = service.complete("judge this", model="gpt-4o", system_prompt="judge", temperature=0.0, logprobs=True)
    assert result.text == "Score: 4" and result.logprobs is None
    assert (result.prompt_tokens, result.completion_tokens, result.model) == (15, 5, "claude-test")
    assert "--model" in fake.log()["args"] and "gpt-4o" not in fake.log()["args"]
    assert service.get_completion("judge this") == "Score: 4"


def test_a_deepeval_metric_is_computed_through_the_claude_command(fake, monkeypatch, caplog):
    """DeepEval's judge goes through MCE's ``LLMService``: the one installed for ``claude-cli`` answers it."""
    pytest.importorskip("deepeval")
    from deepeval.test_case import LLMTestCase
    from mce.engine.llm import LLMService
    from mce.providers.deepeval.provider import DeepEvalProvider

    from scope_lite.claude_cli import install_llm_service

    # One reply carries what each step of the metric reads: the statements, their verdicts and the reason.
    reply = {"statements": ["It is 4."], "verdicts": [{"verdict": "yes", "reason": "on topic"}], "reason": "relevant"}
    monkeypatch.setenv("FAKE_CLAUDE_TEXT", json.dumps(reply))
    monkeypatch.setattr(LLMService, "_instance", None)
    monkeypatch.setattr(LLMService, "configure", LLMService.configure)  # restored after install_llm_service
    install_llm_service(fake)

    metric = DeepEvalProvider().get_metric("AnswerRelevancy")
    with caplog.at_level("INFO", logger="scope_lite.claude_cli"):
        metric.measure(LLMTestCase(input="What is 2+2?", actual_output="It is 4."), _show_indicator=False)

    assert metric.score == 1.0 and metric.reason == "relevant"
    assert sum("claude call: model=claude-test" in m for m in caplog.messages) >= 2  # statements, verdicts, reason
    assert fake.log()["key"] is None


def test_the_config_reads_the_settings(monkeypatch, tmp_path):
    from scope_lite.config import LiteConfig

    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path))
    monkeypatch.setenv("SCOPE_LITE_LLM", "claude-cli")
    monkeypatch.setenv("SCOPE_LITE_CLAUDE_BIN", sys.executable)
    monkeypatch.setenv("SCOPE_LITE_CLAUDE_MODEL", "opus")
    for name in ("OPENAI_API_KEY", "LLM_BASE_MODEL_URL_MCE"):
        monkeypatch.delenv(name, raising=False)
    config = LiteConfig.from_env()
    assert (config.llm, config.claude_model) == ("claude-cli", "opus")
    assert config.judge_enabled() and config.failures_enabled()  # auto: the command is there, no key is needed
    monkeypatch.setenv("SCOPE_LITE_CLAUDE_BIN", str(Path(tmp_path) / "missing"))
    assert not LiteConfig.from_env().failures_enabled()


def test_with_tools_the_command_gets_only_those_tools_a_turn_limit_and_nothing_of_the_host(fake, tmp_path):
    workdir = tmp_path / "evidence"
    workdir.mkdir()
    fake.run("q", "s", tools=("Read", "Grep"), max_turns=7, workdir=workdir)
    args = fake.log()["args"]
    assert args[args.index("--tools") + 1] == "Read,Grep"
    assert args[args.index("--allowedTools") + 1] == "Read,Grep"
    assert args[args.index("--max-turns") + 1] == "7"
    assert "--strict-mcp-config" in args
    assert args[args.index("--setting-sources") + 1] == ""


def test_without_tools_a_turn_limit_is_ignored(fake):
    fake.run("q", max_turns=9)
    args = fake.log()["args"]
    assert args[args.index("--max-turns") + 1] == "1"
    assert "--allowedTools" not in args


def test_running_out_of_turns_is_an_error_that_says_so(fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "max_turns")
    with pytest.raises(ClaudeCLIError, match="all its turns"):
        fake.run("q", tools=("Read",), max_turns=2)
