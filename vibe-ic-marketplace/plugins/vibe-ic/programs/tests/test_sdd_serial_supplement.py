import json
import sys
from types import SimpleNamespace

import pytest

from sdd_serial_supplement import serial_supplement


def _inputs():
    sites = ("ff.clock", "ff.d", "test_en", "scan_out")
    classes = {site: {"class": kind} for site, kind in zip(
        sites, ("clock", "data", "control", "scan_path"))}
    primary = {"status": "PASS", "fault_simulation": {"mode": "parallel_scan_load"},
               "faults": 8, "classes": {"detected": ["ff.clock str", "ff.d str"]}}
    serial = {"status": "PASS", "fault_simulation": {"mode": "serial"}, "faults": 8,
              "classes": {"detected": ["scan_out str"],
                          "possibly_detected": ["ff.clock str"],
                          "undetected": ["ff.clock stf", "test_en str", "test_en stf"],
                          "not_modeled": ["scan_out stf"]}}
    return primary, sites, classes, serial


def test_supplement_is_opt_in_and_primary_bytes_stay_identical():
    primary, sites, classes, serial = _inputs()
    before = json.dumps(primary)
    assert serial_supplement(primary, sites, classes) is None

    def grade(ids):
        assert ids == (0, 1, 4, 5, 6, 7)
        return serial

    result = serial_supplement(primary, sites, classes, serial_grade=grade)
    assert json.dumps(primary) == before
    assert result == {"status": "PASS", "mode": "serial", "faults_total": 8,
                      "faults_graded": 6, "serial_hard": 1, "serial_possible": 1,
                      "parallel_hard_in_subset": 1, "serial_only_fault_ids": [6],
                      "parallel_only_fault_ids": [0]}


@pytest.mark.parametrize("change", ["missing", "duplicate", "zero", "wrong_mode", "short_population"])
def test_incomplete_replay_cannot_yield_serial_counts(change):
    primary, sites, classes, serial = _inputs()
    if change == "wrong_mode":
        serial["fault_simulation"]["mode"] = "parallel_scan_load"
    elif change == "short_population":
        serial["faults"] = 6
    elif change == "zero":
        serial["classes"] = {name: [] for name in serial["classes"]}
    elif change == "missing":
        serial["classes"]["undetected"].pop()
    else:
        serial["classes"]["undetected"].append("scan_out str")
    result = serial_supplement(primary, sites, classes, serial_grade=lambda _: serial)
    assert result["status"] == "NOT_MEASURED"
    assert "serial_hard" not in result


def test_serial_primary_skips_supplement():
    primary, sites, classes, _ = _inputs()
    primary["fault_simulation"]["mode"] = "serial"

    def grade(_):
        pytest.fail("redundant serial replay")

    assert serial_supplement(primary, sites, classes, serial_grade=grade)["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("sta_screen", [False, True])
def test_production_grade_replays_subset_only_when_enabled(tmp_path, monkeypatch, sta_screen):
    import flow_atpg
    import flow_native_verification
    import production_test_fault_grade as grader

    primary, sites, classes, serial = _inputs()
    netlist = tmp_path / "routed.v"
    netlist.write_text("module top; endmodule\n")
    expanded = tmp_path / "expanded.json"
    expanded.write_text('{"scan_chains": []}')
    sdf = {"project": tmp_path, "mtm": "TYPICAL"}
    controls = {"controls": {"scan_enable": "test_en"}}
    calls = []

    def grade(simulated, top, models, program, work, **options):
        assert (simulated, top, program) == (netlist, "top", expanded)
        assert options["sdf"] is sdf and options["delay_ps"] == 4000
        calls.append(options)
        work.mkdir(exist_ok=True)
        return primary if "fault_subset" not in options else serial

    def transition_coverage(report, _text, work, step, **_options):
        (work / "production_test_grade.json").write_text(json.dumps(report))
        return {"production_test_transition_coverage_lower": 25.0}, [step], "primary"

    monkeypatch.setattr(grader, "grade", grade)
    monkeypatch.setattr(grader, "fault_sites", lambda *_: ([], sites))
    monkeypatch.setattr(grader, "liberty_logic", lambda _: {})
    monkeypatch.setattr(grader, "transition_fault_classes", lambda *_, **__: classes)
    monkeypatch.setattr(flow_atpg, "_transition_coverage", transition_coverage)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *_: ())
    monkeypatch.setattr(flow_atpg, "_pad_binding_project", lambda *_: None)
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda *_: (netlist, None))
    monkeypatch.setitem(sys.modules, "flow_dft_steps", SimpleNamespace(
        scan_intent=lambda _: (controls["controls"], {"signal": "reset"})))

    options = dict(state={"nl": netlist}, config={"DESIGN_NAME": "top"}, chain=[], model="transition",
                   delay_ps=4000, sdf=sdf, parallel_scan=controls, sta_screen=sta_screen)
    base, _, _ = flow_atpg._grade_production_set(expanded, tmp_path / "base", **options)
    assert len(calls) == 1 and calls[0]["parallel_scan"] is controls
    opt, _, _ = flow_atpg._grade_production_set(
        expanded, tmp_path / "opt", sdd_serial_supplement=True, **options)
    assert len(calls) == 3 and calls[0] == calls[1]
    if sta_screen:
        assert calls[0]["sta_screen"] == {"libraries": (), "reset": "reset"}
    else:
        assert "sta_screen" not in calls[0]
    assert "sta_screen" not in calls[2]
    assert calls[2]["fault_subset"] == (0, 1, 4, 5, 6, 7) and not calls[2].get("parallel_scan")
    assert opt.pop("production_test_transition_serial_supplement")["serial_only_fault_ids"] == [6]
    assert opt == base
    primary_bytes = (tmp_path / "base/production_test_grade.json").read_bytes()
    assert (tmp_path / "opt/production_test_grade.json").read_bytes() == primary_bytes


@pytest.mark.parametrize("requested", [False, True])
def test_small_delay_adapter_forwards_opt_in(tmp_path, monkeypatch, requested):
    import flow_atpg
    import flow_native_adapters

    calls = []
    monkeypatch.setattr(flow_atpg, "small_delay", lambda *args, **kwargs: calls.append(kwargs))
    tool = {"adapter": "small_delay_atpg", **({"serial_supplement": True} if requested else {})}
    flow_native_adapters.execute(tmp_path, tmp_path / "out", tool, {}, state={}, config={})
    assert calls == [{"state": {}, "config": {}, "sta_screen": True,
                      **({"serial_supplement": True} if requested else {})}]


def test_incomplete_primary_does_not_start_serial_replay():
    primary, sites, classes, _ = _inputs()
    primary["fault_subset"] = [0, 1]

    def grade(_):
        pytest.fail("serial replay without a complete primary")

    assert serial_supplement(primary, sites, classes, serial_grade=grade)["status"] == "NOT_MEASURED"
