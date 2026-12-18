"""The settings of the extraction (LLM concurrency, claims per request, input fact matching, thresholds): option,
then environment variable, then default, all resolved by the CLI. No KG, no LLM."""

import pytest
from click.testing import CliRunner
from symbolic_extractor.comparison import DEFAULT_SAME_CLAIM_THRESHOLD, DEFAULT_SIMILARITY_THRESHOLD
from symbolic_extractor.limits import ExtractionLimits

from symbolic_extractor_worker import cli
from symbolic_extractor_worker.worker import SymbolicExtractorWorker

ENV_VARIABLES = (
    "SYMBOLIC_LLM_CONCURRENCY",
    "SYMBOLIC_FACT_CLAIMS_PER_REQUEST",
    "SYMBOLIC_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST",
    "SYMBOLIC_EXTRACTOR_MATCH_INPUT_FACTS",
    *(cli.LIMIT_ENV_PREFIX + name.upper() for name in cli.LIMIT_NAMES),
)


class FakePipeline:
    pass


@pytest.fixture
def built(monkeypatch):
    """What the CLI gave to the worker (the worker itself does nothing), with none of the settings in the
    environment."""
    for name in ENV_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    kwargs = {}

    class IdleWorker:
        async def run_argo_message(self, raw_input, output_path):
            return None

    monkeypatch.setattr(cli, "_build_worker", lambda **given: kwargs.update(given) or IdleWorker())
    return kwargs


def run_cli(tmp_path, *args):
    message = tmp_path / "msg.json"
    message.write_text('{"session_id": "s1"}', encoding="utf-8")
    return CliRunner().invoke(
        cli.main,
        [
            "--run-once", "--input", str(message), "--output", str(tmp_path / "out.json"),
            "--rabbitmq-url", "amqp://x", *args,
        ],
    )  # fmt: skip


def settings_of(built):
    return {
        name: built[name]
        for name in (
            "llm_concurrency",
            "fact_claims_per_request",
            "common_knowledge_claims_per_request",
            "match_input_facts",
            "same_claim_threshold",
            "similarity_threshold",
        )
    }


def test_nothing_given_the_worker_gets_the_defaults(built, tmp_path):
    outcome = run_cli(tmp_path)

    assert outcome.exit_code == 0, outcome.output
    assert settings_of(built) == {
        "llm_concurrency": 4,
        "fact_claims_per_request": 4,
        "common_knowledge_claims_per_request": 10,
        "match_input_facts": True,
        "same_claim_threshold": DEFAULT_SAME_CLAIM_THRESHOLD,
        "similarity_threshold": DEFAULT_SIMILARITY_THRESHOLD,
    }


def test_the_options_reach_the_worker(built, tmp_path):
    outcome = run_cli(
        tmp_path,
        "--llm-concurrency", "6",
        "--fact-claims-per-request", "8",
        "--common-knowledge-claims-per-request", "3",
        "--no-fact-match",
        "--same-claim-threshold", "0.5",
        "--similarity-threshold", "0.8",
    )  # fmt: skip

    assert outcome.exit_code == 0, outcome.output
    assert settings_of(built) == {
        "llm_concurrency": 6,
        "fact_claims_per_request": 8,
        "common_knowledge_claims_per_request": 3,
        "match_input_facts": False,
        "same_claim_threshold": 0.5,
        "similarity_threshold": 0.8,
    }


def test_the_environment_is_used_when_there_is_no_option(built, tmp_path, monkeypatch):
    monkeypatch.setenv("SYMBOLIC_LLM_CONCURRENCY", "5")
    monkeypatch.setenv("SYMBOLIC_FACT_CLAIMS_PER_REQUEST", " 6 ")
    monkeypatch.setenv("SYMBOLIC_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST", "7")
    monkeypatch.setenv("SYMBOLIC_EXTRACTOR_MATCH_INPUT_FACTS", "False")

    outcome = run_cli(tmp_path)

    assert outcome.exit_code == 0, outcome.output
    assert built["llm_concurrency"] == 5
    assert built["fact_claims_per_request"] == 6
    assert built["common_knowledge_claims_per_request"] == 7
    assert built["match_input_facts"] is False


