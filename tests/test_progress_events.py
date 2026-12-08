"""Thinking-state events: a stage is always emitted before the first piece of an answer, and a final state always
ends the turn (plain replies, streamed replies, offline fallbacks, errors)."""
from __future__ import annotations

from adhyaksh import config, progress
from adhyaksh.chat import context, engine
from adhyaksh.llm import base as llm
from tests.helpers import fresh_env


def _turn(text, stream=False, **kw):
    events = []
    with progress.listen(events.append):
        res = engine.handle_message(text, context.new_conversation(), stream=stream, **kw)
        pieces = []
        if res.ok and res.data.get("stream") is not None:
            for piece in res.data["stream"]:
                pieces.append((piece, len(events)))
    return res, events, pieces


def test_plain_command_has_a_stage_then_a_final_state():
    fresh_env()
    res, events, _ = _turn("what time is it")
    kinds = [e["kind"] for e in events]
    assert kinds[0] == "stage" and events[0]["label"] == "Understanding"
    assert kinds[-1] == "final" and events[-1]["ok"]


def test_streamed_answer_stage_before_first_piece_and_final_after(monkeypatch):
    fresh_env()
    config.set_value("llm_provider", "ollama")
    from adhyaksh.llm.ollama import OllamaProvider
    monkeypatch.setattr(OllamaProvider, "_stream", lambda self, p, t: iter(["Rain ", "falls."]))
    events = []
    cid = context.new_conversation()
    with progress.listen(events.append):
        token = engine._STREAM.set(True)
        try:
            r = engine._llm_answer("why does rain fall", cid, "en", "knowledge_question")
        finally:
            engine._STREAM.reset(token)
        stages_before = None
        for i, piece in enumerate(engine._finish_stream(r, cid, "en", "chat", False, 0.0)):
            if i == 0:
                stages_before = [e for e in events if e["kind"] == "stage"]
    assert stages_before  # "Loading the offline model" / "Asking ..." came before the first word
    labels = [e["label"] for e in events if e["kind"] == "stage"]
    assert "Writing the answer" in labels
    assert events[-1]["kind"] == "final" and events[-1]["ok"]


def test_offline_fallback_still_ends_with_a_final_state():
    fresh_env()
    res, events, _ = _turn("explain how vaccines work")
    assert events[0]["kind"] == "stage" and events[-1]["kind"] == "final"
    assert res.data["reply"].strip()


def test_an_internal_error_ends_with_a_failed_final_state(monkeypatch):
    fresh_env()
    monkeypatch.setattr(engine, "_process", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    res, events, _ = _turn("hello there")
    assert events[-1]["kind"] == "final" and events[-1]["ok"] is False
    assert "internal error" in res.data["reply"]


def test_documents_report_searching(monkeypatch):
    fresh_env()
    from adhyaksh.rag import answerer
    events = []
    with progress.listen(events.append):
        answerer.answer("what does the report say")
    assert any(e.get("label") == "Searching your notes" for e in events)


def test_progress_never_raises_without_a_listener():
    progress.stage(progress.UNDERSTANDING)
    progress.note("x")
    progress.final(True)
    assert llm.FIRST_TOKEN_TIMEOUT > 0
