"""Chat engine: message in, reply out. Rules, then the trained model, then tools via safety."""
from __future__ import annotations

import contextvars
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from adhyaksh import config, events, logging_setup, persona, progress, responses
from adhyaksh.chat import context, identity, router, titles
from adhyaksh.agent import native as agent_native
from adhyaksh.llm import base as llm
from adhyaksh.memory import store
from adhyaksh.nlu import entities, factorized, frames, registry
from adhyaksh.rag import answerer, sources
from adhyaksh.llm import cache as llm_cache
from adhyaksh.result import (E_BLOCKED, E_LOW_CONFIDENCE, E_NEEDS_CONFIRM, E_NO_API_KEY, Result)
from adhyaksh.safety import confirm as confirm_store
from adhyaksh.safety import policy
from adhyaksh.tools import apps, audio, clipboard, display, features, files, network, office, power, processes, reminders, screen, system, web, windows
from adhyaksh.voice import speech

MAX_MESSAGE = 8000
_STREAM: contextvars.ContextVar[bool] = contextvars.ContextVar("adhyaksh_stream", default=False)  # long notes and pasted text can be saved to memory
OS_INTENTS = {
    "file_create", "file_read", "file_update", "file_delete", "file_search",
    "folder_create", "office_create", "app_open", "app_close",
    "special_folder_open", "web_open", "screenshot", "system_status", "pc_performance",
    "process_list", "process_kill", "clipboard_read", "clipboard_write",
    "volume_control", "brightness_control", "radio_control", "power_action", "window_control", "screen_look", "web_read", "web_answer",
}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
YES = {"yes", "y", "confirm", "yes please", "haan", "ha", "हाँ", "हां", "હા", "ok confirm"}
NO = {"no", "n", "cancel", "nahi", "nahin", "na", "नहीं", "ના", "નહીં", "nope"}
EXAMPLE_NAME = "names.xlsx"


def detect_lang(text: str) -> str:
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    if re.search(r"[\u0A80-\u0AFF]", text):
        return "gu"
    return "en"


def _t(key: str, lang: str, **kw) -> str:
    return responses.t(key, lang, **kw)


def _ctx_for(text: str, intent: str, token: str | None = None) -> dict:
    return {"user_text": text, "intent": intent, "token": token}


_EN_QW = {"what","who","where","when","why","how","which","whose","whom","can","could","would","should",
          "do","does","did","is","are","was","were","will","am","may","might","shall","tell","show",
          "please","give","i want","i want to","define","definition"}
_HI_QW = {"क्या","कौन","कहाँ","कैसे","क्यों","किस","कौनसा","कितना","कितनी",
          "kya","kaun","kahan","kaise","kyun","kis","kitna","kitni","kab","kya hai",
          "kaun hai","kahan hai","kitna hai","kya che","kaun che","kitna che"}
_GU_QW = {"શું","કોણ","ક્યાં","કેવી","કેમ","શું","કયો","કયા","કેટલું","કેટલી",
          "shu","kon","kyare","kevi","kem","shu che","kon che","kitlo che","kitli che",
          "kya che","kaun che","shu thay che"}
_DATE_WORDS = re.compile(r"\b(?:date|today|tarikh|tareekh|day|weekday|din|vaar|divas)\b|तारीख|તારીખ|डेट|ડેટ|दिन|दिनांक|દિવસ|વાર",
                         re.IGNORECASE)


def _time_date_kind(text: str) -> str:
    return "date" if _DATE_WORDS.search(text) else "time"


def _is_question(text: str) -> bool:
    """Heuristic: true for requests/questions, false for plain statements like 'Current time is 10:15 AM'."""
    t = text.strip()
    if not t:
        return False
    if "?" in t:
        return True
    low = t.casefold()
    words = low.split()
    if words and words[0] in _EN_QW:
        return True
    for marker in _HI_QW | _GU_QW:
        if marker in low:
            return True
    return False


def _looks_multi_step(text: str) -> bool:
    """Heuristic: true when the request bundles several actions (e.g. 'create x and open it')."""
    low = text.casefold()
    if not re.search(r"\b( and | then | aur | ke baad | , )\b", low):
        return False
    verbs = ["create", "make", "read", "open", "delete", "remove", "search", "find",
             "remember", "save", "take", "screenshot", "show", "status", "close",
             "लिखो", "खोलो", "ढूंढो", "याद", "स्क्रीनशॉट", "बनाओ"]
    return sum(1 for v in verbs if v in low) >= 2


_FOLDER_WORD = re.compile(r"\b(folder|directory|dir)\b(?!\.\w)", re.IGNORECASE)


# Replies that drop a pending clarifying question ("no" may be a real answer, so it is not one of them).
_DROP_REQUEST = {"cancel", "stop", "never mind", "nevermind", "forget it", "leave it", "rehne do", "rahne do", "jane do",
                 "javado", "jaava do", "kuch nahi", "रहने दो", "छोड़ो", "રહેવા દો", "જવા દો"}

_RADIO_NAME = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth"}

_NEG_VERB = {"open": "open", "close": "close", "create": "create", "delete": "delete", "search": "search for"}


def _negated_reply(frame, lang: str) -> _Reply:
    """Acknowledge a request the user said not to carry out. Nothing is run."""
    if frame.action and frame.target:
        what = f"{_NEG_VERB.get(frame.action, frame.action)} {frame.target}"
        return _Reply(_t("negated", lang, what=what, target=frame.target), "negated", 1.0, action="negated")
    return _Reply(_t("negated_plain", lang), "negated", 1.0, action="negated")


def _correct_file_folder(intent: str, slots: dict, text: str) -> tuple[str, dict]:
    """Decide file vs folder from folder-words in the text before trusting the intent. An explicit file name with
    an extension ("create groceries.txt in my work folder") is always a file; the folder word is its location."""
    slots = dict(slots)
    if _FOLDER_WORD.search(text) and not entities.find_file(text):
        if intent == "file_create":
            intent = "folder_create"
            if "file" in slots and not slots.get("folder"):
                slots["folder"] = slots.pop("file")
    return intent, slots


COWORK_INTENTS = {"process_list", "process_kill", "reminder_set", "reminder_list", "reminder_cancel", "clipboard_read",
                  "clipboard_write"}


def _model_slots(intent: str, text: str) -> dict:
    if intent in COWORK_INTENTS:
        r = router.match_cowork(text)
        return dict(r.slots) if r and r.intent == intent else {}
    """Extract slots for a model-predicted intent, using the same extractors
    as the rule layer (filename, folder name, URL, app). Verbs and filler
    words are never taken as the name."""
    if intent in ("file_create", "file_read", "file_update", "file_delete", "file_search"):
        f = router.extract_file_name(text)
        return {"file": f} if f else {}
    if intent == "folder_create":
        f = router.extract_folder_name(text)
        return {"folder": f} if f else {}
    if intent == "web_open":
        u = router.extract_url(text)
        return {"url": u} if u else {}
    if intent in ("app_open", "app_close"):
        a = router.find_app(text)
        return {"app": a} if a else {}
    if intent == "special_folder_open":
        fo = router.find_special_folder(text)
        return {"folder": fo} if fo else {}
    if intent == "time_date":
        return {"kind": _time_date_kind(text)}
    if intent == "vision_detect":
        return {"open": bool(router._PAGE_WORDS.search(text))}
    if intent == "pc_performance":
        r = router.match_features(text)
        if r and r.intent == "pc_performance":
            return r.slots
        return {"kind": "page" if router._PAGE_WORDS.search(text) and router._PERF_PAGE.search(text) else "hogs"}
    if intent == "voice_control":
        va = router.voice_action(text)
        return {"action": va[0], "value": va[1]} if va else {}
    if intent == "set_identity":
        name, conf = identity.extract_name(text)
        return {"name": name, "conf": conf} if name else {}
    return {}


def _agent_dispatch(text: str, ctx: context.Context, convo_id: int, lang: str, mode: str = "cowork") -> _Reply:
    """Run the tool-calling agent for a request the offline path could not place."""
    res = agent_native.run(text, convo_id, lang, mode)
    if res.get("disabled"):
        return _Reply(res.get("reason", "Agent unavailable."), "unknown", 0.0)
    if res.get("failed"):
        return _Reply(_cannot_do_yet(lang), "unknown", 0.0, action="low_confidence")
    return _native_reply(res, ctx, text)


def _native_reply(res: dict, ctx: context.Context, text: str) -> _Reply:
    """Turn a native agent result into a reply (final answer, or a pending confirmation)."""
    confirmation = res.get("confirmation")
    if res.get("ask"):
        ctx.pending_agent_ask = {"token": res["ask"]["token"], "text": text}
        ctx.agent_steps = res.get("steps", [])
        return _Reply(res.get("reply") or res["ask"]["question"], "agent_ask", 1.0, action="clarify",
                      extra={**(res.get("ui") or {}), "options": res["ask"].get("options") or []})
    if confirmation:
        ctx.pending_agent_confirm = {"token": confirmation["token"], "action": confirmation["action"],
                                     "target": confirmation["target"], "text": text, "native": True}
        return _Reply(f"Confirm {confirmation['action'].replace('_', ' ')} on {confirmation['target']}? Say yes to confirm or no to cancel.",
                      "agent_confirm", action="agent_confirm", confirmation=confirmation, extra=res.get("ui") or {})
    ctx.agent_steps = res.get("steps", [])
    return _Reply(res.get("reply") or "I could not complete that.", "agent", 1.0, action="agent", extra=res.get("ui") or {})


# Words that join two requests ("open notepad and tell me a joke"): such a request goes to the model when one is usable.
_COMPOUND = re.compile(r"\b(and|then|also|plus|aur|phir|ane|pachi|pachhi)\b|और|फिर|અને|પછી", re.IGNORECASE)

# Intents that are answers or questions rather than commands: a confident guess of these does not keep a request
# away from the model.
_NOT_COMMANDS = {"unknown", "knowledge_question", "out_of_scope", "doc_question", "greeting", "smalltalk"}


def _handled_locally(text: str) -> bool:
    """True when the rules or a confident intent model understand the request as a single command, so it runs here
    without a language model round trip (fast, offline, private). Several steps, plain questions and uncertain
    guesses still go to the model."""
    if router.split_steps(text) or _looks_multi_step(text):
        return False
    rule = router.understand(text)
    if rule is not None:
        rest = text
        for value in rule.slots.values():  # "and" inside a note's text or a fact is content, not a second request
            if isinstance(value, str) and value.strip():
                rest = rest.replace(value, " ")
        return not _COMPOUND.search(rest)
    if _is_general_question(text):
        return False
    try:
        intent, conf, gap = registry.predict(text)
    except Exception:
        return False
    if intent in _NOT_COMMANDS or _general_override(text, intent):
        return False
    if intent == "file_delete" and not router.has_delete_word(text):
        return False
    agree, _ = factorized.cross_check(text, intent)
    return agree and conf >= config.get_float("confidence_threshold") and gap >= registry.MIN_GAP


