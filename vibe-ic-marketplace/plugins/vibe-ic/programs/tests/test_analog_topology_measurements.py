import json
import math
from pathlib import Path

import pytest

import analog_topology_measurements as budgets
from flow_engine import measure, read_json


def project_at(tmp_path):
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L5_ADI_SPEC.json').write_text(json.dumps({'analog_blocks': [
        {'name': 'supply_unit', 'type': 'ldo', 'spec': {'specs': [
            {'name': 'Iout', 'min': 0.1, 'target': 0.5, 'max': 1, 'unit': 'mA'}]}},
        {'name': 'converter_unit', 'type': 'delta_sigma', 'spec': {'specs': [
            {'name': 'ENOB', 'min': 14, 'unit': 'bit'},
            {'name': 'span', 'target': 1000, 'unit': 'mV'},
            {'name': 'sample_rate', 'target': 1, 'unit': 'MHz'},
            {'name': 'OSR', 'target': 256}]}}
    ]}))
    return tmp_path


def power(value, executed=True):
    return {'kind': 'supply_current', 'document': {'block': 'supply_unit', 'spec': 'Iout'},
        'value': value, 'unit': 'A', 'native_executed': executed,
        'allocation': {'max': 0.000001}}


def noise(value, executed=True):
    ref = lambda spec: {'block': 'converter_unit', 'spec': spec}
    return {'kind': 'enob_noise', 'document': ref('ENOB'),
        'document_fields': {'full_scale': {**ref('span'), 'convention': 'peak_to_peak'},
            'sample_rate': ref('sample_rate'), 'osr': ref('OSR')},
        'value': value, 'unit': 'V rms', 'analysis': 'NOISE', 'band_hz': [0, 1953.125],
        'native_executed': executed}


def checks(project, rows):
    return budgets.compare(project, {'converter_unit': {'topology_measurements': rows}})


@pytest.mark.parametrize('value,status', [(0.00005, 'PASS'), (0.0009, 'PASS'), (0.0012, 'FAIL')])
def test_supply_usage_has_only_the_documented_upper_bound_not_a_load_floor_or_allocation(tmp_path, value, status):
    row = checks(project_at(tmp_path), [power(value)])[0]
    assert row['status'] == status
    assert row['limit'] == {'max': 1}
    assert row['value'] == pytest.approx(value * 1000)
    assert row['unit'] == 'mA'


def test_executed_native_value_is_required_and_gain_allocations_do_not_create_checks(tmp_path):
    rows = checks(project_at(tmp_path), [power(0.0002, False),
        {'kind': 'gain_allocation', 'document': {'block': 'converter_unit', 'spec': 'gain'}, 'value': 100}])
    assert rows[0]['status'] == 'NOT_MEASURED'
    assert rows[0]['value'] is None
    assert not any('gain' in row['metric'] for row in rows)


@pytest.mark.parametrize('value,status', [(10e-6, 'PASS'), (30e-6, 'FAIL'), (None, 'NOT_MEASURED')])
def test_standard_sinad_noise_bound_uses_named_document_fields_and_units(tmp_path, value, status):
    row = checks(project_at(tmp_path), [noise(value)])[0]
    assert row['status'] == status
    assert row['limit']['max'] == pytest.approx(1 / (2 * math.sqrt(2)) * 10 ** (-86.04 / 20))
    assert row['document'] == {'block': 'converter_unit', 'spec': 'ENOB'}
    assert row['unit'] == 'V rms'


@pytest.mark.parametrize('field', ['full_scale', 'sample_rate', 'osr'])
def test_missing_noise_document_input_has_no_assumed_replacement(tmp_path, field):
    native = noise(0)
    native['document_fields'].pop(field)
    row = checks(project_at(tmp_path), [native])[0]
    assert row['status'] == 'NOT_MEASURED'
    assert 'missing documented' in row['reason']


@pytest.mark.parametrize('change', [{'analysis': 'TRAN'}, {'band_hz': [1, 1953.125]}, {'unit': 'V'}])
def test_noise_requires_the_native_noise_analysis_and_documented_integration_band(tmp_path, change):
    row = checks(project_at(tmp_path), [{**noise(0), **change}])[0]
    assert row['status'] == 'NOT_MEASURED'


def test_native_log_is_value_authority_for_explicitly_retained_results(tmp_path):
    log = tmp_path / 'ngspice.log'
    log.write_text('OP_VECTORS_BEGIN\nv(core) = 1.2\nOP_VECTORS_END\nMEAS core_current= 0.0012\n')
    report = tmp_path / 'result.json'
    report.write_text(json.dumps({'rows': [{'execution': {'returncode': 0, 'outputs': [str(log)]},
        'measurements': {'core_current': 0}}]}))
    study = {**power(None), 'result': 'result.json', 'measurement': 'core_current'}
    rows, outputs, reused = budgets.measure(tmp_path, {'budget_studies': [study]}, tmp_path, None)
    assert rows[0]['value'] == 0.0012
    assert rows[0]['native_executed'] is True
    assert str(log) in outputs and reused


def test_public_topology_row_uses_source_limits_and_keeps_missing_noise_visible(tmp_path):
    project = project_at(tmp_path)
    table = read_json(Path(budgets.__file__).parent.parent / 'flow/steps.json')
    declared = next(row['checks'] for row in table['steps'] if row['name'] == 'analog_topology')
    rows = measure(declared, {'converter_unit': {'topology_measurements': [power(0.0012)]}},
                   {}, {'has_analog': True}, project)
    assert [row['status'] for row in rows] == ['FAIL', 'NOT_MEASURED']
    assert rows[0]['limit'] == {'max': 1}
    assert rows[1]['metric'] == 'converter_unit.ENOB.enob_noise'
