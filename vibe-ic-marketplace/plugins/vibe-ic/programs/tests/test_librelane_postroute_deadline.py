"""Reuse the executed INPUT scenario when authoring a deadline bench."""
import json
from pathlib import Path

import pytest

import arith_oracle_tb_gen as arith
import librelane_postroute as postroute
import sdf_gate_sim as sgs


def test_deadline_bench_reuses_the_executed_population(tmp_path, monkeypatch):
    plan = {'spec': {'top': 'logical_core'}, 'framing': {'fixed': 'original'},
            'pairs': [[3, 7]], 'observation': {'sample_offset_ns': 4}}
    tb = tmp_path / 'executed.v'
    tb.write_text('executed INPUT scenario')
    monkeypatch.setattr(arith, '_scenario_header', lambda _: json.loads(json.dumps(plan)))
    monkeypatch.setattr(sgs, '_postlayout_output_deadline',
                        lambda *a, **kw: {'sample_offset_ns': 18.949, 'basis': 'native STA required time'})
    emitted = []
    def emit(module, prepared, **kwargs):
        emitted.append(prepared)
        return 'deadline bench'
    monkeypatch.setattr(arith, 'emit_arithmetic_scenario_module', emit)
    record = tmp_path / sgs.CHIP_TOP_RECORD_REL
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'chip_top_verilog': 'wrapper.v'}))
    (tmp_path / 'wrapper.v').write_text('module physical_chip; endmodule')
    (tmp_path / 'native.sdc').write_text('set_units -time ns\n')
    case = {'path': str(tb), 'text': tb.read_text(), 'module': 'scenario'}
    text, observation = sgs._bound_arithmetic_case(tmp_path, case, 'logical_core',
        {'rebound': True, 'dut_module': 'physical_chip'}, [], netlist=tmp_path / 'native.v',
        sdc=tmp_path / 'native.sdc', sdfs=[], sta_step_dir=tmp_path / 'native-sta')
    assert text == 'deadline bench'
    assert emitted[0]['pairs'] == plan['pairs']
    assert emitted[0]['framing'] == plan['framing']
    assert observation['sample_offset_ns'] == 18.949
    assert observation['postlayout_deadline']['basis'] == 'native STA required time'


def _header_state(folder, header, design):
    folder.mkdir(parents=True)
    (folder / 'state_out.json').write_text(json.dumps({'json_h': str(header)}))
    (folder / 'config.json').write_text(json.dumps({'meta': {'step': 'Yosys.JsonHeader'},
                                                    'DESIGN_NAME': design}))
    header.parent.mkdir(parents=True, exist_ok=True)
    header.write_text(json.dumps({'modules': {'from': str(folder)}}))


