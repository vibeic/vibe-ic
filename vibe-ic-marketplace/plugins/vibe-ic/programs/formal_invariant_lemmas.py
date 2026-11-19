"""Check PDR control invariants as extra native assertions on the complete model.

The auxiliary producer excludes named target sinks, never state equations.
Every exported clause is untrusted until the original SBY task proves it along
with every original assertion. No clause becomes an assumption.
"""
import argparse
import fnmatch
import json
import re
import shutil
import subprocess
from pathlib import Path


PREP = '''scc -select; simplemap; select -clear
memory_nordff
clk2fflogic
opt_clean
formalff -setundef -clk2ff -ff2anyinit -hierarchy
chformal -live -fair -cover -remove
opt_clean
check
techmap t:$shiftx
setundef -undriven -anyseq
opt -fast
rename -witness
opt_clean
'''
AIG = '''delete */t:$print
hierarchy -simcheck
formalff -assume
flatten
setundef -undriven -anyseq
setattr -unset keep
delete -output
opt -full
techmap
opt -fast
memory_map -formal
formalff -clk2ff -ff2anyinit
simplemap
dffunmap
aigmap
opt_clean
write_aiger -I -B -zinit -no-startoffset -vmap model.aim -ywmap model.ywa model.aig
'''


def invoke(command, directory, log):
    with (directory / log).open('w') as stream:
        # No clock (vibe-ic#2051): this runs as an `exec` step inside the
        # enclosing sby task, which is the supervised unit (stall = the only
        # killer). A 300 s clock here failed a proof that was still working.
        subprocess.run(command, cwd=directory, stdout=stream, stderr=subprocess.STDOUT,
                       check=True)


def only_controls(source, ywa, supports):
    """Keep the transition system byte for byte; zero only excluded bad sinks."""
    pos = source.index(b'\n') + 1
    header = source[:pos]
    m, inputs, latches, outputs, gates, bad, constraints, justice, fair = map(int, header.split()[1:])
    assert outputs == constraints == justice == fair == 0
    assert bad == len(ywa['asserts']) and latches == ywa['latch_count']
    assert not ywa.get('assumes'), 'control export does not accept assumptions'
    assert m == inputs + latches + gates
    lines = []
    for _ in range(latches + bad):
        end = source.index(b'\n', pos) + 1
        lines.append(source[pos:end])
        pos = end
    assert all(len(line.split()) == 1 or line.split()[1] == b'0' for line in lines[:latches])
    begin = pos
    for _ in range(2 * gates):
        while True:
            byte = source[pos]
            pos += 1
            if byte < 128:
                break
    assert source[pos:].startswith(b'c\n'), 'unexpected original AIG symbols'
    excluded = []
    for index, item in enumerate(ywa['asserts']):
        if item[0] not in supports:
            excluded.append(item[0])
            lines[latches + index] = b'0\n'
    assert len(supports) + len(excluded) == bad and excluded
    symbols = b''.join(f'l{n} __vibeic_latch_{n:05d}\n'.encode() for n in range(latches))
    return header + b''.join(lines) + source[begin:pos] + symbols + source[pos:], excluded


def cube_terms(pla, aim, model, latch_count, started):
    """Resolve physical AIG latches back to read-only native RTLIL signals."""
    assert len(model['modules']) == 1
    module = next(iter(model['modules'].values()))
    nets = module['netnames']
    mapping = {}
    for line in aim.splitlines():
        tokens = line.split()
        if not tokens:
            continue
        if tokens[0] in ('latch', 'invlatch'):
            index, offset, name = int(tokens[1]), int(tokens[2]), ' '.join(tokens[3:])
            if name in nets and offset < len(nets[name]['bits']):
                assert not re.search(r'\s', name), 'unsupported whitespace in signal name'
                signal = name if name.startswith('$') else '\\' + name
                if len(nets[name]['bits']) > 1:
                    signal += f' [{offset}]'
                mapping.setdefault(index, (signal, tokens[0] == 'invlatch'))
        elif tokens[0] == 'ninitff':
            assert int(tokens[1]) not in mapping
            mapping[int(tokens[1])] = (started, False)
    labels, width, count, cubes = None, None, None, []
    for line in pla.splitlines():
        tokens = line.split()
        if not tokens or tokens[0].startswith('#'):
            continue
        if tokens[0] == '.i':
            width = int(tokens[1])
        elif tokens[0] == '.p':
            count = int(tokens[1])
        elif tokens[0] == '.ilb':
            labels = tokens[1:]
        elif tokens[0] in ('.o', '.ob', '.e'):
            continue
        else:
            assert len(tokens) == 2 and tokens[1] == '1' and set(tokens[0]) <= set('01-')
            cubes.append(tokens[0])
    assert labels is not None and width == len(labels) and count == len(cubes) and cubes
    indices = []
    for label in labels:
        match = re.fullmatch(r'__vibeic_latch_(\d{5})', label)
        assert match and int(match[1]) < latch_count
        indices.append(int(match[1]))
    assert len(set(indices)) == len(indices)
    result = []
    for cube in cubes:
        assert len(cube) == width
        terms = []
        for value, index in zip(cube, indices):
            if value != '-':
                assert index in mapping, f'no native signal for invariant latch {index}'
                signal, inverse = mapping[index]
                terms.append((signal, int(value) ^ int(inverse)))
        assert terms
        result.append(terms)
    return result


