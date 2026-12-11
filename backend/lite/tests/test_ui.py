#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The dashboard server: the API and the built Lite UI on one port."""

import json
import socket
import urllib.error
import urllib.request

import pytest
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from scope_lite import ui
from scope_lite.config import LiteConfig


def get(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read().decode(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(), dict(exc.headers)


@pytest.fixture
def dist(tmp_path):
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<html><head><title>x</title></head><body>app</body></html>")
    (root / "assets" / "app.js").write_text("console.log(1)")
    return root


def fake_api(config):
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"])

    @app.get("/api/v1/ping")
    def ping():
        return {"pong": True}

    ui.restrict_cors(app, config.ui_origins)
    app.mount("/", ui.spa_files(ui.resolve_ui_dir(config)), name="lite-ui")
    return app


@pytest.fixture
def server(tmp_path, dist):
    config = LiteConfig(home=tmp_path, ui="on", ui_port=0, ui_dir=dist)
    server = ui.UiServer(config, app_factory=fake_api)
    server.start()
    assert server.started
    yield server
    server.stop()


def test_the_page_comes_with_the_address_of_the_api(server):
    status, body, _ = get(server.url() + "/")
    assert status == 200 and 'window.restApiUrl="/api/v1"' in body and "app</body>" in body
    assert body.index("restApiUrl") < body.index("<title>")  # before the app's own scripts


def test_files_are_served_and_the_routes_of_the_app_get_its_page(server):
    assert get(server.url() + "/assets/app.js")[:2] == (200, "console.log(1)")
    status, body, _ = get(server.url() + "/applications/some-app/sessions")
    assert status == 200 and "restApiUrl" in body
    assert get(server.url() + "/assets/missing.js")[0] == 404  # a file that is not there is not a page


def test_the_api_is_served_next_to_the_page(server):
    assert json.loads(get(server.url() + "/api/v1/ping")[1]) == {"pong": True}


def test_no_other_site_can_read_the_api_from_a_browser(server):
    _, _, headers = get(server.url() + "/api/v1/ping", {"Origin": "https://example.org"})
    assert "access-control-allow-origin" not in {k.lower() for k in headers}


def test_an_origin_can_be_allowed(tmp_path, dist):
    config = LiteConfig(home=tmp_path, ui="on", ui_port=0, ui_dir=dist, ui_origins=("http://localhost:3000",))
    server = ui.UiServer(config, app_factory=fake_api)
    server.start()
    try:
        _, _, headers = get(server.url() + "/api/v1/ping", {"Origin": "http://localhost:3000"})
        assert headers.get("access-control-allow-origin") == "http://localhost:3000"
    finally:
        server.stop()


def test_a_port_in_use_does_not_stop_the_daemon(tmp_path, dist):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        config = LiteConfig(home=tmp_path, ui="on", ui_port=taken.getsockname()[1], ui_dir=dist)
        server = ui.UiServer(config, app_factory=fake_api)
        server.start(wait=5)
        assert not server.started and server.url() is None
        server.stop()


def test_it_is_off_unless_asked(tmp_path):
    server = ui.UiServer(LiteConfig(home=tmp_path))
    server.start()
    assert not server.started and server.url() is None


def test_the_ui_dir_is_the_setting_else_the_checkout(tmp_path, dist, monkeypatch):
    monkeypatch.setattr(ui, "packaged_ui_dir", lambda: tmp_path / "no-wheel-ui")
    assert ui.resolve_ui_dir(LiteConfig(home=tmp_path, ui_dir=dist)) == dist
    assert ui.resolve_ui_dir(LiteConfig(home=tmp_path, ui_dir=tmp_path / "nothing")) in (None, ui.default_ui_dir())


def test_the_page_is_made_even_without_a_head(tmp_path):
    (tmp_path / "index.html").write_text("<body>app</body>")
    assert ui.index_html(tmp_path).startswith('<script>window.restApiUrl="/api/v1";</script>')


def test_the_topology_of_an_application_comes_from_the_graph_without_clickhouse():
    from unittest.mock import MagicMock

    from scope.api import create_app
    from scope.api.api_v1.endpoints.applications import _client

    app = create_app()
    ui.without_declared_topology(app)
    override = app.dependency_overrides[_client]
    client = override(db=MagicMock(name="graph"))
    assert client.get_application_topology(application_id="app") == {}  # so the route goes on to the graph
    assert callable(client.get_application_structural_topology)  # and what the route then asks of it is the client's


def test_a_packaged_ui_is_used_before_the_checkout_build(tmp_path, monkeypatch):
    packaged = tmp_path / "ui_dist"
    packaged.mkdir()
    (packaged / "index.html").write_text("<html><head></head></html>")
    monkeypatch.setattr(ui, "packaged_ui_dir", lambda: packaged)
    assert ui.resolve_ui_dir(LiteConfig(home=tmp_path)) == packaged
    other = tmp_path / "mine"
    other.mkdir()
    (other / "index.html").write_text("<html></html>")
    assert ui.resolve_ui_dir(LiteConfig(home=tmp_path, ui_dir=other)) == other
