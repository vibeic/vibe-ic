import json
import os
from pathlib import Path

import pytest

import die_finishing_gen as finishing
import flow_chip_inputs as chip
import flow_engine as engine
import flow_native_adapters as adapters
from test_flow_chip_inputs import inputs, _write


@pytest.fixture
def provider_slot(tmp_path, monkeypatch):
    prefix = tmp_path / 'sdk'
    command = _write(prefix / 'bin/gf180mcu-precheck', '#!/bin/sh\nexit 0\n')
    command.chmod(0o755)
    slots = prefix / 'share/gf180mcu-precheck/slots'
    source = _write(slots / 'slot_1x1.yaml', json.dumps({
        'DIE_AREA': [0.125, 0.25, 100.125, 100.25],
        'CORE_AREA': [22.125, 22.25, 78.125, 78.25],
        'PAD_NORTH': ['native_cob_pad']}))
    (slots / '1x1.yaml').symlink_to(source.name)
    monkeypatch.setenv('PATH', str(command.parent) + os.pathsep + os.environ['PATH'])
    return slots


def profile(project, **target):
    return _write(project / finishing.PROVIDER_TARGET_REL, json.dumps({
        'provider': 'wafer.space',
        'technical_target': {'slot': '1x1', 'packaging': 'bare_die', **target}}))


def declarations(project):
    return adapters.execute(project, project / 'step2', {'adapter': 'physical_declarations'},
                            {'delivery_target': 'shippable_gds'})


def test_minimal_provider_binds_native_slot_through_step2_and_chip(inputs, provider_slot):
    project, config, native, _, _ = inputs
    source = profile(project)
    original = source.read_bytes()
    result = declarations(project)
    assert result['metrics']['operator_template_present'] is True
    assert result['metrics']['slot_files'] > 0
    assert finishing.provider_target(project)['technical_target']['dimensions_um'] == [100, 100]
    prepared = chip.prepare(project, config)
    assert prepared['DIE_AREA'] == [0.125, 0.25, 100.125, 100.25]
    assert prepared['CORE_AREA'] == [22.125, 22.25, 78.125, 78.25]
    assert 'native_cob_pad' not in prepared['PAD_NORTH']
    sized = chip.sized_floorplan(project, {**native, **prepared}, {}, 1)
    assert sized['DIE_AREA'] == prepared['DIE_AREA']
    assert sized['CORE_AREA'] == prepared['CORE_AREA']
    assert source.read_bytes() == original
    assert not (project / 'input/step_0_5ic_answers.json').exists()


def test_provider_explicit_dimensions_remain_authoritative(tmp_path, monkeypatch):
    source = profile(tmp_path, dimensions_um=[71, 83])
    monkeypatch.setenv('PATH', '')
    assert finishing.provider_target(tmp_path) == json.loads(source.read_text())


@pytest.mark.parametrize('failure', ['command', 'resource', 'provider'])
def test_provider_missing_inputs_are_unmeasured(tmp_path, monkeypatch, provider_slot, failure):
    source = profile(tmp_path)
    if failure == 'command':
        monkeypatch.setenv('PATH', '')
    elif failure == 'resource':
        (provider_slot / '1x1.yaml').unlink()
    else:
        value = json.loads(source.read_text())
        value['provider'] = 'unsupported-provider'
        source.write_text(json.dumps(value))
    result = declarations(tmp_path)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    assert result['detail']
    assert not list((tmp_path / 'input/submission_template/slots').glob('*'))


def test_explicit_operator_missing_path_never_uses_packaged_slot(tmp_path, provider_slot):
    profile(tmp_path)
    _write(tmp_path / 'input/step_0_5ic_answers.json', json.dumps({
        'operator_template': {'path': 'absent-template', 'slot': '1x1'}}))
    declarations(tmp_path)
    assert not list((tmp_path / 'input/submission_template/slots').glob('*'))
    report = json.loads((tmp_path / 'reports/phase1/submission_template.json').read_text())
    assert report['ingest']['lookup']['searched'] == [str(tmp_path / 'absent-template')]


def test_provider_cob_keeps_native_template_pad_requirements(inputs, provider_slot):
    project, config, _, _, _ = inputs
    profile(project, packaging='cob')
    declarations(project)
    with pytest.raises(ValueError, match='does not resolve to one unused wrapper pad'):
        chip.prepare(project, config)


def test_existing_ingestion_selects_native_file_alias(tmp_path, provider_slot):
    import submission_template_ingest as ingest

    assert ingest.main([str(tmp_path), '--template', str(provider_slot), '--slot', '1x1']) == 0
    slots = chip._selected_slot(tmp_path)
    assert slots['slot'] == '1x1'
    assert slots['die_area']['raw'] == [0.125, 0.25, 100.125, 100.25]


