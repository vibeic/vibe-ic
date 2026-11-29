"""Recognize explicit named bit tables before summary-only field fallback.

Bind within a source document by BOTH declared register name and address.
Unsupported/ambiguous sections do not override another producer's fields.
No reset values, reserved-bit behavior, or access policy are inferred here.
"""
import re

_HEADING = re.compile(r'^#{1,6}\s+`*([A-Za-z_]\w*)`*\s+Register\s*\(\s*(0x[0-9a-f]+)\s*\)\s*Bit\s+Fields\s*$', re.I)
_BITS = re.compile(r'^(\d+)(?:\s*[-:]\s*(\d+))?$')


def _fields(lines, *, source, first_line):
    roles = None
    fields, spans, names = [], [], set()
    for line_number, line in enumerate(lines, first_line):
        if not line.strip().startswith('|'):
            if roles is not None:
                break
            continue
        cells = [c.strip().strip('`*') for c in line.strip().strip('|').split('|')]
        if roles is None:
            headers = [c.lower() for c in cells]
            bit = [i for i, c in enumerate(headers) if c in {'bit', 'bits', '位元', '位'}]
            name = [i for i, c in enumerate(headers) if c in {'name', 'field', '名稱', '名称'}]
            desc = [i for i, c in enumerate(headers) if c in {'description', 'function', '功能', '描述'}]
            if len(bit) == len(name) == 1:
                roles = (bit[0], name[0], desc[0] if len(desc) == 1 else None)
            continue
        if all(re.fullmatch(r'[-: ]+', c) for c in cells):
            continue
        bi, ni, di = roles
        if max(bi, ni, di or 0) >= len(cells):
            return None
        match = _BITS.fullmatch(cells[bi])
        if not match:
            return None
        lo, hi = sorted((int(match[1]), int(match[2] or match[1])))
        if any(lo <= old_hi and hi >= old_lo for old_lo, old_hi in spans):
            return None
        spans.append((lo, hi))
        name = cells[ni]
        # An explicit reserved row has its own source-owned span and policy.
        # Preserve the local description without inventing scalar behavior.
        if name.lower() in {'reserved', '保留'}:
            fields.append({'bits': str(lo) if lo == hi else f'{hi}:{lo}',
                           'field_name': name, 'role': 'reserved',
                           'description': cells[di] if di is not None else '',
                           'evidence': {'source': source, 'line': line_number,
                                        'quote': line}})
            continue
        if not re.fullmatch(r'[A-Za-z_]\w*', name) or name in names:
            return None
        names.add(name)
        fields.append({'bits': str(lo) if lo == hi else f'{hi}:{lo}',
                       'field_name': name, 'description': cells[di] if di is not None else ''})
    return fields or None


def attach_named_fields(registers, extracted):
    """Attach only one unambiguous table to an existing same-source register."""
    declarations = {}
    for source, text in extracted.items():
        if not isinstance(text, str):
            continue
        lines = text.splitlines()
        for i, line in enumerate(lines):
            heading = _HEADING.fullmatch(line.strip())
            if not heading:
                continue
            end = next((j for j in range(i + 1, len(lines))
                        if re.match(r'^#{1,6}\s', lines[j].strip())), len(lines))
            key = (f'input/docs/{source}', heading[1], int(heading[2], 16))
            declarations.setdefault(key, []).append(_fields(
                lines[i + 1:end], source=key[0], first_line=i + 2))
    for row in registers:
        if not isinstance(row, dict) or row.get('fields') or row.get('bits'):
            continue
        addr = row.get('address_int')
        if addr is None:
            try:
                addr = int(row.get('address', ''), 16)
            except (ValueError, TypeError):
                continue
        tables = declarations.get((row.get('evidence'), row.get('name'), addr), [])
        def contract(table):
            return [{k: v for k, v in field.items() if k != 'evidence'}
                    for field in table] if table is not None else None
        if not tables or any(table is None or contract(table) != contract(tables[0])
                             for table in tables):
            continue
        row['fields'] = [dict(field, extraction_strategy='named_register_field_table')
                         for field in tables[0]]


# A register summary row may state its fields inside one cell:
#     [7:0] gain, [11:8] mode: 0 OFF, 1 SLOW, 2 FAST, bit12 enable
# Each item is a bit range followed by a field name; an optional list of
# `value meaning` pairs after the name is that field's enumeration.
_CELL_ITEM = re.compile(
    r'(?:\[\s*(\d+)\s*(?::\s*(\d+)\s*)?\]|\bbits?\s*(\d+)(?:\s*[-:]\s*(\d+))?)'
    r'\s*([A-Za-z_]\w*)?', re.I)
_ENUM_ITEM = re.compile(
    r"(0x[0-9a-f]+|\d+'[bdh][0-9a-f_]+|\d+)(?:\s*[:=]\s*|\s+)([A-Za-z_]\w*)",
    re.I,
)


def _code_value(code):
    if "'" in code:
        base = {'b': 2, 'd': 10, 'h': 16}[code.split("'")[1][0].lower()]
        return int(code.split("'")[1][1:].replace('_', ''), base)
    if code.lower().startswith(("0x", "0b")):
        return int(code, 0)
    return int(code, 10)


def cell_enumeration(text, width=None):
    items = [p.strip() for p in re.split(r'[,;]', text) if p.strip()]
    pairs = [_ENUM_ITEM.fullmatch(p) for p in items]
    if len(pairs) < 2 or not all(pairs):
        return None
    try:
        values = [_code_value(m[1]) for m in pairs]
    except ValueError:
        return None
    if len(set(values)) != len(values) or (width is not None and max(values).bit_length() > width):
        return None
    return [{'code': m[1], 'meaning': m[2].strip()} for m in pairs]


