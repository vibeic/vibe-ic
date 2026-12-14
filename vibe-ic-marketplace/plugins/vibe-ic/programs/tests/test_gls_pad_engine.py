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

    def simulate(project, directory, tool, commands, *, state, config, first_stage_selection=None):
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
        # The compiled arm is a required arm: its rows stay in the row and are not run.
        assert {r['name'] for r in result['native_steps']} == {'Icarus.GLS', 'Verilator.GLS'}
        assert all(r['status'] == 'NOT_MEASURED' and not r['ran']
                   for r in result['native_steps'] if r['name'] == 'Verilator.GLS')
        from flow_engine import ToolResult, evaluate
        assert evaluate(ToolResult(**result), []) == 'NOT_MEASURED'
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


def _replayed_after_release(tmp_path):
    """A routed chip whose later rows (final test-pattern replay, design release)
    already ran the full-stack producer: its case bench and, in its per-case run
    directory, the trace dumper (a second top, not a testbench)."""
    import full_stack_functional_tb as producer
    bench = tmp_path / 'phase2/stage1/sim/tb_case.v'
    bench.parent.mkdir(parents=True)
    bench.write_text('module tb_case; chip dut(); endmodule\n')
    case = producer.functional_dir(tmp_path) / 'case.v'
    case.parent.mkdir(parents=True)
    case.write_text('module tb_full_case; chip dut(); endmodule\n')
    trace = producer.case_run_dir(tmp_path) / 'case' / f'{producer.TRACE_TOP}.v'
    trace.parent.mkdir(parents=True)
    trace.write_text(f'module {producer.TRACE_TOP};\n  initial begin\n    $dumpfile("case.vcd");\n'
                     '    $dumpvars(1, tb_full_case.dut);\n  end\nendmodule\n')
    return bench, case, trace


def test_the_full_stack_producers_run_directory_is_not_a_testbench_source(tmp_path):
    from flow_native_adapters import testbenches
    bench, case, trace = _replayed_after_release(tmp_path)
    found = testbenches(tmp_path, {})
    assert bench in found and trace not in found


def test_a_replay_after_release_keeps_the_pad_model_disclosure(tmp_path, monkeypatch):
    # The compiled arm rejects the PDK pad models for every real bench; a trace
    # dumper picked up as a bench would add a NOT_MEASURED row and turn that
    # disclosed rejection into a FAIL the whole run never had.
    _replayed_after_release(tmp_path)
    folder = tmp_path / 'work/flow/chip'
    folder.mkdir(parents=True)
    (folder / 'config.json').write_text(json.dumps({'DESIGN_NAME': 'chip'}))
    pads = tmp_path / 'pads.v'
    pads.write_text('module PAD(input A, output Y); assign Y=A; endmodule')
    nl = tmp_path / 'chip.v'
    nl.write_text('module chip(input a,output y); PAD p(a,y); endmodule')

    def simulate(project, directory, tool, commands, *, state, config, first_stage_selection=None):
        compiled = tool.get('simulator') == 'verilator'
        log = directory / 'compiler.log'
        log.write_text(f'%Error-UNSUPPORTED: {pads}:85:12: Unsupported: Verilog 1995 gate primitive: rmos\n')
        rows = []
        for b in tool['testbenches']:
            if 'vibeic_ate_trace' in b:
                rows.append({'name': 'Verilator.GLS' if compiled else 'Icarus.GLS', 'testbench': b,
                             'status': 'NOT_MEASURED', 'ran': False, 'exit_code': None,
                             'detail': 'The testbench does not instantiate the native netlist top.'})
            else:
                rows.append({'name': 'Verilator.GLS' if compiled else 'Icarus.GLS', 'testbench': b,
                             'status': 'FAIL' if compiled else 'PASS', 'ran': True,
                             'exit_code': 1 if compiled else 0, 'compile_exit_code': 1 if compiled else 0,
                             'tests': 0 if compiled else 1, 'passed': 0 if compiled else 1})
        return {'metrics': {'gls_failures': sum(r['status'] == 'FAIL' for r in rows),
                            'sdf_delays_applied': 0 if compiled else 20, 'sdf_annotation_errors': 0},
                'reports': [log], 'tool_seconds': 0, 'exit_code': 1 if compiled else 0, 'native_steps': rows}

    monkeypatch.setattr(flow_native_verification, 'gls', simulate)
    result = gls_workload.run(tmp_path, tmp_path, {}, Commands(tmp_path),
        state={'nl': str(nl), 'sdf': {'nom': 'chip.sdf'}},
        config={'DESIGN_NAME': 'chip', 'PAD_VERILOG_MODELS': [str(pads)]})
    assert result['metrics']['gls_failures'] == 0
    assert all(r['status'] == 'PASS' for r in result['native_steps'] if r['name'] == 'Icarus.GLS')
    # The disclosed rejection is the compiled arm's own not-run rows, one per real bench and
    # none for the trace dumper.
    not_run = [r for r in result['native_steps'] if r['name'] == 'Verilator.GLS']
    assert not_run and all(r['status'] == 'NOT_MEASURED' and not r['ran'] for r in not_run)
    assert all('vibeic_ate_trace' not in r['testbench'] for r in result['native_steps'])
    assert 'Verilator simulation not run' in result['detail']


