"""Apply one published two-band DKK delivery clause to an explicit order value."""
from dataclasses import dataclass, replace
from decimal import Decimal
import re

# English monetary notation used in the approved source material.
NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?"
AMOUNT = rf"(?:DKK\s*{NUMBER}|{NUMBER}\s*DKK)"
MONEY = re.compile(rf"(?<![\w.,+-]){AMOUNT}(?![\w%]|[.,][0-9])", re.I)
CLAUSE = re.compile(
    rf"For orders of DKK ({NUMBER}) or more, the delivery charge is DKK ({NUMBER})\. "
    rf"For orders below DKK ({NUMBER}), the delivery charge is DKK ({NUMBER})\.", re.I,
)
TOPIC = re.compile(r"\b(?:freight|(?:delivery|shipping) (?:fee|cost|charge)s?|free (?:delivery|shipping))\b", re.I)
ORDER_AMOUNT = re.compile(
    rf"\border(?:\s+(?:value|total|amount))?\s*(?:(?:is|was|of|worth|totals?|comes to|=|:)\s*)?"
    rf"(?:exactly\s+)?{AMOUNT}|{AMOUNT}\s+order\b", re.I,
)

def decimal_amount(text):
    return Decimal(text.upper().replace("DKK", "").replace(",", "").strip())


def consistent_amount(question, value):
    """If the question supplies a numeric DKK literal, verify its exact decimal value and notation."""
    if not value or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,2})?", value):
        return False
    if not re.search(r"\bDKK\s*[+-]?\d|\d\s*DKK\b", question, re.I):
        return True  # Amounts spelled out in words go through the semantic fact check.
    return any(decimal_amount(m[0]) == Decimal(value) for m in MONEY.finditer(question))


@dataclass(frozen=True)
class FreightCharge:
    threshold: Decimal
    lower_charge: Decimal
    upper_charge: Decimal
    total: Decimal | None
    quote: str
    rejection_reason = "freight_charge_mismatch"
    category = "other"

    def apply(self, facts):
        value = facts.get("total_dkk")
        total = Decimal(value) if value and re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,2})?", value) else None
        return replace(self, total=total)

    @property
    def charge(self):
        if self.total is None:
            return None
        return self.upper_charge if self.total >= self.threshold else self.lower_charge

    def reply(self, language="English"):
        if self.total is None:
            return {"English": "What is the order total in DKK?",
                    "Danish": "Hvad er ordrens samlede værdi i DKK?",
                    "Ukrainian": "Яка загальна сума замовлення в DKK?"}[language]
        return {"English": f"The delivery charge is DKK {self.charge}.",
                "Danish": f"Leveringsgebyret er DKK {self.charge}.",
                "Ukrainian": f"Вартість доставки становить DKK {self.charge}."}[language]

    def permits_draft(self, answer):
        if self.total is None:
            return answer == self.reply() or answer == self.quote
        # Check the proposed charge. An order value mentioned elsewhere is not a fee.
        if answer == self.quote or re.search(r"\b(?:EUR|USD|GBP)\b|[€$£]", answer, re.I):
            return False
        amounts = list(MONEY.finditer(answer))
        charges = set()
        for amount in amounts:
            order = any(m.start() <= amount.start() and amount.end() <= m.end() for m in ORDER_AMOUNT.finditer(answer))
            if order:
                if decimal_amount(amount[0]) != self.total:
                    return False
            else:
                charges.add(decimal_amount(amount[0]))
        if re.search(r"\b(?:free (?:shipping|delivery|freight)|(?:shipping|delivery|freight) is free|no (?:delivery|shipping|freight) (?:charge|fee))\b", answer, re.I):
            charges.add(Decimal(0))
        return charges == {self.charge}

    def verifier_evidence(self, passage):
        if passage["category"] != self.category or passage["quote"] != self.quote:
            return passage
        return {**passage, "calculation": {"currency": "DKK", "order_total": str(self.total),
                "threshold": str(self.threshold), "delivery_charge": str(self.charge)}}


def published_rule(evidence):
    related = [p for p in evidence if TOPIC.search(p["quote"])]
    if len(related) != 1:
        return None
    passage = related[0]
    if passage["category"] != "other" or passage["conflict"] or passage.get("freight_restricted"):
        return None
    match = CLAUSE.fullmatch(" ".join(passage["quote"].split()))
    if match is None:
        return None
    threshold, upper, second_threshold, lower = map(decimal_amount, match.groups())
    allowed = {f"order value at or above dkk {match[1]}".casefold(), f"order value below dkk {match[3]}".casefold()}
    if threshold != second_threshold or any(c.casefold() not in allowed for c in passage.get("conditions", [])):
        return None
    return FreightCharge(threshold, lower, upper, None, passage["quote"])
