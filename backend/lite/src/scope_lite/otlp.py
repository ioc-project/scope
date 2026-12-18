#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""OTLP trace export request -> the span rows SCOPE stores (the shape of the collector's ClickHouse exporter).

``norm`` reads those rows, so producing them here keeps the normalization code identical to the one the
Docker deployment runs. ``session_id``, ``application_id`` and ``agent_id`` are the columns
``deploy/docker-compose/scripts/clickhouse-setup.sh`` derives from the span attributes.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import json
from datetime import datetime, timezone
from typing import Any

from google.protobuf import json_format
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

_KINDS = {
    Span.SPAN_KIND_UNSPECIFIED: "Unspecified",
    Span.SPAN_KIND_INTERNAL: "Internal",
    Span.SPAN_KIND_SERVER: "Server",
    Span.SPAN_KIND_CLIENT: "Client",
    Span.SPAN_KIND_PRODUCER: "Producer",
    Span.SPAN_KIND_CONSUMER: "Consumer",
}
_STATUS = {Status.STATUS_CODE_UNSET: "Unset", Status.STATUS_CODE_OK: "Ok", Status.STATUS_CODE_ERROR: "Error"}


class BadRequest(ValueError):
    """The body is not a valid OTLP trace export."""


def parse_request(
    body: bytes,
    content_type: str = "application/x-protobuf",
    encoding: str = "",
    message: type = ExportTraceServiceRequest,
) -> Any:
    """Decode an OTLP export request (``message``: the traces one, or ``ExportLogsServiceRequest``)."""
    if encoding.lower() == "gzip":
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError) as exc:
            raise BadRequest(f"invalid gzip body: {exc}") from exc
    request = message()
    try:
        if "json" in content_type.lower():
            json_format.ParseDict(_hex_ids_to_base64(json.loads(body)), request, ignore_unknown_fields=True)
        else:
            request.ParseFromString(body)
    except (json_format.ParseError, json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise BadRequest(f"invalid OTLP request: {exc}") from exc
    except Exception as exc:  # protobuf DecodeError
        raise BadRequest(f"invalid OTLP request: {exc}") from exc
    return request


def _hex_ids_to_base64(doc: Any) -> Any:
    """OTLP/JSON carries trace and span ids as hex; the protobuf JSON parser expects base64."""
    if not isinstance(doc, dict):
        raise ValueError("the body is not a JSON object")

    def fix(holder: dict, key: str) -> None:
        value = holder.get(key)
        if isinstance(value, str) and value:
            try:
                holder[key] = base64.b64encode(binascii.unhexlify(value)).decode()
            except (binascii.Error, ValueError):
                pass  # not hex: leave it, the parser reports it

    for resource in doc.get("resourceSpans") or []:
        for scope in resource.get("scopeSpans") or []:
            for span in scope.get("spans") or []:
                for key in ("traceId", "spanId", "parentSpanId"):
                    fix(span, key)
                for link in span.get("links") or []:
                    for key in ("traceId", "spanId"):
                        fix(link, key)
    for resource in doc.get("resourceLogs") or []:
        for scope in resource.get("scopeLogs") or []:
            for record in scope.get("logRecords") or []:
                for key in ("traceId", "spanId"):
                    fix(record, key)
    return doc


def _value(v: Any) -> str:
    kind = v.WhichOneof("value")
    if kind == "string_value":
        return v.string_value
    if kind == "bool_value":
        return "true" if v.bool_value else "false"
    if kind in ("int_value", "double_value"):
        return str(getattr(v, kind))
    if kind == "bytes_value":
        return v.bytes_value.hex()
    if kind in ("array_value", "kvlist_value"):
        return json.dumps(json_format.MessageToDict(v), ensure_ascii=False)
    return ""


def attributes(attrs: Any) -> dict[str, str]:
    return {a.key: _value(a.value) for a in attrs}


def timestamp(unix_nano: int) -> str:
    """``2026-09-24 14:40:29.677016000``: UTC, nanosecond precision, as ClickHouse prints a DateTime64(9)."""
    seconds, nanos = divmod(int(unix_nano), 1_000_000_000)
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S") + f".{nanos:09d}"


def session_id_of(attrs: dict[str, str], keys: tuple[str, ...] = ("session.id",)) -> str:
    """The first of ``keys`` that is set, without its application prefix (``<app>_<uuid>`` -> ``<uuid>``).

    The same rule applies to spans and logs, so the records of a session end up under one id.
    """
    raw = next((attrs[k] for k in keys if attrs.get(k)), "")
    head, sep, tail = raw.partition("_")
    return tail if sep else raw


# A run that crosses several harnesses (a delegation from one to another) is tagged with one id by the user, on the
# resource, while each harness keeps its own session id: the shared id is the session of the run.
SHARED_SESSION_KEY = "ioc.session.id"
DEFAULT_LOG_SESSION_KEYS = ("session.id", "conversation.id")  # the SDK and Claude Code, Codex CLI


def span_rows(request: Any, session_keys: tuple[str, ...] = DEFAULT_LOG_SESSION_KEYS) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for resource_spans in request.resource_spans:
        resource = attributes(resource_spans.resource.attributes)
        service = resource.get("service.name", "")
        for scope_spans in resource_spans.scope_spans:
            for span in scope_spans.spans:
                attrs = attributes(span.attributes)
                rows.append(
                    {
                        "Timestamp": timestamp(span.start_time_unix_nano),
                        "TraceId": span.trace_id.hex(),
                        "SpanId": span.span_id.hex(),
                        "ParentSpanId": span.parent_span_id.hex(),
                        "TraceState": span.trace_state,
                        "SpanName": span.name,
                        "SpanKind": _KINDS.get(span.kind, "Unspecified"),
                        "ServiceName": service,
                        "ResourceAttributes": resource,
                        "ScopeName": scope_spans.scope.name,
                        "ScopeVersion": scope_spans.scope.version,
                        "SpanAttributes": attrs,
                        "Duration": str(max(0, span.end_time_unix_nano - span.start_time_unix_nano)),
                        "StatusCode": _STATUS.get(span.status.code, "Unset"),
                        "StatusMessage": span.status.message,
                        "Events.Timestamp": [timestamp(e.time_unix_nano) for e in span.events],
                        "Events.Name": [e.name for e in span.events],
                        "Events.Attributes": [attributes(e.attributes) for e in span.events],
                        "Links.TraceId": [link.trace_id.hex() for link in span.links],
                        "Links.SpanId": [link.span_id.hex() for link in span.links],
                        "Links.TraceState": [link.trace_state for link in span.links],
                        "Links.Attributes": [attributes(link.attributes) for link in span.links],
                        "application_id": attrs.get("application_id", ""),
                        "session_id": session_id_of(attrs, session_keys) or session_id_of(resource, session_keys),
                        "shared_session_id": resource.get(SHARED_SESSION_KEY, ""),
                        "agent_id": attrs.get("agent_id", ""),
                    }
                )
    return rows


def log_rows(request: Any, session_keys: tuple[str, ...] = DEFAULT_LOG_SESSION_KEYS) -> list[dict[str, Any]]:
    """OTLP log records -> rows of the collector's ``otel_logs`` table, plus the ``session_id`` they belong to.

    The session is looked up in the attributes of the record, then in those of its resource.
    """
    rows: list[dict[str, Any]] = []
    for resource_logs in request.resource_logs:
        resource = attributes(resource_logs.resource.attributes)
        for scope_logs in resource_logs.scope_logs:
            scope_attrs = attributes(scope_logs.scope.attributes)
            for record in scope_logs.log_records:
                attrs = attributes(record.attributes)
                nanos = record.time_unix_nano or record.observed_time_unix_nano
                rows.append(
                    {
                        "Timestamp": timestamp(nanos),
                        "TraceId": record.trace_id.hex(),
                        "SpanId": record.span_id.hex(),
                        "TraceFlags": record.flags,
                        "SeverityText": record.severity_text,
                        "SeverityNumber": record.severity_number,
                        "ServiceName": resource.get("service.name", ""),
                        "Body": _value(record.body),
                        "ResourceAttributes": resource,
                        "ScopeName": scope_logs.scope.name,
                        "ScopeVersion": scope_logs.scope.version,
                        "ScopeAttributes": scope_attrs,
                        "LogAttributes": attrs,
                        "EventName": record.event_name or attrs.get("event.name", ""),
                        "session_id": session_id_of(attrs, session_keys) or session_id_of(resource, session_keys),
                        "shared_session_id": resource.get(SHARED_SESSION_KEY, ""),
                    }
                )
    return rows
