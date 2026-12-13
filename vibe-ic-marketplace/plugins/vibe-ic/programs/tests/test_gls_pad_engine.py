import json
import shutil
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
        log.write_text(f'%Error-UNSUPPORTED: {pads if error_source == "pad" else tmp_path / "cells.v"}:85:12: Unsupported: Verilog 1995 gate primitive: rmos\n'
                       '%Error: Exiting due to 1 error(s)\n')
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
    fallback = chip and not compiled_tests and compile_exit != 0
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
        log.write_text(f'%Error-UNSUPPORTED: {pads}:85:12: Unsupported: Verilog 1995 gate primitive: rmos\n'
                       '%Error: Exiting due to 1 error(s)\n')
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
    assert all(r['name'] == 'Icarus.GLS' and r['status'] == 'PASS' for r in result['native_steps'])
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
    "%Error: Cannot find file containing module: 'missing_macro'",
    '%Error-PINNOTFOUND: {tb}:9:10: Pin not found: \'q\''])
def test_a_pad_model_rejection_is_waived_only_when_it_is_the_only_compile_error(tmp_path, monkeypatch, other):
    # An UNSUPPORTED report says the compiled arm could not model a construct. A compile
    # error of any other class (the bench, a missing module, a pin) is the compile's
    # own failure and must stay a FAIL, not ride along with the UNSUPPORTED report.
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


_RMOS = '%Error-UNSUPPORTED: {pads}:85:12: Unsupported: Verilog 1995 gate primitive: rmos\n'


def _compiled_failure(tmp_path, *logs):
    """What the compiled arm returns for a failed compile whose reports are the given log texts."""
    reports = []
    for number, text in enumerate(logs):
        log = tmp_path / f'compiler{number}.log'
        log.write_text(text)
        reports.append(str(log))
    return {'native_steps': [{'status': 'FAIL', 'tests': 0, 'compile_exit_code': 1}], 'reports': reports}


def test_the_native_pad_rejection_with_verilators_exit_summary_is_still_waived(tmp_path):
    # Verilator closes every failed compile with an "Exiting due to N error(s)" line; that summary is not another error.
    pads = tmp_path / 'pads.v'
    log = _RMOS.format(pads=pads) + '   85 |   rmos (Y, A, EN);\n      |   ^~~~\n%Error: Exiting due to 1 error(s)\n'
    reason = gls_workload._unsupported_only_compile(_compiled_failure(tmp_path, log))
    assert reason and 'rmos' in reason


def test_a_compile_that_fails_with_only_unsupported_errors_is_not_measured_and_lists_every_one(tmp_path):
    # Verilator names legal Verilog it does not implement %Error-UNSUPPORTED (warnings.rst, option
    # UNSUPPORTED): a tool limit, so the arm measured nothing. Every message is kept verbatim.
    first = '%Error-UNSUPPORTED: /pdk/pads.v:85:12: Unsupported: Verilog 1995 gate primitive: rmos'
    second = '%Error-UNSUPPORTED: /work/chip.v:3:6: Unsupported: switch terminal connected to a non-scalar net reference'
    log = (first + '\n   85 |   rmos (Y, A, EN);\n      |   ^~~~\n' + second + '\n%Error: Exiting due to 2 error(s)\n')
    reason = gls_workload._unsupported_only_compile(_compiled_failure(tmp_path, log))
    assert reason.splitlines() == [first, second]


