import copy
import json
from pathlib import Path

import pytest

import _submission_template as submission
import die_finishing_gen as finishing
import flow_chip_inputs as chip
import flow_config
import flow_engine as engine
import flow_native_adapters as adapters
from test_flow_chip_inputs import inputs, _write


def slots(root, shapes):
    for name, die, core in shapes:
        _write(root / (name + '.yaml'), json.dumps({'DIE_AREA': die, 'CORE_AREA': core}))
    return submission.discover_slots(root)[0]


def profile(project, **target):
    return _write(project / finishing.PROVIDER_TARGET_REL, json.dumps({
        'provider': 'wafer.space', 'technical_target': {'packaging': 'bare_die', **target}}))


@pytest.fixture
def measured_inputs(inputs, monkeypatch):
    monkeypatch.setattr(flow_config, 'build_config', lambda *args, **kwargs: inputs[1])
    return inputs


@pytest.fixture
def choices(tmp_path):
    return slots(tmp_path / 'slots', [
        ('large', [0, 0, 120, 120], [22, 22, 98, 98]),
        ('small', [0, 0, 60, 60], [22, 22, 38, 38]),
        ('fit', [0, 0, 100, 100], [22, 22, 78, 78]),
        ('core_too_small', [0, 0, 90, 100], [22, 22, 23, 23])])


def test_recommendation_reuses_native_rules_and_measures_once(measured_inputs, choices, monkeypatch, tmp_path):
    project, config, native, ports, _ = measured_inputs
    profile(project)
    original = copy.deepcopy(native)
    calls = []
    measure = chip._native_core
    def measured(*args):
        calls.append(args)
        return measure(*args)
    monkeypatch.setattr(chip, '_native_core', measured)
    result = chip.recommend_provider_slot(project, choices, tmp_path / 'measure')
    assert result['selected_slot'] == 'fit'
    assert result['mapped_cell_area_um2'] == 40
    assert result['pad_count'] == 9
    assert len(calls) == 1
    assert native == original
    candidates = {row['slot']: row for row in result['candidates']}
    assert set(candidates) == {'small', 'core_too_small', 'fit', 'large'}
    assert candidates['small']['fits'] is False
    assert 'pad ring' in candidates['small']['reason']
    assert candidates['core_too_small']['fits'] is False
    assert 'mapped core area' in candidates['core_too_small']['reason']
    assert candidates['fit']['fits'] is True
    assert candidates['large']['fits'] is True
    assert 'smaller' in candidates['large']['reason']
    assert [row['slot'] for row in result['candidates']] == ['small', 'core_too_small', 'fit', 'large']


def test_missing_native_facts_do_not_recommend_a_larger_slot(measured_inputs, choices, monkeypatch, tmp_path):
    project, config, *_ = measured_inputs
    def missing(*args):
        raise FileNotFoundError('Missing native mapped core area')
    monkeypatch.setattr(chip, '_native_core', missing)
    result = chip.recommend_provider_slot(project, choices, tmp_path / 'measure')
    assert result['selected_slot'] is None
    assert result['status'] == 'NOT_MEASURED'
    assert all(row['fits'] is None and 'Missing native' in row['reason'] for row in result['candidates'])


def test_unknown_smaller_candidate_prevents_a_minimum_claim(measured_inputs, choices, monkeypatch, tmp_path):
    project, config, *_ = measured_inputs
    original = chip._floorplan
    def fit(native, *args, **kwargs):
        if native['DIE_AREA'][2] == 60:
            raise FileNotFoundError('Unreadable candidate PDK data')
        return original(native, *args, **kwargs)
    monkeypatch.setattr(chip, '_floorplan', fit)
    result = chip.recommend_provider_slot(project, choices, tmp_path / 'measure')
    assert result['selected_slot'] is None
    assert result['candidates'][0]['fits'] is None
    assert any(row['fits'] is True for row in result['candidates'])


