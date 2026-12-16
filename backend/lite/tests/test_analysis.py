#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from types import SimpleNamespace

import pytest

from scope_lite import analysis
from scope_lite.analysis import FailureDetector, MCERunner, follow_ups
from scope_lite.config import LiteConfig
from scope_lite.scheduler import LLM


def config(tmp_path, **kw):
    return LiteConfig(home=tmp_path, **kw)


def test_neo4j_uri_resolution(monkeypatch):
    for var in ("NEO4J_URI", "NEO4J_HOST", "NEO4J_PORT"):
        monkeypatch.delenv(var, raising=False)
    assert analysis.neo4j_uri() == "bolt://localhost:7687"
    monkeypatch.setenv("NEO4J_HOST", "db")
    monkeypatch.setenv("NEO4J_PORT", "7999")
    assert analysis.neo4j_uri() == "bolt://db:7999"
    monkeypatch.setenv("NEO4J_URI", "neo4j://x:1")
    assert analysis.neo4j_uri() == "neo4j://x:1"


def test_mce_runner_builds_the_service_once(monkeypatch, tmp_path):
    built, calls = [], []

    class Service:
        def __init__(self, config_path, client_config):
            built.append((config_path, client_config))

        def process_session(self, session_id):
            calls.append(session_id)
            return [{"metric": "Duration"}]

    monkeypatch.setattr("mce.client.worker.MCEWorkerService", Service)
    monkeypatch.setenv("NEO4J_URI", "bolt://h:7687")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_MODEL_URL_MCE", raising=False)
    runner = MCERunner(config(tmp_path))
    assert runner.run("s1") and runner.run("s2")
    assert calls == ["s1", "s2"] and len(built) == 1
    assert built[0][1].kg_host == "bolt://h:7687"


class Kg:
    """A graph connector that records what is run on it, and says it deleted two reports."""

    def __init__(self, events=None):
        self.events = events if events is not None else []

    def execute(self, query, params=None):
        self.events.append(("run", query, params))
        return [{"deleted": 2}]


def rule_finding(code, rule="R"):
    return SimpleNamespace(failure=code, rule=rule)


def patch_detection(monkeypatch, findings=(), has_elements=True, missing=False):
    """The graph reads and writes and the rules of the detection step, replaced."""
    from scope.core.exceptions import NotFoundError

    reports = []

    def read(kg, sid, edge_types):
        if missing:
            raise NotFoundError("no state")
        return {"nodes": [], "edges": [], "trajectory": {"steps": []}}

    class Engine:
        graph = object()

        def __init__(self, sid):
            pass

        def process(self, delta):
            return list(findings)

        def finalize(self):
            return []

    monkeypatch.setattr("scope.client.neurosymbolic.get_failure_detection_input", read)
    monkeypatch.setattr(
        "failure_detection.SymbolicState.from_rows",
        classmethod(lambda cls, nodes, edges: SimpleNamespace(has_elements=lambda: has_elements)),
    )
    monkeypatch.setattr("failure_detection.build_delta", lambda state, trajectory: None)
    monkeypatch.setattr("symbolic_extractor.models.SessionTrajectory.model_validate", classmethod(lambda cls, d: d))
    monkeypatch.setattr("failure_detection.Engine", Engine)
    monkeypatch.setattr("failure_detection.detections", lambda found, graph: [f.failure for f in found])
    monkeypatch.setattr(
        "scope.client.failures.write_cognitive_failure_reports",
        lambda kg, sid, found: reports.append((sid, found)) or len(found),
    )
    return reports


def test_detector_reports_what_the_rules_find(monkeypatch, tmp_path):
    reports = patch_detection(monkeypatch, findings=[rule_finding("IR-1"), rule_finding("CE-1")])
    detector = FailureDetector(config(tmp_path), kg=lambda: Kg())
    assert len(detector.failures) == 10  # the bundled config
    assert detector.detect("s1")
    assert reports == [("s1", ["IR-1", "CE-1"])]


def test_detector_reports_every_rule_without_a_list(monkeypatch, tmp_path):
    reports = patch_detection(monkeypatch, findings=[rule_finding("CC-4")])
    empty = tmp_path / "f.yaml"
    empty.write_text("failures: []\n")
    assert FailureDetector(config(tmp_path, failure_config=empty), kg=lambda: Kg()).detect("s1")
    assert reports == [("s1", ["CC-4"])]


def test_detector_keeps_the_configured_failures_only(monkeypatch, tmp_path):
    reports = patch_detection(monkeypatch, findings=[rule_finding("IR-1"), rule_finding("CC-4")])
    only = tmp_path / "f.yaml"
    only.write_text("failures: [ir-1]\n")
    assert FailureDetector(config(tmp_path, failure_config=only), kg=lambda: Kg()).detect("s1")
    assert reports == [("s1", ["IR-1"])]


