#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Remember what the model answered, so that a session extracted again pays only for what is new.

A session that gets spans after it was processed is extracted again, whole: the extractor reads every call of the
session and asks the model about each. Most of those requests are the ones it already made, word for word, and the
answers it got are still good. ``ReplyCache`` keeps them on disk, keyed by the request (and by the model that answered),
and ``CachedChatClient`` serves a request from it before it goes to the model. The extraction itself is unchanged: it
still builds the whole symbolic state of the session, from the same answers for the nodes that were already extracted
and from new ones for the nodes that were not. The ids of the claims and facts stay the same for the first, which
is what keeps the relations and the failure reports between them stable.

Only usable answers are kept (a reply that did not parse is asked again), and a hit costs nothing: its usage is zero.

The cache is bounded, so that it does not grow with the life of the daemon:

* every entry is tagged with the session that last used it, and once an extraction succeeds the entries of that
  session it did not use are dropped (a prompt that changed because the session grew leaves its old answer behind);
* the entries of a session that leaves the graph are dropped with it (``forget``);
* entries not used for ``max_age_days`` are dropped, and, when the file holds more than ``max_bytes``, the least recently
  used ones go first. Both are applied every time an extraction ends, not only when the cache is opened.

Nothing is held in memory but the keys one extraction used: the answers stay in the file and are read one at a time.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_MAX_AGE_DAYS = 30.0  # entries not used for this long are dropped
DEFAULT_MAX_BYTES = 256 * 1024 * 1024  # the answers the file may hold, least recently used dropped first
_CHUNK = 500  # keys per SQL statement (SQLite limits the number of variables of one)
_COLUMNS = {"key", "value", "size", "used", "session"}


class ReplyCache:
    """A table of replies in an SQLite file. Every operation opens its own connection, so threads can share it."""

    def __init__(self, path: Path, max_age_days: float | None = None, max_bytes: int | None = None):
        self.path = Path(path)
        self.max_age_days = max_age_days if max_age_days is not None else DEFAULT_MAX_AGE_DAYS
        self.max_bytes = max_bytes if max_bytes is not None else DEFAULT_MAX_BYTES
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(replies)")}
            if columns and columns != _COLUMNS:  # an older layout: it is only a cache, start again
                db.execute("DROP TABLE replies")
                columns = set()
            if not columns:
                db.execute(
                    "PRAGMA auto_vacuum = INCREMENTAL"
                )  # takes effect on a new file: freed pages can be given back
                db.execute(
                    "CREATE TABLE replies (key TEXT PRIMARY KEY, value TEXT NOT NULL, size INTEGER NOT NULL, "
                    "used REAL NOT NULL, session TEXT)"
                )
                db.execute("CREATE INDEX replies_session ON replies (session)")
                db.execute("CREATE INDEX replies_used ON replies (used)")
        self.prune()

    @contextlib.contextmanager
    def _connect(self):
        """A connection that commits when the block ends well and is closed either way."""
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, key: str) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT value FROM replies WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key: str, value: str, session: str | None = None) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO replies (key, value, size, used, session) VALUES (?, ?, ?, ?, ?)",
                (key, value, len(value.encode("utf-8")), time.time(), session),
            )

    def finish(self, session: str, used: Iterable[str]) -> int:
        """An extraction of ``session`` succeeded having used ``used``: keep those for it, drop its other entries.

        Returns the number of entries dropped from the session. Not called for an extraction that failed: the keys
        it used are only the ones it reached, and the rest are still good.
        """
        keys = list(used)
        now = time.time()
        with self._connect() as db:
            for start in range(0, len(keys), _CHUNK):
                chunk = keys[start : start + _CHUNK]
                db.execute(
                    f"UPDATE replies SET used = ?, session = ? WHERE key IN ({','.join('?' * len(chunk))})",
                    (now, session, *chunk),
                )
            db.execute("CREATE TEMP TABLE IF NOT EXISTS keep (key TEXT PRIMARY KEY)")
            db.execute("DELETE FROM keep")
            db.executemany("INSERT OR IGNORE INTO keep (key) VALUES (?)", ((k,) for k in keys))
            dropped = db.execute(
                "DELETE FROM replies WHERE session = ? AND key NOT IN (SELECT key FROM keep)", (session,)
            ).rowcount
            db.execute("DROP TABLE keep")
        self.prune()
        return dropped

    def forget(self, sessions: Iterable[str]) -> int:
        """Drop the entries last used by ``sessions`` (they left the graph)."""
        ids = list(sessions)
        dropped = 0
        with self._connect() as db:
            for start in range(0, len(ids), _CHUNK):
                chunk = ids[start : start + _CHUNK]
                dropped += db.execute(
                    f"DELETE FROM replies WHERE session IN ({','.join('?' * len(chunk))})", chunk
                ).rowcount
        self._shrink()
        return dropped

    def prune(self) -> int:
        """Drop what was not used for ``max_age_days``, then the least recently used until the file fits ``max_bytes``."""
        with self._connect() as db:
            dropped = db.execute(
                "DELETE FROM replies WHERE used < ?", (time.time() - self.max_age_days * 86400,)
            ).rowcount
            total = db.execute("SELECT COALESCE(SUM(size), 0) FROM replies").fetchone()[0]
            while total > self.max_bytes:
                rows = db.execute("SELECT key, size FROM replies ORDER BY used LIMIT ?", (_CHUNK,)).fetchall()
                if not rows:
                    break
                oldest = []
                for key, size in rows:
                    oldest.append(key)
                    total -= size
                    if total <= self.max_bytes:
                        break
                db.execute(f"DELETE FROM replies WHERE key IN ({','.join('?' * len(oldest))})", oldest)
                dropped += len(oldest)
        if dropped:
            logger.info("Dropped %d model repl%s from %s", dropped, "y" if dropped == 1 else "ies", self.path)
        self._shrink()
        return dropped

    def _shrink(self) -> None:
        """Give the pages freed by deletions back to the disk (a no-op for a file made before ``auto_vacuum``)."""
        with self._connect() as db:
            db.execute("PRAGMA incremental_vacuum").fetchall()  # it frees a page per row read

    def stats(self) -> dict[str, int]:
        with self._connect() as db:
            entries, size = db.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM replies").fetchone()
        return {"entries": entries, "bytes": size}


