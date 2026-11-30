"""Queue-only diagnosis of existing LOC patterns via bit-parallel zero-delay simulation."""
from collections import Counter
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
from graphlib import TopologicalSorter
import subprocess
import time

import flow_atpg
import transition_fault_atpg_run as tdf
from vibeic_temp import relocate

start = time.process_time()
wall = time.monotonic()
work = Path(os.environ['TMPDIR'])
report = Path('/work/reports')
seed = Path('/scratch/seed')
state_dir = seed / 'steps/post_route_timing_repair'
config = json.loads((state_dir / 'openroad_stapostpnr/config.json').read_text())
state = json.loads((state_dir / 'openroad_stapostpnr/state_out.json').read_text())
netlist = seed / str(state['nl']).removeprefix('/work/project/')
old_root = Path(config['PDK_ROOT'])
if not (old_root / config['PDK']).is_dir():
    roots = sorted({p.resolve() for p in Path('/nix/store').glob('*-vibeic-pdks*')
                    if (p / config['PDK']).is_dir()})
    image_root = Path(os.getenv('PDK_ROOT', '/pdk'))
    if (image_root / config['PDK']).is_dir():
        roots = [image_root]
    if len(roots) != 1:
        raise RuntimeError(f'Cannot resolve PDK from {roots}')
    config = relocate(config, {str(old_root): str(roots[0])})

libs = flow_atpg._atpg_libraries(config, str(netlist))
top = config['DESIGN_NAME']
clock = config['CLOCK_PORT']
if not isinstance(clock, str):
    clock, = clock
source = work / 'implementation.v'
source.symlink_to(netlist)
seq, lib_source = tdf._selected_sequential_cells(work, libs, None, timeout=300)
if not seq:
    raise RuntimeError(lib_source)
for ok, detail in (
    tdf._ensure_cut(work, source.name, 'cut.v', clock, None, None, 300, liberty_sequential=seq),
    tdf._gate_levelise(work, 'cut.v', list(libs), top, 'flat.v', None, 300),
):
    print(detail, flush=True)
    if not ok:
        raise RuntimeError(detail)
core = tdf._native_fault_module(work, 'flat.v', top, 300)
flat_file = work / 'flat.v'
flat = flat_file.read_text()
site_names = tdf.enumerate_fault_sites(flat, core)
top_again, primary_inputs, primary_outputs, scan_pairs = tdf.parse_cut_ports(flat)
assert top_again == top
stil = Path('/work/transition_serial.stil')
data = stil.read_text()
names = lambda key: re.findall(r'"([^"]+)"', re.search(key + r'([^;]+);', data)[1])
chain = names('ScanCells')
pins_in = names('__openstil_inputs =')
pins_out = names('__openstil_outputs =')
assert set(chain) == {p[0] for p in scan_pairs} and len(chain) == 403
loads = re.findall(r'Call "load_unload"\s*{\s*"scan_in"=([01]+);\s*"scan_out"=([HLX]+);\s*}', data)
captures = re.findall(r'__openstil_inputs=([01]+);\s*"clk"=([0P]);\s*__openstil_outputs=([HLX]+);', data.split('Pattern  patterns {')[1])
assert len(loads) == 6708 and len(captures) == 1 + 3 * 6705
assert all(len(scan) == 403 and len(expected) == 403 for scan, expected in loads)
assert len(site_names) * 2 == 8560

gates = {}
for cell in core['cells'].values():
    kind = cell['type']
    if kind == '$scopeinfo':
        continue
    pins = {pin: value[0] for pin, value in cell['connections'].items() if len(value) == 1}
    assert len(pins) == len(cell['connections'])
    outs = [pin for pin, direction in cell['port_directions'].items() if direction == 'output']
    out, = outs
    output = pins.pop(out)
    assert output not in gates
    gates[output] = (kind, tuple(pins[name] for name in sorted(pins)))
