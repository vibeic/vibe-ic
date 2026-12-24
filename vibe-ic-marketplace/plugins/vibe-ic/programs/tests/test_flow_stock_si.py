from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine


def si_row():
    return next(row for row in engine.read_json(engine.TABLE)["steps"]
                if row["name"] == "candidate_signal_integrity")


@pytest.mark.parametrize("target", ["gds", "ip_hardmacro"])
def test_routed_si_runs_the_native_si_timer(target, tmp_path):
    features = engine.design_features(tmp_path, {"delivery_target": target},
                                      engine.read_json(engine.TABLE))
    tool = engine.choose_tool(si_row()["tool"], features)
    assert tool["kind"] == "adapter" and tool["adapter"] == "physical_state"
    assert tool["steps"] == ["Vyges.StaSi", "VibeIC.GlitchNoise"]
    assert tool["imports"] == ["vyges_sta_si_step", "flow_ic_checks"]
    assert "from" not in tool
    assert {(c["metric"], c["operator"], c["limit"]) for c in si_row()["checks"]
            if engine.predicate(c.get("when", "always"), features)} == {
                ("vyges__timing__setup__ws", ">=", 0),
                ("vyges__timing__hold__ws", ">=", 0),
                ("glitch__margin_violation__count", "==", 0)}


def test_pure_analog_si_keeps_analog_adapter_and_own_checks():
    features = {"analog_physical": True, "digital_physical": False,
                "ic": True, "hard_ip": False, "assembly_only": False}
    tool = engine.choose_tool(si_row()["tool"], features)
    assert tool["kind"] == "adapter"
    assert tool["adapter"] == "analog"
    assert tool["step"] == "candidate_signal_integrity"
    assert "from" not in tool
    assert {c["metric"] for c in si_row()["checks"]
            if engine.predicate(c.get("when", "always"), features)} == {
                "coupling_noise_delay_bounds"}


@pytest.mark.parametrize("setup,hold,glitch,status", [(0, 0, 0, "PASS"), (.1, .01, 0, "PASS"),
                                                      (-.001, .1, 0, "FAIL"), (.1, -.001, 0, "FAIL"),
                                                      (.1, .1, 1, "FAIL")])
