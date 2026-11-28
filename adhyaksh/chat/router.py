"""Rule layer (greetings, safe math, identity, simple references) and slot extraction."""
from __future__ import annotations

import ast
import operator
import re
import urllib.parse
from dataclasses import dataclass, field

from adhyaksh.chat import identity, numwords
from adhyaksh.memory import facts as mem_facts
from adhyaksh.nlu import entities, frames
from adhyaksh.tools import apps

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Mod: operator.mod, ast.Pow: operator.pow, ast.FloorDiv: operator.floordiv}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def safe_eval(expr: str) -> float:
    """Evaluate plain arithmetic through the ast module. Raises ValueError for anything else."""
    def walk(n):
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = walk(n.left), walk(n.right)
            if isinstance(n.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
                raise ValueError("exponent too large")
            return _OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and type(n.op) in _UNARY:
            return _UNARY[type(n.op)](walk(n.operand))
        raise ValueError("unsupported expression")
    if len(expr) > 100:
        raise ValueError("expression too long")
    try:
        return walk(ast.parse(expr.strip(), mode="eval"))
    except (SyntaxError, ZeroDivisionError, OverflowError) as exc:
        raise ValueError(str(exc)) from exc


def _extract_math(text: str):
    """Find an arithmetic expression anywhere in the text (not just at the start/end)."""
    for m in re.finditer(r"[\d][\d\s.+\-*/()%^xX×÷]*[\d]|[\d]", text):
        raw = m.group(0).strip()
        expr = raw.replace("×", "*").replace("÷", "/").replace("^", "**")
        expr = re.sub(r"(?<=[\d)\s])[xX](?=[\d(\s])", "*", expr)
        if not re.search(r"\d", expr) or not re.search(r"[+\-*/%^]", expr.lstrip("-")):
            continue
        try:
            value = safe_eval(expr)
            return raw, round(value, 6)
        except ValueError:
            continue
    return None


_WORD_OP_MAP = (
    ("divided by", "/"), ("power", "**"), ("into", "*"), ("times", "*"),
    ("multiplied by", "*"), ("multiplied into", "*"), ("minus", "-"),
    ("plus", "+"), ("gunaa", "*"), ("guna", "*"), ("bhaag", "/"), ("bhag", "/"), ("jama", "+"), ("ghata", "-"),
    ("का गुणा", "*"), ("घात", "**"), ("गुणा", "*"), ("गुना", "*"),
    ("भाग", "/"), ("माइनस", "-"), ("प्लस", "+"), ("ઘાત", "**"),
    ("ગુણાકાર", "*"), ("ગુણા", "*"), ("ભાગ", "/"), ("માઇનસ", "-"), ("પ્લસ", "+"),
)


def _word_math(text: str):
    """Evaluate word-based arithmetic like '5 plus 7', '6 into 7', '2 power 3'."""
    s = numwords.normalize(text).casefold()  # "twenty five plus paanch" -> "25 plus 5"
    for word, sym in _WORD_OP_MAP:
        s = s.replace(word, sym)
    s = re.sub(r"[^0-9.\+\-\*/\(\)\^ ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    expr = s.replace("^", "**")
    expr = re.sub(r"(?<=[\d)\s])x(?=[\d(\s])", "*", expr)
    if not re.search(r"\d", expr) or not re.search(r"[+\-*/\*\^]", expr.lstrip("-")):
        return None
    try:
        value = safe_eval(expr)
        return expr, round(value, 6)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Web command parsing (shared by the rule path and the model path)
# ---------------------------------------------------------------------------

_WEB_SITES = {
    "github": "github.com",
    "youtube": "youtube.com",
    "gmail": "gmail.com",
    "google": "google.com",
    "linkedin": "linkedin.com",
    "instagram": "instagram.com",
    "facebook": "facebook.com",
    "x": "x.com",
    "twitter": "x.com",
    "whatsapp web": "web.whatsapp.com",
    "maps": "maps.google.com",
}

# Application names that, when used as a standalone "open <name>", should route
# to the app launcher rather than being treated as a website.
_WEB_APPS = {
    "notepad", "calculator", "paint", "excel", "word", "chrome", "edge",
    "brave", "vs code", "vscode", "whatsapp", "spotify", "snipping tool",
    "file explorer", "file manager",
}

# Known file extensions: a token with one of these is a file, never a site.
_FILE_EXTENSIONS = ("txt", "pdf", "docx", "doc", "xlsx", "xls", "csv", "pptx",
                    "png", "jpg", "jpeg", "py", "md", "zip", "json")

# Filler words removed only as whole words at the START of the text.
_LEADING_FILLERS = ("please", "pls", "plz", "can you", "chrome mein", "in chrome")

# Trailing request verbs removed only at the END of the text (longest first).
_TRAILING_VERBS = (
    "khol dena", "kholi do", "kholi de", "khol de", "khar do", "kholo ne", "khol do", "kholo",
    "ખોલો ને", "ખોલો", "karo", "do", "ne",
)

# Search-engine prefixes stripped from the start of a query.
_SEARCH_PREFIXES = ("google par", "par", "on google")

# Markers that make a search request a local file search.
_LOCAL_SEARCH_MARKERS = ("my", "files", "file", "folder", "folders", "drive",
                         "document", "documents")


def _has_file_extension(text: str) -> bool:
    """True if text contains a token with a known file extension."""
    low = text.casefold()
    for ext in _FILE_EXTENSIONS:
        if re.search(rf"\b[\w-]+\.{re.escape(ext)}\b", low):
            return True
    return False


def _normalize_text(text: str) -> str:
    """Normalize text once before routing, for typed and voice input alike.

    Trim, collapse whitespace, strip trailing punctuation, and convert spoken
    ``dot`` forms (``dot com``, ``dot in``, ``dot org``) to ``.``.
    """
    t = " ".join(text.split())
    t = t.strip().rstrip(".!?।")
    t = re.sub(r"\s*dot\s+(com|in|org)\b", r".\1", t, flags=re.IGNORECASE)
    return t


def _strip_leading_fillers(text: str) -> str:
    """Remove leading filler words/phrases (whole words at the start only)."""
    for filler in _LEADING_FILLERS:
        text = re.sub(rf"^{re.escape(filler)}\s+", "", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def _strip_trailing_verbs(text: str) -> str:
    """Remove trailing request verbs (e.g. ``karo``, ``kholo``) at the end."""
    for verb in _TRAILING_VERBS:
        text = re.sub(rf"\s+{re.escape(verb)}\s*$", "", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def _strip_search_prefix(query: str) -> str:
    """Strip search-engine prefixes (``google par``, ``par``) from a query."""
    for prefix in _SEARCH_PREFIXES:
        query = re.sub(rf"^{re.escape(prefix)}\s+", "", query, flags=re.IGNORECASE)
    return " ".join(query.split())


def _is_local_search(query: str) -> bool:
    """True if a search request refers to local files/folders rather than Google."""
    low = query.casefold()
    for marker in _LOCAL_SEARCH_MARKERS:
        if re.search(rf"\b{re.escape(marker)}\b", low):
            return True
    return _has_file_extension(query)


def _normalize_site(site: str) -> str | None:
    """Normalize a spoken/typed site name to a URL.

    Known sites are mapped; anything already containing a dot is passed through
    (with an ``https://`` scheme added when missing).
    """
    s = " ".join(site.split())
    s = re.sub(r"\s*dot\s+(com|in|org)\b", r".\1", s, flags=re.IGNORECASE)
    key = s.casefold()
    base = re.sub(r"\.(com|in|org|co\.in)$", "", key, flags=re.IGNORECASE)
    if key in _WEB_SITES:
        return _WEB_SITES[key]
    if base in _WEB_SITES:
        return _WEB_SITES[base]
    if "." in s:
        return s if s.startswith(("http://", "https://")) else "https://" + s
    return None


def parse_web_command(text: str):
    """Parse a web command into a :class:`Rule` with intent ``web_open`` or
    ``file_search``.

    This is the ONE function used by both the rule path and the model path.
    When a web verb is present but no URL/site/query can be extracted, it
    returns ``Rule("web_open", {})`` so the engine can ask a clarifying
    question and keep a pending slot. Returns ``None`` when the text is not a
    web command (for example a file name with an extension).
    """
    t = _normalize_text(text)
    # strip leading fillers ("please search...", "can you open...", "chrome mein open...")
    t = _strip_leading_fillers(t)
    low = t.casefold()

    # "new tab" alone -> default browser at google.
    if re.fullmatch(r"(?:in\s+chrome\s+)?(?:open|go\s+to)?\s*(?:a\s+)?new\s+tab[.!?।]*",
                    t, re.IGNORECASE):
        return Rule("web_open", {"url": "https://www.google.com"})

    # "search google for X (in a new tab)"
    m = re.match(
        r"search\s+google\s+for\s+(?P<query>.+?)(?:\s+in\s+a\s+new\s+tab)?[.!?।]*$",
        t, re.IGNORECASE)
    if m:
        query = " ".join(m.group("query").split())
        query = _strip_trailing_verbs(query)
        query = _strip_search_prefix(query)
        if query:
            return Rule("web_open", {
                "url": "https://www.google.com/search?q=" + urllib.parse.quote_plus(query)})
        return Rule("web_open", {})

    # search (for) X (on google) (in a new tab) -> Google search, unless it
    # mentions files/folders/drive/my or has a file extension (local search).
    m = re.match(
        r"(?:search\s+karo|search(?:\s+for)?|શોધો|शोधो|खोजो)\s+(?P<query>.+?)"
        r"(?:\s+in\s+a\s+new\s+tab)?[.!?।]*$",
        t, re.IGNORECASE)
    if m:
        query = _strip_trailing_verbs(m.group("query"))
        query = _strip_leading_fillers(query)
        query = _strip_search_prefix(query)
        if _is_local_search(query):
            return Rule("file_search", {"query": query})
        if query:
            return Rule("web_open", {
                "url": "https://www.google.com/search?q=" + urllib.parse.quote_plus(query)})
        return Rule("web_open", {})

    # trailing search verb (hinglish): "python search karo", "google par python search karo"
    m = re.match(r"(?P<query>.+?)\s+search\s+karo[.!?।]*$", t, re.IGNORECASE)
    if m:
        query = _strip_trailing_verbs(m.group("query"))
        query = _strip_search_prefix(query)
        if _is_local_search(query):
            return Rule("file_search", {"query": query})
        if query:
            return Rule("web_open", {
                "url": "https://www.google.com/search?q=" + urllib.parse.quote_plus(query)})
        return Rule("web_open", {})

    # open/go to <site> (optional trailing verb: "youtube khol do")
    m = re.match(
        r"(?:open|go\s+to|खोलो\s+ने|खोलो|ખોલો\s+ને|ખોલો)\s+(?P<rest>.+?)"
        r"(?:\s+in\s+a\s+new\s+tab)?[.!?।]*$", t, re.IGNORECASE)
    if m:
        site = re.sub(r"\s+(?:site|website|web\s*page|page|wala|wali)$", "", _strip_trailing_verbs(m.group("rest")),
                      flags=re.IGNORECASE)
        if _has_file_extension(site):
            # A token with a file extension is a file, never a website.
            return None
        site_url = _normalize_site(site)
        if site_url and site_url.casefold() not in _WEB_APPS:
            return Rule("web_open", {"url": site_url})
        # A known application name: defer to the app rule.
        return None

    # <site> <trailing verb> (hinglish/gujlish word order): "youtube kholo",
    # "gmail ખોલો". Only treat as a site if it resolves to a known site or
    # contains a dot, so we never hijack a plain search query.
    m = re.match(
        r"(?P<site>.+?)\s+(?:khol dena|kholi do|kholi de|khol de|khar do|khol do|kholo ne|kholo|ખોલો ને|ખોલો)"
        r"[.!?।]*$", t, re.IGNORECASE)
    if m:
        site_url = _normalize_site(m.group("site"))
        if site_url and site_url.casefold() not in _WEB_APPS:
            return Rule("web_open", {"url": site_url})
        return None

    # Bare web verb with no site/query -> clarifying question.
    if re.match(r"^(open|go\s+to|search|खोलो|खोलो\s+ने|શોધો|खोजो)\s*$", low):
        return Rule("web_open", {})

    return None


def extract_web_url(text: str) -> str | None:
    """Resolve a web URL from arbitrary user text (bare site, search, or command)."""
    rule = parse_web_command(text)
    if rule:
        return rule.slots.get("url")
    site = _normalize_site(text)
    if site:
        return site
    query = " ".join(text.split())
    if query:
        return "https://www.google.com/search?q=" + urllib.parse.quote_plus(query)
    return None


@dataclass
class Rule:
    intent: str
    slots: dict = field(default_factory=dict)


_GREET = re.compile(r"^(hello|hi|hey|namaste|namaskar|good (morning|afternoon|evening)|नमस्ते|नमस्कार|हेलो|हाय|"
                    r"નમસ્તે|કેમ છો|હેલો|kem cho|kem chho|hello assistant)[\s.!]*$", re.IGNORECASE)
_GET_ID = re.compile(r"^(what is my name|who am i|tell me my name|do you know my name|mera naam kya hai|"
                     r"maru naam shu che|मेरा नाम क्या है|મારું નામ શું છે)[\s?.!]*$", re.IGNORECASE)
_MATH = re.compile(r"^\s*(?:what is|what's|calculate|compute|solve)?\s*([\d\s.+\-*/()%^xX×÷]+?)\s*[=?]*\s*$", re.IGNORECASE)
_BOT_ID = re.compile(r"^(?:what is|what's)\s+(?:your\s+)?name[\s?.!]*$|^who\s+are\s+you[\s?.!]*$|^who\s+are\s+u[\s?.!]*$", re.IGNORECASE)
_TIME_DATE = re.compile(r"^(?:what is|what's|tell me|show me|please)?\s*(?:the\s+)?"
                        r"(?P<kind>today'?s?\s*date|current\s*time|the\s*time|the\s*date|time|date)"
                        r"[\s?.!]*$", re.IGNORECASE)
_FILE_CREATE_NAMED = re.compile(
    r"(?:create|make|new)\s+(?:one\s+)?(?:a\s+)?(?:\w*\s+)*file\s+(?:name|named|called)(?:\s+(?:called|named))?\s+(.+?)[\s?.!]*$",
    re.IGNORECASE)
_FOLDER_CREATE = re.compile(
    r"^(?:create|make|new)\s+(?:one\s+)?(?:a\s+)?(?:new\s+)?(?:folder|directory|dir)\s+(?:called|named)\s+(.+?)[\s?.!]*$"
    r"|^(?:folder|directory|dir)\s+(?:बनाओ|बनावो|banaen|बनवा)[\s?.!]*$", re.IGNORECASE)
_SCREENSHOT = re.compile(r"^(?:take|capture)\s+(?:a\s+)?screenshot[\s?.!]*$", re.IGNORECASE)
_SPECIAL_FOLDER = re.compile(
    r"^(?:open)\s+(recycle\s*bin|recyclebin|downloads|documents|desktop|file\s*manager|file\s*explorer|explorer)[\s?.!]*$",
    re.IGNORECASE)
_SMALLTALK = re.compile(
    r"^(thanks|thank you|thanks a lot|bye|goodbye|see you|how are you|how are you doing|"
    r"धन्यवाद|शुक्रिया|अलविदा|ठीक है|कैसा हो|कैसे हो|"
    r"આભાર|અલવિદા|સારાં|કેમ છો)[\s?.!]*$", re.IGNORECASE)
_REF = re.compile(r"^(delete|remove|erase|read|open|show)\s+(it|that|this)(\s+file)?[\s.!]*$", re.IGNORECASE)
_REF_INTENT = {"delete": "file_delete", "remove": "file_delete", "erase": "file_delete", "read": "file_read",
               "open": "file_read", "show": "file_read"}
FILE_RE = re.compile(r"((?:[A-Za-z]:)?[\w\-./\\\u0900-\u097F\u0A80-\u0AFF]*[\w\-\u0900-\u097F\u0A80-\u0AFF]\.[A-Za-z0-9]{1,5})(?![\w])")
_PRONOUN = re.compile(r"\b(it|that|this|isko|ise|use|eno|aene)\b", re.IGNORECASE)


def match_rules(text: str) -> Rule | None:
    t = text.strip()
    if _GREET.match(t):
        return Rule("greet")
    if _GET_ID.match(t):
        return Rule("get_identity")
    if _BOT_ID.match(t):
        return Rule("bot_identity")
    m = _TIME_DATE.match(t)
    if m:
        kind = "time" if "time" in m.group("kind") else "date"
        return Rule("time_date", {"kind": kind})
    m = _MATH.match(t)
    if m and re.search(r"\d", m.group(1)) and re.search(r"[+\-*/%^xX×÷]", m.group(1).strip().lstrip("-")):
        expr = m.group(1).replace("×", "*").replace("÷", "/").replace("^", "**")
        expr = re.sub(r"(?<=[\d)\s])[xX](?=[\d(\s])", "*", expr)
        try:
            value = safe_eval(expr)
            return Rule("math", {"expr": m.group(1).strip(), "value": round(value, 6)})
        except ValueError:
            pass
    found = _extract_math(t)
    if found:
        expr, value = found
        return Rule("math", {"expr": expr, "value": value})
    found = _word_math(t)
    if found:
        expr, value = found
        return Rule("math", {"expr": expr, "value": value})
    m = _FILE_CREATE_NAMED.search(t)
    if m:
        return Rule("file_create", {"file": m.group(1).strip()})
    m = _FOLDER_CREATE.match(t)
    if m:
        name = m.group(1)
        if name:
            return Rule("folder_create", {"folder": name.strip()})
        return Rule("folder_create", {})
    m = _SCREENSHOT.match(t)
    if m:
        return Rule("screenshot")
    rule = parse_web_command(t)
    if rule:
        return rule
    m = _SPECIAL_FOLDER.match(t)
    if m:
        return Rule("special_folder_open", {"folder": m.group(1)})
    m = re.search(r"\bopen\s+([\w][\w\s]*?)[\s?.!]*$", t, re.IGNORECASE)
    if m:
        app = find_app(t)
        if app:
            return Rule("app_open", {"app": app})
    m = _SMALLTALK.match(t)
    if m:
        kind = m.group(1).casefold()
        if kind in ("thanks", "thank you", "thanks a lot", "धन्यवाद", "शुक्रिया", "આભાર"):
            return Rule("smalltalk", {"kind": "thanks"})
        if kind in ("bye", "goodbye", "see you", "अलविदा", "અલવિદા"):
            return Rule("smalltalk", {"kind": "bye"})
        return Rule("smalltalk", {"kind": "how_are_you"})
    name, conf = identity.extract_name(t)
    if name:
        return Rule("set_identity", {"name": name, "conf": conf})
    m = _REF.match(t)
    if m:
        return Rule(_REF_INTENT[m.group(1).lower()], {"reference": True})
    return None


def find_file(text: str) -> str | None:
    """A file name with an extension (quoted, 'called X.ext' with spaces, or the first path-like token)."""
    return entities.find_file(text)


def find_app(text: str) -> str | None:
    """The canonical allow-list key of the app named in the text (all scripts, speech slips included)."""
    return entities.find_app(text)


_SPECIAL_NAMES = ["recycle bin", "recyclebin", "downloads", "documents", "desktop",
                  "file manager", "file explorer", "explorer"]


def find_special_folder(text: str) -> str | None:
    """Return a known Windows special folder named in the text, else None."""
    low = text.casefold()
    for name in _SPECIAL_NAMES:
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", low):
            return name
    return None


_FOLDER_NAMED = re.compile(r"(?:called|named|कहो|કહો|jiska\s+naam|jiska\s+nam|jenu\s+naam|naam\s+se|naam\s+ka|naam\s+ni)"
                           r"\s+(.+?)(?:\s+(?:ho|hai|rakho|rakhna|che|rakhjo))?[\s?.!]*$", re.IGNORECASE)


def find_folder_name(text: str) -> str | None:
    """Return the folder name after 'called'/'named', else None."""
    m = _FOLDER_NAMED.search(text)
    return m.group(1).strip() if m else None


def extract_file_name(text: str) -> str | None:
    """Filename slot: token after name/named/called, or a token with an extension.

    Filler words (make, one, a, file, text, name, named, called) are never
    taken as the name.
    """
    m = _FILE_CREATE_NAMED.search(text)
    if m:
        return m.group(1).strip()
    f = find_file(text)
    return f


def extract_folder_name(text: str) -> str | None:
    """Folder slot: token after folder...called/named, else None."""
    m = _FOLDER_CREATE.match(text)
    if m:
        name = m.group(1)
        if name:
            return name.strip()
        return None
    return find_folder_name(text)


def _web_url(text: str) -> str | None:
    """Resolve a web_open URL from the user text (delegates to parse_web_command)."""
    rule = parse_web_command(text)
    if rule:
        return rule.slots.get("url")
    return None


def extract_url(text: str) -> str | None:
    """URL slot for web_open (delegates to parse_web_command)."""
    return _web_url(text)


_CONTENT = re.compile(r"(?:with(?: the)? (?:content|text)|saying|that says|:)\s*(.+)$", re.IGNORECASE | re.DOTALL)
_QUOTED = re.compile(r"[\"“]([^\"”]+)[\"”]")


def find_content(text: str) -> str | None:
    q = _QUOTED.search(text)
    if q:
        return q.group(1).strip()
    m = _CONTENT.search(text)
    return m.group(1).strip() if m else None


def office_kind(text: str) -> str:
    low = text.casefold()
    if re.search(r"excel|xlsx|sheet|spreadsheet|एक्सेल|સ્પ્રેડશીટ|એક્સેલ|स्प्रेडशीट", low):
        return "xlsx"
    return "docx"


def find_count(text: str, default: int = 5) -> int:
    m = re.search(r"(\d+)\s*(?:indian\s*)?(?:names?|naam|rows?|पंक्तियों|नाम)", text, re.IGNORECASE)
    return int(m.group(1)) if m else default


def has_pronoun(text: str) -> bool:
    return bool(_PRONOUN.search(text))


# ---------------------------------------------------------------------------
# Command understanding: politeness stripping, synonym and typo tolerant rules.
# Used only after match_rules() found nothing, so earlier behaviour is unchanged.
# ---------------------------------------------------------------------------

_LEAD_NOISE = re.compile(
    r"^(?:(?:hey|hi|hello|ok|okay|yo|oye|arre|are|so|well|listen|suno|sambhdo)[\s,]+)?"
    r"(?:(?:adhyaksh|assistant|jarvis)[\s,]+)?"
    r"(?:(?:please|pls|plz|kindly|zara|jara|can you|could you|would you|will you|can u|i want you to|"
    r"i want to|i need to|i would like to|i'd like to|let's|lets|go ahead and|just|mujhe|mane|"
    r"कृपया|ज़रा|जरा|सुनो|કૃપા કરીને|જરા|સાંભળો)[\s,]+)+", re.IGNORECASE)
_TAIL_NOISE = re.compile(
    r"(?:[\s,]+(?:please|pls|plz|now|jaldi|abhi|atyare|yaar|bhai|dost|for me|right now|thanks|thank you|"
    r"जल्दी|अभी|कृपया|જલ્દી|હમણાં|કૃપા કરીને))+[\s.!?।]*$", re.IGNORECASE)


def clean_command(text: str) -> str:
    """Drop greetings, politeness and filler around a command ('hey assistant, can you open notepad please')."""
    t = " ".join(text.split())
    t = _LEAD_NOISE.sub("", t)
    t = _TAIL_NOISE.sub("", t)
    return t.strip() or text.strip()


def find_app_fuzzy(text: str) -> str | None:
    """Like find_app, but tolerates typos ('notpad', 'calculater', 'crome')."""
    return entities.find_app(text, fuzzy=True)


_OPEN_V = (r"(?:open|launch|start|run|fire\s+up|boot\s+up|bring\s+up|khol(?:o|\s+do)?|chalu\s+karo|"
           r"shuru\s+karo|खोलो|चालू\s+करो|शुरू\s+करो|ખોલો|ચાલુ\s+કરો|શરૂ\s+કરો)")
_CLOSE_V = (r"(?:close|quit|exit|kill|terminate|stop|shut\s*down|band\s+karo|bandh\s+karo|"
            r"बंद\s+करो|બંધ\s+કરો)")
_DONE_WITH = re.compile(r"^(?:i\s*(?:am|'m)\s+)?(?:done|finished|through)\s+with\s+(?:the\s+|my\s+)?(?P<rest>.+?)[\s,.!?]*(?:shut\s+it.*|close\s+it.*|quit\s+it.*)?$",
                        re.IGNORECASE)
_FILE_WHERE = re.compile(r"(?P<f>\b[\w\-.]+\.[A-Za-z0-9]{1,5}\b).{0,25}\b(?:kidhar|kahan|kaha|kya\s+rakhi|kya\s+padi|kidhar\s+padi|"
                         r"where|kidr)\b|(?P<g>\b[\w\-.]+\.[A-Za-z0-9]{1,5}\b).{0,20}(?:कहाँ|कहां|ક્યાં)", re.IGNORECASE)
_APP_VERB_FIRST = re.compile(rf"^(?P<v>{_OPEN_V}|{_CLOSE_V})\s+(?:the\s+|my\s+)?(?P<rest>.+?)[\s.!?।]*$", re.IGNORECASE)
_APP_VERB_LAST = re.compile(
    r"^(?P<rest>.+?)\s+(?P<v>khol\s+do|kholo|khol|chalu\s+kar(?:o|\s+do)|chalu\s+kari\s+do|start\s+karo|"
    r"band\s+kar(?:o|\s+do)|bandh\s+kar(?:o|\s+do)|bandh\s+kari\s+do|off\s+kar(?:o|\s+do)|"
    r"खोलो|चालू\s+करो|बंद\s+करो|ખોલો|ચાલુ\s+કરો|બંધ\s+કરો)[\s.!?।]*$", re.IGNORECASE)
_SCREENSHOT_X = re.compile(
    r"\b(?:(?:take|capture|grab|snap|get)\s+(?:a\s+|the\s+|my\s+)?(?:screenshot|screen\s*shot|screen\s*capture|screen)|"
    r"screen\s*shot\s+(?:lo|le\s+lo|karo|kari\s+lo|lo\s+ne)|screen\s*capture\s+karo|screen\s*grab)\b|"
    r"स्क्रीनशॉट\s+(?:लो|लें)|સ્ક્રીનશોટ\s+લો", re.IGNORECASE)
_STATUS_X = re.compile(
    r"\b(?:cpu|ram|disk|storage|processor|battery|system\s+(?:status|health|info)|pc\s+(?:status|health|speed)|"
    r"laptop\s+(?:slow|speed|health)|computer\s+(?:slow|status|health))\b", re.IGNORECASE)
_STATUS_ACT = re.compile(r"\b(?:usage|load|status|free|left|space|check|show|how|kitna|kitni|ketlo|ketli|dikhao|"
                         r"batao|batavo|slow|health|speed|report)\b", re.IGNORECASE)
_TIME_X = re.compile(r"\b(?:what\s+time|time\s+kya|kitne\s+baje|kya\s+baje|ketla\s+vage|ketla\s+vaage|"
                     r"current\s+time|time\s+now)\b|कितने\s+बजे|समय\s+क्या|કેટલા\s+વાગ્યા|સમય\s+શું", re.IGNORECASE)
_DATE_X = re.compile(r"\b(?:what(?:'s|\s+is)\s+(?:the\s+)?(?:date|day)|today'?s\s+date|aaj\s+ki\s+(?:tarikh|date)|"
                     r"aaj\s+kaun\s+sa\s+din|aaj\s+nu\s+(?:tarikh|date)|date\s+kya|tarikh\s+kya)\b|"
                     r"आज\s+की\s+तारीख|આજની\s+તારીખ", re.IGNORECASE)
_REMEMBER_X = re.compile(r"^(?:remember|note\s+down|note|keep\s+in\s+mind|yaad\s+rakh(?:o|na|jo)|याद\s+रखो|યાદ\s+રાખો)"
                         r"\s+(?:that\s+|ki\s+|ke\s+|कि\s+|કે\s+)?(?P<fact>\S.+)$", re.IGNORECASE)
_RECALL_X = re.compile(r"^(?:do\s+you\s+(?:remember|recall)|can\s+you\s+(?:remember|recall)|recall|"
                       r"wh?at\s+did\s+i\s+(?:tell|say|ask|mention)|yaad\s+hai)\b", re.IGNORECASE)
_FILE_VERB = re.compile(
    r"^(?P<v>show|view|display|print|cat|read|open|delete|remove|erase|trash|find|locate|search(?:\s+for)?|"
    r"where\s+is|create|make|new|touch)\s+(?:me\s+)?(?:the\s+|a\s+|an\s+|new\s+)?(?:file\s+|named\s+|called\s+)?(?P<f>\S+?)[\s.!?।]*$",
    re.IGNORECASE)
_FILE_V_INTENT = {"show": "file_read", "view": "file_read", "display": "file_read", "print": "file_read",
                  "cat": "file_read", "read": "file_read", "open": "file_read", "delete": "file_delete",
                  "remove": "file_delete", "erase": "file_delete", "trash": "file_delete",
                  "find": "file_search", "locate": "file_search", "search": "file_search",
                  "search for": "file_search", "where is": "file_search", "create": "file_create",
                  "make": "file_create", "new": "file_create", "touch": "file_create"}


_BARE_CREATE = re.compile(
    r"^(?:create|make|new|banao|bana\s+do)\s+(?:a\s+|an\s+|one\s+|ek\s+)?(?:new\s+|nayi\s+|navi\s+)?(?P<what>file|folder|directory)[\s.!?]*$",
    re.IGNORECASE)


def match_extended(text: str) -> Rule | None:
    """Synonym-, filler- and typo-tolerant rules for apps, files, screenshots, status, time and memory."""
    t = " ".join(text.split())
    m = _BARE_CREATE.match(t)
    if m:  # no name given: the engine asks for it
        return Rule("file_create" if m.group("what").lower() == "file" else "folder_create")
    m = _FILE_VERB.match(t)
    if m and FILE_RE.fullmatch(m.group("f")):
        v = re.sub(r"\s+", " ", m.group("v").casefold())
        return Rule(_FILE_V_INTENT[v], {"file": m.group("f")})
    m = _FILE_WHERE.search(t)
    if m and not re.match(r"^(?:read|show|open|delete|remove)\b", t, re.IGNORECASE):
        return Rule("file_search", {"file": m.group("f") or m.group("g")})
    m = _DONE_WITH.match(t)
    if m:
        app = find_app_fuzzy(m.group("rest"))
        if app:
            return Rule("app_close", {"app": app})
    m = _APP_VERB_FIRST.match(t) or _APP_VERB_LAST.match(t)
    if m and not _has_file_extension(t):
        app = find_app_fuzzy(m.group("rest"))
        if app:
            is_close = re.match(_CLOSE_V, m.group("v"), re.IGNORECASE) or re.search(
                r"band|bandh|off|बंद|બંધ", m.group("v"), re.IGNORECASE)
            return Rule("app_close" if is_close else "app_open", {"app": app})
    if _SCREENSHOT_X.search(t):
        return Rule("screenshot")
    if _STATUS_X.search(t) and _STATUS_ACT.search(t) and not _REMEMBER_X.match(t):
        return Rule("system_status")
    if _RECALL_MORE.match(t) and not _STATUS_X.search(t):
        return Rule("memory_recall")
    if _TIME_X.search(t):
        return Rule("time_date", {"kind": "time"})
    if _DATE_X.search(t):
        return Rule("time_date", {"kind": "date"})
    if _RECALL_X.match(t):
        return Rule("memory_recall")
    if _REMEMBER_X.match(t):
        return Rule("memory_save")
    return _match_more(t)


# --- More generic phrasing: Hindi/Gujarati system words, weekday questions, notes, appends, short greetings ---
_STATUS_INDIC = re.compile(r"सीपीयू|रैम|डिस्क|लैपटॉप|सिस्टम|पीसी|સીપીયુ|રેમ|ડિસ્ક|લેપટોપ|સિસ્ટમ|પીસી|"
                           r"\b(?:drive|hard\s*disk|ssd|hdd)\b", re.IGNORECASE)
_STATUS_INDIC_ACT = re.compile(r"कितन|धीम|खाली|बचा|दिखाओ|बताओ|जांच|जाँच|कैसा|कैसी|કેટલ|ધીમ|ખાલી|બતાવો|કહો|તપાસો|"
                               r"\b(?:kitn\w*|jagah|space|khali|bacha|bachi|baki|ketl\w*|slow|speed|health|check|status|usage)\b",
                               re.IGNORECASE)
_TIME_MORE = re.compile(r"\bwhat(?:'s|s|\s+is)\s+the\s+time\b|\btime\s+(?:pls|please|batao|kaho|bata\s+do)\b|"
                        r"\b(?:ab|abhi)\s+kya\s+baj\w*|\bghadi\b.{0,15}\b(?:time|baj\w*)\b|"
                        r"(?:સમય|ટાઇમ|ટાઈમ)\s*(?:જણાવો|કહો|શું|બતાવો)|(?:समय|टाइम)\s*(?:बताओ|बताइए|क्या)|"
                        r"(?:કેટલા|કેટલાં)\s+વાગ્ય|ketla\s+va+g\w*", re.IGNORECASE)
_DAY_MORE = re.compile(r"\b(?:which|what)\s+(?:week)?day\b|\bweekday\b|\bkaun\s*sa\s+(?:din|weekday)\b|"
                       r"\bkons[ao]\s+(?:din|weekday)\b|\bkayo\s+(?:divas|vaar)\b|"
                       r"कौन\s*सा\s+(?:दिन|वार)|કયો\s+દિવસ|ક્યો\s+દિવસ|કયો\s+વાર", re.IGNORECASE)
_TIME_WORDS = ("time", "date", "today", "clock", "day", "weekday")
_ASK_CUE = re.compile(r"\b(?:what|wat|whats|wats|tell|current|now|pls|please|check|show|which|kya|batao|bata|kaho)\b|"
                      r"क्या|बताओ|बताइए|कहो|શું|કહો|બતાવો|જણાવો", re.IGNORECASE)
_CLOCK = re.compile(r"\bclock\b|घड़ी|घडी|ઘડિયાળ|\bghadi\b", re.IGNORECASE)
_HI_TIME = re.compile(r"(?:वक्त|वक़्त|टाइम|समय)(?!\s*सीमा)|इस\s+समय|\bwaqt\b|\bvakt\b", re.IGNORECASE)
_HI_DATE = re.compile(r"डेट|तारीख|तारिख|तिथि|ડેટ|તારીખ|તિથિ", re.IGNORECASE)
_HI_TIME_CUE = re.compile(r"કઈ|કયો|શું|કેટલા|કહો|જણાવો|બતાવો|क्या|कितना|कितने|बताओ|बताइए|हुआ|हुई|बजा|बजे|हो\s+रहा|है\s*$|\bkya\b|\bkitna\b|\bbata", re.IGNORECASE)
_RECALL_MORE = re.compile(
    r"^(?:what(?:'s|s|\s+is|\s+was)|tell\s+me|remind\s+me\s+(?:of|what)|wat\s+is)\s+my\s+\w+|"
    r"^(?:mera|meri|mere)\s+\w+(?:\s+\w+){0,2}\s+(?:kya|kaun|kahan|kab|kitne)\b|"
    r"^(?:maro|mari|maru)\s+\w+(?:\s+\w+){0,2}\s+(?:shu|kaun|kya|kyare|kya|kyan)\b|"
    r"^(?:मेरा|मेरी|मेरे)\s+.+(?:क्या|कहाँ|कौन|कब|कितने)|^(?:મારો|મારી|મારું)\s+.+(?:શું|ક્યાં|કઈ|કયો|ક્યારે)",
    re.IGNORECASE)
_NOTE_MORE = re.compile(
    r"^(?:(?:ye|yeh|aa|यह|આ)\s+)?(?:note\s+kar(?:\s+lo|o)?|note\s+kari\s+lo|नोट\s+कर(?:\s+लो|ो)?|નોંધ\s+કરો)"
    r"\s+(?:ki\s+|ke\s+|कि\s+|કે\s+)?\S.+$|"
    r"^(?:bhul(?:na|ta)\s+(?:mat|nahi|nahin)|भूलना\s+मत|ભૂલતા\s+નહીં|ભૂલશો\s+નહીં)\s+\S.+$|"
    r"^(?:please\s+)?(?:don'?t|do\s+not|dont)\s+forget\s+(?:that\s+)?\S.+$", re.IGNORECASE)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent|per\s*cent)\s*of\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_MODULO = re.compile(r"(\d+)\s*(?:mod|modulo|modulus)\s*(\d+)|remainder\s+of\s+(\d+)\s*(?:/|divided\s+by|by)\s*(\d+)",
                     re.IGNORECASE)
_APPEND_EN = re.compile(r"^(?:add|append|write|put|insert|type)\b.{0,60}?\b(?:to|into|in|at\s+the\s+end\s+of)\s+(?P<f>\S+)", re.IGNORECASE)
_APPEND_IN = re.compile(r"^(?P<f>\S+\.[A-Za-z0-9]{1,5})\s+(?:में|mein|me|ma|માં)\s+.*?(?:जोड़ो|जोड़\s*दो|लिखो|लिख\s*दो|\bjod\b|\badd\b|\blikho\b|\blikh\s+do\b|umero|\bumer\w*|\blakho\b|\blakh\w*\s+(?:do|dyo)\b|append|ઉમેરો|લખો)",
                        re.IGNORECASE)
_OFFICE_VERB = re.compile(r"\b(?:create|make|new|generate|prepare)\b|बनाओ|बनाएं|बनाइए|तैयार|બનાવો|તૈયાર|"
                          r"\b(?:banao|bana\s+do|banavo|tayar|taiyar|bani\s+do)\b", re.IGNORECASE)
_SCREEN_MORE = re.compile(r"\bss\s+(?:le|lo|karo|kheench|kheench\s+lo)\b|"
                          r"\b(?:capture|grab|snap|take|save|store|keep)\b.{0,30}\b(?:display|screen|monitor)\b", re.IGNORECASE)
_GREET_SHORT = re.compile(r"^(?:\S+\s+){0,2}(?:namaste|namaskar|नमस्ते|नमस्कार|નમસ્તે|kem\s+ch+o|કેમ\s+છો)(?:\s+\S+){0,2}[\s.!?]*$",
                          re.IGNORECASE)


def _match_more(t: str) -> Rule | None:
    low = t.casefold()
    pm = _PERCENT.search(t)
    if pm:
        return Rule("math", {"expr": pm.group(0), "value": round(float(pm.group(1)) * float(pm.group(2)) / 100, 6)})
    mm = _MODULO.search(t)
    if mm:
        a, b = (mm.group(1), mm.group(2)) if mm.group(1) else (mm.group(3), mm.group(4))
        if int(b):
            return Rule("math", {"expr": mm.group(0), "value": int(a) % int(b)})
    if _SCREEN_MORE.search(t):
        return Rule("screenshot")
    if _STATUS_INDIC.search(t) and _STATUS_INDIC_ACT.search(t):
        return Rule("system_status")
    if _TIME_MORE.search(t) or (_CLOCK.search(t) and _ASK_CUE.search(t)):
        return Rule("time_date", {"kind": "time"})
    if _HI_TIME.search(t) and _HI_TIME_CUE.search(t) and not _STATUS_X.search(t):
        return Rule("time_date", {"kind": "time"})
    if _HI_DATE.search(t) and _HI_TIME_CUE.search(t) and not _STATUS_X.search(t):
        return Rule("time_date", {"kind": "date"})
    if len(low.split()) <= 6 and _ASK_CUE.search(t) and _has_word_like(t, _TIME_WORDS, 0.75) \
            and not _STATUS_X.search(t) and not _has_file_extension(t):
        kind = "date" if _has_word_like(t, ("date", "today", "day", "weekday"), 0.75) else "time"
        return Rule("time_date", {"kind": kind})
    if _DAY_MORE.search(t):
        return Rule("time_date", {"kind": "date"})
    m = _APPEND_EN.match(t)
    if m and FILE_RE.fullmatch(m.group("f").strip(".,")):
        return Rule("file_update", {"file": m.group("f").strip(".,")})
    m = _APPEND_IN.match(t)
    if m:
        return Rule("file_update", {"file": m.group("f")})
    fm = FILE_RE.search(t)
    if fm and fm.group(1).lower().rsplit(".", 1)[-1] in ("xlsx", "xls", "docx", "doc") and _OFFICE_VERB.search(t):
        return Rule("office_create")
    if _NOTE_MORE.match(t):
        return Rule("memory_save")
    if _RECALL_MORE.match(t):
        return Rule("memory_recall")
    if len(low.split()) <= 6 and _GREET_SHORT.match(t):
        return Rule("greet")
    return None


# "What is my name" in any phrasing: a question about the stored name, never a declaration of one.
_ID_QUERY = re.compile(
    r"\bwho\s+am\s+i\b|\b(?:what(?:'s|s|\s+is)?|tell\s+me|say|do\s+(?:you|u)\s+(?:know|remember)|"
    r"can\s+(?:you|u)\s+(?:tell|remind)\s+me)\b.{0,25}\b(?:my\s+name(?!\s+is\b)|who\s+i\s+am)\b|"
    r"\b(?:mera|meri)\s+naam\s+(?:yaad|pata|kya|batao|bataiye|bolo|btao)\b|"
    r"\b(?:maru|maaru)\s+naam\s+(?:shu|kaho|yaad|khabar|batavo)\b|"
    r"मेरा\s+नाम.{0,25}(?:क्या|बताओ|बताइए|याद|पता)|"
    r"મારું\s+નામ.{0,25}(?:શું|કહો|યાદ|ખબર|જણાવો)", re.IGNORECASE)
_HELP_X = re.compile(
    r"\b(?:your|tumhare|tumhari|aapke|aapki|tamari|tamara|tamaru|tari|tara)\b.{0,25}"
    r"\b(?:features?|capabilit\w+|suvidha\w*|abilit\w+|functions?|skills?)\b|"
    r"\b(?:what\s+(?:can|do)\s+(?:you|u)\s+(?:do|support|offer)|what\s+are\s+you\s+capable\s+of|"
    r"kya\s+kya\s+kar\s+sakte|shu\s+shu\s+kari\s+shak)\b|"
    r"(?:तुम्हारी|आपकी)\s+(?:\w+\s+)?(?:सुविधा|खूबियां|क्षमता)|(?:તમારી|તારી)\s+(?:\w+\s+)?(?:સુવિધા|ક્ષમતા)",
    re.IGNORECASE)
_SMALL_LEAD = re.compile(r"^(?:(?:ok|okay|alright|fine|cool|so|well|haan|acha|accha|theek hai|thik che)[\s,.]+)+", re.IGNORECASE)
_SMALL_TAIL = re.compile(r"[\s,]+(?:bro|bhai|yaar|dost|mate|buddy|assistant|adhyaksh|sir|ji)[\s.!?]*$", re.IGNORECASE)
_BYE = re.compile(r"^(?:bye+|good\s*bye|good\s*night|see\s+(?:you|ya)(?:\s+(?:later|soon|tomorrow))?|cya|take\s+care|"
                  r"tata|ta\s*ta|alvida|phir\s+milenge|pachi\s+malishu|अलविदा|फिर\s+मिलेंगे|શુભ\s+રાત્રિ|અલવિદા)[\s.!?]*$",
                  re.IGNORECASE)
_THANKS = re.compile(r"^(?:thanks+|thank\s+(?:you|u)(?:\s+(?:so|very)\s+much)?|thx|ty|thanks\s+a\s+lot|shukriya|"
                     r"dhanyavad|dhanyawad|aabhar|abhar|मेहरबानी|शुक्रिया|धन्यवाद|આભાર|ધન્યવાદ)[\s.!?]*$", re.IGNORECASE)


def match_conversational(text: str) -> Rule | None:
    """Identity questions, help requests and goodbyes/thanks, with leading 'ok' and trailing 'bro/yaar' tolerated."""
    t = " ".join(text.split())
    if _ID_QUERY.search(t):
        return Rule("get_identity")
    core = _SMALL_TAIL.sub("", _SMALL_LEAD.sub("", t)).strip() or t
    if _BYE.match(core):
        return Rule("smalltalk", {"kind": "bye"})
    if _THANKS.match(core):
        return Rule("smalltalk", {"kind": "thanks"})
    if _HELP_X.search(t):
        return Rule("help")
    return None


_VERBS = ("open", "close", "launch", "start", "quit", "exit", "kill", "create", "delete", "remove", "search",
          "find", "read", "show", "remember", "screenshot", "append")


def fix_verb_typo(text: str) -> str:
    """Repair a misspelled leading command verb ('clse notepad' -> 'close notepad'); other words are untouched."""
    import difflib
    parts = text.split(None, 1)
    if not parts or len(parts[0]) < 3 or not parts[0].isascii() or parts[0].lower() in _VERBS:
        return text
    close = difflib.get_close_matches(parts[0].lower(), _VERBS, n=1, cutoff=0.78)
    return (close[0] + (" " + parts[1] if len(parts) > 1 else "")) if close else text


# "Look it up and tell me": a web answer, not a browser tab. ("google X" and "search X on google" still open the
# browser through web_open.) The query is free text, so this is one pattern per word order, not a frame.
_WEB_ANSWER = [
    re.compile(r"^(?:(?:please|hey|can\s+you|could\s+you)[\s,]+)*(?:search\s+(?:the\s+)?(?:web|internet|net|online)\s+(?:for|about)|"
               r"look\s+up|find\s+out|research|check\s+online)\s+(?P<q>.{3,}?)[\s?.!]*$", re.IGNORECASE),
    re.compile(r"^(?P<q>.{3,}?)\s+(?:online|internet\s+(?:par|pe|pr)|net\s+(?:par|pe))\s+(?:search\s+kar\s*ke|dhund\s*ke|dekh\s*ke|"
               r"khoj\s*ke|shodhi\s*ne|joi\s*ne)\s+(?:batao|bata\s+do|kaho|janavo)[\s?.!]*$", re.IGNORECASE),
    re.compile(r"^(?P<q>.{3,}?)\s+(?:इंटरनेट|ऑनलाइन)\s+(?:पर|पे)\s+(?:खोजकर|खोज\s+कर|देखकर)\s+(?:बताओ|बता\s+दो)[\s?.।!]*$"),
    re.compile(r"^(?P<q>.{3,}?)\s+(?:ઇન્ટરનેટ|ઓનલાઇન)\s+(?:પર)\s+(?:શોધીને|જોઈને)\s+(?:કહો|જણાવો)[\s?.।!]*$"),
]


def match_web_answer(text: str) -> Rule | None:
    """'search the web for X', 'look up X', 'X online dekh ke batao', 'X इंटरनेट पर खोजकर बताओ' -> web_answer."""
    t = " ".join((text or "").split())
    for pat in _WEB_ANSWER:
        m = pat.match(t)
        if m and not _has_file_extension(m.group("q")):
            return Rule("web_answer", {"query": m.group("q").strip(" ,")})
    return None


_TAB_CLOSE = re.compile(r"\b(?:close|shut|band|bandh)\b|बंद|બંધ", re.IGNORECASE)
_TAB_NOUN = re.compile(r"\btab[es]?\b|टैब|ટેબ|https?://|\bwww\.|\b[a-z0-9-]+\.(?:com|in|org|net|io|co|ai|dev)\b",
                       re.IGNORECASE)


def match_tab_close(text: str) -> Rule | None:
    """Close a site's browser tab: a close verb plus "tab" or a web address, naming the site ("close the gmail tab",
    "close https://mail.google.com/... this tab", "youtube tab band karo"). Goes through app_close, whose tool closes
    the tab when the name is not an allowed app. Without a site name ("close this tab") it does not match."""
    if not (_TAB_CLOSE.search(text) and _TAB_NOUN.search(text)):
        return None
    from adhyaksh.tools import windows
    words = windows.tab_words(text)
    return Rule("app_close", {"app": " ".join(words)}) if words else None


# An explicit delete word in any of the five language styles. A file is only ever deleted when one is present.
DELETE_WORD = re.compile(r"\b(?:delete|remove|erase|trash|discard|wipe|get\s+rid\s+of|hata\w*|mita\w*|kadh\w*|kaadh\w*|"
                         r"bhuns\w*|bhus\w*|bhoons\w*|nikal\w*)\b|हटा|मिटा|डिलीट|निकाल|કાઢ|ડિલીટ|હટાવ|ભૂંસ", re.IGNORECASE)


def has_delete_word(text: str) -> bool:
    return bool(DELETE_WORD.search(text or ""))


# A question about a named document ("can you know report.docx", "what does notes.txt say"): read it into the
# notebook and answer from it. Never a file command.
_DOC_FILE = r"[\w\-]+\.(?:pdf|docx|txt|md)\b"
_FILE_QUESTION = re.compile(
    rf"^(?:please\s+)?(?:can|could|do|did|will|would)\s+you\s+(?:know|understand)\b(?:\s+(?:about|of))?.*?{_DOC_FILE}|"
    rf"^(?:please\s+)?(?:do|did)\s+you\s+have\s+(?:any\s+)?(?:idea|knowledge|info\w*)\s+(?:about|of|on)\s+.*?{_DOC_FILE}|"
    rf"^(?:please\s+)?what\s+(?:does|do|did)\s+(?:the\s+|my\s+|this\s+)?(?:file\s+|document\s+|doc\s+)?{_DOC_FILE}(?:\s+file)?\s+"
    rf"(?:say|says|contain|tell|mention|cover|talk\s+about)\b|"
    rf"^(?:please\s+)?(?:tell\s+me|explain)\s+(?:about\s+|what\s+is\s+in\s+)?(?:the\s+|my\s+)?(?:file\s+|document\s+)?{_DOC_FILE}|"
    rf"^(?:please\s+)?what\s+is\s+(?:the\s+|my\s+)?(?:file\s+)?{_DOC_FILE}(?:\s+file)?\s+about\b|"
    rf"{_DOC_FILE}(?:\s+file)?\s+(?:ke\s+baare\s+m(?:e|ein)|vishe|के\s+बारे\s+में|વિશે)\s+(?:kya|shu|क्या|શું|kuch|kai)\b",
    re.IGNORECASE)
_FILE_ACTION = re.compile(r"\b(?:create|make|new|write|append|add|rename|move|copy|open|launch|run)\b", re.IGNORECASE)


# "delete" with no target: ask which file (the answer must then look like a name).
_BARE_DELETE = re.compile(r"^(?:please\s+)?(?:(?:delete|remove|erase|trash)(?:\s+(?:a|the|my|one))?(?:\s+file)?|"
                          r"(?:file\s+)?(?:delete|remove)\s+(?:karo|kar\s+do|kari\s+do|kari\s+nakho)|(?:file\s+)?(?:hatao|hata\s+do|mitao|kadhi\s+nakho)|"
                          r"(?:फाइल\s+)?(?:हटाओ|डिलीट\s+करो|मिटाओ)|(?:ફાઇલ\s+)?(?:કાઢી\s+નાખો|ડિલીટ\s+કરો))[\s.!]*$", re.IGNORECASE)


# "create plan.txt with hello", "make plan.txt containing hello", "create a file plan.txt and write hello in it":
# one file_create that writes the text.
_CREATE_HEAD = (r"^(?:please\s+)?(?:create|make|new)\s+(?:a\s+|one\s+)?(?:new\s+)?(?:text\s+)?(?:file\s+)?(?:named\s+|called\s+)?"
                r"(?P<f>[\w\-]+\.[A-Za-z0-9]{1,5})")
_CREATE_WITH = re.compile(_CREATE_HEAD + r"\s+(?:with|containing|having|saying|that\s+says)\s+(?:the\s+)?(?:(?:text|content|contents|words?)\s+)?"
                          r":?\s*(?P<c>.+?)[\s.!]*$", re.IGNORECASE)
_CREATE_AND_WRITE = re.compile(_CREATE_HEAD + r",?\s+and\s+(?:then\s+)?(?:write|put|add|type)\s+(?P<c>.+?)\s+(?:in|into|inside|to)\s+"
                               r"(?:it|that|this|the\s+file)[\s.!]*$", re.IGNORECASE)


def match_create_with_content(text: str) -> Rule | None:
    t = " ".join(text.split())
    m = _CREATE_WITH.match(t) or _CREATE_AND_WRITE.match(t)
    if not m:
        return None
    content = m.group("c").strip().strip("\"'“”")
    return Rule("file_create", {"file": m.group("f"), "content": content}) if content else None


# "my car is BMW": a plain personal fact is saved (or updates the stored value). Names go to the profile, and
# device or system words ("my volume is low", "my laptop is slow") are left to their own commands.
_FACT_EN = re.compile(r"^my\s+[\w' ]{1,30}?\s+(?:is|are)\s+\S", re.IGNORECASE)
_NOT_FACT_WORDS = {"name", "naam", "volume", "brightness", "battery", "internet", "mic", "microphone", "speaker", "sound",
                   "pc", "laptop", "computer", "system", "disk", "ram", "cpu", "memory", "storage", "screen", "clipboard",
                   "wifi", "wi-fi", "bluetooth", "network", "connection", "reminder", "reminders", "file", "files", "folder",
                   "downloads", "documents", "desktop", "notebook", "sources", "question", "request", "command"}


def match_fact_statement(text: str) -> Rule | None:
    t = " ".join(text.split()).strip()
    if "?" in t or len(t.split()) > 12 or _has_file_extension(t) or not _FACT_EN.match(t):
        return None
    fact = mem_facts.parse_statement(t)
    if fact is None or set(fact.attribute.split()) & _NOT_FACT_WORDS:
        return None
    return Rule("memory_save", {"fact": t.rstrip(".!")})


# "which model do you use for each feature", "list your features with models", "what models does ADHYAKSH use":
# answered from the capability text (help), even when a notebook has sources. A question that names a document,
# file or source is left to the notebook.
_MODELS_Q = re.compile(
    r"\b(?:which|what)\s+(?:ai\s+|ml\s+|language\s+)?models?\b.{0,40}\b(?:you|u|adhyaksh|use[sd]?|using|for\s+each|behind|power\w*)\b|"
    r"\b(?:features?|capabilit\w+|abilities)\b.{0,25}\bmodels?\b|\bmodels?\b.{0,25}\b(?:for|behind|per)\s+(?:each|every)\s+(?:feature|task|part)\b|"
    r"\b(?:kaun|kon)\s*(?:sa|se|si)\s+models?\b.{0,30}\b(?:use|chal|lag)\w*|\b(?:kayu|kaya|kyu|kayo)\s+models?\b.{0,30}\b(?:use|vapr|chal)\w*",
    re.IGNORECASE)
_NAMES_SOURCE = re.compile(r"\b(?:files?|pdfs?|documents?|docs?|attach\w*|sources?|notebook|report|paper|notes|passages?)\b|"
                           r"फाइल|दस्तावेज|नोटबुक|सोर्स|ફાઇલ|દસ્તાવેજ|નોટબુક|સોર્સ", re.IGNORECASE)


def match_models_question(text: str) -> Rule | None:
    t = " ".join(text.split())
    if _has_file_extension(t) or _NAMES_SOURCE.search(t) or not _MODELS_Q.search(t):
        return None
    return Rule("help", {"models": True})


def match_file_question(text: str) -> Rule | None:
    t = " ".join(text.split())
    if has_delete_word(t) or _FILE_ACTION.search(t) or not _FILE_QUESTION.search(t):
        return None
    f = re.search(_DOC_FILE, t, re.IGNORECASE)
    return Rule("file_question", {"file": f.group(0)}) if f else None


def understand(text: str) -> Rule | None:
    """Rules on the raw text, then on the cleaned text, then the extended rules on both."""
    mem = match_memory(text)  # on the raw text: multi-line data must keep its line breaks
    if mem:
        return mem
    fq = match_file_question(text)
    if fq:
        return fq
    mq = match_models_question(text)
    if mq:
        return mq
    if _BARE_DELETE.match(" ".join(text.split())):
        return Rule("file_delete", {})
    made = match_create_with_content(text)
    if made:
        return made
    name, conf = identity.extract_name(text)
    if name and re.search(r"\bmy\s+full\s+name\b", text, re.IGNORECASE):
        return Rule("set_identity", {"name": name, "conf": conf})
    fact = match_fact_statement(text)
    if fact:
        return fact
    cw = match_cowork(text)
    if cw:
        return cw
    src = match_sources(text)
    if src:
        return src
    web_q = match_web_answer(text)
    if web_q:
        return web_q
    tab = match_tab_close(text)  # before frames: "close gmail which you opened in chrome tab" is not "open chrome"
    if tab:
        return tab
    frame = frames.command(text)
    if frame is not None:
        # A pure action + target command ("spotify band karo", "open note pad", "delete budget.txt"): the action
        # and the target are decided separately, so opposite actions cannot collide.
        return Rule(frame.intent, frame.slots())
    p1 = match_p1(text)
    if p1:
        return p1
    cleaned = clean_command(text)
    for candidate in dict.fromkeys([text.strip(), cleaned, fix_verb_typo(cleaned)]):
        rule = (match_conversational(candidate) or match_features(candidate) or match_rules(candidate)
                or match_extended(candidate))
        if rule:
            return rule
    return None


# ---------------------------------------------------------------------------
# Vision, performance and voice-control commands.
# ---------------------------------------------------------------------------

_TOK = re.compile(r"[a-z]+")


def _has_word_like(t: str, words: tuple[str, ...], cutoff: float = 0.8) -> bool:
    """True if any word of t is (nearly) one of `words`; tolerates typos such as 'stp' for 'stop'."""
    import difflib
    toks = _TOK.findall(t.casefold())
    return any(difflib.get_close_matches(tok, words, n=1, cutoff=cutoff) for tok in toks if len(tok) >= 3)


_V_TARGET = re.compile(
    r"listen|hands?[\s-]*free|\bmic\b|microphone|voice|wake\s*word|\bsunn\w*|sambh\w*|\bsun(?:o|na|ne)\b|"
    r"सुन(?:ना|ो|ने|ते|िए|ें)(?![\u0900-\u097F])|हैंड्स|माइक|वेक\s*वर्ड|सांभळ|સાંભળ|હેન્ડ્સ|માઇક|વેક\s*વર્ડ|\bawaaz\b|\bavaj\b|आवाज|અવાજ", re.IGNORECASE)
_V_OFF = re.compile(r"\b(?:stop|end|quit|disable|off|pause|cancel|mute|band|bandh|ruk|ruko)\b|बंद|बन्द|रुको|બંધ|બંધ", re.IGNORECASE)
_V_QUIET = re.compile(r"\b(?:stop\s+(?:talking|speaking)|be\s+quiet|quiet\s+please|shut\s+up|chup|chup\s+raho|chup\s+thai)\b|"
                      r"चुप|ચૂપ|ચુપ", re.IGNORECASE)
_V_SPEAK_OFF = re.compile(
    r"\b(?:stop|turn\s+off|disable|no\s+more|mute|band)\b.{0,20}\b(?:voice\s+repl\w*|repl(?:y|ies)\s+aloud|reading|"
    r"speaking\s+repl\w*|answers?\s+aloud|bolna|bolne|bolvanu|bolvu)\b|"
    r"(?:जवाब|उत्तर)\s+बोलना\s+बंद|બોલવાનું\s+બંધ|\bjaw?ab\s+bolna\s+band\b|\bjavab\s+bolvanu\s+bandh\b|"
    r"\bturn\s+off\s+(?:the\s+)?voice\s+repl\w*", re.IGNORECASE)
_V_SPEAK_ON = re.compile(
    r"\b(?:speak|say|read|tell)\b.{0,30}\b(?:aloud|out\s+loud|repl(?:y|ies)|answers?)\b|"
    r"\b(?:read|say)\s+(?:that|it|this)\s+(?:out\s+loud|aloud)\b|\btalk\s+to\s+me\b|"
    r"\bjaw?ab\b.{0,15}\b(?:bol\s*(?:ke|kar)|bolkar|bolna|sunao|batana)\b|\bjavab\b.{0,15}\b(?:boli?\s*ne|bolvu|sambhdav\w*|kehjo)\b|"
    r"(?:जवाब|उत्तर).{0,12}(?:बोलकर|बोल\s*कर)|જવાબ.{0,12}(?:બોલીને)", re.IGNORECASE)
_V_WAKE = re.compile(r"wake\s*word|वेक\s*वर्ड|વેક\s*વર્ડ", re.IGNORECASE)
_V_ON = re.compile(r"\b(?:start|begin|enable|on|resume|activate|chalu|shuru|keep|always)\b|चालू|शुरू|ચાલુ|શરૂ", re.IGNORECASE)
_V_LANG_CUE = re.compile(r"language|\blang\b|bhasha|भाषा|ભાષા|\bswitch\b|\buse\b|\bin\b", re.IGNORECASE)
_V_LANG_NAME = [(re.compile(r"hindi|हिंदी|हिन्दी|હિન્દી", re.IGNORECASE), "hi-IN"),
                (re.compile(r"gujarati|gujrati|गुजराती|ગુજરાતી", re.IGNORECASE), "gu-IN"),
                (re.compile(r"english|angrezi|अंग्रेज़ी|अंग्रेजी|અંગ્રેજી", re.IGNORECASE), "en-IN")]
_V_SPEECHY = re.compile(r"voice|speech|speak|bol|बोल|બોલ|awaaz|आवाज|અવાજ|talk", re.IGNORECASE)


def voice_action(t: str) -> tuple[str, str] | None:
    """(action, value) for a voice-control phrase, else None."""
    if _V_SPEECHY.search(t) and _V_LANG_CUE.search(t):
        for pat, code in _V_LANG_NAME:
            if pat.search(t):
                return "lang", code
    if _V_QUIET.search(t):
        return "quiet", ""
    if _V_SPEAK_OFF.search(t):
        return "speak_off", ""
    if _V_SPEAK_ON.search(t):
        return "speak_on", ""
    off = bool(_V_OFF.search(t)) or _has_word_like(t, ("stop", "disable", "pause", "quit"), 0.75)
    if _V_WAKE.search(t):
        return ("wake_off" if off else "wake_on"), ""
    if _V_TARGET.search(t) and len(t.split()) <= 8 and not t.rstrip().endswith("?"):
        return ("stop" if off else "start"), ""
    return None


_POWER = re.compile(
    r"\b(?:shut\s*down|shutdown|power\s*off|restart|reboot|log\s*off|log\s*out|sign\s*out|hibernate|put\s+to\s+sleep)\b"
    r".{0,20}\b(?:laptop|computer|pc|system|windows|machine)\b|"
    r"\b(?:laptop|computer|pc|system|windows|machine)\b.{0,12}\b(?:shut\s*down|power\s*off|restart|reboot|hibernate)\b",
    re.IGNORECASE)
_NO_TOOL = re.compile(
    r"^(?:please\s+)?(?:send|write|compose|draft)\s+(?:an?\s+|the\s+|my\s+)?(?:e-?mail|mail|sms|text\s+message|message|whatsapp)\b|"
    r"\brecharge\b|^(?:please\s+)?(?:call|dial|phone|ring)\s+(?!me\b|us\b|it\b|this\b)\w+|^(?:please\s+)?(?:book|order|buy|pay|recharge)\s+\w+",
    re.IGNORECASE)
_VISION_NOUN = re.compile(
    r"\b(?:photos?|images?|pictures?|pics?|webcam|camera|tasveer|tasvir|foto|vision)\b|तस्वीर|फोटो|इमेज|कैमरा|कैमरे|विज़न|विजन|"
    r"ફોટો|ફોટામાં|તસવીર|ઇમેજ|કેમેરા|વિઝન", re.IGNORECASE)
_VISION_CUE = re.compile(
    r"\b(?:what|which|identify|detect|recogni[sz]e|scan|spot|label|name|count|how\s+many|is\s+there|are\s+there|see|sees|"
    r"analy[sz]e|kya|kaun|kaun\s+si|kitn\w+|ketl\w+|shu|kai|dikh\w*|dekhay|batao|kaho|batavo|bata|chalao|chalavo|"
    r"recognition|detection|page|open|kholo)\b|"
    r"क्या|कौन|कितन|बताओ|दिख|चलाओ|खोलो|કઈ|કેટલ|શું|દેખાય|કહો|ચલાવો|ખોલો|છે\s+કે", re.IGNORECASE)
_VISION_DIRECT = re.compile(r"object\s*(?:s\s*)?detect\w*|ऑब्जेक्ट\s*डिटेक्शन|ઓબ્જેક્ટ\s*ડિટેક્શન|image\s*recogni\w+|"
                            r"इमेज\s*रिकग्निशन|ઇમેજ\s*રિકગ્નિશન|\bobjct\s+detecton\b", re.IGNORECASE)
_OCR = re.compile(
    r"\b(?:read|extract|copy|get|pull|scan|recogni[sz]e|transcribe|ocr)\b.{0,25}\b(?:text|words|writing|letters|numbers)\b|"
    r"\bocr\b|\bwhat\s+(?:does|do|is)\s+(?:the|this|that)\s+(?:sign|board|label|note|poster|notice|paper|text|banner|screen)\b.{0,30}\b(?:say|says|written|read)\b|"
    r"\bwhat(?:'s|\s+is)\s+written\b|\btext\b.{0,15}\b(?:nikal\w*|padh\w*|padho|vanch\w*|kadh\w*)\b|\b(?:likha|lakhel\w*|lakhyu)\b.{0,20}\b(?:text|padh\w*|vanch\w*|kya|shu)\b|"
    r"(?:टेक्स्ट|लिखा|लिखावट).{0,20}(?:पढ़|निकाल)|(?:લખાણ|ટેક્સ્ટ|લખેલું).{0,20}(?:વાંચ|કાઢ)", re.IGNORECASE)
_PAGE_WORDS = re.compile(r"\b(?:open|show|page|kholo|khol|kholi|launch|go\s+to)\b|खोलो|ખોલો|पेज|પેજ", re.IGNORECASE)

_PERF_BOOST = re.compile(
    r"\b(?:boost|speed\s*up|optimi[sz]e|clean\s*up|clean|declutter|free\s+up|release|clear|tune\s+up|faster|fast|"
    r"tez|saaf|safai|junk|temp)\b|तेज़|तेज|साफ|सफाई|ऑप्टिमाइज़|ઝડપી|સાફ|સફાઈ|ઓપ્ટિમાઇઝ", re.IGNORECASE)
_PERF_THING = re.compile(r"\b(?:pc|laptop|computer|system|memory|ram|cpu|temp\s+files?|junk|performance|performence)\b|"
                         r"पीसी|लैपटॉप|कंप्यूटर|कम्प्यूटर|मेमोरी|टेम्प|परफॉर्मेंस|પીસી|લેપટોપ|કમ્પ્યુટર|મેમરી|ટેમ્પ|પરફોર્મન્સ",
                         re.IGNORECASE)
_PERF_HOG = re.compile(
    r"\b(?:which|what|kaun|kaun\s+si|kaun\s+sa|kai|kayo|konsa)\b.{0,25}\b(?:apps?|programs?|processe?s?|process)\b.{0,30}"
    r"\b(?:ram|memory|cpu)\b|\b(?:apps?|programs?|processe?s?)\b.{0,20}\b(?:hogging|eating|using|eats|uses|khata|khati|kha\s+rah\w+|vapre|vaprta)\b|"
    r"\bwhat(?:'s|\s+is)\s+(?:slowing|eating)\b|\b(?:running\s+processes|top\s+processes)\b|"
    r"(?:कौन|कौन\s*सा|कौन\s*सी).{0,25}(?:ऐप|प्रोग्राम|प्रोसेस).{0,25}(?:रैम|मेमोरी|सीपीयू)|"
    r"(?:मेमोरी|रैम).{0,12}(?:खाने|खा\s*रह)|(?:કયો|કઈ).{0,25}(?:એપ|પ્રોગ્રામ|પ્રોસેસ).{0,25}(?:રેમ|મેમરી|સીપીયુ)|"
    r"(?:મેમરી|રેમ).{0,12}ખાતા|\bkya\s+cheez\b.{0,20}\bslow\b|\bshu\s+cheez\b.{0,20}\bslow\b|"
    r"कौन\s*सी\s+चीज़|કઈ\s+વસ્તુ", re.IGNORECASE)
_PERF_PAGE = re.compile(r"(?:performance|performence|परफॉर्मेंस|પરફોર્મન્સ)\s*(?:page|dashboard|पेज|डैशबोर्ड|ડેશબોર્ડ|પેજ)?|"
                        r"\bpc\s+performance\b", re.IGNORECASE)
_PERF_FREE = re.compile(r"\bmemory\b.{0,10}\b(?:free|khali|khaali)\b.{0,10}\b(?:kar|karo|kari|do|dyo)\b|"
                        r"मेमोरी\s*खाली\s*(?:करो|कर)|મેમરી\s*ખાલી\s*(?:કરો|કર)", re.IGNORECASE)
_PERF_CHECK = re.compile(r"\b(?:check|status|how)\b|कितना|કેટલો", re.IGNORECASE)
_PERF_LAG = re.compile(r"\b(?:lag\w*|hang\w*|freez\w*|sluggish)\b|हैंग|हेंग|હેંગ", re.IGNORECASE)


def match_features(text: str) -> Rule | None:
    """Voice control, object detection and PC performance requests."""
    t = " ".join(text.split())
    if (_POWER.search(t) or _NO_TOOL.search(t)) and not _has_file_extension(t):
        return Rule("out_of_scope")  # no tool exists for this: say so instead of guessing an app
    va = voice_action(t)
    if va and not _has_file_extension(t):
        return Rule("voice_control", {"action": va[0], "value": va[1]})
    if _OCR.search(t) and not (_has_file_extension(t) and not re.search(r"\.(?:png|jpe?g|webp)\b", t, re.IGNORECASE)):
        return Rule("ocr_read", {"screen": bool(re.search(r"\bscreen\b|स्क्रीन|સ્ક્રીન", t, re.IGNORECASE))})
    if _VISION_DIRECT.search(t) or (_VISION_NOUN.search(t) and _VISION_CUE.search(t)):
        if not re.search(r"screen|screenshot|screen\s*shot|स्क्रीन|સ્ક્રીન", t, re.IGNORECASE):
            return Rule("vision_detect", {"open": bool(_PAGE_WORDS.search(t))})
    if _PERF_HOG.search(t):
        return Rule("pc_performance", {"kind": "hogs"})
    if _PERF_PAGE.search(t) and _PAGE_WORDS.search(t):
        return Rule("pc_performance", {"kind": "page"})
    if _PERF_BOOST.search(t) and _PERF_THING.search(t) and not _STATUS_ACT_STRICT.search(t):
        return Rule("pc_performance", {"kind": "boost"})
    if _PERF_FREE.search(t):
        return Rule("pc_performance", {"kind": "boost"})
    if _PERF_LAG.search(t) and _PERF_THING.search(t) and not _PERF_CHECK.search(t):
        return Rule("pc_performance", {"kind": "hogs"})
    if _PERF_LAG.search(t) and _PERF_THING.search(t):  # asked to check how it is doing: read the numbers
        return Rule("system_status")
    if re.search(r"\b(?:kill|end|stop|terminate)\b.{0,15}\b(?:heaviest|biggest|top|worst)\b.{0,15}\bprocess", t, re.IGNORECASE):
        return Rule("pc_performance", {"kind": "kill"})
    if _PERF_PAGE.fullmatch(t.strip(" .!?")) or re.fullmatch(r"(?:performence|performance)\s+boost", t.strip(" .!?"), re.IGNORECASE):
        return Rule("pc_performance", {"kind": "boost"})
    return None


# "how much ... free / usage / check": reading numbers is system_status, not a boost request.
_STATUS_ACT_STRICT = re.compile(r"\b(?:how\s+much|how\s+is|usage|status|kitna|kitni|ketlo|ketli|ketlu)\b|कितना|कितनी|કેટલો|કેટલી",
                                re.IGNORECASE)


# ---------------------------------------------------------------------------
# Free-form memory commands: the save/remember verb may come before OR after the data, in any of the five
# languages; the command words are stripped and the rest is stored. See match_memory().
# ---------------------------------------------------------------------------

_PRON_EN = r"(?:this|that|it|these|those|the\s+following|the\s+above|everything\s+above)"
_MEM_TARGET = (r"(?:in|to|into|on|inside|within)\s+(?:your\s+|ur\s+|my\s+|the\s+)?"
               r"(?:long[\s-]*term\s+)?(?:memory|memories|brain|notes?|notebook|memory\s+bank)")
_FOR_ME = r"(?:\s+(?:for\s+me|please|pls|plz|now|ok|okay))*"
# English phrases that name the memory as the destination ("save this in your memory"): valid anywhere in the message.
_EN_TARGETED = re.compile(
    rf"(?:(?:please|pls|plz|kindly|can\s+you|could\s+you|would\s+you|will\s+you|just|also)\s+)*"
    rf"(?:save|store|add|put|keep|write|record|jot|note|log|file)(?:\s+down)?(?:\s+{_PRON_EN})?(?:\s+{_PRON_EN})?"
    rf"\s+{_MEM_TARGET}{_FOR_ME}", re.IGNORECASE)
# Bare English verbs: only at the start or the end of the message, so ordinary sentences are left alone.
_EN_VERB = r"(?:remember|memori[sz]e|note(?:\s+down)?|keep\s+in\s+mind|don'?t\s+forget|do\s+not\s+forget|save|store)(?![\w])"
_EN_LEAD = re.compile(
    rf"^\s*(?:(?:please|pls|plz|kindly|can\s+you|could\s+you|would\s+you|just|also|hey|ok|okay)[\s,]+)*"
    rf"{_EN_VERB}(?:\s+{_PRON_EN})?(?:\s+down)?{_FOR_ME}\s*(?:[:\-,]|\bthat\b|\bthat:)?\s*", re.IGNORECASE)
_EN_TAIL = re.compile(
    rf"[\s,.;:\-]*(?:(?:please|pls|plz|kindly|can\s+you|could\s+you|also|and)\s+)*"
    rf"{_EN_VERB}\s+{_PRON_EN}(?:\s+down)?{_FOR_ME}[\s.!]*$", re.IGNORECASE)
_HI_V = (r"(?:याद\s*रख(?:ो|ना|ें|िए|ियेगा|ना|ियो)?|सेव\s*कर(?:ो|ना|दो|\s*दो|\s*लो|\s*देना)?|सहेज(?:ो|\s*लो|\s*दो)?|"
         r"नोट\s*कर(?:ो|ना|\s*लो|\s*लेना|\s*दो)?|स्टोर\s*कर(?:ो|\s*दो|\s*लो)?|मेमोरी\s*में\s*(?:सेव|डाल|रख)\w*(?:\s*(?:करो|दो|लो))?|"
         r"भूलना\s*मत|भूलना\s*नहीं)")
_GU_V = (r"(?:યાદ\s*રાખ(?:જો|ો|વું)?|સેવ\s*કર(?:ો|જો|વું|ી\s*લો|ી\s*દો)?|સાચવ(?:ો|જો|ી\s*લો|ી\s*રાખો)|"
         r"નોંધ\s*(?:કર(?:ો|જો|ી\s*લો|ી\s*રાખો)|રાખો)|સ્ટોર\s*કર(?:ો|જો|ી\s*લો)|મેમરીમાં\s*(?:સેવ|રાખ|નાખ)\w*(?:\s*કર\w*)?|"
         r"ભૂલતા\s*નહીં|ભૂલશો\s*નહીં)")
_ROMAN_V = (r"(?:yaad\s*rakh(?:o|na|jo|ana|iye|iyega|iyo)?|yad\s*rakh(?:o|na|jo)|save\s*kar(?:o|na|\s*do|\s*lo|jo|\s*dena|\s*lena)?|"
            r"save\s*kari\s*(?:lo|do|dejo|lejo|nakho)|store\s*kar(?:o|\s*do|\s*lo|na)|store\s*kari\s*(?:lo|do|dejo)|"
            r"note\s*kar(?:o|na|\s*lo|\s*do|\s*lena|\s*dena)?|note\s*kari\s*(?:lo|do|lejo|dejo)|"
            r"(?:memory|yaadasht)\s*(?:me|mein|ma)\s*(?:save|rakh\w*|daal\w*|store|nakho)(?:\s*kar\w*)?|"
            r"dhyan\s*rakh(?:na|jo|o)|bhul(?:na|ta)\s+(?:mat|nahi|nahin))")
_INDIC_PRON = r"(?:ye|yeh|ise|isko|isse|aa|aane|aa\s+badhu|यह|ये|इसे|इसको|इसे\s+भी|आ|આ|આને|આ\s+બધું)"
_WORD_END = r"(?![\w\u0900-\u097F\u0A80-\u0AFF])"
_INDIC = re.compile(rf"(?<![\w\u0900-\u097F\u0A80-\u0AFF])(?:{_INDIC_PRON}\s+)?(?:{_HI_V}|{_GU_V}|{_ROMAN_V}){_WORD_END}"
                    r"(?:\s+(?:please|pls|na|ne|yaar|bhai))*", re.IGNORECASE)
_CONNECT = re.compile(r"^[\s:;,\-–—]*(?:(?:that|ki|ke|कि|કે)(?=[\s:,]|$)[\s:,]*)?|[\s:;,\-–—]+$", re.IGNORECASE)
_PRON_ONLY = re.compile(rf"^(?:{_PRON_EN}|{_INDIC_PRON}|please|pls|ok|okay|na|ne|yaar|bhai|for\s+me|me|now|memory|my\s+memory)?$", re.IGNORECASE)

_MEM_RECALL_ALL = re.compile(
    r"\bwhat\s+(?:all\s+)?(?:do|did|have)\s+(?:you|u)\s+(?:remember|recall|know\s+about\s+me|saved|stored|have\s+(?:saved|stored|noted))\b|"
    r"\b(?:show|list|display|tell|give)\s+(?:me\s+)?(?:all\s+)?(?:my\s+|the\s+|your\s+)?(?:memories|saved\s+(?:items|notes|facts|things)|"
    r"notes|memory|what\s+you\s+(?:remember|know|saved|stored))\b|"
    r"\bwhat(?:'s|\s+is|\s+do\s+you\s+have)\s+(?:in\s+)?(?:your\s+|my\s+)memory\b|\bwhat\s+do\s+you\s+know\s+about\s+me\b|"
    r"\b(?:tumhe|tumko|aapko|tame)\s+(?:kya\s+kya|shu\s+shu)\s+yaad\b|\bkya\s+kya\s+yaad\s+(?:hai|rakhte|rakhta|rakhti|rakhe)\b|\bshu\s+shu\s+yaad\s+che\b|"
    r"तुम्हें\s+क्या\s+क्या\s+याद|आपको\s+क्या\s+क्या\s+याद|तुम्हें\s+मेरे\s+बारे\s+में\s+क्या|"
    r"તમને\s+શું\s+શું\s+યાદ|તને\s+શું\s+શું\s+યાદ|મારા\s+વિશે\s+તમે\s+શું\s+જાણો", re.IGNORECASE)
_RECALL_QUESTION = re.compile(
    r"^\s*(?:do|did|can|could|will)\s+(?:you|u)\s+(?:remember|recall)\b(?!\s+(?:that|this|it)\b)|\bwhat\s+do\s+(?:you|u)\s+remember\b|"
    r"\byaad\s+hai\b|\byaad\s+che\b|याद\s+है\s*(?:क्या)?\s*[?]?\s*$|યાદ\s+છે", re.IGNORECASE)


def match_memory(text: str) -> Rule | None:
    """Memory save or list commands, with the command words anywhere around free-form data.

    Returns Rule("memory_save", {"fact": data}) or Rule("memory_save", {"ask": True}) when only the command was given,
    or Rule("memory_recall", {"all": True}) to list everything. Multi-line text is kept as written."""
    raw = text.strip()
    if not raw:
        return None
    flat = " ".join(raw.split())
    forget = mem_facts.forget_attribute(flat)
    if forget:
        return Rule("memory_forget", {"attribute": forget})
    has_file = _has_file_extension(flat)
    if _MEM_RECALL_ALL.search(flat) and not has_file:
        return Rule("memory_recall", {"all": True})
    targeted = _EN_TARGETED.search(raw)
    if _RECALL_QUESTION.search(flat) and not targeted:
        return None
    data = raw
    hit = False
    if targeted:
        data, hit = _EN_TARGETED.sub(" ", data), True
    if not (has_file and not targeted):
        m = _INDIC.search(data)
        if m:
            data, hit = _INDIC.sub(" ", data), True
        if not hit and not has_file:
            m_lead, m_tail = _EN_LEAD.match(data), _EN_TAIL.search(data)
            if m_lead and not re.match(r"^\s*(?:save|store)\b", data, re.IGNORECASE) and not data[m_lead.end():].strip().startswith("?"):
                data, hit = data[m_lead.end():], True
            elif m_tail:
                data, hit = data[:m_tail.start()], True
            elif m_lead and re.match(r"^\s*(?:save|store)\s+(?:this|that|it|these)\b", data, re.IGNORECASE):
                data, hit = data[m_lead.end():], True
    if not hit:
        return None
    data = _CONNECT.sub("", data).strip()
    data = _CONNECT.sub("", data).strip()
    if _PRON_ONLY.match(" ".join(data.split())):
        return Rule("memory_save", {"ask": True})
    return Rule("memory_save", {"fact": data})


# ---------------------------------------------------------------------------
# P1 fixes found with data/test_real.csv: unsupported device requests, names with spaces, content and
# folder-name extraction, recall questions, site names in Indic scripts. Tried before the older rule families.
# ---------------------------------------------------------------------------

_FILE_TOKEN = r"[\w\-]+\.[A-Za-z0-9]{1,5}"
_MULTI_FILE = rf"(?:[\w\-]+ ){{0,3}}{_FILE_TOKEN}"
_UNSUPPORTED_P1 = re.compile(
    r"\b(?:turn|switch|put)\s+(?:on|off)\b.{0,25}\b(?:wi-?fi|bluetooth|hotspot|airplane|flight\s+mode)\b|"
    r"\b(?:wi-?fi|bluetooth|hotspot)\b.{0,15}\b(?:on|off|band|bandh|chalu)\b|"
    r"^\s*(?:please\s+)?(?:un)?install\b|\bupdate\s+(?:windows|drivers?)\b|"
    r"\bformat\b.{0,20}\b(?:drive|disk|pendrive|usb)\b|"
    r"\b(?:transfer|send|pay)\b.{0,25}(?:\b(?:rupees|rs|money|paise|inr)\b|₹)|"
    r"(?:लैपटॉप|कंप्यूटर|कम्प्यूटर|पीसी|લેપટોપ|કમ્પ્યુટર|પીસી).{0,14}(?:बंद|रीस्टार्ट|शटडाउन|બંધ|રીસ્ટાર્ટ|શટડાઉન)|"
    r"\b(?:laptop|pc|computer)\b.{0,10}\b(?:bandh?|restart|shut\s*down|off)\b|"
    r"(?:ईमेल|मेल|मैसेज|संदेश|व्हाट्सएप|व्हाट्सऐप|ઇમેઇલ|ઈમેલ|મેસેજ|સંદેશ|વોટ્સએપ).{0,20}(?:भेज|મોકલ)|"
    r"\b(?:e-?mail|mail|message|sms|whatsapp)\b.{0,20}\b(?:bhej\w*|mokl\w*)\b", re.IGNORECASE)
_BOT_NAME_P1 = re.compile(
    r"\bwhat\s+(?:should|do|can|shall)\s+i\s+call\s+(?:you|u)\b|\b(?:your|ur)\s+name\b|\b(?:tumhara|aapka|tamaru|taru)\s+naam\b|"
    r"(?:तुम्हारा|आपका)\s+नाम|(?:તમારું|તારું)\s+નામ", re.IGNORECASE)
_MY_NAME_P1 = re.compile(r"\bwhat\s+do\s+(?:you|u)\s+call\s+me\b|\bhow\s+do\s+(?:you|u)\s+address\s+me\b", re.IGNORECASE)
_NIGHT_P1 = re.compile(r"^(?:शुभ\s+रात्रि|शुभ\s+रात्री|गुड\s+नाइट|shubh\s+ratri|good\s*nite|gn)[\s.!]*$", re.IGNORECASE)
_HAVE_FILE_P1 = re.compile(rf"^(?:is\s+there|do\s+i\s+have|have\s+i\s+got|kya\s+koi|koi)\b.*?\bfile\b.*?(?P<f>{_FILE_TOKEN})", re.IGNORECASE)
_TYPE_WORDS = {"pdf": ".pdf", "pdfs": ".pdf", "doc": ".doc", "docx": ".docx", "word": ".docx", "excel": ".xlsx", "xlsx": ".xlsx",
               "txt": ".txt", "text": ".txt", "csv": ".csv", "png": ".png", "jpg": ".jpg", "image": ".png", "photo": ".jpg"}
_TYPE_SEARCH_P1 = re.compile(r"\b(?:find|search|show|list|locate|dhund\w*|shodh\w*)\b.*?\b(?P<t>pdfs?|docx?|word|excel|xlsx|txt|text|csv|png|jpg|image|photo)\s+"
                             r"(?:files?|documents?)\b", re.IGNORECASE)
_READ_IN_P1 = re.compile(rf"^(?:whats|what's|what\s+is|wats)\s+(?:written\s+|there\s+|kept\s+)?(?:in|inside)\s+(?:the\s+)?(?:file\s+)?(?P<f>{_MULTI_FILE})[\s?.!]*$",
                         re.IGNORECASE)
_UPDATE_EN_P1 = re.compile(rf"^(?:please\s+)?(?:add|append|write|put|insert|type|note)\s+(?P<c>.+?)\s+(?:to\s+the\s+end\s+of|at\s+the\s+end\s+of|to|into|in)\s+"
                           rf"(?:the\s+)?(?:file\s+)?(?P<f>{_MULTI_FILE})[\s.!]*$", re.IGNORECASE)
_UPDATE_VERBS_IN = (r"(?:जोड़\s*दो|जोड़ो|लिख\s*दो|लिखो|jod\s+do|add\s+kar\w*(?:\s+do)?|likh\s+do|likho|umeri\s+do|umero|lakhi\s+do|lakho|"
                    r"ઉમેરી\s+દો|ઉમેરો|લખી\s+દો|લખો)")
_UPDATE_IN_P1 = re.compile(rf"^(?P<f>{_FILE_TOKEN})\s+(?:में|mein|me|ma|માં)\s+(?P<c>.+?)\s+{_UPDATE_VERBS_IN}[\s.!]*$", re.IGNORECASE)
_UPDATE_IN2_P1 = re.compile(rf"^(?P<f>{_FILE_TOKEN})\s+(?:में|mein|me|ma|માં)\s+{_UPDATE_VERBS_IN}\s+(?P<c>.+?)[\s.!]*$", re.IGNORECASE)
_FILE_OP_MULTI_P1 = re.compile(rf"^(?:please\s+)?(?P<v>delete|remove|erase|trash|read|open|show)\s+(?:the\s+|my\s+)?file\s+(?:named\s+|called\s+)?"
                               rf"(?P<f>{_MULTI_FILE})[\s.!]*$", re.IGNORECASE)
_FOLDER_NAAM_P1 = re.compile(r"(?P<n>[^\s]+(?: [^\s]+)?)\s+(?:नाम\s+का|नाम\s+की|નામનું|નામનો|નામનુ|naam\s+nu|naam\s+no|naam\s+ka|naam\s+ki)\s+"
                             r"(?:ek\s+)?(?:folder|फोल्डर|ફોલ્ડર)", re.IGNORECASE)
_SHUT_APP_P1 = re.compile(r"^(?:please\s+)?shut\s+(?!down\b)(?:the\s+|my\s+)?(?P<rest>.+?)[\s.!]*$", re.IGNORECASE)
_GOOGLE_P1 = re.compile(r"^(?:please\s+)?google\s+(?!drive\b|chrome\b|maps\b|docs\b|pe\b|par\b)(?P<q>.+?)[\s.!?]*$", re.IGNORECASE)
_INDIC_SITES = {"यूट्यूब": "youtube.com", "यूट्यूब": "youtube.com", "जीमेल": "gmail.com", "गूगल": "google.com", "फेसबुक": "facebook.com",
                "इंस्टाग्राम": "instagram.com", "યુટ્યુબ": "youtube.com", "યૂટ્યુબ": "youtube.com", "જીમેલ": "gmail.com", "ગૂગલ": "google.com",
                "ફેસબુક": "facebook.com", "ઇન્સ્ટાગ્રામ": "instagram.com"}
_INDIC_OPEN = re.compile(r"खोलो|खोल\s*दो|चालू\s+करो|ખોલો|ખોલી\s*(?:દો|આપો)|ચાલુ\s+કરો")
_FULL_P1 = re.compile(r"\b(?:disk|drive|storage|memory|ram)\b.{0,20}\b(?:full|bhar\w*)\b", re.IGNORECASE)
_SUBTRACT_P1 = re.compile(r"(\d+(?:\.\d+)?)\s+(?:me|mein|ma|में|માંથી|mathi)\s*(?:se|thi)?\s+(\d+(?:\.\d+)?)\s+(?:ghata\w*|kam\s+kar\w*|baad\s+kar\w*|घटा\w*|ઓછા\s+કર\w*)",
                          re.IGNORECASE)
_MY_Q_P1 = re.compile(r"^(?:when|where|what|which|who|whats|what's)\b(?:\s+[\w']+){0,3}?\s+my\s+(?P<thing>[\w']+)|^do\s+(?:you|u)\s+(?:know|have|remember)\s+my\s+(?P<thing2>[\w']+)",
                      re.IGNORECASE)
_NOT_MEMORY = {"name", "pc", "laptop", "computer", "system", "disk", "ram", "cpu", "memory", "storage", "screen", "clipboard", "reminder",
               "reminders", "sources", "source", "files", "file", "downloads", "documents", "desktop", "battery", "ip", "wifi", "uploaded",
               "notes", "pdf", "document", "alarm", "alarms"}
_SLOT_FILLER = re.compile(r"^(?:please\s+)?(?:call\s+it|name\s+it|named?|called|its|it\s+is|it's|the\s+name\s+is|file\s+name\s+is|naam|iska\s+naam|enu\s+naam)\s+"
                          r"|\s+(?:rakho|rakh\s+do|rakhjo|hai|che|please)[\s.!]*$", re.IGNORECASE)


def clean_slot_name(text: str) -> str:
    """Name given as the answer to 'Which file name?': drop 'call it', 'naam ... rakho', quotes and end punctuation."""
    t = " ".join(text.split()).strip("\"'“”‘’ ")
    for _ in range(2):
        t = _SLOT_FILLER.sub("", t).strip("\"'“”‘’ .!?")
    return t or text.strip()


def _strip_quotes(s: str) -> str:
    return s.strip().strip("\"'“”‘’").strip()


_READ_FILE_P5 = re.compile(rf"^(?P<f>{_FILE_TOKEN})\s+(?:को\s+|ko\s+|ne\s+|ને\s+)?(?:पढ़\S*|padh\w*|vanch\w*|વાંચ\S*|read|sunao|सुनाओ|સંભળાવ\S*)", re.IGNORECASE)
_TOLD_P5 = re.compile(r"^(?:maine|mene|me|मैंने|મેં)\s+(?:apne|mara|mari|maro|अपने|अपनी|મારા|મારી|મારો)?\s*.{1,40}?"
                      r"(?:ke\s+baare\s+m(?:e|ein)|vishe|के\s+बारे\s+में|વિશે)\s+(?:kya|shu|क्या|શું)\s+(?:bataya|kaha|kahyu|बताया|कहा|કહ્યું)",
                      re.IGNORECASE)


def match_p1(text: str) -> Rule | None:
    t = " ".join(text.split())
    m = _READ_FILE_P5.match(t)
    if m:
        return Rule("file_read", {"file": m.group("f")})
    if _TOLD_P5.match(t):
        return Rule("memory_recall")
    if re.fullmatch(r"(?:helo+|hel+o+w|hii+|hey+y|hlo+|hallo|namastey|namaste+)[\s!.]*", t, re.IGNORECASE):
        return Rule("greet")
    m = _SPECIAL_P2.match(t)
    if m:
        return Rule("special_folder_open", {"folder": " ".join(m.group("n").lower().split())})
    m = _NEW_FILE_WITH_P2.match(t)
    if m:
        return Rule("file_create", {"file": m.group("f")})
    if _SYS_REPORT_P2.search(t) and not _has_file_extension(t):
        return Rule("system_status")
    if _UNSUPPORTED_P1.search(t) and not _has_file_extension(t):
        return Rule("out_of_scope")
    if _MY_NAME_P1.search(t):
        return Rule("get_identity")
    if _BOT_NAME_P1.search(t) and not re.search(r"\bmy\s+name\b", t, re.IGNORECASE):
        return Rule("bot_identity")
    if _NIGHT_P1.match(t):
        return Rule("smalltalk", {"kind": "bye"})
    m = _UPDATE_EN_P1.match(t) or _UPDATE_IN_P1.match(t) or _UPDATE_IN2_P1.match(t)
    if m and _strip_quotes(m.group("c")):
        return Rule("file_update", {"file": m.group("f").strip(), "content": _strip_quotes(m.group("c"))})
    m = _FILE_OP_MULTI_P1.match(t)
    if m:
        intent = {"delete": "file_delete", "remove": "file_delete", "erase": "file_delete", "trash": "file_delete"}.get(m.group("v").lower(), "file_read")
        return Rule(intent, {"file": m.group("f").strip()})
    m = _READ_IN_P1.match(t)
    if m:
        return Rule("file_read", {"file": m.group("f").strip()})
    m = _HAVE_FILE_P1.match(t)
    if m:
        return Rule("file_search", {"file": m.group("f")})
    m = _TYPE_SEARCH_P1.search(t)
    if m and not _has_file_extension(t):
        return Rule("file_search", {"file": _TYPE_WORDS[m.group("t").lower()]})
    m = _FOLDER_NAAM_P1.search(t)
    if m and not _has_file_extension(m.group("n")):
        return Rule("folder_create", {"folder": m.group("n").strip()})
    m = _SHUT_APP_P1.match(t)
    if m:
        app = find_app_fuzzy(m.group("rest"))
        if app:
            return Rule("app_close", {"app": app})
    m = _GOOGLE_P1.match(t)
    if m:
        return Rule("web_open", {"url": "https://www.google.com/search?q=" + urllib.parse.quote_plus(m.group("q"))})
    if _INDIC_OPEN.search(t):
        for name, site in _INDIC_SITES.items():
            if name in t:
                return Rule("web_open", {"url": site})
    if _FULL_P1.search(t) and not _has_file_extension(t):
        return Rule("system_status")
    m = _SUBTRACT_P1.search(numwords.normalize_all(t))
    if m:
        return Rule("math", {"expr": f"{m.group(1)} - {m.group(2)}", "value": round(float(m.group(1)) - float(m.group(2)), 6)})
    m = _MY_Q_P1.match(t)
    if m and not _has_file_extension(t):
        thing = (m.group("thing") or m.group("thing2") or "").lower()
        if thing not in _NOT_MEMORY and not _STATUS_X.search(t) and not _TIME_X.search(t) and not _DATE_X.search(t):
            return Rule("memory_recall")
    return None


# ---------------------------------------------------------------------------
# Notebook sources: list, delete, summarise (P2)
# ---------------------------------------------------------------------------
_SUM_CUE = re.compile(r"\b(?:summar\w+|gist|overview|tl;?dr|key\s+takeaways|saar|saransh|saaransh|nichod)\b|(?<![ऀ-ॿ])सार(?![ऀ-ॿ])|सारांश|निचोड़|"
                      r"(?<![઀-૿])સાર(?![઀-૿])|સારાંશ|નિચોડ|"
                      r"\bkis\s+baare\s+m(?:e|ein)\b.{0,25}\bshort\b|\bshort\s+m(?:e|ein|a)\s+(?:bata\w*|kaho)\b", re.IGNORECASE)
_DOC_NOUN = re.compile(r"\b(?:files?|pdfs?|documents?|docs?|attach\w*|sources?|notebook|report|paper)\b|फाइल|दस्तावेज़|दस्तावेज|पीडीएफ|नोटबुक|सोर्स|"
                       r"ફાઇલ|દસ્તાવેજ|પીડીએફ|નોટબુક|સોર્સ", re.IGNORECASE)
_SRC_LIST = re.compile(
    r"\b(?:show|list|display|see)\b.{0,25}\b(?:sources?|uploaded\s+(?:documents?|files?)|attached\s+(?:documents?|files?))\b|"
    r"\b(?:which|what|how\s+many)\s+(?:sources?|documents?|files?)\s+(?:have|did|do)\s+i\s+(?:added|add|uploaded|upload|attached|attach|given|have)\b|"
    r"\b(?:what|which)\s+(?:files|documents|sources)\s+are\s+in\s+(?:my|this|the)\s+notebook\b|"
    r"\bsources?\b.{0,20}\b(?:batavo|batao|dikhao|dikha\s+do|ni\s+list|ki\s+list)\b|\bkaun\s+kaun\s+se\s+documents\b|\bkaya\s+documents\b|"
    r"(?:सोर्स|स्रोत).{0,15}(?:दिखाओ|बताओ)|कौन\s+से\s+दस्तावेज़\s+जोड़|(?:સોર્સ|સ્ત્રોત).{0,15}(?:બતાવો|કહો)|કયા\s+દસ્તાવેજો\s+ઉમેર", re.IGNORECASE)
_SRC_DELETE = re.compile(
    rf"^(?:please\s+)?(?:remove|delete|drop|forget|unlink)\s+(?:the\s+)?(?:source|uploaded\s+(?:file|document)|attached\s+(?:file|document)|document)\s+"
    rf"(?:named\s+|called\s+)?(?P<n>.+?)[\s.!]*$|"
    rf"^(?:please\s+)?(?:remove|delete|drop|take)\s+(?P<n2>{_MULTI_FILE})\s+(?:from|out\s+of)\s+(?:my\s+|the\s+|this\s+)?(?:sources|notebook)\b|"
    rf"(?P<n3>{_FILE_TOKEN})\s+(?:ko\s+|ne\s+|को\s+|ને\s+)?(?:sources?|notebook|सोर्स|नोटबुक|સોર્સ|નોટબુક)\S*\s+(?:se\s+|mathi\s+|से\s+|માંથી\s+)?"
    rf"(?:hata\w*|nikal\w*|kadh\w*|remove|delete|हटा|निकाल|કાઢ)|"
    rf"\b(?:source|सोर्स|સોર્સ)\s+(?P<n4>{_FILE_TOKEN})\s+(?:delete|remove|hata\w*|kadh\w*|डिलीट|हटा|ડિલીટ|કાઢ)", re.IGNORECASE)


def is_summary_request(text: str) -> bool:
    return bool(_SUM_CUE.search(text))


def match_sources(text: str) -> Rule | None:
    t = " ".join(text.split())
    m = _SRC_DELETE.search(t)
    if m:
        name = next(g for g in (m.group("n"), m.group("n2"), m.group("n3"), m.group("n4")) if g)
        return Rule("source_delete", {"name": name.strip().strip("\"'")})
    if _SUM_CUE.search(t) and _DOC_NOUN.search(t):
        f = FILE_RE.search(t)
        return Rule("source_summary", {"name": f.group(1)} if f else {})
    if _SRC_LIST.search(t):
        return Rule("source_list")
    if _IN_MY_DOC.search(t) and not _has_file_extension(t):
        return Rule("doc_question")
    return None


# A question that names the user's own document as the place to look.
_IN_MY_DOC = re.compile(r"\b(?:in|from|according\s+to|as\s+per|inside)\s+(?:my|the|this)\s+(?:[\w\-]+\s+){0,2}"
                        r"(?:pdf|document|notes|report|sources?|notebook|attachment)\b.{3,}", re.IGNORECASE)
_SPECIAL_P2 = re.compile(r"^(?:please\s+)?(?:open|show(?:\s+me)?|go\s+to|take\s+me\s+to)\s+(?:my\s+|the\s+)?(?P<n>recycle\s*bin|downloads|documents|desktop)"
                         r"(?:\s+folder)?[\s.!?]*$", re.IGNORECASE)
_SYS_REPORT_P2 = re.compile(r"\bsystem\s+(?:report|summary|check|details|overview|stats)\b", re.IGNORECASE)
_NEW_FILE_WITH_P2 = re.compile(rf"^(?:please\s+)?(?:new|create|make)\s+(?:a\s+)?(?:new\s+)?(?:text\s+)?file\s+(?:named\s+|called\s+)?(?P<f>{_FILE_TOKEN})\s+"
                               r"(?:with|containing|having)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Cowork (P4): processes, reminders, clipboard, and splitting multi-step requests
# ---------------------------------------------------------------------------
_PROC_LIST = re.compile(
    r"\b(?:running\s+(?:processes|programs|apps|tasks)|(?:processes|programs|apps)\s+(?:that\s+are\s+)?running|what(?:'s|\s+is)\s+running|"
    r"everything\s+(?:that\s+is\s+)?running|task\s*manager|process\s+list|list\s+(?:of\s+)?processes)\b|"
    r"\b(?:which|what)\s+(?:programs?|apps?|applications?|processe?s?)\b.{0,30}\b(?:ram|memory|cpu)\b|"
    r"\b(?:eating|hogging|using|consuming|uses|eats)\s+(?:the\s+)?(?:most|more|all\s+(?:the|my))\s+(?:ram|memory|cpu)\b|"
    r"\btop\s*\d*\s+(?:apps?|programs?|processe?s?)\b|\b(?:apps?|programs?|processe?s?)\s+by\s+(?:ram|memory|cpu)\b|"
    r"\bsabse\s+(?:zyada|jyada|adhik)\s+(?:ram|memory|cpu)\b|\b(?:ram|memory|cpu)\s+(?:sabse\s+)?(?:zyada|jyada)\s+(?:kaun|kon)\b|"
    r"\bkaun\s+(?:kaun\s+)?(?:se|si|sa)\s+(?:program|app|process)\w*\b.{0,25}\b(?:chal|ram|memory|kha)|"
    r"\b(?:kaya|kai|kayo)\s+(?:program|app|process)\w*\b.{0,30}\b(?:chal|chalu|ram|memory|vapr)|"
    r"\b(?:sauthi|sauthee)\s+(?:vadhare|vadhu)\s+(?:ram|memory)\b|\bprocess\w*\s+(?:dikhao|batavo|batao|list)\b|"
    r"कौन\s*(?:कौन\s*)?से\s+(?:प्रोग्राम|ऐप|प्रोसेस).{0,20}(?:चल|रैम)|(?:सबसे\s+ज्यादा|सबसे\s+ज़्यादा)\s+(?:रैम|मेमोरी)|"
    r"(?:कौन|कौन\s*सा|कौन\s*सी)\s+(?:ऐप|प्रोग्राम).{0,25}(?:रैम|मेमोरी)|"
    r"કયા\s+(?:પ્રોગ્રામ|એપ|પ્રોસેસ).{0,20}(?:ચાલી|રેમ)|(?:કઈ|કયો)\s+(?:એપ|પ્રોગ્રામ).{0,25}(?:રેમ|મેમરી)|સૌથી\s+વધુ\s+(?:રેમ|મેમરી)",
    re.IGNORECASE)
_PROC_SORT_CPU = re.compile(r"\bcpu\b|सीपीयू|સીપીયુ", re.IGNORECASE)
_TOP_N = re.compile(r"\btop\s*(\d{1,2})\b", re.IGNORECASE)
_KILL_EN = re.compile(
    r"^(?:please\s+)?(?:end\s+task(?:\s+for)?|force\s+(?:close|quit|stop)|kill|terminate|end|stop)\s+(?:the\s+)?(?:process\s+(?:with\s+)?(?:pid\s+|id\s+)?|"
    r"task\s+|pid\s+|program\s+)?(?P<t>[\w.\-]+(?:\.exe)?)(?:\s+(?:process|task))?\b(?P<tail>.*)$", re.IGNORECASE)
_KILL_CUE = re.compile(r"\bprocess\w*\b|\bpid\b|\bend\s+task\b|\bforce\s+(?:close|quit|stop)\b|\bterminate\b|\.exe\b|प्रोसेस|પ્રોસેસ",
                       re.IGNORECASE)
_KILL_IN = re.compile(
    r"^(?P<t>[\w.\-]+)\s+(?:ka|ki|ke|no|ni|nu|ના|નો|का|की)?\s*(?:process|प्रोसेस|પ્રોસેસ)\s+(?:ko\s+|ne\s+)?"
    r"(?:kill|band|bandh|khatam|end|बंद|ख़त्म|खत्म|બંધ|કિલ)\b|"
    r"^(?P<t2>[\w.\-]+(?:\.exe)?)\s+(?:प्रोसेस|પ્રોસેસ)\s+(?:बंद|ખતમ|બંધ)", re.IGNORECASE)
_HEAVIEST = re.compile(r"\b(?:kill|end|stop|terminate|close)\b.{0,15}\b(?:heaviest|biggest|largest|top)\b.{0,15}\b(?:process|program|app)", re.IGNORECASE)

_REM_CUE = re.compile(r"\bremind(?:er)?\b|\bremind\s+me\b|\balarm\b|\bwake\s+me\s+up\b|\byaad\s+dila\w*|\byaad\s+apav\w*|"
                      r"याद\s+दिला|रिमाइंडर|अलार्म|યાદ\s+અપાવ|રિમાઇન્ડર|એલાર્મ", re.IGNORECASE)
_REM_LIST = re.compile(r"\b(?:what|which|show|list|see|display|any)\b.{0,20}\breminders?\b|\breminders?\b.{0,20}\b(?:dikhao|batao|batavo|kya|kaun|list|today|for\s+today)\b|"
                       r"\bmy\s+reminders\b|\bmere\s+reminders\b|\bmara\s+reminders?\b|(?:रिमाइंडर|अलार्म).{0,15}(?:दिखाओ|बताओ)|"
                       r"(?:રિમાઇન્ડર|એલાર્મ).{0,15}(?:બતાવો|કહો)|\balarms?\b.{0,10}\b(?:set\s+hain|list|show)\b", re.IGNORECASE)
_REM_CANCEL = re.compile(r"\b(?:cancel|delete|remove|clear|stop|turn\s+off)\b.{0,25}\b(?:reminders?|alarms?)\b|"
                         r"\b(?:reminders?|alarms?)\b.{0,25}\b(?:cancel|delete|hata\w*|band|bandh|kadhi)\b|"
                         r"(?:रिमाइंडर|अलार्म).{0,20}(?:रद्द|हटा|कैंसिल|बंद)|(?:રિમાઇન્ડર|એલાર્મ).{0,20}(?:રદ|કાઢ|કેન્સલ|બંધ)", re.IGNORECASE)
_REM_ALL = re.compile(r"\ball\b|\bevery\b|\bbadha\b|\bsab\b|\bsaare\b|सब|सभी|બધા|બધાં", re.IGNORECASE)
_REM_ABOUT = re.compile(r"\b(?:about|for|of|wala|walo|valu|vala|nu|ka)\s+(?:the\s+)?(?P<q>.+?)\s*(?:reminder)?[\s.!]*$", re.IGNORECASE)

_CLIP = r"(?:clipboard|clip\s*board|क्लिपबोर्ड|ક્લિપબોર્ડ)"
_CLIP_WRITE = re.compile(
    rf"\bcopy\s+(?P<q1>[\"'“].+?[\"'”])\s+(?:to|on|onto|in|into)\s+(?:the\s+|my\s+)?{_CLIP}|"
    rf"^(?:please\s+)?(?:put|place|set|copy)\s+(?P<q2>.+?)\s+(?:on|in|to|into)\s+(?:the\s+|my\s+)?{_CLIP}|"
    rf"(?P<q3>[\"'“].+?[\"'”])\s+(?:ko\s+|ne\s+)?{_CLIP}\s*(?:pe|par|me|mein|ma|માં|में|पर)?\s+(?:copy|कॉपी|કોપી)", re.IGNORECASE)
_CLIP_READ = re.compile(rf"{_CLIP}|\bwhat\s+(?:did|have)\s+i\s+(?:just\s+)?cop(?:y|ied)\b|\blast\s+copied\b|\bwhat\s+i\s+copied\b", re.IGNORECASE)


def match_cowork(text: str) -> Rule | None:
    t = " ".join(text.split())
    m = _CLIP_WRITE.search(t)
    if m:
        q = next(g for g in (m.group("q1"), m.group("q2"), m.group("q3")) if g)
        return Rule("clipboard_write", {"text": q.strip().strip("\"'“”‘’")})
    if _CLIP_READ.search(t) and not re.search(r"\bcopy\b.+\bto\b", t, re.IGNORECASE):
        return Rule("clipboard_read")
    if _REM_CANCEL.search(t):
        if _REM_ALL.search(t):
            return Rule("reminder_cancel", {"all": True})
        m = _REM_ABOUT.search(re.sub(r"\b(?:cancel|delete|remove|clear|the|my|reminders?|alarms?)\b", " ", t, flags=re.IGNORECASE).strip())
        return Rule("reminder_cancel", {"query": (m.group("q") if m else "").strip()})
    if _REM_LIST.search(t):
        return Rule("reminder_list")
    if _REM_CUE.search(t):
        if re.match(r"^(?:please\s+)?remind\s+me\s+(?:what|who|where|which|when|of\s+my|about\s+my)\b", t, re.IGNORECASE):
            from adhyaksh.tools import when as _when
            if _when.parse(t).due is None:
                return Rule("memory_recall")  # "remind me what my sister likes" asks the memory
        return Rule("reminder_set")
    if _HEAVIEST.search(t):
        return Rule("process_kill", {"target": "heaviest"})
    m = _KILL_IN.match(t)
    if m:
        return Rule("process_kill", {"target": m.group("t") or m.group("t2")})
    m = _KILL_EN.match(t)
    if m and _KILL_CUE.search(t) and not _has_file_extension(m.group("t").replace(".exe", "")):
        target = m.group("t")
        pid = re.search(r"\bpid\s+(\d+)|\bprocess\s+(?:with\s+)?(?:pid\s+|id\s+)?(\d+)", t, re.IGNORECASE)
        if pid:
            target = pid.group(1) or pid.group(2)
        strong = re.search(r"process|\bpid\b|\btask\b|\.exe\b|प्रोसेस|પ્રોસેસ", t, re.IGNORECASE)
        if find_app(target) and not strong:
            return None  # an allow-listed app ("terminate paint"): closed through app_close
        if target.lower() not in ("process", "the", "it", "a", "task", "program", "listening"):
            return Rule("process_kill", {"target": target})
    if _PROC_LIST.search(t):
        n = _TOP_N.search(t)
        return Rule("process_list", {"sort": "cpu" if _PROC_SORT_CPU.search(t) else "memory", "top": int(n.group(1)) if n else 10})
    return None


# ---------------------------------------------------------------------------
# Multi-step requests: "create plan.txt and then open notepad", "screenshot lo aur phir notepad kholo"
# ---------------------------------------------------------------------------
_STRONG_SEP = re.compile(r"\s*(?:,\s*)?\b(?:and\s+then|then|after\s+that|afterwards|aur\s+phir|aur\s+fir|phir|fir|uske\s+baad|ane\s+pachi|"
                         r"pachi|tyar\s+pachi)\b\s*,?\s*|\s*(?:और\s+फिर|फिर|उसके\s+बाद|અને\s+પછી|પછી|ત્યાર\s+પછી)\s*", re.IGNORECASE)
_WEAK_SEP = re.compile(r"\s+(?:and|aur|ane|और|અને)\s+|\s*,\s+", re.IGNORECASE)
_ACTION_START = re.compile(
    r"^(?:please\s+)?(?:open|close|launch|start|create|make|new|delete|remove|read|show|list|take|tell|remind|set|copy|search|find|"
    r"write|add|save|remember|kill|end|check|give|screenshot|ek|usme|isme|ema|aama)\b|"
    r"(?:kholo|khol\s+do|banao|bana\s+do|band\s+kar\w*|likh\s+do|dikhao|batao|banavo|kholi\s+do|batavo|lo|le\s+lo)[\s.!]*$|"
    r"(?:खोलो|बनाओ|बंद\s+करो|लिखो|दिखाओ|बताओ|लो)[\s.!]*$|(?:ખોલો|બનાવો|બંધ\s+કરો|લખો|બતાવો|કહો|લો)[\s.!]*$", re.IGNORECASE)
_NON_ACTION = {"greet", "smalltalk", "unknown", "knowledge_question", "help", "bot_identity", "get_identity"}
_REF_UPDATE = re.compile(r"^(?:usme|usmein|isme|ismein|ema|aama|उसमें|इसमें|તેમાં|એમાં|in\s+it|into\s+it|to\s+it)\s+(?P<c>.+?)\s+"
                         r"(?:likh\s+do|likho|lakhi\s+do|lakho|jod\s+do|add\s+kar\s+do|लिख\s+दो|लिखो|जोड़\s+दो|લખી\s+દો|લખો)[\s.!]*$|"
                         r"^(?:write|add|put|append)\s+(?P<c2>.+?)\s+(?:in|into|to)\s+it[\s.!]*$", re.IGNORECASE)
_FOLDER_PLAIN = re.compile(r"^(?:please\s+)?(?:make|create)\s+(?:a\s+|an\s+)?(?:new\s+)?folder\s+(?P<n>[\w\- ]{1,40}?)[\s.!]*$|"
                           r"^(?:ek\s+)?(?:folder|फोल्डर|ફોલ્ડર)\s+(?P<n2>[\w\-]{1,40})\s+(?:banao|bana\s+do|banavo|banavi\s+do|बनाओ|બનાવો)[\s.!]*$",
                           re.IGNORECASE)


_FILE_MAKE_IN = re.compile(rf"^(?:ek\s+)?(?:file\s+)?(?P<f>{_FILE_TOKEN})\s+(?:file\s+)?(?:banao|bana\s+do|banavo|banavi\s+do|create\s+karo|"
                           r"बनाओ|बना\s+दो|બનાવો|બનાવી\s+દો)[\s.!]*$", re.IGNORECASE)


def understand_step(text: str) -> Rule | None:
    """Rules for one step of a multi-step request, including 'write X in it' about the file made in an earlier step."""
    t = " ".join(text.split()).strip(" ,.")
    m = _REF_UPDATE.match(t)
    if m:
        return Rule("file_update", {"reference": True, "content": (m.group("c") or m.group("c2")).strip().strip("\"'“”")})
    m = _FILE_MAKE_IN.match(t)
    if m:
        return Rule("file_create", {"file": m.group("f")})
    m = _FOLDER_PLAIN.match(t)
    if m and not _has_file_extension(t):
        return Rule("folder_create", {"folder": (m.group("n") or m.group("n2")).strip()})
    return understand(t)


def split_steps(text: str) -> list[tuple[str, "Rule"]] | None:
    """Split a request into two or more steps when every part is a recognised command. Returns None otherwise.
    A plain 'and' only splits when the next part starts like a new command, so 'tea and coffee' stays whole."""
    t = " ".join(text.split())
    if len(t) > 300 or "\n" in text or match_create_with_content(t):
        return None
    parts = [p for p in _STRONG_SEP.split(t) if p and p.strip(" ,.")]
    pieces: list[str] = []
    for p in parts:
        sub = _WEAK_SEP.split(p)
        if len(sub) > 1 and all(_ACTION_START.search(s.strip()) for s in sub[1:]):
            pieces.extend(sub)
        else:
            pieces.append(p)
    pieces = [p.strip(" ,.") for p in pieces if p.strip(" ,.")]
    if len(pieces) < 2 or len(pieces) > 5:
        return None
    steps = []
    for p in pieces:
        r = understand_step(p)
        if r is None or r.intent in _NON_ACTION:
            return None
        steps.append((p, r))
    return steps
