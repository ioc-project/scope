#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The analysis jobs that follow a normalization: MCE metrics, cognitive-failure detection and cognition protocols.

They read the session from the graph the normalization just wrote and write their results back to it. The logic
is the one of the workers' libraries (``MCEWorkerService``, ``cognitive_failure_worker.agent``,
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

                if os.getenv("OPENAI_API_KEY") or os.getenv("LLM_BASE_MODEL_URL_MCE"):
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


# chat(messages, tools, force_tool) -> ChatReply, the model call of the detection agent
Chat = Callable[[list, list, "str | None"], Any]


class FailureDetector:
    """Looks for the configured cognitive failures in a session and writes a report for each one found."""

    def __init__(self, config: LiteConfig, kg: Callable[[], Any] | None = None, chat: Chat | None = None):
        from cognitive_failure_worker.failures import select_failures
        from cognitive_failure_worker.trace_file import sweep_stale

        path = config.resolved_failure_config()
        settings = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        unknown = set(settings) - {"failures"}
        if unknown:  # a misspelt setting stops the daemon at startup, not every session
            raise ValueError(f"Unknown setting(s) in {path}: {', '.join(sorted(unknown))}")
        codes = settings.get("failures") or []
        self.failures = select_failures([codes] if isinstance(codes, str) else codes)
        self._kg = kg
        self._chat_override = chat
        self._client: Any = None
        self._client_lock = threading.Lock()
        sweep_stale()  # trace files a killed process left behind

    def _get_kg(self) -> Any:
        if self._kg is not None:
            return self._kg()
        from scope.dependencies import get_neo4j_connector

        return get_neo4j_connector()

    def _chat(self, messages: list, tools: list, force_tool: str | None) -> Any:
        from cognitive_failure_worker.agent import ChatReply, ToolCall

        if self._chat_override is not None:
            return self._chat_override(messages, tools, force_tool)
        with self._client_lock:
            if self._client is None:
                from openai import OpenAI

                self._client = OpenAI(
                    api_key=os.getenv("OPENAI_API_KEY", ""),
                    base_url=os.getenv("LLM_BASE_MODEL_URL_MCE", "https://api.openai.com/v1"),
                )
        options = {"tool_choice": {"type": "function", "function": {"name": force_tool}}} if force_tool else {}
        response = self._client.chat.completions.create(
            model=os.getenv("LLM_MODEL_NAME", "gpt-4o"), messages=messages, tools=tools, temperature=0, **options
        )
        message = response.choices[0].message
        usage = getattr(response, "usage", None)
        return ChatReply(
            content=message.content or "",
            tool_calls=[ToolCall(c.id, c.function.name, c.function.arguments) for c in message.tool_calls or []],
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        )

    def run(self, session_id: str) -> bool:
        from cognitive_failure_worker.agent import investigate
        from cognitive_failure_worker.detector import DetectorError
        from scope.client.dal import get_session_trajectory
        from scope.client.failures import write_cognitive_failure_reports

        if not self.failures:
            return True
        kg = self._get_kg()
        trajectory = get_session_trajectory(kg, session_id)
        if not trajectory["steps"]:
            logger.warning("Session %s has no trajectory steps: nothing to detect", session_id)
            return True
        try:
            result = investigate(trajectory, self.failures, self._chat)
        except DetectorError as exc:  # the model gave no usable answer: not retried, a retry costs another judge call
            logger.error("Cognitive failure detection failed for session %s: %s", session_id, exc)
            return True
        written = write_cognitive_failure_reports(kg, session_id, [d.as_dict() for d in result.detections])
        logger.info(
            "Session %s: %d failure(s) detected, %d written | turns=%d tokens=%d",
            session_id,
            len(result.detections),
            written,
            result.turns,
            result.prompt_tokens + result.completion_tokens,
        )
        return True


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
        if found.failures:
            jobs.append(lambda session_id: Job("failures", session_id, partial(found.run, session_id), pool=LLM))
        else:
            logger.warning("No cognitive failure is configured: nothing will be detected")
    if config.protocols_enabled():
        runner_p = protocols or ProtocolRunner()
        jobs.append(lambda session_id: Job("protocols", session_id, partial(runner_p.run, session_id), pool=LLM))
    return tuple(jobs)
