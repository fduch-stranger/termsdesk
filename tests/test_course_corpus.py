from datetime import date

import pytest
from django.test import Client

from contract_app import knowledge
from contract_app.finance import retrieval
from samples.corpus import load_corpus, publish_amendment
from tests.test_domain import actors


@pytest.mark.django_db
def test_course_fixtures_publish_and_preserve_unmodified_clauses(actors, tmp_path, settings, monkeypatch):
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    settings.EVIDENCE_ROOT = tmp_path
    class Encoder:
        def embed(self, text, trace):
            return [0.0] * 256
    monkeypatch.setattr(knowledge, "Bedrock", Encoder)
    client = Client()
    client.force_login(actors["reviewer"])
    corpus = load_corpus(actors["reviewer"], client)
    _, agreements, _, sources = corpus
    supplier = agreements["CED-M"].supplier
    def eligible(day):
        return {sources[row["id"]] for row in retrieval.published_evidence(actors["reader"], supplier, date.fromisoformat(day))}
    assert eligible("2027-07-15") == {"CED-M/1", "CED-M/2", "CED-M/3"}
    publish_amendment(actors["reviewer"], corpus)
    assert eligible("2027-06-30") == {"CED-M/1", "CED-M/2", "CED-M/3"}
    assert eligible("2027-07-01") == {"CED-A/1", "CED-M/2", "CED-M/3"}
