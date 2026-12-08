#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The analysis jobs that follow a normalization: MCE metrics and cognitive-failure detection.

Both read the session from the graph the normalization just wrote and write their results back to it. The logic
is the one of the two workers' libraries (``MCEWorkerService``, ``cognitive_failure_worker.agent``); only the
small glue around them, which the workers keep in their ``BaseWorker`` subclasses, is here.
"""

from __future__ import annotations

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


def preload_model_clients() -> None:
    """Import the HTTP stack of the model clients now, on the calling thread.

    The jobs import it on first use, and two of them can do so at the same moment (failure detection and the MCE judge
    metrics start together on the first session). ``openai`` reads ``httpx`` from ``sys.modules`` without importing
    it, so a job that runs while another is still importing ``httpx`` sees it half built and fails with
    ``partially initialized module 'httpx' has no attribute 'Timeout'``. Importing once, before any job thread exists,
    removes the race.
    """
    import httpx  # noqa: F401
    import openai  # noqa: F401


def follow_ups(config: LiteConfig, mce: MCERunner | None = None, detector: FailureDetector | None = None) -> tuple:
    """The jobs that run after a session is normalized, as the pipeline wants them: ``session_id -> Job``."""
    jobs = []
    if config.failures_enabled() or (config.mce == "on" and config.judge_enabled()):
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
    return tuple(jobs)
