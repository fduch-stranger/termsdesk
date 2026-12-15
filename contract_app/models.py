"""Retained contract evidence and publication state (AC04–11, AC19–21)."""
import uuid
from django.conf import settings
from django.db import models
from django.db.models import Q


class Entity(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        abstract = True


class Supplier(Entity):
    legal_entity = models.CharField(max_length=128)
    vendor_account = models.CharField(max_length=128)
    display_name = models.CharField(max_length=256)
    tax_identifier = models.CharField(max_length=128, blank=True)
    source_updated_at = models.DateTimeField(null=True)
    active = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['legal_entity', 'vendor_account'], name='supplier_composite_identity')]


class Agreement(Entity):
    supplier = models.ForeignKey(Supplier, null=True, on_delete=models.PROTECT)
    title = models.CharField(max_length=256)
    kind = models.CharField(max_length=32)
    parent = models.ForeignKey('self', null=True, on_delete=models.PROTECT)
    relationship_status = models.CharField(max_length=32, default='unconfirmed')
    effective_from = models.DateField(null=True)
    effective_to = models.DateField(null=True)
    open_ended_confirmed = models.BooleanField(default=False)
    owner_role = models.CharField(max_length=64, default='finance')
    language = models.CharField(max_length=32, blank=True)
    commercial_model = models.CharField(max_length=128, blank=True)
    governing_law = models.CharField(max_length=128, blank=True)
    notice_metadata = models.JSONField(default=dict)
    revision = models.PositiveIntegerField(default=1)
    content_revision = models.PositiveIntegerField(default=1)
    completeness_revision = models.PositiveIntegerField(null=True)
    completeness_snapshot = models.JSONField(null=True)
    archived_at = models.DateTimeField(null=True)
    archive_reason = models.TextField(blank=True)
    legal_hold = models.BooleanField(default=False)
    source_warnings = models.JSONField(default=list)


class Document(Entity):
    validation_policy = models.CharField(max_length=64, default='legacy-pdf-v1', db_default='legacy-pdf-v1', db_index=True,
        choices=[('legacy-pdf-v1', 'Legacy'), ('pdf-static-signature-v1', 'Static signatures'), ('pdf-isolated-pages-v1', 'Isolated pages')])
    validation_metadata = models.JSONField(default=dict, db_default={})
    preview_manifest = models.JSONField(default=dict, db_default={})

    def save(self, *args, **kwargs):
        if self.validation_policy == 'pdf-isolated-pages-v1':
            from .preview_storage import validate_manifest
            validate_manifest(self.preview_manifest, self.sha256, self.page_count)
        if not self._state.adding:
            original = type(self).objects.filter(pk=self.pk).values('preview_manifest').first()
            if original and original['preview_manifest'] != self.preview_manifest:
                raise ValueError('Document preview provenance is immutable')
        return super().save(*args, **kwargs)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(validation_policy__in=['legacy-pdf-v1', 'pdf-static-signature-v1', 'pdf-isolated-pages-v1']), name='document_validation_policy_known'), models.CheckConstraint(condition=~Q(validation_policy='pdf-isolated-pages-v1') | ~Q(preview_manifest={}), name='document_isolated_manifest_required')]
    sha256 = models.CharField(max_length=64, unique=True)
    media_type = models.CharField(max_length=128)
    byte_size = models.PositiveBigIntegerField()
    local_blob_key = models.CharField(max_length=512)
    original_filename = models.CharField(max_length=256)
    import_state = models.CharField(max_length=32, default='imported')
    extraction_state = models.CharField(max_length=32, default='not_requested')
    page_count = models.PositiveIntegerField(null=True)
    parse_version = models.CharField(max_length=128, blank=True)
    segments = models.JSONField(default=list)
    parsed_text = models.TextField(blank=True)
    coverage_missing = models.JSONField(default=list)
    parse_complete = models.BooleanField(default=False)
    failure_code = models.CharField(max_length=128, blank=True)
    legal_hold = models.BooleanField(default=False)


class SourceOccurrence(Entity):
    document = models.ForeignKey(Document, on_delete=models.PROTECT)
    root_id = models.CharField(max_length=128)
    relative_path = models.CharField(max_length=1024)
    observed_at = models.DateTimeField(auto_now=True)
    presence = models.CharField(max_length=32, default='observed')
    replaced_occurrence = models.ForeignKey('self', null=True, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['document', 'root_id', 'relative_path'], name='occurrence_identity')]


class AgreementDocument(Entity):
    agreement = models.ForeignKey(Agreement, on_delete=models.PROTECT, related_name='document_links')
    document = models.ForeignKey(Document, on_delete=models.PROTECT)
    relationship = models.CharField(max_length=64)
    confirmation_actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    confirmation_time = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['agreement', 'document'], name='agreement_document_unique')]


class StableTerm(Entity):
    agreement = models.ForeignKey(Agreement, on_delete=models.PROTECT, related_name='stable_terms')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    published_revision = models.ForeignKey('TermRevision', null=True, on_delete=models.PROTECT, related_name='+')
    revision = models.PositiveIntegerField(default=0)
    retracted_at = models.DateTimeField(null=True)


