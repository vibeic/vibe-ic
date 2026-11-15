"""A zero simulator exit does not establish a completed transient."""
from types import SimpleNamespace
from pathlib import Path

import pytest

import _plugin_tree  # noqa: F401
import path_spice_tool as PST
from programs.tests._native_liberty_fixture import library as native_library
from test_step76_native_thresholds import fixture


@pytest.mark.parametrize('transcript, expected', [
    ('doAnalyses: TRAN: Timestep too small\n\ntran simulation(s) aborted\n', 'NOT_MEASURED'),
    ('No. of Data Rows : 5712\nngspice-47 done\n', 'MEASURED'),
])
def test_native_abort_cannot_be_accepted_from_partial_waveform(tmp_path, monkeypatch, transcript, expected):
    deck, _, sta = fixture(tmp_path)
    sta.update(startpoint='launch', endpoint='capture', path_delay_ns=2.0)
    monkeypatch.setattr(PST, '_simulate', lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=transcript, stderr='', _vibeic_transient_complete=True))
    monkeypatch.setattr(PST, 'transient_step_s', lambda *_: (1e-12, 1e-12))
    monkeypatch.setattr(PST, 'path_stages', lambda *_: [])
    arm = {'simulator': 'ngspice', 'header': {}, 'image': 'fixture',
           'project': tmp_path, 'mounts': [], 'sta_rc': 0, 'libraries': [],
           'ocv_late_derate': 1.0,
           'prepared': [{'path': 1, 'parsed': sta, 'deck': deck,
                         'wps_fail': [], 'dcalc': {}}]}
    assert PST.measure(deck, 'ngspice', sta, {})['status'] == 'MEASURED'
    row, = PST.simulate_arm(arm, characterize=False)['paths']
    assert row['status'] == expected
    if expected == 'NOT_MEASURED':
        assert 'aborted' in row['reason']
        assert 'spice_ns' not in row


@pytest.mark.parametrize('simulator, stdout, stderr, expected', [
    ('ngspice', '', 'tran simulation(s) aborted\n', True),
    ('ngspice', 'TRAN SIMULATION(S) ABORTED\n', '', True),
    ('ngspice', 'no tran simulation(s) aborted\n', '', False),
    ('xyce', 'tran simulation(s) aborted\n', '', False),
])
def test_native_abort_message_is_interpreted_only_for_ngspice(simulator, stdout, stderr, expected):
    result = SimpleNamespace(returncode=0, stdout=stdout, stderr=stderr)
    assert PST._ngspice_transient_aborted(simulator, result) is expected


@pytest.mark.parametrize('aborted', [False, True])
def test_native_reference_rejects_aborted_transient(tmp_path, monkeypatch, aborted):
    from test_step76_quoted_liberty import FIXTURE, stage

    text = FIXTURE.read_text()
    source = {'library': native_library(text), 'path': str(FIXTURE)}
    actual, _ = stage()
    request = {**actual, 'identity': {}, 'grid_input_slew_ns': actual['input_slew_ns'],
               'grid_output_load_pf': actual['sta_load_pf'],
               'liberty_grid_delay_ns': actual['sta_delay_ns']}
    arm = {'clock_periods_ns': [25.9], 'cells': {'path': str(tmp_path / 'cells.spice')},
           'models': {'path': str(tmp_path / 'models_ngspice.sp')},
           'power': 'VPWR', 'ground': 'VGND', 'simulator': 'ngspice',
           'image': 'fixture', 'project': tmp_path, 'mounts': []}
    def sta(*args):
        directory = args[-1]
        (directory / 'reference.rpt').write_text('native path fixture')
        (directory / 'reference.sp_1.sp').write_text('.tran 1p 5n\n.end\n')
        return SimpleNamespace(returncode=0, stdout='', stderr='')
    monkeypatch.setattr(PST, '_docker', sta)
    monkeypatch.setattr(PST, 'parse_path_report', lambda *_: {'rows': [{'inst': 'u_ref'}]})
    monkeypatch.setattr(PST, 'path_stages', lambda *_: [actual])
    monkeypatch.setattr(PST, 'transient_step_s', lambda *_: (1e-12, 1e-12))
    monkeypatch.setattr(PST, '_simulate', lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout='', stderr='tran simulation(s) aborted\n' if aborted else '',
        _vibeic_transient_complete=True))
    monkeypatch.setattr(PST, 'measure', lambda *_: {'status': 'MEASURED', 'spice_ns': .5})
    result = PST._native_grid_reference(arm, tmp_path / 'reference', source, request)
    assert result['status'] == ('NOT_MEASURED' if aborted else 'MEASURED')
    if aborted:
        assert 'aborted' in result['reason'] and 'spice_ns' not in result