@pytest.mark.parametrize('log', [
    # another error class beside the unsupported one
    _RMOS + '%Error: {tb}:3:1: syntax error, unexpected IDENTIFIER\n%Error: Exiting due to 2 error(s)\n',
    _RMOS + "%Error-PINNOTFOUND: {tb}:9:10: Pin not found: 'q'\n%Error: Exiting due to 2 error(s)\n",
    _RMOS + "%Error: Cannot find file containing module: 'missing_macro'\n%Error: Exiting due to 2 error(s)\n",
    # an error class alone
    "%Error-PINNOTFOUND: {tb}:9:10: Pin not found: 'q'\n%Error: Exiting due to 1 error(s)\n",
    # Verilator stopped at its error limit: later errors, of any class, were never printed
    _RMOS + '%Error: Exiting due to too many errors encountered; --error-limit=50\n',
    # a crash or internal error
    _RMOS + '%Error: Internal Error: {tb}:1:1: bad tree\n%Error: Exiting due to 2 error(s)\n',
    # the count of errors is not exactly the unsupported lines shown
    _RMOS + '%Error: Exiting due to 2 error(s)\n',
    _RMOS,
    # a warning made fatal is a failure of its own
    _RMOS + '%Error: Exiting due to 1 error(s), 3 warning(s)\n',
    # a summary with nothing unsupported
    '%Error: Exiting due to 1 error(s)\n', ''])
def test_any_other_compile_outcome_stays_a_failure(tmp_path, log):
    tb = tmp_path / 'tb.v'
    pads = tmp_path / 'pads.v'
    assert gls_workload._unsupported_only_compile(
        _compiled_failure(tmp_path, log.format(tb=tb, pads=pads))) is None


def test_every_compile_log_must_be_unsupported_only(tmp_path):
    clean = _RMOS.format(pads='/pdk/pads.v') + '%Error: Exiting due to 1 error(s)\n'
    bad = "%Error-PINNOTFOUND: /work/tb.v:9:10: Pin not found: 'q'\n%Error: Exiting due to 1 error(s)\n"
    assert gls_workload._unsupported_only_compile(_compiled_failure(tmp_path, clean, clean))
    assert gls_workload._unsupported_only_compile(_compiled_failure(tmp_path, clean, bad)) is None


@pytest.mark.parametrize('row', [
    {'status': 'PASS', 'tests': 3, 'compile_exit_code': 0},
    {'status': 'FAIL', 'tests': 3, 'compile_exit_code': 0},
    {'status': 'FAIL', 'tests': 0, 'compile_exit_code': 0}])
def test_a_compile_that_did_not_fail_is_never_not_measured(tmp_path, row):
    result = _compiled_failure(tmp_path, _RMOS.format(pads='/pdk/pads.v') + '%Error: Exiting due to 1 error(s)\n')
    assert gls_workload._unsupported_only_compile({**result, 'native_steps': [row]}) is None


def _chip_arm(tmp_path, monkeypatch, log_text):
    """Run the GLS row for a routed chip whose compiled arm leaves `log_text`; returns (result, workload.json)."""
    benches = declared_project(tmp_path, ['short.v'])
    folder = tmp_path / 'work/flow/chip'
    folder.mkdir(parents=True)
    (folder / 'preparation.json').write_text('{}')
    (folder / 'config.json').write_text(json.dumps({'DESIGN_NAME': 'chip'}))
    nl = tmp_path / 'chip.v'
    nl.write_text('module chip(input a,output y); assign y=a; endmodule')

    def simulate(project, directory, tool, commands, *, state, config, first_stage_selection=None):
        compiled = tool.get('simulator') == 'verilator'
        log = directory / 'compiler.log'
        log.write_text(log_text if compiled else '')
        rows = [{'name': 'Verilator.GLS' if compiled else 'Icarus.GLS', 'testbench': b,
                 'status': 'FAIL' if compiled else 'PASS', 'ran': True, 'exit_code': 1 if compiled else 0,
                 'compile_exit_code': 1 if compiled else 0, 'tests': 0 if compiled else 1,
                 'passed': 0 if compiled else 1} for b in tool['testbenches']]
        return {'metrics': {'gls_failures': len(rows) if compiled else 0,
                            'sdf_delays_applied': 0 if compiled else 20, 'sdf_annotation_errors': 0},
                'reports': [log], 'tool_seconds': 0, 'exit_code': 1 if compiled else 0, 'native_steps': rows}

    monkeypatch.setattr(flow_native_verification, 'gls', simulate)
    result = gls_workload.run(tmp_path, tmp_path, {'testbenches': list(map(str, benches))},
        Commands(tmp_path), state={'nl': str(nl), 'sdf': {'nom': 'chip.sdf'}}, config={'DESIGN_NAME': 'chip'})
    return result, json.loads((tmp_path / 'workload.json').read_text())


