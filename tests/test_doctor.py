"""Review readiness (python -m adhyaksh.doctor and the Health page). Everything external is mocked or refused."""
from __future__ import annotations

from adhyaksh import config, doctor
from adhyaksh.llm import base as llm
from tests.helpers import fresh_env


def _by_name(rows):
    return {r["name"]: r for r in rows}


def test_every_item_is_listed_with_a_fix_for_each_fail(monkeypatch):
    fresh_env()
    rows = doctor.checks(in_console=True)
    names = [r["name"] for r in rows]
    for wanted in ("Intent models", "Database", "Work folder", "Internet", "Groq key", "Gemini key", "Ollama running",
                   "Vision model (YOLOv8)", "Microphone"):
        assert wanted in names, wanted
    assert any(n.startswith("Offline model ") for n in names) and any(n.startswith("Port ") for n in names)
    assert all(r["fix"] for r in rows if not r["ok"])  # every FAIL says what to run
    assert all(r["result"] in ("PASS", "FAIL") for r in rows)


def test_keys_are_present_or_absent_only(monkeypatch):
    fresh_env()
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real-0123456789")
    rows = _by_name(doctor.checks(in_console=True))
    assert rows["Groq key"]["detail"] == "present" and rows["Gemini key"]["detail"].startswith("absent")
    assert "0123456789" not in str(rows)  # never the value


def test_required_failure_gives_exit_code_1(monkeypatch, capsys):
    fresh_env()
    assert doctor.main([]) == 1  # no intent model and no Ollama in a fresh test folder
    out = capsys.readouterr().out
    assert "FAIL  Ollama running" in out and "fix: setup_offline.bat" in out and "NOT READY" in out


def test_ready_when_required_items_pass(monkeypatch):
    fresh_env()
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ("llama3.2:1b",)))
    llm.forget_reachability()
    from adhyaksh.nlu import registry
    monkeypatch.setattr(registry, "available", lambda: True)
    monkeypatch.setattr(doctor, "_port", lambda in_console: doctor._row("Port 8501 free", True, "free", required=True))
    rows = doctor.checks()
    assert doctor.ready(rows), [r for r in rows if r["required"] and not r["ok"]]
    monkeypatch.setattr(doctor, "checks", lambda in_console=False: rows)
    assert doctor.main([]) == 0


def test_a_big_offline_model_is_flagged(monkeypatch):
    fresh_env()
    config.set_value("ollama_model", "llama3.2:3b")
    rows = _by_name(doctor.checks(in_console=True))
    assert not rows["Offline model size"]["ok"] and "llama3.2:1b" in rows["Offline model size"]["fix"]


def test_ollama_is_optional_when_a_cloud_key_and_consent_are_on(monkeypatch):
    fresh_env()
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real-0123456789")
    config.set_value("cloud_consent", "true")
    rows = _by_name(doctor.checks(in_console=True))
    assert not rows["Ollama running"]["required"] and not rows["Offline model llama3.2:1b"]["required"]
    assert rows["Cloud consent"]["ok"]


def test_ollama_is_optional_when_the_provider_is_not_ollama(monkeypatch):
    fresh_env()
    config.set_value("llm_provider", "groq")
    assert not _by_name(doctor.checks(in_console=True))["Ollama running"]["required"]


def test_ollama_is_required_with_auto_and_no_cloud(monkeypatch):
    fresh_env()
    assert _by_name(doctor.checks(in_console=True))["Ollama running"]["required"]
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real-0123456789")  # key but no consent: cloud is unusable
    assert _by_name(doctor.checks(in_console=True))["Ollama running"]["required"]


def test_cloud_consent_line(monkeypatch):
    fresh_env()
    row = _by_name(doctor.checks(in_console=True))["Cloud consent"]
    assert row["ok"] and "private" in row["detail"]  # no key, consent off: nothing to fix
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real-0123456789")
    row = _by_name(doctor.checks(in_console=True))["Cloud consent"]
    assert not row["ok"] and row["fix"] == "Settings, turn on cloud use"
    config.set_value("cloud_consent", "true")
    assert _by_name(doctor.checks(in_console=True))["Cloud consent"]["ok"]