def _native_dispatch(text: str, ctx: context.Context, convo_id: int, lang: str, mode: str) -> _Reply | None:
    """Tool-calling agent first. None means the model is unavailable or unreachable: use the offline path."""
    res = agent_native.run(text, convo_id, lang, mode)
    if res.get("disabled") or res.get("failed"):
        return None
    return _native_reply(res, ctx, text)


def _context_answer(text: str, ctx: context.Context, lang: str, force: bool = False) -> _Reply | None:
    """Answer a question from the user's own memory or attached documents before guessing an intent. `force`: any
    message, not only a question (the notebook goes first for everything that is not a clear command)."""
    if not (force or _is_question(text) or _GENERAL_CUES.search(text)):
        return None
    if _is_question(text) or _GENERAL_CUES.search(text):
        hit = store.best_match(text)
        if hit:
            return _Reply(_t("memory_recall", lang, answer=hit["answer"]), "memory_recall", action="memory")
    if sources.count() > 0:  # the active notebook has sources: answer from them when they match
        res = answerer.answer(text)
        if res.data.get("found"):
            return _Reply(res.data["answer"], "doc_question", action="doc_answer", sources=res.data["sources"])
        ctx.closest = res.data.get("closest") or None  # shown only if nothing else answers
    return None


# A clear action command (create, delete, open, rename, close, volume, remind and the like) never goes to the notebook.
_ACTION_START = re.compile(
    r"^\s*(?:please\s+|pls\s+|kindly\s+)?(?:create|make|new|delete|remove|erase|open|launch|start|run|rename|move|copy|close|quit|"
    r"exit|kill|end|mute|unmute|set|turn|switch|increase|decrease|raise|lower|volume|brightness|remind|reminder|lock|sleep|"
    r"restart|shut\s*down|minimi[sz]e|maximi[sz]e|screenshot|clear|empty)\b", re.IGNORECASE)


def _is_clear_action(text: str) -> bool:
    """A single, unambiguous command: not a question for the notebook. Several steps count as commands too."""
    return bool(_ACTION_START.search(text) or router.split_steps(text) or _looks_multi_step(text) or _handled_locally(text))


_NOT_FOUND_REPLY = re.compile(r"\bnot found\b|could(?:n't| not) find|can(?:'t|not) find|no (?:matching|relevant|such)|"
                              r"did not find|didn't find|nothing (?:found|matched)", re.IGNORECASE)


def _finish_agent_confirmation(ctx: context.Context, accept: bool,
                               convo_id: int, lang: str) -> _Reply:
    p, ctx.pending_agent_confirm = ctx.pending_agent_confirm, None
    if p.get("native"):
        if not accept:
            policy.cancel_guarded(p["token"])
            agent_native.cancel(p["token"])
            return _Reply(_t("cancelled", lang), "agent_confirm", action="cancel")
        return _native_reply(agent_native.resume(p["token"]), ctx, p["text"])
    # Confirmations always come from the tool-calling agent now; an old pending entry is simply cancelled.
    policy.cancel_guarded(p["token"])
    return _Reply(_t("cancelled", lang), "agent_confirm", action="cancel")


def _error_reply(res: Result, lang: str) -> str:
    return _t("error", lang, reason=res.message.rstrip(".") or "unknown error")


_CAPABILITIES = persona.FEATURES  # a refusal lists what can be done; the model list is for help questions


def _cannot_do_yet(lang: str) -> str:
    return _t("cannot_do_yet", lang, capabilities=_CAPABILITIES)


class _Reply:
    def __init__(self, text: str, intent: str, conf: float = 1.0, action: str = "", confirmation: dict | None = None,
                 sources: list | None = None, suggest_mode: str | None = None, extra: dict | None = None):
        self.extra = extra or {}  # UI hints: open_page, voice_cmd
        self.text, self.intent, self.conf, self.action = text, intent, conf, action
        self.confirmation, self.sources, self.suggest_mode = confirmation, sources or [], suggest_mode
        self.stream = None  # a generator of reply pieces, when the reply is streamed
        self.question = ""  # a model's answer to this question is kept in the answer cache when the stream ends


def _confirm_reply(res: Result, lang: str, ctx: context.Context, retry, intent: str, shown: str) -> _Reply:
    d = res.data
    ctx.pending_confirm = {"token": d["token"], "action": d["action"], "target": d["target"], "retry": retry}
    text = (_t("confirm_delete", lang, file=shown) if d["action"] == "file_delete"
            else _t("confirm_forget", lang, fact=shown or d["target"]) if d["action"] == "memory_delete"
            else _t("confirm_system", lang, what=d["target"]) if d["action"] in ("radio_off", "power_off")
            else f"Confirm {d['action'].replace('_', ' ')} on {shown}? Confirm or cancel.")
    return _Reply(text, intent, action=d["action"], confirmation={"token": d["token"], "action": d["action"], "target": d["target"]})


def _looks_like_name(text: str, need: str = "file") -> bool:
    """True when a reply to "Which file name should I use?" looks like a name or path: a known extension, a path, or a
    short single token (a folder name may be up to three words). A sentence ("what is the capital of india") is not."""
    t = text.strip().strip("\"'").rstrip("!?")
    if not t or speech.yes_no(t) is not None or _is_question(t):
        return False
    if router.find_file(t) and len(t.split()) <= 4:
        return True
    if ("\\" in t or "/" in t) and len(t.split()) <= 3:
        return True
    named = router.clean_slot_name(t)  # "call it my list" names the file "my list"
    words = 3 if need == "folder" or named.casefold() != t.casefold() else 1
    return len(named.split()) <= words and len(named) <= 60 and bool(re.fullmatch(r"[\w\-. ]+", named))


def _need(ctx: context.Context, intent: str, need: str, slots: dict, question: str, lang: str) -> _Reply:
    ctx.pending_slot = {"intent": intent, "need": need, "slots": slots, "question": question}
    return _Reply(question, intent, action="clarify")


SMALL_TURNS, SMALL_TURN_CHARS = 4, 300  # the small offline model sees the last 4 turns, each cut to 300 characters


def _small_model_first() -> bool:
    from adhyaksh.llm import ollama
    names = llm.chain_names()
    return bool(names) and names[0] == "ollama" and ollama.is_small()


