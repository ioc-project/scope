# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

# Load .env BEFORE any other imports so that libraries reading os.environ at import time see it.
import os

from dotenv import load_dotenv

_here = os.path.dirname(os.path.abspath(__file__))
# symbolic-extractor-worker/.env (src/symbolic_extractor_worker/../../.env)
# Variables set by the runtime (docker --env-file/-e) keep precedence.
load_dotenv(dotenv_path=os.path.abspath(os.path.join(_here, "..", "..", ".env")), override=False)

import asyncio  # noqa: E402
import logging  # noqa: E402
from dataclasses import fields  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Optional  # noqa: E402

import click  # noqa: E402
from symbolic_extractor.comparison import (  # noqa: E402
    DEFAULT_SAME_CLAIM_THRESHOLD,
    DEFAULT_SIMILARITY_THRESHOLD,
)
from symbolic_extractor.limits import ExtractionLimits  # noqa: E402
from worker_base.base_worker import BaseWorker  # noqa: E402
from worker_base.utils import (  # noqa: E402
    configure_worker_logging,
    mask_url_password,
    resolve_max_inflight_messages,
    resolve_rabbitmq_url,
)

from symbolic_extractor_worker import queues, worker  # noqa: E402

logger = logging.getLogger(__name__)

# Environment variables of the extraction settings (option, then variable, then default).
LLM_CONCURRENCY_ENV = "SYMBOLIC_LLM_CONCURRENCY"
FACT_CLAIMS_PER_REQUEST_ENV = "SYMBOLIC_FACT_CLAIMS_PER_REQUEST"
COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST_ENV = "SYMBOLIC_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST"
MATCH_INPUT_FACTS_ENV = "SYMBOLIC_EXTRACTOR_MATCH_INPUT_FACTS"
#: One variable per limit of the library: ``SYMBOLIC_LIMIT_`` and the name of the limit in capitals.
LIMIT_ENV_PREFIX = "SYMBOLIC_LIMIT_"
LIMIT_NAMES = tuple(field.name for field in fields(ExtractionLimits))
#: Values that remove a bound.
_NO_BOUND_VALUES = {"none", "unlimited"}

DEFAULT_LLM_CONCURRENCY = 4
DEFAULT_FACT_CLAIMS_PER_REQUEST = 4
DEFAULT_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST = 10

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def _resolve_count(
    option_value: Optional[int], env_name: str, default: int, minimum: int = 1
) -> int:
    """The option, else the whole number >= ``minimum`` in ``env_name`` (empty counts as not set), else
    ``default``."""
    if option_value is not None:
        return option_value
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = minimum - 1
    if value < minimum:
        raise click.UsageError(f"{env_name} must be a whole number >= {minimum}, got {raw!r}")
    return value


def _parse_limit(raw: str, source: str) -> Optional[int]:
    """A whole number >= 1, or None (no bound) for ``none``/``unlimited``; ``source`` names where it came from."""
    if raw.lower() in _NO_BOUND_VALUES:
        return None
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        raise click.UsageError(
            f"{source} must be a whole number >= 1, or none to remove the bound, got {raw!r}"
        )
    return value


def _resolve_limits(options: tuple[str, ...]) -> ExtractionLimits:
    """The limits of the extraction: each ``--limit NAME=VALUE``, else ``SYMBOLIC_LIMIT_<NAME>`` (empty counts as
    not set), else the default of the library. ``NAME`` is a field of ``ExtractionLimits``."""
    values: dict[str, Optional[int]] = {}
    for name in LIMIT_NAMES:
        env_name = LIMIT_ENV_PREFIX + name.upper()
        raw = os.getenv(env_name, "").strip()
        if raw:
            values[name] = _parse_limit(raw, env_name)
    for option in options:
        name, separator, raw = option.partition("=")
        name = name.strip().replace("-", "_")
        if not separator or name not in LIMIT_NAMES:
            raise click.UsageError(
                f"--limit expects NAME=VALUE with NAME one of {', '.join(LIMIT_NAMES)}, got {option!r}"
            )
        values[name] = _parse_limit(raw.strip(), f"--limit {name}")
    return ExtractionLimits(**values)


def _resolve_match_input_facts(no_fact_match: bool) -> bool:
    """``--no-fact-match``, else ``SYMBOLIC_EXTRACTOR_MATCH_INPUT_FACTS`` (true/false; empty counts as not set), else True."""
    if no_fact_match:
        return False
    raw = os.getenv(MATCH_INPUT_FACTS_ENV, "").strip().lower()
    if not raw or raw in _TRUE_VALUES:
        return True
    if raw in _FALSE_VALUES:
        return False
    raise click.UsageError(f"{MATCH_INPUT_FACTS_ENV} must be true or false, got {raw!r}")


