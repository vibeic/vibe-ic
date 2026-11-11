"""Add checked sampling identities without changing any original RTLIL byte.

Equal-clock, equal-enable registers with equal D inputs agree after capture.
A registered equality also agrees with equality of the corresponding captured
operands. All generated facts are ASSERTs, never assumptions.
"""
import argparse, collections, hashlib, json, re, shlex
from pathlib import Path

def generate(original, model):
    assert len(model['modules']) == 1 and len(re.findall('^module ', original, re.M)) == 1
    m = next(iter(model['modules'].values()))
    assert original.endswith('end\n')
    assert not any((c['type'] == '$assume' or c.get('parameters', {}).get('FLAVOR') == 'assume' for c in m['cells'].values()))
    occupied = set(m['netnames']) | set(m['cells'])
    blocks = []
    counter = 0
    observations = []

    def name(role):
        nonlocal counter
        result = f'__vibeic_sample_{role}_{counter}'
        counter += 1
        assert result not in occupied
        occupied.add(result)
        return '\\' + result

    def ident(s):
        assert not re.search('\\s', s), 'unsupported whitespace in native identifier'
        return s if s.startswith('$') else '\\' + s
    aliases = collections.defaultdict(list)
    bitrefs = {}
    for (n, net) in m['netnames'].items():
        if net.get('offset', 0) != 0 or net.get('upto', 0):
            continue
        if re.search('\\s', n):
            continue
        aliases[tuple(net['bits'])].append(n)
        for (i, b) in enumerate(net['bits']):
            if isinstance(b, int):
                bitrefs.setdefault(b, (n, i, len(net['bits'])))

    def sig(bits):
        assert bits
        if all((isinstance(b, str) for b in bits)):
            assert set(bits) <= set('01'), 'undefined constant in inferred relation'
            return f"{len(bits)}'" + ''.join(reversed(bits))
        names = aliases.get(tuple(bits), [])
        if names:
            return ident(min(names, key=lambda n: (n.startswith('$'), len(n), n)))
        terms = []
        for b in reversed(bits):
            if isinstance(b, str):
                assert b in '01'
                terms.append("1'" + b)
            else:
                (n, i, width) = bitrefs[b]
                terms.append(ident(n) + (f' [{i}]' if width > 1 else ''))
        return '{ ' + ' '.join(terms) + ' }'

    def wire(role, width=1, init=None):
        n = name(role)
        if init is not None:
            blocks.append(f"  attribute \\init {width}'{init}\n")
        blocks.append(f'  wire width {width} {n}\n')
        return n

    def cell(kind, role, parameters, connections):
        n = name(role)
        lines = [f'  cell {kind} {n}\n']
        for (k, v) in parameters.items():
            lines.append(f'    parameter \\{k} {v}\n')
        for (k, v) in connections.items():
            lines.append(f'    connect \\{k} {v}\n')
        lines.append('  end\n')
        blocks.extend(lines)
        return n

    def equal(a, b, width):
        q = wire('equality')
        cell('$eq', 'equality', dict(A_WIDTH=width, B_WIDTH=width, Y_WIDTH=1, A_SIGNED=0, B_SIGNED=0), dict(A=a, B=b, Y=q))
        return q
    groups = collections.defaultdict(list)
    clock_groups = collections.defaultdict(list)
    ffs = []

    def val(p):
        return int(p, 2) if isinstance(p, str) else int(p)
    for (n, c) in m['cells'].items():
        if c['type'] not in ['$dff', '$dffe']:
            continue
        x = c['connections']
        p = c['parameters']
        assert len(x['CLK']) == 1
        if not isinstance(x['CLK'][0], int):
            continue
        enable = x.get('EN', ['1'])
        pol = val(p.get('EN_POLARITY', 1))
        if enable == [str(pol)]:
            enable = None
        elif enable in [['0'], ['1']]:
            continue
        key = (tuple(x['CLK']), val(p['CLK_POLARITY']), None if enable is None else tuple(enable), pol if enable is not None else 1)
        assert len(x['D']) == len(x['Q']) == val(p['WIDTH'])
        item = (n, c, key)
        ffs.append(item)
        groups[key, tuple(x['D'])].append(item)
        clock_groups[key].append(item)
    seen = {}

    def valid(key):
        if key in seen:
            return seen[key]
        (clk, pol, enable, enpol) = key
        q = wire('seen', init='0')
        params = {'WIDTH': 1, 'CLK_POLARITY': pol}
        con = {'CLK': sig(list(clk)), 'D': "1'1", 'Q': q}
        if enable is not None:
            params['EN_POLARITY'] = enpol
            con['EN'] = sig(list(enable))
        cell('$dff' if enable is None else '$dffe', 'seen', params, con)
        neg = wire('not_seen')
        cell('$logic_not', 'not_seen', dict(A_WIDTH=1, A_SIGNED=0, Y_WIDTH=1), dict(A=q, Y=neg))
        seen[key] = (q, neg)
        return seen[key]

    def claim(predicate, key, detail):
        (_, neg) = valid(key)
        a = wire('assertion')
        cell('$or', 'assertion', dict(A_WIDTH=1, B_WIDTH=1, Y_WIDTH=1, A_SIGNED=0, B_SIGNED=0), dict(A=neg, B=predicate, Y=a))
        n = cell('$assert', 'assertion', {}, dict(A=a, EN="1'1"))
        observations.append(dict(detail, assertion=n))
    for ((key, data), items) in groups.items():
        first = items[0]
        for peer in items[1:]:
            (a, b) = (first[1]['connections']['Q'], peer[1]['connections']['Q'])
            predicate = equal(sig(a), sig(b), len(a))
            claim(predicate, key, {'kind': 'identical sampling', 'left_register': first[0], 'right_register': peer[0], 'width': len(a)})
    drivers = {tuple(c['connections']['Y']): (n, c) for (n, c) in m['cells'].items() if c['type'] in ['$eq', '$ne']}
    transfers = 0
    for (n, c, key) in ffs:
        x = c['connections']
        if len(x['D']) != 1 or tuple(x['D']) not in drivers:
            continue
        (comparison_name, comparison) = drivers[tuple(x['D'])]
        new_inputs = {}
        operand_registers = {}
        supported = True
        for port in ['A', 'B']:
            bits = comparison['connections'][port]
            if all((isinstance(b, str) and b in '01' for b in bits)):
                new_inputs[port] = sig(bits)
            elif (key, tuple(bits)) in groups:
                owner = groups[key, tuple(bits)][0]
                new_inputs[port] = sig(owner[1]['connections']['Q'])
                operand_registers[port] = owner[0]
            else:
                supported = False
                break
        if not supported:
            continue
        q = wire('captured_comparison')
        params = {k: val(v) for (k, v) in comparison['parameters'].items()}
        assert params['Y_WIDTH'] == 1
        cell(comparison['type'], 'captured_comparison', params, dict(new_inputs, Y=q))
        predicate = equal(sig(x['Q']), q, 1)
        claim(predicate, key, {'kind': 'captured comparison', 'register': n, 'comparison_cell': comparison_name, 'operand_registers': operand_registers, 'operator': comparison['type']})
        transfers += 1
    assert observations and transfers, 'no supported comparison-sampling identities; refuse empty helper generation'
    added = ''.join(blocks)
    result = original[:-4] + added + 'end\n'
    assert result.replace(added, '', 1) == original
    return (result, {'original_bytes_preserved': True, 'added_only': 'Read-only capture markers, combinational relations and ASSERTs. Original FFs, checks, inputs, clocks, resets and initialization unchanged.', 'new_assertions': len(observations), 'comparison_transfers': transfers, 'capture_markers': len(seen), 'new_assumptions': 0, 'relations': observations})

