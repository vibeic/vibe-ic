import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("librelane")
from librelane.config import Config
from librelane.state import DesignFormat, State
from librelane.common import Path as NativePath
from librelane.steps import StepException

import flow_engine as engine
import flow_manual_guidelines as guidelines


@pytest.fixture
def driver(tmp_path):
    runset = tmp_path / "drc/gf180mcu.drc"
    runset.parent.mkdir()
    runset.write_text("")
    supplement = runset.parent / "rule_decks/vibeic_manual_rules.rb"
    supplement.parent.mkdir()
    supplement.write_text("")
    source = tmp_path / "chip.gds"
    source.write_bytes(b"layout")
    work = tmp_path / "step"
    work.mkdir()

    class Driver:
        config = {"PDK": "gf180mcuD", "KLAYOUT_DRC_RUNSET": str(runset),
                  "KLAYOUT_DRC_DEFINES": {"decks": "all,-antenna,-density", "run_mode": "deep"},
                  "KLAYOUT_DRC_THREADS": 2, "DESIGN_NAME": "chip"}
        step_dir = str(work)
        selections = ("die_corner", "guard_ring")
        commands = []
        error = ""

        def extract_env(self, kwargs):
            return kwargs, os.environ.copy()

        def warn(self, text):
            pass

        def run_subprocess(self, command, log_to, **kwargs):
            self.commands.append(command)
            Path(log_to).write_text(self.error)
            options = dict(word.split("=", 1) for word in command if "=" in word)
            assert options["decks"] != "all,-antenna,-density"
            assert options["variant"] == "gf180mcuD" and options["run_mode"] == "deep"
            assert options["threads"] == "2"
            assert options["topcell"] == "chip" and Path(options["input"]) == source
            if not self.error:
                Path(options["report"]).write_text("native rdb")
            return {"returncode": int(bool(self.error))}

        def run_pya_script(self, command, **kwargs):
            options = dict(word.split("=", 1) for word in command if "=" in word)
            Path(options["--json-file"]).write_text(json.dumps({"GR.2": 3, "total": 3}))
            return {"generated_metrics": {options["--metric"]: 3}}

    state = State({DesignFormat.GDS: NativePath(str(source))},
                  metrics={"klayout__drc_error__count": 7})
    return Driver(), state, supplement


def test_collects_native_rule_counts_without_overwriting_signoff(driver):
    step, state, _ = driver
    views, metrics = guidelines.ManualGuidelines.run(step, state)
    assert views == {}
    assert metrics["klayout__manual__guard_ring__GR.2__count"] == 3
    assert "klayout__manual__die_corner__total__count" not in metrics
    assert "klayout__drc_error__count" not in metrics
    assert state.metrics["klayout__drc_error__count"] == 7


@pytest.mark.parametrize("old_image", ["missing_supplement", "unknown_tags", "other_pdk"])
def test_older_images_and_other_pdks_are_noops(driver, old_image):
    step, state, supplement = driver
    if old_image == "missing_supplement":
        supplement.unlink()
    elif old_image == "unknown_tags":
        step.error = "Unknown tags: die_corner"
    else:
        step.config = {**step.config, "PDK": "sky130A"}
    assert guidelines.ManualGuidelines.run(step, state) == ({}, {})
    assert state.metrics["klayout__drc_error__count"] == 7


def test_other_native_errors_are_not_treated_as_old_image(driver):
    step, state, _ = driver
    step.error = "invalid layer"
    with pytest.raises(StepException, match="NOT_MEASURED: native"):
        guidelines.ManualGuidelines.run(step, state)


def test_native_step_retains_drc_configuration(driver):
    step, state, _ = driver
    config = Config({item.name: None for item in guidelines.DieCornerGuidelines.get_all_config_variables()},
                    overrides={**step.config, "UNRELATED": "filtered"})
    native = guidelines.DieCornerGuidelines(config, state, _no_revalidate_conf=True)
    assert native.config["KLAYOUT_DRC_RUNSET"] == step.config["KLAYOUT_DRC_RUNSET"]
    assert "UNRELATED" not in native.config


def test_guideline_observations_add_no_checks_even_when_nonzero(tmp_path):
    rows = engine.read_json(engine.TABLE)["steps"]
    for index in (85, 86, 88):
        row = rows[index]
        observations = [item for item in row.get("observations", [])
                        if any("klayout__manual__" in name for name in item["native_metrics"])]
        assert observations
        metrics = {name.replace("*", "PAD.1__count"): 17
                   for item in observations for name in item["native_metrics"]}
        observed, checks = engine.report_observations(
            {"observations": observations}, tmp_path, engine.ToolResult(metrics=metrics), {},
            {"ic": True, "owner_die": True}, tmp_path)
        assert checks == []
        assert all(item["status"] == "OBSERVED" for item in observed)
        assert all(item["limit"] is None for item in observed)
