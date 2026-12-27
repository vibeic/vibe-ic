import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")
from librelane.state import DesignFormat
from librelane.steps import StepError, StepException

import flow_ic_checks as checks


def native_report(verdict, count):
    rules = {rule: {"violations": 0, "checked": 0} for rule in
             ("LU.1", "LU.2", "LU.3", "LU.4", "LU.5", "IO.1", "IO.2", "IO.3", "IO.4")}
    rules["LU.1"].update(violations=count, checked=8)
    return {"verdict": verdict, "violations": count, "errors": [], "rules": rules}


def native_case(tmp_path, monkeypatch, report, *, returncode=0, write_report=True):
    from flow_native_adapters import Commands
    import _klayout_launch

    pdk = tmp_path / "gf180mcuD"
    recipe = pdk / "libs.tech/librelane/cvc"
    recipe.mkdir(parents=True)
    (recipe / "cdl.awk").write_text("{print}\n")
    (recipe / "power.awk").write_text('BEGIN {print "SUPPLY power 5"; print "RETURN power 0"}\n')
    cdl = pdk / "libs.ref/cells/cdl/cells.cdl"
    cdl.parent.mkdir(parents=True)
    cdl.write_text("")
    liberty = tmp_path / "cells.lib"
    liberty.write_text('library(cells) {\nnom_voltage : 3.3;\n'
                       'voltage_map(SUPPLY,3.3);\nvoltage_map(RETURN,0);\n}\n')
    spice = tmp_path / "actual.spice"
    spice.write_text(".subckt device SUPPLY RETURN\n.ends\n")
    netlist = tmp_path / "actual.v"
    netlist.write_text("module device(); endmodule\n")
    gds = tmp_path / "actual.gds"
    gds.write_bytes(b"retained layout")
    engine = tmp_path / "native/gf180_latchup.py"
    engine.parent.mkdir()
    engine.write_text("native checker entry\n")
    monkeypatch.setattr(_klayout_launch, "find_engine", lambda *args: engine)
    calls = []
    original = Commands.run

    def run(self, argv, *args, **kwargs):
        if argv[0] != "env":
            return original(self, argv, *args, **kwargs)
        calls.append(list(map(str, argv)))
        environment = dict(word.split("=", 1) for word in argv[1:-4])
        if write_report:
            Path(environment["PL_OUT"]).write_text(json.dumps(report))
        return SimpleNamespace(returncode=returncode, stdout="", stderr="native diagnostic")

    monkeypatch.setattr(Commands, "run", run)
    step = SimpleNamespace(step_dir=str(tmp_path), config={
        "PDK_ROOT": str(tmp_path), "PDK": "gf180mcuD", "STD_CELL_LIBRARY": "cells",
        "VDD_NETS": ["SUPPLY"], "GND_NETS": ["RETURN"], "LIB": [str(liberty)],
        "RT_MAX_LAYER": "Metal3",
        "DESIGN_NAME": "device"})
    state = {DesignFormat.GDS: str(gds), DesignFormat.SPICE: str(spice),
             DesignFormat.NETLIST: str(netlist)}
    return step, state, calls, liberty


@pytest.mark.parametrize("verdict,count", [("PASS", 0), ("FAIL", 4)])
def test_step90_uses_native_count_and_actual_pdk_voltages(tmp_path, monkeypatch, verdict, count):
    report = native_report(verdict, count)
    step, state, calls, _ = native_case(tmp_path, monkeypatch, report)
    _, metrics = checks.LatchupRules.run(step, state)
    assert metrics["final_perc_latchup_errors"] == count
    supplies = json.loads((tmp_path / "latchup_supplies.json").read_text())
    assert supplies == {"metal_level": 5, "mim_option": "B", "supplies": [
        {"net": "RETURN", "voltage": 0.0}, {"net": "SUPPLY", "voltage": 3.3}]}
    assert f"PL_GDS={state[DesignFormat.GDS]}" in calls[0]
    assert calls[0][-4:] == ["klayout", "-b", "-r", str(tmp_path / "native/gf180_latchup.py")]
    assert json.loads((tmp_path / "gf180_latchup.json").read_text()) == report


@pytest.mark.parametrize("report", [
    {"verdict": "ERROR", "violations": 0, "errors": ["No physical supply pad"]},
    {"verdict": "PASS", "violations": 0, "errors": ["Incomplete extraction"]},
    {"verdict": "PASS"},
    {"verdict": "PASS", "violations": None},
    {"verdict": "PASS", "violations": 0, "rules": {}},
    {"verdict": "PASS", "violations": 0, "rules": {"LU.1": {"violations": 0}}},
    {"verdict": "PASS", "violations": 0, "rules": ["LU.1"]},
])
def test_unmeasured_native_report_cannot_make_a_zero(tmp_path, monkeypatch, report):
    step, state, _, _ = native_case(tmp_path, monkeypatch, report)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)


