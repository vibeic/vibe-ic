import gzip
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from librelane.config import Config
from librelane.state import State
from librelane.steps import StepException

import dynamic_ir_vectored_emit as dynamic
import psm_activity_current as current
from psm_native_capacitance import _snapshot
from librelane_plugins.librelane_plugin_vibeic import ir_drop
from librelane_plugins.librelane_plugin_vibeic.native_capacitance import NativeCapacitance


def test_prior_activity_uses_the_first_usable_sdf_workload_at_the_corner(tmp_path):
    result = tmp_path / 'steps/candidate_gate_level_simulation/result.json'
    result.parent.mkdir(parents=True)
    rows = []
    for name, corner, status, verified, folder in [
        ('Verilator.GLS', 'nominal', 'PASS', True, 'compiled'),
        ('Icarus.GLS', 'slow', 'PASS', True, 'other'),
        ('Icarus.GLS', 'nominal', 'NOT_MEASURED', False, 'absent'),
        ('Icarus.GLS', 'nominal', 'PASS', True, 'first'),
        ('Icarus.GLS', 'nominal', 'PASS', True, 'second'),
    ]:
        rows.append({'name': name, 'corner': corner, 'status': 'PASS',
                     'activity': {'vcd': str(tmp_path / folder / 'clock.vcd.gz'),
                                  'status': status, 'scope_verified': verified}})
    result.write_text(json.dumps({'native_steps': rows}))
    assert current.previous_gls_activity(tmp_path, 'nominal') == tmp_path / 'first/activity.json'
    assert current.previous_gls_activity(None, 'nominal') is None


@pytest.mark.parametrize('indices,expected', [('[12:9]', {'payload[12]': '0', 'payload[11]': '1', 'payload[10]': '0', 'payload[9]': '1'}),
                                           ('[2:5]', {'payload[2]': '0', 'payload[3]': '1', 'payload[4]': '0', 'payload[5]': '1'})])
def test_observed_bias_keeps_native_vector_indices(tmp_path, indices, expected):
    vcd = tmp_path / 'activity.vcd'
    vcd.write_text(f'''$timescale 1ps $end
$scope module unit $end
$scope module dut $end
$var wire 4 ! payload {indices} $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
bx !
#10
b0101 !
#30
''')
    result = _snapshot(vcd, 'unit/dut', list(expected))
    assert (result['begin_tick'], result['end_tick']) == (10, 30)
    assert result['nodes'] == expected


def test_unknown_vector_bits_do_not_become_zero_biases(tmp_path):
    vcd = tmp_path / 'activity.vcd'
    vcd.write_text('''$timescale 1ps $end
$scope module unit $end
$scope module dut $end
$var wire 4 ! payload [3:0] $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
bx !
#10
''')
    with pytest.raises(StepException, match='no interval with known external input biases'):
        _snapshot(vcd, 'unit/dut', ['payload[1]'])


