import json
import shutil

import pytest

from serial_scan_diagnosis import diagnose, observations


NATIVE = {
    'signals': [{'name': 'i', 'role': 'In'}, {'name': 'o', 'role': 'Out'}],
    'cycles': [{'period': "'10ns'", 'pins': [
        {'name': 'i', 'events': [{'event': 'U', 'time': "'0ns'"}]},
        {'name': 'o', 'events': [{'event': 'H', 'time': "'1ns'"}]},
    ]}],
}
FACTS = {'rows': 2, 'pins': {'i': 0, 'o': 1}}
FAILURE = 'STIL_REPLAY_MISMATCH row=1 pin=1 expected=1 actual=0 time=1000\n'
TERMINAL = 'STIL_TIMED_REPLAY rows=2 checks=1 errors=1\n'


@pytest.mark.parametrize('log', [FAILURE, TERMINAL, FAILURE + FAILURE + TERMINAL,
                                FAILURE.replace('time=1000', 'time=2000') + TERMINAL,
                                FAILURE.replace('expected=1', 'expected=0') + TERMINAL])
def test_invalid_observations_are_not_ranked(log):
    with pytest.raises(ValueError):
        observations(NATIVE, FACTS, log)


@pytest.mark.skipif(not shutil.which('iverilog') or not shutil.which('vvp'), reason='Icarus unavailable')
def test_rank_reports_all_and_only_matching_native_faults(tmp_path):
    netlist = tmp_path / 'netlist.v'
    netlist.write_text('module chip(i,o);\ninput i;\noutput o;\nBUF b (.A(i), .Z(o));\nendmodule\n')
    model = tmp_path / 'model.v'
    model.write_text('module BUF(input A, output Z); assign Z = A; endmodule\n')
    lib = tmp_path / 'test.lib'
    lib.write_text('library (test) { cell (BUF) { pin (A) { direction : input; } '
                   'pin (Z) { direction : output; function : "A"; } } }\n')
    replay = tmp_path / 'replay.log'
    replay.write_text(FAILURE + TERMINAL)
    expanded = tmp_path / 'native.json'
    expanded.write_text(json.dumps(NATIVE))
    result = diagnose(netlist, 'chip', [model], [lib], expanded, replay, tmp_path / 'work', jobs=2)
    assert result['faults_simulated'] == 8
    assert result['failures'] == [dict(row=1, pin_index=1, pin='o', cycle=0, time_ps=1000, expected='1', actual='0')]
    assert result['candidates'] == [dict(fault=fault, rank=1) for fault in ('i sa0', 'o sa0', 'b.A sa0', 'b.Z sa0')]