def test_native_rule_sum_cannot_disappear_into_zero(tmp_path, monkeypatch):
    report = native_report("FAIL", 2)
    report["violations"] = 0
    step, state, _, _ = native_case(tmp_path, monkeypatch, report)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)


def test_native_fail_verdict_cannot_become_zero_pass(tmp_path, monkeypatch):
    step, state, _, _ = native_case(tmp_path, monkeypatch, native_report("FAIL", 0))
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)


def test_supply_context_tracks_selected_characterized_voltage(tmp_path, monkeypatch):
    step, state, _, liberty = native_case(tmp_path, monkeypatch, native_report("PASS", 0))
    liberty.write_text(liberty.read_text().replace("voltage_map(SUPPLY,3.3)", "voltage_map(SUPPLY,2.5)"))
    checks.LatchupRules.run(step, state)
    supplies = json.loads((tmp_path / "latchup_supplies.json").read_text())["supplies"]
    assert next(rail["voltage"] for rail in supplies if rail["net"] == "SUPPLY") == 2.5


def test_native_invocation_error_is_not_a_pass(tmp_path, monkeypatch):
    step, state, _, _ = native_case(tmp_path, monkeypatch, {}, returncode=9)
    with pytest.raises(StepError, match="exited with code 9"):
        checks.LatchupRules.run(step, state)


def test_native_missing_report_is_not_a_pass(tmp_path, monkeypatch):
    step, state, _, _ = native_case(tmp_path, monkeypatch, {}, write_report=False)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)


def test_other_pdk_is_not_claimed_as_gf180_latchup(tmp_path, monkeypatch):
    step, state, _, _ = native_case(tmp_path, monkeypatch, {"verdict": "PASS", "violations": 0})
    step.config["PDK"] = "unsupported_pdk"
    with pytest.raises(StepException, match="GF180"):
        checks.LatchupRules.run(step, state)


def test_step90_keeps_zero_limit_and_requires_native_latchup_producer():
    from flow_engine import TABLE, read_json
    row = next(row for row in read_json(TABLE)["steps"]
               if row["name"] == "final_perc_esd_and_latch_up")
    from flow_engine import choose_tool
    # The chip (digital or mixed die) profile; an analog-only die runs the same steps via the analog adapter.
    tool = choose_tool(row["tool"], {"ic": True, "analog_physical": False, "digital_physical": True, "parent_checks_pad_esd": False})
    assert "VibeIC.LatchupRules" in tool["steps"]
    assert "VibeIC.ElectricalRules" in tool["steps"]
    check = next(check for check in row["checks"] if check["metric"] == "final_perc_latchup_errors")
    assert (check["operator"], check["limit"]) == ("==", 0)
    assert "tool_gap" not in row and "tool_gap" not in check
    assert "LU.1" in row["applicability_reason"] and "IO.4" in row["applicability_reason"]


def test_native_stack_uses_selected_pdk_declaration_not_route_limit(tmp_path, monkeypatch):
    from pdk_family_identity import load_registry

    step, state, _, _ = native_case(tmp_path, monkeypatch, native_report("PASS", 0))
    registry = load_registry()
    entry = next(row for row in registry["pdks"] if row["name"] == step.config["PDK"])
    entry["native_gds_lvs"]["parameters"]["metal_level"] = "6LM"
    selected = tmp_path / "selected-registry.json"
    selected.write_text(json.dumps(registry))
    monkeypatch.setenv("VIBEIC_PDK_REGISTRY", str(selected))
    checks.LatchupRules.run(step, state)
    assert step.config["RT_MAX_LAYER"] == "Metal3"
    assert "METAL_LAYER_NAMES" not in step.config
    assert json.loads((tmp_path / "latchup_supplies.json").read_text())["metal_level"] == 6


def test_native_stack_requires_an_exact_pdk_distribution(tmp_path, monkeypatch):
    step, state, calls, _ = native_case(tmp_path, monkeypatch, native_report("PASS", 0))
    step.config["PDK"] = "gf180mcuUnregistered"
    import shutil
    shutil.copytree(tmp_path / "gf180mcuD", tmp_path / step.config["PDK"])
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)
    assert calls == []


@pytest.mark.parametrize("option", ["A", "B", None])
def test_native_mim_option_comes_from_selected_pdk_declaration(tmp_path, monkeypatch, option):
    from pdk_family_identity import load_registry

    step, state, _, _ = native_case(tmp_path, monkeypatch, native_report("PASS", 0))
    registry = load_registry()
    entry = next(row for row in registry["pdks"] if row["name"] == step.config["PDK"])
    parameters = entry["native_gds_lvs"]["parameters"]
    if option is None:
        parameters.pop("mim_option", None)
    else:
        parameters["mim_option"] = option
    selected = tmp_path / "selected-registry.json"
    selected.write_text(json.dumps(registry))
    monkeypatch.setenv("VIBEIC_PDK_REGISTRY", str(selected))
    checks.LatchupRules.run(step, state)
    assert json.loads((tmp_path / "latchup_supplies.json").read_text())["mim_option"] == option
