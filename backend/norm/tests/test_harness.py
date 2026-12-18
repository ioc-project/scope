#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from copy import deepcopy
from pathlib import Path

import pytest

from norm import load_otel_export, normalize_harness

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return load_otel_export(FIXTURES / f"harness_{name}.jsonl")


def nodes(replay, kind):
    return [n for n in replay.nodes if n["node_type"] == kind]


def call_io(replay, call):
    states = {state["id"]: state["content"] for state in nodes(replay, "State")}
    return {
        edge["edge_type"]: states[edge["to_id"]]
        for edge in replay.edges
        if edge["from_id"] == call["id"]
        and edge["edge_type"] in {"hasInitialState", "hasFinalState"}
    }


def muse_span(span, name, *, session="muse-session", trace="muse-trace", **attrs):
    return {
        "ServiceName": "muse-code",
        "ScopeName": "muse-otel-hook",
        "ResourceAttributes": {"service.name": "muse-code", "ioc.session.id": "shared"},
        "TraceId": trace,
        "SpanId": span,
        "SpanName": name,
        "Timestamp": "2026-01-01 00:00:00.000000000",
        "Duration": "10000000",
        "SpanAttributes": {"session.id": session, "turn.id": "turn-1", **attrs},
    }


def test_muse_replays_observed_and_detached_turns_in_a_mixed_capture():
    turn = muse_span("muse-turn", "turn")
    turn["StatusCode"] = "Ok"
    model = muse_span(
        "muse-chat",
        "chat muse-test",
        **{
            "gen_ai.request.model": "muse-test",
            "gen_ai.provider.name": "muse",
            "gen_ai.usage.input_tokens": "7",
            "gen_ai.usage.output_tokens": "3",
            "gen_ai.usage.cache_read.input_tokens": "0",
            "gen_ai.response.finish_reasons": '["tool_calls"]',
            "gen_ai.input.messages": "Synthetic MUSE input",
            "gen_ai.output.messages": "Synthetic MUSE output",
        },
    )
    tool = muse_span("muse-tool", "execute_tool read_file", **{"gen_ai.tool.name": "read_file"})
    tool["StatusCode"] = "Error"
    # Same turn ID and shared session, but a different native session.
    detached = muse_span("detached", "chat muse-test", session="other", trace="other")
    traces = [*fixture("claude_traces"), turn, model, tool, detached]
    replay = normalize_harness("test", traces=traces)
    assert replay == normalize_harness("test", traces=reversed(traces))
    owner = next(n for n in nodes(replay, "AgentCall") if n.get("spanId") == "muse-turn")
    assert owner["success"] is True
    owners = [
        n for n in nodes(replay, "AgentCall") if n["sessionId"] == owner["sessionId"] and n != owner
    ]
    (derived,) = owners
    assert "spanId" not in derived and "success" not in derived
    assert derived["duration"] > 0
    graph_edges = {(e["edge_type"], e["from_id"], e["to_id"]) for e in replay.edges}
    llm = next(n for n in nodes(replay, "LLMCall") if n["spanId"] == "muse-chat")
    assert (llm["promptTokenCount"], llm["completionTokenCount"], llm["cacheReadTokenCount"]) == (
        7,
        3,
        0,
    )
    assert llm["finishReason"] == "tool_calls"
    detached_llm = next(n for n in nodes(replay, "LLMCall") if n["spanId"] == "detached")
    failed_tool = next(n for n in nodes(replay, "ToolCall") if n["spanId"] == "muse-tool")
    assert failed_tool["success"] is False
    assert ("hasLLMCall", owner["id"], llm["id"]) in graph_edges
    assert ("hasLLMCall", derived["id"], detached_llm["id"]) in graph_edges
    assert ("hasToolCall", owner["id"], failed_tool["id"]) in graph_edges
    assert replay.coverage["counts"]["observed_claude_interaction"] > 0
    assert "Synthetic MUSE input" not in repr(replay.nodes)
    approved = normalize_harness("test", traces=traces, include_content=True)
    assert call_io(approved, llm) == {
        "hasInitialState": "Synthetic MUSE input",
        "hasFinalState": "Synthetic MUSE output",
    }
    assert set(call_io(approved, owner).values()) == {"(no content recorded)"}


def test_muse_unattributable_evidence_stays_in_coverage():
    rows = [
        muse_span("diag", "diag ping"),
        muse_span("turn-a", "turn"),
        muse_span("turn-b", "turn"),
        muse_span("call", "chat muse-test"),
        muse_span("no-turn", "execute_tool read_file", **{"turn.id": ""}),
    ]
    replay = normalize_harness("test", traces=rows)
    assert not replay.nodes and not replay.edges
    assert replay.coverage["counts"] == {
        "ambiguous_muse_turn_span": 2,
        "missing_muse_turn_identity": 1,
        "muse_housekeeping": 1,
        "unattributed_muse_call": 1,
    }


def test_claude_enrichment_and_async_ancestry():
    traces, logs = fixture("claude_traces"), fixture("claude_logs")
    replay = normalize_harness("test", traces=traces, logs=logs)
    (llm,) = nodes(replay, "LLMCall")
    (tool,) = nodes(replay, "ToolCall")
    main = next(a for a in nodes(replay, "AgentCall") if a.get("spanId") == "claude-turn")
    assert len(nodes(replay, "AgentCall")) == 2
    assert llm["startTime"] > main["endTime"]
    graph_edges = {(e["edge_type"], e["from_id"], e["to_id"]) for e in replay.edges}
    assert ("hasLLMCall", main["id"], llm["id"]) not in graph_edges
    assert ("hasToolCall", main["id"], tool["id"]) in graph_edges
    assert llm["cacheReadTokenCount"] == 3
    assert replay.coverage["claude_cost_usd_by_call"] == {llm["id"]: 0.02}
    assert replay.coverage["counts"]["claude_housekeeping"] == 1
    assert replay.coverage["counts"]["observed_claude_permission"] == 1
    assert replay == normalize_harness("test", traces=reversed(traces), logs=reversed(logs))
    duplicate = normalize_harness("test", traces=traces * 2, logs=logs * 2)
    assert (duplicate.nodes, duplicate.edges) == (replay.nodes, replay.edges)
    assert duplicate.coverage["counts"]["duplicate_rows"] == len(traces) + len(logs)


