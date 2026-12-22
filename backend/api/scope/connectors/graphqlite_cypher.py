#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Rewrite Neo4j Cypher into an equivalent form that GraphQLite 1.0 parses and evaluates correctly.

The SCOPE client builds its Cypher for Neo4j. GraphQLite runs most of it unchanged, except for these
constructs, which :func:`translate` rewrites:

1. ``CALL (a, b) { ... }`` (variable scope clause) is not parsed. It becomes ``CALL { WITH a, b ... }``.
2. ``WITH ... WHERE ... ORDER BY`` is not parsed. A ``WITH *`` is inserted before ``ORDER BY``.
3. ``OPTIONAL MATCH`` with an inline property map on a node ignores the map when its value is a
   parameter, and fails on a multi-hop path when it is a literal. The map moves to the ``WHERE``.
4. ``OPTIONAL MATCH p1, p2 WHERE c`` ignores ``c``. Patterns that share an end node are merged into
   one path (``(r)-[:a]->(s), (r)-[:b]->(m)`` becomes ``(s)<-[:a]-(r)-[:b]->(m)``).
5. A list comprehension over an aggregate (``RETURN [x IN collect(y) WHERE …] AS l``) inside a
   ``CALL`` subquery fails when the subquery runs for more than one row. The aggregates of such a
   projection are computed in a ``WITH`` first (``WITH collect(y) AS a RETURN [x IN a WHERE …] AS l``).
6. A variable named like an SQL keyword (``to``, ``into``, …) is copied into the SQL unquoted and fails
   to parse. It is renamed (``to`` becomes ``__gqlite_kw_to``).