def test_detector_skips_a_session_without_symbolic_state(monkeypatch, tmp_path):
    detector = FailureDetector(config(tmp_path), kg=lambda: Kg())
    reports = patch_detection(monkeypatch, missing=True)
    assert detector.detect("s1") and reports == []
    reports = patch_detection(monkeypatch, has_elements=False)
    assert detector.detect("s1") and reports == []


def test_detection_replaces_the_reports_of_the_earlier_one(monkeypatch, tmp_path):
    events = []
    patch_detection(monkeypatch, findings=[rule_finding("IR-1")])
    monkeypatch.setattr(
        "scope.client.failures.write_cognitive_failure_reports",
        lambda kg, sid, found: events.append(("write", sid, found)) or len(found),
    )
    kg = Kg(events)
    assert FailureDetector(config(tmp_path), kg=lambda: kg).detect("s1")
    # the earlier reports of the session go first, then the new ones are written
    assert [e[0] for e in events] == ["run", "write"]
    assert "DETACH DELETE r" in events[0][1] and ":CognitiveFailureReport" in events[0][1]
    assert events[0][2] == {"session_id": "s1"} and events[1][2] == ["IR-1"]


def test_a_detection_that_finds_nothing_clears_the_earlier_reports(monkeypatch, tmp_path):
    events = []
    patch_detection(monkeypatch, findings=[])
    monkeypatch.setattr(
        "scope.client.failures.write_cognitive_failure_reports",
        lambda kg, sid, found: events.append(("write", sid, found)) or len(found),
    )
    kg = Kg(events)
    assert FailureDetector(config(tmp_path), kg=lambda: kg).detect("s1")
    assert [e[0] for e in events] == ["run", "write"] and events[1][2] == []


def test_a_session_without_symbolic_state_keeps_its_reports(monkeypatch, tmp_path):
    kg = Kg()
    patch_detection(monkeypatch, missing=True)
    assert FailureDetector(config(tmp_path), kg=lambda: kg).detect("s1")
    patch_detection(monkeypatch, has_elements=False)
    assert FailureDetector(config(tmp_path), kg=lambda: kg).detect("s1")
    assert kg.events == []  # nothing was read, so nothing is replaced


def test_extraction_writes_the_symbolic_state_it_builds(monkeypatch, tmp_path):
    calls = []
    graph = SimpleNamespace(node_rows=lambda: ["n"], edge_rows=lambda: ["e"])
    monkeypatch.setattr(
        "scope.client.neurosymbolic.get_symbolic_extraction_input",
        lambda kg, sid: {"session": {"id": sid}, "trajectory": {"steps": []}},
    )
    monkeypatch.setattr(
        "scope.client.neurosymbolic.write_symbolic_state",
        lambda kg, sid, nodes, edges, replace: (
            calls.append((sid, nodes, edges, replace)) or {"nodes": {"Claim": 1}, "edges": {"x": 2}}
        ),
    )
    monkeypatch.setattr("symbolic_extractor.models.SessionData.from_payload", classmethod(lambda cls, p: p))
    monkeypatch.setattr("symbolic_extractor.models.SessionTrajectory.model_validate", classmethod(lambda cls, d: d))
    pipeline = SimpleNamespace(process=lambda data, trajectory: ("result", data, trajectory))
    monkeypatch.setattr("symbolic_extractor.pipeline.build_pipeline", lambda llm: pipeline)
    monkeypatch.setattr("symbolic_extractor.graph.to_graph", lambda result: graph)
    detector = FailureDetector(config(tmp_path), kg=lambda: object(), llm=object())
    assert detector.extract("s1")
    assert calls == [("s1", ["n"], ["e"], True)]  # a new extraction replaces the earlier one


def test_extraction_skips_a_session_the_graph_does_not_hold(monkeypatch, tmp_path):
    from scope.core.exceptions import NotFoundError

    def missing(kg, sid):
        raise NotFoundError("none")

    monkeypatch.setattr("scope.client.neurosymbolic.get_symbolic_extraction_input", missing)
    assert FailureDetector(config(tmp_path), kg=lambda: object(), llm=object()).extract("s1")


def test_the_job_extracts_then_detects(tmp_path):
    job = FailureDetector(config(tmp_path), kg=lambda: object()).job("s1")
    assert (job.name, job.key, job.pool) == ("symbolic", "s1", LLM)
    follow = job.then[0]()
    assert (follow.name, follow.key, follow.pool) == ("failures", "s1", "local")