def append_assertions(original, terms):
    """Add one checked conjunction; preserve all preexisting native RTLIL bytes."""
    prefix = '\\__vibeic_control_invariant_'
    assert prefix not in original and original.endswith('end\n')
    blocks = []
    serial = 0

    def wire(width=1):
        nonlocal serial
        name = prefix + str(serial)
        serial += 1
        blocks.append(f'  wire width {width} {name}\n')
        return name

    def cell(kind, parameters, connections):
        nonlocal serial
        name = prefix + str(serial)
        serial += 1
        blocks.append(f'  cell {kind} {name}\n')
        for key, value in parameters.items():
            blocks.append(f'    parameter \\{key} {value}\n')
        for key, value in connections.items():
            blocks.append(f'    connect \\{key} {value}\n')
        blocks.append('  end\n')

    initial, started = wire(), wire()
    cell('$initstate', {}, {'Y': initial})
    cell('$logic_not', {'A_WIDTH': 1, 'A_SIGNED': 0, 'Y_WIDTH': 1}, {'A': initial, 'Y': started})
    predicates = []
    for cube in terms:
        operands = [started if signal == '@started' else signal for signal, _ in cube]
        values = ''.join(str(value) for _, value in reversed(cube))
        equal, opposite = wire(), wire()
        cell('$eq', {'A_WIDTH': len(cube), 'B_WIDTH': len(cube), 'Y_WIDTH': 1,
                     'A_SIGNED': 0, 'B_SIGNED': 0},
             {'A': '{ ' + ' '.join(reversed(operands)) + ' }',
              'B': str(len(cube)) + "'" + values, 'Y': equal})
        cell('$logic_not', {'A_WIDTH': 1, 'A_SIGNED': 0, 'Y_WIDTH': 1}, {'A': equal, 'Y': opposite})
        predicates.append(opposite)
    conjunction, guarded = wire(), wire()
    cell('$reduce_and', {'A_WIDTH': len(predicates), 'A_SIGNED': 0, 'Y_WIDTH': 1},
         {'A': '{ ' + ' '.join(predicates) + ' }', 'Y': conjunction})
    cell('$or', {'A_WIDTH': 1, 'B_WIDTH': 1, 'Y_WIDTH': 1, 'A_SIGNED': 0, 'B_SIGNED': 0},
         {'A': initial, 'B': conjunction, 'Y': guarded})
    cell('$assert', {}, {'A': guarded, 'EN': "1'1"})
    added = ''.join(blocks)
    result = original[:-4] + added + 'end\n'
    assert result.replace(added, '', 1).encode() == original.encode()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('relations', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--support', action='append', required=True)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    directory = output.parent / 'control_invariants'
    directory.mkdir(exist_ok=False)
    script = 'read_rtlil ' + json.dumps(str(source)) + '\n' + PREP
    script += 'write_rtlil prepared.il\nwrite_json prepared.json\n'
    (directory / 'prepare.ys').write_text(script)
    invoke(['yosys', '-Q', '-s', 'prepare.ys'], directory, 'prepare.log')
    (directory / 'aiger.ys').write_text('read_rtlil prepared.il\n' + AIG)
    invoke(['yosys', '-Q', '-s', 'aiger.ys'], directory, 'aiger.log')
    ywa = json.loads((directory / 'model.ywa').read_text())
    names = {item[0] for item in ywa['asserts']}

    def requested(name):
        return any(fnmatch.fnmatchcase(name.lstrip('\\'), p) for p in args.support)

    supports = {name for name in names if requested(name)}
    assert supports and all(any(fnmatch.fnmatchcase(n.lstrip('\\'), p) for n in names) for p in args.support)
    relations = json.loads(args.relations.read_text())
    for item in relations['global_monitor_assertions']:
        original = item['original_cell'].split('# ', 1)[-1].strip()
        if requested(original):
            assert item['helper_cell'] in names
            supports.add(item['helper_cell'])
    source_aig = (directory / 'model.aig').read_bytes()
    producer, excluded = only_controls(source_aig, ywa, supports)
    (directory / 'controls.aig').write_bytes(producer)
    abc = shutil.which('yosys-abc') or shutil.which('abc')
    assert abc, 'stock ABC executable is absent'
    command = 'read_aiger controls.aig; fold; strash; orpos; pdr -d -I invariant.pla -v'
    invoke([abc, '-c', command], directory, 'pdr.log')
    pla = (directory / 'invariant.pla').read_text()
    log = (directory / 'pdr.log').read_text()
    assert pla.startswith('# Inductive invariant') and 'Property proved.' in log
    assert 'Verification of invariant with' in log and 'was successful.' in log
    model = json.loads((directory / 'prepared.json').read_text())
    terms = cube_terms(pla, (directory / 'model.aim').read_text(), model, ywa['latch_count'], '@started')
    prepared = (directory / 'prepared.il').read_text()
    output.write_text(append_assertions(prepared, terms))
    metadata = {'native_assertions_before_candidates': len(names), 'producer_supports': sorted(supports),
                'excluded_assertions_get_no_credit': excluded, 'candidate_clauses': len(terms),
                'candidate_checked_assertions': 1, 'new_assumptions': 0,
                'all_prepared_model_bytes_preserved': True,
                'scope': 'All candidate clauses remain assertions. The complete original native SBY task must prove basis and induction. No excluded-target credit from the control producer.'}
    output.with_suffix('.invariants.json').write_text(json.dumps(metadata, indent=2) + '\n')
    print(json.dumps(metadata, indent=2))


if __name__ == '__main__':
    main()
