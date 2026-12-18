#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import logging
import sqlite3
import time
from types import SimpleNamespace

import pytest
from pydantic import BaseModel
from symbolic_extractor.llm import LLMReply, StructuredOutputReply, TextReply
from symbolic_extractor.usage import LLMUsage

from scope_lite.analysis import FailureDetector
from scope_lite.config import LiteConfig
from scope_lite.reply_cache import CachedChatClient, ReplyCache


class Answer(BaseModel):
    claims: list[str]


class Model:
    """What the extractor would call: counts the requests that reach it."""

    def __init__(self, ok=True):
        self.requests = []
        self.ok = ok

    def complete_json(self, system, user):
        self.requests.append(("json", system, user))
        return LLMReply(
            data={"claims": [user]}, usage=LLMUsage(calls=1, prompt_tokens=10, completion_tokens=5, cost_usd=0.01)
        )

    def complete_text(self, system, user):
        self.requests.append(("text", system, user))
        return TextReply(text=f"text:{user}", usage=LLMUsage(calls=1, prompt_tokens=3))

    def complete_structured_output(self, llm_input, schema):
        self.requests.append(("structured", [m.content for m in llm_input]))
        if not self.ok:
            return StructuredOutputReply(
                raw_output="nope", parsed_output=None, parsing_error=ValueError("bad"), usage=LLMUsage(calls=1)
            )
        return StructuredOutputReply(
            raw_output='{"claims": ["a"]}',
            parsed_output=schema.model_construct(claims=["a"]),
            parsing_error=None,
            usage=LLMUsage(calls=1),
        )

    some_setting = 7


def messages(*texts):
    return [SimpleNamespace(type="system" if i == 0 else "human", content=t) for i, t in enumerate(texts)]


@pytest.fixture
def cache(tmp_path):
    return ReplyCache(tmp_path / "cache.sqlite3")


def test_a_request_asked_twice_reaches_the_model_once(cache):
    model = Model()
    first = CachedChatClient(model, cache, "m").complete_json("sys", "q")
    again_client = CachedChatClient(model, cache, "m")  # a later extraction of the same session
    again = again_client.complete_json("sys", "q")
    assert first.data == again.data == {"claims": ["q"]}
    assert len(model.requests) == 1
    assert (again_client.hits, again_client.calls) == (1, 0)
    assert (
        again.usage.calls == 0 and again.usage.total_tokens == 0 and again.usage.cost_usd is None
    )  # a hit costs nothing
    assert first.usage.calls == 1  # the call that was made keeps its usage


def test_text_and_structured_replies_are_reused_too(cache):
    model = Model()
    CachedChatClient(model, cache, "m").complete_text("s", "u")
    CachedChatClient(model, cache, "m").complete_structured_output(messages("sys", "q"), Answer)
    client = CachedChatClient(model, cache, "m")
    text = client.complete_text("s", "u")
    structured = client.complete_structured_output(messages("sys", "q"), Answer)
    assert len(model.requests) == 2 and client.hits == 2 and client.calls == 0
    assert text.text == "text:u"
    assert structured.parsed_output == Answer(claims=["a"]) and structured.parsing_error is None
    assert structured.raw_output == '{"claims": ["a"]}' and structured.usage.calls == 0


def test_a_new_node_is_asked_and_the_old_ones_are_not(cache):
    model = Model()
    CachedChatClient(model, cache, "m").complete_json("sys", "node 1")
    client = CachedChatClient(model, cache, "m")
    client.complete_json("sys", "node 1")
    client.complete_json("sys", "node 2")  # what the session got since
    assert [r[2] for r in model.requests] == ["node 1", "node 2"]
    assert (client.hits, client.calls) == (1, 1)


def test_the_model_is_part_of_the_request(cache):
    model = Model()
    CachedChatClient(model, cache, "model-a").complete_json("s", "u")
    CachedChatClient(model, cache, "model-b").complete_json("s", "u")
    assert len(model.requests) == 2


def test_the_kind_and_the_schema_are_part_of_the_request(cache):
    model = Model()
    client = CachedChatClient(model, cache, "m")
    client.complete_json("s", "u")
    client.complete_text("s", "u")
    assert len(model.requests) == 2

    class Other(BaseModel):
        claims: list[str]
        extra: int = 0

    client.complete_structured_output(messages("s", "u"), Answer)
    client.complete_structured_output(messages("s", "u"), Other)
    assert len(model.requests) == 4


