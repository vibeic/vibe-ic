from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

import flow_thermal as thermal
from flow_engine import measure


@pytest.mark.parametrize('records,total', [
    ([{'name': 'left', 'total': .001}, {'name': 'left', 'total': .001}], .002),
    ([{'name': 'left', 'total': .001}], .001),
    ([{'name': 'left', 'total': .001}, {'name': 'outside', 'total': 0}], .001),
])
def test_duplicate_native_leaf_cannot_move_power_between_regions(tmp_path, monkeypatch, records, total):
    import _pad_ring
    powers = tmp_path / 'instance-power.json'
    powers.write_text(json.dumps(records))
    names = tmp_path / 'leaf-instances.txt'
    names.write_text('left\nright\n')
    row = tmp_path / 'steps/functional_activity_and_external_loads/result.json'
    row.parent.mkdir(parents=True)
    row.write_text(json.dumps({'status': 'PASS', 'reports': [str(powers), str(names)],
                              'native_metrics': {'power__total__corner:nom_tt': total}}))
    odb = tmp_path / 'placed.odb'; odb.touch()
    @contextmanager
    def block(*args, **kwargs):
        def inst(name):
            x = 0 if name == 'left' else 8000
            return SimpleNamespace(isPlaced=lambda: True, getBBox=lambda: SimpleNamespace(
                xMin=lambda: x, xMax=lambda: x+1000, yMin=lambda: 0, yMax=lambda: 1000))
        yield SimpleNamespace(getDbUnitsPerMicron=lambda: 2000, getDieArea=lambda: SimpleNamespace(
            xMin=lambda: 0, xMax=lambda: 10000, yMin=lambda: 0, yMax=lambda: 10000), findInst=inst)
    monkeypatch.setattr(_pad_ring, 'def_block', block)
    with pytest.raises(ValueError, match='(?i)(duplicate|exactly once|repeated|missing|unexpected)'):
        thermal._power_map(tmp_path, {'odb': str(odb)}, {'DEFAULT_CORNER': 'nom_tt'})


def test_declared_lower_bound_uses_native_coldest_not_hottest(tmp_path):
    model = tmp_path / thermal.DECLARATION
    model.parent.mkdir(parents=True)
    model.write_text('{}')
    record = tmp_path / 'steps/final_electrical_analysis/thermal/temperature.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'columns': [
        {'name': 'declared operating range', 'min_c': 25.10, 'max_c': 25.12,
         'source': {'file': 'input/docs/isolated-control.md'}},
        {'name': 'STA hot', 'max_c': 125, 'source': {'file': 'hot.lib'}},
        {'name': 'EM per-cut column', 'max_c': 125, 'source': {'file': 'em.json'}}]}))
    metrics = {thermal.HOTTEST: 25.119289439700026,
               'thermal__coldest_temperature_c': 25.083024781999995}
    results = measure(thermal.temperature_checks(tmp_path, config={}, metrics=metrics), metrics, {}, {}, tmp_path)
    assert any(row['status'] == 'FAIL' and row['metric'] == 'thermal__coldest_temperature_c' for row in results), results
    assert all(row['status'] == 'PASS' for row in results if row['metric'] == thermal.HOTTEST), results
