"""Optional LLM providers over plain HTTPS. The app works fully without any key.

Replies can be streamed (Provider.stream, stream_ask) or returned whole (complete, ask); answers are cached per
prompt, except inside fresh() (Regenerate). API keys are read from the environment or a git-ignored .env file and
are never logged or stored in the database.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import urllib.parse
from abc import ABC, abstractmethod

import logging

from adhyaksh import config, logging_setup, persona
from adhyaksh.llm import cache
from adhyaksh.result import E_BLOCKED, E_NO_API_KEY, E_TIMEOUT, Result

PROVIDERS = {"groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY", "openai_compat": "OPENAI_COMPAT_API_KEY"}
CLOUD_ORDER = ("groq", "gemini", "openai_compat")  # "auto": cloud providers tried in this order (key + consent + online)
AUTO = "auto"
LOCAL_PROVIDERS = {"ollama"}  # run on this computer, no key, no cloud consent needed
LABELS = {"groq": "Groq", "gemini": "Gemini", "ollama": "the offline model", "openai_compat": "the OpenAI-compatible server"}
ONLINE_TTL, ONLINE_TIMEOUT = 30.0, 2.0  # the online and Ollama checks are cached for 30 s; each probe waits 2 s at most
OLLAMA_TAGS_URL = "http://127.0.0.1:11434/api/tags"
KEY_OPTIONAL = {"openai_compat"}  # a local OpenAI-compatible server (LM Studio, llama.cpp) needs no key
MAX_TOKENS = 400
ANSWER_TOKENS = 1024
ANSWER_TIMEOUT = 25.0
SYSTEM_PROMPT = (
    persona.STYLE + "\n"
    "Answer any question the user asks: facts, explanations, writing, coding, maths, advice, translation. "
    "You cannot browse the web or perform actions on the computer in this reply."
)
ENV_FILE = config.ROOT / ".env"
CUT_OFF_NOTE = "\n\n(The answer was cut off: the connection to the language model broke.)"
_FRESH = contextvars.ContextVar("adhyaksh_llm_fresh", default=False)


@contextlib.contextmanager
def fresh():
    """Inside this block answers are not read from the cache (Regenerate); new answers are still cached."""
    tok = _FRESH.set(True)
    try:
        yield
    finally:
        _FRESH.reset(tok)


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ENV_FILE, override=False)
    except ImportError:
        if ENV_FILE.exists():
            for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
                k, _, v = line.partition("=")
                if k.strip() and v.strip() and k.strip() not in os.environ:
                    os.environ[k.strip()] = v.strip()


def api_key(provider: str) -> str:
    if provider in LOCAL_PROVIDERS or provider not in PROVIDERS:
        return ""
    _load_env()
    return os.environ.get(PROVIDERS[provider], "").strip()


def mask(key: str) -> str:
    return ("*" * 8 + key[-4:]) if len(key) > 4 else ("*" * len(key))


def set_key(provider: str, key: str) -> None:
    """Write the key to the git-ignored .env file (never to the database or logs)."""
    var = PROVIDERS[provider]
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    lines = [ln for ln in lines if not ln.startswith(var + "=")] + [f"{var}={key.strip()}"]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[var] = key.strip()


def search_link(query: str) -> str:
    return "https://www.google.com/search?q=" + urllib.parse.quote(query)


class Provider(ABC):
    name = ""

    @abstractmethod
    def _call(self, prompt: str, timeout: float) -> str: ...

    max_tokens = MAX_TOKENS

    def complete(self, prompt: str, stream: bool = False, timeout: float = 8.0,
                 max_tokens: int = MAX_TOKENS) -> Result:
        """Timeout 8 s by default, one retry, cached per prompt. stream is accepted but not implemented."""
        import requests

        self.max_tokens = max_tokens
        model = self.model()
        hit = None if _FRESH.get() else cache.get(self.name, model, prompt)
        if hit is not None:
            return Result.success(hit)
        last = ""
        for _ in range(2):
            try:
                text = self._call(prompt, timeout).strip()
                if text:
                    cache.put(text, self.name, model, prompt)
                    return Result.success(text)
                last = "empty response"
            except requests.Timeout:
                last = "timeout"
            except requests.RequestException as exc:
                last = f"request failed ({type(exc).__name__})"
        code = E_TIMEOUT if last == "timeout" else "E_LLM_FAILED"
        logging_setup.event("llm_failed", logging.WARNING, provider=self.name, call="complete", reason=last)
        return Result.failure(code, f"The language model did not respond: {last}.")

    def model(self) -> str:
        return config.get(f"{self.name}_model")

    # ---- streaming ------------------------------------------------------------------------------------------
    def _stream(self, prompt: str, timeout: float):
        """Provider-specific: yield the reply in pieces as the model writes it."""
        raise NotImplementedError

    def stream(self, prompt: str, timeout: float = 25.0, max_tokens: int = MAX_TOKENS, use_cache: bool = True,
               whole_on_failure: bool = True):
        """Yield the reply piece by piece. If streaming fails before the first piece, the whole reply is fetched
        with complete() and yielded at once; if it breaks midway, the text so far stays and a short note follows.
        The finished reply is cached like complete().
        whole_on_failure=False (a provider chain with more providers after this one): when the provider cannot be
        reached, yield nothing at all, so the chain moves on at once instead of retrying or showing an error."""
        import requests

        self.max_tokens = max_tokens
        model = self.model()
        hit = cache.get(self.name, model, prompt) if use_cache else None
        if hit is not None:
            yield hit
            return
        parts: list[str] = []
        try:
            for piece in self._stream(prompt, timeout):
                if piece:
                    parts.append(piece)
                    yield piece
        except (NotImplementedError, requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            reason = "timeout" if isinstance(exc, requests.Timeout) else type(exc).__name__
            logging_setup.event("llm_stream_failed", logging.WARNING, provider=self.name, reason=reason,
                                after_pieces=len(parts))
            if not parts:
                if not whole_on_failure and isinstance(exc, requests.RequestException):
                    return  # unreachable, rate-limited or a bad key: the next provider gets the question
                with contextlib.nullcontext() if use_cache else fresh():
                    res = self.complete(prompt, timeout=timeout, max_tokens=max_tokens)  # fall back to a whole reply
                if res.ok or whole_on_failure:
                    yield res.data if res.ok else res.message
                return
            yield CUT_OFF_NOTE
            return
        text = "".join(parts).strip()
        if text:
            cache.put(text, self.name, model, prompt)
        else:
            with contextlib.nullcontext() if use_cache else fresh():
                res = self.complete(prompt, timeout=timeout, max_tokens=max_tokens)
            if res.ok or whole_on_failure:
                yield res.data if res.ok else res.message

    # ---- native tool calling -------------------------------------------------------------
    def _chat(self, messages: list[dict], tools: list[dict], timeout: float) -> dict:
        """Provider-specific call. Returns {"text": str, "tool_calls": [{"id", "name", "arguments": dict}]}."""
        raise NotImplementedError

    def chat(self, messages: list[dict], tools: list[dict] | None = None, timeout: float = 25.0,
             max_tokens: int = 1024) -> Result:
        """Chat with optional tools. Neutral message format: role system/user/assistant/tool; an assistant
        message may carry tool_calls; a tool message carries tool_call_id, name and content.
        Transient network errors are retried in net.py; an empty reply is asked for once more. A failure carries
        data {"status", "body", "failed_generation"} so the tool-calling layer can repair or switch strategy."""
        import requests

        self.max_tokens = max_tokens
        last, code, info = "", "E_LLM_FAILED", {}
        for attempt in range(2):
            try:
                out = self._chat(messages, tools or [], timeout)
                if out.get("text") or out.get("tool_calls"):
                    return Result.success(out)
                last = "empty response"
                continue
            except requests.Timeout:
                last, code = "timeout", E_TIMEOUT
            except requests.HTTPError as exc:
                status = getattr(exc.response, "status_code", 0)
                info = {"status": status, **_error_details(exc.response)}
                hint = {400: "the request was rejected (the model may not support tools)", 401: "the API key was rejected",
                        403: "access was denied", 404: "the model name was not found",
                        429: "the provider's rate limit was reached; try again shortly"}.get(status, f"HTTP {status}")
                last = hint
            except requests.ConnectionError:
                last = "could not connect (is the service running and the network available?)"
            except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
                last = f"unexpected response ({type(exc).__name__})"
            break
        logging_setup.event("llm_failed", logging.WARNING, provider=self.name, call="chat", reason=last,
                            status=info.get("status"))
        verb = "call failed" if info.get("status") else "did not respond"
        return Result.failure(code, f"The language model {verb}: {last}.", data=info)


def _error_details(response) -> dict:
    """Error body (shortened, secrets redacted) and, when the provider returns it, the model's rejected output."""
    try:
        payload = response.json()
    except Exception:
        payload = None
    err = payload.get("error") if isinstance(payload, dict) else None
    failed = err.get("failed_generation") if isinstance(err, dict) else None
    body = json.dumps(payload)[:600] if payload is not None else (getattr(response, "text", "") or "")[:600]
    return {"body": logging_setup.redact(body), "failed_generation": failed or ""}


