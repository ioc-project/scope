#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The dashboard: the SCOPE API and the built Lite UI (``lite-ui``), served from one port by a thread of the daemon.

The API is the one of the full deployment (``scope.api``), on the graph database the daemon writes to. It needs
neither ClickHouse nor Redis: the routes the Lite UI calls read the graph, except the static topology.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends

# The API caches responses in Redis, which a laptop does not run. Read when the API's settings are first imported.
os.environ.setdefault("CACHE_ENABLED", "false")

from scope_lite.config import LiteConfig  # noqa: E402

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
BUILD_HELP = "cd lite-ui && corepack enable && yarn install --immutable && yarn build"


def packaged_ui_dir() -> Path:
    """The UI built into the wheel at release time (``scripts/bundle_ui.sh``); absent in a checkout."""
    return Path(__file__).resolve().parent / "ui_dist"


def default_ui_dir() -> Path:
    """``lite-ui/dist`` of the repository this package is installed from (a checkout), if there is one."""
    return Path(__file__).resolve().parents[4] / "lite-ui" / "dist"


def resolve_ui_dir(config: LiteConfig) -> Path | None:
    for candidate in (config.ui_dir, packaged_ui_dir(), default_ui_dir()):
        if candidate and (Path(candidate) / "index.html").is_file():
            return Path(candidate)
    return None


def index_html(directory: Path) -> str:
    """The app's page with the address of the API set, as the ``ui`` image does with nginx."""
    page = (directory / "index.html").read_text(encoding="utf-8")
    script = f'<script>window.restApiUrl="{API_PREFIX}";</script>'
    return page.replace("<head>", f"<head>{script}", 1) if "<head>" in page else script + page


def spa_files(directory: Path) -> Any:
    """Static files, and the page of the app for any path that is not a file (the routes are the app's own)."""
    from fastapi.responses import HTMLResponse
    from starlette.exceptions import HTTPException
    from starlette.staticfiles import StaticFiles

    page = index_html(directory)

    class SpaFiles(StaticFiles):
        async def get_response(self, path: str, scope: Any) -> Any:
            if path in ("", ".", "index.html"):
                return HTMLResponse(page)
            try:
                response = await super().get_response(path, scope)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                response = None
            if response is not None and response.status_code != 404:
                return response
            if "." in path.rsplit("/", 1)[-1]:  # a file that is not there
                raise HTTPException(status_code=404)
            return HTMLResponse(page)

    return SpaFiles(directory=directory)


def restrict_cors(app: Any, origins: tuple[str, ...]) -> None:
    """The API allows every origin. The page is served from the API's own address, so no other site needs it:
    one that did could read the graph (prompts and replies included) from the browser of the user."""
    from starlette.middleware.cors import CORSMiddleware

    app.user_middleware = [m for m in app.user_middleware if m.cls is not CORSMiddleware]
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(origins), allow_methods=["GET"], allow_headers=["*"])


def without_declared_topology(app: Any) -> None:
    """Serve an application's topology from the graph, as the API does when an application declared none.

    The route first looks for the graph the application declared (an attribute of its spans, a ClickHouse query)
    and falls back to the structure the knowledge graph holds. Without ClickHouse that first query is an error (the
    connection is made when the client is built) and the fallback is never reached. Here the client is built on the
    graph database, and the declared graph is an answer of nothing.
    """
    from scope.api.api_v1.endpoints.applications import _client
    from scope.api.api_v1.endpoints.helpers import get_client
    from scope.dependencies import get_neo4j_db

    class Client:
        def __init__(self, client: Any):
            self._client = client

        def __getattr__(self, name: str) -> Any:
            return getattr(self._client, name)

        def get_application_topology(self, *, application_id: str) -> dict:
            return {}

    def lite_client(db: Any = Depends(get_neo4j_db)) -> Client:  # noqa: B008
        return Client(get_client(api_client=db))

    app.dependency_overrides[_client] = lite_client


