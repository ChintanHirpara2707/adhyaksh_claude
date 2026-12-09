"""Conversation titles: the topic in 2 to 5 words, not the sentence the user typed.

topic_title() is rule based (English, Hindi, Gujarati, Hinglish, Gujlish): leading and trailing filler such as "please",
"can you", "what is", "tell me", "how to", "kar do", "mane" is dropped and the main noun phrase or action plus object is
kept. It needs no model and never raises. After the first reply, auto_title() saves the rule title at once and, when a
language model is already usable, improves it in a background thread with one tiny call (max 12 tokens); if that fails the
rule title stays. A title the user renamed is never overwritten.
"""
from __future__ import annotations

import re
import threading
import unicodedata

from adhyaksh import db

MAX_WORDS = 5
BACKGROUND = True  # tests switch the model call off (tests/conftest.py)
DEFAULT_TITLES = ("", "Chat", "New chat")  # titles a conversation has until it is named

_LEAD = [
    "please", "pls", "plz", "kindly", "hey", "hi", "hello", "ok", "okay", "can you", "could you", "would you",
    "will you", "can i", "could i", "may i", "i want to", "i would like to", "i need to", "i wanna", "i want", "i need",
    "lets", "let us", "tell me about", "tell me", "show me", "give me", "help me to", "help me", "explain to me",
    "explain", "what is", "what are", "what was", "what were", "whats", "who is", "who are", "who was", "where is",
    "when is", "why is", "why do", "why does", "how to", "how do i", "how do you", "how can i", "how does", "how do",
    "how is", "is there", "are there", "do you know", "i have a question about", "question about",
    # Hinglish and Gujlish
    "mujhe", "mereko", "mera", "meri", "mere liye", "mane", "mara mate", "mari", "tame", "tum", "aap", "zara", "yaar",
    "bhai", "bro", "shu che", "su che", "ek", "kya", "kaise", "kon", "kem", "shu", "su", "jara", "bataiye", "batao", "bata do",
    # Hindi and Gujarati script
    "कृपया", "मुझे", "मेरे लिए", "मेरा", "मेरी", "क्या", "कैसे", "कौन", "बताओ", "बताइए", "समझाओ",
    "કૃપા કરીને", "મને", "મારે", "મારા માટે", "શું", "કેવી રીતે", "કોણ", "કહો", "સમજાવો",
]
_TRAIL = [
    "please", "pls", "plz", "now", "for me", "thanks", "thank you", "kar do", "kardo", "karo", "kar de", "karde",
    "kar dena", "kar dijiye", "do", "dijiye", "de do", "dena", "batao", "bata do", "bataiye", "btao", "hai", "hain",
    "kaisa hai", "kaisa", "kaisi hai", "kya hai", "kya hota hai", "kaise kare", "kaise karte hain", "che", "chhe", "su che", "shu che", "api do", "aapo",
    "kari do", "kari de", "karo ne", "bolo", "bol",
    "कर दो", "करो", "कीजिए", "दीजिए", "बताओ", "बताइए", "क्या है", "है", "हैं", "कैसे करें", "करना है",
    "કરો", "કર", "કરી દો", "આપો", "બતાવો", "શું છે", "છે", "છું", "કેવી રીતે કરવું",
]
_STOP = {
    "the", "a", "an", "to", "of", "my", "me", "is", "are", "was", "am", "it", "this", "that", "for", "about", "and",
    "called", "named", "baare", "bare", "bareme", "vishe", "बारे", "विषय", "વિશે", "वाला", "वाली", "liye", "ka", "ki", "ke", "ko", "ne", "se", "mein", "me", "par", "hi", "ni", "nu", "no", "ma", "ane", "toh",
    "का", "की", "के", "को", "ने", "से", "में", "पर", "एक", "और", "नો", "ની", "નું", "ને", "માં", "ના", "એક", "અને",
}
_FILE = re.compile(r"^[\w-]+\.[A-Za-z0-9]{2,5}$")


def _clean_token(tok: str) -> str:
    tok = tok.strip()
    while tok and unicodedata.category(tok[0])[0] in "PS":
        tok = tok[1:]
    while tok and unicodedata.category(tok[-1])[0] in "PS":
        tok = tok[:-1]
    if _FILE.match(tok):  # notes.txt keeps its dot
        return tok
    return "".join(ch for ch in tok if unicodedata.category(ch)[0] in "LMN" or ch == "'").replace("'", "")


def _words(text: str) -> list[str]:
    return [w for w in (_clean_token(t) for t in (text or "").split()) if w]


def _strip(words: list[str], phrases: list[str], from_end: bool) -> list[str]:
    ordered = sorted((p.split() for p in phrases), key=len, reverse=True)
    lowered = [w.casefold() for w in words]
    changed = True
    while changed and words:
        changed = False
        for p in ordered:
            n = len(p)
            if n >= len(words):  # never strip everything
                continue
            seg = lowered[-n:] if from_end else lowered[:n]
            if seg == p:
                words, lowered = (words[:-n], lowered[:-n]) if from_end else (words[n:], lowered[n:])
                changed = True
                break
    return words


def _case(word: str, first: bool) -> str:
    if (word.isupper() and len(word) > 1) or "." in word:
        return word  # acronyms (AI, PDF) and file names keep their form
    if word[:1].isupper() and not first:
        return word  # a name typed with a capital (France, Sundar) keeps it
    return word.casefold()


