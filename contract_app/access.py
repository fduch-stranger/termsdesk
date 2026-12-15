"""Explicit group authorization; superuser/staff never bypass content access."""
from django.conf import settings
from django.db.models import CharField
from django.db.models.fields.json import KT
from django.db.models.functions import Cast

from .domain_errors import Forbidden
from .models import Agreement, Document, Supplier

PILOT_GROUP = 'termsdesk-pilot'
ROLE_GROUPS = {role: 'termsdesk-' + role for role in ('administrator', 'reviewer', 'reader')}


def has_role(actor, role):
    if not actor or not actor.is_authenticated:
        return False
    from django.contrib.auth import get_user_model
    if not get_user_model().objects.filter(pk=actor.pk, is_active=True).exists():
        return False
    names = set(actor.groups.values_list('name', flat=True))
    return PILOT_GROUP in names and ROLE_GROUPS[role] in names


def require_role(actor, role):
    if not has_role(actor, role):
        raise Forbidden('The explicitly granted pilot role is required.')


# contract controllers import new contract files themselves; every other job stays administrator-only.
IMPORT_ROLES = ('reviewer', 'administrator')


def can_import(actor):
    return any(has_role(actor, role) for role in IMPORT_ROLES)


def require_job_role(actor, kind):
    if kind == 'import' and can_import(actor):
        return
    require_role(actor, 'administrator')


def can_read_content(actor):
    return has_role(actor, 'reviewer') or has_role(actor, 'reader')


def visible_agreements(actor):
    if has_role(actor, 'reviewer'):
        return Agreement.objects.all()
    if has_role(actor, 'reader'):
        supplier_ids = Supplier.objects.filter(legal_entity=settings.FINANCE_WORKSPACE).annotate(
            workspace_supplier=Cast("pk", CharField()),
        ).values("workspace_supplier")
        return Agreement.objects.annotate(
            published_supplier=KT("completeness_snapshot__agreement__supplier_id"),
        ).filter(published_supplier__in=supplier_ids)
    return Agreement.objects.none()


def visible_documents(actor):
    if has_role(actor, 'reviewer'):
        return Document.objects.all()
    if not has_role(actor, 'reader'):
        return Document.objects.none()
    ids = set()
    for snapshot in visible_agreements(actor).values_list('completeness_snapshot', flat=True):
        ids.update(snapshot.get('document_ids', []))
    return Document.objects.filter(id__in=ids)


def agreement_documents(actor, agreement):
    """Evidence links are content: readers use this agreement's approved snapshot."""
    if has_role(actor, 'reviewer'):
        return Document.objects.filter(agreementdocument__agreement=agreement).distinct()
    if has_role(actor, 'reader') and agreement.completeness_snapshot:
        return Document.objects.filter(id__in=agreement.completeness_snapshot.get('document_ids', []))
    return Document.objects.none()