def test_a_reply_that_did_not_parse_is_asked_again(cache):
    model = Model(ok=False)
    CachedChatClient(model, cache, "m").complete_structured_output(messages("s", "u"), Answer)
    client = CachedChatClient(model, cache, "m")
    reply = client.complete_structured_output(messages("s", "u"), Answer)
    assert len(model.requests) == 2 and client.hits == 0 and reply.parsing_error is not None


def test_a_stored_reply_that_no_longer_fits_the_schema_is_asked_again(cache):
    model = Model()
    CachedChatClient(model, cache, "m").complete_structured_output(messages("s", "u"), Answer)

    class Stricter(BaseModel):
        claims: list[str]
        count: int  # required now

    # same key only if the schema is the same, so force the stored value under the new schema's key
    from scope_lite.reply_cache import _key

    key = _key("structured", "m", [["system", "s"], ["human", "u"]], Stricter.model_json_schema())
    cache.put(key, '{"raw": "x", "parsed": {"claims": ["a"]}}')
    client = CachedChatClient(model, cache, "m")
    client.complete_structured_output(messages("s", "u"), Stricter)
    assert client.hits == 0 and client.calls == 1


def test_a_broken_cache_is_a_miss_not_an_error(cache, caplog):
    class Broken:
        def get(self, key):
            raise sqlite3.OperationalError("disk I/O error")

        def put(self, key, value):
            raise sqlite3.OperationalError("disk I/O error")

    model = Model()
    with caplog.at_level(logging.WARNING):
        reply = CachedChatClient(model, Broken(), "m").complete_json("s", "u")
    assert reply.data == {"claims": ["u"]} and len(model.requests) == 1
    assert "could not be read" in caplog.text and "could not be written" in caplog.text


def test_the_other_attributes_of_the_client_are_the_models(cache):
    assert CachedChatClient(Model(), cache, "m").some_setting == 7


def age(path, key, days):
    with sqlite3.connect(path) as db:
        db.execute("UPDATE replies SET used = ? WHERE key = ?", (time.time() - days * 86400, key))


def test_replies_not_used_for_too_long_are_dropped(tmp_path):
    path = tmp_path / "c.sqlite3"
    cache = ReplyCache(path, max_age_days=2)
    cache.put("old", "1")
    cache.put("new", "2")
    age(path, "old", 3)
    assert cache.prune() == 1
    assert cache.get("old") is None and cache.get("new") == "2"
    cache.put("kept", "3")
    age(path, "kept", 1)
    assert ReplyCache(path, max_age_days=2).get("kept") == "3"  # also when it is opened
    assert ReplyCache(path).max_age_days == 30.0  # the default keeps a month


def test_an_older_layout_of_the_file_is_started_again(tmp_path):
    path = tmp_path / "c.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE replies (key TEXT PRIMARY KEY, value TEXT NOT NULL, created REAL NOT NULL)")
        db.execute("INSERT INTO replies VALUES ('k', 'v', 1)")
    cache = ReplyCache(path)
    assert cache.get("k") is None
    cache.put("k", "v")
    assert cache.get("k") == "v"


def test_an_extraction_that_ends_drops_what_its_session_no_longer_uses(cache):
    cache.put("a", "1", "s1")
    cache.put("b", "2", "s1")  # a prompt that changed when the session grew: nothing asks for it any more
    cache.put("other", "3", "s2")
    assert cache.finish("s1", ["a"]) == 1
    assert cache.get("a") == "1" and cache.get("b") is None
    assert cache.get("other") == "3"  # another session is not touched


def test_an_entry_used_by_another_session_moves_to_it(cache):
    cache.put("shared", "1", "s1")  # the same request in two sessions (a system prompt, say)
    cache.finish("s2", ["shared"])
    assert cache.finish("s1", []) == 0 and cache.get("shared") == "1"  # it is s2's now
    assert cache.finish("s2", []) == 1 and cache.get("shared") is None


def test_the_sweep_handles_more_keys_than_one_statement_takes(cache):
    keys = [f"k{i}" for i in range(1300)]
    for key in keys:
        cache.put(key, "v", "s1")
    assert cache.finish("s1", keys[:1000]) == 300
    assert cache.stats()["entries"] == 1000


