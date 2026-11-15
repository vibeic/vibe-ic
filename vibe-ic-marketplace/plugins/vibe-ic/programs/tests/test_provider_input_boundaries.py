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