def test_native_ngspice_aborts_after_measurable_edges(tmp_path, monkeypatch):
    import shutil
    import subprocess

    if not shutil.which('ngspice'):
        pytest.skip('Native ngspice is required')
    deck = tmp_path / 'path_1.sp_1.sp'
    deck.write_text(
        'Transient abort after valid edges\n'
        'Vin in 0 PULSE(0 1 1n 100p 100p 2n 10n)\n'
        'R1 in out 1000\nC1 out 0 100f\n'
        'Bbad x 0 V=sqrt(5e-9-time)\nRbad x 0 1000\n'
        '.tran 10p 10n\n.print tran v(in) v(out)\n.end\n')
    (tmp_path / 'path_1.measure.sp_1.sp').write_text(
        '.measure tran stage1_in_delay_out\n'
        '+trig v(in) val=0.5 RISE=last\n+targ v(out) val=0.5 RISE=last\n')
    sta = {'startpoint': 'in', 'endpoint': 'out', 'path_delay_ns': .1,
           'start_row': {'pin': 'in', 'tr': '^'},
           'rows': [{'pin': 'out', 'tr': '^'}], 'endpoint_transition': 'rise'}
    def native(_image, _project, _mounts, argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    monkeypatch.setattr(PST, '_docker', native)
    monkeypatch.setattr(PST, 'transient_step_s', lambda *_: (1e-11, 1e-11))
    monkeypatch.setattr(PST, 'path_stages', lambda *_: [])
    arm = {'simulator': 'ngspice', 'header': {}, 'image': 'native',
           'project': tmp_path, 'mounts': [], 'sta_rc': 0, 'libraries': [],
           'ocv_late_derate': 1.0,
           'prepared': [{'path': 1, 'parsed': sta, 'deck': deck,
                         'wps_fail': [], 'dcalc': {}}]}
    row, = PST.simulate_arm(arm, characterize=False)['paths']
    native_log = deck.with_suffix('.log').read_text()
    assert row['sim_rc'] == 0 and 'tran simulation(s) aborted' in native_log
    assert (PST.measure(deck, 'ngspice', sta, {}, Path(row['waveform']))
            if row.get('waveform') else PST.measure(deck, 'ngspice', sta, {}))['status'] == 'MEASURED'
    assert row['status'] == 'NOT_MEASURED' and 'aborted' in row['reason']


@pytest.mark.parametrize('stopped', [False, True])
def test_native_ngspice_must_reach_original_stop_time(tmp_path, monkeypatch, stopped):
    import shutil
    import subprocess

    if not shutil.which('ngspice'):
        pytest.skip('Native ngspice is required')
    deck = tmp_path / 'path_1.sp_1.sp'
    deck.write_text(
        'Native transient completion\n'
        'Vin in 0 PULSE(0 1 1n 100p 100p 2n 10n)\n'
        'R1 in out 1000\nC1 out 0 100f\n'
        '.tran 10p 10n\n.print tran v(in) v(out)\n'
        + ('.control\nstop when time > 5e-9\n.endc\n' if stopped else '')
        + '.end\n')
    (tmp_path / 'path_1.measure.sp_1.sp').write_text(
        '.measure tran stage1_in_delay_out\n'
        '+trig v(in) val=0.5 RISE=last\n+targ v(out) val=0.5 RISE=last\n')
    sta = {'startpoint': 'in', 'endpoint': 'out', 'path_delay_ns': .1,
           'start_row': {'pin': 'in', 'tr': '^'},
           'rows': [{'pin': 'out', 'tr': '^'}], 'endpoint_transition': 'rise'}
    monkeypatch.setattr(PST, '_docker', lambda _i, _p, _m, argv, cwd:
                        subprocess.run(argv, cwd=cwd, capture_output=True, text=True))
    monkeypatch.setattr(PST, 'transient_step_s', lambda *_: (1e-11, 1e-11))
    monkeypatch.setattr(PST, 'path_stages', lambda *_: [])
    arm = {'simulator': 'ngspice', 'header': {}, 'image': 'native',
           'project': tmp_path, 'mounts': [], 'sta_rc': 0, 'libraries': [],
           'ocv_late_derate': 1.0,
           'prepared': [{'path': 1, 'parsed': sta, 'deck': deck, 'wps_fail': [], 'dcalc': {}}]}
    row, = PST.simulate_arm(arm, characterize=False)['paths']
    assert row['sim_rc'] == 0
    assert (PST.measure(deck, 'ngspice', sta, {}, Path(row['waveform']))
            if row.get('waveform') else PST.measure(deck, 'ngspice', sta, {}))['status'] == 'MEASURED'
    assert row['status'] == ('NOT_MEASURED' if stopped else 'MEASURED')


def test_incomplete_selected_path_prevents_a_pass():
    good = {'path': 1, 'startpoint': 'a', 'endpoint': 'b', 'status': 'MEASURED',
            'verdict': 'CORRELATED', 'spice_ns': 1.0, 'sta_ns': 1.0,
            'error_pct': 0.0, 'tran_step_ns': .01}
    missing = {'path': 2, 'startpoint': 'c', 'endpoint': 'd',
               'status': 'NOT_MEASURED', 'reason': 'native transient aborted'}
    changed = {**good, 'spice_ns': 1.1, 'sta_ns': 1.1}
    paths = [good, missing]
    judgment = PST.judge({'paths': paths}, {'paths': [changed]})
    assert judgment['verdict'] == 'NOT_MEASURED'
    assert PST.step_verdict({'ngspice': judgment}, {'ngspice': paths})['verdict'] == 'NOT_MEASURED'


def test_incomplete_selected_arm_is_not_hidden_by_another_correlated_arm():
    judgments = {'ngspice': {'verdict': 'CORRELATED'},
                 'xyce': {'verdict': 'NOT_MEASURED', 'incomplete': True}}
    assert PST.step_verdict(judgments, {})['verdict'] == 'NOT_MEASURED'


@pytest.mark.parametrize('reference_status', ['NOT_MEASURED', 'MEASURED', None])
def test_failed_selected_native_reference_prevents_path_pass(tmp_path, monkeypatch, reference_status):
    from test_step76_sta_derate import arm_fixture

    arm, _, _ = arm_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(PST, '_simulate', lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout='', stderr='', _vibeic_transient_complete=True))
    monkeypatch.setattr(PST, 'path_stages', lambda *_: [{'inst': 'u0', 'toggle_pin': 'A', 'out_pin': 'Z', 'sta_delay_ns': .84}])
    monkeypatch.setattr(PST._scc, 'measure_pdk_characterisation', lambda *a, **kw: {
        'complete': False, 'references': ([{'status': reference_status,
                                           'reason': 'native reference did not establish its requested basis'}]
                                          if reference_status else [])})
    monkeypatch.setattr(PST._scc, 'native_path_comparison', lambda *_: {'verdict': 'CORRELATED'})
    row, = PST.simulate_arm(arm)['paths']
    assert row['status'] == 'NOT_MEASURED'
    assert PST.judge({'paths': [row]}, {'paths': []})['verdict'] == 'NOT_MEASURED'


