import gzip
import hashlib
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
from psm_native_capacitance import _snapshot, measure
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


@pytest.mark.parametrize("connection", ["unused", "connected", "terminal", "cdl", "unknown"])
def test_capacitance_bias_keeps_connected_inputs_and_full_port_list(tmp_path, connection):
    lib = tmp_path / "cells.lib"
    lib.write_text("library (cells) {\n nom_temperature : 25;\n nom_voltage : 1.5;\n}\n")
    (tmp_path / "ports.tsv").write_text("".join(f"d[{i}]\tINPUT\tSIGNAL\n" for i in range(3)))
    (tmp_path / "terminals.tsv").write_text(
        "u\tgate\tA\tSIGNAL\td[1]\nu\tgate\tB\tSIGNAL\td[2]\nu\tgate\tVP\tPOWER\tVDD\n"
        + ("v\tload\tA\tSIGNAL\td[0]\n" if connection in ("connected", "terminal") else ""))
    (tmp_path / "routed.cdl").write_text(
        ".SUBCKT top d[0] d[1] d[2] VDD\nXu d[1] d[2] VDD gate\n"
        + ("Xv d[0] load\n" if connection in ("connected", "cdl") else "") + ".ENDS top\n")
    vcd = tmp_path / "input.vcd"
    bits = "10x" if connection == "unknown" else "101"
    vcd.write_text("$timescale 1ps $end\n$scope module dut $end\n$var wire 3 ! d [2:0] $end\n"
                   f"$upscope $end\n$enddefinitions $end\n#0\nb{bits} !\n#10\n")

    class DeckReady(Exception):
        pass

    def inspect(cmd, *, log_to):
        deck = Path(cmd[-1]).read_text().splitlines()
        assert [s for s in deck if s.startswith("Vinput")] == ["Vinput1 d[1] 0 DC 0", "Vinput2 d[2] 0 DC 1.5"]
        assert "Xchip d[0] d[1] d[2] VDD top" in deck
        raise DeckReady

    config = {"VDD_PIN": "VP", "VDD_NETS": ["VDD"], "PDK_ROOT": tmp_path, "PDK": "test"}
    error = "no interval with known" if connection == "unknown" else r"no signal supply voltage for d\[0\]"
    with pytest.raises(DeckReady if connection == "unused" else StepException,
                       match=None if connection == "unused" else error):
        measure(tmp_path, config, {"vcd": vcd, "scope": "dut"}, 10, [], [lib], inspect)


@pytest.mark.parametrize("bit", ["1", "0"])
def test_routed_input_bias_survives_a_missing_signal_terminal(tmp_path, bit):
    lib = tmp_path / "cells.lib"
    lib.write_text("library (cells) {\n nom_temperature : 25;\n nom_voltage : 1.5;\n}\n")
    cell = tmp_path / "load.spice"
    cell.write_text(".SUBCKT load A VP VG\n.ENDS load\n")
    # The signal terminal alone is missing, so the cell enters a PG group.
    (tmp_path / "terminals.tsv").write_text("v\tload\tVP\tPOWER\tVDD\nv\tload\tVG\tGROUND\tVSS\n")
    (tmp_path / "ports.tsv").write_text("d[0]\tINPUT\tSIGNAL\n")
    (tmp_path / "routed.cdl").write_text(
        ".SUBCKT top d[0] VDD VSS\nXv\n+ \\d\\[0\\] VDD VSS load\n.ENDS top\n")
    vcd = tmp_path / "input.vcd"
    vcd.write_text("$timescale 1ps $end\n$scope module dut $end\n$var wire 2 ! d [1:0] $end\n"
                   f"$upscope $end\n$enddefinitions $end\n#0\nb0{bit} !\n#10\n")

    class DeckReady(Exception):
        pass

    def inspect(cmd, *, log_to):
        deck = Path(cmd[-1]).read_text().splitlines()
        assert "Vinput0 d[0] 0 DC 0" in deck
        assert "Xchip d[0] VDD VSS top" in deck
        raise DeckReady

    config = {"VDD_PIN": "VP", "VDD_NETS": ["VDD"], "PDK_ROOT": tmp_path, "PDK": "test"}
    with pytest.raises(StepException if bit == "1" else DeckReady,
                       match=r"no signal supply voltage for d\[0\]" if bit == "1" else None):
        measure(tmp_path, config, {"vcd": vcd, "scope": "dut"}, 10, [cell], [lib], inspect)


