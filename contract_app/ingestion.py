"""Bounded local evidence ingestion (AC01–04). No source writes or cloud calls."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
import os
import stat
import tempfile
import zipfile
from xml.etree import ElementTree


class ImportFailure(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Candidate:
    relative_path: str
    content: bytes | None = None
    sha256: str = ""
    media_type: str = ""
    page_count: int | None = None
    error: str = ""
    segments: tuple[str, ...] = ()
    validation_metadata: dict = field(default_factory=dict)
    preview_manifest: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Inventory:
    root_id: str
    candidates: tuple[Candidate, ...]
    complete: bool = True
    scope: str = "."


def _relative(value):
    p = PurePosixPath(value)
    if not value or p.is_absolute() or '..' in p.parts or '\\' in value or '\x00' in value:
        raise ImportFailure('unsafe_path')
    return p


def _root(value):
    path = Path(value).absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ImportFailure('symlink_root')
    if not path.is_dir():
        raise ImportFailure('root_unavailable')
    return path


def _read(root, relative, max_bytes):
    """Walk by directory descriptors; O_NOFOLLOW prevents substitution races."""
    parts = _relative(relative).parts
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            new = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = new
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise ImportFailure('not_regular_file')
            if before.st_size > max_bytes:
                raise ImportFailure('file_size_limit')
            data = stream.read(max_bytes + 1)
            after = os.fstat(stream.fileno())
            if len(data) > max_bytes:
                raise ImportFailure('file_size_limit')
            if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ImportFailure('source_changed_during_read')
            return data
    finally:
        os.close(fd)


def validate_document(data, suffix, max_pages=300, max_expanded_bytes=100 * 1024 * 1024):
    """Validate container signatures, encryption, expansion and active content."""
    suffix = suffix.lower()
    if suffix == '.pdf':
        if not data.startswith(b'%PDF-'):
            raise ImportFailure('signature_mismatch')
        try:
            from pypdf import PdfReader
            pdf = PdfReader(BytesIO(data), strict=True)
            if pdf.is_encrypted:
                raise ImportFailure('encrypted_document')
            count = len(pdf.pages)
            if not count or count > max_pages:
                raise ImportFailure('page_limit')
            root = pdf.trailer['/Root']
            if any(k in root for k in ('/AA', '/AcroForm')):
                raise ImportFailure('active_content')
            opening = root.get('/OpenAction')
            if opening is not None:
                from pypdf.generic import ArrayObject, NameObject, TextStringObject
                opening = opening.get_object()
                # A destination/page view is inert. Executable/remote action chains
                # remain quarantined rather than rejecting ordinary scan viewers.
                inert_destination = isinstance(opening, (ArrayObject, NameObject, TextStringObject))
                local_goto = isinstance(opening, dict) and opening.get('/S') == '/GoTo' and not opening.get('/Next')
                if not inert_destination and not local_goto:
                    raise ImportFailure('active_content')
            names = root.get('/Names', {})
            if hasattr(names, 'get_object'):
                names = names.get_object()
            if '/JavaScript' in names or '/EmbeddedFiles' in names:
                raise ImportFailure('active_content')
            for page in pdf.pages:
                if '/AA' in page:
                    raise ImportFailure('active_content')
                for ref in page.get('/Annots', []):
                    annotation = ref.get_object()
                    action = annotation.get('/A')
                    if action and action.get_object().get('/S') not in (None, '/GoTo'):
                        raise ImportFailure('active_content')
            return 'application/pdf', count
        except ImportFailure:
            raise
        except Exception:
            raise ImportFailure('malformed_document') from None
    if suffix == '.docx':
        if not data.startswith(b'PK\x03\x04'):
            raise ImportFailure('signature_mismatch')
        try:
            with zipfile.ZipFile(BytesIO(data)) as archive:
                entries = archive.infolist()
                names = [info.filename for info in entries]
                if len(entries) > 10000 or len(set(names)) != len(names):
                    raise ImportFailure('suspicious_archive')
                if sum(info.file_size for info in entries) > max_expanded_bytes:
                    raise ImportFailure('expanded_size_limit')
                if not {'[Content_Types].xml', 'word/document.xml'}.issubset(names):
                    raise ImportFailure('malformed_document')
                for info in entries:
                    _relative(info.filename)
                    if info.flag_bits & 1:
                        raise ImportFailure('encrypted_document')
                    if stat.S_ISLNK(info.external_attr >> 16):
                        raise ImportFailure('suspicious_archive')
                    lower = info.filename.lower()
                    if 'vbaproject' in lower or lower.startswith(('word/embeddings/', 'word/activex/')):
                        raise ImportFailure('active_content')
                    if lower.endswith(('.xml', '.rels')):
                        xml = archive.read(info)
                        if b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():
                            raise ImportFailure('active_content')
                        element = ElementTree.fromstring(xml)
                        if lower.endswith('.rels'):
                            if any(x.attrib.get('TargetMode', '').lower() == 'external' for x in element):
                                raise ImportFailure('external_relationship')
                        if lower == '[content_types].xml' and b'macroenabled' in xml.lower():
                            raise ImportFailure('active_content')
                if archive.testzip():
                    raise ImportFailure('malformed_document')
            from docx import Document
            Document(BytesIO(data))
            return 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', None
        except ImportFailure:
            raise
        except Exception:
            raise ImportFailure('malformed_document') from None
    raise ImportFailure('unsupported_format')




def enumerate_segments(data, media, pages):
    """Source coverage units only. Enumeration neither extracts nor reviews terms."""
    if media == 'application/pdf':
        return [f'page:{number}' for number in range(1, pages + 1)]
    count = 0
    with zipfile.ZipFile(BytesIO(data)) as archive:
        # Body first; paragraph order includes table cells, followed by ancillary
        # source parts in a deterministic order. Original DOCX has no page numbers.
        parts = ['word/document.xml'] + sorted(name for name in archive.namelist()
            if name.startswith(('word/header', 'word/footer', 'word/footnotes', 'word/endnotes', 'word/comments')) and name.endswith('.xml'))
        for name in parts:
            root = ElementTree.fromstring(archive.read(name))
            count += sum(1 for _ in root.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p'))
            if count > 100000:
                raise ImportFailure('source_segment_limit')
    if not count:
        raise ImportFailure('empty_document')
    return [f'paragraph:{number}' for number in range(1, count + 1)]

def validate_document_isolated(data, suffix, max_pages=300, timeout=20, *, policy='legacy-pdf-v1', return_metadata=False):
    """Separate CPU/memory-bounded parser with no inherited credentials/network API.

    Deployment must additionally enforce the parser worker's no-egress policy;
    Python auditing is defense in depth, not an OS privilege boundary.
    """
    import json
    import subprocess
    import sys
    if policy not in {'legacy-pdf-v1', 'pdf-static-signature-v1'}:
        raise ImportFailure('parser_failed')
    if policy == 'pdf-static-signature-v1' and sys.platform != 'linux':
        raise ImportFailure('parser_failed')
    code = r"""
