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


def patch_core(monkeypatch, steps=1, detections=(), error=None):
    reports = []

    def investigate(trajectory, failures, chat):
        if error:
            raise error
        return SimpleNamespace(detections=list(detections), turns=2, prompt_tokens=3, completion_tokens=4)

    monkeypatch.setattr("cognitive_failure_worker.agent.investigate", investigate)
    monkeypatch.setattr("scope.client.dal.get_session_trajectory", lambda kg, sid: {"steps": [1] * steps})
    monkeypatch.setattr(
        "scope.client.failures.write_cognitive_failure_reports",
        lambda kg, sid, found: reports.append((sid, found)) or len(found),
    )
    return reports


def detection(code):
    return SimpleNamespace(as_dict=lambda: {"code": code})


def test_detector_writes_what_the_agent_finds(monkeypatch, tmp_path):
    reports = patch_core(monkeypatch, detections=[detection("IR-1")])
    detector = FailureDetector(config(tmp_path), kg=lambda: object())
    assert len(detector.failures) == 10  # the bundled config
    assert detector.run("s1")
    assert reports == [("s1", [{"code": "IR-1"}])]


def test_detector_skips_a_session_without_steps(monkeypatch, tmp_path):
    reports = patch_core(monkeypatch, steps=0)
    assert FailureDetector(config(tmp_path), kg=lambda: object()).run("s1") and reports == []


def test_detector_error_is_logged_not_retried(monkeypatch, tmp_path):
    from cognitive_failure_worker.detector import DetectorError

    reports = patch_core(monkeypatch, error=DetectorError("no answer"))
    assert FailureDetector(config(tmp_path), kg=lambda: object()).run("s1") and reports == []


def test_unknown_setting_stops_startup(tmp_path):
    bad = tmp_path / "f.yaml"
    bad.write_text("failurs: [IR-1]\n")
    with pytest.raises(ValueError, match="Unknown setting"):
        FailureDetector(config(tmp_path, failure_config=bad))
    bad.write_text("failures: [NOPE-9]\n")
    with pytest.raises(ValueError, match="Unknown cognitive failure"):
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
    assert [j.name for j in jobs] == ["mce", "failures", "protocols"] and {j.pool for j in jobs} == {LLM}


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
    monkeypatch.setattr(analysis, "FailureDetector", lambda cfg: SimpleNamespace(failures=[], run=lambda s: True))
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
