#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""OTLP/gRPC receiver: ``TraceService``, ``LogsService`` and ``MetricsService`` (metrics are accepted and dropped).

It feeds the same ``SessionTracker`` as the HTTP receiver. gRPC compression (gzip) is handled by the library.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

import grpc
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2, logs_service_pb2_grpc
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2, metrics_service_pb2_grpc
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc

from scope_lite import otlp
from scope_lite.ingest import SessionTracker
from scope_lite.receiver import MAX_BODY_BYTES

logger = logging.getLogger(__name__)


class _TraceService(trace_service_pb2_grpc.TraceServiceServicer):
    def __init__(self, tracker: SessionTracker):
        self.tracker = tracker

    def Export(self, request, context):  # noqa: N802 - the name of the RPC
        try:
            self.tracker.add(otlp.span_rows(request, self.tracker.log_session_keys))
        except Exception:
            logger.exception("could not store a trace export")
            context.abort(grpc.StatusCode.INTERNAL, "could not store the spans")
        return trace_service_pb2.ExportTraceServiceResponse()


class _LogsService(logs_service_pb2_grpc.LogsServiceServicer):
    def __init__(self, tracker: SessionTracker):
        self.tracker = tracker

    def Export(self, request, context):  # noqa: N802
        try:
            self.tracker.add_logs(otlp.log_rows(request, self.tracker.log_session_keys))
        except Exception:
            logger.exception("could not store a log export")
            context.abort(grpc.StatusCode.INTERNAL, "could not store the logs")
        return logs_service_pb2.ExportLogsServiceResponse()


class _MetricsService(metrics_service_pb2_grpc.MetricsServiceServicer):
    """Accepted so that exporters stay quiet; nothing here uses metrics."""

    def __init__(self, tracker: SessionTracker):
        self.tracker = tracker

    def Export(self, request, context):  # noqa: N802
        self.tracker.metrics_ignored += 1
        return metrics_service_pb2.ExportMetricsServiceResponse()


class GrpcReceiver:
    def __init__(self, tracker: SessionTracker, host: str = "127.0.0.1", port: int = 4317, max_workers: int = 4):
        self._server = grpc.server(
            ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="lite-grpc"),
            options=[("grpc.max_receive_message_length", MAX_BODY_BYTES)],
        )
        trace_service_pb2_grpc.add_TraceServiceServicer_to_server(_TraceService(tracker), self._server)
        logs_service_pb2_grpc.add_LogsServiceServicer_to_server(_LogsService(tracker), self._server)
        metrics_service_pb2_grpc.add_MetricsServiceServicer_to_server(_MetricsService(tracker), self._server)
        self._host = host
        bound = self._server.add_insecure_port(f"{host}:{port}")
        if not bound:  # older grpcio returns 0 instead of raising
            raise OSError(f"cannot bind the OTLP/gRPC receiver to {host}:{port}")
        self._port = bound

    @property
    def address(self) -> tuple[str, int]:
        return self._host, self._port

    def start(self) -> None:
        self._server.start()
        logger.info("OTLP/gRPC receiver listening on %s:%d", *self.address)

    def stop(self, grace: float = 2.0) -> None:
        self._server.stop(grace).wait(grace + 3)