def claude_router(config: LiteConfig) -> Any:
    """The explanation of the benefits of the protocols: what the page shows (is Claude enabled, the stored
    explanation, the sessions that arrived since) and the request to write it again."""
    from fastapi import APIRouter, HTTPException, Query
    from scope.api.api_v1.endpoints.helpers import get_client
    from scope.dependencies import get_neo4j_db
    from scope.providers import SCOPECognitionProtocolReportProvider, SCOPEKGProvider

    from scope_lite import explain
    from scope_lite.claude_cli import ClaudeCLIError

    router = APIRouter(prefix=API_PREFIX)

    @router.get("/applications/{application_id}/protocol-benefits")
    def protocol_benefits(
        application_id: str,
        start_time: str = Query(""),
        end_time: str = Query(""),
        db: Any = Depends(get_neo4j_db),  # noqa: B008
    ) -> dict[str, Any]:
        return explain.current(
            config,
            get_client(api_client=db),
            SCOPECognitionProtocolReportProvider(db=db),
            application_id,
            start_time=start_time,
            end_time=end_time,
        )

    @router.post("/applications/{application_id}/protocol-benefits")
    def write_protocol_benefits(
        application_id: str,
        start_time: str = Query(""),
        end_time: str = Query(""),
        db: Any = Depends(get_neo4j_db),  # noqa: B008
    ) -> dict[str, Any]:
        try:
            return explain.explain_benefits(
                config,
                get_client(api_client=db),
                SCOPECognitionProtocolReportProvider(db=db),
                SCOPEKGProvider(db=db),
                application_id,
                start_time=start_time,
                end_time=end_time,
            )
        except explain.NotEnabled as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except explain.Busy as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except ClaudeCLIError as exc:
            logger.warning("The explanation of the protocols failed: %s", exc)
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return router


def build_app(config: LiteConfig) -> Any:
    from scope.api import create_app
    from scope.api.api_v1.endpoints.sessions import _graph_client, _session_list_client

    app = create_app()
    app.dependency_overrides[_session_list_client] = _graph_client
    without_declared_topology(app)
    app.include_router(claude_router(config))
    restrict_cors(app, config.ui_origins)
    directory = resolve_ui_dir(config)
    if directory:
        app.mount("/", spa_files(directory), name="lite-ui")
    else:
        logger.warning("The Lite UI is not built: only the API is served. To build it: %s", BUILD_HELP)
    return app


class UiServer:
    def __init__(self, config: LiteConfig, app_factory: Callable[[LiteConfig], Any] = build_app):
        self.config = config
        self._app_factory = app_factory
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self.started = False

    @property
    def enabled(self) -> bool:
        return self.config.ui == "on"

    @property
    def address(self) -> tuple[str, int] | None:
        if not self.started or self._server is None:
            return None
        sockets = [s for server in self._server.servers for s in server.sockets]
        return sockets[0].getsockname()[:2] if sockets else None

    def url(self) -> str | None:
        address = self.address
        return f"http://{address[0]}:{address[1]}" if address else None

    def start(self, wait: float = 20.0) -> None:
        if not self.enabled:
            return
        import uvicorn

        for name in ("neo4j.notifications", "neo4j.pool"):  # the server's deprecation notices, once per query
            logging.getLogger(name).setLevel(logging.ERROR)
        config = self.config
        self._server = uvicorn.Server(
            uvicorn.Config(
                self._app_factory(config),
                host=config.ui_host,
                port=config.ui_port,
                lifespan="off",  # the API's start-up creates ClickHouse tables and pings Redis
                log_level="warning",
                access_log=False,
            )
        )
        self._server.install_signal_handlers = lambda: None  # the daemon owns the signals
        self._thread = threading.Thread(target=self._run, name="lite-ui", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and self._thread.is_alive() and not self._server.started:
            time.sleep(0.05)
        self.started = bool(self._server.started)
        if self.started:
            logger.info("Dashboard on %s", self.url())
        else:
            logger.error(
                "The dashboard did not start on %s:%d (is the port taken? set SCOPE_LITE_UI_PORT, or SCOPE_LITE_UI=off)",
                config.ui_host,
                config.ui_port,
            )

    def _run(self) -> None:
        try:
            self._server.run()
        except (Exception, SystemExit):  # a port in use ends uvicorn with SystemExit
            logger.exception("The dashboard stopped")

    def stop(self, timeout: float = 5.0) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout)
        self.started = False
