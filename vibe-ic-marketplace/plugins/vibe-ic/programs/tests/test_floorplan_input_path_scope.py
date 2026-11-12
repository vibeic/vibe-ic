"""Floorplan inputs keep their meaning when the project is relocated."""
import json
from pathlib import Path

import pytest
import floorplan_contract as native


@pytest.mark.parametrize("ancestor", ["reference", "oracle", "solution"])
@pytest.mark.parametrize("input_root", ["input", "phase1/input_doc", "input_doc"])
def test_floorplan_input_is_independent_of_project_ancestors(tmp_path, ancestor, input_root):
    project = tmp_path / ancestor / "candidate"
    config = project / input_root / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"DESIGN_NAME": "unit", "FP_SIZING": "absolute",
                                  "DIE_AREA": [0, 0, 1200, 800]}))
    assert config in [path for _, path, _ in native._iter_input_files(project)]


@pytest.mark.parametrize("tree", ["reference", "oracle", "solution"])
def test_floorplan_still_excludes_off_limits_input_trees_unopened(tmp_path, monkeypatch, tree):
    config = tmp_path / "input" / tree / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text('{}')
    read_text = Path.read_text

    def read(path, *args, **kwargs):
        assert path != config, "off-limits input must be excluded before reading"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert native._iter_input_files(tmp_path) == []