def provider_is_local(name: str | None = None) -> bool:
    """Ollama always runs on this PC; an OpenAI-compatible server counts as local only at a loopback address."""
    name = config.get("llm_provider") if name is None else name
    if name in LOCAL_PROVIDERS:
        return True
    if name == "openai_compat":
        host = (urllib.parse.urlparse(config.get("openai_compat_url")).hostname or "").casefold()
        return host in ("127.0.0.1", "localhost", "::1")
    return False


def _instance(name: str) -> Provider | None:
    """The provider object when it is configured (key, or model name for the OpenAI-compatible server), else None.
    Says nothing about whether it may be used now (consent, network); see chain()."""
    if name == "ollama":
        from adhyaksh.llm.ollama import OllamaProvider
        return OllamaProvider()
    if name == "openai_compat":
        if not config.get("openai_compat_model") or not (provider_is_local(name) or api_key(name)):
            return None
        from adhyaksh.llm.openai_compat import OpenAICompatProvider
        return OpenAICompatProvider()
    if name not in PROVIDERS or not api_key(name):
        return None
    from adhyaksh.llm.gemini import GeminiProvider
    from adhyaksh.llm.groq import GroqProvider
    return {"groq": GroqProvider, "gemini": GeminiProvider}[name]()


# ---- reachability checks (cached) ------------------------------------------------------------------------------------
_ONLINE = {"at": 0.0, "value": False}
_OLLAMA = {"at": 0.0, "value": False, "models": ()}


