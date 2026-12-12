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


@pytest.mark.parametrize("shape, expected", [
    ("complete", ["PASS", "PASS"]),
    ("missing", ["PASS", "NOT_MEASURED"]),
    ("changed", ["PASS", "NOT_MEASURED"]),
    ("violation", ["FAIL", "NOT_MEASURED"]),
])
def test_topology_retained_study_must_cover_its_current_declared_points(tmp_path, shape, expected):
    project = project_at(tmp_path)
    points = [{"id": "low", "temperature_c": 10}, {"id": "high", "temperature_c": 90}]
    executed = points if shape == "complete" else points[:1]
    if shape == "changed":
        executed = [points[0], {**points[1], "temperature_c": 80}]
    rows = []
    for point in executed:
        log = project / (point["id"] + ".log")
        current = 0.0012 if shape == "violation" else 0.0005
        log.write_text("OP_VECTORS_BEGIN\nv(core) = 0.5\nOP_VECTORS_END\n"
                       f"MEAS core_current= {current}\n")
        rows.append({"point": point, "execution": {"returncode": 0, "outputs": [str(log)]}})
    report = project / "result.json"
    report.write_text(json.dumps({"rows": rows}))
    study = {**power(None), "points": points, "result": report.name, "measurement": "core_current"}
    native, _, _ = budgets.measure(project, {"budget_studies": [study]}, project, None)
    supply = [check for check in checks(project, native) if check["metric"].endswith(".supply_current")]
    assert [check["status"] for check in supply] == expected


def test_public_topology_row_uses_source_limits_and_keeps_missing_noise_visible(tmp_path):
    project = project_at(tmp_path)
    table = read_json(Path(budgets.__file__).parent.parent / 'flow/steps.json')
    declared = next(row['checks'] for row in table['steps'] if row['name'] == 'analog_topology')
    rows = measure(declared, {'converter_unit': {'topology_measurements': [power(0.0012)]}},
                   {}, {'has_analog': True}, project)
    assert [row['status'] for row in rows] == ['FAIL', 'NOT_MEASURED']
    assert rows[0]['limit'] == {'max': 1}
    assert rows[1]['metric'] == 'converter_unit.ENOB.enob_noise'


def test_full_scale_range_may_name_one_document_field(tmp_path):
    native = noise(10e-6)
    native['document_fields']['full_scale'] = {'block': 'converter_unit', 'spec': 'span', 'field': 'target', 'convention': 'peak_to_peak'}
    project = project_at(tmp_path)
    source = project / 'phase1/generated_docs/L5_ADI_SPEC.json'
    data = json.loads(source.read_text())
    data['analog_blocks'][1]['spec']['specs'][1].update(target=900, min=100, max=1100)
    source.write_text(json.dumps(data))
    row = checks(project, [native])[0]
    assert row['limit']['max'] == pytest.approx(0.9 / (2 * math.sqrt(2)) * 10 ** (-86.04 / 20))


@pytest.mark.parametrize('convention,noise_v,expected_limit', [
    ('peak_to_peak', 10e-6, 17.6382302056e-6),
    ('rms', 20e-6, 49.8884487460e-6),
])
def test_existing_documented_full_scale_binding_keeps_its_budget(tmp_path, convention, noise_v, expected_limit):
    project = project_at(tmp_path)
    native = noise(noise_v)
    native['document_fields']['full_scale']['convention'] = convention
    if convention == 'rms':
        source = project / 'phase1/generated_docs/L5_ADI_SPEC.json'
        data = json.loads(source.read_text())
        data['analog_blocks'][1]['spec']['specs'][1]['name'] = 'full_scale_rms_amplitude'
        source.write_text(json.dumps(data))
        native['document_fields']['full_scale'].update(field='target', spec='full_scale_rms_amplitude')
    row, = checks(project, [native])
    assert row['status'] == 'PASS'
    assert row['limit']['max'] == pytest.approx(expected_limit)


DECK = """.include unit.sp
.lib models.lib tt
v_rail rail 0 pwl(0n 0 100n 1.2 9000n 1.2)
v_tick tick 0 pulse(0 1.2 1000n 1n 1n 499n 1000n)
xdut rail 0 tick unit
.save v(rail)
.control
tran 5n 9000n
meas tran old avg v(rail) from=1n to=2n
.endc
.end
"""


