"""Owner's document limits replace plugin acceptance defaults; no EDA reruns."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine
from _atpg_declared_fixture import stated_stuck_at
from _signoff_declared import declare_signoff_inputs


def finish(project, name, metrics, **kw):
    declare_signoff_inputs(project)
    row = next(r for r in engine.read_json(engine.TABLE)['steps'] if r['name'] == name)
    features = dict.fromkeys(('always', 'ic', 'has_digital', 'physical', 'requires_ir',
        'requires_dft', 'early_atpg', 'requires_path_atpg', 'requires_spares',
        'digital_physical', 'analog_physical', 'requires_sdd'), True)
    features['analog_physical'] = False
    native = engine.ToolResult(True, 0, metrics, native_steps=[
        {'name': 'native report', 'ran': True, 'exit_code': 0, 'status': 'PASS'}])
    return engine.finish_step(project, row, {'kind': 'adapter'}, native, {}, features,
                              elapsed=0, **kw)


def declare(project, **fields):
    p = project / 'phase1/generated_docs/L20_TEST.json'
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({'fields': fields}))


def declare_fault_targets(project, **targets):
    engine.write_json(project / 'phase1/generated_docs/L24_SIGNOFF.json',
                      {'fields': {'fault_coverage_targets': targets}})


@pytest.mark.parametrize('name,metrics', [
    ('functional_simulation_and_coverage', {'assertion_failures': 0,
        'coverage_line_pct': 20, 'coverage_toggle_pct': 10, 'coverage_branch_pct': 5}),
    ('candidate_ir_drop', {'ir__drop__worst__pct': 8}),
    ('early_transition_atpg', {'early_fault_coverage': 45}),
    ('path_delay_atpg', {'path_fault_coverage': 35}),
])
def test_measured_without_a_document_target_is_observed(tmp_path, name, metrics):
    if name == 'early_transition_atpg':
        declare_fault_targets(tmp_path, transition={'declaration': 'EXPLICIT_NONE'})
    elif name == 'path_delay_atpg':
        declare_fault_targets(tmp_path, path_delay={'declaration': 'EXPLICIT_NONE'})
    result = finish(tmp_path, name, metrics)
    assert result['status'] == 'PASS'
    assert result['native_metrics'] == metrics
    assert result['missing_document_targets']
    assert any(o['status'] == 'OBSERVED' for o in result['observations'])


def test_raw_stuck_at_fault_coverage_without_a_target_is_observed(tmp_path):
    # The no-target case of the measured-and-observed table; row 74 no longer names a
    # document target, so there is no missing-target entry to assert.
    declare_fault_targets(tmp_path, stuck_at={'declaration': 'EXPLICIT_NONE'})
    metrics = {'final_test_pattern_coverage': 40, 'test_protocol_errors': 0}
    result = finish(tmp_path, 'final_test_patterns_and_test_activity', metrics)
    assert result['status'] == 'PASS'
    assert result['native_metrics'] == metrics
    observation = next(o for o in result['observations'] if o['metric'] == 'final_test_pattern_coverage')
    assert observation['status'] == 'OBSERVED' and observation['values']['final_test_pattern_coverage'] == 40


def test_raw_stuck_at_fault_coverage_is_an_observation_even_with_a_target(tmp_path):
    # The declared stuck-at test-coverage target is judged on the production test set (row 98).
    declare(tmp_path, final_test_pattern_coverage={'min': 98})
    declare_fault_targets(tmp_path, stuck_at=stated_stuck_at(98))
    result = finish(tmp_path, 'final_test_patterns_and_test_activity',
                    {'final_test_pattern_coverage': 40, 'test_protocol_errors': 0})
    assert result['status'] == 'PASS'
    observation = next(o for o in result['observations'] if o['metric'] == 'final_test_pattern_coverage')
    assert observation['status'] == 'OBSERVED' and observation['limit'] is None


def test_explicit_coverage_target_and_missing_measurement_still_decide(tmp_path):
    declare(tmp_path, coverage_targets={'coverage_branch_pct': {'min': 80}})
    for value, status in [(70, 'FAIL'), (90, 'PASS'), (None, 'NOT_MEASURED')]:
        metrics = {'assertion_failures': 0}
        if value is not None:
            metrics['coverage_branch_pct'] = value
        assert finish(tmp_path, 'functional_simulation_and_coverage', metrics)['status'] == status


def test_native_functional_failure_is_not_softened(tmp_path):
    assert finish(tmp_path, 'functional_simulation_and_coverage',
                  {'assertion_failures': 1})['status'] == 'FAIL'


def test_atpg_document_target_can_be_lower_than_old_default(tmp_path):
    declare(tmp_path, final_test_pattern_coverage={'min': 30})
    declare_fault_targets(tmp_path, stuck_at=stated_stuck_at(30))
    assert finish(tmp_path, 'final_test_patterns_and_test_activity',
        {'final_test_pattern_coverage': 40, 'test_protocol_errors': 0})['status'] == 'PASS'


@pytest.mark.parametrize('target', [None, {'min': None, 'max': None}])
def test_unfilled_targets_do_not_turn_measured_coverage_into_missing_data(tmp_path, target):
    declare(tmp_path, coverage_targets={'coverage_branch_pct': target},
            final_test_pattern_coverage=target)
    result = finish(tmp_path, 'functional_simulation_and_coverage',
                    {'coverage_branch_pct': 30, 'assertion_failures': 0})
    assert result['status'] == 'PASS'
    assert 'coverage_branch_pct' in result['missing_document_targets']
    declare_fault_targets(tmp_path, stuck_at={'declaration': 'EXPLICIT_NONE'})
    assert finish(tmp_path, 'final_test_patterns_and_test_activity',
        {'final_test_pattern_coverage': 40, 'test_protocol_errors': 0})['status'] == 'PASS'


def test_spare_density_and_clustering_are_observations_but_floating_inputs_fail():
    import spare_cell_coverage_check as producer
    plan = {'count': 2, 'actual_density': .001, 'tied_off': True,
        'instances': [{'name': 's1', 'llx': 0, 'lly': 0}, {'name': 's2', 'llx': 0, 'lly': 0}],
        'tie_off': {'inputs': [{'inst': 's1', 'pin': 'A', 'net': 'lo'},
                               {'inst': 's2', 'pin': 'A', 'net': 'lo'}]}}
    assert producer.evaluate_coverage(plan)['verdict'] == 'PASS'
    plan['tie_off']['inputs'][1]['net'] = None
    assert producer.evaluate_coverage(plan)['verdict'] == 'FAIL'


def test_asil_d_does_not_invent_a_mechanism_dc_target():
    import fmeda_fault_injection_coverage as producer
    assert producer.asil_floor('D') is None
    assert producer.asil_floor('D', 72) == 72


def test_static_analog_table_does_not_supply_a_limit(tmp_path):
    import analog_real_corner_sweep as producer
    result = producer.resolve_spec(tmp_path, 'regulator', 'ldo')
    assert result['target'] is None and result['tol'] is None


def test_transition_observation_without_a_target():
    import fault_atpg_run as producer
    result = producer.build_transition_report(True, 'native measurement', None, 'plan', 40)
    assert result['coverage_pct'] == 40 and result['ge_target'] is None


def test_spice_delay_is_compared_to_document_period_not_correlation(tmp_path, monkeypatch):
    import path_spice_tool as producer
    declare(tmp_path, clock_period_ns=10)
    monkeypatch.setattr(producer, 'native_sta_folder', lambda *a: tmp_path)
    monkeypatch.setattr(producer, 'setup_slack_by_corner', lambda p: {'slow': 0})
    monkeypatch.setattr(producer, 'prepare_arm', lambda *a, **kw: {'sta_rc': 0})
    row = {'status': 'MEASURED', 'verdict': 'CRITICAL_MISMATCH', 'spice_ns': 8, 'sta_ns': 3,
           'sim_rc': 0, 'err_pct': 166}
    monkeypatch.setattr(producer, 'simulate_arm', lambda *a, **kw: {'paths': [dict(row)]})
    assert producer.run_case_correlation(tmp_path, '', tmp_path, '', sta_step_dir=tmp_path)['verdict'] == 'PASS'
    row['spice_ns'] = 11
    assert producer.run_case_correlation(tmp_path, '', tmp_path, '', sta_step_dir=tmp_path)['verdict'] == 'FAIL'


@pytest.mark.parametrize('target,exit_code', [(None, 0), (40, 0), (60, 1)])
def test_fault_generation_uses_tool_default_or_declared_target(tmp_path, monkeypatch, target, exit_code):
    import fault_atpg_run as producer
    import test_step11_coverage_json_durable_snapshot as harness
    netlist = harness._mk_project(tmp_path)
    commands = []
    def execute(project, command, **kw):
        commands.append(' '.join(command))
        return harness._fake_docker_measuring(project, command, **kw)
    monkeypatch.setattr(producer, '_run_docker', execute)
    code, report = producer.run_fault(tmp_path, netlist, clock='clk', pdk='__none__',
        min_coverage=target, tv_count=8, cell_model_override='/work/cells.v',
        dff_cells_override='MYLIB_DFF', run_transition=False)
    assert code == exit_code
    command = next(c for c in commands if 'fault atpg' in c)
    assert (' -m ' in command) == (target is not None)
    if target is not None:
        assert f' -m {target} ' in command
    assert report['coverage_pct'] == 50
    assert report['generation_stop_pct'] == (80 if target is None else target)


def test_pdk_breakdown_minimum_is_diagnostic_and_never_an_upper_limit():
    import analog_a3_netlist_emit as producer
    netlist = '.subckt unit d s vdd\nXM1 d vdd s s sg13_lv_nmos\n.ends unit\n'
    tb = 'xdut high low vdd unit\n.control\ntran 1n 10n\nquit\n.endc\n.end\n'
    limit = producer.pdk_rail_screen(netlist, tb)['devices']
    assert limit[0]['breakdown_min_v'] == 2.0
    assert 'BVDSSN013' in limit[0]['figure']
    assert producer.dc_op_rail_excursions('', 1.2,
        values={'high': 3.0, 'low': 2.5}, device_limits=limit) == []
    assert producer.dc_op_rail_excursions('', 1.2,
        values={'high': 3.0, 'low': .5}, device_limits=limit) == []
    deck = producer.pdk_rail_measurements(netlist, tb)
    assert 'let railx_vds_probe_1 = v(high)-v(low)' in deck
    assert 'meas tran railx_max_vds_xm1 max railx_vds_probe_1' in deck
    assert 'v(high,low)' not in deck
    assert deck.index('max railx_vds_probe_1') < deck.index('quit')
    result = producer.tran_rail_report('railx_max_vds_xm1 = 2.1', 1.2,
        ['vds_xm1'], device_limits=limit)
    assert result['excursions'] == []
    assert result['device_observations']['vds_xm1'] == 2.1


def test_missing_spice_clock_target_does_not_relabel_a_measured_delay(tmp_path, monkeypatch):
    import path_spice_tool as producer
    monkeypatch.setattr(producer, 'native_sta_folder', lambda *a: tmp_path)
    monkeypatch.setattr(producer, 'setup_slack_by_corner', lambda p: {'slow': 0})
    monkeypatch.setattr(producer, 'prepare_arm', lambda *a, **kw: {'sta_rc': 0})
    monkeypatch.setattr(producer, 'simulate_arm', lambda *a, **kw: {'paths': [
        {'status': 'MEASURED', 'spice_ns': 8, 'verdict': 'CORRELATED'}]})
    result = producer.run_case_correlation(tmp_path, '', tmp_path, '', sta_step_dir=tmp_path)
    assert result['verdict'] == 'NOT_MEASURED'
    assert result['paths'][0]['status'] == 'MEASURED'
    assert result['paths'][0]['spice_ns'] == 8
    assert result['missing_document_targets']


def test_mc_yield_below_old_95_is_observed_and_document_target_still_decides(tmp_path, monkeypatch):
    import analog_mc_yield_run as producer
    monkeypatch.setattr(producer, '_source_yield_coverage', lambda *args: {
        'required': ['vout'], 'missing': [], 'detail': ''})
    values = {'vout': {'yield_pct': 80, 'runs_scored': 5}}
    result = producer._grade_source_yield(tmp_path, 'spec.json', values, 5)
    assert result['verdict'] == 'PASS' and result['mc_yield_pct'] == 80
    assert result['missing_document_targets']
    declare(tmp_path, mc_yield_target_pct=85)
    assert producer._grade_source_yield(tmp_path, 'spec.json', values, 5)['verdict'] == 'FAIL'


def test_existing_l28_coverage_declaration_reaches_native_metric(tmp_path):
    p = tmp_path / 'phase1/generated_docs/L28_COVERAGE.json'
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({'fields': {'code_coverage_targets': {'branch': 80}}}))
    result = finish(tmp_path, 'functional_simulation_and_coverage',
        {'assertion_failures': 0, 'coverage_branch_pct': 70})
    assert result['status'] == 'FAIL'


def test_native_spice_row_is_decided_by_setup_not_correlation(tmp_path):
    result = finish(tmp_path, 'post_layout_spice_correlation',
                    {'spice_setup_violations': 0, 'spice_correlation_max_error_pct': 70})
    assert result['status'] == 'PASS'
    assert finish(tmp_path, 'post_layout_spice_correlation',
                  {'spice_setup_violations': 1})['status'] == 'FAIL'


def test_sdd_default_and_declared_margin_do_not_supply_native_coverage(tmp_path, monkeypatch):
    import flow_atpg as adapter
    import sdd_atpg_run as producer
    source = tmp_path / 'reports/phase2/dft/path_delay_coverage.json'
    source.parent.mkdir(parents=True)
    source.write_text('{}')
    directory = tmp_path / 'sdd'
    directory.mkdir()
    monkeypatch.setattr(producer, 'run_sdd_atpg', lambda project, args, extra: (0, {
        'verdict': 'PASS', 'sdd_slack_weighted_coverage_pct': 70,
        'margin_fraction': args.margin_fraction, 'margin_ns': args.margin_fraction * 10}))
    declare(tmp_path, sdd_graded_fault_coverage={'min': 90})
    result = adapter.small_delay(tmp_path, directory, config={'CLOCK_PORT': 'clk', 'DESIGN_NAME': 'unit'})
    assert result['metrics']['sdd_slack_weighted_coverage_pct'] == 70
    assert 'sdd_graded_fault_coverage' not in result['metrics']
    row = finish(tmp_path, 'small_delay_defect_atpg', result['metrics'])
    assert row['status'] == 'NOT_MEASURED'
    assert any(o['metric'] == 'diagnostic_sdd_model' and o['status'] == 'OBSERVED' for o in row['observations'])
    declare(tmp_path, sdd_graded_fault_coverage={'min': 90}, sdd_margin_fraction=.05)
    result = adapter.small_delay(tmp_path, directory, config={'CLOCK_PORT': 'clk', 'DESIGN_NAME': 'unit'})
    assert result['metrics']['sdd_slack_weighted_coverage_pct'] == 70
    assert 'sdd_graded_fault_coverage' not in result['metrics']
    assert finish(tmp_path, 'small_delay_defect_atpg', result['metrics'])['status'] == 'NOT_MEASURED'


@pytest.mark.parametrize('setup,status', [('PASS', 'PASS'), ('FAIL', 'FAIL')])
def test_native_spice_step_publishes_setup_violations(tmp_path, monkeypatch, setup, status):
    pytest.importorskip('librelane')
    from types import SimpleNamespace
    from librelane.state import DesignFormat
    import flow_ic_checks as adapter
    import path_spice_tool as producer
    monkeypatch.setattr(producer, 'run_case_correlation', lambda *a, **kw: {
        'verdict': status, 'sta_rc': 0, 'corners': ['slow'], 'paths': [
            {'sim_rc': 0, 'setup_verdict': setup, 'error_pct': 70, 'verdict': 'MISMATCH'}]})
    step = SimpleNamespace(config={'DESIGN_DIR': str(tmp_path), 'PDK_ROOT': str(tmp_path),
                                  'PDK': 'generic'}, step_dir=str(tmp_path))
    _, metrics = adapter.SpiceCorrelation.run(step, {DesignFormat.SDF: {
        'slow': str(tmp_path / 'sta/slow/unit.sdf')}})
    assert metrics['spice_setup_violations'] == (setup == 'FAIL')
    assert metrics['spice_correlation_max_error_pct'] == 70
    assert finish(tmp_path, 'post_layout_spice_correlation', metrics)['status'] == status


def test_unmeasured_vds_endpoint_does_not_suppress_native_node_excursion():
    import analog_a3_netlist_emit as producer
    limits = [{'positive': 'xdut.d', 'negative': 'xdut.s',
               'metric': 'vds_m1', 'breakdown_min_v': 2.0}]
    assert producer.dc_op_rail_excursions('', 1.2, values={'xdut.d': 4.0},
        device_limits=limits) == [('xdut.d', 4.0)]
    report = producer.tran_rail_report('railx_max_d = 4.0', 1.2,
        ['d', 's', 'vds_m1'], device_limits=limits)
    assert report['excursions'] == [('d', 4.0)]
    assert set(report['nodes_not_measured']) == {'s', 'vds_m1'}
    assert report['invariant'] == 'NOT_MEASURED_INCOMPLETE'


@pytest.mark.parametrize('returncode,diagnostic,verified', [(0, '', True), (1, '', False),
    (0, 'singular matrix', False)])
def test_uncited_rail_bounds_observe_native_simulation_without_overriding_it(
        tmp_path, monkeypatch, returncode, diagnostic, verified):
    import analog_a3_netlist_emit as producer
    from types import SimpleNamespace
    monkeypatch.setattr(producer.shutil, 'which', lambda name: '/fixture/docker')
    monkeypatch.setattr(producer, '_docker_ok', lambda container: True)
    monkeypatch.setattr(producer, 'stage_deck_inputs', lambda *a, **kw: ([], []))
    monkeypatch.setattr(producer._pr, 'run_best_effort', lambda *a, **kw:
        SimpleNamespace(returncode=0, stdout='yes', stderr=''))
    log = 'xdut.d 4.0\nMEAS output=1.2\nrailx_max_d = 4.0\n' + diagnostic
    monkeypatch.setattr(producer._ce, 'run_in_container_supervised', lambda *a, **kw:
        SimpleNamespace(returncode=returncode, stdout=log, stderr=''))
    result = producer.verify_with_ngspice('fixture', 'unit',
        '.subckt unit d s vdd\nXM1 d vdd s s sg13_lv_nmos\n.ends\n',
        '.control\ntran 1n 10n\nmeas tran railx_max_d max v(xdut.d)\nquit\n.endc\n', supply_v=1.2)
    assert result['simulation_verified'] is verified
    assert result['rail_excursions'] == [('xdut.d', 4.0)]
    assert result['tran_rail_excursions'] == [('d', 4.0)]
    assert result['rail_bound_observations']['status'] == 'OBSERVED'
    assert result['rail_bound_observations']['acceptance_source'] is None
