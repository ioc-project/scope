#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import base64
import http.client
import json

import grpc
import pytest
from google.protobuf import json_format
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2_grpc
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2_grpc
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from otlp_helpers import kvs

from scope_lite import otlp
from scope_lite.config import LiteConfig
from scope_lite.ingest import SessionTracker
from scope_lite.receiver import Receiver
from scope_lite.receiver_grpc import GrpcReceiver
from scope_lite.spool import Spool


def logs_request(*records, resource=None):
    """records: (body, attributes) pairs, shaped like the events of a coding-agent CLI."""
    request = ExportLogsServiceRequest()
    resource_logs = request.resource_logs.add()
    resource_logs.resource.attributes.extend(kvs(resource or {"service.name": "claude-code"}))
    scope_logs = resource_logs.scope_logs.add()
    scope_logs.scope.name = "com.anthropic.claude_code.events"
    for i, (body, attrs) in enumerate(records):
        record = scope_logs.log_records.add(
            time_unix_nano=1_790_260_829_000_000_000 + i, severity_text="INFO", severity_number=9
        )
        record.body.CopyFrom(AnyValue(string_value=body))
        record.attributes.extend(kvs(attrs))
    return request


CLAUDE = ("claude_code.user_prompt", {"event.name": "user_prompt", "session.id": "s-111", "prompt.id": "p1"})
CODEX = ("codex.tool_result", {"event.name": "codex.tool_result", "conversation.id": "c-222"})


def test_log_rows_find_the_session_and_the_event():
    rows = otlp.log_rows(
        otlp.parse_request(logs_request(CLAUDE, CODEX).SerializeToString(), message=ExportLogsServiceRequest)
    )
    assert [r["session_id"] for r in rows] == ["s-111", "c-222"]
    assert [r["EventName"] for r in rows] == ["user_prompt", "codex.tool_result"]
    first = rows[0]
    assert first["Body"] == "claude_code.user_prompt" and first["ServiceName"] == "claude-code"
    assert first["LogAttributes"]["prompt.id"] == "p1" and first["Timestamp"].startswith("2026-")
    assert first["SeverityText"] == "INFO" and first["ScopeName"].endswith("events")


def test_session_from_the_resource_and_the_prefix_rule():
    request = logs_request(("x", {"event.name": "e"}), resource={"service.name": "a", "session.id": "app_abc"})
    (row,) = otlp.log_rows(request)
    assert row["session_id"] == "abc"  # the rule spans use
    (row,) = otlp.log_rows(logs_request(("x", {"other": "1"})))
    assert row["session_id"] == ""
    (row,) = otlp.log_rows(logs_request(("x", {"thread": "t9"})), session_keys=("thread",))
    assert row["session_id"] == "t9"


def make(tmp_path, **kw):
    spool = Spool(tmp_path)
    tracker = SessionTracker(spool, lambda s: True, **kw)
    return spool, tracker


def test_logs_are_spooled_but_never_make_a_session_pending(tmp_path):
    spool, tracker = make(tmp_path)
    rows = otlp.log_rows(logs_request(CLAUDE, CLAUDE, ("nosession", {})))
    assert tracker.add_logs(rows) == 2 and tracker.dropped_logs == 1
    assert [r["Body"] for r in spool.read_logs("s-111")] == ["claude_code.user_prompt"] * 2
    assert spool.sessions() == [] and spool.pending() == [] and tracker.open_sessions() == 0
    assert spool.size_bytes() > 0
    spool.delete("s-111")
    assert spool.read_logs("s-111") == []


def test_logs_sit_next_to_the_spans_of_the_session(tmp_path):
    spool, tracker = make(tmp_path)
    tracker.add([{"session_id": "s-111", "SpanName": "x"}])
    tracker.add_logs(otlp.log_rows(logs_request(CLAUDE)))
    assert spool.sessions() == ["s-111"] and len(spool.read("s-111")) == 1 and len(spool.read_logs("s-111")) == 1


def post(port, route, body, content_type="application/x-protobuf"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", route, body=body, headers={"Content-Type": content_type})
    return conn.getresponse().status


def test_http_logs_and_metrics(tmp_path):
    spool, tracker = make(tmp_path)
    rx = Receiver(tracker, port=0)
    rx.start()
    try:
        port = rx.address[1]
        assert post(port, "/v1/logs", logs_request(CLAUDE).SerializeToString()) == 200
        doc = json.loads(json_format.MessageToJson(logs_request(CODEX)))
        for record in doc["resourceLogs"][0]["scopeLogs"][0]["logRecords"]:
            record["traceId"] = "0af7651916cd43dd8448eb211c80319c"  # OTLP/JSON: hex, not base64
            record["spanId"] = "b7ad6b7169203331"
        assert post(port, "/v1/logs", json.dumps(doc).encode(), "application/json") == 200
        assert [r["SpanId"] for r in spool.read_logs("c-222")] == ["b7ad6b7169203331"]
        assert post(port, "/v1/metrics", ExportMetricsServiceRequest().SerializeToString()) == 200
        assert tracker.metrics_ignored == 1
        assert post(port, "/v1/logs", b"") == 200  # an empty export is valid
        assert post(port, "/v1/logs", b"{", "application/json") == 400
        assert post(port, "/v1/logs", b"junk") == 400
        assert post(port, "/v1/other", b"x") == 404
        assert len(spool.read_logs("s-111")) == 1
    finally:
        rx.stop()


def test_grpc_logs_and_metrics(tmp_path):
    spool, tracker = make(tmp_path)
    rx = GrpcReceiver(tracker, port=0)
    rx.start()
    try:
        with grpc.insecure_channel("%s:%d" % rx.address) as channel:
            logs_service_pb2_grpc.LogsServiceStub(channel).Export(logs_request(CLAUDE, CODEX))
            metrics_service_pb2_grpc.MetricsServiceStub(channel).Export(ExportMetricsServiceRequest())
        assert len(spool.read_logs("s-111")) == 1 and len(spool.read_logs("c-222")) == 1
        assert tracker.metrics_ignored == 1
    finally:
        rx.stop()


def test_session_keys_setting(monkeypatch, tmp_path):
    monkeypatch.delenv("SCOPE_LITE_LOG_SESSION_KEYS", raising=False)
    assert LiteConfig.from_env().log_session_keys == ("session.id", "conversation.id")
    monkeypatch.setenv("SCOPE_LITE_LOG_SESSION_KEYS", " thread.id , session.id ")
    assert LiteConfig.from_env().log_session_keys == ("thread.id", "session.id")
    monkeypatch.setenv("SCOPE_LITE_LOG_SESSION_KEYS", ",")
    assert LiteConfig.from_env().log_session_keys == ("session.id",)


def test_json_hex_ids_are_converted_for_logs():
    doc = {"resourceLogs": [{"scopeLogs": [{"logRecords": [{"traceId": "0af7651916cd43dd8448eb211c80319c"}]}]}]}
    fixed = otlp._hex_ids_to_base64(doc)["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["traceId"]
    assert base64.b64decode(fixed).hex() == "0af7651916cd43dd8448eb211c80319c"
    with pytest.raises(ValueError):
        otlp._hex_ids_to_base64([])