_ORDERED_FIELD_REFERENCE = re.compile(
    r'(?:bits?\s+(\d+)\s*(?:through|to|[-–])\s*(\d+)'
    r'|\[(\d+)\s*:\s*(\d+)\])'
    r'\s+(?:follow|use|per)\s+(?:the\s+)?ordered list in\s+'
    r'["`“]([^"`”]+)["`”]\.?', re.I
)
_LABEL_HEADING = re.compile(r'^#{1,6}\s+(.+?)\s*#*\s*$')
_ORDERED_LABEL = re.compile(r'(\d+)[.)]\s+`?([A-Za-z_]\w*)`?')


def ordered_label_sections(lines, fenced, source):
    """Find exact Markdown headings with a contiguous ordered label list."""
    for i, line in enumerate(lines):
        heading = _LABEL_HEADING.fullmatch(line.strip())
        if fenced[i] or not heading:
            continue
        start = i + 1
        while start < len(lines) and not lines[start].strip():
            start += 1
        labels = []
        for j in range(start, len(lines)):
            match = _ORDERED_LABEL.fullmatch(lines[j].strip())
            if fenced[j] or not match:
                break
            labels.append((int(match[1]), match[2], {
                "source": source, "line": j + 1, "quote": lines[j].strip()}))
        if labels:
            order = [ordinal for ordinal, _, _ in labels]
            if order in ([1] * len(labels), list(range(1, len(labels) + 1))):
                yield heading[1].casefold(), [(name, evidence) for _, name, evidence in labels]


def referenced_cell_fields(cell, label_sections, reference_evidence):
    reference = _ORDERED_FIELD_REFERENCE.fullmatch(cell)
    if not reference:
        return None
    first = int(reference[1] or reference[3])
    last = int(reference[2] or reference[4])
    matches = label_sections.get(reference[5].casefold(), [])
    if len(matches) != 1 or len(matches[0]) != abs(last - first) + 1:
        return None
    labels = matches[0]
    if len({name.casefold() for name, _ in labels}) != len(labels):
        return None
    direction = 1 if last >= first else -1
    return [
        {"bits": str(first + i * direction), "field_name": name,
         "extraction_strategy": "register_table_cell_fields",
         "evidence": evidence, "layout_reference": reference_evidence}
        for i, (name, evidence) in enumerate(labels)
    ]


_QUANTITY_BEFORE_SLICE = re.compile(
    r"(\d+(?:\.\d+)?\s+[A-Za-zµ]+)\s*\(\s*(\[\s*\d+"
    r"(?:\s*:\s*\d+)?\s*\])\s*\)"
)


def cell_fields(cell, register_name=None):
    """Parse a field list, allowing unnamed slices in an explicit Fields cell."""
    if not isinstance(cell, str) or _ORDERED_FIELD_REFERENCE.fullmatch(cell.strip()):
        return None
    if register_name and (quantity := _QUANTITY_BEFORE_SLICE.fullmatch(cell.strip())):
        cell = f"{quantity[2]} {quantity[1]}"
    # An item starts the cell or follows a separator; a range mentioned
    # inside a field's own description is part of that description.
    items = [m for m in _CELL_ITEM.finditer(cell)
             if cell[:m.start()].rstrip()[-1:] in ('', ',', ';')]
    if not items or cell[:items[0].start()].strip():
        return None
    fields, spans, names = [], [], set()
    pending_bits = []
    for i, match in enumerate(items):
        name = match[5]
        hi_text, lo_text = (match[1], match[2]) if match[1] is not None else (match[3], match[4])
        lo, hi = sorted((int(hi_text), int(lo_text or hi_text)))
        end = items[i + 1].start() if i + 1 < len(items) else len(cell)
        tail = cell[match.end():end].strip()
        rest = re.sub(r'^[:=-]\s*', '', tail.strip(',;').strip())
        if (register_name and not name and not rest and lo == hi
                and tail == ',' and i + 1 < len(items)):
            pending_bits.append(lo)
            continue
        if pending_bits:
            group = sorted([*pending_bits, lo])
            if (not name or hi != lo
                    or len(group) != len(set(group)) or len(group) != group[-1] - group[0] + 1):
                return None
            lo, hi = group[0], group[-1]
            rest = f"{name} {rest}".strip()
            name = f"BITS_{hi}_{lo}"
            pending_bits.clear()
        if not name and register_name:
            name = register_name if len(items) == 1 else f"BITS_{hi}_{lo}"
        if (not name or name in names
                or any(lo <= old_hi and hi >= old_lo for old_lo, old_hi in spans)):
            return None
        names.add(name)
        spans.append((lo, hi))
        field = {'bits': str(lo) if lo == hi else f'{hi}:{lo}',
                 'field_name': name, 'description': rest,
                 'extraction_strategy': 'register_table_cell_fields'}
        values = cell_enumeration(rest, hi - lo + 1)
        if values:
            field['enumerated_values'] = values
        fields.append(field)
    return fields


def attach_cell_fields(registers):
    """Give a register without fields the fields its own table cell states."""
    for row in registers:
        if not isinstance(row, dict) or row.get('fields') or row.get('bits'):
            continue
        fields = cell_fields(row.get('description'))
        if fields:
            row['fields'] = fields