def test_automatic_native_capacitance_reaches_the_psm_command_and_result(tmp_path, monkeypatch, pg_case=False):
    activity_dir = tmp_path / 'gls'
    activity_dir.mkdir()
    waveform = activity_dir / 'clock.vcd.gz'
    with gzip.open(waveform, 'wb') as stream:
        stream.write(b'GLS waveform: the producer and window sampler are qualified separately.\n')
    activity = {'status': 'PASS', 'scope_verified': True, 'scope': 'unit/dut',
                'vcd': str(waveform)}
    (activity_dir / 'activity.json').write_text(json.dumps(activity))
    step_result = tmp_path / 'steps/candidate_gate_level_simulation/result.json'
    step_result.parent.mkdir(parents=True)
    step_result.write_text(json.dumps({'native_steps': [
        {'name': 'Icarus.GLS', 'corner': 'nominal', 'status': 'PASS', 'activity': activity}]}))
    native_report = Path(__file__).with_name('fixtures') / 'native-vectored-capacitance.rpt'
    (tmp_path / 'transient_ir.rpt').write_text(native_report.read_text())
    measured = Decimal('1.2442348131725498e-9')
    calls = []

    def capacitance_start(self, *, toolbox, step_dir, activity, period_ns, **kwargs):
        assert activity['scope'] == 'unit/dut'
        assert Path(activity['vcd']).read_bytes().startswith(b'GLS waveform:')
        assert period_ns == 24
        if pg_case:
            assert kwargs == {'pg_instances': ['pad'], 'prepare_only': True}
        calls.append('native capacitance')
        return SimpleNamespace(metrics={'vibeic__on_die_capacitance__total': measured})

    def power_windows(*args, **kwargs):
        if pg_case:
            assert list(kwargs['exclude_instances']) == ['pad']
        return '# Qualified native window producer\n', {'duration_s': '0.0000018072', 'windows': 7530}

    def native_psm(self, state_in, *, env, **kwargs):
        assert Decimal(env['VIBEIC_DECAP_CAP']) == measured
        assert self.config['VIBEIC_DECAP_CAP'] == measured
        assert Path(env['_VIBEIC_ACTIVITY_CURRENT_TCL']).read_text().startswith('# Qualified native')
        if pg_case:
            assert 'VDD' in env['_VIBEIC_NET_CURRENT_FILES']
            assert 'VSS' in env['_VIBEIC_NET_CURRENT_FILES']
            assert 'file copy -force' in Path(env['_VIBEIC_ACTIVITY_CURRENT_TCL']).read_text()
            assert 'pg-mean' in env['_VIBEIC_NET_MEAN_POWER']
        calls.append('native PSM')
        return {}, {}

    if pg_case:
        import psm_pg_current as pg
        import psm_native_capacitance as cap
        monkeypatch.setattr(cap, 'measure', lambda *args: {'total_capacitance_f': measured})
        monkeypatch.setattr(current, 'pg_current_cells', lambda *args: {'pad': {'library': 'selected.lib', 'master': 'PAD', 'connected': {}}})
        monkeypatch.setattr(pg, 'replay_inputs', lambda *args, **kwargs: calls.append('activity coverage'))
        def characterize(*args):
            calls.append('native supply currents')
            return {net: {'current': str(tmp_path / ('pg-current-' + net)), 'mean': str(tmp_path / ('pg-mean-' + net))} for net in ['VDD','VSS']}
        monkeypatch.setattr(pg, 'characterize_currents', characterize)
    monkeypatch.setattr(NativeCapacitance, 'start', capacitance_start)
    monkeypatch.setattr(NativeCapacitance, '__init__', lambda self, config, state: None)
    monkeypatch.setattr(current, 'window_power_tcl', power_windows)
    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native_psm)
    monkeypatch.setattr(dynamic, 'derive_period_ns', lambda path: (24, 'sdc_create_clock'))
    step = object.__new__(ir_drop.TransientIR)
    step.config = Config({'LIB': {}, 'VDD_NETS': ['VDD'], 'GND_NETS': ['VSS'],
                          'DESIGN_DIR': str(tmp_path), 'DEFAULT_CORNER': 'nominal'})
    step.step_dir = str(tmp_path)
    step.toolbox = SimpleNamespace(filter_views=lambda *args: ['selected.lib'],
                                   get_lib_voltage=lambda *args: Decimal('5'))
    step.extract_env = lambda kwargs: (kwargs, {})
    state = State.load({'spef': {'nominal': str(tmp_path / 'selected.spef')}}, validate_path=False)
    _, metrics = step.run(state)
    result = json.loads((tmp_path / 'transient_ir.json').read_text(), parse_float=Decimal)
    assert calls == (['native capacitance', 'activity coverage', 'native supply currents', 'native PSM'] if pg_case else ['native capacitance', 'native PSM'])
    assert result['period_ns'] == Decimal('1807.2')
    assert result['decap_evidence']['requested_decap_f'] == measured
    assert result['worst_dynamic_drop_v'] == Decimal('0.0104')
    assert metrics['vibeic__ir_dynamic__scaled_static_bound'] == 0


def test_multi_pg_currents_reach_separate_grid_profiles_in_transient_consumer(tmp_path, monkeypatch):
    test_automatic_native_capacitance_reaches_the_psm_command_and_result(tmp_path, monkeypatch, pg_case=True)
