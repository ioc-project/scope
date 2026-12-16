# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

import logging
from types import SimpleNamespace

import pytest

from symbolic_extractor.llm import LITELLM_COST_HEADER, OpenAIChatClient
from symbolic_extractor.usage import TokenPricing


class _RawResponse:
    def __init__(self, headers):
        self.headers = headers

    def parse(self):
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=1_000_000, completion_tokens=500_000),
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))],
        )


def _client(headers, pricing):
    client = OpenAIChatClient(api_key="x", pricing=pricing)
    create = lambda **_: _RawResponse(headers)  # noqa: E731
    client._client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(with_raw_response=SimpleNamespace(create=create))
        )
    )
    return client


PRICING = TokenPricing(input_per_1m=2.0, output_per_1m=10.0)  # 1M in + 0.5M out = 7.0


def test_proxy_cost_has_priority_over_env_prices():
    usage = _client({LITELLM_COST_HEADER: "0.25"}, PRICING).complete_json("s", "u").usage
    assert usage.cost_usd == pytest.approx(0.25)
    assert usage.total_tokens == 1_500_000


def test_env_prices_are_the_fallback_when_the_proxy_reports_nothing():
    assert _client({}, PRICING).complete_json("s", "u").usage.cost_usd == pytest.approx(7.0)


def test_unparseable_proxy_cost_falls_back_to_env_prices():
    usage = _client({LITELLM_COST_HEADER: "n/a"}, PRICING).complete_json("s", "u").usage
    assert usage.cost_usd == pytest.approx(7.0)


def test_cost_is_none_without_proxy_cost_and_prices():
    assert _client({}, None).complete_json("s", "u").usage.cost_usd is None


class _Chain:
    def __init__(self, metadata):
        self._metadata = metadata

    def invoke(self, input):
        raw = SimpleNamespace(response_metadata=self._metadata)
        return {"raw": raw, "parsed": None, "parsing_error": None}


def _structured_client(metadata, pricing=None):
    client = OpenAIChatClient(api_key="x", pricing=pricing)
    client._langchain_client = SimpleNamespace(with_structured_output=lambda **_: _Chain(metadata))
    return client


def test_structured_reply_without_metadata_is_still_counted_and_warns_once(caplog):
    client = _structured_client({})
    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.llm"):
        first = client.complete_structured_output("hi", object).usage
        second = client.complete_structured_output("hi", object).usage
    assert (first.calls, first.total_tokens, first.cost_usd) == (1, 0, None)
    assert first.unpriced_calls == 1
    assert second.calls == 1
    messages = [r.getMessage() for r in caplog.records]
    assert sum("no token usage" in m for m in messages) == 1
    assert sum("cost of structured requests is unknown" in m for m in messages) == 1


def test_structured_reply_with_tokens_and_proxy_cost_does_not_warn(caplog):
    metadata = {
        "headers": {LITELLM_COST_HEADER: "0.25"},
        "token_usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.llm"):
        usage = _structured_client(metadata).complete_structured_output("hi", object).usage
    assert usage.cost_usd == pytest.approx(0.25)
    assert usage.total_tokens == 15
    assert not caplog.records


def test_structured_cost_falls_back_to_prices_without_a_header(caplog):
    metadata = {"token_usage": {"prompt_tokens": 1_000_000, "completion_tokens": 500_000}}
    with caplog.at_level(logging.WARNING, logger="symbolic_extractor.llm"):
        usage = _structured_client(metadata, PRICING).complete_structured_output("hi", object).usage
    assert usage.cost_usd == pytest.approx(7.0)
    assert not caplog.records
