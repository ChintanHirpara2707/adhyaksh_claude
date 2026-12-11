"""Document ingestion: PDF (PyMuPDF), DOCX (python-docx, tables included), TXT, MD and CSV into chunks stored in SQLite.

Every block keeps its heading path; table rows become one line each ("Header: value; Header: value")."""
from __future__ import annotations

import csv
import io
import re
import shutil
import time
from pathlib import Path

from adhyaksh import config, db
from adhyaksh.result import E_ACTION_FAILED, E_FILE_NOT_FOUND, Result
from adhyaksh.tools.files import sanitize_name

MAX_BYTES = 25 * 1024 * 1024
EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".csv"}


INDEX_VERSION = 2  # bump when extraction or chunking changes: older indexed documents are indexed again on next use
SECTION_CHARS = 2000  # plain text without headings is labelled "Section n" about every 2000 characters

# A block is one paragraph, list item or table row in document order.
Block = tuple[str, str, str]  # (heading path, text, kind: "p" paragraph or list item, "row" table row)


def _plain_blocks(text: str) -> list[Block]:
    """Text without structure: paragraphs, grouped into "Section n" labels at paragraph boundaries."""
    out, n, size = [], 1, 0
    for para in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        para = " ".join(para.split())
        if not para:
            continue
        if size >= SECTION_CHARS:
            n, size = n + 1, 0
        out.append((f"Section {n}", para, "p"))
        size += len(para)
    return out


def _markdown_blocks(text: str) -> list[Block]:
    """Markdown: # headings make the heading path; other lines are paragraphs (blank-line separated)."""
    out, stack, para = [], [], []

    def flush():
        if para:
            out.append((" > ".join(stack) or "Section 1", " ".join(" ".join(para).split()), "p"))
            para.clear()
    for line in text.replace("\r\n", "\n").split("\n"):
        m = re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
        if m:
            flush()
            level = len(m.group(1))
            stack[:] = stack[:level - 1] + [m.group(2).strip()]
        elif not line.strip():
            flush()
        else:
            para.append(line.strip())
    flush()
    return out


def row_line(header: list[str], row: list[str]) -> str:
    """One table row as "Header: value; Header: value" (empty cells left out; no header: the values joined)."""
    parts = []
    for i, value in enumerate(row):
        value = " ".join((value or "").split())
        if not value:
            continue
        head = " ".join((header[i] if i < len(header) else "").split())
        parts.append(f"{head}: {value}" if head else value)
    return "; ".join(parts)


def _csv_blocks(text: str) -> list[Block]:
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows:
        return []
    if len(rows) == 1:
        return [("Section 1", row_line([], rows[0]), "row")]
    out, last = [], len(rows) - 1
    for i, r in enumerate(rows[1:]):
        line = row_line(rows[0], r)
        if line:
            start = i // 40 * 40 + 1
            out.append((f"Rows {start} to {min(start + 39, last)}", line, "row"))
    return out


def _docx_table_lines(table) -> list[str]:
    rows = []
    for row in table.rows:
        cells, prev = [], None
        for cell in row.cells:
            cells.append("" if cell._tc is prev else cell.text)  # a merged cell is read once, columns stay aligned
            prev = cell._tc
        if any(c.strip() for c in cells):
            rows.append(cells)
    if not rows:
        return []
    if len(rows) == 1:
        return [row_line([], rows[0])]
    return [line for line in (row_line(rows[0], r) for r in rows[1:]) if line]


def _docx_blocks(path: Path) -> list[Block]:
    """Body of a DOCX in document order: headings (the heading path of everything below them), paragraphs, list items
    and tables (each row one line "Header: value; Header: value")."""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    doc = Document(path)
    out: list[Block] = []
    stack: list[str] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        here = " > ".join(stack) or "Section 1"
        if tag == "p":
            p = Paragraph(child, doc)
            text = " ".join(p.text.split())
            if not text:
                continue
            style = (p.style.name if p.style is not None else "").lower()
            if style == "title" or style.startswith("heading"):
                m = re.search(r"(\d+)$", style)
                level = int(m.group(1)) if m else 1
                stack[:] = stack[:max(level, 1) - 1] + [text]
            elif style.startswith("list"):
                out.append((here, "- " + text, "p"))
            else:
                out.append((here, text, "p"))
        elif tag == "tbl":
            out.extend((here, line, "row") for line in _docx_table_lines(Table(child, doc)))
    return out


