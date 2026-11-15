import json
from pathlib import Path

import pytest
import flow_native_verification
import gls_workload
from flow_native_adapters import Commands
from test_gls_workload import declared_project


@pytest.mark.parametrize('chip,error_source,compiled_tests,compile_exit', [
    (True, 'pad', 0, 1), (False, 'pad', 0, 1), (True, 'cell', 0, 1),
    (True, 'pad', 1, 0), (True, 'pad', 0, 0)])
def test_only_native_chip_pad_rejection_uses_complete_icarus_population(tmp_path, monkeypatch, chip, error_source, compiled_tests, compile_exit):
    benches = declared_project(tmp_path, ['short.v', 'extra.v'])
    folder = tmp_path / 'work/flow/chip'
    folder.mkdir(parents=True)
    (folder / 'preparation.json').write_text('{}')
    (folder / 'config.json').write_text(json.dumps({'DESIGN_NAME': 'chip'}))
    pads = tmp_path / 'pads.v'
    pads.write_text('module PAD(input A, output Y); assign Y=A; endmodule')
    nl = tmp_path / 'chip.v'
    nl.write_text('module chip(input a,output y); PAD p(a,y); endmodule')
    config = {'DESIGN_NAME': 'chip' if chip else 'unit', 'PAD_VERILOG_MODELS': [str(pads)]}
    launched = []

    def simulate(project, directory, tool, commands, *, state, config):
        compiled = tool.get('simulator') == 'verilator'
        launched.append((compiled, [Path(b).name for b in tool['testbenches']]))
        log = directory / 'compiler.log'
        log.write_text(f'%Error-UNSUPPORTED: {pads if error_source == "pad" else tmp_path / "cells.v"}:85:12: Unsupported: Verilog 1995 gate primitive: rmos\n')
        rows = [{'name': 'Verilator.GLS' if compiled else 'Icarus.GLS',
                 'testbench': b, 'status': 'FAIL' if compiled else 'PASS',
                 'ran': True, 'exit_code': 1 if compiled else 0,
                 'compile_exit_code': compile_exit if compiled else 0,
                 'tests': compiled_tests if compiled else 1, 'passed': 0 if compiled else 1}
                for b in tool['testbenches']]
        return {'metrics': {'gls_failures': len(rows) if compiled else 0,
                            'sdf_delays_applied': 0 if compiled else 20,
                            'sdf_annotation_errors': 0},
                'reports': [log], 'tool_seconds': 0, 'exit_code': 1 if compiled else 0,
                'native_steps': rows}

    monkeypatch.setattr(flow_native_verification, 'gls', simulate)
    result = gls_workload.run(tmp_path, tmp_path, {'testbenches': list(map(str, benches))},
        Commands(tmp_path), state={'nl': str(nl), 'sdf': {'nom': 'chip.sdf'}}, config=config)
    from flow_engine import ToolResult
    ToolResult(**result)  # the real table adapter's result contract
    fallback = chip and error_source == 'pad' and not compiled_tests and compile_exit != 0
    if chip:
        assert launched[0][1] == ['short.v', 'extra.v']
    if fallback:
        assert result['metrics']['gls_failures'] == 0
        assert all(r['name'] == 'Icarus.GLS' for r in result['native_steps'])
        summary = json.loads((tmp_path / 'workload.json').read_text())
        compiled = summary['not_run_arms']
        assert len(compiled) == len(benches)
        assert all(r['status'] == 'NOT_MEASURED' and not r['ran'] for r in compiled)
        assert all(r['native_compile_status'] == 'FAIL'
                   and r['native_compile_exit_code'] == compile_exit for r in compiled)
        assert all('Unsupported: Verilog 1995 gate primitive: rmos' in r['detail'] for r in compiled)
        summary = json.loads((tmp_path / 'workload.json').read_text())
        assert summary['metric_engines']['gls_failures'] == ['Icarus.GLS']
        assert len(summary['self_check_population']) == 2
    else:
        assert result['metrics']['gls_failures'] > 0
        assert any(r['status'] == 'FAIL' for r in result['native_steps'])
