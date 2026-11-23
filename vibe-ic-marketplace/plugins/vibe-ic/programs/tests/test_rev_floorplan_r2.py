"""rev-row9 r2 negative tests for fix/analog-die-floorplan-state 44fda75a65.

Each test builds a state in which row 19 (die_floorplan_and_macros) or row 20
(io_pad_ring_and_power_distribution) must NOT pass, and drives the production
functions (flow_native_analog_die.physical_rows, analog_native_flow._views,
flow_engine.measure/evaluate with the real steps.json checks). The producer is
replaced by a stub that publishes a chosen State, as in test_rev_floorplan_state.
Adopted on fix/floorplan-state-hardening: the producer stub also writes the receipt the real
producer writes (reports/phase3/analog_macro_top_run.json), and tests that grade a good State
pass the generator record, since an unknown build is no longer graded (N2).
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
IC = {"delivery_target": "gds"}
IP = {"delivery_target": "ip_hardmacro"}


@pytest.fixture
def plain(monkeypatch, tmp_path):
    import vibeic_temp
    monkeypatch.setattr(vibeic_temp, "current_run", lambda *a, **k: tmp_path / "run")
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(
        State=SimpleNamespace(load=lambda d: SimpleNamespace(metrics=(d or {}).get("metrics", {})))))


def _producer(monkeypatch, metrics, status="PASS", publish=True, record=None, raw=None):
    import analog_native_flow as native
    calls = []

    def views(step, project, block, options, run):
        calls.append((step, dict(options.get("features") or {})))
        if (options.get("features") or {}).get("digital_physical") is True:
            return {"status": "NOT_APPLICABLE", "detail": "digital top owns it", "outputs": []}
        if publish:
            folder = Path(options["attempt_dir"])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "state_out.json").write_text(raw if raw is not None else json.dumps({"metrics": metrics}))
            (folder / "config.json").write_text(json.dumps({"DESIGN_NAME": "top"}))
            if record is not None:
                (folder / "analog_macro_top.json").write_text(json.dumps(record))
            # The real producer writes its receipt; row 19 keeps it beside the State.
            (Path(project) / "reports/phase3").mkdir(parents=True, exist_ok=True)
            (Path(project) / "reports/phase3/analog_macro_top_run.json").write_text(
                json.dumps({"component_status": status, "reason": "producer " + status, "outputs": []}))
        return {"status": status, "detail": "producer " + status, "outputs": [],
                "executions": [{"returncode": 0 if status == "PASS" else 1}]}
    monkeypatch.setattr(native, "_views", views)
    return calls


def _attempt(root, run="20261123-now", row=D31, name="native_x"):
    return root / "reports/native" / run / row / name


def _own(root, row, attempt):
    folder = root / "steps" / row
    folder.mkdir(parents=True, exist_ok=True)
    attempt.mkdir(parents=True, exist_ok=True)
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
    return engine.evaluate(tool, measured)


def _rows(tmp_path, options, **producer):
    _producer_calls = producer.pop("calls_into", None)
    attempt = _attempt(tmp_path)
    first = die.physical_rows(D31, tmp_path, attempt, dict(options), None)
    _own(tmp_path, D31, attempt)
    second = die.physical_rows(D32, tmp_path, tmp_path / "d32", dict(options), None)
    return first, second


# --- 1. missing macro / nothing published -------------------------------------------------
def test_missing_state_neither_row_passes(plain, tmp_path, monkeypatch):
    _producer(monkeypatch, GOOD, status="FAIL", publish=False)
    first, second = _rows(tmp_path, {"features": {}, "route": IC})
    assert first["status"] != "PASS" and second["status"] != "PASS"


# --- 2. other run's implementation -------------------------------------------------------
def test_other_runs_state_in_steps_folder_of_an_unrelated_row_is_not_graded(plain, tmp_path, monkeypatch):
    """A LibreLane State left in steps/<earlier row>/ (not reports/native) has no ownership check
    in earlier_state_path. Row 19 must still be measured from this run's macro-top implementation."""
    calls = _producer(monkeypatch, GOOD, record={"outputs": []})
    stale = tmp_path / "steps" / "analog_characterized_views" / "old"
    stale.mkdir(parents=True)
    (stale / "state_out.json").write_text(json.dumps({"metrics": {"design__die__area": 1, "design__core__area": 1}}))
    (stale / "config.json").write_text("{}")
    first = die.physical_rows(D31, tmp_path, _attempt(tmp_path), {"features": {}, "route": IC}, None)
    # hole if the producer never ran and row 19 graded the foreign State
    assert calls, f"producer not run; row 19 graded {first['metrics'].get('state_identity')} -> {first['status']}"


# --- 3. empty / truncated tool report ------------------------------------------------------
def test_empty_state_metrics_not_pass(plain, tmp_path, monkeypatch):
    _producer(monkeypatch, {}, record={"outputs": []})
    first, second = _rows(tmp_path, {"features": {}, "route": IC})
    assert first["status"] != "PASS"
    assert _grade(D32, second) != "PASS"


def test_truncated_state_not_pass(plain, tmp_path, monkeypatch):
    _producer(monkeypatch, GOOD, raw='{"metrics": {"design__die__area": 16')
    try:
        first = die.physical_rows(D31, tmp_path, _attempt(tmp_path), {"features": {}, "route": IC}, None)
    except ValueError:
        return  # an exception is not a PASS; the engine records the adapter failure
    assert first["status"] != "PASS"


