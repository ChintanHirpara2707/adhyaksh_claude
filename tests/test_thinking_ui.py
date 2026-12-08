"""The live thinking indicator (adhyaksh/ui/thinking.py): bubble at once, live timer, stage, explanation after 8 s,
notes, streamed text, Stop, and never an empty bubble. Uses a fake placeholder instead of a browser."""
from __future__ import annotations

import time

import pytest

from adhyaksh import progress
from adhyaksh.ui import thinking


class Box:
    def __init__(self):
        self.shown: list[str] = []

    def markdown(self, text, unsafe_allow_html=False):
        self.shown.append(text)

    def empty(self):
        self.shown.append("")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(thinking, "TICK", 0.02)
    monkeypatch.setattr(thinking, "_css", lambda: None)


def test_indicator_shows_thinking_timer_and_stage():
    turn = thinking.Turn()
    turn.started -= 3
    out = thinking.indicator_html(turn)
    assert "Thinking" in out and "3 s" in out and "Understanding" in out and 'role="status"' in out


def test_explanation_after_8_seconds_and_notes():
    turn = thinking.Turn()
    turn.on_event({"kind": "stage", "stage": progress.LOADING, "label": progress.LABELS[progress.LOADING]})
    turn.stage_since -= 9
    turn.on_event({"kind": "note", "text": "Groq is slow; asking the offline model instead."})
    out = thinking.indicator_html(turn)
    assert "only happens once" in out and "Groq is slow" in out and "Loading the offline model" in out


def test_run_shows_the_indicator_until_the_work_returns():
    box = Box()

    def work():
        progress.stage(progress.SEARCHING)
        time.sleep(0.15)
        return 42
    assert thinking.run(work, box) == 42
    assert box.shown and all("Thinking" in s for s in box.shown)
    assert any("Searching your notes" in s for s in box.shown)  # the stage reported from the worker thread


def test_run_reraises_errors_in_the_page_thread():
    with pytest.raises(ValueError):
        thinking.run(lambda: (_ for _ in ()).throw(ValueError("x")), Box())


def test_stream_shows_text_as_it_grows():
    box = Box()

    def pieces():
        time.sleep(0.1)  # waiting for the first word: the indicator is shown
        yield "Hello "
        time.sleep(0.05)
        yield "world."
    assert thinking.stream(pieces(), box) == "Hello world."
    assert "Thinking" in box.shown[0] and box.shown[-1] == "Hello world."


def test_stop_closes_the_stream_and_keeps_the_partial_text():
    closed = []

    def pieces():
        try:
            for i in range(100):
                time.sleep(0.02)
                yield f"{i} "
        finally:
            closed.append(True)  # the engine saves the partial answer here
    turn = thinking.Turn()
    box = Box()
    import threading
    threading.Timer(0.15, turn.stop).start()
    text = thinking.stream(pieces(), box, turn=turn)
    assert turn.finished.wait(2) and closed  # the generator was closed: its cleanup ran
    assert text and "_Stopped._" in box.shown[-1]


def test_an_empty_answer_never_leaves_an_empty_bubble():
    box = Box()
    assert thinking.stream(iter([]), box) == ""
    assert box.shown[-1] and "No answer arrived" in box.shown[-1]


def test_vision_page_renders():
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    from tests.helpers import fresh_env
    fresh_env()
    at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app_pages" / "vision.py"), default_timeout=60).run()
    assert not at.exception
