#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The explanation of the benefits of the Cognition protocols, written by the Claude of the host."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from scope_lite import explain
from scope_lite.claude_cli import CLIReply
from scope_lite.config import LiteConfig

SID_A, SID_B = "harness:session:aaaaaaaa11", "harness:session:bbbbbbbb22"
REPLY = (
    "ACCORD SUMMARY:\nThe agents agreed on 'budget' first.\n\nACCORD ANALYSIS:\nIt pinned the term down.\n\n"
    "CONCORD SUMMARY:\nThey settled on one menu.\n\nCONCORD ANALYSIS:\n## Round 2\nThe menu everyone scored best won.\n"
)


class FakeWriter:
    """The provider that stores explanations, in memory: one per application, as in the graph."""

    def __init__(self):
        self.saved = []
        self.ok = True

    def save_protocol_benefits_explanation(self, application_id, text, session_ids, **kwargs):
        if self.ok:
            self.saved = [
                {
                    "explanation": text,
                    "explanationSummary": kwargs.get("summary"),
                    "explainedSessions": sorted(session_ids),
                    "explanationByProtocol": json.dumps(kwargs.get("by_protocol") or {}),
                    "reportedAt": "2026-12-17T10:00:00Z",
                    "explainedByModel": kwargs.get("model"),
                    "explanationTurns": kwargs.get("turns"),
                    "explanationCostUsd": kwargs.get("cost_usd"),
                }
            ]
        return self.ok

    def latest_protocol_benefits_explanation(self, application_id):
        return self.saved[-1] if self.saved else None


class FakeClient:
    extra: list = []

    def get_application_sessions_with_cognition_protocols(self, **kwargs):
        sessions = [SimpleNamespace(sessionId=SID_A, timestamp="1"), SimpleNamespace(sessionId=SID_B, timestamp="2")]
        return SimpleNamespace(
            sessions=sessions + [SimpleNamespace(sessionId=sid, timestamp=ts) for sid, ts in self.extra]
        )

    def get_session_cognition_protocols(self, session_id):
        return SimpleNamespace(
            model_dump=lambda mode="json": {
                "sessionId": session_id,
                "protocols": [
                    {
                        "protocol": "ACCORD",
                        "enabled": True,
                        "activated": True,
                        "metrics": [{"name": "AccordConverged", "value": 0.83}],
                    }
                ],
            }
        )


class FakeReader:
    """What ``SCOPEKGProvider.fetch`` returns for a session."""

    def fetch(self, session_id, requirements):
        return {
            "input_text": f"Plan the diner menu ({session_id[-2:]}).",
            "output_text": "Here is the menu.",
            "agent_spans": [
                {
                    "id": "ac-1",
                    "agentName": "jack-claude (claude-code)",
                    "startTime": "1797460000.0",
                    "inputContent": "Plan the menu.",
                    "outputContent": "Asking jack-codex.",
                },
                {
                    "id": "ac-2",
                    "agentName": "jack-codex (codex)",
                    "startTime": "1797460010.0",
                    "inputContent": "What is a cheap menu?",
                    "outputContent": "x" * 5000,
                },
            ],
            "tool_spans": [
                {
                    "id": "t-1",
                    "toolName": "Bash [harness:tool]",
                    "agentCallId": "ac-1",
                    "startTime": "1797460005.0",
                    "toolArguments": {"command": "python3 accord_initiator.py frame"},
                    "toolOutput": "frame: budget",
                },
                {
                    "id": "t-2",
                    "toolName": "Bash [harness:tool]",
                    "agentCallId": "ac-2",
                    "startTime": "1797460006.0",
                    "toolArguments": {"command": "ls"},
                    "toolOutput": "files",
                },
            ],
        }


class FakeCLI:
    def __init__(self, fail=None, text=REPLY):
        self.calls, self.fail, self.text = [], fail, text

    def run(self, prompt, system=None, **kwargs):
        self.calls.append({"prompt": prompt, "system": system, **kwargs})
        workdir = kwargs["workdir"]  # the evidence exists while the model works
        self.files = sorted(str(p.relative_to(workdir)) for p in workdir.rglob("*") if p.is_file())
        self.index = json.loads((workdir / "sessions.json").read_text())
        self.read = lambda name: (workdir / name).read_text()
        self.texts = {name: (workdir / name).read_text() for name in self.files}
        if self.fail:
            raise self.fail
        return CLIReply(self.text, None, 10, 5, 0.02, "claude-test", turns=3)


def enabled(tmp_path, **kwargs):
    return LiteConfig(home=tmp_path, claude_explain="on", claude_bin="python3", **kwargs)


def run(tmp_path, writer=None, cli=None, client=None, **kwargs):
    writer = writer or FakeWriter()
    cli = cli or FakeCLI()
    return (
        explain.explain_benefits(
            enabled(tmp_path, **kwargs), client or FakeClient(), writer, FakeReader(), "app", cli=cli
        ),
        writer,
        cli,
    )


