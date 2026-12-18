# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""The extraction pipeline: which extractors and relation extractors run, in which order.

Shared by every caller (the queue worker, its ``--save-result`` mode, the tests), so all extract the same way.
"""

from __future__ import annotations

from symbolic_extractor.comparison import (
    DEFAULT_SAME_CLAIM_THRESHOLD,
    DEFAULT_SIMILARITY_THRESHOLD,
)
from symbolic_extractor.concurrency import LLMExecutor
from symbolic_extractor.embeddings import TextEmbedder
from symbolic_extractor.extractor import SymbolicExtractor
from symbolic_extractor.extractors import (
    AgentSystemPromptExtractor,
    ClaimExtractionPrompt,
    DelegationClaimExtractor,
    ElementExtractor,
    GoalExtractionPrompt,
    SystemCapabilityExtractor,
    SystemConstraintExtractor,
    SystemTaskExtractor,
    TaskExtractionPrompt,
    ToolResultFactExtractor,
    UserConstraintPrompt,
)
from symbolic_extractor.limits import Bounds, ExtractionLimits
from symbolic_extractor.llm import OpenAIChatClient
from symbolic_extractor.relations import (
    ArgumentFactLinker,
    ArgumentOriginExtractor,
    CapabilityTaskRelationExtractor,
    ClaimRelationExtractor,
    CommonKnowledgeChecker,
    FactClaimLinker,
    GoalClaimRelationExtractor,
    TaskClaimRelationExtractor,
    TaskRelationExtractor,
)
from symbolic_extractor.relations.common_knowledge import (
    DEFAULT_CLAIMS_PER_REQUEST as DEFAULT_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST,
)


def build_pipeline(
    llm: OpenAIChatClient,
    *,
    embedder: TextEmbedder | None = None,
    same_claim_threshold: float = DEFAULT_SAME_CLAIM_THRESHOLD,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    match_input_facts: bool = True,
    executor: LLMExecutor | None = None,
    fact_claims_per_request: int = 4,
    common_knowledge_claims_per_request: int | None = DEFAULT_COMMON_KNOWLEDGE_CLAIMS_PER_REQUEST,
    limits: ExtractionLimits | None = None,
) -> SymbolicExtractor:
    """A ``SymbolicExtractor`` with every extractor and relation extractor. Without an ``embedder``,
    ``same_claims`` is not computed. ``executor`` (see ``concurrency``) lets the independent LLM requests
    run at the same time; without one they are sent one after the other. ``fact_claims_per_request`` is how
    many claims of one fact the ``FactClaimLinker`` judges in one request (1: one request per pair; more:
    the fact is sent once for the group, cheaper, but a harder question for a small model; 4 by default).
    ``common_knowledge_claims_per_request`` is how many claims the ``CommonKnowledgeChecker`` judges in one request:
    the claims that need a fact and have none are checked, with no source, as general knowledge (None: not
    checked, no request is made). ``limits`` bounds
    the work of the LLM (see ``limits``; the defaults when None); what it cut is in ``pipeline.bounds``."""
    bounds = Bounds(limits)
    extractors = [
        ElementExtractor(llm, ClaimExtractionPrompt(bounds), bounds),
        ToolResultFactExtractor(),
        # The system prompt of each agent, read once from the input of its first LLM call (no LLM).
        AgentSystemPromptExtractor(),
        # The standing tasks of each agent: one LLM request on the system prompt just read above
        # (must come right after it); the pipeline links them to every agent call of the agent.
        SystemTaskExtractor(llm, bounds),
        # The constraints (rules) of each agent: its own LLM request on the same system prompt, once per
        # agent (must come after AgentSystemPromptExtractor); linked to the tasks of the agent's calls.
        SystemConstraintExtractor(llm, bounds),
        # The capabilities (what the agent is able to do) of each agent: again its own LLM request on the
        # same system prompt, once per agent (must come after AgentSystemPromptExtractor); linked to every
        # agent call of the agent.
        SystemCapabilityExtractor(llm, bounds),
        # One goal per session, read from the Conversation node (user request + final response).
        ElementExtractor(llm, GoalExtractionPrompt(bounds), bounds),
        # The constraints the user states in that same request: a separate LLM request from the goal's;
        # linked to the goal.
        ElementExtractor(llm, UserConstraintPrompt(bounds), bounds),
        # One task per assignment, read from the input of each AgentCall (markers and routing
        # turns are skipped without an LLM request).
        ElementExtractor(llm, TaskExtractionPrompt(bounds), bounds, limit="tasks_per_call"),
        # The claims of the brief an agent call received from the agent that delegated to it
        # (needs the trajectory to find the caller; calls with no brief make no LLM request).
        DelegationClaimExtractor(llm, bounds),
    ]
    return SymbolicExtractor(
        extractors,
        embedder=embedder,
        same_claim_threshold=same_claim_threshold,
        similarity_threshold=similarity_threshold,
        match_input_facts=match_input_facts,
        executor=executor,
        bounds=bounds,
        # Always on, in both the per-session and the live mode: supported_by (claim -> fact),
        # conflicts_with / same_as / derived_from (claim -> input claims), implements (task ->
        # task of an earlier agent call) and achieves (task -> goal). GoalClaimRelationExtractor
        # judges, once the claims of the final answer are extracted, whether they satisfy the goal:
        # fulfils (claim -> goal). TaskClaimRelationExtractor judges, for each task, which of the
        # claims produced by it (produced_by, deterministic) fulfil it: fulfils (claim -> task).
        relation_extractors=[
            FactClaimLinker(llm, max_claims_per_request=fact_claims_per_request, bounds=bounds),
            ClaimRelationExtractor(llm, bounds),
            TaskRelationExtractor(llm, bounds),
            GoalClaimRelationExtractor(llm, bounds),
            TaskClaimRelationExtractor(llm, bounds),
            # supports (capability -> task): which capabilities of its agent support each task and system task,
            # judged once per task as soon as the capabilities of its agent are known.
            CapabilityTaskRelationExtractor(llm),
            # supported_by (fact -> claim): which claims its agent had made so far the arguments of each tool
            # call come from, judged once per tool call that has arguments.
            ArgumentOriginExtractor(llm, bounds),
            # supported_by (fact -> fact): which earlier tool results of its agent call each tool result was
            # obtained with (a string argument found in them); text matching and timestamps, no LLM.
            ArgumentFactLinker(),
            *(
                [CommonKnowledgeChecker(llm, common_knowledge_claims_per_request)]
                if common_knowledge_claims_per_request is not None
                else []
            ),
        ],
    )
