"""No dead ends: when no model answers, the answer cache, the offline FAQ, Wikipedia (online + consent), then one
clear line with the offline setup. The network is refused in tests (conftest)."""
from __future__ import annotations

import requests

from adhyaksh import config
from adhyaksh.chat import context, engine
from adhyaksh.llm import base as llm
from adhyaksh.llm import cache, fallback
from tests.helpers import fresh_env


def setup_function():
    fresh_env()
    cache.clear()


def test_faq_answers_questions_about_the_assistant_only():
    assert "files and folders" in fallback.faq("what can you do?")
    assert "Models used" in fallback.faq("which models do you use")
    assert "offline" in fallback.faq("can you work offline").lower()
    assert fallback.faq("what is cloud computing") is None  # a general question is not about the assistant
    assert fallback.faq("tell me about the moon") is None


def test_order_cache_then_faq_then_wiki_then_message(monkeypatch):
    cache.put_answer("Why is the sky blue?", "Because of Rayleigh scattering.")
    text, source = fallback.answer("why is the sky blue")
    assert source == "cache" and "Rayleigh" in text
    text, source = fallback.answer("what can you do")
    assert source == "faq"
    config.set_value("cloud_consent", "true")
    monkeypatch.setattr(llm, "_probe_online", lambda: True)
    llm.forget_reachability()
    from adhyaksh.llm import wiki
    monkeypatch.setattr(wiki, "lookup", lambda q, lang: "Mount Everest is the highest mountain.")
    text, source = fallback.answer("tallest mountain on earth")
    assert source == "wiki" and "Everest" in text
    monkeypatch.setattr(llm, "_probe_online", lambda: False)
    llm.forget_reachability()
    text, source = fallback.answer("tallest mountain on earth")
    assert source == "none" and fallback.SETUP_HINT in text and "google.com/search" in text


def test_no_wikipedia_without_consent(monkeypatch):
    monkeypatch.setattr(llm, "_probe_online", lambda: True)
    llm.forget_reachability()
    from adhyaksh.llm import wiki
    monkeypatch.setattr(wiki, "lookup", lambda q, lang: (_ for _ in ()).throw(AssertionError("must not be called")))
    assert fallback.answer("tallest mountain")[1] == "none"


def _ask(text: str, stream: bool = False) -> str:
    """The general-question path of the engine (what a knowledge question reaches), with or without streaming."""
    cid = context.new_conversation()
    token = engine._STREAM.set(stream)
    try:
        r = engine._llm_answer(text, cid, "en", "knowledge_question")
    finally:
        engine._STREAM.reset(token)
    if r.stream is None:
        return r.text
    return "".join(engine._finish_stream(r, cid, "en", "chat", False, 0.0))


def test_engine_never_says_cloud_use_is_off():
    reply = _ask("explain how vaccines work")
    assert "cloud use is off" not in reply.lower() and fallback.SETUP_HINT in reply


def test_streamed_question_falls_back_when_every_provider_fails(monkeypatch):
    config.set_value("llm_provider", "ollama")

    def down(*a, **k):
        raise requests.ConnectionError("down")
    from adhyaksh import net
    monkeypatch.setattr(net, "post", down)
    text = _ask("explain how vaccines work", stream=True)
    assert text.strip() and fallback.SETUP_HINT in text
    assert cache.get_answer("explain how vaccines work") is None  # the fallback text is never cached as an answer


def test_model_answers_are_kept_for_later(monkeypatch):
    config.set_value("llm_provider", "ollama")
    monkeypatch.setattr(llm.Provider, "complete", lambda self, prompt, **k: llm.Result.success("Vaccines train immunity."))
    assert _ask("explain how vaccines work") == "Vaccines train immunity."
    assert cache.get_answer("Explain how vaccines work!") == "Vaccines train immunity."
    from adhyaksh.llm.ollama import OllamaProvider
    monkeypatch.setattr(OllamaProvider, "_stream", lambda self, prompt, timeout: iter(["Germs ", "are ", "small."]))
    assert _ask("what are germs", stream=True) == "Germs are small."
    assert cache.get_answer("what are germs") == "Germs are small."


def test_identical_recent_question_is_answered_instantly(monkeypatch):
    config.set_value("llm_provider", "ollama")
    calls = []
    monkeypatch.setattr(llm.Provider, "complete",
                        lambda self, prompt, **k: calls.append(prompt) or llm.Result.success("Light bends."))
    assert _ask("why do rainbows form") == "Light bends."
    import time
    t0 = time.perf_counter()
    assert _ask("Why do rainbows form?") == "Light bends."
    assert (time.perf_counter() - t0) < 0.5 and len(calls) == 1  # no second model call
    with llm.fresh():  # Regenerate asks the model again
        _ask("why do rainbows form")
    assert len(calls) == 2


def test_old_answers_are_not_instant(monkeypatch):
    import time as _time
    cache.put_answer("why is grass green", "Chlorophyll.")
    real = _time.time
    monkeypatch.setattr(cache.time, "time", lambda: real() + cache.RECENT_TTL + 1)
    assert cache.get_answer("why is grass green") is None  # older than 10 minutes: asked again
    assert cache.get_answer("why is grass green", max_age=cache.KEEP_TTL) == "Chlorophyll."  # still a last resort


def test_a_too_big_offline_model_is_named_in_the_message():
    config.set_value("ollama_model", "llama3.2:3b")
    text = fallback.no_model_message("hi")
    assert "llama3.2:1b" in text and "1.5 GB" in text and fallback.SETUP_HINT in text


def test_a_cloud_key_without_consent_says_to_turn_on_cloud_use(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real-0123456789")
    text = fallback.no_model_message("hi")
    assert "Turn on cloud use in Settings to use your Groq key" in text and fallback.SETUP_HINT not in text
    config.set_value("cloud_consent", "true")  # consent given: the usual offline advice again
    assert "Turn on cloud use" not in fallback.no_model_message("hi")