def test_claude_is_not_enabled_unless_the_user_asked_for_the_explanation(tmp_path):
    state = explain.status(LiteConfig(home=tmp_path))
    assert state["enabled"] is False
    assert "SCOPE_LITE_CLAUDE_EXPLAIN=on" in state["reason"]


def test_the_rest_of_scope_can_keep_calling_an_openai_like_endpoint(tmp_path):
    config = LiteConfig(home=tmp_path, llm="api", claude_explain="on", claude_bin="python3")
    assert explain.status(config) == {"enabled": True, "reason": None}
    assert explain.status(LiteConfig(home=tmp_path, llm="claude-cli"))["enabled"] is False


def test_enabled_but_missing_command_says_how_to_find_it(tmp_path):
    state = explain.status(LiteConfig(home=tmp_path, claude_explain="on", claude_bin="no-such-claude-command"))
    assert state["enabled"] is False and "SCOPE_LITE_CLAUDE_BIN" in state["reason"]


def test_the_switch_reads_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path))
    for value, expected in (("on", "on"), ("1", "on"), ("true", "on"), ("off", "off"), ("", "off")):
        monkeypatch.setenv("SCOPE_LITE_CLAUDE_EXPLAIN", value)
        assert LiteConfig.from_env().claude_explain == expected


def test_the_reply_is_split_into_one_text_per_protocol():
    parts = explain.by_protocol(REPLY)
    assert list(parts) == ["ACCORD", "CONCORD"]
    assert parts["ACCORD"] == {
        "summary": "The agents agreed on 'budget' first.",
        "analysis": "It pinned the term down.",
    }
    assert parts["CONCORD"]["analysis"].startswith("## Round 2")
    # bold labels work, and a protocol the reply leaves out is left out
    assert list(explain.by_protocol("**CONCORD SUMMARY:**\nOnly this.\n")) == ["CONCORD"]
    assert explain.by_protocol("no labels at all") == {}
    summary, analysis = explain.combine(parts)
    assert summary == "The agents agreed on 'budget' first. They settled on one menu."
    assert analysis.startswith("## ACCORD\nIt pinned the term down.\n\n## CONCORD\n## Round 2")


def test_a_reply_without_the_protocol_labels_still_gives_a_short_text_and_an_analysis():
    summary, analysis = explain.split_reply("SUMMARY:\nShort.\n\nANALYSIS:\nLong.")
    assert (summary, analysis) == ("Short.", "Long.")
    summary, analysis = explain.split_reply("One paragraph.\n\nAnother one.")
    assert summary == "One paragraph." and analysis == "One paragraph.\n\nAnother one."
    old = "# What they brought\n\n**ACCORD** pinned `budget` down.\n\n## More\nx"
    assert explain.split_reply(old)[0] == "ACCORD pinned budget down."


def test_the_model_reads_what_happened_in_the_sessions_not_the_metrics(tmp_path):
    result, writer, cli = run(tmp_path, claude_max_turns=5)
    call = cli.calls[0]
    assert call["tools"] == ("Read", "Grep", "Glob") and call["max_turns"] == 5
    assert "metric" in call["prompt"].lower() and "Do not quote scores or metrics" in call["prompt"]
    assert {"README.md", "sessions.json", "sessions/bbbbbbbb/transcript.md", "sessions/bbbbbbbb/protocols.md"} <= set(
        cli.files
    )
    everything = "\n".join(cli.texts.values())
    assert "AccordConverged" not in everything and "0.83" not in everything  # no metric reaches the model
    transcript = cli.texts["sessions/bbbbbbbb/transcript.md"]
    assert "Plan the diner menu" in transcript and "Here is the menu." in transcript
    assert "jack-codex" in transcript and "jack-claude" in transcript and "(codex)" not in transcript
    assert "2000 more characters not shown" in transcript  # a long exchange is cut, and says so
    steps = cli.texts["sessions/bbbbbbbb/protocols.md"]
    assert "accord_initiator.py frame" in steps and "jack-claude: Bash" in steps and "ls" not in steps
    assert cli.index[0]["protocols"] == [{"protocol": "ACCORD", "enabled": True, "activated": True}]


def test_the_summary_and_the_analysis_are_stored_and_returned(tmp_path):
    result, writer, _ = run(tmp_path)
    saved = writer.saved[0]
    assert saved["explanationSummary"] == "The agents agreed on 'budget' first. They settled on one menu."
    assert saved["explanation"].startswith("## ACCORD")
    assert set(json.loads(saved["explanationByProtocol"])) == {"ACCORD", "CONCORD"}
    assert saved["explainedSessions"] == [SID_A, SID_B]
    assert result["enabled"] is True and result["newSessions"] == 0
    assert result["explanation"]["summary"] == saved["explanationSummary"]
    assert result["explanation"]["text"] == saved["explanation"]
    assert result["explanation"]["protocols"]["CONCORD"] == {
        "summary": "They settled on one menu.",
        "analysis": "## Round 2\nThe menu everyone scored best won.",
    }
    assert (result["explanation"]["model"], result["explanation"]["turns"]) == ("claude-test", 3)


