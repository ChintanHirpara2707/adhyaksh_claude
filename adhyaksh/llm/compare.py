"""Compare small offline models on 10 short questions in English, Hindi and Gujarati.

    python -m adhyaksh.llm.compare                      # llama3.2:1b and qwen2.5:1.5b
    python -m adhyaksh.llm.compare llama3.2:1b gemma3:1b

Both models must already be pulled (this script never downloads). A reply scores a point when it is in the script
of the question (Devanagari for Hindi, Gujarati for Gujarati, Latin for English) and contains one of the expected
words. Prints the score and the average time per answer for each model; exit code 2 when Ollama is not running.
"""
from __future__ import annotations

import re
import sys
import time

# (language, question, any of these words counts as correct)
QUESTIONS = [
    ("en", "What is the capital of India? Answer in one word.", ("delhi",)),
    ("en", "How many days are in a week? Answer with a number.", ("7", "seven")),
    ("en", "What colour is the sky on a clear day? One word.", ("blue",)),
    ("en", "What is 12 times 3? Answer with a number.", ("36",)),
    ("hi", "भारत की राजधानी क्या है? एक शब्द में उत्तर दें।", ("दिल्ली",)),
    ("hi", "एक सप्ताह में कितने दिन होते हैं?", ("सात", "7")),
    ("hi", "पानी का रासायनिक सूत्र क्या है?", ("h2o", "एच2ओ")),
    ("gu", "ભારતની રાજધાની કઈ છે? એક શબ્દમાં જવાબ આપો.", ("દિલ્હી",)),
    ("gu", "એક અઠવાડિયામાં કેટલા દિવસ હોય છે?", ("સાત", "7", "૭")),
    ("gu", "ગુજરાતની રાજધાની કઈ છે?", ("ગાંધીનગર",)),
]
SCRIPTS = {"hi": re.compile(r"[ऀ-ॿ]"), "gu": re.compile(r"[઀-૿]"), "en": re.compile(r"[A-Za-z0-9]")}
DEFAULT_MODELS = ("llama3.2:1b", "qwen2.5:1.5b")


def score(lang: str, reply: str, expected: tuple[str, ...]) -> bool:
    text = (reply or "").casefold()
    return bool(SCRIPTS[lang].search(reply or "")) and any(w.casefold() in text for w in expected)


def ask(model: str, question: str, timeout: float = 120.0) -> str:
    from adhyaksh import net
    r = net.post("http://127.0.0.1:11434/api/generate", timeout=timeout, attempts=1,
                 json={"model": model, "prompt": question, "stream": False, "keep_alive": "10m",
                       "options": {"num_predict": 60, "num_ctx": 2048, "temperature": 0.2}})
    return r.json().get("response", "")


def compare(models: tuple[str, ...], ask_fn=ask) -> list[dict]:
    """[{"model", "score", "total", "by_lang": {lang: correct}, "avg_s"}] for each model."""
    out = []
    for model in models:
        correct, by_lang, times = 0, {"en": 0, "hi": 0, "gu": 0}, []
        for lang, q, expected in QUESTIONS:
            t0 = time.perf_counter()
            try:
                reply = ask_fn(model, q)
            except Exception:
                reply = ""
            times.append(time.perf_counter() - t0)
            if score(lang, reply, expected):
                correct += 1
                by_lang[lang] += 1
        out.append({"model": model, "score": correct, "total": len(QUESTIONS), "by_lang": by_lang,
                    "avg_s": round(sum(times) / len(times), 2)})
    return out


def main(argv: list[str] | None = None) -> int:
    from adhyaksh.llm import base
    models = tuple(argv if argv else DEFAULT_MODELS)
    status = base.ollama_status(refresh=True)
    if not status["running"]:
        print("Ollama is not running. Start it (or run setup_offline.bat), then try again.")
        return 2
    from adhyaksh.llm.ollama import is_pulled
    missing = [m for m in models if not is_pulled(status["models"], m)]
    if missing:
        print("Not pulled (this script never downloads): " + ", ".join(missing) + ". Run: ollama pull <name>")
        return 2
    for row in compare(models):
        print(f"{row['model']}: {row['score']}/{row['total']} (en {row['by_lang']['en']}/4, hi {row['by_lang']['hi']}/3, "
              f"gu {row['by_lang']['gu']}/3), {row['avg_s']} s per answer")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
