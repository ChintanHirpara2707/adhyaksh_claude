"""Tool calling with the small offline model: native calls when the model supports them, else the JSON path; a short
tool list. Ollama is mocked at the HTTP layer (net.post)."""
from __future__ import annotations

import json

import pytest
import requests

from adhyaksh import config, net
from adhyaksh.agent import native
from adhyaksh.agent import registry as tool_registry
from adhyaksh.llm import base as llm
from adhyaksh.llm import toolcall
from tests.helpers import fresh_env


class Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text = data, status, json.dumps(data)

    def json(self):
        return self._data


@pytest.fixture
def ollama(monkeypatch):
    fresh_env()
    monkeypatch.setattr(llm, "_probe_ollama", lambda: (True, ("llama3.2:1b",)))
    llm.forget_reachability()
    sent: list[dict] = []
    replies: list = []

    def post(url, **kw):
        sent.append(kw.get("json") or {})
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return Resp(item)

    monkeypatch.setattr(net, "post", post)
    return sent, replies


def test_auto_uses_the_running_offline_model_with_a_short_tool_list(ollama):
    assert toolcall.active_provider() == "ollama"
    tools = native._tools_for("cowork")
    names = {t["name"] for t in tools}
    assert names <= set(native.SMALL_MODEL_TOOLS) and len(tools) <= 12
    assert len(json.dumps(tools)) < len(json.dumps(tool_registry.schemas())) / 3  # much shorter prompt


def test_native_tool_call_with_the_small_model(ollama):
    sent, replies = ollama
    replies.append({"message": {"content": "", "tool_calls": [{"function": {"name": "app_open", "arguments": {"app": "notepad"}}}]}})
    tools = native._tools_for("cowork")
    res = toolcall.turn([{"role": "user", "content": "open notepad"}], tools)
    assert res.ok and res.data["strategy"] == "native"
    assert res.data["tool_calls"][0]["name"] == "app_open"
    assert "tools" in sent[0] and len(sent[0]["tools"]) == len(tools)


def test_json_path_when_the_model_rejects_tools(ollama):
    sent, replies = ollama
    rejected = requests.HTTPError("400")
    rejected.response = Resp({"error": "registry.ollama.ai/library/llama3.2:1b does not support tools"}, status=400)
    replies.append(rejected)
    replies.append({"message": {"content": json.dumps({"tool_calls": [{"name": "app_open", "arguments": {"app": "notepad"}}]})}})
    res = toolcall.turn([{"role": "user", "content": "open notepad"}], native._tools_for("cowork"))
    assert res.ok and res.data["strategy"] == "json" and res.data["tool_calls"][0]["name"] == "app_open"
    assert "tools" not in sent[1] and "TOOLS." in sent[1]["messages"][0]["content"]
    assert toolcall.capabilities().strategy == "json"  # learned for the next turns


def test_cloud_provider_keeps_every_tool(monkeypatch):
    fresh_env()
    config.set_value("llm_provider", "groq")
    config.set_value("cloud_consent", "true")
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real-0123456789")
    assert toolcall.active_provider() == "groq"
    assert len(native._tools_for("cowork")) == len(tool_registry.schemas())
