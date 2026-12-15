"""Reconcile a complete, single-line DKK invoice against retained purchasing records."""
import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import re

from django.conf import settings

from .. import access, models
from . import retrieval


REFERENCE = r"[A-Z0-9]+(?:-[A-Z0-9]+)+"
NUMBER = r"(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d{1,2})?"
MONEY = re.compile(NUMBER)
AMOUNT_FIELDS = ("reference", "line_net", "subtotal", "vat_rate", "vat", "total")
RECEIPT_LABELS = {"receipt", "goods receipt", "goods receipt number", "receiving reference"}


class NeedsReview(ValueError):
    def __init__(self, message, *sources):
        super().__init__(message)
        self.sources = sources


def require(condition, reason):
    if not condition:
        raise NeedsReview(reason)


def money(value):
    value = value.removeprefix("DKK ")
    require(MONEY.fullmatch(value), "A DKK amount could not be verified.")
    return Decimal(value.replace(",", ""))


def qty(value):
    require(re.fullmatch(r"[0-9]+", value), "A line quantity could not be verified.")
    return int(value)


def day(value):
    for fmt in ("%d %B %Y", "%d %b %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise NeedsReview("A document date could not be verified.")


@dataclass
class Record:
    document: models.Document
    reading: dict

    @property
    def kind(self):
        return self.reading.get("kind")

    @property
    def reference(self):
        return self.fields.get("reference")

    @property
    def fields(self):
        return self.reading["fields"]

    def verify(self):
        require(self.reading["status"] == "verified",
                f"The fields on {self.reference or 'a purchasing record'} could not be verified. Review the source.")

    def citation(self, label, keys):
        rows = [line for key in keys for line in self.reading["evidence"][key]]
        key = str(self.document.pk)
        return {"label": label, "title": f"{self.kind} {self.reference}", "id": key, "document": key,
                "category": self.kind, "quote": "\n".join(dict.fromkeys(rows)),
                "locator": {"kind": "pdf_page", "page": 1}, "url": f"/documents/{key}/preview/?page=1"}


def records(owner, supplier, label):
    require(supplier.legal_entity == settings.FINANCE_WORKSPACE, "The supplier is outside this workspace.")
    snapshots = access.visible_agreements(owner).filter(
        archived_at__isnull=True, completeness_snapshot__agreement__supplier_id=str(supplier.pk),
    ).values_list("completeness_snapshot__document_ids", flat=True)
    ids = {key for group in snapshots for key in group}
    docs = models.Document.objects.filter(pk__in=ids, knowledge__status="ready", media_type="application/pdf")
    for doc in docs.select_related("knowledge"):
        knowledge = doc.knowledge
        if label and label not in [knowledge.category, *knowledge.tags]:
            continue
        if knowledge.purchase_record:
            record = Record(doc, knowledge.purchase_record)
            require(record.kind and (record.reference or record.kind == "Invoice"),
                    "A published purchasing record has an unreadable document type or reference. Review the source.")
            yield record


def ref_in(question, kind):
    match = re.search(r"\b" + kind + r"\s+#?(" + REFERENCE + r")(?![\w-])", question, re.I)
    return match[1].upper() if match else None


def one(rows, kind, reference):
    found = [r for r in rows if r.kind == kind and (reference is None or r.reference == reference)]
    require(len(found) == 1, f"A unique published {kind.lower()} {reference or 'for this request'} could not be identified.")
    return found[0]


def competing_receipt(invoice, target_receipt):
    reference = invoice.fields.get("receipt")
    if invoice.reading["status"] == "verified":
        return reference
    # A partial reading can contain a value copied from the wrong column. Only
    # use it to exclude a duplicate when the source explicitly labels the ID.
    rows = invoice.reading.get("evidence", {}).get("receipt", [])
    if not reference or not rows:
        return None
    if reference.casefold() != target_receipt.casefold():
        # A partial single-line reading can omit a second receipt on the same page.
        text = invoice.document.knowledge.markdown.casefold()
        if reference.casefold() not in text or target_receipt.casefold() in text:
            return None
    for row in rows:
        heading, separator, value = row.partition(":")
        if separator and heading.strip().casefold() in RECEIPT_LABELS and value.strip() == reference:
            return reference
    if len(rows) == 2:
        headings, values = (re.split(r"\s{2,}", row.strip()) for row in rows)
        if len(headings) == len(values):
            matches = [v for h, v in zip(headings, values) if h.rstrip(":").casefold() in RECEIPT_LABELS]
            if matches == [reference]:
                return reference
    return None


def totals(record):
    f = record.fields
    require(f["currency"] == "DKK", "This match requires DKK purchasing records.")
    units, price = qty(f["quantity"]), money(f["unit_price"])
    net, rate, tax, gross = (money(f[key]) for key in ("line_net", "vat_rate", "vat", "total"))
    require(units > 0 and units * price == net, f"Quantity times unit price differs from the line amount on {record.reference}.")
    if net * rate / 100 != tax:
        raise NeedsReview(f"{record.reference} shows DKK {tax:,.2f} VAT on DKK {net:,.2f} net at {rate}%. "
                          "The VAT does not reconcile [S1].", (record, AMOUNT_FIELDS))
    if net != money(f["subtotal"]) or net + tax != gross:
        raise NeedsReview(f"The subtotal or gross total does not reconcile on {record.reference} [S1].",
                          (record, AMOUNT_FIELDS))
    return units, price, net, rate, tax, gross


def reconcile(invoice, po, receipt, supplier, as_of):
    for record in (invoice, po, receipt):
        record.verify()
        require(record.fields["supplier"] == supplier.display_name and record.fields["buyer"] == supplier.legal_entity,
                "The supplier or buyer differs across the records.")
    i, p, r = invoice.fields, po.fields, receipt.fields
    require(i["account"] == p["account"], "The purchasing account differs across the records.")
    require(i["po"] == po.reference and i["receipt"] == receipt.reference and r["po"] == po.reference
            and r["line"] == p["line"], "The records refer to different purchase orders, lines or receipts.")
    invoice_day, order_day, receipt_day = (day(f["date"]) for f in (i, p, r))
    require(max(invoice_day, receipt_day, order_day) <= as_of and order_day <= min(invoice_day, receipt_day),
            "The document dates do not support this match as of the selected date.")
    units, price, net, rate, tax, gross = totals(invoice)
    order_totals = totals(po)
    order_rate, order_tax = order_totals[3:5]
    if order_totals[:3] == (units, price, net) and (order_rate, order_tax) != (rate, tax):
        raise NeedsReview(f"Invoice {invoice.reference} shows DKK {tax:,.2f} VAT at {rate}% [S1]. "
                          f"Purchase order {po.reference} shows DKK {order_tax:,.2f} VAT at {order_rate}% [S2]. "
                          "Review the VAT difference.", (invoice, AMOUNT_FIELDS), (po, AMOUNT_FIELDS))
    require(p["sku"] == i["sku"] == r["sku"] and order_totals == (units, price, net, rate, tax, gross),
            "The invoice SKU, quantity, price or gross amount differs from the purchase order.")
    require(r["status"].partition("/")[0].strip().casefold() == "posted", "The goods receipt is not posted.")
    ordered, received, accepted, short = (qty(r[key]) for key in ("ordered", "received", "accepted", "short"))
    if (ordered, received, accepted, short) != (units, units, units, 0):
        raise NeedsReview(f"Invoice {invoice.reference} bills {units} units [S1]. "
                          f"The posted goods receipt shows {ordered} ordered, {received} received, {accepted} accepted, "
                          f"and {short} short [S2]. Review the quantity mismatch.",
                          (invoice, ("reference", "sku", "quantity")),
                          (receipt, ("reference", "sku", "ordered", "received", "accepted", "short")))
    return invoice_day, units, i["sku"], price, net, tax, gross


def identify_invoice(rows, question, as_of):
    invoice_ref = ref_in(question, "invoice")
    if invoice_ref is None:
        mentioned = [r for r in rows if r.kind == "Invoice" and r.reference and re.search(
            r"(?<![\w-])"+re.escape(r.reference)+r"(?![\w-])", question, re.I)]
        if mentioned:
            require(len(mentioned) == 1, "Specify one invoice number to match.")
            invoice_ref = mentioned[0].reference
        else:
            months = [m for m in calendar.month_name[1:] if re.search(r"\b"+m+r"\b", question, re.I)]
            require(len(months) == 1, "Specify an invoice number or a single invoice month to match.")
            year = re.search(r"\b"+months[0]+r"\s+(\d{4})\b", question, re.I)
            period = f"{months[0]} {year[1] if year else as_of.year}"
            rows = [r for r in rows if r.kind != "Invoice" or day(r.fields.get("date", "")).strftime("%B %Y") == period]
    return one(rows, "Invoice", invoice_ref)


def run(exchange, label):
    try:
        rows = list(records(exchange.owner, exchange.supplier, label))
        question = exchange.question
        invoice = identify_invoice(rows, question, exchange.as_of)
        invoice.verify()
        order_ref, receipt_ref = invoice.fields["po"], invoice.fields["receipt"]
        for other in rows:
            if other.kind == "Invoice" and other is not invoice:
                claim = competing_receipt(other, receipt_ref)
                require(claim, "Another invoice has an unconfirmed goods receipt reference. Review the possible duplicate.")
                require(claim.casefold() != receipt_ref.casefold(), "Another invoice claims the same goods receipt.")
        for kind, expected in (("purchase order", order_ref), ("goods receipt", receipt_ref)):
            require(ref_in(question, kind) in (None, expected), f"The requested {kind} differs from the invoice reference.")
        po, receipt = one(rows, "Purchase order", order_ref), one(rows, "Goods receipt", receipt_ref)
        invoice_day, units, sku, price, net, tax, gross = reconcile(invoice, po, receipt, exchange.supplier, exchange.as_of)
        terms = [p for p in retrieval.published_evidence(exchange.owner, exchange.supplier, invoice_day, label,
                                                       payment_match=True) if p["category"] == "payment"]
        require(len(terms) == 1 and terms[0].get("invoice_days") is not None,
                "A unique unconditional payment term measured from the invoice date could not be verified.")
        term = terms[0]
        due = invoice_day + timedelta(days=term["invoice_days"])
        payment_filename = models.Document.objects.values_list("original_filename", flat=True).get(pk=term["document"])
        sources = [invoice.citation("S1", ("reference", "sku", "quantity", "total", "date")),
                   po.citation("S2", ("reference", "sku", "quantity", "unit_price", "vat", "total")),
                   receipt.citation("S3", ("reference", "sku", "accepted", "status")),
                   {"label": "S4", "title": f"Payment terms · {payment_filename}", **term}]
        answer = (f"Invoice {invoice.reference} matches purchase order {po.reference} and goods receipt {receipt.reference}. "
                  f"The order and invoice agree on {units} units of {sku} at DKK {price:,.2f} each [S1, S2]. "
                  f"The warehouse accepted all {units} units [S3]. "
                  f"Pay DKK {gross:,.2f}, including DKK {tax:,.2f} VAT on DKK {net:,.2f} net [S1, S2]. "
                  f"Payment is due {due.day} {due:%B %Y}, {term['invoice_days']} calendar days from the invoice date "
                  f"of {invoice_day.day} {invoice_day:%B %Y} [S1, S4].")
        return {"status": "answered", "answer": answer, "citations": sources}
    except NeedsReview as error:
        citations = [record.citation(f"S{index}", keys) for index, (record, keys) in enumerate(error.sources, 1)]
        return {"status": "review", "answer": str(error), "citations": citations}
    except OverflowError:
        return {"status": "review", "answer": "The source record or payment date could not be verified.", "citations": []}
