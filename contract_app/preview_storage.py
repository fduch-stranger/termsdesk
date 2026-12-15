"""Immutable raster provenance and no-follow verified evidence snapshots."""
from hashlib import sha256
import re
import struct

PROFILE = 'pdf-isolated-pages-v1'

class PreviewIntegrityError(ValueError):
    code = 'preview_integrity'
    def __init__(self):
        super().__init__(self.code)

def validate_manifest(manifest, source_sha256, page_count=None):
    def integer(value, low, high):
        return type(value) is int and low <= value <= high
    try:
        required = {'schema_version','source_sha256','profile','parser_version','renderer_version','image_digest','encoder_version','render_settings','attachment_count','encoded_attachment_bytes','pages','validation_metadata','page_count'}
        if not isinstance(manifest, dict) or set(manifest) != required:
            raise ValueError
        if type(manifest['schema_version']) is not int or manifest['schema_version'] != 1 or manifest['profile'] != PROFILE or manifest['source_sha256'] != source_sha256 or not re.fullmatch('[0-9a-f]{64}', source_sha256):
            raise ValueError
        if not re.fullmatch('sha256:[0-9a-f]{64}', manifest['image_digest']):
            raise ValueError
        if any(not isinstance(manifest[k],str) or not 1 <= len(manifest[k]) <= 256 for k in ('parser_version','renderer_version','encoder_version')):
            raise ValueError
        if not isinstance(manifest['render_settings'], dict) or not manifest['render_settings'] or not isinstance(manifest['validation_metadata'],dict):
            raise ValueError
        if not integer(manifest['attachment_count'],1,32) or not integer(manifest['encoded_attachment_bytes'],0,50*1024*1024):
            raise ValueError
        pages=manifest['pages']
        if not isinstance(pages,list) or not 1 <= len(pages) <= 300 or type(manifest['page_count']) is not int or manifest['page_count'] != len(pages) or (page_count is not None and page_count != len(pages)):
            raise ValueError
        for n,p in enumerate(pages,1):
            if not isinstance(p,dict) or set(p) != {'page','sha256','byte_size','width','height'} or type(p['page']) is not int or p['page'] != n:
                raise ValueError
            if not re.fullmatch('[0-9a-f]{64}',p['sha256']) or not integer(p['byte_size'],1,32*1024*1024) or not integer(p['width'],1,2400) or not integer(p['height'],1,2400) or p['width']*p['height']>8_000_000:
                raise ValueError
        if sum(p['byte_size'] for p in pages)>100*1024*1024:
            raise ValueError
        return manifest
    except (ValueError,TypeError,KeyError,AttributeError):
        raise PreviewIntegrityError() from None

def verified_preview_page(document, page, evidence_root=None):
    from django.conf import settings
    from .ingestion import _read, _root, ImportFailure
    if document.validation_policy != PROFILE:
        raise PreviewIntegrityError()
    manifest=validate_manifest(document.preview_manifest,document.sha256,document.page_count)
    if type(page) is not int or page < 1 or page > len(manifest['pages']):
        raise IndexError('page')
    item=manifest['pages'][page-1]
    try:
        data=_read(_root(evidence_root or settings.EVIDENCE_ROOT),item['sha256'],item['byte_size'])
        if len(data)!=item['byte_size'] or sha256(data).hexdigest()!=item['sha256'] or data[:8]!=b'\x89PNG\r\n\x1a\n' or len(data)<33 or data[12:16]!=b'IHDR' or struct.unpack('>II',data[16:24])!=(item['width'],item['height']):
            raise PreviewIntegrityError()
        return data
    except (OSError,ImportFailure):
        raise PreviewIntegrityError() from None