def test_automatic_native_capacitance_reaches_the_psm_command_and_result(tmp_path, monkeypatch, pg_case=False, windowed=True):
    activity_dir = tmp_path / 'gls'
    activity_dir.mkdir()
    waveform = activity_dir / 'clock.vcd.gz'
    with gzip.open(waveform, 'wb') as stream:
        stream.write(b'$comment GLS waveform: qualified producers $end\n$timescale 1ps $end\n$scope module unit $end\n$scope module dut $end\n$var wire 1 ! clk $end\n$upscope $end\n$upscope $end\n$enddefinitions $end\n#0\n0!\n#1807200\n1!\n')
    activity = {'status': 'PASS', 'scope_verified': True, 'scope': 'unit/dut',
                'vcd': str(waveform), 'simulation_end_s': '0.0000018072',
                'vcd_sha256': hashlib.sha256(gzip.decompress(waveform.read_bytes())).hexdigest()}
    (activity_dir / 'activity.json').write_text(json.dumps(activity))
    step_result = tmp_path / 'steps/candidate_gate_level_simulation/result.json'
    step_result.parent.mkdir(parents=True)
    step_result.write_text(json.dumps({'native_steps': [
        {'name': 'Icarus.GLS', 'corner': 'nominal', 'status': 'PASS', 'activity': activity}]}))
    native_report = Path(__file__).with_name('fixtures') / 'native-vectored-capacitance.rpt'
    (tmp_path / 'transient_ir.rpt').write_text(('=== VIBEIC_TRANSIENT_WINDOW 0 1807.2\n' if windowed else '')+
        native_report.read_text()+('\n=== VIBEIC_TRANSIENT_WINDOW_DONE 0\n' if windowed else ''))
    measured = Decimal('1.2442348131725498e-9')
    calls = []

    def capacitance_start(self, *, toolbox, step_dir, activity, period_ns, **kwargs):
        assert activity['scope'] == 'unit/dut'
        assert Path(activity['vcd']).read_bytes().startswith(b'$comment GLS waveform:')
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
        if windowed:
            settings=Path(env['_VIBEIC_ACTIVITY_WINDOW_SETTINGS']).read_text()
            producer=tmp_path/'window-0/activity-current.tcl'
            assert str(producer) in settings
        else:
            assert '_VIBEIC_ACTIVITY_WINDOW_SETTINGS' not in env
            producer=tmp_path/'activity-current.tcl'
            assert env['_VIBEIC_ACTIVITY_CURRENT_TCL']==str(producer)
            (tmp_path/'instance-current.txt').write_text('cell 0 1e-6 0.002\ncell 1e-6 1.8072e-6 0.004\n')
        assert producer.read_text().startswith('# Qualified native')
        if pg_case:
            assert 'VDD' in settings
            assert 'VSS' in settings
            assert 'file copy -force' in producer.read_text()
            assert 'pg-mean' in settings
        calls.append('native PSM')
        return {}, {'design_powergrid__drop__worst_dynamic__net:VDD': .0145,
                    'design_powergrid__drop__worst_dynamic__net:VDD__window:0': .0145}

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
    def ranking_start(self, *, step_dir, **kwargs):
        calls.append('native rank')
        (Path(step_dir)/'selected.tsv').write_text('0\t1\n37\t38\n75\t76\n')
        (Path(step_dir)/'probes.tsv').write_text('begin_tick\tend_tick\ttotal_w\n0\t24000\t0.001\n'
            '888000\t912000\t0.001\n1800000\t1807200\t0.001\n# complete 3\n')
        (Path(step_dir)/'full-mean-power.tcl').write_text('# native full-trace means\n')
    # This capacitance/consumer fixture solves the full trace. Window-selection
    # policy is exercised separately; use enough context to cover this fixture.
    import psm_window_select
    original_rank_inputs = psm_window_select.rank_inputs
    monkeypatch.setattr(psm_window_select, 'rank_inputs',
        lambda *args, **kwargs: original_rank_inputs(*args, **{**kwargs, 'context_periods': 100}))
    monkeypatch.setattr(ir_drop.WindowPowerRank, '__init__', lambda self,*args: None)
    monkeypatch.setattr(ir_drop.WindowPowerRank, 'start', ranking_start)
    monkeypatch.setattr(NativeCapacitance, 'start', capacitance_start)
    monkeypatch.setattr(NativeCapacitance, '__init__', lambda self, config, state: None)
    monkeypatch.setattr(current, 'window_power_tcl', power_windows)
    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native_psm)
    monkeypatch.setattr(dynamic, 'derive_period_ns', lambda path: (24, 'sdc_create_clock'))
    step = object.__new__(ir_drop.WindowedTransientIR if windowed else ir_drop.TransientIR)
    step.config = Config({'LIB': {}, 'VDD_NETS': ['VDD'], 'GND_NETS': ['VSS'],
                          'DESIGN_DIR': str(tmp_path), 'DEFAULT_CORNER': 'nominal'})
    step.step_dir = str(tmp_path)
    step.toolbox = SimpleNamespace(filter_views=lambda *args: ['selected.lib'],
                                   get_lib_voltage=lambda *args: Decimal('5'))
    step.extract_env = lambda kwargs: (kwargs, {})
    state = State.load({'spef': {'nominal': str(tmp_path / 'selected.spef')}}, validate_path=False)
    _, metrics = step.run(state)
    assert metrics['design_powergrid__drop__worst_dynamic__net:VDD__window:0'] == .0145
    assert ('design_powergrid__drop__worst_dynamic__net:VDD' in metrics) is not windowed
    result = json.loads((tmp_path / 'transient_ir.json').read_text(), parse_float=Decimal)
    if windowed:
        assert result['verdict'] == 'OBSERVED'
        assert 'worst_dynamic_drop_v' not in result
        assert not any(k.startswith('vibeic__ir_dynamic__drop__') for k in metrics)
        result = result['selected_observation']
    expected=(['native capacitance', 'activity coverage', 'native rank', 'native supply currents', 'native PSM'] if pg_case else ['native capacitance', 'native rank', 'native PSM'])
    if not windowed:expected.remove('native rank')
    assert calls==expected
    assert result['period_ns'] == Decimal('1807.2')
    assert result['decap_evidence']['requested_decap_f'] == measured
    assert result['worst_dynamic_drop_v'] == Decimal('0.0104')
    assert metrics['vibeic__ir_dynamic__scaled_static_bound'] == 0


def test_multi_pg_currents_reach_separate_grid_profiles_in_transient_consumer(tmp_path, monkeypatch):
    test_automatic_native_capacitance_reaches_the_psm_command_and_result(tmp_path, monkeypatch, pg_case=True)


def test_full_profile_consumer_keeps_root_currents_and_both_scan_modes(tmp_path, monkeypatch):
    test_automatic_native_capacitance_reaches_the_psm_command_and_result(tmp_path, monkeypatch, windowed=False)
    from scan_mode_power import mode_power
    power=mode_power(tmp_path/'instance-current.txt',[(0,1e-6,'shift'),(1e-6,1.8072e-6,'capture')],5)
    assert power['shift']['average_w']==pytest.approx(0.01)
    assert power['capture']['average_w']==pytest.approx(0.02)