def global_monitors(text):
    """Add stronger unclocked monitor hypotheses; they remain checked ASSERTs."""
    assert len(re.findall(r'^module ', text, re.M)) == 1 and text.endswith('end\n')
    blocks, records = [], []
    for match in re.finditer(r'^  cell \$check ([^\n]+)\n(.*?)^  end\n', text, re.M | re.S):
        name, body = match.groups()
        if not re.search(r'^    parameter \\FLAVOR "assert"$', body, re.M):
            continue
        if not re.search(r'^    parameter \\TRG_ENABLE 1$', body, re.M):
            continue
        def connection(port):
            values = re.findall(r'^    connect \\' + port + r' (.+)$', body, re.M)
            assert len(values) == 1
            return values[0]
        a, en = connection('A'), connection('EN')
        newname = f'\\__vibeic_global_monitor_{len(blocks):04d}'
        assert newname not in text
        blocks.append(f'  cell $assert {newname}\n    connect \\A {a}\n    connect \\EN {en}\n  end\n')
        records.append({'original_cell': name, 'helper_cell': newname, 'A': a, 'EN': en})
    added = ''.join(blocks)
    result = text[:-4] + added + 'end\n'
    assert result.replace(added, '', 1) == text
    return result, records


MARKER = "# vibeic: assert sampling identities"


