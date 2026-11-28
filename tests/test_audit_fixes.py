"""Fixes from an audit of real chats (2026-11-28). Offline: no app is started and no model is called; files live in a
temporary work folder.
1. a question about a named file ("can you know X.docx file") was sent to file_create or file_delete;
2. a pending slot question swallowed the next sentence ("what is the capital of india" became a file to delete);
3. "create plan.txt with hello" created an empty file;
4. "my car is BMW" recalled the old value instead of updating it; "my full name is ..." was not saved."""
from pathlib import Path

import pytest

from adhyaksh import config
from adhyaksh.chat import context, engine, router
from adhyaksh.nlu import registry
from adhyaksh.rag import sources
from tests.helpers import fresh_env


def _work() -> Path:
    return Path(config.get("default_work_folder"))


def _say(cid: int, text: str) -> dict:
    return engine.handle_message(text, cid).data


# ---- 1. file questions never delete ------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["can you know X.docx file", "what does the file notes.txt say", "do you know about report.pdf",
                                  "tell me about plan.md", "what is notes.txt about", "notes.txt ke baare me kya likha hai"])
def test_file_questions_route_to_file_question(text):
    rule = router.understand(text)
    assert rule is not None and rule.intent == "file_question"


@pytest.mark.parametrize("text", ["delete notes.txt", "remove report.pdf", "notes.txt delete karo", "notes.txt hatao",
                                  "notes.txt kadhi nakho", "notes.txt हटाओ", "create notes.txt", "read notes.txt"])
def test_commands_are_not_file_questions(text):
    assert router.match_file_question(text) is None


def test_a_question_about_an_existing_file_adds_it_and_answers_with_a_citation():
    fresh_env()
    (_work() / "notes.txt").write_text("The meeting is on Friday at 10 am in room 4.", encoding="utf-8")
    cid = context.new_conversation()
    r = _say(cid, "can you know notes.txt file")
    assert r["intent"] == "file_question"
    assert "Added notes.txt" in r["reply"] and "Friday" in r["reply"] and "[1] notes.txt" in r["reply"]
    assert sources.find_source("notes.txt") is not None
    r = _say(cid, "what does notes.txt say about the meeting")
    assert "Friday" in r["reply"] and "[1]" in r["reply"] and "Added" not in r["reply"]  # indexed once
    assert (_work() / "notes.txt").exists()


def test_a_question_about_a_missing_file_says_so_and_creates_nothing():
    fresh_env()
    cid = context.new_conversation()
    r = _say(cid, "can you know X.docx file")
    assert r["intent"] == "file_question" and "could not find" in r["reply"]
    assert not (_work() / "X.docx").exists()


