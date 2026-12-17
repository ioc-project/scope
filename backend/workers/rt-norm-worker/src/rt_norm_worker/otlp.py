#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""OTLP requests to the row shape norm reads (the shape the collector's ClickHouse exporter
writes): flat string maps for attributes, hex ids, a ClickHouse-style timestamp."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any

from google.protobuf import json_format
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Status

Row = dict[str, Any]
STATUS = {
    Status.STATUS_CODE_UNSET: "Unset",
    Status.STATUS_CODE_OK: "Ok",
    Status.STATUS_CODE_ERROR: "Error",
}
HEX_IDS = ("traceId", "spanId", "parentSpanId")


def _timestamp(nanos: int) -> str:
    seconds, fraction = divmod(nanos, 1_000_000_000)
    moment = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return f"{moment:%Y-%m-%d %H:%M:%S}.{fraction:09d}"


def _plain(value: AnyValue) -> Any:
    kind = value.WhichOneof("value")
    if kind == "string_value":
        return value.string_value
    if kind == "bool_value":
        return value.bool_value
    if kind == "int_value":
        return value.int_value
    if kind == "double_value":
        return value.double_value
    if kind == "bytes_value":
        return base64.b64encode(value.bytes_value).decode()
    if kind == "array_value":
        return [_plain(v) for v in value.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _plain(kv.value) for kv in value.kvlist_value.values}
    return ""


def _string(value: AnyValue) -> str:
    """The collector's AsString: text as is, scalars as text, lists and maps as compact JSON."""
    plain = _plain(value)
    if isinstance(plain, str):
        return plain
    if isinstance(plain, bool):
        return "true" if plain else "false"
    if isinstance(plain, (list, dict)):
        return json.dumps(plain, separators=(",", ":"), ensure_ascii=False)
    return str(plain)


def _attributes(pairs: Any) -> dict[str, str]:
    return {kv.key: _string(kv.value) for kv in pairs}


def _service(resource: dict[str, str]) -> str:
    return resource.get("service.name", "")


def _hex(raw: bytes) -> str:
    return raw.hex()


def _parse(message: Any, body: bytes, content_type: str) -> Any:
    if "json" in content_type:
        document = json.loads(body or b"{}")

        def fix(
            node: Any,
        ) -> None:  # OTLP/JSON writes ids as hex, protobuf JSON as base64
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in HEX_IDS and isinstance(value, str):
                        node[key] = base64.b64encode(bytes.fromhex(value)).decode()
                    else:
                        fix(value)
            elif isinstance(node, list):
                for item in node:
                    fix(item)

        fix(document)
        json_format.Parse(json.dumps(document), message, ignore_unknown_fields=True)
    else:
        message.ParseFromString(body)
    return message


def decode_traces(
    body: bytes, content_type: str = "application/x-protobuf"
) -> list[Row]:
    """Spans of one export request, children before parents (a child ends before its parent)."""
    request = _parse(ExportTraceServiceRequest(), body, content_type)
    rows: list[tuple[int, Row]] = []
    for resource_spans in request.resource_spans:
        resource = _attributes(resource_spans.resource.attributes)
        for scope_spans in resource_spans.scope_spans:
            for span in scope_spans.spans:
                rows.append(
                    (
                        span.end_time_unix_nano,
                        {
                            "Timestamp": _timestamp(span.start_time_unix_nano),
                            "TraceId": _hex(span.trace_id),
                            "SpanId": _hex(span.span_id),
                            "ParentSpanId": _hex(span.parent_span_id),
                            "TraceState": span.trace_state,
                            "SpanName": span.name,
                            "ServiceName": _service(resource),
                            "ResourceAttributes": resource,
                            "ScopeName": scope_spans.scope.name,
                            "ScopeVersion": scope_spans.scope.version,
                            "SpanAttributes": _attributes(span.attributes),
                            "Duration": str(
                                max(
                                    span.end_time_unix_nano - span.start_time_unix_nano,
                                    0,
                                )
                            ),
                            "StatusCode": STATUS.get(span.status.code, "Unset"),
                            "StatusMessage": span.status.message,
                        },
                    )
                )
    rows.sort(key=lambda item: item[0])
    return [row for _, row in rows]


def decode_logs(body: bytes, content_type: str = "application/x-protobuf") -> list[Row]:
    request = _parse(ExportLogsServiceRequest(), body, content_type)
    rows: list[Row] = []
    for resource_logs in request.resource_logs:
        resource = _attributes(resource_logs.resource.attributes)
        for scope_logs in resource_logs.scope_logs:
            for record in scope_logs.log_records:
                moment = record.time_unix_nano or record.observed_time_unix_nano
                rows.append(
                    {
                        "Timestamp": _timestamp(moment),
                        "TraceId": _hex(record.trace_id),
                        "SpanId": _hex(record.span_id),
                        "SeverityText": record.severity_text,
                        "SeverityNumber": record.severity_number,
                        "ServiceName": _service(resource),
                        "Body": _string(record.body),
                        "ResourceAttributes": resource,
                        "ScopeName": scope_logs.scope.name,
                        "LogAttributes": _attributes(record.attributes),
                        "EventName": getattr(record, "event_name", ""),
                    }
                )
    return rows
