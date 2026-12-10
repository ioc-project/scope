"""``--save-result`` of the worker CLI: queue-style input, result saved as JSON. No KG, no LLM."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from symbolic_extractor.extractor import SymbolicExtractor
from symbolic_extractor.models import ExtractionRequest, SessionData, SessionTrajectory

from symbolic_extractor_worker import cli, local_run
from symbolic_extractor_worker.local_run import LocalRun, run_live, run_local
from symbolic_extractor_worker.worker import SymbolicExtractorWorker

DATA = SessionData(
    session_id="s1", input_text="Find the capital of Australia.", output_text="Canberra."
)
TRAJECTORY = SessionTrajectory(session_id="s1", steps=[])


@pytest.fixture
def worker(monkeypatch):
    """A worker that reads a fixed session and builds a pipeline without extractors."""
    worker = SymbolicExtractorWorker("amqp://x", "in", same_claims=False)
    worker.fetched, worker.options = [], []

    def fetch_session(session_id):
        worker.fetched.append(session_id)
        if session_id == "bad":
            raise RuntimeError("not in the KG")
        return SessionData(session_id=session_id), TRAJECTORY.model_copy(
            update={"session_id": session_id}
        )

    def new_pipeline(**options):
        worker.options.append(options)
        return SymbolicExtractor()

    monkeypatch.setattr(worker, "fetch_session", fetch_session)
    monkeypatch.setattr(worker, "new_pipeline", new_pipeline)
    monkeypatch.setattr(local_run, "CLAIMS_GRAPH", Path("/no/such/claims_graph.py"))
    return worker


def test_the_result_and_trajectory_are_saved_where_the_claims_graph_reads_them(worker, tmp_path):
    [path] = run_local(worker, '{"session_id": "s1"}', LocalRun(directory=tmp_path))

    assert path == tmp_path / "output" / "s1.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["session_id"] == "s1" and "edges" in result  # claims_graph.py refuses no edges
    assert (tmp_path / "input" / "trajectory_s1.json").exists()
    assert worker.fetched == ["s1"]


def test_the_input_is_a_file_or_a_batch_like_for_every_worker(worker, tmp_path):
    message_file = tmp_path / "msg.json"
    message_file.write_text(
        json.dumps([{"session_id": "a"}, {"session_id": "b"}]), encoding="utf-8"
    )

    paths = run_local(worker, str(message_file), LocalRun(directory=tmp_path / "out"))

    assert [p.name for p in paths] == ["a.json", "b.json"]


def test_a_failed_session_does_not_stop_the_others_and_is_reported(worker, tmp_path):
    batch = json.dumps([{"session_id": "bad"}, {"session_id": "s1"}])

    with pytest.raises(RuntimeError, match="bad"):
        run_local(worker, batch, LocalRun(directory=tmp_path))

    assert (tmp_path / "output" / "s1.json").exists()


def test_the_pipeline_options_are_passed_on(worker, tmp_path):
    options = {"match_input_facts": False, "same_claim_threshold": 0.5}

    run_local(worker, '{"session_id": "s1"}', LocalRun(directory=tmp_path, pipeline=options))

    assert worker.options == [options]


def test_live_gives_the_same_nodes_as_the_session_run():
    request = ExtractionRequest(session_id="s1")
    whole = SymbolicExtractor().process(DATA, trajectory=TRAJECTORY)

    live = run_live(SymbolicExtractor(), DATA, request, TRAJECTORY)

    assert [n.node_type for n in live.nodes] == [n.node_type for n in whole.nodes]


def test_the_cli_saves_instead_of_writing_to_the_kg(worker, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_build_worker", lambda **kwargs: worker)
    message = tmp_path / "msg.json"
    message.write_text('{"session_id": "s1"}', encoding="utf-8")

    outcome = CliRunner().invoke(
        cli.main,
        [
            "--run-once",
            "--input", str(message),
            "--save-result", str(tmp_path / "run"),
            "--no-fact-match",
            "--rabbitmq-url", "amqp://x",
        ],
    )  # fmt: skip

    assert outcome.exit_code == 0, outcome.output
    assert (tmp_path / "run" / "output" / "s1.json").exists()
    assert worker.options[0]["match_input_facts"] is False


def test_run_once_without_save_result_still_needs_an_output(tmp_path):
    message = tmp_path / "msg.json"
    message.write_text('{"session_id": "s1"}', encoding="utf-8")

    outcome = CliRunner().invoke(
        cli.main, ["--run-once", "--input", str(message), "--rabbitmq-url", "amqp://x"]
    )

    assert outcome.exit_code != 0