def _general_prompt(text: str, convo_id: int) -> str:
    """System prompt, user's name, recent turns and the new question as one prompt. For the small offline model the
    prompt is kept short (system part under 250 tokens, last 4 turns, trimmed) so it fits a 2048-token context."""
    name = identity.get_name()
    small = _small_model_first()
    if small:
        parts = [persona.SHORT_STYLE]
    else:
        parts = [llm.SYSTEM_PROMPT,
                 "When asked what you can do or which features you have, answer from this list only: " + persona.CAPABILITIES]
    if name:
        parts.append(f"The user's name is {name}.")
    keep, cut = (SMALL_TURNS, SMALL_TURN_CHARS) if small else (8, 600)
    turns = [m for m in context.history(convo_id)[:-1] if m["content"]][-keep:]
    if turns:
        parts.append("Conversation so far:\n" + "\n".join(
            f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content'][:cut]}" for m in turns))
    parts.append(f"User: {text}\nAssistant:")
    return "\n\n".join(parts)


def _llm_answer(text: str, convo_id: int, lang: str, intent: str) -> _Reply:
    """General question answering: the provider chain (a running local model, or a consented cloud one), then the
    offline answers when no provider can be used or every one of them failed."""
    recent = None if llm._FRESH.get() else llm_cache.get_answer(text)  # Regenerate always asks again
    if recent is not None:
        return _Reply(recent, intent, action="cached")  # the same question a moment ago: answered at once
    if not llm.available():
        return _last_resort(text, lang, intent)
    if _STREAM.get():
        r = _Reply("", intent, action="llm")
        r.question = text

        def offline() -> str:  # every provider failed before writing anything
            r.action = "fallback"
            return _last_resort(text, lang, intent).text

        streamed = llm.stream_ask(_general_prompt(text, convo_id), timeout=llm.ANSWER_TIMEOUT, max_tokens=llm.ANSWER_TOKENS,
                                  fallback=offline)
        if streamed.ok:
            r.stream = streamed.data
            return r
    res = llm.ask(_general_prompt(text, convo_id), timeout=llm.ANSWER_TIMEOUT, max_tokens=llm.ANSWER_TOKENS)
    if res.ok:
        # A plain chat model has no tools: it must not claim to have done anything.
        answer = agent_native.guard_claims(res.data, [])
        llm_cache.put_answer(text, answer)
        return _Reply(answer, intent, action="llm")
    return _last_resort(text, lang, intent)  # every provider failed: never a dead end


def _last_resort(text: str, lang: str, intent: str) -> _Reply:
    """No model answered: the answer cache, the offline FAQ, Wikipedia when online, then what to do next."""
    from adhyaksh.llm import fallback
    reply, source = fallback.answer(text, lang)
    return _Reply(reply, intent, action={"cache": "cached", "faq": "faq", "wiki": "wiki"}.get(source, "no_model"))


_wiki_or_link = _last_resort  # older name, kept for callers and tests


# Requests to act on the computer that no tool covers: never hand these to a chat model.
_UNSUPPORTED_ACTION = re.compile(
    r"\b(shut\s*down|shutdown|restart|reboot|log\s*off|sign\s*out|hibernate|uninstall|install|format|"
    r"send\s+(an?\s+)?(email|mail|message|sms)|call|dial|play|download)\b", re.IGNORECASE)
_TOOLISH = re.compile(
    r"\b(file|folder|directory|app|screenshot|excel|word|docx|xlsx|remember|forget|memory|status|cpu|ram|"
    r"disk|open|close|delete|create|rename|move|copy|search my|my documents)\b", re.IGNORECASE)


# Words that ask for knowledge or writing rather than an action on this computer.
_GENERAL_CUES = re.compile(
    r"\b(?:whats|wats|hows|whos|wheres|ketl\w+|kitn\w+|likh\w*|lakh\w*|sunao|kahani|shayari|joke|kavita|caption|essay|nibandh|matlab|"
    r"suggest|explain|describe|define|write|compose|translate|summari[sz]e|suggest|recommend|tips?|ideas?|advice|"
    r"difference\s+between|meaning\s+of|compare|why|how|who|whom|whose|which|when|where|what|"
    r"samjh?ao|samjavo|samjha|kyun|kyu|kaise|kisne|kaun|kab|kahan|kitna|kitni|kitne|kem|kevi|kevo|koe|kone|kyare|"
    r"ketlo|ketli|ketlu|shu|kon|jaankari|jankari|vishe|baare\s+mein)\b"
    r"|सुनाओ|कहानी|कविता|चुटकुला|जोक|बताओ|लिखो|જોક|વાર્તા|કવિતા|શાયરી|કહો|લખો|સંભળાવો|समझाओ|समझाइए|क्यों|कैसे|कौन|किसने|कब|कहाँ|कितना|कितनी|कितने|क्या\s+होता|के\s+बारे\s+में|"
    r"સમજાવો|કેમ|કેવી|કોણ|ક્યારે|ક્યાં|કેટલો|કેટલી|કેટલું|વિશે", re.IGNORECASE)

# Lexical evidence that a tool-style intent really was asked for. Without any, a question is general knowledge.
_INTENT_SIGNAL = {
    "system_status": re.compile(r"cpu|ram\b|disk|storage|memory|battery|processor|laptop|computer|\bpc\b|system|"
                                r"सीपीयू|रैम|डिस्क|सिस्टम|લેપટોપ|સિસ્ટમ|રેમ|ડિસ્ક|सीपीयू|मेमोरी|મેમરી", re.IGNORECASE),
    "time_date": re.compile(r"\btime\b|\bdate\b|\bday\b|clock|baje|baja|vagya|vaage|vaag|tarikh|tareekh|din\b|vaar|"
                            r"समय|तारीख|बजे|दिन|સમય|તારીખ|વાગ્યા|દિવસ|વાર", re.IGNORECASE),
    "memory_recall": re.compile(r"\bmy\b|\bmine\b|\bmera\b|\bmeri\b|\bmaru\b|\bmaro\b|\bmari\b|\bmaine\b|\bme\b|"
                                r"remember|recall|yaad|याद|मेरा|मेरी|मैंने|મારો|મારી|મારું|મેં|યાદ", re.IGNORECASE),
    "greet": re.compile(r"\b(?:hello|hi|hey|namaste|namaskar|morning|evening|afternoon|kem\s+ch+o)\b|नमस्|હેલો|નમસ્|કેમ\s+છો",
                        re.IGNORECASE),
    "help": re.compile(r"\bhelp\b|\bcommands?\b|\bfeatures?\b|madad|मदद|મદદ|what\s+can\s+you|kya\s+kar\s+sakte|"
                       r"how\s+(?:do|to)\s+i\s+use", re.IGNORECASE),
    "bot_identity": re.compile(r"\byou(?:r)?\b|\btum\b|\baap\b|\btame\b|\btu\b|तुम|आप|તમે|તું", re.IGNORECASE),
    "get_identity": re.compile(r"\bname\b|\bnaam\b|नाम|નામ|\bwho\s+am\s+i\b", re.IGNORECASE),
    "web_open": re.compile(r"\bopen\b|\bgo\s+to\b|\bsearch\b|\.com|\.in\b|kholo|खोलो|ખોલો|browse|website", re.IGNORECASE),
    "doc_question": re.compile(r"document|\bpdf\b|\bfile\b|report|attach|दस्तावेज़|दस्तावेज|પીડીએફ|દસ્તાવેજ|फाइल|ફાઇલ|docs?\b",
                               re.IGNORECASE),
    "vision_detect": re.compile(r"photo|image|picture|camera|webcam|detect|object|vision|tasveer|तस्वीर|फोटो|इमेज|कैमरा|"
                                r"ફોટો|તસવીર|ઇમેજ|કેમેરા", re.IGNORECASE),
    "pc_performance": re.compile(r"perform|boost|faster|\bfast\b|speed|lag|hang|\bram\b|memory|process|clean|cpu|slow|"
                                 r"tez|तेज|धीमा|परफॉर्म|रैम|मेमोरी|પરફોર્મ|ઝડપી|રેમ|મેમરી|હેંગ", re.IGNORECASE),
    "voice_control": re.compile(r"listen|voice|hands.?free|wake|speak|talk|quiet|mute|aloud|\bmic\b|sunn|sambh|chup|bol|"
                                r"सुन|बोल|चुप|आवाज|माइक|સાંભળ|બોલ|ચૂપ|અવાજ|માઇક", re.IGNORECASE),
    "ocr_read": re.compile(r"text|read|written|sign|ocr|words|likh|lakh|padh|vanch|टेक्स्ट|लिख|पढ़|લખ|વાંચ|ટેક્સ્ટ", re.IGNORECASE),
    "process_list": re.compile(r"process|program|\bapps?\b|\bram\b|memory|cpu|running|chal|task|प्रोग्राम|प्रोसेस|रैम|પ્રોગ્રામ|પ્રોસેસ|રેમ",
                               re.IGNORECASE),
    "process_kill": re.compile(r"kill|process|terminate|end\s+task|force|band|bandh|बंद|ખતમ|બંધ|प्रोसेस|પ્રોસેસ", re.IGNORECASE),
    "reminder_set": re.compile(r"remind|alarm|wake|yaad\s+dila|yaad\s+apav|याद\s+दिला|अलार्म|रिमाइंडर|યાદ\s+અપાવ|એલાર્મ|રિમાઇન્ડર",
                               re.IGNORECASE),
    "reminder_list": re.compile(r"reminder|alarm|रिमाइंडर|अलार्म|રિમાઇન્ડર|એલાર્મ", re.IGNORECASE),
    "reminder_cancel": re.compile(r"reminder|alarm|रिमाइंडर|अलार्म|રિમાઇન્ડર|એલાર્મ", re.IGNORECASE),
    "clipboard_read": re.compile(r"clip\s*board|cop(?:y|ied)|क्लिपबोर्ड|કોપી|ક્લિપબોર્ડ|कॉपी", re.IGNORECASE),
    "clipboard_write": re.compile(r"clip\s*board|copy|क्लिपबोर्ड|कॉपी|ક્લિપબોર્ડ|કોપી", re.IGNORECASE),
    "source_list": re.compile(r"source|document|file|notebook|attach|upload|सोर्स|दस्तावेज़|नोटबुक|સોર્સ|દસ્તાવેજ|નોટબુક", re.IGNORECASE),
    "source_summary": re.compile(r"source|document|file|notebook|attach|pdf|सोर्स|दस्तावेज़|फाइल|नोटबुक|સોર્સ|દસ્તાવેજ|ફાઇલ|નોટબુક", re.IGNORECASE),
    "source_delete": re.compile(r"source|notebook|सोर्स|नोटबुक|સોર્સ|નોટબુક", re.IGNORECASE),
    "app_open": re.compile(r"\bopen\b|launch|\bstart\b|\brun\b|kholo|khol\b|chalu|shuru|खोल|चालू|शुरू|ખોલ|ચાલુ|શરૂ",
                           re.IGNORECASE),
    "app_close": re.compile(r"close|quit|exit|kill|stop|band|bandh|off\b|बंद|બંધ", re.IGNORECASE),
    "out_of_scope": re.compile(r"$^"),
    "unknown": re.compile(r"$^"),
}


# Phrases that are about knowledge even when a tool-like word (ram, file, memory) appears in them.
_STRONG_KNOWLEDGE = re.compile(r"\b(?:difference\s+between|meaning\s+of|full\s+form\s+of|history\s+of|what\s+is\s+an?\s|"
                               r"what\s+are\s|who\s+(?:was|is|invented|discovered)\b|explain\s+what|write\s+(?:a|an|me|some|one|two)\b|"
                               r"likh\s+do\b|likho\b|lakhi\s+(?:do|apo)\b)", re.IGNORECASE)


def _is_general_question(text: str) -> bool:
    """A question or request for knowledge or writing, not a tool."""
    if _STRONG_KNOWLEDGE.search(text) and not router._has_file_extension(text) and not _UNSUPPORTED_ACTION.search(text):
        return True
    if _TOOLISH.search(text) or _UNSUPPORTED_ACTION.search(text):
        return False
    return _is_question(text) or bool(_GENERAL_CUES.search(text))


def _general_override(text: str, intent: str) -> bool:
    """True when the model picked a tool-style or catch-all intent that nothing in the text supports,
    while the text reads as a general knowledge request. Intents with concrete tool evidence keep priority."""
    sig = _INTENT_SIGNAL.get(intent)
    return sig is not None and _is_general_question(text) and not sig.search(text)


_KILL = re.compile(r"\b(?:kill|terminate|end)\b", re.IGNORECASE)


def _vision_reply(text: str, slots: dict, ctx: context.Context, c: dict) -> _Reply:
    """Describe an attached image (objects, positions, sizes, colours; named or small objects on request), read its
    text when asked, or open the Object Detection page, or say how to give an image."""
    if ctx.images and router._OCR.search(text or ""):
        return _ocr_reply(text, {}, ctx, c)
    if ctx.images:
        progress.working("Finding objects in the image")
        res = features.analyze_image(ctx.images[0], text, ctx=c)
        if not res.ok:
            return _Reply("I could not analyse that image: " + res.message.rstrip(".") + ".", "vision_detect", action="vision")
        d = res.data
        lines = [d["summary"]]
        for a in d.get("requested", []):
            if a["found"]:
                lines.append(f"Yes, I can see a {a['name']}.")
            elif not a["known"]:
                lines.append(f"I cannot look for '{a['name']}': it is not one of the 80 object types I know, and the "
                             "open-vocabulary model is not installed.")
            else:
                lines.append(f"I do not see a {a['name']}.")
        if not d["total"] and d.get("guesses"):
            lines.append("Best guess for the whole picture: " + ", ".join(f"{g['label']} ({g['confidence']:.0%})" for g in d["guesses"]) + ".")
        if d.get("mode") == "tiled":
            lines.append("(Scanned in tiles to find small objects.)")
        return _Reply("\n".join(lines), "vision_detect", action="vision")
    if slots.get("open"):
        res = features.open_page("vision", ctx=c)
        if res.ok:
            return _Reply("Opening the Object Detection page.", "vision_detect", action="open_page",
                          extra={"open_page": "vision"})
    return _Reply("Attach a photo to your message (paperclip) and I will list the objects in it, or open the "
                  "Object Detection page to use the camera.", "vision_detect", action="vision")


def _ocr_reply(text: str, slots: dict, ctx: context.Context, c: dict) -> _Reply:
    """Read printed text from an attached image, or from the screen when asked."""
    progress.working("Reading the text (OCR)")
    image, source = (ctx.images[0] if ctx.images else None), "image"
    if image is None and slots.get("screen"):
        shot = system.screenshot(ctx=c)
        if not shot.ok:
            return _Reply("I could not take a screenshot to read: " + shot.message.rstrip(".") + ".", "ocr_read", action="ocr")
        image, source = Path(shot.data["path"]).read_bytes(), "screen"
    if image is None:
        return _Reply("Attach a photo or screenshot (paperclip) and ask me to read the text in it, or say: read the text on my screen.",
                      "ocr_read", action="ocr")
    res = features.read_text(image, ctx=c)
    if not res.ok:
        return _Reply("I could not read text: " + res.message.rstrip(".") + ".", "ocr_read", action="ocr")
    if not res.data["text"].strip():
        return _Reply("I could not find printed text in that " + source + ". Hindi and Gujarati script need Tesseract "
                      "with the hin and guj language data.", "ocr_read", action="ocr")
    return _Reply(f"Text in the {source}:\n" + res.data["text"], "ocr_read", action="ocr")


def _performance_reply(text: str, slots: dict, ctx: context.Context, lang: str, c: dict, intent: str) -> _Reply:
    kind = slots.get("kind", "hogs")
    if kind == "page":
        res = features.open_page("performance", ctx=c)
        if res.ok:
            return _Reply("Opening the PC Performance page.", intent, action="open_page", extra={"open_page": "performance"})
    if kind == "kill":
        return _Reply("I do not stop processes by name. Say 'close <application>' for allow-listed apps, "
                      "or ask 'which apps use the most RAM' to see the heaviest ones.", intent, action="performance")
    if kind == "boost":
        scan = features.temp_scan(ctx=c)
        if not scan.ok:
            return _Reply(_error_reply(scan, lang), intent, action="performance")
        if not scan.data["files"]:
            return _Reply("There are no old temp files to clean. Your PC is already tidy.", intent, action="performance")
        res = features.temp_clean(ctx=c)
        if res.error_code == E_NEEDS_CONFIRM:
            r = _confirm_reply(res, lang, ctx, lambda tok: features.temp_clean(ctx=_ctx_for(text, intent, tok), token=tok),
                               intent, "temp files")
            r.text = (f"Found {scan.data['mb']} MB in {scan.data['files']} temp files older than a day. "
                      "Confirm to delete them or cancel.")
            return r
        return _Reply(_error_reply(res, lang) if not res.ok else f"Cleaned {res.data['mb']} MB.", intent, action="performance")
    res = features.perf_report(ctx=c)
    if not res.ok:
        return _Reply(_error_reply(res, lang), intent, action="performance")
    d = res.data
    top = ", ".join(f"{p['name']} ({p['ram_percent']}%)" for p in d.get("top", []))
    return _Reply(f"CPU {d['cpu_percent']:.0f}%, RAM {d['ram_percent']:.0f}% ({d['ram_available_gb']:.1f} GB free), "
                  f"disk {d['disk_percent']:.0f}% ({d['disk_free_gb']:.1f} GB free)."
                  + (f" Using the most memory: {top}." if top else ""), intent, action="performance")


_VOICE_TEXT = {
    "start": "Hands-free listening is on. Your browser may ask for microphone permission. Say 'stop listening' to end it.",
    "stop": "Listening stopped.", "quiet": "I will stop talking.",
    "speak_on": "I will read my replies aloud.", "speak_off": "I will stop reading replies aloud.",
    "wake_on": "Wake word is on: say 'Adhyaksh' before a command in hands-free mode.",
    "wake_off": "Wake word is off: hands-free mode acts on everything it hears.",
}


def _voice_reply(text: str, slots: dict, c: dict, intent: str) -> _Reply:
    action = slots.get("action")
    if not action:
        parsed = router.voice_action(text)
        action, slots = (parsed[0], {"value": parsed[1]}) if parsed else ("start", {})
    res = features.voice_command(action, slots.get("value", ""), ctx=c)
    if not res.ok:
        return _Reply("I could not change the voice setting: " + res.message.rstrip(".") + ".", intent, action="voice")
    msg = (f"Voice language set to {features.VOICE_LANGS[slots['value']]}." if action == "lang"
           else _VOICE_TEXT[action])
    return _Reply(msg, intent, action="voice", extra={"voice_cmd": {"action": action, "value": slots.get("value", "")}})


def _dispatch(intent: str, text: str, slots: dict, ctx: context.Context, convo_id: int, lang: str,
              mode: str = "cowork", token: str | None = None) -> _Reply:
    """Run one understood request. A request that stops at a confirmation is also saved (intent, text, slots), so a
    "yes" after a restart of the background engine can run it again with the same token."""
    r = _dispatch_inner(intent, text, slots, ctx, convo_id, lang, mode, token)
    if r.confirmation and not token and r.confirmation.get("token"):
        try:
            confirm_store.save_replay(r.confirmation["token"], convo_id, intent, text, slots, mode, lang)
        except Exception as exc:  # persistence is a convenience: the confirmation itself still works in memory
            logging_setup.event("replay_not_saved", logging.WARNING, error=type(exc).__name__)
    return r


def _finish_replay(ctx: context.Context, convo_id: int, accept: bool, lang: str) -> _Reply | None:
    """Answer a confirmation that only the database still knows about (the engine restarted since it was asked)."""
    rep = confirm_store.latest_replay(convo_id)
    if rep is None:
        return None
    confirm_store.drop_replay(rep["token"])
    if not accept:
        policy.cancel_guarded(rep["token"])
        return _Reply(_t("cancelled", lang), "confirmation", action="cancel")
    return _dispatch(rep["intent"], rep["text"], rep["slots"], ctx, convo_id, rep["lang"] or lang, mode=rep["mode"],
                     token=rep["token"])


def _dispatch_inner(intent: str, text: str, slots: dict, ctx: context.Context, convo_id: int, lang: str,
                    mode: str = "cowork", token: str | None = None) -> _Reply:
    c = _ctx_for(text, intent, token)
    if mode == "chat" and intent in OS_INTENTS:
        return _Reply(_t("needs_cowork", lang), intent, action="needs_cowork", suggest_mode="cowork")
    if intent == "vision_detect":
        return _vision_reply(text, slots, ctx, c)
    if intent == "ocr_read":
        return _ocr_reply(text, slots, ctx, c)
    if intent == "pc_performance":
        return _performance_reply(text, slots, ctx, lang, c, intent)
    if intent == "voice_control":
        return _voice_reply(text, slots, c, intent)
    if intent == "greet":
        return _Reply(_t("greet", lang), intent)
    if intent == "bot_identity":
        return _Reply("I am ADHYAKSH.", "bot_identity")
    if intent == "smalltalk":
        kind = slots.get("kind", "thanks")
        if kind == "thanks":
            return _Reply(_t("smalltalk_thanks", lang), "smalltalk")
        if kind == "bye":
            return _Reply(_t("smalltalk_bye", lang), "smalltalk")
        return _Reply(_t("smalltalk_how_are_you", lang), "smalltalk")
    if intent == "time_date":
        now = datetime.now()
        kind = slots.get("kind") or _time_date_kind(text)
        if "time" in kind:
            return _Reply(_t("time_now", lang, time=now.strftime("%I:%M %p")), "time_date")
        return _Reply(_t("date_today", lang, date=now.strftime("%d %B %Y")), "time_date")
    if intent == "math":
        return _Reply(_t("math", lang, expr=slots["expr"], value=slots["value"]), "math")
    if intent == "help":
        return _Reply(_t("help", lang, capabilities=persona.CAPABILITIES), intent)
    if intent == "set_identity":
        name, conf = (slots.get("name"), slots.get("conf", 0)) if slots.get("name") else identity.extract_name(text)
        if not name:
            if _is_general_question(text):  # "tell me a joke" in any language is a request, not a name
                return _llm_answer(text, convo_id, lang, "knowledge_question")
            # A statement without a name is not an identity declaration (e.g. "Current time is 10:15 AM").
            return _Reply(_t("unknown", lang), "unknown")
        if conf >= 0.75:
            identity.save_name(name)
            return _Reply(_t("identity_saved", lang, name=name), intent, action="profile")
        ctx.pending_name = name
        return _Reply(_t("ask_name", lang, name=name), intent, action="clarify")
    if intent == "get_identity":
        if not _is_question(text) and not router._ID_QUERY.search(text):
            return _Reply(_t("unknown", lang), "unknown")
        name = identity.get_name()
        return _Reply(_t("identity_query", lang, name=name) if name else _t("no_name", lang), intent)
    if intent == "memory_save":
        if slots.get("ask"):
            return _need(ctx, intent, "content", {}, _t("ask_memory", lang), lang)
        res = store.save_fact(slots.get("fact") or slots.get("content") or text)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent)
        if res.data.get("updated"):
            return _Reply(_t("memory_updated", lang, fact=res.data["fact"], previous=res.data["previous"]), intent, action="memory")
        key = "memory_exists" if res.data["duplicate"] else "memory_saved"
        return _Reply(_t(key, lang, fact=res.data["fact"]), intent, action="memory")
    if intent == "volume_control":
        device, op = slots.get("device") or "speaker", slots.get("op")
        res = audio.control(op, device, slots.get("level"), ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="volume_control")
        d = res.data
        name = "microphone" if device == "mic" else "volume"
        key = {"mute": "muted", "unmute": "unmuted"}.get(op, "level_set")
        return _Reply(_t(f"volume_{key}", lang, name=name, level=d.get("level")), intent, action="volume_control")
    if intent == "brightness_control":
        res = display.control(slots.get("op"), slots.get("level"), ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="brightness_control")
        return _Reply(_t("brightness_set", lang, level=res.data["level"]), intent, action="brightness_control")
    if intent == "radio_control":
        radio, on = slots.get("radio"), slots.get("on")
        res = network.set_radio(radio, on, ctx=c)
        if res.error_code == E_NEEDS_CONFIRM:
            return _confirm_reply(res, lang, ctx, lambda tok: network.set_radio(radio, on, ctx=_ctx_for(text, intent, tok)),
                                  intent, res.data["target"])
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="radio_control")
        return _Reply(_t("radio_set", lang, radio=_RADIO_NAME[radio], state="on" if on else "off"), intent, action="radio_control")
    if intent == "power_action":
        op = slots.get("op")
        res = power.act(op, ctx=c)
        if res.error_code == E_NEEDS_CONFIRM:
            return _confirm_reply(res, lang, ctx, lambda tok: power.act(op, ctx=_ctx_for(text, intent, tok)), intent,
                                  res.data["target"])
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="power_action")
        return _Reply(_t(f"power_{op}", lang, seconds=res.data.get("delay_seconds", 0)), intent, action="power_action")
    if intent == "web_read":
        res = web.read(slots.get("url") or "", ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="web_read")
        d = res.data
        body = (d["description"] or " ".join(d["text"].split()[:120])).strip()
        more = "..." if not d["description"] and len(d["text"].split()) > 120 else ""
        return _Reply((d["title"] or d["url"]) + "\n\n" + body + more, intent, action="web_read",
                      sources=[{"title": d["title"] or d["url"], "url": d["url"]}])
    if intent == "web_answer":
        res = web.answer(slots.get("query") or text, ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="web_answer")
        srcs = res.data["sources"]
        return _Reply(web.with_sources(res.data["answer"], srcs), intent, action="web_answer", sources=srcs)
    if intent == "screen_look":
        res = screen.look(slots.get("target") or "", text, ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="screen_look")
        return _Reply(res.data["answer"], intent, action="screen_look")
    if intent == "window_control":
        op, target = slots.get("op"), slots.get("target") or ""
        res = windows.control(op, target, ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="window_control")
        return _Reply(_t(f"window_{op}", lang, title=res.data.get("title", target)), intent, action="window_control")
    if intent == "memory_forget":
        res = store.forget(text, ctx=c)
        if res.error_code == E_NEEDS_CONFIRM:
            return _confirm_reply(res, lang, ctx, lambda tok: store.forget(text, ctx=_ctx_for(text, intent, tok)), intent,
                                  res.data.get("target", "") if isinstance(res.data, dict) else "")
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="memory")
        return _Reply(_t("memory_forgotten", lang, fact=res.data["fact"]), intent, action="memory")
    if intent == "memory_recall":
        if slots.get("all") or router.match_memory(text) == router.Rule("memory_recall", {"all": True}):
            facts = store.list_facts()
            if not facts:
                return _Reply(_t("memory_none", lang), intent)
            lines = "\n".join(f"- {f['fact'][:300]}" for f in facts[:20])
            more = f"\n(and {len(facts) - 20} more)" if len(facts) > 20 else ""
            return _Reply(f"I remember {len(facts)} item(s):\n{lines}{more}", intent, action="memory")
        res = store.recall(text)
        return _Reply(_t("memory_recall", lang, answer=res.data["answer"]) if res.ok else _t("memory_none", lang), intent)
    if intent == "system_status":
        res = system.status(ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="system_status")
        d = res.data
        text = _t("status", lang, cpu=d["cpu"], ram=d["ram"], disk=d["disk"])
        b = power.battery().data
        if b.get("present"):
            text += " " + _t("battery_charging" if b["plugged"] else "battery_on", lang, percent=b["percent"])
        return _Reply(text, intent, action="system_status")
    if intent == "folder_create":
        folder = slots.get("folder") or router.find_folder_name(text)
        if not folder:
            return _need(ctx, intent, "folder", slots, _t("ask_folder", lang), lang)
        res = files.create_folder(folder, ctx=c)
        return _Reply(_t("folder_created", lang, path=res.data["path"]) if res.ok else _error_reply(res, lang),
                      intent, action="folder_create")
    if intent == "screenshot":
        res = system.screenshot(ctx=c)
        if res.ok:
            return _Reply(_t("screenshot_taken", lang, path=res.data["path"]), "screenshot",
                          action="screenshot")
        return _Reply(_t("error", lang, reason=res.message.rstrip(".") or "unknown error"), "screenshot")
    if intent == "special_folder_open":
        folder = slots.get("folder") or router.find_special_folder(text)
        if not folder:
            return _need(ctx, intent, "folder", slots, _t("ask_folder", lang), lang)
        res = system.open_special_folder(folder, ctx=c)
        if res.ok:
            return _Reply(_t("special_folder_opened", lang, folder=folder),
                          "special_folder_open", action="special_folder_open")
        return _Reply(_t("error", lang, reason=res.message.rstrip(".") or "unknown error"),
                      "special_folder_open")
    if intent == "web_open":
        url = slots.get("url")
        if not url:
            # Model path: try the shared parser before giving up.
            parsed = router.parse_web_command(text)
            url = parsed.slots.get("url") if parsed else None
        if not url:
            # Web verb present but no site/query: keep a pending slot and ask.
            return _need(ctx, intent, "url", slots,
                         _t("ask_web_url", lang), lang)
        url = entities.normalize_url(url)
        res = system.web_open(url, ctx=c)
        if res.ok:
            return _Reply(_t("web_opened", lang, url=url), "web_open", action="web_open")
        return _Reply(_t("error", lang, reason=res.message.rstrip(".") or "unknown error"), "web_open")
    if intent in ("app_open", "app_close"):
        app = slots.get("app") or router.find_app(text) or (ctx.last_app if router.has_pronoun(text) else None)
        if not app:
            return _need(ctx, intent, "app", slots, _t("ask_app", lang), lang)
        ctx.last_app = app
        if intent == "app_open":
            res = apps.open_app(app, ctx=c)
            if res.ok:
                return _Reply(_t("app_opened", lang, app=app), intent, action="app_open")
            if res.error_code == E_BLOCKED:
                return _Reply(_t("app_refused", lang, app=app), intent, action="app_open")
            return _Reply(_t("error", lang, reason=app + ": " + res.message.rstrip(".") or "unknown error"),
                          intent, action="app_open")
        res = apps.close_app(app, ctx=c)
        if res.error_code == E_NEEDS_CONFIRM:
            return _confirm_reply(res, lang, ctx, lambda tok, a=app: apps.close_app(a, ctx=_ctx_for(text, intent, tok)), intent, app)
        if res.ok and (res.data or {}).get("waiting") and not res.data.get("closed"):
            return _Reply(_t("app_close_waiting", lang, app=app), intent, action="app_close")
        return _Reply(_t("app_closed", lang, app=app) if res.ok else (
            _t("app_refused", lang, app=app) if res.error_code == E_BLOCKED else _error_reply(res, lang)), intent, action="app_close")
    if intent == "office_create":
        kind = router.office_kind(text)
        name = router.find_file(text)
        if kind == "xlsx":
            if re.search(r"names?|naam|नाम", text, re.IGNORECASE) or not name:
                res = (office.names_example(router.find_count(text), ctx=c) if not name else
                       office.create_workbook(name, [[n] for n in office.INDIAN_NAMES[:router.find_count(text)]], ctx=c))
            else:
                res = office.create_workbook(name, [[]], ctx=c)
            if not res.ok:
                return _Reply(_error_reply(res, lang), intent, action="office_create")
            d = res.data
            return _Reply(_t("office_created", lang, name=d["path"].replace("\\", "/").split("/")[-1], rows=d["rows"], folder=d["folder"]),
                          intent, action="office_create")
        res = office.create_document(name or "document.docx", [router.find_content(text) or ""], ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="office_create")
        return _Reply(_t("doc_created", lang, name=res.data["path"].replace("\\", "/").split("/")[-1], folder=res.data["folder"]),
                      intent, action="office_create")
    if intent == "file_question":
        return _file_question_reply(text, slots, ctx, lang, c)
    if intent in ("file_create", "file_read", "file_update", "file_delete", "file_search"):
        return _file_intent(intent, text, slots, ctx, lang, c)
    if intent in COWORK_INTENTS:
        return _cowork_reply(intent, text, slots, ctx, lang, c)
    if intent in ("source_list", "source_summary", "source_delete"):
        return _sources_reply(intent, text, slots, ctx, lang, c)
    if intent == "doc_question":
        res = answerer.answer(text)
        if res.data.get("found"):
            return _Reply(res.data["answer"], intent, action="doc_answer", sources=res.data["sources"])
        # No indexed documents or below the retrieval threshold -> knowledge answerer.
        return _llm_answer(text, convo_id, lang, "knowledge_question")
    if intent == "knowledge_question":
        return _llm_answer(text, convo_id, lang, intent)
    if intent == "out_of_scope":
        if llm.available() and not _UNSUPPORTED_ACTION.search(text):
            return _llm_answer(text, convo_id, lang, "knowledge_question")
        return _Reply(_cannot_do_yet(lang), "out_of_scope")
    return _Reply(_cannot_do_yet(lang), "unknown")


