"""Read-only D027 rollout preflight. Redirect output to a private local artifact."""
import json
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from contract_app import models
from contract_app.completeness import review_state, REVIEW_LIMIT


class Command(BaseCommand):
    help = 'Check completeness integrity/capacity; outputs IDs only, no source content. Keep output private.'

    @transaction.atomic
    def handle(self, *args, **options):
        if not models.DomainLock.objects.select_for_update().filter(pk=1).exists():
            raise CommandError('Domain lock is missing; repair initialization before preflight.')
        anomalies, oversized, affected = [], [], []
        for agreement in models.Agreement.objects.all().iterator(chunk_size=200):
            rows, invalid = review_state(agreement, enforce=False)
            anomalies.extend(invalid)
            if len(rows) > REVIEW_LIMIT: oversized.append(str(agreement.pk))
            if agreement.completeness_snapshot is not None and agreement.completeness_revision == agreement.content_revision and any(row['candidate'] for row in rows):
                affected.append(str(agreement.pk))
        self.stdout.write(json.dumps({'integrity_errors': anomalies, 'over_limit_agreement_ids': oversized,
                                      'affected_agreement_ids': affected, 'affected_count': len(affected)}))
        if anomalies or oversized:
            raise CommandError('Preflight failed; preserve the private report and follow the completeness repair runbook.')
