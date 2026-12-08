"""Streaming with a first-token deadline: a provider that has not started answering in time is replaced by the next
one, with a note; the last one is waited for. Providers are fakes; the deadline is shortened for the test."""
from __future__ import annotations

import time

import pytest

from adhyaksh import config, progress
from adhyaksh.llm import base as llm
from tests.helpers import fresh_env


class Slow(llm.Provider):
    def __init__(self, name, delay, pieces):
        self.name, self.delay, self.pieces = name, delay, pieces

    def model(self):
        return "m"

    def _call(self, prompt, timeout):
        return "".join(self.pieces)

    def _stream(self, prompt, timeout):
        time.sleep(self.delay)
        yield from self.pieces


@pytest.fixture
def chain(monkeypatch):
    fresh_env()
    llm.cache.clear()
    monkeypatch.setattr(llm, "FIRST_TOKEN_TIMEOUT", 0.3)
    events = []

    def install(*providers):
        monkeypatch.setattr(llm, "providers", lambda: list(providers))
        return events
    return install


def run(events):
    with progress.listen(events.append):
        return "".join(llm.stream_ask("why").data)


def test_slow_first_provider_is_replaced_with_a_note(chain):
    events = chain(Slow("groq", 2.0, ["late"]), Slow("gemini", 0.0, ["quick ", "answer"]))
    assert run(events) == "quick answer"
    notes = [e["text"] for e in events if e["kind"] == "note"]
    assert notes and "Groq" in notes[0] and "Gemini" in notes[0]


def test_last_provider_is_waited_for(chain):
    events = chain(Slow("ollama", 0.8, ["loaded ", "answer"]))
    assert run(events) == "loaded answer"
    stages = [e.get("stage") for e in events if e["kind"] == "stage"]
    assert stages[0] == progress.LOADING and progress.WRITING in stages  # first use: the model is loading
    assert any(e["kind"] == "note" for e in events)  # waited past the deadline: explained


def test_a_stage_comes_before_the_first_piece(chain):
    events = chain(Slow("groq", 0.0, ["a", "b"]))
    seen = []
    with progress.listen(events.append):
        for piece in llm.stream_ask("q").data:
            seen.append((piece, [e["kind"] for e in events]))
    first_piece, kinds_then = seen[0]
    assert "stage" in kinds_then  # "Asking Groq" was reported before the first word arrived
    assert [e["label"] for e in events if e["kind"] == "stage"][:2] == ["Asking Groq", "Writing the answer"]


def test_closing_the_stream_stops_the_provider(chain):
    produced = []

    class Many(Slow):
        def _stream(self, prompt, timeout):
            for i in range(1000):
                produced.append(i)
                time.sleep(0.01)
                yield f"{i} "
    chain(Many("groq", 0.0, []))
    gen = llm.stream_ask("q").data
    next(gen)
    gen.close()  # the Stop button
    time.sleep(0.2)
    count = len(produced)
    time.sleep(0.2)
    assert len(produced) - count <= 1 and count < 1000


def test_all_slow_or_failing_ends_in_the_fallback(chain, monkeypatch):
    class Down(Slow):
        def _stream(self, prompt, timeout):
            import requests
            raise requests.ConnectionError("down")
            yield ""  # pragma: no cover
    chain(Down("groq", 0, []), Down("ollama", 0, []))
    with progress.listen([].append):
        text = "".join(llm.stream_ask("q", fallback=lambda: "offline text").data)
    assert text == "offline text"


def test_cloud_and_local_use_different_limits():
    assert llm.LOCAL_TIMEOUT > llm.ANSWER_TIMEOUT and llm.FIRST_TOKEN_TIMEOUT == 6.0
    fresh_env()
    assert config.get("llm_provider") == "auto"