def test_an_option_wins_over_the_environment(built, tmp_path, monkeypatch):
    monkeypatch.setenv("SYMBOLIC_LLM_CONCURRENCY", "5")
    monkeypatch.setenv("SYMBOLIC_FACT_CLAIMS_PER_REQUEST", "4")
    monkeypatch.setenv("SYMBOLIC_EXTRACTOR_MATCH_INPUT_FACTS", "true")

    outcome = run_cli(
        tmp_path, "--llm-concurrency", "2", "--fact-claims-per-request", "3", "--no-fact-match"
    )

    assert outcome.exit_code == 0, outcome.output
    assert built["llm_concurrency"] == 2
    assert built["fact_claims_per_request"] == 3
    assert built["match_input_facts"] is False


def test_an_empty_variable_counts_as_not_set(built, tmp_path, monkeypatch):
    # docker compose passes a variable that is not set as an empty string
    for name in ENV_VARIABLES:
        monkeypatch.setenv(name, "")

    outcome = run_cli(tmp_path)

    assert outcome.exit_code == 0, outcome.output
    assert built["llm_concurrency"] == 4
    assert built["fact_claims_per_request"] == 4
    assert built["common_knowledge_claims_per_request"] == 10
    assert built["match_input_facts"] is True


@pytest.mark.parametrize("option", ["--llm-concurrency", "--fact-claims-per-request"])
def test_a_count_below_one_is_refused(built, tmp_path, option):
    outcome = run_cli(tmp_path, option, "0")

    assert outcome.exit_code != 0
    assert built == {}