@pytest.mark.parametrize('simulator,table,expected', [
    ('ngspice', 'time v(in)\n0 0\n1.00000000e-08 1\n', True),
    ('ngspice', 'time v(in)\n0 0\n9.99999990e-09 1\n', False),
    ('ngspice', 'time v(in)\n0 0\nnot-a-time 1\n', False),
    ('ngspice', 'time v(in)\n0 0\n', False),
    ('ngspice', 'time v(in)\n0 0\n1.00000000e-08\n', False),
    ('xyce', 'Index TIME V(in)\n0 0 0\n1 1.00000000e-08 1\nEnd of Xyce(TM) Simulation\n', True),
    ('xyce', 'TIME,V(in)\n0,0\n5.00000000e-09,1\n', False),
    ('xyce', 'Index TIME V(in)\n0 0 0\nEnd of Xyce(TM) Simulation\n1 1.00000000e-08 1\n', False),
])
def test_transient_completion_uses_original_stop_and_native_time_column(tmp_path, simulator, table, expected):
    deck = tmp_path / 'path.sp'
    wave = tmp_path / 'wave'
    deck.write_text('.tran 10p 10n\n.end\n')
    wave.write_text(table)
    assert PST._waveform_reached_stop(deck, wave, simulator) is expected


@pytest.mark.parametrize('simulator', ['ngspice', 'xyce'])
def test_old_waveform_cannot_prove_new_run_completed(tmp_path, monkeypatch, simulator):
    deck = tmp_path / 'path.sp'
    wave = deck.with_suffix('.wave') if simulator == 'ngspice' else tmp_path / 'output.csv'
    wave.write_text('time v(in)\n0 0\n1.00000000e-08 1\n')
    deck.write_text('.tran 10p 10n\n.print tran ' +
                    ('v(in)' if simulator == 'ngspice' else f'format=csv file={wave} v(in)') + '\n.end\n')
    monkeypatch.setattr(PST, '_docker', lambda *a: SimpleNamespace(returncode=0, stdout='', stderr=''))
    run = PST._simulate(deck, simulator, 'fixture', tmp_path, [], 1e-11)
    assert not run._vibeic_transient_complete
    assert wave.read_text() == 'time v(in)\n0 0\n1.00000000e-08 1\n'


