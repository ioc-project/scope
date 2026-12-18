#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""OTLP/HTTP receiver (``POST /v1/traces``, ``/v1/logs``, ``/v1/metrics``; protobuf or JSON, optionally gzip) and health.

Spans are the input of the pipeline, logs are spooled per session as context, metrics are accepted and dropped.

Standard library only: a threaded HTTP server is plenty for an application's trace export and costs no extra
dependency.
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from scope_lite import otlp
from scope_lite.ingest import SessionTracker

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 64 * 1024 * 1024
ROUTES = ("/v1/traces", "/v1/logs", "/v1/metrics")


class Receiver:
    def __init__(
        self,
        tracker: SessionTracker,
        host: str = "127.0.0.1",
        port: int = 4318,
        health: Callable[[], dict] | None = None,
    ):
        self.tracker = tracker
        self.health = health or (lambda: {"status": "ok"})
        self._server = ThreadingHTTPServer((host, port), self._handler())
        self._server.daemon_threads = True
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._server.serve_forever, name="lite-otlp", daemon=True)
        self._thread.start()
        logger.info("OTLP/HTTP receiver listening on %s:%d", *self.address)

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread:
            self._thread.join(timeout=5)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # route access logs to logging
                logger.debug("%s - %s", self.address_string(), fmt % args)

            def _reply(self, status: int, payload: dict | bytes, content_type: str = "application/json") -> None:
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path in ("/healthz", "/health"):
                    self._reply(200, receiver.health())
                else:
                    self._reply(404, {"error": "not found"})

            def do_POST(self) -> None:
                route = self.path.split("?")[0]
                if route not in ROUTES:
                    return self._reply(404, {"error": "served: " + ", ".join(ROUTES)})
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > MAX_BODY_BYTES:  # an empty body is a valid, empty protobuf export
                    return self._reply(413, {"error": "bad body size"})
                body = self.rfile.read(length)
                content_type = self.headers.get("Content-Type", "application/x-protobuf")
                try:
                    if route == "/v1/metrics":  # accepted so that exporters stay quiet; nothing here uses metrics
                        receiver.tracker.metrics_ignored += 1
                    else:
                        message = ExportTraceServiceRequest if route == "/v1/traces" else ExportLogsServiceRequest
                        request = otlp.parse_request(
                            body, content_type, self.headers.get("Content-Encoding", ""), message
                        )
                        if route == "/v1/traces":
                            receiver.tracker.add(otlp.span_rows(request, receiver.tracker.log_session_keys))
                        else:
                            receiver.tracker.add_logs(otlp.log_rows(request, receiver.tracker.log_session_keys))
                except otlp.BadRequest as exc:
                    return self._reply(400, {"error": str(exc)})
                except Exception:
                    logger.exception("could not store an export on %s", route)
                    return self._reply(500, {"error": "could not store the export"})
                if "json" in content_type.lower():
                    self._reply(200, {})
                else:  # an empty Export...ServiceResponse
                    self._reply(200, b"", "application/x-protobuf")

        return Handler