def test_the_classifier_alone_never_deletes(monkeypatch):
    fresh_env()
    (_work() / "budget.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(registry, "available", lambda: True)
    monkeypatch.setattr(registry, "predict", lambda text: ("file_delete", 0.99, 0.9))
    cid = context.new_conversation()
    r = _say(cid, "budget.txt is it still useful")
    assert r["intent"] != "file_delete" and not r.get("confirmation")
    assert (_work() / "budget.txt").exists()


@pytest.mark.parametrize("text", ["delete", "remove", "erase", "hatao", "mitao", "kadhi nakho", "हटाओ", "ડિલીટ"])
def test_delete_words_in_every_style(text):
    assert router.has_delete_word(text)


@pytest.mark.parametrize("text", ["can you know X.docx file", "what is the capital of india", "show notes.txt"])
def test_no_delete_word(text):
    assert not router.has_delete_word(text)


# ---- 2. a pending slot question takes only a name ------------------------------------------------------------------
def test_a_sentence_after_which_file_is_handled_normally_and_deletes_nothing():
    fresh_env()
    cid = context.new_conversation()
    assert _say(cid, "delete")["reply"] == "Which file name should I use?"
    r = _say(cid, "what is the capital of india")
    assert r["intent"] != "file_delete" and not r.get("confirmation")
    assert context.get(cid).pending_slot is None


def test_a_file_name_answers_the_pending_question():
    fresh_env()
    (_work() / "notes.txt").write_text("x", encoding="utf-8")
    cid = context.new_conversation()
    _say(cid, "delete")
    r = _say(cid, "notes.txt")
    assert r["intent"] == "file_delete" and r.get("confirmation")  # still needs a yes
    assert (_work() / "notes.txt").exists()


@pytest.mark.parametrize("word", ["no", "cancel", "never mind", "rehne do"])
def test_cancel_words_clear_the_pending_question(word):
    fresh_env()
    cid = context.new_conversation()
    _say(cid, "delete")
    r = _say(cid, word)
    assert "Cancelled" in r["reply"] and context.get(cid).pending_slot is None


def test_yes_is_not_a_file_name():
    fresh_env()
    cid = context.new_conversation()
    _say(cid, "delete")
    r = _say(cid, "yes")
    assert r["reply"] == "Which file name should I use?" and context.get(cid).pending_slot is not None


@pytest.mark.parametrize("word", ["yes", "no", "haan", "ના"])
def test_a_bare_yes_or_no_with_nothing_pending(word, monkeypatch):
    fresh_env()
    (_work() / "notes.txt").write_text("The meeting is on Friday.", encoding="utf-8")
    cid = context.new_conversation()
    _say(cid, "can you know notes.txt file")  # a notebook source exists, so a summary would be possible
    r = _say(cid, word)
    assert r["intent"] == "no_pending" and "nothing waiting" in r["reply"]


@pytest.mark.parametrize("text,ok", [("notes.txt", True), ("plan", True), ("C:/work/plan.txt", True), ("budget 2026.xlsx", True),
                                     ("what is the capital of india", False), ("yes", False), ("open chrome and play music", False),
                                     ("what is in notes.txt", False)])
def test_name_shapes(text, ok):
    assert engine._looks_like_name(text) is ok


# ---- 3. text given when a file is created is written -------------------------------------------------------------
@pytest.mark.parametrize("text,name,content", [
    ("create plan.txt with hello", "plan.txt", "hello"),
    ("create a file plan.txt and write hello in it", "plan.txt", "hello"),
    ("make plan.txt containing hello", "plan.txt", "hello"),
    ("create a file named list.txt with buy milk and eggs", "list.txt", "buy milk and eggs"),
    ("create notes.md with the text meeting at 10", "notes.md", "meeting at 10"),
])
def test_create_with_content_writes_the_text(text, name, content):
    fresh_env()
    cid = context.new_conversation()
    r = _say(cid, text)
    assert r["intent"] == "file_create"
    assert (_work() / name).read_text(encoding="utf-8") == content


def test_create_without_content_is_still_empty():
    fresh_env()
    cid = context.new_conversation()
    _say(cid, "create plan.txt")
    assert (_work() / "plan.txt").read_text(encoding="utf-8") == ""


# ---- 4. memory and identity ----------------------------------------------------------------------------------------
def test_a_new_value_replaces_the_stored_fact_and_says_so():
    fresh_env()
    cid = context.new_conversation()
    assert _say(cid, "my car is Audi")["reply"].startswith("Saved to memory")
    r = _say(cid, "my car is BMW")
    assert r["intent"] == "memory_save" and r["reply"].startswith("Updated in memory") and "Audi" in r["reply"]
    from adhyaksh.memory import store
    assert store.by_attribute("car")["value"] == "BMW"
    assert "BMW" in _say(cid, "what is my car")["reply"]


@pytest.mark.parametrize("text", ["my volume is low", "my laptop is slow", "my name is Priya", "my car is what?"])
def test_device_words_names_and_questions_are_not_facts(text):
    assert router.match_fact_statement(text) is None


@pytest.mark.parametrize("text", ["my full name is Chintan Hirpara", "my name is Chintan Hirpara"])
def test_the_full_name_is_saved(text):
    fresh_env()
    cid = context.new_conversation()
    r = _say(cid, text)
    assert r["intent"] == "set_identity"
    from adhyaksh.chat import identity
    assert identity.get_name() == "Chintan Hirpara"


def test_a_nickname_is_kept_as_given():
    fresh_env()
    cid = context.new_conversation()
    _say(cid, "call me Chintan sir")
    from adhyaksh.chat import identity
    assert identity.get_name() == "Chintan sir"


def test_the_general_prompt_lists_the_capabilities():
    fresh_env()
    from adhyaksh import persona
    cid = context.new_conversation()
    prompt = engine._general_prompt("which features do you have", cid)
    assert persona.CAPABILITIES in prompt


# ---- found by the full suite and the evals after the fixes above -------------------------------------------------
@pytest.mark.parametrize("text", ["stop listening", "stop talking", "stop chrome"])
def test_short_commands_that_start_with_stop_are_not_a_bare_no(text):
    fresh_env()
    cid = context.new_conversation()
    assert _say(cid, text)["intent"] != "no_pending"


def test_gujlish_bhusi_is_a_delete_word():
    assert router.has_delete_word("old.txt ne bhusi nakho")


def test_a_named_reply_with_call_it_is_a_name():
    assert engine._looks_like_name("call it my list")
