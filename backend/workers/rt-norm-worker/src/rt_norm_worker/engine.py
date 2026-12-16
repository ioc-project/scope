#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Row-by-row harness normalization.

Every row is read once and reduced to a fact keyed by its fingerprint:

* a row that can become a graph entity (a turn, a model request, a tool call, a bridge hop,
  a payload log the joins use) is kept whole;
* every other row is kept as a skeleton: only the ids that place it (trace, span, parent,
  session ids), because ancestry and session scoping run through such rows. Its payload,
  prompt text and other attributes are dropped, and a span's token counts are the only
  attribute a skeleton keeps.

After a row that can change the graph, the facts are run through norm's own rules
(``_Replay``), the result is compared with what was last written, and only the difference
goes to the store. A call whose turn has not arrived is written with a placeholder turn; the
turn's span rewrites the same node ids and fills it in. Nothing is carried between rows
except the fact store, so each row can be handled by a new ``RowEngine``.
"""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import quote
from collections import Counter
from typing import Any

from norm.harness.replay import (
    BRIDGE_SPANS,
    CLAUDE,
    CLAUDE_LOG_EVENTS,
    CODEX,
    CODEX_SAMPLING,
    CODEX_TURN_SPANS,
    EXECUTION,
    INTERACTION,
    LLM,
    MUSE,
    PERMISSION,
    TOOL,
    _Replay,
    _signals,
    _tokens,
)
from norm.harness.rows import digest

from .store import Facts

Row = dict[str, Any]

SPAN_ENTITIES = frozenset(
    {
        INTERACTION,
        LLM,
        TOOL,
        EXECUTION,
        PERMISSION,
        CODEX_SAMPLING,
        *CODEX_TURN_SPANS,
        *BRIDGE_SPANS,
    }
)
CODEX_PAYLOAD_LOGS = frozenset(
    f"codex.{e}"
    for e in (
        "user_prompt",
        "agent_response",
        "tool_result",
        "turn_ttft",
        "sse_event",
        "websocket_request",
        "api_request",
    )
)
USAGE_KEYS = (
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.total_tokens",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "ioc.usage.total_tokens",
)
# The attributes norm's rules read from an entity row. Anything else on the row is dropped
# before the row is kept, so a kept fact is what the rules need and not the whole row.
ENTITY_ATTRS = frozenset(
    {
        "a2a.context_id",
        "a2a.outcome",
        "a2a.task_id",
        "agent_id",
        "agent_name",
        "arguments",
        "call_id",
        "cost_usd",
        "duration_ms",
        "endpoint",
        "event.kind",
        "event.name",
        "model",
        "muse.model",
        "output",
        "output_truncated",
        "peer.did",
        "prompt",
        "prompt.id",
        "prompt_text",
        "query_source",
        "query_source_safe",
        "request_id",
        "response",
        "response_truncated",
        "stop_reason",
        "success",
        "tool_name",
        "tool_name_safe",
        "tool_namespace",
        "tool_use_id",
        "turn.id",
        "turn_id",
        "user_prompt",
        "conversation.id",
        "session.id",
        "input_token_count",
        "output_token_count",
        "cached_token_count",
        *USAGE_KEYS,
    }
)
ENTITY_PREFIXES = ("gen_ai.", "codex.", "a2a.", "ioc.")
# Payload text lives on the State nodes only. A kept row carries a short token in its place, so
# the rules still see "a payload is here" and pick the same one, and the real text is put back
# into the node just before it is written.
PAYLOAD_ATTRS = frozenset(
    {
        "prompt",
        "prompt_text",
        "user_prompt",
        "response",
        "arguments",
        "output",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
    }
)
TOKEN = re.compile(r"⟦p:[0-9a-f]{16}⟧")
REDACTED = {"", "<redacted>", "[redacted]", "redacted", "(redacted)"}
ROW_FIELDS = (
    "Timestamp",
    "ServiceName",
    "EventName",
    "TraceId",
    "SpanId",
    "ParentSpanId",
    "SpanName",
    "Duration",
)
IDENTITY_RESOURCE = (
    "ioc.session.id",
    "ioc.agent.id",
    "service.name",
    "ioc.agent.harness",
)
IDENTITY_ATTRS = (
    "conversation.id",
    "session.id",
    "agent_id",
    "event.name",
    "ioc.agent.harness",
)


def session_prefix(session: str) -> str:
    """Every fact of one SCOPE session starts with this; the session is made key-safe."""
    return f"rn:{quote(session, safe='')}/"


class RowEngine:
    """Holds nothing between rows: every row goes through ``process``."""

    def __init__(
        self, capture: str, facts: Facts, *, include_content: bool = True
    ) -> None:
        """Every span is kept: rows reach the engine in an order nobody promises, so a late
        child can still need any ancestor."""
        self.capture, self.facts, self.include_content = capture, facts, include_content
        self.stats: Counter[str] = Counter()
        self.part = ""  # the session whose facts this row belongs to
        self.ns = session_prefix("")

    def process(self, kind: str, row: Row) -> None:
        signals = _signals([row], kind, Counter())
        if not signals:
            return
        signal = signals[0]
        # Facts are kept per SCOPE session (ioc.session.id), so one session's rebuild reads
        # only that session's facts and not every session the exporter has seen.
        self.part = signal.shared
        self.ns = session_prefix(self.part)
        key = f"{self.ns}row:{kind}:{signal.fingerprint}"
        if self.facts.get(key) is not None:
            return  # the same row again
        self.stats["rows"] += 1
        whole = _is_entity(kind, signal)
        usage = kind == "trace" and _has_usage(signal.attrs)
        key_wanted = f"{self.ns}wanted:{signal.trace}/{signal.span}"
        wanted = (
            kind == "trace"
            and bool(signal.span)
            and self.facts.get(key_wanted) is not None
        )
        new_pair = self._new_pairing(signal)
        payloads: dict[str, str] = {}
        if whole and not signal.tap:
            stored = _entity(row, kind, payloads)
        elif whole:
            stored = row
        else:
            stored = _skeleton(row, kind, usage)
        members = [[kind, stored]]
        if (
            kind == "trace" and signal.span
        ):  # folds children that came first; harmless otherwise
            members += self._adopt_children(signal)
        self.facts.put(key, members, self.part)
        if kind == "trace" and signal.span:
            # Every stored span keeps its parent link ("" for a root): it is also the record
            # that the span is here, so a later child never marks it as missing.
            self.facts.put(
                f"{self.ns}parent:{signal.trace}/{signal.span}",
                signal.parent or "",
                self.part,
            )
        if wanted:
            self.facts.delete(
                key_wanted
            )  # the awaited span is here: its marker is spent
        if kind == "trace" and (whole or usage or wanted):
            self._want_above(signal.trace, signal.parent, signal.shared)
        # A plain span changes the graph only when it is an entity, carries usage, is the
        # missing link above a span already stored, or shows a new session pairing. Any other
        # span is kept (a later span may need it) but needs no rebuild now.
        if whole or usage or wanted or new_pair:
            self._reconcile(payloads)
        # Every payload is held, by its token, until the session's facts are dropped. A token is
        # a hash of the text, so two nodes can share one (the same prompt sent to two turns): the
        # first node writing the text must leave it for a node that has not arrived yet.
        for token, text in payloads.items():
            self.facts.put(f"{self.ns}payload:{token}", text, self.part)

    def _adopt_children(self, signal: Any) -> list[list[Any]]:
        """The row's children are folded into its fact, so one fact holds a span with
        everything below it. Their own facts go; their parent links stay, because a late
        child of an adopted span must still find it."""
        adopted: list[list[Any]] = []
        for fact_key, members in self.facts.scan(f"{self.ns}row:"):
            head_kind, head = members[0]
            if (
                head_kind == "trace"
                and head.get("TraceId") == signal.trace
                and head.get("ParentSpanId") == signal.span
            ):
                adopted += members
                self.facts.delete(fact_key)
        return adopted

    def _new_pairing(self, signal: Any) -> bool:
        pairing = f"{self.ns}pair:{signal.source}|{signal.trace}|{signal.native}"
        if not signal.source or self.facts.get(pairing) is not None:
            return False
        self.facts.put(pairing, 1, self.part)
        return True

    def _want_above(self, trace: str, parent: str, shared: str = "") -> None:
        """Walk up from ``parent`` through spans already known and mark the first unknown one:
        when that span arrives, what hangs below it has to be placed again. The walk stops at
        a root, whose link is ""."""
        seen = set()
        while parent and parent not in seen:
            seen.add(parent)
            up = self.facts.get(f"{self.ns}parent:{trace}/{parent}")
            if up is None:
                self.facts.put(f"{self.ns}wanted:{trace}/{parent}", 1, self.part)
                return
            parent = up

    def attach(self) -> int:
        """Link every row fact to its Session node, when the store can (Neo4j)."""
        link = getattr(self.facts, "link_rows", None)
        if link is None:
            return 0
        rp = _Replay(self.capture, [], [], self.include_content)
        return link(lambda shared: rp.identity("session", "shared", shared))

    def finish(self) -> None:
        self.facts.drop("rn:")

    # ---- run norm's rules over the facts, write the difference ------------------------------

    def _reconcile(self, payloads: dict[str, str]) -> None:
        rp = self._replay()
        self._write(rp, payloads)

    def _replay(self) -> _Replay:
        """The graph of this session's stored facts, its Session still ``running``."""
        traces, logs = [], []
        for _, members in self.facts.scan(f"{self.ns}row:"):
            for kind, row in members:
                (traces if kind == "trace" else logs).append(row)
        rp = _Replay(
            self.capture,
            traces,
            logs,
            self.include_content,
            placeholders=True,
            session_status="running",
        )
        rp.run()
        return rp

    def close(self, session: str) -> bool:
        """The session sent nothing for the idle time: mark its Session node ``done``, unless
        its graph is known to be incomplete, and then it stays ``running``: a span that was
        named as a parent never arrived (a ``wanted`` marker), or a placeholder turn still
        stands in for a Codex span. Returns whether it was marked done. Call it before the
        facts go."""
        self.part, self.ns = session, session_prefix(session)
        if self.facts.scan(f"{self.ns}wanted:"):
            return False
        rp = self._replay()
        if rp.counts["placeholder_codex_turn"]:
            return False
        # By identity, not from the rebuild: after an earlier expiry only a late span's facts
        # are left, and they make no Session node, but the one in the graph must still close.
        node = _Replay(self.capture, [], [], False).identity(
            "session", "shared", session
        )
        self.facts.set_status([node], "done")
        return True

    def _resolve(self, nodes: dict[str, Row], payloads: dict[str, str]) -> None:
        """Put the real text back into State nodes: from this row, else from the node as written."""
        waiting = {
            i: n for i, n in nodes.items() if TOKEN.search(str(n.get("content", "")))
        }
        if not waiting:
            return
        known = self.facts.node_content(list(waiting))
        for node_id, node in waiting.items():
            content = node["content"]
            tokens = TOKEN.findall(content)
            held = (
                self.facts.get(f"{self.ns}payload:{tokens[0]}")
                if len(tokens) == 1
                else None
            )
            if len(tokens) == 1 and tokens[0] in payloads:
                node["content"] = payloads[tokens[0]]
            elif held is not None:
                node["content"] = held
            elif (old := known.get(node_id)) is not None and not TOKEN.search(old):
                node["content"] = old
            else:
                node["content"] = "(no content recorded)"
                self.stats["lost_payload"] += 1

    def _write(self, rp: _Replay, payloads: dict[str, str]) -> None:
        nodes = {i: dict(n) for i, n in rp.nodes.items()}
        self._resolve(nodes, payloads)
        edges = {
            f"{e['edge_type']}|{e['from_id']}|{e['to_id']}": e
            for e in rp.edges.values()
        }
        node_hash = {i: digest(n) for i, n in nodes.items()}
        edge_hash = {k: digest(e) for k, e in edges.items()}
        before = self.facts.get(f"{self.ns}manifest", {"nodes": {}, "edges": {}})
        created = [i for i in nodes if before["nodes"].get(i) != node_hash[i]]
        removed = [i for i in before["nodes"] if i not in nodes]
        new_edges = [k for k in edges if before["edges"].get(k) != edge_hash[k]]
        gone_edges = [tuple(k.split("|")) for k in before["edges"] if k not in edges]
        if not (created or removed or new_edges or gone_edges):
            return
        send = {i: nodes[i] for i in created}
        for key in new_edges:
            for end in (edges[key]["from_id"], edges[key]["to_id"]):
                send.setdefault(end, nodes[end])
        self.facts.apply(
            list(send.values()), [edges[k] for k in new_edges], removed, gone_edges
        )
        self.facts.put(
            f"{self.ns}manifest", {"nodes": node_hash, "edges": edge_hash}, self.part
        )
        self.stats["writes"] += 1


