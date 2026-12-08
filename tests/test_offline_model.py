"""The offline model setting (Ollama), its size limit, and the model comparison script (all mocked)."""
from __future__ import annotations

from adhyaksh import config
from adhyaksh.llm import base as llm
from adhyaksh.llm import compare, ollama
from tests.helpers import fresh_env


def test_default_offline_model_is_small_and_a_setting():
    fresh_env()
    assert config.get("ollama_model") == "llama3.2:1b" == ollama.DEFAULT_MODEL
    assert ollama.download_size() == "about 1.3 GB" and not ollama.too_big()
    config.set_value("ollama_model", "qwen2.5:1.5b")
    assert ollama.model_name() == "qwen2.5:1.5b" and ollama.download_size() == "about 1.0 GB"
    assert ollama.too_big("llama3.2:3b") and "unknown" in ollama.download_size("some-model:7b")


def test_is_pulled_matches_tags():
    assert ollama.is_pulled(("llama3.2:1b",), "llama3.2:1b")
    assert ollama.is_pulled(("mistral:latest",), "mistral")
    assert not ollama.is_pulled(("llama3.2:3b",), "llama3.2:1b")


def test_compare_scores_script_and_words():
    replies = {"llama3.2:1b": "Delhi 7 blue 36 दिल्ली सात H2O દિલ્હી સાત ગાંધીનગર", "qwen2.5:1.5b": "I do not know"}
    rows = compare.compare(("llama3.2:1b", "qwen2.5:1.5b"), ask_fn=lambda m, q: replies[m])
    by = {r["model"]: r for r in rows}
    assert by["llama3.2:1b"]["score"] == 10 and by["qwen2.5:1.5b"]["score"] == 0
    assert not compare.score("hi", "Delhi", ("दिल्ली",))  # an English reply to a Hindi question does not count


def test_compare_needs_a_running_ollama(capsys):
    fresh_env()
    llm.forget_reachability()
    assert compare.main([]) == 2
    assert "not running" in capsys.readouterr().out
