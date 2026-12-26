import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")
from librelane.state import DesignFormat
from librelane.steps import StepException

import flow_ic_checks as checks


def native_case(tmp_path, monkeypatch, report, *, returncode=0, write_report=True):
    from flow_native_adapters import Commands
    import _klayout_launch

    engine = tmp_path / "perc-esd/esd_topology.py"
    engine.parent.mkdir()
    engine.touch()
    monkeypatch.setattr(_klayout_launch, "find_engine", lambda *args: engine)
    calls = []

    def run(self, argv):
        calls.append(list(map(str, argv)))
        environment = dict(word.split("=", 1) for word in argv[1:-4])
        if write_report:
            Path(environment["PE_OUT"]).write_text(json.dumps(report))
        return SimpleNamespace(returncode=returncode)

    monkeypatch.setattr(Commands, "run", run)
    step = SimpleNamespace(step_dir=str(tmp_path), config={
        "PAD_CDLS": ["/pdk/libs.ref/gf180mcu_fd_io/cdl/gf180mcu_fd_io.cdl"],
        "DESIGN_NAME": "device", "VDD_NETS": ["SUPPLY", "IO_SUPPLY"],
        "GND_NETS": ["RETURN", "IO_RETURN"],
    })
    return step, {DesignFormat.SPICE: "/design/final.spice"}, calls


@pytest.mark.parametrize("count", [0, 3])
def test_esd_topology_uses_native_verdict_and_selected_materials(tmp_path, monkeypatch, count):
    report = {"verdict": "FAIL" if count else "PASS", "violations": count, "errors": []}
    step, state, calls = native_case(tmp_path, monkeypatch, report)
    assert checks.EsdTopology.run(step, state) == ({}, {"final_esd_topology_errors": count})
    environment = dict(word.split("=", 1) for word in calls[0][1:-4])
    assert environment["PE_NETLIST"] == state[DesignFormat.SPICE]
    assert environment["PE_CELL"] == "device"
    assert environment["PE_PROFILE"] == "gf180mcu_fd_io"
    assert environment["PE_LIBS"] == step.config["PAD_CDLS"][0]
    assert json.loads(Path(environment["PE_SUPPLIES"]).read_text()) == {
        "power": ["SUPPLY", "IO_SUPPLY"], "ground": ["RETURN", "IO_RETURN"]}
    assert calls[0][-4:] == ["klayout", "-b", "-r", str(tmp_path / "perc-esd/esd_topology.py")]


@pytest.mark.parametrize("profile", ["gf180mcu_fd_io", "sky130_fd_io", "sg13g2_io"])
def test_esd_profile_follows_io_library_not_pdk_name(tmp_path, monkeypatch, profile):
    step, state, calls = native_case(tmp_path, monkeypatch,
                                   {"verdict": "PASS", "violations": 0})
    step.config.update(PDK="renamed_distribution", PAD_CDLS=[],
                       PAD_SPICE_MODELS=[f"/views/{profile}/cells.spice"])
    checks.EsdTopology.run(step, state)
    assert f"PE_PROFILE={profile}" in calls[0]


@pytest.mark.parametrize("report", [
    {"verdict": "ERROR", "violations": 0, "errors": ["abstract IO pad"]},
    {"verdict": "PASS", "violations": 0, "errors": ["missing library"]},
    {"verdict": "PASS"},
    {"verdict": "PASS", "violations": -1},
    {"verdict": "PASS", "violations": False},
    {"verdict": "PASS", "violations": 2},
    {"verdict": "FAIL", "violations": 0},
])
def test_incomplete_native_esd_cannot_publish_zero(tmp_path, monkeypatch, report):
    step, state, _ = native_case(tmp_path, monkeypatch, report)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.EsdTopology.run(step, state)


@pytest.mark.parametrize("returncode", [3, -9])
def test_native_esd_error_or_kill_is_unmeasured(tmp_path, monkeypatch, returncode):
    step, state, _ = native_case(tmp_path, monkeypatch,
        {"verdict": "PASS", "violations": 0}, returncode=returncode)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.EsdTopology.run(step, state)


def test_stale_esd_report_cannot_survive_empty_tool_output(tmp_path, monkeypatch):
    step, state, _ = native_case(tmp_path, monkeypatch, {}, write_report=False)
    report = tmp_path / "esd_topology.json"
    report.write_text('{"verdict":"PASS","violations":0}')
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.EsdTopology.run(step, state)
    assert not report.exists()


@pytest.mark.parametrize("libraries", [[], ["/views/unknown.cdl"],
    ["/gf180mcu_fd_io/cells.cdl", "/sky130_fd_io/cells.cdl"]])
def test_unknown_or_ambiguous_io_library_does_not_guess(tmp_path, monkeypatch, libraries):
    step, state, calls = native_case(tmp_path, monkeypatch, {})
    step.config["PAD_CDLS"] = libraries
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.EsdTopology.run(step, state)
    assert calls == []


def test_missing_shipped_esd_engine_remains_unmeasured(tmp_path, monkeypatch):
    import _klayout_launch
    step, state, calls = native_case(tmp_path, monkeypatch, {})
    monkeypatch.setattr(_klayout_launch, "find_engine", lambda *args: None)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.EsdTopology.run(step, state)
    assert calls == []


def test_step90_requires_native_esd_without_claiming_stress_or_current_capacity():
    import flow109_final_perc
    root = Path(checks.__file__).parents[1]
    row = next(row for row in json.loads((root / "flow/steps.json").read_text())["steps"]
               if row["name"] == "final_perc_esd_and_latch_up")
    from flow_engine import choose_tool
    # The chip (digital or mixed die) profile; an analog-only die runs the same steps via the analog adapter.
    tool = choose_tool(row["tool"], {"ic": True, "analog_physical": False, "digital_physical": True, "parent_checks_pad_esd": False})
    assert "VibeIC.EsdTopology" in tool["steps"]
    check = next(c for c in row["checks"] if c["metric"] == "final_esd_topology_errors")
    assert (check["operator"], check["limit"]) == ("==", 0)
    assert "current capacity" in row["applicability_reason"]
    assert not {"ESD protection presence", "io_supply_pad_sufficiency"} & flow109_final_perc.REQUIRED_MANUAL