def _has_usage(attrs: Row) -> bool:
    return _tokens(attrs.get("gen_ai.usage.input_tokens")) is not None


def _is_entity(kind: str, signal: Any) -> bool:
    if signal.tap or signal.source == MUSE:
        return True
    if kind == "trace":
        return signal.name in SPAN_ENTITIES or bool(
            signal.attrs.get("codex.tool.phase")
        )
    if signal.source == CLAUDE:
        return signal.name in CLAUDE_LOG_EVENTS
    return signal.source == CODEX and signal.name in CODEX_PAYLOAD_LOGS


def _token(value: Any, payloads: dict[str, str]) -> Any:
    """Swap a payload for a token the rules treat as a payload, remembering its text."""
    if isinstance(value, str):
        if value.strip().lower() in REDACTED:
            return value
        text = value
    elif isinstance(value, list) and value:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        return value
    token = "⟦p:" + hashlib.sha256(text.encode()).hexdigest()[:16] + "⟧"
    payloads[token] = text
    return token if isinstance(value, str) else [token]


def _entity(row: Row, kind: str, payloads: dict[str, str]) -> Row:
    if _is_muse(row):
        return row
    field = "SpanAttributes" if kind == "trace" else "LogAttributes"
    out = {k: v for k, v in row.items() if k not in (field, "ResourceAttributes")}
    out["ResourceAttributes"] = {
        k: v
        for k, v in row.get("ResourceAttributes", {}).items()
        if k in IDENTITY_RESOURCE or k.startswith(ENTITY_PREFIXES) or k == "peer.did"
    }
    out[field] = {
        k: (_token(v, payloads) if k in PAYLOAD_ATTRS else v)
        for k, v in row.get(field, {}).items()
        if k in ENTITY_ATTRS or k.startswith(ENTITY_PREFIXES)
    }
    return out


def _is_muse(row: Row) -> bool:
    return str(row.get("ServiceName", "")) == MUSE


def _skeleton(row: Row, kind: str, usage: bool) -> Row:
    out = {k: row[k] for k in ROW_FIELDS if k in row}
    out["ResourceAttributes"] = {
        k: v
        for k, v in row.get("ResourceAttributes", {}).items()
        if k in IDENTITY_RESOURCE
    }
    attrs = row.get("SpanAttributes" if kind == "trace" else "LogAttributes", {})
    keep = IDENTITY_ATTRS + (USAGE_KEYS if usage else ())
    out["SpanAttributes" if kind == "trace" else "LogAttributes"] = {
        k: v for k, v in attrs.items() if k in keep
    }
    return out