def _build_worker(
    rabbitmq_url: str,
    input_queue: str,
    output_queue: Optional[list[str]],
    feedback_queue: Optional[str],
    max_sessions: int,
    max_inflight_messages: int,
    same_claims: bool,
    debug: bool,
    llm_concurrency: int,
    fact_claims_per_request: int,
    common_knowledge_claims_per_request: int,
    match_input_facts: bool,
    same_claim_threshold: float,
    similarity_threshold: float,
    limits: ExtractionLimits,
) -> BaseWorker:
    return worker.SymbolicExtractorWorker(
        rabbitmq_url=rabbitmq_url,
        input_queue=input_queue,
        output_queue=output_queue or [],
        feedback_queue=feedback_queue,
        message_limit=max_sessions,
        max_inflight_messages=max_inflight_messages,
        same_claims=same_claims,
        debug=debug,
        llm_concurrency=llm_concurrency,
        fact_claims_per_request=fact_claims_per_request,
        common_knowledge_claims_per_request=common_knowledge_claims_per_request,
        match_input_facts=match_input_facts,
        same_claim_threshold=same_claim_threshold,
        similarity_threshold=similarity_threshold,
        limits=limits,
    )


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--rabbitmq-url", type=str, default=None, help="RabbitMQ URL (default: RABBITMQ_URL)")
@click.option(
    "--input-queue",
    type=str,
    default=None,
    help=f"Input queue (default: {queues.NEW_SESSION_TO_SYMBOLIC_EXTRACTOR_Q}, "
    "or SYMBOLIC_EXTRACTOR_INPUT_QUEUE)",
)
@click.option(
    "--output-queue",
    type=str,
    multiple=True,
    default=None,
    help=f"Output queues (default: {queues.NEW_SESSION_TO_FAILURE_DETECTION_Q}, or "
    "SYMBOLIC_EXTRACTOR_OUTPUT_QUEUE, comma-separated)",
)
@click.option(
    "--feedback-queue",
    type=str,
    default=None,
    help="Feedback queue (optional, SYMBOLIC_EXTRACTOR_FEEDBACK_QUEUE)",
)
@click.option("--max-sessions", type=int, default=-1, help="Sessions to process (-1: unlimited)")
@click.option(
    "--max-inflight-messages",
    type=int,
    default=2,
    help="Sessions processed concurrently in one process (-1: auto CPU)",
)
@click.option(
    "--no-same-claims",
    is_flag=True,
    default=False,
    help="Skip the embedding comparison that adds same_claims (or SYMBOLIC_EXTRACTOR_NO_SAME_CLAIMS=1)",
)
@click.option("--debug", is_flag=True, default=False, help="Detailed logging")
@click.option("--run-once", is_flag=True, default=False, help="Single message mode (Argo)")
@click.option("--input", type=str, default=None, help="Input message file for --run-once")
@click.option("--output", type=str, default=None, help="Output file for --run-once")
@click.option(
    "--save-result",
    type=click.Path(file_okay=False),
    default=None,
    help="With --run-once: do not write to the KG, save the extraction result of each session of --input as "
    "DIR/output/<session_id>.json (and its trajectory as DIR/input/trajectory_<session_id>.json) instead; "
    "--output is not used",
)
@click.option(
    "--html",
    is_flag=True,
    default=False,
    help="With --save-result: also build the claims graph page (symbolic-extractor/scripts/claims_graph.py), "
    "DIR/output/<session_id>_claims.html",
)
@click.option(
    "--live",
    is_flag=True,
    default=False,
    help="With --save-result: replay each session node by node with live_process, as if it was in progress",
)
@click.option(
    "--llm-concurrency",
    type=click.IntRange(min=1),
    default=None,
    help="Maximum LLM requests in flight at the same time, for all the sessions of the worker together "
    f"(default: {LLM_CONCURRENCY_ENV}, or {DEFAULT_LLM_CONCURRENCY}; 1: one after the other)",
)
@click.option(
    "--fact-claims-per-request",
    type=click.IntRange(min=1),
    default=None,
    help="Maximum claims of one fact judged in one LLM request "
    f"(default: {FACT_CLAIMS_PER_REQUEST_ENV}, or {DEFAULT_FACT_CLAIMS_PER_REQUEST}; 1: one request per claim)",
)
@click.option(
    "--common-knowledge-claims-per-request",
    type=click.IntRange(min=0),
    default=None,
    help="Maximum claims judged in one LLM request by the common-knowledge check (the claims no fact backs: "
    "correct / incorrect / unknown, with no source); 0 turns the check off "
    f"(default: {COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST_ENV}, or {DEFAULT_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST})",
)
@click.option(
    "--no-fact-match",
    is_flag=True,
    default=False,
    help="Every fact of the earlier tool calls of an agent call is an input_fact, without checking that its text "
    f"occurs in the input of the LLM call (or {MATCH_INPUT_FACTS_ENV}=false)",
)
@click.option(
    "--limit",
    "limit_options",
    type=str,
    multiple=True,
    metavar="NAME=VALUE",
    help="A bound on the LLM work of a session, repeatable: NAME is one of "
    f"{', '.join(LIMIT_NAMES)}; VALUE a whole number >= 1, or none to remove the bound "
    f"(default: {LIMIT_ENV_PREFIX}<NAME>, or the default of the library). Whatever a limit cuts is logged",
)
@click.option(
    "--same-claim-threshold",
    type=float,
    default=DEFAULT_SAME_CLAIM_THRESHOLD,
    show_default=True,
    help="Minimum probability for an input claim to be listed in same_claims",
)
@click.option(
    "--similarity-threshold",
    type=float,
    default=DEFAULT_SIMILARITY_THRESHOLD,
    show_default=True,
    help="Embedding similarity at which two claims have probability 0.5 of being the same",
)
@click.option("--test", is_flag=True, default=False, help="Print 'I'm Alive' and exit")
def main(
    rabbitmq_url: Optional[str],
    input_queue: Optional[str],
    output_queue: tuple,
    feedback_queue: Optional[str],
    max_sessions: int,
    max_inflight_messages: int,
    no_same_claims: bool,
    debug: bool,
    run_once: bool,
    input: Optional[str],
    output: Optional[str],
    save_result: Optional[str],
    html: bool,
    live: bool,
    llm_concurrency: Optional[int],
    fact_claims_per_request: Optional[int],
    common_knowledge_claims_per_request: Optional[int],
    no_fact_match: bool,
    limit_options: tuple,
    same_claim_threshold: float,
    similarity_threshold: float,
    test: bool,
):
    """Run the symbolic extractor worker: extract the symbolic state of a session into the KG."""
    configure_worker_logging(debug=debug)
    if test:
        print("I'm Alive")
        return

    rabbitmq_url = resolve_rabbitmq_url(rabbitmq_url)
    input_queue = input_queue or os.getenv(
        "SYMBOLIC_EXTRACTOR_INPUT_QUEUE", queues.NEW_SESSION_TO_SYMBOLIC_EXTRACTOR_Q
    )
    output_env = os.getenv("SYMBOLIC_EXTRACTOR_OUTPUT_QUEUE")
    output_queues = list(output_queue) or (
        output_env.split(",") if output_env else [queues.NEW_SESSION_TO_FAILURE_DETECTION_Q]
    )
    feedback_queue = feedback_queue or os.getenv("SYMBOLIC_EXTRACTOR_FEEDBACK_QUEUE")
    inflight = resolve_max_inflight_messages(
        max_inflight_messages, error_subject="Symbolic extractor max inflight messages"
    )

    logger.info("RabbitMQ URL: %s", mask_url_password(rabbitmq_url))
    logger.info("Input queue: %s | output queues: %s", input_queue, output_queues)

    llm_concurrency = _resolve_count(llm_concurrency, LLM_CONCURRENCY_ENV, DEFAULT_LLM_CONCURRENCY)
    fact_claims_per_request = _resolve_count(
        fact_claims_per_request, FACT_CLAIMS_PER_REQUEST_ENV, DEFAULT_FACT_CLAIMS_PER_REQUEST
    )
    common_knowledge_claims_per_request = _resolve_count(
        common_knowledge_claims_per_request,
        COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST_ENV,
        DEFAULT_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST,
        minimum=0,
    )
    match_input_facts = _resolve_match_input_facts(no_fact_match)
    limits = _resolve_limits(limit_options)
    logger.info(
        "Extraction: llm concurrency %d | fact claims per request %d | common knowledge claims per request %s | "
        "match input facts %s | same claim threshold %s | similarity threshold %s",
        llm_concurrency,
        fact_claims_per_request,
        common_knowledge_claims_per_request or "off",
        match_input_facts,
        same_claim_threshold,
        similarity_threshold,
    )
    logger.info("Limits: %s", ", ".join(f"{name} {getattr(limits, name)}" for name in LIMIT_NAMES))

    built = _build_worker(
        rabbitmq_url=rabbitmq_url,
        input_queue="argo" if run_once else input_queue,
        output_queue=[] if run_once else output_queues,
        feedback_queue=None if run_once else feedback_queue,
        max_sessions=1 if run_once else max_sessions,
        max_inflight_messages=1 if run_once else inflight,
        same_claims=not (no_same_claims or os.getenv("SYMBOLIC_EXTRACTOR_NO_SAME_CLAIMS")),
        debug=debug,
        llm_concurrency=llm_concurrency,
        fact_claims_per_request=fact_claims_per_request,
        common_knowledge_claims_per_request=common_knowledge_claims_per_request,
        match_input_facts=match_input_facts,
        same_claim_threshold=same_claim_threshold,
        similarity_threshold=similarity_threshold,
        limits=limits,
    )
    try:
        if run_once:
            if not input:
                raise ValueError("--run-once mode requires --input")
            if save_result:
                from symbolic_extractor_worker.local_run import LocalRun, run_local

                run_local(
                    built,
                    input,
                    LocalRun(directory=Path(save_result), live=live, html=html),
                )
            else:
                if not output:
                    raise ValueError("--run-once mode requires --output (or --save-result)")
                asyncio.run(built.run_argo_message(input, output))
        else:
            asyncio.run(built.run())
    except KeyboardInterrupt:
        logger.info("Worker interrupted by user")
    except Exception as exc:
        logger.exception("Worker failed with error: %s", exc)
        raise


if __name__ == "__main__":
    main()
