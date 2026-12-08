"""One-step offline AI setup (setup_offline.bat, Settings button). Subprocess, network and disk are mocked."""
from __future__ import annotations

import pytest

from adhyaksh import config
from adhyaksh.llm import base as llm
from adhyaksh.llm import setup
from tests.helpers import fresh_env


class Reply:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


@pytest.fixture
def env(monkeypatch, tmp_path):
    fresh_env()
    state = {"running": False, "models": (), "pulled": [], "popen": [], "answer": "READY"}
    monkeypatch.setattr(setup.shutil, "which", lambda name: "C:/Ollama/ollama.exe")
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (state["running"], state["models"]))
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "ollama-models"))
    monkeypatch.setattr(setup, "free_gb", lambda path: 10.0)
    monkeypatch.setattr(setup, "START_WAIT", 0.0)

    def popen(cmd, **kw):
        state["popen"].append(cmd)
        state["running"] = True

    def run(cmd, **kw):
        state["pulled"].append(cmd)
        state["models"] = (cmd[-1],)
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(setup.subprocess, "Popen", popen)
    monkeypatch.setattr(setup.subprocess, "run", run)
    from adhyaksh import net
    monkeypatch.setattr(net, "post", lambda url, **kw: Reply({"response": state["answer"]}))
    llm.forget_reachability()
    return state


def test_not_installed_gives_the_link(env, monkeypatch):
    monkeypatch.setattr(setup.shutil, "which", lambda name: None)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    res = setup.run()
    assert res["result"] == "FAIL" and setup.DOWNLOAD_LINK in res["steps"][0]["detail"]
    assert not env["pulled"] and not env["popen"]


def test_full_setup_starts_pulls_and_tests(env):
    seen = []
    res = setup.run(report=seen.append)
    assert res["result"] == "PASS", res
    assert env["popen"] and env["popen"][0][-1] == "serve"
    assert env["pulled"] == [["C:/Ollama/ollama.exe", "pull", "llama3.2:1b"]]
    assert [s["step"] for s in seen] == ["Ollama installed", "Ollama running", "Model downloaded", "Test question"]


def test_already_set_up_pulls_nothing(env):
    env["running"], env["models"] = True, ("llama3.2:1b",)
    res = setup.run()
    assert res["ok"] and not env["pulled"] and not env["popen"]


def test_empty_test_answer_fails(env):
    env["running"], env["models"], env["answer"] = True, ("llama3.2:1b",), ""
    res = setup.run()
    assert res["result"] == "FAIL" and res["steps"][-1]["step"] == "Test question"


def test_models_never_go_into_the_project(env, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODELS", str(config.ROOT / "models" / "ollama"))
    res = setup.run()
    assert res["result"] == "FAIL" and "outside" in res["steps"][-1]["detail"] and not env["pulled"]


def test_low_disk_stops_before_pulling(env, monkeypatch):
    env["running"] = True
    monkeypatch.setattr(setup, "free_gb", lambda path: 0.8)
    res = setup.run()
    assert res["result"] == "FAIL" and "GB free" in res["steps"][-1]["detail"] and not env["pulled"]


def test_too_big_model_is_refused(env):
    config.set_value("ollama_model", "llama3.2:3b")
    res = setup.run()
    assert res["result"] == "FAIL" and "1.5 GB" in res["steps"][-1]["detail"] and not env["pulled"]


def test_plan_shows_the_size_first(env):
    p = setup.plan()
    assert p["model"] == "llama3.2:1b" and p["size"] == "about 1.3 GB" and not p["inside_project"]