# Words that only frame a question about a file ("can you know X.docx file"); what is left is the real question.
_FILE_Q_FRAME = re.compile(r"\b(?:please|can|could|do|did|will|would|you|know|understand|have|any|idea|knowledge|info\w*|about|of|on|"
                           r"what|does|is|the|my|this|file|document|doc|say|says|contain|tell|me|mention|cover|talk|explain|in|"
                           r"ke|baare|mein|me|vishe|kya|shu|kuch|kai)\b|के\s+बारे\s+में|વિશે|क्या|શું|[?.!,]", re.IGNORECASE)


def _file_question_reply(text: str, slots: dict, ctx: context.Context, lang: str, c: dict) -> _Reply:
    """A question about a named document in the work folder: add it to the active notebook (once), then answer from
    it with citations. Nothing is changed on disk."""
    from adhyaksh.rag import loader
    intent = "file_question"
    name = slots.get("file") or router.find_file(text) or ""
    found = files.search(name, ctx=c)
    matches = [m for m in (found.data or {}).get("matches", []) if Path(m).name.casefold() == name.casefold()] if found.ok else []
    if not matches:
        return _Reply(f"I could not find a file named {name} in your work folder.", intent, action="file_question")
    path = matches[0]
    ctx.last_file = path
    if sources.active_id() not in {n["id"] for n in sources.list_notebooks()}:
        sources.create_notebook("General")
    notebook = sources.active()
    note = ""
    source = sources.find_source(name)
    if source is None or source["filename"].casefold() != name.casefold():
        res = loader.ingest(path, notebook_id=notebook["id"])
        if not res.ok:
            return _Reply(f"I found {name} but could not read it: {res.message}", intent, action="file_question")
        note = f"Added {name} to the notebook {notebook['name']}.\n\n"
    ctx.has_sources = True
    rest = " ".join(_FILE_Q_FRAME.sub(" ", re.sub(re.escape(name), " ", text, flags=re.IGNORECASE)).split())
    if len(rest) >= 3:
        res = answerer.answer(f"{rest} ({name})", notebook_id=notebook["id"])
        if res.data.get("found"):
            return _Reply(note + res.data["answer"], intent, action="doc_answer", sources=res.data["sources"])
    res = sources.summarize(name, ctx=c)
    if not res.ok:
        return _Reply(note + _error_reply(res, lang), intent, action="file_question")
    summary = res.data["summaries"][0]
    cite = [{"n": 1, "file": summary["file"], "location": "whole document", "score": 1.0}]
    return _Reply(f"{note}{summary['file']} says:\n{summary['summary']} [1]\n\nSources:\n[1] {summary['file']}", intent,
                  action="doc_answer", sources=cite)


