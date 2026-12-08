"""One-step offline AI setup: check Ollama, start it, pull the small model, ask a test question.

    python -m adhyaksh.llm.setup          (setup_offline.bat runs this)

Each step returns {"step", "ok", "detail"}; the run ends with PASS or FAIL. The model goes where Ollama keeps models
(OLLAMA_MODELS if set, else Ollama's own folder in the user profile), never inside the project folder.
Nothing here runs in tests: subprocess, the network and the file system are mocked there.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from adhyaksh import config
from adhyaksh.llm import base, ollama

DOWNLOAD_LINK = "https://ollama.com/download"
TEST_PROMPT = "Reply with the single word READY."
START_WAIT = 20.0  # seconds to wait for "ollama serve" to answer
PULL_TIMEOUT = 3600.0


def ollama_exe() -> str | None:
    """Path of ollama.exe (PATH first, then the default per-user install folder), or None."""
    found = shutil.which("ollama")
    if found:
        return found
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    return str(local) if os.environ.get("LOCALAPPDATA") and local.exists() else None


def models_folder() -> Path:
    """Where Ollama stores models: OLLAMA_MODELS, else ~/.ollama/models."""
    return Path(os.environ.get("OLLAMA_MODELS") or (Path.home() / ".ollama" / "models"))


def _inside_project(path: Path) -> bool:
    try:
        path.resolve().relative_to(config.ROOT.resolve())
        return True
    except ValueError:
        return False


def free_gb(path: Path) -> float:
    p = path
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free / 1e9


def _step(step: str, ok: bool, detail: str) -> dict:
    return {"step": step, "ok": ok, "detail": detail}


def _wait_running(seconds: float) -> bool:
    end = time.monotonic() + seconds
    while True:  # checks at least once
        if base.ollama_status(refresh=True)["running"]:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(1.0)


def start(exe: str) -> bool:
    """Start "ollama serve" in the background (no window) and wait until it answers."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    return _wait_running(START_WAIT)


def pull(exe: str, model: str) -> tuple[bool, str]:
    proc = subprocess.run([exe, "pull", model], capture_output=True, text=True, timeout=PULL_TIMEOUT)
    if proc.returncode == 0:
        return True, f"{model} downloaded."
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["no details"]
    return False, f"ollama pull failed: {tail[0][:200]}"


def test_question(model: str) -> tuple[bool, str]:
    from adhyaksh import net
    try:
        r = net.post(ollama.URL, timeout=180.0, attempts=1,
                     json={"model": model, "prompt": TEST_PROMPT, "stream": False, "keep_alive": ollama.KEEP_ALIVE,
                           "options": {"num_predict": 8, "temperature": 0.0}})
        reply = (r.json().get("response") or "").strip()
    except Exception as exc:
        return False, f"the model did not answer ({type(exc).__name__})"
    return (True, f"the model answered: {reply[:40]}") if reply else (False, "the model gave an empty answer")


def plan() -> dict:
    """What setup will do, for the Settings page to show before it starts (size first)."""
    model = ollama.model_name()
    folder = models_folder()
    status = base.ollama_status(refresh=True)
    return {"model": model, "size": ollama.download_size(model), "too_big": ollama.too_big(model),
            "installed": ollama_exe() is not None, "running": status["running"],
            "pulled": ollama.is_pulled(status["models"], model), "folder": str(folder),
            "free_gb": round(free_gb(folder), 1), "inside_project": _inside_project(folder)}


def run(report=None) -> dict:
    """Run every step; report(step_dict) is called after each one. Returns {"ok": PASS or FAIL, "steps": [...]}."""
    steps: list[dict] = []

    def add(step: str, ok: bool, detail: str) -> bool:
        s = _step(step, ok, detail)
        steps.append(s)
        if report is not None:
            report(s)
        return ok

    def done() -> dict:
        ok = bool(steps) and all(s["ok"] for s in steps)
        base.forget_reachability()
        return {"ok": ok, "result": "PASS" if ok else "FAIL", "steps": steps}

    model = ollama.model_name()
    exe = ollama_exe()
    if not add("Ollama installed", exe is not None,
               exe or f"not installed. Download and install it from {DOWNLOAD_LINK}, then run this again."):
        return done()
    if ollama.too_big(model):
        add("Model size", False, f"{model} is {ollama.download_size(model)}; choose a model of 1.5 GB or less in Settings.")
        return done()
    folder = models_folder()
    if _inside_project(folder):
        add("Model folder", False, f"OLLAMA_MODELS points inside the project ({folder}); set it to a folder outside it.")
        return done()
    running = base.ollama_status(refresh=True)["running"] or start(exe)
    if not add("Ollama running", running, "running" if running else "could not start it. Open the Ollama app, then try again."):
        return done()
    if ollama.is_pulled(base.ollama_status(refresh=True)["models"], model):
        add("Model downloaded", True, f"{model} is already downloaded.")
    else:
        need = ollama.MODEL_SIZES_GB.get(model.casefold(), 1.5) + 0.5
        have = free_gb(folder)
        if have < need:
            add("Free disk space", False, f"{have:.1f} GB free in {folder}; {model} needs {ollama.download_size(model)} "
                                          "plus some room. Free some space or set OLLAMA_MODELS to another drive.")
            return done()
        ok, detail = pull(exe, model)
        if not add("Model downloaded", ok, detail):
            return done()
    ok, detail = test_question(model)
    add("Test question", ok, detail)
    return done()


def main() -> int:
    p = plan()
    print(f"Offline AI setup: model {p['model']} ({p['size']}), stored in {p['folder']} ({p['free_gb']} GB free).")
    result = run(report=lambda s: print(f"  {'PASS' if s['ok'] else 'FAIL'}  {s['step']}: {s['detail']}"))
    print(result["result"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