def topic_title(text: str, max_words: int = MAX_WORDS) -> str:
    """A 2 to 5 word topic for a sentence (fewer when the sentence is short). Never empty, never a trailing question
    mark, no quotes; sentence case (first letter capital). Never raises."""
    try:
        words = _words(text)
        if not words:
            return "New chat"
        core = _strip(_strip(list(words), _LEAD, False), _TRAIL, True)
        kept = [w for w in core if w.casefold() not in _STOP] or core
        kept = [w[:24] for w in kept[:max_words]]  # one huge word must not become the title
        first_word = words[0]
        out = [_case(w, first=(w is first_word)) for w in kept]
        title = " ".join(out)
        if not any(ch.isalpha() for ch in title):  # a sum such as "what is 12 * 7": keep the sentence itself
            title = " ".join(text.split()[:max_words]).strip(" ?!.,;:\"'")
        return title[:1].upper() + title[1:]
    except Exception:
        return "New chat"


def shorten(title: str) -> str:
    """An existing long title cut by the same rule (list display; no model). Short titles are returned unchanged."""
    title = " ".join((title or "").split())
    if len(title.split()) <= MAX_WORDS and len(title) <= 40:
        return title
    return topic_title(title)


def clean_model_title(text: str) -> str:
    """A model's answer reduced to a title: first line, no quotes or end punctuation, at most 5 words; "" if unusable."""
    line = ((text or "").strip().splitlines() or [""])[0]
    line = re.sub(r"^(title|topic)\s*:\s*", "", line.strip(), flags=re.IGNORECASE)
    words = [w for w in (_clean_token(t) for t in line.split()) if w]
    if not words or len(words) > MAX_WORDS + 3:
        return ""
    title = " ".join(words[:MAX_WORDS])
    return title[:1].upper() + title[1:]


# ---- saving -----------------------------------------------------------------------------------------------------------
def _set_if(conversation_id: int, title: str, expected: tuple[str, ...]) -> bool:
    """Set the title only while it still has one of the expected values (so a rename by the user always wins)."""
    marks = ",".join("?" * len(expected))
    cur = db.execute(f"UPDATE conversations SET title = ? WHERE id = ? AND title IN ({marks})",
                     (title, int(conversation_id), *expected))
    row = db.query_one("SELECT title FROM conversations WHERE id = ?", (int(conversation_id),))
    return bool(row) and row["title"] == title and cur is not None


def _topic_name(conversation_id: int) -> str:
    """The notebook name when documents were added to this chat (the default notebook is not a topic)."""
    try:
        from adhyaksh.chat import context
        if context.get(conversation_id).has_sources:
            from adhyaksh.rag import sources
            name = (sources.active().get("name") or "").strip()
            if name and name.casefold() != "general":
                return " ".join(name.split()[:MAX_WORDS])
    except Exception:
        pass
    return ""


def _first_exchange(conversation_id: int) -> tuple[str, str]:
    user = db.query_one("SELECT content FROM messages WHERE conversation_id = ? AND role = 'user' ORDER BY id LIMIT 1",
                        (int(conversation_id),))
    bot = db.query_one("SELECT content FROM messages WHERE conversation_id = ? AND role = 'assistant' ORDER BY id LIMIT 1",
                       (int(conversation_id),))
    return (user["content"] if user else ""), (bot["content"] if bot else "")


def model_title(question: str, answer: str) -> str:
    """One tiny model call (max 12 output tokens); "" when no model is usable or it fails. Only a model that is already
    usable is asked: a cloud provider with consent, or the offline model once it is loaded (it is not loaded for this)."""
    from adhyaksh.llm import base as llm
    from adhyaksh.llm import ollama
    if not llm.available():
        return ""
    names = llm.chain_names()
    if not names or (llm.provider_is_local(names[0]) and not ollama.is_loaded()):
        return ""
    prompt = ("Give a 2 to 5 word topic title for this chat, no punctuation.\n"
              f"User: {question[:300]}\nAssistant: {answer[:300]}\nTitle:")
    res = llm.ask(prompt, timeout=6.0, max_tokens=12)
    return clean_model_title(res.data) if res.ok and isinstance(res.data, str) else ""


def _refine(conversation_id: int, rule_title: str, question: str, answer: str) -> None:
    try:
        better = model_title(question, answer)
        if better and better.casefold() != rule_title.casefold():
            _set_if(conversation_id, better, (rule_title,))
    except Exception:
        pass  # the rule title stays


def auto_title(conversation_id: int, background: bool | None = None) -> str:
    """After the first reply: name a still-unnamed conversation by its topic. Returns the title set ("" if none)."""
    row = db.query_one("SELECT title FROM conversations WHERE id = ?", (int(conversation_id),))
    if not row or (row["title"] or "").strip() not in DEFAULT_TITLES:
        return ""  # already named (possibly by the user)
    question, answer = _first_exchange(conversation_id)
    if not question:
        return ""
    title = _topic_name(conversation_id) or topic_title(question)
    if not _set_if(conversation_id, title, DEFAULT_TITLES):
        return ""
    if (BACKGROUND if background is None else background) and not _topic_name(conversation_id):
        threading.Thread(target=_refine, args=(conversation_id, title, question, answer), daemon=True,
                         name="adhyaksh-title").start()
    return title
