#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Build OTLP requests from rows in the ClickHouse shape, to feed the receiver in tests."""

from __future__ import annotations

from datetime import datetime, timezone

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.common.v1.common_pb2 import KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Status


def nanos(timestamp: str) -> int:
    date, _, fraction = timestamp.partition(".")
    moment = datetime.strptime(date, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return int(moment.timestamp()) * 1_000_000_000 + int((fraction + "000000000")[:9])


def pairs(target, attributes):
    for key, value in attributes.items():
        target.append(KeyValue(key=key, value={"string_value": str(value)}))


def traces_request(rows) -> bytes:
    request = ExportTraceServiceRequest()
    for row in rows:
        resource_spans = request.resource_spans.add()
        pairs(resource_spans.resource.attributes, row.get("ResourceAttributes", {}))
        span = resource_spans.scope_spans.add().spans.add()
        start = nanos(row["Timestamp"])
        span.start_time_unix_nano = start
        span.end_time_unix_nano = start + int(row.get("Duration") or 0)
        span.trace_id = bytes.fromhex(row.get("TraceId", ""))
        span.span_id = bytes.fromhex(row.get("SpanId", ""))
        span.parent_span_id = bytes.fromhex(row.get("ParentSpanId", ""))
        span.name = row["SpanName"]
        pairs(span.attributes, row.get("SpanAttributes", {}))
        span.status.code = {
            "Ok": Status.STATUS_CODE_OK,
            "Error": Status.STATUS_CODE_ERROR,
        }.get(row.get("StatusCode"), Status.STATUS_CODE_UNSET)
    return request.SerializeToString()


def logs_request(rows) -> bytes:
    request = ExportLogsServiceRequest()
    for row in rows:
        resource_logs = request.resource_logs.add()
        pairs(resource_logs.resource.attributes, row.get("ResourceAttributes", {}))
        record = resource_logs.scope_logs.add().log_records.add()
        record.time_unix_nano = nanos(row["Timestamp"])
        record.trace_id = bytes.fromhex(row.get("TraceId", ""))
        record.span_id = bytes.fromhex(row.get("SpanId", ""))
        record.body.string_value = row.get("Body", "")
        pairs(record.attributes, row.get("LogAttributes", {}))
    return request.SerializeToString()
