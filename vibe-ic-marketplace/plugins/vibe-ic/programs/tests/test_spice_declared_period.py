"""SPICE acceptance uses the declared clock, not the correlation percentage."""
import json

import pytest

import path_spice_tool as pst
import spice_correlation_check as sc


def declare(project, period):
    docs = project / 'phase1/generated_docs'
    docs.mkdir(parents=True, exist_ok=True)
    (docs / 'L8_CLOCK.json').write_text(json.dumps({'fields': {'clocks': [
        {'name': 'clk', 'period_ns': period}]}}))


def product(project, monkeypatch, rows, verdict='FAIL'):
    reports = sc._pl.reports_dir(project) / 'phase3'
    reports.mkdir(parents=True, exist_ok=True)
    (reports / 'spice_correlation.current.json').write_text('{}')
    doc = {'verdict': verdict, 'detail': {'ngspice': {'base': {'paths': rows}}}}
    monkeypatch.setattr(pst, 'validate_current_step30', lambda project: doc)
    monkeypatch.setattr(sc, 'check_analog_coverage', lambda project, findings: {})


def native_row(delay, kind='CRITICAL_MISMATCH', tolerance=.01):
    return {'status': 'MEASURED', 'spice_ns': delay, 'sta_ns': .5,
            'verdict': kind, 'tolerance_pct': tolerance}


@pytest.mark.parametrize('delay,expected', [(0.9, 'PASS'), (1., 'PASS'), (1.0000000001, 'FAIL')])
@pytest.mark.parametrize('kind,tolerance', [('CRITICAL_MISMATCH', .01), ('CORRELATED', 1000.)])
def test_consumer_decides_native_delay_against_clock(tmp_path, monkeypatch, delay, expected, kind, tolerance):
    declare(tmp_path, 1.)
    product(tmp_path, monkeypatch, [native_row(delay, kind, tolerance)])
    result = sc.run_audit(tmp_path)
    assert result.summary['verdict'] == expected
    assert result.passed is (expected == 'PASS')
    assert result.summary['setup_period_ns'] == 1.
    observations = [f for f in result.findings if f.rule.startswith('SPICE_STA_')]
    assert observations and all(f.severity == 'INFO' for f in observations)
    assert any(f.rule == 'SPICE_SETUP_VIOLATION' for f in result.findings) is (expected == 'FAIL')


def test_missing_clock_keeps_measured_delay_but_row_not_measured(tmp_path, monkeypatch):
    product(tmp_path, monkeypatch, [native_row(.9, 'CORRELATED')], verdict='PASS')
    result = sc.run_audit(tmp_path)
    assert not result.passed
    assert result.summary['verdict'] == 'NOT_MEASURED'
    assert result.summary['missing_document_targets']
    assert result.summary['paths'][0]['spice_ns'] == .9


def test_unmeasured_selected_path_does_not_disappear(tmp_path, monkeypatch):
    declare(tmp_path, 1.)
    product(tmp_path, monkeypatch, [native_row(.9), {'status': 'NOT_MEASURED'}], verdict='PASS')
    result = sc.run_audit(tmp_path)
    assert result.summary['verdict'] == 'NOT_MEASURED' and not result.passed


def test_setup_does_not_require_a_correlation_denominator(tmp_path, monkeypatch):
    declare(tmp_path, 1.)
    row = native_row(.9)
    row.pop('sta_ns')
    product(tmp_path, monkeypatch, [row])
    result = sc.run_audit(tmp_path)
    assert result.passed and result.summary['verdict'] == 'PASS'
    assert not result.summary['correlation']['correlation_checked']


@pytest.mark.parametrize('period,delay,expected', [(1., .9, 'PASS'), (1., 1.1, 'FAIL'), (None, .9, 'NOT_MEASURED')])
def test_shared_setup_grade_preserves_inputs(tmp_path, period, delay, expected):
    if period is not None:
        declare(tmp_path, period)
    row = native_row(delay)
    before = dict(row)
    result = pst.judge_setup_paths(tmp_path, [row])
    assert result['verdict'] == expected
    assert result['paths'][0]['setup_verdict'] == expected
    assert result['paths'][0]['correlation_role'] == 'observation'
    assert row == before


