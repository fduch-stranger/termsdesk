"""Run known bounded jobs; deployments supervise this worker process."""
import time
from django.core.management.base import BaseCommand
from contract_app.jobs import run_once
from contract_app.knowledge import process_next


class Command(BaseCommand):
    help = 'Process import/parse/extract jobs with database leases and fencing.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true')
        parser.add_argument('--poll-seconds', type=float, default=2)

    def handle(self, *args, **options):
        while True:
            worked = run_once()
            indexed = process_next()
            if options['once']:
                return
            if not worked and not indexed:
                time.sleep(max(0.1, min(options['poll_seconds'], 30)))