def _assert_not_measured_with_disclosure(result, summary, log_text):
    """The compiled arm earns no credit, lists every UNSUPPORTED message, and Icarus alone decides the row."""
    errors = [line for line in log_text.splitlines() if line.startswith('%Error-UNSUPPORTED')]
    assert errors
    arms = summary['not_run_arms']
    assert arms and all(r['status'] == 'NOT_MEASURED' and not r['ran'] and r['exit_code'] is None for r in arms)
    for line in errors:
        assert all(line in r['detail'] for r in arms) and line in result['detail']
    assert 'Verilator simulation not run' in result['detail']
    assert all(r['name'] == 'Icarus.GLS' and r['status'] == 'PASS' for r in result['native_steps'])
    assert summary['metric_engines']['gls_failures'] == ['Icarus.GLS']
    assert result['metrics']['gls_failures'] == 0
    assert not any(r['name'] == 'Verilator.GLS' and r['ran'] for r in summary['native_steps'])


def test_the_real_chips_pad_model_errors_leave_the_arm_not_measured_and_icarus_decides(tmp_path, monkeypatch):
    # The shape of the routed Subservient chip: 5 errors in the PDK pad model file, 36 at the netlist pins.
    pdk = '/pdk/sky130A/libs.ref/sky130_fd_io/verilog/sky130_fd_io.v'
    lines = [f'%Error-UNSUPPORTED: {pdk}:{n}:9: Unsupported: switch terminal must be a scalar net'
             for n in (5679, 5680, 5681, 5947, 5948)]
    lines += [f'%Error-UNSUPPORTED: /work/chip.v:{100 + 7 * n}:6: Unsupported: switch terminal connected '
              'to a non-scalar net reference' for n in range(36)]
    log = '\n'.join(lines) + '\n%Error: Exiting due to 41 error(s)\n'
    result, summary = _chip_arm(tmp_path, monkeypatch, log)
    _assert_not_measured_with_disclosure(result, summary, log)


def test_an_icarus_failure_still_fails_the_row_when_the_compiled_arm_is_not_measured(tmp_path, monkeypatch):
    # The verdict is the SDF replay's: NOT_MEASURED on one arm never turns a failing replay into a pass.
    log = _RMOS.format(pads='/pdk/pads.v') + '%Error: Exiting due to 1 error(s)\n'

    def simulate(project, directory, tool, commands, *, state, config, first_stage_selection=None):
        compiled = tool.get('simulator') == 'verilator'
        (directory / 'compiler.log').write_text(log if compiled else '')
        rows = [{'name': 'Verilator.GLS' if compiled else 'Icarus.GLS', 'testbench': b,
                 'status': 'FAIL', 'ran': True, 'exit_code': 1, 'compile_exit_code': 1 if compiled else 0,
                 'tests': 0 if compiled else 4, 'passed': 0 if compiled else 3, 'failures': 0 if compiled else 1}
                for b in tool['testbenches']]
        return {'metrics': {'gls_failures': len(rows) if compiled else 1, 'sdf_delays_applied': 20,
                            'sdf_annotation_errors': 0}, 'reports': [directory / 'compiler.log'],
                'tool_seconds': 0, 'exit_code': 1, 'native_steps': rows}

    benches = declared_project(tmp_path, ['short.v'])
    (tmp_path / 'work/flow/chip').mkdir(parents=True)
    (tmp_path / 'work/flow/chip/preparation.json').write_text('{}')
    (tmp_path / 'work/flow/chip/config.json').write_text(json.dumps({'DESIGN_NAME': 'chip'}))
    nl = tmp_path / 'chip.v'
    nl.write_text('module chip(input a,output y); assign y=a; endmodule')
    monkeypatch.setattr(flow_native_verification, 'gls', simulate)
    result = gls_workload.run(tmp_path, tmp_path, {'testbenches': list(map(str, benches))},
        Commands(tmp_path), state={'nl': str(nl), 'sdf': {'nom': 'chip.sdf'}}, config={'DESIGN_NAME': 'chip'})
    assert result['metrics']['gls_failures'] == 1
    assert any(r['name'] == 'Icarus.GLS' and r['status'] == 'FAIL' for r in result['native_steps'])


