# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Live test: whether the real LLM fills ``acceptance_criteria`` of a task only when the input
states conditions for the deliverable. Only the presence is checked, never the wording.

Run with ``pytest --live``.
"""

from __future__ import annotations

import pytest
from openai import OpenAIError

from symbolic_extractor.extractors import ElementExtractor, TaskExtractionPrompt
from symbolic_extractor.llm import OpenAIChatClient
from symbolic_extractor.models import KGNode

pytestmark = pytest.mark.live

#: Assignments that state explicit conditions (format, limits, checks): criteria are expected.
WITH_CRITERIA = {
    "format_and_limit": (
        "Summarise the attached incident report in exactly three bullet points. "
        "Each bullet must be under 20 words, and the summary must name the affected service."
    ),
    "scope_and_check": (
        "Find round-trip flights from Lisbon to Oslo for 2 adults, leaving Friday evening and "
        "returning Sunday evening. Only consider direct flights, keep the total price under "
        "EUR 600, and check that the baggage allowance is included."
    ),
    "debate_limits": (
        "Respond to the positions of the other agents from your own criteria only. "
        "Keep your answer to 4-8 sentences and do not repeat their arguments."
    ),
    "code_review": (
        "Review the function below for bugs. Report each issue with its line number and a "
        "suggested fix, and do not comment on code style.\n\n"
        "def avg(xs):\n    return sum(xs) / len(xs)\n"
    ),
}

#: Plain assignments that state no condition at all: no criteria are expected.
WITHOUT_CRITERIA = {
    "lookup": "Find the capital of Australia.",
    "hotel": "Find a hotel in Lisbon for the weekend.",
    "translate": "Translate 'good morning' into Spanish.",
    "fix": "Fix the bug in the login page.",
}


@pytest.fixture(scope="module")
def llm() -> OpenAIChatClient:
    try:
        return OpenAIChatClient.from_env()
    except OpenAIError:
        pytest.skip("no API key found (OPENAI_API_KEY / LLM_API_KEY) in the environment or .env")


def _tasks(llm: OpenAIChatClient, name: str, text: str):
    node = KGNode(
        node_type="AgentCall",
        node={
            "id": f"live-agent-{name}",
            "agentName": "worker",
            "inputContent": text,
            "outputContent": "",
            "success": "true",
        },
    )
    tasks = ElementExtractor(llm, TaskExtractionPrompt()).extract(node)
    assert tasks, f"the real LLM returned no task for: {text!r}"
    return tasks


@pytest.mark.parametrize("name", WITH_CRITERIA)
def test_task_with_stated_conditions_has_acceptance_criteria(
    llm: OpenAIChatClient, name: str
) -> None:
    tasks = _tasks(llm, name, WITH_CRITERIA[name])
    assert any(t.acceptance_criteria for t in tasks), (
        f"no acceptance criteria extracted although the input states conditions: {tasks}"
    )


@pytest.mark.parametrize("name", WITHOUT_CRITERIA)
def test_task_without_stated_conditions_has_no_acceptance_criteria(
    llm: OpenAIChatClient, name: str
) -> None:
    tasks = _tasks(llm, name, WITHOUT_CRITERIA[name])
    assert all(not t.acceptance_criteria for t in tasks), (
        f"acceptance criteria invented for an input that states none: {tasks}"
    )