def test_claude_tool_content_from_tool_result_log_and_tool_output_event():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    span = next(r for r in traces if r["SpanName"] == "claude_code.tool")
    span["Events.Name"] = ["tool.output"]
    span["Events.Attributes"] = [{"bash_command": "echo hi", "output": "synthetic tool output"}]
    result = next(r for r in logs if r["LogAttributes"]["event.name"] == "claude_code.tool_result")
    result["LogAttributes"]["tool_input"] = '{"command":"echo hi"}'
    # replay content stays off by default
    assert "synthetic tool output" not in repr(
        normalize_harness("test", traces=traces, logs=logs).nodes
    )
    approved = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    assert approved == normalize_harness(
        "test", traces=reversed(traces), logs=reversed(logs), include_content=True
    )
    (tool,) = nodes(approved, "ToolCall")
    assert call_io(approved, tool) == {
        "hasInitialState": '{"command":"echo hi"}',
        "hasFinalState": "synthetic tool output",
    }
    # the summary parameters stand in when the full input is not exported
    del result["LogAttributes"]["tool_input"]
    result["LogAttributes"]["tool_parameters"] = '{"bash_command":"echo"}'
    (tool,) = nodes(
        normalize_harness("test", traces=traces, logs=logs, include_content=True), "ToolCall"
    )
    approved = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    assert call_io(approved, tool)["hasInitialState"] == '{"bash_command":"echo"}'
    # a long input that Claude Code shortened is read from the full parameters instead
    full = '{"bash_command":"python3","full_command":"python3 a.py verify --responses v.json"}'
    result["LogAttributes"]["tool_input"] = (
        '{"command":"python3 a.py ve…[719 chars]","timeout":60000}'
    )
    result["LogAttributes"]["tool_parameters"] = full
    cut = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    (tool,) = nodes(cut, "ToolCall")
    assert call_io(cut, tool)["hasInitialState"] == full
    result["LogAttributes"]["tool_parameters"] = "<REDACTED>"
    cut = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    (tool,) = nodes(cut, "ToolCall")
    assert "719 chars" in call_io(cut, tool)["hasInitialState"]
    del result["LogAttributes"]["tool_input"]
    # redacted or absent content is not stored
    result["LogAttributes"]["tool_parameters"] = "<REDACTED>"
    span["Events.Attributes"] = [{"output": "<REDACTED>"}]
    redacted = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    (tool,) = nodes(redacted, "ToolCall")
    assert set(call_io(redacted, tool).values()) == {"(no content recorded)"}
    del span["Events.Name"], span["Events.Attributes"]
    bare = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    (tool,) = nodes(bare, "ToolCall")
    assert set(call_io(bare, tool).values()) == {"(no content recorded)"}


def test_claude_tool_output_falls_back_to_the_result_the_span_carries():
    # Skill has no `tool.output` event: its small result is in the span's `new_context`
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    span = next(r for r in traces if r["SpanName"] == "claude_code.tool")
    span["SpanAttributes"]["new_context"] = (
        '[TOOL RESULT: Skill]\n{"success":true,"commandName":"accord-initiator"}'
    )
    approved = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    (tool,) = nodes(approved, "ToolCall")
    assert (
        call_io(approved, tool)["hasFinalState"]
        == '{"success":true,\
        "commandName":"accord-initiator"}'
    )
    # content stays off by default
    assert "accord-initiator" not in repr(normalize_harness("test", traces=traces, logs=logs).nodes)
    # the `tool.output` event is still preferred when there is one
    span["Events.Name"] = ["tool.output"]
    span["Events.Attributes"] = [{"output": "the real output"}]
    approved = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    (tool,) = nodes(approved, "ToolCall")
    assert call_io(approved, tool)["hasFinalState"] == "the real output"


def test_claude_llm_call_output_from_detailed_trace_model_output():
    traces = deepcopy(fixture("claude_traces"))
    llm = next(r for r in traces if r["SpanName"] == "claude_code.llm_request")
    llm["SpanAttributes"]["response.model_output"] = "I'll run the first echo command."
    llm["SpanAttributes"]["new_context"] = "[USER]\nrun echo"
    logs = fixture("claude_logs")
    # content stays off by default
    assert "first echo" not in repr(normalize_harness("test", traces=traces, logs=logs).nodes)
    replay = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    outputs = [call_io(replay, n)["hasFinalState"] for n in nodes(replay, "LLMCall")]
    assert "I'll run the first echo command." in outputs
    assert "[USER]\nrun echo" in [
        call_io(replay, n)["hasInitialState"] for n in nodes(replay, "LLMCall")
    ]
    # a call without text says why it stopped, when the span has a stop reason
    del llm["SpanAttributes"]["response.model_output"]
    llm["SpanAttributes"]["stop_reason"] = "tool_use"
    replay = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    assert "(no text; stop reason: tool_use)" in [
        call_io(replay, n)["hasFinalState"] for n in nodes(replay, "LLMCall")
    ]
    # a span without either (e.g. interactive REPL) keeps the placeholder
    del llm["SpanAttributes"]["stop_reason"], llm["SpanAttributes"]["new_context"]
    replay = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    assert "I'll run the first echo command." not in [
        call_io(replay, n)["hasFinalState"] for n in nodes(replay, "LLMCall")
    ]


def test_claude_turn_shows_what_its_last_model_call_said():
    traces = deepcopy(fixture("claude_traces"))
    llms = [r for r in traces if r["SpanName"] == "claude_code.llm_request"]
    assert len(llms) >= 1
    llms[0]["SpanAttributes"]["response.model_output"] = "All done."
    replay = normalize_harness("test", traces=traces, logs=[], include_content=True)
    turns = [call_io(replay, n) for n in nodes(replay, "AgentCall")]
    assert any(t["hasFinalState"] == "All done." for t in turns)
    # a turn with no text does not borrow the stop-reason placeholder
    del llms[0]["SpanAttributes"]["response.model_output"]
    llms[0]["SpanAttributes"]["stop_reason"] = "tool_use"
    replay = normalize_harness("test", traces=traces, logs=[], include_content=True)
    assert not any(
        "stop reason" in call_io(replay, n)["hasFinalState"] for n in nodes(replay, "AgentCall")
    )
    assert any(
        "stop reason" in call_io(replay, n)["hasFinalState"] for n in nodes(replay, "LLMCall")
    )