def _probe_online() -> bool:
    """One TCP connection to a public DNS server (no data is sent). False on any error."""
    import socket
    try:  # one host, one ONLINE_TIMEOUT: an offline page never waits longer than that
        socket.create_connection(("1.1.1.1", 53), timeout=ONLINE_TIMEOUT).close()
        return True
    except OSError:
        return False


def online(refresh: bool = False) -> bool:
    """True when the internet is reachable. Cached for ONLINE_TTL seconds; one probe waits ONLINE_TIMEOUT at most."""
    import time
    now = time.monotonic()
    if refresh or not _ONLINE["at"] or now - _ONLINE["at"] > ONLINE_TTL:
        _ONLINE.update(at=now, value=_probe_online())
    return bool(_ONLINE["value"])


def _probe_ollama() -> tuple[bool, tuple[str, ...]]:
    """(running, names of the models pulled) from Ollama's /api/tags on this computer."""
    try:
        import requests
        r = requests.get(OLLAMA_TAGS_URL, timeout=ONLINE_TIMEOUT)
        r.raise_for_status()
        return True, tuple(m.get("name", "") for m in (r.json().get("models") or []))
    except Exception:
        return False, ()


def ollama_status(refresh: bool = False) -> dict:
    """{"running": bool, "models": names pulled}. Cached for ONLINE_TTL seconds."""
    import time
    now = time.monotonic()
    if refresh or not _OLLAMA["at"] or now - _OLLAMA["at"] > ONLINE_TTL:
        running, models = _probe_ollama()
        _OLLAMA.update(at=now, value=running, models=models)
    return {"running": bool(_OLLAMA["value"]), "models": tuple(_OLLAMA["models"])}


def forget_reachability() -> None:
    """Probe again next time (after a provider failed to connect, or after setup)."""
    _ONLINE["at"] = 0.0
    _OLLAMA["at"] = 0.0


# ---- the provider chain ----------------------------------------------------------------------------------------------
def chosen() -> str:
    """The provider picked in Settings; "auto" (also for an empty legacy value) lets the chain decide."""
    name = config.get("llm_provider") or AUTO
    return name if name == AUTO or name in PROVIDERS or name in LOCAL_PROVIDERS else AUTO


