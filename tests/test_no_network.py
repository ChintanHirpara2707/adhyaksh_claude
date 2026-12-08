"""Airplane mode: every socket call raises (also to this computer, so Ollama is unreachable too). The assistant must
still run commands, memory, notebooks with citations, vision, OCR and reminders, fall through the whole provider
chain. (Last-resort answers and first-token timing: tests/test_last_resort.py, tests/test_first_token.py.)"""
from __future__ import annotations

import io
import socket

import pytest
from PIL import Image

from adhyaksh import config, progress
from adhyaksh.chat import context, engine
from adhyaksh.llm import base as llm
from adhyaksh.llm import cache, fallback
from tests.helpers import fresh_env


class NoNetwork(OSError):
    pass


@pytest.fixture
def airplane(monkeypatch):
    """No network at all: name lookups and every connection raise, loopback included."""
    fresh_env()
    cache.clear()

    def refuse(*a, **k):
        raise NoNetwork("airplane mode")
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    # The real probes now run (conftest's Ollama stub is removed): both must report "unreachable", not raise.
    monkeypatch.setattr(llm, "_probe_ollama", _real_probe_ollama)
    llm.forget_reachability()
    yield refuse
    llm.forget_reachability()  # later tests must not see the cached "unreachable" answers
    cache.clear()


def _real_probe_ollama():
    try:
        import requests
        r = requests.get(llm.OLLAMA_TAGS_URL, timeout=llm.ONLINE_TIMEOUT)
        r.raise_for_status()
        return True, ()
    except Exception:
        return False, ()


def _say(text, cid=None, **kw):
    cid = cid or context.new_conversation()
    events = []
    with progress.listen(events.append):
        res = engine.handle_message(text, cid, **kw)
    return res, events, cid


def test_probes_say_offline_without_raising(airplane):
    assert llm.online(refresh=True) is False
    assert llm.ollama_status(refresh=True)["running"] is False
    assert llm.chain_names() == [] and not llm.available()


def test_commands_memory_and_reminders(airplane):
    res, events, cid = _say("what time is it")
    assert res.ok and "time" in res.data["reply"].lower()
    assert events[0]["kind"] == "stage" and events[-1]["kind"] == "final"
    assert _say("create notes.txt with buy milk", cid)[0].data["intent"] == "file_create"
    from pathlib import Path
    assert (Path(config.get("default_work_folder")) / "notes.txt").read_text(encoding="utf-8").strip() == "buy milk"
    _say("remember that my car is Audi", cid)
    assert "Audi" in _say("what is my car", cid)[0].data["reply"]
    assert _say("remind me in 20 minutes to stretch", cid)[0].data["intent"] == "reminder_set"
    assert "stretch" in _say("list my reminders", cid)[0].data["reply"]


def test_notebook_answers_with_citations(airplane):
    from adhyaksh.rag import answerer, loader
    loader.ingest_bytes("warranty.txt", b"The mixer has a warranty period of two years from the date of purchase.")
    a = answerer.answer("what is the warranty period").data
    assert a["found"] and "[1]" in a["answer"] and "warranty.txt" in a["answer"]


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_vision_and_ocr_with_local_models(airplane, monkeypatch):
    from adhyaksh.vision import detector, ocr

    class Boxes:
        def __iter__(self):
            return iter([type("B", (), {"cls": [0], "conf": [0.9], "xyxy": [[1.0, 1.0, 20.0, 20.0]]})()])

    class Model:
        def predict(self, img, **k):
            return [type("R", (), {"names": {0: "cup"}, "boxes": Boxes()})()]
    monkeypatch.setattr(detector, "_MODELS", {})
    monkeypatch.setattr(detector, "_DETECT_CACHE", {})
    monkeypatch.setattr(detector, "_load_detection", lambda choice: Model())
    dets = detector.detect(_png())
    assert dets and dets[0]["label"] == "cup"
    monkeypatch.setattr(ocr, "installed", lambda: True)
    monkeypatch.setattr(ocr, "_engine", lambda: lambda arr: ([([[0, 0], [10, 0], [10, 5], [0, 5]], "INVOICE 42", 0.95)], None))
    res = ocr.read(_png())
    assert res.ok and "INVOICE 42" in res.data["text"]


def test_missing_vision_model_is_one_clear_line(airplane, monkeypatch):
    from adhyaksh.vision import detector
    pytest.importorskip("ultralytics")
    monkeypatch.setattr(detector, "_MODELS", {})
    monkeypatch.setattr(detector, "_DETECT_CACHE", {})
    err = detector.detect(_png())[0]["error"]
    assert "not on this computer" in err and "\n" not in err


def test_provider_chain_falls_through_every_step(airplane, monkeypatch):
    # Cloud with key and consent (skipped: offline), Ollama chosen (unreachable): the offline answer is used.
    config.set_value("cloud_consent", "true")
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real-0123456789")
    config.set_value("llm_provider", "ollama")
    llm.forget_reachability()
    assert llm.chain_names() == ["ollama"]  # chosen provider stays; groq is skipped because the PC is offline
    res = llm.ask("why is the sky blue", timeout=0.5)
    assert not res.ok
    text, source = fallback.answer("why is the sky blue")
    assert source == "none" and fallback.SETUP_HINT in text  # no Wikipedia: offline
