"""Standalone spare-density limits use the original values without display rounding."""
import json

import pytest
import spare_cell_coverage_check as coverage
from test_spare_cell_design_for_eco import _good_plan, _write_project


@pytest.mark.parametrize('provided', [False, True])
@pytest.mark.parametrize('count,target,expected', [
    (1, 0.3333332, 'PASS'), (1, 0.3333334, 'FAIL'),
    (2, 0.6666668, 'FAIL'), (2, 0.6666666, 'PASS'),
])
def test_spare_density_keeps_original_ratio_and_target(tmp_path, provided, count, target, expected):
    plan = _good_plan(n=count, enumerated=True)
    plan['placed_cells_est'] = 3
    ratio = count / 3
    if provided:
        plan['actual_density'] = ratio
    else:
        del plan['actual_density']
    project = _write_project(tmp_path, plan)
    output = project / 'coverage-check.json'
    code = coverage.main([str(project), '--target-density', str(target), '--json', str(output)])
    assert code == (0 if expected == 'PASS' else 1)
    result = json.loads(output.read_text())
    assert result['verdict'] == expected, result
    assert result['actual_density'] == ratio
    assert result['target_density'] == target
    assert result['tie_off_ok'] is True
    assert result['tie_off_inputs']['proven'] is True


def test_unbounded_spare_density_is_observed_without_a_default_floor():
    plan = _good_plan(n=1, enumerated=True)
    del plan['actual_density']
    plan['placed_cells_est'] = 3000000
    result = coverage.evaluate_coverage(plan)
    assert result['verdict'] == 'PASS'
    assert result['actual_density'] == 1 / 3000000
    assert result['target_density'] is None
    assert result['density_ok'] is None
    assert 'spare_density_fraction' in result['missing_document_targets']


def test_tie_input_failure_still_decides_with_precise_density():
    plan = _good_plan(n=1, enumerated=True)
    plan['actual_density'] = 1 / 3
    plan['tie_off']['inputs'][0]['net'] = None
    result = coverage.evaluate_coverage(plan, 0.3333332)
    assert result['verdict'] == 'FAIL'
    assert result['density_ok'] is True
    assert result['tie_off_ok'] is False
    assert result['actual_density'] == 1 / 3
