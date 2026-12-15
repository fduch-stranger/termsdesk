"""Local source extraction, never Finance validation or coverage confirmation.

PDF text is attempted first; image-only pages require installed Poppler and Danish
+ English Tesseract language data. Tables are retained as approximate text, never
invented cell grids. Child processes inherit no credentials and have CPU, memory,
file-size and elapsed-time caps. Production must additionally enforce the parser
worker's no-egress network policy: resource limits are not a network sandbox.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

MAX_BYTES = 50 * 1024 * 1024
MAX_TEXT_BYTES = 20 * 1024 * 1024
PARSER_VERSION = 'local-source-text-0.1'
SYNTHETIC_DOCUMENT_BANNER = 'SYNTHETIC DEMO DOCUMENT - fictional parties and figures, not a real contract.'
PDF = 'application/pdf'
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'


class ParseFailure(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class SegmentText:
    segment_id: str
    text: str
    method: str
    warnings: tuple = ('layout_and_tables_require_visual_review',)
    derivative_sha256: str = ''


@dataclass(frozen=True)
class ParseResult:
    document_hash: str
    engine_version: str
    segments: tuple
    missing_segments: tuple
    derivative_pages: tuple = ()

    @property
    def complete(self):
        return not self.missing_segments

    def as_dict(self):
        return {'schema_version': 'local-derived-page-text-0.1' if self.derivative_pages else 'local-source-text-0.1', **({'derivative_pages':list(self.derivative_pages)} if self.derivative_pages else {}), 'document_hash': self.document_hash,
                'engine_version': self.engine_version, 'segments': [{k:v for k,v in asdict(segment).items() if k != 'derivative_sha256' or v} for segment in self.segments],
                'missing_segments': list(self.missing_segments), 'complete': self.complete,
                'review_status': 'unreviewed', 'tables': 'not_structured'}


# A Python launcher avoids unsafe preexec_fn in threaded web/worker processes.
_LIMITED_EXEC = '''import os,resource,sys
resource.setrlimit(resource.RLIMIT_CPU,(int(sys.argv[1]),int(sys.argv[1])))
if sys.platform != 'darwin': resource.setrlimit(resource.RLIMIT_AS,(768*1024*1024,768*1024*1024))
resource.setrlimit(resource.RLIMIT_FSIZE,(32*1024*1024,32*1024*1024))
resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
os.execv(sys.argv[2],sys.argv[2:])
'''
_DOCX_EXTRACT = '''import json,sys,zipfile
from xml.etree import ElementTree
out=[]
with zipfile.ZipFile(sys.argv[1]) as archive:
    parts=['word/document.xml']+sorted(name for name in archive.namelist() if name.startswith(('word/header','word/footer','word/footnotes','word/endnotes','word/comments')) and name.endswith('.xml'))
    for name in parts:
        root=ElementTree.fromstring(archive.read(name))
        for paragraph in root.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p'):
            out.append(''.join(node.text or '' for node in paragraph.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t')))
with open(sys.argv[2],'w',encoding='utf-8') as stream: json.dump(out,stream,ensure_ascii=False)
'''


class LocalEngine:
    def __init__(self, *, tools=None, command_timeout=40, document_timeout=900):
        self.tools = tools or {}
        self.command_timeout = min(max(command_timeout, 1), 120)
        self.document_timeout = min(max(document_timeout, 1), 1800)

    def executable(self, name):
        path = self.tools.get(name) or shutil.which(name, path=os.defpath)
        if not path or not Path(path).is_file() or not os.access(path, os.X_OK):
            raise ParseFailure('local_ocr_dependency_unavailable')
        return str(Path(path).resolve())

    def command(self, args, directory, deadline, progress):
        if progress:
            progress()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ParseFailure('local_parse_timeout')
        timeout = min(self.command_timeout, remaining)
        env = {'PATH': os.defpath, 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
               'OMP_THREAD_LIMIT': '1', 'TMPDIR': str(directory)}
        try:
            subprocess.run([sys.executable, '-c', _LIMITED_EXEC, str(int(timeout)+1), *args],
                cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ParseFailure('local_parse_timeout') from None
        except (OSError, subprocess.CalledProcessError):
            raise ParseFailure('local_parser_failed') from None

    @staticmethod
    def text_file(path):
        try:
            if path.stat().st_size > MAX_TEXT_BYTES:
                raise ParseFailure('local_text_limit')
            return path.read_text(encoding='utf-8').strip()
        except (OSError, UnicodeError):
            raise ParseFailure('local_parser_output_invalid') from None

    def extract(self, data, media_type, segments, progress=None):
        if len(data) > MAX_BYTES:
            raise ParseFailure('file_size_limit')
        deadline = time.monotonic() + self.document_timeout
        records = []
        missing = []
        total = 0
        with tempfile.TemporaryDirectory(prefix='termsdesk-parse-') as name:
            directory = Path(name)
            source = directory / ('source.pdf' if media_type == PDF else 'source.docx')
            source.write_bytes(data)
            if media_type == PDF:
                if not 1 <= len(segments) <= 300 or list(segments) != [f'page:{n}' for n in range(1,len(segments)+1)]:
                    raise ParseFailure('source_segment_mismatch')
                text_tool = self.executable('pdftotext')
                for page, segment in enumerate(segments, 1):
                    text_path = directory / 'page.txt'
                    self.command([text_tool,'-f',str(page),'-l',str(page),'-layout','-enc','UTF-8',str(source),str(text_path)],directory,deadline,progress)
                    text = self.text_file(text_path)
                    method = 'pdf_text'
                    if not text:
                        renderer = self.executable('pdftoppm')
                        ocr = self.executable('tesseract')
                        image_base = directory / 'page'
                        self.command([renderer,'-f',str(page),'-l',str(page),'-singlefile','-scale-to','2500','-png',str(source),str(image_base)],directory,deadline,progress)
                        output_base = directory / 'ocr'
                        self.command([ocr,str(image_base)+'.png',str(output_base),'-l','dan+eng','--psm','3'],directory,deadline,progress)
                        text = self.text_file(directory / 'ocr.txt')
                        method = 'ocr_dan_eng'
                    total += len(text.encode('utf-8'))
                    if total > MAX_TEXT_BYTES:
                        raise ParseFailure('local_text_limit')
                    if text:
                        records.append(SegmentText(segment,text,method,('ocr_requires_visual_confirmation','layout_and_tables_require_visual_review') if method.startswith('ocr') else ('layout_and_tables_require_visual_review',)))
                    else:
                        missing.append(segment)
            elif media_type == DOCX:
                output = directory / 'paragraphs.json'
                self.command([sys.executable,'-c',_DOCX_EXTRACT,str(source),str(output)],directory,deadline,progress)
                try:
                    paragraphs = json.loads(self.text_file(output))
                except (ValueError, TypeError):
                    raise ParseFailure('local_parser_output_invalid') from None
                if not isinstance(paragraphs,list) or len(paragraphs) != len(segments) or list(segments) != [f'paragraph:{n}' for n in range(1,len(segments)+1)]:
                    raise ParseFailure('source_segment_mismatch')
                for segment, text in zip(segments, paragraphs):
                    if not isinstance(text,str):
                        raise ParseFailure('local_parser_output_invalid')
                    if text.strip():
                        records.append(SegmentText(segment,text,'docx_xml'))
                    else:
                        missing.append(segment)
            else:
                raise ParseFailure('unsupported_format')
        return ParseResult(sha256(data).hexdigest(),PARSER_VERSION,tuple(records),tuple(missing))

    def extract_preview(self, document, evidence_root=None, progress=None):
        """Only verified page PNG snapshots reach Tesseract; no PDF fallback."""
        from .preview_storage import verified_preview_page, validate_manifest
        validate_manifest(document.preview_manifest, document.sha256, document.page_count)
        deadline = time.monotonic() + self.document_timeout
        records, missing = [], []
        total = 0
        ocr = self.executable('tesseract')
        with tempfile.TemporaryDirectory(prefix='termsdesk-preview-ocr-') as name:
            directory = Path(name)
            for page in range(1, document.page_count + 1):
                data = verified_preview_page(document, page, evidence_root)
                image = directory / 'page.png'
                image.write_bytes(data)
                derivative_hash = sha256(data).hexdigest()
                self.command([ocr, str(image), str(directory / 'ocr'), '-l', 'dan+eng', '--psm', '3'], directory, deadline, progress)
                text = self.text_file(directory / 'ocr.txt')
                total += len(text.encode('utf-8'))
                if total > MAX_TEXT_BYTES:
                    raise ParseFailure('local_text_limit')
                segment = f'page:{page}'
                if text:
                    records.append(SegmentText(segment, text, 'ocr_dan_eng', ('ocr_requires_visual_confirmation','layout_and_tables_require_visual_review'), derivative_hash))
                else:
                    missing.append(segment)
        return ParseResult(document.sha256, PARSER_VERSION, tuple(records), tuple(missing), tuple({'page':p['page'],'derivative_sha256':p['sha256']} for p in document.preview_manifest['pages']))


def _validate_result(result, document, expected_segments):
    if not isinstance(result,ParseResult) or result.document_hash != document.sha256:
        raise ParseFailure('parser_source_hash_mismatch')
    if not isinstance(result.engine_version,str) or not result.engine_version.strip() or len(result.engine_version)>128:
        raise ParseFailure('local_parser_output_invalid')
    if document.validation_policy == 'pdf-isolated-pages-v1':
        from .preview_storage import validate_manifest
        manifest = validate_manifest(document.preview_manifest, document.sha256, document.page_count)
        expected_pages = tuple({'page':p['page'],'derivative_sha256':p['sha256']} for p in manifest['pages'])
        if result.derivative_pages != expected_pages:
            raise ParseFailure('local_parser_output_invalid')
    elif result.derivative_pages:
        raise ParseFailure('local_parser_output_invalid')
    found=[]
    for segment in result.segments:
        if not isinstance(segment,SegmentText) or not isinstance(segment.text,str) or not segment.text.strip() or segment.method not in {'pdf_text','ocr_dan_eng','docx_xml','vision_transcription'}:
            raise ParseFailure('local_parser_output_invalid')
        if any(warning not in {'ocr_requires_visual_confirmation','layout_and_tables_require_visual_review'} for warning in segment.warnings):
            raise ParseFailure('local_parser_output_invalid')
        if document.validation_policy == 'pdf-isolated-pages-v1':
            from .preview_storage import validate_manifest
            manifest = validate_manifest(document.preview_manifest, document.sha256, document.page_count)
            try:
                page = int(segment.segment_id.split(':')[1])
                if segment.method != 'ocr_dan_eng' or segment.derivative_sha256 != manifest['pages'][page-1]['sha256']:
                    raise ValueError
            except (ValueError,IndexError,KeyError):
                raise ParseFailure('local_parser_output_invalid') from None
        elif segment.derivative_sha256:
            raise ParseFailure('local_parser_output_invalid')
        found.append(segment.segment_id)
    combined=found+list(result.missing_segments)
    if len(combined)!=len(set(combined)) or set(combined)!=set(expected_segments):
        raise ParseFailure('source_segment_mismatch')
    if len(json.dumps(result.as_dict()).encode('utf-8'))>MAX_TEXT_BYTES:
        raise ParseFailure('local_text_limit')


def parse_document(document_id, *, actor=None, job_id=None, token=None, engine=None, evidence_root=None):
    """Parse retained bytes and publish once under the current job lease fence.

    The worker supplies job_id/token; direct local use needs administrator actor.
    A failed parse retains previous text and all Finance work. Missing/blank pages
    remain explicit gaps. Successful OCR NEVER resolves coverage_missing: only an
    attributed manual coverage action or a reviewed extraction flow may do that.
    """
    from django.conf import settings
    from django.db import transaction
    from .access import require_role
    from .ingestion import _read, ImportFailure
    from .models import AuditEvent, Document
    from .services import lock_domain
    from .jobs import check_fence, finish, renew
    from .preview_storage import PreviewIntegrityError

    with transaction.atomic():
        lock_domain()
        if job_id is not None:
            job=check_fence(job_id,token)
            if job.kind!='parse' or str(job.payload.get('document_id'))!=str(document_id):
                raise ParseFailure('parser_job_scope_mismatch')
            actor=job.actor
        require_role(actor,'administrator')
        document=Document.objects.get(pk=document_id)
        expected_hash=document.sha256
        expected_segments=list(document.segments)
    engine=engine or LocalEngine()
    progress=(lambda:renew(job_id,token)) if job_id is not None else None
    try:
        if document.local_blob_key!=expected_hash or not re.fullmatch('[0-9a-f]{64}',expected_hash):
            raise ParseFailure('evidence_integrity_failure')
        if not document.parse_complete or not expected_segments:
            raise ParseFailure('source_enumeration_incomplete')
        if document.media_type==PDF and (document.page_count is None or document.page_count>300 or document.page_count!=len(expected_segments)):
            raise ParseFailure('page_limit')
        if document.validation_policy == 'pdf-isolated-pages-v1':
            result=engine.extract_preview(document,evidence_root=evidence_root,progress=progress)
        else:
            data=_read(Path(evidence_root or settings.EVIDENCE_ROOT),document.local_blob_key,MAX_BYTES)
            if len(data)!=document.byte_size or sha256(data).hexdigest()!=expected_hash:
                raise ParseFailure('evidence_integrity_failure')
            result=engine.extract(data,document.media_type,expected_segments,progress=progress)
        _validate_result(result,document,expected_segments)
    except (ParseFailure,ImportFailure,PreviewIntegrityError,OSError) as failure:
        code=failure.code if isinstance(failure,(ParseFailure,ImportFailure,PreviewIntegrityError)) else 'evidence_unavailable'
        with transaction.atomic():
            lock_domain()
            if job_id is not None:
                check_fence(job_id,token)
            require_role(actor,'administrator')
            current=Document.objects.select_for_update().get(pk=document_id)
            current.failure_code=code
            current.save(update_fields=['failure_code'])
            AuditEvent.objects.create(actor_identifier=str(actor.pk),action='document.parse_failed',object_id=str(current.pk),references={'code':code})
        raise ParseFailure(code) from None
    with transaction.atomic():
        lock_domain()
        if job_id is not None:
            check_fence(job_id,token)
        require_role(actor,'administrator')
        current=Document.objects.select_for_update().get(pk=document_id)
        if current.sha256!=expected_hash or current.segments!=expected_segments:
            raise ParseFailure('parser_source_changed')
        current.parsed_text=json.dumps(result.as_dict(),ensure_ascii=False)
        current.parse_version=result.engine_version
        current.import_state='parsed'
        current.failure_code='' if result.complete else 'local_parse_incomplete'
        current.save(update_fields=['parsed_text','parse_version','import_state','failure_code'])
        counters={'document_ids':[str(current.pk)],'segments':len(result.segments),'missing':len(result.missing_segments),'complete':result.complete}
        AuditEvent.objects.create(actor_identifier=str(actor.pk),action='document.parsed',object_id=str(current.pk),references={'parser_version':result.engine_version,'document_hash':expected_hash,**counters})
        if job_id is not None:
            finish(job_id,token,counters)
        return counters


def get_parsed_segments(document):
    """Return checked local source fragments for an explicitly reviewed export.

    Callers must authorize the document and bind their selection to a canonical
    hash of the entire stored JSON payload, as original bytes alone do not bind a
    particular OCR interpretation. Returned text is unreviewed source material.
    """
    try:
        payload=json.loads(document.parsed_text)
        expected={'schema_version','document_hash','engine_version','segments','missing_segments','complete','review_status','tables'}
        derived = document.validation_policy == 'pdf-isolated-pages-v1'
        if derived:
            expected.add('derivative_pages')
        if not isinstance(payload,dict) or set(payload)!=expected or payload['schema_version']!=('local-derived-page-text-0.1' if derived else 'local-source-text-0.1') or payload['review_status']!='unreviewed' or payload['tables']!='not_structured' or payload['engine_version']!=document.parse_version:
            raise ValueError
        if not isinstance(payload['segments'],list) or not isinstance(payload['missing_segments'],list):
            raise ValueError
        records=[]
        for segment in payload['segments']:
            if not isinstance(segment,dict) or set(segment)!=({'segment_id','text','method','warnings','derivative_sha256'} if document.validation_policy == 'pdf-isolated-pages-v1' else {'segment_id','text','method','warnings'}) or not isinstance(segment['warnings'],list):
                raise ValueError
            records.append(SegmentText(segment['segment_id'],segment['text'],segment['method'],tuple(segment['warnings']),segment.get('derivative_sha256','')))
        result=ParseResult(payload['document_hash'],payload['engine_version'],tuple(records),tuple(payload['missing_segments']),tuple(payload.get('derivative_pages',[])))
        _validate_result(result,document,list(document.segments))
        if type(payload['complete']) is not bool or payload['complete']!=result.complete:
            raise ValueError
        return [{k:v for k,v in asdict(record).items() if k != 'derivative_sha256' or v} for record in result.segments]
    except (ValueError,TypeError,KeyError,AttributeError):
        raise ParseFailure('local_parsed_source_invalid') from None