def blocks(path: Path) -> list[Block]:
    """Readable blocks of a file in order, each with its heading path (page for a PDF)."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        import fitz  # PyMuPDF
        out: list[Block] = []
        with fitz.open(path) as pdf:
            for i, page in enumerate(pdf):
                for para in re.split(r"\n\s*\n", page.get_text()):
                    para = " ".join(para.split())
                    if para:
                        out.append((f"page {i + 1}", para, "p"))
        return out
    if ext == ".docx":
        return _docx_blocks(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    if ext == ".md":
        return _markdown_blocks(text)
    if ext == ".csv":
        return _csv_blocks(text)
    return _plain_blocks(text)


def _embed(texts: list[str]) -> tuple[list[bytes | None], str]:
    """Vectors for the passages with the best available method; offline TF-IDF needs none."""
    from adhyaksh.rag import embedder, retriever
    mode = retriever.embedding_mode()
    if mode == "local":
        try:
            return [v.tobytes() for v in embedder.embed(texts)], "local"
        except Exception:  # model missing or broken: offline TF-IDF still works
            pass
    elif mode == "gemini":
        try:
            import numpy as np
            from adhyaksh.llm.gemini import embed
            return [np.asarray(v, dtype="float32").tobytes() for v in embed(texts)], "gemini"
        except Exception:  # fall back to offline TF-IDF retrieval
            pass
    return [None] * len(texts), "tfidf"


def _chunks_for(path: Path, name: str) -> tuple[list[Block], list[tuple[str, str]]]:
    """(blocks, [(location, passage text)]) for a stored file."""
    from adhyaksh.rag.chunker import chunk_blocks
    bl = blocks(path)
    return bl, chunk_blocks(name, bl)


def reindex_stale(notebook_id: int | None = None) -> int:
    """Index again, from the stored copy, every document made by an older INDEX_VERSION. Returns how many. A document
    whose copy is gone or unreadable keeps its old passages (and is not retried)."""
    sql, args = "SELECT id, filename, filepath FROM documents WHERE index_version < ?", [INDEX_VERSION]
    if notebook_id is not None:
        sql, args = sql + " AND notebook_id = ?", args + [notebook_id]
    n = 0
    for row in db.query_all(sql, tuple(args)):
        try:
            _, chunks = _chunks_for(Path(row["filepath"]), row["filename"])
            if chunks:
                blobs, method = _embed([c for _, c in chunks])
                db.execute("DELETE FROM doc_chunks WHERE document_id = ?", (row["id"],))
                db.executemany("INSERT INTO doc_chunks(document_id,chunk_index,page_or_section,text,embedding,method) "
                               "VALUES(?,?,?,?,?,?)",
                               [(row["id"], i, label, text, blobs[i], method) for i, (label, text) in enumerate(chunks)])
                n += 1
        except Exception:
            pass
        db.execute("UPDATE documents SET index_version = ? WHERE id = ?", (INDEX_VERSION, row["id"]))
    return n


def ingest(path: str, notebook_id: int | None = None) -> Result:
    """Index one file into a notebook (the active one by default)."""
    from adhyaksh.rag import sources
    notebook_id = notebook_id or sources.active_id()
    src = Path(path)
    if not src.is_file():
        return Result.failure(E_FILE_NOT_FOUND, "The file was not found.")
    if src.suffix.lower() not in EXTENSIONS:
        return Result.failure(E_ACTION_FAILED, "Only PDF, DOCX, TXT, MD and CSV files are supported.")
    if src.stat().st_size > MAX_BYTES:
        return Result.failure(E_ACTION_FAILED, "The file is larger than 25 MB.")
    try:
        name = sanitize_name(src.name)
    except ValueError as exc:
        return Result.failure(E_ACTION_FAILED, str(exc))
    dest = config.uploads_dir() / f"{int(time.time() * 1000)}_{name}"
    try:
        shutil.copyfile(src, dest)
        bl, chunks = _chunks_for(dest, name)
    except ImportError as exc:
        dest.unlink(missing_ok=True)
        return Result.failure(E_ACTION_FAILED, f"A required library is missing: {exc.name}.")
    except Exception as exc:  # corrupt or unreadable document
        dest.unlink(missing_ok=True)
        return Result.failure(E_ACTION_FAILED, f"The document could not be read ({type(exc).__name__}).")
    if not chunks:
        dest.unlink(missing_ok=True)
        return Result.failure(E_ACTION_FAILED, "The document contains no readable text.")
    units = len(dict.fromkeys(b[0] for b in bl))
    summary = sources.extractive_summary(" ".join(b[1] for b in bl)[:12000])
    doc_id = db.execute("INSERT INTO documents(filename,filepath,pages,indexed_at,status,notebook_id,summary,index_version) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (name, str(dest), units, db.utcnow(), "indexed", notebook_id, summary, INDEX_VERSION))
    blobs, method = _embed([c for _, c in chunks])
    db.executemany("INSERT INTO doc_chunks(document_id,chunk_index,page_or_section,text,embedding,method) VALUES(?,?,?,?,?,?)",
                   [(doc_id, i, label, text, blobs[i], method) for i, (label, text) in enumerate(chunks)])
    return Result.success({"id": doc_id, "filename": name, "units": units, "chunks": len(chunks), "method": method,
                           "notebook_id": notebook_id, "summary": summary})


def list_documents(notebook_id: int | None = None) -> list[dict]:
    """Documents of one notebook, or of every notebook when notebook_id is None."""
    if notebook_id is None:
        return db.query_all("SELECT d.*, (SELECT COUNT(*) FROM doc_chunks c WHERE c.document_id=d.id) AS chunks "
                            "FROM documents d ORDER BY d.id DESC")
    return db.query_all("SELECT d.*, (SELECT COUNT(*) FROM doc_chunks c WHERE c.document_id=d.id) AS chunks "
                        "FROM documents d WHERE d.notebook_id=? ORDER BY d.id DESC", (notebook_id,))


def delete_document(doc_id: int) -> Result:
    row = db.query_one("SELECT filepath FROM documents WHERE id=?", (doc_id,))
    if row is None:
        return Result.failure(E_FILE_NOT_FOUND, "The document is not indexed.")
    db.execute("DELETE FROM documents WHERE id=?", (doc_id,))
    Path(row["filepath"]).unlink(missing_ok=True)
    return Result.success()


def ingest_bytes(name: str, data: bytes, notebook_id: int | None = None) -> Result:
    """Ingest an uploaded file held in memory."""
    import tempfile
    if len(data) > MAX_BYTES:
        return Result.failure(E_ACTION_FAILED, "The file is larger than 25 MB.")
    try:
        name = sanitize_name(Path(name).name)
    except ValueError as exc:
        return Result.failure(E_ACTION_FAILED, str(exc))
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / name
        p.write_bytes(data)
        return ingest(str(p), notebook_id)
