"""ECO/SPICE/safety declarations and the pad-ring electrical obligation."""
import json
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