def _released_case(tmp_path):
    """A case bench the full-stack producer emitted (a portless top named after its file)."""
    import full_stack_functional_tb as producer
    case = producer.functional_dir(tmp_path) / 'corner_operand.v'
    case.write_text('module corner_operand; chip dut(); endmodule\n')
    return case


def test_the_gls_row_names_what_discovery_left_out(tmp_path, monkeypatch):
    # Leaving a file out of the suite is a decision about the population the
    # row judges; the row states it with the exact paths (detail and workload.json).
    _, _, trace = _replayed_after_release(tmp_path)
    case = _released_case(tmp_path)
    nl = tmp_path / 'chip.v'
    nl.write_text('module chip(input a,output y); assign y=a; endmodule')

    def simulate(project, directory, tool, commands, *, state, config, first_stage_selection=None):
        rows = [{'name': 'Icarus.GLS', 'testbench': b, 'status': 'PASS', 'ran': True, 'exit_code': 0,
                 'compile_exit_code': 0, 'tests': 1, 'passed': 1} for b in tool['testbenches']]
        return {'metrics': {'gls_failures': 0, 'sdf_delays_applied': 20, 'sdf_annotation_errors': 0},
                'reports': [], 'tool_seconds': 0, 'exit_code': 0, 'native_steps': rows}

    monkeypatch.setattr(flow_native_verification, 'gls', simulate)
    result = gls_workload.run(tmp_path, tmp_path, {}, Commands(tmp_path),
        state={'nl': str(nl), 'sdf': {'nom': 'chip.sdf'}}, config={'DESIGN_NAME': 'chip'})
    assert str(trace) in result['detail'] and str(case) in result['detail']
    assert 'left out 2 file(s)' in result['detail']
    summary = json.loads((tmp_path / 'workload.json').read_text())
    assert sorted(summary['discovery_left_out']) == sorted([str(case), str(trace)])
    assert all(r['testbench'] not in (str(trace), str(case)) for r in result['native_steps'])


def test_explicit_benches_leave_nothing_out(tmp_path):
    from flow_native_adapters import testbenches_left_out
    _replayed_after_release(tmp_path)
    _released_case(tmp_path)
    assert testbenches_left_out(tmp_path, {'testbenches': ['a.v']}) == []
    assert len(testbenches_left_out(tmp_path, {})) == 2


@pytest.mark.parametrize('other', [
    '%Error: {tb}:3:1: syntax error, unexpected IDENTIFIER',
    '%Error-UNSUPPORTED: {tb}:7:5: Unsupported: fork statements',
    "%Error: Cannot find file containing module: 'missing_macro'",
    '%Error-PINNOTFOUND: {tb}:9:10: Pin not found: \'q\''])