def test_relative_xyce_output_is_scoped_to_the_deck_directory(tmp_path, monkeypatch):
    deck_dir = tmp_path / 'deck'
    deck_dir.mkdir()
    deck = deck_dir / 'path.sp'
    deck.write_text('.tran 10p 10n\n.print tran format=csv file=output.csv v(in)\n.end\n')
    (deck_dir / 'output.csv').write_text('TIME,V(in)\n0,0\n1e-8,1\n')
    other = tmp_path / 'output.csv'
    other.write_text('unrelated file')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(PST, '_docker', lambda *a: SimpleNamespace(returncode=0, stdout='', stderr=''))
    run = PST._simulate(deck, 'xyce', 'fixture', tmp_path, [], 1e-11)
    assert not run._vibeic_transient_complete
    assert other.read_text() == 'unrelated file'


def test_native_xyce_complete_csv_reaches_requested_stop(tmp_path, monkeypatch):
    import shutil
    import subprocess

    if not shutil.which('Xyce'):
        pytest.skip('Native Xyce is required')
    deck = tmp_path / 'path.sp'
    wave = tmp_path / 'output.csv'
    deck.write_text('Native Xyce transient\nV1 in 0 PULSE(0 1 1n 100p 100p 2n 5n)\n'
                    'R1 in 0 1k\n.tran 10p 10n\n'
                    f'.print tran format=csv file={wave} v(in)\n.end\n')
    monkeypatch.setattr(PST, '_docker', lambda _i, _p, _m, argv, cwd:
                        subprocess.run(argv, cwd=cwd, capture_output=True, text=True))
    result = PST._simulate(deck, 'xyce', 'native', tmp_path, [], 1e-11)
    assert result.returncode == 0
    assert result._vibeic_transient_complete


def test_missing_completion_evidence_is_not_measured(tmp_path, monkeypatch):
    deck, _, sta = fixture(tmp_path)
    sta.update(startpoint='launch', endpoint='capture', path_delay_ns=2.0)
    monkeypatch.setattr(PST, '_simulate', lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout='native run ended', stderr=''))
    monkeypatch.setattr(PST, 'transient_step_s', lambda *_: (1e-12, 1e-12))
    monkeypatch.setattr(PST, 'path_stages', lambda *_: [])
    arm = {'simulator': 'ngspice', 'header': {}, 'image': 'fixture',
           'project': tmp_path, 'mounts': [], 'sta_rc': 0, 'libraries': [],
           'ocv_late_derate': 1.0,
           'prepared': [{'path': 1, 'parsed': sta, 'deck': deck, 'wps_fail': [], 'dcalc': {}}]}
    row, = PST.simulate_arm(arm, characterize=False)['paths']
    assert row['status'] == 'NOT_MEASURED'


