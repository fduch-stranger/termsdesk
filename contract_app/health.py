"""Local evidence readiness; responses contain no paths or document content."""
import os
import shutil
from pathlib import Path
from django.conf import settings


def evidence_ready(*, write=False):
    root = Path(settings.EVIDENCE_ROOT)
    try:
        if root.is_symlink() or not root.is_dir() or not os.access(root, os.R_OK | (os.W_OK if write else 0)):
            return False
        return shutil.disk_usage(root).free >= settings.EVIDENCE_MIN_FREE_BYTES
    except OSError:
        return False


def jobs_ready():
    """Resolve the queue table and every mapped column without fetching job data."""
    from django.db import connection, transaction
    from .models import Job
    try:
        quote = connection.ops.quote_name
        columns = ', '.join(quote(field.column) for field in Job._meta.concrete_fields)
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f'SELECT {columns} FROM {quote(Job._meta.db_table)} WHERE 1 = 0')
        return True
    except Exception:
        return False
