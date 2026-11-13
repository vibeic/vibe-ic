"""A zero simulator exit does not establish a completed transient."""
from types import SimpleNamespace

import pytest

import _plugin_tree  # noqa: F401
import path_spice_tool as PST
from test_step76_native_thresholds import fixture


@pytest.mark.parametrize('transcript, expected', [
    ('doAnalyses: TRAN: Timestep too small\n\ntran simulation(s) aborted\n', 'NOT_MEASURED'),
    ('No. of Data Rows : 5712\nngspice-47 done\n', 'MEASURED'),
])
def test_native_abort_cannot_be_accepted_from_partial_waveform(tmp_path, monkeypatch, transcript, expected):
    deck, _, sta = fixture(tmp_path)
    sta.update(startpoint='launch', endpoint='capture', path_delay_ns=2.0)
    monkeypatch.setattr(PST, '_simulate', lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=transcript, stderr=''))
    monkeypatch.setattr(PST, 'transient_step_s', lambda *_: (1e-12, 1e-12))
    monkeypatch.setattr(PST, 'path_stages', lambda *_: [])
    arm = {'simulator': 'ngspice', 'header': {}, 'image': 'fixture',
           'project': tmp_path, 'mounts': [], 'sta_rc': 0, 'liberty_text': '',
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
    source = {'text': text, 'path': str(FIXTURE)}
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
        returncode=0, stdout='', stderr='tran simulation(s) aborted\n' if aborted else ''))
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
           'project': tmp_path, 'mounts': [], 'sta_rc': 0, 'liberty_text': '',
           'ocv_late_derate': 1.0,
           'prepared': [{'path': 1, 'parsed': sta, 'deck': deck,
                         'wps_fail': [], 'dcalc': {}}]}
    row, = PST.simulate_arm(arm, characterize=False)['paths']
    native_log = deck.with_suffix('.log').read_text()
    assert row['sim_rc'] == 0 and 'tran simulation(s) aborted' in native_log
    assert PST.measure(deck, 'ngspice', sta, {})['status'] == 'MEASURED'
    assert row['status'] == 'NOT_MEASURED' and 'aborted' in row['reason']
