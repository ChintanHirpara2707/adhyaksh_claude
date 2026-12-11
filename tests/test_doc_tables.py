"""DOCX tables in document order, one line per row, section-aware chunks with the heading path, re-indexing of
older sources. The DOCX is built in code; offline TF-IDF only."""
from __future__ import annotations

import re

from adhyaksh import db
from adhyaksh.rag import answerer, chunker, loader
from tests.helpers import fresh_env

ROWS = [("Mixer", "2 years", "Surat"), ("Kettle", "1 year", "Vadodara"), ("Blender", "3 years", "Rajkot")]
LONG = " ".join(f"Sentence number {i} explains the installation procedure in some detail." for i in range(40))


def _docx(path, tables=True):
    from docx import Document
    d = Document()
    d.add_heading("Warranty policy", level=1)
    d.add_paragraph("Products are covered as listed below.")
    d.add_heading("Coverage table", level=2)
    if tables:
        t = d.add_table(rows=1, cols=3)
        for cell, text in zip(t.rows[0].cells, ("Product", "Warranty", "Service city")):
            cell.text = text
        for row in ROWS:
            for cell, text in zip(t.add_row().cells, row):
                cell.text = text
    d.add_paragraph("Claims need the original receipt.")
    d.add_heading("Installation", level=1)
    d.add_paragraph("Step one.", style="List Bullet")
    d.add_paragraph(LONG)
    d.save(path)


def test_table_rows_become_lines_in_document_order(tmp_path):
    f = tmp_path / "policy.docx"
    _docx(f)
    bl = loader.blocks(f)
    texts = [b[1] for b in bl]
    assert "Product: Mixer; Warranty: 2 years; Service city: Surat" in texts
    assert "Product: Blender; Warranty: 3 years; Service city: Rajkot" in texts
    assert texts.index("Products are covered as listed below.") < texts.index("Product: Mixer; Warranty: 2 years; Service city: Surat") \
        < texts.index("Claims need the original receipt.")  # the table sits between the two paragraphs
    assert all(b[0] == "Warranty policy > Coverage table" for b in bl if b[2] == "row")
    assert ("Installation", "- Step one.", "p") in bl and not any("Product Warranty" in t for t in texts)


def test_chunks_have_the_heading_path_and_never_cut_a_row_or_sentence(tmp_path):
    f = tmp_path / "policy.docx"
    _docx(f)
    chunks = chunker.chunk_blocks("policy.docx", loader.blocks(f))
    assert all(c.startswith("policy.docx > ") for _, c in chunks)
    table = [c for loc, c in chunks if loc == "Warranty policy > Coverage table"]
    assert table and all(len(c.split("\n", 1)[1]) <= chunker.MAX_CHARS for c in table)
    body = "\n".join(table)
    for row in ROWS:  # every row is present whole on a single line
        assert f"Product: {row[0]}; Warranty: {row[1]}; Service city: {row[2]}" in body.split("\n")
    long_parts = [c.split("\n", 1)[1] for loc, c in chunks if loc == "Installation" and "Sentence number" in c]
    assert len(long_parts) >= 2 and all(len(p) <= chunker.MAX_CHARS for p in long_parts)
    assert all(re.search(r"[.]$", p) for p in long_parts)  # every piece ends at a sentence end


def test_a_long_row_is_kept_whole():
    row = "Notes: " + "word " * 400
    out = chunker.chunk_blocks("d.docx", [("S", row.strip(), "row"), ("S", "Other: x", "row")])
    assert any(row.strip() in c for _, c in out) and len(out) == 2


def test_a_table_question_is_answered_with_a_citation_naming_the_heading(tmp_path):
    fresh_env()
    f = tmp_path / "policy.docx"
    _docx(f)
    assert loader.ingest(str(f)).ok
    a = answerer.answer("what is the warranty for the kettle").data
    assert a["found"] and "Warranty: 1 year" in a["answer"] and "Service city: Vadodara" in a["answer"]
    assert "policy.docx > Warranty policy > Coverage table" in a["answer"]
    assert "policy.docx >" not in a["answer"].split("Sources:")[0]  # the prefix line is not repeated in the body


def test_old_indexes_are_rebuilt_automatically(tmp_path):
    fresh_env()
    f = tmp_path / "policy.docx"
    _docx(f)
    doc_id = loader.ingest(str(f)).data["id"]
    db.execute("DELETE FROM doc_chunks WHERE document_id = ?", (doc_id,))  # an index made by the old chunker
    db.execute("INSERT INTO doc_chunks(document_id,chunk_index,page_or_section,text,method) VALUES(?,?,?,?,?)",
               (doc_id, 0, "Section 1", "Warranty policy Product Warranty Service city", "tfidf"))
    db.execute("UPDATE documents SET index_version = 0 WHERE id = ?", (doc_id,))
    a = answerer.answer("what is the warranty for the kettle").data  # retrieval re-indexes first
    assert a["found"] and "Warranty: 1 year" in a["answer"]
    row = db.query_one("SELECT index_version FROM documents WHERE id = ?", (doc_id,))
    assert row["index_version"] == loader.INDEX_VERSION


