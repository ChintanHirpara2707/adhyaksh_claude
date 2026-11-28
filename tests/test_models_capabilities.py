"""Questions about which models ADHYAKSH uses are answered from persona.CAPABILITIES (help), even when the active
notebook has sources; questions that name a document or source still go to the notebook. Offline: no model is
called and no app is started."""
from pathlib import Path

import pytest

from adhyaksh import config, persona
from adhyaksh.agent import native as agent_native
from adhyaksh.chat import context, engine, router
from adhyaksh.rag import loader, sources
from tests.helpers import fresh_env

MODEL_QUESTIONS = ["which model do you use for each feature", "list your features with models", "what models does ADHYAKSH use",
                   "what models do you use", "which models power your features", "kaun sa model use karte ho"]


def _with_source() -> None:
    """A notebook source full of the same words, so the notebook would answer if it were asked first."""
    work = Path(config.get("default_work_folder"))
    p = work / "ml_notes.txt"
    p.write_text("Which model do you use for each feature? We list features with models: the model used is BERT. "
                 "What models does the team use? GPT models power every feature.", encoding="utf-8")
    assert loader.ingest(str(p)).ok and sources.count() == 1


def test_the_capability_text_has_a_models_section():
    c = persona.CAPABILITIES
    assert "Models used:" in c and c.startswith(persona.FEATURES)
    for name in ("Logistic Regression", "calibrated linear SVM", "PyTorch MLP", "Groq", "Gemini", "Ollama", "OpenAI-compatible",
                 "faster-whisper", "browser", "YOLOv8", "RapidOCR", "Tesseract", "fastembed", "TF-IDF", "consent"):
        assert name in c, name
    assert c.isascii()  # plain text: no emojis


@pytest.mark.parametrize("text", MODEL_QUESTIONS)
def test_model_questions_route_to_help(text):
    rule = router.understand(text)
    assert rule is not None and rule.intent == "help"


@pytest.mark.parametrize("text", ["which model is mentioned in notes.txt", "what models are in my notes",
                                  "according to my document which models are used", "list the models in the pdf",
                                  "which models does the source compare"])
def test_questions_that_name_a_document_are_not_help(text):
    assert router.match_models_question(text) is None


@pytest.mark.parametrize("text", MODEL_QUESTIONS[:3])
def test_answered_from_capabilities_without_a_notebook(text):
    fresh_env()
    cid = context.new_conversation()
    r = engine.handle_message(text, cid).data
    assert r["intent"] == "help" and r["reply"] == persona.CAPABILITIES


@pytest.mark.parametrize("text", MODEL_QUESTIONS[:3])
def test_answered_from_capabilities_with_an_active_notebook(text):
    fresh_env()
    _with_source()
    cid = context.new_conversation()
    r = engine.handle_message(text, cid).data
    assert r["intent"] == "help" and r["reply"] == persona.CAPABILITIES and not r.get("sources")


def test_answered_from_capabilities_even_when_the_agent_is_available(monkeypatch):
    fresh_env()
    _with_source()
    monkeypatch.setattr(agent_native, "available", lambda: True)
    monkeypatch.setattr(agent_native, "run", lambda *a, **k: pytest.fail("the agent must not be called"), raising=False)
    monkeypatch.setattr(engine, "_native_dispatch", lambda *a, **k: pytest.fail("the agent must not be called"))
    cid = context.new_conversation()
    r = engine.handle_message("which model do you use for each feature", cid).data
    assert r["intent"] == "help" and r["reply"] == persona.CAPABILITIES


def test_a_question_that_names_the_document_still_uses_the_notebook():
    fresh_env()
    _with_source()
    cid = context.new_conversation()
    r = engine.handle_message("according to my document which models are used", cid).data
    assert r["intent"] == "doc_question" and r.get("sources") and r["sources"][0]["file"] == "ml_notes.txt"


def test_a_refusal_lists_features_only():
    fresh_env()
    cid = context.new_conversation()
    r = engine.handle_message("uninstall vlc", cid).data["reply"]
    assert r.startswith("I cannot do that yet.") and "Models used" not in r