def _file_intent(intent: str, text: str, slots: dict, ctx: context.Context, lang: str, c: dict) -> _Reply:
    f = slots.get("file") or router.find_file(text)
    if not f and (slots.get("reference") or router.has_pronoun(text)) and ctx.last_file:
        f = ctx.last_file
    if intent == "file_search":
        q = f or " ".join(w for w in re.findall(r"[\w.]+", text) if len(w) > 3 and w.lower() not in
                          {"search", "find", "files", "file", "named", "where", "look", "this", "that"})
        if not q:
            return _need(ctx, intent, "file", slots, _t("ask_filename", lang), lang)
        res = files.search(q, ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent, action="file_search")
        m = res.data["matches"]
        return _Reply(_t("file_found", lang, count=len(m), items="\n".join(m)) if m else _t("file_none", lang, query=q),
                      intent, action="file_search")
    if not f:
        return _need(ctx, intent, "file", slots, _t("ask_filename", lang), lang)
    if intent == "file_create":
        if f and "." not in Path(f).name:
            f = f + ".txt"
        made = router.match_create_with_content(text)
        content = slots.get("content") or router.find_content(text) or (made.slots["content"] if made else "")
        res = files.create(f, content, ctx=c)
        if res.ok:
            ctx.last_file = res.data["path"]
        return _Reply(_t("file_created", lang, path=res.data["path"]) if res.ok else _error_reply(res, lang), intent, action="file_create")
    if intent == "file_read":
        res = files.read(f, ctx=c)
        if res.ok:
            ctx.last_file = res.data["path"]
        return _Reply(_t("file_read", lang, path=res.data["path"], content=res.data["content"] or "(empty)") if res.ok
                      else _error_reply(res, lang), intent, action="file_read")
    if intent == "file_update":
        content = slots.get("content") or router.find_content(text)
        if not content:
            return _need(ctx, intent, "content", {**slots, "file": f}, "What text should I write?", lang)
        mode = "overwrite" if re.search(r"overwrite|replace", text, re.IGNORECASE) else "append"
        res = files.update(f, content, mode, ctx=c)
        if res.error_code == E_NEEDS_CONFIRM:
            return _confirm_reply(res, lang, ctx, lambda tok: files.update(f, content, mode, ctx=_ctx_for(text, intent, tok)), intent, f)
        if res.ok:
            ctx.last_file = res.data["path"]
        return _Reply(_t("file_updated", lang, path=res.data["path"]) if res.ok else _error_reply(res, lang), intent, action="file_update")
    res = files.delete(f, ctx=c)  # file_delete
    if res.error_code == E_NEEDS_CONFIRM:
        shown = res.data["target"]
        return _confirm_reply(res, lang, ctx, lambda tok: files.delete(f, ctx=_ctx_for(text, intent, tok)), intent, shown)
    return _Reply(_t("file_deleted", lang, path=res.data["path"]) if res.ok else _error_reply(res, lang), intent, action="file_delete")


