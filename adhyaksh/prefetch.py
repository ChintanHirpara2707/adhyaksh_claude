"""Download the optional model files while online, so nothing is downloaded during a review.

    python -m adhyaksh.prefetch                     # everything below, smallest variants
    python -m adhyaksh.prefetch --yolo --whisper    # only these
    python -m adhyaksh.prefetch --whisper --whisper-size tiny --yolo-size s

--yolo     YOLOv8 detection weights (nano by default, about 6 MB) and the scene classifier (about 5 MB)
--whisper  faster-whisper speech model for offline voice (base by default, about 145 MB; tiny about 75 MB)
--embed    the multilingual embedding model for document search (about 240 MB)
--ocr      nothing to download: RapidOCR ships its models in the package; this only checks it is installed

Each item shows its size first and is skipped when already present. Files go to config.weights_dir()
(ADHYAKSH_MODELS_DIR, else %LOCALAPPDATA%\\ADHYAKSH\\models), never inside the project folder. The offline language
model is set up separately (setup_offline.bat). Exit code 1 when an item could not be fetched.
"""
from __future__ import annotations

import argparse
import sys

from adhyaksh import config

YOLO_URL = "https://github.com/ultralytics/assets/releases/download/v8.3.0/{name}"
YOLO_SIZES = {"n": ("yolov8n.pt", "about 6 MB"), "s": ("yolov8s.pt", "about 22 MB"), "m": ("yolov8m.pt", "about 50 MB")}
CLASSIFIER = ("yolov8n-cls.pt", "about 5 MB")
WHISPER_SIZES = ("tiny", "base")
EMBED_SIZE = "about 240 MB"


def _item(name: str, size: str, state: str, detail: str = "") -> dict:
    return {"name": name, "size": size, "state": state, "detail": detail}


def _download_file(url: str, dest) -> None:
    """Stream a file to dest (via a .part file, so a broken download never looks complete)."""
    from adhyaksh import net
    part = dest.with_suffix(dest.suffix + ".part")
    r = net.get(url, timeout=60.0, attempts=2, stream=True)
    with r, open(part, "wb") as fh:
        for chunk in r.iter_content(chunk_size=1 << 16):
            if chunk:
                fh.write(chunk)
    part.replace(dest)


def yolo(size: str = "n") -> list[dict]:
    from adhyaksh.vision import detector
    out = []
    for name, human in (YOLO_SIZES[size], CLASSIFIER):
        if detector.present(name):
            out.append(_item(name, human, "present"))
            continue
        try:
            _download_file(YOLO_URL.format(name=name), config.weights_dir() / name)
            out.append(_item(name, human, "downloaded"))
        except Exception as exc:
            out.append(_item(name, human, "failed", type(exc).__name__))
    return out


def whisper(size: str = "base") -> list[dict]:
    from adhyaksh.voice import stt
    name, human = f"faster-whisper {size}", stt.SIZES[size].split(",")[0]
    if not stt.installed():
        return [_item(name, human, "failed", "faster-whisper is not installed: pip install faster-whisper")]
    if stt.model_present(size):
        return [_item(name, human, "present")]
    try:
        stt.fetch(size)
        return [_item(name, human, "downloaded")]
    except Exception as exc:
        return [_item(name, human, "failed", type(exc).__name__)]


def embed() -> list[dict]:
    from adhyaksh.rag import embedder
    name = embedder.model_name().split("/")[-1]
    if not embedder.installed():
        return [_item(name, EMBED_SIZE, "failed", "fastembed is not installed: pip install fastembed")]
    if embedder.model_present():
        return [_item(name, EMBED_SIZE, "present")]
    ok, msg = embedder.download()
    return [_item(name, EMBED_SIZE, "downloaded" if ok else "failed", "" if ok else msg)]


def ocr() -> list[dict]:
    from adhyaksh.vision import ocr as ocr_mod
    if ocr_mod.installed():
        return [_item("RapidOCR", "bundled (about 24 MB, installed with the package)", "present")]
    return [_item("RapidOCR", "about 24 MB", "failed", "not installed: pip install rapidocr-onnxruntime")]


def plan(args) -> list[tuple[str, str]]:
    """(item, size) shown before anything is fetched."""
    from adhyaksh.voice import stt
    rows = []
    if args.yolo:
        rows += [(YOLO_SIZES[args.yolo_size][0], YOLO_SIZES[args.yolo_size][1]), CLASSIFIER]
    if args.whisper:
        rows.append((f"faster-whisper {args.whisper_size}", stt.SIZES[args.whisper_size].split(",")[0]))
    if args.embed:
        rows.append(("multilingual embeddings", EMBED_SIZE))
    if args.ocr:
        rows.append(("RapidOCR", "bundled, nothing to download"))
    return rows


def run(args, report=print) -> list[dict]:
    from adhyaksh.llm import base
    needs_net = args.yolo or args.whisper or args.embed
    report(f"Model folder: {config.weights_dir()}")
    for name, size in plan(args):
        report(f"  {name}: {size}")
    if needs_net and not base.online(refresh=True):
        report("Offline: prefetch needs the internet. Run it again while online, before the review.")
        return [_item("internet", "", "failed", "offline")]
    results: list[dict] = []
    if args.yolo:
        results += yolo(args.yolo_size)
    if args.whisper:
        results += whisper(args.whisper_size)
    if args.embed:
        results += embed()
    if args.ocr:
        results += ocr()
    for r in results:
        report(f"{r['state'].upper():<10} {r['name']} ({r['size']})" + (f": {r['detail']}" if r["detail"] else ""))
    return results


def parse(argv: list[str] | None = None):
    p = argparse.ArgumentParser(prog="python -m adhyaksh.prefetch", description=__doc__.split("\n\n")[0])
    p.add_argument("--yolo", action="store_true")
    p.add_argument("--whisper", action="store_true")
    p.add_argument("--embed", action="store_true")
    p.add_argument("--ocr", action="store_true")
    p.add_argument("--yolo-size", choices=list(YOLO_SIZES), default="n")
    p.add_argument("--whisper-size", choices=list(WHISPER_SIZES), default="base")
    args = p.parse_args(argv)
    if not (args.yolo or args.whisper or args.embed or args.ocr):
        args.yolo = args.whisper = args.embed = args.ocr = True
    return args


def main(argv: list[str] | None = None) -> int:
    results = run(parse(argv))
    return 1 if any(r["state"] == "failed" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
