from io import BytesIO
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from docx import Document as WordDocument

from tests.test_domain import actors


@pytest.mark.django_db
def test_upload_index_duplicate_metadata_and_replacement(actors, tmp_path, settings, monkeypatch):
    from contract_app import knowledge, models
    settings.EVIDENCE_ROOT = tmp_path
    client = Client()
    client.force_login(actors["reviewer"])
    transcripts = []

    class Encoder:
        def embed(self, text, trace):
            transcripts.append(text)
            return [0.25] * 256

    monkeypatch.setattr(knowledge, "Bedrock", Encoder)

    def upload(days):
        docx = WordDocument()
        docx.add_paragraph(f"1. Payment is due {days} days after invoice.")
        docx.add_paragraph("2. A 2% rebate applies to EDI purchases.")
        stream = BytesIO()
        docx.save(stream)
        data = stream.getvalue()
        def send():
            return client.post("/api/v1/documents/upload", {"document": SimpleUploadedFile("terms.docx", data)})
        first = send()
        assert first.status_code == 201
        key = first.json()["document_id"]
        assert knowledge.process_next()
        assert send().json()["duplicate"]
        assert not knowledge.process_next()
        return key

    first = upload(45)
    prefix = f"/api/v1/documents/{first}/knowledge/"
    md = client.get(prefix + "source.md")
    meta = client.get(prefix + "metadata.json").json()
    assert md.status_code == 200 and b"45 days" in md.content
    assert meta["version"] == 1 and set(meta["tags"]) >= {"payment", "rebates"}
    assert meta["document_id"] == first and meta["status"] == "ready"
    assert meta["source"] == "terms.docx" and meta["title"] == "terms" and meta["category"] == "agreement"
    assert meta["content_hash"] == models.Document.objects.get(pk=first).sha256
    exported = tmp_path / "knowledge" / first
    assert (exported / "source.md").read_bytes() == md.content
    assert json.loads((exported / "metadata.json").read_text()) == meta
    for invalid in ({"category": "unknown", "tags": "settlement"}, {"category": "agreement", "tags": "bad!"}):
        assert client.post(prefix, invalid).status_code == 400
    assert client.get(prefix + "metadata.json").json() == meta
    assert len(transcripts) == 2
    edit = client.post(prefix, {"category": "agreement", "tags": "settlement, supplier"})
    assert edit.status_code == 302
    assert client.get(prefix + "metadata.json").json()["tags"] == ["settlement", "supplier"]
    assert len(transcripts) == 2
    second = upload(30)
    new_meta = client.get(f"/api/v1/documents/{second}/knowledge/metadata.json").json()
    assert new_meta["version"] == 2 and new_meta["previous_document_id"] == first
    assert len(transcripts) == 3
    assert models.KnowledgeChunk.objects.filter(document_id=second).count() == 2
    result = client.post(prefix, {"action": "archive"})
    assert result.status_code == 302 and client.get(prefix + "metadata.json").json()["status"] == "archived"
    client.force_login(actors["reader"])
    assert client.get(prefix + "source.md").status_code == 403


@pytest.mark.django_db
def test_finance_retrieval_obeys_corrected_labels_and_archive(actors):
    from datetime import date
    from contract_app import models
    from contract_app.finance import retrieval
    from tests.test_domain import setup_agreement, publish, complete
    reviewer, reader = actors["reviewer"], actors["reader"]
    agreement, doc, env = setup_agreement(reviewer)
    publish(reviewer, agreement, env)
    complete(reviewer, agreement)
    entry = models.KnowledgeFile.objects.create(document=doc, title="Example", status="ready", tags=["settlement"])
    def read(label=""):
        return retrieval.published_evidence(reader, agreement.supplier, date(2026, 12, 7), label=label)
    assert read("settlement") and not read("unrelated")
    entry.status = "archived"
    entry.save()
    assert not read()


def test_master_agreement_keeps_numbered_source_clauses_separate():
    from pathlib import Path
    from pypdf import PdfReader
    from contract_app.knowledge import clauses
    from contract_app.parsing import ParseResult, SegmentText
    text = PdfReader(Path(__file__).parents[1] / "samples/CED-M.pdf").pages[0].extract_text()
    parsed = ParseResult("example", "test", (SegmentText("page:1", text, "pdf_text"),), ())
    result = list(clauses(parsed))
    assert {label for _, text, label in result if text.startswith("CED-M/")} == {"payment", "returns", "rebates"}


def test_deployed_course_extractor_can_use_instance_role(settings):
    from contract_app import ai_extraction
    settings.DEBUG = False
    settings.DEMO_AI_EXTRACTION = "bedrock"
    assert ai_extraction.enabled()
    assert ai_extraction.label() == "Draft contract terms"


def test_scanned_schedule_model_percent_is_normalized_for_review():
    from contract_app.ai_extraction import _typed
    values = _typed("rebates", {"tiers": [{"from_amount": "100000", "currency": "DKK", "rate": "1.5%"}]})
    assert values["tiers"][0]["rate"] == "1.5"
