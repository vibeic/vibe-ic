import gzip
import json

import pytest

pytest.importorskip('librelane')

import flow_ir_corners as ir


def row(pad, vdd, vss, scaled=0):
    return {'voltage': pad, 'metrics': {
        'vibeic__ir_dynamic__pad_supply_v': pad, 'vibeic__ir_dynamic__scaled_static_bound': scaled,
        'vibeic__ir_dynamic__drop__worst__net:VDD': vdd, 'vibeic__ir_dynamic__drop__worst__net:VSS': vss}}


def test_declared_minimum_at_the_slowest_library_voltage_is_below_it_with_its_floor():
    found = ir.droop_timing_coverage({'ss': row(4.5, 0.0104, 0.0101)}, 4.5, ['ss'], {'ss': 'declared'}, False)
    ss = found['ss']
    assert ss['state'] == 'NOT_MEASURED'
    assert ss['worst_instance_supply_v'] == pytest.approx(4.5 - 0.0205)
    assert ss['pad_floor_for_slow_corner_v'] == pytest.approx(4.5205)
    assert 'P2.1' in ss['reason'] and 'no voltage scaling' in ss['reason']


def test_a_declared_minimum_above_the_floor_is_covered_and_a_weaker_grid_flips_it():
    covered = ir.droop_timing_coverage({'ss': row(4.53, 0.0104, 0.0101)}, 4.5, ['ss'], {}, False)['ss']
    assert covered['state'] == 'COVERED'
    weak = ir.droop_timing_coverage({'ss': row(4.53, 0.025, 0.0101)}, 4.5, ['ss'], {}, False)['ss']
    assert weak['state'] == 'NOT_MEASURED'


def test_a_scaled_static_solve_gives_no_floor_but_still_says_the_pads_sit_at_the_library_voltage():
    ss = ir.droop_timing_coverage({'ss': row(4.5, 0.02, 0.02, scaled=1)}, 4.5, ['ss'], {}, False)['ss']
    assert ss['state'] == 'NOT_MEASURED' and 'pad_floor_for_slow_corner_v' not in ss
    assert 'outside every characterized library' in ss['reason']


def test_declared_supply_minimum_reads_the_signoff_input(tmp_path, monkeypatch):
    import signoff_inputs
    def resolved(record):
        return lambda project, route: {'inputs': {'operating_supply_voltage_range': record}}
    monkeypatch.setattr(signoff_inputs, 'resolve', resolved(
        {'status': 'STATED', 'value': [{'lo': 4.5, 'hi': 5.5, 'unit': 'V'}]}))
    assert ir.declared_supply_minimum(tmp_path) == (4.5, 'STATED')
    monkeypatch.setattr(signoff_inputs, 'resolve', resolved(
        {'status': 'STATED', 'value': [{'value': 5.0, 'unit': 'V'}, {'value': 4.5, 'unit': 'V'},
                                       {'value': 5.5, 'unit': 'V'}]}))
    assert ir.declared_supply_minimum(tmp_path) == (4.5, 'STATED')
    monkeypatch.setattr(signoff_inputs, 'resolve', resolved({'status': 'QUESTION', 'question': 'What supply?'}))
    value, reason = ir.declared_supply_minimum(tmp_path)
    assert value is None and 'not declared' in reason


def test_liberty_voltage_scaling_needs_a_non_zero_delay_factor(tmp_path):
    flat = tmp_path / 'flat.lib'
    flat.write_text('library (x) {\n  k_volt_cell_rise : 0.000000 ;\n}\n')
    scaled = tmp_path / 'scaled.lib.gz'
    with gzip.open(scaled, 'wt') as stream:
        stream.write('library (x) {\n  k_volt_cell_rise : -0.1 ;\n}\n')
    assert not ir.liberty_voltage_scaling(flat)
    assert ir.liberty_voltage_scaling(scaled)


def test_a_corner_without_a_trace_takes_its_floor_from_the_vectorless_bound():
    metrics = {'vibeic__ir_dynamic__pad_supply_v': 4.5, 'vibeic__ir_dynamic__scaled_static_bound': 0,
               'vibeic__ir_dynamic_bound__drop__worst__net:VDD': 0.09,
               'vibeic__ir_dynamic_bound__drop__worst__net:VSS': 0.095}
    ss = ir.droop_timing_coverage({'ss': {'voltage': 4.5, 'metrics': metrics}}, 4.5, ['ss'], {}, False)['ss']
    assert ss['state'] == 'NOT_MEASURED' and ss['droop_from'] == 'vectorless bound'
    assert ss['pad_floor_for_slow_corner_v'] == pytest.approx(4.685)
