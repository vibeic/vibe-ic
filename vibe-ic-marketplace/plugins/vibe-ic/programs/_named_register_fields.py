"""Recognize explicit named bit tables before summary-only field fallback.

Bind within a source document by BOTH declared register name and address.
Unsupported/ambiguous sections do not override another producer's fields.
No reset values, reserved-bit behavior, or access policy are inferred here.
"""
import re

from _phase1_typed_cell import typed_cell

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


_EXPLICIT_FIELD = "register_field_columns"
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LITERAL = re.compile(r"(?:0[xX][0-9a-fA-F]+|0[bB][01]+|[0-9]+)")
_ACCESS = {"R": "RO", "W": "WO", "R/W": "RW", "RW": "RW", "RO": "RO",
           "WO": "WO", "W1C": "W1C", "RW1C": "RW1C", "RC": "RC",
           "WARL": "WARL", "WLRL": "WLRL"}
_MARKERS = {"reserved", "unused", "nc", "unassigned", "unimplemented"}
_COLUMN_NAMES = {
    "address": {"address", "addr", "offset"},
    "register": {"register", "register name"},
    "field": {"field", "field name"},
    "bits": {"bit", "bits"},
    "access": {"access", "r/w"},
    "reset": {"reset", "reset value", "default"},
    "value": {"value", "code"},
    "meaning": {"meaning", "mnemonic"},
    "description": {"description"},
}


def _numeric(cell):
    if not _LITERAL.fullmatch(cell):
        return None
    try:
        return int(cell, 0 if cell.lower().startswith(("0x", "0b")) else 10)
    except ValueError:
        return None


def _identifier(cell):
    return bool(_IDENTIFIER.fullmatch(cell)) and cell.lower() not in _MARKERS


def _table_rows(tables):
    for source, header, rows in tables:
        header = [typed_cell(cell).casefold() for cell in header]
        columns = {}
        for role, names in _COLUMN_NAMES.items():
            matches = [i for i, col in enumerate(header) if col in names]
            if len(matches) == 1:
                columns[role] = matches[0]
        if not {"address", "register"} <= columns.keys():
            continue
        for line, quote, cells in rows:
            if len(cells) != len(header):
                continue
            values = {role: typed_cell(cells[i]) for role, i in columns.items()
                      if role != "description"}
            attributes = [role for role in ("access", "reset", "value", "meaning")
                          if role in columns and cells[columns[role]].strip()]
            if attributes and not any(values[role] for role in attributes):
                continue
            address = _numeric(values["address"])
            name = values["register"]
            if address is None or not _identifier(name):
                continue
            description = cells[columns["description"]] if "description" in columns else ""
            yield (source, address, name), values, description, {
                "evidence": source, "line": line, "quote": quote,
            }


