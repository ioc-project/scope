#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Replay ClickHouse harness telemetry without IOA Observe inference."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from scope_ontology.models import edges as E
from scope_ontology.models import nodes as N
from scope_ontology.models.base import KGEdge, KGNode

from ..clickhouse import parse_timestamp

CLAUDE, CODEX, MUSE = "claude-code", "codex", "muse-code"
CLAUDE_SERVICES = frozenset({"claude-code", "claude_code"})
# `codex exec` exports as codex_exec; the app server and CLI use the others.
CODEX_SERVICES = frozenset({"codex", "codex-app-server", "codex-cli", "codex_exec", "codex-exec"})
NATIVE_SOURCES = {
    **dict.fromkeys(CLAUDE_SERVICES, CLAUDE),
    **dict.fromkeys(CODEX_SERVICES, CODEX),
    MUSE: MUSE,
}
# backend/harness-tap: supplementary hook and rollout evidence for either harness.
TAP_SERVICE = "harness-tap"
# Native Codex spans that bound one turn, most complete first.
CODEX_TURN_SPANS = ("session_task.turn", "run_turn", "codex.turn_input")
CODEX_SAMPLING = "run_sampling_request"
INTERACTION, LLM, TOOL = ("claude_code." + name for name in ("interaction", "llm_request", "tool"))
EXECUTION, PERMISSION = f"{TOOL}.execution", f"{TOOL}.blocked_on_user"
# Hop spans, per protocol: (send names, receive names). AgentBridge emitted
# shadi.a2a.* while it lived in agntcy/shadi and agentbridge.a2a.* from v0.7.0
# (agntcy/agentbridge); both are accepted so older captures still replay.
BRIDGES = {
    "ioa_observe": (("a2a_slimrpc_send.task",), ("a2a_slimrpc_receive.task",)),
    "agentbridge": (
        ("agentbridge.a2a.send", "shadi.a2a.send"),
        ("agentbridge.a2a.receive", "shadi.a2a.receive"),
    ),
}
SENDS = frozenset(name for sends, _ in BRIDGES.values() for name in sends)
RECEIVES = frozenset(name for _, receives in BRIDGES.values() for name in receives)
BRIDGE_SPANS = SENDS | RECEIVES
BRIDGE_PROTOCOL = {
    name: proto for proto, sides in BRIDGES.items() for names in sides for name in names
}
# A2A task states (the peer's reply on send, the admission result on receive)
# as mas:Task statuses. Unlisted states leave the status unset.
TASK_STATUS = {
    "submitted": "assigned",
    "working": "in_progress",
    "input-required": "in_progress",
    "completed": "complete",
    "failed": "failed",
    "rejected": "failed",
    "canceled": "failed",
}
CODEX_EVENTS = {
    "conversation_starts",
    "startup_phase",
    "websocket_connect",
    "websocket_request",
    "user_prompt",
    "turn_ttft",
    "sse_event",
    "tool_result",
    "agent_response",
    "api_request",
}
CODEX_HOUSEKEEPING = {
    "initialize",
    "config/read",
    "auth",
    "thread/list",
    "list_models",
    "endpoint_session.execute_with",
    "fetch_recommended_plugins",
    "recommended_plugins_mode_for_config",
}
CLAUDE_HOUSEKEEPING = {"away_summary", "generate_session_title", "prompt_suggestion"}
CLAUDE_LOG_EVENTS = {
    f"claude_code.{name}"
    for name in (
        "api_request",
        "tool_result",
        "tool_decision",
        "user_prompt",
        "assistant_response",
    )
}

Row = dict[str, Any]
Key = tuple[str, ...]
Payload = tuple[str, Any]
Sides = tuple[Payload, Payload]


def _message_sides(attrs: Row) -> Sides:
    return (
        ("gen_ai.input.messages", attrs.get("gen_ai.input.messages")),
        ("gen_ai.output.messages", attrs.get("gen_ai.output.messages")),
    )


def _has_payload(payload: Payload) -> bool:
    key, value = payload
    if isinstance(value, str):
        return value.strip().lower() not in {
            "",
            "<redacted>",
            "[redacted]",
            "redacted",
            "(redacted)",
        }
    return key.startswith("gen_ai.") and isinstance(value, list) and bool(value)


def _id(kind: str, *parts: str) -> str:
    digest = hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]
    return f"harness:{kind}:{digest}"


def _text(*values: Any) -> str:
    return next((v for v in values if isinstance(v, str) and v.strip()), "")


# Claude Code shortens a long ``tool_input`` to its head and tail around ``…[719 chars]``.
_CUT_INPUT = re.compile(r"…\[\d+ chars\]")


def _claude_tool_input(attrs: dict[str, Any]) -> str:
    """
    The input of a Claude tool call: the JSON of ``tool_input`` or, where that was cut short,
    the full ``tool_parameters`` (``{"bash_command": ..., "full_command": ...}``
    for a shell command).
    """
    shown, parameters = _text(attrs.get("tool_input")), _text(attrs.get("tool_parameters"))
    if shown and not (_CUT_INPUT.search(shown) and parameters and parameters != "<REDACTED>"):
        return shown
    return parameters or shown


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _tokens(value: Any) -> int | None:
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if number.is_finite() and 0 <= number < 2**63 and number == number.to_integral_value():
        return int(number)
    return None


def _success(value: Any) -> bool | None:
    text = str(value).lower()
    return True if text in {"true", "ok"} else False if text in {"false", "error"} else None


def _label(value: Any) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[\w./:@+-]{1,160}", value) else ""


@dataclass(eq=False)
class Signal:
    fingerprint: str
    kind: str
    name: str
    source: str
    attrs: Row
    resource: Row
    trace: str
    span: str
    parent: str
    time: float | None
    duration: float | None
    outcome: bool | None
    native: str
    shared: str
    scope: Key = ()
    tap: bool = False
    # The span's events as (name, attributes). Claude Code exports a tool's output
    # as a ``tool.output`` event on the ``claude_code.tool`` span, not as an attribute.
    events: tuple[tuple[str, Row], ...] = ()

    @property
    def span_key(self) -> tuple[str, str]:
        return self.trace, self.span

    @property
    def agent(self) -> str:
        return _text(self.resource.get("ioc.agent.id"), self.attrs.get("ioc.agent.id"))

    @property
    def mas(self) -> str:
        """
        The MAS the agent belongs to, as ``ioc-join`` tags it (``ioc.mas``; first of a "|" list).
        """
        names = _text(self.attrs.get("ioc.mas"), self.resource.get("ioc.mas"))
        return names.split("|")[0].strip()

    @property
    def mas_ref(self) -> str:
        """The id of the MAS the emitter declares, as a resource attribute (``ioc.mas.id``)."""
        return _text(self.resource.get("ioc.mas.id"))

    @property
    def agent_identity(self) -> str:
        """
        The agent's stable identity (``ioc.agent.id``, e.g. its DID), when the harness is tagged.
        """
        return _text(self.attrs.get("ioc.agent.id"), self.resource.get("ioc.agent.id"))

    @property
    def agent_name(self) -> str:
        """The agent's own name (e.g. ``my-agent``), or ``""`` when the harness is anonymous.

        A listener agent's ``service.name`` is the agent's own; that wins, because a tag
        inherited from a shared settings file (``ioc.agent``) would name every instance
        the same. ``ioc.agent`` / ``agent.name`` name the harnesses that keep the stock
        ``claude-code`` service name.
        """
        service = _text(self.resource.get("service.name"))
        if service and service not in NATIVE_SOURCES and service != TAP_SERVICE:
            return service
        for key in ("ioc.agent", "agent.name"):
            if name := _text(self.attrs.get(key), self.resource.get(key)):
                return name
        return ""

    def event_text(self, event: str, key: str) -> str:
        """The first non-empty ``key`` attribute among this span's ``event`` events."""
        return next(
            (
                _text(attrs.get(key))
                for name, attrs in self.events
                if name == event and _text(attrs.get(key))
            ),
            "",
        )


def _tool_result(context: Any) -> str:
    """
    The result a tool span carries in ``new_context``: ``[TOOL RESULT: <tool>]``
    and then the result.
    """
    text = _text(context)
    head, _, rest = text.partition("\n")
    return rest.strip() if head.startswith("[TOOL RESULT:") else ""


def _tool_label(name: str, tool_id: str) -> str:
    """Where a tool comes from, in its label: ``<tool> [harness:tool]`` for the harness's own
    tools, ``<tool> [mcp:<server>]`` for those of an MCP server (``mcp__<server>__<tool>``)."""
    if not name:
        return f"Unknown tool [{tool_id}]"
    if name.startswith("mcp__") and (parts := name.split("__", 2))[2:]:
        return f"{parts[2]} [mcp:{parts[1]}]"
    return f"{name} [harness:tool]"