class TermRevision(Entity):
    stable_term = models.ForeignKey(StableTerm, on_delete=models.PROTECT, related_name='revisions')
    agreement = models.ForeignKey(Agreement, on_delete=models.PROTECT)
    category = models.CharField(max_length=32)
    schema_version = models.CharField(max_length=16, default='0.2')
    typed_value = models.JSONField()
    effective_from = models.DateField(null=True)
    effective_to = models.DateField(null=True)
    scope = models.JSONField(null=True)
    source_citations = models.JSONField(default=list)
    status = models.CharField(max_length=16, default='draft')
    revision = models.PositiveIntegerField()
    origin = models.CharField(max_length=16, default='manual')
    extraction_run = models.ForeignKey('ExtractionRun', null=True, on_delete=models.PROTECT)
    confidence = models.DecimalField(max_digits=8, decimal_places=6, null=True)
    previous_revision = models.ForeignKey('self', null=True, on_delete=models.PROTECT)
    action_actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    action_time = models.DateTimeField(null=True)
    rejection_reason = models.TextField(blank=True)
    unresolved_reason = models.TextField(blank=True)
    withdrawn_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['stable_term', 'revision'], name='term_revision_unique'), models.CheckConstraint(condition=Q(status='draft') | (Q(action_actor__isnull=False) & Q(action_time__isnull=False)), name='term_action_attribution')]

    def envelope(self):
        return dict(schema_version=self.schema_version, typed_value=self.typed_value, effective_from=self.effective_from.isoformat() if self.effective_from else None, effective_to=self.effective_to.isoformat() if self.effective_to else None, scope=self.scope, citations=self.source_citations)


class ReplacementEdge(Entity):
    predecessor = models.ForeignKey(StableTerm, on_delete=models.PROTECT, related_name='outgoing_edges')
    successor = models.ForeignKey(StableTerm, on_delete=models.PROTECT, related_name='incoming_edges')
    checked_predecessor_revision = models.ForeignKey(TermRevision, on_delete=models.PROTECT, related_name='+')
    checked_successor_revision = models.ForeignKey(TermRevision, on_delete=models.PROTECT, related_name='+')
    effective_from = models.DateField()
    effective_to = models.DateField(null=True)
    scope = models.JSONField()
    revision = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=16, default='confirmed')
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField(auto_now_add=True)
    revocation_reason = models.TextField(blank=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=~Q(predecessor=models.F('successor')), name='edge_no_self')]


class SourceCitation(Entity):
    document = models.ForeignKey(Document, on_delete=models.PROTECT)
    document_hash = models.CharField(max_length=64)
    locator = models.JSONField()
    exact_supporting_text = models.TextField()
    bounding_box = models.JSONField(null=True)
    rendered_artifact_hash = models.CharField(max_length=64, blank=True)


class AuditEvent(Entity):
    actor_identifier = models.CharField(max_length=256)
    action = models.CharField(max_length=128)
    object_id = models.CharField(max_length=128)
    revision = models.PositiveIntegerField(null=True)
    references = models.JSONField(default=dict)
    correlation_id = models.UUIDField(default=uuid.uuid4)


class Job(Entity):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=32)
    endpoint = models.CharField(max_length=256)
    scope_key = models.CharField(max_length=256)
    idempotency_key = models.CharField(max_length=256)
    request_hash = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=32, default='pending')
    attempts = models.PositiveIntegerField(default=0)
    fencing_token = models.PositiveBigIntegerField(default=0)
    lease_expires_at = models.DateTimeField(null=True)
    worker_id = models.CharField(max_length=128, blank=True)
    finished_at = models.DateTimeField(null=True)
    error_code = models.CharField(max_length=128, blank=True)
    result = models.JSONField(default=dict)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['actor', 'endpoint', 'idempotency_key'], name='job_idempotency'), models.UniqueConstraint(fields=['kind', 'scope_key'], condition=Q(status__in=['pending', 'running', 'retry']), name='job_active_scope')]


class ExtractionRun(Entity):
    job = models.ForeignKey(Job, null=True, on_delete=models.PROTECT)
    document_ids = models.JSONField(default=list)
    versions = models.JSONField(default=dict)
    content_hashes = models.JSONField(default=list)
    request_id = models.CharField(max_length=256, blank=True)
    status = models.CharField(max_length=32, default='pending')
    finished_at = models.DateTimeField(null=True)
    error_code = models.CharField(max_length=128, blank=True)
    coverage = models.JSONField(default=dict)


