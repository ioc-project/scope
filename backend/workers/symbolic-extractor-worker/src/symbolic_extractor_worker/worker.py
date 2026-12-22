# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

import asyncio
import logging
import threading
from typing import Optional

from symbolic_extractor.comparison import (
    DEFAULT_SAME_CLAIM_THRESHOLD,
    DEFAULT_SIMILARITY_THRESHOLD,
)
from symbolic_extractor.limits import ExtractionLimits
from worker_base.base_worker import BaseWorker
from worker_base.queue_message import BaseQueueMessage

from symbolic_extractor_worker.report import WriteReport

logger = logging.getLogger(__name__)


class SymbolicExtractorWorker(BaseWorker):
    """Extracts the symbolic state of a session and writes it to the KG.

    The worker is the only place where the extraction library and the KG meet. For each session it reads the
    session and its trajectory through the API library (``scope.client.neurosymbolic``), hands them to the
    extraction library (``symbolic_extractor.pipeline.build_pipeline``: claims, facts, goals, tasks, constraints,
    capabilities, system prompts and the relations between them, with an LLM), turns the result into nodes and
    edges (``symbolic_extractor.graph.to_graph``) and writes them through the API library
    (``replace=True``: the symbolic state already written for the session is deleted first, because a new
    extraction can word claims differently and so change their ids).
    ``same_claims`` is computed with the embedding model of the environment (``EMBEDDING_MODEL_NAME``, through
    dem's ``OpenAIEmbedder``, as in scope's embedding worker) unless ``same_claims=False``; the KG has no
    relation for it, so it only shows in the extraction result.

    The settings of the extraction are arguments, resolved by the CLI (option, then environment variable, then
    default): ``llm_concurrency`` (size of the pool of LLM requests, shared by all the sessions) and the arguments
    of ``build_pipeline`` ``fact_claims_per_request``, ``match_input_facts``, ``same_claim_threshold``,
    ``similarity_threshold`` and ``limits`` (the bounds on the LLM work of a session; the defaults when None).
    The worker reads no environment variable for them. What the limits cut in a session is logged as a warning
    and is in the ``WriteReport``.
    """

    def __init__(
        self,
        rabbitmq_url: str,
        input_queue: str,
        output_queue: Optional[list[str]] = None,
        feedback_queue=None,
        message_limit: int = -1,
        max_inflight_messages: int = 2,
        same_claims: bool = True,
        debug: bool = False,
        llm_concurrency: int = 4,
        fact_claims_per_request: int = 4,
        match_input_facts: bool = True,
        same_claim_threshold: float = DEFAULT_SAME_CLAIM_THRESHOLD,
        similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
        limits: Optional[ExtractionLimits] = None,
    ):
        super().__init__(
            rabbitmq_url=rabbitmq_url,
            input_queue=input_queue,
            output_queue=output_queue or [],
            feedback_queue=feedback_queue,
            message_limit=message_limit,
            max_inflight_messages=max_inflight_messages,
        )
        self.name = "SymbolicExtractorWorker"
        self.input_message_class = BaseQueueMessage
        self.debug = debug
        self._db = None
        self._llm = None
        self._embedder = None
        # Extractions run in threads (asyncio.to_thread): the first ones must not build the components, and so
        # import openai, concurrently.
        self._components_lock = threading.Lock()
        # One executor for all the sessions of the worker: its size (llm_concurrency) caps the LLM requests in
        # flight. None until the first extraction (or in a test): requests are sequential.
        self._executor = None
        self.same_claims = same_claims
        self.llm_concurrency = llm_concurrency
        self.fact_claims_per_request = fact_claims_per_request
        self.match_input_facts = match_input_facts
        self.same_claim_threshold = same_claim_threshold
        self.similarity_threshold = similarity_threshold
        self.limits = limits if limits is not None else ExtractionLimits()

    def _components(self):
        """The KG connector, the LLM client and (unless ``same_claims=False``) the embedder, built on first use
        (not at import). Thread-safe: ``_db`` is assigned last, so that a thread that sees it set finds the rest
        built."""
        if self._db is None:
            with self._components_lock:
                if self._db is None:
                    self._build_components()
        return self._db, self._llm

    def _build_components(self):
        from dotenv import find_dotenv, load_dotenv

        # The SCOPE API reads NEO4J_* from the process environment at import time and does not load .env
        # files itself: load ours first. Variables already exported keep precedence.
        load_dotenv(find_dotenv(usecwd=True))
        from scope.dependencies import get_neo4j_connector
        from symbolic_extractor.concurrency import LLMExecutor
        from symbolic_extractor.llm import OpenAIChatClient

        db = get_neo4j_connector()
        self._llm = OpenAIChatClient.from_env()
        self._executor = LLMExecutor(self.llm_concurrency)
        logger.info("LLM requests in flight: at most %d", self._executor.max_workers)
        if self.same_claims:
            from symbolic_extractor.embeddings import TextEmbedder

            # Same OpenAI-compatible embedder as scope's embedding worker (dem's OpenAIEmbedder).
            self._embedder = TextEmbedder.from_env()
        self._db = db

    def fetch_session(self, session_id: str):
        """Read one session and its trajectory from the KG (through the API library): the library's
        ``SessionData`` and ``SessionTrajectory``."""
        from scope.client.neurosymbolic import get_symbolic_extraction_input
        from symbolic_extractor.models import SessionData, SessionTrajectory

        db, _ = self._components()
        source = get_symbolic_extraction_input(db, session_id)
        return (
            SessionData.from_payload(source["session"]),
            SessionTrajectory.model_validate(source["trajectory"]),
        )

    def new_pipeline(self):
        """A pipeline for one session (it holds the state of a session: build one per session), with the
        worker's LLM client, embedder, executor and settings."""
        from symbolic_extractor.pipeline import build_pipeline

        _, llm = self._components()
        return build_pipeline(
            llm,
            embedder=self._embedder,
            executor=self._executor,
            fact_claims_per_request=self.fact_claims_per_request,
            match_input_facts=self.match_input_facts,
            same_claim_threshold=self.same_claim_threshold,
            similarity_threshold=self.similarity_threshold,
            limits=self.limits,
        )

    def _extract(self, session_id: str):
        """The extraction result of one session and the pipeline that made it (which holds what the limits cut)."""
        data, trajectory = self.fetch_session(session_id)
        pipeline = self.new_pipeline()
        return pipeline.process(data, trajectory=trajectory), pipeline

    def extract_result(self, session_id: str):
        """Read one session from the KG (through the API library) and extract its symbolic state, without
        writing it: the library's ``ExtractionResult``."""
        return self._extract(session_id)[0]

    def extract(self, session_id: str) -> WriteReport:
        """Extract one session and write it to the KG (through the API library); the write report."""
        from scope.client.neurosymbolic import write_symbolic_state
        from symbolic_extractor.graph import to_graph

        result, pipeline = self._extract(session_id)
        graph = to_graph(result)
        written = write_symbolic_state(
            self._db, session_id, graph.node_rows(), graph.edge_rows(), replace=True
        )
        report = WriteReport.from_write(session_id, written, graph, dropped=pipeline.bounds.dropped)
        if report.dropped:
            logger.warning(
                "Session %s: the limits cut part of the input of the LLM (%s): see the warnings above",
                session_id,
                pipeline.bounds.summary(),
            )
        logger.info("Session %s: %s", session_id, report.summary())
        return report

    async def handle_message(self, msg: BaseQueueMessage):
        logger.info("SymbolicExtractorWorker: extracting session %s", msg.session_id)
        try:
            report = await asyncio.to_thread(self.extract, msg.session_id)
        except Exception:
            # The session is still forwarded: the metrics (mce) are fed from here and read the raw conversation of
            # a session without symbolic state; the failure detection finds none and writes nothing.
            logger.exception(
                "Extraction failed for session_id=%s, forwarding it without symbolic state",
                msg.session_id,
            )
        else:
            if not report.complete:
                logger.warning(
                    "Session %s was written with gaps: %s", msg.session_id, report.summary()
                )
        self.output_messages = [
            BaseQueueMessage(
                job_id=msg.job_id,
                session_id=msg.session_id,
                workflow_id=msg.workflow_id,
                local_file=msg.local_file,
            )
        ]
        return True