def expand_sby(body):
    """Expand explicit script markers, preserving their native task condition."""
    control_marker = "# vibeic: control invariant"
    if MARKER not in body:
        if control_marker in body:
            raise ValueError("control invariants require the sampling-identity stage")
        return body
    sections = list(re.finditer(r"(?m)^\[([^]\n]+)\]\s*$", body))
    scripts = [match for match in sections if match[1] == "script"]
    assert len(scripts) == 1, "sampling marker requires one native script section"
    start = scripts[0].end()
    end = next((match.start() for match in sections if match.start() > start), len(body))
    scope_pattern = r"(?:(?P<scope>[A-Za-z_][A-Za-z_0-9]*):[ \t]*)?"
    matches = list(re.finditer(r"(?m)^" + scope_pattern + re.escape(MARKER) + r"[ \t]*$", body))
    assert len(matches) == 1 and body.count(MARKER) == 1
    sampling = matches[0]
    assert start <= sampling.start() < end
    scope = sampling['scope']
    prefix = scope + ": " if scope else ""
    assert "[files]\n" in body, "sampling helper requires native files section"

    def commands(items):
        return "\n".join(prefix + item for item in items)

    replacement = commands([
        "opt_clean -purge",
        "write_rtlil ../model/sampling_before.il",
        "write_json ../model/sampling_before.json",
        "exec -expect-return 0 -- python3 vibeic_sampling_lemmas.py ../model/sampling_before.il ../model/sampling_before.json ../model/sampling_after.il --global-monitors",
        "design -reset",
        "read_rtlil ../model/sampling_after.il",
        "select *",
    ])
    program = Path(__file__).resolve()
    assert not any(character.isspace() for character in str(program))
    assert "vibeic_sampling_lemmas.py" not in body
    files = "vibeic_sampling_lemmas.py " + str(program) + "\n"
    invariants = list(re.finditer(r"(?m)^" + scope_pattern + re.escape(control_marker) + r" (?P<names>[^\n]+)$", body))
    assert len(invariants) <= 1
    if control_marker in body:
        assert len(invariants) == 1
        invariant = invariants[0]
        assert invariant['scope'] == scope, "both native stages must use the same task condition"
        assert sampling.end() <= invariant.start() < end
        controls = shlex.split(invariant['names'])
        assert controls and all(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9*?.]*", name) for name in controls)
        extra = commands([
            "write_rtlil ../model/invariant_before.il",
            "exec -expect-return 0 -- python3 vibeic_invariant_lemmas.py ../model/invariant_before.il ../model/sampling_after.relations.json ../model/invariant_after.il "
            + " ".join(shlex.quote("--support=" + name) for name in controls),
            "design -reset",
            "read_rtlil ../model/invariant_after.il",
            "select *",
        ])
        body = body.replace(invariant[0], extra, 1)
        files += "vibeic_invariant_lemmas.py " + str(program.with_name("formal_invariant_lemmas.py")) + "\n"
    return body.replace(sampling[0], replacement, 1).replace("[files]\n", "[files]\n" + files, 1)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('source', type=Path)
    p.add_argument('model', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--global-monitors', action='store_true')
    a = p.parse_args()
    source = a.source.read_text()
    (result, meta) = generate(source, json.loads(a.model.read_text()))
    if a.global_monitors:
        result, monitors = global_monitors(result)
        meta['global_monitor_assertions'] = monitors
    a.output.write_text(result)
    meta.update(source_sha256=hashlib.sha256(a.source.read_bytes()).hexdigest(), output_sha256=hashlib.sha256(a.output.read_bytes()).hexdigest(), generator_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    a.output.with_suffix('.relations.json').write_text(json.dumps(meta, indent=2) + '\n')
    print(json.dumps({k: meta[k] for k in ['new_assertions', 'comparison_transfers', 'capture_markers', 'new_assumptions', 'original_bytes_preserved']}))
if __name__ == '__main__':
    main()
