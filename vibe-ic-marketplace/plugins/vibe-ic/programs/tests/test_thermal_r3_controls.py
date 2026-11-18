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


@pytest.mark.parametrize('power_text,sta_name,placed,reason', [
    ('[{"name":"active0","total":0.0005}]', 'active0',
     [('active0', 'CORE', ('SIGNAL',)), ('active1', 'CORE', ('SIGNAL',))], r'missing native power.*active1'),
    ('[{"name":"literal/slash","total":0.0005}]', 'literal/slash',
     [(r'literal\/slash', 'CORE', ('SIGNAL',))], r'name differs between OpenSTA and OpenDB:.*literal/slash'),
    (r'[{"name":"sample\[3\]","total":0.0005}]', 'sample[3]',
     [], r'native power report is not valid JSON at .*instance-power.json.*line 1'),
    ('[{"name":"bad"quote","total":0.0005}]', 'bad"quote',
     [], r'native power report is not valid JSON at .*instance-power.json.*line 1'),
    ('[{"name":"active0","total":0.0005}]', 'active0',
     [('active0', 'CORE_WELLTAP', ('SIGNAL', 'SIGNAL', 'POWER', 'GROUND')),
      ('active1', 'CORE_WELLTAP', ('SIGNAL', 'SIGNAL', 'POWER', 'GROUND'))],
     r'missing native power.*active1'),
    ('[{"name":"active0","total":0.0005}]', 'active0',
     [('active0', 'CORE', ('SIGNAL',)), ('arbitrary', 'CORE_SPACER', ()), ('tap', 'CORE_WELLTAP', ('POWER', 'GROUND')),
      ('padf', 'PAD_SPACER', ('POWER',)), ('endcap', 'ENDCAP_PRE', ('GROUND',))], None),
])
def test_opensta_power_covers_placed_open_db_instances(
        tmp_path, monkeypatch, power_text, sta_name, placed, reason):
    import _pad_ring

    power = tmp_path / 'instance-power.json'
    power.write_text(power_text)
    names = tmp_path / 'leaf-instances.txt'
    names.write_text(sta_name + '\n')
    activity = tmp_path / 'steps/functional_activity_and_external_loads/result.json'
    activity.parent.mkdir(parents=True)
    activity.write_text(json.dumps({'status': 'PASS', 'reports': [str(power), str(names)],
                                    'native_metrics': {'power__total__corner:nom_tt': .0005}}))
    odb = tmp_path / 'placed.odb'
    odb.touch()
    directory = tmp_path / 'steps/final_electrical_analysis/openroad_stapostpnr'
    directory.mkdir(parents=True)
    (directory / 'state_out.json').write_text(json.dumps({'odb': str(odb)}))
    bounds = SimpleNamespace(xMin=lambda: 0, xMax=lambda: 1000,
                             yMin=lambda: 0, yMax=lambda: 1000)
    instances = {name: SimpleNamespace(getName=lambda name=name: name, isPlaced=lambda: True,
                                       getMaster=lambda kind=kind, uses=uses: SimpleNamespace(
                                           getType=lambda: kind, getMTerms=lambda: [
                                               SimpleNamespace(getSigType=lambda use=use: use) for use in uses]),
                                       getBBox=lambda: bounds) for name, kind, uses in placed}

    @contextmanager
    def block(*args, **kwargs):
        yield SimpleNamespace(getDbUnitsPerMicron=lambda: 2000, getDieArea=lambda: bounds,
                              findInst=instances.get, getInsts=lambda: instances.values())

    monkeypatch.setattr(_pad_ring, 'def_block', block)
    result = thermal.report(directory, {'DEFAULT_CORNER': 'nom_tt'}, project=tmp_path)
    observation = next(item for item in result['observations'] if item['metric'] == 'thermal_region_power_w')
    if reason is None:
        assert observation['value'] == .0005
    else:
        import re
        assert observation['status'] == 'NOT_MEASURED'
        assert re.search(reason, observation['missing']), observation
