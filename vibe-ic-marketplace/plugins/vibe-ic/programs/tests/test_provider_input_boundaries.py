import json
import shutil

import pytest

import tapeout_precheck as precheck
from test_provider_native_precheck import native_provider


@pytest.mark.parametrize("answers", [[], {"operator_template": "bad"}])
def test_malformed_operator_answers_stay_unmeasured(native_provider, tmp_path, answers):
    project, _, gds, record, config = native_provider
    (project / "input/step_0_5ic_answers.json").write_text(json.dumps(answers))
    result = precheck.execute(project, gds=gds, config=config, directory=tmp_path / "row")
    assert result["verdict"] == "NOT_MEASURED"
    assert not record.exists()


def test_provider_uses_project_relative_state_gds(native_provider, tmp_path):
    project, _, gds, record, config = native_provider
    selected = project / "final.gds"
    shutil.copy2(gds, selected)
    result = precheck.execute(project, gds="final.gds", config=config, directory=tmp_path / "row")
    assert result["verdict"] == "PASS"
    argv = json.loads(record.read_text())["argv"]
    assert argv[argv.index("--input") + 1] == str(selected)


def test_provider_default_does_not_override_declared_cob(native_provider, tmp_path):
    import die_finishing_gen as finishing

    project, profile, gds, record, config = native_provider
    value = json.loads(profile.read_text())
    value['technical_target'].pop('packaging')
    profile.write_text(json.dumps(value))
    declared = {'die_id': {'packaging': 'cob', 'cells': ['ID_A', 'ID_B']}}
    bridge = project / 'input/pdk/bridge/signoff_config.json'
    bridge.parent.mkdir(parents=True)
    bridge.write_text(json.dumps({'die_finishing': declared}))
    state = finishing.die_id_state(declared, {'id_cells': {}}, project)
    assert state['state'] == 'ABSENT'
    precheck.execute(project, gds=gds, config=config, directory=tmp_path / 'row')
    assert '--cob' in json.loads(record.read_text())['argv']


@pytest.mark.parametrize("finishing_config", [[], {"die_finishing": {"die_id": []}},
    {"die_finishing": {"die_id": {"packaging": []}}}])
def test_malformed_finishing_config_cannot_select_default_packaging(native_provider, tmp_path, finishing_config):
    project, profile, gds, record, config = native_provider
    value = json.loads(profile.read_text())
    value['technical_target'].pop('packaging')
    profile.write_text(json.dumps(value))
    bridge = project / 'input/pdk/bridge/signoff_config.json'
    bridge.parent.mkdir(parents=True)
    bridge.write_text(json.dumps(finishing_config))
    result = precheck.execute(project, gds=gds, config=config, directory=tmp_path / 'row')
    assert result['verdict'] == 'NOT_MEASURED'
    assert not record.exists()


@pytest.mark.parametrize('raw', ['{', json.dumps({'die_finishing': []})])
def test_invalid_selected_finishing_source_is_not_a_bare_default(native_provider, tmp_path, raw):
    project, profile, gds, record, config = native_provider
    value = json.loads(profile.read_text())
    value['technical_target'].pop('packaging')
    profile.write_text(json.dumps(value))
    bridge = project / 'input/pdk/bridge/signoff_config.json'
    bridge.parent.mkdir(parents=True)
    bridge.write_text(raw)
    result = precheck.execute(project, gds=gds, config=config, directory=tmp_path/'row')
    assert result['verdict'] == 'NOT_MEASURED', result
    assert not record.exists()

def test_explicit_cob_uses_existing_packaging_whitespace_semantics(native_provider, tmp_path):
    project, profile, gds, record, config = native_provider
    value = json.loads(profile.read_text())
    value['technical_target']['packaging'] = ' CoB '
    profile.write_text(json.dumps(value))
    precheck.execute(project, gds=gds, config=config, directory=tmp_path/'row')
    assert '--cob' in json.loads(record.read_text())['argv']