# ---- real Verilator: every reviewer counterexample of the earlier ownership rules ----

needs_verilator = pytest.mark.skipif(not shutil.which('verilator'), reason='needs the EDA image (verilator)')
_BODY = '(inout A, inout PAD, input S); tran sw (PAD, A); endmodule\n'
_NETLIST = "module chip(inout [3:0] v, inout a);\n PADCELL u_pad (.A(a), .S(1'b0),\n    .PAD(v[1]));\nendmodule\n"


def _real_compile(tmp_path, netlist, **files):
    """Compile with the compiled arm's own argv shape on real Verilator; returns the compile log text."""
    import subprocess
    nl = tmp_path / 'chip.v'
    nl.write_text(netlist)
    paths = []
    for name, text in files.items():
        path = tmp_path / 'src' / f'{name}.v'
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        paths.append(str(path))
    run = subprocess.run(['verilator', '--binary', '--timing', '-j', '1', '-Wno-fatal', '--threads', '1',
                          '-DFUNCTIONAL', '-DUNIT_DELAY=', '--Mdir', str(tmp_path / 'build'), '-o', 'sim_gls',
                          '--top-module', 'chip', str(nl), *paths], cwd=tmp_path, capture_output=True, text=True)
    assert run.returncode, 'Verilator must really reject the design'
    return run.stdout + run.stderr


_SWITCH = 'switch terminal connected to a non-scalar net reference'
# (name, netlist, source files): each is a case an earlier ownership rule judged by "whose module is it".
_COUNTEREXAMPLES = {
    'line_directive_in_a_user_file': (
        _NETLIST.replace('PADCELL', 'NONPAD'),
        {'pads': 'module PADCELL' + _BODY, 'user': '`line 1 "{src}/pads.v" 0\nmodule NONPAD' + _BODY}),
    'line_directive_in_the_netlist': (
        _NETLIST.replace('PADCELL', 'NONPAD') + '`line 1 "{src}/pads.v" 0\nmodule NONPAD' + _BODY,
        {'pads': 'module PADCELL' + _BODY}),
    'line_directive_relative_path': (
        _NETLIST.replace('PADCELL', 'NONPAD'),
        {'pads': 'module PADCELL' + _BODY, 'user': '`line 1 "src/pads.v" 0\nmodule NONPAD' + _BODY}),
    'declared_pad_instantiates_a_user_module_with_the_tran': (
        _NETLIST,
        {'pads': 'module PADCELL(inout A, inout PAD, input S); INNER i (.A(A), .PAD(PAD), .S(S)); endmodule\n',
         'user': 'module INNER' + _BODY}),
    'plain_non_pad_module': (
        _NETLIST.replace('PADCELL', 'NONPAD'),
        {'pads': 'module PADCELL' + _BODY, 'user': 'module NONPAD' + _BODY}),
    'user_module_takes_a_pad_name_from_an_inactive_ifdef': (
        _NETLIST,
        {'pads': '`ifndef FUNCTIONAL\nmodule PADCELL' + _BODY + '`endif\n', 'user': 'module PADCELL' + _BODY}),
    'user_module_included_by_the_declared_file': (
        _NETLIST.replace('PADCELL', 'NONPAD'),
        {'pads': '`include "{src}/u.vh"\nmodule PADCELL' + _BODY, 'u': 'module NONPAD' + _BODY}),
    'parameterised_pad': (
        _NETLIST.replace('PADCELL u_pad', 'PADCELL #(.W(2)) u_pad'),
        {'pads': 'module PADCELL #(parameter W = 1)(inout A, inout PAD, input S); tran sw (PAD, A); endmodule\n'}),
    'tran_directly_in_the_netlist': (
        'module chip(inout [3:0] v, inout a);\n tran t (v[1], a);\nendmodule\n', {}),
    'pad_model_without_a_tran_beside_a_user_tran': (
        _NETLIST.replace('PADCELL', 'NONPAD'),
        {'pads': 'module PADCELL' + _BODY.replace(' tran sw (PAD, A);', ''), 'user': 'module NONPAD' + _BODY})}