def test_agent_node_is_named_after_the_ioc_agent_tag():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    agents = nodes(normalize_harness("test", traces=traces, logs=logs), "Agent")
    assert agents and all(a["name"].startswith("claude-code [harness:agent:") for a in agents)
    for row in [*traces, *logs]:
        row["ResourceAttributes"]["ioc.agent"] = "cloclo"
    tagged = nodes(normalize_harness("test", traces=traces, logs=logs), "Agent")
    # a named agent is one node, however many anonymous ids the session had for it
    assert len(tagged) == 1 <= len(agents)
    assert {a["name"] for a in tagged} == {"cloclo (claude-code)"}


def test_service_name_wins_over_an_inherited_ioc_agent_tag():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    for row in [*traces, *logs]:
        row["ServiceName"] = "my-agent"
        row["ResourceAttributes"] = {"service.name": "my-agent", "ioc.agent": "cloclo"}
    replay = normalize_harness("test", traces=traces, logs=logs)
    assert {a["name"] for a in nodes(replay, "Agent")} == {"my-agent (claude-code)"}


def _agent_ids(capture, service=None, **tags):
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    for row in [*traces, *logs]:
        if service:
            row["ServiceName"] = service
            row["ResourceAttributes"]["service.name"] = service
        row["ResourceAttributes"].update(tags)
    return {a["id"] for a in nodes(normalize_harness(capture, traces=traces, logs=logs), "Agent")}


def test_a_named_agent_is_one_node_across_sessions():
    assert len(_agent_ids("one", "my-agent")) == 1
    assert _agent_ids("one", "my-agent") == _agent_ids("two", "my-agent")
    assert _agent_ids("one", "my-agent") != _agent_ids("one", "my-agent-2")
    # the same name in another MAS is another agent
    assert _agent_ids("one", "my-agent", **{"ioc.mas": "a"}) != _agent_ids(
        "one", "my-agent", **{"ioc.mas": "b"}
    )
    # an anonymous agent stays per session
    assert _agent_ids("one") != _agent_ids("two")


def test_a_named_tool_is_one_node_across_sessions():
    def tool_ids(capture):
        traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
        replay = normalize_harness(capture, traces=traces, logs=logs)
        return {n["id"] for n in nodes(replay, "Tool")}

    assert tool_ids("one") and tool_ids("one") == tool_ids("two")
    replay = normalize_harness(
        "one", traces=deepcopy(fixture("claude_traces")), logs=deepcopy(fixture("claude_logs"))
    )
    names = {n["name"] for n in nodes(replay, "Tool")}
    assert names and all(n.endswith(" [harness:tool]") for n in names)


def test_tool_label_says_whether_the_tool_is_built_in_or_from_an_mcp_server():
    from norm.harness.replay import _tool_label

    assert _tool_label("Bash", "x") == "Bash [harness:tool]"
    assert _tool_label("mcp__claude-artifacts__publish_version", "x") == (
        "publish_version [mcp:claude-artifacts]"
    )
    assert _tool_label("mcp__srv__a__b", "x") == "a__b [mcp:srv]"
    assert _tool_label("mcp__broken", "x") == "mcp__broken [harness:tool]"
    assert _tool_label("", "x") == "Unknown tool [x]"


def test_agent_identity_tag_is_the_agent_id():
    did = {"ioc.agent.id": "did:key:z6Mk1"}
    assert _agent_ids("one", "my-agent", **did) == _agent_ids("two", "renamed", **did)
    assert _agent_ids("one", "my-agent", **did) != _agent_ids("one", "my-agent")


def test_listener_agent_spans_with_a_renamed_service_are_still_claude():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    for row in traces:
        row["ServiceName"] = "my-agent"
        row["ResourceAttributes"] = {"service.name": "my-agent"}
    for row in logs:
        row["ServiceName"] = "my-agent"
        row["ResourceAttributes"] = {"service.name": "my-agent"}
    replay = normalize_harness("test", traces=traces, logs=logs)
    assert nodes(replay, "LLMCall") and nodes(replay, "ToolCall")
    assert {a["name"] for a in nodes(replay, "Agent")} == {"my-agent (claude-code)"}
    # the logs keep Claude's names too
    # so they still join their spans (a tool's input comes from its log)
    counts = replay.coverage["counts"]
    assert counts.get("joined_claude_tool_result") and not counts.get(
        "unmatched_claude_tool_result"
    )


def test_mas_is_named_after_the_ioc_mas_tag():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    (mas,) = nodes(normalize_harness("test", traces=traces, logs=logs), "MAS")
    assert mas["name"] == mas["id"]
    for row in traces:
        row["ResourceAttributes"]["team"] = "not-a-standard-tag"
    (mas,) = nodes(normalize_harness("test", traces=traces, logs=logs), "MAS")
    assert mas["name"] == mas["id"]
    for row in traces:
        row["ResourceAttributes"]["ioc.mas"] = "demo-team|other"
    (mas,) = nodes(normalize_harness("test", traces=traces, logs=logs), "MAS")
    assert mas["name"] == "demo-team" and mas["id"].startswith("harness:mas:")


def test_session_started_by_another_claude_session_is_a_sub_agent():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    for row in traces:
        row["ResourceAttributes"]["ioc.agent"] = "cloclo"
    child = {"session.id": "child-claude"}
    kw = dict(trace="trace-claude", service="claude-code")
    spawned = [
        _span("claude_code.interaction", "child-turn", "claude-execution", **kw, **child),
        _span("claude_code.llm_request", "child-llm", "child-turn", **kw, **child),
    ]
    for row in spawned:
        row["ResourceAttributes"]["ioc.agent"] = "cloclo"
    replay = normalize_harness("test", traces=[*traces, *spawned], logs=logs)
    names = [a["name"] for a in nodes(replay, "Agent")]
    assert names.count("cloclo sub-agent (claude-code)") == 1
    assert set(names) == {"cloclo (claude-code)", "cloclo sub-agent (claude-code)"}
    assert replay.coverage["counts"]["claude_sub_agent"] == 1
    # a top-level session (no parent span) keeps its own name
    spawned[0]["ParentSpanId"] = ""
    replay = normalize_harness("test", traces=[*traces, *spawned], logs=logs)
    assert {a["name"] for a in nodes(replay, "Agent")} == {"cloclo (claude-code)"}


