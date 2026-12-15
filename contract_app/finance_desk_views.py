"""Fictional questions for the guided Finance desk in the Jensen course workspace."""
from datetime import date

from django.conf import settings
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET

from . import models
from .finance import retrieval
from .finance_views import current_thread
from .views import api, content_access

WORKSPACE = "Jensen Retail A/S"
CARDS = (
    ("june", "Invoice CL-0630", "30 June 2027 · 12 linen throws", "2027-06-30", "What payment term applied to Carl Lund Textiles ApS?"),
    ("july", "Invoice CL-0701", "1 July 2027 · 8 linen throws", "2027-07-01", "Match July invoice CL-0701 to its purchase order and goods receipt. How much should we pay and when?"),
    ("returns", "Six unopened throws", "Warehouse request · 15 July 2027", "2027-07-15", "Does Carl Lund Textiles ApS let us return unopened stock?"),
    ("fee", "A possible late fee", "Accounts payable request · 15 July 2027", "2027-07-15", "What late-payment penalty applies under the supplier agreement?"),
)


def desk_access(request):
    content_access(request)
    if settings.FINANCE_WORKSPACE != WORKSPACE:
        raise Http404


@api
@require_GET
def inbox(request):
    desk_access(request)
    return FileResponse((settings.BASE_DIR / "demo/finance-inbox.pdf").open("rb"), content_type="application/pdf")


@api
@require_GET
def desk(request):
    desk_access(request)
    supplier = get_object_or_404(retrieval.published_suppliers(), vendor_account="Carl Lund Textiles ApS")
    history = models.FinanceExchange.objects.filter(owner=request.user, thread=current_thread(request), supplier=supplier)
    cards = []
    for key, title, caption, day, question in CARDS:
        cards.append({"key": key, "title": title, "caption": caption, "day": day, "question": question,
                      "turn": history.filter(question=question, as_of=day).order_by("-created_at").first()})
    contracts = []
    for day, term in (("2027-06-30", "45 calendar days"), ("2027-07-01", "30 calendar days")):
        payments = [p for p in retrieval.published_evidence(request.user, supplier, date.fromisoformat(day))
                    if p["category"] == "payment"]
        if len(payments) == 1 and not payments[0]["conflict"] and term in payments[0]["quote"]:
            contracts.append(payments[0]["url"])
    return render(request, "contracts/finance_desk.html", {"invoices": cards[:2], "requests": cards[2:],
                  "supplier": supplier, "contracts": contracts})
