"""Reviewer-controlled source-fragment selection; saving never invokes a cloud API."""
import hashlib
from django.core import signing
from django.shortcuts import render
from django.views.decorators.http import require_http_methods
from . import models, access
from .views import api
from .domain_errors import DomainError
from .parsing import get_parsed_segments, ParseFailure
from .extraction import review_selection

@api
@require_http_methods(['GET', 'POST'])
def selection_page(request, agreement_id):
    access.require_role(request.user, 'reviewer')
    agreement = models.Agreement.objects.get(pk=agreement_id)
    documents = access.agreement_documents(request.user, agreement).order_by('id')
    rows, unavailable = [], 0
    for document in documents:
        try:
            segments = get_parsed_segments(document)
        except ParseFailure:
            unavailable += 1
            continue
        version = hashlib.sha256(document.parsed_text.encode()).hexdigest()
        for segment in segments:
            number = int(segment['segment_id'].split(':')[1])
            locator = {'kind': 'pdf_page', 'page': number} if document.media_type == 'application/pdf' else {'kind': 'docx_paragraph', 'paragraph': number}
            key = str(len(rows))
            record = {'document_hash': document.sha256, 'locator': locator, 'parsed_version': version}
            token = signing.dumps(record, salt='review-source-fragment')
            rows.append({'key': key, 'document': document, 'segment_id': segment['segment_id'], 'token': token,
                         'source_text': segment['text'], 'text': segment['text'], 'checked': False})
    error = success = None
    status = 200
    if request.method == 'POST':
        selected = []
        try:
            for row in rows:
                key = row['key']
                row['text'] = request.POST.get('text_' + key, row['text'])
                row['checked'] = key in request.POST.getlist('selected')
                if not row['checked']:
                    continue
                prior = signing.loads(request.POST.get('token_' + key, ''), salt='review-source-fragment', max_age=3600)
                current = signing.loads(row['token'], salt='review-source-fragment')
                if prior != current:
                    raise ValueError('Source interpretation changed. Reload and compare before selecting fragments.')
                selected.append({'document_hash': current['document_hash'], 'locator': current['locator'], 'text': row['text'], 'table': None})
            selection = review_selection(actor=request.user, agreement_id=agreement_id, segments=selected,
                expected_revision=int(request.POST.get('expected_revision', '0')),
                review_note=request.POST.get('review_note', ''), confirm_export=request.POST.get('confirm_export') == 'on')
            success = 'Selection recorded. No cloud request was sent. An authorized administrator can queue extraction when AWS approval is configured.'
        except (ValueError, signing.BadSignature, DomainError) as exc:
            error = str(exc)
            status = getattr(exc, 'status', 400)
    return render(request, 'contracts/selection.html', {'agreement': agreement, 'rows': rows, 'unavailable': unavailable,
        'error': error, 'success': success, 'review_note': request.POST.get('review_note', ''),
        'administrator': access.has_role(request.user, 'administrator'),
        'selections': models.ExtractionSelection.objects.filter(agreement=agreement).order_by('-reviewed_at')[:10]}, status=status)
