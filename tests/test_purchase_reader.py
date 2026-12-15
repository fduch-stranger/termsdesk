import pytest

from contract_app.finance import purchase_reader


def test_native_text_can_find_field_outside_template():
    assert purchase_reader.candidate("upload.pdf", "Invoice number: AC-709\nPurchase date: September 5")
    assert purchase_reader.candidate("warehouse.pdf", "Receiving report\nUnits accepted: 9")
    assert purchase_reader.candidate("upload.pdf", "Receiving report Goods receipt number: GR-1234 Receipt date: 4 September")
    assert not purchase_reader.candidate("agreement.pdf", "Terms of trade\nPayment is due from the invoice date.")


@pytest.mark.parametrize("defect", ["none", "wrong-column", "invented-value", "unreadable", "missing-field"])
def test_receipt_requires_grounded_values_and_independent_check(monkeypatch, defect):
    values = {"reference": "GR-1234", "date": "2027-09-04", "supplier": "Supplier A", "buyer": "Buyer B",
              "sku": "LT-BLU", "po": "PO-1234", "line": "1", "ordered": "10", "received": "10",
              "accepted": "9", "short": "1", "status": "Posted"}
    rows = [f"{key} = {value}" for key, value in values.items()]
    fields = [{"key": key, "value": value, "heading": f"L{i:02}", "row": f"L{i:02}"}
              for i, (key, value) in enumerate(values.items(), 1)]
    accepted = next(item for item in fields if item["key"] == "accepted")
    if defect == "wrong-column":
        accepted.update(value="10", row="L09", heading="L09")  # Received is 10.
    elif defect == "invented-value":
        accepted.update(value="99")
    elif defect == "unreadable":
        rows[9] = "accepted = [unreadable]"
    elif defect == "missing-field":
        fields.remove(accepted)
    calls = []

    def respond(client, name, instructions, schema, content, trace):
        calls.append(name)
        if name == "read_purchase":
            return {"kind": "Goods receipt", "fields": fields, "complete": True}
        assert name == "verify_purchase"
        return {"verified": defect != "wrong-column"}

    monkeypatch.setattr(purchase_reader, "call", respond)
    result = purchase_reader.extract(None, "\n".join(rows), {})
    assert (result["status"] == "verified") == (defect == "none")
    if defect == "none":
        assert result["fields"]["accepted"] == "9"
        assert result["evidence"]["accepted"] == ["accepted = 9"]
    if defect in ("invented-value", "unreadable", "missing-field"):
        assert calls == ["read_purchase"]