import json, resource, sys
resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
if sys.platform != 'darwin':
    resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
def deny(event, args):
    if event.startswith('socket.') or event in ('subprocess.Popen', 'os.system', 'os.exec', 'os.posix_spawn'):
        raise PermissionError('parser capability denied')
sys.addaudithook(deny)
from contract_app.ingestion import validate_document, enumerate_segments, ImportFailure
try:
    data = sys.stdin.buffer.read()
    policy = sys.argv[3]
    metadata = {}
    if policy == 'pdf-static-signature-v1' and sys.argv[1].lower() == '.pdf':
        from contract_app.pdf_policy import validate_pdf, PdfPolicyError
        try:
            validated = validate_pdf(data, policy=policy)
        except PdfPolicyError as exc:
            raise ImportFailure(exc.code) from None
        metadata = validated['validation_metadata']
        pages = validated['pages']
        if not 0 < pages <= int(sys.argv[2]):
            raise ImportFailure('page_limit')
        media = 'application/pdf'
    else:
        media, pages = validate_document(data, sys.argv[1], int(sys.argv[2]))
    segments = enumerate_segments(data, media, pages)
    print(json.dumps({'media': media, 'pages': pages, 'segments': segments, 'metadata': metadata}))
except ImportFailure as exc:
    print(json.dumps({'error': exc.code}))
