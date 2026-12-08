"""Provider chain ("auto"): chosen provider, then keyed cloud providers (consent + online), then Ollama, then the
offline fallback. Every provider is a fake: nothing reaches the network."""
from __future__ import annotations

import pytest
import requests

from adhyaksh import config
from adhyaksh.llm import base as llm
from adhyaksh.result import E_BLOCKED, E_NO_API_KEY, E_TIMEOUT, Result
from tests.helpers import fresh_env


class Fake(llm.Provider):
    def __init__(self, name, answer="ok", fail=None, pieces=None):
        self.name, self.answer, self.fail, self.pieces = name, answer, fail, pieces
        self.calls = 0

    def model(self):
        return "m"

    def _call(self, prompt, timeout):
        self.calls += 1
        if self.fail:
            raise self.fail
        return self.answer

    def _stream(self, prompt, timeout):
        self.calls += 1
        if self.fail:
            raise self.fail
        yield from (self.pieces or [self.answer])

    def _chat(self, messages, tools, timeout):
        self.calls += 1
        if self.fail:
            raise self.fail
        return {"text": self.answer, "tool_calls": []}


@pytest.fixture
def fakes(monkeypatch):
    fresh_env()
    llm.cache.clear()
    made: dict[str, Fake] = {}

    def install(**providers):
        made.update(providers)
        monkeypatch.setattr(llm, "_instance", lambda name: made.get(name))
        return made
    return install


def keys(monkeypatch, *names):
    for n in names:
        monkeypatch.setenv(llm.PROVIDERS[n], "test-key-not-real-0123456789")


def test_auto_is_the_default_and_empty_means_auto():
    fresh_env()
    assert config.get("llm_provider") == "auto" and llm.chosen() == "auto"
    config.set_value("llm_provider", "")
    assert llm.chosen() == "auto"


def test_chain_order_chosen_then_cloud_then_ollama(fakes, monkeypatch):
    fakes(groq=Fake("groq"), gemini=Fake("gemini"), ollama=Fake("ollama"))
    config.set_value("llm_provider", "gemini")
    config.set_value("cloud_consent", "true")
    monkeypatch.setattr(llm, "_probe_online", lambda: True)
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ("llama3.2:1b",)))
    llm.forget_reachability()
    assert llm.chain_names() == ["gemini", "groq", "ollama"]


def test_cloud_extras_need_consent_and_network(fakes, monkeypatch):
    fakes(groq=Fake("groq"), ollama=Fake("ollama"))
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ()))
    monkeypatch.setattr(llm, "_probe_online", lambda: True)
    llm.forget_reachability()
    assert llm.chain_names() == ["ollama"]  # no consent: never a cloud provider
    config.set_value("cloud_consent", "true")
    assert llm.chain_names() == ["groq", "ollama"]
    monkeypatch.setattr(llm, "_probe_online", lambda: False)
    llm.forget_reachability()
    assert llm.chain_names() == ["ollama"]  # offline: the cloud is skipped


def test_missing_key_is_skipped(monkeypatch):
    fresh_env()
    config.set_value("cloud_consent", "true")
    monkeypatch.setattr(llm, "_probe_online", lambda: True)
    llm.forget_reachability()
    assert llm.chain_names() == []  # no key anywhere, no Ollama
    keys(monkeypatch, "groq")
    assert llm.chain_names() == ["groq"]


