#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import json

from norm import read_jsonl
from norm.harness.rows import digest

SPAN = {"SpanName": "run", "TraceId": "t", "SpanId": "s"}
LOG = {"LogAttributes": {"event.name": "x"}, "Body": "b"}


def write(path, lines):
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path


def test_rows_come_one_line_at_a_time_with_the_run_id_header(tmp_path):
    path = write(tmp_path / "in.jsonl", [{"run_id": "r1"}, SPAN, LOG, SPAN])
    run_id, rows = read_jsonl(path)
    assert run_id == "r1"
    assert next(rows) == ("trace", SPAN)  # a generator: nothing past this line is read yet
    assert [kind for kind, _ in rows] == ["log", "trace"]


def test_a_file_without_a_header_is_read_from_its_first_line(tmp_path):
    run_id, rows = read_jsonl(write(tmp_path / "in.jsonl", [SPAN, LOG]))
    assert run_id == "" and [kind for kind, _ in rows] == ["trace", "log"]


def test_the_older_single_object_file_is_still_accepted(tmp_path):
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"run_id": "r2", "traces": [SPAN], "logs": [LOG]}, indent=2))
    run_id, rows = read_jsonl(path)
    assert run_id == "r2" and [kind for kind, _ in rows] == ["trace", "log"]


def test_digest_is_stable_and_tells_a_change():
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})
    assert digest({"a": 1}) != digest({"a": 2})
