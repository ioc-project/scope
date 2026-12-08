#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import http.client
import json
import time

from otlp_helpers import export_rows, request_from

from scope_lite.config import LiteConfig
from scope_lite.daemon import Daemon
from scope_lite.scheduler import Job


def config(tmp_path, **kw):
    return LiteConfig(home=tmp_path, port=0, grace_seconds=0.1, retry_backoff_seconds=0.01, max_retries=1, **kw)


def wait(predicate, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def post(port, request):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(
        "POST", "/v1/traces", body=request.SerializeToString(), headers={"Content-Type": "application/x-protobuf"}
    )
    return conn.getresponse().status


def test_spans_in_graph_push_and_follow_up_out(tmp_path):
    pushed, followed = [], []
    follow = lambda sid: Job("mce", sid, lambda: followed.append(sid) or True)  # noqa: E731
    daemon = Daemon(
        config(tmp_path),
        ingest=lambda n, e, run, ov: pushed.append((len(n), len(e), run)) or True,
        follow_ups=(follow,),
    )
    daemon.start()
    try:
        assert post(daemon.port, request_from(export_rows())) == 200
        assert wait(lambda: followed)  # session.end + grace -> normalized -> follow-up
        ((nodes, edges, run_id),) = pushed
        assert (nodes, edges) == (173, 572) and followed == [run_id]
        stats = daemon.stats()
        assert stats["sessions"]["done"] == 1 and stats["open_sessions"] == 0
        conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=5)
        conn.request("GET", "/healthz")
        assert json.loads(conn.getresponse().read())["status"] == "ok"
    finally:
        assert daemon.stop(5)


def test_restart_recovers_unfinished_and_failed_sessions(tmp_path):
    first = Daemon(config(tmp_path), ingest=lambda *a: False, follow_ups=())
    first.spool.append("crashed", export_rows())  # spooled, never normalized
    first.spool.append("gave-up", export_rows())
    first.spool.mark("gave-up", "failed")
    first.spool.append("finished", export_rows())
    first.spool.mark("finished", "done")
    first.scheduler.shutdown(1)

    run = []
    second = Daemon(config(tmp_path), ingest=lambda n, e, r, ov: run.append(r) or True, follow_ups=())
    second.start()
    try:
        assert wait(lambda: sorted(run) == ["crashed", "gave-up"])
    finally:
        second.stop(5)


def test_stop_leaves_the_spool_for_the_next_start(tmp_path):
    daemon = Daemon(
        config(
            tmp_path,
        ),
        ingest=lambda *a: True,
        follow_ups=(),
    )
    daemon.start()
    daemon.tracker.add([{"session_id": "open", "SpanName": "x"}])  # never ends
    assert daemon.stop(5)
    assert daemon.spool.pending() == ["open"]


def test_daemon_serves_grpc_when_configured(tmp_path):
    import grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2_grpc

    pushed = []
    cfg = LiteConfig(home=tmp_path, port=0, grpc_port=0, grace_seconds=0.1, max_retries=0)
    daemon = Daemon(cfg, ingest=lambda n, e, run, ov: pushed.append((len(n), len(e))) or True, follow_ups=())
    daemon.start()
    try:
        assert daemon.stats()["otlp_grpc"].startswith("127.0.0.1:")
        with grpc.insecure_channel(daemon.stats()["otlp_grpc"]) as channel:
            trace_service_pb2_grpc.TraceServiceStub(channel).Export(request_from(export_rows()))
        assert wait(lambda: pushed) and pushed == [(173, 572)]
    finally:
        daemon.stop(5)


def test_grpc_is_off_unless_configured(tmp_path):
    daemon = Daemon(config(tmp_path), ingest=lambda *a: True, follow_ups=())
    assert daemon.grpc is None and daemon.stats()["otlp_grpc"] is None
    daemon.scheduler.shutdown(1)