def test_pdn_violations_fail_row_20(plain, tmp_path, monkeypatch):
    _producer(monkeypatch, {**GOOD, "design__power_grid_violation__count": 3}, record={"outputs": []})
    _, second = _rows(tmp_path, {"features": {}, "route": IC})
    assert _grade(D32, second) == "FAIL"


# --- 4. die smaller than the macro (core) -------------------------------------------------
@pytest.mark.xfail(strict=True, reason="rev-row9 r2 observation: row 19 has checks: [] for every chip on main; "
                   "a die-vs-core check would be a new threshold, not asked (verdict rule unchanged)")
def test_die_smaller_than_core_box(plain, tmp_path, monkeypatch):
    """Row 19 has checks: [] in steps.json on main too (all chips). Records whether head grades it."""
    _producer(monkeypatch, {**GOOD, "design__die__area": 100, "design__core__area": 542422}, record={"outputs": []})
    first, _ = _rows(tmp_path, {"features": {}, "route": IC})
    assert first["status"] != "PASS"


# --- 5. wrong build named -----------------------------------------------------------------
def test_ip_route_die_state_not_pass(plain, tmp_path, monkeypatch):
    _producer(monkeypatch, GOOD, record={"outputs": []})
    first, second = _rows(tmp_path, {"features": {}, "route": IP})
    assert first["status"] != "PASS" and second["status"] != "PASS"
    assert "die with pad ring" in first["detail"] and "die with pad ring" in second["detail"]


def test_ic_route_hard_macro_state_not_graded_as_the_die(plain, tmp_path, monkeypatch):
    """Converse of B1: a HARDMACRO State on a die route (gds) is not the die-with-pad-ring deliverable."""
    _producer(monkeypatch, GOOD, record={"deliverable": "HARDMACRO"})
    first, second = _rows(tmp_path, {"features": {}, "route": IC})
    assert first["status"] != "PASS" and second["status"] != "PASS"


def test_unknown_build_is_not_named_die_with_pad_ring(plain, tmp_path, monkeypatch):
    """No generator record beside the State: the build is unknown, not 'die with pad ring'."""
    _producer(monkeypatch, GOOD)  # no record written, none in the project either
    first, _ = _rows(tmp_path, {"features": {}, "route": IC})
    assert first["status"] != "PASS" or "die with pad ring" not in first["detail"]


def test_missing_route_not_pass(plain, tmp_path, monkeypatch):
    """main's die rows refuse when the delivery selection is absent (flow_native_analog_die.execute)."""
    _producer(monkeypatch, GOOD, record={"outputs": []})
    first, second = _rows(tmp_path, {"features": {}})
    assert first["status"] != "PASS" and second["status"] != "PASS"


# --- 6. digital chip on the analog path ---------------------------------------------------
def test_digital_chip_never_passes_through_the_analog_rows(plain, tmp_path, monkeypatch):
    _producer(monkeypatch, GOOD, record={"outputs": []})
    first, second = _rows(tmp_path, {"features": {"digital_physical": True}, "route": IC})
    assert first["status"] != "PASS" and second["status"] != "PASS"


# --- 7. producer FAIL with a published State ----------------------------------------------
def test_producer_fail_with_state_published(plain, tmp_path, monkeypatch):
    """The macro-top producer writes state_out.json before deciding route DRC / disconnected pins.
    Records whether row 19 hides the producer's FAIL (observation)."""
    _producer(monkeypatch, GOOD, status="FAIL", record={"outputs": []})
    first, _ = _rows(tmp_path, {"features": {}, "route": IC})
    assert "FAIL" in first["detail"]


# --- 8. A18 reuse keeps main's acceptance of the receipt ----------------------------------
def test_a18_reuse_keeps_native_output_check(plain, tmp_path, monkeypatch):
    import analog_native_flow as native
    import analog_macro_top_gen as top
    attempt = _attempt(tmp_path)
    attempt.mkdir(parents=True)
    (attempt / "state_out.json").write_text(json.dumps({"metrics": GOOD}))
    (attempt / "config.json").write_text("{}")
    (attempt / "analog_macro_top_run.json").write_text(json.dumps(
        {"component_status": "PASS", "checks": {}, "outputs": [str(tmp_path / "missing.gds")]}))
    _own(tmp_path, D31, attempt)
    (tmp_path / "reports/phase3").mkdir(parents=True, exist_ok=True)
    (tmp_path / top.RECORD).write_text(json.dumps({"outputs": []}))
    monkeypatch.setattr(top, "generate", lambda *a, **k: pytest.fail("A18 should reuse"))
    monkeypatch.setattr(native, "_a18_metrics", lambda project, evidence: {"status": "PASS", "metrics": {}})
    options = {"features": {"digital_physical": False}, "config": {}, "attempt_dir": str(tmp_path / "a18"),
               "a18_io_supply": {"status": "NOT_APPLICABLE"}}
    result = native._views("A18", tmp_path, {"name": "die"}, options, None)
    assert result["status"] != "PASS", "reuse path drops main's 'PASS needs its native outputs on disk' check"