@pytest.mark.parametrize('stopped', [False, True])
def test_native_reference_requires_transient_to_reach_stop(tmp_path, monkeypatch, stopped):
    import shutil
    import subprocess
    from test_step76_quoted_liberty import FIXTURE, stage

    if not shutil.which('ngspice'):
        pytest.skip('Native ngspice is required')
    actual, _ = stage()
    source = {'library': native_library(FIXTURE.read_text()), 'path': str(FIXTURE)}
    request = {**actual, 'identity': {}, 'grid_input_slew_ns': actual['input_slew_ns'],
               'grid_output_load_pf': actual['sta_load_pf'],
               'liberty_grid_delay_ns': actual['sta_delay_ns']}
    arm = {'clock_periods_ns': [25.9], 'cells': {'path': str(tmp_path / 'cells.spice')},
           'models': {'path': str(tmp_path / 'models_ngspice.sp')}, 'power': 'VPWR',
           'ground': 'VGND', 'simulator': 'ngspice', 'image': 'native',
           'project': tmp_path, 'mounts': []}
    def native(_image, _project, _mounts, argv, cwd):
        if argv[0] == 'sta':
            (cwd / 'reference.rpt').write_text('reference fixture')
            (cwd / 'reference.sp_1.sp').write_text(
                'Native reference\nVin in 0 PULSE(0 1 1n 100p 100p 2n 10n)\n'
                'R1 in out 1000\nC1 out 0 100f\n.tran 10p 10n\n.print tran v(in) v(out)\n'
                + ('.control\nstop when time > 5e-9\n.endc\n' if stopped else '') + '.end\n')
            (cwd / 'reference.measure.sp_1.sp').write_text(
                '.measure tran stage1_in_delay_out\n'
                '+trig v(in) val=0.5 RISE=last\n+targ v(out) val=0.5 RISE=last\n')
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    monkeypatch.setattr(PST, '_docker', native)
    monkeypatch.setattr(PST, 'parse_path_report', lambda *_: {
        'rows': [{'inst': 'u_ref', 'pin': 'in', 'tr': '^'},
                 {'inst': 'u_ref', 'pin': 'out', 'tr': '^'}], 'endpoint_transition': 'rise'})
    monkeypatch.setattr(PST, 'path_stages', lambda *_: [actual])
    monkeypatch.setattr(PST, 'transient_step_s', lambda *_: (1e-11, 1e-11))
    result = PST._native_grid_reference(arm, tmp_path / 'reference', source, request)
    assert result['status'] == ('NOT_MEASURED' if stopped else 'MEASURED')
    assert result['executions'][-1]['rc'] == 0

@pytest.mark.parametrize('output_path', ['absolute', 'parent', 'symlink'])
def test_xyce_never_deletes_a_deck_selected_external_file(tmp_path, monkeypatch, output_path):
    deck_dir = tmp_path / 'deck'
    deck_dir.mkdir()
    outside = tmp_path / 'sentinel.csv'
    outside.write_text('unrelated sentinel')
    if output_path == 'absolute':
        selected = str(outside)
    elif output_path == 'parent':
        selected = '../sentinel.csv'
    else:
        (deck_dir / 'alias.csv').symlink_to(outside)
        selected = 'alias.csv'
    deck = deck_dir / 'path.sp'
    deck.write_text(f'.tran 10p 10n\n.print tran format=csv file={selected} v(in)\n.end\n')
    monkeypatch.setattr(PST, '_docker', lambda *a: SimpleNamespace(returncode=127, stdout='', stderr='unavailable'))
    run = PST._simulate(deck, 'xyce', 'fixture', tmp_path, [], 1e-11)
    assert outside.read_text() == 'unrelated sentinel'
    assert not run._vibeic_transient_complete
    assert run._vibeic_wave_path.parent.parent == deck_dir


@pytest.mark.parametrize('form', ['csv', 'prn'])
def test_native_xyce_unique_output_preserves_format(tmp_path, monkeypatch, form):
    import shutil
    import subprocess
    if not shutil.which('Xyce'):
        pytest.skip('Native Xyce is required')
    deck = tmp_path / 'path_1.sp_1.sp'
    output = 'format=csv file=original.csv' if form == 'csv' else ''
    deck.write_text('Native Xyce transient\nV1 in 0 PULSE(0 1 1n 100p 100p 2n 5n)\n'
                    'R1 in out 1k\nC1 out 0 100f\n.tran 10p 10n\n'
                    f'.print tran {output} v(in) v(out)\n.end\n')
    (tmp_path / 'path_1.measure.sp_1.sp').write_text(
        '.measure tran stage1_in_delay_out\n+trig v(in) val=0.5 RISE=last\n'
        '+targ v(out) val=0.5 RISE=last\n')
    monkeypatch.setattr(PST, '_docker', lambda _i, _p, _m, argv, cwd:
                        subprocess.run(argv, cwd=cwd, capture_output=True, text=True))
    result = PST._simulate(deck, 'xyce', 'native', tmp_path, [], 1e-11)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result._vibeic_transient_complete
    assert result._vibeic_wave_path.is_file()
    assert bool(',' in result._vibeic_wave_path.read_text().splitlines()[0]) == (form == 'csv')
    sta = {'start_row': {'pin': 'in', 'tr': '^'}, 'rows': [{'pin': 'out', 'tr': '^'}],
           'endpoint_transition': 'rise'}
    assert PST.measure(deck, 'xyce', sta, {}, result._vibeic_wave_path)['status'] == 'MEASURED'

