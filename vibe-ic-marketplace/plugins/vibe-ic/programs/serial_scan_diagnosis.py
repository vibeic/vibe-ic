#!/usr/bin/env python3
"""Opt-in exact single-stuck-at diagnosis from a completed serial replay log.

The Icarus grade universe and OpenSTIL-expanded pin events are unchanged. All
exact matches share rank one; no approximate ranks or coverage verdicts are made.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace

from native_stil_readback import _name
from production_test_fault_grade import _reference, branch_netlist, fault_sites, liberty_logic
from native_stil_readback import read_expanded
from serial_scan_stil import _timeline, timed_bench


_MISS = re.compile(r'^STIL_REPLAY_MISMATCH row=(\d+) pin=(\d+) expected=([01]) actual=([01xz]) time=(\d+)$', re.M)
_DONE = re.compile(r'^STIL_TIMED_REPLAY rows=(\d+) checks=(\d+) errors=(\d+)$', re.M)
_RESULT = re.compile(r'^SERIAL_DIAGNOSIS_RESULT (-?\d+) ([01])$', re.M)


def observations(native, facts, replay):
    """Resolve each mismatch against the actual native strobe, not a guessed offset."""
    roles = {_name(item['name']): item['role'] for item in native['signals']}
    timeline, _, _, duplicates = _timeline(native, roles)
    if duplicates:
        raise ValueError("Duplicate native pin records or same-time events")
    times = {t: i for i, t in enumerate(sorted({t for t, *_ in timeline}))}
    strobes = {(times[t], facts['pins'][name]): ('01'[event == 'H'], int(t * 1000), cycle, name)
               for t, name, event, cycle in timeline if roles[name] == 'Out' and event in ('L', 'H')}
    terminal = _DONE.findall(replay)
    markers = _MISS.findall(replay)
    if len(terminal) != 1 or tuple(map(int, terminal[0])) != (facts['rows'], len(strobes), len(markers)):
        raise ValueError('The replay does not account for the complete native program')
    if not markers:
        raise ValueError('No failing compares to diagnose')
    seen = set()
    output = []
    for row, pin, expected, actual, time in markers:
        key = int(row), int(pin)
        if key in seen or key not in strobes or actual == expected:
            raise ValueError('Duplicate or invalid failing compare')
        value, ps, cycle, name = strobes[key]
        if (expected, int(time)) != (value, ps):
            raise ValueError('Failing compare does not match the native strobe')
        seen.add(key)
        output.append(dict(row=key[0], pin_index=key[1], pin=name, cycle=cycle, time_ps=ps,
                           expected=expected, actual=actual))
    return output


def _instrument(source, failures, references):
    start = 'begin checks=checks+1; if (actual !== expected) begin errors=errors+1;'
    end = '$display("STIL_TIMED_REPLAY rows=%0d checks=%0d errors=%0d", row, checks, errors);'
    if source.count(start) != 1 or source.count(end) != 1 or source.count('initial begin\n$readmemh') != 1:
        raise ValueError('Native serial replay bench has unexpected shape')
    overrides = '\n'.join(f"if (at == {item['row']} && pin == {item['pin_index']}) target = 1'b{item['actual']};"
                          for item in failures)
    compare = f'''reg target;
begin target = expected;
if (candidate >= 0) begin
{overrides}
end
if (actual !== target) begin
$display("SERIAL_DIAGNOSIS_RESULT %0d 0", candidate);
$finish;
end
if (1'b0) begin'''
    forces = '\n'.join(f"{i}: force {ref} = 1'b{i % 2};" for i, ref in enumerate(references))
    setup = f'''initial begin
if (!$value$plusargs("CANDIDATE=%d", candidate)) $fatal;
case (candidate)
-1: ;
{forces}
default: $fatal;
endcase
$readmemh'''
    return (source.replace('task check(', 'integer candidate;\ntask check(', 1)
            .replace(start, compare).replace('initial begin\n$readmemh', setup)
            .replace(end, '$display("SERIAL_DIAGNOSIS_RESULT %0d 1", candidate);'))


def diagnose(netlist, top, models, libraries, expanded, replay, work, *, jobs=1):
    """Return all simulated faults reproducing the complete observed log exactly."""
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=False)
    native = read_expanded(expanded)
    text = Path(netlist).read_text()
    ports, sites = fault_sites(text, top)
    if not sites or not libraries:
        raise ValueError('Diagnosis requires the pin-fault universe and its Liberty libraries')
    logic = liberty_logic(libraries)
    if not logic:
        raise ValueError('No Liberty cell definitions for pin faults')
    design, branches = branch_netlist(text, top, logic)
    dut = work / 'branched.v'
    dut.write_text(design)
    bench = work / 'diagnosis.v'
    source, facts = timed_bench(native, top, [SimpleNamespace(**p, ranged=p['left'] is not None) for p in ports],
                                {}, work / 'events.hex')
    failures = observations(native, facts, Path(replay).read_text())
    candidates = [(f'{site} sa{bit}', _reference(site, ports, branches)) for site in sites for bit in (0, 1)]
    bench.write_text(_instrument(source, failures, [ref for _, ref in candidates]))
    binary = work / 'diagnosis.vvp'
    build = subprocess.run(['iverilog', '-g2012', '-s', 'stil_timed_replay_tb', '-o', str(binary),
                            str(bench), str(dut), *map(str, models)], capture_output=True, text=True)
    (work / 'compile.log').write_text(build.stdout + build.stderr)
    build.check_returncode()

    def matches(index):
        sim = subprocess.run(['vvp', '-n', str(binary), f'+CANDIDATE={index}'], capture_output=True, text=True)
        markers = _RESULT.findall(sim.stdout)
        if sim.returncode or len(markers) != 1 or int(markers[0][0]) != index:
            raise ValueError(f'Icarus did not complete candidate {index}: {sim.stderr.strip()}')
        return markers[0][1] == '1'

    if not matches(-1):
        raise ValueError('The fault-free replay does not match the native compares')
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        exact = [{'fault': name, 'rank': 1} for (name, _), equal in zip(candidates, pool.map(matches, range(len(candidates))))
                 if equal]
    return {'tool': 'Icarus Verilog', 'faults_simulated': len(candidates), 'failures': failures, 'candidates': exact}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--netlist', type=Path, required=True)
    cli.add_argument('--top', required=True)
    cli.add_argument('--model', type=Path, action='append', required=True)
    cli.add_argument('--liberty', type=Path, action='append', required=True)
    cli.add_argument('--expanded', type=Path, required=True)
    cli.add_argument('--replay', type=Path, required=True, help='Complete Icarus serial replay stdout')
    cli.add_argument('--work', type=Path, required=True, help='New simulator work directory')
    cli.add_argument('--jobs', type=int, default=1)
    args = cli.parse_args()
    print(json.dumps(diagnose(args.netlist, args.top, args.model, args.liberty, args.expanded, args.replay,
                              args.work, jobs=args.jobs), indent=2))


if __name__ == '__main__':
    main()
