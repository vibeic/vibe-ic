import json
from pathlib import Path

import pytest

from flow_thermal import region_map, temperature_checks, HOTTEST, DECLARATION, _power_map
from flow_engine import measure


def test_native_leaf_watts_are_preserved_once_and_edge_centroids_have_a_region():
    bins = region_map([('left', 0.03, 0, 0), ('right', 0.07, 1, 1)], [0, 0, 1, 1], divisions=2)
    assert sum(r['power_w'] for r in bins) == pytest.approx(0.1)
    assert [r['power_w'] for r in bins] == [0.03, 0, 0, 0.07]
    assert bins[-1]['x1_m'] == 1


def test_a_powered_instance_outside_the_native_die_is_not_silently_dropped():
    with pytest.raises(ValueError, match='outside'):
        region_map([('outside', 1, 1.01, 0)], [0, 0, 1, 1])


def test_no_package_declaration_adds_no_temperature_check_to_a_passing_design(tmp_path):
    assert temperature_checks(tmp_path, config={}, metrics={}) == []


@pytest.mark.parametrize('hottest,expected', [(25.1, 'PASS'), (225.6666666667, 'FAIL')])
def test_declared_max_and_used_hot_corner_catch_the_high_power_case(tmp_path, hottest, expected):
    model = tmp_path / DECLARATION
    model.parent.mkdir(parents=True)
    model.write_text('{}')
    record = tmp_path / 'steps/final_electrical_analysis/thermal/temperature.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'columns': [
        {'name': 'declared operating range', 'max_c': 125, 'source': {'file': 'input/docs/signoff_requirements.md'}},
        {'name': 'STA nom_tt', 'max_c': 25, 'source': {'file': 'tt.lib'}},
        {'name': 'STA nom_ss', 'max_c': 125, 'source': {'file': 'ss.lib'}},
        {'name': 'EM per-cut column', 'max_c': 125, 'source': {'file': 'em-native.json'}}]}))
    checks = temperature_checks(tmp_path, config={}, metrics={HOTTEST: hottest})
    assert len(checks) == (1 if expected == "PASS" else 3)
    results = measure(checks, {HOTTEST: hottest}, {}, {}, tmp_path)
    assert results[0]['status'] == expected
    assert all(r['status'] == 'NOT_MEASURED' for r in results[1:])


def test_failed_activity_producer_is_not_reused_as_a_temperature_measurement(tmp_path):
    row = tmp_path / 'steps/functional_activity_and_external_loads/result.json'
    row.parent.mkdir(parents=True)
    row.write_text(json.dumps({'status': 'FAIL', 'reports': []}))
    with pytest.raises(ValueError, match='did not complete'):
        _power_map(tmp_path, {}, {})
