"""Declared OCV controls with STA and simulator transport substituted."""
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import _plugin_tree  # noqa: F401
import path_spice_tool as PST
from librelane_contract import Refusal


def arm_fixture(tmp_path, monkeypatch, *, factor=1.05, complete=False, transient_complete=True):
    deck = tmp_path / 'path.sp'
    deck.write_text('.tran 1p 5n\n.end\n')
    parsed = {'startpoint': 'launch', 'endpoint': 'capture',
              'path_delay_ns': 1.05, 'rows': [
                  {'inst': 'u0', 'pin': 'u0/A', 'cell': 'BUF', 'tr': '^',
                   'slew_ns': .1, 'incr': 0.0},
                  {'inst': 'u0', 'pin': 'u0/Z', 'cell': 'BUF', 'tr': '^',
                   'cap_pf': .01, 'incr': .84}]}
    calls = []
    def simulate(*args, **kwargs):
        calls.append('simulator')
        return SimpleNamespace(returncode=0, stdout='fixture', stderr='',
                               _vibeic_transient_complete=transient_complete)
    monkeypatch.setattr(PST, '_simulate', simulate)
    monkeypatch.setattr(PST, 'measure', lambda *_: {'status': 'MEASURED', 'spice_ns': 1.0})
    monkeypatch.setattr(PST, 'transient_step_s', lambda *_: (1e-12, 1e-12))
    tolerances = []
    def tolerance(_liberty, stages, delay):
        tolerances.append((delay, stages[0]['sta_delay_ns']))
        return {'tolerance_pct': 2.0}
    monkeypatch.setattr(PST._scc, 'derive_liberty_path_tolerance', tolerance)
    monkeypatch.setattr(PST, '_reference_sources', lambda *_: {})
    def characterisation(_container, _sources, _subckts, _liberty, stages, *_args, **_kwargs):
        if not complete:
            return {'complete': False}
        identity = {'fixture': 'independent-grid'}
        return {'complete': True, 'references': [
            {'identity': identity, 'request': {'identity': identity},
             'status': 'MEASURED', 'spice_ns': .8}],
            'stages': [{'sta_delay_ns': stages[0]['sta_delay_ns'],
                        'points': [{'weight': 1.0, 'identity': identity}]}]}
    monkeypatch.setattr(PST._scc, 'measure_pdk_characterisation', characterisation)
    # The native path classifier now consults real Liberty cell declarations.
    from libparse import LibertyParser
    liberty = tmp_path / 'cells.lib'
    liberty.write_text('library (fixture) { cell (BUF) { area : 1; '
                       'pin (A) { direction : input; } '
                       'pin (Z) { direction : output; function : "A"; } } }')
    # Some libparse builds consume the descriptor passed through SWIG;
    # retain explicit ownership so the fixture cannot double-close it.
    import os
    import errno
    fd = os.open(liberty, os.O_RDONLY)
    try:
        with open(fd, closefd=False) as stream:
            libraries = [LibertyParser(stream).ast]
    finally:
        try:
            os.close(fd)
        except OSError as exc:
            if exc.errno != errno.EBADF:
                raise
    arm = {'simulator': 'ngspice', 'header': {}, 'image': 'fixture',
           'project': tmp_path, 'mounts': [], 'sta_rc': 0, 'libraries': libraries,
           'ocv_late_derate': factor,
           'prepared': [{'path': 1, 'parsed': parsed, 'deck': deck,
                         'wps_fail': [], 'dcalc': {}}]}
    return arm, calls, tolerances


@pytest.mark.parametrize('complete', [False, True])
def test_spice_comparison_removes_declared_late_derate(tmp_path, monkeypatch, complete):
    arm, calls, tolerances = arm_fixture(tmp_path, monkeypatch, complete=complete)
    row = PST.simulate_arm(arm)['paths'][0]
    assert row['sta_ns'] == pytest.approx(1.0)
    assert row['spice_ns'] == pytest.approx(1.0)
    assert row['error_pct'] == pytest.approx(0.0)
    assert row['verdict'] == 'CORRELATED'
    assert row['sta_derated_ns'] == 1.05
    assert row['ocv_late_derate'] == 1.05
    assert row['tolerance_pct'] == 2.0
    assert tolerances == [(1.05, .84)]
    assert calls == ['simulator']
    if complete:
        assert row['sta_wire_ns'] == pytest.approx(.2)
        assert row['pdk_characterisation']['stages'][0]['sta_delay_ns'] == pytest.approx(.8)