def test_unknown_setting_stops_startup(tmp_path):
    bad = tmp_path / "f.yaml"
    bad.write_text("failurs: [IR-1]\n")
    with pytest.raises(ValueError, match="Unknown setting"):
        FailureDetector(config(tmp_path, failure_config=bad))
    bad.write_text("failures: [NOPE-9]\n")
    with pytest.raises(ValueError, match="No detector for"):
        FailureDetector(config(tmp_path, failure_config=bad))


def test_follow_ups_follow_the_flags(monkeypatch, tmp_path):
    for var in ("OPENAI_API_KEY", "LLM_BASE_MODEL_URL_MCE"):
        monkeypatch.delenv(var, raising=False)
    only_mce = follow_ups(config(tmp_path))
    assert [f("s1").name for f in only_mce] == ["mce", "protocols"]
    assert [f("s1").name for f in follow_ups(config(tmp_path, mce="off"))] == ["protocols"]
    assert follow_ups(config(tmp_path, mce="off", protocols="off")) == ()
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    both = follow_ups(config(tmp_path))
    jobs = [f("s1") for f in both]
    assert [j.name for j in jobs] == ["mce", "symbolic", "protocols"] and {j.pool for j in jobs} == {LLM}


# --- the metrics scored by a judge model can be left out ------------------------------------------------------------


def write_mce(tmp_path, metrics):
    import yaml

    path = tmp_path / "mce_config.yaml"
    path.write_text(yaml.safe_dump({"metrics": metrics}))
    return path


def test_judge_metrics_are_the_stochastic_ones():
    ids = analysis.judge_metric_ids({"Duration", "ToolErrorRate", "AnswerRelevancy", "GoalSuccessRate", "Nope"})
    assert ids == {"AnswerRelevancy", "GoalSuccessRate"}


