#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Build OTLP requests from the rows of the norm export, to drive the receiver the way an SDK would."""

import json
from datetime import datetime, timezone
from pathlib import Path

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

EXPORT = Path(__file__).resolve().parents[2] / "norm" / "data" / "otel_traces_export.jsonl"
KINDS = {"Internal": Span.SPAN_KIND_INTERNAL, "Server": Span.SPAN_KIND_SERVER, "Client": Span.SPAN_KIND_CLIENT}
CODES = {"Unset": Status.STATUS_CODE_UNSET, "Ok": Status.STATUS_CODE_OK, "Error": Status.STATUS_CODE_ERROR}


def export_rows():
    return [json.loads(line) for line in EXPORT.read_text().splitlines() if line.strip()]


def nanos(ts: str) -> int:
    base, _, frac = ts.partition(".")
    seconds = int(datetime.strptime(base, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
    return seconds * 1_000_000_000 + int((frac or "0").ljust(9, "0"))


def kvs(mapping):
    return [KeyValue(key=k, value=AnyValue(string_value=v)) for k, v in mapping.items()]


def request_from(rows):
    request = ExportTraceServiceRequest()
    resource_spans = request.resource_spans.add()
    resource_spans.resource.attributes.extend(kvs(rows[0]["ResourceAttributes"]))
    scope_spans = resource_spans.scope_spans.add()
    scope_spans.scope.name = rows[0]["ScopeName"]
    for row in rows:
        start = nanos(row["Timestamp"])
        span = scope_spans.spans.add(
            trace_id=bytes.fromhex(row["TraceId"]),
            span_id=bytes.fromhex(row["SpanId"]),
            parent_span_id=bytes.fromhex(row["ParentSpanId"]),
            name=row["SpanName"],
            kind=KINDS.get(row["SpanKind"], Span.SPAN_KIND_INTERNAL),
            start_time_unix_nano=start,
            end_time_unix_nano=start + int(row["Duration"]),
        )
        span.attributes.extend(kvs(row["SpanAttributes"]))
        span.status.code = CODES[row["StatusCode"]]
        span.status.message = row["StatusMessage"]
    return request