def test_sessions_tagged_with_the_same_mas_share_one_mas_node():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    other = [
        _span(
            "claude_code.interaction",
            "other-turn",
            trace="trace-other",
            service="claude-code",
            **{"session.id": "other-claude"},
        ),
        _span(
            "claude_code.llm_request",
            "other-llm",
            "other-turn",
            trace="trace-other",
            service="claude-code",
            **{"session.id": "other-claude"},
        ),
    ]
    # untagged: one MAS per session
    assert len(nodes(normalize_harness("test", traces=[*traces, *other], logs=logs), "MAS")) == 2
    for row in [*traces, *other]:
        row["ResourceAttributes"]["ioc.mas"] = "demo-team"
    replay = normalize_harness("test", traces=[*traces, *other], logs=logs)
    (mas,) = nodes(replay, "MAS")
    assert mas["name"] == "demo-team"
    assert len(nodes(replay, "Session")) == 2 and len(nodes(replay, "MASCall")) == 2
    # ...and across runs: the id does not depend on the capture (the SCOPE Lite session)
    again = normalize_harness("another-capture", traces=[*traces, *other], logs=logs)
    assert nodes(again, "MAS") == [mas]


def test_resource_ioc_mas_id_is_the_mas_node_and_wins_over_the_name():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    for row in traces:
        row["ResourceAttributes"]["ioc.mas.id"] = "team-7"
    (by_id,) = nodes(normalize_harness("test", traces=traces, logs=logs), "MAS")
    assert by_id["name"] == "team-7" and by_id["id"].startswith("harness:mas:")
    for row in traces:
        row["ResourceAttributes"]["ioc.mas"] = "demo-team"
    (named,) = nodes(normalize_harness("other-capture", traces=traces, logs=logs), "MAS")
    assert named["id"] == by_id["id"] and named["name"] == "demo-team"
    for row in traces:
        row["ResourceAttributes"]["ioc.mas.id"] = "team-8"
    (other,) = nodes(normalize_harness("test", traces=traces, logs=logs), "MAS")
    assert other["id"] != by_id["id"]


def test_mas_comes_from_the_callers_span_in_the_same_trace():
    traces, logs = deepcopy(fixture("claude_traces")), deepcopy(fixture("claude_logs"))
    trace = traces[0]["TraceId"]
    caller = {
        "Timestamp": "2026-01-01 00:00:00.000000000",
        "TraceId": trace,
        "SpanId": "caller-send",
        "ParentSpanId": "",
        "ServiceName": "agentbridge",
        "SpanName": "agentbridge.a2a.send",
        "Duration": 1_000_000,
        "StatusCode": "Unset",
        "ResourceAttributes": {"ioc.mas": "team-x", "ioc.mas.id": "team-x-id"},
        "SpanAttributes": {},
    }
    (mas,) = nodes(normalize_harness("test", traces=[*traces, caller], logs=logs), "MAS")
    assert mas["name"] == "team-x"
    (same,) = nodes(normalize_harness("other", traces=[*traces, caller], logs=logs), "MAS")
    assert same["id"] == mas["id"]
    # a span of another trace does not name the MAS
    caller["TraceId"] = "someone-elses-trace"
    (plain,) = nodes(normalize_harness("test", traces=[*traces, caller], logs=logs), "MAS")
    assert plain["name"] == plain["id"]


def test_codex_usage_and_payload_boundary():
    logs = fixture("codex_logs")
    traces = [
        {
            "TraceId": "background",
            "SpanId": "fs-call",
            "ServiceName": "codex-app-server",
            "SpanName": "fs.read_file",
            "SpanAttributes": {},
        }
    ]
    replay = normalize_harness("test", traces=traces, logs=logs)
    assert len(nodes(replay, "AgentCall")) == len(nodes(replay, "ToolCall")) == 1
    assert not nodes(replay, "LLMCall")
    assert replay.coverage["counts"]["unmatched_codex_sse_usage"] == 1
    assert replay.coverage["counts"]["codex_housekeeping"] == 2
    assert {s["content"] for s in nodes(replay, "State")} == {"(no content recorded)"}
    approved = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    assert approved.edges == replay.edges
    assert {s["id"] for s in nodes(approved, "State")} == {s["id"] for s in nodes(replay, "State")}
    contents = {s["content"] for s in nodes(approved, "State")}
    assert {"Synthetic turn input", "Synthetic turn output", "Synthetic tool output"} <= contents
    assert "Synthetic" not in repr(approved.coverage)


def test_claude_bare_log_names_and_housekeeping_response():
    traces, logs = fixture("claude_traces"), fixture("claude_logs")
    traces[0]["SpanAttributes"]["user_prompt"] = "<redacted>"
    logs[0]["LogAttributes"]["prompt"] = "Synthetic turn input"
    for row in logs:
        attrs = row["LogAttributes"]
        attrs["event.name"] = attrs["event.name"].removeprefix("claude_code.")
        row["EventName"] = ""
    traces[-1]["SpanAttributes"]["query_source_safe"] = "away_summary"
    for source, response in (
        ("repl_main_thread", "Synthetic turn output"),
        ("away_summary", "Synthetic background summary"),
    ):
        logs.append(
            {
                "ServiceName": "claude-code",
                "TraceId": "trace-claude",
                "SpanId": "claude-turn",
                "EventName": "",
                "LogAttributes": {
                    "event.name": "assistant_response",
                    "session.id": "native-claude",
                    "query_source": source,
                    "response": response,
                },
            }
        )
    replay = normalize_harness("test", traces=traces, logs=logs, include_content=True)
    (llm,) = nodes(replay, "LLMCall")
    assert replay.coverage["claude_cost_usd_by_call"] == {llm["id"]: 0.02}
    assert replay.coverage["counts"]["joined_claude_tool_result"] == 1
    states = {s["id"]: s["content"] for s in nodes(replay, "State")}
    turn = next(node for node in nodes(replay, "AgentCall") if node.get("spanId") == "claude-turn")
    assert call_io(replay, turn) == {
        "hasInitialState": "Synthetic turn input",
        "hasFinalState": "Synthetic turn output",
    }
    assert "Synthetic background summary" not in states.values()


