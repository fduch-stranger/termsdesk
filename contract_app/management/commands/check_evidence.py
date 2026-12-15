"""Read-only integrity check for an isolated restore or existing retained evidence."""
import hashlib
import os
import re
import stat
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from contract_app.models import Document

class Command(BaseCommand):
    help = 'Check retained blob hashes and sizes without disclosing filenames or content.'
    def handle(self, *args, **options):
        checked = 0
        root = os.open(settings.EVIDENCE_ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for doc in Document.objects.iterator():
                if not re.fullmatch('[0-9a-f]{64}', doc.local_blob_key) or doc.local_blob_key != doc.sha256:
                    raise CommandError('Evidence manifest contains an invalid key.')
                try:
                    fd = os.open(doc.local_blob_key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
                    with os.fdopen(fd, 'rb') as source:
                        metadata = os.fstat(source.fileno())
                        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != doc.byte_size:
                            raise CommandError('Evidence size or file type failed verification.')
                        digest = hashlib.file_digest(source, 'sha256').hexdigest()
                        if digest != doc.sha256:
                            raise CommandError('Evidence hash failed verification.')
                except OSError:
                    raise CommandError('A retained evidence file is unavailable.') from None
                checked += 1
        finally:
            os.close(root)
        self.stdout.write(f'Verified {checked} retained evidence blobs. No file contents or paths printed.')
