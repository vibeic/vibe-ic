import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import flow_thermal as thermal
import thermal_elmer as elmer
from flow_engine import measure


@pytest.fixture
def reader(tmp_path, monkeypatch):
    directory = tmp_path / 'steps/final_electrical_analysis/openroad_stapostpnr'
    directory.mkdir(parents=True)
    (directory / 'state_out.json').write_text('{"metrics": {}}')
    monkeypatch.setattr(thermal, '_power_map', lambda *args: {
        'total_power_w': .001, 'source': 'native-instance-power.json',
        'regions': [{'name': 'r', 'x0_m': 0, 'x1_m': .001,
                     'y0_m': 0, 'y1_m': .001, 'power_w': .001}]})
    return tmp_path, directory


def _columns(project, sta=125, em=125):
    model = project / thermal.DECLARATION
    model.parent.mkdir(parents=True, exist_ok=True)
    model.write_text('{}')
    path = project / 'steps/final_electrical_analysis/thermal/temperature.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'columns': [
        {'name': 'declared operating range', 'min_c': -40, 'max_c': 125, 'source': {'file': 'input/docs/signoff.md'}},
        {'name': 'STA tt', 'max_c': sta, 'source': {'file': 'tt.lib'}},
        {'name': 'EM per-cut column', 'max_c': em, 'source': {'file': 'em.json'}}]}))


def test_missing_native_leaves_cannot_become_a_complete_zero_watt_map(tmp_path):
    row = tmp_path / 'steps/functional_activity_and_external_loads/result.json'
    row.parent.mkdir(parents=True)
    powers = tmp_path / 'instance-power.json'
    powers.write_text('[]')
    row.write_text(json.dumps({'status': 'PASS', 'reports': [str(powers)],
                              'native_metrics': {'power__total__corner:nom_tt': .01123507787}}))
    from contextlib import contextmanager
    import _pad_ring
    @contextmanager
    def block(*args, **kwargs):
        yield SimpleNamespace(getDbUnitsPerMicron=lambda: 2000, getDieArea=lambda: SimpleNamespace(
            xMin=lambda: 0, yMin=lambda: 0, xMax=lambda: 6390000, yMax=lambda: 1982000))
    from unittest.mock import patch
    with patch.object(_pad_ring, 'def_block', block):
        odb = tmp_path / 'placed.odb'; odb.touch()
        with pytest.raises(ValueError, match='(?i)(total|missing|reconcil)'):
            thermal._power_map(tmp_path, {'odb': str(odb)}, {'DEFAULT_CORNER': 'nom_tt'})


def test_analysis_columns_are_coverage_facts_and_cannot_fail_the_die(tmp_path):
    hottest = 25.1192894397
    for sta, em, label in [(25, 125, 'STA'), (125, 25, 'EM')]:
        _columns(tmp_path, sta=sta, em=em)
        checks = thermal.temperature_checks(tmp_path, config={}, metrics={thermal.HOTTEST: hottest})
        rows = measure(checks, {thermal.HOTTEST: hottest}, {}, {}, tmp_path)
        assert not any(row['status'] == 'FAIL' for row in rows), rows
        assert any(row['status'] == 'NOT_MEASURED' and label in row.get('reason', '') for row in rows), rows


def test_malformed_package_is_unmeasured_instead_of_aborting_electrical_row(reader):
    project, directory = reader
    model = project / thermal.DECLARATION
    model.parent.mkdir(parents=True)
    model.write_text('{')
    result = thermal.report(directory, {}, project=project)
    assert thermal.HOTTEST not in result.get('metrics', {})
    assert 'NOT_MEASURED' in {item['status'] for item in result['observations']}
    assert 'json' in json.dumps(result).lower() or 'declaration' in json.dumps(result).lower()


def test_no_package_bad_optional_em_metadata_does_not_touch_electrical_result(reader):
    project, directory = reader
    bad = project / 'optional-em.json'; bad.write_text('{')
    record = project / 'steps/candidate_electromigration/result.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'reports': [str(bad)]}))
    result = thermal.report(directory, {}, project=project)
    assert result.get('metrics', {}) == {}
    assert result.get('native_steps', []) == []
    assert thermal.temperature_checks(project, config={}, metrics={}) == []


def test_solver_scalar_report_without_samples_has_a_named_refusal(tmp_path):
    path = tmp_path / 'temperature.dat.json'
    path.write_text(json.dumps({'names': ['max: temperature', 'min: temperature'], 'values': []}))
    with pytest.raises(ValueError, match='(?i)(sample|temperature)'):
        elmer._temperatures(path)


def test_solver_empty_sample_injection_returns_not_measured(tmp_path, monkeypatch):
    monkeypatch.setattr(elmer, '_top_boundary', lambda *args: None)
    class Commands:
        records = []
        def run(self, argv, cwd=None):
            log = tmp_path / ('command_' + str(len(self.records)) + '.log'); log.write_text('controlled dependency')
            self.records.append({'log': str(log)})
            if argv[0] == 'ElmerGrid':(tmp_path / 'thermal').mkdir()
            else:(tmp_path / 'temperature.dat.json').write_text(json.dumps({'names': ['max: temperature', 'min: temperature'], 'values': []}))
            return SimpleNamespace(returncode=0)
    result = elmer.solve(tmp_path, [{'name': 'r', 'x0_m': 0, 'x1_m': .001, 'y0_m': 0, 'y1_m': .001, 'power_w': .001}],
                         {'ambient_temperature_c': 25, 'die_thickness_m': .0001, 'die_thermal_conductivity_w_per_m_k': 150,
                          'package_top_to_ambient_resistance_k_per_w': 100, 'boundary_condition': elmer.BOUNDARY}, Commands())
    assert result['status'] == 'NOT_MEASURED'
    assert 'hottest_temperature_c' not in result
    assert 'sample' in result['detail'].lower() or 'temperature' in result['detail'].lower()
