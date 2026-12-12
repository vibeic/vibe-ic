"""Behavioral front-end controls using existing consumers and neutral circuits."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

import analog_native_front as front
from _analog_producer_fixture import block, make_project


@pytest.mark.parametrize("prefix", ["not ", "* ", "instruction: "])
def test_op_table_does_not_consume_prose(prefix):
    assert front._op_values("Node Voltage\nout 1.25\n") == {"out": 1.25}
    assert front._op_values(prefix + "Node Voltage\nout 1.25\n") == {}
    assert front._op_values("Node Voltage\n" + prefix + "out 1.25\n") == {}


def test_op_control_vectors_keep_voltages_and_branch_currents_separate():
    text = ('unrelated = 42\nOP_VECTORS_BEGIN\nv(out) = 1.2\n'
            'v(xdut.bias) = 0.6\ni(v_supply) = -0.0001\nOP_VECTORS_END\n'
            'bound_vout = 8\n')
    assert front._op_values(text) == {'out': 1.2, 'xdut.bias': 0.6, 'v_supply#branch': -0.0001}
    with pytest.raises(ValueError, match='nonfinite'):
        front._op_values('OP_VECTORS_BEGIN\nv(out) = nan\nOP_VECTORS_END\n')


def _put(project, relative, body):
    path = project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body if isinstance(body, str) else json.dumps(body))
    return path


def _record(project, path):
    return {'path': str(path.relative_to(project)),
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def _project(tmp_path):
    make_project(tmp_path, [block('cell_alpha', 'ldo',
        [{'name': 'Vout', 'target': 1.2, 'unit': 'V'}])])
    return tmp_path, {'name': 'cell_alpha', 'type': 'ldo'}


class Commands:
    def __init__(self, *, native='drain_current = 1.25e-4\n', native_rc=0,
                 gate_failure=None, mock_checks=False):
        self.calls = []
        self.native = native
        self.native_rc = native_rc
        self.gate_failure = gate_failure
        self.mock_checks = mock_checks

    def __call__(self, program, args, *, cwd=None, outputs=None):
        args = list(map(str, args))
        self.calls.append((program, args, cwd))
        if program == '@ngspice':
            log = Path(args[args.index('-o') + 1])
            log.write_text(self.native)
            return {'returncode': self.native_rc, 'stdout': '', 'stderr': '', 'log': str(log)}
        if program == self.gate_failure:
            return {'returncode': 1, 'stdout': 'FAIL: actual checker rejection', 'stderr': ''}
        if self.mock_checks:
            return {'returncode': 0, 'stdout': 'PASS', 'stderr': ''}
        completed = subprocess.run([sys.executable, str(front.HERE / program), *args],
                                   cwd=cwd, capture_output=True, text=True)
        return {'returncode': completed.returncode, 'stdout': completed.stdout,
                'stderr': completed.stderr}


def test_a01_real_producer_and_consumer_bind_current_input(tmp_path):
    project, declared = _project(tmp_path)
    commands = Commands()
    result = front.run_step('A01', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    spec = json.loads((project / 'phase3/analog/cell_alpha/spec.json').read_text())
    assert spec['specs'][0]['target'] == 1.2
    assert spec['_provenance']['fields_defaulted'] == []
    assert [p for p, _, _ in commands.calls] == [
        'analog_a1_spec_emit.py', 'analog_a1_spec_extract_check.py']


def test_a01_retained_invalid_spec_fails_real_consumer_without_overwrite(tmp_path):
    project, declared = _project(tmp_path)
    path = _put(project, 'phase3/analog/cell_alpha/spec.json', {'specs': []})
    before = path.read_bytes()
    result = front.run_step('A01', project, declared, {}, Commands())
    assert result['status'] == 'FAIL'
    assert 'A1_SPEC_NO_FIELDS' in result['detail']
    assert path.read_bytes() == before


def test_a01_changed_bound_source_refreshes_owned_spec(tmp_path):
    project, declared = _project(tmp_path)
    assert front.run_step('A01', project, declared, {}, Commands())['status'] == 'PASS'
    source = project / 'phase1/generated_docs/L5_ADI_SPEC.json'
    body = json.loads(source.read_text())
    body['analog_blocks'][0]['spec']['specs'][0]['target'] = 1.4
    source.write_text(json.dumps(body))
    result = front.run_step('A01', project, declared, {}, Commands())
    assert result['status'] == 'PASS', result
    spec = json.loads((project / 'phase3/analog/cell_alpha/spec.json').read_text())
    assert spec['specs'][0]['target'] == 1.4


def _smoke_project(tmp_path):
    project, declared = _project(tmp_path)
    model = _put(project, 'input/pdk/models/device_alpha.lib',
                 '.lib typical\n.model device_alpha nmos level=1\n.endl typical\n')
    _put(project, 'input/pdk/klayout/tech/drc/process_alpha.drc', '# foundry control\n')
    _put(project, 'input/pdk/netgen/process_alpha.tcl', '# foundry control\n')
    deck = _put(project, 'input/model_smokes/device_alpha.sp',
                '* real model device load\n.lib input/pdk/models/device_alpha.lib typical\n'
                'vdrain d 0 1.2\nvgate g 0 0\n'
                'mdevice d g 0 0 device_alpha w=1u l=1u\n'
                '.dc vgate 0 1.2 0.6\n.measure dc drain_current find i(vdrain) at=1.2\n.end\n')
    smoke = {'id': 'device_alpha_typical', 'device': 'device_alpha', 'corner': 'typical',
             'model': _record(project, model), 'deck': _record(project, deck),
             'required_measurements': ['drain_current']}
    return project, declared, smoke


def test_a02_native_model_consumer_needs_no_qualification_registry(tmp_path):
    project, declared, smoke = _smoke_project(tmp_path)
    commands = Commands()
    result = front.run_step('A02', project, declared,
                            {'config': {'blocks': {'cell_alpha': {'model_smokes': [smoke]}}}}, commands)
    assert result['status'] == 'PASS', result
    assert result['metrics'][0]['measurements'] == {'drain_current': 1.25e-4}
    assert any(program == '@ngspice' for program, _, _ in commands.calls)
    assert not (project / 'qualifications.json').exists()
    assert not (project / 'input/flow109/A02.json').exists()


def test_a02_missing_smoke_does_not_require_an_export_receipt(tmp_path):
    project, declared = _project(tmp_path)
    commands = Commands()
    result = front.run_step('A02', project, declared, {}, commands)
    assert result['status'] == 'NOT_MEASURED'
    assert result['detail'].startswith('A02_MODEL_SMOKE_DECKS_ABSENT:')
    assert commands.calls == []


@pytest.mark.parametrize('native,status', [
    ('Fatal error: unknown subckt device_alpha\ndrain_current = 1.25e-4\n', 'FAIL'),
    ('drain_current = nan\n', 'NOT_MEASURED'),
    ('drain_current = 1.25e-\n', 'NOT_MEASURED'),
    ('drain_current = 1.25.4\n', 'NOT_MEASURED'),
    ('drain_current =\n1.25\n', 'NOT_MEASURED'),
    ('drain_current = 1.25e-4 at=1.2\n', 'PASS'),
    ('normal simulator banner but no measured value\n', 'NOT_MEASURED'),
])
def test_a02_success_exit_cannot_hide_native_error_or_absent_measurement(tmp_path, native, status):
    project, declared, smoke = _smoke_project(tmp_path)
    result = front.run_step('A02', project, declared,
                            {'config': {'model_smokes': [smoke]}}, Commands(native=native))
    assert result['status'] == status, result
    assert result['detail'].startswith('A02_')


def test_a02_missing_deck_is_not_measured_and_runs_no_simulator(tmp_path):
    project, declared, smoke = _smoke_project(tmp_path)
    (project / smoke['deck']['path']).unlink()
    commands = Commands()
    result = front.run_step('A02', project, declared,
                            {'config': {'model_smokes': [smoke]}}, commands)
    assert result['status'] == 'NOT_MEASURED', result
    assert all(program != '@ngspice' for program, _, _ in commands.calls)


@pytest.mark.parametrize(('features', 'expected'), [
    ({'analog_testability': False, 'analog_trim': False}, 'NOT_APPLICABLE'),
    ({'analog_testability': True, 'analog_trim': False}, 'NOT_MEASURED'),
    ({}, 'NOT_MEASURED'),
])
def test_a03_explicit_applicability_is_not_a_presence_only_plan_pass(tmp_path, features, expected):
    project, declared = _project(tmp_path)
    commands = Commands()
    result = front.run_step('A03', project, declared, {'features': features}, commands)
    assert result['status'] == expected
    assert commands.calls == []


def test_a04_existing_real_topology_consumer_preserves_design(tmp_path):
    project, declared = _project(tmp_path)
    markdown = _put(project, 'phase3/analog/cell_alpha/topology.md',
                    '# Designer topology\n' +
                    'A pmos pass transistor uses an nmos differential pair and current mirror.\n' * 15)
    before = markdown.read_bytes()
    commands = Commands()
    result = front.run_step('A04', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    assert markdown.read_bytes() == before
    assert [program for program, _, _ in commands.calls] == ['analog_a2_topology_select_check.py']


OP_LOG = ('Circuit: neutral operating point\nNo. of Data Rows : 1\n'
          'Node Voltage\n---- -------\n'
          'out 1.200000e+00\nxdut.bias 6.000000e-01\n'
          'Source Current\n------ -------\nv_supply#branch -1.000000e-04\n')


def _op_project(tmp_path):
    project, declared = _project(tmp_path)
    _put(project, 'phase3/analog/cell_alpha/cell_alpha.sp',
         '* neutral delivered analog DUT\n.subckt cell_alpha supply out\n'
         'mdevice out supply 0 0 model_alpha w=1u l=1u\n.ends cell_alpha\n')
    testbench = _put(project, 'phase3/analog/cell_alpha/tb_cell_alpha.sp',
                     '* source stimulus\n.include cell_alpha.sp\n'
                     'v_supply supply 0 1.2\nxdut supply out cell_alpha\n'
                     '.options reltol=1e-4\n.save v(out)\n.control\n'
                     'tran 1n 1m\nmeas tran density avg v(out)\n.endc\n.end\n')
    return project, declared, testbench


def test_a05_op_keeps_delivered_circuit_and_does_not_run_transient_or_claim_accuracy(tmp_path):
    project, declared, testbench = _op_project(tmp_path)
    before = testbench.read_bytes()
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    assert result['metrics']['performance_acceptance'] == 'NOT_MEASURED'
    assert result['metrics']['operating_point']['out'] == 1.2
    assert testbench.read_bytes() == before
    native = [(args, cwd) for program, args, cwd in commands.calls if program == '@ngspice']
    assert len(native) == 1
    deck = Path(native[0][0][-1]).read_text()
    assert '.include cell_alpha.sp' in deck
    assert '.options reltol=1e-4' in deck
    assert '.op\n.end\n' in deck
    assert 'tran 1n' not in deck
    assert 'meas tran density' not in deck
    assert native[0][1] == testbench.parent
    checkers = [(program, args) for program, args, _ in commands.calls
                if program in ('analog_netlist_pdk_check.py', 'analog_netlist_connectivity_check.py',
                               'analog_netlist_include_order_check.py', 'analog_netlist_path_lint.py')]
    assert len(checkers) == 4
    assert all(args[args.index('--block') + 1] == declared['name'] for _, args in checkers)


@pytest.mark.parametrize('voltage,status', [(1.2, 'PASS'), (3.0, 'PASS')])
def test_a05_bound_op_emits_native_expression_retains_nodes_and_checks_rails(tmp_path, voltage, status):
    project, declared, testbench = _op_project(tmp_path)
    declared['spec'] = {'specs': [{'name': 'Vout', 'min': 1.1, 'max': 1.3,
        'measurement': {'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}}]}
    _put(project, 'phase3/analog/cell_alpha/netlist_provenance.json',
         {'testbench': {'conditions': ['supply = documented = 1.2 V']}})
    native = (f'OP_VECTORS_BEGIN\nv(out) = 1.2\nv(xdut.bias) = {voltage}\n'
              'i(v_supply) = -0.0001\nOP_VECTORS_END\nMEAS vout= 1.2\n')
    before = testbench.read_bytes()
    commands = Commands(native=native, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == status, result
    assert testbench.read_bytes() == before
    deck = next(Path(args[-1]).read_text() for program, args, _ in commands.calls if program == '@ngspice')
    assert 'let bound_vout = v(out)' in deck
    assert 'print all' in deck and 'tran 1n' not in deck
    if status == 'PASS':
        assert result['metrics']['op_measurements'] == {'vout': 1.2}
        assert result['metrics']['op_units'] == {'vout': 'V'}
        assert result['metrics']['operating_point']['xdut.bias'] == voltage
        assert result['metrics']['rail_bound_observations']['status'] == 'OBSERVED'
        assert bool(result['metrics']['rail_excursions']) == (voltage == 3.0)
    else:
        assert result['detail'] == 'A05_NATIVE_OP_RAIL_EXCURSION'


@pytest.mark.parametrize('load,bias_resistance,iq_status,power_pin', [
    (0.0005, '60k', 'PASS', 'vdd'), (0.00075, '60k', 'PASS', 'vdd'),
    (None, '60k', 'PASS', 'vdd'), (0.0005, '30k', 'FAIL', 'vdd'),
    (0.0005, '60k', 'PASS', 'vin'),
])
def test_a05_generated_methods_measure_native_current_after_actual_load(
        tmp_path, load, bias_resistance, iq_status, power_pin):
    from copy import deepcopy
    import shutil
    from analog_a2_topology_emit import LIBRARY, _rename_nets
    from analog_a3_netlist_emit import render_testbench
    from flow_native_analog import declared_spec_checks

    simulator = shutil.which('ngspice')
    if simulator is None:
        pytest.skip('native ngspice is absent')
    project, declared, testbench = _op_project(tmp_path)
    specs = [{'name': 'Vout', 'target': 1.2, 'min': 1.1, 'max': 1.3, 'unit': 'V'},
             {'name': 'Vin', 'target': 1.8, 'unit': 'V'},
             {'name': 'Iq', 'max': 50, 'unit': 'uA'}]
    if load is not None:
        specs.append({'name': 'Iout', 'target': 0.5, 'unit': 'mA'})
    declared['spec'] = {'specs': specs}
    _put(project, 'phase1/generated_docs/L5_ADI_SPEC.json', {'analog_blocks': [declared]})
    topology = _rename_nets(deepcopy(LIBRARY['ldo']), {'vdd': power_pin})
    topology.update(block='cell_alpha', block_type='ldo')
    _put(project, 'phase3/analog/cell_alpha/topology.json', topology)
    text, _, _ = render_testbench(topology, {},
        {'vin': 1.8, 'vout': 1.2, 'divider_ratio': 2}, [], {'specs': specs})
    assert text is not None
    if load is not None:
        text = text.replace('i_load vout 0 0.0005', f'i_load vout 0 {load}')
    testbench.write_text(text)
    _put(project, 'phase3/analog/cell_alpha/cell_alpha.sp',
         f'* neutral circuit for OP method delivery\n.subckt cell_alpha {power_pin} vss vref vout\n'
         f'r_bias {power_pin} vss {bias_resistance}\n'
         f'v_pass {power_pin} vout 0.6\n.ends cell_alpha\n')
    _put(project, 'phase3/analog/cell_alpha/netlist_provenance.json',
         {'testbench': {'conditions': ['supply = source = 1.8 V']}})

    class NativeCommands(Commands):
        def __call__(self, program, args, *, cwd=None, outputs=None):
            if program != '@ngspice':
                return super().__call__(program, args, cwd=cwd, outputs=outputs)
            result = subprocess.run([simulator, *map(str, args)], cwd=cwd,
                                    capture_output=True, text=True)
            return {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}

    result = front.run_step('A05', project, declared, {}, NativeCommands(mock_checks=True))
    assert result['status'] == 'PASS', result
    values = result['metrics']['op_measurements']
    assert values['vout'] == pytest.approx(1.2)
    assert values['iq'] == pytest.approx(1.8 / float(bias_resistance[:-1]) / 1000)
    assert result['metrics']['op_units'] == {'vout': 'V', 'iq': 'A'}
    checks = declared_spec_checks(project, analysis='OP', metrics={declared['name']: {
        **result['metrics'], 'native_executed': True, 'native_step': 'A05'}})
    by_name = {row['name']: row for row in checks}
    assert by_name['Vout']['status'] == 'PASS'
    assert by_name['Iq']['status'] == iq_status
    assert by_name['Iq']['value'] == pytest.approx(30 if bias_resistance == '60k' else 60)


@pytest.mark.parametrize('source_binding,expected', [
    ({'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}, {'vout': 1.2}),
    ({'analysis': 'AC', 'expression': 'v(out)', 'unit': 'V'}, {}),
    ({}, {}), (None, {}), ('invalid source method', {}),
])
def test_a05_explicit_source_method_owns_its_key(tmp_path, source_binding, expected):
    project, declared, _ = _op_project(tmp_path)
    declared['spec'] = {'specs': [{'name': 'Vout', 'target': 1.2,
                                 'measurement': source_binding}]}
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'testbench': {
        'measurements': {'vout': {'analysis': 'OP', 'expression': 'v(wrong)', 'unit': 'V'}}}})
    commands = Commands(native=OP_LOG + 'MEAS vout= 1.2\n', mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    assert result['metrics']['op_measurements'] == expected
    deck = Path(next(args[-1] for program, args, _ in commands.calls if program == '@ngspice')).read_text()
    assert 'v(wrong)' not in deck


def test_a05_malformed_source_op_method_does_not_fall_back_to_topology(tmp_path):
    project, declared, _ = _op_project(tmp_path)
    declared['spec'] = {'specs': [{'name': 'Vout', 'measurement': {'analysis': 'OP'}}]}
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'testbench': {
        'measurements': {'vout': {'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}}}})
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'FAIL', result
    assert result['detail'].startswith('A05_OP_DECK_INVALID:')
    assert not any(program == '@ngspice' for program, _, _ in commands.calls)


def test_a05_unknown_load_probe_keeps_only_iq_unmeasured(tmp_path):
    from copy import deepcopy
    from analog_a2_topology_emit import LIBRARY
    from flow_native_analog import declared_spec_checks

    project, declared, _ = _op_project(tmp_path)
    declared['spec'] = {'specs': [{'name': 'Vout', 'min': 1.1, 'max': 1.3, 'unit': 'V'},
                                 {'name': 'Iq', 'max': 50, 'unit': 'uA'}]}
    _put(project, 'phase1/generated_docs/L5_ADI_SPEC.json', {'analog_blocks': [declared]})
    topology = deepcopy(LIBRARY['ldo'])
    topology['testbench']['current_load'].pop('fallback_current')
    _put(project, 'phase3/analog/cell_alpha/topology.json', topology)
    commands = Commands(native=OP_LOG + 'MEAS vout= 1.2 iq= 3e-5\n', mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    assert result['metrics']['op_measurements'] == {'vout': 1.2}
    checks = declared_spec_checks(project, analysis='OP', metrics={declared['name']: {
        **result['metrics'], 'native_executed': True, 'native_step': 'A05'}})
    assert {row['name']: row['status'] for row in checks} == {'Vout': 'PASS', 'Iq': 'NOT_MEASURED'}


def test_a05_delivered_reference_method_preserves_transient_testbench(tmp_path):
    from analog_a2_topology_emit import LIBRARY

    project, declared, testbench = _op_project(tmp_path)
    declared.update(type='delta_sigma', spec={'specs': [
        {'name': 'Vref', 'target': 1, 'min': 0.8, 'max': 1.2, 'unit': 'V'}]})
    _put(project, 'phase3/analog/cell_alpha/topology.json', {
        'testbench': LIBRARY['delta_sigma']['testbench']})
    before = testbench.read_bytes()
    commands = Commands(native=OP_LOG + 'MEAS vref= 1\n', mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    assert result['metrics']['op_measurements'] == {'vref': 1.0}
    assert result['metrics']['op_units'] == {'vref': 'V'}
    deck = Path(next(args[-1] for program, args, _ in commands.calls if program == '@ngspice')).read_text()
    assert 'let bound_vref = v(vrefp)-v(vrefn)' in deck
    assert '\ntran ' not in deck and testbench.read_bytes() == before


@pytest.mark.parametrize("text, expected", [
    ("OP_VECTORS_BEGIN\nv(out) = 1.2\n", "NOT_MEASURED"),
    ("OP_VECTORS_BEGIN\nv(out) = 1.2\nOP_VECTORS_END\n", "PASS"),
    ("OP_VECTORS_BEGIN\nv(out) = nan\nOP_VECTORS_END\n", "FAIL"),
])
def test_a05_requires_completed_native_op_vector_output(tmp_path, text, expected):
    project, declared, _ = _op_project(tmp_path)
    result = front.run_step('A05', project, declared, {}, Commands(native=text, mock_checks=True))
    assert result['status'] == expected, result


@pytest.mark.parametrize("include_dut, expected", [(True, "PASS"), (False, "FAIL")])
def test_a05_dedicated_op_deck_does_not_need_a_transient_testbench(tmp_path, include_dut, expected):
    project, declared, transient = _op_project(tmp_path)
    transient.unlink()
    custom = _put(project, 'input/custom_op.sp',
                  ('* dedicated OP stimulus\n'
                   '.include ../phase3/analog/cell_alpha/cell_alpha.sp\n' if include_dut else
                   '* dedicated OP stimulus\n') +
                  'v_supply supply 0 1.2\nxdut supply out cell_alpha\n.op\n.end\n')
    result = front.run_step('A05', project, declared,
        {'config': {'blocks': {'cell_alpha': {'op_deck': str(custom)}}}},
        Commands(native=OP_LOG, mock_checks=True))
    assert result['status'] == expected, result


def test_a05_custom_op_deck_does_not_adopt_another_testbenchs_methods(tmp_path):
    project, declared, testbench = _op_project(tmp_path)
    declared['spec'] = {'specs': [{'name': 'Vout', 'target': 1.2, 'unit': 'V'}]}
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'testbench': {
        'measurements': {'vout': {'analysis': 'OP', 'expression': 'v(wrong)', 'unit': 'V'}}}})
    custom = _put(project, 'input/custom_op.sp',
                  '.include ../phase3/analog/cell_alpha/cell_alpha.sp\n'
                  'v_supply supply 0 1.2\nxdut supply out cell_alpha\n.op\n.end\n')
    before = custom.read_bytes(), testbench.read_bytes()
    result = front.run_step('A05', project, declared,
        {'config': {'blocks': {'cell_alpha': {'op_deck': str(custom)}}}},
        Commands(native=OP_LOG + 'MEAS vout= 1.2\n', mock_checks=True))
    assert result['status'] == 'PASS', result
    assert result['metrics']['op_measurements'] == {}
    assert (custom.read_bytes(), testbench.read_bytes()) == before


@pytest.mark.parametrize('kind,label', [('bandgap', 'Vbg'), ('ldo', 'regulated voltage')])
@pytest.mark.parametrize('custom_deck', [False, True])
def test_a05_source_aliases_keep_block_type_without_topology_metadata(
        tmp_path, kind, label, custom_deck):
    project, declared, _ = _op_project(tmp_path)
    declared.update(type=kind, spec={'specs': [{'name': label, 'measurement': {
        'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}}]})
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'testbench': {
        'measurements': {'vout': {'analysis': 'OP', 'expression': 'v(wrong)', 'unit': 'V'}}}})
    options = {}
    if custom_deck:
        custom = _put(project, 'input/custom_op.sp',
                      '.include ../phase3/analog/cell_alpha/cell_alpha.sp\n'
                      'v_supply supply 0 1.2\nxdut supply out cell_alpha\n.op\n.end\n')
        options = {'config': {'blocks': {'cell_alpha': {'op_deck': str(custom)}}}}
    result = front.run_step('A05', project, declared, options,
                           Commands(native=OP_LOG + 'MEAS vout= 1.2\n', mock_checks=True))
    assert result['status'] == 'PASS', result
    assert result['metrics']['op_measurements'] == {'vout': 1.2}
    assert result['metrics']['op_units'] == {'vout': 'V'}


def test_a05_op_in_execution_scratch_uses_source_include_context(tmp_path, monkeypatch):
    import vibeic_temp

    project, declared, testbench = _op_project(tmp_path)
    scratch = Path(vibeic_temp.mkdtemp(prefix='execution-scratch-'))
    temporary_file = vibeic_temp.NamedTemporaryFile

    def staged_file(*args, **kwargs):
        kwargs['dir'] = scratch
        return temporary_file(*args, **kwargs)

    monkeypatch.setattr(vibeic_temp, 'NamedTemporaryFile', staged_file)
    before = testbench.read_bytes()
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    native = [(args, cwd) for program, args, cwd in commands.calls if program == '@ngspice']
    assert len(native) == 1
    assert Path(native[0][0][-1]).parent == scratch
    assert native[0][1] == testbench.parent
    assert '.include cell_alpha.sp' in Path(native[0][0][-1]).read_text()
    assert testbench.read_bytes() == before
    assert result['metrics']['performance_acceptance'] == 'NOT_MEASURED'


def test_a05_failed_existing_consumer_blocks_native_launch(tmp_path):
    project, declared, _ = _op_project(tmp_path)
    commands = Commands(native=OP_LOG, mock_checks=True,
                        gate_failure='analog_netlist_connectivity_check.py')
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'FAIL'
    assert all(program != '@ngspice' for program, _, _ in commands.calls)


@pytest.mark.parametrize('validation_rc,expected', [
    (0, 'PASS'), (1, 'FAIL'), (2, 'NOT_MEASURED')])
def test_a05_validates_current_typed_dut_without_fabricating_emission_or_rewriting_sources(
        tmp_path, validation_rc, expected):
    project, declared, testbench = _op_project(tmp_path)
    bdir = testbench.parent
    _put(project, 'phase3/analog/cell_alpha/topology.json',
         {'block': declared['name'], 'devices': []})
    before = {path.name: path.read_bytes()
              for path in (testbench, bdir / 'cell_alpha.sp',
                           bdir / 'topology.json')}
    commands = Commands(native=OP_LOG, mock_checks=True)
    calls = []

    def run(program, argv, **kwargs):
        calls.append(program)
        if program == 'analog_existing_design_validate.py':
            assert argv[argv.index('--pdk') + 1] == 'source-process'
            return {'returncode': validation_rc,
                    'stdout': 'current read validation'}
        return commands(program, argv, **kwargs)

    result = front.run_step(
        'A05', project, declared, {'pdk': 'source-process'}, run)
    assert result['status'] == expected
    assert calls[0] == 'analog_existing_design_validate.py'
    assert 'analog_a3_netlist_emit.py' not in calls
    assert not (bdir / 'netlist_provenance.json').exists()
    assert all((bdir / name).read_bytes() == data
               for name, data in before.items())
    if validation_rc:
        assert ('analog_a3_netlist_gen_check.py' not in calls
                and '@ngspice' not in calls)
    else:
        assert (calls.index('analog_existing_design_validate.py')
                < calls.index('analog_a3_netlist_gen_check.py'))


@pytest.mark.parametrize(('text', 'expected'), [
    ('native exit without measurements\n', 'NOT_MEASURED'),
    (OP_LOG + 'fatal error: model load failed\n', 'FAIL'),
    (OP_LOG.replace('out 1.200000e+00', 'out nan'), 'FAIL'),
])
def test_a05_zero_exit_requires_real_finite_operating_point(tmp_path, text, expected):
    project, declared, _ = _op_project(tmp_path)
    result = front.run_step('A05', project, declared, {}, Commands(native=text, mock_checks=True))
    assert result['status'] == expected, result


def test_a05_existing_rail_consumer_refuses_outside_supply(tmp_path):
    project, declared, _ = _op_project(tmp_path)
    _put(project, 'phase3/analog/cell_alpha/netlist_provenance.json',
         {'testbench': {'conditions': ['supply = vin = 1.2 V']}})
    result = front.run_step('A05', project, declared, {},
                            Commands(native=OP_LOG.replace('xdut.bias 6.000000e-01',
                                                           'xdut.bias 8.000000e+00'),
                                     mock_checks=True))
    assert result['status'] == 'PASS', result
    assert result['metrics']['rail_excursions'] == [('xdut.bias', 8.0)]
    assert result['metrics']['rail_bound_observations']['acceptance_source'] is None


def test_usage_error_and_missing_simulator_are_not_design_verdicts(tmp_path):
    project, declared, _ = _op_project(tmp_path)
    result = front.run_step('A05', project, declared, {},
                            Commands(native='', native_rc=127, mock_checks=True))
    assert result['status'] == 'NOT_MEASURED'


@pytest.mark.parametrize('replacement', [
    '* unrelated circuit\nvsource another 0 1.2\n.op\n.end\n',
    '* unused DUT library\n.include cell_alpha.sp\nvsource another 0 1.2\n.op\n.end\n',
])
def test_a05_unrelated_or_uninstantiated_dut_cannot_supply_op_pass(tmp_path, replacement):
    project, declared, testbench = _op_project(tmp_path)
    testbench.write_text(replacement)
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'FAIL', result
    assert all(program != '@ngspice' for program, _, _ in commands.calls)


def test_op_deck_removes_only_analysis_continuations():
    text = ('* neutral analysis\n.include circuit_alpha.sp\n'
            '.options reltol=1e-4\n+ abstol=1e-12\n'
            '.save v(out)\n+ v(bias)\n'
            '.tran 1n\n+ 1m\n.end\n')
    op = front._op_deck(text)
    assert '+ abstol=1e-12' in op
    assert '+ v(bias)' not in op
    assert '+ 1m' not in op
    assert '.include circuit_alpha.sp' in op


@pytest.mark.parametrize('source,bias', [
    ('pwl(0 0 100n 1.2 1u 1.2)', '1.2'),
    ('dc 1.05 pwl(0 0 100n 1.2 1u 1.2)', '1.05'),
    ('pwl(0 0\n+ 100n 1.2 1u 1.2)', '1.2'),
])
def test_a05_uses_the_declared_rail_steady_state_without_rewriting_delivered_transient(
        tmp_path, source, bias):
    project, declared, testbench = _op_project(tmp_path)
    _put(project, 'phase3/analog/cell_alpha/topology.json',
         {'block': 'cell_alpha', 'ports': ['supply', 'out'],
          'rails': {'vdd': 'supply', 'vss': '0'}, 'devices': []})
    text = testbench.read_text().replace('v_supply supply 0 1.2',
                                       'v_supply feed 0 ' + source)
    text = text.replace('xdut supply out cell_alpha', 'xdut feed out cell_alpha')
    text = text.replace('.control', 'v_signal out 0 pwl(0 0.2 1u 0.4)\n'
                        '.subckt helper p n\nv_nested feed 0 pwl(0 0 1u 9)\n.ends helper\n.control')
    testbench.write_text(text)
    before = {path.name: path.read_bytes() for path in
              (testbench, testbench.parent / 'cell_alpha.sp')}
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    args = next(args for program, args, _ in commands.calls if program == '@ngspice')
    deck = Path(args[-1]).read_text()
    assert 'v_supply feed 0 dc ' + bias + '\n' in deck
    assert 'v_signal out 0 pwl(0 0.2 1u 0.4)' in deck
    assert 'v_nested feed 0 pwl(0 0 1u 9)' in deck
    assert all((testbench.parent / name).read_bytes() == body for name, body in before.items())
    assert result['metrics']['performance_acceptance'] == 'NOT_MEASURED'


def test_a05_does_not_infer_a_power_rail_from_the_supply_name(tmp_path):
    project, declared, testbench = _op_project(tmp_path)
    _put(project, 'phase3/analog/cell_alpha/topology.json',
         {'block': 'cell_alpha', 'ports': ['supply', 'out'], 'devices': []})
    text = testbench.read_text().replace('v_supply supply 0 1.2',
                                       'v_supply supply 0 pwl(0 0 1u 1.2)')
    testbench.write_text(text)
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS'
    args = next(args for program, args, _ in commands.calls if program == '@ngspice')
    assert 'v_supply supply 0 pwl(0 0 1u 1.2)' in Path(args[-1]).read_text()


def _netlist_project(tmp_path):
    block = tmp_path / 'phase3/analog/unit'
    block.mkdir(parents=True)
    models = tmp_path / 'models'
    models.mkdir()
    (models / 'devices.lib').write_text('.subckt nfet d g s b\n.ends\n')
    (models / 'passive.lib').write_text('.subckt pres a b sub\n.ends\n')
    (models / 'corner.lib').write_text(''.join(
        f'.lib mos_{c}\n.include devices.lib\n.endl mos_{c}\n' for c in ('tt', 'ss', 'ff'))
        + '.lib res_typ\n.include passive.lib\n.endl\n.lib res_wcs\n.include passive.lib\n.endl\n')
    (block / 'unit.sp').write_text('.lib ../../../models/corner.lib mos_tt\n.lib ../../../models/corner.lib res_typ\n'
        '.subckt unit rail gnd\nxm1 rail rail gnd gnd nfet w=2u l=1u\nxm2 rail rail gnd gnd nfet w=9u l=9u\n'
        'xr1 rail gnd gnd pres w=1u\n.ends\n')
    (block / 'tb_unit.sp').write_text('.include unit.sp\nv_rail top 0 pwl(0n 0 100n 1.5 900n 1.5)\nxdut top 0 unit\n.end\n')
    (block / 'topology.json').write_text(json.dumps({'ports': ['rail', 'gnd'], 'rails': {'vdd': 'rail'},
        'devices': [{'name': 'm1', 'role': 'nmos'}, {'name': 'm2', 'role': 'nmos'}, {'name': 'r1', 'role': 'res'}]}))
    return tmp_path


def test_model_decks_follow_from_the_netlist_devices_and_the_corner_grid(tmp_path):
    from analog_model_smoke_emit import emit
    project = _netlist_project(tmp_path)
    smokes = emit(project, 'unit', {'res_typ': {'ss': 'res_wcs'}})
    assert len(smokes) == 18 and len({s['id'] for s in smokes}) == 18
    sections = {(s['device'], s['corner'][:2]): s['section'] for s in smokes}
    assert sections[('nfet', 'FF')] == 'mos_ff' and sections[('nfet', 'SS')] == 'mos_ss'
    assert sections[('pres', 'SS')] == 'res_wcs' and sections[('pres', 'FF')] == 'res_typ'
    text = (project / next(s['deck']['path'] for s in smokes if s['id'] == 'nfet_ff_m40c')).read_text()
    assert '.lib models/corner.lib mos_ff' in text and '.temp -40' in text
    assert 'Xdevice d g 0 0 nfet w=2u l=1u' in text and 'find i(Vdrain) at=1.5' in text
    assert 'Xdevice r 0 0 pres w=1u' in (project / 'sim/model_smokes/unit/pres_tt_27c.sp').read_text()


def test_model_deck_producer_names_what_it_cannot_derive(tmp_path):
    from analog_model_smoke_emit import emit
    project = _netlist_project(tmp_path)
    path = project / 'phase3/analog/unit/topology.json'
    topology = json.loads(path.read_text())
    topology['devices'].pop()
    path.write_text(json.dumps(topology))
    with pytest.raises(ValueError, match='no declared device role for xr1'):
        emit(project, 'unit')


def test_document_entry_model_measurements_have_the_produced_circuit(tmp_path, monkeypatch):
    from copy import deepcopy
    import flow_engine as engine
    import flow_native_adapters as adapters

    names = {'analog_model_qualification', 'analog_topology', 'analog_netlist_and_sizing'}
    rows = [deepcopy(row) for row in engine.read_json(engine.TABLE)['steps']
            if row['name'] in names]
    for row in rows:
        row.update(when='always', checks=[])

    def execute(project, directory, tool, route, **kwargs):
        if tool['step'] == 'analog_netlist_and_sizing':
            _netlist_project(project)
        if tool['step'] != 'analog_model_qualification':
            return vars(engine.ToolResult(True, 0))
        result = front.run_step('A02', project, {'name': 'unit'}, {}, Commands(
            native='drain_current = 1.25e-4\nresistor_current = 1.5e-3\nresistance = 1000\n'))
        return vars(engine.ToolResult(
            bool(result['executions']), 0 if result['executions'] else None,
            reports=result['outputs'], detail=result['detail'], native_steps=[
                {'name': 'model_measurements', 'ran': bool(result['executions']),
                 'status': result['status']}]))

    monkeypatch.setattr(adapters, 'execute', execute)
    route = {'entry_step': rows[0]['name'], 'verify_through': rows[-1]['name'],
             'delivery_target': 'rtl', 'input_contract': 'structured'}
    report = engine.run(tmp_path, table={'steps': rows}, route=route)
    model = next(row for row in report['steps'] if row['name'] == 'analog_model_qualification')
    assert model['status'] == 'PASS', model['detail']
    assert len(list((tmp_path / 'sim/model_smokes/unit').glob('*.sp'))) == 18


@pytest.mark.parametrize('explicit_first', [True, False])
@pytest.mark.parametrize('invalid', [True, False])
def test_a05_alias_never_replaces_explicit_source_method(tmp_path, explicit_first, invalid):
    import shutil
    from flow_native_analog import declared_spec_checks
    simulator = shutil.which('ngspice')
    if simulator is None:
        pytest.skip('native ngspice required')
    project, declared, _ = _op_project(tmp_path)
    binding = {'analysis': 'OP'} if invalid else {'analysis': 'OP', 'expression': 'v(xdut.probe)', 'unit': 'V'}
    explicit = {'name': 'Vout', 'min': 0.8, 'max': 1.3, 'unit': 'V', 'measurement': binding}
    alias = {'name': 'output voltage', 'min': 0.8, 'max': 1.3, 'unit': 'V'}
    declared['spec'] = {'specs': [explicit, alias] if explicit_first else [alias, explicit]}
    _put(project, 'phase1/generated_docs/L5_ADI_SPEC.json', {'analog_blocks': [declared]})
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'block_type': 'ldo', 'testbench': {
        'measurements': {'vout': {'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}}}})
    _put(project, 'phase3/analog/cell_alpha/cell_alpha.sp',
         '.subckt cell_alpha supply out\nvpass supply out 0\nvprobe probe 0 1.4\n.ends cell_alpha\n')
    class NativeCommands(Commands):
        def __call__(self, program, args, *, cwd=None, outputs=None):
            if program != '@ngspice':
                return super().__call__(program, args, cwd=cwd, outputs=outputs)
            self.calls.append((program, args, cwd))
            result = subprocess.run([simulator, *map(str, args)], cwd=cwd, capture_output=True, text=True)
            return {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
    commands = NativeCommands(mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    if invalid:
        assert result['status'] == 'FAIL', result
        assert not any(program == '@ngspice' for program, _, _ in commands.calls)
    else:
        assert result['status'] == 'PASS', result
        assert result['metrics']['op_measurements']['vout'] == pytest.approx(1.4)
        checks = declared_spec_checks(project, analysis='OP', metrics={declared['name']: {
            **result['metrics'], 'native_executed': True, 'native_step': 'A05'}})
        assert len(checks) == 2 and all(row['status'] == 'FAIL' for row in checks)


def test_a05_conflicting_explicit_alias_methods_refuse_before_native_run(tmp_path):
    project, declared, _ = _op_project(tmp_path)
    declared['spec'] = {'specs': [
        {'name': 'Vout', 'measurement': {'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}},
        {'name': 'output voltage', 'measurement': {'analysis': 'OP', 'expression': 'v(xdut.other)', 'unit': 'V'}},
    ]}
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'FAIL', result
    assert 'conflicting source measurement methods' in result['detail']
    assert not any(program == '@ngspice' for program, _, _ in commands.calls)


def test_a05_refreshes_generated_netlist_after_topology_changes(tmp_path):
    import shutil
    simulator = shutil.which('ngspice')
    if simulator is None:
        pytest.skip('native ngspice required')
    project, declared, _ = _op_project(tmp_path)
    bdir = project / 'phase3/analog/cell_alpha'
    declared['spec'] = {'specs': [{'name': 'Vout', 'min': .79, 'max': .81, 'unit': 'V',
        'measurement': {'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}}]}
    topology = {'testbench': {}, 'chosen_bottom_ohm': 2000}
    _put(project, 'phase3/analog/cell_alpha/topology.json', topology)
    netlist = bdir / 'cell_alpha.sp'
    def circuit(bottom):
        return ('* _provenance: producer=analog_a3_netlist_emit schema=1\n'
                '.subckt cell_alpha supply out\nRtop supply out 1k\n'
                f'Rbottom out 0 {bottom}\n.ends cell_alpha\n')
    netlist.write_text(circuit(1000))
    class ProducerAndNative(Commands):
        def __call__(self, program, args, *, cwd=None, outputs=None):
            if program == 'analog_a3_netlist_emit.py':
                self.calls.append((program, args, cwd))
                netlist.write_text(circuit(json.loads((bdir / 'topology.json').read_text())['chosen_bottom_ohm']))
                return {'returncode': 0, 'stdout': '', 'stderr': ''}
            if program == '@ngspice':
                self.calls.append((program, args, cwd))
                result = subprocess.run([simulator, *map(str, args)], cwd=cwd, capture_output=True, text=True)
                return {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
            return super().__call__(program, args, cwd=cwd, outputs=outputs)
    commands = ProducerAndNative(mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    assert result['metrics']['op_measurements']['vout'] == pytest.approx(.8)
    assert 'Rbottom out 0 2000' in netlist.read_text()


def test_a05_keeps_user_supplied_netlist_when_topology_exists(tmp_path):
    project, declared, _ = _op_project(tmp_path)
    netlist = project / 'phase3/analog/cell_alpha/cell_alpha.sp'
    before = netlist.read_bytes()
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'testbench': {}})
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    assert netlist.read_bytes() == before
    assert not any(program == 'analog_a3_netlist_emit.py' for program, _, _ in commands.calls)


def test_a05_does_not_refresh_generated_netlist_while_block_is_active(tmp_path):
    project, declared, _ = _op_project(tmp_path)
    netlist = project / 'phase3/analog/cell_alpha/cell_alpha.sp'
    netlist.write_text('* _provenance: producer=analog_a3_netlist_emit schema=1\n' + netlist.read_text())
    before = netlist.read_bytes()
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'testbench': {}})
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {'active_blocks': ['cell_alpha']}, commands)
    assert result['status'] == 'NOT_MEASURED', result
    assert netlist.read_bytes() == before
    assert not any(program in ('analog_a3_netlist_emit.py', '@ngspice') for program, _, _ in commands.calls)


def test_a05_preserves_user_netlist_that_mentions_the_producer(tmp_path):
    project, declared, _ = _op_project(tmp_path)
    netlist = project / 'phase3/analog/cell_alpha/cell_alpha.sp'
    netlist.write_text('* User-authored circuit; do not regenerate.\n'
                       '* A comparison with analog_a3_netlist_emit is planned.\n'
                       + netlist.read_text())
    before = netlist.read_bytes()
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'testbench': {}})
    commands = Commands(native=OP_LOG, mock_checks=True)
    result = front.run_step('A05', project, declared, {}, commands)
    assert result['status'] == 'PASS', result
    assert netlist.read_bytes() == before
    assert not any(program == 'analog_a3_netlist_emit.py' for program, _, _ in commands.calls)


@pytest.mark.parametrize('options,expected', [
    ({'transport': 'HOST', 'container': ''}, ''),
    ({'transport': 'LOCAL', 'container': ''}, ''),
    ({'transport': 'CONTAINER', 'container': 'selected-eda'}, 'selected-eda'),
])
def test_a05_netlist_producer_receives_runtime_container(tmp_path, options, expected):
    project, declared, _ = _op_project(tmp_path)
    netlist = project / 'phase3/analog/cell_alpha/cell_alpha.sp'
    netlist.write_text('* _provenance: producer=analog_a3_netlist_emit schema=1\n' + netlist.read_text())
    _put(project, 'phase3/analog/cell_alpha/topology.json', {'testbench': {}})
    commands = Commands(native=OP_LOG, mock_checks=True)
    front.run_step('A05', project, declared, options, commands)
    args = next(args for program, args, _ in commands.calls if program == 'analog_a3_netlist_emit.py')
    assert args[args.index('--container') + 1] == expected
