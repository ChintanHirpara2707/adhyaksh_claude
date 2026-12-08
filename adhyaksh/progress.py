"""What the assistant is doing right now, for the thinking indicator: stages, notes and a final state.

The console sets a listener for one turn (listen()); the engine and the language-model layer report stages
("Understanding", "Searching your notes", "Asking Groq", "Loading the offline model", "Writing the answer"), short
notes ("Groq is slow; trying the offline model") and a final state. Every event also goes to the event bus, so
the desktop HUD can show it. Reporting never blocks and never raises.
"""
from __future__ import annotations

import contextlib
import contextvars
import time

UNDERSTANDING = "understanding"
SEARCHING = "searching"
ASKING = "asking"
LOADING = "loading"
WRITING = "writing"
WORKING = "working"  # a named job: transcribing, reading a document, indexing, OCR, detection
FINAL = "final"

LABELS = {UNDERSTANDING: "Understanding", SEARCHING: "Searching your notes", WRITING: "Writing the answer",
          LOADING: "Loading the offline model (first time takes longer)"}
# One-line explanations for a step that takes longer than SLOW_AFTER seconds.
SLOW_AFTER = 8.0
EXPLAIN = {LOADING: "The offline model is loading; this only happens once.",
           ASKING: "The language model is taking a while; the answer will appear as soon as it starts.",
           SEARCHING: "Searching a large notebook takes a moment.",
           UNDERSTANDING: "Still working on it.",
           WRITING: "A long answer is being written.",
           WORKING: "This step takes a while on a laptop; it is still running."}

_LISTENER: contextvars.ContextVar = contextvars.ContextVar("adhyaksh_progress_listener", default=None)


@contextlib.contextmanager
def listen(callback):
    """Send this turn's events to callback(event) (in this thread and in threads started with its context)."""
    token = _LISTENER.set(callback)
    try:
        yield
    finally:
        _LISTENER.reset(token)


def _emit(event: dict) -> None:
    event = {"ts": round(time.time(), 3), **event}
    cb = _LISTENER.get()
    if cb is not None:
        try:
            cb(event)
        except Exception:
            pass
    try:
        from adhyaksh import events
        events.publish("progress", **event)
    except Exception:
        pass


def stage(name: str, label: str = "") -> None:
    """A new stage; label overrides the default text (for example "Asking Groq")."""
    _emit({"kind": "stage", "stage": name, "label": label or LABELS.get(name, name.capitalize())})


def asking(provider_label: str) -> None:
    stage(ASKING, f"Asking {provider_label}")


def working(label: str) -> None:
    """A named slow job (transcribing, reading a document, indexing, OCR, detection)."""
    stage(WORKING, label)


def note(text: str) -> None:
    _emit({"kind": "note", "text": text})


def final(ok: bool = True, text: str = "") -> None:
    _emit({"kind": "final", "stage": FINAL, "ok": bool(ok), "text": text})


def explain(stage_name: str) -> str:
    return EXPLAIN.get(stage_name, EXPLAIN[WORKING])
