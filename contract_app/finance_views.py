import re
from datetime import date
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from . import models
from .finance import retrieval
from .finance.graph import QuestionRun, run_question
from .views import api, body, content_access


def current_thread(request):
    if "finance_thread" not in request.session:
        request.session["finance_thread"] = str(uuid4())
    return request.session["finance_thread"]


@api
@require_GET
def assistant_page(request):
    content_access(request)
    suppliers = retrieval.published_suppliers()
    exchanges = models.FinanceExchange.objects.filter(
        owner=request.user, thread=current_thread(request), supplier__in=suppliers,
    ).select_related("supplier").order_by("-created_at")
    recent = list(exchanges[:12])
    preference = models.FinancePreference.objects.filter(owner=request.user, workspace=settings.FINANCE_WORKSPACE).first()
    return render(request, "contracts/finance.html", {
        "show_demo": settings.FINANCE_WORKSPACE == "Jensen Retail A/S" and suppliers.filter(vendor_account="Carl Lund Textiles ApS").exists(),
        "suppliers": suppliers, "recent": recent, "selected": recent[0].supplier_id if recent else None,
        "as_of": recent[0].as_of.isoformat() if recent else date.today().isoformat(),
        "language": preference.language if preference else "",
    })


@api
@require_POST
def ask_question(request):
    content_access(request)
    is_json = request.content_type == "application/json"
    data = body(request) if is_json else request.POST
    question = data.get("question", "")
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1600:
        if is_json:
            return JsonResponse({"error": "Enter a question of 1–1600 characters."}, status=400)
        messages.error(request, "Enter a question of 1–1600 characters.")
        return redirect("/ask/")
    label = data.get("label", "")
    if not isinstance(label, str) or not re.fullmatch(r"[a-z0-9 -]{0,40}", label):
        return JsonResponse({"error": "Enter a valid document label."}, status=400)
    result = run_question(QuestionRun(owner=request.user, thread=current_thread(request), text=question.strip(),
                                      supplier_id=data.get("supplier"), as_of=data.get("as_of", ""), label=label.strip()))
    if is_json:
        return JsonResponse(result, status=503 if result["status"] == "error" else 200)
    if result["status"] == "clarification":
        messages.info(request, result["answer"])
    section = request.POST.get("desk_section")
    if section in ("invoices", "requests"):
        return redirect("/ask/demo/#" + section)
    return redirect("/ask/")


@api
@require_POST
def memory(request):
    content_access(request)
    action = request.POST.get("action")
    if action == "clear":
        models.FinanceExchange.objects.filter(owner=request.user, supplier__legal_entity=settings.FINANCE_WORKSPACE).delete()
        models.FinancePreference.objects.filter(owner=request.user, workspace=settings.FINANCE_WORKSPACE).delete()
        request.session.pop("finance_thread", None)
        messages.success(request, "Your saved conversations and preference were cleared.")
    elif action == "new":
        request.session.pop("finance_thread", None)
    elif action == "preference":
        language = request.POST.get("language")
        if language not in {"English", "Danish", "Ukrainian"}:
            return JsonResponse({"error": "Choose an available language."}, status=400)
        models.FinancePreference.objects.update_or_create(owner=request.user, workspace=settings.FINANCE_WORKSPACE, defaults={"language": language})
        messages.success(request, "Answer language saved.")
    else:
        return JsonResponse({"error": "Unknown memory operation."}, status=400)
    return redirect("/ask/")
