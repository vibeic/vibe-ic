"""Native delay-card thresholds; synthetic waveforms give no IC acceptance."""
from itertools import product

import pytest

import _plugin_tree  # noqa: F401
import path_spice_tool as PST


def fixture(tmp_path, start_edge='rise', end_edge='rise', *, offset=False):
    deck = tmp_path / 'path_1.sp_1.sp'
    deck.write_text('v1 unrelated/VDDIO 0 3.300\n.tran 1e-13 5e-9\n.end\n')
    low_a, high_a, low_b, high_b = (.4, 1.4, .6, 2.0) if offset else (0, 1.2, 0, 1.8)
    a0, a1 = (low_a, high_a) if start_edge == 'rise' else (high_a, low_a)
    b0, b1 = (low_b, high_b) if end_edge == 'rise' else (high_b, low_b)
    values = [(0, a0, b0), (1, a0, b0), (2, a1, b0),
              (3, a1, b0), (4, a1, b1), (5, a1, b1)]
    deck.with_suffix('.wave').write_text('time v(u\\/launch/q) v(u\\/capture/d)\n'
        + ''.join(f'{t * 1e-9:.12g} {a} {b}\n' for t, a, b in values))
    threshold_a, threshold_b = (low_a + high_a) / 2, (low_b + high_b) / 2
    companion = tmp_path / 'path_1.measure.sp_1.sp'
    companion.write_text(
        '.measure tran stage8_u/launch/CLK_delay_u/launch/Q\n'
        '+trig v(u/launch/CLK) val=0.800 RISE=last\n'
        f'+targ v(u/launch/Q) val={threshold_a:.3f} {start_edge.upper()}=last\n'
        '.measure tran stage9_u/launch/Q_delay_side/A\n'
        f'+trig v(u/launch/Q) val={threshold_a:.3f} {start_edge.upper()}=last\n'
        f'+targ v(side/A) val={threshold_a:.3f} {start_edge.upper()}=last\n'
        '.measure tran stage53_last/Y_delay_u/capture/D\n'
        f'+trig v(last/Y) val={threshold_b:.3f} {end_edge.upper()}=last\n'
        f'+targ v(u/capture/D) val={threshold_b:.3f} {end_edge.upper()}=last\n'
        '.measure tran stage8_u/launch/Q_slew\n'
        f'+trig v(u/launch/Q) val=0.240 {start_edge.upper()}=last\n'
        f'+targ v(u/launch/Q) val=0.960 {start_edge.upper()}=last\n')
    sta = {'start_row': {'pin': 'u/launch/Q', 'tr': '^' if start_edge == 'rise' else 'v'},
           'rows': [{'pin': 'u/capture/D', 'tr': '^' if end_edge == 'rise' else 'v'}],
           'endpoint_transition': end_edge}
    return deck, companion, sta


@pytest.mark.parametrize('start_edge,end_edge', product(('rise', 'fall'), repeat=2))
@pytest.mark.parametrize('offset', [False, True])
def test_native_pin_thresholds_ignore_other_rails_and_global_header(tmp_path, start_edge, end_edge, offset):
    deck, _, sta = fixture(tmp_path, start_edge, end_edge, offset=offset)
    header = {f'{kind}_threshold_{edge}': 90 for kind in ('input', 'output') for edge in ('rise', 'fall')}
    measured = PST.measure(deck, 'ngspice', sta, header)
    assert measured['status'] == 'MEASURED'
    assert measured['spice_ns'] == pytest.approx(2)
    assert measured['edges'] == [start_edge, end_edge]
    assert 'vdd' not in measured


@pytest.mark.parametrize('damage', ['absent', 'wrong_pin', 'wrong_edge', 'conflicting', 'slew_only', 'nonfinite'])
def test_missing_or_ambiguous_native_delay_threshold_is_unmeasured(tmp_path, damage):
    deck, companion, sta = fixture(tmp_path)
    text = companion.read_text()
    if damage == 'absent':
        companion.unlink()
    elif damage == 'wrong_pin':
        companion.write_text(text.replace('v(u/capture/D)', 'v(u/capture/OTHER)'))
    elif damage == 'wrong_edge':
        companion.write_text(text.replace('val=0.900 RISE', 'val=0.900 FALL'))
    elif damage == 'conflicting':
        companion.write_text(text + '.measure tran stage54_other/A_delay_u/capture/D\n'
            '+trig v(other/A) val=0.900 RISE=last\n+targ v(u/capture/D) val=1.000 RISE=last\n')
    elif damage == 'slew_only':
        companion.write_text(text.replace('_delay_', '_slew_'))
    else:
        companion.write_text(text.replace('val=0.900', 'val=nan'))
    measured = PST.measure(deck, 'ngspice', sta, {})
    assert measured['status'] == 'NOT_MEASURED'
    assert 'native' in measured['reason'].lower()