def test_aliases_and_equal_area_have_one_stable_choice(measured_inputs, tmp_path):
    project, config, *_ = measured_inputs
    profile(project)
    root = tmp_path / 'original'
    records = slots(root, [
        ('slot_z', [0, 0, 100, 100], [22, 22, 78, 78]),
        ('a', [0, 0, 100, 100], [22, 22, 78, 78])])
    (root / 'z.yaml').symlink_to('slot_z.yaml')
    records = submission.discover_slots(root)[0]
    result = chip.recommend_provider_slot(project, records, tmp_path / 'measure')
    assert result['selected_slot'] == 'a'
    assert [row['slot'] for row in result['candidates']] == ['a', 'z']


@pytest.fixture
def auto_project(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    source = profile(project)
    root = tmp_path / 'template'
    slots(root, [('small', [0, 0, 60, 60], [22, 22, 38, 38]),
                 ('fit', [0, 0, 100, 100], [22, 22, 78, 78])])
    answers = _write(project / 'input/step_0_5ic_answers.json', json.dumps({
        'operator_template': {'path': str(root)}}))
    monkeypatch.setattr(flow_config, 'build_config', lambda *args, **kwargs: {'PDK': 'fixture'})
    return project, source, answers, root


def observed_choice(*args, **kwargs):
    records = args[1]
    return {'status': 'RECOMMENDED', 'selected_slot': 'fit', 'pad_count': 9,
            'mapped_cell_area_um2': 40, 'native_steps': [], 'tool_seconds': 0,
            'candidates': [{'slot': row['slot'], 'fits': row['slot'] == 'fit',
                            'reason': 'existing native fit result'} for row in records]}


def declarations(project):
    return adapters.execute(project, project / 'step2', {'adapter': 'physical_declarations'},
                            {'delivery_target': 'shippable_gds', 'pdk': 'fixture'})


def test_step2_publishes_recommendation_without_owner_area_authority(auto_project, monkeypatch):
    project, source, answers, _ = auto_project
    original = [source.read_bytes(), answers.read_bytes()]
    monkeypatch.setattr(chip, 'recommend_provider_slot', observed_choice, raising=False)
    result = declarations(project)
    assert result['ran'] and result['exit_code'] == 0
    report = json.loads((project / submission.REPORT_REL).read_text())
    assert report['ingest']['declared_slot'] == 'fit'
    assert report['recommendation']['selected_slot'] == 'fit'
    assert chip._selected_slot(project)['slot'] == 'fit'
    target = finishing.provider_target(project)['technical_target']
    assert target['slot'] == 'fit'
    assert target['dimensions_um'] == [100, 100]
    assert [source.read_bytes(), answers.read_bytes()] == original
    scratch = project / 'step2/declarations.json'
    if scratch.is_file():
        assert not json.loads(scratch.read_text()).get('operator_template', {}).get('slot')
    declaration = json.loads((project / 'input/submission_template/tapeout_declaration.json').read_text())
    assert not declaration.get('operator_template', {}).get('slot')


def test_unmeasured_recommendation_stays_unmeasured(auto_project, monkeypatch):
    project, *_ = auto_project
    def unavailable(*args, **kwargs):
        value = observed_choice(*args, **kwargs)
        value.update(status='NOT_MEASURED', selected_slot=None, reason='No native area')
        return value
    monkeypatch.setattr(chip, 'recommend_provider_slot', unavailable, raising=False)
    result = declarations(project)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    report = json.loads((project / submission.REPORT_REL).read_text())
    assert report['recommendation']['selected_slot'] is None
    assert 'No native area' in report['recommendation']['reason']


@pytest.mark.parametrize('where', ['profile', 'answers', 'ldoc'])
def test_explicit_slot_bypasses_recommendation(auto_project, monkeypatch, where):
    project, source, answers, root = auto_project
    def unexpected(*args, **kwargs):
        raise AssertionError('Explicit owner selection must bypass recommendation')
    monkeypatch.setattr(chip, 'recommend_provider_slot', unexpected, raising=False)
    if where == 'profile':
        value = json.loads(source.read_text());value['technical_target']['slot'] = 'small'
        source.write_text(json.dumps(value))
    elif where == 'answers':
        value = json.loads(answers.read_text());value['operator_template']['slot'] = 'small'
        answers.write_text(json.dumps(value))
    else:
        answers.unlink()
        _write(project / 'phase1/generated_docs/L9_PHYSICAL.json', json.dumps({'fields': {
            'operator_template': {'path': str(root), 'slot': 'small'}}}))
    result = declarations(project)
    assert result['exit_code'] == 0
    assert finishing.provider_target(project)['technical_target']['dimensions_um'] == [60, 60]


def test_unreadable_slot_remains_an_unknown_candidate(inputs, monkeypatch, tmp_path):
    project, config, *_ = inputs
    profile(project)
    root = tmp_path / 'template'
    slots(root, [('fit', [0, 0, 100, 100], [22, 22, 78, 78])])
    _write(root / 'broken.yaml', '{')
    _write(project / 'input/step_0_5ic_answers.json', json.dumps({'operator_template': {'path': str(root)}}))
    monkeypatch.setattr(flow_config, 'build_config', lambda *args, **kwargs: config)
    parse_reason = submission.discover_slots(root)[1]['unparsable'][0]['reason']
    result = declarations(project)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    report = json.loads((project / submission.REPORT_REL).read_text())['recommendation']
    assert report['selected_slot'] is None
    broken = next(row for row in report['candidates'] if row['slot'] == 'broken')
    assert broken['fits'] is None
    assert parse_reason in broken['reason']


def test_native_tool_failure_is_not_a_larger_slot_recommendation(auto_project, monkeypatch):
    import subprocess
    from librelane.steps import StepError

    project, *_ = auto_project
    def failed(project, config, directory, observe):
        observe({'name': 'Yosys.Synthesis', 'status': 'FAIL', 'ran': True,
                 'exit_code': 7, 'tool_seconds': 0.25, 'reports': str(directory)})
        raise StepError('Native synthesis failed', underlying_error=subprocess.CalledProcessError(7, 'yosys'))
    monkeypatch.setattr(chip, '_native_core', failed)
    result = declarations(project)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'FAIL'
    assert result['exit_code'] == 7
    report = json.loads((project / submission.REPORT_REL).read_text())['recommendation']
    assert report['status'] == 'FAIL'
    assert report['selected_slot'] is None
    assert report['native_steps'][0]['exit_code'] == 7


def test_empty_catalog_does_not_measure_an_unselectable_design(auto_project, monkeypatch, tmp_path):
    project, *_ = auto_project
    def unexpected(*args, **kwargs):
        raise AssertionError('No candidate exists to measure')
    monkeypatch.setattr(chip, '_native_core', unexpected)
    result = chip.recommend_provider_slot(project, [], tmp_path / 'empty')
    assert result['status'] == 'NOT_MEASURED'
    assert result['selected_slot'] is None
    assert result['candidates'] == []


@pytest.mark.parametrize('value', [False, 0, [], {}])
@pytest.mark.parametrize('where', ['profile', 'answers'])
def test_invalid_explicit_slot_does_not_become_a_program_choice(auto_project, monkeypatch, value, where):
    project, source, answers, _ = auto_project
    path = source if where == 'profile' else answers
    raw = json.loads(path.read_text())
    target = raw['technical_target'] if where == 'profile' else raw['operator_template']
    target['slot'] = value
    path.write_text(json.dumps(raw))
    def unexpected(*args, **kwargs):
        raise AssertionError('Invalid explicit input is not permission to choose')
    monkeypatch.setattr(chip, 'recommend_provider_slot', unexpected, raising=False)
    result = declarations(project)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    assert result['detail']


def test_program_choice_is_not_an_owner_area_ceiling(auto_project, monkeypatch):
    import area_budget_basis_gen as area

    project, *_ = auto_project
    monkeypatch.setattr(chip, 'recommend_provider_slot', observed_choice, raising=False)
    declarations(project)
    declaration = json.loads((project / 'input/submission_template/tapeout_declaration.json').read_text())
    assert area._operator_die_basis(project, declaration) == {}


def test_old_power_output_is_not_current_step2_input(measured_inputs, choices, tmp_path):
    project, *_ = measured_inputs
    stale = _write(project / 'steps/pre_layout_timing/result.json', '{ stale output')
    result = chip.recommend_provider_slot(project, choices, tmp_path / 'measure')
    assert result['selected_slot'] == 'fit'
    assert stale.read_text() == '{ stale output'
    sizing = json.loads((project / 'work/flow/chip/pdn_sizing.json').read_text())
    assert sizing['estimated_current_a'] is None


def test_unknown_equal_area_alternative_does_not_hide_a_measured_minimum(measured_inputs, tmp_path, monkeypatch):
    project, *_ = measured_inputs
    records = slots(tmp_path / 'equal', [
        ('a_unknown', [0, 0, 100, 100], [22, 22, 78, 78]),
        ('z_fit', [0, 0, 100, 100], [22, 22, 78, 78])])
    original = chip._slot_geometry
    def geometry(native, record):
        if record['slot'] == 'a_unknown':
            raise FileNotFoundError('Native alternative unavailable')
        return original(native, record)
    monkeypatch.setattr(chip, '_slot_geometry', geometry)
    result = chip.recommend_provider_slot(project, records, tmp_path / 'measure')
    assert result['selected_slot'] == 'z_fit'
    assert result['candidates'][0]['fits'] is None


def test_duplicate_native_tokens_do_not_become_a_choice(measured_inputs, tmp_path):
    project, *_ = measured_inputs
    first = slots(tmp_path / 'first', [('duplicate', [0, 0, 100, 100], [22, 22, 78, 78])])
    second = slots(tmp_path / 'second', [('duplicate', [0, 0, 120, 120], [22, 22, 98, 98])])
    result = chip.recommend_provider_slot(project, first + second, tmp_path / 'measure')
    assert result['selected_slot'] is None
    assert all(row['fits'] is None and 'multiple' in row['reason'] for row in result['candidates'])


def test_late_precheck_receives_the_recommended_native_token(auto_project, monkeypatch, tmp_path):
    import os
    import sys
    import tapeout_declaration_gen as declaration
    import tapeout_precheck as precheck

    project, *_ = auto_project
    monkeypatch.setattr(chip, 'recommend_provider_slot', observed_choice, raising=False)
    declarations(project)
    record = tmp_path / 'argv.json'
    command = _write(tmp_path / 'bin/gf180mcu-precheck', f'#!{sys.executable}\n'
        'import json,sys\nfrom pathlib import Path\n'
        f'Path({str(record)!r}).write_text(json.dumps(sys.argv[1:]))\n')
    command.chmod(0o755)
    monkeypatch.setenv('PATH', str(command.parent) + os.pathsep + os.environ['PATH'])
    gds = _write(project / 'final.gds', 'command-unit input')
    monkeypatch.setattr(declaration, 'measure_final', lambda *args, **kwargs: {
        'verdict': 'PASS', 'exit_code': 0, 'measurement': None,
        'declared_contract': {'answers': {}}, 'gds': str(gds)})
    result = precheck.execute(project, gds=gds, config={'DESIGN_NAME': 'unit'}, directory=tmp_path / 'row')
    assert result['verdict'] == 'PASS'
    argv = json.loads(record.read_text())
    assert argv[argv.index('--slot') + 1] == 'fit'


def test_native_fit_tool_failure_is_not_an_unknown_capacity(measured_inputs, choices, monkeypatch, tmp_path):
    import subprocess
    from librelane.steps import StepError

    project, *_ = measured_inputs
    def failed(*args, **kwargs):
        raise StepError('Native fitting tool failed', underlying_error=subprocess.CalledProcessError(7, 'native-fit'))
    monkeypatch.setattr(chip, '_floorplan', failed)
    result = chip.recommend_provider_slot(project, choices, tmp_path / 'measure')
    assert result['status'] == 'FAIL'
    assert result['selected_slot'] is None
    assert result['exit_code'] == 7


def test_incomplete_catalog_scan_cannot_claim_a_smallest_fit(inputs, monkeypatch, tmp_path):
    project, config, *_ = inputs
    profile(project)
    root = tmp_path / 'template'
    slots(root, [('fit', [0, 0, 100, 100], [22, 22, 78, 78]),
                 ('large', [0, 0, 120, 120], [22, 22, 98, 98])])
    _write(project / 'input/step_0_5ic_answers.json', json.dumps({'operator_template': {'path': str(root)}}))
    monkeypatch.setattr(flow_config, 'build_config', lambda *args, **kwargs: config)
    monkeypatch.setattr(submission, 'MAX_SCAN_FILES', 1)
    result = declarations(project)
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    report = json.loads((project / submission.REPORT_REL).read_text())['recommendation']
    assert report['selected_slot'] is None
    assert any(row['slot'] is None and 'file count reached' in row['reason'] for row in report['candidates'])


@pytest.mark.parametrize('field', ['die_area', 'core_area'])
@pytest.mark.parametrize('token', ['NaN', 'Infinity', '-Infinity'])
def test_nonfinite_slot_geometry_stays_unknown(measured_inputs, tmp_path, field, token):
    project, *_ = measured_inputs
    profile(project)
    records = slots(tmp_path / 'nonfinite', [
        ('bad', [0, 0, 100, 100], [22, 22, 78, 78]),
        ('large', [0, 0, 120, 120], [22, 22, 98, 98])])
    records[0][field] = {'rect': [0, 0, token, 78]}
    result = chip.recommend_provider_slot(project, records, tmp_path / 'measure')
    assert result['status'] == 'NOT_MEASURED'
    assert result['selected_slot'] is None
    assert next(row for row in result['candidates'] if row['slot'] == 'bad')['fits'] is None


@pytest.mark.parametrize('dimensions,selected', [([999, 888], None), ([120, 120], 'large')])
def test_automatic_selection_respects_authored_dimensions(measured_inputs, choices, tmp_path,
                                                         dimensions, selected):
    project, *_ = measured_inputs
    source = profile(project, dimensions_um=dimensions)
    original = source.read_bytes()
    result = chip.recommend_provider_slot(project, choices, tmp_path / 'measure')
    assert result['selected_slot'] == selected
    assert source.read_bytes() == original
    for row in result['candidates']:
        if row['slot'] != selected:
            assert row['fits'] is False
            assert 'dimensions_um' in row['reason']
            assert str(dimensions) in row['reason']
            assert finishing.PROVIDER_TARGET_REL in row['reason']


@pytest.mark.parametrize('selected_report', [True, False])
def test_missing_profile_slot_refuses_conflicting_selected_dimensions(auto_project, monkeypatch,
                                                                    selected_report):
    project, source, answers, _ = auto_project
    profile(project, dimensions_um=[999, 888])
    original = source.read_bytes()
    if selected_report:
        monkeypatch.setattr(chip, 'recommend_provider_slot', observed_choice)
        assert declarations(project)['exit_code'] == 0
    else:
        values = json.loads(answers.read_text())
        values['operator_template']['slot'] = 'fit'
        answers.write_text(json.dumps(values))
    with pytest.raises(ValueError, match='dimensions_um.*DIE_AREA'):
        finishing.provider_target(project)
    assert source.read_bytes() == original
