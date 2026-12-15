"""Fixed-draft replays keep generator variability out of the acceptance checks."""
import json

import pytest

from contract_app.finance import verification


DEADLINE = ("Effective 1 July 2027, payment is due 30 calendar days from the invoice date. "
            "This replaces clause 1 of the master agreement. All other terms continue.")
RATE = "Overdue invoices accrue interest at 1% per month on the unpaid balance."
WAIVER = "We waive all late-payment fees and interest on overdue invoices."
PENALTY = "What late-payment penalty applies under the supplier agreement?"
LATE = "What penalty do we pay Carl Lund Textiles if an invoice is late?"


@pytest.mark.parametrize("question", [PENALTY, LATE])
def test_deadline_cannot_clear_the_recorded_draft(question):
    check = {"question": question, "answer": "No late-payment penalty is specified in the provided passages.",
             "evidence": [{"quote": DEADLINE}]}
    trace = {}
    assert not verification.supports_answer(None, check, trace)
    assert trace["rejected_output"] == "late_fee_not_established"


@pytest.mark.parametrize("clause, answer, model_reply, accepted", [
    (RATE, "Interest is 1% per month on the unpaid balance.", RATE, True),
    (WAIVER, "The late fee is waived.", WAIVER, True),
    (RATE, "Interest is 1% per year.", "INSUFFICIENT", False),
    (RATE, "Interest is 5% per month.", RATE.replace("1%", "5%"), False),
    (RATE, "There is no fee.", "SUPPORTED", False),
    (WAIVER, "There is no fee.", "", False),
])
def test_fee_support_requires_evidence_from_the_citation(clause, answer, model_reply, accepted):
    class Verifier:
        def complete(self, system, messages, trace, name):
            assert system == verification.FEE_VERIFY and name == "verify_support"
            return {"content": [{"text": json.dumps({"excerpt": model_reply})}]}

    trace = {}
    check = {"question": LATE, "answer": answer, "evidence": [{"quote": clause}]}
    assert verification.supports_answer(Verifier(), check, trace) is accepted
    assert trace["support_method"] == "late_fee_quote"


def test_commentary_containing_the_quote_is_not_a_structured_verdict():
    class Model:
        def complete(self, *args):
            return {"content": [{"text": f'This is the quote: "{RATE}".'}]}

    check = {"question": LATE, "answer": RATE, "evidence": [{"quote": RATE}]}
    assert not verification.supports_answer(Model(), check, {})
