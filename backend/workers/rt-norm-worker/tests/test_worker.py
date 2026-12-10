#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

import json

from click.testing import CliRunner
from norm import InMemoryGraph

from rt_norm_worker.cli import main
from rt_norm_worker.store import Neo4jStore
from rt_norm_worker.worker import read_records, run

SPAN = {
    "Timestamp": "2026-07-09 12:00:00.000000000",
    "SpanId": "span-1",
    "ParentSpanId": "",
    "SpanName": "concierge.agent",
    "Duration": 1_000_000_000,
    "SpanAttributes": {"application_id": "app", "session.id": "app_s1", "agent_id": "concierge"},
}


class FakeDB:
    def __init__(self):
        self.commands = []

    def execute_command(self, command, params=None):
        self.commands.append((command, params))


def test_read_records(tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps([{"SpanId": "a"}, {"SpanId": "b"}]))
    assert list(read_records(f)) == [{"SpanId": "a"}, {"SpanId": "b"}]


def test_run_writes_each_span_to_graph(tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps([SPAN]))
    graph = InMemoryGraph()
    assert run(graph, f) == 1
    assert any(node_type == "AgentCall" for node_type, _ in graph.nodes)
    assert graph.edges


def test_cli_only_requires_rules_file_when_rules_are_enabled(tmp_path):
    traces = tmp_path / "traces.json"
    traces.write_text(json.dumps([SPAN]))
    missing_rules = tmp_path / "missing.yaml"
    args = ["--dry-run", "--input", str(traces), "--rules", str(missing_rules)]
    runner = CliRunner()

    disabled = runner.invoke(main, [*args, "--no-rules"])
    assert disabled.exit_code == 0, disabled.output
    assert "nodes" in disabled.output

    enabled = runner.invoke(main, args)
    assert enabled.exit_code == 2
    assert "Invalid value for --rules" in enabled.output


def test_neo4j_store_writes_delta(tmp_path):
    db = FakeDB()
    db.execute = lambda query, params=None: []  # nothing stored yet
    f = tmp_path / "t.json"
    f.write_text(json.dumps([SPAN]))
    assert run(Neo4jStore(db), f) == 1
    assert any("AgentCall" in c for c, _ in db.commands if c.startswith("MERGE (n:"))
    assert any("MERGE (a)-[r:" in c for c, _ in db.commands)


def test_existing_nodes_accept_corrected_start_and_end_time():
    db = FakeDB()
    Neo4jStore(db)._upsert_node(
        {"node_type": "AgentCall", "id": "x", "startTime": 1.0, "endTime": 2.0, "name": "n"}
    )
    _, params = db.commands[0]
    assert params["props"]["startTime"] == 1.0
    assert params["props"]["endTime"] == 2.0
    assert params["props"]["name"] == "n"
    assert "SET n += $props" in db.commands[0][0]
