#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The analysis jobs that follow a normalization: MCE metrics, cognitive-failure detection (symbolic extraction, then rules) and cognition protocols.

They read the session from the graph the normalization just wrote and write their results back to it. The logic
is the one of the workers' libraries (``MCEWorkerService``, ``symbolic_extractor``, ``failure_detection``,
``cognition_protocols_worker``); only the
small glue around them, which the workers keep in their ``BaseWorker`` subclasses, is here.
"""

from __future__ import annotations

import importlib
import logging
import os
import threading
from collections.abc import Collection
from functools import partial
from pathlib import Path
from typing import Any, Callable

import yaml

from scope_lite.config import LiteConfig
from scope_lite.scheduler import LLM, Job

logger = logging.getLogger(__name__)


def neo4j_uri() -> str:
    """``NEO4J_URI``, else ``bolt://$NEO4J_HOST:$NEO4J_PORT``, as the MCE worker resolves it."""
    if os.getenv("NEO4J_URI"):
        return os.environ["NEO4J_URI"]
    host = os.getenv("NEO4J_HOST")
    if not host:
        return "bolt://localhost:7687"
    return host if "://" in host else f"bolt://{host}:{os.getenv('NEO4J_PORT', '7687')}"


def claude_cli(config: LiteConfig) -> Any:
    """The runner of the `claude` command, for ``SCOPE_LITE_LLM=claude-cli``."""
    from scope_lite.claude_cli import ClaudeCLI

    return ClaudeCLI(config.claude_bin, config.claude_model, config.claude_timeout_seconds)


def judge_metric_ids(names: Collection[str]) -> set[str]:
    """Which of the metrics ``names`` a judge model scores: the ones MCE declares stochastic.

    MCE marks a metric ``STOCHASTIC`` when its value comes from a model (the native judge metrics and the
    DeepEval, Ragas and Opik ones); the others are computed from the graph alone. MCE's own declaration is used so
    that no list of names has to be kept here.
    """
    from mce.core.metadata import MetricNature
    from mce.core.registry.discovery import discover_all_metrics

    wanted = set(names)
    return {
        metric.metric_id
        for metric in discover_all_metrics()
        if metric.metric_id in wanted and metric.metadata.nature == MetricNature.STOCHASTIC
    }


class MCERunner:
    """Computes the configured metrics of a session. The service is built on first use and shared by the threads.

    Without ``judge_enabled`` the metrics scored by a judge model are taken out of the configuration first, so no
    model call is made and no result is stored for them.
    """

    def __init__(self, config: LiteConfig):
        self.config = config
        self._service: Any = None
        self._lock = threading.RLock()
        self._prepared = False
        self._config_path: Path | None = None
        self._has_metrics = True

    def _prepare(self) -> None:
        """Settle which configuration file the service reads, and whether any metric is left to compute."""
        with self._lock:
            if self._prepared:
                return
            path = self.config.resolved_mce_config()
            if not self.config.judge_enabled():
                from mce.client.worker import WorkerConfig

                settings = WorkerConfig(path).to_dict()
                judges = judge_metric_ids({n for names in settings["metrics"].values() for n in names})
                settings["metrics"] = {
                    scope: kept
                    for scope, names in settings["metrics"].items()
                    if (kept := [n for n in names if n not in judges])
                }
                self._has_metrics = bool(settings["metrics"])
                if judges:
                    logger.info(
                        "MCE judge metrics are off (SCOPE_LITE_MCE_JUDGE): not computing %s",
                        ", ".join(sorted(judges)),
                    )
                if self._has_metrics:
                    path = self.config.home / "mce_config.generated.yaml"  # rewritten at each start: do not edit
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
            self._config_path = path
            self._prepared = True

    @property
    def has_metrics(self) -> bool:
        """False when the configuration holds nothing but judge metrics and those are off."""
        self._prepare()
        return self._has_metrics

    def _get_service(self) -> Any:
        self._prepare()
        with self._lock:
            if self._service is None:
                from mce.client.config import MCEClientConfig
                from mce.client.worker import MCEWorkerService
                from scope.core.config import settings

                # With SCOPE_LITE_LLM=claude-cli the service is installed once at startup (``follow_ups``).
                if self.config.llm != "claude-cli" and (
                    os.getenv("OPENAI_API_KEY") or os.getenv("LLM_BASE_MODEL_URL_MCE")
                ):
                    from mce.engine.llm import LLMService

                    LLMService.configure(
                        mode="live",
                        api_key=os.getenv("OPENAI_API_KEY"),
                        model=os.getenv("LLM_MODEL_NAME", "gpt-4o"),
                        base_url=os.getenv("LLM_BASE_MODEL_URL_MCE"),
                    )
                client = MCEClientConfig(
                    kg_host=neo4j_uri(),
                    kg_user=os.getenv("NEO4J_USERNAME") or settings.NEO4J_USERNAME,
                    kg_password=os.getenv("NEO4J_PASSWORD") or settings.NEO4J_PASSWORD,
                    kg_database=os.getenv("NEO4J_DATABASE") or os.getenv("NEO4J_DB") or settings.NEO4J_DATABASE,
                )
                self._service = MCEWorkerService(config_path=self._config_path, client_config=client)
            return self._service

    def run(self, session_id: str) -> bool:
        results = self._get_service().process_session(session_id)
        logger.info("Session %s: %d metric result(s)", session_id, len(results))
        return True