def chain_names() -> list[str]:
    """Providers to try, in order, that may be used now:
    1. the provider chosen in Settings (a cloud one needs cloud_consent; it is tried even if the online check failed,
       because a failure moves on quickly);
    2. other cloud providers that have a key, only with cloud_consent and only when online;
    3. Ollama on this computer, when it is running (always tried when it is the chosen provider);
    The offline fallback (answer cache, FAQ, Wikipedia) is not a provider: callers use it when this list is empty or
    every provider failed."""
    first = chosen()
    consent = config.get_bool("cloud_consent")
    out: list[str] = []

    def usable_cloud(name: str) -> bool:
        return _instance(name) is not None and (provider_is_local(name) or consent)

    if first != AUTO:
        if first in LOCAL_PROVIDERS or usable_cloud(first):
            out.append(first)
    extras = [n for n in CLOUD_ORDER if n not in out and usable_cloud(n)]
    if extras:
        local_extras = [n for n in extras if provider_is_local(n)]
        cloud_extras = [n for n in extras if not provider_is_local(n)]
        out += local_extras + (cloud_extras if cloud_extras and online() else [])
    if "ollama" not in out and ollama_status()["running"]:
        out.append("ollama")
    return out


def providers() -> list[Provider]:
    return [p for p in (_instance(n) for n in chain_names()) if p is not None]


def get_provider() -> Provider | None:
    """The first provider of the chain (the one a question goes to first). When none can be used now, the provider
    chosen in Settings if it is configured (it may still lack consent: check available() before sending), else None."""
    chain = providers()
    if chain:
        return chain[0]
    return _instance(chosen()) if chosen() != AUTO else None


def is_local() -> bool:
    """True when the first usable provider runs on this computer. With none usable: whether the provider chosen in
    Settings is local ("auto" counts as local: nothing is sent anywhere)."""
    names = chain_names()
    if names:
        return provider_is_local(names[0])
    return chosen() == AUTO or provider_is_local(chosen())


def available() -> bool:
    """True when a language model can be used now: a running local model, or a keyed cloud provider with consent."""
    return bool(chain_names())


def label(name: str) -> str:
    return LABELS.get(name, name)


def _falls_through(res: Result) -> bool:
    """A failure the next provider may fix: timeout, no connection, rate limit, rejected or missing key, server error."""
    if res.error_code in (E_TIMEOUT, E_NO_API_KEY):
        return True
    info = res.data if isinstance(res.data, dict) else {}
    status = info.get("status") or 0
    if status in (401, 403, 429) or status >= 500:
        return True
    msg = (res.message or "").casefold()
    return not status and ("did not respond" in msg or "could not connect" in msg or "request failed" in msg)


def _no_model() -> Result:
    """Why no provider can be used: a keyed cloud provider chosen without consent is blocked (nothing is sent);
    otherwise no model is reachable."""
    first = chosen()
    if first != AUTO and not provider_is_local(first) and _instance(first) is not None             and not config.get_bool("cloud_consent"):
        return Result.failure(E_BLOCKED, "Cloud use is not enabled in Settings.")
    return Result.failure(E_NO_API_KEY, "No language model is reachable right now.")


def chat(messages: list[dict], tools: list[dict] | None = None, timeout: float = ANSWER_TIMEOUT,
         max_tokens: int = ANSWER_TOKENS) -> Result:
    """Tool-calling chat with the first provider of the chain that answers. A cloud provider is used only with
    consent and a key. A timeout, lost connection, rate limit or bad key moves on to the next provider silently."""
    chain = providers()
    if not chain:
        return _no_model()
    res = _no_model()
    for provider in chain:
        _announce(provider)
        res = provider.chat(messages, tools, timeout=timeout, max_tokens=max_tokens)
        if res.ok:
            _mark_answered(provider)
        if res.ok or not _falls_through(res):
            return res
        logging_setup.event("llm_fallthrough", provider=provider.name, call="chat")
        forget_reachability()
    return res


def iter_sse(response):
    """The JSON payloads of a server-sent-events response ("data: {...}" lines), stopping at [DONE]."""
    import json as _json
    for line in response.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            return
        yield _json.loads(payload)


NO_ANSWER = "No language model answered (none could be reached)."
FIRST_TOKEN_TIMEOUT = 6.0  # no first word within 6 s: say so and try the next provider of the chain
LOCAL_TIMEOUT = 120.0  # a local model may need time to load into memory the first time


def _announce(provider: Provider) -> None:
    """Tell the thinking indicator who is being asked (or that the offline model is loading)."""
    from adhyaksh import progress
    if provider.name == "ollama":
        from adhyaksh.llm import ollama
        if not ollama.is_loaded():
            progress.stage(progress.LOADING)
            return
    progress.asking(label(provider.name))