def test_native_slacks_determine_si_at_original_zero_limits(setup, hold, glitch, status):
    metrics = {"vyges__timing__setup__ws": setup, "vyges__timing__hold__ws": hold,
               "glitch__margin_violation__count": glitch,
               "si_setup_slack_ns": -99, "si_hold_slack_ns": -99}
    observed = engine.measure(si_row()["checks"], metrics, {},
                              {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == status
    assert [item["value"] for item in observed] == [setup, hold, glitch]


def test_miller_numbers_cannot_substitute_for_missing_native_sta():
    observed = engine.measure(si_row()["checks"],
        {"si_setup_slack_ns": .1, "si_hold_slack_ns": .1}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == "NOT_MEASURED"


def test_nominal_sta_cannot_substitute_for_native_si():
    observed = engine.measure(si_row()["checks"],
        {"timing__setup__ws": 1, "timing__hold__ws": 1}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == "NOT_MEASURED"


def test_missing_native_si_import_is_not_measured(tmp_path, monkeypatch):
    import flow_native_analog_die as physical
    import flow_native_adapters as adapters
    import sdc_environment

    native_state = pytest.importorskip("librelane.state")
    sdc = tmp_path / "candidate.sdc"
    sdc.write_text("# Input drivers already resolved\n")

    def missing(*args, **kwargs):
        raise ImportError("native sta-si unavailable")

    monkeypatch.setattr(sdc_environment, "complete_input_drivers", lambda *args: str(sdc))
    monkeypatch.setattr(physical, "_native", missing)
    tool = engine.choose_tool(si_row()["tool"], {"analog_physical": False,
        "digital_physical": True, "ic": True, "hard_ip": False, "assembly_only": False})
    assert tool.get("adapter") == "physical_state"
    tmp_path.mkdir(exist_ok=True)
    result = adapters.execute(tmp_path, tmp_path, tool, {"delivery_target": "gds"},
                             state=native_state.State(), config={"DESIGN_NAME": "fixture"})
    assert engine.evaluate(engine.ToolResult(**result), []) == "NOT_MEASURED"
    assert "sta-si unavailable" in result["detail"]


def test_input_drivers_use_macro_liberty_from_saved_config(tmp_path):
    from sdc_environment import complete_input_drivers

    common = pytest.importorskip("librelane.common")
    fmt = pytest.importorskip("librelane.state").DesignFormat
    sdc = tmp_path / "candidate.sdc"
    sdc.write_text("current_design candidate\n")
    netlist = tmp_path / "candidate.v"
    netlist.write_text("module candidate(); endmodule\n")
    for name in ("block.gds", "block.lef", "block.lib", "cells.lib"):
        (tmp_path / name).touch()
    macro = {"gds": [str(tmp_path / "block.gds")], "lef": [str(tmp_path / "block.lef")],
             "lib": {"nom": [str(tmp_path / "block.lib")]}}
    config = {"DEFAULT_CORNER": "nom", "DESIGN_NAME": "candidate",
              "LIB": {"nom": [str(tmp_path / "cells.lib")]}, "MACROS": {"block": macro}}

    def run(argv):
        assert str(tmp_path / "block.lib") in argv[-1].read_text()
        (tmp_path / "input_driver_resolved.sdc").write_text(sdc.read_text())
        return SimpleNamespace(returncode=0, stdout="INPUT_DRIVER_PORTS_COMPLETE\n", stderr="")

    complete_input_drivers({fmt.SDC: sdc, fmt.NETLIST: netlist}, config,
                           common.Toolbox(str(tmp_path)), tmp_path, SimpleNamespace(run=run))
    assert config["MACROS"]["block"] is macro


def test_input_driver_resolution_rejects_an_sdc_for_another_top(tmp_path):
    from sdc_environment import complete_input_drivers

    state = pytest.importorskip("librelane.state")
    native_path = pytest.importorskip("librelane.common").Path
    sdc = tmp_path / "candidate.sdc"
    sdc.write_text("current_design other_top\n")
    netlist = tmp_path / "candidate.v"
    netlist.write_text("module candidate(); endmodule\n")
    native = state.State(overrides={state.DesignFormat.SDC: native_path(str(sdc)),
                                    state.DesignFormat.NETLIST: native_path(str(netlist))})
    toolbox = SimpleNamespace(get_timing_files_categorized=lambda *_: (None, ["cells.lib"], None, None))

    def run(_argv):
        (tmp_path / "input_driver_resolved.sdc").write_text("current_design candidate\n")
        return SimpleNamespace(returncode=0, stdout="INPUT_DRIVER_PORTS_COMPLETE\n", stderr=(
            "Warning 347: candidate.sdc line 1, current_design for other than top cell not supported.\n"
        ))

    with pytest.raises(ValueError, match="different top design"):
        complete_input_drivers(native, {"DEFAULT_CORNER": "nom", "DESIGN_NAME": "candidate"},
                               toolbox, tmp_path, SimpleNamespace(run=run))


@pytest.mark.parametrize("case,complete", [
    ("driver_only", True),
    ("PNR_SDC_FILE", True),
    ("FALLBACK_SDC", True),
    ("specified_slew", False),
    ("specified_fall_min", False),
    ("specified_fall_min_zero_drive", False),
    ("other_port_slew", True),
    ("missing_delay", False),
    ("missing_max", False),
    ("missing_fall", False),
    ("different_clock", False),
    ("selective_with_exception", True),
    ("selective_grouped_exception", True),
    ("selective_lost_exception", False),
    ("selective_routed_exception_only", False),
    ("selective_scoped_exception", False),
    ("selective_wrong_exception", False),
    ("selective_hold_exception", True),
    ("absent_fall_retained_exception", True),
    ("absent_fall_narrowed_exception", False),
    ("unknown_obligation", False),
    ("unresolved_port", False),
])
def test_input_driver_completion_uses_native_timing(tmp_path, case, complete):
    from sdc_environment import complete_input_drivers

    state = pytest.importorskip("librelane.state")
    native_path = pytest.importorskip("librelane.common").Path
    sdc = tmp_path / "candidate.sdc"
    source = tmp_path / "pnr.sdc"
    clocks = ("current_design candidate\ncreate_clock -period 10 [get_ports clk]\n"
              "create_clock -name separate -period 10\n")

    def delay(flags="", clock="clk"):
        return f"set_input_delay 2 -clock [get_clocks {{{clock}}}]{flags} -add_delay [get_ports {{data}}]\n"

    declared = clocks + delay()
    original = clocks + {
        "missing_delay": "",
        "missing_max": delay(" -rise -min") + delay(" -fall -min"),
        "missing_fall": delay(" -rise"),
        "different_clock": delay(clock="separate"),
    }.get(case, delay())
    original += {
        "specified_slew": "set_input_transition 0.1500 [get_ports {data}]\n",
        "specified_fall_min": "set_input_transition -fall -min 0.0700 [get_ports {data}]\n",
        "specified_fall_min_zero_drive": (
            "set_input_transition -fall -min 0.0700 [get_ports {data}]\n"
            "set_drive -rise -max 0 [get_ports {data}]\nset_drive -fall -max 0 [get_ports {data}]\n"),
        "other_port_slew": "set_input_transition 0.6100 [get_ports {clk}]\n",
    }.get(case, "")
    if case.startswith("selective_"):
        side, check = ("max", "hold") if case == "selective_hold_exception" else ("min", "setup")
        exception = f"set_false_path -{check}\\\n    -from [get_ports {{data}}]\n"
        declared_exception, routed_exception = exception, exception
        if case == "selective_lost_exception":
            routed_exception = ""
        if case == "selective_routed_exception_only":
            declared_exception = ""
        if case == "selective_wrong_exception":
            routed_exception = exception.replace("-setup", "-hold")
        if case == "selective_scoped_exception":
            declared_exception = routed_exception = (
                exception.rstrip() + "\\\n    -to [get_clocks {clk}]\n"
            )
        if case == "selective_grouped_exception":
            routed_exception = exception.replace("[get_ports {data}]", "[list [get_ports {data}] "
                                                 "[get_ports {other}]]")
        declared = clocks + delay(f" -{side}") + declared_exception
        original = clocks + delay(f" -rise -{side}") + delay(f" -fall -{side}") + routed_exception
    if case.startswith("absent_fall_"):
        rise = 'set_false_path -setup -rise_from [get_ports {data}]\n'
        fall = 'set_false_path -fall_from [get_ports {data}]'
        timing = clocks + delay(" -rise -min") + rise
        declared = timing + fall + "\n"
        routed_scope = " -to [get_pins {capture/D}]" if case == "absent_fall_narrowed_exception" else ""
        original = timing + fall + routed_scope + "\n"
    if case == "unresolved_port":
        original += "set_case_analysis 1 [get_ports {retired_port}]\n"
    sdc.write_text(original)
    if case != "unknown_obligation":
        source.write_text(declared)
    netlist = tmp_path / "candidate.v"
    netlist.write_text("module candidate(input clk, data); endmodule\n")
    native = state.State(overrides={state.DesignFormat.SDC: native_path(str(sdc)),
                                    state.DesignFormat.NETLIST: native_path(str(netlist))})
    toolbox = SimpleNamespace(get_timing_files_categorized=lambda *_: (None, ["cells.lib"], None, None))
    config = {"DEFAULT_CORNER": "nom", "DESIGN_NAME": "candidate", "SYNTH_DRIVING_CELL": "buf/Y",
              "PNR_SDC_FILE": str(source)}
    if case in ("PNR_SDC_FILE", "FALLBACK_SDC"):
        config[case] = [config.pop("PNR_SDC_FILE")]

    def run(argv):
        if argv[-1].name == "declared_input_delays.tcl":
            (tmp_path / "declared_input_delays.sdc").write_text(declared)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        (tmp_path / "input_driver_resolved.sdc").write_text(original)
        report = "INPUT_DRIVER_PORT data\ncheck_setup -no_input_delay -verbose\n"
        if case == "missing_delay":
            report += "Warning: There is 1 input port missing set_input_delay.\n  data\n"
        diagnostic = ("Warning 366: candidate.sdc line 4, port 'retired_port' not found."
                      if case == "unresolved_port" else "")
        return SimpleNamespace(returncode=0, stdout=report + "INPUT_DRIVER_PORTS_COMPLETE",
                               stderr=diagnostic)

    result = complete_input_drivers(native, config, toolbox, tmp_path, SimpleNamespace(run=run))
    assert sdc.read_text() == original
    if complete:
        assert Path(result).read_text() == original + (
            "\n# LibreLane default driving cells\nset_driving_cell -lib_cell buf -pin Y [get_ports {data}]\n"
        )
    else:
        assert result == str(sdc)
        assert not (tmp_path / "signal_integrity.sdc").exists()


def test_native_si_tool_failure_cannot_pass_from_positive_slack():
    observed = engine.measure(si_row()["checks"],
        {"vyges__timing__setup__ws": 1, "vyges__timing__hold__ws": 1,
         "glitch__margin_violation__count": 0}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    native = engine.ToolResult(ran=True, exit_code=1, native_steps=[
        {"name": "Vyges.StaSi", "ran": True, "exit_code": 1, "status": "FAIL"}])
    assert engine.evaluate(native, observed) == "FAIL"


def test_assembly_si_uses_the_same_native_state_producer():
    tool = engine.choose_tool(si_row()["tool"], {"assembly_only": True,
        "analog_physical": False, "digital_physical": False, "ic": False, "hard_ip": False})
    assert tool.get("adapter") == "physical_state"
    assert tool["steps"] == ["Vyges.StaSi"]
    assert tool["imports"] == ["vyges_sta_si_step"]


def test_unmeasured_glitch_noise_does_not_pass():
    observed = engine.measure(si_row()["checks"],
        {"vyges__timing__setup__ws": 1, "vyges__timing__hold__ws": 1}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == "NOT_MEASURED"
    glitch = next(item for item in observed if item["metric"] == "glitch__margin_violation__count")
    assert "glitch__unresolved__count__reason" in glitch["missing"]


@pytest.mark.parametrize("repeat_fails", [True, False])
def test_repeated_si_corner_keeps_independent_case_results(tmp_path, monkeypatch, repeat_fails):
    pytest.importorskip("librelane")
    import glitch_noise as glitch
    from flow_ic_checks import DesignFormat, GlitchNoise

    corner = "nominal"
    tech = tmp_path / "test_pdk" / "libs.tech" / "ngspice"
    tech.mkdir(parents=True)
    owner = SimpleNamespace(
        step_dir=tmp_path / "step",
        config={"PDK_ROOT": tmp_path, "PDK": "test_pdk", "DEFAULT_CORNER": corner,
                "STA_CORNERS": [corner, corner], "CELL_SPICE_MODELS": ["cells.sp"],
                "VDD_PIN": "VDD", "GND_PIN": "VSS"},
        toolbox=SimpleNamespace(
            get_timing_files_categorized=lambda *_: (None, ["cells.lib"], None, None),
            filter_views=lambda *_: ["design.spef"],
        ),
    )
    owner.step_dir.mkdir()
    owner.measure = GlitchNoise.measure.__get__(owner)

    def analyze(*args, **kwargs):
        return {}, [{"reason": "pending"}], {"stage_seconds": {"openroad": 0}, "linear": {"seconds": 0}}

    def settle(pending, **kwargs):
        # The linear peaks of the route are on disk before the first transistor deck.
        assert (owner.step_dir / "glitch_linear_peaks.json").is_file()
        first, repeated = [case for case, _ in pending]
        # One of the two same-name corners fails; whichever it is, its summary must not be replaced by
        # the other one's PASS (03_corner_prestage_r5_duplicate_corner_reverse.json).
        failing, passing = (repeated, first) if repeat_fails else (first, repeated)
        failing.update(verdict="FAIL", reason="simulated")
        passing.update(verdict="PASS", reason="simulated")
        return {}

    def summary(cases, voltage):
        return {"violations": sum(c["verdict"] == "FAIL" for c in cases), "judged": len(cases),
                "simulated": len(cases), "victims": 1, "peak_max_v": 0.7, "state_changing_violations": 0,
                "observed": 0, "observed_by_scope": {}, "uncoupled": 0, "safe_by_bound": 0,
                "not_measured": 0}

    monkeypatch.setattr(glitch, "read_liberty", lambda path: {"path": path, "cells": {}, "voltage": 1.8})
    monkeypatch.setattr(glitch, "analyze_corner", analyze)
    monkeypatch.setattr(glitch, "settle", settle)
    monkeypatch.setattr(glitch, "correlate", lambda *args, **kwargs: {})
    monkeypatch.setattr(glitch, "contradicted_nets", lambda *args: set())
    monkeypatch.setattr(glitch, "reopen_bound_passes", lambda *args: [])
    monkeypatch.setattr(glitch, "summary", summary)

    _, metrics = GlitchNoise.run(owner, {DesignFormat.SPEF: {corner: "design.spef"}})
    assert metrics["glitch__margin_violation__count"] == 1


def test_shadow_on_step70_leaves_no_state_a_later_row_can_load(tmp_path, monkeypatch):
    """With the judgement shadow on, the zero-threshold RCX State and config, its SPEF and the re-run
    stay outside the row; the real nearest-earlier-State lookup after Step 70 loads the native State."""
    import json
    import os
    import librelane.steps.openroad as openroad
    import glitch_noise as glitch
    from flow_ic_checks import DesignFormat, GlitchNoise, SHADOW_RCX_ZERO_REPORT
    from flow_native_analog_die import earlier_state_path
    from librelane.state import State

    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    project = tmp_path / "project"
    row = project / "steps/candidate_signal_integrity/vibeic_glitchnoise"
    row.mkdir(parents=True)
    native_state = row / "state_out.json"
    native_state.write_text("{}")
    (row / "config.json").write_text("{}")
    os.utime(native_state, (1, 1))
    corner = "nominal"
    tech = tmp_path / "test_pdk" / "libs.tech" / "ngspice"
    tech.mkdir(parents=True)
    owner = SimpleNamespace(
        step_dir=row, rcx_config={},
        config={"PDK_ROOT": tmp_path, "PDK": "test_pdk", "DEFAULT_CORNER": corner,
                "STA_CORNERS": [corner], "CELL_SPICE_MODELS": ["cells.sp"],
                "VDD_PIN": "VDD", "GND_PIN": "VSS"},
        toolbox=SimpleNamespace(
            get_timing_files_categorized=lambda *_: (None, ["cells.lib"], None, None),
            filter_views=lambda *_: ["design.spef"],
        ),
    )
    owner.measure = GlitchNoise.measure.__get__(owner)
    owner.zero_coupling_shadow = GlitchNoise.zero_coupling_shadow.__get__(owner)

    class ExtractedRCX:
        def __init__(self, config, state):
            self.state = state

        def start(self, toolbox, step_dir):
            folder = Path(step_dir)
            (folder / "nom").mkdir(parents=True)
            (folder / "state_out.json").write_text("{}")
            (folder / "config.json").write_text("{}")
            (folder / "nom" / "design.nom.spef").write_text("*SPEF")
            (folder / "nom" / "rcx.process_stats.json").write_text(json.dumps({"peak_rss_mib": 1}))
            return State(self.state, overrides={DesignFormat.SPEF: {"nom": str(folder / "nom/design.nom.spef")}})

    def analyze(*args, **kwargs):
        return {"nets": {}}, [{"reason": "pending", "net": "n", "state": "high", "scope": "core",
                               "receivers": []}], {"stage_seconds": {"openroad": 0}, "linear": {"seconds": 0}}

    def settle(pending, **kwargs):
        for case, _ in pending:
            case.update(verdict="PASS", reason="simulated")
        return {}

    def summary(cases, voltage):
        return {"violations": 0, "judged": len(cases), "simulated": len(cases), "victims": 1,
                "peak_max_v": 0.1, "state_changing_violations": 0, "observed": 0, "observed_by_scope": {},
                "uncoupled": 0, "safe_by_bound": 0, "not_measured": 0}

    monkeypatch.setattr(openroad, "RCX", ExtractedRCX)
    monkeypatch.setattr(glitch, "read_liberty", lambda path: {"path": path, "cells": {}, "voltage": 1.8})
    monkeypatch.setattr(glitch, "analyze_corner", analyze)
    monkeypatch.setattr(glitch, "settle", settle)
    monkeypatch.setattr(glitch, "correlate", lambda *args, **kwargs: {})
    monkeypatch.setattr(glitch, "contradicted_nets", lambda *args: set())
    monkeypatch.setattr(glitch, "reopen_bound_passes", lambda *args: [])
    monkeypatch.setattr(glitch, "summary", summary)

    owner.measure(State({DesignFormat.SPEF: {corner: "design.spef"}}), judgement_shadow=True)
    reports = [str(path) for path in row.parent.rglob("*") if path.is_file()]
    engine.write_json(row.parent / "result.json", {"reports": reports})

    assert earlier_state_path(project, "candidate_timing_closure") == native_state
    report = json.loads((row / "glitch_noise.json").read_text())["judgement_shadow"]["rcx_zero"]
    assert report["status"] == "PASS" and report["rcx_process_stats"] == {"nom": {"peak_rss_mib": 1}}
    assert (row / SHADOW_RCX_ZERO_REPORT).is_file()
    left = sorted(str(p.relative_to(row)) for p in row.rglob("*") if p.is_file())
    assert left == sorted(["config.json", "glitch_linear_peaks.json", "glitch_noise.json", "glitch_progress.json",
                           "state_out.json", SHADOW_RCX_ZERO_REPORT])
    assert list((tmp_path / "tmp").glob("vibeic-glitch-shadow-*")) == []


def test_shadow_scratch_is_removed_when_the_step_fails(tmp_path, monkeypatch):
    import tempfile
    import glitch_noise as glitch
    from flow_ic_checks import DesignFormat, GlitchNoise

    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", None)
    corner = "nominal"
    tech = tmp_path / "test_pdk" / "libs.tech" / "ngspice"
    tech.mkdir(parents=True)
    owner = SimpleNamespace(
        step_dir=tmp_path / "step", rcx_config={},
        config={"PDK_ROOT": tmp_path, "PDK": "test_pdk", "DEFAULT_CORNER": corner,
                "STA_CORNERS": [corner], "CELL_SPICE_MODELS": ["cells.sp"],
                "VDD_PIN": "VDD", "GND_PIN": "VSS"},
        toolbox=SimpleNamespace(
            get_timing_files_categorized=lambda *_: (None, ["cells.lib"], None, None),
            filter_views=lambda *_: ["design.spef"],
        ),
    )
    owner.step_dir.mkdir()

    def analyze(*args, **kwargs):
        raise ZeroDivisionError("analysis defect")

    monkeypatch.setattr(glitch, "read_liberty", lambda path: {"path": path, "cells": {}, "voltage": 1.8})
    monkeypatch.setattr(glitch, "analyze_corner", analyze)
    with pytest.raises(ZeroDivisionError):
        GlitchNoise.measure(owner, {DesignFormat.SPEF: {corner: "design.spef"}}, judgement_shadow=True)
    assert list((tmp_path / "tmp").glob("vibeic-glitch-shadow-*")) == []


@pytest.mark.parametrize("places_io_cell", [True, False])
def test_io_cell_spice_joins_the_deck_cells_only_when_the_design_places_io_cells(tmp_path, monkeypatch, places_io_cell):
    pytest.importorskip("librelane")
    import glitch_noise as glitch
    from flow_ic_checks import DesignFormat, GlitchNoise

    corner = "nominal"
    tech = tmp_path / "test_pdk" / "libs.tech" / "ngspice"
    tech.mkdir(parents=True)
    lef = tmp_path / "io.lef"
    lef.write_text("MACRO IO_IN_C\nEND IO_IN_C\n")
    netlist = tmp_path / "design.nl.v"
    netlist.write_text("module top;\n" + ("  IO_IN_C u_pad (.Y(a));\n" if places_io_cell else "") + "  INV u1 (.A(a));\nendmodule\n")
    owner = SimpleNamespace(
        step_dir=tmp_path / "step",
        config={"PDK_ROOT": tmp_path, "PDK": "test_pdk", "DEFAULT_CORNER": corner,
                "STA_CORNERS": [corner], "CELL_SPICE_MODELS": ["cells.sp"],
                "PAD_LEFS": [str(lef)], "PAD_SPICE_MODELS": ["io.spice", "io.cdl"],
                "DESIGN_NAME": "top", "VDD_PIN": "VDD", "GND_PIN": "VSS"},
        toolbox=SimpleNamespace(
            get_timing_files_categorized=lambda *_: (None, ["cells.lib"], None, None),
            filter_views=lambda *_: ["design.spef"],
        ),
    )
    owner.step_dir.mkdir()
    owner.measure = GlitchNoise.measure.__get__(owner)
    seen = {}

    def characterizer(libraries, cells, *args):
        seen["characterizer"] = list(cells)
        return lambda receivers, drivers: ({}, {}, {})

    def settle(pending, **kwargs):
        seen["settle"] = list(kwargs["cell_sources"])
        for case, _ in pending:
            case.update(verdict="PASS", reason="simulated")
        return {}

    monkeypatch.setattr(glitch, "read_liberty", lambda path: {"path": path, "cells": {}, "voltage": 1.8, "time_s": 1e-9})
    monkeypatch.setattr(glitch, "characterizer", characterizer)
    monkeypatch.setattr(glitch, "sta_slews", lambda *a, **k: None)
    monkeypatch.setattr(glitch, "analyze_corner", lambda *a, **k: (
        {}, [{"reason": "pending"}], {"stage_seconds": {"openroad": 0}, "linear": {"seconds": 0}}))
    monkeypatch.setattr(glitch, "settle", settle)
    monkeypatch.setattr(glitch, "correlate", lambda *args, **kwargs: {})
    monkeypatch.setattr(glitch, "contradicted_nets", lambda *args: set())
    monkeypatch.setattr(glitch, "reopen_bound_passes", lambda *args: [])
    monkeypatch.setattr(glitch, "summary", lambda cases, voltage: {
        "violations": 0, "judged": 1, "simulated": 1, "victims": 1, "peak_max_v": 0.1,
        "state_changing_violations": 0, "observed": 0, "observed_by_scope": {}, "uncoupled": 0,
        "safe_by_bound": 0, "not_measured": 0})

    GlitchNoise.run(owner, {DesignFormat.SPEF: {corner: "design.spef"}, DesignFormat.NETLIST: str(netlist)})
    expected = ["cells.sp", "io.spice"] if places_io_cell else ["cells.sp"]
    assert seen["settle"] == expected and seen["characterizer"] == expected


def test_glitch_report_survives_adapter_scratch(tmp_path, monkeypatch):
    import flow_native_adapters as adapters

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(adapters.tempfile, "current_run", lambda *_: scratch)
    monkeypatch.setattr(adapters.tempfile, "mkdtemp", lambda **kwargs: scratch)
    def physical(project, work, *args, **kwargs):
        report = work / "glitch_noise.json"
        report.write_text("{}")
        return {"reports": [str(report)]}

    monkeypatch.setattr(adapters, "physical_state", physical)
    row = tmp_path / "steps/candidate_signal_integrity"
    result = adapters.execute(tmp_path, row, {"adapter": "physical_state",
                              "step": row.name}, {})
    scratch.rename(tmp_path / "retired")
    assert len(result["reports"]) == 1
    assert Path(result["reports"][0]).read_text() == "{}"