# The cognitive failures that have a rule in ``failure_detection`` (the codes of the challenges taxonomy).
DETECTABLE_FAILURES = frozenset("CC-1 CC-3 CC-4 CE-1 CR-1 DC-1 DC-2 DC-3 DC-4 DE-1 DR-2 IC-1 IC-2 IE-1 IR-1".split())


# Deletes the failure reports of a session before the ones of the new detection are written: a report is keyed by the
# finding, built from claim ids, and a new extraction words claims differently, so the old ones would pile up.
DELETE_FAILURE_REPORTS = """
MATCH (r:CognitiveFailureReport)-[:reportsOn]->(:Session {sessionId: $session_id})
DETACH DELETE r
RETURN count(*) AS deleted
"""


class FailureDetector:
    """Looks for cognitive failures in a session, in two steps and two jobs.

    ``extract`` reads the session from the graph and has the model extract its symbolic state (claims, facts, goals,
    tasks, constraints, capabilities), which it writes back (``symbolic_extractor``, as the symbolic-extractor worker
    does). ``detect`` runs the deterministic rules over that state (``failure_detection``, as the failure-detection
    worker does) and writes a report for each finding: no model is called. ``failures`` in the settings file narrows
    the reports to those codes; without it every rule reports.
    """

    def __init__(self, config: LiteConfig, kg: Callable[[], Any] | None = None, llm: Any = None):
        path = config.resolved_failure_config()
        settings = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        unknown = set(settings) - {"failures"}
        if unknown:  # a misspelt setting stops the daemon at startup, not every session
            raise ValueError(f"Unknown setting(s) in {path}: {', '.join(sorted(unknown))}")
        codes = settings.get("failures") or []
        codes = [codes] if isinstance(codes, str) else codes
        self.failures = {str(code).strip().upper() for code in codes if str(code).strip()}
        missing = self.failures - DETECTABLE_FAILURES
        if missing:
            raise ValueError(
                f"No detector for cognitive failure(s) {', '.join(sorted(missing))} in {path}; "
                f"available: {', '.join(sorted(DETECTABLE_FAILURES))}"
            )
        self.config = config
        self._kg = kg
        self._llm = llm
        self._llm_lock = threading.Lock()
        self._cache: Any = None

    def _get_kg(self) -> Any:
        if self._kg is not None:
            return self._kg()
        from scope.dependencies import get_neo4j_connector

        return get_neo4j_connector()

    def _get_llm(self) -> Any:
        with self._llm_lock:
            if self._llm is None and self.config.llm == "claude-cli":
                from scope_lite.claude_cli import ClaudeChatClient

                self._llm = ClaudeChatClient(claude_cli(self.config))
            elif self._llm is None:
                from symbolic_extractor.llm import OpenAIChatClient

                self._llm = OpenAIChatClient(
                    api_key=os.getenv("OPENAI_API_KEY", ""),
                    base_url=os.getenv("LLM_BASE_MODEL_URL_MCE", "https://api.openai.com/v1"),
                    model=os.getenv("LLM_MODEL_NAME", "gpt-4o"),
                )
            return self._llm

    def _model(self, session_id: str) -> Any:
        """The model client of an extraction: behind the reply cache, unless it is switched off.

        A session that gets spans after it was processed is extracted again, whole. The nodes it already had are asked
        the same questions word for word, so their answers come from the cache and only the new nodes reach the model.
        """
        llm = self._get_llm()
        if self.config.llm_cache != "on":
            return llm
        from scope_lite.reply_cache import CachedChatClient, ReplyCache

        with self._llm_lock:
            if self._cache is None:
                self._cache = ReplyCache(
                    self.config.llm_cache_file, self.config.retention_max_age_days, self.config.llm_cache_max_bytes
                )
        if self.config.llm == "claude-cli":
            scope = f"claude-cli:{self.config.claude_model or 'default'}"
        else:
            scope = f"{os.getenv('LLM_BASE_MODEL_URL_MCE', 'https://api.openai.com/v1')}|{os.getenv('LLM_MODEL_NAME', 'gpt-4o')}"
        return CachedChatClient(llm, self._cache, scope, session_id)

    def extract(self, session_id: str) -> bool:
        """Extract the symbolic state of a session and write it, replacing what an earlier extraction wrote."""
        from scope.client.neurosymbolic import get_symbolic_extraction_input, write_symbolic_state
        from scope.core.exceptions import NotFoundError
        from symbolic_extractor.graph import to_graph
        from symbolic_extractor.models import SessionData, SessionTrajectory
        from symbolic_extractor.pipeline import build_pipeline

        kg = self._get_kg()
        try:
            source = get_symbolic_extraction_input(kg, session_id)
        except NotFoundError:
            logger.warning("Session %s has no data in the graph: nothing to extract", session_id)
            return True
        data = SessionData.from_payload(source["session"])
        trajectory = SessionTrajectory.model_validate(source["trajectory"])
        # No embedder: ``same_claims`` has no relation in the graph, and the rules that need it do not fire there either.
        llm = self._model(session_id)
        result = build_pipeline(llm).process(data, trajectory=trajectory)  # one pipeline per session
        if hasattr(llm, "hits"):
            llm.finish()  # the extraction worked: what this session no longer asks leaves the cache
            logger.info(
                "Session %s: %d model request(s) made, %d answered from earlier extractions",
                session_id,
                llm.calls,
                llm.hits,
            )
        graph = to_graph(result)
        written = write_symbolic_state(kg, session_id, graph.node_rows(), graph.edge_rows(), replace=True)
        logger.info(
            "Session %s: symbolic state of %d node(s), %d edge(s) written",
            session_id,
            sum(written["nodes"].values()),
            sum(written["edges"].values()),
        )
        return True

    def detect(self, session_id: str) -> bool:
        """Run the rules over the symbolic state of a session and write a report for each finding."""
        from failure_detection import EDGE_TYPES, Engine, SymbolicState, build_delta, detections
        from scope.client.failures import write_cognitive_failure_reports
        from scope.client.neurosymbolic import get_failure_detection_input
        from scope.core.exceptions import NotFoundError
        from symbolic_extractor.models import SessionTrajectory

        kg = self._get_kg()
        try:
            source = get_failure_detection_input(kg, session_id, EDGE_TYPES)
        except NotFoundError:
            logger.warning("Session %s has no symbolic state: nothing to detect", session_id)
            return True
        state = SymbolicState.from_rows(source["nodes"], source["edges"])
        if not state.has_elements():
            logger.warning("Session %s has no claim, fact, goal or task: nothing to detect", session_id)
            return True
        trajectory = SessionTrajectory.model_validate(source["trajectory"])
        engine = Engine(session_id)
        findings = engine.process(build_delta(state, trajectory)) + engine.finalize()
        if self.failures:
            findings = [f for f in findings if f.failure.upper() in self.failures]
        reports = detections(findings, engine.graph)
        rows = kg.execute(DELETE_FAILURE_REPORTS, {"session_id": session_id})  # those of the earlier detection
        if rows and rows[0].get("deleted"):
            logger.info("Session %s: %d earlier failure report(s) replaced", session_id, rows[0]["deleted"])
        written = write_cognitive_failure_reports(kg, session_id, reports)
        logger.info("Session %s: %d finding(s), %d report(s) written", session_id, len(findings), written)
        return True

    def job(self, session_id: str) -> Job:
        """The extraction (model calls), then the detection over what it wrote (local, no model)."""
        return Job(
            "symbolic",
            session_id,
            partial(self.extract, session_id),
            pool=LLM,
            then=[lambda: Job("failures", session_id, partial(self.detect, session_id))],
        )


