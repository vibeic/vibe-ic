import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import flow_explore
import flow_config
import flow_ppa_autotuner as tuner
import flow_ppa_native as native
from flow_ppa_handoff import prepare_import


def test_import_has_no_carried_corner_metrics_or_spef(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    for suffix in ('odb', 'def', 'v', 'sdc', 'gds', 'spef'):
        (source / ('6_final.' + suffix)).write_text('DESIGN unit ;\n')
    state = json.loads(prepare_import(source, tmp_path / 'imported', backend='orfs').read_text())
    assert state['metrics'] == {}
    assert 'spef' not in state
    assert 'pnl' not in state  # Native declared-SCL supply connections bind the final DEF.
    assert Path(state['gds']).read_bytes() == (source / '6_final.gds').read_bytes()
    ll = tmp_path / 'll.json'
    ll.write_text(json.dumps({'odb': str(source / '6_final.odb'),
                             'spef': {'ff': str(source / '6_final.spef')},
                             'metrics': {'magic__drc_error__count': 0}}))
    imported = json.loads(prepare_import(ll, tmp_path / 'imported-ll', backend='librelane').read_text())
    assert imported['metrics'] == {}
    assert 'spef' not in imported


def test_document_pins_do_not_freeze_undeclared_floorplan(tmp_path, monkeypatch):
    monkeypatch.setattr(tuner, 'pinned_settings', lambda project: set())
    shipped = {'CORE_UTILIZATION': {'type': 'int', 'minmax': [20, 60]},
               'CORE_ASPECT_RATIO': {'type': 'float', 'minmax': [.5, 2]},
               'PLACE_DENSITY_LB_ADDON': {'type': 'float', 'minmax': [0, .2]},
               '_SDC_CLK_PERIOD': {'type': 'float', 'minmax': [9, 16]},
               '_SDC_FILE_PATH': 'native.sdc'}
    result, removed = tuner.pinned_space(tmp_path, {'CLOCK_PERIOD': 20}, shipped, 'constraint.sdc')
    for key in ('CORE_UTILIZATION', 'CORE_ASPECT_RATIO', 'PLACE_DENSITY_LB_ADDON'):
        assert result[key] == shipped[key]
    assert removed == ['_SDC_CLK_PERIOD']
    assert result['_SDC_FILE_PATH'] == 'constraint.sdc'
    monkeypatch.setattr(tuner, 'pinned_settings', lambda project: {'PL_TARGET_DENSITY_PCT', 'GRT_ADJUSTMENT'})
    shipped['_FR_LAYER_ADJUST'] = {'type': 'float', 'minmax': [.1, .3]}
    result, removed = tuner.pinned_space(tmp_path, {'DIE_AREA': [0, 0, 20, 20]}, shipped, 'constraint.sdc')
    assert not {'CORE_UTILIZATION', 'CORE_ASPECT_RATIO', 'PLACE_DENSITY_LB_ADDON', '_FR_LAYER_ADJUST'} & result.keys()


def test_missing_native_runtime_reports_the_import_error(tmp_path, monkeypatch):
    source = tmp_path / 'shipped'
    package = source / 'tools/AutoTuner/src/autotuner'
    package.mkdir(parents=True)
    (package / '__init__.py').write_text('')
    (package / 'distributed.py').write_text("raise ModuleNotFoundError('image dependency absent')\n")
    monkeypatch.setattr(tuner, 'source_root', lambda: source)
    result = tuner.run(tmp_path, tmp_path / 'out', {}, cpus=2, command=native.command)
    assert result['state'] == 'NOT_MEASURED'
    assert result['trials'] == []
    assert 'image dependency absent' in (tmp_path / 'out/runtime.log').read_text()
    assert not (tmp_path / 'out/orfs').exists()


@pytest.mark.parametrize('runtime,adopted', [(True, True), (False, True), (True, False)])
@pytest.mark.parametrize('spool', [None, ('outbox', 'returned')])
def test_level3_publishes_level2_and_reports_clean_native_baseline(tmp_path, monkeypatch, runtime, adopted, spool):
    project = tmp_path / 'project'
    project.mkdir()
    settings = {'CLOCK_PERIOD': 20, 'PDK': 'process', 'STD_CELL_LIBRARY': 'cells', 'STA_CORNERS': ['ss', 'tt', 'ff']}

    def trial(output, name, area, clean=True):
        path = output / name
        release = path / 'phase3/hardmacro.gds'
        release.parent.mkdir(parents=True, exist_ok=True)
        release.write_text(name)
        rows = [{'name': 'final_physical_verification', 'status': 'PASS' if clean else 'FAIL'}]
        if name in ('reference', 'level2-best'):
            rows.insert(0, {'name': 'ip_release_views_and_documentation', 'status': 'PASS'})
        reports = path / 'reports'
        reports.mkdir()
        (reports / 'flow_engine.json').write_text(json.dumps({'steps': rows}))
        return {'name': name, 'project': str(path), 'overrides': {}, 'all_pass': clean,
                'state': 'COMPLETE' if clean else 'FAILED', 'rows': rows,
                'metrics': {'design__instance__area': area, 'power__total': .01,
                            'timing__setup__ws': 1, 'timing__hold__ws': .1},
                'resolved_settings': settings, 'violation_metrics': {}}

    explore = flow_explore.explore

    def with_saved_level2(project, output, **kwargs):
        if kwargs['ppa_level'] != 2:
            return explore(project, output, **kwargs)
        assert kwargs['spool'] == spool
        rows = [trial(output, 'reference', 100, False), trial(output, 'level2-best', 98, adopted)]
        return {'variants': rows, 'selected': 'level2-best' if adopted else None,
                'selected_project': rows[1]['project'] if adopted else None}

    monkeypatch.setattr(flow_explore, 'explore', with_saved_level2)
    monkeypatch.setattr(native, 'build_native_config', lambda *a, **kw: settings)
    monkeypatch.setattr(flow_config, 'create_native_flow', lambda *a, **kw:
                        SimpleNamespace(config=SimpleNamespace(to_raw_dict=lambda: settings)))
    monkeypatch.setattr(native, 'librelane_search', lambda *a, **kw:
                        {'backend': 'librelane', 'source': 'll', 'state': 'COMPLETE', 'selected_strategy': 'AREA 2'})
    monkeypatch.setattr(tuner, 'run', lambda *a, **kw:
        {'backend': 'orfs', 'state': 'COMPLETE', 'trials': [
            {'name': 'clean', 'source': 'clean', 'finished': True, 'native_error_metric': False, 'settings': {'CORE_UTILIZATION': 40}},
            {'name': 'dirty', 'source': 'dirty', 'finished': True, 'native_error_metric': False, 'settings': {'CORE_UTILIZATION': 60}}]} if runtime else
        {'backend': 'orfs', 'state': 'NOT_MEASURED', 'reason': 'runtime absent', 'trials': []})
    monkeypatch.setattr(native, 'imported_trial', lambda p, out, name, source, backend, config:
                        trial(out, name, {'ll': 95, 'clean': 90, 'dirty': 1}[source], source != 'dirty'))
    calls = []

    def queued_search(project, output, **kwargs):
        calls.append(kwargs)
        return native.search_native(project, output, cpus=kwargs['cpus'], samples=kwargs['samples'])

    monkeypatch.setattr(native, 'spooled', queued_search)
    assert flow_explore.explore_public(project, level=3, level_source='CLI',
                                       flow_args=['--route', 'ip'], spool=spool) == (0 if adopted else 1)
    assert calls == ([{'cpus': 8, 'samples': 150, 'spool': spool}] if spool else [])
    public = json.loads((project / 'reports/flow_engine.json').read_text())
    results = Path(public['ppa']['results'])
    result = json.loads(results.read_text())
    assert result['selected'] == ('level2-best' if adopted else None)
    assert public['ppa']['selected'] == result['selected']
    assert result['baseline']['name'] == ('orfs-clean' if runtime else 'librelane-best')
    assert result['baseline']['backend'] == ('orfs' if runtime else 'librelane')
    assert result['baseline']['rows'] == [{'name': 'final_physical_verification', 'status': 'PASS'}]
    release = project / 'phase3/hardmacro.gds'
    comparison = result['comparison_to_baseline']
    if adopted:
        assert release.read_text() == 'level2-best'
        assert Path(result['selected_project']).name == 'level2-best'
        assert public['steps'][0]['name'] == 'ip_release_views_and_documentation'
        assert comparison['metrics']['area']['adopted'] == 98
        assert comparison['metrics']['area']['baseline'] == (90 if runtime else 95)
        assert comparison['metrics']['area']['verdict'] == 'worse'
        assert comparison['metrics']['power']['verdict'] == 'equal'
        assert comparison['overall'] == 'not better'
        assert 'Native baseline wins on area.' in results.with_name('RESULT.md').read_text()
    else:
        assert result['selected_project'] is None
        assert not release.exists()
        assert comparison['overall'] == 'NOT_MEASURED'
    assert len(result['native_searches']) == 2
    assert result['native_searches'][1]['state'] == ('COMPLETE' if runtime else 'NOT_MEASURED')
    if runtime:
        dirty = next(row for row in result['variants'] if row['name'] == 'orfs-dirty')
        assert not dirty['objective']['eligible']


def test_route_vias_supplement_each_corner_without_replacing_rc_or_existing_vias():
    from flow_ppa_handoff import supplement_vias
    corner = '''LAYER Metal1
 RESISTANCE RPERSQ 9 ;
END Metal1
VIA existing DEFAULT
 LAYER Via1 ;
 RECT 0 0 1 1 ;
END existing
END LIBRARY
'''
    route = '''LAYER Metal1
 RESISTANCE RPERSQ 2 ;
END Metal1
VIA existing DEFAULT
 LAYER Via1 ;
 RECT 0 0 2 2 ;
END existing
VIA routed_via
 LAYER Via4 ;
 RECT 0 0 3 3 ;
END routed_via
END LIBRARY
'''
    merged = supplement_vias(corner, route)
    assert 'RPERSQ 9' in merged and 'RPERSQ 2' not in merged
    assert 'RECT 0 0 1 1' in merged and 'RECT 0 0 2 2' not in merged
    assert merged.count('VIA routed_via') == 1
    assert merged.index('END routed_via') < merged.index('END LIBRARY')
    assert supplement_vias(merged, route) == merged


@pytest.mark.parametrize('changes,expected', [
    ({}, 'better'),
    ({'setup': 1}, 'better'),
    ({'hold': 0}, 'better'),
    ({'hold': None}, 'better'),
    ({'area': 100}, 'not better'),
    ({'power': .01}, 'not better'),
    ({'setup': .5}, 'not better'),
    ({'all_pass': False, 'hold': -.01}, 'not better'),
    ({'baseline_clean': False}, 'NOT_MEASURED'),
    ({'power': None}, 'NOT_MEASURED'),
])
def test_level3_overall_requires_area_power_and_setup_but_does_not_score_hold(tmp_path, changes, expected):
    settings = {'PDK': 'process', 'STD_CELL_LIBRARY': 'cells',
                'CLOCK_PERIOD': 20, 'STA_CORNERS': ['nominal']}

    def trial(name, area, power, setup, hold, clean=True):
        return {'name': name, 'project': str(tmp_path / name), 'all_pass': clean,
                'resolved_settings': settings, 'violation_metrics': {},
                'metrics': {'design__instance__area': area, 'power__total': power,
                            'timing__setup__ws': setup, 'timing__hold__ws': hold},
                'rows': [{'name': 'final_electrical_analysis', 'status': 'PASS' if clean else 'FAIL'}]}

    reference = trial('reference', 120, .02, 1, .2)
    adopted = trial('adopted', changes.get('area', 90), changes.get('power', .009),
                    changes.get('setup', 2), changes.get('hold', .09), changes.get('all_pass', True))
    baseline = trial('native', 100, .01, 1, .1, changes.get('baseline_clean', True))
    baseline.update(backend='librelane', native_settings={'SYNTH_STRATEGY': 'AREA 2'})
    report = {'variants': [reference, adopted, baseline], 'native_searches': [],
              'weights': native.objective_weights(tmp_path)}
    result = native.finish_report(report, {'variants': [reference, adopted], 'selected': 'adopted',
                                          'selected_project': adopted['project']}, tmp_path)
    comparison = result['comparison_to_baseline']
    assert comparison['overall'] == expected
    assert result['selected_project'] == adopted['project']
    if changes.get('baseline_clean', True):
        hold = comparison['metrics']['hold_slack']
        value = adopted['metrics']['timing__hold__ws']
        status = 'NOT_MEASURED' if value is None else 'met' if value >= 0 else 'not met'
        assert hold == {'adopted': value, 'baseline': .1,
                        'adopted_status': status, 'baseline_status': 'met'}
        rendered = (tmp_path / 'RESULT.md').read_text()
        assert f'adopted {status} / baseline met' in rendered
        assert 'wins on hold slack' not in rendered
    else:
        assert result['baseline'] is None


def test_orfs_make_consumes_resolved_librelane_path_values(tmp_path):
    rtl, include = tmp_path / 'rtl/top.v', tmp_path / 'rtl'
    text = tuner.make_config({'DESIGN_NAME': 'unit', 'VERILOG_FILES': [rtl],
                              'VERILOG_INCLUDE_DIRS': [include], 'DIE_AREA': None,
                              'MAX_FANOUT_CONSTRAINT': None}, 'process', tmp_path / 'clock.sdc')
    assert f'export VERILOG_FILES = {rtl}\n' in text
    assert f'export VERILOG_INCLUDE_DIRS = {include}\n' in text
    assert 'DIE_AREA' not in text
    assert 'SYNTH_MAX_FANOUT' not in text
