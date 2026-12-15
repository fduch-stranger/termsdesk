"""Evaluate the simple, approved EDI/email rebate clause using order placement facts."""
import re
from dataclasses import dataclass, replace
from decimal import Decimal

# Full-clause matching is intentional: an extra threshold, exception or different
# email outcome requires the ordinary contract review path.
RULE = re.compile(
    r"A (?P<rate>\d+(?:\.\d+)?)% rebate applies to purchases ordered through EDI\. "
    r"Purchases ordered by email earn no rebate\.", re.I,
)
FOLLOW_UP = "How was the order placed"
PERCENTAGE = re.compile(r"(?<![\w.-])(\d+(?:\.\d+)?)\s*(?:%|percent\b)", re.I)
ZERO = re.compile(r"\b(?:no rebate|zero|no discount|not eligible|ineligible)\b", re.I)
ASKS_CHANNEL = re.compile(r"\b(?:how was the order (?:ordered|placed)|how (?:it|the order|you|we) (?:was |is |was originally )?(?:ordered|placed)|whether .*(?:edi|e-?mail)|placement channel)\b", re.I)


@dataclass(frozen=True)
class PlacementRebate:
    category = "rebates"
    rejection_reason = "order_placement_mismatch"
    rate: str
    channel: str | None
    quote: str

    def apply(self, facts):
        channel = facts.get("placement")
        return replace(self, channel=channel if channel in ("edi", "email") else None)

    def reply(self, language="English"):
        replies = {
            "English": (f"The EDI order earns a {self.rate}% rebate.", "Purchases ordered by email earn no rebate.",
                        f"{FOLLOW_UP} — through EDI or by email? EDI orders earn {self.rate}%; email orders earn no rebate."),
            "Danish": (f"EDI-ordren giver en rabat på {self.rate} %.", "Ordrer afgivet via e-mail giver ingen rabat.",
                       f"Hvordan blev ordren afgivet – via EDI eller e-mail? EDI giver {self.rate} % rabat; e-mail giver ingen rabat."),
            "Ukrainian": (f"Замовлення через EDI дає знижку {self.rate} %.", "Замовлення електронною поштою не дає знижки.",
                          f"Як зробили замовлення — через EDI чи електронною поштою? Через EDI знижка {self.rate} %, електронною поштою знижки немає."),
        }
        edi, email, ask = replies[language]
        return {"edi": edi, "email": email, None: ask}[self.channel]

    def permits_draft(self, answer):
        # The complete published conditional statement does not book either rate.
        if answer == self.quote:
            return True
        rates = {Decimal(n) for n in PERCENTAGE.findall(answer)}
        if ZERO.search(answer):
            rates.add(Decimal(0))
        if self.channel is None:
            # An open question may list conditional alternatives, but it must
            # never also direct the reader to book a definite amount.
            if re.search(r"\b(?:book|claim|deduct|take)\s+(?:the\s+|a\s+)?\d", answer, re.I):
                return False
            return bool(ASKS_CHANNEL.search(answer)) and (not rates or rates == {Decimal(self.rate), Decimal(0)})
        expected = Decimal(self.rate) if self.channel == "edi" else Decimal(0)
        # A differently worded answer still has to pass the independent verifier.
        return not rates or rates == {expected}

    def verifier_evidence(self, passage):
        if passage["category"] != "rebates" or passage["quote"] != self.quote:
            return passage
        outcomes = [{"when": "Ordered through EDI", "outcome": f"{self.rate}% rebate"},
                    {"when": "Ordered by email", "outcome": "No rebate"}]
        return {"category": passage["category"], "quote": self.quote, "condition_outcomes": outcomes,
                "conditional": passage["conditional"], "conflict": passage["conflict"]}


def published_rule(evidence):
    rebates = [p for p in evidence if p["category"] == "rebates"]
    if len(rebates) != 1 or rebates[0]["conflict"]:
        return None
    passage = rebates[0]
    if any(c.casefold() != "ordered through edi" for c in passage.get("conditions", [])):
        return None
    match = RULE.fullmatch(" ".join(passage["quote"].split()))
    if not match or not 0 < Decimal(match["rate"]) <= 100:
        return None
    return PlacementRebate(match["rate"], None, passage["quote"])
