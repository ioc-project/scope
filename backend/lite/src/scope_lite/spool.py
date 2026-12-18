#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Per-session span spool: one JSONL file of raw (ClickHouse-shaped) span rows per session.

The spool is what lets the daemon forget nothing across a restart: a session with spans and no state
marker is pending and is run again at startup. State markers are empty files next to the spans.
"""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from collections.abc import Collection
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, unquote

DONE = "done"  # normalized and in the graph
FAILED = "failed"  # gave up after the retries
STATES = (DONE, FAILED)


class Spool:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    # a session id is user data: it is percent-encoded so it can never leave the spool directory
    def _path(self, session_id: str, suffix: str) -> Path:
        if not session_id:
            raise ValueError("empty session id")
        return self.root / f"{quote(session_id, safe='')}.{suffix}"

    def append(self, session_id: str, spans: Iterable[dict[str, Any]]) -> int:
        lines = [json.dumps(span, ensure_ascii=False) + "\n" for span in spans]
        if not lines:
            return 0
        with self._lock, open(self._path(session_id, "jsonl"), "a", encoding="utf-8") as fh:
            fh.writelines(lines)
        return len(lines)

    def append_logs(self, session_id: str, records: Iterable[dict[str, Any]]) -> int:
        """Log records of a session, kept next to its spans (``<session>.logs``). They do not make a session pending."""
        lines = [json.dumps(record, ensure_ascii=False) + "\n" for record in records]
        if not lines:
            return 0
        with self._lock, open(self._path(session_id, "logs"), "a", encoding="utf-8") as fh:
            fh.writelines(lines)
        return len(lines)

    def read_logs(self, session_id: str) -> list[dict[str, Any]]:
        path = self._path(session_id, "logs")
        if not path.exists():
            return []
        with self._lock, open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def read(self, session_id: str) -> list[dict[str, Any]]:
        path = self._path(session_id, "jsonl")
        if not path.exists():
            return []
        with self._lock, open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def set_graph_ids(self, session_id: str, graph_ids: list[str]) -> None:
        """Record the ids the session has in the graph, when they are not the session id itself (harness sessions)."""
        self._path(session_id, "graph").write_text(json.dumps(graph_ids), encoding="utf-8")

    def graph_ids(self, session_id: str) -> list[str]:
        """The ids of the session's ``Session`` nodes in the graph: its own id, unless the normalization recorded others."""
        path = self._path(session_id, "graph")
        if not path.exists():
            return [session_id]
        try:
            ids = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [session_id]
        return [str(i) for i in ids] if isinstance(ids, list) else [session_id]

    def merge(self, source: str, target: str) -> None:
        """Move the spans and the logs of ``source`` after those of ``target``, and remove ``source``."""
        with self._lock:
            for suffix in ("jsonl", "logs"):
                path = self._path(source, suffix)
                if path.exists():
                    with open(self._path(target, suffix), "a", encoding="utf-8") as out:
                        out.write(path.read_text(encoding="utf-8"))
        self.delete(source)

    def owners_of(self, graph_id: str) -> list[str]:
        """The sessions of the spool whose graph holds ``graph_id`` under another id than their own."""
        owners = []
        for path in self.root.glob("*.graph"):
            session_id = unquote(path.stem)
            if graph_id in self.graph_ids(session_id):
                owners.append(session_id)
        return owners

    def state(self, session_id: str) -> str | None:
        for state in STATES:
            if self._path(session_id, state).exists():
                return state
        return None

    def mark(self, session_id: str, state: str) -> None:
        if state not in STATES:
            raise ValueError(f"unknown state {state!r}")
        for other in STATES:
            self._path(session_id, other).unlink(missing_ok=True)
        self._path(session_id, state).touch()

    def clear_state(self, session_id: str) -> None:
        for state in STATES:
            self._path(session_id, state).unlink(missing_ok=True)

    def sessions(self) -> list[str]:
        return sorted(unquote(p.stem) for p in self.root.glob("*.jsonl"))

    def failed(self) -> list[str]:
        return [s for s in self.sessions() if self.state(s) == FAILED]

    def pending(self) -> list[str]:
        """Sessions with spans and no state marker: the ones to run again after a restart."""
        return [s for s in self.sessions() if self.state(s) is None]

    def prune_older_than(self, cutoff: float, protect: Collection[str] = ()) -> list[str]:
        """Remove the sessions whose newest file is older than ``cutoff`` (epoch seconds). Returns their ids.

        A session still waiting to be normalized (spans, no marker) and the ``protect``ed ones stay. A session that has
        only logs goes like the others: nothing is waiting for it.
        """
        files: dict[str, list[Path]] = defaultdict(list)
        for path in self.root.iterdir():
            if path.suffix.lstrip(".") in ("jsonl", "logs", "graph", *STATES):
                files[unquote(path.stem)].append(path)
        removed = []
        for session_id, paths in files.items():
            suffixes = {p.suffix.lstrip(".") for p in paths}
            if session_id in protect or ("jsonl" in suffixes and not suffixes & set(STATES)):
                continue
            if max(p.stat().st_mtime for p in paths) < cutoff:
                self.delete(session_id)
                removed.append(session_id)
        return removed

    def counts(self) -> dict[str, int]:
        counts = {"pending": 0, DONE: 0, FAILED: 0}
        for session_id in self.sessions():
            counts[self.state(session_id) or "pending"] += 1
        return counts

    def delete(self, session_id: str) -> None:
        for suffix in ("jsonl", "logs", "graph", *STATES):
            self._path(session_id, suffix).unlink(missing_ok=True)

    def size_bytes(self) -> int:
        return sum(p.stat().st_size for pattern in ("*.jsonl", "*.logs") for p in self.root.glob(pattern))
