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
        row['fields'] = [dict(field) for field in tables[0]]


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
    return int(code, 16 if code.lower().startswith("0x") else 10)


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


def cell_fields(cell):
    """Fields stated inside one register-table cell, or None.

    None means the cell is not such a list (no leading bit range, a range
    without a name, overlapping ranges or a repeated name); the caller
    keeps its whole-register fallback and the cell text stays a description.
    """
    if not isinstance(cell, str):
        return None
    # An item starts the cell or follows a separator; a range mentioned
    # inside a field's own description is part of that description.
    items = [m for m in _CELL_ITEM.finditer(cell)
             if cell[:m.start()].rstrip()[-1:] in ('', ',', ';')]
    if not items or cell[:items[0].start()].strip():
        return None
    fields, spans, names = [], [], set()
    for i, m in enumerate(items):
        name = m[5]
        hi_text, lo_text = (m[1], m[2]) if m[1] is not None else (m[3], m[4])
        try:
            lo, hi = sorted((int(hi_text), int(lo_text or hi_text)))
        except ValueError:
            return None
        if (not name or name in names
                or any(lo <= b and hi >= a for a, b in spans)):
            return None
        names.add(name)
        spans.append((lo, hi))
        end = items[i + 1].start() if i + 1 < len(items) else len(cell)
        rest = cell[m.end():end].strip().strip(',;').strip()
        rest = re.sub(r'^[:=-]\s*', '', rest)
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
