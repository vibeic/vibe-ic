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


def test_document_pins_do_not_freeze_undeclared_floorplan(tmp_path):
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
    declarations = tmp_path / 'phase1/generated_docs/L19_CONSTRAINTS_PDK.json'
    declarations.parent.mkdir(parents=True)
    declarations.write_text(json.dumps({'fields': {'constraint_declarations': [
        {'kind': 'flow_setting', 'token': 'PL_TARGET_DENSITY_PCT', 'value': 50},
        {'kind': 'flow_setting', 'token': 'GRT_ADJUSTMENT', 'value': .4}]}}))
    shipped['_FR_LAYER_ADJUST'] = {'type': 'float', 'minmax': [.1, .3]}
    result, removed = tuner.pinned_space(tmp_path, {'DIE_AREA': [0, 0, 20, 20]}, shipped, 'constraint.sdc')
    assert not {'CORE_UTILIZATION', 'CORE_ASPECT_RATIO', 'PLACE_DENSITY_LB_ADDON', '_FR_LAYER_ADJUST'} & result.keys()


@pytest.mark.parametrize('pdk,sky_value,allowed,density_free', [
    ('sky130A', '35-45%(Plugin 自選範圍)', list(range(35, 46)), True),
    ('gf180mcuD', '35-45%(Plugin 自選範圍)', list(range(30, 41)), False),
    ('sky130A', 40, None, True),
])
def test_native_search_preserves_document_ranges_and_pdk_scopes(tmp_path, pdk, sky_value, allowed, density_free):
    declarations = tmp_path / 'phase1/generated_docs/L19_CONSTRAINTS_PDK.json'
    declarations.parent.mkdir(parents=True)
    declarations.write_text(json.dumps({'fields': {'constraint_declarations': [
        {'kind': 'flow_setting', 'token': 'FP_CORE_UTIL', 'value': sky_value, 'scope': 'SKY130'},
        {'kind': 'flow_setting', 'token': 'FP_CORE_UTIL', 'value': '30-40%', 'scope': 'GF180MCU'},
        {'kind': 'flow_setting', 'token': 'PL_TARGET_DENSITY', 'value': '預設', 'scope': 'SKY130'},
        {'kind': 'flow_setting', 'token': 'PL_TARGET_DENSITY', 'value': .5, 'scope': 'GF180MCU'},
    ]}}))
    shipped = {'CORE_UTILIZATION': {'type': 'int', 'minmax': [20, 50], 'step': 1},
               'CORE_ASPECT_RATIO': {'type': 'float', 'minmax': [.5, 2], 'step': 0},
               'PLACE_DENSITY_LB_ADDON': {'type': 'float', 'minmax': [0, .2], 'step': 0},
               '_SDC_CLK_PERIOD': {'type': 'float', 'minmax': [1, 20], 'step': 0}}
    result, removed = tuner.pinned_space(tmp_path, {'PDK': pdk, 'CLOCK_PERIOD': 10}, shipped, 'reference.sdc')
    if allowed is None:
        assert 'CORE_UTILIZATION' not in result
    else:
        assert list(range(*result['CORE_UTILIZATION']['minmax'], result['CORE_UTILIZATION']['step'])) == allowed
        assert result['CORE_UTILIZATION']['type'] == shipped['CORE_UTILIZATION']['type']
    assert result['CORE_ASPECT_RATIO'] == shipped['CORE_ASPECT_RATIO']
    assert ('PLACE_DENSITY_LB_ADDON' in result) == density_free
    assert '_SDC_CLK_PERIOD' in removed
    assert result['_SDC_FILE_PATH'] == 'reference.sdc'
    assert shipped['CORE_UTILIZATION']['minmax'] == [20, 50]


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


