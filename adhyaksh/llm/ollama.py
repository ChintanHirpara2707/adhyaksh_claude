"""Optional local provider: Ollama (free, runs on this computer, nothing leaves the machine)."""
from __future__ import annotations

from adhyaksh.llm.base import Provider

URL = "http://127.0.0.1:11434/api/generate"
CHAT_URL = "http://127.0.0.1:11434/api/chat"

# The offline model: small enough for a laptop with little free disk (at most 1.5 GB). Download sizes from the
# Ollama library pages (checked 2026-12-08); the name is the "ollama_model" setting.
DEFAULT_MODEL = "llama3.2:1b"
KEEP_ALIVE = "30m"  # keep the model loaded between questions (Ollama unloads it after 5 minutes by default)
MAX_MODEL_GB = 1.5
MODEL_SIZES_GB = {
    "llama3.2:1b": 1.3,
    "qwen2.5:1.5b": 0.99,
    "qwen2.5:0.5b": 0.4,
    "gemma3:1b": 0.82,
    "llama3.2:3b": 2.0,
    "qwen2.5:3b": 1.9,
}


def model_name() -> str:
    from adhyaksh import config
    return (config.get("ollama_model") or DEFAULT_MODEL).strip()


def download_size(name: str | None = None) -> str:
    """'about 1.3 GB' for a known model, else a note that the size is unknown (shown before pulling)."""
    gb = MODEL_SIZES_GB.get((name or model_name()).casefold())
    return f"about {gb:.1f} GB" if gb is not None else "size unknown (see ollama.com/library)"


def too_big(name: str | None = None) -> bool:
    """True for a known model larger than MAX_MODEL_GB (the offline model must stay small)."""
    gb = MODEL_SIZES_GB.get((name or model_name()).casefold())
    return gb is not None and gb > MAX_MODEL_GB


# Small-model settings (B2): a short context, a cap on the reply length, low temperature for steady answers.
NUM_CTX = 2048
MAX_PREDICT = 384
TEMPERATURE = 0.3


def options(max_tokens: int) -> dict:
    return {"num_predict": min(int(max_tokens), MAX_PREDICT), "num_ctx": NUM_CTX, "temperature": TEMPERATURE}


def is_small(name: str | None = None) -> bool:
    """A known offline model of 1.5 GB or less (gets the short prompt and tool list)."""
    gb = MODEL_SIZES_GB.get((name or model_name()).casefold())
    return gb is not None and gb <= MAX_MODEL_GB


_WARM = {"started": False, "loaded": False}


def is_loaded() -> bool:
    """True once the offline model answered in this process (it then stays in memory for KEEP_ALIVE)."""
    return bool(_WARM.get("loaded"))


def mark_loaded() -> None:
    _WARM["loaded"] = True


def warm_up(force: bool = False) -> bool:
    """Load the offline model into memory with a one-token prompt, so the first real question is fast. Runs once per
    process (in a background thread, see warm_up_async). True when the model answered."""
    if _WARM["started"] and not force:
        return False
    _WARM["started"] = True
    from adhyaksh import net
    from adhyaksh.llm import base
    status = base.ollama_status()
    if not status["running"] or not is_pulled(status["models"]):
        return False
    try:
        net.post(URL, timeout=120.0, attempts=1, json={"model": model_name(), "prompt": "hi", "stream": False,
                                                      "keep_alive": KEEP_ALIVE, "options": {"num_predict": 1, "num_ctx": NUM_CTX}})
        mark_loaded()
        return True
    except Exception:
        return False


def warm_up_async() -> None:
    import threading
    if not _WARM["started"]:
        threading.Thread(target=warm_up, name="adhyaksh-warm-up", daemon=True).start()


def is_pulled(models: tuple[str, ...] | list[str], name: str | None = None) -> bool:
    """True when `name` (or name:latest) is among the pulled model names Ollama reports."""
    want = (name or model_name()).casefold()
    have = {m.casefold() for m in models}
    return want in have or f"{want}:latest" in have or (":" not in want and any(m.startswith(want + ":") for m in have))


def to_ollama_messages(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            out.append({"role": "assistant", "content": m.get("content") or "",
                        "tool_calls": [{"function": {"name": c["name"], "arguments": c.get("arguments") or {}}} for c in m["tool_calls"]]})
        elif m["role"] == "tool":
            out.append({"role": "tool", "content": m.get("content", ""), "tool_name": m.get("name", "")})
        else:
            out.append({"role": m["role"], "content": m.get("content", "")})
    return out


class OllamaProvider(Provider):
    name = "ollama"

    def _call(self, prompt: str, timeout: float) -> str:
        from adhyaksh import net

        r = net.post(URL, timeout=timeout, attempts=2,
                     json={"model": self.model(), "prompt": prompt, "stream": False, "keep_alive": KEEP_ALIVE,
                           "options": options(self.max_tokens)})
        return r.json().get("response", "")

    def _stream(self, prompt: str, timeout: float):
        """/api/generate with stream true: one JSON object per line, each with the next "response" piece."""
        import json

        from adhyaksh import net
        r = net.post(URL, timeout=max(timeout, 60.0), attempts=1, stream=True,
                     json={"model": self.model(), "prompt": prompt, "stream": True, "keep_alive": KEEP_ALIVE,
                           "options": options(self.max_tokens)})
        with r:
            for line in r.iter_lines(decode_unicode=True):
                if not line:
                    continue
                event = json.loads(line)
                if event.get("response"):
                    yield event["response"]
                if event.get("done"):
                    return

    def _chat(self, messages: list[dict], tools: list[dict], timeout: float) -> dict:
        from adhyaksh import net

        payload = {"model": self.model(), "messages": to_ollama_messages(messages), "stream": False,
                   "keep_alive": KEEP_ALIVE, "options": options(self.max_tokens)}
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
        r = net.post(CHAT_URL, timeout=max(timeout, 60.0), attempts=2, json=payload)  # local models can be slow to load
        message = r.json().get("message") or {}
        calls = []
        for i, c in enumerate(message.get("tool_calls") or []):
            fn = c.get("function") or {}
            args = fn.get("arguments") or {}
            calls.append({"id": f"call_{i}", "name": fn.get("name", ""), "arguments": args if isinstance(args, dict) else {}})
        return {"text": message.get("content") or "", "tool_calls": calls}
