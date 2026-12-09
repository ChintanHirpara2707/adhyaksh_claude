"""Conversation titles: the topic in 2 to 5 words (rules, five language styles), saved after the first reply without
overwriting a rename, with an optional tiny model call. Offline."""
import re
import time

import pytest

from adhyaksh import db
from adhyaksh.chat import context, titles
from adhyaksh.llm import base as llm
from adhyaksh.llm import ollama
from tests.helpers import fresh_env

CASES = [  # (sentence, expected title)
    ("Can you please explain machine learning basics?", "Machine learning basics"),
    ("what is machine learning", "Machine learning"),
    ("tell me about photosynthesis in simple words", "Photosynthesis in simple words"),
    ("please increase the volume", "Increase volume"),
    ("Who is Sundar Pichai?", "Sundar Pichai"),
    ("How to make a pdf from word", "Make pdf from word"),
    ("create a plan file called plan.txt", "Create plan file plan.txt"),
    ("mane resume feedback do", "Resume feedback"),
    ("mujhe volume kam kar do", "Volume kam"),
    ("notepad kholo please", "Notepad kholo"),
    ("aaj ka mausam kaisa hai?", "Aaj mausam"),
    ("tame mane resume feedback api do", "Resume feedback"),
    ("shu che machine learning", "Machine learning"),
    ("मुझे मशीन लर्निंग के बारे में बताओ", "मशीन लर्निंग"),
    ("मशीन लर्निंग क्या है", "मशीन लर्निंग"),
    ("વોલ્યુમ ઓછો કરો", "વોલ્યુમ ઓછો"),
    ("મને રિઝ્યુમ વિશે ફીડબેક આપો", "રિઝ્યુમ ફીડબેક"),
    ("what is 12 * 7", "What is 12 * 7"),
]


@pytest.mark.parametrize("sentence,expected", CASES)
def test_rule_titles(sentence, expected):
    assert titles.topic_title(sentence) == expected


@pytest.mark.parametrize("sentence", [s for s, _ in CASES] + [
    "Can you please tell me how to write a very long essay about the history of the Roman empire?",
    "kya aap mujhe bata sakte ho ki kal ka mausam kaisa rahega mumbai mein"])
def test_titles_are_short_topics_not_the_sentence(sentence):
    t = titles.topic_title(sentence)
    assert 1 <= len(t.split()) <= 5
    assert not t.endswith("?") and not re.search(r"[\"'“”]", t)
    assert t[0].isupper() or not (t[0].isalpha() and t[0].isascii())
    if len(sentence.split()) > 5 or sentence.casefold().startswith(("please", "can you", "tell me", "mane", "mujhe")):
        assert t.casefold() != sentence.casefold().rstrip("?")


def test_never_empty_never_raises():
    assert titles.topic_title("") == "New chat" and titles.topic_title("???") == "New chat"
    assert titles.topic_title("please") == "Please"  # nothing but filler: kept rather than empty


def test_old_long_titles_are_shortened_without_a_model():
    long = "Can you please explain how the internal combustion engine works in a car"
    assert len(titles.shorten(long).split()) <= 5
    assert titles.shorten("Volume control") == "Volume control"


def test_model_answers_are_cleaned():
    assert titles.clean_model_title('"Machine learning basics."\nExtra') == "Machine learning basics"
    assert titles.clean_model_title("Title: Volume control") == "Volume control"
    assert titles.clean_model_title("") == "" and titles.clean_model_title(" ".join(["w"] * 20)) == ""


def _chat(first, reply="ok", title="Chat"):
    cid = context.new_conversation(title)
    context.save_message(cid, "user", first)
    context.save_message(cid, "assistant", reply)
    return cid


def _title(cid):
    return db.query_one("SELECT title FROM conversations WHERE id = ?", (cid,))["title"]


def test_auto_title_names_an_unnamed_chat_and_never_overwrites_a_rename():
    fresh_env()
    cid = _chat("please increase the volume")
    assert titles.auto_title(cid, background=False) == "Increase volume" and _title(cid) == "Increase volume"
    assert titles.auto_title(cid, background=False) == ""  # already named
    renamed = _chat("what is machine learning", title="My notes")
    assert titles.auto_title(renamed, background=False) == "" and _title(renamed) == "My notes"


def test_a_notebook_name_wins_for_a_document_chat():
    fresh_env()
    from adhyaksh.rag import sources
    sources.create_notebook("Thesis papers")
    cid = _chat("summarise the files")
    context.get(cid).has_sources = True
    assert titles.auto_title(cid, background=False) == "Thesis papers"


class _Chain:
    def __init__(self, local):
        self.local = local


def _model_ready(monkeypatch, answer, local=False, loaded=True):
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "chain_names", lambda: ["ollama" if local else "groq"])
    monkeypatch.setattr(llm, "provider_is_local", lambda name=None: local)
    monkeypatch.setattr(ollama, "is_loaded", lambda: loaded)
    calls = []

    def ask(prompt, timeout=8.0, max_tokens=400):
        calls.append((prompt, max_tokens))
        return answer if not isinstance(answer, Exception) else (_ for _ in ()).throw(answer)
    monkeypatch.setattr(llm, "ask", ask)
    return calls


def test_the_model_improves_the_title_in_the_background(monkeypatch):
    from adhyaksh.result import Result
    fresh_env()
    monkeypatch.setattr(titles, "BACKGROUND", True)
    calls = _model_ready(monkeypatch, Result.success('"Volume control"'))
    cid = _chat("please increase the volume")
    assert titles.auto_title(cid) == "Increase volume"  # returns at once with the rule title
    for _ in range(50):
        if _title(cid) == "Volume control":
            break
        time.sleep(0.1)
    assert _title(cid) == "Volume control" and calls and calls[0][1] == 12 and "2 to 5 word" in calls[0][0]


def test_a_failed_model_call_keeps_the_rule_title(monkeypatch):
    from adhyaksh.result import Result
    fresh_env()
    _model_ready(monkeypatch, Result.failure("E_LLM_FAILED", "down"))
    cid = _chat("what is machine learning")
    titles.auto_title(cid, background=False)
    titles._refine(cid, "Machine learning", "what is machine learning", "ok")
    assert _title(cid) == "Machine learning"
    _model_ready(monkeypatch, RuntimeError("boom"))
    titles._refine(cid, "Machine learning", "q", "a")  # never raises
    assert _title(cid) == "Machine learning"


def test_a_rename_during_the_model_call_wins(monkeypatch):
    from adhyaksh.result import Result
    fresh_env()
    _model_ready(monkeypatch, Result.success("Other topic"))
    cid = _chat("what is machine learning")
    titles.auto_title(cid, background=False)
    db.execute("UPDATE conversations SET title = 'Mine' WHERE id = ?", (cid,))
    titles._refine(cid, "Machine learning", "q", "a")
    assert _title(cid) == "Mine"


def test_the_offline_model_is_not_loaded_just_for_a_title(monkeypatch):
    fresh_env()
    calls = _model_ready(monkeypatch, None, local=True, loaded=False)
    assert titles.model_title("hello there", "hi") == "" and calls == []