def _mark_answered(provider: Provider) -> None:
    if provider.name == "ollama":
        from adhyaksh.llm import ollama
        ollama.mark_loaded()


def _chain_stream(chain: list[Provider], prompt: str, timeout: float, max_tokens: int, use_cache: bool, fallback):
    """Pieces from the first provider that starts answering. Each provider streams in its own thread: when its first
    piece has not arrived within FIRST_TOKEN_TIMEOUT seconds and another provider follows, a note is shown and the
    next one is asked (the slow one is abandoned). The last provider is waited for (a local model may be loading).
    A provider that fails before its first piece hands over silently; one that breaks midway keeps its text and
    adds a short note. When every provider fails, fallback() (the offline last-resort answer) is yielded."""
    import queue
    import threading
    import time as _time

    from adhyaksh import progress
    for i, provider in enumerate(chain):
        last = i == len(chain) - 1
        _announce(provider)
        q: queue.Queue = queue.Queue()
        stop = threading.Event()
        limit = LOCAL_TIMEOUT if provider_is_local(provider.name) else max(timeout, FIRST_TOKEN_TIMEOUT)

        def produce(p=provider, q=q, stop=stop, limit=limit):
            try:
                for piece in p.stream(prompt, timeout=limit, max_tokens=max_tokens, use_cache=use_cache,
                                      whole_on_failure=False):
                    if stop.is_set():
                        return
                    q.put(("piece", piece))
            except Exception as exc:  # never let a provider error escape the thread
                logging_setup.event("llm_stream_failed", logging.WARNING, provider=p.name, reason=type(exc).__name__)
            finally:
                q.put(("end", None))

        ctx = contextvars.copy_context()
        threading.Thread(target=ctx.run, args=(produce,), name=f"adhyaksh-llm-{provider.name}", daemon=True).start()
        got, waited_note = False, False
        started = _time.monotonic()
        try:
            while True:
                wait = limit if got else FIRST_TOKEN_TIMEOUT
                try:
                    kind, piece = q.get(timeout=wait)
                except queue.Empty:
                    if got:  # stalled midway: keep what was written
                        yield CUT_OFF_NOTE
                        return
                    if not last:
                        progress.note(f"{label(provider.name).capitalize()} has not started answering after "
                                      f"{int(FIRST_TOKEN_TIMEOUT)} s; asking {label(chain[i + 1].name)} instead.")
                        break
                    if _time.monotonic() - started >= limit:
                        break
                    if not waited_note:
                        waited_note = True
                        progress.note(progress.explain(progress.LOADING if provider.name == "ollama" else progress.ASKING))
                    continue
                if kind == "end":
                    if got:
                        return
                    break
                if not got:
                    got = True
                    _mark_answered(provider)
                    progress.stage(progress.WRITING)
                yield piece
        finally:
            stop.set()  # the consumer stopped (cancel) or the provider was abandoned: the thread stops at its next piece
        logging_setup.event("llm_fallthrough", provider=provider.name, call="stream")
        forget_reachability()
    yield (fallback() if fallback is not None else "") or NO_ANSWER


def stream_ask(prompt: str, timeout: float = ANSWER_TIMEOUT, max_tokens: int = ANSWER_TOKENS,
               fallback=None) -> Result:
    """Like ask(), but the data is a generator of reply pieces, from the first provider of the chain that answers.
    fallback: a function returning the text to show when every provider fails."""
    chain = providers()
    if not chain:
        return _no_model()
    # The generator runs later (while the page shows it), so the "fresh" choice is taken now.
    return Result.success(_chain_stream(chain, prompt, timeout, max_tokens, not _FRESH.get(), fallback))


def ask(prompt: str, timeout: float = 8.0, max_tokens: int = MAX_TOKENS) -> Result:
    """Send a prompt to the first provider of the chain that answers (a cloud one only with consent and a key)."""
    chain = providers()
    if not chain:
        return _no_model()
    res = _no_model()
    for provider in chain:
        _announce(provider)
        res = provider.complete(prompt, timeout=timeout, max_tokens=max_tokens)
        if res.ok:
            _mark_answered(provider)
            return res
        logging_setup.event("llm_fallthrough", provider=provider.name, call="complete")
        forget_reachability()
    return res
