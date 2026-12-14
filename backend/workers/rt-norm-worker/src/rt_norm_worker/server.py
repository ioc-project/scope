#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""OTLP/HTTP receiver. The collector's ``otlphttp`` exporter posts to /v1/traces and /v1/logs.

The server handles one request at a time, on purpose: the fact store is read and written
without locks, so rows must reach the engine in sequence."""

from __future__ import annotations

import gzip
import logging
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceResponse,
)

from .otlp import decode_logs, decode_traces
from .pipeline import Pipeline

log = logging.getLogger("rt_norm")
MAX_BODY = 64 * 1024 * 1024


def make_server(host: str, port: int, pipeline: Pipeline) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            log.debug(format, *args)

        def _reply(
            self, status: int, body: bytes = b"", content_type: str = "application/json"
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/healthz":
                self._reply(200, b'{"status":"ok"}')
            else:
                self._reply(404)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._reply(413)
            body = self.rfile.read(length)
            try:
                encoding = (self.headers.get("Content-Encoding") or "").lower()
                if encoding == "gzip":
                    body = gzip.decompress(body)
                elif encoding == "deflate":
                    body = zlib.decompress(body)
                elif encoding not in ("", "identity"):
                    return self._reply(415)
            except (OSError, zlib.error):
                return self._reply(400)
            content_type = (
                self.headers.get("Content-Type") or "application/x-protobuf"
            ).lower()
            as_json = "json" in content_type
            route = self.path.split("?", 1)[0]
            try:
                if route == "/v1/traces":
                    rows, kind, empty = (
                        decode_traces(body, content_type),
                        "trace",
                        ExportTraceServiceResponse(),
                    )
                elif route == "/v1/logs":
                    rows, kind, empty = (
                        decode_logs(body, content_type),
                        "log",
                        ExportLogsServiceResponse(),
                    )
                elif (
                    route == "/v1/metrics"
                ):  # accepted and ignored: norm reads no metrics
                    return self._ok(b"{}" if as_json else b"", as_json)
                else:
                    return self._reply(404)
            except (DecodeError, ValueError, KeyError) as error:
                log.warning("bad OTLP payload on %s: %s", route, error)
                return self._reply(400)
            try:
                pipeline.handle(kind, rows)
            except (
                Exception
            ):  # the store is unreachable: let the collector retry the batch
                log.exception("could not normalize a batch")
                return self._reply(503)
            self._ok(b"{}" if as_json else empty.SerializeToString(), as_json)

        def _ok(self, body: bytes, as_json: bool) -> None:
            self._reply(
                200, body, "application/json" if as_json else "application/x-protobuf"
            )

    return HTTPServer((host, port), Handler)
