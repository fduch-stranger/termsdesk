"""Finite, non-sanitizing PDF admission profile. Call inside OS-isolated parser."""
from collections import deque
from io import BytesIO
import logging
import math
from urllib.parse import urlsplit
import pypdf
from pypdf import PdfReader
from pypdf.generic import (DictionaryObject, ArrayObject, StreamObject, IndirectObject,
    NameObject, TextStringObject, ByteStringObject, BooleanObject, NullObject, NumberObject, read_object)
from pypdf._utils import read_non_whitespace, skip_over_comment
from pypdf.errors import PdfReadError

POLICY = 'pdf-static-signature-v1'
ISOLATED_POLICY = 'pdf-isolated-pages-v1'
MAX_OBJECTS, MAX_DEPTH, MAX_ENTRIES = 50000, 64, 10000
MAX_FIELDS, MAX_FIELD_DEPTH, MAX_REVISIONS, MAX_PAGES = 256, 16, 32, 300

class PdfPolicyError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)

def fail(code='pdf_structure_unsupported'):
    raise PdfPolicyError(code)

def resolve(v):
    return v.get_object() if isinstance(v, IndirectObject) else v

def ident(v):
    return ('ref', v.idnum, v.generation) if isinstance(v, IndirectObject) else ('direct', id(v))

def integer(v):
    return isinstance(v, (int, NumberObject)) and not isinstance(v, (bool, BooleanObject))

def number(v):
    return not isinstance(v, (bool, BooleanObject)) and isinstance(v, (int, float)) and math.isfinite(v)

def string(v):
    return isinstance(v, (TextStringObject, ByteStringObject))

def check(ok, code='pdf_structure_unsupported'):
    if not ok:
        fail(code)

def keys(d, allowed):
    check(isinstance(d, DictionaryObject) and not isinstance(d, StreamObject))
    check(set(d) <= set(allowed.split()))

def numeric(v, size=None):
    v = resolve(v)
    check(isinstance(v, ArrayObject) and (size is None or len(v) == size) and all(number(resolve(x)) for x in v))

