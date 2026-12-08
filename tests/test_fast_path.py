"""Commands the rules or the intent model understand never call a language model, even when one is reachable."""
from __future__ import annotations

import time

import pytest

from adhyaksh import config
from adhyaksh.chat import context, engine
from adhyaksh.llm import base as llm
from tests.helpers import fresh_env

COMMANDS = [
    "what time is it",
    "show system status",
    "create notes.txt with buy milk",
    "remember that my car is Audi",
    "what is my car",
    "remind me in 20 minutes to stretch",
    "list my reminders",
    "which apps use the most RAM",
    "what is 15% of 2400",
    "kal 5 baje yaad dilana",
]


@pytest.fixture
def model_ready(monkeypatch):
    """A language model is reachable, but any call to it fails the test."""
    fresh_env()
    config.set_value("llm_provider", "ollama")
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ("llama3.2:1b",)))
    llm.forget_reachability()

    def forbidden(*a, **k):
        raise AssertionError("a language model was called for a command")
    monkeypatch.setattr(llm, "chat", forbidden)
    monkeypatch.setattr(llm, "ask", forbidden)
    monkeypatch.setattr(llm, "stream_ask", forbidden)
    assert llm.available()


def test_typical_commands_never_reach_the_model(model_ready):
    cid = context.new_conversation()
    timings = []
    for text in COMMANDS:
        t0 = time.perf_counter()
        res = engine.handle_message(text, cid)
        timings.append((time.perf_counter() - t0) * 1000)
        assert res.ok and res.data["reply"], text
        assert res.data["action"] not in ("agent", "llm"), (text, res.data["action"])
    assert sorted(timings)[len(timings) // 2] < 1000  # generous for slow CI; the measured median is far lower


def test_several_steps_are_not_forced_onto_the_local_path():
    fresh_env()
    assert not engine._handled_locally("create a.txt and then open notepad")
    assert engine._handled_locally("what time is it")
    assert not engine._handled_locally("why is the sky blue")
    assert not engine._handled_locally("open notepad and tell me a joke")
    assert engine._handled_locally("create notes.txt with buy milk and eggs")  # "and" inside the note's text
