#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from copy import deepcopy
from pathlib import Path

from norm import load_otel_export, normalize_harness

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return load_otel_export(FIXTURES / f"harness_{name}.jsonl")


def nodes(replay, kind):
    return [n for n in replay.nodes if n["node_type"] == kind]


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
    (final,) = (
        e["to_id"]
        for e in replay.edges
        if e["from_id"] == turn["id"] and e["edge_type"] == "hasFinalState"
    )
    assert states[final] == "Synthetic turn output"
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


def test_codex_exec_native_spans_build_turn_model_and_tool_calls():
    replay = normalize_harness("test", traces=codex_spans(), logs=[codex_tool_log()])
    (turn,) = nodes(replay, "AgentCall")
    (llm,) = nodes(replay, "LLMCall")
    (tool,) = nodes(replay, "ToolCall")
    assert (llm["promptTokenCount"], llm["completionTokenCount"]) == (120, 8)
    assert tool["success"] is True
    assert {n["name"].split(" [")[0] for n in nodes(replay, "Tool")} == {"exec"}
    graph_edges = {(e["edge_type"], e["from_id"], e["to_id"]) for e in replay.edges}
    assert {
        ("hasLLMCall", turn["id"], llm["id"]),
        ("hasToolCall", turn["id"], tool["id"]),
    } <= graph_edges
    counts = replay.coverage["counts"]
    assert "unsupported_source" not in counts
    assert counts["codex_housekeeping"] == 1 and counts["joined_codex_tool_result"] == 1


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


def test_agentbridge_hop_without_harness_context_is_bridge_only():
    (hop,) = _agentbridge_replay(callee_under_receive=False).coverage["hops"]
    assert hop["classification"] == "bridge_only"
    assert "caller_call_id" in hop and "callee_call_id" not in hop


def test_agentbridge_send_without_receive_and_mixed_protocols():
    send, receive = fixture("agentbridge_traces")
    replay = normalize_harness("test", traces=[*fixture("claude_traces"), send])
    assert replay.coverage["hops"] == []
    assert replay.coverage["counts"]["missing_bridge_receive"] == 1
    receive["SpanName"] = "a2a_slimrpc_receive.task"
    replay = normalize_harness("test", traces=[*fixture("claude_traces"), send, receive])
    assert replay.coverage["hops"] == []
    assert replay.coverage["counts"]["mixed_bridge_protocol"] == 1