Every rewrite keeps the query's meaning. A construct the rewriter does not understand is left as it is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|//[^\n]*|/\*.*?\*/)
    |(?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
    |(?P<name>`[^`]*`|[A-Za-z_][A-Za-z0-9_]*)
    |(?P<param>\$[A-Za-z0-9_]+)
    |(?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
    |(?P<op><-|->|<>|<=|>=|=~|\.\.|.)
    """,
    re.S | re.X,
)

_OPEN = {"(": ")", "[": "]", "{": "}"}
_CLOSE = {")", "]", "}"}

# Keywords that start a clause (or a clause part such as WHERE) at the level of a query.
_CLAUSE_KEYWORDS = {
    "CALL",
    "CREATE",
    "DELETE",
    "DETACH",
    "FOREACH",
    "LIMIT",
    "MATCH",
    "MERGE",
    "OPTIONAL",
    "ORDER",
    "REMOVE",
    "RETURN",
    "SET",
    "SKIP",
    "UNION",
    "UNWIND",
    "USE",
    "WHERE",
    "WITH",
}

_GENERATED_VAR_PREFIX = "__gqlite_v"
_GENERATED_AGG_PREFIX = "__gqlite_agg"
_KEYWORD_VAR_PREFIX = "__gqlite_kw_"

# SQL keywords that GraphQLite copies unquoted into its SQL when a variable has that name (found by
# trying every SQLite keyword as a variable name).
_SQL_KEYWORD_VARIABLES = {
    "ADD",
    "AUTOINCREMENT",
    "COLLATE",
    "COMMIT",
    "DEFERRABLE",
    "ESCAPE",
    "INTO",
    "ISNULL",
    "NOTHING",
    "NOTNULL",
    "RETURNING",
    "TO",
    "TRANSACTION",
}

_AGGREGATES = {
    "AVG",
    "COLLECT",
    "COUNT",
    "MAX",
    "MIN",
    "PERCENTILECONT",
    "PERCENTILEDISC",
    "STDEV",
    "STDEVP",
    "SUM",
}

# Words that may appear in an expression without being a variable.
_EXPRESSION_WORDS = {
    "AND",
    "CASE",
    "CONTAINS",
    "DISTINCT",
    "ELSE",
    "END",
    "ENDS",
    "FALSE",
    "IN",
    "IS",
    "NOT",
    "NULL",
    "OR",
    "STARTS",
    "THEN",
    "TRUE",
    "WHEN",
    "WHERE",
    "XOR",
}


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str
    depth: int


def _tokenize(query: str) -> list[_Token]:
    tokens: list[_Token] = []
    depth = 0
    for match in _TOKEN_RE.finditer(query):
        kind = match.lastgroup or "op"
        text = match.group()
        if kind == "op" and text in _CLOSE:
            depth -= 1
        tokens.append(_Token(kind, text, depth))
        if kind == "op" and text in _OPEN:
            depth += 1
    return tokens


def _render(tokens: list[_Token]) -> str:
    return "".join(t.text for t in tokens)


def _significant(tokens: list[_Token], start: int, step: int = 1) -> int | None:
    """Index of the first non-whitespace token from *start* (inclusive) in direction *step*."""
    i = start
    while 0 <= i < len(tokens):
        if tokens[i].kind != "ws":
            return i
        i += step
    return None


def _keyword(tokens: list[_Token], i: int) -> str | None:
    """The clause keyword at *i*, or None (a property ``x.limit`` or a map key ``{limit: 1}`` is not one)."""
    token = tokens[i]
    if token.kind != "name" or token.text.upper() not in _CLAUSE_KEYWORDS:
        return None
    before = _significant(tokens, i - 1, -1)
    after = _significant(tokens, i + 1)
    if before is not None and tokens[before].text == ".":
        return None
    if after is not None and tokens[after].text == ":":
        return None
    word = token.text.upper()
    if word == "ORDER" and (after is None or tokens[after].text.upper() != "BY"):
        return None
    return word


def _matching(tokens: list[_Token], i: int) -> int:
    """Index of the bracket that closes the one opened at *i*."""
    depth = tokens[i].depth
    closer = _OPEN[tokens[i].text]
    for j in range(i + 1, len(tokens)):
        if tokens[j].depth == depth and tokens[j].text == closer:
            return j
    raise ValueError("unbalanced brackets")


# ── rule 1: CALL (vars) { → CALL { WITH vars ──────────────────────────────────


def _rewrite_call_scope(query: str) -> str:
    tokens = _tokenize(query)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if _keyword(tokens, i) == "CALL":
            open_i = _significant(tokens, i + 1)
            if open_i is not None and tokens[open_i].text == "(":
                close_i = _matching(tokens, open_i)
                brace_i = _significant(tokens, close_i + 1)
                if brace_i is not None and tokens[brace_i].text == "{":
                    imported = _render(tokens[open_i + 1 : close_i]).strip()
                    out.append(tokens[i].text + " {")
                    if imported:
                        out.append(f" WITH {imported}")
                    i = brace_i + 1
                    continue
        out.append(tokens[i].text)
        i += 1
    return "".join(out)


# ── rule 2: WITH … WHERE … ORDER BY → WITH … WHERE … WITH * ORDER BY ──────────


def _rewrite_order_after_where(query: str) -> str:
    tokens = _tokenize(query)
    # The clause keywords seen so far at each bracket depth.
    seen: dict[int, list[str]] = {}
    out: list[str] = []
    for i, token in enumerate(tokens):
        if token.kind == "op" and token.text in _OPEN:
            seen.pop(token.depth + 1, None)
        word = _keyword(tokens, i)
        if word:
            history = seen.setdefault(token.depth, [])
            if word == "ORDER" and history[-2:] == ["WITH", "WHERE"]:
                out.append("WITH * ")
                history.append("WITH")
            history.append(word)
        out.append(token.text)
    return "".join(out)


# ── rules 3 and 4: OPTIONAL MATCH property maps and comma-separated patterns ──


@dataclass(frozen=True)
class _Node:
    var: str
    labels: str


@dataclass(frozen=True)
class _Rel:
    inner: str | None  # text between [ and ], None for --, --> and <--
    direction: str  # "right", "left" or "none"

    def render(self) -> str:
        body = f"[{self.inner}]" if self.inner is not None else ""
        if self.direction == "right":
            return f"-{body}->"
        if self.direction == "left":
            return f"<-{body}-"
        return f"-{body}-"

    def reversed(self) -> _Rel:
        flipped = {"right": "left", "left": "right"}.get(self.direction, "none")
        return replace(self, direction=flipped)


class _Unsupported(Exception):
    """The clause uses a construct the rewriter leaves alone."""


def _split_top_level(tokens: list[_Token], separator: str) -> list[list[_Token]]:
    if not tokens:
        return []
    base = min(t.depth for t in tokens)
    parts: list[list[_Token]] = [[]]
    for token in tokens:
        if token.depth == base and token.text == separator:
            parts.append([])
        else:
            parts[-1].append(token)
    return parts


class _VarNames:
    def __init__(self, query: str, prefix: str = _GENERATED_VAR_PREFIX):
        self._query = query
        self._prefix = prefix
        self._next = 0

    def new(self) -> str:
        while f"{self._prefix}{self._next}" in self._query:
            self._next += 1
        name = f"{self._prefix}{self._next}"
        self._next += 1
        return name


def _parse_node(tokens: list[_Token], names: _VarNames, conditions: list[str]) -> _Node:
    """Parse the inside of ``( … )``; move a property map into *conditions*."""
    if not tokens:
        return _Node(var="", labels="")
    map_start = next(
        (
            k
            for k, t in enumerate(tokens)
            if t.text == "{" and t.depth == tokens[0].depth
        ),
        None,
    )
    head = tokens[:map_start] if map_start is not None else tokens
    head_text = _render(head).strip()
    var_match = re.match(r"(`[^`]*`|[A-Za-z_][A-Za-z0-9_]*)?\s*(.*)", head_text, re.S)
    var = (var_match.group(1) or "") if var_match else ""
    labels = (var_match.group(2) or "").strip() if var_match else ""
    if labels and not labels.startswith(":"):
        raise _Unsupported(f"node pattern {head_text!r}")
    if map_start is not None:
        map_end = _matching(tokens, map_start)
        if _render(tokens[map_end + 1 :]).strip():
            raise _Unsupported("text after a node property map")
        var = var or names.new()
        for entry in _split_top_level(tokens[map_start + 1 : map_end], ","):
            key_value = _split_top_level(entry, ":")
            if len(key_value) < 2:
                raise _Unsupported("property map entry without a key")
            key = _render(key_value[0]).strip()
            value = _render(entry[len(key_value[0]) + 1 :]).strip()
            conditions.append(f"{var}.{key} = {value}")
    return _Node(var=var, labels=labels)


def _parse_rel(tokens: list[_Token]) -> _Rel:
    """Parse the tokens between two nodes: ``-[…]->``, ``<-[…]-``, ``-[…]-``, ``-->``, ``<--`` or ``--``."""
    sig = [k for k, t in enumerate(tokens) if t.kind != "ws"]
    inner: str | None = None
    bracket = next((k for k in sig if tokens[k].text == "["), None)
    if bracket is not None:
        end = _matching(tokens, bracket)
        inner = _render(tokens[bracket + 1 : end])
        if "{" in inner:
            raise _Unsupported("relationship property map")
        middle = [tokens[k].text for k in sig if k < bracket or k > end]
    else:
        middle = [tokens[k].text for k in sig]
    shape = "".join(middle)
    if shape == "-->":
        return _Rel(inner, "right")
    if shape == "<--":
        return _Rel(inner, "left")
    if shape == "--":
        return _Rel(inner, "none")
    raise _Unsupported(f"relationship {_render(tokens).strip()!r}")


def _parse_chain(
    tokens: list[_Token], names: _VarNames, conditions: list[str]
) -> list[_Node | _Rel]:
    base = min(t.depth for t in tokens)
    if any(t.depth == base and t.text == "=" for t in tokens):
        raise _Unsupported("named path")
    chain: list[_Node | _Rel] = []
    i = 0
    rel_start = 0
    while i < len(tokens):
        token = tokens[i]
        if token.depth == base and token.text == "(":
            end = _matching(tokens, i)
            if chain:
                chain.append(_parse_rel(tokens[rel_start:i]))
            elif _render(tokens[:i]).strip():
                raise _Unsupported("text before the first node")
            chain.append(_parse_node(tokens[i + 1 : end], names, conditions))
            i = end + 1
            rel_start = i
            continue
        i += 1
    if not chain or _render(tokens[rel_start:]).strip():
        raise _Unsupported("pattern does not end with a node")
    return chain


def _reverse(chain: list[_Node | _Rel]) -> list[_Node | _Rel]:
    return [el.reversed() if isinstance(el, _Rel) else el for el in reversed(chain)]


def _merge_node(a: _Node, b: _Node) -> _Node:
    if not a.labels or a.labels == b.labels:
        return replace(a, labels=b.labels)
    if not b.labels:
        return a
    return replace(a, labels=a.labels + b.labels)


def _join(a: list[_Node | _Rel], b: list[_Node | _Rel]) -> list[_Node | _Rel] | None:
    """Join two chains that share an end node into one, or return None."""

    def var(el: _Node | _Rel) -> str:
        return el.var if isinstance(el, _Node) else ""

    for left, right in ((a, b), (a, _reverse(b)), (_reverse(a), b), (b, a)):
        shared = var(left[-1])
        if shared and shared == var(right[0]):
            node = _merge_node(left[-1], right[0])  # type: ignore[arg-type]
            return [*left[:-1], node, *right[1:]]
    return None


def _render_chain(chain: list[_Node | _Rel]) -> str:
    return "".join(
        el.render() if isinstance(el, _Rel) else f"({el.var}{el.labels})"
        for el in chain
    )


def _rewrite_optional_match(
    pattern: list[_Token], where: list[_Token] | None, names: _VarNames
) -> str | None:
    """The new text for ``<pattern> [WHERE <cond>]``, or None to leave the clause as it is."""
    conditions: list[str] = []
    chains = [
        _parse_chain(part, names, conditions) for part in _split_top_level(pattern, ",")
    ]
    has_where = where is not None or bool(conditions)
    if not conditions and (len(chains) == 1 or not has_where):
        return None
    merged = chains[0]
    rest = chains[1:]
    while rest:
        for k, other in enumerate(rest):
            joined = _join(merged, other)
            if joined is not None:
                merged = joined
                del rest[k]
                break
        else:
            raise _Unsupported("patterns that share no end node")
    if where is not None:
        conditions.append(f"({_render(where).strip()})")
    return f" {_render_chain(merged)} WHERE {' AND '.join(conditions)} "


def _rewrite_optional_matches(query: str) -> str:
    tokens = _tokenize(query)
    names = _VarNames(query)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if _keyword(tokens, i) == "OPTIONAL":
            match_i = _significant(tokens, i + 1)
            if match_i is not None and tokens[match_i].text.upper() == "MATCH":
                depth = tokens[i].depth
                pattern_end = _clause_end(tokens, match_i + 1, depth)
                where = None
                end = pattern_end
                if (
                    pattern_end < len(tokens)
                    and _keyword(tokens, pattern_end) == "WHERE"
                ):
                    end = _clause_end(tokens, pattern_end + 1, depth)
                    where = tokens[pattern_end + 1 : end]
                try:
                    new_text = _rewrite_optional_match(
                        tokens[match_i + 1 : pattern_end], where, names
                    )
                except (_Unsupported, ValueError):
                    new_text = None
                if new_text is not None:
                    out.append(f"{tokens[i].text} {tokens[match_i].text}{new_text}")
                    i = end
                    continue
        out.append(tokens[i].text)
        i += 1
    return "".join(out)


def _clause_end(tokens: list[_Token], start: int, depth: int) -> int:
    """Index of the next clause keyword at *depth*, of the bracket closing *depth*, or the end."""
    for j in range(start, len(tokens)):
        if tokens[j].depth < depth:
            return j
        if tokens[j].depth == depth and _keyword(tokens, j):
            return j
    return len(tokens)


# ── rule 5: aggregates under a list comprehension ────────────────────────────


def _is_call(tokens: list[_Token], i: int, names: set[str]) -> bool:
    if tokens[i].kind != "name" or tokens[i].text.upper() not in names:
        return False
    after = _significant(tokens, i + 1)
    return after is not None and tokens[after].text == "("


def _has_aggregate_comprehension(item: list[_Token]) -> bool:
    """Whether *item* contains ``[v IN <aggregate>(…) …``."""
    for i, token in enumerate(item):
        if token.text != "[":
            continue
        var_i = _significant(item, i + 1)
        in_i = _significant(item, var_i + 1) if var_i is not None else None
        src_i = _significant(item, in_i + 1) if in_i is not None else None
        if (
            src_i is not None
            and item[var_i].kind == "name"
            and item[in_i].text.upper() == "IN"
            and _is_call(item, src_i, _AGGREGATES)
        ):
            return True
    return False


def _split_alias(item: list[_Token]) -> tuple[list[_Token], str | None]:
    """Split ``<expr> AS <alias>`` into its expression tokens and alias."""
    sig = [k for k, t in enumerate(item) if t.kind != "ws"]
    base = item[sig[0]].depth if sig else 0
    if (
        len(sig) >= 3
        and item[sig[-2]].text.upper() == "AS"
        and item[sig[-2]].depth == base
        and item[sig[-1]].kind == "name"
    ):
        return item[: sig[-2]], item[sig[-1]].text
    return item, None


def _hoist_aggregates(expr: list[_Token], names: _VarNames, hoisted: list[str]) -> str:
    """Replace every aggregate call in *expr* by a new variable; return the new expression text."""
    out: list[str] = []
    i = 0
    while i < len(expr):
        if _is_call(expr, i, _AGGREGATES):
            end = _matching(expr, _significant(expr, i + 1))  # type: ignore[arg-type]
            var = names.new()
            hoisted.append(f"{_render(expr[i : end + 1]).strip()} AS {var}")
            out.append(var)
            i = end + 1
            continue
        out.append(expr[i].text)
        i += 1
    return "".join(out)


def _free_names(expr: str) -> set[str]:
    """Names in *expr* that may be variables (not functions, properties, map keys or keywords)."""
    tokens = _tokenize(expr)
    bound = {
        tokens[v].text
        for k, t in enumerate(tokens)
        if t.text == "["
        and (v := _significant(tokens, k + 1)) is not None
        and (n := _significant(tokens, v + 1)) is not None
        and tokens[n].text.upper() == "IN"
    }
    free: set[str] = set()
    for i, token in enumerate(tokens):
        if token.kind != "name" or token.text.upper() in _EXPRESSION_WORDS:
            continue
        before = _significant(tokens, i - 1, -1)
        after = _significant(tokens, i + 1)
        if before is not None and tokens[before].text == ".":
            continue
        if after is not None and tokens[after].text in ("(", ":"):
            continue
        if token.text not in bound:
            free.add(token.text)
    return free


def _rewrite_projection(items: list[list[_Token]], names: _VarNames) -> tuple[str, str]:
    """Return the items of the hoisting ``WITH`` and of the projection that follows it."""
    with_items: list[str] = []
    hoisted: list[str] = []
    projected: list[str] = []
    for item in items:
        expr, alias = _split_alias(item)
        text = _render(expr).strip()
        if text == "*":
            raise _Unsupported("projection of *")
        if not any(_is_call(expr, k, _AGGREGATES) for k in range(len(expr))):
            if alias is None:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
                    raise _Unsupported("unnamed grouping key")
                alias = text
            with_items.append(text if text == alias else f"{text} AS {alias}")
            projected.append(alias)
            continue
        if alias is None:
            raise _Unsupported("unnamed aggregate")
        start = len(hoisted)
        new_expr = _hoist_aggregates(expr, names, hoisted)
        generated = {h.rsplit(" AS ", 1)[1] for h in hoisted[start:]}
        if _free_names(new_expr) - generated:
            raise _Unsupported("aggregate mixed with a variable")
        projected.append(f"{new_expr} AS {alias}")
    return ", ".join(with_items + hoisted), ", ".join(projected)


def _rewrite_aggregate_comprehensions(query: str) -> str:
    tokens = _tokenize(query)
    names = _VarNames(query, _GENERATED_AGG_PREFIX)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        word = _keyword(tokens, i)
        if word in ("RETURN", "WITH"):
            depth = tokens[i].depth
            start = _significant(tokens, i + 1)
            distinct = ""
            if start is not None and tokens[start].text.upper() == "DISTINCT":
                distinct = "DISTINCT "
                start += 1
            end = _clause_end(tokens, start or i + 1, depth)
            items = _split_top_level(tokens[start:end], ",") if start else []
            if items and any(_has_aggregate_comprehension(item) for item in items):
                try:
                    with_items, projected = _rewrite_projection(items, names)
                except (_Unsupported, ValueError):
                    pass
                else:
                    out.append(
                        f"WITH {with_items} {tokens[i].text} {distinct}{projected} "
                    )
                    i = end
                    continue
        out.append(tokens[i].text)
        i += 1
    return "".join(out)


# ── rule 6: variables named like SQL keywords ────────────────────────────────


def _rewrite_keyword_variables(query: str) -> str:
    tokens = _tokenize(query)
    enclosing: list[str] = []
    renamed: list[int] = []
    for i, token in enumerate(tokens):
        if token.kind == "op" and token.text in _OPEN:
            enclosing.append(token.text)
        elif token.kind == "op" and token.text in _CLOSE and enclosing:
            enclosing.pop()
        if token.kind != "name" or token.text.upper() not in _SQL_KEYWORD_VARIABLES:
            continue
        before = _significant(tokens, i - 1, -1)
        after = _significant(tokens, i + 1)
        prev = tokens[before].text.upper() if before is not None else ""
        nxt = tokens[after].text if after is not None else ""
        inside = enclosing[-1] if enclosing else ""
        if prev == "AS":
            # An alias would rename an output column, and GraphQLite cannot run it anyway.
            return query
        if prev == "." or nxt == "(":
            continue  # a property or a function
        if prev in (":", "|") and inside in ("(", "["):
            continue  # a label or a relationship type
        if nxt == ":" and inside == "{":
            continue  # a map key
        renamed.append(i)
    if not renamed:
        return query
    chosen = set(renamed)
    return "".join(
        f"{_KEYWORD_VAR_PREFIX}{t.text.lower()}" if i in chosen else t.text
        for i, t in enumerate(tokens)
    )


@lru_cache(maxsize=512)
def translate(query: str) -> str:
    """Return *query* rewritten for GraphQLite (see the module docstring)."""
    query = _rewrite_keyword_variables(query)
    query = _rewrite_call_scope(query)
    query = _rewrite_order_after_where(query)
    query = _rewrite_optional_matches(query)
    return _rewrite_aggregate_comprehensions(query)