def _attach_explicit_fields(reg, rows):
    existing = reg.get("fields") or []
    if reg.get("bits") or any(field.get("synthesised_source") != "summary_table_only"
                              for field in existing):
        return
    fields = {}
    for cells, description, evidence in rows:
        name = cells["field"]
        bits = cells["bits"]
        if bits.startswith("[") and bits.endswith("]"):
            bits = bits[1:-1]
        span = _BITS.fullmatch(bits)
        if not _identifier(name) or not span:
            continue
        high, low = sorted((int(span[1]), int(span[2] or span[1])), reverse=True)
        fields.setdefault(name, []).append((high, low, cells, description, evidence))

    typed = []
    spans = []
    conflicts = {}
    for name, claims in fields.items():
        high, low = claims[0][:2]
        width = high - low + 1
        if any(row[:2] != (high, low) for row in claims):
            conflicts.update(((row[-1]["evidence"], row[-1]["line"]), row[-1]) for row in claims)
            continue
        field = {"field_name": name, "bits": str(low) if high == low else f"{high}:{low}",
                 "extraction_strategy": _EXPLICIT_FIELD}
        if claims[0][3]:
            field["description"] = claims[0][3]
        for key, parse in (("access", lambda s: _ACCESS.get(s.upper())), ("reset", _numeric)):
            values = {parse(row[2].get(key, "")) for row in claims} - {None}
            if len(values) > 1 or (key == "reset" and any(
                    value.bit_length() > width for value in values)):
                conflicts.update(((row[-1]["evidence"], row[-1]["line"]), row[-1]) for row in claims)
            elif values:
                value = next(iter(values))
                field[key] = str(value)
        meanings = {}
        for _, _, cells, _, _ in claims:
            value = _numeric(cells.get("value", ""))
            meaning = cells.get("meaning", "")
            if value is not None and value.bit_length() <= width and _identifier(meaning):
                meanings.setdefault(value, set()).add(meaning)
        if any(len(names) > 1 for names in meanings.values()):
            conflicts.update(((row[-1]["evidence"], row[-1]["line"]), row[-1]) for row in claims)
        elif meanings:
            field["encoding"] = [
                {"code": str(value), "pattern": f"{value:0{width}b}", "meaning": next(iter(names))}
                for value, names in meanings.items()
            ]
        typed.append(field)
        spans.append((low, high))
    spans.sort()
    if any(left[1] >= right[0] for left, right in zip(spans, spans[1:])):
        conflicts.update(((row[-1]["evidence"], row[-1]["line"]), row[-1]) for row in rows)
    elif typed:
        reg["fields"] = typed
    if conflicts:
        reg.setdefault("source_conflicts", []).extend(conflicts.values())


def apply_explicit_register_tables(registers, tables, add_register):
    """Use explicit columns; description and free-text reset rules stay source text."""
    summaries = {}
    fields = {}
    for key, cells, description, claim in _table_rows(tables):
        if {"bits", "field"} <= cells.keys():
            fields.setdefault(key[1:], []).append((cells, description, claim))
        elif "field" not in cells and "bits" not in cells:
            access = _ACCESS.get(cells.get("access", "").upper())
            reset = _numeric(cells.get("reset", ""))
            if access is not None or reset is not None:
                summaries.setdefault(key, []).append((access, reset, claim, cells["address"]))

    existing = {(row.get("evidence"), row.get("address_int"), row.get("name")): row
                for row in registers}
    appended = False
    for key, claims in summaries.items():
        access = {row[0] for row in claims} - {None}
        reset = {row[1] for row in claims} - {None}
        reg = existing.get(key)
        if reg is None and (len(access) > 1 or len(reset) > 1):
            source, address, name = key
            # The existing positional parser may miss reordered summary columns.
            # Keep an address already owned by a different row.
            if any(row.get("address_int") == address for row in registers):
                continue
            count = len(registers)
            literal = claims[0][3]
            addr_hex = literal.lower() if literal.lower().startswith("0x") else hex(address)
            add_register(addr_hex, name, "", "", source.removeprefix("input/docs/"))
            if len(registers) > count:
                reg = existing[key] = registers[-1]
                appended = True
        if reg is None:
            continue
        if len(access) > 1 or len(reset) > 1:
            reg["source_conflicts"] = [row[2] for row in claims]
            reg["source_conflict_fields"] = (
                (["access"] if len(access) > 1 else [])
                + (["default", "reset_value"] if len(reset) > 1 else []))
        if len(access) > 1:
            reg["access"] = ""
            for field in reg.get("fields", []):
                if (field.pop("access_inherited_from_register", False)
                        or field.get("synthesised_source") == "summary_table_only"):
                    field.pop("access", None)
        if len(reset) > 1:
            reg["default"] = ""
            reg["reset_value"] = "unspecified"
            reg.pop("reset_value_source", None)
            reg.pop("reset_value_kind", None)
        elif reset and reg.get("reset_value") in (None, "", "unspecified"):
            reg["reset_value"] = str(next(iter(reset)))
    for (_, address, name), reg in existing.items():
        if rows := fields.get((address, name)):
            _attach_explicit_fields(reg, rows)
    return appended
