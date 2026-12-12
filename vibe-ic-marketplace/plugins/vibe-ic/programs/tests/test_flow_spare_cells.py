import json

import pytest

from flow_engine import choose_tool, design_features, predicate
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def table():
    return json.loads((ROOT / "flow/steps.json").read_text())


def test_ic_keeps_native_spare_floor_and_zero_defects(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L1.json").write_text(json.dumps({"eco_readiness": {"required": True}}))
    generated = table()
    features = design_features(tmp_path, {"delivery_target": "shippable_gds"}, generated)
    row = next(row for row in generated["steps"] if row["name"] == "spare_cells_and_eco_preparation")
    assert features["requires_spares"] is True
    assert predicate(row["when"], features)
    assert choose_tool(row["tool"], features)["steps"] == ["VibeIC.SpareCells"]
    active = {c["metric"]: c for c in row["checks"] if predicate(c.get("when", "always"), features)}
    assert set(active) == {"spare_tie_connectivity_errors", "spare_planned_mismatch",
                           "vibeic__spare__pg__unconnected"}
    assert all(c["limit"] == 0 for c in active.values())
    assert {o["metric"] for o in row["observations"]} >= {
        "spare_density_fraction", "spare_distribution_fraction"}


def test_non_ic_explicit_spares_keep_their_engineering_checks(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L1.json").write_text(json.dumps({"features": {"requires_spares": True}}))
    generated = table()
    features = design_features(tmp_path, {"delivery_target": "ip_hardmacro"}, generated)
    row = next(row for row in generated["steps"] if row["name"] == "spare_cells_and_eco_preparation")
    active = {c["metric"] for c in row["checks"] if predicate(c.get("when", "always"), features)}
    assert active == {"spare_tie_connectivity_errors", "spare_planned_mismatch",
                      "vibeic__spare__pg__unconnected"}


@pytest.mark.parametrize("violations, error", [
    (None, "StepException"),
    ("", "StepException"),
    (False, "StepException"),
    (-1, "StepException"),
    (1, "StepError"),
    (0, None),
])
def test_spare_insertion_distinguishes_unavailable_placement_from_violation(
        tmp_path, monkeypatch, violations, error):
    pytest.importorskip("librelane")
    from librelane.steps import StepError, StepException
    from librelane.steps.odb import OdbpyStep
    from librelane.state import DesignFormat
    from librelane_plugins.librelane_plugin_vibeic import InsertSpareCells

    report = tmp_path / "spare_cells.json"
    report.write_text(json.dumps({"measured": {"check_placement_violations": violations}}))
    monkeypatch.setattr(OdbpyStep, "run", lambda *args, **kwargs: ({}, {}))
    step = object.__new__(InsertSpareCells)
    step.config = {"DESIGN_NAME": "top"}
    step.step_dir = str(tmp_path)
    if error:
        with pytest.raises({"StepError": StepError, "StepException": StepException}[error]) as caught:
            step.run(None)
        assert type(caught.value).__name__ == error
    else:
        views, metrics = step.run(None)
        assert DesignFormat.NETLIST in views
        assert metrics["vibeic__spare__check_placement__violations"] == 0