def _signals(rows: Iterable[Row], kind: str, counts: Counter[str]) -> list[Signal]:
    result: list[Signal] = []
    seen: set[str] = set()
    maps = (
        "ResourceAttributes",
        "SpanAttributes" if kind == "trace" else "LogAttributes",
    )
    for index, row in enumerate(rows, 1):
        try:
            if not isinstance(row, dict) or not all(isinstance(row.get(m, {}), dict) for m in maps):
                raise ValueError
            resource, attrs = (row.get(m, {}) for m in maps)
            if kind == "trace" and not _text(row.get("SpanName")):
                raise ValueError
            if kind == "log" and not any(k in row for k in ("LogAttributes", "EventName", "Body")):
                raise ValueError
            timestamp = parse_timestamp(str(row["Timestamp"])) if row.get("Timestamp") else None
            duration = _number(row.get("Duration")) if kind == "trace" else None
            if kind == "trace" and "Duration" in row and duration is None:
                raise ValueError
            fingerprint = _id("row", json.dumps(row, sort_keys=True, allow_nan=False))
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"Malformed {kind} row {index}") from None
        if fingerprint in seen:
            counts["duplicate_rows"] += 1
            continue
        seen.add(fingerprint)
        name = (
            _text(row.get("SpanName"))
            if kind == "trace"
            else _text(attrs.get("event.name"), row.get("EventName"))
        )
        service = _text(resource.get("service.name"), row.get("ServiceName"))
        tap = service == TAP_SERVICE
        if tap:
            harness = _text(attrs.get("ioc.agent.harness"), resource.get("ioc.agent.harness"))
            source = harness if harness in {CLAUDE, CODEX} else ""
        else:
            source = NATIVE_SOURCES.get(service, "")
            if not source and (
                (kind == "trace" and name.startswith("claude_code."))
                or (
                    kind == "log"
                    and (
                        name.startswith("claude_code.")
                        or _text(row.get("Body")).startswith("claude_code.")
                    )
                )
            ):
                # A listener agent renames its service after itself;
                # its spans and logs keep Claude's names.
                source = CLAUDE
        if kind == "log" and source == CLAUDE and f"claude_code.{name}" in CLAUDE_LOG_EVENTS:
            name = f"claude_code.{name}"
        native_key = "session.id" if source in {CLAUDE, MUSE} else "conversation.id"
        outcome = _success(attrs.get("success"))
        if outcome is None:
            outcome = _success(row.get("StatusCode"))
        events: tuple[tuple[str, Row], ...] = ()
        if kind == "trace":
            names, event_attrs = row.get("Events.Name"), row.get("Events.Attributes")
            if isinstance(names, list) and isinstance(event_attrs, list):
                events = tuple(
                    (n, a)
                    for n, a in zip(names, event_attrs, strict=False)
                    if isinstance(n, str) and isinstance(a, dict)
                )
        result.append(
            Signal(
                fingerprint,
                kind,
                name,
                source,
                attrs,
                resource,
                _text(row.get("TraceId")),
                _text(row.get("SpanId")),
                _text(row.get("ParentSpanId")),
                timestamp,
                duration / 1e6 if duration is not None else _number(attrs.get("duration_ms")),
                outcome,
                _text(attrs.get(native_key), resource.get(native_key)),
                _text(resource.get("ioc.session.id")),
                tap=tap,
                events=events,
            )
        )
    return result


@dataclass
class Call:
    signal: Signal
    id: str
    agent: str = ""
    owner: str = ""
    label: str = ""
    provider: str = ""
    enrichment: Signal | None = None
    details: dict[str, Any] = field(default_factory=dict)
    sides: Sides = (("", None), ("", None))
    llm: bool = False
    # Other spans that record the same call (tap evidence for a native call).
    aliases: list[Signal] = field(default_factory=list)
    derived: bool = False

    def fill_sides(self, fallback: Sides) -> None:
        initial, final = self.sides
        self.sides = (
            initial if _has_payload(initial) else fallback[0],
            final if _has_payload(final) else fallback[1],
        )


@dataclass
class HarnessReplay:
    nodes: list[Row]
    edges: list[Row]
    coverage: Row


