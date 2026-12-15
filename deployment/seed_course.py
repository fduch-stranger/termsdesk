"""Install the fictional course agreements on the course instance using the review workflow."""
import json
import os
from pathlib import Path
import sys
import django

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.db import transaction
from django.test import Client
from contract_app import models
from samples.walkthrough import seed_walkthrough


@transaction.atomic
def main():
    if settings.FINANCE_WORKSPACE != "Jensen Retail A/S":
        raise RuntimeError("Set the course workspace before seeding.")
    credentials = json.loads(Path("/run/course-accounts.json").read_text())
    for role in ("reader", "reviewer"):
        name = f"course-{role}"
        user, created = User.objects.get_or_create(username=name)
        if created:
            user.set_password(credentials[name])
            user.save(update_fields=["password"])
            for group in ("termsdesk-pilot", "termsdesk-" + role):
                user.groups.add(Group.objects.get_or_create(name=group)[0])
    if models.Agreement.objects.exists():
        return
    reviewer = User.objects.get(username="course-reviewer")
    # Local in-process requests run the same admission and permission checks as the reviewer UI.
    client = Client(HTTP_HOST=settings.ALLOWED_HOSTS[0], HTTP_X_FORWARDED_PROTO="https")
    client.force_login(reviewer)
    seed_walkthrough(reviewer, client)


if __name__ == "__main__":
    main()