def clocked_project(tmp_path, deck=DECK, *, clocked=True):
    directory = tmp_path / 'phase3/analog/unit'
    directory.mkdir(parents=True)
    (directory / 'unit.sp').write_text('.subckt unit rail gnd tick\nr1 rail gnd 1k\n.ends\n')
    (directory / 'tb_unit.sp').write_text(deck)
    topology = {'ports': ['rail', 'gnd', 'tick'], 'rails': {'vdd': 'rail'}}
    if clocked:
        topology['testbench'] = {'clock_port': 'tick'}
    (directory / 'topology.json').write_text(json.dumps(topology))
    (tmp_path / 'models.lib').write_text('.lib tt\n.endl\n')
    return tmp_path


def point(analysis, **binding):
    return {'id': 'p', 'block': 'unit', 'model_library': 'models.lib', 'mos_corner': 'ff', 'temperature_c': -40,
        'measurements': {'supply_current': {'analysis': analysis, 'expression': '-i(v_rail)', 'unit': 'A', **binding}}}


def run_recording(decks, log_text):
    def run(program, argv, *, cwd=None, outputs=None):
        Path(argv[2]).write_text(log_text)
        decks.append(Path(argv[3]).read_text())
        return {'returncode': 0, 'outputs': [str(p) for p in outputs]}
    return run


def test_clocked_supply_current_runs_the_delivered_transient_over_whole_clock_periods(tmp_path):
    project, decks = clocked_project(tmp_path), []
    window = {'statistic': 'AVG', 'from_s': 3e-6, 'to_s': 7e-6}
    study = {**power(None), 'measurement': 'supply_current', 'points': [
        {**point('TRAN', **window), 'stimulus': {'v_rail': 'pwl(0n 0 100n 1.3 9000n 1.3)'},
         'simulator_options': ['klu', 'method=gear']}]}
    rows, _, reused = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'out',
        run_recording(decks, 'supply_current       =  9.00000e-04 from=  3.00000e-06 to=  7.00000e-06\n'))
    assert rows[0]['value'] == 0.0009 and rows[0]['native_executed'] and not reused
    assert '\ntran 5n 6.99' in decks[0] and '.save i(v_rail)' in decks[0]
    assert 'pwl(0n 0 100n 1.3 9000n 1.3)' in decks[0] and 'pulse(0 1.2 1000n' in decks[0]
    assert '.options klu\n.options method=gear\n' in decks[0]
    assert 'meas tran old' not in decks[0] and '.temp -40' in decks[0].lower()
    assert checks(project_at(tmp_path / 'docs'), rows)[0]['status'] == 'PASS'


def test_transient_window_that_cuts_a_clock_period_is_refused(tmp_path):
    study = {**power(None), 'measurement': 'supply_current', 'points': [
        point('TRAN', statistic='AVG', from_s=3e-6, to_s=6.5e-6)]}
    with pytest.raises(ValueError, match='whole clock periods'):
        budgets.measure(clocked_project(tmp_path), {'budget_studies': [study]}, tmp_path / 'out', run_recording([], ''))


def test_static_operating_point_of_a_clocked_block_is_not_graded(tmp_path):
    project = clocked_project(tmp_path)
    study = {**power(None), 'measurement': 'supply_current', 'points': [point('OP')]}
    rows, _, _ = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'out', run_recording([],
        'OP_VECTORS_BEGIN\nv(rail) = 1.2\nOP_VECTORS_END\nMEAS supply_current= 0.0036\n'))
    assert rows[0]['value'] is None
    row = checks(project_at(tmp_path / 'docs'), rows)[0]
    assert row['status'] == 'NOT_MEASURED' and 'clocked operation' in row['reason']


def test_declared_clock_held_at_dc_is_still_not_a_clocked_operating_measurement(tmp_path):
    project = clocked_project(tmp_path, DECK.replace('pulse(0 1.2 1000n 1n 1n 499n 1000n)', '1.2'))
    study = {**power(None), 'measurement': 'supply_current', 'points': [point('OP')]}
    rows, _, _ = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'out', run_recording([],
        'OP_VECTORS_BEGIN\nv(rail) = 1.2\nOP_VECTORS_END\nMEAS supply_current= 0.0036\n'))
    assert rows[0]['value'] is None and 'clocked operation' in rows[0]['not_graded']


def test_pulsed_rail_does_not_invalidate_a_declared_static_point(tmp_path):
    deck = DECK.replace('pwl(0n 0 100n 1.2 9000n 1.2)', 'pulse(0 1.2 100n 1n 1n 400n 1u)')
    project = clocked_project(tmp_path, deck, clocked=False)
    study = {**power(None), 'measurement': 'supply_current', 'points': [
        {**point('OP'), 'supply_source': 'v_rail', 'supply_v': 1.2}]}
    rows, _, _ = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'out', run_recording([],
        'OP_VECTORS_BEGIN\nv(rail) = 1.2\nOP_VECTORS_END\nMEAS supply_current= 0.0005\n'))
    assert rows[0]['value'] == 0.0005 and not rows[0]['not_graded']