def test_ambiguous_evidence_is_not_assigned():
    traces = fixture("claude_traces")
    logs = fixture("claude_logs")
    conflict = deepcopy(logs[-1])
    conflict["LogAttributes"]["cost_usd"] = "9"
    codex = fixture("codex_logs")
    second_turn = deepcopy(codex[-2])
    second_turn["LogAttributes"]["turn.id"] = "turn-2"
    replay = normalize_harness("test", traces=traces, logs=[*logs, conflict, *codex, second_turn])
    assert replay.coverage["counts"]["ambiguous_claude_api_request"] == 2
    assert replay.coverage["claude_cost_usd_by_call"] == {}
    assert replay.coverage["counts"]["ambiguous_codex_turn"] == 2
    assert len(nodes(replay, "Session")) == 2
    assert len(nodes(replay, "ToolCall")) == 1  # Claude tool only


def test_codex_explicit_request_id_allows_usage_without_borrowing_turn_io():
    logs = fixture("codex_logs")
    for row in logs[1:3]:
        row["LogAttributes"]["request_id"] = "synthetic-request"
    replay = normalize_harness("test", logs=logs, include_content=True)
    (llm,) = nodes(replay, "LLMCall")
    assert llm["promptTokenCount"] == 15
    states = {s["id"]: s["content"] for s in nodes(replay, "State")}
    assert {
        states[e["to_id"]]
        for e in replay.edges
        if e["from_id"] == llm["id"] and e["edge_type"] in {"hasInitialState", "hasFinalState"}
    } == {"(no content recorded)"}
    assert replay.coverage["counts"]["joined_codex_sse_usage"] == 1


def test_synthetic_bridge_evidence_and_explicit_shared_session():
    traces = fixture("claude_traces")
    logs = fixture("codex_logs")
    for row in traces + logs:
        row["ResourceAttributes"]["ioc.session.id"] = "shared-session"
    send, receive = [
        {
            "SpanName": f"a2a_slimrpc_{direction}.task",
            "TraceId": "trace-claude",
            "SpanId": direction,
            "ParentSpanId": parent,
            "ServiceName": "synthetic-bridge",
            "ResourceAttributes": {"ioc.session.id": "shared-session"},
            "SpanAttributes": {"a2a.context_id": "context-a", "peer.did": "did:example:peer"},
        }
        for direction, parent in (("send", "claude-tool"), ("receive", "send"))
    ]
    replay = normalize_harness("test", traces=[*traces, send, receive], logs=logs)
    assert len(nodes(replay, "Session")) == 1
    assert replay.coverage["hops"][0]["classification"] == "bridge_only"
    for row in logs:
        if row["TraceId"] == "trace-codex":
            row.update(TraceId="trace-claude", SpanId="receive")
    replay = normalize_harness("test", traces=[*traces, send, receive], logs=logs)
    (hop,) = replay.coverage["hops"]
    assert hop["classification"] == "end_to_end"
    assert hop["caller_call_id"] != hop["callee_call_id"]
    assert hop["context_id_observed"] and hop["peer_did_observed"]


def test_unknown_service_cannot_claim_a_harness_event():
    row = fixture("codex_logs")[-2]
    row["ServiceName"] = "muse"
    replay = normalize_harness("test", logs=[row])
    assert replay.nodes == []
    assert replay.coverage["counts"]["unsupported_source"] == 1


def _span(name, span, parent="", trace="trace-codex", service="codex_exec", second=0, **attrs):
    return {
        "Timestamp": f"2026-01-01 02:00:{second:02d}.000000000",
        "TraceId": trace,
        "SpanId": span,
        "ParentSpanId": parent,
        "ServiceName": service,
        "SpanName": name,
        "Duration": 1_000_000_000,
        "StatusCode": "Unset",
        "ResourceAttributes": {},
        "SpanAttributes": attrs,
    }


TURN = {"turn.id": "turn-a"}
CONV = {"conversation.id": "native-codex", **TURN}


def codex_spans(parent=""):
    """Native span shapes observed from `codex exec` 0.172 (synthetic IDs)."""
    return [
        _span("turn/start", "rpc", parent, **TURN),
        _span("codex.turn_input", "input", "rpc", **CONV),
        _span("session_task.turn", "task", "input", model="codex-example", **TURN),
        _span("run_turn", "run", "task", **CONV),
        _span(
            "run_sampling_request",
            "sample",
            "run",
            second=1,
            model="codex-example",
            turn_id="turn-a",
        ),
        _span("handle_responses", "chunk", "sample"),
        _span(
            "handle_responses",
            "done",
            "sample",
            **{"gen_ai.usage.input_tokens": "120", "gen_ai.usage.output_tokens": "8"},
        ),
        _span(
            "exec",
            "tool",
            "done",
            second=2,
            call_id="call-1",
            tool_name="exec",
            **{"codex.tool.phase": "dispatch"},
            **CONV,
        ),
        _span("fs.read_file", "fs", "run"),
    ]


def codex_tool_log():
    return {
        "Timestamp": "2026-01-01 02:00:03.000000000",
        "TraceId": "trace-codex",
        "ServiceName": "codex_exec",
        "ResourceAttributes": {},
        "LogAttributes": {
            "event.name": "codex.tool_result",
            "conversation.id": "native-codex",
            "call_id": "call-1",
            "tool_name": "exec",
            "success": "true",
        },
    }


def tap_codex_spans():
    common = {"ioc.agent.harness": "codex", **CONV, "ioc.turn.id": "turn-a"}
    return [
        _span(
            "ioc.session codex",
            "anchor",
            trace="trace-tap",
            service="harness-tap",
            **{**common, "ioc.span.type": "session_anchor"},
        ),
        _span(
            "invoke_agent codex",
            "tap-turn",
            "anchor",
            "trace-tap",
            "harness-tap",
            **{**common, "gen_ai.operation.name": "invoke_agent"},
        ),
        _span(
            "chat codex-example",
            "tap-chat",
            "tap-turn",
            "trace-tap",
            "harness-tap",
            1,
            **{
                **common,
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": "codex-example",
                "gen_ai.response.id": "resp-1",
                "gen_ai.usage.input_tokens": "120",
            },
        ),
        _span(
            "execute_tool Bash",
            "tap-tool",
            "tap-turn",
            "trace-tap",
            "harness-tap",
            2,
            **{
                **common,
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "Bash",
                "gen_ai.tool.call.id": "call-1",
            },
        ),
    ]


