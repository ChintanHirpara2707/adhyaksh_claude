"""Small in-memory caches with expiry.

* Replies keyed by provider, model and the full prompt (get, put).
* Answers keyed by the question alone (get_answer, put_answer): an identical recent question is answered at once,
  and when no model can be reached the last answer to the same question is shown instead of nothing.
"""
from __future__ import annotations

import hashlib
import time

_STORE: dict[str, tuple[float, str]] = {}
TTL, MAX_ITEMS = 3600.0, 200


def _key(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def get(*parts: str) -> str | None:
    item = _STORE.get(_key(*parts))
    if item and time.time() - item[0] < TTL:
        return item[1]
    return None


def put(value: str, *parts: str) -> None:
    if len(_STORE) >= MAX_ITEMS:
        _STORE.pop(next(iter(_STORE)))
    _STORE[_key(*parts)] = (time.time(), value)


def clear() -> None:
    _STORE.clear()
    _ANSWERS.clear()


# ---- answers by question -------------------------------------------------------------------------------------------------
_ANSWERS: dict[str, tuple[float, str]] = {}
RECENT_TTL = 600.0  # an identical question within 10 minutes is answered from here without asking a model again
KEEP_TTL = 7 * 24 * 3600.0  # kept for a week as an offline last resort


def normalize(question: str) -> str:
    import re
    return " ".join(re.sub(r"[^\w\s]", " ", (question or "").casefold()).split())


def put_answer(question: str, answer: str) -> None:
    q = normalize(question)
    if not q or not (answer or "").strip():
        return
    if len(_ANSWERS) >= MAX_ITEMS:
        _ANSWERS.pop(next(iter(_ANSWERS)))
    _ANSWERS[q] = (time.time(), answer.strip())


def get_answer(question: str, max_age: float = RECENT_TTL) -> str | None:
    item = _ANSWERS.get(normalize(question))
    if item and time.time() - item[0] < max_age:
        return item[1]
    return None


def clear_answers() -> None:
    _ANSWERS.clear()