"""
    try:
        result = subprocess.run([sys.executable, '-c', code, suffix, str(max_pages), policy], input=data,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
            cwd=Path(__file__).resolve().parent.parent, env={'PATH': os.defpath})
        if result.returncode:
            raise ImportFailure('parser_failed')
        output = json.loads(result.stdout)
        if 'error' in output:
            raise ImportFailure(output['error'])
        value = output['media'], output['pages'], tuple(output['segments'])
        return (*value, output['metadata']) if return_metadata else value
    except subprocess.TimeoutExpired:
        raise ImportFailure('parser_timeout') from None
    except ImportFailure:
        raise
    except (ValueError, KeyError):
        raise ImportFailure('parser_failed') from None

def scan_root(root_id, roots, *, max_candidates=10000, max_bytes=50 * 1024 * 1024,
              max_pages=300, scope='.', max_inventory_bytes=256 * 1024 * 1024, progress=None, policy='legacy-pdf-v1'):
    """Enumerate all candidates before reading; cap failures publish nothing."""
    if root_id not in roots:
        raise ImportFailure('unknown_root')
    root = _root(roots[root_id])
    scope_path = _relative(scope)
    base = root.joinpath(*scope_path.parts)
    if any(p.is_symlink() for p in (base, *base.parents)) or not base.is_dir():
        raise ImportFailure('unsafe_scope')
    paths = []
    entries_seen = 0
    def walk(directory_fd, relative_directory, depth=0):
        nonlocal entries_seen
        if depth > 32:
            raise ImportFailure('inventory_depth_limit')
        try:
            with os.scandir(directory_fd) as entries:
                for entry in entries:
                    entries_seen += 1
                    if progress and entries_seen % 100 == 0:
                        progress()
                    if entries_seen > max_candidates * 2 + 1:
                        raise ImportFailure('inventory_limit_exceeded')
                    relative = (relative_directory / entry.name).as_posix()
                    if entry.is_dir(follow_symlinks=False):
                        child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
                        try:
                            walk(child, PurePosixPath(relative), depth + 1)
                        finally:
                            os.close(child)
                    else:
                        paths.append(relative)
                        if len(paths) > max_candidates:
                            raise ImportFailure('inventory_limit_exceeded')
        except OSError:
            raise ImportFailure('inventory_unavailable') from None
    directory_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        walk(directory_fd, scope_path)
    finally:
        os.close(directory_fd)
    candidates = []
    total_bytes = 0
    for relative in sorted(paths):
        if progress:
            progress()
        try:
            data = _read(root, relative, max_bytes)
            total_bytes += len(data)
            if total_bytes > max_inventory_bytes:
                raise ImportFailure('inventory_byte_limit')
            manifest = {}
            if policy == 'pdf-isolated-pages-v1' and Path(relative).suffix.lower() == '.pdf':
                from django.conf import settings
                from .isolated_preview import build_preview, PreviewFailure
                from .preview_storage import validate_manifest, PreviewIntegrityError
                try:
                    from .models import Document
                    from .preview_storage import verified_preview_page
                    existing = Document.objects.filter(sha256=sha256(data).hexdigest(), validation_policy=policy).first()
                    if existing:
                        # A duplicate reuses admission provenance only after both
                        # retained original and every derivative verify. Never
                        # repair missing evidence or rerender during dedup.
                        try:
                            if existing.local_blob_key != existing.sha256:
                                raise PreviewIntegrityError()
                            original = _read(_root(settings.EVIDENCE_ROOT), existing.local_blob_key, max_bytes)
                            if len(original) != existing.byte_size or sha256(original).hexdigest() != existing.sha256:
                                raise PreviewIntegrityError()
                        except (ImportFailure, OSError):
                            raise PreviewIntegrityError() from None
                        validate_manifest(existing.preview_manifest, existing.sha256, existing.page_count)
                        for page in range(1, existing.page_count + 1):
                            verified_preview_page(existing, page)
                        manifest = existing.preview_manifest
                    else:
                        manifest = build_preview(data, settings.EVIDENCE_ROOT, progress=progress)
                    validate_manifest(manifest, sha256(data).hexdigest())
                except (PreviewFailure, PreviewIntegrityError) as exc:
                    raise ImportFailure(exc.code) from None
                media, pages = 'application/pdf', len(manifest['pages'])
                segments = tuple(f'page:{n}' for n in range(1, pages + 1))
                metadata = manifest['validation_metadata']
            else:
                if policy == 'pdf-isolated-pages-v1':
                    raise ImportFailure('unsupported_format')
                media, pages, segments, metadata = validate_document_isolated(data, Path(relative).suffix, max_pages, policy=policy, return_metadata=True)
            candidates.append(Candidate(relative, data, sha256(data).hexdigest(), media, pages, segments=segments, validation_metadata=metadata, preview_manifest=manifest))
        except ImportFailure as exc:
            if exc.code == 'inventory_byte_limit':
                raise
            candidates.append(Candidate(relative, error=exc.code))
        except OSError:
            candidates.append(Candidate(relative, error='source_unavailable_or_symlink'))
    return Inventory(root_id, tuple(candidates), scope=scope)


def retain_blob(candidate, evidence_root):
    """Content-addressed no-overwrite publication; verify any existing blob."""
    if candidate.error or candidate.content is None:
        raise ImportFailure('invalid_candidate')
    if sha256(candidate.content).hexdigest() != candidate.sha256:
        raise ImportFailure('hash_mismatch')
    root = Path(evidence_root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = _root(root)
    key = candidate.sha256
    target = root / key
    fd, temp = tempfile.mkstemp(prefix='.staged-', dir=root)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(candidate.content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o400)
        try:
            os.link(temp, target)
        except FileExistsError:
            data = _read(root, key, len(candidate.content))
            if sha256(data).hexdigest() != key:
                raise ImportFailure('evidence_integrity_failure')
        return key
    finally:
        os.unlink(temp)


def import_root(root_id, roots=None, *, scope='.', job_id=None, token=None):
    """Retain inventory in one fenced DB transaction; job retains all failures."""
    from django.conf import settings
    from django.db import transaction
    from django.utils import timezone
    from .models import Agreement, AgreementDocument, AuditEvent, Document, SourceOccurrence
    from .jobs import check_fence
    from .services import lock_domain
    policy = settings.PDF_IMPORT_POLICY  # Capture once for the complete claimed attempt.
    from pypdf import __version__ as parser_version
    if job_id is not None:
        with transaction.atomic():
            claimed_job = check_fence(job_id, token)
            policy = claimed_job.result.get('validation_policy')
            if policy not in {'legacy-pdf-v1', 'pdf-static-signature-v1', 'pdf-isolated-pages-v1'}:
                raise ImportFailure('parser_failed')
    roots = roots if roots is not None else settings.IMPORT_ROOTS
    from .jobs import renew
    progress = (lambda: renew(job_id, token)) if job_id is not None else None
    inventory = scan_root(root_id, roots, scope=scope, progress=progress, policy=policy)
    # Orphan content-addressed blobs after a failed DB transaction are harmless:
    # they are inaccessible without authorized Document records and never overwritten.
    keys = {c.sha256: retain_blob(c, settings.EVIDENCE_ROOT) for c in inventory.candidates if not c.error}
    with transaction.atomic():
        lock_domain()
        if job_id is not None:
            check_fence(job_id, token)
        seen = {c.relative_path for c in inventory.candidates}
        result = {'complete': True, 'scope': scope, 'candidates': len(seen), 'imported': 0,
                  'deduplicated': 0, 'failed': 0, 'document_ids': [], 'failures': [],
                  'validation_policy': policy, 'parser_version': parser_version, 'validation_outcomes': []}
        def warn(document_ids, code, *, new_event=False):
            ids = AgreementDocument.objects.filter(document_id__in=document_ids).values_list('agreement_id', flat=True)
            for agreement in Agreement.objects.select_for_update().filter(id__in=ids):
                if new_event or code not in agreement.source_warnings or (code == 'source_unreadable' and agreement.completeness_revision == agreement.content_revision):
                    if code not in agreement.source_warnings:
                        agreement.source_warnings = [*agreement.source_warnings, code]
                    agreement.content_revision += 1
                    agreement.revision += 1
                    agreement.save(update_fields=['source_warnings', 'content_revision', 'revision'])
        def path_documents(relative_path):
            return SourceOccurrence.objects.filter(root_id=root_id, relative_path=relative_path).values_list('document_id', flat=True)

        for candidate in inventory.candidates:
            old = list(SourceOccurrence.objects.select_for_update().filter(root_id=root_id, relative_path=candidate.relative_path, presence__in=['observed', 'presence_unknown']))
            outcome = {'relative_path': candidate.relative_path, 'validation_policy': policy, 'parser_version': parser_version,
                       'code': candidate.error or 'accepted', 'metadata': candidate.validation_metadata}
            result['validation_outcomes'].append(outcome)
            if candidate.error:
                result['failed'] += 1
                result['failures'].append({'relative_path': candidate.relative_path, 'code': candidate.error})
                warn(path_documents(candidate.relative_path), 'source_unreadable')
                continue
            existing = Document.objects.filter(sha256=candidate.sha256).first()
            duplicate_failure = None
            if existing and existing.validation_policy != policy and 'pdf-isolated-pages-v1' in {existing.validation_policy, policy}:
                duplicate_failure = 'pdf_structure_unsupported'
            elif existing and policy == 'pdf-isolated-pages-v1':
                from .preview_storage import verified_preview_page, PreviewIntegrityError
                try:
                    for page in range(1, (existing.page_count or 0) + 1):
                        verified_preview_page(existing, page)
                    if not existing.page_count:
                        raise PreviewIntegrityError()
                except (PreviewIntegrityError, IndexError):
                    duplicate_failure = 'preview_integrity'
            if duplicate_failure:
                outcome['code'] = duplicate_failure
                result['failed'] += 1
                result['failures'].append({'relative_path': candidate.relative_path, 'code': duplicate_failure})
                warn([*path_documents(candidate.relative_path), existing.id], 'source_unreadable')
                continue
            document, created = Document.objects.get_or_create(sha256=candidate.sha256, defaults={
                'media_type': candidate.media_type, 'byte_size': len(candidate.content),
                'local_blob_key': keys[candidate.sha256], 'original_filename': Path(candidate.relative_path).name,
                'page_count': candidate.page_count, 'segments': list(candidate.segments),
                'coverage_missing': list(candidate.segments), 'parse_complete': True,
                'parse_version': 'source-segments-v1-no-ocr',
                'validation_policy': policy, 'validation_metadata': candidate.validation_metadata, 'preview_manifest': candidate.preview_manifest,
            })
            outcome['document_id'] = str(document.id)
            outcome['deduplicated'] = not created
            if not created and not document.parse_complete and not document.segments:
                document.segments = list(candidate.segments)
                document.coverage_missing = list(candidate.segments)
                document.parse_complete = True
                document.parse_version = 'source-segments-v1-no-ocr'
                document.save(update_fields=['segments', 'coverage_missing', 'parse_complete', 'parse_version'])
            changed = [o for o in old if o.document_id != document.id]
            for occurrence in changed:
                occurrence.presence = 'replaced'
                occurrence.save(update_fields=['presence'])
            # Preserve first-admission ancestry when known bytes return to this path.
            # Every later transition is retained in source.path_replaced audit events.
            occurrence, _ = SourceOccurrence.objects.update_or_create(document=document, root_id=root_id,
                relative_path=candidate.relative_path, defaults={'presence': 'observed'},
                create_defaults={'presence': 'observed', **({'replaced_occurrence': changed[-1]} if changed else {})})
            if changed:
                warn(path_documents(candidate.relative_path), 'source_changed', new_event=True)
                AuditEvent.objects.create(actor_identifier='import-worker', action='source.path_replaced', object_id=str(occurrence.id), references={'previous_occurrence_ids': [str(o.id) for o in changed]})
            result['imported' if created else 'deduplicated'] += 1
            result['document_ids'].append(str(document.id))
        prior = SourceOccurrence.objects.select_for_update().filter(root_id=root_id, presence='observed')
        for occurrence in prior:
            in_scope = scope == '.' or occurrence.relative_path.startswith(scope.rstrip('/') + '/')
            if in_scope and occurrence.relative_path not in seen:
                occurrence.presence = 'presence_unknown'
                occurrence.save(update_fields=['presence'])
                warn(path_documents(occurrence.relative_path), 'source_missing', new_event=True)
        AuditEvent.objects.create(actor_identifier='import-worker', action='import.published', object_id=str(job_id or root_id), references=result)
        if job_id is not None:
            from .jobs import finish
            finish(job_id, token, result)
        return result