def _finish_confirmation(ctx: context.Context, accept: bool, lang: str) -> _Reply:
    p, ctx.pending_confirm = ctx.pending_confirm, None
    if not accept:
        policy.cancel_guarded(p["token"])
        return _Reply(_t("cancelled", lang), "confirmation", action="cancel")
    res = p["retry"](p["token"])
    if not res.ok:
        return _Reply(_error_reply(res, lang), "confirmation", action=p["action"])
    d = res.data or {}
    if p["action"] == "file_delete":
        ctx.last_file = None
        return _Reply(_t("file_deleted", lang, path=d.get("path", p["target"])), "confirmation", action=p["action"])
    if p["action"] == "radio_off":
        return _Reply(_t("radio_set", lang, radio=_RADIO_NAME.get(d.get("radio"), "The radio"), state="off"), "confirmation",
                      action=p["action"])
    if p["action"] == "power_off":
        return _Reply(_t(f"power_{d.get('op', 'shutdown')}", lang, seconds=d.get("delay_seconds", 0)), "confirmation",
                      action=p["action"])
    if p["action"] == "memory_delete":
        return _Reply(_t("memory_forgotten", lang, fact=d.get("fact", p["target"])), "confirmation", action=p["action"])
    if p["action"] == "process_kill":
        return _Reply(f"Ended {d.get('name', p['target'])} ({d.get('ended', 0)} process(es), about {d.get('freed_mb', 0)} MB freed).",
                      "confirmation", action=p["action"])
    if p["action"] == "reminder_cancel_all":
        return _Reply(f"Cancelled {d.get('cancelled', 0)} reminder(s).", "confirmation", action=p["action"])
    if p["action"] == "source_delete":
        return _Reply(f"Removed the source {d.get('file', p['target'])}.", "confirmation", action=p["action"])
    if p["action"] == "temp_clean":
        return _Reply(f"Cleaned {d.get('mb', 0)} MB of temp files. Skipped {d.get('skipped', 0)} files in use.",
                      "confirmation", action=p["action"])
    if p["action"] == "file_overwrite":
        return _Reply(_t("file_updated", lang, path=d.get("path", p["target"])), "confirmation", action=p["action"])
    return _Reply(_t("app_closed", lang, app=d.get("app", p["target"])), "confirmation", action=p["action"])


def confirm(conversation_id: int, accept: bool) -> Result:
    """Called by the UI confirmation card buttons."""
    ctx = context.get(conversation_id)
    if not ctx.pending_confirm and not ctx.pending_agent_confirm:
        r = _finish_replay(ctx, conversation_id, accept, "en")  # asked before a restart of the background engine
        if r is None:
            return Result.failure(E_BLOCKED, "There is nothing to confirm.")
        context.save_message(conversation_id, "assistant", r.text, r.intent, 1.0, 0.0)
        return Result.success({"reply": r.text, "intent": r.intent, "action": r.action, "confirmation": None})
    if ctx.pending_agent_confirm:
        r = _finish_agent_confirmation(ctx, accept, conversation_id, "en")
        context.save_message(conversation_id, "assistant", r.text, r.intent, 1.0, 0.0)
        return Result.success({"reply": r.text, "intent": r.intent, "action": r.action, "confirmation": None})
    r = _finish_confirmation(ctx, accept, "en")
    context.save_message(conversation_id, "assistant", r.text, r.intent, 1.0, 0.0)
    return Result.success({"reply": r.text, "intent": r.intent, "action": r.action, "confirmation": None})


def _process(text: str, ctx: context.Context, convo_id: int, lang: str, mode: str = "cowork") -> _Reply:
    """Route one message. When nothing answered it and the notebook had weak passages, add the closest three."""
    ctx.closest = None
    r = _route(text, ctx, convo_id, lang, mode)
    if ctx.closest and not r.sources and r.stream is None and _NOT_FOUND_REPLY.search(r.text or ""):
        r.text = r.text + "\n\n" + answerer.closest_text(ctx.closest)
        r.sources = [{k: c[k] for k in ("n", "file", "location", "score")} for c in ctx.closest]
    ctx.closest = None
    return r