def _reset_case(tmp_path, monkeypatch, *, sta_header=None):
    """A rebound arithmetic case whose reset mapping needs the synthesis header,
    with a phase3/librelane Yosys.JsonHeader State an earlier run left behind."""
    import subprocess
    plan = {'spec': {'top': 'logical_core'}, 'observation': {},
            'reset_observation': {'source_reference': {'path': 'core.v'}}}
    tb = tmp_path / 'executed.v'
    tb.write_text('executed INPUT scenario')
    monkeypatch.setattr(arith, '_scenario_header', lambda _: json.loads(json.dumps(plan)))
    monkeypatch.setattr(sgs, '_postlayout_output_deadline', lambda *a, **kw: {'sample_offset_ns': 4})
    monkeypatch.setattr(arith, 'emit_arithmetic_scenario_module', lambda *a, **kw: 'bench')
    calls = []
    def mapped(plan, netlist, core, **kwargs):
        calls.append(kwargs.get('synthesis'))
        if 'synthesis' not in kwargs:
            raise ValueError('RESET_STATE_MAPPING_UNMEASURED: flattened names')
        return {'q': 0}
    monkeypatch.setattr(arith, 'mapped_reset_state_targets', mapped)
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: type('P', (), {'returncode': 1, 'stdout': '', 'stderr': ''})())
    record = tmp_path / sgs.CHIP_TOP_RECORD_REL
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'chip_top_verilog': 'wrapper.v'}))
    (tmp_path / 'wrapper.v').write_text('module physical_chip(clk);\n  logical_core u_core (\n    .clk(clk)\n  );\nendmodule\n')
    (tmp_path / 'core.v').write_text('module logical_core; endmodule')
    (tmp_path / 'native.v').write_text('module physical_chip; endmodule')
    (tmp_path / 'native.sdc').write_text('set_units -time ns\n')
    stale = tmp_path / 'phase3/librelane/01-yosys-jsonheader'
    _header_state(stale, stale / 'physical_chip.h.json', 'physical_chip')
    # The synthesis row ran in this run and failed: its current result names
    # only this run's native attempt, which published no State.
    result = tmp_path / 'steps/synthesis/result.json'
    result.parent.mkdir(parents=True)
    result.write_text(json.dumps({'status': 'FAIL', 'outputs': [
        '/work/project/reports/native/20261123-new/synthesis/native_a/yosys.log']}))
    sta = tmp_path / 'steps/final_electrical_analysis/openroad_stapostpnr'
    sta.mkdir(parents=True)
    (sta / 'state_out.json').write_text(json.dumps({'json_h': str(sta_header)} if sta_header else {}))
    (sta / 'config.json').write_text(json.dumps({'LIB': {}}))
    case = {'path': str(tb), 'text': tb.read_text(), 'module': 'scenario'}
    def run(producer):
        calls.clear()
        return sgs._bound_arithmetic_case(tmp_path, case, 'logical_core',
            {'rebound': True, 'dut_module': 'physical_chip'}, [], netlist=tmp_path / 'native.v',
            sdc=tmp_path / 'native.sdc', sdfs=[], sta_step_dir=sta, header_producer=producer)
    return run, calls, stale


def test_a_table_row_does_not_read_a_synthesis_header_an_earlier_run_left(tmp_path, monkeypatch):
    run, calls, stale = _reset_case(tmp_path, monkeypatch)
    try:
        run('synthesis')
    except ValueError as exc:
        message = str(exc)
    else:
        raise AssertionError('a stale synthesis header must not be read')
    assert calls == [None]
    assert 'row synthesis' in message and str(stale / 'state_out.json') in message
    # The phase-3 runner names no producer row and keeps reading its own layout.
    run(None)
    assert calls == [None, {'modules': {'from': str(stale)}}]


def test_lookup_returns_only_states_the_producer_rows_current_result_owns(tmp_path):
    stale = tmp_path / 'phase3/librelane/01-yosys-jsonheader'
    _header_state(stale, stale / 'top.h.json', 'top')
    assert postroute._librelane_states(tmp_path) == [stale / 'state_out.json']
    rejected = []
    assert postroute._librelane_states(tmp_path, 'synthesis', rejected) == []
    assert rejected == [stale / 'state_out.json']


@pytest.mark.parametrize('producer', ['current run', 'retained before a --from window'])
def test_the_header_the_handed_state_carries_is_used_unchanged(tmp_path, monkeypatch, producer):
    # This run's (or a retained producer's restored) STA State carries the
    # synthesis row's own header; the leftover phase-3 State is not consulted.
    header = tmp_path / 'steps/synthesis/yosys_jsonheader/physical_chip.h.json'
    run, calls, _ = _reset_case(tmp_path, monkeypatch, sta_header=header)
    header.parent.mkdir(parents=True)
    header.write_text(json.dumps({'modules': {'from': 'synthesis row'}}))
    for row in ('synthesis', None):
        text, observation = run(row)
        assert text == 'bench' and observation['reset_state_targets'] == {'q': 0}
        assert calls == [None, {'modules': {'from': 'synthesis row'}}]
