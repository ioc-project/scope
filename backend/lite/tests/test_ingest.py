#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import http.client

from otlp_helpers import export_rows, request_from

from scope_lite.ingest import SessionTracker
from scope_lite.receiver import Receiver
from scope_lite.spool import Spool


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def row(session, name="x"):
    return {"session_id": session, "SpanName": name}


def tracker(tmp_path, **kw):
    closed, clock, spool = [], Clock(), Spool(tmp_path)

    def on_closed(session_id):
        closed.append(session_id)
        return True

    return SessionTracker(spool, on_closed, clock=clock, **kw), spool, clock, closed


def test_session_end_closes_after_the_grace(tmp_path):
    t, spool, clock, closed = tracker(tmp_path, grace_seconds=3, idle_timeout_seconds=300)
    t.add([row("s1"), row("s1", "session.end")])
    assert t.sweep() == []
    clock.now = 2.9
    assert t.sweep() == []
    t.add([row("s1")])  # a trailing span extends the grace
    clock.now = 5.0
    assert t.sweep() == []
    clock.now = 6.1
    assert t.sweep() == ["s1"] and closed == ["s1"]
    assert len(spool.read("s1")) == 3 and t.open_sessions() == 0


def test_idle_session_closes_without_an_end(tmp_path):
    t, _, clock, closed = tracker(tmp_path, grace_seconds=3, idle_timeout_seconds=60)
    t.add([row("s1")])
    clock.now = 59
    assert t.sweep() == []
    clock.now = 61
    assert t.sweep() == ["s1"]


def test_spans_without_a_session_are_dropped(tmp_path):
    t, spool, *_ = tracker(tmp_path)
    assert t.add([row(""), row("s1")]) == 1 and t.dropped == 1 and spool.sessions() == ["s1"]


def test_late_span_reopens_a_normalized_session(tmp_path):
    t, spool, clock, closed = tracker(tmp_path, grace_seconds=1)
    t.add([row("s1", "session.end")])
    clock.now = 2
    t.sweep()
    spool.mark("s1", "done")
    t.add([row("s1")])
    assert spool.state("s1") is None
    clock.now = 10
    assert t.sweep() == ["s1"] and closed == ["s1", "s1"]


def test_refused_close_is_retried_on_the_next_sweep(tmp_path):
    answers = iter([False, True])
    spool, clock = Spool(tmp_path), Clock()
    t = SessionTracker(spool, lambda s: next(answers), grace_seconds=1, clock=clock)
    t.add([row("s1", "session.end")])
    clock.now = 2
    assert t.sweep() == [] and t.open_sessions() == 1
    assert t.sweep() == ["s1"]


def post(port, body, headers):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", "/v1/traces", body=body, headers=headers)
    resp = conn.getresponse()
    return resp.status, resp.read()


def test_receiver_end_to_end(tmp_path):
    t, spool, clock, closed = tracker(tmp_path, grace_seconds=0)
    rx = Receiver(t, port=0, health=lambda: {"status": "ok"})
    rx.start()
    try:
        port = rx.address[1]
        rows = export_rows()
        status, _ = post(port, request_from(rows).SerializeToString(), {"Content-Type": "application/x-protobuf"})
        assert status == 200
        (sid,) = {r["session_id"] for r in rows}
        assert len(spool.read(sid)) == len(rows)
        assert t.sweep() == [sid]  # the export holds a session.end span
        assert post(port, b"junk", {"Content-Type": "application/x-protobuf"})[0] == 400
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/healthz")
        assert conn.getresponse().status == 200
        conn.request("POST", "/v2/other", body=b"x")
        assert conn.getresponse().status == 404
    finally:
        rx.stop()


def test_grpc_receiver_end_to_end(tmp_path):
    import grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2_grpc

    from scope_lite.receiver_grpc import GrpcReceiver

    t, spool, clock, closed = tracker(tmp_path, grace_seconds=0)
    rx = GrpcReceiver(t, port=0)
    rx.start()
    try:
        rows = export_rows()
        with grpc.insecure_channel("%s:%d" % rx.address) as channel:
            stub = trace_service_pb2_grpc.TraceServiceStub(channel)
            stub.Export(request_from(rows))
            stub.Export(request_from(rows[:2]), compression=grpc.Compression.Gzip)
        (sid,) = {r["session_id"] for r in rows}
        assert len(spool.read(sid)) == len(rows) + 2
        assert t.sweep() == [sid]
    finally:
        rx.stop()


def test_grpc_port_in_use_is_an_error(tmp_path):
    import socket

    import pytest

    from scope_lite.receiver_grpc import GrpcReceiver

    t, *_ = tracker(tmp_path)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        with pytest.raises((OSError, RuntimeError)):
            GrpcReceiver(t, port=taken.getsockname()[1])