class DomainLock(models.Model):
    """Singleton serializes multi-entity domain writes; create row in migration."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)


class LoginThrottle(models.Model):
    key = models.CharField(max_length=64, unique=True)
    failures = models.PositiveIntegerField(default=0)
    window_start = models.DateTimeField(default=__import__('django.utils.timezone',fromlist=['now']).now)


class CloudBudget(Entity):
    """One approved monthly spend envelope; all monetary values use its currency."""
    account_id = models.CharField(max_length=12)
    month = models.CharField(max_length=7)
    currency = models.CharField(max_length=3, default='USD')
    approval_reference = models.CharField(max_length=256)
    ceiling = models.DecimalField(max_digits=20, decimal_places=8)
    reserved = models.DecimalField(max_digits=20, decimal_places=8, default=0)
    spent = models.DecimalField(max_digits=20, decimal_places=8, default=0)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['account_id', 'month', 'currency'], name='cloud_budget_month_identity'),
            models.CheckConstraint(condition=Q(ceiling__gt=0) & Q(reserved__gte=0) & Q(spent__gte=0), name='cloud_budget_nonnegative'),
        ]


class CloudReservation(Entity):
    budget = models.ForeignKey(CloudBudget, on_delete=models.PROTECT)
    request_key = models.CharField(max_length=256)
    region = models.CharField(max_length=64)
    model_id = models.CharField(max_length=256)
    pricing_reference = models.CharField(max_length=512)
    input_cost_per_million = models.DecimalField(max_digits=20, decimal_places=8)
    output_cost_per_million = models.DecimalField(max_digits=20, decimal_places=8)
    worst_case_cost = models.DecimalField(max_digits=20, decimal_places=8)
    actual_cost = models.DecimalField(max_digits=20, decimal_places=8, null=True)
    status = models.CharField(max_length=32, default='reserved')
    input_tokens = models.PositiveBigIntegerField(null=True)
    output_tokens = models.PositiveBigIntegerField(null=True)
    reconciled_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['budget', 'request_key'], name='cloud_reservation_request_identity'),
            models.CheckConstraint(condition=Q(worst_case_cost__gt=0) & Q(input_cost_per_million__gte=0) & Q(output_cost_per_million__gte=0), name='cloud_reservation_nonnegative'),
        ]


class ExtractionSelection(Entity):
    """Explicit Finance-reviewed outbound excerpts; never an administrator assertion."""
    agreement = models.ForeignKey(Agreement, on_delete=models.PROTECT)
    content_revision = models.PositiveIntegerField()
    document_ids = models.JSONField()
    source_versions = models.JSONField()
    segments = models.JSONField()
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField(auto_now_add=True)
    review_note = models.TextField()
    revoked_at = models.DateTimeField(null=True)


class ExtractionDispatch(Entity):
    """Durable one-shot authority to disclose one reviewed input for one job.

    Grant commits before the external call; any grant blocks automatic reissue,
    including after process loss, lease reassignment or an ambiguous response.
    """
    job = models.OneToOneField(Job, on_delete=models.PROTECT)
    run = models.OneToOneField(ExtractionRun, on_delete=models.PROTECT)
    selection = models.ForeignKey(ExtractionSelection, on_delete=models.PROTECT)
    request_id = models.CharField(max_length=256, unique=True)
    authority = models.JSONField()
    status = models.CharField(max_length=32, default='granted')
    authorized_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)


class ClauseEmbedding(models.Model):
    """Reusable vectors; access to a vector never grants access to a clause."""
    key = models.CharField(max_length=64, primary_key=True)
    vector = models.JSONField()


class FinanceExchange(Entity):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    thread = models.UUIDField(db_index=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    as_of = models.DateField()
    question = models.TextField()
    answer = models.TextField(blank=True)
    status = models.CharField(max_length=16, default="pending")
    sources = models.JSONField(default=list)
    trace = models.JSONField(default=dict)


def finance_workspace():
    return settings.FINANCE_WORKSPACE


class FinancePreference(models.Model):
    workspace = models.CharField(max_length=128, default=finance_workspace)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    language = models.CharField(max_length=32)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "workspace"], name="finance_workspace_preference")]


class KnowledgeFile(models.Model):
    document = models.OneToOneField(Document, primary_key=True, on_delete=models.CASCADE, related_name="knowledge")
    previous = models.ForeignKey(Document, null=True, on_delete=models.PROTECT, related_name="+")
    version = models.PositiveIntegerField(default=1)
    title = models.CharField(max_length=256)
    category = models.CharField(max_length=32, default="agreement")
    tags = models.JSONField(default=list)
    labels_corrected = models.BooleanField(default=False)
    status = models.CharField(max_length=16, default="queued", db_index=True)
    error = models.CharField(max_length=100, blank=True)
    lease = models.UUIDField(null=True)
    lease_until = models.DateTimeField(null=True)
    purchase_record = models.JSONField(default=dict)
    markdown = models.TextField(blank=True)
    usage = models.JSONField(default=dict)


class KnowledgeChunk(models.Model):
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="knowledge_chunks")
    position = models.PositiveIntegerField()
    locator = models.JSONField()
    text = models.TextField()
    label = models.CharField(max_length=32)
    embedding = models.ForeignKey(ClauseEmbedding, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["document", "position"], name="knowledge_chunk_position")]
