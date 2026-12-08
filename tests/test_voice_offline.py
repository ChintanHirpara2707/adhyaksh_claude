"""Offline voice: speech switches from the browser engine to local faster-whisper by itself, or says what to install."""
from __future__ import annotations

from adhyaksh import config
from adhyaksh.llm import base as llm
from adhyaksh.voice import bridge, stt
from tests.helpers import fresh_env


def _net(monkeypatch, online: bool):
    monkeypatch.setattr(llm, "_probe_online", lambda: online)
    llm.forget_reachability()


def test_online_keeps_the_browser_engine(monkeypatch):
    fresh_env()
    _net(monkeypatch, True)
    monkeypatch.setattr(stt, "ready", lambda: True)
    assert stt.engine() == ("browser", "") and not stt.available()


def test_offline_switches_to_local_when_installed(monkeypatch):
    fresh_env()
    _net(monkeypatch, False)
    monkeypatch.setattr(stt, "ready", lambda: True)
    engine, note = stt.engine()
    assert engine == "local" and "on this laptop" in note and stt.available()
    assert bridge.component_config()["engine"] == "local"


def test_offline_without_the_local_model_says_what_to_do(monkeypatch):
    fresh_env()
    _net(monkeypatch, False)
    monkeypatch.setattr(stt, "installed", lambda: False)
    engine, note = stt.engine()
    assert engine == "browser" and "pip install faster-whisper" in note and "prefetch --whisper" in note
    assert bridge.component_config()["engineNote"] == note


def test_local_setting_wins_when_ready(monkeypatch):
    fresh_env()
    config.set_value("stt_engine", "local")
    monkeypatch.setattr(stt, "ready", lambda: True)
    assert stt.engine() == ("local", "")