class _Replay:
    def __init__(
        self,
        capture: str,
        traces: Iterable[Row],
        logs: Iterable[Row],
        content: bool,
        placeholders: bool = False,
        session_status: str = "done",
    ):
        self.capture = capture
        # Row-by-row use: a Codex call whose turn span has not arrived gets a placeholder turn
        # built from the call itself; the real turn span later writes the same node ids.
        self.placeholders = placeholders
        # A whole capture is normalized after the fact ("done"); a live feed says "running".
        self.session_status = session_status
        self.content = content
        self.counts: Counter[str] = Counter()
        self.spans: dict[tuple[str, str], Signal] = {}
        self.costs: dict[str, float] = {}
        self.nodes: dict[str, Row] = {}
        self.edges: dict[tuple[str, str, str], Row] = {}
        self.span_info: dict[str, tuple[float, float, str]] = {}
        self.kids: dict[str, list[str]] = {}
        self.tool_calls: set[str] = set()
        spans: dict[tuple[str, str], list[Signal]] = defaultdict(list)
        for signal in _signals(traces, "trace", self.counts):
            if all(signal.span_key):
                spans[signal.span_key].append(signal)
            else:
                self.counts["missing_span_identity"] += 1
        for key, candidates in spans.items():
            if len(candidates) == 1:
                self.spans[key] = candidates[0]
            else:
                self.counts["ambiguous_span_identity"] += len(candidates)
        self.logs = _signals(logs, "log", self.counts)
        self.rows = [*self.spans.values(), *self.logs]
        self._scope_rows()

    def identity(self, kind: str, *parts: str) -> str:
        return _id(kind, self.capture, *parts)

    def lineage(self, row: Signal) -> Iterable[Signal]:
        if not row.trace:
            return
        parent = row.parent if row.kind == "trace" else row.span
        visited = {row.span} if row.kind == "trace" else set()
        while parent and parent not in visited:
            visited.add(parent)
            ancestor = self.spans.get((row.trace, parent))
            if ancestor is None:
                break
            yield ancestor
            parent = ancestor.parent

    def _scope_rows(self) -> None:
        trace_natives: dict[Key, set[str]] = defaultdict(set)
        for row in self.rows:
            if row.source and row.trace and row.native:
                trace_natives[row.source, row.trace].add(row.native)
        memberships: dict[Key, set[str]] = defaultdict(set)
        for row in self.rows:
            if not row.source:
                continue
            if not row.native and row.trace:
                possibilities = trace_natives[row.source, row.trace]
                if len(possibilities) == 1:
                    row.native = next(iter(possibilities))
                    self.counts["derived_native_session"] += 1
            if row.native and row.shared:
                memberships[row.source, row.native].add(row.shared)
        for row in self.rows:
            if not row.source:
                continue
            options = memberships[row.source, row.native] if row.native else set()
            if len(options) > 1:
                self.counts["conflicting_shared_session"] += 1
                continue
            shared = row.shared or next(iter(options), "")
            if shared:
                row.scope = ("shared", shared)
            elif row.native:
                row.scope = ("native", row.source, row.native)

    def span_id(self, kind: str, span: Signal) -> str:
        return self.identity(kind, span.source, *span.scope, *span.span_key)

    def join_scope(self, row: Signal) -> Key:
        # A shared session is membership, not permission to join native call IDs.
        return (*row.scope, row.source, row.native) if row.scope and row.native else ()

    def join(
        self, left: Iterable[Signal], right: Iterable[Signal], key: str, label: str
    ) -> dict[Signal, Signal]:
        left_by_key: dict[Key, list[Signal]] = defaultdict(list)
        right_by_key: dict[Key, list[Signal]] = defaultdict(list)
        for rows, index in ((left, left_by_key), (right, right_by_key)):
            for row in rows:
                value = _text(row.attrs.get(key))
                scope = self.join_scope(row)
                if value and scope:
                    index[(*scope, value)].append(row)
                elif index is right_by_key:
                    self.counts[f"unmatched_{label}"] += 1
        matches = {}
        for scoped_key, candidates in right_by_key.items():
            owners = left_by_key.get(scoped_key, [])
            if len(candidates) == len(owners) == 1:
                matches[owners[0]] = candidates[0]
                self.counts[f"joined_{label}"] += 1
            elif owners:
                self.counts[f"ambiguous_{label}"] += len(candidates)
            else:
                self.counts[f"unmatched_{label}"] += len(candidates)
        return matches

    def claude(self) -> tuple[list[Call], list[Call]]:
        spans = [s for s in self.spans.values() if s.source == CLAUDE and not s.tap and s.scope]
        logs = [s for s in self.logs if s.source == CLAUDE and not s.tap]
        interactions = [s for s in spans if s.name == INTERACTION]
        models = [s for s in spans if s.name == LLM]
        tools = [s for s in spans if s.name == TOOL]
        model_logs = self.join(
            models,
            (s for s in logs if s.name == "claude_code.api_request"),
            "request_id",
            "claude_api_request",
        )
        tool_logs = self.join(
            tools,
            (s for s in logs if s.name == "claude_code.tool_result"),
            "tool_use_id",
            "claude_tool_result",
        )
        decision_logs = self.join(
            tools,
            (s for s in logs if s.name == "claude_code.tool_decision"),
            "tool_use_id",
            "claude_tool_decision",
        )
        enrichments: dict[tuple[Signal, str], list[Signal]] = defaultdict(list)
        for span in spans:
            if span.name in {EXECUTION, PERMISSION}:
                tool = next(
                    (
                        p
                        for p in self.lineage(span)
                        if p.name == TOOL and self._same_native(span, p)
                    ),
                    None,
                )
                if tool is not None:
                    enrichments[tool, span.name].append(span)
                else:
                    self.counts["unmatched_claude_tool_detail"] += 1
        owners = {
            s: Call(
                s,
                self.span_id("agent-call", s),
                agent=s.agent,
                sides=(("user_prompt", s.attrs.get("user_prompt")), ("", None)),
            )
            for s in interactions
        }
        # Some Claude logs carry a prompt ID but no OTLP span context. Only an
        # explicit prompt ID or ancestry can attach a payload to a traced turn.
        prompt_owners: dict[Key, list[Call]] = defaultdict(list)
        for log_name, side, keys in (
            ("claude_code.user_prompt", 0, ("prompt", "prompt_text")),
            ("claude_code.assistant_response", 1, ("response",)),
        ):
            matches: dict[Signal, list[Signal]] = defaultdict(list)
            prompt_ids: dict[Key, list[Signal]] = defaultdict(list)
            for span in interactions:
                scope = self.join_scope(span)
                if scope and (prompt_id := _text(span.attrs.get("prompt.id"))):
                    prompt_ids[(*scope, prompt_id)].append(span)
            label = "claude_" + log_name.split(".")[-1]
            for log in (s for s in logs if s.name == log_name and not s.attrs.get("agent_id")):
                if _text(log.attrs.get("query_source")) in CLAUDE_HOUSEKEEPING:
                    self.counts["claude_housekeeping_response"] += 1
                    continue
                ancestry = [p for p in self.lineage(log) if self._same_native(log, p)]
                if any(p.attrs.get("agent_id") for p in ancestry):
                    continue
                direct = next((p for p in ancestry if p in owners), None)
                scope = self.join_scope(log)
                prompt_id = _text(log.attrs.get("prompt.id"))
                keyed = prompt_ids.get((*scope, prompt_id), []) if scope and prompt_id else []
                if direct and keyed and direct not in keyed:
                    self.counts[f"ambiguous_{label}"] += 1
                elif direct:
                    matches[direct].append(log)
                elif len(keyed) == 1:
                    matches[keyed[0]].append(log)
                else:
                    self.counts[f"{'ambiguous' if keyed else 'unmatched'}_{label}"] += 1
            for span, candidates in matches.items():
                if len(candidates) != 1:
                    self.counts[f"ambiguous_{label}"] += len(candidates)
                    continue
                log = candidates[0]
                self.counts[f"joined_{label}"] += 1
                sides = list(owners[span].sides)
                if not _has_payload(sides[side]):
                    sides[side] = (keys[0], _text(*(log.attrs.get(k) for k in keys)))
                owners[span].sides = (sides[0], sides[1])
                prompt_id = _text(log.attrs.get("prompt.id"))
                if side == 0 and prompt_id and (scope := self.join_scope(span)):
                    prompt_owners[(*scope, prompt_id)].append(owners[span])
        # Per prompt ID, the turn's own payload logs, for turns without an interaction span.
        prompt_logs: dict[tuple[Key, int], list[Signal]] = defaultdict(list)
        for side, log_name in enumerate(
            ("claude_code.user_prompt", "claude_code.assistant_response")
        ):
            for log in logs:
                if log.name != log_name or log.attrs.get("agent_id"):
                    continue
                if _text(log.attrs.get("query_source")) in CLAUDE_HOUSEKEEPING:
                    continue
                if (scope := self.join_scope(log)) and (pid := _text(log.attrs.get("prompt.id"))):
                    prompt_logs[(*scope, pid), side].append(log)
        derived: dict[tuple[str, Key], list[Signal]] = defaultdict(list)
        subagents: dict[Key, list[Signal]] = defaultdict(list)
        calls: list[Call] = []
        for span in models + tools:
            a = span.attrs
            if span.name == LLM and _text(a.get("query_source_safe")) in CLAUDE_HOUSEKEEPING:
                self.counts["claude_housekeeping"] += 1
                continue
            ancestry = [p for p in self.lineage(span) if self._same_native(span, p)]
            interaction = next((p for p in ancestry if p in owners), None)
            subagent = _text(
                a.get("agent_id"),
                *(p.attrs.get("agent_id") for p in ancestry if p is not interaction),
            )
            owner = owners[interaction].id if interaction is not None else ""
            if subagent:
                # The outer interaction can end before a subagent finishes.
                subkey = (
                    *span.scope,
                    span.native,
                    span.trace,
                    interaction.span if interaction else "",
                    subagent,
                )
                subagents[subkey].append(span)
                owner = self.identity("claude-subagent-call", *subkey)
            if not owner:
                owner = self._claude_fallback_owner(
                    span,
                    model_logs.get(span)
                    if span.name == LLM
                    else tool_logs.get(span) or decision_logs.get(span),
                    prompt_owners,
                    derived,
                )
            if not owner:
                self.counts["missing_claude_owner"] += 1
                continue
            if span.name == LLM:
                log = model_logs.get(span)
                call = Call(
                    span,
                    self.span_id("llm-call", span),
                    owner=owner,
                    llm=True,
                    enrichment=log,
                    label=_label(
                        _text(
                            a.get("gen_ai.request.model"),
                            a.get("model"),
                            log.attrs.get("model") if log else None,
                        )
                    ),
                    provider=_label(a.get("gen_ai.provider.name")),
                    sides=_message_sides(a),
                )
                # Detailed beta tracing: ``new_context`` is what this call added to the
                # conversation (the prompt or the previous tool result); the model's reply
                # (incl. the text written before a tool call) is ``response.model_output``.
                # A turn with no text (it ended in a tool call, or was cut off) says why it stopped.
                reason = _label(_text(a.get("stop_reason")))
                call.fill_sides(
                    (
                        ("new_context", _text(a.get("new_context"))),
                        (
                            "response.model_output",
                            _text(
                                a.get("response.model_output"),
                                # a turn that ends in a tool call (or is cut off) has no text
                                f"(no text; stop reason: {reason})"
                                if (reason := _label(_text(a.get("stop_reason"))))
                                else None,
                            ),
                        ),
                    )
                )
                for prop, keys in {
                    "promptTokenCount": ("gen_ai.usage.input_tokens", "input_tokens"),
                    "completionTokenCount": (
                        "gen_ai.usage.output_tokens",
                        "output_tokens",
                    ),
                    "cacheReadTokenCount": (
                        "gen_ai.usage.cache_read.input_tokens",
                        "cache_read_tokens",
                    ),
                    "totalTokenCount": ("gen_ai.usage.total_tokens",),
                }.items():
                    values = [
                        _tokens(attrs.get(k))
                        for attrs in (a, log.attrs if log else {})
                        for k in keys
                    ]
                    value = next((v for v in values if v is not None), None)
                    if value is not None:
                        call.details[prop] = value
                finish = a.get("gen_ai.response.finish_reasons")
                if isinstance(finish, list):
                    finish = finish[0] if finish else None
                if reason := _label(_text(finish, a.get("stop_reason"))):
                    call.details["finishReason"] = reason
                if log and (cost := _number(log.attrs.get("cost_usd"))) is not None:
                    self.costs[call.id] = cost
            else:
                executions = enrichments.get((span, EXECUTION), [])
                if len(executions) > 1:
                    self.counts["ambiguous_claude_tool_execution"] += 1
                if enrichments.get((span, PERMISSION)):
                    self.counts["observed_claude_permission"] += 1
                log = tool_logs.get(span)
                execution = executions[0] if len(executions) == 1 else None
                call = Call(
                    span,
                    self.span_id("tool-call", span),
                    owner=owner,
                    label=_label(
                        _text(
                            a.get("gen_ai.tool.name"),
                            a.get("tool_name_safe"),
                            a.get("tool_name"),
                        )
                    ),
                    enrichment=log
                    if log is not None and log.outcome is not None
                    else execution or log,
                    # Input from the tool_result log (full JSON, else the summary);
                    # output from the tool span's ``tool.output`` event. Both are
                    # redacted unless the harness opted in to content, and the
                    # state only keeps them when replay content is on.
                    sides=(
                        (
                            "tool_input",
                            _claude_tool_input(log.attrs) if log else None,
                        ),
                        (
                            "tool.output",
                            _text(
                                span.event_text("tool.output", "output"),
                                execution.event_text("tool.output", "output") if execution else "",
                                # a tool with no output event (Skill) still reports
                                # its result on the span
                                _tool_result(a.get("new_context")),
                            ),
                        ),
                    ),
                )
            calls.append(call)
        extra_owners = []
        for key, activity in subagents.items():
            anchor = min(activity, key=lambda s: s.span_key)
            call = Call(
                anchor,
                self.identity("claude-subagent-call", *key),
                agent=anchor.agent or self.identity("claude-subagent", anchor.native, key[-1]),
            )
            starts = [s.time for s in activity if s.time is not None]
            ends = [s.time + (s.duration or 0) / 1000 for s in activity if s.time is not None]
            if starts:
                call.details.update(
                    startTime=min(starts),
                    endTime=max(ends),
                    duration=(max(ends) - min(starts)) * 1000,
                )
            extra_owners.append(call)
        # A prompt with no interaction and no model or tool span is still a turn:
        # Claude Code can export the turn's logs, with the inbound span context,
        # while its spans are dropped or exported as unrelated roots.
        log_turns = 0
        for (key, side), prompts in prompt_logs.items():
            if side == 0 and len(prompts) == 1 and not prompt_owners.get(key):
                if ("claude-prompt-call", key) not in derived:
                    derived["claude-prompt-call", key].append(prompts[0])
                    log_turns += 1
        self.counts["derived_claude_log_turn"] += log_turns
        for (kind, key), activity in derived.items():
            anchor = min(activity, key=lambda s: s.span_key)
            call = Call(anchor, self.identity(kind, *key), agent=anchor.agent)
            times = [
                (s.time, s.time + (s.duration or 0) / 1000) for s in activity if s.time is not None
            ]
            if kind == "claude-prompt-call":
                prompts, responses = (prompt_logs.get((key, side), []) for side in (0, 1))
                prompt = prompts[0] if len(prompts) == 1 else None
                response = responses[0] if len(responses) == 1 else None
                call.sides = (
                    (
                        "prompt",
                        _text(prompt.attrs.get("prompt"), prompt.attrs.get("prompt_text"))
                        if prompt
                        else None,
                    ),
                    ("response", response.attrs.get("response") if response else None),
                )
                if prompt and prompt.time is not None:
                    times.append((prompt.time, prompt.time))  # when the turn began
                if prompt and prompt is not anchor:
                    # The prompt log keeps the turn's own span context; its model
                    # span can be an unrelated root.
                    call.aliases.append(prompt)
            if times:
                start, end = min(t[0] for t in times), max(t[1] for t in times)
                call.details.update(startTime=start, endTime=end, duration=(end - start) * 1000)
            extra_owners.append(call)
            self.counts[
                "derived_claude_prompt_turn"
                if kind == "claude-prompt-call"
                else "derived_claude_session_owner"
            ] += 1
        self.counts["observed_claude_interaction"] += len(owners)
        self.counts["derived_claude_subagent"] += len(subagents)
        self.counts["observed_claude_llm"] += sum(c.signal.name == LLM for c in calls)
        self.counts["observed_claude_tool"] += sum(c.signal.name == TOOL for c in calls)
        return [*owners.values(), *extra_owners], calls

    def _claude_fallback_owner(
        self,
        span: Signal,
        log: Signal | None,
        prompt_owners: dict[Key, list[Call]],
        derived: dict[tuple[str, Key], list[Signal]],
    ) -> str:
        """Owner for a Claude call outside any interaction span (e.g. `claude -p`).

        A prompt ID (on the span or its joined log) names the turn; it maps to the
        interaction whose user_prompt log carries it, else to a derived turn. With
        no prompt ID the call is owned by its native session, which is still true.
        """
        scope = self.join_scope(span)
        if not scope:
            return ""
        prompt_id = _text(span.attrs.get("prompt.id"), log.attrs.get("prompt.id") if log else None)
        if prompt_id:
            known = prompt_owners.get((*scope, prompt_id), [])
            if len(known) == 1:
                self.counts["joined_claude_prompt_owner"] += 1
                return known[0].id
            key: tuple[str, Key] = ("claude-prompt-call", (*scope, prompt_id))
        else:
            key = ("claude-session-call", scope)
        derived[key].append(span)
        return self.identity(key[0], *key[1])

    @staticmethod
    def _same_native(a: Signal, b: Signal) -> bool:
        return (a.source, a.native, a.scope) == (b.source, b.native, b.scope)

    def _children(self) -> dict[tuple[str, str], list[Signal]]:
        children: dict[tuple[str, str], list[Signal]] = defaultdict(list)
        for span in self.spans.values():
            if span.parent:
                children[span.trace, span.parent].append(span)
        return children

    def _descendants(self, span: Signal, children: dict[tuple[str, str], list[Signal]]):
        stack = list(children.get(span.span_key, []))
        while stack:
            node = stack.pop()
            yield node
            stack.extend(children.get(node.span_key, []))

    def codex_spans(self) -> tuple[dict[Key, Call], list[Call], set[Signal]]:
        """Turns, model requests and tool calls from native Codex spans.

        Recent Codex CLIs put `turn.id` on spans but not on their logs, so spans
        are the primary Codex evidence; logs only enrich what spans identify.
        """
        spans = [s for s in self.spans.values() if s.source == CODEX and not s.tap and s.scope]
        used: set[Signal] = set()
        candidates: dict[Key, dict[str, list[Signal]]] = defaultdict(lambda: defaultdict(list))
        for span in spans:
            if span.name in CODEX_TURN_SPANS and (scope := self.join_scope(span)):
                if turn := _text(span.attrs.get("turn.id"), span.attrs.get("turn_id")):
                    candidates[(*scope, turn)][span.name].append(span)
        owners: dict[Key, Call] = {}
        for key, by_name in candidates.items():
            anchor = next(
                (by_name[n][0] for n in CODEX_TURN_SPANS if len(by_name.get(n, [])) == 1),
                None,
            )
            if anchor is None:
                self.counts["ambiguous_codex_turn_span"] += 1
                continue
            owners[key] = Call(
                anchor,
                self.identity("codex-agent-call", *key),
                agent=anchor.agent,
                sides=_message_sides(anchor.attrs),
            )
            used.add(anchor)
        # Tap model spans carry the response ID; native sampling spans do not.
        # Prefer native spans; tap fills turns that have none (see tap()).
        children = self._children()
        calls: list[Call] = []
        tool_spans = []
        for span in spans:
            scope = self.join_scope(span)
            turn = _text(span.attrs.get("turn.id"), span.attrs.get("turn_id"))
            if span.name == CODEX_SAMPLING:
                owner = owners.get((*scope, turn)) if scope and turn else None
                if owner is None and self.placeholders and scope and turn:
                    owner = owners[(*scope, turn)] = Call(
                        span, self.identity("codex-agent-call", *scope, turn), agent=span.agent
                    )
                    self.counts["placeholder_codex_turn"] += 1
                if owner is None:
                    self.counts["missing_codex_model_owner"] += 1
                    continue
                call = Call(
                    span,
                    self.identity("codex-llm-span", *scope, *span.span_key),
                    owner=owner.id,
                    label=_label(span.attrs.get("model")),
                    llm=True,
                    sides=_message_sides(span.attrs),
                )
                usage = [
                    d
                    for d in self._descendants(span, children)
                    if _tokens(d.attrs.get("gen_ai.usage.input_tokens")) is not None
                ]
                if len(usage) == 1:
                    self._usage(call, usage[0].attrs)
                elif usage:
                    self.counts["ambiguous_codex_span_usage"] += 1
                calls.append(call)
                used.add(span)
            elif span.attrs.get("codex.tool.phase") and _text(span.attrs.get("call_id")):
                tool_spans.append(span)
        tool_logs = self.join(
            tool_spans,
            (s for s in self.logs if s.source == CODEX and s.name == "codex.tool_result"),
            "call_id",
            "codex_tool_result",
        )
        by_call: dict[Key, list[Signal]] = defaultdict(list)
        for span in tool_spans:
            turn = _text(span.attrs.get("turn.id"), span.attrs.get("turn_id"))
            by_call[(*self.join_scope(span), turn, _text(span.attrs.get("call_id")))].append(span)
        for key, matches in sorted(by_call.items()):
            owner = owners.get(key[:-1])
            if owner is None and self.placeholders and key[-2] and len(matches) == 1:
                owner = owners[key[:-1]] = Call(
                    matches[0],
                    self.identity("codex-agent-call", *key[:-1]),
                    agent=matches[0].agent,
                )
                self.counts["placeholder_codex_turn"] += 1
            if owner is None or len(matches) != 1:
                self.counts[
                    "missing_codex_tool_owner" if owner is None else "ambiguous_codex_tool_span"
                ] += len(matches)
                continue
            span = matches[0]
            log = tool_logs.get(span)
            calls.append(
                Call(
                    span,
                    self.identity("codex-tool-call", *key),
                    owner=owner.id,
                    label=_label(_text(span.attrs.get("tool_name"), span.name)),
                    enrichment=log,
                    sides=(
                        ("arguments", log.attrs.get("arguments") if log else None),
                        (
                            "output",
                            log.attrs.get("output")
                            if log and _success(log.attrs.get("output_truncated")) is not True
                            else None,
                        ),
                    ),
                )
            )
            used.add(span)
        self.counts["observed_codex_turn_span"] += len(owners)
        return owners, calls, used

    @staticmethod
    def _usage(call: Call, attrs: Row) -> None:
        for prop, keys in {
            "promptTokenCount": ("gen_ai.usage.input_tokens", "input_tokens"),
            "completionTokenCount": ("gen_ai.usage.output_tokens", "output_tokens"),
            "cacheReadTokenCount": (
                "gen_ai.usage.cache_read.input_tokens",
                "cache_read_tokens",
            ),
            "totalTokenCount": ("gen_ai.usage.total_tokens", "ioc.usage.total_tokens"),
        }.items():
            value = next((v for k in keys if (v := _tokens(attrs.get(k))) is not None), None)
            if value is not None:
                call.details[prop] = value

    def codex(self) -> tuple[list[Call], list[Call]]:
        span_owners, span_calls, used = self.codex_spans()
        rows = [s for s in self.logs if s.source == CODEX and not s.tap]
        native = [s for s in self.spans.values() if s.source == CODEX and not s.tap]
        housekeeping = [
            s for s in native if s.name in CODEX_HOUSEKEEPING or s.name.startswith("fs.")
        ]
        self.counts["codex_housekeeping"] += len(housekeeping)
        # Codex traces its internals in detail; those spans are not KG entities.
        self.counts["unsupported_codex_span"] += len(native) - len(housekeeping) - len(used)
        turn_rows: dict[Key, list[Signal]] = defaultdict(list)
        trace_turns: dict[Key, set[str]] = defaultdict(set)
        for row in rows:
            event = row.name.removeprefix("codex.")
            if row.name == f"codex.{event}" and event in CODEX_EVENTS and self.join_scope(row):
                if turn := _text(row.attrs.get("turn.id")):
                    turn_rows[(*self.join_scope(row), turn)].append(row)
                    if row.trace:
                        trace_turns[(*self.join_scope(row), row.trace)].add(turn)
        # Recent Codex CLIs put turn.id on spans only; a turn's user_prompt and
        # agent_response logs keep its trace, so the span turns name them.
        for key, owner in span_owners.items():
            if owner.signal.trace:
                trace_turns[(*key[:-1], owner.signal.trace)].add(key[-1])
        owners: dict[Key, Call] = {}
        prompts: dict[Key, list[Signal]] = defaultdict(list)
        responses: dict[Key, list[Signal]] = defaultdict(list)
        tool_rows: dict[Key, list[Signal]] = defaultdict(list)
        request_rows: dict[Key, list[Signal]] = defaultdict(list)
        usage_rows: dict[Key, list[Signal]] = defaultdict(list)
        for row in rows:
            if row.name in {
                "codex.startup_phase",
                "codex.websocket_connect",
                "codex.conversation_starts",
            } or (row.name == "codex.api_request" and row.attrs.get("endpoint") == "/models"):
                self.counts["codex_housekeeping"] += 1
                continue
            scope = self.join_scope(row)
            explicit = _text(row.attrs.get("turn.id"))
            turns = trace_turns.get((*scope, row.trace), set()) if row.trace else set()
            inferred = next(iter(turns)) if len(turns) == 1 else ""
            turn = explicit or inferred
            key = (*scope, turn) if scope and turn else ()
            request_id = _text(row.attrs.get("request_id"))
            if (
                row.name == "codex.sse_event"
                and row.attrs.get("event.kind") == "response.completed"
            ):
                if scope and request_id:
                    usage_rows[(*scope, request_id)].append(row)
                else:
                    self.counts["unmatched_codex_sse_usage"] += 1
                continue
            if row.name == "codex.websocket_request":
                if key and request_id:
                    request_rows[(*scope, request_id)].append(row)
                else:
                    self.counts["unidentified_codex_model_request"] += 1
                continue
            if row.name in {
                "codex.agent_response",
                "codex.user_prompt",
                "codex.tool_result",
                "codex.turn_ttft",
            }:
                if not key:
                    self.counts[
                        "ambiguous_codex_turn" if len(turns) > 1 else "missing_codex_turn"
                    ] += 1
                    continue
                if not explicit:
                    self.counts["derived_codex_turn_trace"] += 1
                if row.name == "codex.user_prompt":
                    prompts[key].append(row)
                elif row.name == "codex.agent_response":
                    responses[key].append(row)
                elif row.name == "codex.tool_result":
                    if call_id := _text(row.attrs.get("call_id")):
                        tool_rows[(*key, call_id)].append(row)
                    else:
                        self.counts["missing_codex_tool_call_id"] += 1
            else:
                self.counts["unsupported_codex_log"] += 1
        calls: list[Call] = []
        for key in prompts.keys() | responses.keys() | {k[:-1] for k in tool_rows}:
            prompt = prompts[key][0] if len(prompts[key]) == 1 else None
            response = responses[key][0] if len(responses[key]) == 1 else None
            if len(prompts[key]) > 1 or len(responses[key]) > 1:
                self.counts["ambiguous_codex_agent_payload"] += 1
            candidates = prompts[key] + responses[key] + turn_rows[key]
            if not candidates:
                candidates = [
                    s for k, entries in tool_rows.items() if k[:-1] == key for s in entries
                ]
            anchor = min(candidates, key=lambda s: (s.time is None, s.time, s.fingerprint))
            agents = {s.agent for s in candidates if s.agent}
            if len(agents) > 1:
                self.counts["conflicting_codex_agent"] += 1
            owner = Call(
                anchor,
                self.identity("codex-agent-call", *key),
                agent=next(iter(agents)) if len(agents) == 1 else "",
                sides=(
                    ("prompt", prompt.attrs.get("prompt") if prompt else None),
                    (
                        "response",
                        response.attrs.get("response")
                        if response
                        and _success(response.attrs.get("response_truncated")) is not True
                        else None,
                    ),
                ),
            )
            if (
                prompt
                and response
                and prompt.time is not None
                and response.time is not None
                and response.time >= prompt.time
            ):
                owner.details.update(
                    startTime=prompt.time,
                    endTime=response.time,
                    duration=(response.time - prompt.time) * 1000,
                )
            else:
                self.counts["missing_codex_turn_bounds"] += 1
            owners[key] = owner
        for key, results in sorted(tool_rows.items()):
            if len(results) != 1:
                self.counts["ambiguous_codex_tool_result"] += len(results)
                continue
            row = results[0]
            namespace, tool = (
                _label(row.attrs.get("tool_namespace")),
                _label(row.attrs.get("tool_name")),
            )
            if not tool:
                self.counts["missing_codex_tool_name"] += 1
                continue
            path = _text(row.attrs.get("agent_name"))
            owner = owners[key[:-1]]
            if (path and path != "/root") or (
                row.agent and owner.agent and row.agent != owner.agent
            ):
                agent_key = (*key[:-1], row.agent or path)
                owner = owners.setdefault(
                    agent_key,
                    Call(
                        row,
                        self.identity("codex-agent-call", *agent_key),
                        agent=row.agent or self.identity("codex-agent", row.native, path),
                    ),
                )
            calls.append(
                Call(
                    row,
                    self.identity("codex-tool-call", *key),
                    owner=owner.id,
                    label=f"{namespace}.{tool}" if namespace else tool,
                    sides=(
                        ("arguments", row.attrs.get("arguments")),
                        (
                            "output",
                            row.attrs.get("output")
                            if _success(row.attrs.get("output_truncated")) is not True
                            else None,
                        ),
                    ),
                )
            )
        for key, candidates in request_rows.items():
            if len(candidates) != 1:
                self.counts["ambiguous_codex_model_request"] += len(candidates)
                continue
            row = candidates[0]
            turn = _text(row.attrs.get("turn.id")) or next(
                iter(trace_turns[(*key[:-1], row.trace)])
            )
            owner = owners.get((*key[:-1], turn))
            if owner is None:
                self.counts["missing_codex_model_owner"] += 1
                continue
            usage = usage_rows.pop(key, [])
            if len(usage) > 1:
                self.counts["ambiguous_codex_sse_usage"] += len(usage)
            call = Call(
                row,
                self.identity("codex-llm-call", *key),
                owner=owner.id,
                label=_label(row.attrs.get("model")),
                llm=True,
            )
            if len(usage) == 1:
                self.counts["joined_codex_sse_usage"] += 1
                for prop, attr in (
                    ("promptTokenCount", "input_token_count"),
                    ("completionTokenCount", "output_token_count"),
                    ("cacheReadTokenCount", "cached_token_count"),
                ):
                    if (value := _tokens(usage[0].attrs.get(attr))) is not None:
                        call.details[prop] = value
            calls.append(call)
        self.counts["unmatched_codex_sse_usage"] += sum(map(len, usage_rows.values()))
        # Spans and logs name the same turn and tool call identically; spans win.
        merged = dict(span_owners)
        for key, owner in owners.items():
            if (target := merged.get(key)) is None:
                merged[key] = owner
                continue
            # Keep native span I/O when present; otherwise use the joined logs.
            target.fill_sides(owner.sides)
            target.agent = target.agent or owner.agent
        known = {c.id for c in span_calls}
        self.counts["deduplicated_codex_log_call"] += sum(c.id in known for c in calls)
        calls = span_calls + [c for c in calls if c.id not in known]
        self.counts["observed_codex_tool"] += sum(not c.llm for c in calls)
        self.counts["observed_codex_llm"] += sum(c.llm for c in calls)
        return list(merged.values()), calls

    def muse(self) -> tuple[list[Call], list[Call]]:
        turns: dict[Key, list[Signal]] = defaultdict(list)
        activity: dict[Key, list[tuple[Signal, str]]] = defaultdict(list)
        for row in self.rows:
            if row.source != MUSE:
                continue
            kind = row.name.split(" ", 1)[0]
            if row.kind != "trace":
                self.counts["unsupported_muse_log"] += 1
            elif row.name in {"muse session", "diag ping"}:
                self.counts["muse_housekeeping"] += 1
            elif row.name != "turn" and kind not in {"chat", "execute_tool"}:
                if row.name not in BRIDGE_SPANS:
                    self.counts["unsupported_muse_span"] += 1
            else:
                scope = self.join_scope(row)
                turn = _text(row.attrs.get("turn.id"))
                if not scope or not turn:
                    self.counts["missing_muse_turn_identity"] += 1
                    continue
                key = (*scope, turn)
                if row.name == "turn":
                    turns[key].append(row)
                else:
                    activity[key].append((row, kind))

        owners: list[Call] = []
        calls: list[Call] = []
        for key in turns.keys() | activity.keys():
            anchors = turns.get(key, [])
            if len(anchors) > 1:
                self.counts["ambiguous_muse_turn_span"] += len(anchors)
                self.counts["unattributed_muse_call"] += len(activity.get(key, []))
                continue
            signals = activity.get(key, [])
            anchor = (
                anchors[0] if anchors else min((s for s, _ in signals), key=lambda s: s.span_key)
            )
            owner = Call(
                anchor,
                self.identity("muse-agent-call", *key),
                agent=anchor.agent,
                derived=not anchors,
            )
            if anchors:
                owner.sides = _message_sides(anchor.attrs)
                self.counts["observed_muse_turn_span"] += 1
            else:
                # The shared turn ID identifies the turn; its calls only bound observed activity.
                self.counts["derived_muse_turn"] += 1
                times = [
                    (s.time, s.time + (s.duration or 0) / 1000)
                    for s, _ in signals
                    if s.time is not None
                ]
                if times:
                    start, end = min(t[0] for t in times), max(t[1] for t in times)
                    owner.details.update(
                        startTime=start, endTime=end, duration=(end - start) * 1000
                    )
            owners.append(owner)
            for span, kind in signals:
                attrs = span.attrs
                if kind == "chat":
                    call = Call(
                        span,
                        self.span_id("muse-llm-call", span),
                        owner=owner.id,
                        label=_label(
                            _text(
                                attrs.get("gen_ai.request.model"),
                                attrs.get("muse.model"),
                            )
                        ),
                        provider=_label(attrs.get("gen_ai.provider.name")),
                        llm=True,
                        sides=_message_sides(attrs),
                    )
                    self._usage(call, attrs)
                    finish = attrs.get("gen_ai.response.finish_reasons")
                    if isinstance(finish, str) and finish.startswith("["):
                        try:
                            finish = json.loads(finish)
                        except json.JSONDecodeError:
                            self.counts["invalid_muse_finish_reasons"] += 1
                            finish = None
                    if isinstance(finish, list):
                        finish = finish[0] if finish else None
                    if reason := _label(finish):
                        call.details["finishReason"] = reason
                    self.counts["observed_muse_llm"] += 1
                else:
                    call = Call(
                        span,
                        self.span_id("muse-tool-call", span),
                        owner=owner.id,
                        label=_label(attrs.get("gen_ai.tool.name")),
                        sides=(
                            ("arguments", attrs.get("gen_ai.tool.call.arguments")),
                            ("output", attrs.get("gen_ai.tool.call.result")),
                        ),
                    )
                    self.counts["observed_muse_tool"] += 1
                calls.append(call)
        return owners, calls

    def tap(
        self, owners: list[Call], calls: list[Call]
    ) -> tuple[list[Call], list[Call], set[Signal]]:
        """Normalize harness-tap spans, deferring to native evidence for the same entity.

        Codex: the tap names turns and tool calls by the IDs native spans and logs
        use, so a match becomes an alias; tap model spans fill turns without
        native model calls. Claude: tap turns are hook-local ("turn-1") and cannot
        be matched to native turns, so they are used only for sessions with no
        native Claude evidence.
        """
        spans = sorted(
            (s for s in self.spans.values() if s.tap and s.source and s.scope),
            key=lambda s: s.span_key,
        )
        by_id = {c.id: c for c in [*owners, *calls]}
        llm_owners = {c.owner for c in calls if c.llm}
        native_claude = {
            self.join_scope(c.signal) for c in [*owners, *calls] if c.signal.source == CLAUDE
        }
        native_claude_tools = {
            (*self.join_scope(c.signal), _text(c.signal.attrs.get("tool_use_id")))
            for c in calls
            if c.signal.source == CLAUDE and not c.llm
        }
        new_owners: list[Call] = []
        new_calls: list[Call] = []
        used: set[Signal] = set()
        turn_owner: dict[Key, str] = {}  # "" = superseded by native evidence
        agent_owner: dict[Key, str] = {}

        def op(span: Signal) -> str:
            kind = _text(span.attrs.get("ioc.span.type"))
            if kind == "session_anchor":
                return "anchor"
            name = _text(span.attrs.get("gen_ai.operation.name"))
            return "subagent" if name == "invoke_agent" and kind == "subagent" else name

        def register(span: Signal, call_id: str, agent: str = "") -> str:
            sides = _message_sides(span.attrs)
            if (existing := by_id.get(call_id)) is not None:
                existing.aliases.append(span)
                existing.fill_sides(sides)
                self.counts["tap_matched_native"] += 1
            else:
                by_id[call_id] = Call(span, call_id, agent=agent or span.agent, sides=sides)
                new_owners.append(by_id[call_id])
                self.counts["observed_tap_agent_call"] += 1
            return call_id

        for phase in ("invoke_agent", "subagent"):
            for span in (s for s in spans if op(s) == phase):
                scope, turn = (
                    self.join_scope(span),
                    _text(span.attrs.get("ioc.turn.id")),
                )
                agent_id = _text(span.attrs.get("gen_ai.agent.id"))
                if not turn or (phase == "subagent" and not agent_id):
                    self.counts["missing_tap_turn"] += 1
                    continue
                used.add(span)
                if span.source == CLAUDE and scope in native_claude:
                    self.counts["superseded_tap_claude_agent_call"] += 1
                    (turn_owner if phase == "invoke_agent" else agent_owner)[
                        (*scope, turn if phase == "invoke_agent" else agent_id)
                    ] = ""
                    continue
                kind = f"{span.source.split('-')[0]}-agent-call"
                if phase == "invoke_agent":
                    turn_owner[(*scope, turn)] = register(span, self.identity(kind, *scope, turn))
                else:
                    agent_owner[(*scope, agent_id)] = register(
                        span,
                        self.identity(kind, *scope, turn, agent_id),
                        agent=self.identity(f"{span.source}-agent", span.native, agent_id),
                    )
        for span in spans:
            kind = op(span)
            if kind == "anchor":
                used.add(span)
                continue
            if kind not in {"chat", "execute_tool"}:
                continue
            scope, turn = self.join_scope(span), _text(span.attrs.get("ioc.turn.id"))
            agent_id = _text(span.attrs.get("gen_ai.agent.id"))
            owner = agent_owner.get((*scope, agent_id)) if agent_id else None
            if owner is None:
                owner = turn_owner.get((*scope, turn))
            a = span.attrs
            if kind == "chat":
                response = _text(a.get("gen_ai.response.id"), a.get("request_id"))
                if owner is None:
                    self.counts["missing_tap_owner"] += 1
                    continue
                used.add(span)
                if not owner or owner in llm_owners:
                    self.counts["superseded_tap_llm_call"] += 1
                    continue
                call_id = (
                    self.identity("codex-llm-call", *scope, response)
                    if span.source == CODEX and response
                    else self.span_id("tap-llm-call", span)
                )
                if call_id in by_id:
                    by_id[call_id].aliases.append(span)
                    self.counts["tap_matched_native"] += 1
                    continue
                call = Call(
                    span,
                    call_id,
                    owner=owner,
                    label=_label(a.get("gen_ai.request.model")),
                    provider=_label(a.get("gen_ai.provider.name")),
                    llm=True,
                    sides=_message_sides(a),
                )
                self._usage(call, a)
            else:
                tool_call = _text(
                    a.get("gen_ai.tool.call.id"), a.get("call_id"), a.get("tool_use_id")
                )
                used.add(span)
                if span.source == CLAUDE and (*scope, tool_call) in native_claude_tools:
                    self.counts["tap_matched_native"] += 1
                    continue
                if span.source == CODEX and tool_call:
                    call_id = self.identity("codex-tool-call", *scope, turn, tool_call)
                    if call_id in by_id:
                        by_id[call_id].aliases.append(span)
                        self.counts["tap_matched_native"] += 1
                        continue
                else:
                    call_id = self.span_id("tap-tool-call", span)
                if not owner:
                    self.counts["missing_tap_owner"] += 1
                    continue
                call = Call(
                    span,
                    call_id,
                    owner=owner,
                    label=_label(a.get("gen_ai.tool.name")),
                    sides=(
                        ("arguments", a.get("gen_ai.tool.call.arguments")),
                        ("output", a.get("gen_ai.tool.call.result")),
                    ),
                )
            by_id[call_id] = call
            new_calls.append(call)
            self.counts["observed_tap_llm_call" if call.llm else "observed_tap_tool_call"] += 1
        return new_owners, new_calls, used

    def trace_hops(self, owners: list[Call], calls: list[Call]) -> list[Row]:
        """Caller -> callee links where one harness session's turn is a trace child
        of another session's call, e.g. Codex launched from a Claude Code Bash tool
        with TRACEPARENT propagated. Only exact (TraceId, ParentSpanId) ancestry
        counts; a bridge span on the path is left to bridge().
        """
        owner_by_id = {c.id: c for c in owners}
        by_span: dict[Signal, Call] = {}
        # A derived owner can be anchored on one of its calls' spans; the call wins.
        for call in [*calls, *owners]:
            for span in (call.signal, *call.aliases):
                by_span.setdefault(span, call)
        hops: list[Row] = []
        for callee in owners:
            # Native ancestry first. The tap anchor keeps the session's first parent,
            # so on a resumed session it can name an earlier call.
            found = [
                hop
                for span in sorted(
                    (callee.signal, *callee.aliases), key=lambda s: (s.tap, s.span_key)
                )
                if (hop := self._trace_hop(span, callee, by_span, owner_by_id))
            ]
            if found:
                hops.append(found[0])
                self.counts["conflicting_tap_trace_parent"] += sum(h != found[0] for h in found)
        self.counts["observed_trace_hop"] += len(hops)
        return sorted(hops, key=lambda h: h["id"])

    def _trace_hop(
        self,
        span: Signal,
        callee: Call,
        by_span: dict[Signal, Call],
        owner_by_id: dict[str, Call],
    ) -> Row | None:
        for ancestor in self.lineage(span):
            if ancestor.name in BRIDGE_SPANS:
                return None
            via = by_span.get(ancestor)
            if via is None or via is callee:
                continue
            caller = owner_by_id.get(via.owner) if via.owner else via
            if caller is None:
                return None
            if (caller.signal.source, caller.signal.native) == (
                span.source,
                span.native,
            ):
                return None  # ordinary nesting inside one harness session
            hop = {
                "id": self.identity("trace-hop", caller.id, callee.id),
                "classification": "trace_parent",
                "caller_call_id": caller.id,
                "callee_call_id": callee.id,
                "caller_harness": caller.signal.source,
                "callee_harness": callee.signal.source,
            }
            if via.owner:
                hop["via_call_id"] = via.id
            return hop
        return None

    def node(self, node: KGNode, *, execution: bool = False) -> str:
        data = node.to_json()
        if execution:
            data = {k: v for k, v in data.items() if k in node.model_fields_set or k == "node_type"}
        for key in ("hierarchyLevel", "layer"):
            if (value := getattr(node, key, None)) is not None:
                data[key] = value
        self.nodes[data["id"]] = data
        return data["id"]

    def edge(self, cls: type[KGEdge], source: str, target: str) -> None:
        edge = cls(source_id=source, target_id=target).to_json()
        self.edges[edge["edge_type"], source, target] = edge

    def states(self, call: Call, session: str) -> None:
        initial, final = (self.identity("state", call.id, side) for side in ("initial", "final"))
        for state, payload in zip((initial, final), call.sides):
            content = ""
            if not self.content:
                self.counts["payload_excluded"] += 1
            elif _has_payload(payload):
                _, value = payload
                content = (
                    value
                    if isinstance(value, str)
                    else json.dumps(value, ensure_ascii=False, sort_keys=True)
                )
            if self.content:
                self.counts["payload_observed" if content else "payload_missing_or_redacted"] += 1
            self.node(
                N.State(
                    id=state,
                    sessionId=session,
                    content=content or "(no content recorded)",
                )
            )
            self.edge(E.hasState, call.id, state)
        transition = self.node(
            N.Transition(id=self.identity("transition", call.id), sessionId=session)
        )
        self.edge(E.hasInitialState, call.id, initial)
        self.edge(E.hasFinalState, call.id, final)
        self.edge(E.inputTo, initial, transition)
        self.edge(E.leadsTo, transition, final)
        self.edge(E.correspondsToTransition, call.id, transition)
        self.edge(E.representsExecution, transition, call.id)

    def bridge_states(
        self,
        owner: str,
        session: str,
        source: str,
        target: str,
        kind: str,
        start: float,
        end: float,
    ) -> None:
        """Make `source` State flow into `target` State.

        A ProcessingCall under `owner` whose initial/final States are the two
        existing ones, with its own Transition. The structure never depends on the
        State content, so it is the same with or without payload capture.
        """
        call = self.identity("processing-call", kind, source, target)
        processing = self.node(N.Processing(id=f"harness:processing:{kind}", name=kind))
        self.node(
            N.ProcessingCall(
                id=call,
                name=f"{kind} bridge",
                sessionId=session,
                startTime=start,
                endTime=end,
                duration=max(0.0, (end - start) * 1000.0),
            ),
            execution=True,
        )
        self.edge(E.executesProcessing, call, processing)
        self.edge(E.hasProcessingCall, owner, call)
        for edge, state in (
            (E.hasInitialState, source),
            (E.hasState, source),
            (E.hasFinalState, target),
            (E.hasState, target),
        ):
            self.edge(edge, call, state)
        transition = self.node(
            N.Transition(id=self.identity("transition", kind, source, target), sessionId=session)
        )
        self.edge(E.inputTo, source, transition)
        self.edge(E.leadsTo, transition, target)
        self.edge(E.correspondsToTransition, call, transition)
        self.edge(E.representsExecution, transition, call)

    def chain_states(
        self, spans: dict[str, tuple[float, float, str]], children: dict[str, list[str]]
    ) -> None:
        """Follow the States through each AgentCall: its input flows into its first
        call, each call's output into the next call's input, and the last call's
        output into the AgentCall's own output."""

        def state(call: str, side: str) -> str:
            return self.identity("state", call, side)

        for agent, kids in sorted(children.items()):
            if agent not in spans:
                continue
            ordered = sorted(kids, key=lambda k: (spans[k][0], k))
            a_start, a_end, session = spans[agent]
            first, last = ordered[0], ordered[-1]
            self.bridge_states(
                agent,
                session,
                state(agent, "initial"),
                state(first, "initial"),
                "capability-chain-boundary",
                a_start,
                spans[first][0],
            )
            self.bridge_states(
                agent,
                session,
                state(last, "final"),
                state(agent, "final"),
                "capability-chain-boundary",
                spans[last][1],
                a_end,
            )
            for previous, current in zip(ordered, ordered[1:]):
                self.bridge_states(
                    agent,
                    session,
                    state(previous, "final"),
                    state(current, "initial"),
                    "capability-chain",
                    spans[previous][1],
                    spans[current][0],
                )

    def boundary(self, owner: str, session: str, initial: str, final: str) -> None:
        """Point a container's hasInitialState/hasFinalState at existing States."""
        for edge, state in (
            (E.hasInitialState, initial),
            (E.hasState, initial),
            (E.hasFinalState, final),
            (E.hasState, final),
        ):
            self.edge(edge, owner, state)
        transition = self.node(
            N.Transition(
                id=self.identity("transition", "container-boundary", owner), sessionId=session
            )
        )
        self.edge(E.inputTo, initial, transition)
        self.edge(E.leadsTo, transition, final)
        self.edge(E.correspondsToTransition, owner, transition)
        self.edge(E.representsExecution, transition, owner)

    def emit(self, owners: list[Call], calls: list[Call]) -> None:
        owner_agents = {}
        capabilities = {}
        sessions: dict[Key, list[tuple[float, float]]] = defaultdict(list)
        # A MAS the harness is tagged with (``ioc.mas``) is one node,
        # however many sessions ran in it.
        # without the tag, each session scope stands alone.
        teams: dict[Key, Counter[str]] = defaultdict(Counter)
        declared: dict[Key, Counter[str]] = defaultdict(Counter)
        # The MAS also comes from the other spans of the traces of the session:
        # the caller's spans (the agentbridge send, a wrapper)
        # carry it when the agent itself is not tagged.
        scopes_of_trace: dict[str, set[Key]] = defaultdict(set)
        for call in owners + calls:
            if call.signal.scope and call.signal.trace:
                scopes_of_trace[call.signal.trace].add(call.signal.scope)
        tagged_signals = [(c.signal, {c.signal.scope}) for c in owners + calls]
        tagged_signals += [
            (s, scopes_of_trace[s.trace])
            for s in self.spans.values()
            if s.trace in scopes_of_trace and (s.mas or s.mas_ref is not None)
        ]
        for signal, scopes in tagged_signals:
            for scope in scopes:
                if signal.mas:
                    teams[scope][signal.mas] += 1
                if signal.mas_ref:
                    declared[scope][signal.mas_ref] += 1
        mas_names = {
            scope: min(tagged, key=lambda t: (-tagged[t], t)) for scope, tagged in teams.items()
        }
        mas_refs = {
            scope: min(found, key=lambda t: (-found[t], t)) for scope, found in declared.items()
        }

        # A Claude turn whose own span or logs carry no reply shows what its last model call said
        # (the detailed trace's ``response.model_output``).
        by_owner: dict[str, list[Call]] = defaultdict(list)
        for call in calls:
            if call.llm and call.owner and call.signal.source == CLAUDE:
                by_owner[call.owner].append(call)
        for owner in owners:
            turn = sorted(by_owner.get(owner.id, []), key=lambda c: c.signal.time or 0.0)
            last = next(
                (
                    c.sides[1]
                    for c in reversed(turn)
                    if c.sides[1][0] == "response.model_output" and _has_payload(c.sides[1])
                ),
                ("", ""),
            )
            owner.fill_sides((("", ""), last))

        def mas_id(scope: Key) -> str:
            # Not scoped to the capture: the MAS is the same node in every session that names it.
            # The id the emitter declares (``ioc.mas.id``) wins over a name.
            if scope in mas_refs:
                return _id("mas", "id", mas_refs[scope])
            if scope in mas_names:
                return _id("mas", "named", mas_names[scope])
            return self.identity("mas", *scope)

        # (start, end, call id) of each top-level AgentCall, per session scope.
        boundaries: dict[Key, list[tuple[float, float, str]]] = defaultdict(list)
        # Per call: (start, end, session id); per AgentCall: its LLM and tool calls.
        spans: dict[str, tuple[float, float, str]] = {}
        children: dict[str, list[str]] = defaultdict(list)
        for call in sorted(owners + calls, key=lambda c: c.id):
            row = call.signal
            session = self.identity("session", *row.scope)
            duration = row.duration
            if duration is None and call.enrichment:
                duration = call.enrichment.duration
            time = row.time
            ms = duration or 0.0
            end = (time or 0.0) + (ms / 1000 if row.kind == "trace" else 0)
            start = end - ms / 1000 if row.kind == "log" and time is not None else time or 0.0
            timing = {
                k: call.details[k]
                for k in ("startTime", "endTime", "duration")
                if k in call.details
            }
            fields = dict(
                id=call.id,
                name=call.id,
                sessionId=session,
                startTime=start,
                endTime=end,
                duration=ms,
            )
            fields.update(timing)
            if time is not None or timing:
                sessions[row.scope].append((fields["startTime"], fields["endTime"]))
            else:
                self.counts["missing_timing"] += 1
                sessions.setdefault(row.scope, [])
            if row.kind == "trace" and not timing and not call.derived:
                fields.update(spanId=row.span, parentSpanId=row.parent)
            outcome = (
                row.outcome
                if row.outcome is not None
                else (call.enrichment.outcome if call.enrichment else None)
            )
            if outcome is not None and (
                call.owner or row.name == INTERACTION or (row.source == MUSE and row.name == "turn")
            ):
                fields["success"] = outcome
            else:
                self.counts["missing_outcome"] += 1
            if not call.owner:
                self.node(N.AgentCall(**fields), execution=True)
                boundaries[row.scope].append((start, end, call.id))
                agent_id = call.agent or self.identity(
                    "agent-placeholder", row.source, row.native, *row.scope
                )
                self.counts["observed_agent_identity" if call.agent else "placeholder_agent"] += 1
                session_agent_id = self.identity("agent", row.source, agent_id)
                named = row.agent_name
                label = f"{named} ({row.source})" if named else f"{row.source} [{session_agent_id}]"
                # A session another Claude session started (``claude -p`` from a tool call) hangs
                # off that session's spans: it is a sub-agent of it, not an agent of its own.
                # (Some spans, e.g. tool executions, carry no session:
                # the nearest one that does counts.)
                parent = (
                    next((a for a in self.lineage(row) if a.scope), None)
                    if row.kind == "trace"
                    else None
                )
                sub_agent = (
                    parent is not None
                    and parent.source == row.source
                    and parent.name.startswith("claude_code.")
                    and parent.scope != row.scope
                )
                if sub_agent:
                    label = f"{parent.agent_name or named or row.source} sub-agent ({row.source})"
                    self.counts["claude_sub_agent"] += 1
                # One agent is one node however many sessions it ran: by its stable identity when
                # the harness reports one, else by its name within its MAS. Anonymous agents and
                # sub-agents stay per session.
                if sub_agent:
                    agent_id = session_agent_id
                elif row.agent_identity:
                    agent_id = _id("agent", "identity", row.agent_identity)
                elif named:
                    agent_id = _id(
                        "agent",
                        "named",
                        mas_refs.get(row.scope) or mas_names.get(row.scope, ""),
                        row.source,
                        named,
                    )
                else:
                    agent_id = session_agent_id
                self.node(N.Agent(id=agent_id, name=label))
                owner_agents[call.id] = agent_id
                self.edge(E.executesAgent, call.id, agent_id)
                mas_call = self.identity("mas-call", *row.scope)
                self.edge(E.hasAgentCall, mas_call, call.id)
                self.edge(E.belongsToMAS, agent_id, mas_id(row.scope))
            elif call.llm:
                extras = {k: v for k, v in call.details.items() if k not in timing}
                if not call.label:
                    self.counts["missing_model_name"] += 1
                llm_id = self.identity(
                    "llm",
                    row.source,
                    call.provider,
                    call.label,
                    call.id if not call.label else "",
                )
                self.node(
                    N.LLM(
                        id=llm_id,
                        name=f"{call.label or 'Unknown model'} [{llm_id}]",
                        provider=call.provider,
                    )
                )
                self.node(N.LLMCall(**fields, **extras), execution=True)
                self.edge(E.executesLLM, call.id, llm_id)
                self.edge(E.hasLLMCall, call.owner, call.id)
                capabilities[call.id] = (E.usesLLM, llm_id)
            else:
                if not call.label:
                    self.counts["missing_tool_name"] += 1
                # A named tool is one node across sessions (not scoped to the capture);
                # one without a name stays with its call.
                tool_id = (
                    _id("tool", "named", row.source, call.label)
                    if call.label
                    else self.identity("tool", row.source, call.id)
                )
                self.node(N.Tool(id=tool_id, name=_tool_label(call.label, tool_id)))
                self.node(N.ToolCall(**fields), execution=True)
                self.edge(E.executesTool, call.id, tool_id)
                self.edge(E.hasToolCall, call.owner, call.id)
                capabilities[call.id] = (E.usesTool, tool_id)
            self.states(call, session)
            spans[call.id] = (start, end, session)
            if call.owner:
                children[call.owner].append(call.id)
        self.chain_states(spans, children)
        self.span_info, self.kids = spans, children
        self.tool_calls = {c.id for c in calls if c.owner and not c.llm}
        for call in calls:
            edge, target = capabilities[call.id]
            self.edge(edge, owner_agents[call.owner], target)
        for scope, bounds in sessions.items():
            session, mas_call = (self.identity(k, *scope) for k in ("session", "mas-call"))
            mas = mas_id(scope)
            start = min((pair[0] for pair in bounds), default=0.0)
            end = max((pair[1] for pair in bounds), default=0.0)
            fields = dict(
                sessionId=session,
                startTime=start,
                endTime=end,
                duration=(end - start) * 1000,
            )
            self.node(
                N.Session(id=session, name=session, status=self.session_status, **fields),
                execution=True,
            )
            self.node(N.Session(id=session, name=session, **fields), execution=True)
            self.node(N.MAS(id=mas, name=mas_names.get(scope, mas_refs.get(scope, mas))))
            self.node(N.MASCall(id=mas_call, name=mas_call, **fields), execution=True)
            self.edge(E.executesSession, session, mas)
            self.edge(E.hasMASCall, session, mas_call)
            self.edge(E.executesMAS, mas_call, mas)
            # MASCall and Session have no content of their own: they share the first
            # AgentCall's initial State and the last one's final State.
            if agent_calls := boundaries.get(scope):
                first = min(agent_calls)[2]
                last = max(agent_calls, key=lambda b: (b[1], b[0]))[2]
                initial = self.identity("state", first, "initial")
                final = self.identity("state", last, "final")
                for owner in (mas_call, session):
                    self.boundary(owner, session, initial, final)
            self.counts[
                "observed_shared_session" if scope[0] == "shared" else "native_session"
            ] += 1

    def bridge(self, owners: list[Call], calls: list[Call]) -> list[Row]:
        # The caller is the turn that owns the nearest call or turn above the send,
        # e.g. a Claude Bash tool running `agentbridge delegate` in a turn that
        # exported no interaction span.
        by_span: dict[Signal, list[str]] = defaultdict(list)
        for owner in owners:
            by_span[owner.signal].append(owner.id)
        owner_ids = {owner.id for owner in owners}
        for call in calls:
            if call.owner in owner_ids:
                for span in (call.signal, *call.aliases):
                    if call.owner not in by_span[span]:
                        by_span[span].append(call.owner)
        received_by: dict[Signal, list[str]] = defaultdict(list)
        for owner in owners:
            # The owner's own signal first, then native aliases. A tap alias keeps
            # the session's first parent, so on a resumed turn it names an earlier
            # receive; it is used only when nothing native reaches one.
            evidence = [
                owner.signal,
                *sorted(owner.aliases, key=lambda s: (s.tap, s.span_key)),
            ]
            nearest = next(
                (s for signal in evidence for s in self.lineage(signal) if s.name in RECEIVES),
                None,
            )
            if nearest is not None and (
                not nearest.shared or owner.signal.scope == ("shared", nearest.shared)
            ):
                received_by[nearest].append(owner.id)
        hops = []
        matched_sends = set()
        for receive in (s for s in self.spans.values() if s.name in RECEIVES):
            send = next((s for s in self.lineage(receive) if s.name in BRIDGE_SPANS), None)
            if send is None or send.name not in SENDS:
                self.counts["missing_bridge_send"] += 1
                continue
            if BRIDGE_PROTOCOL[send.name] != BRIDGE_PROTOCOL[receive.name]:
                self.counts["mixed_bridge_protocol"] += 1
                continue
            if receive.shared and send.shared and receive.shared != send.shared:
                self.counts["conflicting_bridge_sessions"] += 1
                continue
            matched_sends.add(send)
            shared = send.shared or receive.shared
            if shared and receive.shared != shared:
                callees = [
                    call_id
                    for call_id in received_by[receive]
                    if self.nodes[call_id]["sessionId"]
                    == self.identity("session", "shared", shared)
                ]
            else:
                callees = received_by[receive]
            # The send is often parented by the receive that admitted the caller's own
            # turn (an agent forwarding work it was asked to do), not by one of that
            # turn's spans: the turn received there is then the caller. A bridge span has
            # no scope of its own, only the shared session it names.
            callers: list[str] = []
            for ancestor in self.lineage(send):
                if (found := by_span.get(ancestor)) and (
                    not shared or ancestor.scope == ("shared", shared)
                ):
                    callers = found
                    break
                if (found := received_by.get(ancestor)) and (
                    not shared or ancestor.shared == shared
                ):
                    callers = found
                    break
            hop = {
                "id": self.identity("hop", *send.span_key, *receive.span_key),
                "classification": "end_to_end"
                if len(callers) == len(callees) == 1
                else "bridge_only",
                "context_id_observed": any(
                    _text(s.attrs.get("a2a.context_id")) for s in (send, receive)
                ),
                "peer_did_observed": any(
                    _text(s.attrs.get("peer.did"), s.resource.get("peer.did"))
                    for s in (send, receive)
                ),
                "task_id_observed": any(_text(s.attrs.get("a2a.task_id")) for s in (send, receive)),
                "bridge": BRIDGE_PROTOCOL[receive.name],
            }
            # agentbridge records the peer's reply state (send) and admission result (receive).
            for side, span in (("send", send), ("receive", receive)):
                if outcome := _label(span.attrs.get("a2a.outcome")):
                    hop[f"{side}_outcome"] = outcome
            if context := _text(
                send.attrs.get("a2a.context_id"), receive.attrs.get("a2a.context_id")
            ):
                hop["context_id"] = context
            if len(callers) == 1:
                hop["caller_call_id"] = callers[0]
            if len(callees) == 1:
                hop["callee_call_id"] = callees[0]
            if len(callers) > 1 or len(callees) > 1:
                self.counts["ambiguous_bridge_attribution"] += 1
            hops.append(hop)
        self.counts["missing_bridge_receive"] += sum(
            s.name in SENDS and s not in matched_sends for s in self.spans.values()
        )
        return sorted(hops, key=lambda h: h["id"])

    def delegations(self, hops: list[Row]) -> None:
        """One Task per attributed hop: createdBy the caller's turn (the delegator),
        ownedBy the callee's turn (the delegate). A hop with no single callee says
        nothing about who did the work, so it stays in coverage only."""
        for hop in hops:
            callee = hop.get("callee_call_id")
            if not callee:
                continue
            caller = hop.get("caller_call_id")
            how = f"over {hop['bridge']}" if "bridge" in hop else "by trace context"
            context = f" in A2A context {hop['context_id']}" if hop.get("context_id") else ""
            fields: dict[str, Any] = dict(
                id=self.identity("task", hop["id"]),
                name=f"Delegated {how}{context}",
                # The delegated text is a prompt payload; it is not kept here.
                taskText="(task text not recorded)",
            )
            if status := TASK_STATUS.get(hop.get("send_outcome") or hop.get("receive_outcome")):
                fields["status"] = status
            # Only the observed fields: an unknown status is absent, not "".
            task = self.node(N.Task(**fields), execution=True)
            if caller:
                self.edge(E.createdBy, task, caller)
            self.edge(E.ownedBy, task, callee)
            self.counts["delegated_task"] += 1

    def handoffs(self, hops: list[Row]) -> None:
        """Follow the States across each delegation, out and back.

        The Claude tool call that sent the request flows into the callee's turn
        (handoff), and the callee's reply flows back into that same tool call
        (handoff-return). With no identifiable tool call, the caller's turn flows
        into the callee's turn directly."""

        def state(call: str, side: str) -> str:
            return self.identity("state", call, side)

        done: set[tuple[str, str]] = set()
        for hop in hops:
            caller, callee = hop.get("caller_call_id"), hop.get("callee_call_id")
            if not caller or not callee or (caller, callee) in done:
                continue
            if caller not in self.span_info or callee not in self.span_info:
                continue
            done.add((caller, callee))
            c_start, c_end, session = self.span_info[callee]
            sender = hop.get("via_call_id")
            if sender not in self.tool_calls:
                sender = max(
                    (
                        k
                        for k in self.kids.get(caller, [])
                        if k in self.tool_calls and self.span_info[k][0] <= c_start
                    ),
                    key=lambda k: self.span_info[k][0],
                    default=None,
                )
            if sender is None:
                a_end = self.span_info[caller][1]
                self.bridge_states(
                    caller,
                    session,
                    state(caller, "final"),
                    state(callee, "initial"),
                    "handoff",
                    a_end,
                    c_start,
                )
                continue
            s_start, s_end, _ = self.span_info[sender]
            self.bridge_states(
                caller,
                session,
                state(sender, "initial"),
                state(callee, "initial"),
                "handoff",
                s_start,
                c_start,
            )
            self.bridge_states(
                caller,
                session,
                state(callee, "final"),
                state(sender, "final"),
                "handoff-return",
                c_end,
                s_end,
            )

    def run(self) -> HarnessReplay:
        claude_owners, claude_calls = self.claude()
        codex_owners, codex_calls = self.codex()
        muse_owners, muse_calls = self.muse()
        owners = claude_owners + codex_owners + muse_owners
        calls = claude_calls + codex_calls + muse_calls
        tap_owners, tap_calls, tap_used = self.tap(owners, calls)
        owners += tap_owners
        calls += tap_calls
        self.emit(owners, calls)
        hops = self.bridge(owners, calls)
        trace_hops = self.trace_hops(owners, calls)
        self.delegations(hops + trace_hops)
        self.handoffs(hops + trace_hops)
        for row in self.rows:
            if row.tap:
                if row not in tap_used:
                    self.counts["unsupported_tap_span"] += 1
            elif not row.source and not (row.kind == "trace" and row.name in BRIDGE_SPANS):
                self.counts["unsupported_source"] += 1
            elif row.source == CLAUDE:
                supported = (
                    {INTERACTION, LLM, TOOL, EXECUTION, PERMISSION}
                    if row.kind == "trace"
                    else CLAUDE_LOG_EVENTS
                )
                if row.name not in supported:
                    self.counts["unsupported_claude_signal"] += 1
                elif not row.scope:
                    self.counts["missing_claude_session"] += 1
        return HarnessReplay(
            [self.nodes[k] for k in sorted(self.nodes)],
            [self.edges[k] for k in sorted(self.edges)],
            {
                "counts": {k: v for k, v in sorted(self.counts.items()) if v},
                "hops": hops,
                "trace_hops": trace_hops,
                "claude_cost_usd_by_call": dict(sorted(self.costs.items())),
                "codex_dollar_cost": "unknown",
                "content_enabled": self.content,
            },
        )


def normalize_harness(
    capture_id: str,
    *,
    traces: Iterable[Row] = (),
    logs: Iterable[Row] = (),
    include_content: bool = False,
) -> HarnessReplay:
    """Normalize one capture; reuse its ID when replaying the same evidence.

    Unsupported or unattributable evidence appears in coverage, not as guessed
    calls or edges. Only opt into content for an approved sanitized capture.
    """
    if not isinstance(capture_id, str) or not capture_id.strip():
        raise ValueError("A nonempty capture ID is required")
    return _Replay(capture_id, traces, logs, include_content).run()