def test_explicit_operator_path_and_slot_override_packaged_selection(tmp_path, provider_slot):
    profile(tmp_path, slot="custom")
    root = tmp_path / 'operator'
    _write(root / 'custom.yaml', json.dumps({'DIE_AREA': [2, 3, 73, 86]}))
    _write(tmp_path / 'input/step_0_5ic_answers.json', json.dumps({
        'operator_template': {'path': 'operator', 'slot': 'custom'}}))
    declarations(tmp_path)
    assert chip._selected_slot(tmp_path)['slot'] == 'custom'
    assert finishing.provider_target(tmp_path)['technical_target']['dimensions_um'] == [71, 83]


def test_template_discovery_keeps_directory_symlinks_unvisited(tmp_path, provider_slot):
    import _submission_template as submission

    root = tmp_path / 'template'
    root.mkdir()
    (root / 'external-directory').symlink_to(provider_slot, target_is_directory=True)
    slots, _ = submission.discover_slots(root)
    assert slots == []


@pytest.mark.parametrize('value', [None, 1, [], {'provider': 'wafer.space', 'technical_target': []},
                                  {'provider': 'wafer.space', 'technical_target': 'invalid'}])
def test_malformed_provider_profile_is_controlled_unmeasured(tmp_path, value):
    _write(tmp_path / finishing.PROVIDER_TARGET_REL, json.dumps(value))
    result = declarations(tmp_path)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    assert result['detail']


@pytest.mark.parametrize('provider,packaging', [
    ('unsupported-provider', 'bare_die'),
    ('wafer.space', []), ('wafer.space', 'unrecognized')])
def test_provider_without_supported_bare_die_profile_keeps_pad_binding(inputs, provider_slot, provider, packaging):
    import submission_template_ingest as ingest

    project, config, _, _, _ = inputs
    ingest.main([str(project), '--template', str(provider_slot), '--slot', '1x1'])
    source = profile(project, dimensions_um=[100, 100], packaging=packaging)
    value = json.loads(source.read_text())
    value['provider'] = provider
    source.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='does not resolve to one unused wrapper pad'):
        chip.prepare(project, config)


@pytest.mark.parametrize('form', ['absent', 'null'])
def test_undeclared_packaging_uses_native_non_cob_default(inputs, provider_slot, form):
    project, config, _, _, _ = inputs
    source = profile(project, packaging=None)
    value = json.loads(source.read_text())
    if form == 'absent':
        value['technical_target'].pop('packaging')
    source.write_text(json.dumps(value))
    original = source.read_bytes()
    declarations(project)
    assert finishing.provider_target(project)['technical_target']['packaging'] == 'bare_die'
    prepared = chip.prepare(project, config)
    assert 'native_cob_pad' not in prepared['PAD_NORTH']
    assert source.read_bytes() == original


def test_conflicting_provider_and_operator_slots_are_visible(tmp_path, provider_slot):
    profile(tmp_path)
    _write(tmp_path / 'input/step_0_5ic_answers.json', json.dumps({
        'operator_template': {'path': str(provider_slot), 'slot': 'different'}}))
    result = declarations(tmp_path)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    assert 'conflict' in result['detail'].lower()
    with pytest.raises(ValueError, match='[Cc]onflict'):
        finishing.provider_target(tmp_path)


@pytest.mark.parametrize('source', ['answers', 'ldoc_fields'])
def test_provider_sizing_consumes_step2_selected_template(tmp_path, provider_slot, source):
    authored = profile(tmp_path)
    original = authored.read_bytes()
    _write(tmp_path / 'custom/1x1.yaml', json.dumps({
        'DIE_AREA': [0, 0, 100, 200], 'CORE_AREA': [10, 10, 90, 190]}))
    operator = {'operator_template': {'path': 'custom', 'slot': '1x1'}}
    if source == 'answers':
        _write(tmp_path / 'input/step_0_5ic_answers.json', json.dumps(operator))
    else:
        _write(tmp_path / 'phase1/generated_docs/L9_PHYSICAL.json',
               json.dumps({'fields': operator}))
    result = declarations(tmp_path)
    assert result['exit_code'] == 0
    assert chip._selected_slot(tmp_path)['die_area']['raw'] == [0, 0, 100, 200]
    assert finishing.provider_target(tmp_path)['technical_target']['dimensions_um'] == [100, 200]
    assert finishing.die_size(tmp_path, tmp_path / 'unused.gds', None, None)[:2] == (100, 200)
    assert authored.read_bytes() == original