def forget_sessions(path: Path, sessions: Iterable[str]) -> int:
    """Drop the entries of sessions that left the graph, if there is a cache at ``path`` (none is created)."""
    sessions = list(sessions)
    if not sessions or not Path(path).is_file():
        return 0
    try:
        return ReplyCache(path).forget(sessions)
    except sqlite3.Error:
        logger.warning("Could not drop the cached model replies of %d session(s)", len(sessions), exc_info=True)
        return 0


def _key(kind: str, scope: str, *parts: Any) -> str:
    payload = json.dumps([kind, scope, *parts], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CachedChatClient:
    """The client the symbolic extractor expects, answering from ``cache`` when it can and from ``inner`` when it cannot.

    ``scope`` names the model behind ``inner``: an answer is only reused for the model that gave it. One instance
    serves one extraction of ``session``, so ``hits`` and ``calls`` (requests that went to the model) are those of that
    session, and ``finish`` tells the cache which entries the extraction used.
    """

    def __init__(self, inner: Any, cache: ReplyCache, scope: str, session: str | None = None):
        self._inner = inner
        self._cache = cache
        self._scope = scope
        self._session = session
        self._used: set[str] = set()
        self.hits = 0
        self.calls = 0

    def __getattr__(self, name: str) -> Any:  # anything else the extractor reads on the client
        return getattr(self._inner, name)

    def finish(self) -> None:
        """The extraction succeeded: the entries of the session it did not use are no longer wanted."""
        if self._session is None:
            return
        try:
            dropped = self._cache.finish(self._session, self._used)
        except sqlite3.Error:
            logger.warning("The model reply cache could not be cleaned", exc_info=True)
            return
        if dropped:
            logger.info(
                "Session %s: %d cached model repl%s no longer used",
                self._session,
                dropped,
                "y" if dropped == 1 else "ies",
            )

    def _lookup(self, key: str) -> Any | None:
        try:
            stored = self._cache.get(key)
            value = json.loads(stored) if stored is not None else None
        except (sqlite3.Error, ValueError):  # a cache that fails is a cache that misses
            logger.warning("The model reply cache could not be read", exc_info=True)
            return None
        return value

    def _store(self, key: str, value: Any) -> None:
        try:
            self._cache.put(key, json.dumps(value, ensure_ascii=False, default=str), self._session)
            self._used.add(key)
        except (sqlite3.Error, TypeError, ValueError):
            logger.warning("The model reply cache could not be written", exc_info=True)

    def complete_json(self, system: str, user: str):
        from symbolic_extractor.llm import LLMReply
        from symbolic_extractor.usage import LLMUsage

        key = _key("json", self._scope, system, user)
        cached = self._lookup(key)
        if isinstance(cached, dict):
            self.hits += 1
            self._used.add(key)
            return LLMReply(data=cached, usage=LLMUsage())
        self.calls += 1
        reply = self._inner.complete_json(system, user)
        if isinstance(reply.data, dict):
            self._store(key, reply.data)
        return reply

    def complete_text(self, system: str, user: str):
        from symbolic_extractor.llm import TextReply
        from symbolic_extractor.usage import LLMUsage

        key = _key("text", self._scope, system, user)
        cached = self._lookup(key)
        if isinstance(cached, str):
            self.hits += 1
            self._used.add(key)
            return TextReply(text=cached, usage=LLMUsage())
        self.calls += 1
        reply = self._inner.complete_text(system, user)
        if isinstance(reply.text, str):
            self._store(key, reply.text)
        return reply

    def complete_structured_output(self, llm_input, structured_output_schema):
        from symbolic_extractor.llm import StructuredOutputReply
        from symbolic_extractor.usage import LLMUsage

        messages = [[getattr(m, "type", ""), getattr(m, "content", str(m))] for m in llm_input]
        key = _key("structured", self._scope, messages, structured_output_schema.model_json_schema())
        cached = self._lookup(key)
        if isinstance(cached, dict) and "parsed" in cached:
            try:
                parsed = structured_output_schema.model_validate(cached["parsed"])
            except ValueError:  # the schema changed since: ask again
                parsed = None
            if parsed is not None:
                self.hits += 1
                self._used.add(key)
                return StructuredOutputReply(
                    raw_output=cached.get("raw"), parsed_output=parsed, parsing_error=None, usage=LLMUsage()
                )
        self.calls += 1
        reply = self._inner.complete_structured_output(llm_input, structured_output_schema)
        if reply.parsing_error is None and reply.parsed_output is not None:
            try:
                self._store(key, {"raw": reply.raw_output, "parsed": reply.parsed_output.model_dump(mode="json")})
            except AttributeError:  # not a pydantic model: nothing to rebuild it from
                pass
        return reply
