"""Resolve a published standard-stock return condition and its personalized-stock exception."""
from dataclasses import dataclass, replace
import re


CLAUSE = ("Standard stock may be returned if unopened and approved in writing. "
          "Personalized stock is ineligible for return even if unopened and approved in writing.")
CONDITIONS = {"standard stock, unopened and approved in writing", "personalized stock"}


def normalize(text):
    return " ".join(text.casefold().split())


def eligibility(facts):
    if facts.get("stock") == "personalized":
        return "personalized_excluded"
    if facts.get("stock") == "standard" and facts.get("packaging") == "unopened":
        if facts.get("approval") == "written":
            return "permitted"
        if facts.get("approval") == "verbal":
            return "written_approval_needed"
    return "conditions_unknown"


REPLIES = {
    "permitted": ("Yes. You can return the unopened standard stock with written approval.",
                  "Ja. I kan returnere den uåbnede standardvare med skriftlig godkendelse.",
                  "Так. Нерозкритий стандартний товар можна повернути за наявності письмового погодження."),
    "personalized_excluded": ("No. Personalized stock is ineligible for return, even with written approval.",
                              "Nej. Personligt tilpassede varer kan ikke returneres, selv med skriftlig godkendelse.",
                              "Ні. Персоналізований товар не підлягає поверненню навіть за письмового погодження."),
    "written_approval_needed": ("Obtain written approval before returning the unopened standard stock.",
                                "Indhent skriftlig godkendelse, før I returnerer den uåbnede standardvare.",
                                "Отримайте письмове погодження перед поверненням нерозкритого стандартного товару."),
    "conditions_unknown": (CLAUSE,
                           "Uåbnede standardvarer kan returneres med skriftlig godkendelse. Personligt tilpassede varer kan ikke returneres.",
                           "Нерозкритий стандартний товар можна повернути з письмовим погодженням. Персоналізований товар поверненню не підлягає."),
}
# Detect opposing claims anywhere in a draft. Strip a negative phrase before looking
# for its positive counterpart, so “not eligible” has only one polarity.
DENIAL = re.compile(r"\b(?:no(?=[.,!]|$)|no returns? (?:are|is) (?:permitted|allowed)|ineligible|not (?:eligible|permitted|allowed|returnable)"
                    r"|(?:cannot|can['’]t|may not) (?:be returned|return)|(?:return is |returns are )?"
                    r"(?:denied|prohibited|forbidden|excluded)|does not qualify)\b")
PERMISSION = re.compile(r"\b(?:yes|eligible|permitted|allowed|returnable|qualif(?:y|ies)|"
                        r"(?:may|can) (?:be returned|return)|(?:approval|permission) is sufficient)\b")
NEEDS_WRITING = re.compile(r"\b(?:get|obtain|secure|request|need(?:s)?|require(?:s)?) (?:the )?written "
                           r"(?:approval|authori[sz]ation)|written (?:approval|authori[sz]ation) "
                           r"(?:is |remains )?(?:needed|required)\b")


@dataclass(frozen=True)
class StockReturn:
    outcome: str
    quote: str
    category = "returns"
    rejection_reason = "return_eligibility_mismatch"

    def apply(self, facts):
        return replace(self, outcome=eligibility(facts))

    def reply(self, language="English"):
        return REPLIES[self.outcome][("English", "Danish", "Ukrainian").index(language)]

    def permits_draft(self, answer):
        if answer.strip() in REPLIES[self.outcome]:
            return True
        text = normalize(answer)
        denied = bool(DENIAL.search(text))
        permitted = bool(PERMISSION.search(DENIAL.sub(" ", text)))
        needs_writing = bool(NEEDS_WRITING.search(text))
        if self.outcome == "permitted":
            return permitted and not denied
        if self.outcome == "personalized_excluded":
            return denied and not permitted and not needs_writing
        if self.outcome == "written_approval_needed":
            return needs_writing and not permitted
        return False


    def verifier_evidence(self, passage):
        if passage["category"] == self.category and passage["quote"] == self.quote:
            return {**passage, "return_decision": self.outcome, "applicable_outcome": self.reply()}
        return passage


def published_rule(evidence):
    returns = [p for p in evidence if p["category"] == "returns"]
    if len(returns) != 1:
        return None
    passage, = returns
    if (passage["conflict"] or passage.get("returns_restricted") or normalize(passage["quote"]) != normalize(CLAUSE)
            or any(normalize(c) not in CONDITIONS for c in (passage.get("conditions") or []))):
        return None
    return StockReturn("conditions_unknown", passage["quote"])
