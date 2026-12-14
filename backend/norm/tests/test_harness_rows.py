#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import json
import random
from collections import Counter
from pathlib import Path

import pytest

from norm import (
    JsonlRowSource,
    MemoryStore,
    RowNormalizer,
    load_otel_export,
    normalize_harness,
    read_jsonl,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return load_otel_export(FIXTURES / f"harness_{name}.jsonl")


@pytest.fixture
def capture():
    return {
        "traces": fixture("claude_traces") + fixture("agentbridge_traces"),
        "logs": fixture("claude_logs") + fixture("codex_logs"),
    }


def batch(capture, **kwargs):
    replay = normalize_harness("c", traces=capture["traces"], logs=capture["logs"], **kwargs)
    return (
        {n["id"]: n for n in replay.nodes},
        {(e["edge_type"], e["from_id"], e["to_id"]): e for e in replay.edges},
    )


def stream(capture, store, rows, *, every=1):
    stats = Counter()
    for n, (kind, row) in enumerate(rows, 1):
        # A new RowNormalizer per row: nothing but the store carries over.
        RowNormalizer("c", store, stats=stats).feed(kind, row, reconcile=n % every == 0)
    RowNormalizer("c", store, stats=stats).finish()
    return stats


def rows_of(capture):
    return [("trace", r) for r in capture["traces"]] + [("log", r) for r in capture["logs"]]


def test_row_by_row_graph_equals_batch_graph(capture):
    store = MemoryStore()
    stream(capture, store, rows_of(capture))
    nodes, edges = batch(capture, include_content=True)
    assert store.graph_nodes == nodes
    assert store.graph_edges == edges


def test_final_graph_does_not_depend_on_row_order(capture):
    rows = rows_of(capture)
    shuffled = rows[:]
    random.Random(7).shuffle(shuffled)
    first, second = MemoryStore(), MemoryStore()
    stream(capture, first, rows)
    stream(capture, second, shuffled)
    assert first.graph_nodes == second.graph_nodes
    assert first.graph_edges == second.graph_edges


def test_reconciling_in_groups_gives_the_same_graph(capture):
    every_row, grouped = MemoryStore(), MemoryStore()
    stream(capture, every_row, rows_of(capture))
    stream(capture, grouped, rows_of(capture), every=5)
    assert every_row.graph_nodes == grouped.graph_nodes
    assert every_row.graph_edges == grouped.graph_edges


def test_feeding_a_row_twice_changes_nothing(capture):
    store = MemoryStore()
    rows = rows_of(capture)
    stream(capture, store, rows)
    before = (dict(store.graph_nodes), dict(store.graph_edges))
    stream(capture, store, rows)
    assert (store.graph_nodes, store.graph_edges) == before


def test_a_later_row_updates_nodes_in_place_and_removes_replaced_ones(capture):
    store = MemoryStore()
    stats = stream(capture, store, rows_of(capture))
    # Early rows produce incomplete nodes that later rows fill, or replace under a new id.
    assert stats["nodes_updated"] + stats["nodes_removed"] > 0
    assert stats["final_nodes"] == len(store.graph_nodes)
    assert stats["final_edges"] == len(store.graph_edges)


def test_finish_drops_the_staged_rows_but_keeps_the_graph(capture):
    store = MemoryStore()
    stream(capture, store, rows_of(capture))
    assert store.rows == {} and store.manifests == {}
    assert store.graph_nodes


def test_unknown_row_kind_is_rejected():
    with pytest.raises(ValueError):
        RowNormalizer("c", MemoryStore()).feed("metric", {})


class FileStore(MemoryStore):
    """Rows come from the input file itself; staging copies nothing."""

    def __init__(self, source):
        super().__init__()
        self.source = source

    def stage(self, capture, kind, key, row):
        return None

    def staged(self, capture):
        return self.source.rows()


def test_the_input_file_is_the_only_source_of_rows(capture, tmp_path):
    path = tmp_path / "input.jsonl"
    rows = rows_of(capture)
    path.write_text(
        json.dumps({"run_id": "r1"}) + "\n" + "".join(json.dumps(r) + "\n" for _, r in rows)
    )
    run_id, stream_rows = read_jsonl(path)
    assert run_id == "r1"
    assert [kind for kind, _ in stream_rows] == [kind for kind, _ in rows]

    source = JsonlRowSource(path, upto=0)
    store = FileStore(source)
    for n, (kind, row) in enumerate(rows, 1):
        source.upto = n  # only the first n rows of the file have arrived
        RowNormalizer("c", store).feed(kind, row)
    RowNormalizer("c", store).finish()

    nodes, edges = batch(capture, include_content=True)
    assert store.graph_nodes == nodes
    assert store.graph_edges == edges
    assert store.rows == {}  # no row was ever copied into the store


def test_the_source_returns_only_the_rows_that_have_arrived(capture, tmp_path):
    path = tmp_path / "input.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for _, r in rows_of(capture)))
    source = JsonlRowSource(path, upto=3)
    traces, logs = source.rows()
    assert len(traces) + len(logs) == 3