@pytest.mark.parametrize("source", ["codex", "codex-tap", "claude-tap", "muse"])
def test_replay_preserves_opt_in_turn_messages(source):
    messages = {
        "gen_ai.input.messages": "Synthetic turn input",
        "gen_ai.output.messages": "Synthetic turn output",
    }
    expected_input = messages["gen_ai.input.messages"]
    if source == "codex":
        traces = codex_spans()
        traces[2]["SpanAttributes"].update(messages)
    elif source == "codex-tap":
        tap_turn = tap_codex_spans()[1]
        tap_turn["SpanAttributes"].update(messages)
        traces = codex_spans()
        expected_input = "Synthetic turn input from native span"
        traces[2]["SpanAttributes"].update(
            {"gen_ai.input.messages": expected_input, "gen_ai.output.messages": "<redacted>"}
        )
        traces.append(tap_turn)
    elif source == "claude-tap":
        traces = [
            _span(
                "invoke_agent claude-code",
                "tap-turn",
                service="harness-tap",
                **{
                    "ioc.agent.harness": "claude-code",
                    "session.id": "native-claude",
                    "ioc.turn.id": "turn-1",
                    "gen_ai.operation.name": "invoke_agent",
                    **messages,
                },
            )
        ]
    else:
        traces = [muse_span("muse-turn", "turn", **messages)]

    default = normalize_harness("test", traces=traces)
    assert "Synthetic turn" not in repr(default.nodes)
    replay = normalize_harness("test", traces=traces, include_content=True)
    assert replay.edges == default.edges
    (turn,) = nodes(replay, "AgentCall")
    assert call_io(replay, turn) == {
        "hasInitialState": expected_input,
        "hasFinalState": "Synthetic turn output",
    }


def test_codex_exec_native_spans_build_turn_model_and_tool_calls():
    replay = normalize_harness("test", traces=codex_spans(), logs=[codex_tool_log()])
    (turn,) = nodes(replay, "AgentCall")
    (llm,) = nodes(replay, "LLMCall")
    (tool,) = nodes(replay, "ToolCall")
    assert (llm["promptTokenCount"], llm["completionTokenCount"]) == (120, 8)
    assert tool["success"] is True
    assert {n["name"] for n in nodes(replay, "Tool")} == {"exec [harness:tool]"}
    graph_edges = {(e["edge_type"], e["from_id"], e["to_id"]) for e in replay.edges}
    assert {
        ("hasLLMCall", turn["id"], llm["id"]),
        ("hasToolCall", turn["id"], tool["id"]),
    } <= graph_edges
    counts = replay.coverage["counts"]
    assert "unsupported_source" not in counts
    assert counts["codex_housekeeping"] == 1 and counts["joined_codex_tool_result"] == 1


def test_codex_native_prompt_and_response_logs_join_the_span_turn():
    prompt = {
        "Timestamp": "2026-01-01 02:00:00.000000000",
        "TraceId": "trace-codex",
        "ServiceName": "codex_exec",
        "ResourceAttributes": {},
        "LogAttributes": {
            "event.name": "codex.user_prompt",
            "conversation.id": "native-codex",
            "prompt": "Synthetic turn input",
        },
    }
    response = {
        **prompt,
        "Timestamp": "2026-01-01 02:00:02.000000000",
        "LogAttributes": {
            "event.name": "codex.agent_response",
            "conversation.id": "native-codex",
            "turn.id": "turn-a",
            "response": "Synthetic turn output",
            "response_truncated": "false",
        },
    }
    replay = normalize_harness(
        "test", traces=codex_spans(), logs=[prompt, response], include_content=True
    )
    (turn,) = nodes(replay, "AgentCall")
    (model,) = nodes(replay, "LLMCall")
    assert call_io(replay, turn) == {
        "hasInitialState": "Synthetic turn input",
        "hasFinalState": "Synthetic turn output",
    }
    assert set(call_io(replay, model).values()) == {"(no content recorded)"}
    counts = replay.coverage["counts"]
    assert counts["derived_codex_turn_trace"] == 1 and "missing_codex_turn" not in counts


def test_tap_defers_to_native_codex_and_fills_in_without_it():
    native = normalize_harness("test", traces=codex_spans() + tap_codex_spans())
    alone = normalize_harness("test", traces=codex_spans())
    assert (native.nodes, native.edges) == (alone.nodes, alone.edges)
    counts = native.coverage["counts"]
    assert counts["tap_matched_native"] == 2 and counts["superseded_tap_llm_call"] == 1
    assert "unsupported_tap_span" not in counts

    tap_only = normalize_harness("test", traces=tap_codex_spans())
    assert len(nodes(tap_only, "AgentCall")) == len(nodes(tap_only, "ToolCall")) == 1
    (llm,) = nodes(tap_only, "LLMCall")
    assert llm["promptTokenCount"] == 120
    # The tap names the turn and tool call as the native spans do.
    assert {n["id"] for n in nodes(tap_only, "AgentCall")} == {
        n["id"] for n in nodes(alone, "AgentCall")
    }
    assert {n["id"] for n in nodes(tap_only, "ToolCall")} == {
        n["id"] for n in nodes(alone, "ToolCall")
    }