def test_missing_derate_refuses_before_simulator(tmp_path, monkeypatch):
    arm, calls, _ = arm_fixture(tmp_path, monkeypatch)
    arm.pop('ocv_late_derate')
    try:
        PST.simulate_arm(arm)
        outcome = 'simulated-without-declaration'
    except Refusal as exc:
        outcome = exc.code
    assert outcome == 'LL_STA_DERATE_UNDECLARED'
    assert calls == []


def test_combined_arms_use_their_own_declared_factor(tmp_path, monkeypatch):
    arm, _, _ = arm_fixture(tmp_path, monkeypatch)
    item = arm['prepared'][0]
    arm['prepared'] = [dict(item, arm='base'), dict(item, arm='mutated')]
    arm['reference_arms'] = {'base': {'ocv_late_derate': 1.05},
                             'mutated': {'ocv_late_derate': 2.1}}
    rows = PST.simulate_arm(arm)['paths']
    assert [row['sta_ns'] for row in rows] == pytest.approx([1.0, .5])
    assert [row['ocv_late_derate'] for row in rows] == [1.05, 2.1]


def test_missing_liberty_cell_is_a_native_refusal(tmp_path, monkeypatch):
    arm, _, _ = arm_fixture(tmp_path, monkeypatch)
    arm['libraries'] = []
    with pytest.raises(Refusal, match='LL_SPICE_LIBERTY_CELL_MISSING'):
        PST.simulate_arm(arm)


def test_incomplete_native_transient_is_not_measured(tmp_path, monkeypatch):
    arm, calls, _ = arm_fixture(tmp_path, monkeypatch, transient_complete=False)
    row = PST.simulate_arm(arm)['paths'][0]
    assert row['status'] == 'NOT_MEASURED'
    assert 'stop time' in row['reason']
    assert 'spice_ns' not in row
    assert calls == ['simulator']


@pytest.mark.parametrize('declaration', [
    '', 'set_timing_derate -late 0',
    'set_timing_derate -late -1', 'set_timing_derate -late NaN',
    'set_timing_derate -late Inf', 'set_timing_derate -late $unresolved',
    'set_timing_derate -late 1.05 u0',
    'set_timing_derate -late -cell_delay 1.05',
    'set_timing_derate -late -rise 1.05',
    'set_timing_derate -late -cell_delay 1.05\nVIBEIC_STA_DERATE set_timing_derate -late -net_delay 1.1',
])
def test_unreadable_or_nonuniform_native_declaration_refuses(declaration):
    with pytest.raises(Refusal, match='LL_STA_DERATE_UNDECLARED'):
        PST.declared_sta_late_derate('VIBEIC_STA_DERATE ' + declaration + '\n')


def test_uniform_native_declaration_can_be_split_by_delay_kind():
    transcript = ('VIBEIC_STA_DERATE set_timing_derate -early .95\n'
                  'VIBEIC_STA_DERATE set_timing_derate -late -cell_delay 1.05\n'
                  'VIBEIC_STA_DERATE set_timing_derate -late -net_delay 1.05\n')
    assert PST.declared_sta_late_derate(transcript) == 1.05


def test_early_or_clock_only_scopes_do_not_change_late_data_reference():
    transcript = ('VIBEIC_STA_DERATE set_timing_derate -early .95 u0\n'
                  'VIBEIC_STA_DERATE set_timing_derate -late -clock 1.1 clkbuf\n'
                  'VIBEIC_STA_DERATE set_timing_derate -late -cell_check 1.1 u0\n'
                  'VIBEIC_STA_DERATE set_timing_derate -late -data 1.05\n')
    assert PST.declared_sta_late_derate(transcript) == 1.05


def test_actual_tcl_trace_reads_resolved_sdc_and_stops_after_read(tmp_path):
    included = tmp_path / 'derate.sdc'
    included.write_text('set_timing_derate -early .95\nset_timing_derate -late $late\n')
    sdc = tmp_path / 'scene.sdc'
    sdc.write_text(f'set late 1.05\nif {{$late > 1}} {{source {{{included}}}}}\n')
    inputs = {'liberties': [], 'sta_netlist': 'unused.v', 'sdc': str(sdc)}
    script = PST.arm_tcl(inputs, tmp_path, 'neutral', 'unused.spef', ('lib', 'typ'), [],
                         tmp_path, 'cells.sp', 'models.sp', 'VDD', 'VSS', 'ngspice')
    prelude = ('proc unknown {args} {return {}}\n'
               'proc set_timing_derate {args} {}\n'
               'proc unset_timing_derate {} {}\n'
               'proc read_sdc {path} {uplevel #0 [list source $path]}\n')
    target = tmp_path / 'trace.tcl'
    target.write_text(prelude + script + 'set_timing_derate -late 1.2\n')
    run = subprocess.run(['tclsh', str(target)], capture_output=True, text=True, check=True)
    assert PST.declared_sta_late_derate(run.stdout) == 1.05
    assert '1.2' not in run.stdout


