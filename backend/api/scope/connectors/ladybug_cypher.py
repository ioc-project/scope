#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Rewrite Neo4j Cypher into the Cypher dialect of LadybugDB (the KùzuDB lineage).

The SCOPE client builds its Cypher for Neo4j. LadybugDB has a typed schema (one table per node label
combination and per relationship type, see :mod:`scope.connectors.ladybug`) and a different function
library, so :func:`translate` rewrites:

1. ``CALL { … }`` subqueries, which LadybugDB does not have. The queries that use them are replaced by an
   equivalent written with ``OPTIONAL MATCH … WITH`` (:data:`_REWRITES`, keyed by the query text). Any
   other ``CALL`` subquery raises :class:`LadybugTranslationError`.
2. ``WITH … WHERE … ORDER BY`` (not parsed): a ``WITH *`` is inserted before ``ORDER BY``.
3. ``WITH … ORDER BY`` without ``SKIP``/``LIMIT`` (rejected): ``SKIP 0`` is appended.
4. List comprehensions ``[x IN l WHERE c | e]``: ``list_transform(list_filter(l, x -> c), x -> e)``,
   each call guarded by ``CASE WHEN size(l) = 0 THEN [] …`` (LadybugDB 0.24 can return the previous
   row's result for an empty list that comes from an aggregate).
5. Subscripts are 1-based: ``l[i]`` becomes ``l[(i) + 1]``.
6. Functions: ``toFloat``, ``toInteger``, ``toString``, ``toLower``, ``toUpper``, ``head``, ``last``,
   ``properties``, ``elementId``, ``type`` and ``labels`` map to their LadybugDB equivalents.
7. Node labels map to the tables that hold them (``(n:L)`` matches every table whose labels include
   ``L``). A label or relationship type without a table is reported in
   :attr:`Translation.missing_labels` / :attr:`Translation.missing_rel_types`, for the connector to
   create it empty: in Neo4j such a pattern matches nothing, and so does an empty table.
8. A property that no table has (``n.p``) reads as ``NULL``, as it does in Neo4j, instead of failing
   to bind. Names that are reserved words in LadybugDB are quoted.
9. A parameter whose value is ``None`` is inlined as ``NULL`` (LadybugDB would type it as BOOL).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from scope.connectors.graphqlite_cypher import (
    _keyword,
    _matching,
    _render,
    _rewrite_order_after_where,
    _significant,
    _Token,
    _tokenize,
)

# Columns every node table has besides the graph's own properties.
EID_COLUMN = "_eid"
PROPS_COLUMN = "_props"
INTERNAL_COLUMNS = frozenset({EID_COLUMN, PROPS_COLUMN})
# Label separator in the name of a table that holds a combination of labels.
LABEL_SEPARATOR = "__"

_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Words LadybugDB does not accept as a bare property name or map key.
_RESERVED = {
    "ADD", "ALL", "ALTER", "AND", "AS", "ASC", "ASCENDING", "ATTACH", "BEGIN", "BY", "CALL", "CASE",
    "CAST", "CHECKPOINT", "COLUMN", "COMMENT", "COMMIT", "CONTAINS", "COPY", "CREATE", "CYCLE",
    "DATABASE", "DEFAULT", "DELETE", "DESC", "DESCENDING", "DETACH", "DISTINCT", "DROP", "ELSE",
    "END", "ENDS", "EXISTS", "EXPLAIN", "EXPORT", "EXTENSION", "FALSE", "FROM", "GLOB", "GRAPH",
    "GROUP", "HEADERS", "HINT", "IMPORT", "IF", "IN", "INCREMENT", "INSTALL", "IS", "JOIN", "KEY",
    "LIMIT", "LOAD", "LOGICAL", "MACRO", "MATCH", "MAXVALUE", "MERGE", "MINVALUE", "MULTI_JOIN",
    "NO", "NODE", "NOT", "NULL", "ON", "ONLY", "OPTIONAL", "OR", "ORDER", "PRIMARY", "PROFILE",
    "PROJECT", "READ", "REL", "RENAME", "RETURN", "ROLLBACK", "ROLLBACK_SKIP_CHECKPOINT", "SEQUENCE",
    "SET", "SHORTEST", "START", "STARTS", "TABLE", "THEN", "TO", "TRAIL", "TRANSACTION", "TRUE",
    "TYPE", "UNION", "UNWIND", "USE", "WHEN", "WHERE", "WITH", "WRITE", "WSHORTEST", "XOR",
    "SINGLE", "YIELD",
}  # fmt: skip

# Words after which ``[`` opens a list, not a subscript, and ``(`` opens a group, not a call.
_NON_OPERAND_WORDS = {
    "AND", "AS", "BY", "CALL", "CASE", "CONTAINS", "CREATE", "DELETE", "DISTINCT", "ELSE", "ENDS",
    "EXISTS", "IN", "IS", "LIMIT", "MATCH", "MERGE", "NOT", "OPTIONAL", "OR", "RETURN", "SET",
    "SKIP", "STARTS", "THEN", "UNWIND", "WHEN", "WHERE", "WITH", "XOR", "ORDER", "DETACH", "UNION",
}  # fmt: skip

_RENAMED_FUNCTIONS = {
    "TOFLOAT": "to_double",
    "TOINTEGER": "to_int64",
    "TOSTRING": "to_string",
    "TOLOWER": "lower",
    "TOUPPER": "upper",
    "TYPE": "label",
}


class LadybugTranslationError(ValueError):
    """A Neo4j construct with no LadybugDB equivalent."""


@dataclass(frozen=True)
class LadybugSchema:
    """The tables of a LadybugDB graph, as :func:`translate` needs them.

    ``node_tables`` maps each node table to the Neo4j labels it holds. Every node table has the same
    ``node_columns``; every relationship table the same ``rel_columns``.
    """

    node_tables: tuple[tuple[str, frozenset[str]], ...] = ()
    rel_tables: frozenset[str] = frozenset()
    node_columns: frozenset[str] = frozenset()
    rel_columns: frozenset[str] = frozenset()

    def tables_for(self, labels: tuple[str, ...]) -> list[str]:
        wanted = set(labels)
        return [name for name, held in self.node_tables if wanted <= held]


@dataclass(frozen=True)
class Translation:
    query: str
    missing_labels: tuple[tuple[str, ...], ...] = ()
    missing_rel_types: tuple[str, ...] = ()


def table_name_for(labels: tuple[str, ...] | list[str]) -> str:
    """The table that holds nodes with exactly *labels*."""
    return LABEL_SEPARATOR.join(sorted(labels))


def quote(name: str) -> str:
    """*name* as a LadybugDB identifier."""
    if _PLAIN_NAME.fullmatch(name) and name.upper() not in _RESERVED:
        return name
    return "`" + name.replace("`", "") + "`"


def _unquote(name: str) -> str:
    return name[1:-1] if name.startswith("`") and name.endswith("`") else name


# ── rule 1: whole-query rewrites of CALL subqueries ───────────────────────────


def _fingerprint(query: str) -> str:
    return "".join(t.text if t.kind != "ws" else " " for t in _tokenize(query)).strip()


def _fingerprint_ws(query: str) -> str:
    return re.sub(r"\s+", " ", _fingerprint(query))


# The Neo4j queries of :mod:`scope.query_builders.ui` that use CALL subqueries, and an equivalent for
# each. Every subquery aggregates without grouping keys, so it returns exactly one row per outer row:
# it is flattened into OPTIONAL MATCH (a MATCH that finds nothing must still leave the outer row) and a
# WITH that keeps the outer columns. The replacements are themselves valid Neo4j, to compare both.
_APPLICATIONS_QUERY = """
        MATCH (s:Session)-[]-(ma:MAS)
        WHERE ma.id IS NOT NULL
            AND ma.id <> ''
            AND ($start_epoch IS NULL OR toFloat(s.startTime) >= $start_epoch)
            AND ($end_epoch IS NULL OR toFloat(s.startTime) <= $end_epoch)
        WITH
            ma.id AS application_id,
            collect(DISTINCT s.sessionId) AS raw_session_ids,
            min(toFloat(s.startTime)) AS min_start
        WITH
            application_id,
            [sid IN raw_session_ids WHERE sid IS NOT NULL AND sid <> ''] AS session_ids,
            min_start
        WHERE size(session_ids) > 0
        ORDER BY min_start DESC
        SKIP $offset
        LIMIT $limit
        CALL {
            WITH session_ids
            MATCH (lc:LLMCall)
            WHERE lc.sessionId IN session_ids
            OPTIONAL MATCH (lc)-[:executesLLM]->(llmNode:LLM)
            RETURN coalesce(
                    sum(coalesce(toFloat(lc.promptTokenCount), 0.0)
                            + coalesce(toFloat(lc.completionTokenCount), 0.0)),
                    0.0
            ) AS total_tokens,
            [
                llm IN collect(DISTINCT llmNode.name)
                WHERE llm IS NOT NULL AND toString(llm) <> ''
                | toString(llm)
            ] AS llms
        }
        CALL {
            WITH session_ids
            MATCH (ac:AgentCall)
            WHERE ac.sessionId IN session_ids
            OPTIONAL MATCH (ac)-[:executesAgent]->(agentNode:Agent)
            RETURN [
                agent IN collect(DISTINCT agentNode.name)
                WHERE agent IS NOT NULL AND toString(agent) <> ''
                | toString(agent)
            ] AS agents
        }
        CALL {
            WITH session_ids
            MATCH (mr:MetricResult)-[:measures]->(sm:Session),
                  (mr)-[:ofMetricType]->(m:Metric)
            WHERE sm.sessionId IN session_ids
                AND m.name IN $metric_names
            RETURN collect({
                sid: sm.sessionId,
                metric_name: m.name,
                metric_result: mr.result
            }) AS metric_rows
        }
        RETURN
            application_id,
            session_ids,
            min_start,
            total_tokens,
            agents,
            llms,
            metric_rows
"""

_APPLICATIONS_REWRITE = """
        MATCH (s:Session)-[]-(ma:MAS)
        WHERE ma.id IS NOT NULL
            AND ma.id <> ''
            AND ($start_epoch IS NULL OR toFloat(s.startTime) >= $start_epoch)
            AND ($end_epoch IS NULL OR toFloat(s.startTime) <= $end_epoch)
        WITH
            ma.id AS application_id,
            collect(DISTINCT s.sessionId) AS raw_session_ids,
            min(toFloat(s.startTime)) AS min_start
        WITH
            application_id,
            [sid IN raw_session_ids WHERE sid IS NOT NULL AND sid <> ''] AS session_ids,
            min_start
        WHERE size(session_ids) > 0
        ORDER BY min_start DESC
        SKIP $offset
        LIMIT $limit
        OPTIONAL MATCH (lc:LLMCall)
            WHERE lc.sessionId IN session_ids
        OPTIONAL MATCH (lc)-[:executesLLM]->(llmNode:LLM)
        WITH
            application_id,
            session_ids,
            min_start,
            coalesce(
                sum(coalesce(toFloat(lc.promptTokenCount), 0.0)
                        + coalesce(toFloat(lc.completionTokenCount), 0.0)),
                0.0
            ) AS total_tokens,
            [
                llm IN collect(DISTINCT llmNode.name)
                WHERE llm IS NOT NULL AND toString(llm) <> ''
                | toString(llm)
            ] AS llms
        OPTIONAL MATCH (ac:AgentCall)
            WHERE ac.sessionId IN session_ids
        OPTIONAL MATCH (ac)-[:executesAgent]->(agentNode:Agent)
        WITH
            application_id,
            session_ids,
            min_start,
            total_tokens,
            llms,
            [
                agent IN collect(DISTINCT agentNode.name)
                WHERE agent IS NOT NULL AND toString(agent) <> ''
                | toString(agent)
            ] AS agents
        OPTIONAL MATCH (mr:MetricResult)-[:measures]->(sm:Session),
              (mr)-[:ofMetricType]->(m:Metric)
            WHERE sm.sessionId IN session_ids
                AND m.name IN $metric_names
        WITH
            application_id,
            session_ids,
            min_start,
            total_tokens,
            llms,
            agents,
            collect(CASE WHEN mr IS NULL THEN NULL ELSE {
                sid: sm.sessionId,
                metric_name: m.name,
                metric_result: mr.result
            } END) AS metric_rows
        RETURN
            application_id,
            session_ids,
            min_start,
            total_tokens,
            agents,
            llms,
            metric_rows
        ORDER BY min_start DESC
"""

_SESSION_COGNITION_PROTOCOLS_QUERY = """
    OPTIONAL MATCH (s:Session {sessionId: $session_id})
    CALL (s) {
        OPTIONAL MATCH (r:CognitionProtocolReport)-[:reportsOn]->(s)
        RETURN [x IN collect(DISTINCT properties(r)) WHERE x IS NOT NULL] AS cognitionProtocolReports
    }
    CALL (s) {
        OPTIONAL MATCH (p:CognitionProtocolExecutionReport)-[:reportsOn]->(s)
        CALL (p) {
            OPTIONAL MATCH (m:MetricResult)-[:measures]->(p)
            OPTIONAL MATCH (m)-[:ofMetricType]->(d:Metric)
            RETURN [x IN collect(DISTINCT CASE WHEN m IS NULL THEN NULL ELSE {
                name: coalesce(d.name, m.name),
                result: m.result,
                reasoning: m.reasoning,
                timestamp: m.timestamp,
                provider: d.metricProvider,
                unit: d.unit
            } END) WHERE x IS NOT NULL] AS metrics
        }
        RETURN [x IN collect(CASE WHEN p IS NULL THEN NULL ELSE {
            report: properties(p),
            metrics: metrics
        } END) WHERE x IS NOT NULL] AS executionReports
    }
    RETURN s IS NOT NULL AS found, cognitionProtocolReports, executionReports
"""

_SESSION_COGNITION_PROTOCOLS_REWRITE = """
    OPTIONAL MATCH (s:Session {sessionId: $session_id})
    OPTIONAL MATCH (r:CognitionProtocolReport)-[:reportsOn]->(s)
    WITH s, [x IN collect(DISTINCT properties(r)) WHERE x IS NOT NULL] AS cognitionProtocolReports
    OPTIONAL MATCH (p:CognitionProtocolExecutionReport)-[:reportsOn]->(s)
    OPTIONAL MATCH (m:MetricResult)-[:measures]->(p)
    OPTIONAL MATCH (m)-[:ofMetricType]->(d:Metric)
    WITH s, cognitionProtocolReports, p,
        [x IN collect(DISTINCT CASE WHEN m IS NULL THEN NULL ELSE {
            name: coalesce(d.name, m.name),
            result: m.result,
            reasoning: m.reasoning,
            timestamp: m.timestamp,
            provider: d.metricProvider,
            unit: d.unit
        } END) WHERE x IS NOT NULL] AS metrics
    WITH s, cognitionProtocolReports,
        [x IN collect(CASE WHEN p IS NULL THEN NULL ELSE {
            report: properties(p),
            metrics: metrics
        } END) WHERE x IS NOT NULL] AS executionReports
    RETURN s IS NOT NULL AS found, cognitionProtocolReports, executionReports
"""

_REWRITES = {
    _fingerprint_ws(_APPLICATIONS_QUERY): _APPLICATIONS_REWRITE,
    _fingerprint_ws(
        _SESSION_COGNITION_PROTOCOLS_QUERY
    ): _SESSION_COGNITION_PROTOCOLS_REWRITE,
}


def _apply_rewrites(query: str) -> str:
    rewritten = _REWRITES.get(_fingerprint_ws(query))
    if rewritten is not None:
        return rewritten
    tokens = _tokenize(query)
    for i in range(len(tokens)):
        if _keyword(tokens, i) == "CALL":
            after = _significant(tokens, i + 1)
            if after is not None and tokens[after].text in ("{", "("):
                raise LadybugTranslationError(
                    "LadybugDB has no CALL subqueries; add an equivalent query to "
                    "scope.connectors.ladybug_cypher._REWRITES"
                )
    return query


# ── rule 3: WITH … ORDER BY → WITH … ORDER BY … SKIP 0 ────────────────────────

_CLAUSE_STARTS = {
    "CALL",
    "CREATE",
    "DELETE",
    "DETACH",
    "MATCH",
    "MERGE",
    "OPTIONAL",
    "RETURN",
}
_CLAUSE_STARTS |= {"SET", "UNION", "UNWIND", "WITH", "WHERE"}


def _rewrite_with_order_skip(query: str) -> str:
    tokens = _tokenize(query)
    clause: dict[int, str] = {}
    inserts: dict[int, str] = {}
    pending: dict[int, bool] = {}  # depth -> a WITH … ORDER BY awaits its SKIP/LIMIT
    for i, token in enumerate(tokens):
        if (
            token.kind == "op"
            and token.text in ("}", ")", "]")
            and pending.pop(token.depth + 1, False)
        ):
            inserts[i] = " SKIP 0 "
        word = _keyword(tokens, i)
        if not word:
            continue
        depth = token.depth
        if word in ("SKIP", "LIMIT"):
            pending.pop(depth, None)
        elif word == "ORDER":
            if clause.get(depth) == "WITH":
                pending[depth] = True
        elif word in _CLAUSE_STARTS:
            if pending.pop(depth, False):
                inserts[i] = "SKIP 0 "
            if word != "WHERE":
                clause[depth] = word
    out = [inserts.get(i, "") + t.text for i, t in enumerate(tokens)]
    if pending.get(0):
        out.append(" SKIP 0")
    return "".join(out)


# ── rule 4: list comprehensions ───────────────────────────────────────────────


def _is_comprehension(tokens: list[_Token], i: int) -> bool:
    var = _significant(tokens, i + 1)
    if var is None or tokens[var].kind != "name":
        return False
    kw = _significant(tokens, var + 1)
    return kw is not None and tokens[kw].text.upper() == "IN"


def _guard_empty(source: str, call: str) -> str:
    # LadybugDB 0.24 can return the previous row's result when a lambda function gets an empty list
    # from an aggregate, so an empty list never reaches it.
    return f"(CASE WHEN size({source}) = 0 THEN [] ELSE {call} END)"


def _rewrite_comprehensions(query: str) -> str:
    tokens = _tokenize(query)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.text == "[" and _is_comprehension(tokens, i):
            end = _matching(tokens, i)
            var_i = _significant(tokens, i + 1)
            in_i = _significant(tokens, var_i + 1)
            inner_depth = token.depth + 1
            where_i = pipe_i = None
            for j in range(in_i + 1, end):
                t = tokens[j]
                if t.depth != inner_depth:
                    continue
                if (
                    where_i is None
                    and pipe_i is None
                    and t.kind == "name"
                    and t.text.upper() == "WHERE"
                ):
                    where_i = j
                elif t.text == "|":
                    pipe_i = j
                    break
            var = tokens[var_i].text
            source_end = where_i or pipe_i or end
            expr = _rewrite_comprehensions(
                _render(tokens[in_i + 1 : source_end]).strip()
            )
            if where_i is not None:
                cond = _render(tokens[where_i + 1 : pipe_i or end]).strip()
                expr = _guard_empty(
                    expr,
                    f"list_filter({expr}, {var} -> {_rewrite_comprehensions(cond)})",
                )
            if pipe_i is not None:
                proj = _render(tokens[pipe_i + 1 : end]).strip()
                expr = _guard_empty(
                    expr,
                    f"list_transform({expr}, {var} -> {_rewrite_comprehensions(proj)})",
                )
            out.append(expr)
            i = end + 1
            continue
        out.append(token.text)
        i += 1
    return "".join(out)


# ── rule 5: 1-based subscripts ────────────────────────────────────────────────


def _is_operand_end(tokens: list[_Token], i: int | None) -> bool:
    if i is None:
        return False
    token = tokens[i]
    if token.kind in ("param",):
        return True
    if token.kind == "name":
        return token.text.upper() not in _NON_OPERAND_WORDS
    return token.text in (")", "]")


def _rewrite_subscripts(query: str) -> str:
    tokens = _tokenize(query)
    out: list[str] = []
    for i, token in enumerate(tokens):
        out.append(token.text)
        if token.text != "[" or not _is_operand_end(
            tokens, _significant(tokens, i - 1, -1)
        ):
            continue
        end = _matching(tokens, i)
        inner = tokens[i + 1 : end]
        if any(t.text == ".." and t.depth == token.depth + 1 for t in inner):
            continue  # a slice
        first = _significant(tokens, i + 1)
        if first is not None and tokens[first].text == "-":
            continue  # a negative index counts from the end in both dialects
        # The closing bracket gets the offset (tokens are emitted one by one).
        tokens[end] = _Token(tokens[end].kind, ") + 1]", tokens[end].depth)
        out.append("(")
    return "".join(out)


# ── rule 6: functions ─────────────────────────────────────────────────────────


def _call_argument(tokens: list[_Token], open_i: int) -> tuple[str, int]:
    close_i = _matching(tokens, open_i)
    return _render(tokens[open_i + 1 : close_i]).strip(), close_i


def _rewrite_functions(query: str) -> str:
    tokens = _tokenize(query)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        open_i = _significant(tokens, i + 1)
        before = _significant(tokens, i - 1, -1)
        is_call = (
            token.kind == "name"
            and open_i is not None
            and tokens[open_i].text == "("
            and (before is None or tokens[before].text != ".")
        )
        if not is_call:
            out.append(token.text)
            i += 1
            continue
        name = token.text.upper()
        if name in ("HEAD", "LAST", "PROPERTIES", "ELEMENTID", "LABELS"):
            arg, close_i = _call_argument(tokens, open_i)
            arg = _rewrite_functions(arg)
            simple = _PLAIN_NAME.fullmatch(arg) is not None
            if name == "HEAD":
                out.append(
                    f"(CASE WHEN size({arg}) = 0 THEN NULL ELSE list_extract({arg}, 1) END)"
                )
            elif name == "LAST":
                out.append(
                    f"(CASE WHEN size({arg}) = 0 THEN NULL ELSE list_extract({arg}, size({arg})) END)"
                )
            elif name == "LABELS":
                out.append(f"string_split(label({arg}), '{LABEL_SEPARATOR}')")
            elif simple:
                out.append(
                    f"{arg}.{PROPS_COLUMN if name == 'PROPERTIES' else EID_COLUMN}"
                )
            else:
                raise LadybugTranslationError(
                    f"{token.text}() needs a variable argument, got {arg!r}"
                )
            i = close_i + 1
            continue
        out.append(_RENAMED_FUNCTIONS.get(name, token.text))
        i += 1
    return "".join(out)


# ── rules 7, 8 and 9: patterns, properties, reserved names, null parameters ───


@dataclass
class _PatternScan:
    node_vars: set[str] = field(default_factory=set)
    rel_vars: set[str] = field(default_factory=set)
    missing_labels: list[tuple[str, ...]] = field(default_factory=list)
    missing_rel_types: list[str] = field(default_factory=list)


def _is_node_pattern(tokens: list[_Token], i: int) -> bool:
    """Whether the ``(`` at *i* opens a node pattern rather than a call or a parenthesised expression."""
    before = _significant(tokens, i - 1, -1)
    if before is not None and tokens[before].kind == "name":
        if tokens[before].text.upper() not in _NON_OPERAND_WORDS:
            return False  # a function call
    first = _significant(tokens, i + 1)
    if first is None:
        return False
    if tokens[first].text in (":", "{"):
        return True
    if tokens[first].text == ")":
        after = (
            first  # ``()``: an anonymous node, a pattern only next to an arrow or dash
        )
    elif (
        tokens[first].kind != "name" or tokens[first].text.upper() in _NON_OPERAND_WORDS
    ):
        return False
    else:
        after = _significant(tokens, first + 1)
        if after is None:
            return False
        if tokens[after].text in (":", "{"):
            return True
        if tokens[after].text != ")":
            return False
    # ``(x)``: a pattern when an arrow or dash touches it, or a MATCH introduced it.
    close_after = _significant(tokens, after + 1)
    neighbours = {
        tokens[before].text if before is not None else "",
        tokens[close_after].text if close_after is not None else "",
    }
    if neighbours & {"-", "->", "<-", ","}:
        return True
    return before is not None and tokens[before].text.upper() in (
        "MATCH",
        "MERGE",
        "CREATE",
    )


def _is_rel_pattern(tokens: list[_Token], i: int) -> bool:
    before = _significant(tokens, i - 1, -1)
    return before is not None and tokens[before].text in ("-", "<-")


def _label_run(
    tokens: list[_Token], start: int, end: int
) -> tuple[list[str], int, int] | None:
    """The ``:A:B`` labels in ``tokens[start:end]``: (labels, first ``:`` index, index after the last)."""
    colon = _significant(tokens, start)
    if colon is None or colon >= end or tokens[colon].text != ":":
        return None
    labels: list[str] = []
    last = colon
    j: int | None = colon
    while j is not None and j < end and tokens[j].text in (":", "|"):
        name_i = _significant(tokens, j + 1)
        if name_i is None or tokens[name_i].kind != "name":
            break
        labels.append(_unquote(tokens[name_i].text))
        j = _significant(tokens, name_i + 1)
        last = name_i
    if not labels:
        return None
    return labels, colon, last + 1


def _typed_null(tokens: list[_Token], owner: int, prop: int) -> str:
    """``NULL`` for a property no table has; typed when it is the whole argument of an aggregate.

    LadybugDB cannot aggregate an untyped ``NULL`` (``collect(NULL)`` fails); elsewhere a bare
    ``NULL`` takes the type its context needs.
    """
    before = _significant(tokens, owner - 1, -1)
    after = _significant(tokens, prop + 1)
    if before is not None and tokens[before].text.upper() == "DISTINCT":
        before = _significant(tokens, before - 1, -1)
    if (
        before is None
        or after is None
        or tokens[before].text != "("
        or tokens[after].text != ")"
    ):
        return "NULL"
    function = _significant(tokens, before - 1, -1)
    name = tokens[function].text.upper() if function is not None else ""
    if name in ("SUM", "AVG", "STDEV", "STDEVP", "PERCENTILECONT", "PERCENTILEDISC"):
        return "CAST(NULL AS DOUBLE)"
    if name in ("COLLECT", "MIN", "MAX", "COUNT"):
        return "CAST(NULL AS STRING)"
    return "NULL"


def _rewrite_patterns(
    query: str, schema: LadybugSchema, null_params: frozenset[str]
) -> Translation:
    tokens = _tokenize(query)
    scan = _PatternScan()
    replace: dict[int, str] = {}  # token index -> replacement text
    drop: set[int] = set()

    for i, token in enumerate(tokens):
        if token.text == "(" and _is_node_pattern(tokens, i):
            end = _matching(tokens, i)
            first = _significant(tokens, i + 1)
            start = first
            if tokens[first].kind == "name":
                scan.node_vars.add(tokens[first].text)
                start = first + 1
            run = _label_run(tokens, start, end)
            if run:
                labels, colon, after = run
                tables = schema.tables_for(tuple(labels))
                if not tables:
                    scan.missing_labels.append(tuple(sorted(set(labels))))
                    tables = [table_name_for(labels)]
                replace[colon] = ":" + ":".join(quote(t) for t in tables)
                drop.update(range(colon + 1, after))
        elif token.text == "[" and _is_rel_pattern(tokens, i):
            end = _matching(tokens, i)
            first = _significant(tokens, i + 1)
            start = first
            if first is not None and first < end and tokens[first].kind == "name":
                scan.rel_vars.add(tokens[first].text)
                start = first + 1
            run = _label_run(tokens, start, end)
            if run:
                for rel_type in run[0]:
                    if rel_type not in schema.rel_tables:
                        scan.missing_rel_types.append(rel_type)

    for i, token in enumerate(tokens):
        if i in replace or i in drop:
            continue
        if token.kind == "param" and token.text[1:] in null_params:
            replace[i] = "NULL"
        elif (
            token.kind == "name"
            and token.text.upper() in _RESERVED
            and not token.text.startswith("`")
        ):
            before = _significant(tokens, i - 1, -1)
            after = _significant(tokens, i + 1)
            is_property = before is not None and tokens[before].text == "."
            is_key = (
                after is not None
                and tokens[after].text == ":"
                and before is not None
                and tokens[before].text in ("{", ",")
                and token.depth > 0
            )
            if is_property or is_key:
                replace[i] = f"`{token.text}`"
        if token.text == "." and token.kind == "op":
            owner = _significant(tokens, i - 1, -1)
            prop = _significant(tokens, i + 1)
            if owner is None or prop is None or tokens[prop].kind != "name":
                continue
            var = tokens[owner].text
            name = _unquote(tokens[prop].text)
            if var in scan.node_vars:
                known = schema.node_columns
            elif var in scan.rel_vars:
                known = schema.rel_columns
            else:
                continue
            if name not in known and name not in INTERNAL_COLUMNS:
                replace[owner] = _typed_null(tokens, owner, prop)
                drop.update(range(owner + 1, prop + 1))

    text = "".join(
        replace.get(i, t.text)
        for i, t in enumerate(tokens)
        if i not in drop or i in replace
    )
    return Translation(
        query=text,
        missing_labels=tuple(dict.fromkeys(scan.missing_labels)),
        missing_rel_types=tuple(dict.fromkeys(scan.missing_rel_types)),
    )


@lru_cache(maxsize=512)
def _translate_text(query: str) -> str:
    query = _apply_rewrites(query)
    query = _rewrite_order_after_where(query)
    query = _rewrite_with_order_skip(query)
    query = _rewrite_subscripts(query)
    query = _rewrite_comprehensions(query)
    return _rewrite_functions(query)


@lru_cache(maxsize=512)
def _translate(
    query: str, schema: LadybugSchema, null_params: frozenset[str]
) -> Translation:
    return _rewrite_patterns(_translate_text(query), schema, null_params)


def translate(
    query: str,
    schema: LadybugSchema,
    null_params: frozenset[str] = frozenset(),
) -> Translation:
    """Translate a Neo4j *query* for a LadybugDB graph with *schema*.

    *null_params* names the parameters whose value is ``None``: they are inlined as ``NULL``.
    """
    return _translate(query, schema, null_params)
