"""Finite table-declared sequential register ranges; no storage inference."""
import re

# A range is written with a dash, a tilde, two or three dots or the word `to`.
# `to` is a separator only as a whole word, so `toggle` or `token` never is.
_SEP = r'\s*(?:-|~|–|—|\.\.\.?|\bto\b)\s*'
_HEX = r'0x[0-9a-fA-F][0-9a-fA-F_]*'
_ADDRESS_RANGE = re.compile(rf'({_HEX}){_SEP}({_HEX})')
_NAME_RANGE = re.compile(
    rf'([A-Za-z_][A-Za-z0-9_]*?)(\d+){_SEP}([A-Za-z_][A-Za-z0-9_]*?)(\d+)')
# A range row may instead list its registers one by one: `P_ID, P_REV, P_LEN`.
_NAME_LIST = re.compile(r'[A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)+')
# Access codes: those of the document runner's single-row register parser
# (`_reg_row_re_rst_grid`), with its optional privilege prefix, plus shadowed
# `RW-S`, bare `W1C`, and read-only with a write-one-to-clear bit (`RO/W1C`).
_ACCESS = re.compile(
    r'(?:[MDUSH])?(?:RW-S|RO\s*[/／]\s*W1C(?:\s+BITS?\s*\d+(?::\d+)?)?|W1C|R/?W1C'
    r'|R/?W|RW|RO|WO|WARL|WLRL|R-W|R|W)')
_MAX_MEMBERS = 256


def _members(name_cell):
    """The register names one name cell declares, in order, or None."""
    names = _NAME_RANGE.fullmatch(name_cell)
    if names:
        stem, first, other, last = names.groups()
        first, last = int(first), int(last)
        if stem != other or not (0 < last - first < _MAX_MEMBERS):
            return None
        return [f'{stem}{index}' for index in range(first, last + 1)]
    if _NAME_LIST.fullmatch(name_cell):
        listed = [x.strip() for x in name_cell.split(',')]
        if len(listed) <= _MAX_MEMBERS and len({x.lower() for x in listed}) == len(listed):
            return listed
    return None


def _step(lo, hi, count):
    """The address step between `count` registers declared over lo..hi.

    One contiguous register per address unit (`hi - lo + 1 == count`) is the
    original rule. Otherwise the row pairs its endpoints: `lo` is the address
    of the first name and `hi` the address of the last (`0x10 to 0x1C` for
    `R0 to R3`), so the step is `(hi - lo) / (count - 1)`, accepted only when
    it divides evenly and is a power of two. A span written up to the last
    address unit of the last register (`0x10-0x1F` for four registers) fixes
    no step and stays unresolved.
    """
    if count < 2 or hi <= lo:
        return None
    if hi - lo + 1 == count:
        return 1
    if (hi - lo) % (count - 1):
        return None
    step = (hi - lo) // (count - 1)
    return step if step & (step - 1) == 0 else None


def append_documented_ranges(registers, extracted):
    """Carry name/address/access/width bindings; leave existing arrays intact.

    A row's members take addresses at the one step its span and member count
    fix (`_step`); a span that fixes none leaves the row unresolved. A width is
    carried when the table has a width column and the cell states one; a
    table without a width column states none for its range rows, exactly as
    for its single rows, and none is invented. Symbolic endpoints remain
    unresolved.
    """
    aliases = {'address': {'address','addr','offset','位址(hex)','地址'},
               'name': {'name','register','名稱','名称'},
               'access': {'r/w','rw','access'},
               'width': {'width','width(bits)','寬度','宽度'}}
    required = ('address', 'name', 'access')
    candidates = []
    for source, text in extracted.items():
        columns = None
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip().startswith('|'):
                columns = None
                continue
            cells = [x.strip().replace('`','').replace('**','') for x in line.strip().strip('|').split('|')]
            keys = [x.lower().replace(' ', '') for x in cells]
            header = {key: next((n for n,x in enumerate(keys) if x in names), None) for key,names in aliases.items()}
            if all(header[key] is not None for key in required):
                columns = header
                continue
            if columns is None or len(cells) <= max(x for x in columns.values() if x is not None):
                continue
            address = _ADDRESS_RANGE.fullmatch(cells[columns['address']])
            members = _members(cells[columns['name']])
            width = None
            if columns['width'] is not None:
                width = re.fullmatch(r'(\d+)\s*(?:each)?',cells[columns['width']],re.I)
                if not width or int(width[1]) <= 0:
                    continue
                width = int(width[1])
            access = cells[columns['access']].upper()
            if not address or not members or not _ACCESS.fullmatch(access):
                continue
            lo,hi = (int(x.replace('_',''),16) for x in address.groups())
            step = _step(lo, hi, len(members))
            if step is None:
                continue
            for offset, name in enumerate(members):
                row = {'name':name,'address':hex(lo+offset*step),'address_int':lo+offset*step,'access':access,'width_bits':width,'description':cells[-1],'evidence':f'input/docs/{source}','evidence_line':number,'extraction_strategy':'documented_contiguous_register_range'}
                if width is None:
                    del row['width_bits']
                candidates.append(row)
    # Conflicting declarations never select a winner. Existing typed records,
    # including packed arrays, stay authoritative and are never flattened. A
    # binding another table already carries (same name at the same address)
    # is the same fact and is not appended twice.
    signature=lambda x:(x['name'],x['address_int'],x['access'],x.get('width_bits'))
    for row in candidates:
        peers=[x for x in candidates if x['evidence']==row['evidence'] and (x['name']==row['name'] or x['address_int']==row['address_int'])]
        if any(signature(x)!=signature(row) for x in peers):
            continue
        if any(x.get('evidence')==row['evidence'] and (x.get('name')==row['name'] or x.get('address_int')==row['address_int'] or x.get('array')) for x in registers):
            continue
        if any(x.get('name')==row['name'] and x.get('address_int')==row['address_int'] for x in registers):
            continue
        registers.append(row)