def test_a_pad_model_rejection_is_waived_only_when_it_is_the_only_compile_error(tmp_path, monkeypatch, other):
    # The waiver says the compiled arm could not model the PDK pads. A compile
    # error of anything else (the bench, a missing module, a pin) is the compile's
    # own failure and must stay a FAIL, not ride along with the pad rejection.
    benches = declared_project(tmp_path, ['short.v'])
    folder = tmp_path / 'work/flow/chip'
    folder.mkdir(parents=True)
    (folder / 'preparation.json').write_text('{}')
    (folder / 'config.json').write_text(json.dumps({'DESIGN_NAME': 'chip'}))
    pads = tmp_path / 'pads.v'
    pads.write_text('module PAD(input A, output Y); assign Y=A; endmodule')
    nl = tmp_path / 'chip.v'
    nl.write_text('module chip(input a,output y); PAD p(a,y); endmodule')

    def simulate(project, directory, tool, commands, *, state, config, first_stage_selection=None):
        compiled = tool.get('simulator') == 'verilator'
        log = directory / 'compiler.log'
        log.write_text(f'%Error-UNSUPPORTED: {pads}:85:12: Unsupported: Verilog 1995 gate primitive: rmos\n'
                       + other.format(tb=benches[0]) + '\n%Error: Exiting due to 2 error(s)\n')
        rows = [{'name': 'Verilator.GLS' if compiled else 'Icarus.GLS', 'testbench': b,
                 'status': 'FAIL' if compiled else 'PASS', 'ran': True, 'exit_code': 1 if compiled else 0,
                 'compile_exit_code': 1 if compiled else 0, 'tests': 0 if compiled else 1,
                 'passed': 0 if compiled else 1} for b in tool['testbenches']]
        return {'metrics': {'gls_failures': len(rows) if compiled else 0,
                            'sdf_delays_applied': 0 if compiled else 20, 'sdf_annotation_errors': 0},
                'reports': [log], 'tool_seconds': 0, 'exit_code': 1 if compiled else 0, 'native_steps': rows}

    monkeypatch.setattr(flow_native_verification, 'gls', simulate)
    result = gls_workload.run(tmp_path, tmp_path, {'testbenches': list(map(str, benches))},
        Commands(tmp_path), state={'nl': str(nl), 'sdf': {'nom': 'chip.sdf'}},
        config={'DESIGN_NAME': 'chip', 'PAD_VERILOG_MODELS': [str(pads)]})
    assert result['metrics']['gls_failures'] > 0
    assert any(r['name'] == 'Verilator.GLS' and r['status'] == 'FAIL' for r in result['native_steps'])
    assert 'Verilator simulation not run' not in result['detail']


def test_the_native_pad_rejection_with_verilators_exit_summary_is_still_waived(tmp_path):
    # Verilator closes every failed compile with an "Exiting due to N error(s)"
    # line; that summary is not another error.
    pads = tmp_path / 'pads.v'
    pads.write_text('module PAD(input A, output Y); assign Y=A; endmodule')
    nl = tmp_path / 'chip.v'
    nl.write_text('module chip(input a,output y); PAD p(a,y); endmodule')
    log = tmp_path / 'compiler.log'
    log.write_text(f'%Error-UNSUPPORTED: {pads}:85:12: Unsupported: Verilog 1995 gate primitive: rmos\n'
                   '   85 |   rmos (Y, A, EN);\n      |   ^~~~\n%Error: Exiting due to 1 error(s)\n')
    rows = [{'status': 'FAIL', 'tests': 0, 'compile_exit_code': 1}]
    reason = gls_workload._pad_model_rejection(tmp_path, {'nl': str(nl)}, {'PAD_VERILOG_MODELS': [str(pads)]},
                                               {'native_steps': rows, 'reports': [str(log)]})
    assert reason and 'rmos' in reason


def test_a_replay_does_not_judge_case_benches_a_later_row_wrote(tmp_path):
    # design_release (foundry_handoff_pack_gen) is the only writer of the
    # full-stack case benches and runs after every row that discovers benches:
    # at those rows a whole has none. A --from replay on a released project
    # must judge the same suite (and must not let those cases, named after the
    # L10 cases, become the "declared" SDF selection), so they are left out.
    import full_stack_functional_tb as producer
    from flow_native_adapters import testbenches
    bench, _, _ = _replayed_after_release(tmp_path)
    _released_case(tmp_path)
    older = producer.functional_dir(tmp_path).with_name(producer.FUNCTIONAL_SUBDIR + '_history') / '1' / 'old_case.v'
    older.parent.mkdir(parents=True)
    older.write_text('module old_case; chip dut(); endmodule\n')
    assert testbenches(tmp_path, {}) == [bench]