@pytest.mark.parametrize('delay,expected', [(1.1, 'kept'), (.9, 'refused')])
def test_companion_exception_requires_a_setup_failure(tmp_path, monkeypatch, delay, expected):
    declare(tmp_path, 1.)
    state = {'role': 'sta_state', 'path': str(tmp_path / 'state.json'), 'sha256': 'fixture'}
    inputs = {'spef': 'native.spef', 'sha256': {'spef': 'fixture'}}
    row = native_row(delay, 'CORRELATED' if delay > 1 else 'CRITICAL_MISMATCH', 1000.)
    row.update(startpoint='a', endpoint='z', simulator_execution={'rc': 0, 'tool': 'ngspice'})
    base = {'paths': [row], 'inputs': inputs, 'spef': str(tmp_path / 'native.spef'),
            'spef_sha256': 'fixture', 'sta_execution': {'rc': 0}}
    changed = {'paths': [{'status': 'NOT_MEASURED'}]}
    tool = {'verdict': 'FAIL', 'sta_state': state['path'], 'sta_state_sha256': 'fixture',
            'corner': 'typ', 'detail': {'ngspice': {'base': base, 'mutated': changed}}}
    def executions(doc):
        arm = doc['detail']['ngspice']
        return [{'rc': 7, 'tool': 'ngspice'}] if 'mutated' in arm else []
    monkeypatch.setattr(pst, '_current_executions', executions)
    monkeypatch.setattr(pst, 'post_pnr_timing_inputs', lambda *a: inputs)
    try:
        result = pst._current_companion_errors(tmp_path, tool, {'inputs': [state]}, {'corner': 'typ'})
        outcome = 'kept' if result else 'empty'
    except pst.Refusal:
        outcome = 'refused'
    assert outcome == expected


@pytest.mark.parametrize('period,kind,expected', [(1., 'CRITICAL_MISMATCH', 'PASS'),
                                                (None, 'CORRELATED', 'NOT_MEASURED')])
def test_current_producer_uses_setup_not_correlation(tmp_path, monkeypatch, period, kind, expected):
    if period is not None:
        declare(tmp_path, period)
    folder = tmp_path / 'sta'
    folder.mkdir()
    (folder / 'state_out.json').write_text('{}')
    monkeypatch.setattr(pst, 'native_sta_folder', lambda *a: folder)
    monkeypatch.setattr(pst, 'worst_setup_corner', lambda *a: 'typ')
    monkeypatch.setattr(pst, 'prepare_arm', lambda *a, **k: {
        'prepared': [{'parsed': {'start_row': {'pin': 'a', 'tr': '^'},
                                'rows': [{'pin': 'z', 'tr': '^'}]}, 'deck': 'fixture.sp'}], 'cells': {'cell_view': {'view': 'native'}}, 'spef': 'fixture.spef'})
    monkeypatch.setattr(pst, 'mutate_spef', lambda *a: {'path': 'mutated.spef'})
    requalification = []
    def simulate(arm, *, characterize=True):
        requalification.append(characterize)
        return {**arm, 'paths': [native_row(.9, kind) for _ in arm['prepared']]}
    monkeypatch.setattr(pst, 'simulate_arm', simulate)
    monkeypatch.setattr(pst, 'judge', lambda *a: {'verdict': kind})
    result = pst.run_step30(tmp_path, 'fixture', tmp_path, 'fixture', simulators=('ngspice',))
    assert result['verdict'] == expected
    assert result['verdict_basis'] == 'DECLARED_CLOCK_PERIOD'
    assert result['arms']['ngspice']['role'] == 'observation'
    assert requalification and not any(requalification)