@needs_verilator
@pytest.mark.parametrize('name', list(_COUNTEREXAMPLES))
def test_every_earlier_counterexample_is_not_measured_with_full_disclosure_and_no_credit(tmp_path, monkeypatch, name):
    netlist, files = _COUNTEREXAMPLES[name]
    src = tmp_path / 'src'
    files = {key: text.replace('{src}', str(src)) for key, text in files.items()}
    if 'u' in files:      # `include target, not a compile source
        (src).mkdir()
        (src / 'u.vh').write_text(files.pop('u'))
    netlist = netlist.replace('{src}', str(src))
    log = _real_compile(tmp_path, netlist, **files)
    errors = [x for x in log.splitlines() if x.startswith('%Error') and not x.startswith('%Error: Exiting')]
    assert errors and all(x.startswith('%Error-UNSUPPORTED') for x in errors), log
    work = tmp_path / 'arm'
    work.mkdir()
    result, summary = _chip_arm(work, monkeypatch, log)
    _assert_not_measured_with_disclosure(result, summary, log)


@needs_verilator
@pytest.mark.parametrize('name,netlist,files,kind', [
    ('pin_not_found', "module chip(inout a, output y);\n USER u (.nope(a), .y(y));\nendmodule\n",
     {'user': 'module USER(input a, output y); assign y = a; endmodule\n'}, 'PINNOTFOUND'),
    ('missing_module', 'module chip(input a, output y);\n GONE g (.a(a), .y(y));\nendmodule\n', {}, 'Cannot find'),
    ('syntax_error', 'module chip(input a, output y);\n assign y = ;\nendmodule\n', {}, 'syntax error')])
def test_a_design_error_that_is_not_unsupported_still_fails(tmp_path, name, netlist, files, kind):
    log = _real_compile(tmp_path, netlist, **files)
    assert kind in log
    assert gls_workload._unsupported_only_compile(_compiled_failure(tmp_path, log)) is None


@needs_verilator
def test_a_real_design_error_printed_beside_or_instead_of_unsupported_decides_the_arm(tmp_path):
    # Verilator may stop at the design error (a pin that does not exist) before it reaches the pad's unsupported
    # switch, as it does here: what it printed decides. Any class besides UNSUPPORTED means FAIL; a log with
    # nothing else would mean the arm measured nothing, and the Icarus replay (which compiles the whole
    # design) still decides.
    netlist = ("module chip(inout [3:0] v, inout a);\n PADCELL u_pad (.A(a), .S(1'b0),\n    .PAD(v[1]));\n"
               ' USER u (.nope(a));\nendmodule\n')
    log = _real_compile(tmp_path, netlist, pads='module PADCELL' + _BODY,
                        user='module USER(input a); endmodule\n')
    classes = {x.split(':')[0] for x in log.splitlines()
               if x.startswith('%Error') and not x.startswith('%Error: Exiting')}
    assert '%Error-PINNOTFOUND' in classes
    reason = gls_workload._unsupported_only_compile(_compiled_failure(tmp_path, log))
    assert (reason is None) == (classes != {'%Error-UNSUPPORTED'})
    assert reason is None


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
