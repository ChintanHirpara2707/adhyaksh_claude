"""Small offline model settings: short prompts, trimmed history, num_ctx 2048, capped reply, low temperature,
keep_alive, and a one-time warm-up. Ollama is mocked at net.post."""
from __future__ import annotations

import pytest

from adhyaksh import config, net, persona
from adhyaksh.agent import native
from adhyaksh.chat import context, engine
from adhyaksh.llm import base as llm
from adhyaksh.llm import ollama
from tests.helpers import fresh_env


def tokens(text: str) -> int:
    """A generous token estimate (about 4 characters per token, at least one per word)."""
    return max(len(text) // 4, len(text.split()))


class Resp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


@pytest.fixture
def small(monkeypatch):
    fresh_env()
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ("llama3.2:1b",)))
    llm.forget_reachability()
    sent = []
    monkeypatch.setattr(net, "post", lambda url, **kw: sent.append((url, kw.get("json"))) or
                        Resp({"response": "ok", "message": {"content": "ok"}}))
    return sent


def test_system_prompts_are_under_250_tokens():
    fresh_env()
    assert tokens(persona.SHORT_STYLE) < 250
    assert tokens(native.short_system_prompt("cowork")) < 250
    assert tokens(native.short_system_prompt("chat")) < 250


def test_general_prompt_is_short_with_the_last_4_turns(small):
    cid = context.new_conversation()
    for i in range(10):
        context.save_message(cid, "user", f"question {i} " + "x" * 900)
        context.save_message(cid, "assistant", f"answer {i}")
    context.save_message(cid, "user", "the new question")
    prompt = engine._general_prompt("the new question", cid)
    assert persona.SHORT_STYLE in prompt and persona.CAPABILITIES not in prompt
    assert "question 6" not in prompt and "answer 9" in prompt  # only the last 4 turns
    assert "x" * 301 not in prompt  # each turn trimmed
    assert tokens(prompt) < 900


def test_cloud_prompt_is_unchanged(monkeypatch):
    fresh_env()
    config.set_value("llm_provider", "groq")
    config.set_value("cloud_consent", "true")
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real-0123456789")
    prompt = engine._general_prompt("hi", context.new_conversation())
    assert persona.CAPABILITIES in prompt


def test_ollama_requests_use_the_small_model_options(small):
    res = llm.ask("hello", max_tokens=1024)
    assert res.ok
    url, body = small[-1]
    assert body["options"] == {"num_predict": 384, "num_ctx": 2048, "temperature": 0.3}
    assert body["keep_alive"] == ollama.KEEP_ALIVE and body["model"] == "llama3.2:1b"
    llm.chat([{"role": "user", "content": "hi"}], max_tokens=200)
    assert small[-1][1]["options"]["num_predict"] == 200 and small[-1][1]["keep_alive"] == ollama.KEEP_ALIVE


def test_warm_up_runs_once(small, monkeypatch):
    monkeypatch.setitem(ollama._WARM, "started", False)
    assert ollama.warm_up() is True
    assert small[-1][1]["options"]["num_predict"] == 1 and small[-1][1]["keep_alive"] == ollama.KEEP_ALIVE
    count = len(small)
    assert ollama.warm_up() is False and len(small) == count


def test_warm_up_does_nothing_without_ollama(monkeypatch):
    fresh_env()
    monkeypatch.setitem(ollama._WARM, "started", False)
    monkeypatch.setattr(net, "post", lambda *a, **k: pytest.fail("no request without Ollama"))
    assert ollama.warm_up() is False


def test_warm_up_async_starts_a_background_thread(monkeypatch):
    started = []
    monkeypatch.setitem(ollama._WARM, "started", False)
    import threading

    class T:
        def __init__(self, target, name, daemon):
            started.append((name, daemon))

        def start(self):
            pass
    monkeypatch.setattr(threading, "Thread", T)
    ollama.warm_up_async()
    assert started == [("adhyaksh-warm-up", True)]
