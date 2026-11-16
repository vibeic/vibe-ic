"""A declared dynamic limit needs the genuine measurement, not a static-derived bound."""
import json

import pytest
import dynamic_ir_drop_check as check
from test_dynamic_ir_quasistatic_is_scaled_static_bound import _mk, _genuine


@pytest.mark.parametrize('budget', [1.0, 10.0])
def test_explicit_static_bound_cannot_decide_dynamic_budget(tmp_path, budget):
    data = _mk('quasi-static')
    assert data['scaled_static_bound'] is True
    report, output = tmp_path / 'native.json', tmp_path / 'check.json'
    report.write_text(json.dumps(data))
    code = check.main([str(report), '--budget-pct', str(budget), '--json', str(output)])
    result = json.loads(output.read_text())
    assert result['verdict'] == 'NOT_MEASURED', result
    assert code == 1
    assert result['scaled_static_bound_mv'] == data['max_dynamic_drop_mv']
    assert result['budget_pct'] == budget
    assert 'worst_transient_droop_mv' not in result
    assert json.loads(report.read_text()) == data


def test_unbounded_static_bound_stays_an_observation(tmp_path):
    data = _mk('quasi-static')
    report = tmp_path / 'native.json'
    report.write_text(json.dumps(data))
    result = check.check(report, None)
    assert result['verdict'] == 'PASS'
    assert result['scaled_static_bound_mv'] == data['max_dynamic_drop_mv']
    assert result['scaled_static_bound'] is True
    assert 'bound' in result['detail'].lower()
    assert result['missing_document_targets'] == ['dynamic_ir_drop_pct']


@pytest.mark.parametrize('budget,expected', [(0.1, 'FAIL'), (0.5, 'PASS')])
def test_genuine_transient_original_limit_still_decides(tmp_path, budget, expected):
    data = _genuine()
    assert data['scaled_static_bound'] is False
    report = tmp_path / 'native.json'
    report.write_text(json.dumps(data))
    result = check.check(report, None, budget)
    assert result['verdict'] == expected
    assert result['worst_transient_droop_mv'] == data['max_dynamic_drop_mv']


def test_native_failure_still_wins_over_bound_flag(tmp_path):
    data = _mk('quasi-static')
    data.update(status='ERROR_TOOL', reason='Error: controlled native solver failure')
    report = tmp_path / 'native.json'
    report.write_text(json.dumps(data))
    result = check.check(report, None, 10.0)
    assert result['verdict'] == 'TOOL_ERROR'
    assert 'controlled native solver failure' in str(result)