@pytest.mark.parametrize('launch,capture', [
    ('launch_delay_pad', 'capture'), ('launch', 'capture_delay_pad'),
    ('launch_delay_pad', 'capture_delay_pad'),
])
def test_native_card_identity_handles_delay_names_and_endpoint_slew(tmp_path, launch, capture):
    deck, companion, sta = fixture(tmp_path)
    for path in (companion, deck.with_suffix('.wave')):
        text = path.read_text().replace('launch/', launch + '/')
        text = text.replace('capture/D', capture + '/D_slew').replace('capture/d', capture + '/d_slew')
        path.write_text(text)
    with companion.open('a') as output:
        output.write(f'.measure tran stage53_u/{capture}/D_slew_slew\n'
            f'+trig v(u/{capture}/D_slew) val=0.360 RISE=last\n'
            f'+targ v(u/{capture}/D_slew) val=1.440 RISE=last\n')
    sta['start_row']['pin'] = f'u/{launch}/Q'
    sta['rows'][-1]['pin'] = f'u/{capture}/D_slew'
    measured = PST.measure(deck, 'ngspice', sta, {})
    assert measured['status'] == 'MEASURED'
    assert measured['spice_ns'] == pytest.approx(2)
    assert measured['end_pin'].endswith('/D_slew')


def test_constant_launch_is_not_recovered_by_correct_thresholds(tmp_path):
    deck, _, sta = fixture(tmp_path)
    deck.with_suffix('.wave').write_text('time v(u/launch/q) v(u/capture/d)\n'
        '0 0 0\n1e-9 0 0\n2e-9 0 1.8\n3e-9 0 1.8\n')
    assert PST.measure(deck, 'ngspice', sta, {})['status'] == 'NOT_MEASURED'


def test_native_last_cards_do_not_change_waveform_event_selection(tmp_path):
    deck, _, sta = fixture(tmp_path)
    values = [(0, 0, 0), (1, 0, 0), (2, 1.2, 0), (3, 1.2, 0), (4, 1.2, 1.8),
              (5, 0, 0), (6, 1.2, 0), (8, 1.2, 0), (9, 1.2, 1.8)]
    deck.with_suffix('.wave').write_text('time v(u/launch/q) v(u/capture/d)\n'
        + ''.join(f'{t * 1e-9:.12g} {a} {b}\n' for t, a, b in values))
    assert PST.measure(deck, 'ngspice', sta, {})['spice_ns'] == pytest.approx(2)


def test_companion_export_uses_the_original_native_path_inputs(tmp_path):
    script = PST.arm_tcl({'liberties': [], 'sta_netlist': 'native.v', 'sdc': 'native.sdc'},
        tmp_path, 'unit', 'native.spef', ('unitlib', 'typ'), ['-rise_from launch/Q -fall_to capture/D'],
        tmp_path, 'cells.sp', 'models_ngspice.sp', 'VDD', 'VSS', 'ngspice')
    exports = [line for line in script.splitlines() if 'write_path_spice -path_args' in line]
    assert len(exports) == 2
    assert f'-spice_file {tmp_path}/path_1.sp ' in exports[0]
    assert '-simulator ngspice' in exports[0]
    assert f'-spice_file {tmp_path}/path_1.measure.sp ' in exports[1]
    assert '-simulator hspice' in exports[1]
    for line in exports:
        assert '-path_args {-rise_from launch/Q -fall_to capture/D}' in line
        assert '-lib_subckt_files {cells.sp} -model_file models_ngspice.sp -power VDD -ground VSS' in line


def test_failed_native_threshold_export_is_not_simulated(tmp_path, monkeypatch):
    deck, _, sta = fixture(tmp_path)
    def forbidden(*args, **kwargs):
        pytest.fail('A failed native threshold export must stay unmeasured.')
    monkeypatch.setattr(PST, '_simulate', forbidden)
    arm = {'simulator': 'ngspice', 'header': {}, 'sta_rc': 0,
           'prepared': [{'path': 1, 'parsed': sta, 'deck': deck,
                         'wps_fail': ['native companion export failed']}]}
    row, = PST.simulate_arm(arm)['paths']
    assert row['status'] == 'NOT_MEASURED'


def test_reusable_arm_does_not_keep_an_older_native_threshold_export(tmp_path, monkeypatch):
    from test_f22_spice_corr import _full_rc_arm
    prepare = _full_rc_arm(tmp_path, monkeypatch)
    companion = tmp_path / 'arm/path_1.measure.sp_1.sp'
    companion.parent.mkdir(parents=True)
    companion.write_text('previous invocation\n')
    prepare()
    assert not companion.exists()
