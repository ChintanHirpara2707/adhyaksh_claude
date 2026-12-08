"""Service layer for the app shell (app.py): navigation groups, the sidebar status line and due reminders."""
from __future__ import annotations

from adhyaksh import config

# Sidebar sections, in order. Every page appears exactly once (tests/test_ui_polish.py checks this).
NAV: list[tuple[str, list[tuple[str, str]]]] = [
    ("Assistant", [("chat", "Chat"), ("voice", "Voice"), ("memory", "Memory")]),
    ("Tools", [("tools", "Tools"), ("vision", "Object Detection"), ("performance", "PC Performance")]),
    ("System", [("model_lab", "Model Lab"), ("activity", "Activity"), ("health", "Health"), ("settings", "Settings")]),
]


def pages() -> list[tuple[str, str]]:
    return [p for _, group in NAV for p in group]


def warm_up_offline_model() -> None:
    """Start loading the offline model in the background (never blocks the page; does nothing without Ollama)."""
    from adhyaksh.llm import ollama
    ollama.warm_up_async()


def status() -> list[str]:
    """Short lines for the bottom of the sidebar: where answers come from and whether anything may leave the PC."""
    from adhyaksh.llm import base as llm
    from adhyaksh.nlu import registry

    lines = []
    consent = config.get_bool("cloud_consent")
    names = llm.chain_names()  # the provider a question goes to first (cached reachability checks)
    if names and llm.provider_is_local(names[0]):
        lines.append(f"Language model: {names[0]} (on this PC)")
    elif names:
        lines.append(f"Language model: {names[0]} (cloud)")
    else:
        lines.append("Language model: off (rules and local models)")
    lines.append("Cloud use: allowed" if consent else "Private mode: nothing leaves this PC")
    try:
        lines.append("Intent model: ready" if registry.available() else "Intent model: not trained")
    except Exception:
        lines.append("Intent model: could not load")
    return lines


def due_reminders() -> list[dict]:
    from adhyaksh.tools import reminders
    return reminders.due()