@pytest.mark.parametrize(
    "setting, model, expected",
    [("on", False, True), ("off", True, False), ("auto", True, True), ("auto", False, False)],
)
def test_judge_setting(monkeypatch, tmp_path, setting, model, expected):
    monkeypatch.delenv("LLM_BASE_MODEL_URL_MCE", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    if model:
        monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert config(tmp_path, mce_judge=setting).judge_enabled() is expected


def test_judge_setting_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("SCOPE_LITE_MCE_JUDGE", "off")
    assert LiteConfig.from_env().mce_judge == "off"
    monkeypatch.setenv("SCOPE_LITE_MCE_JUDGE", "nonsense")
    assert LiteConfig.from_env().mce_judge == "auto"
    monkeypatch.delenv("SCOPE_LITE_MCE_JUDGE")
    assert LiteConfig.from_env().mce_judge == "auto"


def service_recording(monkeypatch):
    built = []

    class Service:
        def __init__(self, config_path, client_config):
            built.append(config_path)

        def process_session(self, session_id):
            return []

    monkeypatch.setattr("mce.client.worker.MCEWorkerService", Service)
    monkeypatch.setenv("NEO4J_URI", "bolt://h:7687")
    return built


def test_without_the_judge_the_service_reads_a_config_with_the_deterministic_metrics_only(monkeypatch, tmp_path):
    import yaml

    built = service_recording(monkeypatch)
    source = write_mce(
        tmp_path, {"Session": ["Duration", "AnswerRelevancy", "ToolErrorRate"], "LLMCall": ["TokenCount"]}
    )
    runner = MCERunner(config(tmp_path, mce_judge="off", mce_config=source))
    assert runner.has_metrics and runner.run("s1")
    (path,) = built
    assert path != source and path.parent == tmp_path  # a generated copy: the user's file is left alone
    assert yaml.safe_load(path.read_text())["metrics"] == {
        "Session": ["Duration", "ToolErrorRate"],
        "LLMCall": ["TokenCount"],
    }
    assert "AnswerRelevancy" in source.read_text()


def test_with_the_judge_the_config_is_used_as_it_is(monkeypatch, tmp_path):
    built = service_recording(monkeypatch)
    source = write_mce(tmp_path, {"Session": ["Duration", "AnswerRelevancy"]})
    assert MCERunner(config(tmp_path, mce_judge="on", mce_config=source)).run("s1")
    assert built == [source]


def test_a_config_of_judge_metrics_only_runs_no_mce_job_without_the_judge(monkeypatch, tmp_path):
    source = write_mce(tmp_path, {"Session": ["AnswerRelevancy", "GoalSuccessRate"]})
    off = config(tmp_path, mce_judge="off", mce_config=source, failures="off", protocols="off")
    assert follow_ups(off) == ()
    on = config(tmp_path, mce_judge="on", mce_config=source, failures="off", protocols="off")
    assert len(follow_ups(on)) == 1


@pytest.mark.parametrize(
    "kw, preloaded",
    [
        ({"failures": "on", "mce": "off"}, True),
        ({"failures": "off", "mce": "on", "mce_judge": "on"}, True),
        ({"failures": "off", "mce": "on", "mce_judge": "off", "protocols": "off"}, False),
        ({"failures": "off", "mce": "off", "protocols": "off"}, False),
        ({"failures": "off", "mce": "off", "protocols": "on"}, True),  # protocol metrics may use a judge model
    ],
)
def test_the_model_clients_are_imported_before_any_job_thread_when_a_job_may_call_a_model(
    monkeypatch, tmp_path, kw, preloaded
):
    calls = []
    monkeypatch.setattr(analysis, "preload_model_clients", lambda: calls.append(1))
    monkeypatch.setattr(analysis, "FailureDetector", lambda cfg: SimpleNamespace(job=lambda s: None))
    monkeypatch.setattr(analysis, "MCERunner", lambda cfg: SimpleNamespace(has_metrics=True, run=lambda s: True))
    follow_ups(config(tmp_path, **kw))
    assert bool(calls) is preloaded


# --- cognition protocols ---------------------------------------------------------------------------------------------


class FakeEvaluation:
    def __init__(self, passed, failed=()):
        self.passed, self.failed = list(passed), list(failed)


class FakeEvaluator:
    def __init__(self, name, error=None):
        self.name, self.error, self.calls = name, error, []

    def evaluate(self, session_id):
        self.calls.append(session_id)
        if self.error:
            raise self.error
        return FakeEvaluation(["m1", "m2"], ["s1"])


class FakeWriter:
    def __init__(self, ok=True):
        self.ok, self.saved = ok, []

    def save_protocol_execution_metrics(self, session_id, protocol, passed):
        self.saved.append((session_id, protocol, passed))
        return self.ok


def protocol_runner(monkeypatch, findings, recorded=True, **kw):
    from cognition_protocols_worker import detectors, kg, reports

    monkeypatch.setattr(kg, "fetch_session", lambda reader, sid: {"session": sid})
    monkeypatch.setattr(detectors, "detect", lambda context, selected: findings)
    monkeypatch.setattr(reports, "record_findings", lambda writer, sid, found: recorded)
    return analysis.ProtocolRunner(reader=object(), **kw)


def finding(name, enabled=True, activated=False):
    from cognition_protocols_worker.detectors.base import ProtocolFinding

    return ProtocolFinding(protocol=name, enabled=enabled, activated=activated)


def test_activated_protocols_are_evaluated_and_their_metrics_stored(monkeypatch):
    accord, concord = FakeEvaluator("accord"), FakeEvaluator("concord")
    writer = FakeWriter()
    runner = protocol_runner(
        monkeypatch,
        {"accord": finding("accord", activated=True), "concord": finding("concord")},
        writer=writer,
        evaluators={"accord": accord, "concord": concord},
    )
    assert runner.run("s1") is True
    assert accord.calls == ["s1"] and concord.calls == []  # enabled only: not evaluated
    assert writer.saved == [("s1", "accord", ["m1", "m2"])]


def test_a_session_missing_from_the_graph_is_not_evaluated(monkeypatch):
    evaluator = FakeEvaluator("accord")
    runner = protocol_runner(
        monkeypatch,
        {"accord": finding("accord", activated=True)},
        recorded=False,
        writer=FakeWriter(),
        evaluators={"accord": evaluator},
    )
    assert runner.run("s1") is False and evaluator.calls == []


def test_a_failing_evaluator_fails_the_job_but_not_the_other_protocols(monkeypatch):
    writer = FakeWriter()
    runner = protocol_runner(
        monkeypatch,
        {"accord": finding("accord", activated=True), "concord": finding("concord", activated=True)},
        writer=writer,
        evaluators={"accord": FakeEvaluator("accord", error=RuntimeError("boom")), "concord": FakeEvaluator("concord")},
    )
    assert runner.run("s1") is False
    assert [p for _, p, _ in writer.saved] == ["concord"]


def test_a_failed_metrics_write_fails_the_job(monkeypatch):
    runner = protocol_runner(
        monkeypatch,
        {"accord": finding("accord", activated=True)},
        writer=FakeWriter(ok=False),
        evaluators={"accord": FakeEvaluator("accord")},
    )
    assert runner.run("s1") is False


def test_protocols_setting(tmp_path):
    assert LiteConfig(home=tmp_path).protocols_enabled()
    assert not LiteConfig(home=tmp_path, protocols="off").protocols_enabled()


def test_follow_ups_say_where_the_model_calls_go(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr("scope_lite.analysis.preload_model_clients", lambda: None)
    monkeypatch.setattr("scope_lite.claude_cli.install_llm_service", lambda cli: None)
    with caplog.at_level("INFO", logger="scope_lite.analysis"):
        follow_ups(config(tmp_path, llm="claude-cli", claude_model="sonnet"))
    assert any("go through the `claude` command (model: sonnet)" in m for m in caplog.messages)