class ProtocolRunner:
    """Detects the Cognition protocols a session used and evaluates the ones it activated.

    The steps are those of ``CognitionProtocolsWorker._process``: detect from the session's graph, record the
    findings, then attach each activated protocol's metrics to its execution report. ``reader``, ``writer``,
    ``detectors`` and ``evaluators`` can be given (tests); by default they are the worker's own.
    """

    def __init__(self, reader: Any = None, writer: Any = None, detectors: Any = None, evaluators: Any = None):
        self._reader = reader
        self._writer = writer
        self._detectors = detectors
        self._evaluators = evaluators
        self._lock = threading.Lock()

    def _parts(self) -> tuple[Any, Any, dict[str, Any]]:
        with self._lock:
            from cognition_protocols_worker import kg
            from cognition_protocols_worker.evaluators import default_registry

            if self._reader is None:
                self._reader = kg.reader()
            if self._writer is None:
                self._writer = kg.writer()
            if self._evaluators is None:
                self._evaluators = {e.name: e for e in default_registry().evaluators()}
            return self._reader, self._writer, self._evaluators

    def run(self, session_id: str) -> bool:
        from cognition_protocols_worker import kg
        from cognition_protocols_worker.detectors import detect
        from cognition_protocols_worker.reports import record_findings

        reader, writer, evaluators = self._parts()
        findings = detect(kg.fetch_session(reader, session_id), self._detectors)
        activated = [name for name, found in findings.items() if found.activated]
        logger.info(
            "Session %s: protocols enabled=%s activated=%s",
            session_id,
            [name for name, found in findings.items() if found.enabled],
            activated,
        )
        if not record_findings(writer, session_id, findings):
            logger.warning("Session %s is not in the graph: no protocol finding written", session_id)
            return False
        ok = True
        for name in activated:
            evaluator = evaluators.get(name)
            if evaluator is None:
                continue
            try:
                evaluation = evaluator.evaluate(session_id)
            except Exception:
                logger.exception("Session %s: evaluating protocol %s failed", session_id, name)
                ok = False
                continue
            if not writer.save_protocol_execution_metrics(session_id, name, evaluation.passed):
                ok = False
                continue
            logger.info(
                "Session %s: protocol %s: %d metric(s) stored, %d skipped",
                session_id,
                name,
                len(evaluation.passed),
                len(evaluation.failed),
            )
        return ok