order = list(TopologicalSorter({out: [bit for bit in pins if bit in gates]
                                for out, (_, pins) in gates.items()}).static_order())
order = [bit for bit in order if bit in gates]
net_bit = lambda name: core['netnames'][name.removeprefix('\\')]['bits'][0]
ports = {f'{name}[{index + pin.get("offset", 0)}]' if len(pin['bits']) > 1 else name: bit
         for name, pin in core['ports'].items() for index, bit in enumerate(pin['bits'])}
output_bits = [ports[name] for name in pins_out]
scan = {base: (net_bit(pi), net_bit(po)) for base, pi, po in scan_pairs}
state_bits = [scan[name] for name in chain]

def evaluate(kind, values):
    a = values[0]
    if kind in ('$_NOT_', '$not'):
        return ~a
    if kind == '$_BUF_':
        return a
    b = values[1]
    if kind in ('$_AND_', '$and'):
        return a & b
    if kind == '$_NAND_':
        return ~(a & b)
    if kind in ('$_OR_', '$or'):
        return a | b
    if kind == '$_NOR_':
        return ~(a | b)
    if kind in ('$_XOR_', '$xor'):
        return a ^ b
    if kind == '$_XNOR_':
        return ~(a ^ b)
    if kind == '$_ANDNOT_':
        return a & ~b
    if kind == '$_ORNOT_':
        return a | ~b
    if kind == '$_MUX_':
        s = values[2]
        return (a & ~s) | (b & s)
    raise ValueError(f'Unknown cell {kind}')

def simulate(inputs):
    result = inputs.copy()
    for out in order:
        kind, pins = gates[out]
        result[out] = evaluate(kind, [result[pin] for pin in pins])
    return result

def packed(chars, true='1'):
    return int(''.join('1' if char == true else '0' for char in reversed(chars)), 2)

