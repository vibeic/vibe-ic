"""Declared limits survive observation defaults; no EDA jobs are run here."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine
from test_analog_a7_post_layout_emit import metrics_mock_project, _stated_identity, IMAGE

PROGRAMS = Path(__file__).resolve().parents[1]


def document(project, name, fields):
    path = project / 'phase1/generated_docs' / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'fields': fields}))


def finish(project, name, metrics, *, analog=False, native_exit=0):
    row = next(r for r in engine.read_json(engine.TABLE)['steps'] if r['name'] == name)
    features = dict(always=True, has_digital=not analog, physical=True, ic=False,
                    analog_physical=analog, digital_physical=not analog)
    native = engine.ToolResult(True, native_exit, metrics, native_steps=[{
        'name': 'controlled native result', 'ran': True, 'exit_code': native_exit,
        'status': 'FAIL' if native_exit else 'PASS'}])
    return engine.finish_step(project, row, {'kind': 'adapter'}, native, {}, features, elapsed=0)


@pytest.mark.parametrize('line,expected', [(80, 'FAIL'), (95, 'PASS'), (None, 'NOT_MEASURED')])
def test_partial_l28_preserves_l20_line_target(tmp_path, line, expected):
    document(tmp_path, 'L20_TEST.json', {'coverage_targets': {'coverage_line_pct': {'min': 90}}})
    document(tmp_path, 'L28_COVERAGE.json', {'code_coverage_targets': {'branch': 80}})
    metrics = {'assertion_failures': 0, 'coverage_toggle_pct': 80, 'coverage_branch_pct': 90}
    if line is not None:
        metrics['coverage_line_pct'] = line
    result = finish(tmp_path, 'functional_simulation_and_coverage', metrics)
    assert result['status'] == expected


@pytest.mark.parametrize('line,expected', [(85, 'FAIL'), (95, 'PASS')])
def test_same_category_targets_are_all_binding_across_aliases(tmp_path, line, expected):
    document(tmp_path, 'L20_TEST.json', {'coverage_targets': {'coverage_line_pct': {'min': 90}}})
    document(tmp_path, 'L28_COVERAGE.json', {'code_coverage_targets': {'line': 80}})
    assert finish(tmp_path, 'functional_simulation_and_coverage', {
        'assertion_failures': 0, 'coverage_line_pct': line})['status'] == expected


@pytest.mark.parametrize('metric', ['postlayout_spice_targets', 'critical_path_correlation'])
@pytest.mark.parametrize('value,expected', [(20, 'FAIL'), (5, 'PASS'), (None, 'NOT_MEASURED')])
def test_declared_spice_limits_decide_and_require_their_measurement(tmp_path, metric, value, expected):
    document(tmp_path, 'L5_ANALOG.json', {metric: {'max': 10}})
    metrics = {'max_delta_pct': 20}
    if value is not None:
        metrics[metric] = value
    assert finish(tmp_path, 'post_layout_spice_correlation', metrics, analog=True)['status'] == expected


@pytest.mark.parametrize('name,metrics,analog', [
    ('functional_simulation_and_coverage', {'assertion_failures': 0}, False),
    ('post_layout_spice_correlation', {}, True),
])
def test_completed_native_failure_is_never_softened(tmp_path, name, metrics, analog):
    assert finish(tmp_path, name, metrics, analog=analog, native_exit=17)['status'] == 'FAIL'


def stuck_at_project(project, targets):
    goals = [{'name': 'Stuck-at fault coverage', 'target_pct': target,
              'signoff_gate': True, 'source': 'design.md'} for target in targets]
    document(project, 'L22_VERIFICATION_PLAN.json', {'coverage_goals': goals})
    path = project / 'reports/phase2/dft/coverage.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'coverage_pct': 80, 'atpg_exit': 0}))


@pytest.mark.parametrize('targets,expected', [([98], 1), ([70], 0), ([70, 90], 1), ([98, None], 1), ([70, None], 2), ([], 0)])
def test_standalone_atpg_uses_the_flows_l22_targets(tmp_path, targets, expected):
    import flow_atpg
    stuck_at_project(tmp_path, targets)
    checks = flow_atpg.declared_stuck_at_checks(tmp_path)
    if targets:
        assert {c['limit']['min'] for c in checks if isinstance(c['limit'], dict)} == {target for target in targets if target is not None}
    result = subprocess.run([sys.executable, str(PROGRAMS / 'dft_atpg_coverage_check.py'), str(tmp_path)],
                            capture_output=True, text=True)
    json.loads(result.stdout)
    assert result.returncode == expected, result.stdout + result.stderr


@pytest.mark.parametrize('value,expected', [(85, 1), (95, 0)])
def test_standalone_atpg_keeps_conflicting_literal_minima(tmp_path, value, expected):
    stuck_at_project(tmp_path, [])
    document(tmp_path, 'L20_TEST.json', {'final_test_pattern_coverage': {'min': 80}})
    document(tmp_path, 'L28_COVERAGE.json', {'final_test_pattern_coverage': {'min': 90}})
    (tmp_path / 'reports/phase2/dft/coverage.json').write_text(json.dumps({'coverage_pct': value, 'atpg_exit': 0}))
    result = subprocess.run([sys.executable, str(PROGRAMS / 'dft_atpg_coverage_check.py'), str(tmp_path)],
                            capture_output=True, text=True)
    json.loads(result.stdout)
    assert result.returncode == expected, result.stdout + result.stderr


def test_unresolved_l22_target_is_not_treated_as_no_target(tmp_path):
    stuck_at_project(tmp_path, [None])
    result = subprocess.run([sys.executable, str(PROGRAMS / 'dft_atpg_coverage_check.py'), str(tmp_path)],
                            capture_output=True, text=True)
    json.loads(result.stdout)
    assert result.returncode == 2, result.stdout + result.stderr
    assert json.loads(result.stdout)['verdict'] == 'NOT_MEASURED'


def test_native_atpg_error_still_fails_with_unresolved_target(tmp_path):
    stuck_at_project(tmp_path, [None])
    (tmp_path / 'reports/phase2/dft/coverage.json').write_text(json.dumps({'coverage_pct': 80, 'atpg_exit': 17}))
    result = subprocess.run([sys.executable, str(PROGRAMS / 'dft_atpg_coverage_check.py'), str(tmp_path)],
                            capture_output=True, text=True)
    json.loads(result.stdout)
    assert result.returncode == 1, result.stdout + result.stderr


@pytest.mark.parametrize('target,valid,expected', [(80, True, 1), (40, True, 0), (None, True, 0), (40, False, 1)])
def test_fmeda_consumer_keeps_manifest_target_without_an_asil_default(tmp_path, target, valid, expected):
    manifest = tmp_path / 'phase2/stage1/fmeda_mechanisms.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({'min_dc': target}))
    report = tmp_path / 'reports/phase2/safety/fmeda_coverage.json'
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({'measured': True, 'asil': 'D', 'dc_floor_pct': 99,
        'injected_faults': 32, 'detected_faults': 16, 'baseline_valid': valid}))
    result = subprocess.run([sys.executable, str(PROGRAMS / 'fmeda_coverage_check.py'), str(tmp_path)],
                            capture_output=True, text=True)
    assert result.returncode == expected, result.stdout + result.stderr
    assert ('[PASS]' if expected == 0 else '[FAIL]') in result.stdout


@pytest.mark.parametrize('partial', ['absent', 'stopped'])
@pytest.mark.parametrize('limit,expected', [(None, 75), (10, 1), (100, 75)])
def test_a7_partial_population_handles_absent_limit_and_keeps_declared_failures(
        metrics_mock_project, monkeypatch, partial, limit, expected):
    import analog_a7_post_layout_emit as producer
    import analog_a7_post_layout_resim_check as gate
    import analog_real_corner_sweep as ars
    project = metrics_mock_project
    monkeypatch.setattr(gate, 'DEFAULT_MAX_DELTA_PCT', limit)
    if partial == 'absent':
        (project / 'phase3/analog/blk/tb_blk.sp').write_text('.include blk.sp\n.meas op absent find v(a)\n.end\n')
        replies = [(True, {'gain': 10.0}, 'pre mock', {'rc': 0}),
                   (True, {'gain': 15.0}, 'post mock', {'rc': 0})]
        styles = ['ngspice()']
    else:
        replies = [(True, {'gain': 10.0}, 'pre mock', {'rc': 0}),
                   (True, {'gain': 15.0}, 'post mock', {'rc': 0}),
                   (False, {}, 'stopped mock', {'rc': 1, 'stopped': True})]
        styles = ['ngspice()', 'ngspice(hrhc)']
    calls = iter(replies)
    monkeypatch.setattr(ars, '_run_ngspice', lambda *a, **kw: next(calls))
    assert producer.run(project, 'blk', 'mock', IMAGE, styles) == expected
    record = json.loads((project / 'phase3/analog/blk/a7_post_layout.json').read_text())
    assert record['result'] == ('REFUSED' if expected == 1 else 'NOT_MEASURED')
    assert record['compared_specs_count'] == 1


def test_fmeda_native_failure_is_preserved_with_a_manifest_target(tmp_path):
    import fmeda_coverage_check as reader
    manifest = tmp_path / 'phase2/stage1/fmeda_mechanisms.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({'min_dc': 40}))
    report = {'measured': False, 'verdict': 'FAIL', 'reason': 'native hierarchy exit 1'}
    assert reader.check(report, None, None, tmp_path)['verdict'] == 'FAIL'


@pytest.mark.parametrize('target,expected', [(98, 'FAIL'), (None, 'NOT_MEASURED')])
def test_existing_transition_signoff_caller_keeps_l22_limit_or_unresolved_obligation(tmp_path, target, expected):
    import dft_signoff_check as reader
    document(tmp_path, 'L22_VERIFICATION_PLAN.json', {'coverage_goals': [{
        'name': 'Transition fault coverage', 'target_pct': target, 'signoff_gate': True}]})
    report = tmp_path / 'reports/phase2/dft/coverage.json'
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({'coverage_pct': 80, 'atpg_exit': 0, 'transition': {
        'supported': True, 'engine_limited': False, 'coverage_pct': 80}}))
    assert reader.audit(tmp_path)['transition']['status'] == expected