def test_claude_without_interaction_span_uses_prompt_id_then_session():
    traces = [t for t in fixture("claude_traces") if t["SpanName"] != "claude_code.interaction"]
    for row in traces:
        row["ParentSpanId"] = "" if row["SpanName"] == "claude_code.tool" else row["ParentSpanId"]
        row["SpanAttributes"].pop("agent_id", None)
    logs = [
        {
            "TraceId": "",
            "ServiceName": "claude-code",
            "ResourceAttributes": {},
            "LogAttributes": {"session.id": "native-claude", "prompt.id": "prompt-1", **attrs},
        }
        for attrs in (
            {"event.name": "claude_code.tool_result", "tool_use_id": "tool-1", "success": "true"},
            {"event.name": "claude_code.api_request", "request_id": "request-1"},
        )
    ]
    replay = normalize_harness("test", traces=traces, logs=logs)
    (turn,) = nodes(replay, "AgentCall")
    assert replay.coverage["counts"]["derived_claude_prompt_turn"] == 1
    assert "missing_claude_owner" not in replay.coverage["counts"]
    owned = {
        e["to_id"]
        for e in replay.edges
        if e["from_id"] == turn["id"] and e["edge_type"] in {"hasToolCall", "hasLLMCall"}
    }
    assert owned == {n["id"] for n in nodes(replay, "ToolCall") + nodes(replay, "LLMCall")}

    traces_only = normalize_harness("test", traces=traces)
    assert len(nodes(traces_only, "AgentCall")) == 1
    assert traces_only.coverage["counts"]["derived_claude_session_owner"] == 1


def test_tap_claude_turns_only_without_native_claude_evidence():
    tap = _span(
        "invoke_agent claude-code",
        "tap-claude",
        trace="trace-tap",
        service="harness-tap",
        **{
            "ioc.agent.harness": "claude-code",
            "session.id": "native-claude",
            "ioc.turn.id": "turn-1",
            "gen_ai.operation.name": "invoke_agent",
        },
    )
    with_native = normalize_harness("test", traces=[*fixture("claude_traces"), tap])
    without_tap = normalize_harness("test", traces=fixture("claude_traces"))
    assert len(nodes(with_native, "AgentCall")) == len(nodes(without_tap, "AgentCall"))
    assert with_native.coverage["counts"]["superseded_tap_claude_agent_call"] == 1
    assert len(nodes(normalize_harness("test", traces=[tap]), "AgentCall")) == 1


def test_trace_parent_hop_links_codex_turn_to_the_claude_tool_that_launched_it():
    claude = fixture("claude_traces")
    codex = codex_spans(parent="claude-execution")
    for row in codex:
        row["TraceId"] = "trace-claude"
    replay = normalize_harness("test", traces=[*claude, *codex])
    (hop,) = replay.coverage["trace_hops"]
    calls = {n["id"]: n for n in nodes(replay, "AgentCall")}
    tools = {n["id"]: n for n in nodes(replay, "ToolCall")}
    assert calls[hop["caller_call_id"]]["spanId"] == "claude-turn"
    assert calls[hop["callee_call_id"]]["spanId"] == "task"
    assert hop["via_call_id"] in tools
    assert (hop["caller_harness"], hop["callee_harness"]) == ("claude-code", "codex")
    # Without propagated context there is no hop, only separate sessions.
    assert normalize_harness("test", traces=[*claude, *codex_spans()]).coverage["trace_hops"] == []


def _agentbridge_replay(*, callee_under_receive):
    traces = [*fixture("claude_traces"), *fixture("agentbridge_traces")]
    logs = fixture("codex_logs")
    if callee_under_receive:
        # What a TRACEPARENT handed from `agentbridge register` to Codex would produce.
        for row in logs:
            if row["TraceId"] == "trace-codex":
                row.update(TraceId="trace-claude", SpanId="ab-receive")
    return normalize_harness("test", traces=traces, logs=logs)


def test_agentbridge_hop_spans_are_bridge_evidence():
    replay = _agentbridge_replay(callee_under_receive=True)
    (hop,) = replay.coverage["hops"]
    assert hop["bridge"] == "agentbridge"
    assert hop["classification"] == "end_to_end"
    assert hop["caller_call_id"] != hop["callee_call_id"]
    assert hop["task_id_observed"] and hop["peer_did_observed"]
    assert not hop["context_id_observed"]
    assert (hop["send_outcome"], hop["receive_outcome"]) == ("completed", "completed")
    assert "unsupported_source" not in replay.coverage["counts"]


def _delegations(replay):
    return {
        (e["edge_type"], e["from_id"], e["to_id"])
        for e in replay.edges
        if e["edge_type"] in {"createdBy", "ownedBy"}
    }


def test_agentbridge_hop_is_a_task_created_by_the_caller_and_owned_by_the_callee():
    replay = _agentbridge_replay(callee_under_receive=True)
    (hop,) = replay.coverage["hops"]
    (task,) = nodes(replay, "Task")
    assert task["status"] == "complete"
    assert task["name"] == "Delegated over agentbridge"
    assert _delegations(replay) == {
        ("createdBy", task["id"], hop["caller_call_id"]),
        ("ownedBy", task["id"], hop["callee_call_id"]),
    }
    assert replay.coverage["counts"]["delegated_task"] == 1


def test_trace_parent_hop_is_a_task_without_a_status():
    claude = fixture("claude_traces")
    codex = codex_spans(parent="claude-execution")
    for row in codex:
        row["TraceId"] = "trace-claude"
    replay = normalize_harness("test", traces=[*claude, *codex])
    (hop,) = replay.coverage["trace_hops"]
    (task,) = nodes(replay, "Task")
    assert "status" not in task and task["name"] == "Delegated by trace context"
    assert ("ownedBy", task["id"], hop["callee_call_id"]) in _delegations(replay)


def test_agentbridge_hop_without_harness_context_is_bridge_only():
    replay = _agentbridge_replay(callee_under_receive=False)
    (hop,) = replay.coverage["hops"]
    assert hop["classification"] == "bridge_only"
    assert "caller_call_id" in hop and "callee_call_id" not in hop
    # No known delegate, so no Task.
    assert nodes(replay, "Task") == []


def test_agentbridge_legacy_shadi_span_names_still_replay():
    current = _agentbridge_replay(callee_under_receive=True)
    traces = [*fixture("claude_traces"), *fixture("agentbridge_traces")]
    for row in traces:
        row["SpanName"] = row["SpanName"].replace("agentbridge.a2a.", "shadi.a2a.")
    logs = fixture("codex_logs")
    for row in logs:
        if row["TraceId"] == "trace-codex":
            row.update(TraceId="trace-claude", SpanId="ab-receive")
    legacy = normalize_harness("test", traces=traces, logs=logs)
    assert [h["classification"] for h in legacy.coverage["hops"]] == ["end_to_end"]
    assert legacy.coverage["hops"][0].keys() == current.coverage["hops"][0].keys()


