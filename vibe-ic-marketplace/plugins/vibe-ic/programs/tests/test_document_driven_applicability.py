"""ECO/SPICE/safety declarations and the pad-ring electrical obligation."""
import json
import pytest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine


def features(project, fields, route='shippable_gds'):
    path = project / 'phase1/generated_docs/L9_PHYSICAL.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'fields': fields}))
    return engine.design_features(project, {'delivery_target': route}, engine.read_json(engine.TABLE))


def test_ic_does_not_imply_eco_spice_or_safety(tmp_path):
    f = features(tmp_path, {})
    assert not f['requires_spares'] and not f['requires_spice']
    assert not f['requires_functional_safety']
    assert f['requires_perc']


def test_declared_eco_spice_and_asil_select_their_rows(tmp_path):
    f = features(tmp_path, {'eco_readiness': True, 'post_layout_spice_required': True, 'asil': 'B'})
    assert f['requires_spares'] and f['requires_spice'] and f['requires_functional_safety']


def test_safety_flag_without_asil_does_not_impose_asil_d(tmp_path):
    assert not features(tmp_path, {'requires_functional_safety': True})['requires_functional_safety']


def test_pad_ring_obligation_cannot_be_disabled_by_an_extracted_flag(tmp_path):
    assert features(tmp_path, {'pad_ring': True, 'requires_perc': False})['requires_perc']


def test_cvc_zero_does_not_claim_unmeasured_esd_latchup(tmp_path):
    table = engine.read_json(engine.TABLE)
    row = next(r for r in table['steps'] if r['name'] == 'final_perc_esd_and_latch_up')
    f = features(tmp_path, {})
    checks = engine.measure(row['checks'], {'cvc_electrical_errors': 0}, {}, f, tmp_path)
    tool = engine.ToolResult(True, 0, native_steps=[{'ran': True, 'exit_code': 0, 'status': 'PASS'}])
    assert engine.evaluate(tool, checks) == 'NOT_MEASURED'
    checks = engine.measure(row['checks'], {'cvc_electrical_errors': 3}, {}, f, tmp_path)
    assert engine.evaluate(tool, checks) == 'FAIL'


def test_explicit_eco_opt_out_does_not_select_spare_step(tmp_path):
    table = engine.read_json(engine.TABLE)
    f = features(tmp_path, {'eco_readiness': {'required': False, 'min_spare_cells': 5}})
    assert not f['requires_spares']
    row = next(r for r in table['steps'] if r['name'] == 'spare_cells_and_eco_preparation')
    assert not engine.predicate(row['when'], f)


@pytest.mark.parametrize('required', [False, True])
@pytest.mark.parametrize('target', ['shippable_gds', 'ip_hardmacro'])
def test_eco_declaration_decides_actual_step_selection(tmp_path, required, target):
    table = engine.read_json(engine.TABLE)
    f = features(tmp_path, {'eco_readiness': {'required': required, 'min_spare_cells': 5}}, target)
    name = 'spare_cells_and_eco_preparation'
    route = {'delivery_target': target, 'entry_step': name, 'verify_through': name}
    selected = engine.select_steps(table, route, f, None, None)
    assert [r['name'] for r in selected] == ([name] if required else [])


def test_declared_native_profiles_keep_current_zero_defect_checks(tmp_path):
    table = engine.read_json(engine.TABLE)
    f = features(tmp_path, {'eco_readiness': {'required': True, 'min_spare_cells': 5},
                           'post_layout_spice_required': True})
    expected = {
        'spare_cells_and_eco_preparation': ({'spare_tie_connectivity_errors',
            'spare_planned_mismatch', 'vibeic__spare__pg__unconnected'}, 'VibeIC.SpareCells'),
        'post_layout_spice_correlation': ({'spice_setup_violations'}, 'VibeIC.SpiceCorrelation'),
        'final_perc_esd_and_latch_up': ({'cvc_electrical_errors', 'final_perc_latchup_errors'},
                                      'VibeIC.ElectricalRules'),
    }
    for name, (metrics, tool) in expected.items():
        row = next(r for r in table['steps'] if r['name'] == name)
        assert engine.predicate(row['when'], f)
        assert tool in engine.choose_tool(row['tool'], f)['steps']
        active = {c['metric']: (c['operator'], c['limit']) for c in row['checks']
                  if engine.predicate(c.get('when', 'always'), f)}
        assert {metric: active[metric] for metric in metrics} == {metric: ('==', 0) for metric in metrics}


@pytest.mark.parametrize('route,fields,expected', [
    ('ip_hardmacro', {}, False),
    ('ip_hardmacro', {'package_interface': True}, True),
    ('shippable_gds', {}, True),
])
def test_bond_pad_observations_need_a_bond_interface(tmp_path, route, fields, expected):
    row = next(r for r in engine.read_json(engine.TABLE)['steps']
               if r['name'] == 'final_physical_verification')
    f = features(tmp_path, fields, route)
    tool = engine.choose_tool(row['tool'], f)
    assert ('VibeIC.BondPadGuidelines' in tool['steps']) is expected
    observations, _ = engine.report_observations(row, tmp_path, engine.ToolResult(), {}, f, tmp_path)
    names = {item['metric'] for item in observations}
    bond = {'bond_pad_wedge', 'bond_pad_ball', 'bond_pad_bump'}
    assert names == ({'floating_wells'} | bond if expected else {'floating_wells'})
    assert {'Checker.MagicDRC', 'Checker.KLayoutDRC', 'VibeIC.WellSoftConnections',
            'Checker.IllegalOverlap', 'Checker.LVS'} <= set(tool['steps'])
    checks = engine.profile_checks(row, tool, f)
    assert len(checks) == 6
    metrics = {check['metric']: check['limit'] for check in checks}
    metrics['design__lvs_error__count'] += 1
    assert any(item['status'] == 'FAIL' for item in engine.measure(checks, metrics, {}, f, tmp_path))
