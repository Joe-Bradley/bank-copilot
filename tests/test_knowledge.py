from pathlib import Path

import psycopg
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import main
from evaluate import DEFAULT_DATASET, evaluate
from knowledge_documents import document_chunks
from retrieval import get_knowledge_index, retrieve_product_context


def write_pdf(path: Path):
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    page = writer.add_blank_page(width=300, height=300)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 40 200 Td (The archive passcode is Orion.) Tj ET")
    page.replace_contents(content)
    writer.write(path)


def test_pdf_citation_reaches_chat_response(tmp_path, monkeypatch):
    write_pdf(tmp_path / "archive.pdf")
    monkeypatch.setenv("BANK_COPILOT_KNOWLEDGE_DIR", str(tmp_path))
    monkeypatch.setattr(main, "ask_deepseek", lambda *args, **kwargs: "Orion")

    response = TestClient(main.app).post("/chat", json={
        "message": "What is the archive passcode?",
        "knowledge_kind": "reference",
    })

    assert response.status_code == 200
    assert response.json()["sources"] == [
        {"file": "knowledge/archive.pdf", "section": "archive", "page": 2},
    ]


def test_long_markdown_section_keeps_facts_across_chunks(tmp_path):
    document = tmp_path / "operations.md"
    document.write_text("# Handout\n\n## Instructions\n" + "x" * 1000 + "\nArchive 365.", encoding="utf-8")
    chunks = list(document_chunks(document, "knowledge/operations.md"))
    assert len(chunks) == 2
    assert all(chunk.source.section == "Instructions" for chunk in chunks)
    assert "Archive 365." in chunks[-1].text


def test_current_question_and_metadata_filter(tmp_path, monkeypatch):
    (tmp_path / "products.md").write_text("# Catalog\n## Aurora account\nExample product.", encoding="utf-8")
    (tmp_path / "reference.md").write_text("# Handbook\n## Archive passcode\nPasscode is Orion.", encoding="utf-8")
    monkeypatch.setenv("BANK_COPILOT_KNOWLEDGE_DIR", str(tmp_path))
    history = [{"role": "user", "content": "Aurora account"}]

    result = retrieve_product_context("What is the archive passcode?", history)
    assert [source.section for source in result.sources] == ["Archive passcode"]
    assert retrieve_product_context("Aurora account", kind="reference").sources == []
    assert retrieve_product_context("查询T-1024的状态", history).sources == []


def test_changed_document_invalidates_cached_index(tmp_path, monkeypatch):
    file = tmp_path / "handbook.md"
    file.write_text("# Archive passcode\nUse Orion.", encoding="utf-8")
    monkeypatch.setenv("BANK_COPILOT_KNOWLEDGE_DIR", str(tmp_path))
    before = get_knowledge_index()
    file.write_text("# Archive passcode\nUse Andromeda instead.", encoding="utf-8")
    after = get_knowledge_index()

    assert before.version != after.version
    assert "Andromeda" in after.retrieve("archive passcode", [], None).context


def test_pgvector_connection_failure_uses_local_retrieval(tmp_path, monkeypatch):
    (tmp_path / "handbook.md").write_text("# Archive passcode\nUse Orion.", encoding="utf-8")
    monkeypatch.setenv("BANK_COPILOT_KNOWLEDGE_DIR", str(tmp_path))
    monkeypatch.setenv("BANK_COPILOT_VECTOR_DATABASE_URL", "postgresql://example.invalid/demo")
    index = get_knowledge_index()

    def unavailable(*args):
        raise psycopg.OperationalError("offline")

    monkeypatch.setattr(index.database, "prepare", unavailable)
    assert "Orion" in index.retrieve("archive passcode", [], None).context


def test_default_retrieval_evaluation():
    report = evaluate(DEFAULT_DATASET, live=False)
    assert report["cases"] == 50
    assert report["retrieval_failures"] == []
