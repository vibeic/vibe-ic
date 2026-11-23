"""rev-row9 adversarial review of fix/analog-die-floorplan-state (analog rows 19/20 and A18).

Production functions only (flow_native_analog_die.physical_rows, analog_native_flow._views,
flow_engine.measure with the real flow/steps.json checks). The producer (the A18 macro-top
flow) is replaced by a stub that publishes a chosen State, because the native producer
publishes no State at all when OpenROAD check_power_grid fails (CalledProcessError before
state_out.json is written; test_analog_macro_top covers that native call).
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
import flow_native_analog_die as die  # noqa: E402

D31, D32 = "die_floorplan_and_macros", "io_pad_ring_and_power_distribution"
GOOD = {"design__die__area": 1690000, "design__core__area": 542422, "design__power_grid_violation__count": 0,
        "design__die__bbox": "0.0 0.0 1300.0 1300.0", "design__core__bbox": "280.32 283.5 1020.0 1016.82"}


@pytest.fixture
def plain(monkeypatch, tmp_path):
    import vibeic_temp
    monkeypatch.setattr(vibeic_temp, "current_run", lambda *a, **k: tmp_path / "run")
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(
        State=SimpleNamespace(load=lambda d: SimpleNamespace(metrics=(d or {}).get("metrics", {})))))


def _producer(monkeypatch, metrics, status="PASS", publish=True):
    import analog_native_flow as native
    calls = []

    def views(step, project, block, options, run):
        calls.append(step)
        if publish:
            folder = Path(options["attempt_dir"])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "state_out.json").write_text(json.dumps({"metrics": metrics}))
            (folder / "config.json").write_text(json.dumps({"DESIGN_NAME": "top"}))
            # The real producer writes its receipt and generator record; row 19 keeps them beside the State.
            (Path(project) / "reports/phase3").mkdir(parents=True, exist_ok=True)
            (Path(project) / "reports/phase3/analog_macro_top_run.json").write_text(
                json.dumps({"component_status": status, "outputs": []}))
            (Path(project) / "reports/phase3/analog_macro_top.json").write_text(json.dumps({"outputs": []}))
        return {"status": status, "detail": "producer " + status, "outputs": [],
                "executions": [{"returncode": 0 if status == "PASS" else 1}]}
    monkeypatch.setattr(native, "_views", views)
    return calls


def _attempt(root, run, row=D31, name="native_x"):
    return root / "reports/native" / run / row / name


def _own(root, row, attempt):
    folder = root / "steps" / row
    folder.mkdir(parents=True, exist_ok=True)
    (attempt).mkdir(parents=True, exist_ok=True)
    (attempt / "analog_results.json").write_text("{}")
    (folder / "result.json").write_text(json.dumps({"status": "X", "reports": [str(attempt / "analog_results.json")]}))


def _grade(name, result):
    import flow_engine as engine
    steps = json.loads((PROGRAMS.parent / "flow/steps.json").read_text())["steps"]
    checks = next(row for row in steps if row["name"] == name)["checks"]
    measured = engine.measure(checks, result["metrics"], {}, {"die_physical": True, "always": True})
    tool = engine.ToolResult(result.get("native_ran", False), result.get("exit_code"), result["metrics"],
                             native_steps=[{"name": name, "ran": result.get("native_ran", False),
                                            "status": result["status"], "exit_code": result.get("exit_code")}])
    return engine.evaluate(tool, measured), measured


def _rows(tmp_path, monkeypatch, metrics, status="PASS", publish=True):
    calls = _producer(monkeypatch, metrics, status, publish)
    attempt = _attempt(tmp_path, "20261123-now")
    first = die.physical_rows(D31, tmp_path, attempt, {"features": {}, "route": {"delivery_target": "gds"}}, None)
    _own(tmp_path, D31, attempt)  # the floorplan row's result of this run names its own attempt
    second = die.physical_rows(D32, tmp_path, tmp_path / "d32", {"features": {}, "route": {"delivery_target": "gds"}}, None)
    return calls, first, second


def test_control_good_layout_passes_both_rows(plain, tmp_path, monkeypatch):
    calls, first, second = _rows(tmp_path, monkeypatch, GOOD)
    assert calls == ["A18"]
    assert _grade(D31, first)[0] == "PASS" and _grade(D32, second)[0] == "PASS"


def test_pdn_violations_in_the_state_fail_the_supply_row(plain, tmp_path, monkeypatch):
    _, first, second = _rows(tmp_path, monkeypatch, {**GOOD, "design__power_grid_violation__count": 3})
    status, measured = _grade(D32, second)
    assert status == "FAIL", measured


def test_state_without_a_pdn_count_is_not_a_pass(plain, tmp_path, monkeypatch):
    metrics = {k: v for k, v in GOOD.items() if k != "design__power_grid_violation__count"}
    _, first, second = _rows(tmp_path, monkeypatch, metrics)
    assert _grade(D32, second)[0] == "NOT_MEASURED"


def test_state_without_die_or_core_area_is_not_a_floorplan_pass(plain, tmp_path, monkeypatch):
    metrics = {k: v for k, v in GOOD.items() if k not in ("design__die__area", "design__core__area")}
    _, first, _ = _rows(tmp_path, monkeypatch, metrics)
    assert _grade(D31, first)[0] == "NOT_MEASURED"


def test_failed_producer_with_no_state_fails_19_and_does_not_pass_20(plain, tmp_path, monkeypatch):
    # e.g. check_power_grid on a rail fails: the native producer raises before state_out.json
    _, first, second = _rows(tmp_path, monkeypatch, GOOD, status="FAIL", publish=False)
    assert first["status"] == "FAIL" and _grade(D31, first)[0] == "FAIL"
    assert _grade(D32, second)[0] != "PASS"


def test_a_good_state_left_by_an_earlier_run_is_not_read_when_this_run_failed(plain, tmp_path, monkeypatch):
    old = _attempt(tmp_path, "20261117-old")
    old.mkdir(parents=True)
    (old / "state_out.json").write_text(json.dumps({"metrics": GOOD}))
    (old / "config.json").write_text(json.dumps({"DESIGN_NAME": "top"}))
    _, first, second = _rows(tmp_path, monkeypatch, GOOD, status="FAIL", publish=False)
    assert _grade(D32, second)[0] != "PASS", second
    assert str(old) not in json.dumps(second)


def test_from_a18_without_a_floorplan_state_runs_the_producer(plain, tmp_path, monkeypatch):
    """--from A18 with no row-19 State: A18 itself reaches the producer (top.generate)."""
    import analog_native_flow as native
    import analog_macro_top_gen as top
    reached = []

    def generate(project):
        reached.append("generate")
        raise top.Refusal("REVIEW_STOP", "producer reached")
    monkeypatch.setattr(top, "generate", generate)
    options = {"features": {"digital_physical": False}, "config": {}, "attempt_dir": str(tmp_path / "a18"),
               "a18_io_supply": {"status": "NOT_APPLICABLE"}}
    (tmp_path / "reports/phase3").mkdir(parents=True, exist_ok=True)
    result = native._views("A18", tmp_path, {"name": "die"}, options, lambda *a, **k: None)
    assert reached == ["generate"]
    assert "Consumed this run's floorplan-row State" not in (result.get("detail") or "")
    assert result["status"] != "PASS"