def _route(text: str, ctx: context.Context, convo_id: int, lang: str, mode: str = "cowork") -> _Reply:
    low = text.strip().casefold().rstrip(".!")
    answer = speech.yes_no(text)  # True, False or None; accepts spoken forms in five language styles
    if ctx.pending_agent_confirm and answer is not None:
        return _finish_agent_confirmation(ctx, answer, convo_id, lang)
    if ctx.pending_confirm and answer is not None:
        return _finish_confirmation(ctx, answer, lang)
    if (ctx.pending_confirm or ctx.pending_agent_confirm) and len(text.split()) <= 2 and not router.understand(text):
        # A very short unclear reply ("hmm", "what?") while a confirmation is open: ask again, never guess.
        return _Reply("Please say yes to confirm or no to cancel.", "confirmation", action="clarify")
    if ctx.pending_name and answer is not None:
        name, ctx.pending_name = ctx.pending_name, None
        if answer:
            identity.save_name(name)
            return _Reply(_t("identity_saved", lang, name=name), "set_identity", action="profile")
        return _Reply(_t("cancelled", lang), "set_identity")
    if ctx.pending_agent_ask:
        # The agent asked a clarifying question: this message is the answer (unless the user drops the request).
        p, ctx.pending_agent_ask = ctx.pending_agent_ask, None
        if low in _DROP_REQUEST:
            agent_native.cancel_ask(p["token"])
            return _Reply(_t("cancelled", lang), "agent_ask", action="cancel")
        return _native_reply(agent_native.answer(p["token"], text), ctx, p["text"])
    # Explicit agent invocation: "agent: <request>"
    if low.startswith("agent:"):
        return _agent_dispatch(low[len("agent:"):].strip(), ctx, convo_id, lang)
    if ctx.pending_confirm:
        # A new request drops the open confirmation: cancel its token too, so a later "yes" can never revive it.
        policy.cancel_guarded(ctx.pending_confirm["token"])
        confirm_store.drop_replay(ctx.pending_confirm["token"])
    elif answer is not None and not ctx.pending_agent_confirm and not ctx.pending_agent_ask:
        r = _finish_replay(ctx, convo_id, answer, lang)  # "yes" to a confirmation asked before a restart
        if r is not None:
            return r
    ctx.pending_confirm = None
    ctx.pending_agent_confirm = None
    ctx.pending_name = None
    ctx.agent_steps = None
    p = None
    if ctx.pending_slot:
        p, ctx.pending_slot = ctx.pending_slot, None
        if low in NO or low in _DROP_REQUEST or answer is False and len(text.split()) <= 3:
            return _Reply(_t("cancelled", lang), p["intent"])
        if answer is True and len(text.split()) <= 3:
            # "yes" is not a name: ask the same question again.
            ctx.pending_slot = p
            return _Reply(p.get("question") or "Please give the name, or say cancel.", p["intent"], action="clarify")
        if p["need"] in ("file", "folder") and not _looks_like_name(text, p["need"]):
            # A full sentence is a new request, never the missing name: drop the question and handle it normally.
            p = None
    if ctx.pending_slot is None and p is not None:
        slots = dict(p["slots"])
        if p["need"] == "file":
            slots["file"] = router.find_file(text) or router.clean_slot_name(text)
        elif p["need"] == "app":
            slots["app"] = router.find_app(text) or text.strip()
        elif p["need"] == "folder":
            slots["folder"] = router.clean_slot_name(text)
        elif p["need"] == "url":
            slots["url"] = router.extract_web_url(text)
        elif p["need"] == "when":
            # "When should I remind you?" answered: combine the saved text with the time just given.
            return _dispatch("reminder_set", f"remind me to {p['slots'].get('text', 'Reminder')} {text}", {}, ctx, convo_id, lang, mode=mode)
        elif p["need"] == "target":
            slots["target"] = text.strip()
        elif p["need"] == "reminder":
            slots["query"] = text.strip()
        elif p["need"] == "source":
            slots["name"] = text.strip()
        else:
            slots["content"] = text.strip()
        return _dispatch(p["intent"], text, slots, ctx, convo_id, lang, mode=mode)
    if answer is not None and len(text.split()) <= 2 and router.understand(text) is None:
        # A bare "yes" or "no" with no question open: say so instead of guessing a command for it.
        return _Reply("There is nothing waiting for a yes or no right now. What would you like me to do?", "no_pending",
                      action="no_pending")
    negated = frames.negated_command(text)
    if negated is not None:
        # "don't open notepad", "chrome band mat karo": never executed, on any path (rules, classifier or model).
        return _negated_reply(negated, lang)
    if _STREAM.get() and llm.available() and _is_general_question(text) and router.understand(text) is None             and not router.split_steps(text):
        # The console can show a reply as it is written: a plain question (no command, no rule) is answered by a
        # streamed model reply, after the user's own memory and documents had their chance to answer it.
        hit = _context_answer(text, ctx, lang)
        return hit if hit is not None else _llm_answer(text, convo_id, lang, "knowledge_question")
    fq = router.match_file_question(text) or router.match_models_question(text)
    if fq is not None:
        # A question about a named document is answered from it, and a question about the models from the capability
        # text, on every path (before the agent and the notebook); neither is a file command.
        return _dispatch(fq.intent, text, fq.slots, ctx, convo_id, lang, mode=mode)
    if sources.count() > 0 and not _is_clear_action(text):
        # The active notebook has sources: anything that is not a clear command goes to it first. Only when nothing
        # relevant is found do the workspace file tools and then the general model get the message.
        hit = _context_answer(text, ctx, lang, force=True)
        if hit is not None:
            return hit
    local_first = config.get("routing") == "local_first"
    if agent_native.available() and not (local_first and _handled_locally(text)):
        fast = frames.command(text) if local_first else None
        if fast is not None:
            # A complete, unambiguous single command: run it here, without a model round trip (faster, works
            # offline, and nothing is sent to a cloud model).
            return _dispatch(fast.intent, text, fast.slots(), ctx, convo_id, lang, mode=mode)
        # A language model is usable: the tool-calling agent handles the request. Rules and the classifier
        # below are the offline fallback (also used when the model cannot be reached).
        r = _native_dispatch(text, ctx, convo_id, lang, mode)
        if r is not None:
            return r
    steps = router.split_steps(text)
    if steps:
        return _run_steps(steps, ctx, convo_id, lang, mode)
    rule = router.understand(text)
    if rule:
        intent, slots = _correct_file_folder(rule.intent, rule.slots, text)
        return _dispatch(intent, text, slots, ctx, convo_id, lang, mode=mode)
    hit = _context_answer(text, ctx, lang)
    if hit:
        return hit
    intent, conf, gap = registry.predict(text)
    cleaned = router.clean_command(text)
    if cleaned != text:
        c_intent, c_conf, c_gap = registry.predict(cleaned)
        if c_conf > conf:
            intent, conf, gap, text = c_intent, c_conf, c_gap, cleaned
    if intent == "unknown" and conf == 0.0 and not registry.available():
        return _Reply("No trained model is active. Run: python -m adhyaksh.nlu.train --all", "unknown", 0.0)
    threshold = config.get_float("confidence_threshold")
    if intent == "file_delete" and not router.has_delete_word(text):
        # Deleting needs an explicit delete word; a guess from the classifier is never enough.
        conf = 0.0
    if _general_override(text, intent):
        # Unsupported by the text: answer as a general question instead of running a tool intent.
        r = _dispatch("knowledge_question", text, {}, ctx, convo_id, lang, mode=mode)
        r.conf = conf
        return r
    agent_enabled = llm.available() and not llm.is_local()
    agree, note = factorized.cross_check(text, intent)
    if not agree:
        logging_setup.event("intent_conflict", intent=intent, note=note)
    if conf < threshold or gap < registry.MIN_GAP or not agree:
        # Low confidence or ambiguous (small gap between the top two intents): do not dispatch
        # to the nearest intent. A plain question goes to the general answerer; other requests use
        # the agent when enabled, else the knowledge answerer.
        if llm.available() and _is_general_question(text):
            r = _llm_answer(text, convo_id, lang, "knowledge_question")
            r.conf = conf
            return r
        if agent_enabled:
            return _agent_dispatch(text, ctx, convo_id, lang, mode)
        if llm.available() and not _UNSUPPORTED_ACTION.search(text):
            r = _llm_answer(text, convo_id, lang, "knowledge_question")
            r.conf = conf
            return r
        if _is_general_question(text):
            r = _llm_answer(text, convo_id, lang, "knowledge_question")
            r.conf = conf
            return r
        r = _Reply(_cannot_do_yet(lang), "unknown", conf, action="low_confidence")
        return r
    if _looks_multi_step(text) and agent_enabled:
        return _agent_dispatch(text, ctx, convo_id, lang, mode)
    # Model path: extract slots using the same extractors as the rule layer.
    intent, slots = _correct_file_folder(intent, _model_slots(intent, text), text)
    r = _dispatch(intent, text, slots, ctx, convo_id, lang, mode=mode)
    r.conf = conf
    return r


def _ingest_attachments(attachments: list[tuple[str, bytes]]) -> tuple[list[str], list[str], list[str]]:
    """Index attached files into the active notebook. Returns (ok lines, failure lines, indexed file names)."""
    from adhyaksh.rag import loader
    ok, bad, names = [], [], []
    for name, data in attachments:
        progress.working(f"Reading and indexing {name}")
        res = loader.ingest_bytes(name, data)
        if res.ok:
            ok.append(f"{res.data['filename']} ({res.data['chunks']} passages)")
            names.append(res.data["filename"])
        else:
            bad.append(f"{name}: {res.message.rstrip('.')}")
    return ok, bad, names


def _summary_text(data: dict) -> str:
    parts = [f"**{s['file']}**\n{s['summary']}" for s in data["summaries"]]
    return f"Summary of notebook {data['notebook']}:\n\n" + "\n\n".join(parts)


def _sources_reply(intent: str, text: str, slots: dict, ctx: context.Context, lang: str, c: dict) -> _Reply:
    """Notebook source commands: list, summarise, delete (delete needs confirmation)."""
    if intent == "source_list":
        res = sources.list_sources(ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent)
        items = res.data["sources"]
        if not items:
            return _Reply(f"Notebook {res.data['notebook']} has no sources yet. Attach a document with the paperclip.", intent, action="sources")
        lines = "\n".join(f"{i + 1}. {s['file']} ({s['passages']} passages)" for i, s in enumerate(items))
        return _Reply(f"Notebook {res.data['notebook']} has {len(items)} source(s):\n{lines}", intent, action="sources")
    if intent == "source_summary":
        res = sources.summarize(slots.get("name"), ctx=c)
        return _Reply(_summary_text(res.data) if res.ok else _error_reply(res, lang), intent, action="sources")
    name = slots.get("name") or router.find_file(text)
    if not name:
        return _need(ctx, intent, "source", slots, "Which source should I remove?", lang)
    res = sources.delete_source(name, ctx=c)
    if res.error_code == E_NEEDS_CONFIRM:
        r = _confirm_reply(res, lang, ctx, lambda tok: sources.delete_source(name, ctx=_ctx_for(text, intent, tok), token=tok),
                           intent, res.data["target"])
        r.text = f"Remove the source {res.data['target']} from this notebook? Confirm or cancel."
        return r
    return _Reply(f"Removed the source {res.data['file']}." if res.ok else _error_reply(res, lang), intent, action="sources")


def _attachment_reply(text: str, ok: list[str], bad: list[str], ctx: context.Context,
                      convo_id: int, lang: str, mode: str, names: list[str] | None = None) -> _Reply:
    note = ""
    if ok:
        note += "Indexed: " + ", ".join(ok) + ".\n"
    if bad:
        note += "Could not index: " + "; ".join(bad) + ".\n"
    if not text:
        ctx.has_sources = ctx.has_sources or bool(ok)
        return _Reply(note.strip() + (" Ask me anything about it." if ok else ""), "attachment", action="attach")
    if ok and router.is_summary_request(text):
        res = sources.summarize(names[0] if names and len(names) == 1 else None, ctx=_ctx_for(text, "source_summary"))
        if res.ok:
            return _Reply(note + "\n" + _summary_text(res.data), "source_summary", action="sources")
    if ok:
        ctx.has_sources = True
        res = answerer.answer(text)
        if res.data.get("found"):
            return _Reply(note + "\n" + res.data["answer"], "doc_question", action="doc_answer",
                          sources=res.data["sources"])
        if router.understand(text) is None:
            # A question about the attachment that the attachment does not answer: say so instead of guessing a command.
            return _Reply(note + "\nI could not find that in the attached file. Try different words, or ask for a summary.",
                          "doc_question", action="doc_answer")
    r = _process(text, ctx, convo_id, lang, mode=mode)
    r.text = note + ("\n" if note else "") + r.text
    return r


def handle_message(text: str, conversation_id: int, voice: bool = False, mode: str = "cowork",
                   attachments: list[tuple[str, bytes]] | None = None, stream: bool = False) -> Result:
    """Process one user message and return reply, intent, confidence, action, timing.

    attachments: optional (filename, bytes) pairs; they are indexed and used for document Q&A.
    stream: the caller can show a reply as it is written (the console). A general question then returns
    data["stream"], a generator of reply pieces, and data["reply"] is empty; the reply is saved when the stream
    ends. Everything else, and every caller that does not ask, gets the whole reply as before."""
    token = _STREAM.set(bool(stream))
    try:
        return _handle_message(text, conversation_id, voice, mode, attachments)
    finally:
        _STREAM.reset(token)


