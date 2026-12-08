"""Never a blank screen: slow work runs in a background thread while the page shows a live "Thinking... 3 s"
indicator with the current stage, a one-line explanation after 8 s, short notes, and a Stop button for a long answer.

    box = st.empty()
    res = thinking.run(lambda: svc.engine_handle_message(...), box)        # any slow call
    text = thinking.stream(res.data["stream"], box)                          # a streamed answer

The worker never touches Streamlit; the page thread redraws the placeholder a few times a second. Stages come from
adhyaksh.progress (the engine, the language-model chain, attachments, vision, speech).
"""
from __future__ import annotations

import contextvars
import html
import queue
import threading
import time

import streamlit as st

from adhyaksh import progress

TICK = 0.25  # seconds between redraws
_CSS = """<style>
.adhy-thinking{color:var(--muted);font-size:.95rem;line-height:1.5}
.adhy-thinking .adhy-dots span{animation:adhy-blink 1.4s infinite both}
.adhy-thinking .adhy-dots span:nth-child(2){animation-delay:.2s}
.adhy-thinking .adhy-dots span:nth-child(3){animation-delay:.4s}
.adhy-thinking .adhy-stage{color:var(--text)}
.adhy-thinking .adhy-why{font-size:.85rem}
@keyframes adhy-blink{0%,80%,100%{opacity:.2}40%{opacity:1}}
@media (prefers-reduced-motion:reduce){.adhy-thinking .adhy-dots span{animation:none}}
</style>"""


class Turn:
    """What the worker reports, read by the page thread."""

    def __init__(self, label: str = progress.LABELS[progress.UNDERSTANDING]):
        self.started = time.monotonic()
        self.stage, self.label, self.stage_since = progress.UNDERSTANDING, label, self.started
        self.notes: list[str] = []
        self.final: dict | None = None
        self.cancel = threading.Event()
        self.finished = threading.Event()
        self.lock = threading.Lock()

    def stop(self) -> None:
        """Stop button: ask the worker to stop, then give it a moment to save the partial answer."""
        self.cancel.set()
        self.finished.wait(3.0)

    def on_event(self, event: dict) -> None:
        with self.lock:
            if event.get("kind") == "stage":
                self.stage, self.label, self.stage_since = event.get("stage", ""), event.get("label", ""), time.monotonic()
            elif event.get("kind") == "note" and event.get("text"):
                self.notes.append(event["text"])
            elif event.get("kind") == "final":
                self.final = event

    def snapshot(self) -> tuple[int, str, str, float, list[str]]:
        with self.lock:
            return (int(time.monotonic() - self.started), self.label, self.stage, time.monotonic() - self.stage_since,
                    list(self.notes[-2:]))


def indicator_html(turn: Turn) -> str:
    """'Thinking... 3 s' with animated dots, the stage, an explanation after SLOW_AFTER seconds, the latest notes."""
    elapsed, label, stage, in_stage, notes = turn.snapshot()
    lines = ['<div class="adhy-thinking" role="status" aria-live="polite">',
             f'<div>Thinking<span class="adhy-dots" aria-hidden="true"><span>.</span><span>.</span><span>.</span></span> '
             f'{elapsed} s</div>']
    if label:
        lines.append(f'<div class="adhy-stage">{html.escape(label)}</div>')
    if in_stage >= progress.SLOW_AFTER:
        lines.append(f'<div class="adhy-why">{html.escape(progress.explain(stage))}</div>')
    for n in notes:
        lines.append(f'<div class="adhy-why">{html.escape(n)}</div>')
    lines.append("</div>")
    return "\n".join(lines)


def _css() -> None:
    st.markdown(_CSS, unsafe_allow_html=True)


def _start(target, turn: Turn) -> threading.Thread:
    ctx = contextvars.copy_context()

    def wrapped():
        with progress.listen(turn.on_event):
            target()
    t = threading.Thread(target=ctx.run, args=(wrapped,), name="adhyaksh-turn", daemon=True)
    t.start()
    return t


def run(fn, box, label: str = "", turn: Turn | None = None):
    """Run fn() in a background thread; redraw box with the thinking indicator until it returns. Returns fn's result
    (an exception in fn is raised here, in the page thread)."""
    turn = turn or Turn(label or progress.LABELS[progress.UNDERSTANDING])
    if label:
        turn.label = label
    out: dict = {}

    def target():
        try:
            out["value"] = fn()
        except BaseException as exc:  # handed to the page thread below
            out["error"] = exc
        finally:
            turn.finished.set()
    _css()
    t = _start(target, turn)
    while t.is_alive():
        box.markdown(indicator_html(turn), unsafe_allow_html=True)
        t.join(TICK)
    if "error" in out:
        raise out["error"]
    return out.get("value")


def stream(pieces, box, turn: Turn | None = None, empty_text: str = "") -> str:
    """Show a streamed answer: the thinking indicator until the first piece, then the text as it grows. The pieces are
    read in a background thread; turn.cancel (the Stop button) closes the stream. Returns the text shown."""
    turn = turn or Turn(progress.LABELS[progress.WRITING])
    turn.finished.clear()
    q: queue.Queue = queue.Queue()

    def target():
        try:
            for piece in pieces:
                if turn.cancel.is_set():
                    break
                q.put(piece)
        finally:
            close = getattr(pieces, "close", None)
            if close is not None:
                close()  # runs the generator's cleanup: the partial answer is saved
            q.put(None)
            turn.finished.set()
    _css()
    t = _start(target, turn)
    parts: list[str] = []
    finished = False
    while not finished:
        try:
            while True:
                piece = q.get(timeout=TICK)
                if piece is None:
                    finished = True
                    break
                parts.append(piece)
                if q.empty():
                    break
        except queue.Empty:
            pass
        text = "".join(parts)
        if turn.cancel.is_set():
            box.markdown((text + "\n\n" if text else "") + "_Stopped._")
            return text
        if text:
            box.markdown(text + ("" if finished else " ▍"))
        else:
            box.markdown(indicator_html(turn), unsafe_allow_html=True)
    t.join(1.0)
    text = "".join(parts)
    if not text.strip():
        box.markdown(empty_text or "No answer arrived. Try again, or open Health to see what is not working.")
    return text


def stop_button(turn: Turn, key: str) -> None:
    """A Stop button for a long answer. Clicking it reruns the page; the callback sets turn.cancel first."""
    st.button("Stop", key=key, icon=":material/stop_circle:", type="tertiary", help="Stop this answer",
              on_click=turn.stop)
