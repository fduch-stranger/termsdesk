import re

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from . import access, knowledge, models
from .views import api


@api
@require_http_methods(["GET", "POST"])
def details(request, document_id):
    access.require_role(request.user, "reviewer")
    document = get_object_or_404(access.visible_documents(request.user), pk=document_id)
    if request.method == "POST":
        with transaction.atomic():
            record, _ = models.KnowledgeFile.objects.select_for_update().get_or_create(
                document=document, defaults={"title": document.original_filename},
            )
            action = request.POST.get("action", "edit")
            if action == "archive":
                record.status, record.lease, record.lease_until = "archived", None, None
            elif action == "index":
                if record.status in ("error", "archived"):
                    record.status, record.error = "queued", ""
            elif action == "edit":
                tags = sorted({tag.strip().lower() for tag in request.POST.get("tags", "").split(",") if tag.strip()})
                category = request.POST.get("category", "")
                if category not in knowledge.CATEGORIES or len(tags) > 15 or any(
                    not re.fullmatch(r"[a-z0-9][a-z0-9 -]{0,39}", tag) for tag in tags
                ):
                    return JsonResponse({"error": "Choose a listed category and up to 15 short labels."}, status=400)
                record.tags, record.category, record.labels_corrected = tags, category, True
            else:
                return JsonResponse({"error": "Unknown document action."}, status=400)
            record.save()
            knowledge.export(record)
        messages.success(request, "Document index updated.")
        return redirect(request.path)
    record = models.KnowledgeFile.objects.filter(pk=document_id).first()
    return render(request, "contracts/knowledge.html", {
        "document": document, "record": record, "categories": knowledge.CATEGORIES,
        "chunk_count": document.knowledge_chunks.count(),
    })


@api
@require_GET
def artifact(request, document_id, filename):
    access.require_role(request.user, "reviewer")
    record = get_object_or_404(models.KnowledgeFile, document__in=access.visible_documents(request.user), pk=document_id)
    if filename == "metadata.json":
        response = JsonResponse(knowledge.metadata(record))
    elif filename == "source.md" and record.markdown:
        response = HttpResponse(record.markdown, content_type="text/markdown; charset=utf-8")
    else:
        return JsonResponse({"error": "Artifact unavailable."}, status=404)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
