"""Review readiness: one PASS or FAIL line per item, with the exact fix command for each FAIL.

    python -m adhyaksh.doctor        exit code 1 when a required item fails

Also shown on the Health page ("Review readiness"). Nothing here downloads anything or sends data online: the
internet check opens one connection and sends nothing; API keys are reported only as present or absent.
"""
from __future__ import annotations

import socket
import sys

from adhyaksh import config


def _row(name: str, ok: bool, detail: str, fix: str = "", required: bool = False) -> dict:
    return {"name": name, "ok": bool(ok), "result": "PASS" if ok else "FAIL", "detail": detail,
            "fix": "" if ok else fix, "required": required}


def _intent_models() -> dict:
    try:
        from adhyaksh.nlu import registry
        ok = registry.available()
    except Exception:
        ok = False
    return _row("Intent models", ok, "trained and active" if ok else "no trained intent model",
                "python -m adhyaksh.nlu.train --all", required=True)


def _database() -> dict:
    try:
        from adhyaksh import db
        status = db.query_one("PRAGMA integrity_check")
        ok = bool(status) and list(dict(status).values())[0] == "ok"
        detail = str(config.data_dir() / "adhyaksh.db") if ok else f"integrity check: {status}"
    except Exception as exc:
        ok, detail = False, f"could not open ({type(exc).__name__})"
    return _row("Database", ok, detail, "Close other copies of the app, then restore a backup from Settings, Your data.",
                required=True)


def _work_folder() -> dict:
    from pathlib import Path
    folder = Path(config.get("default_work_folder"))
    ok = folder.is_dir()
    if ok:
        try:
            probe = folder / ".adhyaksh_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            ok = False
    return _row("Work folder", ok, str(folder) if ok else f"{folder} is missing or read-only",
                f'mkdir "{folder}"', required=True)


def _internet() -> dict:
    from adhyaksh.llm import base
    ok = base.online(refresh=True)
    return _row("Internet", ok, "online" if ok else "offline (the app works offline; cloud models and Wikipedia wait)",
                "Optional: connect to Wi-Fi for cloud models.")


def _keys() -> list[dict]:
    from adhyaksh.llm import base
    rows = []
    for name, title in (("groq", "Groq"), ("gemini", "Gemini"), ("openai_compat", "OpenAI-compatible")):
        present = bool(base.api_key(name))
        rows.append(_row(f"{title} key", present,
                         "present" if present else "absent (optional)",
                         "Optional: add it in Settings, Language model."))
    return rows


def _any_key() -> bool:
    from adhyaksh.llm import base
    return any(base.api_key(n) for n in ("groq", "gemini", "openai_compat"))


def _ollama_required() -> bool:
    """The offline model is required unless a cloud provider can answer instead: a key with cloud use on, or a chosen
    provider that is not Ollama (and not "auto", which falls back to Ollama)."""
    from adhyaksh.llm import base
    if _any_key() and config.get_bool("cloud_consent"):
        return False
    return base.chosen() in ("ollama", base.AUTO)


def _consent() -> dict:
    on = config.get_bool("cloud_consent")
    if on:
        return _row("Cloud consent", True, "on (cloud providers with a key may be used)")
    if _any_key():
        return _row("Cloud consent", False, "off, but a cloud key is present so it is never used",
                    "Settings, turn on cloud use")
    return _row("Cloud consent", True, "off (private mode; no cloud key is set)")


def _ollama() -> list[dict]:
    from adhyaksh.llm import base, ollama
    need = _ollama_required()
    status = base.ollama_status(refresh=True)
    model = ollama.model_name()
    running = _row("Ollama running", status["running"], "running on 127.0.0.1:11434" if status["running"] else "not running",
                   "setup_offline.bat  (or start the Ollama app)", required=need)
    pulled = ollama.is_pulled(status["models"], model)
    model_row = _row(f"Offline model {model}", pulled, f"downloaded ({ollama.download_size(model)})" if pulled else
                     ("not downloaded" if status["running"] else "unknown: Ollama is not running"),
                     f"ollama pull {model}  (or setup_offline.bat)", required=need)
    rows = [running, model_row]
    if ollama.too_big(model):
        rows.append(_row("Offline model size", False, f"{model} is {ollama.download_size(model)}; the limit is 1.5 GB",
                         "Settings, Language model: set the offline model to llama3.2:1b", required=need))
    return rows


def _model_files() -> list[dict]:
    from adhyaksh.rag import embedder
    from adhyaksh.vision import detector, ocr
    from adhyaksh.voice import stt
    det = next((n for n in ("yolov8n.pt", "yolov8s.pt", "yolov8m.pt") if detector.present(n)), None)
    rows = [_row("Vision model (YOLOv8)", det is not None, det or "missing", "python -m adhyaksh.prefetch --yolo"),
            _row("Scene classifier", detector.present(detector.CLASSIFIER_MODEL), detector.CLASSIFIER_MODEL,
                 "python -m adhyaksh.prefetch --yolo")]
    size = stt.model_size()
    rows.append(_row(f"Speech model (whisper {size})", stt.ready(),
                     "installed" if stt.ready() else ("faster-whisper not installed" if not stt.installed() else "missing"),
                     ("pip install faster-whisper && " if not stt.installed() else "") +
                     f"python -m adhyaksh.prefetch --whisper --whisper-size {size if size in ('tiny', 'base') else 'base'}"))
    emb = embedder.installed() and embedder.model_present()
    rows.append(_row("Document search model", emb, "installed" if emb else "missing (keyword search is used instead)",
                     ("pip install fastembed && " if not embedder.installed() else "") + "python -m adhyaksh.prefetch --embed"))
    rows.append(_row("OCR (RapidOCR)", ocr.installed(), "installed (models bundled)" if ocr.installed() else "not installed",
                     "pip install rapidocr-onnxruntime"))
    return rows


def _microphone() -> dict:
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        ok = any(d.get("max_input_channels", 0) > 0 for d in devices)
        detail = "found" if ok else "no input device"
    except Exception:
        ok, detail = False, "unknown here (the browser asks for the microphone itself)"
    return _row("Microphone", ok, detail, "Plug in a microphone, or allow it in Windows Settings, Privacy, Microphone.")


def _port(in_console: bool) -> dict:
    port = int(config.get("console_port") or 8501)
    if in_console:
        return _row(f"Port {port}", True, "used by this console")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        free = s.connect_ex(("127.0.0.1", port)) != 0
    return _row(f"Port {port} free", free, "free" if free else "in use by another program",
                f"Close the other program on port {port}, or run: streamlit run app.py --server.port {port + 1}",
                required=True)


def checks(in_console: bool = False) -> list[dict]:
    """Every readiness item in display order. in_console: run from the app itself (port 8501 is ours)."""
    rows = [_intent_models(), _database(), _work_folder(), _internet()]
    rows += _keys()
    rows.append(_consent())
    rows += _ollama()
    rows += _model_files()
    rows += [_microphone(), _port(in_console)]
    return rows


def ready(rows: list[dict]) -> bool:
    return all(r["ok"] for r in rows if r["required"])


def main(argv: list[str] | None = None) -> int:
    rows = checks()
    width = max(len(r["name"]) for r in rows)
    for r in rows:
        line = f"{r['result']}  {r['name']:<{width}}  {r['detail']}" + ("  (required)" if r["required"] and not r["ok"] else "")
        print(line)
        if r["fix"]:
            print(f"      fix: {r['fix']}")
    ok = ready(rows)
    print("\nReview readiness: " + ("READY" if ok else "NOT READY (fix the required items above)"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
