from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from docx import Document as WordDocument

from samples.demo_documents import pdf
from contract_app.models import Document
from tests.test_domain import actors


@pytest.mark.django_db
def test_upload_review_and_repeat(actors, tmp_path, settings):
    settings.EVIDENCE_ROOT = tmp_path
    client = Client()
    client.force_login(actors["reviewer"])
    url = "/api/v1/documents/upload"
    stream = BytesIO()
    docx = WordDocument()
    docx.add_paragraph("Payment is due in 45 days.")
    docx.save(stream)
    for name, data in [("agreement.pdf", pdf([["Payment is due in 45 days."]])),
                       ("amendment.docx", stream.getvalue())]:
        def upload():
            return client.post(url, {"document": SimpleUploadedFile(name, data)})
        first = upload()
        assert first.status_code == 201, first.content
        repeat = upload()
        assert repeat.status_code == 200 and repeat.json()["duplicate"]
        assert repeat.json()["document_id"] == first.json()["document_id"]
    assert Document.objects.count() == 2
    assert b"Upload for review" in client.get("/documents/").content
    assert client.post(url, {"document": SimpleUploadedFile("bad.pdf", b"invalid")}).status_code == 400
    client.force_login(actors["reader"])
    assert client.post(url, {"document": SimpleUploadedFile("x.pdf", b"x")}).status_code == 403


@pytest.mark.django_db
def test_database_blocks_rewriting_admission_provenance():
    from django.db import DatabaseError, transaction

    doc = Document.objects.create(sha256="2" * 64, media_type="application/pdf", byte_size=1,
                                  local_blob_key="2" * 64, original_filename="source.pdf")
    for changes in ({"validation_policy": "pdf-static-signature-v1"},
                    {"validation_metadata": {"changed": True}},
                    {"preview_manifest": {"changed": True}}):
        with pytest.raises(DatabaseError, match="Document admission provenance is immutable"), transaction.atomic():
            Document.objects.filter(pk=doc.pk).update(**changes)