def _handle_message(text: str, conversation_id: int, voice: bool, mode: str,
                    attachments: list[tuple[str, bytes]] | None) -> Result:
    t0 = time.perf_counter()
    text = (text or "").strip()[:MAX_MESSAGE]
    attachments = attachments or []
    if not text and not attachments:
        return Result.failure(E_LOW_CONFIDENCE, "Empty message.")
    lang = detect_lang(text) if text else "en"
    images = [d for n, d in attachments if Path(n).suffix.lower() in IMAGE_EXT]
    attachments = [(n, d) for n, d in attachments if Path(n).suffix.lower() not in IMAGE_EXT]
    names = [n for n, _ in attachments] + [f"image {i + 1}" for i in range(len(images))]
    shown = text
    if names:
        shown = (text + "\n" if text else "") + f"[Attached: {', '.join(names)}]"
    context.save_message(conversation_id, "user", shown)
    ctx = context.get(conversation_id)
    ctx.images = images or None
    events.set_state("thinking")
    progress.stage(progress.UNDERSTANDING)  # always before any answer text
    try:
        if images and not attachments:
            r = _vision_reply(text, {}, ctx, _ctx_for(text, "vision_detect"))
        elif attachments:
            ok, bad, names = _ingest_attachments(attachments)
            r = _attachment_reply(text, ok, bad, ctx, conversation_id, lang, mode, names)
        else:
            r = _process(text, ctx, conversation_id, lang, mode=mode)
            if not r.intent.startswith("memory") and r.intent not in ("negated", "confirmation", "agent_confirm"):
                noticed = store.notice(text)  # only with the auto_memory setting on
                if noticed is not None and noticed.ok and not noticed.data.get("duplicate"):
                    logging_setup.event("memory_noticed", updated=bool(noticed.data.get("updated")))
    except Exception as exc:  # never raise to the UI for expected failures
        logging_setup.event("chat_error", logging.ERROR, exc_info=exc, lang=lang, mode=mode)
        r = _Reply(_t("error", lang, reason=f"internal error ({type(exc).__name__}); details are in the log on the Health page"),
                   "error", 0.0)
    finally:
        ctx.images = None
        events.set_state("idle")
    ms = (time.perf_counter() - t0) * 1000
    if r.stream is not None:
        result = {"reply": "", "stream": _finish_stream(r, conversation_id, lang, mode, voice, t0), "intent": r.intent,
                  "confidence": round(r.conf, 3), "action": r.action, "latency_ms": round(ms, 1), "confirmation": None,
                  "sources": [], "lang": lang, "voice": voice, "mode": mode}
        return Result.success(result)
    events.publish("reply", conversation_id=conversation_id, intent=r.intent, text=r.text[:600],
                   confirmation=bool(r.confirmation))
    logging_setup.event("chat_message", intent=r.intent, confidence=round(r.conf, 3), action=r.action or "",
                        lang=lang, mode=mode, voice=voice, ms=round(ms, 1))
    context.save_message(conversation_id, "assistant", r.text, r.intent, r.conf, ms)
    _name_conversation(conversation_id)
    progress.final(ok=r.intent != "error", text=r.text[:200])
    result = {"reply": r.text, "intent": r.intent, "confidence": round(r.conf, 3), "action": r.action,
              "latency_ms": round(ms, 1), "confirmation": r.confirmation, "sources": r.sources,
              "lang": lang, "voice": voice, "mode": mode}
    if r.suggest_mode is not None:
        result["suggest_mode"] = r.suggest_mode
    result.update(r.extra)
    return Result.success(result)


def _name_conversation(conversation_id: int) -> None:
    """After a reply: give a still-unnamed conversation its topic title (rules now, a tiny model call in the background)."""
    try:
        titles.auto_title(conversation_id)
    except Exception:
        logging_setup.event("title_failed", logging.WARNING)


def _finish_stream(r: _Reply, conversation_id: int, lang: str, mode: str, voice: bool, t0: float):
    """Pass the reply pieces through, then save the finished reply (guarded against claimed actions) and report it."""
    parts: list[str] = []
    try:
        for piece in r.stream:
            parts.append(piece)
            yield piece
    finally:
        text = "".join(parts).strip()
        guarded = agent_native.guard_claims(text, []) if text else _t("error", lang, reason="the language model gave no answer")
        if text and r.action == "llm" and r.question and guarded == text:
            llm_cache.put_answer(r.question, text)  # a real model answer (not the offline fallback) for next time
        if guarded != text:
            yield "\n\n" + guarded  # a plain chat model has no tools: correct any claim that it did something
        ms = (time.perf_counter() - t0) * 1000
        events.publish("reply", conversation_id=conversation_id, intent=r.intent, text=guarded[:600], confirmation=False)
        logging_setup.event("chat_message", intent=r.intent, confidence=round(r.conf, 3), action=r.action or "",
                            lang=lang, mode=mode, voice=voice, ms=round(ms, 1), streamed=True)
        context.save_message(conversation_id, "assistant", guarded, r.intent, r.conf, ms)
        _name_conversation(conversation_id)
        progress.final(ok=bool(text), text=guarded[:200])


# ---------------------------------------------------------------------------
# Cowork handlers (P4): processes, reminders, clipboard, multi-step requests
# ---------------------------------------------------------------------------

def _cowork_reply(intent: str, text: str, slots: dict, ctx: context.Context, lang: str, c: dict) -> _Reply:
    if intent == "process_list":
        res = processes.list_processes(slots.get("top", 10), slots.get("sort", "memory"), ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent)
        rows = res.data["processes"]
        key = "CPU" if res.data["sort"] == "cpu" else "memory"
        lines = "\n".join(f"{i + 1}. {r['name']}: {r['ram_mb']:.0f} MB, CPU {r['cpu_percent']:.0f}%"
                          + (f" ({r['count']} processes)" if r["count"] > 1 else "") for i, r in enumerate(rows))
        return _Reply(f"Top programs by {key} ({res.data['total']} running):\n{lines}\n"
                      "To end one, say for example: end task <name>.", intent, action="process_list")
    if intent == "process_kill":
        target = entities.clean_process_target(slots.get("target") or "")
        if not target:
            return _need(ctx, intent, "target", slots, "Which program should I end?", lang)
        res = processes.kill_process(target, ctx=c)
        if res.error_code == E_NEEDS_CONFIRM:
            r = _confirm_reply(res, lang, ctx, lambda tok: processes.kill_process(target, ctx=_ctx_for(text, intent, tok), token=tok),
                               intent, res.data["target"])
            r.text = f"End {res.data['target']}? Unsaved work in it will be lost. Confirm or cancel."
            return r
        if res.ok:
            return _Reply(f"Ended {res.data['name']}.", intent, action="process_kill")
        return _Reply(res.message, intent, action="process_kill")
    if intent == "reminder_set":
        res = reminders.add_natural(text, ctx=c)
        if not res.ok and res.data and res.data.get("need") == "when":
            return _need(ctx, intent, "when", {"text": res.data["text"]}, "When should I remind you?", lang)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent)
        return _Reply(f"Reminder set: {res.data['text']}, {res.data['when']}. I will remind you while ADHYAKSH is open.",
                      intent, action="reminder_set")
    if intent == "reminder_list":
        res = reminders.list_pending(ctx=c)
        items = res.data["reminders"] if res.ok else []
        if not items:
            return _Reply("You have no pending reminders.", intent, action="reminder_list")
        return _Reply("Your reminders:\n" + "\n".join(f"{i + 1}. {r['text']}, {r['when']}" for i, r in enumerate(items)),
                      intent, action="reminder_list")
    if intent == "reminder_cancel":
        if slots.get("all"):
            res = reminders.cancel(all_pending=True, ctx=c)
            if res.error_code == E_NEEDS_CONFIRM:
                r = _confirm_reply(res, lang, ctx, lambda tok: reminders.cancel(all_pending=True, ctx=_ctx_for(text, intent, tok), token=tok),
                                   intent, res.data["target"])
                r.text = f"Cancel all {res.data['target']}? Confirm or cancel."
                return r
            return _Reply(res.message if not res.ok else f"Cancelled {res.data['cancelled']} reminder(s).", intent, action="reminder_cancel")
        query = slots.get("query", "")
        if not query:
            pending = reminders.list_pending(ctx=c).data["reminders"]
            if len(pending) == 1:
                query = str(pending[0]["id"])
            elif not pending:
                return _Reply("You have no pending reminders.", intent)
            else:
                return _need(ctx, intent, "reminder", slots, "Which reminder should I cancel? Say a word from it.", lang)
        res = reminders.cancel(query, ctx=c)
        return _Reply(f"Cancelled the reminder: {res.data['text']}." if res.ok else res.message, intent, action="reminder_cancel")
    if intent == "clipboard_read":
        res = clipboard.read(ctx=c)
        if not res.ok:
            return _Reply(_error_reply(res, lang), intent)
        if res.data["empty"]:
            return _Reply("The clipboard has no text.", intent, action="clipboard_read")
        shown = res.data["text"][:600] + (" ..." if len(res.data["text"]) > 600 else "")
        return _Reply("Your clipboard has:\n" + shown, intent, action="clipboard_read")
    # clipboard_write
    value = slots.get("text") or router.find_content(text) or ""
    if not value:
        return _need(ctx, intent, "content", slots, "What should I copy to the clipboard?", lang)
    res = clipboard.write(value, ctx=c)
    return _Reply(f"Copied to the clipboard: {value[:200]}" if res.ok else _error_reply(res, lang), intent, action="clipboard_write")


def _run_steps(steps: list, ctx: context.Context, convo_id: int, lang: str, mode: str) -> _Reply:
    """Run each step in order through the normal handlers (each goes through the safety gateway). Stops at a step
    that needs a confirmation, an answer, or Cowork mode, and says which steps were not done."""
    lines, confirmation = [], None
    for i, (part, rule) in enumerate(steps):
        intent, slots = _correct_file_folder(rule.intent, rule.slots, part)
        r = _dispatch(intent, part, slots, ctx, convo_id, lang, mode=mode)
        lines.append(f"{i + 1}. {r.text}")
        if r.confirmation or r.action in ("clarify", "needs_cowork"):
            confirmation = r.confirmation
            rest = [p for p, _ in steps[i + 1:]]
            if rest:
                lines.append("Not done yet (ask again after this): " + "; ".join(rest) + ".")
            break
    return _Reply("\n".join(lines), "multi_step", action="multi_step", confirmation=confirmation)
