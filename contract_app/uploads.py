"""Receive a reviewer's browser upload through the existing evidence importer."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from . import knowledge
from .access import require_role
from .ingestion import ImportFailure, import_root
from .views import api


MAX_UPLOAD_BYTES = 20 * 1024 * 1024


@api
@require_POST
def upload_document(request):
    require_role(request.user, "reviewer")
    upload = request.FILES.get("document")
    browser_form = request.POST.get("next") == "documents"

    def failure(reason, status=400):
        if browser_form:
            messages.error(request, reason)
            return redirect("/documents/")
        return JsonResponse({"error": reason}, status=status)

    if not upload or Path(upload.name).suffix.lower() not in {".pdf", ".docx"}:
        return failure("Choose a PDF or DOCX agreement.")
    if not 0 < upload.size <= MAX_UPLOAD_BYTES:
        return failure("Upload a nonempty agreement of at most 20 MiB.")

    # Separate inventory roots prevent one reviewer's uploads from marking
    # another document missing when the importer compares inventory snapshots.
    name = Path(upload.name).name
    root_key = hashlib.sha256(f"{request.user.pk}/{name}".encode()).hexdigest()
    root_id = f"upload-{root_key}"
    try:
        with TemporaryDirectory() as staging:
            root = Path(staging).resolve()
            with (root / name).open("xb") as target:
                for chunk in upload.chunks():
                    target.write(chunk)
            with transaction.atomic():
                result = import_root(root_id, {root_id: root})
                if not result["failures"]:
                    knowledge.queue(result["document_ids"][0], root_id)
    except ImportFailure as exc:
        return failure(f"Import failed: {exc.code}.")
    if result["failures"]:
        return failure(f"Import failed: {result['failures'][0]['code']}.")
    duplicate = bool(result["deduplicated"])
    if browser_form:
        messages.success(request, "Already imported." if duplicate else "Uploaded and ready for review.")
        return redirect("/documents/")
    return JsonResponse({"document_id": result["document_ids"][0], "duplicate": duplicate},
                        status=200 if duplicate else 201)
