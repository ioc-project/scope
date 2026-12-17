#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""OTLP/gRPC receiver: the collector's standard ``otlp`` exporter sends here.

It feeds the same ``Receiver.submit`` as the HTTP endpoint, so the queue, the debug dump and
the ordering rules are shared. Rows reach the engine one request at a time (the pipeline's
lock), whichever transport they came from."""

from __future__ import annotations

import logging
import queue
from concurrent import futures

import grpc
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2_grpc
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2_grpc
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2_grpc
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceResponse,
)

from .otlp import decode_logs, decode_traces
from .server import Receiver

log = logging.getLogger("rt_norm")
PROTOBUF = "application/x-protobuf"
MAX_MESSAGE = 64 * 1024 * 1024


def _submit(
    receiver: Receiver, route: str, kind: str, decode, request, context
) -> None:
    try:
        rows = decode(request.SerializeToString(), PROTOBUF)
    except (DecodeError, ValueError, KeyError) as error:
        log.warning("bad OTLP payload on %s: %s", route, error)
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "bad OTLP payload")
    try:
        receiver.submit(route, kind, rows)
    except queue.Full:
        log.warning("queue full: asking the sender to retry")
        context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "queue full")
    except Exception:  # the store is unreachable: let the collector retry the batch
        log.exception("could not normalize a batch")
        context.abort(grpc.StatusCode.UNAVAILABLE, "could not normalize the batch")


class _Traces(trace_service_pb2_grpc.TraceServiceServicer):
    def __init__(self, receiver: Receiver) -> None:
        self.receiver = receiver

    def Export(self, request, context):  # noqa: N802
        _submit(self.receiver, "grpc:traces", "trace", decode_traces, request, context)
        return ExportTraceServiceResponse()


class _Logs(logs_service_pb2_grpc.LogsServiceServicer):
    def __init__(self, receiver: Receiver) -> None:
        self.receiver = receiver

    def Export(self, request, context):  # noqa: N802
        _submit(self.receiver, "grpc:logs", "log", decode_logs, request, context)
        return ExportLogsServiceResponse()


class _Metrics(metrics_service_pb2_grpc.MetricsServiceServicer):
    def Export(self, request, context):  # noqa: N802 - accepted and ignored: norm reads no metrics
        return ExportMetricsServiceResponse()


def make_grpc_server(host: str, port: int, receiver: Receiver) -> grpc.Server:
    """A started-later gRPC server; ``port`` 0 picks a free one (``server.port``)."""
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="rt-norm-grpc"),
        options=[("grpc.max_receive_message_length", MAX_MESSAGE)],
    )
    trace_service_pb2_grpc.add_TraceServiceServicer_to_server(_Traces(receiver), server)
    logs_service_pb2_grpc.add_LogsServiceServicer_to_server(_Logs(receiver), server)
    metrics_service_pb2_grpc.add_MetricsServiceServicer_to_server(_Metrics(), server)
    server.port = server.add_insecure_port(f"{host}:{port}")
    if not server.port:
        raise OSError(f"could not listen on {host}:{port}")
    return server
