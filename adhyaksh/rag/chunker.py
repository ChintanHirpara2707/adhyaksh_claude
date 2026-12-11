"""Chunking. chunk_blocks() is what documents use: by section, then paragraph or table row, 600 to 900 characters, never
cutting a row or a sentence, every passage prefixed "<document> > <heading path>". chunk_text() splits plain text into
overlapping pieces of about 500 characters on whitespace boundaries."""
from __future__ import annotations

import re

MIN_CHARS, MAX_CHARS = 600, 900
_SENTENCE_END = re.compile(r"(?<=[.!?।॥])\s+")


def split_sentences(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Pieces of at most `limit` characters made of whole sentences. One sentence longer than the limit stays whole."""
    pieces, cur = [], ""
    for sentence in _SENTENCE_END.split(" ".join(text.split())):
        if cur and len(cur) + 1 + len(sentence) > limit:
            pieces.append(cur)
            cur = sentence
        else:
            cur = f"{cur} {sentence}".strip()
    if cur:
        pieces.append(cur)
    return pieces


def _pack(units: list[str], lo: int, hi: int) -> list[str]:
    """Join consecutive units (one per line) into passages of at most `hi` characters; a unit is never cut."""
    out, cur = [], ""
    for unit in units:
        if cur and len(cur) + 1 + len(unit) > hi:
            out.append(cur)
            cur = unit
        else:
            cur = cur + "\n" + unit if cur else unit
    if cur:
        if out and len(cur) < lo // 3 and len(out[-1]) + 1 + len(cur) <= hi:
            out[-1] = out[-1] + "\n" + cur  # a tiny tail joins the passage before it
        else:
            out.append(cur)
    return out


def chunk_blocks(document: str, blocks: list[tuple], lo: int = MIN_CHARS, hi: int = MAX_CHARS) -> list[tuple[str, str]]:
    """blocks: (heading path, text[, kind]) in document order, one paragraph, list item or table row each (kind "p" or "row"). Returns
    (heading path, passage) pairs. A passage never mixes sections; a paragraph longer than `hi` is split at sentence
    ends; a table row is never split. The passage starts with "<document> > <heading path>" so the heading is searchable."""
    out: list[tuple[str, str]] = []
    section, units = None, []

    def flush():
        for body in _pack(units, lo, hi):
            head = f"{document} > {section}" if section else document
            out.append((section or "", head + "\n" + body))
        units.clear()
    for block in blocks:
        path, text, kind = block[0], block[1], (block[2] if len(block) > 2 else "p")
        if path != section:
            flush()
            section = path
        text = " ".join((text or "").split())
        if not text:
            continue
        units.extend(split_sentences(text, hi) if kind == "p" and len(text) > hi else [text])  # rows and items stay whole
    flush()
    return out


def chunk_text(text: str, size: int = 500, overlap: int = 100) -> list[str]:
    text = " ".join(text.split())
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = text.rfind(" ", start + size // 2, end)
            end = cut if cut != -1 else end
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        nxt = text.rfind(" ", start, max(start + 1, end - overlap))
        start = nxt + 1 if nxt > start else end
    return [c for c in chunks if c]
