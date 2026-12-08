"""Prefetch (python -m adhyaksh.prefetch) and 'never download at demo time'. Network and model libraries are mocked."""
from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from PIL import Image

from adhyaksh import config, prefetch
from adhyaksh.llm import base as llm
from adhyaksh.vision import detector
from adhyaksh.voice import stt
from tests.helpers import fresh_env


class Chunks:
    def __init__(self, data: bytes):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, chunk_size=1):
        yield self.data


@pytest.fixture
def online(monkeypatch):
    fresh_env()
    monkeypatch.setattr(llm, "_probe_online", lambda: True)
    llm.forget_reachability()
    got = []

    def get(url, **kw):
        got.append(url)
        return Chunks(b"weights")
    from adhyaksh import net
    monkeypatch.setattr(net, "get", get)
    return got


def test_weights_go_outside_the_project(monkeypatch, tmp_path):
    monkeypatch.delenv("ADHYAKSH_MODELS_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    d = config.weights_dir()
    assert d == tmp_path / "ADHYAKSH" / "models"
    assert config.ROOT not in d.parents
    assert config.weights_dirs() == [d, config.ROOT / "models"]  # old files in the project are still read
    monkeypatch.setenv("ADHYAKSH_MODELS_DIR", str(tmp_path / "custom"))
    assert config.weights_dirs() == [tmp_path / "custom"] == [config.weights_dir()]


def test_yolo_smallest_by_default_and_skips_existing(online):
    args = prefetch.parse(["--yolo"])
    assert args.yolo_size == "n" and not args.whisper
    seen = []
    res = prefetch.run(args, report=seen.append)
    assert [r["state"] for r in res] == ["downloaded", "downloaded"]
    assert any("about 6 MB" in line for line in seen[:4])  # the size is shown before fetching
    assert (config.weights_dir() / "yolov8n.pt").read_bytes() == b"weights"
    assert not list(config.weights_dir().glob("*.part"))
    online.clear()
    res = prefetch.run(args, report=lambda s: None)
    assert [r["state"] for r in res] == ["present", "present"] and not online


def test_whisper_uses_a_small_model_and_the_weights_folder(online, monkeypatch):
    calls = []
    monkeypatch.setattr(stt, "installed", lambda: True)
    monkeypatch.setattr(stt, "fetch", lambda size: calls.append((size, str(stt.download_root()))))
    res = prefetch.run(prefetch.parse(["--whisper"]), report=lambda s: None)
    assert res[0]["state"] == "downloaded" and calls[0][0] == "base"
    assert calls[0][1].startswith(str(config.weights_dir()))
    prefetch.run(prefetch.parse(["--whisper", "--whisper-size", "tiny"]), report=lambda s: None)
    assert calls[-1][0] == "tiny"


def test_offline_prefetch_says_so(monkeypatch):
    fresh_env()
    llm.forget_reachability()
    lines = []
    res = prefetch.run(prefetch.parse(["--yolo"]), report=lines.append)
    assert res[0]["state"] == "failed" and any("Offline" in line for line in lines)
    assert prefetch.main(["--yolo"]) == 1


def test_ocr_needs_no_download(monkeypatch):
    fresh_env()
    from adhyaksh.vision import ocr
    monkeypatch.setattr(ocr, "installed", lambda: True)
    assert prefetch.ocr()[0]["state"] == "present"


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, format="PNG")
    return buf.getvalue()


def test_missing_yolo_model_says_so_and_never_downloads(monkeypatch):
    fresh_env()
    pytest.importorskip("ultralytics")
    monkeypatch.setattr(detector, "_MODELS", {})
    import ultralytics
    monkeypatch.setattr(ultralytics, "YOLO", lambda *a, **k: (_ for _ in ()).throw(AssertionError("would download")))
    err = detector.detect(_png())[0]["error"]
    assert "not on this computer" in err and "prefetch --yolo" in err


def test_present_smaller_yolo_model_is_used(monkeypatch):
    fresh_env()
    pytest.importorskip("ultralytics")
    monkeypatch.setattr(detector, "_MODELS", {})
    (config.weights_dir() / "yolov8n.pt").write_bytes(b"x")
    loaded = []
    import ultralytics
    monkeypatch.setattr(ultralytics, "YOLO", lambda path: loaded.append(Path(path).name) or object())
    detector._load_detection("balanced")  # yolov8s.pt is missing: the nano model that is present is used
    assert loaded == ["yolov8n.pt"]


def test_missing_speech_model_says_so(monkeypatch):
    fresh_env()
    monkeypatch.setattr(stt, "installed", lambda: True)
    res = stt.transcribe(b"RIFF")
    assert not res.ok and "prefetch --whisper" in res.message
    assert os.environ.get("ADHYAKSH_MODELS_DIR")  # tests never read the real model folders
