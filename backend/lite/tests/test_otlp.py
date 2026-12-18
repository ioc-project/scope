#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import gzip
import json

import pytest
from norm import normalize
from otlp_helpers import export_rows, request_from

from scope_lite import otlp


def test_rows_normalize_like_the_collector_export():
    rows = export_rows()
    converted = otlp.span_rows(otlp.parse_request(request_from(rows).SerializeToString()))
    assert len(converted) == len(rows)
    nodes, edges = normalize(converted)
    assert (len(nodes), len(edges)) == (173, 572)  # the baseline of the ClickHouse-shaped export
    assert {r["session_id"] for r in converted} == {r["session_id"] for r in rows}


def test_row_fields_match_the_export():
    rows = export_rows()
    converted = otlp.span_rows(otlp.parse_request(request_from(rows).SerializeToString()))
    for original, got in zip(rows, converted):
        for key in (
            "Timestamp",
            "SpanId",
            "ParentSpanId",
            "SpanName",
            "ServiceName",
            "Duration",
            "StatusCode",
            "SpanKind",
        ):
            assert got[key] == original[key], key
        assert got["SpanAttributes"] == original["SpanAttributes"]


def test_session_id_rule():
    assert otlp.session_id_of({"session.id": "my-app_1234"}) == "1234"
    assert otlp.session_id_of({"session.id": "plain"}) == "plain"
    assert otlp.session_id_of({}) == ""


def test_gzip_and_json_bodies():
    rows = export_rows()[:3]
    request = request_from(rows)
    assert len(otlp.span_rows(otlp.parse_request(gzip.compress(request.SerializeToString()), encoding="gzip"))) == 3
    doc = json.loads(otlp.json_format.MessageToJson(request))
    for span in doc["resourceSpans"][0]["scopeSpans"][0]["spans"]:  # OTLP/JSON ids are hex, not base64
        for key in ("traceId", "spanId", "parentSpanId"):
            if span.get(key):
                span[key] = __import__("base64").b64decode(span[key]).hex()
    parsed = otlp.span_rows(otlp.parse_request(json.dumps(doc).encode(), "application/json"))
    assert [r["SpanId"] for r in parsed] == [r["SpanId"] for r in rows]


@pytest.mark.parametrize(
    "body,ctype",
    [(b"\x00garbage", "application/x-protobuf"), (b"{nope", "application/json"), (b"[]", "application/json")],
)
def test_bad_bodies_are_rejected(body, ctype):
    with pytest.raises(otlp.BadRequest):
        otlp.parse_request(body, ctype)