def test_the_entries_of_a_session_that_left_the_graph_are_dropped(cache, tmp_path):
    from scope_lite.reply_cache import forget_sessions

    cache.put("a", "1", "gone")
    cache.put("b", "2", "stays")
    assert forget_sessions(tmp_path / "cache.sqlite3", ["gone"]) == 1
    assert cache.get("a") is None and cache.get("b") == "2"
    assert forget_sessions(tmp_path / "nothing.sqlite3", ["gone"]) == 0
    assert not (tmp_path / "nothing.sqlite3").exists()  # no cache is made to forget something


def test_the_file_stays_under_its_size_least_recently_used_first(tmp_path):
    path = tmp_path / "c.sqlite3"
    cache = ReplyCache(path, max_bytes=100)
    for i, key in enumerate(["a", "b", "c"]):
        cache.put(key, "x" * 40)
        age(path, key, 3 - i)  # a is the oldest use, c the newest
    assert cache.stats()["bytes"] == 120
    cache.prune()
    assert cache.get("a") is None and cache.get("b") == "x" * 40 and cache.get("c") == "x" * 40
    assert cache.stats()["bytes"] <= 100


def test_the_file_gives_the_freed_space_back(tmp_path):
    import os

    path = tmp_path / "c.sqlite3"
    cache = ReplyCache(path, max_bytes=10_000)
    for i in range(200):
        cache.put(f"k{i}", "x" * 3000)
    grown = os.path.getsize(path)
    cache.prune()
    assert cache.stats()["bytes"] <= 10_000
    assert os.path.getsize(path) < grown / 5


def test_an_extraction_that_ends_applies_the_size_limit_too(tmp_path):
    cache = ReplyCache(tmp_path / "c.sqlite3", max_bytes=100)
    for key in ("a", "b", "c"):
        cache.put(key, "x" * 40, "s1")
    cache.finish("s1", ["a", "b", "c"])
    assert cache.stats()["bytes"] <= 100 and cache.stats()["entries"] == 2


def test_the_client_tells_the_cache_what_the_extraction_used(cache):
    model = Model()
    cache.put("stale", "x", "s1")
    first = CachedChatClient(model, cache, "m", "s1")
    first.complete_json("s", "u1")
    first.complete_json("s", "u2")
    first.finish()
    assert cache.get("stale") is None and cache.stats()["entries"] == 2
    second = CachedChatClient(model, cache, "m", "s1")
    second.complete_json("s", "u1")  # the session no longer asks u2
    second.finish()
    assert cache.stats()["entries"] == 1
    CachedChatClient(model, cache, "m").finish()  # without a session there is nothing to sweep
    assert cache.stats()["entries"] == 1


def test_a_failed_extraction_sweeps_nothing(monkeypatch, tmp_path):
    model = Model()
    detector, _ = pipeline_with(monkeypatch, tmp_path, model)
    assert detector.extract("s1")
    assert ReplyCache(tmp_path / "llm-cache.sqlite3").stats()["entries"] == 2

    def broken(client):
        return SimpleNamespace(process=lambda data, trajectory: client.complete_json("sys", "node 3") and 1 / 0)

    monkeypatch.setattr("symbolic_extractor.pipeline.build_pipeline", broken)
    with pytest.raises(ZeroDivisionError):
        detector.extract("s1")  # it reached one node only: the other two answers are still good
    assert ReplyCache(tmp_path / "llm-cache.sqlite3").stats()["entries"] == 3


def test_retention_drops_the_cached_replies_of_the_sessions_it_removes(tmp_path):
    from scope_retention import PruneReport  # noqa: F401

    from scope_lite.retention import Retention

    cache = ReplyCache(tmp_path / "llm-cache.sqlite3")
    cache.put("a", "1", "harness:session:old")
    cache.put("b", "2", "harness:session:new")
    retention = Retention.__new__(Retention)
    retention.config = LiteConfig(home=tmp_path)
    retention.spool = SimpleNamespace(
        owners_of=lambda sid: [], delete=lambda sid: None, prune_older_than=lambda *a, **k: []
    )
    retention.cleanup(SimpleNamespace(dry_run=False, deleted=["harness:session:old"]))
    assert cache.get("a") is None and cache.get("b") == "2"
    retention.cleanup(SimpleNamespace(dry_run=True, deleted=["harness:session:new"]))  # a dry run removes nothing
    assert cache.get("b") == "2"