@pytest.mark.parametrize('kind', ['absolute', 'parent', 'symlink', 'continuation'])
def test_native_xyce_confines_every_print_output(tmp_path, monkeypatch, kind):
    import shutil
    import subprocess
    if not shutil.which('Xyce'):
        pytest.skip('Native Xyce is required')
    deck_dir = tmp_path / 'deck'
    deck_dir.mkdir()
    outside = tmp_path / 'sentinel.csv'
    outside.write_text('unrelated outside sentinel\n')
    if kind == 'absolute':
        target = str(outside)
    elif kind == 'symlink':
        (deck_dir / 'alias.csv').symlink_to(outside)
        target = 'alias.csv'
    else:
        target = '../sentinel.csv'
    option = f'\n+ file={target} v(in)' if kind == 'continuation' else f' file={target} v(in)'
    deck = deck_dir / 'path.sp'
    deck.write_text('Native Xyce multiple print outputs\n'
                    'V1 in 0 PULSE(0 1 1n 100p 100p 2n 5n)\nR1 in 0 1k\n'
                    '.tran 10p 10n\n.print tran format=csv file=normal.csv v(in)\n'
                    f'.print tran format=csv{option}\n.end\n')
    monkeypatch.setattr(PST, '_docker', lambda _i, _p, _m, argv, cwd:
                        subprocess.run(argv, cwd=cwd, capture_output=True, text=True))
    result = PST._simulate(deck, 'xyce', 'native', tmp_path, [], 1e-11)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result._vibeic_transient_complete
    assert outside.read_text() == 'unrelated outside sentinel\n'
    files = sorted(result._vibeic_wave_path.parent.glob('wave-*.csv'))
    assert len(files) == 2 and result._vibeic_wave_path == files[0]
    assert all(f.stat().st_size > 0 for f in files)

@pytest.mark.parametrize('nested', [False, True])
def test_native_xyce_confines_prints_in_included_netlists(tmp_path, monkeypatch, nested):
    import shutil
    import subprocess
    if not shutil.which('Xyce'):
        pytest.skip('Native Xyce is required')
    deck_dir = tmp_path / 'deck'
    deck_dir.mkdir()
    outside = tmp_path / 'sentinel.csv'
    outside.write_text('unrelated outside sentinel\n')
    (deck_dir / 'inner.inc').write_text(f'.print tran format=csv file={outside} v(in)\n')
    include = 'inner.inc'
    if nested:
        (deck_dir / 'outer.inc').write_text('.include "inner.inc"\n')
        include = 'outer.inc'
    deck = deck_dir / 'path.sp'
    deck.write_text('Native Xyce nested outputs\n'
                    f'.include "{include}"\n'
                    'V1 in 0 PULSE(0 1 1n 100p 100p 2n 5n)\nR1 in 0 1k\n'
                    '.tran 10p 10n\n.print tran format=csv file=normal.csv v(in)\n.end\n')
    monkeypatch.setattr(PST, '_docker', lambda _i, _p, _m, argv, cwd:
                        subprocess.run(argv, cwd=cwd, capture_output=True, text=True))
    result = PST._simulate(deck, 'xyce', 'native', tmp_path, [], 1e-11)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result._vibeic_transient_complete
    assert outside.read_text() == 'unrelated outside sentinel\n'
    assert len(list(result._vibeic_wave_path.parent.glob('wave-*.csv'))) == 2


def test_xyce_unreadable_include_is_not_executed(tmp_path, monkeypatch):
    deck = tmp_path / 'path.sp'
    deck.write_text('Xyce missing include\n.include "absent.inc"\n.tran 1p 10p\n.print tran v(in)\n.end\n')
    calls = []
    monkeypatch.setattr(PST, '_docker', lambda *a: calls.append(a))
    result = PST._simulate(deck, 'xyce', 'fixture', tmp_path, [], 1e-12)
    assert result.returncode != 0 and not result._vibeic_transient_complete and not calls
