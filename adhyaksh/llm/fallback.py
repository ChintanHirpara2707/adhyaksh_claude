"""Last-resort answers when no language model can answer (offline, nothing set up, or every provider failed).

Order: the answer cache (the last answer to the same question, kept for a week), a bundled FAQ about ADHYAKSH built
from persona.CAPABILITIES, a Wikipedia summary when online (and cloud use is allowed: the question leaves the PC),
then one clear line saying what to do, with the one-click offline setup. Never an empty reply.
"""
from __future__ import annotations

import re

from adhyaksh import config, persona
from adhyaksh.llm import cache

SETUP_HINT = "Set up offline AI"  # the chat page shows the setup button under a reply that contains this phrase

# (pattern, answer) for questions about the assistant itself; answered without any model.
_FAQ: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(what|which)\b.*\b(can|do)\b.*\byou\b.*\b(do|help|features?)\b|\bwhat can you do\b|"
                r"\bfeatures\b|क्या कर सकत|શું કરી શક", re.IGNORECASE), persona.FEATURES),
    (re.compile(r"\b(which|what)\b.*\bmodels?\b|\bmodels? (do you|are) (use|used)\b", re.IGNORECASE), persona.MODELS),
    (re.compile(r"\b(offline|internet|no network|without (wifi|internet))\b", re.IGNORECASE),
     "Commands, memory, reminders, your documents, photos and voice work offline. Open questions need a language "
     "model: the offline model (Ollama, about 1.3 GB) answers without internet once it is set up with "
     f"'{SETUP_HINT}' in Settings."),
    (re.compile(r"\b(private|privacy|data|safe|secure|cloud)\b", re.IGNORECASE),
     "Everything stays on this laptop unless you allow cloud use in Settings. API keys are kept only in the local .env "
     "file, and every action on the computer passes the safety rules (deleting asks first)."),
    (re.compile(r"\b(languages?|hindi|gujarati|hinglish)\b|भाषा|ભાષા", re.IGNORECASE),
     "I understand English, Hindi, Gujarati, Hinglish and Gujlish, typed or spoken."),
    (re.compile(r"\b(who|what) are you\b|\byour name\b|तुम कौन|તમે કોણ", re.IGNORECASE),
     f"I am {persona.NAME}, a private assistant running on this laptop."),
]


# The FAQ answers only questions about the assistant ("can you work offline"), never general ones ("what is cloud").
_ABOUT_YOU = re.compile(r"\b(you|your|yours|adhyaksh\w*|tum|tumhara|aap|aapka|tame|tamaru|tamne)\b|तुम|आप|તમે|તમાર|તમન",
                        re.IGNORECASE)


def faq(question: str) -> str | None:
    """A bundled answer when the question is about the assistant itself."""
    if not _ABOUT_YOU.search(question or ""):
        return None
    for pattern, answer in _FAQ:
        if pattern.search(question or ""):
            return answer
    return None


def wikipedia(question: str, lang: str) -> str | None:
    """A short Wikipedia summary, only when online and cloud use is allowed (the question is sent to wikipedia.org)."""
    from adhyaksh.llm import base
    if not config.get_bool("cloud_consent") or not base.online():
        return None
    from adhyaksh.llm import wiki
    try:
        return wiki.lookup(question, lang) or None
    except Exception:
        return None


def no_model_message(question: str) -> str:
    """One clear line: what happened, what to do, and a search link."""
    from adhyaksh.llm import base, ollama
    link = base.search_link(question)
    keyed = [t for n, t in (("groq", "Groq"), ("gemini", "Gemini"), ("openai_compat", "OpenAI-compatible"))
             if base.api_key(n)]
    if keyed and not config.get_bool("cloud_consent"):
        names = "/".join(keyed)
        return (f"I cannot answer that right now: cloud use is off. Turn on cloud use in Settings to use your {names} key. "
                f"Meanwhile you can search the web: {link}")
    status = base.ollama_status()
    if status["running"] and not ollama.is_pulled(status["models"]):
        what = f"the offline model {ollama.model_name()} is not downloaded yet"
    elif status["running"]:
        what = "the offline model did not answer"
    else:
        what = "no language model is reachable (the offline model is not running and no cloud provider can be used)"
    if ollama.too_big():
        return (f"I cannot answer that right now: {what}. The offline model in Settings ({ollama.model_name()}, "
                f"{ollama.download_size()}) is larger than 1.5 GB: set it to {ollama.DEFAULT_MODEL} in Settings, then "
                f"click '{SETUP_HINT}'. Meanwhile you can search the web: {link}")
    return (f"I cannot answer that right now: {what}. Click '{SETUP_HINT}' below (or in Settings) to install the free "
            f"offline model ({ollama.download_size()}), then ask again. Meanwhile you can search the web: {link}")


def answer(question: str, lang: str = "en") -> tuple[str, str]:
    """(text, source) where source is "cache", "faq", "wiki" or "none". Never an empty text."""
    hit = cache.get_answer(question, max_age=cache.KEEP_TTL)
    if hit:
        return hit + "\n\n(Saved answer from earlier: no language model is reachable right now.)", "cache"
    text = faq(question)
    if text:
        return text, "faq"
    text = wikipedia(question, lang)
    if text:
        return text, "wiki"
    return no_model_message(question), "none"