@pytest.mark.parametrize(
    "name, value",
    [
        ("SYMBOLIC_LLM_CONCURRENCY", "0"),
        ("SYMBOLIC_LLM_CONCURRENCY", "many"),
        ("SYMBOLIC_FACT_CLAIMS_PER_REQUEST", "-2"),
        ("SYMBOLIC_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST", "-1"),
        ("SYMBOLIC_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST", "some"),
        ("SYMBOLIC_EXTRACTOR_MATCH_INPUT_FACTS", "sometimes"),
    ],
)
def test_a_bad_variable_is_refused_naming_it(built, tmp_path, monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    outcome = run_cli(tmp_path)

    assert outcome.exit_code != 0
    assert name in outcome.output
    assert built == {}


def test_the_pipeline_gets_every_setting_of_the_worker(monkeypatch):
    seen = []
    monkeypatch.setattr(
        "symbolic_extractor.pipeline.build_pipeline",
        lambda llm, **options: seen.append(options) or FakePipeline(),
    )
    worker = SymbolicExtractorWorker(
        "amqp://x",
        "in",
        fact_claims_per_request=7,
        common_knowledge_claims_per_request=2,
        match_input_facts=False,
        same_claim_threshold=0.5,
        similarity_threshold=0.8,
    )
    worker._db, worker._llm = "db", object()

    worker.new_pipeline()

    assert seen == [
        {
            "embedder": None,
            "executor": None,
            "fact_claims_per_request": 7,
            "common_knowledge_claims_per_request": 2,
            "match_input_facts": False,
            "same_claim_threshold": 0.5,
            "similarity_threshold": 0.8,
            "limits": ExtractionLimits(),
        }
    ]


def test_nothing_given_the_limits_are_those_of_the_library(built, tmp_path):
    assert run_cli(tmp_path).exit_code == 0
    assert built["limits"] == ExtractionLimits()


def test_a_limit_comes_from_an_option_or_a_variable_and_the_option_wins(
    built, tmp_path, monkeypatch
):
    monkeypatch.setenv("SYMBOLIC_LIMIT_FACT_REQUESTS_PER_NODE", " 20 ")
    monkeypatch.setenv("SYMBOLIC_LIMIT_ITEMS_PER_CALL", "12")

    outcome = run_cli(
        tmp_path,
        "--limit", "items_per_call=5",
        "--limit", "fact-chars=none",
        "--limit", "value_chars=9",
    )  # fmt: skip

    assert outcome.exit_code == 0, outcome.output
    assert built["limits"] == ExtractionLimits(
        items_per_call=5, fact_requests_per_node=20, fact_chars=None, value_chars=9
    )


def test_a_variable_set_to_none_removes_the_bound_and_an_empty_one_is_ignored(
    built, tmp_path, monkeypatch
):
    monkeypatch.setenv("SYMBOLIC_LIMIT_FACT_REQUESTS_PER_NODE", "None")
    monkeypatch.setenv("SYMBOLIC_LIMIT_ITEMS_PER_CALL", "")

    assert run_cli(tmp_path).exit_code == 0
    assert built["limits"] == ExtractionLimits(fact_requests_per_node=None)


@pytest.mark.parametrize(
    "args",
    [
        ["--limit", "fact_requests_per_node"],
        ["--limit", "fact_requests_per_node=0"],
        ["--limit", "fact_requests_per_node=lots"],
        ["--limit", "no_such_limit=3"],
    ],
)
def test_a_bad_limit_option_is_refused(built, tmp_path, args):
    outcome = run_cli(tmp_path, *args)

    assert outcome.exit_code != 0
    assert built == {}


def test_a_bad_limit_variable_is_refused_naming_it(built, tmp_path, monkeypatch):
    monkeypatch.setenv("SYMBOLIC_LIMIT_TASKS_PER_CALL", "-1")

    outcome = run_cli(tmp_path)

    assert outcome.exit_code != 0
    assert "SYMBOLIC_LIMIT_TASKS_PER_CALL" in outcome.output
    assert built == {}


def test_a_worker_without_settings_has_the_defaults(monkeypatch):
    seen = []
    monkeypatch.setattr(
        "symbolic_extractor.pipeline.build_pipeline",
        lambda llm, **options: seen.append(options) or FakePipeline(),
    )
    worker = SymbolicExtractorWorker("amqp://x", "in")
    worker._db, worker._llm = "db", object()

    worker.new_pipeline()

    assert seen[0]["fact_claims_per_request"] == 4
    assert seen[0]["common_knowledge_claims_per_request"] == 10
    assert seen[0]["match_input_facts"] is True
    assert seen[0]["same_claim_threshold"] == DEFAULT_SAME_CLAIM_THRESHOLD
    assert seen[0]["similarity_threshold"] == DEFAULT_SIMILARITY_THRESHOLD


@pytest.mark.parametrize("given, expected", [(3, 3), (1, 1)])
def test_the_pool_has_the_size_of_the_setting_and_ignores_the_environment(
    monkeypatch, given, expected
):
    monkeypatch.setattr(
        "dotenv.load_dotenv", lambda *args, **kwargs: False
    )  # not the .env of the folder
    monkeypatch.setattr("scope.dependencies.get_neo4j_connector", lambda: "db")
    monkeypatch.setattr(
        "symbolic_extractor.llm.OpenAIChatClient.from_env", staticmethod(lambda: object())
    )
    monkeypatch.setenv("SYMBOLIC_LLM_CONCURRENCY", "9")
    worker = SymbolicExtractorWorker("amqp://x", "in", same_claims=False, llm_concurrency=given)

    worker._components()

    assert worker._executor.max_workers == expected


def test_concurrent_extractions_build_the_components_once(monkeypatch):
    """Extractions run in threads: two of them arriving together must not both build the components (and
    import openai at the same time)."""
    import threading
    import time

    builds = []

    def slow_connector():
        builds.append(1)
        time.sleep(0.2)
        return "db"

    monkeypatch.setattr("scope.dependencies.get_neo4j_connector", slow_connector)
    monkeypatch.setattr(
        "symbolic_extractor.llm.OpenAIChatClient.from_env", staticmethod(lambda: "llm")
    )
    worker = SymbolicExtractorWorker("amqp://x", "in", same_claims=False)
    results = []
    barrier = threading.Barrier(4)

    def extract():
        barrier.wait()
        results.append(worker._components())

    threads = [threading.Thread(target=extract) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(builds) == 1
    assert results == [("db", "llm")] * 4


def test_zero_turns_the_common_knowledge_check_off(built, tmp_path, monkeypatch):
    assert run_cli(tmp_path, "--common-knowledge-claims-per-request", "0").exit_code == 0
    assert built["common_knowledge_claims_per_request"] == 0

    built.clear()
    monkeypatch.setenv("SYMBOLIC_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST", "0")
    assert run_cli(tmp_path).exit_code == 0
    assert built["common_knowledge_claims_per_request"] == 0


def test_the_pipeline_gets_no_common_knowledge_check_when_it_is_off(monkeypatch):
    seen = []
    monkeypatch.setattr(
        "symbolic_extractor.pipeline.build_pipeline",
        lambda llm, **options: seen.append(options) or FakePipeline(),
    )
    worker = SymbolicExtractorWorker("amqp://x", "in", common_knowledge_claims_per_request=0)
    worker._db, worker._llm = "db", object()

    worker.new_pipeline()

    assert seen[0]["common_knowledge_claims_per_request"] is None