class _RejectWarnings(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.WARNING:
            fail('malformed_document')

class BoundedReader(PdfReader):
    """Pinned 6.19.0 xref control flow; no repair paths, distinct hybrid offsets."""
    def __init__(self, data):
        self.file_size = len(data)
        self.revision_offsets = set()
        self.supplement_offsets = set()
        super().__init__(BytesIO(data), strict=True)

    def _offset(self, value):
        check(integer(value) and 0 < value < self.file_size, 'malformed_document')
        return int(value)

    def _read_xref_tables_and_trailers(self, stream, startxref, xref_issue_nr):
        check(not xref_issue_nr, 'malformed_document')
        self.xref, self.xref_free_entry, self.xref_objStm = {}, {}, {}
        self.trailer = DictionaryObject()
        while startxref is not None:
            startxref = self._offset(startxref)
            check(startxref not in self.revision_offsets | self.supplement_offsets, 'malformed_document')
            self.revision_offsets.add(startxref)
            check(len(self.revision_offsets) <= MAX_REVISIONS, 'pdf_revision_limit')
            stream.seek(startxref)
            marker = stream.read(1)
            if marker == b'x':
                startxref = self._read_xref(stream)
            elif marker.isdigit():
                section = self._read_pdf15_xref_stream(stream)
                self._process_xref_stream(section)
                startxref = section.get('/Prev')
            else:
                fail('malformed_document')

    def _read_xref(self, stream):
        self._read_standard_xref_table(stream)
        check(bool(stream.read(1)), 'malformed_document')
        stream.seek(-1, 1)
        read_non_whitespace(stream)
        stream.seek(-1, 1)
        trailer = read_object(stream, self)
        check(isinstance(trailer, DictionaryObject), 'malformed_document')
        for key, value in trailer.items():
            if key not in self.trailer:
                self.trailer[key] = value
        if '/XRefStm' in trailer:
            offset = self._offset(trailer['/XRefStm'])
            check(offset not in self.revision_offsets | self.supplement_offsets, 'malformed_document')
            self.supplement_offsets.add(offset)
            previous = stream.tell()
            stream.seek(offset + 1)
            supplement = self._read_pdf15_xref_stream(stream)
            if '/Prev' in supplement:
                self._offset(supplement['/Prev'])
                check(supplement['/Prev'] == trailer.get('/Prev'), 'malformed_document')
            stream.seek(previous)
        return trailer.get('/Prev')

    def _rebuild_xref_table(self, stream):
        fail('malformed_document')

FORBIDDEN = set('/AA /JS /JavaScript /XFA /EmbeddedFiles /EF /RichMediaContent /RichMediaSettings /Collection'.split())
COMMON = '/Type /Subtype /Rect /P /F /AP /AS /Border /BS /C /NM /M /Contents /StructParent'
FIELD = '/FT /Parent /Kids /T /TU /TM /Ff /V /DV /DR'
WIDGET = COMMON + ' /MK'

class Profile:
    def __init__(self, reader, length):
        self.reader, self.length = reader, length
        self.nodes = []
        self.pages, self.widgets, self.allowed_actions = {}, {}, set()
        self.signature_fields = self.uri = False
        self.annotation_owners = set()

    def graph(self):
        queue = deque([(self.reader.trailer, 0)])
        seen = {ident(self.reader.trailer)}
        while queue:
            raw, depth = queue.popleft()
            check(len(seen) <= MAX_OBJECTS and depth <= MAX_DEPTH, 'pdf_structure_limit')
            obj = resolve(raw)
            check(obj is not None, 'malformed_document')
            if not isinstance(obj, (DictionaryObject, ArrayObject)):
                continue
            self.nodes.append(obj)
            check(len(obj) <= MAX_ENTRIES, 'pdf_structure_limit')
            children = [dict.__getitem__(obj, k) for k in sorted(obj)] if isinstance(obj, DictionaryObject) else obj
            for child in children:
                if isinstance(child, (IndirectObject, DictionaryObject, ArrayObject)):
                    identity = ident(child)
                    if identity not in seen:
                        seen.add(identity)
                        queue.append((child, depth + 1))

    def destination(self, value):
        value = resolve(value)
        if isinstance(value, (NameObject, TextStringObject, ByteStringObject)):
            return
        check(isinstance(value, ArrayObject) and len(value) >= 2)
        check(isinstance(value[0], IndirectObject) and ident(value[0]) in self.pages)
        counts = {'/XYZ':3, '/Fit':0, '/FitH':1, '/FitV':1, '/FitR':4, '/FitB':0, '/FitBH':1, '/FitBV':1}
        mode = resolve(value[1])
        check(mode in counts and len(value) == counts[mode] + 2)
        check(all(number(resolve(x)) or (mode != '/FitR' and isinstance(resolve(x), NullObject)) for x in value[2:]))

    def action(self, raw, uri_allowed=False):
        obj = resolve(raw)
        check(isinstance(obj, DictionaryObject))
        self.allowed_actions.add(id(obj))
        kind = obj.get('/S')
        check(obj.get('/Type', '/Action') == '/Action')
        if kind == '/GoTo':
            keys(obj, '/Type /S /D')
            check('/D' in obj)
            self.destination(obj['/D'])
        elif kind == '/URI' and uri_allowed:
            keys(obj, '/Type /S /URI /IsMap')
            value = obj.get('/URI')
            check(isinstance(value, TextStringObject) and len(value) <= 2048 and not any(ord(c) < 32 or ord(c) == 127 for c in value))
            check(urlsplit(value).scheme.lower() in ('http', 'https', 'mailto'))
            check('/IsMap' not in obj or isinstance(obj['/IsMap'], BooleanObject) and not obj['/IsMap'].value)
            self.uri = True
        else:
            fail('active_content')

    def page_tree(self, raw, parent=None, seen=None):
        seen = set() if seen is None else seen
        key = ident(raw)
        check(key not in seen, 'malformed_document')
        seen.add(key)
        obj = resolve(raw)
        check(isinstance(obj, DictionaryObject), 'malformed_document')
        if parent is None:
            check('/Parent' not in obj, 'malformed_document')
        else:
            check(ident(obj.get('/Parent')) == parent, 'malformed_document')
        if obj.get('/Type') == '/Page':
            self.pages[key] = obj
        else:
            check(obj.get('/Type') == '/Pages' and isinstance(obj.get('/Kids'), ArrayObject), 'malformed_document')
            for child in obj['/Kids']:
                self.page_tree(child, key, seen)

    def appearance(self, ap):
        ap = resolve(ap)
        keys(ap, '/N /R /D')
        for raw in ap.values():
            value = resolve(raw)
            if isinstance(value, StreamObject):
                continue
            check(isinstance(value, DictionaryObject) and all(isinstance(k, NameObject) and isinstance(resolve(v), StreamObject) for k,v in value.items()))

    def annotation(self, obj, page, merged=False):
        self.annotation_owners.add(id(obj))
        subtype = obj.get('/Subtype')
        extensions = {'/Widget':FIELD+' /MK', '/Link':'/Dest /A /H /QuadPoints', '/Text':'/Name /Open', '/Highlight':'/QuadPoints', '/Underline':'/QuadPoints', '/Squiggly':'/QuadPoints', '/StrikeOut':'/QuadPoints', '/Stamp':'/Name'}
        check(subtype in extensions)
        keys(obj, COMMON+' '+extensions[subtype])
        check(obj.get('/Type', '/Annot') == '/Annot')
        check('/Rect' in obj)
        numeric(obj['/Rect'], 4)
        if '/P' in obj:
            check(ident(obj.get('/P')) == page)
        for k in ('/F', '/StructParent'):
            if k in obj: check(integer(obj[k]))
        for k in ('/AS', '/H', '/Name'):
            if k in obj: check(isinstance(obj[k], NameObject))
        for k in ('/NM', '/M', '/Contents'):
            if k in obj: check(string(obj[k]))
        for k in ('/Border', '/C', '/QuadPoints'):
            if k in obj: numeric(obj[k])
        if '/QuadPoints' in obj: check(len(obj['/QuadPoints']) % 8 == 0)
        if '/Open' in obj: check(isinstance(obj['/Open'], BooleanObject))
        if '/AP' in obj: self.appearance(obj['/AP'])
        if '/BS' in obj:
            bs = obj['/BS']; keys(bs, '/Type /W /S /D')
            for k in ('/Type', '/S'):
                if k in bs: check(isinstance(bs[k], NameObject))
            if '/W' in bs: check(number(bs['/W']))
            if '/D' in bs: numeric(bs['/D'])
        if '/MK' in obj:
            mk = obj['/MK']; keys(mk, '/R /BC /BG /CA /RC /AC /I /RI /IX /IF /TP')
            for k in ('/R','/TP'):
                if k in mk: check(integer(mk[k]))
            for k in ('/BC','/BG'):
                if k in mk: numeric(mk[k])
            for k in ('/CA','/RC','/AC'):
                if k in mk: check(string(mk[k]))
            for k in ('/I','/RI','/IX'):
                if k in mk: check(isinstance(mk[k], StreamObject))
            if '/IF' in mk: check(isinstance(mk['/IF'], DictionaryObject) and not isinstance(mk['/IF'], StreamObject))
        if subtype == '/Link':
            check(not ('/Dest' in obj and '/A' in obj))
            if '/Dest' in obj: self.destination(obj['/Dest'])
            if '/A' in obj: self.action(obj.get('/A'), True)

    def signature(self, raw):
        obj = resolve(raw)
        if isinstance(obj, NullObject): return
        keys(obj, '/Type /Filter /SubFilter /Contents /ByteRange /Name /M /Location /Reason /ContactInfo /Reference /Prop_Build /Prop_AuthTime /Prop_AuthType')
        check(obj.get('/Type', '/Sig') == '/Sig')
        for k in ('/Filter','/SubFilter'):
            if k in obj: check(isinstance(obj[k], NameObject))
        for k in ('/Contents','/Name','/M','/Location','/Reason','/ContactInfo'):
            if k in obj: check(string(obj[k]))
        for k in ('/Prop_AuthTime','/Prop_AuthType'):
            if k in obj: check(integer(obj[k]))
        if '/Prop_Build' in obj: check(isinstance(obj['/Prop_Build'], DictionaryObject) and not isinstance(obj['/Prop_Build'], StreamObject))
        if '/ByteRange' in obj:
            ranges = obj['/ByteRange']
            check(isinstance(ranges, ArrayObject) and 4 <= len(ranges) <= 32 and len(ranges) % 2 == 0 and all(integer(x) and x >= 0 for x in ranges))
            end = 0
            for start, length in zip(ranges[::2], ranges[1::2]):
                check(start >= end and start + length <= self.length)
                end = start + length
        if '/Reference' in obj:
            refs = obj['/Reference']; check(isinstance(refs, ArrayObject))
            for raw_ref in refs:
                ref = resolve(raw_ref); keys(ref, '/Type /TransformMethod /TransformParams /Data /DigestMethod')
                check(ref.get('/Type','/SigRef') == '/SigRef' and ref.get('/TransformMethod') in ('/DocMDP','/FieldMDP'))
                if '/Data' in ref: check(isinstance(ref.get('/Data'), IndirectObject))
                if '/DigestMethod' in ref: check(isinstance(ref['/DigestMethod'], NameObject))
                if '/TransformParams' in ref:
                    params = ref['/TransformParams']; keys(params, '/Type /V /P /Action /Fields')
                    check(params.get('/Type','/TransformParams') == '/TransformParams')
                    if '/V' in params: check(isinstance(params['/V'], NameObject))
                    if '/P' in params: check(integer(params['/P']) and 1 <= params['/P'] <= 3)
                    if '/Action' in params: check(params['/Action'] in ('/All','/Include','/Exclude'))
                    if '/Fields' in params: check(isinstance(params['/Fields'], ArrayObject) and all(string(resolve(v)) for v in params['/Fields']))

    def fields(self, form):
        keys(form, '/Fields /SigFlags /NeedAppearances /DR /DA /Q')
        check(isinstance(form.get('/Fields'), ArrayObject))
        if '/NeedAppearances' in form: check(isinstance(form['/NeedAppearances'], BooleanObject) and not form['/NeedAppearances'].value)
        if '/SigFlags' in form: check(integer(form['/SigFlags']) and 0 <= form['/SigFlags'] <= 3)
        if '/DR' in form: check(isinstance(form['/DR'], DictionaryObject))
        if '/DA' in form: check(string(form['/DA']))
        if '/Q' in form: check(integer(form['/Q']))
        seen = set()
        def visit(raw, parent=None, ft=None, depth=0, separate=False):
            key = ident(raw); check(key not in seen); seen.add(key)
            check(len(seen) <= MAX_FIELDS and depth <= MAX_FIELD_DEPTH, 'pdf_structure_limit')
            obj = resolve(raw); keys(obj, FIELD+' '+WIDGET if isinstance(obj, DictionaryObject) and obj.get('/Subtype') == '/Widget' else FIELD)
            check(('/Parent' not in obj) if parent is None else ident(obj.get('/Parent')) == parent)
            if separate: check('/FT' not in obj and '/V' not in obj and '/DV' not in obj and '/Kids' not in obj)
            ft = obj.get('/FT', ft); check(ft is None or ft == '/Sig')
            for k in ('/T','/TU','/TM'):
                if k in obj: check(string(obj[k]))
            if '/Ff' in obj: check(integer(obj['/Ff']) and obj['/Ff'] >= 0)
            if '/DR' in obj: check(isinstance(obj['/DR'], DictionaryObject))
            for k in ('/V','/DV'):
                if k in obj: self.signature(obj.get(k))
            if obj.get('/Subtype') == '/Widget':
                check('/Kids' not in obj and ft == '/Sig')
                self.widgets[key] = obj
            elif '/Kids' in obj:
                kids = obj['/Kids']; check(isinstance(kids, ArrayObject) and bool(kids))
                widget_children = [isinstance(resolve(k), DictionaryObject) and resolve(k).get('/Subtype') == '/Widget' and '/FT' not in resolve(k) for k in kids]
                check(all(widget_children) or not any(widget_children))
                if all(widget_children): check(ft == '/Sig')
                for child in kids: visit(child, key, ft, depth+1, all(widget_children))
            else: check(ft == '/Sig')
        for root in form['/Fields']: visit(root)
        self.signature_fields = bool(seen)

    def forbidden(self, obj):
        check(not FORBIDDEN.intersection(obj), 'active_content')
        check(obj.get('/Type') not in ('/Filespec','/EmbeddedFile'), 'active_content')

    def run(self):
        self.graph()
        root = self.reader.trailer['/Root']
        check(isinstance(root, DictionaryObject))
        self.page_tree(root.get('/Pages'))
        check(0 < len(self.pages) <= MAX_PAGES, 'page_limit')
        if '/AcroForm' in root: self.fields(root['/AcroForm'])
        annotated = set()
        for page_key, page in self.pages.items():
            annots = page.get('/Annots', ArrayObject()); annots = resolve(annots)
            check(isinstance(annots, ArrayObject))
            for raw in annots:
                obj = resolve(raw); check(isinstance(obj, DictionaryObject))
                self.annotation(obj, page_key)
                if obj.get('/Subtype') == '/Widget':
                    key = ident(raw); check(key in self.widgets and key not in annotated); annotated.add(key)
        check(annotated == set(self.widgets))
        if '/OpenAction' in root:
            value = root['/OpenAction']
            if isinstance(value, DictionaryObject): self.action(root.get('/OpenAction'))
            else: self.destination(value)
        for obj in self.nodes:
            if not isinstance(obj, DictionaryObject): continue
            self.forbidden(obj)
            if isinstance(obj, StreamObject): check(not {'/F','/FFilter','/FDecodeParms'}.intersection(obj), 'active_content')
            if '/A' in obj: check(id(obj) in self.annotation_owners and obj.get('/Subtype') == '/Link' and id(resolve(obj.get('/A'))) in self.allowed_actions, 'active_content')
            if '/OpenAction' in obj: check(obj is root, 'active_content')
            if obj.get('/Type') == '/Action': check(id(obj) in self.allowed_actions, 'active_content')
        return len(self.pages)

def validate_pdf(data, policy=POLICY, max_pages=300):
    """Pure structural test API; production caller MUST provide Linux isolation."""
    check(policy in (POLICY, ISOLATED_POLICY), 'parser_failed')
    check(pypdf.__version__ == '6.19.0', 'parser_failed')
    check(isinstance(data, bytes) and data.startswith(b'%PDF-'), 'malformed_document')
    check(len(data) <= 50 * 1024 * 1024, 'pdf_structure_limit')
    logger = logging.getLogger('pypdf'); handler = _RejectWarnings(); logger.addHandler(handler)
    try:
        reader = (AttachmentReader if policy == ISOLATED_POLICY else BoundedReader)(data)
        check(not reader.is_encrypted, 'encrypted_document')
        profile = (AttachmentProfile if policy == ISOLATED_POLICY else Profile)(reader, len(data))
        pages = profile.run()
        check(pages <= max_pages, 'page_limit')
        return {'pages': pages, 'validation_policy': policy, 'validation_metadata': {
            'schema_version':1, 'parser_version':pypdf.__version__, 'profile':policy,
            'signature_fields':profile.signature_fields, 'URI_annotations':profile.uri,
            'xref_revisions':len(reader.revision_offsets),
            **({'attachment_count':profile.attachment_count, 'encoded_attachment_bytes':profile.encoded_attachment_bytes} if policy == ISOLATED_POLICY else {})}}
    except PdfPolicyError:
        raise
    except (PdfReadError, ValueError, TypeError, KeyError, RecursionError):
        fail('malformed_document')
    finally:
        logger.removeHandler(handler)

class AttachmentProfile(Profile):
    """Opaque embedded streams with exact raw-edge ownership; never decode payloads."""
    def graph(self):
        super().graph()
        # Classify active features before attachment grammar rejects unknown keys.
        # EF/EmbeddedFiles are context-dependent and checked after role discovery.
        active_keys = (FORBIDDEN - {'/EF', '/EmbeddedFiles'}) | {'/AF'}
        for obj in self.nodes:
            if isinstance(obj, DictionaryObject):
                check(not active_keys.intersection(obj), 'active_content')
                check(obj.get('/Subtype') != '/FileAttachment', 'active_content')
                if '/Next' in obj and ('/S' in obj or obj.get('/Type') == '/Action'):
                    fail('active_content')
                if isinstance(obj, StreamObject):
                    check(not {'/F', '/FFilter', '/FDecodeParms'}.intersection(obj), 'active_content')
        self.incoming, self.expected, self.roles = {}, {}, {}
        self.attachment_count = self.encoded_attachment_bytes = self.leaves = 0
        self.payload_owners, self.tree_seen, self.decoded_keys = {}, set(), set()
        # Record every raw edge, including repeated references, before interpreting roles.
        for parent in self.nodes:
            values = parent.items() if isinstance(parent, DictionaryObject) else enumerate(parent)
            for key, raw in values:
                if isinstance(raw, (IndirectObject, DictionaryObject, ArrayObject)):
                    obj = resolve(raw)
                    self.incoming.setdefault(id(obj), set()).add((id(parent), key))
        root = self.reader.trailer['/Root']
        check('/Names' in root)
        names = self.role(root, '/Names', 'catalog_names')
        check(isinstance(names, DictionaryObject) and not isinstance(names, StreamObject))
        check('/EmbeddedFiles' in names)
        tree = self.role(names, '/EmbeddedFiles', 'tree')
        self.tree(tree, 0)
        check(1 <= self.attachment_count <= 32, 'pdf_structure_limit')
        for identity, edges in self.expected.items():
            check(self.incoming.get(identity, set()) == edges)

    def role(self, parent, key, role, indirect=False, direct=False, reusable=False):
        raw = dict.__getitem__(parent, key) if isinstance(parent, DictionaryObject) else parent[key]
        if indirect: check(isinstance(raw, IndirectObject))
        if direct: check(not isinstance(raw, IndirectObject))
        obj = resolve(raw)
        check(isinstance(obj, (DictionaryObject, ArrayObject)))
        identity = id(obj)
        check(identity not in self.roles or reusable and self.roles[identity] == role)
        self.roles[identity] = role
        self.expected.setdefault(identity, set()).add((id(parent), key))
        return obj

    def text(self, value, limit):
        check(isinstance(value, TextStringObject) and len(value) <= limit)
        check(not any(ord(c) < 32 or 127 <= ord(c) <= 159 or ord(c) in range(0x202a,0x202f) or ord(c) in range(0x2066,0x206a) for c in value))
        return value

    def name_key(self, value):
        self.text(value, 512)
        try: raw = value.original_bytes
        except (ValueError, UnicodeError): fail()
        check(isinstance(raw, bytes))
        return raw

    def tree(self, node, depth):
        check(depth <= 8, 'pdf_structure_limit')
        check(id(node) not in self.tree_seen); self.tree_seen.add(id(node))
        keys(node, '/Names /Kids /Limits')
        check(('/Names' in node) != ('/Kids' in node))
        if '/Names' in node:
            pairs = self.role(node, '/Names', 'pairs')
            check(isinstance(pairs, ArrayObject) and bool(pairs) and len(pairs) % 2 == 0)
            self.leaves += 1
            self.attachment_count += len(pairs)//2
            check(self.leaves <= 32 and self.attachment_count <= 32, 'pdf_structure_limit')
            sequence = []
            for i in range(0, len(pairs), 2):
                key = self.name_key(pairs[i])
                check(not sequence or sequence[-1] < key)
                check(str(pairs[i]) not in self.decoded_keys)
                self.decoded_keys.add(str(pairs[i])); sequence.append(key)
                fs = self.role(pairs, i+1, 'filespec', indirect=True)
                self.filespec(fs)
            low, high = sequence[0], sequence[-1]
        else:
            children = self.role(node, '/Kids', 'kids')
            check(isinstance(children, ArrayObject) and bool(children))
            low = high = None
            for i in range(len(children)):
                child = self.role(children, i, 'tree', indirect=True)
                left, right = self.tree(child, depth+1)
                check(high is None or high < left)
                if low is None: low = left
                high = right
        if '/Limits' in node:
            limits = self.role(node, '/Limits', 'limits')
            check(isinstance(limits, ArrayObject) and len(limits) == 2)
            check(self.name_key(limits[0]) == low and self.name_key(limits[1]) == high)
        return low, high

    def filespec(self, obj):
        keys(obj, '/Type /F /UF /Desc /EF')
        check(isinstance(obj.get('/Type'), NameObject) and obj.get('/Type') == '/Filespec' and ('/F' in obj or '/UF' in obj) and '/EF' in obj)
        for key, limit in (('/F',512),('/UF',512),('/Desc',2048)):
            if key in obj: self.text(obj[key], limit)
        ef = self.role(obj, '/EF', 'ef', direct=True)
        keys(ef, '/F /UF'); check(bool(ef))
        for key in ef:
            check(key in obj)
            stream = self.role(ef, key, 'payload', indirect=True, reusable=True)
            check(id(stream) not in self.payload_owners or self.payload_owners[id(stream)] == id(obj))
            if id(stream) in self.payload_owners: continue
            self.payload_owners[id(stream)] = id(obj)
            check(isinstance(stream, StreamObject))
            check(set(stream) <= set('/Type /Subtype /Length /Filter /DecodeParms /Params'.split()))
            check(isinstance(stream.get('/Type'), NameObject) and stream.get('/Type') == '/EmbeddedFile')
            if '/Subtype' in stream: check(isinstance(stream['/Subtype'], NameObject))
            if '/Length' in stream: check(integer(stream['/Length']) and stream['/Length'] >= 0)
            check('/Filter' not in stream or isinstance(stream['/Filter'], NameObject) and stream['/Filter'] == '/FlateDecode')
            check('/DecodeParms' not in stream or isinstance(stream['/DecodeParms'], NullObject))
            check(isinstance(stream._data, bytes))
            if isinstance(self.reader, AttachmentReader):
                self.reader.validate_attachment_length(stream)
            self.encoded_attachment_bytes += len(stream._data)
            check(self.encoded_attachment_bytes <= 50*1024*1024, 'pdf_structure_limit')
            if '/Params' in stream:
                params = self.role(stream, '/Params', 'params', direct=True)
                keys(params, '/Size /CreationDate /ModDate /CheckSum')
                if '/Size' in params: check(integer(params['/Size']) and 0 <= params['/Size'] <= 50*1024*1024)
                for field in ('/CreationDate','/ModDate'):
                    if field in params: self.text(params[field],128)
                if '/CheckSum' in params:
                    value = params['/CheckSum']
                    check(string(value))
                    raw = value.original_bytes if isinstance(value, TextStringObject) else bytes(value)
                    check(len(raw) == 16)

    def forbidden(self, obj):
        role = self.roles.get(id(obj))
        exceptions = {'catalog_names':{'/EmbeddedFiles'}, 'filespec':{'/EF'}}.get(role,set())
        check(not ({'/EF', '/EmbeddedFiles'}-exceptions).intersection(obj))
        check(not (FORBIDDEN-{'/EF', '/EmbeddedFiles'}).intersection(obj), 'active_content')
        check('/AF' not in obj, 'active_content')
        if obj.get('/Type') in ('/Filespec','/EmbeddedFile'):
            check(role == {'/Filespec':'filespec','/EmbeddedFile':'payload'}[obj.get('/Type')])


class AttachmentReader(BoundedReader):
    """Reject silent length normalization only for classified attachment payloads.

    PDF stream objects cannot be inside object streams. Re-read only the raw
    dictionary at its xref offset; never decode the opaque payload. pypdf consumes
    /Length during StreamObject construction, so post-construction keys alone
    cannot establish that the serialized declaration was well-formed.
    """
    def validate_attachment_length(self, obj):
        # Called only after Filespec ownership and EmbeddedFile type validation.
        # Unrelated malformed streams retain the baseline classification order.
        indirect_reference = obj.indirect_reference
        check(isinstance(indirect_reference, IndirectObject), 'malformed_document')
        number, generation = indirect_reference.idnum, indirect_reference.generation
        offset = self.xref.get(generation, {}).get(number)
        check(integer(offset), 'malformed_document')
        position = self.stream.tell()
        try:
            self.stream.seek(offset)
            self.read_object_header(self.stream)
            check(read_non_whitespace(self.stream) == b'<' and self.stream.read(1) == b'<', 'malformed_document')
            declared = None
            entries = 0
            while True:
                token = read_non_whitespace(self.stream)
                if token == b'%':
                    self.stream.seek(-1, 1)
                    skip_over_comment(self.stream)
                    continue
                if token == b'>':
                    check(self.stream.read(1) == b'>', 'malformed_document')
                    break
                check(bool(token), 'malformed_document')
                self.stream.seek(-1, 1)
                entries += 1
                check(entries <= MAX_ENTRIES, 'pdf_structure_limit')
                key = read_object(self.stream, self)
                check(bool(read_non_whitespace(self.stream)), 'malformed_document')
                self.stream.seek(-1, 1)
                value = read_object(self.stream, self)
                if key == '/Length':
                    saved = self.stream.tell()
                    declared = resolve(value)
                    self.stream.seek(saved)
            check(integer(declared) and declared >= 0 and declared == len(obj._data), 'malformed_document')
        finally:
            self.stream.seek(position)
        return obj