def measure(n):
    section = time.process_time()
    mask = (1 << n) - 1
    stimuli = []
    for index in range(n):
        launch, capture, edge = captures[1 + 3 * index:4 + 3 * index]
        assert launch[1] == '0' and capture[1] == edge[1] == 'P'
        assert launch[0] == capture[0] == edge[0]
        stimuli.append(launch[0])
    pi = {ports[name]: packed([row[index] for row in stimuli])
          for index, name in enumerate(pins_in) if name in ports}
    if clock in ports:
        pi[ports[clock]] = 0
    pi.update({'0': 0, '1': mask})
    frame1 = simulate({**pi, **{q: packed([loads[i + 2][0][-(pos + 1)] for i in range(n)])
                              for pos, (q, _) in enumerate(state_bits)}})
    frame2 = simulate({**pi, **{q: frame1[d] for q, d in state_bits}})
    errors = 0
    comparisons = 0
    for frame, offset in ((frame1, 1), (frame2, 2)):
        for pos, bit in enumerate(output_bits):
            expected = [captures[offset + 3*i][2][pos] for i in range(n)]
            known = mask ^ packed(expected, 'X')
            comparisons += known.bit_count()
            errors += ((frame[bit] ^ packed(expected, 'H')) & known).bit_count()
    for pos, (_, bit) in enumerate(state_bits):
        expected = [loads[i + 3][1][-(pos + 1)] for i in range(n)]
        known = mask ^ packed(expected, 'X')
        comparisons += known.bit_count()
        errors += ((frame2[bit] ^ packed(expected, 'H')) & known).bit_count()
    print(f'{n} patterns: {errors} errors over {comparisons} retained good-machine checks', flush=True)
    assert errors == 0

    observed = {bit for _, bit in state_bits} | set(output_bits)
    fanouts = {}
    for out, (_, pins) in gates.items():
        for pin in set(pins):
            fanouts.setdefault(pin, []).append(out)
    ranks = {bit: idx for idx, bit in enumerate(order)}
    matrix = {}
    for site in site_names:
        bit = net_bit(site)
        rising = ~frame1[bit] & frame2[bit] & mask
        falling = frame1[bit] & ~frame2[bit] & mask
        present = rising | falling
        if present:
            cone = set()
            pending = fanouts.get(bit, []).copy()
            while pending:
                driven = pending.pop()
                if driven not in cone:
                    cone.add(driven)
                    pending.extend(fanouts.get(driven, []))
            changed = {bit: frame2[bit] ^ present}
            found = present if bit in observed else 0
            for out in sorted(cone, key=ranks.__getitem__):
                kind, pins = gates[out]
                actual = evaluate(kind, [changed.get(pin, frame2[pin]) for pin in pins])
                if (actual ^ frame2[out]) & present:
                    changed[out] = actual
                    if out in observed:
                        found |= actual ^ frame2[out]
                        if found & present == present:
                            break
            if found & rising:
                matrix[site, 'STR'] = found & rising
            if found & falling:
                matrix[site, 'STF'] = found & falling
    measured_cpu = time.process_time() - section
    expected_ids = {key: value for key, value in matrix.items()}
    exact_order = sum(bool(value & (1 << index))
                      for index, value in enumerate(expected_ids.values()) if index < n)
    if n == 6705:
        print(f'Historical ordered target correspondence: {exact_order}/{n}; union {len(matrix)}', flush=True)
    pattern_hits = [0] * n
    for fault_index, patterns in enumerate(matrix.values()):
        fault = 1 << fault_index
        while patterns:
            bit = patterns & -patterns
            pattern_hits[bit.bit_length() - 1] |= fault
            patterns ^= bit
    universe = (1 << len(matrix)) - 1
    remaining = universe
    greedy = []
    while remaining:
        index = max(range(n), key=lambda i: (pattern_hits[i] & remaining).bit_count())
        remaining &= ~pattern_hits[index]
        greedy.append(index)
    def prune(sequence):
        hits = 0
        keep = []
        for i in sequence:
            if pattern_hits[i] & ~hits:
                keep.append(i)
                hits |= pattern_hits[i]
        assert hits == universe
        return keep
    reverse = prune(reversed(range(n)))
    greedy_pruned = prune(reversed(greedy))
    best = min((reverse, greedy_pruned), key=len)
    selected = sum(1 << i for i in best)
    assert all(patterns & selected for patterns in matrix.values())
    forced = {value for value in matrix.values() if value.bit_count() == 1}
    result = dict(patterns=n, comparisons=comparisons, errors=errors, detected=len(matrix),
                  ordered_target_checks=exact_order if n == 6705 else None,
                  exact_historical_coverage_reconstructed=(exact_order == n and len(matrix) == n)
                  if n == 6705 else None, reverse_order_size=len(reverse),
                  greedy_size=len(greedy), greedy_pruned_size=len(greedy_pruned),
                  distinct_essential_patterns=len(forced), selected_pattern_indices_1based=sorted(i + 1 for i in best),
                  logic_simulation_cpu_s=measured_cpu, total_sample_cpu_s=time.process_time() - section,
                  job_python_cpu_s=time.process_time() - start, job_wall_s=time.monotonic() - wall)
    (report / f'cover-{n}.json').write_text(json.dumps(result, indent=2) + '\n')
    (report / f'faults-{n}.txt').write_text(''.join(f'{site} {kind}\n' for site, kind in matrix))
    print({key: value for key, value in result.items() if not isinstance(value, list)}, flush=True)

hashes = {}
for path in (netlist, stil, flat_file, *map(Path, libs)):
    with path.open('rb') as source_file:
        hashes[str(path)] = file_digest(source_file, 'sha256').hexdigest()
(report / 'logic-inputs.json').write_text(json.dumps(dict(hashes=hashes, cell_types=Counter(kind for kind, _ in gates.values())), indent=2) + '\n')
measure(500)
measure(6705)