def test_the_page_shows_the_stored_explanation_and_the_sessions_that_arrived_since(tmp_path):
    writer, client = FakeWriter(), FakeClient()
    config = enabled(tmp_path)
    assert explain.current(config, client, writer, "app")["explanation"] is None
    explain.explain_benefits(config, client, writer, FakeReader(), "app", cli=FakeCLI())
    assert explain.current(config, client, writer, "app")["newSessions"] == 0
    FakeClient.extra = [("harness:session:cccccccc33", "3")]
    try:
        again = explain.current(config, client, writer, "app")
        assert again["newSessions"] == 1 and again["explanation"]["summary"].startswith("The agents")
        explain.explain_benefits(config, client, writer, FakeReader(), "app", cli=FakeCLI())  # written again
        assert explain.current(config, client, writer, "app")["newSessions"] == 0
        assert len(writer.saved) == 1  # it replaced the previous one
    finally:
        FakeClient.extra = []


def test_an_explanation_stored_before_the_split_still_has_a_summary_and_no_protocol_texts(tmp_path):
    writer = FakeWriter()
    writer.saved = [{"explanation": "First paragraph.\n\nMore.", "explainedSessions": [], "reportedAt": "x"}]
    shown = explain.current(enabled(tmp_path), FakeClient(), writer, "app")["explanation"]
    assert shown["summary"] == "First paragraph." and shown["protocols"] == {}


def test_a_failing_command_stores_nothing_and_releases_the_lock(tmp_path):
    writer = FakeWriter()
    writer.saved = [{"explanation": "Old.", "explainedSessions": [], "reportedAt": "x"}]
    with pytest.raises(RuntimeError, match="boom"):
        run(tmp_path, writer=writer, cli=FakeCLI(fail=RuntimeError("boom")))
    assert writer.saved[0]["explanation"] == "Old."
    assert run(tmp_path, writer=writer)[0]["enabled"] is True


def test_one_explanation_at_a_time(tmp_path):
    assert explain._lock.acquire(blocking=False)
    try:
        with pytest.raises(explain.Busy):
            run(tmp_path)
    finally:
        explain._lock.release()


def test_the_evidence_is_removed_afterwards(tmp_path):
    _, _, cli = run(tmp_path)
    assert not cli.calls[0]["workdir"].exists()


def test_it_refuses_when_claude_is_not_enabled(tmp_path):
    with pytest.raises(explain.NotEnabled, match="not enabled"):
        explain.explain_benefits(
            LiteConfig(home=tmp_path), FakeClient(), FakeWriter(), FakeReader(), "app", cli=FakeCLI()
        )


def test_the_routes(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from scope.dependencies import get_neo4j_db

    from scope_lite import ui

    writer = FakeWriter()
    monkeypatch.setattr("scope.api.api_v1.endpoints.helpers.get_client", lambda api_client=None: FakeClient())
    monkeypatch.setattr("scope.providers.SCOPECognitionProtocolReportProvider", lambda db=None: writer)
    monkeypatch.setattr("scope.providers.SCOPEKGProvider", lambda db=None: FakeReader())

    def http(config):
        app = FastAPI()
        app.dependency_overrides[get_neo4j_db] = lambda: object()
        app.include_router(ui.claude_router(config))
        return TestClient(app)

    off = http(LiteConfig(home=tmp_path))
    page = off.get("/api/v1/applications/app/protocol-benefits").json()
    assert page["enabled"] is False and "SCOPE_LITE_CLAUDE_EXPLAIN=on" in page["reason"]
    refused = off.post("/api/v1/applications/app/protocol-benefits")
    assert refused.status_code == 409 and "SCOPE_LITE_CLAUDE_EXPLAIN=on" in refused.json()["detail"]

    on = http(enabled(tmp_path))
    assert on.get("/api/v1/applications/app/protocol-benefits").json()["explanation"] is None
    monkeypatch.setattr("scope_lite.explain.ClaudeCLI", lambda *a, **k: FakeCLI())
    done = on.post("/api/v1/applications/app/protocol-benefits?start_time=1&end_time=2")
    assert done.status_code == 200 and done.json()["explanation"]["protocols"]["ACCORD"]["summary"].startswith(
        "The agents"
    )
    assert on.get("/api/v1/applications/app/protocol-benefits").json()["explanation"]["text"].startswith("## ACCORD")
