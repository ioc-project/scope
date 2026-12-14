#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Helpers for feeding a harness capture to the normalizer one row at a time."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

Row = dict[str, Any]


def digest(value: Any) -> str:
    """A stable hash of a node or edge, to tell whether it changed."""
    return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def read_jsonl(path: Path) -> tuple[str, Iterator[tuple[str, Row]]]:
    """Return (run_id, rows): the rows are read one line at a time, never all at once.

    Input is JSON Lines: an optional first line {"run_id": "..."}, then one span or log
    per line, in the order they should be processed. A line with a SpanName is a span and
    a line with a LogAttributes is a log. A file holding the older single JSON object
    {"run_id", "traces", "logs"} is still accepted, but it has to be loaded whole.
    """
    handle = path.open(encoding="utf-8")
    first = handle.readline()
    try:
        head = json.loads(first)
    except json.JSONDecodeError:
        head = None
    if not isinstance(head, dict) or "traces" in head or "logs" in head:
        handle.close()
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = [("trace", r) for r in data.get("traces", [])] + [
            ("log", r) for r in data.get("logs", [])
        ]
        return data.get("run_id", ""), iter(rows)

    run_id, pending = "", [first]
    if "run_id" in head and "SpanName" not in head and "LogAttributes" not in head:
        run_id, pending = head["run_id"], []

    def lines() -> Iterator[tuple[str, Row]]:
        with handle:
            for line in [*pending, *handle]:
                if line.strip():
                    row = json.loads(line)
                    yield ("trace" if "SpanName" in row else "log"), row

    return run_id, lines()