def pipeline_with(monkeypatch, tmp_path, model, **config):
    """An extraction whose pipeline asks the model one question per call, as the real one does per node."""
    asked = []
    graph = SimpleNamespace(node_rows=lambda: [], edge_rows=lambda: [])

    def build(client):
        asked.append(client)
        return SimpleNamespace(
            process=lambda data, trajectory: (
                client.complete_json("sys", "node 1"),
                client.complete_json("sys", "node 2"),
            )
        )

    monkeypatch.setattr(
        "scope.client.neurosymbolic.get_symbolic_extraction_input",
        lambda kg, sid: {"session": {"id": sid}, "trajectory": {"steps": []}},
    )
    monkeypatch.setattr(
        "scope.client.neurosymbolic.write_symbolic_state",
        lambda kg, sid, nodes, edges, replace: {"nodes": {}, "edges": {}},
    )
    monkeypatch.setattr("symbolic_extractor.models.SessionData.from_payload", classmethod(lambda cls, p: p))
    monkeypatch.setattr("symbolic_extractor.models.SessionTrajectory.model_validate", classmethod(lambda cls, d: d))
    monkeypatch.setattr("symbolic_extractor.pipeline.build_pipeline", build)
    monkeypatch.setattr("symbolic_extractor.graph.to_graph", lambda result: graph)
    return FailureDetector(LiteConfig(home=tmp_path, **config), kg=lambda: object(), llm=model), asked


def test_extracting_a_session_again_asks_the_model_only_what_is_new(monkeypatch, tmp_path, caplog):
    model = Model()
    detector, _ = pipeline_with(monkeypatch, tmp_path, model)
    with caplog.at_level(logging.INFO):
        assert detector.extract("s1")
        assert detector.extract("s1")  # spans arrived after the idle timeout: the session is extracted again
    assert len(model.requests) == 2  # the second extraction asked nothing
    assert "2 model request(s) made, 0 answered from earlier extractions" in caplog.text
    assert "0 model request(s) made, 2 answered from earlier extractions" in caplog.text
    assert (tmp_path / "llm-cache.sqlite3").is_file()


def test_the_cache_can_be_switched_off(monkeypatch, tmp_path):
    model = Model()
    detector, asked = pipeline_with(monkeypatch, tmp_path, model, llm_cache="off")
    assert detector.extract("s1") and detector.extract("s1")
    assert len(model.requests) == 4 and asked[0] is model  # no wrapper, every request goes to the model
    assert not (tmp_path / "llm-cache.sqlite3").exists()


def test_the_cache_follows_the_model(monkeypatch, tmp_path):
    model = Model()
    first, _ = pipeline_with(monkeypatch, tmp_path, model, llm="claude-cli", claude_model="sonnet")
    assert first.extract("s1")
    second, _ = pipeline_with(monkeypatch, tmp_path, model, llm="claude-cli", claude_model="opus")
    assert second.extract("s1")
    assert len(model.requests) == 4  # another model does not reuse the first one's answers
    again, _ = pipeline_with(monkeypatch, tmp_path, model, llm="claude-cli", claude_model="opus")
    assert again.extract("s1")
    assert len(model.requests) == 4
    # the answers of the model the session left are gone: only the current one's are kept for it
    assert ReplyCache(tmp_path / "llm-cache.sqlite3").stats()["entries"] == 2


def test_the_cache_setting_is_read_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("SCOPE_LITE_HOME", str(tmp_path))
    assert LiteConfig.from_env().llm_cache == "on"
    monkeypatch.setenv("SCOPE_LITE_LLM_CACHE", "off")
    assert LiteConfig.from_env().llm_cache == "off"
    assert LiteConfig(home=tmp_path).llm_cache_file == tmp_path / "llm-cache.sqlite3"
    assert LiteConfig.from_env().llm_cache_max_bytes == 256 * 1024 * 1024
    monkeypatch.setenv("SCOPE_LITE_LLM_CACHE_MAX_MB", "50")
    assert LiteConfig.from_env().llm_cache_max_bytes == 50 * 1024 * 1024