@pytest.mark.parametrize('unset_first', [False, True])
def test_actual_tcl_trace_observes_qualified_sta_commands(tmp_path, unset_first):
    sdc = tmp_path / 'scene.sdc'
    commands = ['set_timing_derate -late 1.05']
    if unset_first:
        commands.append('sta::unset_timing_derate')
    commands.append('sta::set_timing_derate -late 1.2')
    sdc.write_text('\n'.join(commands) + '\n')
    inputs = {'liberties': [], 'sta_netlist': 'unused.v', 'sdc': str(sdc)}
    script = PST.arm_tcl(inputs, tmp_path, 'neutral', 'unused.spef', ('lib', 'typ'), [],
                         tmp_path, 'cells.sp', 'models.sp', 'VDD', 'VSS', 'ngspice')
    prelude = ('proc unknown {args} {return {}}\n'
               'namespace eval sta {\n'
               'proc set_timing_derate {args} {set ::applied [lindex $args end]}\n'
               'proc unset_timing_derate {} {set ::applied 1.0}\n'
               'namespace export set_timing_derate unset_timing_derate\n}\n'
               'namespace import sta::*\n'
               'proc read_sdc {path} {uplevel #0 [list source $path]}\n')
    target = tmp_path / 'trace.tcl'
    target.write_text(prelude + script + 'puts "APPLIED $::applied"\n')
    run = subprocess.run(['tclsh', str(target)], capture_output=True, text=True, check=True)
    assert 'APPLIED 1.2' in run.stdout
    assert PST.declared_sta_late_derate(run.stdout) == 1.2


@pytest.mark.parametrize('transcript', [
    '',
    'VIBEIC_STA_DERATE set_timing_derate -early .95\n',
    'VIBEIC_STA_DERATE set_timing_derate -late -clock 1.1 clkbuf\n',
    'VIBEIC_STA_DERATE set_timing_derate -late -cell_check 1.1 u0\n',
    'VIBEIC_STA_DERATE set_timing_derate -late -cell_delay 1.0\n',
    'VIBEIC_STA_DERATE set_timing_derate -late 1.05\n'
    'VIBEIC_STA_DERATE unset_timing_derate\n',
])
def test_native_unmodified_late_data_uses_unit_derate(transcript):
    assert PST.declared_sta_late_derate(transcript) == 1.0


@pytest.mark.skipif(shutil.which('sta') is None, reason='native OpenSTA is unavailable')
def test_native_sta_default_and_unset_equal_explicit_unit_derate(tmp_path):
    liberty = Path(__file__).parent / 'fixtures/step76_quoted_liberty/sky130_fd_sc_hd__buf_2__ss_100C_1v60.lib'
    netlist = tmp_path / 'neutral.v'
    netlist.write_text('module neutral(input a, output y);\n'
                       'sky130_fd_sc_hd__buf_2 u_buf(.A(a), .X(y));\nendmodule\n')
    script = tmp_path / 'native.tcl'
    script.write_text(f'read_liberty {{{liberty}}}\nread_verilog {{{netlist}}}\n'
        'link_design neutral\ncreate_clock -name virtual -period 10\n'
        'set_input_delay 0 -clock virtual [get_ports a]\n'
        'set_output_delay 0 -clock virtual [get_ports y]\n'
        'set_input_transition 0.1 [get_ports a]\nset_load 0.01 [get_ports y]\n'
        'foreach factor {default 1.0 1.1 unset} {\n'
        'if {$factor eq "unset"} {unset_timing_derate} '
        'elseif {$factor ne "default"} {set_timing_derate -late $factor}\n'
        'puts "FACTOR $factor"\n'
        'report_checks -from [get_ports a] -to [get_ports y] '
        '-path_delay max -digits 9\n}\nexit\n')
    run = subprocess.run(['sta', '-no_init', '-no_splash', '-exit', str(script)],
                         capture_output=True, text=True, check=True)
    assert 'Error:' not in run.stdout + run.stderr
    delays = {}
    for factor, report in re.findall(r'FACTOR (\S+)\n(.*?)(?=FACTOR |\Z)', run.stdout, re.S):
        match = re.search(r'^\s+(\d+\.\d+)\s+data arrival time', report, re.M)
        assert match is not None, report
        delays[factor] = float(match[1])
    assert set(delays) == {'default', '1.0', '1.1', 'unset'}
    assert delays['default'] > 0
    assert delays['default'] == delays['1.0'] == delays['unset']
    assert delays['1.1'] == pytest.approx(delays['default'] * 1.1, abs=1e-8)