def test_weak_passages_are_offered_as_the_closest_three(tmp_path):
    fresh_env()
    f = tmp_path / "policy.docx"
    _docx(f)
    loader.ingest(str(f))
    a = answerer.answer("warranty of a rocket engine").data
    if not a["found"]:
        assert len(a["closest"]) <= 3
        text = answerer.closest_text(a["closest"])
        assert text.startswith("Closest passages found:") and "Sources:" in text


def test_plain_text_and_csv_blocks(tmp_path):
    t = tmp_path / "n.txt"
    t.write_text("First paragraph here.\n\nSecond paragraph there.", encoding="utf-8")
    assert [b[1] for b in loader.blocks(t)] == ["First paragraph here.", "Second paragraph there."]
    c = tmp_path / "p.csv"
    c.write_text("name,city\nAsha,Surat\nRavi,Rajkot\n", encoding="utf-8")
    assert [b[1] for b in loader.blocks(c)] == ["name: Asha; city: Surat", "name: Ravi; city: Rajkot"]


# ---- routing: the notebook goes first ----------------------------------------------------------------------------------
def _ask(text, cid=None):
    from adhyaksh.chat import context, engine
    return engine.handle_message(text, cid or context.new_conversation()).data


def _with_policy_doc(tmp_path):
    f = tmp_path / "policy.docx"
    _docx(f)
    assert loader.ingest(str(f)).ok


def test_a_question_goes_to_the_notebook_before_the_agent(tmp_path, monkeypatch):
    from adhyaksh.chat import engine
    fresh_env()
    _with_policy_doc(tmp_path)

    def agent_must_not_run(*a, **k):
        raise AssertionError("the notebook has to answer first")
    monkeypatch.setattr(engine.agent_native, "available", lambda: True)
    monkeypatch.setattr(engine.agent_native, "run", agent_must_not_run)
    r = _ask("what is the warranty for the kettle")
    assert r["intent"] == "doc_question" and "Warranty: 1 year" in r["reply"] and r["sources"]
    assert "Not found in your workspace" not in r["reply"]


def test_commands_are_not_taken_by_the_notebook(tmp_path, monkeypatch):
    from pathlib import Path

    from adhyaksh import config
    from adhyaksh.chat import context, engine
    fresh_env()
    _with_policy_doc(tmp_path)
    monkeypatch.setattr(engine.answerer, "answer",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("a command must not search the notebook")))
    cid = context.new_conversation()
    assert _ask("create notes.txt with buy milk", cid)["intent"] == "file_create"
    assert (Path(config.get("default_work_folder")) / "notes.txt").read_text(encoding="utf-8").strip() == "buy milk"
    assert _ask("remind me in 20 minutes to stretch", cid)["intent"] == "reminder_set"
    assert _ask("create a warranty file and open it", cid)["intent"] != "doc_question"


def test_without_sources_the_notebook_is_not_asked(monkeypatch):
    from adhyaksh.chat import engine
    fresh_env()
    monkeypatch.setattr(engine.answerer, "answer",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no sources: nothing to search")))
    assert _ask("hello there")["reply"]


def test_weak_passages_are_shown_when_nothing_else_answers(tmp_path, monkeypatch):
    from adhyaksh.chat import engine
    fresh_env()
    _with_policy_doc(tmp_path)
    monkeypatch.setattr(engine, "_llm_answer",
                        lambda text, *a, **k: engine._Reply("Not found in your workspace files or documents.", "knowledge_question"))
    monkeypatch.setattr(engine.registry, "predict", lambda t: ("knowledge_question", 0.99, 0.9))  # no trained model here
    monkeypatch.setattr(engine.factorized, "cross_check", lambda t, i: (True, ""))
    from adhyaksh.rag import retriever
    real = retriever.retrieve

    def weak(q, k=4, notebook_id=None):  # several similar, low scores: nothing stands out
        hits = real(q, k=k, notebook_id=notebook_id)
        for hit, score in zip(hits, (0.1, 0.08, 0.07, 0.06)):
            hit["score"] = score
        return hits
    monkeypatch.setattr(retriever, "retrieve", weak)
    r = _ask("receipt for a rocket fuel tank")
    assert "Closest passages found:" in r["reply"] and "policy.docx >" in r["reply"] and 1 <= len(r["sources"]) <= 3