@pytest.mark.parametrize('queued', [False, True])
@pytest.mark.parametrize('explicit', [False, True])
def test_ip_search_shares_reference_sdc_locally_and_through_spool(tmp_path, monkeypatch, queued, explicit):
    import flow_ppa_spool as spool

    project = tmp_path / 'reference'
    floorplan = project / 'steps/floorplan/native'
    floorplan.mkdir(parents=True)
    text = ('create_clock -name i_clk -period 10 [get_ports i_clk]\n'
            'set_input_delay 2 -clock i_clk [get_ports i_rst]\n'
            'set_output_delay 2 -clock i_clk [get_ports o_gpio]\n'
            'set_clock_uncertainty 0.25 [get_clocks i_clk]\n'
            'set_load 0.0334 [all_outputs]\n')
    sdc = floorplan / 'reference.sdc'
    sdc.write_text(text)
    (floorplan / 'state_out.json').write_text(json.dumps({'sdc': str(sdc)}))
    cts = project / 'steps/cts/native'
    cts.mkdir(parents=True)
    routed = cts / 'clock-tree.sdc'
    routed.write_text(text + 'set_propagated_clock [all_clocks]\n')
    (cts / 'state_out.json').write_text(json.dumps({'sdc': str(routed)}))
    reports = project / 'reports'
    reports.mkdir()
    (reports / 'flow_engine.json').write_text(json.dumps({
        'route': {'delivery_target': 'ip_hardmacro'},
        'steps': [{'native_steps': [{'name': 'OpenROAD.Floorplan', 'ran': True,
            'exit_code': 0, 'reports': str(floorplan)}, {'name': 'OpenROAD.CTS',
            'ran': True, 'exit_code': 0, 'reports': str(cts)}]}]}))
    settings = {'DESIGN_NAME': 'reference', 'PDK': 'process', 'CLOCK_PERIOD': 10}
    if explicit:
        custom = project / 'input.sdc'
        text += 'set_false_path -from [get_ports i_rst]\n'
        custom.write_text(text)
        settings.update(PNR_SDC_FILE=str(custom), SIGNOFF_SDC_FILE=str(custom))
    (project / 'config.json').write_text(json.dumps(settings))
    monkeypatch.setattr(native, 'build_native_config', lambda p, **kw:
                        json.loads((p / 'config.json').read_text()))
    monkeypatch.setattr(flow_config, 'create_native_flow', lambda kind, config, **kw:
                        SimpleNamespace(config=SimpleNamespace(to_raw_dict=lambda: dict(config))))
    calls = []

    def check(backend, config):
        assert config.get('PNR_SDC_FILE')
        assert config.get('SIGNOFF_SDC_FILE') == config['PNR_SDC_FILE']
        assert Path(config['PNR_SDC_FILE']).read_text() == text
        calls.append(backend)

    def librelane(p, output, config, **kw):
        check('librelane', config)
        return {'backend': 'librelane', 'state': 'FAILED'}

    def orfs(p, output, config, **kw):
        check('orfs', config)
        assert config['PNR_SDC_FILE'] == kw['document_config']['PNR_SDC_FILE']
        assert kw['samples'] == 150
        return {'backend': 'orfs', 'state': 'NOT_MEASURED', 'trials': []}

    monkeypatch.setattr(native, 'librelane_search', librelane)
    monkeypatch.setattr(tuner, 'run', orfs)
    if queued:
        job = spool.publish(project, tmp_path / 'outbox', ('native-level3', {}),
            cpus=2, flow_args=(), level=3, image='eda:unit', entry_level=3)
        assert spool.worker(tmp_path / 'outbox' / job) == 0
    else:
        native.search_native(project, tmp_path / 'output', cpus=2, samples=150)
    assert calls == ['librelane', 'orfs']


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
        {'backend': 'orfs', 'state': 'COMPLETE', 'requested_samples': 150, 'selected_trial': 'clean', 'trials': [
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


@pytest.mark.parametrize('dies,delta', [((26000.0, 26360.1), '+1.38%'), ((None, 26360.1), 'NOT_MEASURED')])
def test_level3_reports_the_die_footprint_without_scoring_it(tmp_path, dies, delta):
    settings = {'PDK': 'process', 'STD_CELL_LIBRARY': 'cells',
                'CLOCK_PERIOD': 20, 'STA_CORNERS': ['nominal']}

    def trial(name, area, die):
        metrics = {'design__instance__area': area, 'power__total': .01,
                   'timing__setup__ws': 1, 'timing__hold__ws': .1}
        if die is not None:
            metrics['design__die__area'] = die
        return {'name': name, 'project': str(tmp_path / name), 'all_pass': True,
                'resolved_settings': settings, 'violation_metrics': {}, 'metrics': metrics,
                'rows': [{'name': 'final_electrical_analysis', 'status': 'PASS'}]}

    adopted, baseline = trial('adopted', 90, dies[0]), trial('native', 100, dies[1])
    baseline.update(backend='librelane', native_settings={'SYNTH_STRATEGY': 'AREA 2'})
    report = {'variants': [adopted, baseline], 'native_searches': [],
              'weights': native.objective_weights(tmp_path)}
    result = native.finish_report(report, {'variants': [adopted], 'selected': 'adopted',
                                          'selected_project': adopted['project']}, tmp_path)
    comparison = result['comparison_to_baseline']
    assert comparison['metrics']['die_area'] == {'adopted': dies[0], 'baseline': dies[1],
                                                 'baseline_delta_pct': delta}
    assert 'verdict' not in comparison['metrics']['die_area']
    assert '| Die area, macro footprint (µm²) |' in (tmp_path / 'RESULT.md').read_text()


def test_orfs_make_consumes_resolved_librelane_path_values(tmp_path):
    rtl, include = tmp_path / 'rtl/top.v', tmp_path / 'rtl'
    text = tuner.make_config({'DESIGN_NAME': 'unit', 'VERILOG_FILES': [rtl],
                              'VERILOG_INCLUDE_DIRS': [include], 'DIE_AREA': None,
                              'MAX_FANOUT_CONSTRAINT': None}, 'process', tmp_path / 'clock.sdc')
    assert f'export VERILOG_FILES = {rtl}\n' in text
    assert f'export VERILOG_INCLUDE_DIRS = {include}\n' in text
    assert 'DIE_AREA' not in text
    assert 'SYNTH_MAX_FANOUT' not in text


def test_chip_baseline_shares_adopted_boundary_without_trial_knobs(tmp_path, monkeypatch):
    import flow_ppa_chip as chip
    reference, adopted, output = [tmp_path / name for name in ('reference', 'adopted', 'native')]
    for project in (reference, adopted):
        (project / 'reports').mkdir(parents=True)
        (project / 'reports/flow_engine.json').write_text(json.dumps({'route': {'delivery_target': 'gds'}}))
        (project / 'input').mkdir()
        (project / 'input/prompt.md').write_text('original input')
    boundary = adopted / 'work/flow/chip'
    boundary.mkdir(parents=True)
    (boundary / 'wrapper.v').write_text('module chip; endmodule')
    (boundary / 'constraints.sdc').write_text('create_clock -period 20 [get_ports clk]')
    settings = {'DESIGN_NAME': 'unit_chip', 'VERILOG_FILES': [str(boundary / 'wrapper.v')],
                'DIE_AREA': [0, 0, 500, 500], 'CORE_AREA': [100, 100, 400, 400],
                'PAD_NORTH': ['clock_pad'], 'PNR_SDC_FILE': str(boundary / 'constraints.sdc'),
                'SYNTH_STRATEGY': 'AREA 2', 'CTS_CLK_MAX_WIRE_LENGTH': 77}
    (boundary / 'config.json').write_text(json.dumps(settings))
    (adopted / 'work/flow/native_overrides.json').write_text(json.dumps({'SYNTH_STRATEGY': 'AREA 2'}))
    assert chip.baseline_input(reference, adopted, output) == output
    assert not (output / 'work/flow/native_overrides.json').exists()
    monkeypatch.setattr(chip, 'build_config', lambda project, **kw: {
        'CLOCK_PERIOD': 20, 'PDN_CORE_RING': True, 'PDN_CORE_VERTICAL_LAYER': 'Metal4',
        'PDN_CORE_HORIZONTAL_LAYER': 'Metal5'})
    result = chip.baseline_config(output)
    assert result['PAD_NORTH'] == ['clock_pad']
    assert result['DIE_AREA'] == settings['DIE_AREA']
    assert result['CORE_AREA'] == settings['CORE_AREA']
    assert Path(result['PNR_SDC_FILE']).read_text() == (boundary / 'constraints.sdc').read_text()
    assert Path(result['VERILOG_FILES'][0]).read_text() == (boundary / 'wrapper.v').read_text()
    assert not {'SYNTH_STRATEGY', 'CTS_CLK_MAX_WIRE_LENGTH'} & result.keys()
    assert not {'PDN_CORE_VERTICAL_LAYER', 'PDN_CORE_HORIZONTAL_LAYER'} & result.keys()
    assert result['CLOCK_PERIOD'] == 20 and result['PDN_CORE_RING']


@pytest.mark.parametrize('delivery,kind', [('gds', 'Chip'), ('shippable_gds', 'Chip'),
    ('foundry_handoff', 'Chip'), ('ip_hardmacro', 'Classic')])
def test_native_route_selects_chip_or_block_for_both_searches(tmp_path, monkeypatch, delivery, kind):
    import flow_ppa_chip as chip
    (tmp_path / 'reports').mkdir()
    (tmp_path / 'reports/flow_engine.json').write_text(json.dumps({'route': {'delivery_target': delivery}}))
    settings = {'PDK': 'process'}
    monkeypatch.setattr(chip, 'baseline_config', lambda project: settings)
    monkeypatch.setattr(native, 'build_native_config', lambda *a, **kw: settings)
    calls = []
    def owner(flow_kind, config, **kwargs):
        calls.append(flow_kind)
        return SimpleNamespace(config=SimpleNamespace(to_raw_dict=lambda: settings))
    monkeypatch.setattr(flow_config, 'create_native_flow', owner)
    def lane(*args, flow_kind, **kwargs):
        calls.append(flow_kind)
        return {'backend': 'librelane', 'state': 'FAILED', 'source': None}
    monkeypatch.setattr(native, 'librelane_search', lane)
    def orfs(*args, chip, **kwargs):
        calls.append(chip)
        return {'backend': 'orfs', 'state': 'COMPLETE', 'trials': []}
    monkeypatch.setattr(tuner, 'run', orfs)
    native.search_native(tmp_path, tmp_path / 'out', cpus=2, samples=3)
    assert calls == [kind, kind, kind == 'Chip']


def test_orfs_fixed_chip_keeps_hooks_and_uses_only_explicit_geometry(tmp_path):
    from decimal import Decimal
    text = tuner.make_config({'DESIGN_NAME': 'unit_chip', 'VERILOG_FILES': ['wrapper.v'],
        'STD_CELL_LIBRARY': 'gf180mcu_fd_sc_mcu9t5v0', 'DEFAULT_CORNER': 'nom_tt_025C_5v00',
        'DIE_AREA': tuple(map(Decimal, (0, 0, 500, 500))), 'CORE_AREA': [100, 100, 400, 400],
        'FP_CORE_UTIL': 40, 'CORE_UTILIZATION': 50, 'CORE_ASPECT_RATIO': 1},
        'gf180', 'chip.sdc', chip_inputs={'FOOTPRINT_TCL': 'pad.tcl',
            'GLOBAL_CONNECT_TCL': 'global.tcl', 'PDN_TCL': 'pdn.tcl',
            'ADDITIONAL_LEFS': 'pads.lef', 'ADDITIONAL_LIBS': 'pads.lib', 'ADDITIONAL_GDS': 'pads.gds'})
    assert 'CORE_UTILIZATION' not in text and 'CORE_ASPECT_RATIO' not in text
    assert 'export CORNER = BC\n' in text
    assert 'export DIE_AREA = 0 0 500 500\n' in text
    assert 'export FOOTPRINT_TCL = pad.tcl\n' in text
    assert 'export PDN_TCL = pdn.tcl\n' in text
    assert 'export ADDITIONAL_LIBS = pads.lib\n' in text


def test_autotuner_uses_the_images_runtime_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(tuner, 'source_root', lambda: tmp_path / 'orfs')
    monkeypatch.setattr(tuner.shutil, 'which', lambda name: '/image/autotuner-python' if name == 'autotuner-python' else None)
    def probe(argv, log, **kwargs):
        assert argv[0] == '/image/autotuner-python'
        Path(log).write_text('ModuleNotFoundError: image runtime unavailable\n')
        return {'exit_code': 1}
    result = tuner.run(tmp_path, tmp_path / 'out', {}, cpus=1, command=probe)
    assert result['state'] == 'NOT_MEASURED'
    assert 'image runtime unavailable' in result['reason']


def test_gf180_chip_search_uses_declared_pdk_timing_models(tmp_path, monkeypatch):
    import sys
    import types
    import flow_ppa_chip as chip

    class Toolbox:
        def __init__(self, path):
            pass

        def filter_views(self, config, views):
            return views[config['DEFAULT_CORNER']]

    common = types.ModuleType('librelane.common')
    common.Toolbox = Toolbox
    common.TclUtils = SimpleNamespace(escape=str)
    common.get_script_dir = lambda: '/native/scripts'
    tclstep = types.ModuleType('librelane.steps.tclstep')
    tclstep.TclStep = SimpleNamespace(value_to_tcl=str)
    for name in ('librelane', 'librelane.steps'):
        module = types.ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setitem(sys.modules, 'librelane.common', common)
    monkeypatch.setitem(sys.modules, 'librelane.steps.tclstep', tclstep)
    corners = ['nom_ff_n40C_5v50', 'nom_tt_025C_5v00', 'nom_ss_125C_4v50']
    config = {'PDK': 'gf180mcuD', 'DEFAULT_CORNER': corners[1], 'STA_CORNERS': corners,
              'LIB': {corner: [Path('/declared') / (corner + '.lib')] for corner in corners},
              'PAD_LIBS': {corner: [Path('/pads') / (corner + '.lib')] for corner in corners}}
    sdc = tmp_path / 'shared.sdc'
    sdc.write_text('create_clock -period 24 [get_ports clk]\n')
    config['PNR_SDC_FILE'] = str(sdc)
    values = chip.orfs_inputs(config, tmp_path)
    for native, corner in zip(('BC', 'TC', 'WC'), corners):
        assert values[native + '_LIB_FILES'] == str(Path('/declared') / (corner + '.lib'))
    assert values['ADDITIONAL_LIBS'] == '/pads/nom_ff_n40C_5v50.lib'
    text = tuner.make_config({**config, 'DESIGN_NAME': 'unit_chip', 'VERILOG_FILES': ['unit.v']},
                             'gf180', 'shared.sdc', chip_inputs=values)
    assert 'export BC_LIB_FILES = /declared/nom_ff_n40C_5v50.lib\n' in text
    for hook in ('POST_CTS_TCL', 'POST_GLOBAL_ROUTE_TCL', 'PRE_FINAL_REPORT_TCL'):
        script = Path(values[hook])
        assert script.is_file() and 'read_current_sdc' in script.read_text()
    assert str(sdc) in (tmp_path / 'chip-settings.tcl').read_text()
    assert sdc.read_text() == 'create_clock -period 24 [get_ports clk]\n'


def test_native_autotuner_selection_is_read_from_its_saved_best_file(tmp_path):
    (tmp_path / 'autotuner-best-selected.json').write_text('{"best_result": 123}')
    trials = [{'name': 'variant-other', 'native_result': {'trial_id': 'other', 'metric': 1}},
              {'name': 'variant-selected', 'native_result': {'trial_id': 'selected', 'metric': 123}}]
    name, source = tuner.selected_trial(tmp_path, trials)
    assert name == 'variant-selected'
    assert Path(source).name == 'autotuner-best-selected.json'


@pytest.mark.parametrize('samples,state,selected_clean,selection,expected', [
    (3, 'COMPLETE', True, 'chosen', None),
    (150, 'FAILED', True, 'chosen', None),
    (150, 'COMPLETE', True, None, None),
    (150, 'COMPLETE', False, 'chosen', None),
    (150, 'COMPLETE', True, 'chosen', 'orfs-chosen'),
    (200, 'COMPLETE', True, 'chosen', 'orfs-chosen'),
])
def test_only_full_native_selected_result_can_supply_orfs_best(tmp_path, samples, state,
                                                               selected_clean, selection, expected):
    settings = {'PDK': 'process', 'STD_CELL_LIBRARY': 'cells', 'CLOCK_PERIOD': 20,
                'STA_CORNERS': ['nominal']}
    def trial(name, area, clean=True):
        return {'name': name, 'project': str(tmp_path / name), 'all_pass': clean,
                'rows': [{'name': 'final_electrical_analysis', 'status': 'PASS' if clean else 'FAIL'}],
                'resolved_settings': settings, 'violation_metrics': {}, 'native_settings': {},
                'metrics': {'design__instance__area': area, 'power__total': .01,
                            'timing__setup__ws': 1, 'timing__hold__ws': .1}}
    reference, adopted = trial('reference', 110), trial('adopted', 95)
    chosen, other = trial('orfs-chosen', 100, selected_clean), trial('orfs-other', 80)
    chosen['backend'] = other['backend'] = 'orfs'
    report = {'variants': [reference, adopted, chosen, other],
              'native_searches': [{'backend': 'orfs', 'state': state,
                  'requested_samples': samples, 'selected_trial': selection, 'trials': []}],
              'weights': native.objective_weights(tmp_path)}
    result = native.finish_report(report, {'variants': [reference, adopted], 'selected': 'adopted',
        'selected_project': adopted['project']}, tmp_path)
    assert (result['baseline']['name'] if result['baseline'] else None) == expected
    assert result['selected'] == 'adopted'
    assert len(result['variants']) == 4
    assert result['variants'][-1]['all_pass']  # Measurements survive even when not the tool's selection.
    if samples < tuner.DEFAULT_SAMPLES or state != 'COMPLETE':
        assert 'probe' in (tmp_path / 'RESULT.md').read_text()
    if expected is None:
        assert result['comparison_to_baseline']['overall'] == 'NOT_MEASURED'


@pytest.mark.parametrize("name", ["compute_tile", "control_tile"])
def test_ppa_clone_preserves_authored_child_sources_without_prior_run_state(tmp_path, name):
    source, clone = tmp_path / "source", tmp_path / "clone"
    child = Path("work/flow/children") / name
    inputs = {
        Path("input/docs/design.md"): "Original design requirements.",
        Path("phase2/stage1/rtl/wrapper.v"): "module wrapper; endmodule\n",
        child / "phase2/stage1/rtl/tile.v": "module tile; endmodule\n",
        child / "work/flow/native_overrides.json": json.dumps({"CTS_SINK_CLUSTERING_SIZE": 6}),
        child / "phase2/stage1/sim_professional" / name / "expert_reference_tb.py":
            "def expected(value): return value + 1\n",
    }
    runtime = [Path("reports/flow_engine.json"), Path("steps/native/state_out.json"),
               child / "run_old/steps/native/state_out.json",
               child / "run_old/work/flow/native_overrides.json",
               child / "work/flow/state_out.json", child / "reports/flow_engine.json"]
    for path, text in {**inputs, **dict.fromkeys(runtime, "stale runtime output")}.items():
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    native.copy_project(source, clone)
    for path, text in inputs.items():
        assert (clone / path).is_file(), f"PPA clone lost authored input {path}"
        assert (clone / path).read_text() == text
    assert not any((clone / path).exists() for path in runtime)
    import runpy
    hook = clone / child / "phase2/stage1/sim_professional" / name / "expert_reference_tb.py"
    assert runpy.run_path(str(hook))["expected"](7) == 8


def test_ppa_clone_retains_authored_hook_origin_without_old_power_commands(tmp_path):
    source, clone = tmp_path / "source", tmp_path / "clone"
    record = source / "work/flow/macro_power_source.json"
    record.parent.mkdir(parents=True)
    origin = {"generated": str(source / "reports/old/macro_power.tcl"),
              "root": {"OPENROAD_POST_READ_TCL_FILE": str(source / "user_hook.tcl")}}
    record.write_text(json.dumps(origin))
    old = source / "reports/old/macro_power.tcl"
    old.parent.mkdir(parents=True)
    old.write_text("error STALE_POWER_MUST_NOT_RUN\n")
    native.copy_project(source, clone)
    assert json.loads((clone / record.relative_to(source)).read_text()) == origin
    assert not (clone / "reports").exists()
