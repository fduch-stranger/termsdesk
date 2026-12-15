"""Synthetic demo documents: a minimal text PDF writer (no third-party dependency).

Used by the course fixtures and tests. Every document carries the synthetic document banner.
"""
from contract_app.parsing import SYNTHETIC_DOCUMENT_BANNER


def pdf(pages):
    """Minimal text PDF (Helvetica, one content stream per page)."""
    objects = ['<< /Type /Catalog /Pages 2 0 R >>', None, '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    kids = []
    for lines in pages:
        text = ['BT', '/F1 10 Tf', '14 TL', '56 780 Td']
        for line in [SYNTHETIC_DOCUMENT_BANNER, ''] + lines:
            text.append('(' + line.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)') + ") '")
        stream = '\n'.join(text + ['ET'])
        objects.append(f'<< /Length {len(stream)} >>\nstream\n{stream}\nendstream')
        objects.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R >>')
        kids.append(f'{len(objects)} 0 R')
    objects[1] = f'<< /Type /Pages /Kids [{" ".join(kids)}] /Count {len(kids)} >>'
    out, offsets = b'%PDF-1.4\n', []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f'{number} 0 obj\n{body}\nendobj\n'.encode('latin-1')
    xref = len(out)
    out += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode()
    out += b''.join(f'{o:010d} 00000 n \n'.encode() for o in offsets)
    out += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return out


# ---------------------------------------------------------------- contract-style documents (demo seed)
# Letterhead, title, parties, numbered clauses with wrapped paragraphs, schedules, signature block and
# page footer. Text stays extractable: every paragraph ends with a full stop (or colon), so
# ai_extraction.segments() can re-join wrapped lines into paragraphs.

PAGE_W, PAGE_H, MARGIN, TOP, BOTTOM = 595, 842, 64, 800, 70
# Approximate glyph widths (fraction of the font size) for left-aligned wrapping.
_NARROW, _WIDE = set("il.,;:'|!frtjI()[]-"), set('mwMW%@')


def _width(text, size, bold=False):
    total = 0.0
    for ch in text:
        total += 0.25 if ch == ' ' else 0.3 if ch in _NARROW else 0.85 if ch in _WIDE else 0.68 if ch.isupper() else 0.5
    return total * size * (1.06 if bold else 1.0)


def _wrap(text, size, width, bold=False):
    lines, line = [], ''
    for word in text.split():
        candidate = (line + ' ' + word).strip()
        if line and _width(candidate, size, bold) > width:
            lines.append(line); line = word
        else:
            line = candidate
    return lines + ([line] if line else [])


def _escape(text):
    return text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')


def contract(spec):
    """spec: letterhead (name, address), ref, title, subtitle, parties [(label, lines)], intro, clauses
    [(number, heading, [paragraphs])], schedules [(heading, [paragraphs])], place_date, signatures [(party, name, role)]."""
    body = MARGIN, PAGE_W - 2 * MARGIN
    items = []  # (font, size, x, text, gap_before) ; 'rule' and 'page' markers
    add = lambda font, size, text, gap=0, x=MARGIN: items.append(('text', font, size, x, text, gap))
    name, address = spec['letterhead']
    add('F4', 15, name)
    add('F3', 8.5, address, 2)
    items.append(('rule', 6))
    add('F3', 7.5, SYNTHETIC_DOCUMENT_BANNER, 4)
    add('F3', 8.5, 'Contract ref. ' + spec['ref'], 10)
    add('F2', 15, spec['title'], 18)
    if spec.get('subtitle'):
        add('F1', 10.5, spec['subtitle'], 4)
    add('F2', 10.5, 'BETWEEN:', 18)
    for label, lines in spec['parties']:
        for i, line in enumerate(lines):
            add('F2' if i == 0 else 'F1', 10.5, line, 8 if i == 0 else 1, MARGIN + 18)
        add('F1', 10.5, f'(the “{label}”).', 1, MARGIN + 18)
    for paragraph in spec.get('intro', []):
        for i, line in enumerate(_wrap(paragraph, 10.5, body[1])):
            add('F1', 10.5, line, 10 if i == 0 else 1)
    for number, heading, paragraphs in spec['clauses']:
        add('F2', 11, f'{number}  {heading.upper()}', 16)
        for p_index, paragraph in enumerate(paragraphs, 1):
            prefix = f'{number}.{p_index}'
            for i, line in enumerate(_wrap(paragraph, 10.5, body[1] - 30)):
                if i == 0:
                    add('F1', 10.5, prefix, 6, MARGIN)
                    items.append(('same', 'F1', 10.5, MARGIN + 30, line, 0))
                else:
                    add('F1', 10.5, line, 1, MARGIN + 30)
    add('F1', 10.5, spec['place_date'], 26)
    add('F2', 10.5, 'SIGNATURES:', 14)
    items.append(('signatures', spec['signatures']))
    for heading, paragraphs in spec.get('schedules', []):
        items.append(('page',))
        add('F2', 12, heading.upper(), 0)
        for paragraph in paragraphs:
            for i, line in enumerate(_wrap(paragraph, 10.5, body[1])):
                add('F1', 10.5, line, 7 if i == 0 else 1)
    # Layout into pages.
    pages, page, y = [], [], TOP
    def new_page():
        nonlocal page, y
        pages.append(page); page, y = [], TOP
    for item in items:
        kind = item[0]
        if kind == 'page':
            new_page(); continue
        if kind == 'rule':
            y -= item[1]; page.append(('rule', y)); y -= 4; continue
        if kind == 'signatures':
            if y - 110 < BOTTOM: new_page()
            y -= 46; col = (PAGE_W - 2 * MARGIN) / 2
            for i, (party, person, role) in enumerate(item[1]):
                x = MARGIN + i * col
                page.append(('line', x, y, x + col - 30))
                for j, (font, text) in enumerate((('F2', 'For ' + party), ('F1', person), ('F1', role))):
                    page.append(('text', font, 10, x, y - 14 - 13 * j, text))
            y -= 60; continue
        _, font, size, x, text, gap = item
        if kind == 'same':
            page.append(('text', font, size, x, y, text)); continue
        step = size * 1.38 + gap
        if y - step < BOTTOM: new_page(); step = size * 1.38
        y -= step
        page.append(('text', font, size, x, y, text))
    pages.append(page)
    total = len(pages)
    fonts = '<< /F1 3 0 R /F2 4 0 R /F3 5 0 R /F4 6 0 R >>'
    objects = ['<< /Type /Catalog /Pages 2 0 R >>', None] + [f'<< /Type /Font /Subtype /Type1 /BaseFont /{f} /Encoding /WinAnsiEncoding >>'
                                                              for f in ('Times-Roman', 'Times-Bold', 'Helvetica', 'Helvetica-Bold')]
    kids = []
    for number, content in enumerate(pages, 1):
        ops = []
        for op in content:
            if op[0] == 'rule':
                ops.append(f'0.6 w 0.2 0.35 0.28 RG {MARGIN} {op[1]:.1f} m {PAGE_W - MARGIN} {op[1]:.1f} l S')
            elif op[0] == 'line':
                ops.append(f'0.5 w 0 0 0 RG {op[1]:.1f} {op[2]:.1f} m {op[3]:.1f} {op[2]:.1f} l S')
            else:
                _, font, size, x, y, text = op
                colour = '0.25 0.25 0.25 rg' if font == 'F3' else '0.12 0.23 0.18 rg' if font == 'F4' else '0 0 0 rg'
                ops.append(f'BT {colour} /{font} {size} Tf {x:.1f} {y:.1f} Td ({_escape(text)}) Tj ET')
        footer = f'{spec["ref"]}  ·  Page {number} of {total}'
        ops.append(f'BT 0.4 0.4 0.4 rg /F3 8 Tf {MARGIN} 40 Td ({_escape(footer)}) Tj ET')
        stream = '\n'.join(ops)
        objects.append(f'<< /Length {len(stream.encode("cp1252"))} >>\nstream\n{stream}\nendstream')
        objects.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Resources << /Font {fonts} >> /Contents {len(objects)} 0 R >>')
        kids.append(f'{len(objects)} 0 R')
    objects[1] = f'<< /Type /Pages /Kids [{" ".join(kids)}] /Count {len(kids)} >>'
    out, offsets = b'%PDF-1.4\n', []
    for number, body_text in enumerate(objects, 1):
        offsets.append(len(out))
        out += f'{number} 0 obj\n{body_text}\nendobj\n'.encode('cp1252')
    xref = len(out)
    out += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode()
    out += b''.join(f'{o:010d} 00000 n \n'.encode() for o in offsets)
    out += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return out