def preload_model_clients() -> None:
    """Import the HTTP stack of the model clients now, on the calling thread.

    The jobs import it on first use, and two of them can do so at the same moment (failure detection and the MCE judge
    metrics start together on the first session). ``openai`` reads ``httpx`` from ``sys.modules`` without importing
    it, so a job that runs while another is still importing ``httpx`` sees it half built and fails with
    ``partially initialized module 'httpx' has no attribute 'Timeout'``. Importing once, before any job thread exists,
    removes the race. The stack is ``httpx`` for ``openai`` 2 and ``httpx2`` for ``openai`` 3, so each is imported
    only if it is installed.
    """
    for name in ("httpx", "httpx2"):
        try:
            importlib.import_module(name)
        except ImportError:
            logger.debug("%s is not installed", name)
    importlib.import_module("openai")


def follow_ups(
    config: LiteConfig,
    mce: MCERunner | None = None,
    detector: FailureDetector | None = None,
    protocols: ProtocolRunner | None = None,
) -> tuple:
    """The jobs that run after a session is normalized, as the pipeline wants them: ``session_id -> Job``."""
    jobs = []
    if config.llm == "claude-cli":
        from scope_lite.claude_cli import install_llm_service

        install_llm_service(claude_cli(config))  # the judges of MCE and of the protocols call it
        logger.info(
            "Model calls go through the `%s` command (model: %s), not an API endpoint",
            config.claude_bin,
            config.claude_model or "the Claude Code default",
        )
    elif config.llm_configured():
        logger.info(
            "Model calls go to %s (model: %s)",
            os.getenv("LLM_BASE_MODEL_URL_MCE") or "the OpenAI endpoint",
            os.getenv("LLM_MODEL_NAME") or "default",
        )
    if config.failures_enabled() or config.protocols_enabled() or (config.mce == "on" and config.judge_enabled()):
        preload_model_clients()
    if config.mce == "on":
        runner = mce or MCERunner(config)
        if runner.has_metrics:
            jobs.append(lambda session_id: Job("mce", session_id, partial(runner.run, session_id), pool=LLM))
        else:
            logger.warning("No MCE metric is left to compute without the judge metrics: MCE is not run")
    if config.failures_enabled():
        found = detector or FailureDetector(config)
        jobs.append(found.job)
    if config.protocols_enabled():
        runner_p = protocols or ProtocolRunner()
        jobs.append(lambda session_id: Job("protocols", session_id, partial(runner_p.run, session_id), pool=LLM))
    return tuple(jobs)
