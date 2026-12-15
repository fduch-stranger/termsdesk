"""Prepare and serve the Finance desk exercise in its own local database."""
import argparse
import json
import secrets
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
DEMO_DB = "termsdesk_local"
sys.path.insert(0, str(ROOT))
os.environ.update(DJANGO_SETTINGS_MODULE="config.settings", DB_NAME=DEMO_DB,
                  FINANCE_WORKSPACE="Jensen Retail A/S", EVIDENCE_ROOT=str(ROOT / "private/termsdesk-local-evidence"))

os.environ.setdefault("DEMO_AI_EXTRACTION", "bedrock")

import django
import psycopg
from django.conf import settings
from django.core.management import call_command
from django.db import transaction
from django.test import Client
from psycopg import sql

django.setup()

from contract_app import models
from samples.walkthrough import seed_walkthrough
from django.contrib.auth.models import Group, User


def demo_users():
    path = ROOT / "private/credentials/demo-logins.json"
    passwords = json.loads(path.read_text()) if path.exists() else {}
    pilot, _ = Group.objects.get_or_create(name="termsdesk-pilot")
    for role in ("reader", "reviewer"):
        username = f"demo-{role}"
        password = passwords.setdefault(username, secrets.token_urlsafe(18))
        user, _ = User.objects.get_or_create(username=username)
        user.set_password(password)
        user.save()
        group, _ = Group.objects.get_or_create(name=f"termsdesk-{role}")
        user.groups.set([pilot, group])
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with open(path, "w", opener=lambda name, flags: os.open(name, flags, 0o600)) as handle:
        json.dump(passwords, handle, indent=2)
    return User.objects.get(username="demo-reviewer")


def prepare():
    config = settings.DATABASES["default"]
    if not settings.DEBUG or config["HOST"] not in {"localhost", "127.0.0.1"}:
        raise SystemExit("The walkthrough requires a local development database.")
    settings.EVIDENCE_ROOT.mkdir(parents=True, mode=0o700, exist_ok=True)
    with psycopg.connect(dbname="postgres", user=config["USER"], password=config["PASSWORD"],
                         host=config["HOST"], port=config["PORT"], autocommit=True) as db:
        if not db.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DEMO_DB,)).fetchone():
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DEMO_DB)))
    call_command("migrate", interactive=False, verbosity=0)
    with transaction.atomic():
        # Serialize first-time setup if two presenters open the demonstration together.
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(59402384)")
        if models.Agreement.objects.exists():
            return
        reviewer = demo_users()
        client = Client()
        client.force_login(reviewer)
        seed_walkthrough(reviewer, client)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--worker", action="store_true", help="Process uploads in the demo database.")
    args = parser.parse_args()
    prepare()
    print("Finance desk ready. Sign in as demo-reader using private/credentials/demo-logins.json.", flush=True)
    if args.worker:
        call_command("run_worker")
    elif not args.prepare_only:
        print("Open http://127.0.0.1:8013/ask/demo/ after signing in.", flush=True)
        call_command("runserver", "127.0.0.1:8013", use_reloader=False)
