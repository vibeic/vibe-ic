"""Design and delivery applicability through the real editable step table."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import flow_engine as engine
import flow_native_adapters as adapters
from test_macro_native_view_reads import package as macro_package


def row(name):
    return next(item for item in engine.read_json(engine.TABLE)['steps'] if item['name'] == name)


@pytest.mark.parametrize('target,safety,expected', [
    ('rtl', False, []),
    ('ip_hardmacro', False, ['submission_and_implementation_interface', 'pdk_library_deck_and_tool_use_qualification']),
    ('shippable_gds', True, ['submission_and_implementation_interface', 'pdk_library_deck_and_tool_use_qualification', 'functional_safety_plan_and_tool_confidence']),
])
def test_early_rows_follow_design_scope(tmp_path, target, safety, expected):
    table = engine.read_json(engine.TABLE)
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L1_DATASHEET.json').write_text(json.dumps({'requires_functional_safety': safety, **({'asil': 'B'} if safety else {})}))
    route = {'entry_step': 'requirements_and_delivery_route', 'verify_through': 'functional_safety_plan_and_tool_confidence', 'delivery_target': target}
    features = engine.design_features(tmp_path, route, table)
    chosen = engine.select_steps(table, route, features, 'submission_and_implementation_interface', None)
    assert [item['name'] for item in chosen] == expected


def test_selected_safety_without_tool_is_visible(tmp_path):
    safety = row('functional_safety_plan_and_tool_confidence')
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L1_DATASHEET.json').write_text(json.dumps({'requires_functional_safety': True, 'asil': 'B'}))
    table = engine.read_json(engine.TABLE)
    route = {'entry_step': 'requirements_and_delivery_route', 'verify_through': safety['name'], 'delivery_target': 'ip_hardmacro'}
    result = engine.run(tmp_path, table=table, route=route, from_name=safety['name'])
    assert result['selected'] == 1
    assert result['steps'][0]['status'] == 'NOT_MEASURED'
    assert 'not available' in result['steps'][0]['detail'] or 'adapted' in result['steps'][0]['detail']
    omitted = next(item for item in result['not_selected'] if item['name'] == 'mixed_signal_signoff')
    assert omitted['condition'] == 'mixed'
    assert omitted['features'] == {'mixed': False}


@pytest.mark.parametrize('target', ['ip_hardmacro', 'shippable_gds'])
def test_document_only_physical_delivery_needs_no_absence_answer(tmp_path, target):
    result = adapters.execute(tmp_path, tmp_path / 'step', {'adapter': 'physical_declarations'}, {'delivery_target': target})
    assert engine.evaluate(engine.ToolResult(**result), []) == 'PASS'
    if target == 'ip_hardmacro':
        assert result['metrics'] == {'slot_owed': False, 'pad_ring_owed': False, 'die_outputs_owed': False}
    else:
        assert result['metrics']['operator_template_present'] is False


def test_bought_slot_hard_ip_still_fails(tmp_path):
    path = tmp_path / 'input/step_0_5ic_answers.json'
    path.parent.mkdir()
    path.write_text(json.dumps({'answers': {'deliverable': 'HARDMACRO'},
        'answer_provenance': {'deliverable': {'answered_by': 'owner', 'citation': 'Deliver a hard macro IP.'}},
        'operator_template': {'slot': 'neutral_slot'}}))
    result = adapters.execute(tmp_path, tmp_path / 'step', {'adapter': 'physical_declarations'}, {'delivery_target': 'ip_hardmacro'})
    assert engine.evaluate(engine.ToolResult(**result), []) == 'FAIL'
    assert 'bought shuttle slot' in result['detail']




def _technology_project(tmp_path, monkeypatch):
    root = tmp_path / 'pdk'
    root.mkdir()
    monkeypatch.setenv('VIBEIC_LIBRELANE_PDK_ROOT', str(root))
    monkeypatch.delenv('VIBEIC_EDA_IMAGE', raising=False)
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields': {'pdk_target': 'sky130A'}}))
    config = tmp_path / 'phase3/librelane/config.json'
    config.parent.mkdir(parents=True)
    config.write_text('{}')
    return root, config


def test_native_technology_conflict_is_a_failure_without_context_or_image(tmp_path, monkeypatch):
    import flow109_technology_qualification as technology

    root, config = _technology_project(tmp_path, monkeypatch)
    reason = 'Native configuration rejects an unreadable library'
    with patch.object(technology, '_resolve', side_effect=ValueError(reason)) as native:
        result = technology.execute(tmp_path, tmp_path / 'step')
    native.assert_called_once_with(config, root, pdk='sky130A', project=tmp_path)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'FAIL'
    assert result['ran'] and result['exit_code'] == 1
    assert result['detail'] == reason


def test_document_operator_template_runs_both_existing_producers(tmp_path):
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    template = tmp_path / 'operator'
    template.mkdir()
    (template / 'neutral.json').write_text(json.dumps({'name': 'neutral_slot',
        'DIE_AREA': [0, 0, 600, 700], 'PAD_NORTH': ['signal_a']}))
    (docs / 'L1_DATASHEET.json').write_text(json.dumps({'operator_template': {
        'path': str(template), 'slot': 'neutral_slot'}}))
    result = adapters.execute(tmp_path, tmp_path / 'step', {'adapter': 'physical_declarations'}, {'delivery_target': 'shippable_gds'})
    assert engine.evaluate(engine.ToolResult(**result), []) == 'PASS', result
    report = engine.read_json(tmp_path / 'reports/phase1/submission_template.json')
    assert report['ingest']['declared_slot'] == 'neutral_slot'
    assert list((tmp_path / 'input/submission_template/slots').glob('*.yaml'))
    assert (tmp_path / 'input/submission_template/tapeout_declaration.json').is_file()


def test_declared_missing_operator_template_is_not_measured(tmp_path):
    answers = tmp_path / 'input/step_0_5ic_answers.json'
    answers.parent.mkdir()
    answers.write_text(json.dumps({'operator_template': {
        'path': 'missing_operator_template', 'slot': 'neutral_slot'}}))
    result = adapters.execute(tmp_path, tmp_path / 'step',
        {'adapter': 'physical_declarations'}, {'delivery_target': 'shippable_gds'})
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED', result
    assert 'template' in result['detail'].lower()


@pytest.mark.parametrize('replacement, shipped', [
    ('{}', []), ('{"DIE_AREA":', []),
    ('{"name":"other","DIE_AREA":[0,0,600,700]}', ['other']),
])
def test_selected_slot_must_come_from_the_current_template(tmp_path, replacement, shipped):
    answers = tmp_path / 'input/step_0_5ic_answers.json'
    answers.parent.mkdir()
    answers.write_text(json.dumps({'operator_template': {'path': 'operator', 'slot': 'chosen'}}))
    source = tmp_path / 'operator/entry.json'
    source.parent.mkdir()
    source.write_text(json.dumps({'name': 'chosen', 'DIE_AREA': [0, 0, 600, 700]}))
    tool = {'adapter': 'physical_declarations'}
    route = {'delivery_target': 'shippable_gds'}
    first = adapters.execute(tmp_path, tmp_path / 'first', tool, route)
    assert engine.evaluate(engine.ToolResult(**first), []) == 'PASS'
    source.write_text(replacement)
    current = adapters.execute(tmp_path, tmp_path / 'second', tool, route)
    record = engine.read_json(tmp_path / 'reports/phase1/submission_template.json')['ingest']
    assert record['declared_slot'] == 'chosen' and record['slots_shipped'] == shipped
    assert engine.evaluate(engine.ToolResult(**current), []) == 'NOT_MEASURED', current
    assert 'chosen' in current['detail']


def test_document_bought_slot_conflicts_with_hard_ip(tmp_path):
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L1_DATASHEET.json').write_text(json.dumps({'fields': {'operator_template': {'slot': 'neutral_slot'}}}))
    result = adapters.execute(tmp_path, tmp_path / 'step', {'adapter': 'physical_declarations'}, {'delivery_target': 'ip_hardmacro'})
    assert engine.evaluate(engine.ToolResult(**result), []) == 'FAIL'
    assert 'bought shuttle slot' in result['detail']


@pytest.mark.parametrize('name,feature', [
    ('macro_logical_and_timing_views', 'uses_macros'),
    ('mixed_signal_signoff', 'has_analog'),
])
@pytest.mark.parametrize('declared', [False, True])
def test_restored_conditional_rows_remain_visible_without_inputs(tmp_path, name, feature, declared):
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L1_DATASHEET.json').write_text(json.dumps({feature: declared}))
    table = engine.read_json(engine.TABLE)
    route = {'entry_step': name, 'verify_through': name, 'delivery_target': 'ip_hardmacro'}
    report = engine.run(tmp_path, table=table, route=route)
    assert report['selected'] == int(declared)
    if declared:
        assert report['steps'][0]['status'] == 'NOT_MEASURED'
        assert report['steps'][0]['detail']
    else:
        omitted = next(item for item in report['not_selected'] if item['name'] == name)
        assert list(omitted['features'].values()) == [False]


@pytest.mark.parametrize('complete,status', [(True, 'PASS'), (False, 'FAIL')])
def test_existing_macro_producer_retains_its_own_view_set_verdict(tmp_path, complete, status):
    macro = macro_package(tmp_path)
    if not complete:
        (macro / 'plain.lib').unlink()
    result = adapters.execute(tmp_path, tmp_path / 'step', {'adapter': 'macro_views'}, {'delivery_target': 'ip_hardmacro'})
    assert engine.evaluate(engine.ToolResult(**result), []) == status
    assert result['metrics']['macro_count'] == 1
    if complete:
        assert [(item['status'], item['exit_code']) for item in result['native_steps']] == [('PASS', 0)]


def test_physical_declaration_refusal_cannot_reuse_an_earlier_pass(tmp_path):
    physical = row('submission_and_implementation_interface')
    table = {'steps': [physical], 'predicates': {'physical': 'hard_ip'}}
    route = {'entry_step': physical['name'], 'verify_through': physical['name'], 'delivery_target': 'ip_hardmacro'}
    assert engine.run(tmp_path, table=table, route=route)['steps'][0]['status'] == 'PASS'
    path = tmp_path / 'input/step_0_5ic_answers.json'
    path.parent.mkdir()
    path.write_text(json.dumps({'answers': {'deliverable': 'HARDMACRO'},
        'answer_provenance': {'deliverable': {'answered_by': 'owner', 'citation': 'Deliver a hard macro IP.'}},
        'operator_template': {'slot': 'neutral_slot'}}))
    report = engine.run(tmp_path, table=table, route=route)
    assert report['steps'][0]['status'] == 'FAIL'
    result = report['steps'][0]
    assert result['tool_ran'] and result['tool_exit_code'] == 1
    assert 'bought shuttle slot' in result['detail']
    assert engine.read_json(tmp_path / 'steps' / physical['name'] / 'result.json')['status'] == 'FAIL'


def test_only_actual_merged_rows_are_unconditionally_unselected():
    table = engine.read_json(engine.TABLE)
    assert {item['name'] for item in table['steps'] if item['when'] == 'False'} == {
        'constraint_validation', 'netlist_handoff'}
    reason = row('netlist_handoff')['applicability_reason']
    assert all(name in reason for name in ('LibreLane State', 'Synthesis', 'Netlist equivalence', 'Pre-layout timing'))


@pytest.mark.parametrize('name,condition,target', [
    ('package_load_and_test_interface_feasibility', 'package_interface', 'shippable_gds'),
    ('package_and_test_readiness', 'package_interface', 'shippable_gds'),
    ('tapeout_precheck', 'ic', 'shippable_gds'),
])
def test_interface_and_ic_prechecks_do_not_require_optional_package_or_provider_deck(tmp_path, name, condition, target):
    source = row(name)
    assert source['when'] == condition
    table = engine.read_json(engine.TABLE)
    route = {'entry_step': name, 'verify_through': name, 'delivery_target': target}
    report = engine.run(tmp_path, table=table, route=route)
    assert report['selected'] == 1
    assert report['steps'][0]['status'] == 'NOT_MEASURED'
    result = report['steps'][0]
    if name == 'package_load_and_test_interface_feasibility':
        assert not result['tool_ran']
        assert result['reused_from'] == 'die_floorplan_and_macros'
        assert 'Missing declaration package_type' in result['detail']
    elif name == 'package_and_test_readiness':
        assert 'no package or bond RLC declared' in result['detail']
        assert 'Missing declaration test_time_budget' in result['detail']
    else:
        assert 'State' in result['detail']
    features = engine.design_features(tmp_path, route, table)
    assert not features.get('package_declared')
    assert not features.get('provider_deck_declared')


def test_macro_audit_does_not_reuse_a_pass_after_a_view_disappears(tmp_path):
    macro = macro_package(tmp_path)
    docs = tmp_path / 'phase1/generated_docs'
    (docs / 'L1_DATASHEET.json').write_text(json.dumps({'uses_macros': True}))
    name = 'macro_logical_and_timing_views'
    route = {'entry_step': name, 'verify_through': name, 'delivery_target': 'ip_hardmacro'}
    table = engine.read_json(engine.TABLE)
    assert engine.run(tmp_path, table=table, route=route)['steps'][0]['status'] == 'PASS'
    (macro / 'plain.lib').unlink()
    result = engine.run(tmp_path, table=table, route=route)['steps'][0]
    assert result['status'] == 'FAIL'
    assert result['tool_ran'] and result['tool_exit_code'] == 1
    assert engine.read_json(tmp_path / 'steps' / name / 'result.json')['status'] == 'FAIL'


def test_missing_native_technology_package_is_not_a_design_failure(tmp_path, monkeypatch):
    import flow109_technology_qualification as technology
    root, config = _technology_project(tmp_path, monkeypatch)
    reason = 'Native Python tool package unavailable'
    with patch.object(technology, '_resolve', side_effect=ImportError(reason)) as native:
        result = technology.execute(tmp_path, tmp_path / 'step')
    native.assert_called_once_with(config, root, pdk='sky130A', project=tmp_path)
    assert result['detail'] == reason
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    assert result['ran'] is False
    assert result['exit_code'] is None


@pytest.mark.parametrize('digital,kind', [(False, 'native_report'), (True, 'adapter')])
def test_analog_die_macro_views_are_the_analog_characterized_views(digital, kind):
    tool = engine.choose_tool(row('macro_logical_and_timing_views')['tool'], {
        'analog_physical': True, 'digital_physical': digital})
    assert tool['kind'] == kind
    assert tool.get('from', 'analog_characterized_views') == 'analog_characterized_views'
    assert tool.get('adapter', 'macro_views') == 'macro_views'


@pytest.mark.parametrize('prior,reported,status', [
    pytest.param('PASS', True, 'PASS', id='PASS'),
    pytest.param('FAIL', False, 'FAIL', id='FAIL'),
    pytest.param('PASS', False, 'NOT_MEASURED', id='empty-reports'),
])
def test_analog_die_macro_views_report_the_later_native_views_row(tmp_path, prior, reported, status):
    from _path_layout import hardmacro_dir
    from test_two_gates_over_one_artefact_cannot_disagree import _gds_bytes, _LEF, _LIB, _VLOG

    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L1_DATASHEET.json').write_text(json.dumps(
        {'uses_macros': True, 'has_analog': True, 'has_digital': False}))
    reports = []
    if prior == 'PASS':
        block = 'amp'
        (docs / 'L5_ADI_SPEC.json').write_text(json.dumps({'analog_blocks': [{'name': block}]}))
        package = hardmacro_dir(tmp_path) / block
        package.mkdir(parents=True)
        (package / f'{block}.gds').write_bytes(_gds_bytes(block))
        for suffix, template in [('lef', _LEF), ('lib', _LIB), ('v', _VLOG)]:
            (package / f'{block}.{suffix}').write_text(template.format(b=block))
        if reported:
            reports.append(str(package))
    views = tmp_path / 'steps/analog_characterized_views'
    views.mkdir(parents=True)
    (views / 'result.json').write_text(json.dumps(
        {'status': prior, 'tool_ran': True, 'native_metrics': {}, 'reports': reports}))
    name = 'macro_logical_and_timing_views'
    route = {'entry_step': name, 'verify_through': name, 'delivery_target': 'ip_hardmacro'}
    step = engine.run(tmp_path, table=engine.read_json(engine.TABLE), route=route,
                      from_name=name, to_name=name)['steps'][0]
    assert step['status'] == status and step['reused_from'] == 'analog_characterized_views'