def test_measurement_window_uses_declared_clock_instead_of_a_periodic_data_input(tmp_path):
    deck = DECK.replace('v_tick tick', 'v_signal signal 0 pulse(0 1.2 1000n 1n 1n 999n 2000n)\nv_tick tick')
    deck = deck.replace('xdut rail 0 tick unit', 'xdut rail 0 tick signal unit')
    project, decks = clocked_project(tmp_path, deck), []
    directory = project / 'phase3/analog/unit'
    (directory / 'unit.sp').write_text('.subckt unit rail gnd tick signal\nr1 rail gnd 1k\n.ends\n')
    topology = json.loads((directory / 'topology.json').read_text())
    topology['ports'].append('signal')
    (directory / 'topology.json').write_text(json.dumps(topology))
    study = {**power(None), 'measurement': 'supply_current', 'points': [
        point('TRAN', statistic='AVG', from_s=3e-6, to_s=6e-6)]}
    rows, _, _ = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'out', run_recording(decks,
        'supply_current = 9e-4 from= 3e-6 to= 6e-6\n'))
    assert rows[0]['value'] == 0.0009 and rows[0]['native_executed']


@pytest.mark.parametrize('end_s,whole_periods', [(6e-6, False), (7e-6, True)])
def test_window_covers_clocks_of_every_bound_block_instance(tmp_path, end_s, whole_periods):
    deck = DECK.replace('xdut rail 0 tick unit',
        'v_second other_tick 0 pulse(0 1.2 1000n 1n 1n 999n 2000n)\n'
        'xdut rail 0 tick unit\nxsecond rail 0 other_tick unit')
    project = clocked_project(tmp_path, deck)
    study = {**power(None), 'measurement': 'supply_current', 'points': [
        point('TRAN', statistic='AVG', from_s=3e-6, to_s=end_s)]}
    run = run_recording([], f'supply_current = 9e-4 from= 3e-6 to= {end_s:.17g}\n')
    if not whole_periods:
        with pytest.raises(ValueError, match='whole clock periods'):
            budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'out', run)
    else:
        rows, _, _ = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'out', run)
        assert rows[0]['value'] == 0.0009


def test_unclocked_operating_point_outside_its_rails_is_not_graded(tmp_path):
    project = clocked_project(tmp_path, DECK.replace('pulse(0 1.2 1000n 1n 1n 499n 1000n)', '1.2'), clocked=False)
    study = {**power(None), 'measurement': 'supply_current', 'points': [
        {**point('OP'), 'supply_source': 'v_rail', 'supply_v': 1.2}]}
    log = 'OP_VECTORS_BEGIN\nv(rail) = 1.2\nv(xdut.inner) = %s\nOP_VECTORS_END\nMEAS supply_current= 0.0005\n'
    good, _, _ = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'a', run_recording([], log % 0.6))
    bad, _, _ = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'b', run_recording([], log % 2.6))
    assert good[0]['value'] == 0.0005 and bad[0]['value'] is None and 'rail-valid' in bad[0]['not_graded']


def test_aborted_transient_row_is_not_a_measurement(tmp_path):
    project = clocked_project(tmp_path)
    study = {**power(None), 'measurement': 'supply_current', 'points': [
        point('TRAN', statistic='AVG', from_s=3e-6, to_s=7e-6)]}
    rows, _, _ = budgets.measure(project, {'budget_studies': [study]}, tmp_path / 'out', run_recording([],
        'tran simulation(s) aborted\nsupply_current      =  0.00000e+00 from=  3.00000e-06 to=  3.14000e-08\n'))
    assert rows[0]['value'] is None
    row = checks(project_at(tmp_path / 'docs'), rows)[0]
    assert row['status'] == 'NOT_MEASURED' and 'did not complete' in row['reason']


@pytest.mark.parametrize('name,noise_v', [('span', 10e-6), ('full_scale_rms_amplitude', 20e-6)])
def test_unspecified_convention_is_not_invented(tmp_path, name, noise_v):
    project = project_at(tmp_path)
    source = next(project.rglob('L5*.json'))
    data = json.loads(source.read_text())
    for block in data['analog_blocks']:
        for item in block['spec']['specs']:
            if item.get('name') == 'span':
                item['name'] = name
    source.write_text(json.dumps(data))
    native = noise(noise_v)
    native['document_fields']['full_scale'].update(spec=name, field='target')
    native['document_fields']['full_scale'].pop('convention')
    row, = checks(project, [native])
    assert row['status'] == 'NOT_MEASURED'
    assert row['limit'] is None and row['value'] is None
