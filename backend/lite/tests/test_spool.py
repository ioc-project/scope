#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from scope_lite.spool import Spool


def test_append_read_roundtrip(tmp_path):
    spool = Spool(tmp_path)
    assert spool.append("s1", [{"SpanId": "a"}, {"SpanId": "b"}]) == 2
    spool.append("s1", [{"SpanId": "c"}])
    assert [s["SpanId"] for s in spool.read("s1")] == ["a", "b", "c"]
    assert spool.read("missing") == []


def test_pending_until_marked(tmp_path):
    spool = Spool(tmp_path)
    spool.append("s1", [{"x": 1}])
    spool.append("s2", [{"x": 1}])
    assert spool.pending() == ["s1", "s2"]
    spool.mark("s1", "done")
    spool.mark("s2", "failed")
    assert spool.pending() == []
    assert spool.state("s1") == "done" and spool.state("s2") == "failed"
    spool.mark("s2", "done")  # a marker replaces the other one
    assert spool.state("s2") == "done"


def test_session_id_cannot_leave_the_spool(tmp_path):
    spool = Spool(tmp_path / "spool")
    spool.append("../../evil/id", [{"x": 1}])
    assert list(tmp_path.rglob("*.jsonl")) == [p for p in (tmp_path / "spool").glob("*.jsonl")]
    assert spool.sessions() == ["../../evil/id"]
    assert spool.read("../../evil/id") == [{"x": 1}]


def test_survives_a_new_instance(tmp_path):
    Spool(tmp_path).append("s1", [{"x": 1}])
    assert Spool(tmp_path).pending() == ["s1"]