def test_agentbridge_caller_is_the_turn_owning_the_tool_without_an_interaction_span():
    # `claude -p` can export no claude_code.interaction span; the send's parent
    # tool call still belongs to a derived turn.
    traces = [
        row for row in fixture("claude_traces") if row["SpanName"] != "claude_code.interaction"
    ]
    for row in traces:
        if row["SpanName"] == "claude_code.tool":
            row["ParentSpanId"] = ""
    traces += fixture("agentbridge_traces")
    logs = fixture("codex_logs")
    for row in logs:
        if row["TraceId"] == "trace-codex":
            row.update(TraceId="trace-claude", SpanId="ab-receive")
    replay = normalize_harness("test", traces=traces, logs=logs)
    (hop,) = replay.coverage["hops"]
    assert hop["classification"] == "end_to_end"
    turns = {n["id"] for n in nodes(replay, "AgentCall")}
    assert {hop["caller_call_id"], hop["callee_call_id"]} <= turns
    assert hop["caller_call_id"] != hop["callee_call_id"]


@pytest.mark.parametrize("shared_session", [False, True])
def test_agentbridge_caller_is_the_turn_admitted_by_the_receive_above_the_send(shared_session):
    # Claude was itself asked over agentbridge, then forwards the work: its send span
    # hangs under the receive that admitted its turn, not under one of the turn's tools.
    # One turn only: a second owner under the same receive would make the caller ambiguous.
    traces = [r for r in fixture("claude_traces") if r["SpanName"] != "claude_code.llm_request"]
    send, receive = fixture("agentbridge_traces")
    inbound_send = {**send, "SpanId": "in-send", "ParentSpanId": ""}
    inbound_receive = {**receive, "SpanId": "in-receive", "ParentSpanId": "in-send"}
    for row in traces:
        if row["SpanName"] == "claude_code.interaction":
            row["ParentSpanId"] = "in-receive"
    send["ParentSpanId"] = "in-receive"
    logs = fixture("codex_logs")
    for row in logs:
        if row["TraceId"] == "trace-codex":
            row.update(TraceId="trace-claude", SpanId="ab-receive")
    traces = [*traces, inbound_send, inbound_receive, send, receive]
    if shared_session:  # what SCOPE Lite does: one `ioc.session.id` on every record of the run
        for row in [*traces, *logs]:
            row["ResourceAttributes"] = {
                **row.get("ResourceAttributes", {}),
                "ioc.session.id": "run",
            }
    replay = normalize_harness("test", traces=traces, logs=logs)
    # The inbound hop has no caller turn (an external client); the forwarded one has.
    (hop,) = [h for h in replay.coverage["hops"] if "caller_call_id" in h]
    assert hop["classification"] == "end_to_end"
    assert hop["caller_call_id"] != hop["callee_call_id"]
    assert ("createdBy", hop["caller_call_id"]) in {
        (e["edge_type"], e["to_id"]) for e in replay.edges if e["edge_type"] == "createdBy"
    }


def _claude_receiver(*, with_model_span):
    """A standalone `agentbridge delegate` to a Claude listener: Claude's logs carry
    the receive span context while its model span is an unrelated root."""
    send, receive = fixture("agentbridge_traces")
    send.update(TraceId="trace-bridge", ParentSpanId="")
    receive.update(TraceId="trace-bridge")
    native = {"session.id": "native-claude", "prompt.id": "prompt-1"}
    traces = [send, receive]
    if with_model_span:
        traces.append(
            _span(
                "claude_code.llm_request",
                "llm-root",
                trace="trace-other",
                service="claude-code",
                model="claude-example",
                **native,
            )
        )
    prompt = {
        "Timestamp": "2026-01-01 02:00:00.000000000",
        "TraceId": "trace-bridge",
        "SpanId": "ab-receive",
        "ServiceName": "claude-code",
        "ResourceAttributes": {},
        "LogAttributes": {"event.name": "user_prompt", **native},
    }
    return normalize_harness("test", traces=traces, logs=[prompt])


def test_claude_receiver_is_linked_through_its_prompt_log_span_context():
    for with_model_span in (True, False):
        replay = _claude_receiver(with_model_span=with_model_span)
        (hop,) = replay.coverage["hops"]
        (turn,) = nodes(replay, "AgentCall")
        # The sender is the standalone CLI, so there is no caller turn.
        assert hop["classification"] == "bridge_only" and "caller_call_id" not in hop
        assert hop["callee_call_id"] == turn["id"]
        counts = replay.coverage["counts"]
        assert counts["derived_claude_prompt_turn"] == 1
        assert counts.get("derived_claude_log_turn", 0) == (0 if with_model_span else 1)


def test_claude_prompt_log_outside_the_receive_is_not_a_callee():
    # Same span ID on another trace: only exact (TraceId, SpanId) context counts.
    send, receive = fixture("agentbridge_traces")
    send.update(TraceId="trace-bridge", ParentSpanId="")
    receive.update(TraceId="trace-bridge")
    prompt = {
        "Timestamp": "2026-01-01 02:00:00.000000000",
        "TraceId": "trace-elsewhere",
        "SpanId": "ab-receive",
        "ServiceName": "claude-code",
        "ResourceAttributes": {},
        "LogAttributes": {
            "event.name": "user_prompt",
            "session.id": "native-claude",
            "prompt.id": "prompt-1",
        },
    }
    (hop,) = normalize_harness("test", traces=[send, receive], logs=[prompt]).coverage["hops"]
    assert "callee_call_id" not in hop


def test_agentbridge_send_without_receive_and_mixed_protocols():
    send, receive = fixture("agentbridge_traces")
    replay = normalize_harness("test", traces=[*fixture("claude_traces"), send])
    assert replay.coverage["hops"] == []
    assert replay.coverage["counts"]["missing_bridge_receive"] == 1
    receive["SpanName"] = "a2a_slimrpc_receive.task"
    replay = normalize_harness("test", traces=[*fixture("claude_traces"), send, receive])
    assert replay.coverage["hops"] == []
    assert replay.coverage["counts"]["mixed_bridge_protocol"] == 1