def test_ask_falls_through_on_timeout_connection_and_rate_limit(fakes, monkeypatch):
    rate = requests.HTTPError("429")
    rate.response = type("R", (), {"status_code": 429, "json": lambda self: {}, "text": ""})()
    made = fakes(groq=Fake("groq", fail=requests.Timeout()), gemini=Fake("gemini", fail=requests.ConnectionError()),
                 ollama=Fake("ollama", answer="from ollama"))
    config.set_value("cloud_consent", "true")
    monkeypatch.setattr(llm, "_probe_online", lambda: True)
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ()))
    llm.forget_reachability()
    res = llm.ask("what is rain")
    assert res.ok and res.data == "from ollama"
    assert made["groq"].calls and made["gemini"].calls
    made["groq"].fail = rate
    made["gemini"].fail = None
    made["gemini"].answer = "from gemini"
    llm.cache.clear()
    llm.forget_reachability()
    out = llm.chat([{"role": "user", "content": "hi"}])
    assert out.ok and out.data["text"] == "from gemini"  # 429 moved on to the next provider


def test_tools_rejected_does_not_fall_through(fakes, monkeypatch):
    bad = requests.HTTPError("400")
    bad.response = type("R", (), {"status_code": 400, "json": lambda self: {}, "text": ""})()
    made = fakes(ollama=Fake("ollama", fail=bad), groq=Fake("groq"))
    config.set_value("llm_provider", "ollama")
    res = llm.chat([{"role": "user", "content": "hi"}], [{"name": "x", "parameters": {}}])
    assert not res.ok and res.data["status"] == 400  # tool calling decides (switch to JSON), not the chain
    assert made["groq"].calls == 0


def test_stream_moves_on_before_the_first_piece(fakes, monkeypatch):
    made = fakes(groq=Fake("groq", fail=requests.ConnectionError()), ollama=Fake("ollama", pieces=["Rain ", "falls."]))
    config.set_value("cloud_consent", "true")
    keys(monkeypatch, "groq")
    monkeypatch.setattr(llm, "_probe_online", lambda: True)
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ()))
    llm.forget_reachability()
    res = llm.stream_ask("why does rain fall")
    assert res.ok and "".join(res.data) == "Rain falls."
    assert made["groq"].calls == 1  # tried once, no retry, no error text shown


def test_stream_uses_the_fallback_text_when_every_provider_fails(fakes, monkeypatch):
    fakes(ollama=Fake("ollama", fail=requests.ConnectionError()))
    config.set_value("llm_provider", "ollama")
    res = llm.stream_ask("hi", fallback=lambda: "offline answer")
    assert res.ok and "".join(res.data) == "offline answer"


def test_no_cloud_off_message_when_a_local_model_works(fakes, monkeypatch):
    fakes(ollama=Fake("ollama", answer="local answer"))
    keys(monkeypatch, "groq")  # a key, but no consent
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ()))
    llm.forget_reachability()
    res = llm.ask("hello")
    assert res.ok and res.data == "local answer" and llm.is_local()


def test_chosen_cloud_without_consent_is_blocked_and_nothing_else_answers(monkeypatch):
    fresh_env()
    config.set_value("llm_provider", "groq")
    keys(monkeypatch, "groq")
    assert llm.ask("hi").error_code == E_BLOCKED
    config.set_value("llm_provider", "auto")
    assert llm.ask("hi").error_code == E_NO_API_KEY


def test_online_check_is_cached_and_short(monkeypatch):
    fresh_env()
    calls = []
    monkeypatch.setattr(llm, "_probe_online", lambda: calls.append(1) or True)
    llm.forget_reachability()
    assert llm.online() and llm.online() and llm.online()
    assert len(calls) == 1 and llm.ONLINE_TTL == 30.0 and llm.ONLINE_TIMEOUT == 2.0
    llm.online(refresh=True)
    assert len(calls) == 2


def test_online_probe_is_false_without_network():
    # tests/conftest.py refuses every socket to the internet: the real probe says offline instead of raising.
    assert llm._probe_online() is False


def test_timeout_code_falls_through():
    assert llm._falls_through(Result.failure(E_TIMEOUT, "x"))
    assert llm._falls_through(Result.failure("E_LLM_FAILED", "The language model did not respond: could not connect."))
    assert not llm._falls_through(Result.failure("E_LLM_FAILED", "The language model call failed: bad request.",
                                                 data={"status": 400}))
