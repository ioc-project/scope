#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import gzip
import json
import random
import threading
import urllib.error
import urllib.request

import pytest
from helpers import logs_request, traces_request
from norm import normalize_harness
from rt_norm_worker import Pipeline, decode_traces, make_server
from rt_norm_worker import MemoryFacts

CAP = "c"


def span(span_id, parent, name, *, attrs=None, native=True, start=100.0):
    attributes = {"turn_id": "t1", **(attrs or {})}
    if native:
        attributes["conversation.id"] = "conv-1"
    return {
        "Timestamp": f"2026-12-11 13:10:{int(start) % 60:02d}.000000000",
        "ServiceName": "codex_exec",
        "ResourceAttributes": {
            "ioc.session.id": "sess-1",
            "ioc.agent.id": "agent-x",
            "service.name": "codex_exec",
        },
        "TraceId": "00" * 15 + "01",
        "SpanId": span_id,
        "ParentSpanId": parent,
        "SpanName": name,
        "Duration": "1000000",
        "StatusCode": "Unset",
        "SpanAttributes": attributes,
    }


ROWS = [
    span(
        "0000000000000001",
        "0000000000000002",
        "sse_usage",
        attrs={"gen_ai.usage.input_tokens": "11", "gen_ai.usage.output_tokens": "5"},
        start=101,
    ),
    span(
        "0000000000000002",
        "0000000000000003",
        "run_sampling_request",
        attrs={"model": "gpt-x"},
        start=102,
    ),
    span("0000000000000003", "0000000000000004", "run_turn", native=False, start=103),
    span("0000000000000004", "", "session_task.turn", native=False, start=104),
]


@pytest.fixture
def served():
    facts = MemoryFacts()
    pipeline = Pipeline(CAP, facts)
    server = make_server("127.0.0.1", 0, pipeline)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", facts, pipeline
    server.shutdown()
    server.server_close()


def post(base, path, body, content_type="application/x-protobuf", headers=None):
    request = urllib.request.Request(
        base + path,
        data=body,
        headers={"Content-Type": content_type, **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def batch(rows):
    replay = normalize_harness(CAP, traces=rows, include_content=True)
    # A live feed says "running"; the batch says "done" (see test_expiry for the switch).
    for node in replay.nodes:
        if node["node_type"] == "Session":
            node["status"] = "running"
    return {n["id"]: n for n in replay.nodes}, {
        (e["edge_type"], e["from_id"], e["to_id"]): e for e in replay.edges
    }


def test_each_span_sent_alone_builds_the_batch_graph(served):
    base, facts, _ = served
    for row in ROWS:
        assert post(base, "/v1/traces", traces_request([row]))[0] == 200
    nodes, edges = batch(ROWS)
    assert nodes and facts.graph_nodes == nodes and facts.graph_edges == edges


def test_spans_arriving_in_any_order_build_the_same_graph():
    facts = MemoryFacts()
    server = make_server("127.0.0.1", 0, Pipeline(CAP, facts))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    shuffled = list(ROWS)
    random.Random(3).shuffle(shuffled)
    for row in shuffled:
        post(base, "/v1/traces", traces_request([row]))
    server.shutdown()
    server.server_close()
    nodes, edges = batch(ROWS)
    assert facts.graph_nodes == nodes and facts.graph_edges == edges


def test_one_request_with_many_spans_and_gzip(served):
    base, facts, _ = served
    status, _ = post(
        base,
        "/v1/traces",
        gzip.compress(traces_request(ROWS)),
        headers={"Content-Encoding": "gzip"},
    )
    assert status == 200
    assert facts.graph_nodes == batch(ROWS)[0]


def test_a_span_in_a_request_is_decoded_children_first():
    rows = decode_traces(traces_request(ROWS))
    assert [r["SpanId"][-1] for r in rows] == ["1", "2", "3", "4"]  # by end time
    assert rows[0]["SpanAttributes"]["gen_ai.usage.input_tokens"] == "11"
    assert rows[0]["ServiceName"] == "codex_exec" and rows[0]["Duration"] == "1000000"


def test_json_encoding_is_accepted(served):
    base, facts, _ = served
    body = json.dumps(
        {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {
                                "key": "service.name",
                                "value": {"stringValue": "codex_exec"},
                            },
                            {"key": "ioc.session.id", "value": {"stringValue": "s"}},
                        ]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": "0" * 31 + "1",
                                    "spanId": "0" * 15 + "1",
                                    "name": "run_sampling_request",
                                    "startTimeUnixNano": "1796000000000000000",
                                    "endTimeUnixNano": "1796000001000000000",
                                    "attributes": [
                                        {
                                            "key": "turn_id",
                                            "value": {"stringValue": "t"},
                                        },
                                        {
                                            "key": "conversation.id",
                                            "value": {"stringValue": "c1"},
                                        },
                                        {"key": "n", "value": {"intValue": "5"}},
                                    ],
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    ).encode()
    status, reply = post(base, "/v1/traces", body, "application/json")
    assert (status, reply) == (200, b"{}")
    assert any(n["node_type"] == "LLMCall" for n in facts.graph_nodes.values())


def test_logs_and_metrics_and_bad_payloads(served):
    base, facts, pipeline = served
    log = {
        "Timestamp": "2026-12-11 13:10:00.000000000",
        "Body": "x",
        "ServiceName": "codex_exec",
        "ResourceAttributes": {
            "service.name": "codex_exec",
            "ioc.session.id": "sess-1",
        },
        "LogAttributes": {
            "event.name": "codex.user_prompt",
            "conversation.id": "conv-1",
            "turn.id": "t1",
            "prompt": "hello",
        },
    }
    assert post(base, "/v1/logs", logs_request([log]))[0] == 200
    assert pipeline.stats["logs"] == 1
    assert post(base, "/v1/metrics", b"")[0] == 200
    assert post(base, "/v1/traces", b"\xff\xff not protobuf")[0] == 400
    assert post(base, "/v1/nothing", b"")[0] == 404


def test_queue_answers_at_once_and_builds_the_batch_graph():
    facts = MemoryFacts()
    server = make_server("127.0.0.1", 0, Pipeline(CAP, facts), queue_size=100)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    for row in ROWS:
        assert post(base, "/v1/traces", traces_request([row]))[0] == 200
    server.shutdown()
    server.drain()
    nodes, edges = batch(ROWS)
    assert nodes and facts.graph_nodes == nodes and facts.graph_edges == edges


def test_grpc_export_builds_the_batch_graph():
    import grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2_grpc
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )
    from rt_norm_worker.grpc_server import make_grpc_server

    facts = MemoryFacts()
    receiver = make_server("127.0.0.1", 0, Pipeline(CAP, facts))
    server = make_grpc_server("127.0.0.1", 0, receiver)
    server.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{server.port}") as channel:
            stub = trace_service_pb2_grpc.TraceServiceStub(channel)
            for row in ROWS:
                request = ExportTraceServiceRequest.FromString(traces_request([row]))
                stub.Export(request, timeout=10)
    finally:
        server.stop(0)
        receiver.server_close()
    nodes, edges = batch(ROWS)
    assert nodes and facts.graph_nodes == nodes and facts.graph_edges == edges
