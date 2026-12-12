"""Chip preparation uses elaborated interfaces and native library geometry."""
import json
import os
from pathlib import Path

import pytest

import flow_chip_inputs as chip


@pytest.fixture
def native_inputs(tmp_path):
    pytest.importorskip("librelane")
    pdk_root = os.environ.get("PDK_ROOT")
    if not pdk_root or not (Path(pdk_root) / "sky130A").is_dir():
        pytest.skip("native Chip preparation requires the installed sky130A PDK")
    rtl = _write(tmp_path / "broken.v", "module unit(input clk); invalid syntax; endmodule\n")
    return {"DESIGN_NAME": "unit", "PDK": "sky130A", "VERILOG_FILES": [str(rtl)],
            "CLOCK_PORT": "clk", "CLOCK_PERIOD": 10, "SYNTH_STRATEGY": "AREA 0"}


def test_native_sizing_reports_failed_yosys_run_to_observer(tmp_path, native_inputs):
    from librelane.steps import StepError

    runs = []
    cwd = Path.cwd()

    with pytest.raises(StepError) as caught:
        chip.prepare(tmp_path, native_inputs, on_tool_run=runs.append)

    assert Path.cwd() == cwd
    assert len(runs) == 1
    run = runs[0]
    assert run["name"] == "Yosys.JsonHeader"
    assert run["ran"] is True
    assert run["status"] == "FAIL"
    assert run["exit_code"] == caught.value.underlying_error.returncode
    assert run["exit_code"] != 0
    assert run["tool_seconds"] > 0
    assert Path(run["reports"]).is_dir()
    assert any(Path(run["reports"]).glob("*.log"))
    sizing = json.loads((tmp_path / "work/flow/chip/sizing.json").read_text())
    assert sizing == {"runs": [{"name": run["name"], "tool_seconds": run["tool_seconds"]}],
                      "top": "unit", "state_out": str(Path(run["reports"]).parent / "yosys_synthesis/state_out.json"),
                      "tool_seconds": run["tool_seconds"]}


def test_native_sizing_records_the_core_state_for_activity(tmp_path, native_inputs):
    Path(native_inputs["VERILOG_FILES"][0]).write_text(
        "module unit(input clk, output reg q); always @(posedge clk) q <= ~q; endmodule\n")
    destination = tmp_path / "sizing"
    destination.mkdir()

    chip._native_core(tmp_path, native_inputs, destination)

    sizing = json.loads((destination / "sizing.json").read_text())
    state = json.loads(Path(sizing["state_out"]).read_text())
    assert sizing["top"] == "unit"
    assert Path(state["nl"]).is_file()


def test_native_chip_pdn_connects_both_supplies_from_pad_access_layers(
        tmp_path, native_inputs, monkeypatch):
    from flow_config import _chip_pdn
    from librelane.flows import Flow

    monkeypatch.chdir(tmp_path)
    Path(native_inputs["VERILOG_FILES"][0]).write_text(
        "module unit(input clk, input [3:0] data, output reg q);\n"
        "always @(posedge clk) q <= data[3]; endmodule\n")
    config = {**native_inputs, **_chip_pdn(tmp_path, native_inputs["PDK"])}
    prepared = chip.prepare(tmp_path, config)
    owner = Flow.factory.get("Chip")(prepared, design_dir=str(tmp_path),
                                     pdk_root=os.environ["PDK_ROOT"])
    state = owner.start(frm="Yosys.JsonHeader", to="OpenROAD.GeneratePDN",
                        _force_run_dir=str(tmp_path / "native"))
    for net in prepared["VDD_NETS"] + prepared["GND_NETS"]:
        assert state.metrics[f"design__power_grid_violation__count__net:{net}"] == 0


def test_native_chip_places_the_inferred_ring_joiner_bond(tmp_path, native_inputs, monkeypatch):
    from flow_config import _chip_pdn
    from librelane.flows import Flow
    from librelane.state import DesignFormat

    monkeypatch.chdir(tmp_path)
    Path(native_inputs["VERILOG_FILES"][0]).write_text(
        "module unit(input clk, output reg q); always @(posedge clk) q <= ~q; endmodule\n")
    config = {**native_inputs, **_chip_pdn(tmp_path, native_inputs["PDK"])}
    prepared = chip.prepare(tmp_path, config)
    report = json.loads((tmp_path / "work/flow/chip/preparation.json").read_text())
    joiner, = [entry for entry in report["pads"].values()
               if entry.get("derivation", {}).get("ring_track_join")]
    bond = f"{joiner['master']}/{joiner['terminal']}"
    assert prepared["PAD_PLACE_IO_TERMINALS"].count(bond) == 1
    owner = Flow.factory.get("Chip")(prepared, design_dir=str(tmp_path),
                                     pdk_root=os.environ["PDK_ROOT"])
    state = owner.start(frm="Yosys.JsonHeader", to="OpenROAD.PadRing",
                        _force_run_dir=str(tmp_path / "native"))
    with chip.pads.def_block(None, odb_path=state[DesignFormat.ODB]) as block:
        bterm = block.findBTerm(joiner["port"])
        assert bterm is not None
        assert bterm.getFirstPinPlacementStatus() in {"PLACED", "FIRM", "FIXED", "LOCKED"}


@pytest.mark.parametrize(("alternate_connector", "absent_model"), [
    (False, False), (True, False), (True, True),
], ids=["stock", "alternate-connector", "absent-model"])
def test_a_joiner_black_box_failure_falls_back_to_mains_ring(
        tmp_path, native_inputs, monkeypatch, alternate_connector, absent_model):
    connector = None
    if alternate_connector:
        # Model a library where the joiner is the only direct VSSA bond and a
        # distinct spacer bridges VSSA to the already bonded ground rail.
        library_for = chip._library
        supply_pair = chip.electrical._derive_multi_rail_supply_pair
        resistor_paths = chip.pads.bond_resistor_paths
        model_connections = chip.pads.rail_model_connections

        def library_with_connector(native):
            nonlocal connector
            library = library_for(native)
            connector = next(master for master in native["PAD_FILLERS"]
                             if library["classes"][master].upper() == "PAD SPACER"
                             and {"VSSA", "VSSD"} <= library["roles"][master].keys())
            return library

        def pair_without_direct_bond(*args, **kwargs):
            pair, plan = supply_pair(*args, **kwargs)
            plan["ring_rail_bond_paths"].pop("VSSA", None)
            plan["supplemental_supply_pads"] = [
                pad for pad in plan["supplemental_supply_pads"] if pad["port"] != "VSSA"]
            return pair, plan

        def paths_without_resistor(*args):
            return {rail: path for rail, path in resistor_paths(*args).items() if rail != "VSSA"}

        def models_with_connector(models, master, **kwargs):
            if master == connector:
                return [("VSSA", "VSSD")]
            return [pair for pair in model_connections(models, master, **kwargs) or ()
                    if "VSSA" not in pair]

        monkeypatch.setattr(chip, "_library", library_with_connector)
        monkeypatch.setattr(chip.electrical, "_derive_multi_rail_supply_pair", pair_without_direct_bond)
        monkeypatch.setattr(chip.pads, "bond_resistor_paths", paths_without_resistor)
        monkeypatch.setattr(chip.pads, "rail_model_connections", models_with_connector)

    def fail(*args, **kwargs):
        raise RuntimeError("pad black-box extraction failed: test double")

    monkeypatch.chdir(tmp_path)
    Path(native_inputs["VERILOG_FILES"][0]).write_text(
        "module unit(input clk, output reg q); always @(posedge clk) q <= ~q; endmodule\n")
    config = dict(native_inputs)
    if absent_model:
        import re
        from flow_config import create_native_flow

        flow_args = {"design_dir": str(tmp_path), "pdk_root": os.environ["PDK_ROOT"]}
        owner = create_native_flow("Chip", config, **flow_args)
        joiner = "sky130_ef_io__vssa_hvc_clamped_pad"
        models = []
        removed = 0
        for index, source in enumerate(map(Path, owner.config["PAD_VERILOG_MODELS"])):
            model, count = re.subn(rf"(?m)^(\s*module\s+){joiner}\b",
                                   rf"\g<1>{joiner}_unused", source.read_text())
            removed += count
            models.append(str(_write(tmp_path / f"models-{index}.v", model) if count else source))
        assert removed > 0
        config["PAD_VERILOG_MODELS"] = models
    else:
        monkeypatch.setattr(chip.electrical, "liberty_less_blackbox", fail)
    prepared = chip.prepare(tmp_path, config)
    if absent_model:
        from librelane.state import DesignFormat

        owner = create_native_flow("Chip", prepared, **flow_args)
        state = owner.start(frm="Yosys.JsonHeader", to="Yosys.Synthesis",
                            _force_run_dir=str(tmp_path / "native"))
        mapped = Path(state[DesignFormat.NETLIST]).read_text()
        assert connector in mapped
        assert joiner not in mapped
    report = json.loads((tmp_path / "work/flow/chip/preparation.json").read_text())
    assert not [entry for entry in report["pads"].values()
                if entry.get("derivation", {}).get("ring_track_join")]
    assert report["ring_tracks"]["status"] == "NOT_MEASURED"
    assert "joiner black box failed" in report["ring_tracks"]["ring_tracks_not_measured"]
    assert not any(str(path).endswith("pad-blackbox.v") for path in prepared.get("EXTRA_VERILOG_MODELS") or [])
    if alternate_connector:
        connectors = {pad["master"]: pad for pad in report["pads"].values() if pad.get("is_ring_connector")}
        connections = connectors[connector]["supply_connections"]
        assert connections["VSSA"] == connections["VSSD"]


def test_a_joiner_black_box_failure_leaves_floating_rails_unbridged(tmp_path, monkeypatch):
    from sys import modules
    from types import SimpleNamespace

    electrical = chip.electrical
    rails = ["P", "G", "A", "B"]
    roles = {rail: ("INOUT", "POWER" if rail == "P" else "GROUND") for rail in rails}
    classes = {"lib__power": "PAD POWER", "lib__ground": "PAD POWER",
               "lib__join_a": "PAD POWER", "lib__join_b": "PAD POWER",
               "lib__bridge": "PAD SPACER"}

    def supply(master, rail, net):
        return {"master": master, "port": net, "terminal": rail, "direction": "inout",
                "is_supply_pad": True, "supply_connections": {rail: net},
                "derivation": {"fed_rail": rail}}

    def same_domain(*_):
        raise electrical.Refusal("SUPPLY_PAD_PAIR_UNRESOLVED", "fixture is multi-rail")

    def multi_rail(*_, library_cells, **_kwargs):
        library_cells["cells"] = {
            master: {"fed": rail, "use": "GROUND", "uses": [rail], "bond": rail, "how": "fixture"}
            for master, rail in (("lib__join_a", "A"), ("lib__join_b", "B"))
        }
        return [supply("lib__power", "P", "VP"), supply("lib__ground", "G", "VG")], {
            "core_rails_on_ring": {"power": "P", "ground": "G"},
            "ring_rails_unbound": {"POWER": [], "GROUND": ["A", "B"]},
            "ring_rail_bond_paths": {}, "supplemental_supply_pads": [],
        }

    def measure(_masters):
        return {"filler": "lib__filler", "tracks": {"A": [10, 20], "B": [30, 40]},
                "joins": {"lib__power": {"A": [[0], [1]], "B": [[0], [1]]},
                          "lib__ground": {}, "lib__join_a": {"A": [[0, 1]]},
                          "lib__join_b": {"B": [[0, 1]]}, "lib__bridge": {}}}

    blackbox_masters = []

    def fail_blackbox(masters, *_args, **_kwargs):
        blackbox_masters.extend(masters)
        raise RuntimeError("fixture black-box extraction failed")

    pg_pins = [SimpleNamespace(id="pg_pin", args=[rail], children=[]) for rail in rails]
    voltage_map = [SimpleNamespace(id="voltage_map", args=[rail, "1.8" if rail == "P" else "0"])
                   for rail in rails]
    liberty = SimpleNamespace(children=[SimpleNamespace(id="cell", children=pg_pins), *voltage_map])
    lib = _write(tmp_path / "io.lib", "")
    library = {"classes": classes, "roles": dict.fromkeys(classes, roles),
               "cells": {}, "sources": {}, "terminals": {}, "prefix": "lib__",
               "libs": [lib], "root": str(tmp_path), "pdk": "fixture",
               "verilog": [], "sizes": dict.fromkeys(classes, (10, 20)),
               "pg_pins": {"lib__bridge": {"A", "B"}}}
    native = {"VDD_PIN": "VP", "GND_PIN": "VG", "LIB": [str(lib)],
              "SYNTH_TIEHI_CELL": "tie_hi/Y", "SYNTH_TIELO_CELL": "tie_lo/Y"}

    monkeypatch.setitem(modules, "libparse", SimpleNamespace(
        LibertyParser=lambda _: SimpleNamespace(ast=liberty)))
    monkeypatch.setattr(chip, "_side_ports", lambda *_: ({s: [] for s in chip.SIDES}, None, []))
    monkeypatch.setattr(chip, "_librelane_knows", lambda *_: False)
    monkeypatch.setattr(electrical, "output_enable_bindings", lambda *_: {})
    monkeypatch.setattr(electrical, "klayout_layer_map", lambda *_: None)
    monkeypatch.setattr(electrical, "io_model_context", lambda *_: ([], [], []))
    monkeypatch.setattr(electrical, "ring_track_measurer", lambda **_: (measure, None))
    monkeypatch.setattr(electrical, "core_rail_voltage", lambda *_: (1.8, "fixture"))
    monkeypatch.setattr(electrical, "_derive_supply_pad_pair", same_domain)
    monkeypatch.setattr(electrical, "_derive_multi_rail_supply_pair", multi_rail)
    monkeypatch.setattr(electrical, "liberty_less_blackbox", fail_blackbox)
    monkeypatch.setattr(electrical, "io_bus_ports", lambda *_, **_kwargs: {})
    monkeypatch.setattr(chip.pads, "discover_io_netlists", lambda *_: [])
    monkeypatch.setattr(chip.pads, "rail_model_connections",
                        lambda _paths, master, **_: [("A", "B")] if master == "lib__bridge" else [])

    chosen, sides, supplies, *_ = chip._ring(tmp_path, native, [], library)
    wrapper = chip._wrapper("core", "fixture", [], chosen, sides, supplies,
                            native, library, chip_ports=[])

    assert blackbox_masters == ["lib__join_a", "lib__join_b"]
    assert library["ring_tracks"]["status"] == "NOT_MEASURED"
    assert "joiner black box failed" in library["ring_tracks"]["ring_tracks_not_measured"]
    assert not any(entry.get("derivation", {}).get("ring_track_join") for entry in chosen.values())
    assert "lib__bridge " not in wrapper
    assert not any(entry.get("is_ring_connector") for entry in chosen.values())


def test_core_sizing_uses_configured_or_native_default_strategy_once(tmp_path, native_inputs):
    Path(native_inputs["VERILOG_FILES"][0]).write_text(
        "module unit(input clk, reset_n, output reg [15:0] q);\n"
        "always @(posedge clk) if (!reset_n) q <= 0; else q <= q + 1; endmodule\n")
    native_inputs["CLOCK_PERIOD"] = 20
    baseline, automatic = tmp_path / "baseline", tmp_path / "automatic"
    baseline.mkdir()
    automatic.mkdir()
    _, _, original_area, _ = chip._native_core(tmp_path, native_inputs, baseline)
    config = {key: value for key, value in native_inputs.items() if key != "SYNTH_STRATEGY"}

    cwd = Path.cwd()
    native, _, area, runs = chip._native_core(tmp_path, config, automatic)

    assert Path.cwd() == cwd
    assert area == original_area
    assert native["SYNTH_STRATEGY"] == native_inputs["SYNTH_STRATEGY"]
    assert native["CLOCK_PERIOD"] == 20
    assert [run["name"] for run in runs] == [
        "Yosys.JsonHeader", "Yosys.Synthesis", "OpenROAD.ReportDesignArea"]
    assert not list(automatic.glob("core_*/synthesis_exploration"))
    assert not list(baseline.glob("core_*/synthesis_exploration"))


@pytest.mark.parametrize("failure", [None, "missing_input", "tool_failure"])
def test_native_sizing_observer_keeps_completed_runs_on_later_failure(
        tmp_path, native_inputs, monkeypatch, failure):
    import subprocess
    from librelane.state import DesignFormat, State
    from librelane.steps import Step, StepError, StepException

    header = _write(tmp_path / "header.json", json.dumps({"modules": {"unit": {"ports": {}}}}))
    error = (StepException("missing required input") if failure == "missing_input" else
             StepError("native tool failed", underlying_error=subprocess.CalledProcessError(7, "yosys")))

    def start(self, **kwargs):
        if self.id == "Yosys.Synthesis" and failure:
            raise error
        if self.id == "OpenROAD.Floorplan":
            (Path(kwargs["step_dir"]) / "or_metrics_out.json").write_text(
                json.dumps({"design__instance__area": 1}))
        return State({DesignFormat.JSON_HEADER: str(header)},
                     metrics={"design__instance__area": 1})

    monkeypatch.setattr(Step, "start", start)
    destination = tmp_path / "sizing"
    destination.mkdir()
    runs = []
    cwd = Path.cwd()
    if failure:
        with pytest.raises(type(error)) as caught:
            chip._native_core(tmp_path, native_inputs, destination, on_tool_run=runs.append)
        assert caught.value is error
    else:
        _, ports, area, sizing_runs = chip._native_core(
            tmp_path, native_inputs, destination, on_tool_run=runs.append)
        assert ports == []
        assert area == 1
        assert sizing_runs == [{"name": run["name"], "tool_seconds": run["tool_seconds"]}
                               for run in runs]

    assert Path.cwd() == cwd
    assert [run["name"] for run in runs] == ["Yosys.JsonHeader", "Yosys.Synthesis"] + (
        ["OpenROAD.ReportDesignArea"] if failure is None else [])
    assert runs[0]["status"] == "PASS"
    assert runs[0]["exit_code"] == 0
    assert runs[0]["ran"] is True
    assert runs[1]["status"] == {None: "PASS", "missing_input": "NOT_MEASURED",
                                  "tool_failure": "FAIL"}[failure]
    assert runs[1]["exit_code"] == {None: 0, "missing_input": None, "tool_failure": 7}[failure]
    assert runs[1]["ran"] is (failure != "missing_input")


def test_missing_native_area_does_not_reuse_a_yosys_number(tmp_path, native_inputs, monkeypatch):
    from librelane.common import Toolbox
    from librelane.flows import Flow
    from librelane.state import State
    from librelane.steps import Step

    owner = Flow.factory.get("Classic")(native_inputs, design_dir=str(tmp_path),
        pdk_root=os.environ["PDK_ROOT"])
    stale = State(metrics={"design__instance__area": 999})
    def no_area(self, **kwargs):
        (Path(kwargs["step_dir"]) / "or_metrics_out.json").write_text("{}")
        return stale
    monkeypatch.setattr(Step, "start", no_area)
    assert chip.netlist_area(owner.config, stale, Toolbox(str(tmp_path / "tools")), tmp_path / "area") is None


def test_native_pathlike_config_values_are_single_paths():
    class NativePath(os.PathLike):
        def __fspath__(self):
            return "/native/technology.lef"

        def __str__(self):
            return self.__fspath__()

    assert chip._paths({"nominal": NativePath()}) == [Path("/native/technology.lef")]


@pytest.fixture
def receiver_ring(tmp_path, monkeypatch):
    rails = {"CORE": ("POWER", 1.8), "RETURN": ("GROUND", 0),
             "QUIET": ("POWER", 1.8), "IO": ("POWER", 3.3)}
    feeds = {f"neutral__{rail.lower()}_feed": (f"BOND_{rail}", rail)
             for rail in ("CORE", "RETURN", "IO")}
    receiver, bridge = "neutral__receiver", "neutral__quiet_bridge"
    classes = {master: "PAD POWER" for master in feeds}
    classes.update({receiver: "PAD INPUT", bridge: "PAD AREAIO"})
    roles = {master: {rail: ("INOUT", use) for rail, (use, _) in rails.items()}
             for master in classes}
    for master, (bond, rail) in feeds.items():
        roles[master][bond] = ("INOUT", rails[rail][0])
    roles[receiver]["BOND"] = ("INPUT", "SIGNAL")
    lines = ["library (neutral) {"]
    lines += [f' voltage_map ("{rail}", {volts});'
              for rail, (_, volts) in rails.items()]
    for master, (bond, _) in feeds.items():
        lines.append(f" cell ({master}) {{")
        for rail, (use, _) in rails.items():
            lines += [f"  pg_pin ({rail}) {{",
                      f"   pg_type : primary_{use.lower()};",
                      f"   voltage_name : {rail};", "  }"]
        lines += [f"  pin ({bond}) {{", "   direction : inout;",
                  "   is_pad : true;", "  }", " }"]
    lines += [f" cell ({receiver}) {{"]
    for pin, attrs in {
        "BOND": {"direction": "inout", "is_pad": "true",
                 "function": "DRIVER", "three_state": "OE"},
        "DRIVER": {"direction": "input", "related_power_pin": "CORE",
                   "related_ground_pin": "RETURN"},
        "DISABLE": {"direction": "input"}, "OE": {"direction": "input"},
        "IN_CORE": {"direction": "output", "function": "BOND & !DISABLE",
                    "related_power_pin": "QUIET"},
        "IN_IO": {"direction": "output", "function": "BOND & !DISABLE",
                  "related_power_pin": "IO"},
    }.items():
        lines += [f"  pin ({pin}) {{"]
        lines += [f'   {key} : "{value}";' for key, value in attrs.items()]
        lines.append("  }")
    lines += [" }", "}"]
    liberty = _write(tmp_path / "pads.lib", "\n".join(lines))
    core = _write(tmp_path / "core.lib", "library (core) {\n nom_voltage : 1.8;\n}\n")
    spice = _write(tmp_path / "pads.spice", "\n".join(
        f".subckt {master} {bond} {' '.join(rails)}\nR0 {bond} {rail} 1\n.ends"
        for master, (bond, rail) in feeds.items()))
    model = _write(tmp_path / "connector.v", f"module {bridge}(QUIET, CORE);\ninout QUIET, CORE;\n"
                   "assign QUIET = CORE;\nendmodule\n")
    library = {"classes": classes, "sizes": {master: (10, 20) for master in classes},
               "roles": roles, "prefix": "neutral__", "sources": {},
               "terminals": {receiver: "BOND", **{master: bond
                             for master, (bond, _) in feeds.items()}},
               "libs": [liberty], "root": str(tmp_path), "pdk": "neutral",
               "verilog": [model], "conflicts": {},
               "cells": chip.electrical.merge_liberty_pad_cells([liberty])[0]}
    native = {"VDD_PIN": "VDD", "GND_PIN": "VSS", "LIB": {"*": [str(core)]},
              "PDK": "neutral", "STD_CELL_LIBRARY": "neutral_std", "PAD_VERILOG_MODELS": [str(model)]}
    ports = [{"name": "din", "direction": "input", "width": 1, "indexed": False}]
    monkeypatch.setattr(chip.pads, "discover_io_netlists", lambda *args: [spice])
    monkeypatch.setattr(chip, "_side_ports", lambda *args: (
        {"N": ["din"], "E": [], "S": [], "W": []}, None, []))
    return tmp_path, native, ports, library


def test_ring_connects_the_receiver_supply_through_a_passive_library_connector(receiver_ring):
    try:
        chosen, _, _, _, _, _ = chip._ring(*receiver_ring)
        signal = next(entry for entry in chosen.values() if entry["port"] == "din")
        observed = (signal["core_pin"], signal["power_connections"]["QUIET"],
                    sorted(entry["master"] for entry in chosen.values()
                           if entry.get("is_ring_connector")))
    except (ValueError, chip.electrical.Refusal) as exc:
        observed = (str(exc), None, [])
    assert observed == ("IN_CORE", "VDD", ["neutral__quiet_bridge"])


def test_ring_rejects_an_inactive_passive_connector_branch(receiver_ring):
    project, native, ports, library = receiver_ring
    model = _write(project / "configured_pad.v", """`ifdef PASSIVE_CONNECTOR
module neutral__quiet_bridge(QUIET, CORE); inout QUIET, CORE; assign QUIET = CORE; endmodule
`else
module neutral__quiet_bridge(QUIET, CORE); inout QUIET, CORE; assign QUIET = ~CORE; endmodule
`endif
""")
    native.update({"PDK": "neutral", "STD_CELL_LIBRARY": "neutral_std", "PAD_VERILOG_MODELS": [str(model)],
                   "VERILOG_DEFINES": []})
    library["verilog"] = [model]
    with pytest.raises(ValueError, match="0 output pin.*core face"):
        chip._ring(project, native, ports, library)


def test_unavailable_passive_connector_keeps_the_receiver_refusal(receiver_ring):
    receiver_ring[-1]["verilog"] = []
    with pytest.raises(ValueError, match="0 output pin.*core face"):
        chip._ring(*receiver_ring)


def test_incompatible_connector_supply_voltages_are_refused(receiver_ring):
    liberty = receiver_ring[-1]["libs"][0]
    liberty.write_text(liberty.read_text().replace('voltage_map ("QUIET", 1.8)',
                                                 'voltage_map ("QUIET", 2.0)'))
    with pytest.raises(chip.electrical.Refusal, match="compatible supply rails"):
        chip._ring(*receiver_ring)


def test_unpowered_synthesis_preserves_the_physical_ring_connector(tmp_path):
    import shutil
    import subprocess

    yosys = shutil.which("yosys")
    if yosys is None:
        pytest.skip("native Yosys is required to measure generated connector retention")
    master, instance = "neutral_bridge", "u_connector"
    chosen = {instance: {"master": master, "is_ring_connector": True,
                         "supply_connections": {"CORE": "power", "QUIET": "power"}}}
    native = {"SYNTH_TIEHI_CELL": "neutral_hi/Y", "SYNTH_TIELO_CELL": "neutral_lo/Y"}
    library = {"verilog": [], "pg_pins": {master: {"CORE", "QUIET"}}}
    wrapper = chip._wrapper("neutral_core", "neutral_chip", [], chosen,
                            {"N": [instance]}, ["power"], native, library)
    (tmp_path / "models.v").write_text("""(* blackbox *) module neutral_bridge (
`ifdef USE_POWER_PINS
    inout CORE, QUIET
`endif
); endmodule
""")
    (tmp_path / "design.v").write_text(wrapper + "module neutral_core; endmodule\n")
    run = subprocess.run([yosys, "-Q", "-T", "-p",
        "read_verilog -lib models.v; read_verilog design.v; "
        "synth -top neutral_chip; write_json synthesized.json"],
        cwd=tmp_path, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    cells = json.loads((tmp_path / "synthesized.json").read_text())["modules"]["neutral_chip"]["cells"]
    assert {name: cell["type"] for name, cell in cells.items()} == {instance: master}


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    doc = _write(project / "input/docs/L9_floorplan.md", """# Physical Pad Placement
| Side | Signal |
|---|---|
| North | `data[5:2]` |
| East | `clk` |
| South | `reset` |
| West | `result` |
""")
    _write(project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json",
           json.dumps({"constraints": {"io_delay": {"default_fraction_percent": 20}}}))
    rtl = _write(project / "phase2/stage1/rtl/logic.v", "module logic; endmodule\n")
    config = {"DESIGN_NAME": "logic", "PDK": "fixture", "VERILOG_FILES": [str(rtl)],
              "CLOCK_PORT": "clk", "CLOCK_PERIOD": 24, "FP_CORE_UTIL": 40,
              "PDN_VOFFSET": 9, "PDN_HOFFSET": 11, "PDN_SKIPTRIM": True,
              "PDN_CFG": "retained.tcl"}
    header = {"modules": {"logic": {"ports": {
        "clk": {"direction": "input", "bits": [2]},
        "reset": {"direction": "input", "bits": [3]},
        "data": {"direction": "input", "bits": [4, 5, 6, 7], "offset": 2},
        "result": {"direction": "output", "bits": [8]},
    }}}}
    ports = chip._ports(header, "logic")
    roles = {"VDD": "POWER", "VSS": "GROUND", "DVDD": "POWER", "DVSS": "GROUND"}
    macros = []
    for master, cls, width, height, pins in (
        ("fixture_io__input", "PAD INPUT", 10, 20, ["PAD", "Y", *roles]),
        ("fixture_io__output", "PAD INOUT", 10, 20, ["PAD", "A", "OE", *roles]),
        ("fixture_io__power", "PAD POWER", 10, 20, ["DVDD", "DVSS", "VSS"]),
        ("fixture_io__ground", "PAD POWER", 10, 20, ["DVSS", "DVDD", "VDD"]),
        ("fixture_io__corner", "ENDCAP BOTTOMLEFT", 20, 20, []),
        ("fixture_io__fill", "PAD SPACER", 1, 20, []),
    ):
        macro = [f"MACRO {master}", f" CLASS {cls} ;", f" SIZE {width} BY {height} ;"]
        for pin in pins:
            macro += [f" PIN {pin}", "  DIRECTION INOUT ;",
                      f"  USE {roles.get(pin, 'SIGNAL')} ;", f" END {pin}"]
        macro.append(f"END {master}")
        macros.append("\n".join(macro))
    lef = _write(tmp_path / "pads.lef", "VERSION 5.8 ;\n" + "\n".join(macros) + """
SITE IO_SITE
 CLASS PAD ;
 SIZE 1 BY 20 ;
END IO_SITE
END LIBRARY
""")
    lib = _write(tmp_path / "pads.lib", """library (fixture) {
 time_unit : "1ns";
 capacitive_load_unit (1, pf);
 default_max_transition : 1;
 lu_table_template (input_edge) {
  variable_1 : input_net_transition;
  index_1 ("0.08, 1.0");
 }
 cell (fixture_io__input) {
  pin (PAD) {
   direction : input;
   is_pad : true;
  }
  pin (Y) {
   direction : output;
   function : "PAD";
   timing () {
    related_pin : "PAD";
    cell_rise (input_edge) {
     values ("0.1, 0.2");
    }
   }
  }
 }
 cell (fixture_io__output) {
  pin (PAD) {
   direction : inout;
   is_pad : true;
   function : "A";
   three_state : "!OE";
  }
  pin (A) {
   direction : input;
  }
  pin (OE) {
   direction : input;
  }
 }
}
""")
    tech = _write(tmp_path / "tech.lef", "UNITS\n DATABASE MICRONS 1000 ;\nEND UNITS\nMANUFACTURINGGRID 0.005 ;\n")
    pdk = _write(tmp_path / "config.tcl", """set ::env(PAD_PLACE_IO_TERMINALS) {
 {fixture_io__input PAD}
 {fixture_io__output PAD}
}
""")
    native = {**config, "PDK_ROOT": str(tmp_path), "PAD_LEFS": [str(lef)],
              "PAD_LIBS": {"*": [str(lib)]}, "LIB": {"*": [str(lib)]},
              "TECH_LEFS": {"*": str(tech)}, "PAD_CORNER": ["fixture_io__corner"],
              "PAD_FILLERS": ["fixture_io__fill"], "PAD_EDGE_SPACING": 2,
              "PAD_SITE_NAME": "IO_SITE", "VDD_PIN": "VDD", "GND_PIN": "VSS",
              "SYNTH_TIEHI_CELL": "fixture_tie_hi/Y", "SYNTH_TIELO_CELL": "fixture_tie_lo/Y",
              "FP_ASPECT_RATIO": 1, "PDN_CORE_RING": False}
    monkeypatch.setattr(chip.pads, "discover_io_library_configs", lambda *args: [pdk])
    monkeypatch.setattr(chip.pads, "discover_io_library_configs", lambda *args, **kwargs: [])
    monkeypatch.setattr(chip, "_native_core", lambda *args: (
        native, ports, 40.0, [{"name": "Yosys.Synthesis", "tool_seconds": 0.0}]))
    return project, config, native, ports, doc


def test_prepare_writes_usable_chip_inputs_and_preserves_pdn(inputs):
    project, config, native, ports, _ = inputs
    result = chip.prepare(project, config)
    assert result["DESIGN_NAME"] == "logic_chip"
    assert result["PDN_ENABLE_PINS"] is False
    assert result["MAGIC_EXT_USE_GDS"] is True
    assert "MAGIC_DRC_PREVERIFIED_GDS" not in result
    assert len(result["PAD_NORTH"]) == 4
    assert len(result["PAD_EAST"]) == 3
    assert len(result["PAD_SOUTH"]) == 1
    assert len(result["PAD_WEST"]) == 1
    for key in ("PDN_CFG", "PDN_VOFFSET", "PDN_HOFFSET", "PDN_SKIPTRIM"):
        assert result[key] == config[key]
    wrapper = Path(result["VERILOG_FILES"][-1]).read_text()
    assert "input wire [5:2] data" in wrapper
    assert "output wire result" in wrapper
    assert "wire [5:2] _core_port_2;" in wrapper
    assert ".PAD(data[5])" in wrapper
    assert ".Y(_core_port_2[5])" in wrapper
    assert "fixture_tie_hi" in wrapper
    assert ".A(_core_port_3)" in wrapper
    assert result["FALLBACK_SDC"] == result["PNR_SDC_FILE"] == result["SIGNOFF_SDC_FILE"]
    sdc = Path(result["PNR_SDC_FILE"]).read_text()
    assert "-period [sta::time_sta_ui [expr {24 * 1e-9}]]" in sdc
    assert "set_input_delay [sta::time_sta_ui [expr {4.8 * 1e-9}]]" in sdc
    assert "set_output_delay [sta::time_sta_ui [expr {4.8 * 1e-9}]]" in sdc
    assert "all_inputs" not in sdc and "all_outputs" not in sdc
    assert r"data\[5\]" in sdc
    report = json.loads((project / "work/flow/chip/preparation.json").read_text())
    assert report["geometry"]["mapped_cell_area_um2"] == 40
    assert report["geometry"]["core_utilization_percent"] == 40
    assert report["tool_seconds"] == 0
    assert report["assumptions"]
    assert result["DIE_AREA"][2] >= 84
    assert result["CORE_AREA"][0] == 22


def test_prepare_offers_the_pad_library_gds_as_the_drc_preverified_reference(inputs):
    project, config, native, ports, _ = inputs
    native["PAD_GDS"] = ["/pdk/io/fixture_io.gds"]
    result = chip.prepare(project, config)
    assert result["MAGIC_DRC_PREVERIFIED_GDS"] == ["/pdk/io/fixture_io.gds"]


def test_prepare_adds_declared_scan_pads_without_changing_the_core_interface(inputs):
    project, config, _, ports, _ = inputs
    _write(project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json", json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "test_en", "scan_in": "serial_in",
                         "scan_out": "serial_out", "clock": "clk"}],
        "scan_topology_scan": {"documents_scanned": ["input/docs/production_test.md"]}}}))
    _write(project / "input/docs/production_test.md", """# Test pads and package pins
| Signal | Direction | Pad side | Package pin |
|---|---|---|---|
| `clk` | input | East | 1 |
| `data[i]`, for each `i` from 2 through 5 | input | North | i + 2 |
| `test_en` | input | South | 10 |
| `serial_in` | input | South | 11 |
| `serial_out` | output | West | 12 |
""")

    result = chip.prepare(project, config)

    report = json.loads((project / "work/flow/chip/preparation.json").read_text())
    signal_pads = {entry["port"]: (instance, entry) for instance, entry in report["pads"].items()
                   if entry.get("core_pin")}
    assert set(signal_pads) == {bit for port in ports for bit in chip._bits(port)} | {
        "test_en", "serial_in", "serial_out"}
    for name, side in (("test_en", "S"), ("serial_in", "S"), ("serial_out", "W")):
        instance, entry = signal_pads[name]
        assert instance in report["pad_sides"][side]
        assert entry["direction"] == ("output" if name == "serial_out" else "input")
    wrapper = Path(result["VERILOG_FILES"][-1]).read_text()
    core = next(line for line in wrapper.splitlines() if "u_core (" in line)
    assert all(f".{name}(" not in core for name in ("test_en", "serial_in", "serial_out"))
    assert ".PAD(test_en), .Y()" in wrapper
    assert ".PAD(serial_in), .Y()" in wrapper
    assert ".PAD(serial_out), .A()" in wrapper
    sdc = Path(result["PNR_SDC_FILE"]).read_text()
    assert all(name in sdc for name in ("test_en", "serial_in", "serial_out"))


def test_scan_ports_reuse_existing_bits_and_shared_controls(tmp_path):
    ports = chip._ports({"modules": {"core": {"ports": {
        "data": {"direction": "input", "bits": [2, 3], "offset": 4}}}}}, "core")
    _write(tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json", json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "mode", "scan_in": "data[4]", "scan_out": "serial"},
                        {"scan_enable": "mode", "scan_in": "data[5]", "scan_out": "serial"}]}}))

    assert [(port["name"], port["direction"]) for port in chip._scan_ports(tmp_path, ports)] == [
        ("mode", "input"), ("serial", "output")]


@pytest.mark.parametrize("endpoint, message", [
    ("result", "scan.*direction"),
    ("missing_bus[3]", "scan.*width"),
])
def test_scan_ports_do_not_reinterpret_existing_outputs_or_invent_bus_width(inputs, endpoint, message):
    project, _, _, ports, _ = inputs
    _write(project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json", json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "mode", "scan_in": endpoint, "scan_out": "serial"}]}}))
    with pytest.raises(ValueError, match=message):
        chip._scan_ports(project, ports)


@pytest.mark.parametrize("signal, direction, side, expected", [
    ("clk", "input", "East", None),
    ("clk", "input", "South", "Conflicting pad placement"),
    ("unknown", "input", "North", "Unknown pad placement"),
    ("clk", "output", "East", "pad.*direction"),
])
def test_signal_first_pad_tables_preserve_existing_assignments(inputs, signal, direction, side, expected):
    project, _, _, ports, _ = inputs
    _write(project / "input/docs/bond_interface.md", "# Bond map\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           f"| `{signal}` | {direction} | {side} |\n")
    if expected:
        with pytest.raises(ValueError, match=expected):
            chip._side_ports(project, ports)
    else:
        sides, _, _ = chip._side_ports(project, ports)
        assert sides["E"] == ["clk"]


def test_signal_first_pad_tables_do_not_assign_a_denied_row(inputs):
    project, _, _, ports, _ = inputs
    _write(project / "input/docs/bond_interface.md", "# Bond map\n"
           "| Signal | Direction | Pad side | Note |\n|---|---|---|---|\n"
           "| `unknown` | input | North | not bonded in this revision |\n")
    sides, _, _ = chip._side_ports(project, ports)
    assert "unknown" not in [name for names in sides.values() for name in names]


@pytest.mark.parametrize("source", [
    "reports/tool_report.md", "phase2/stage1/rtl/result.v", "input/docs/oracle/requirements.md",
    "input/docs/answer.md", "input/docs/scan_ref.md",
])
def test_scan_document_sources_do_not_turn_outputs_or_oracles_into_input(inputs, source):
    project, _, _, ports, _ = inputs
    _write(project / source, "# Bond map\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `unknown` | input | North |\n")
    _write(project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json", json.dumps({"fields": {
        "scan_topology_scan": {"documents_scanned": [source]}}}))

    sides, _, _ = chip._side_ports(project, ports)

    assert "unknown" not in [name for names in sides.values() for name in names]


@pytest.mark.parametrize("source", [
    "phase1/generated_docs/L9_interface.md",
    "phase1/input_doc/L9_interface.md",
    "phase3/stage3/pnr/io_pad_placement_plan.md",
])
def test_signal_first_source_role_excludes_canonical_outputs(tmp_path, source):
    _write(tmp_path / source, "# Interface\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `clk` | input | South |\n")
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    sides, _, scanned = chip._side_ports(tmp_path, ports)

    assert source in scanned
    assert sides == {"N": ["clk"], "E": [], "S": [], "W": []}


@pytest.mark.parametrize("source", [
    "phase1/generated_docs/L9_interface.md",
    "phase1/input_doc/L9_interface.md",
    "phase3/stage3/pnr/io_pad_placement_plan.md",
])
def test_signal_first_source_role_preserves_legacy_canonical_placement(tmp_path, source):
    _write(tmp_path / source, "# Pad placement\n"
           "| Side | Signals |\n|---|---|\n| South | `clk` |\n")
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    sides, _, scanned = chip._side_ports(tmp_path, ports)

    assert source in scanned
    assert sides == {"N": [], "E": [], "S": ["clk"], "W": []}


def test_signal_first_source_role_accepts_original_standalone_interface(tmp_path):
    _write(tmp_path / "input/docs/interface.md", "# Interface\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `clk` | input | South |\n")
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    sides, _, _ = chip._side_ports(tmp_path, ports)

    assert sides == {"N": [], "E": [], "S": ["clk"], "W": []}


def test_signal_first_source_role_does_not_borrow_generated_parameter_defaults(tmp_path):
    _write(tmp_path / "phase1/generated_docs/L9_interface.md", "# Parameters\n"
           "| Parameter | Default | Description |\n|---|---|---|\n| `WIDTH` | 2 | Bus width |\n")
    _write(tmp_path / "input/docs/interface.md", "# Interface\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `data[WIDTH-1:0]` | input | South |\n")
    ports = chip._ports({"modules": {"unit": {"ports": {
        "data": {"direction": "input", "bits": [2, 3, 4, 5]}}}}}, "unit")

    with pytest.raises(ValueError, match="Unknown pad placement.*WIDTH"):
        chip._side_ports(tmp_path, ports)


def test_signal_first_source_role_original_defaults_ignore_generated_defaults(tmp_path):
    _write(tmp_path / "phase1/generated_docs/L9_interface.md", "# Parameters\n"
           "| Parameter | Default | Description |\n|---|---|---|\n| `WIDTH` | 2 | Bus width |\n")
    _write(tmp_path / "input/docs/production_test.md", "# Parameters\n"
           "| Parameter | Default | Description |\n|---|---|---|\n| `WIDTH` | 4 | Bus width |\n\n"
           "# Pad interface\n| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `data[WIDTH-1:0]` | input | South |\n")
    _write(tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json", json.dumps({"fields": {
        "scan_topology_scan": {"documents_scanned": ["input/docs/production_test.md"]}}}))
    ports = chip._ports({"modules": {"unit": {"ports": {
        "data": {"direction": "input", "bits": [2, 3, 4, 5]}}}}}, "unit")

    sides, _, _ = chip._side_ports(tmp_path, ports)

    assert sides == {"N": [], "E": [], "S": ["data[3]", "data[2]", "data[1]", "data[0]"], "W": []}


@pytest.mark.parametrize("target", ["oracle/interface.md", "scan_ref.md"])
def test_signal_first_canonical_alias_preserves_original_source_exclusions(tmp_path, target):
    _write(tmp_path / "input/docs" / target, "# Interface\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `clk` | input | South |\n")
    (tmp_path / "input/docs/interface.md").symlink_to(target)
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    sides, _, _ = chip._side_ports(tmp_path, ports)

    assert sides == {"N": ["clk"], "E": [], "S": [], "W": []}


@pytest.mark.parametrize("target", ["oracle/interface.md", "scan_ref.md"])
def test_supplemental_pad_sources_check_resolved_names(tmp_path, target):
    document = tmp_path / "input/docs" / target
    _write(document, "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `clk` | input | South |\n")
    (tmp_path / "input/docs/production_test.md").symlink_to(target)
    _write(tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json", json.dumps({"fields": {
        "scan_topology_scan": {"documents_scanned": ["input/docs/production_test.md"]}}}))
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    sides, _, _ = chip._side_ports(tmp_path, ports)

    assert sides["S"] == []
    assert sides["N"] == ["clk"]


def test_supplemental_pad_parameters_resolve_declared_bus_extent(tmp_path):
    _write(tmp_path / "input/docs/production_test.md", "# Parameters\n"
           "| Parameter | Default | Description |\n|---|---|---|\n| `WIDTH` | 4 | Bus width |\n\n"
           "# Pad interface\n| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `data[WIDTH-1:0]` | input | South |\n")
    _write(tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json", json.dumps({"fields": {
        "scan_topology_scan": {"documents_scanned": ["input/docs/production_test.md"]}}}))
    ports = chip._ports({"modules": {"unit": {"ports": {
        "data": {"direction": "input", "bits": [2, 3, 4, 5]}}}}}, "unit")

    sides, _, _ = chip._side_ports(tmp_path, ports)

    assert sides["S"] == ["data[3]", "data[2]", "data[1]", "data[0]"]


def test_supplemental_pad_parameters_preserve_conflicting_default_refusal(tmp_path):
    parameters = ("# Parameters\n| Parameter | Default | Description |\n|---|---|---|\n"
                  "| `WIDTH` | {width} | Bus width |\n")
    _write(tmp_path / "input/docs/interface.md", parameters.format(width=8))
    _write(tmp_path / "input/docs/production_test.md", parameters.format(width=4)
           + "\n# Pad interface\n| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `clk` | input | South |\n")
    _write(tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json", json.dumps({"fields": {
        "scan_topology_scan": {"documents_scanned": ["input/docs/production_test.md"]}}}))
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    with pytest.raises(ValueError, match="parameter 'WIDTH'.*two different defaults"):
        chip._side_ports(tmp_path, ports)


@pytest.mark.parametrize("marker", ["```", "~~~"])
def test_signal_first_fenced_tables_do_not_configure_non_dft_pads(tmp_path, marker):
    _write(tmp_path / "input/docs/interface.md", marker + "markdown\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `example_signal` | input | South |\n" + marker + "\n")
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    sides, _, _ = chip._side_ports(tmp_path, ports)

    assert sides == {"N": ["clk"], "E": [], "S": [], "W": []}


@pytest.mark.parametrize("section", [
    "Optional test pads", "Future test pads", "Example bond map", "Pads not bonded in this revision",
])
def test_signal_first_noncurrent_sections_do_not_configure_non_dft_pads(tmp_path, section):
    _write(tmp_path / "input/docs/interface.md", "# " + section + "\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `clk` | input | South |\n")
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    sides, _, _ = chip._side_ports(tmp_path, ports)

    assert sides == {"N": ["clk"], "E": [], "S": [], "W": []}


def test_signal_first_section_scope_covers_nested_headings_and_ends_at_sibling(tmp_path):
    _write(tmp_path / "input/docs/interface.md", "# Future test interface\n"
           "## Pad interface\n### Signal assignments\n"
           "| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `example_signal` | input | North |\n\n"
           "## Another child section\n| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `another_example` | input | West |\n\n"
           "# Current chip interface\n| Signal | Direction | Pad side |\n|---|---|---|\n"
           "| `clk` | input | South |\n")
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]}}}}}, "unit")

    sides, _, _ = chip._side_ports(tmp_path, ports)

    assert sides == {"N": [], "E": [], "S": ["clk"], "W": []}


@pytest.mark.parametrize("constant", [False, True])
def test_native_pad_sdc_models_dc_bonds_and_preserves_dynamic_outputs(inputs, constant):
    import shutil
    import subprocess

    sta = shutil.which("sta")
    if sta is None:
        pytest.skip("Native OpenSTA required")
    project, config, native, _, _ = inputs
    prepared = chip.prepare(project, config)
    report = json.loads((project / "work/flow/chip/preparation.json").read_text())
    instance, output = next((name, entry) for name, entry in report["pads"].items()
                            if entry.get("direction") == "output")
    supplies = [entry["port"] for entry in report["pads"].values() if entry.get("is_supply_pad")]
    netlist = project / "mapped.v"
    drive = "1'b0" if constant else "data[2]"
    netlist.write_text(f"""module logic_chip(input clk, reset, input [5:2] data,
      inout result, {', '.join(supplies)});
      {output['master']} {instance} (.PAD(result), .A({drive}), .OE(1'b1));
    endmodule
    """)
    script = project / "check_static.tcl"
    script.write_text(f"""read_liberty {{{native['PAD_LIBS']['*'][0]}}}
read_verilog {{{netlist}}}
link_design logic_chip
read_sdc {{{prepared['PNR_SDC_FILE']}}}
puts "RESULT_CASE [sta::pin_case_logic_value [sta::get_port_pin [get_ports result]]]"
foreach supply [get_ports {{{' '.join(supplies)}}}] {{
  puts "SUPPLY_CASE [get_name $supply] [sta::pin_case_logic_value [sta::get_port_pin $supply]]"
}}
exit
""")
    run = subprocess.run([sta, "-no_init", "-no_splash", "-exit", str(script)],
                         cwd=project, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "Error" not in run.stdout + run.stderr
    assert f"RESULT_CASE {'0' if constant else 'X'}" in run.stdout
    library = chip._library(native)
    for entry in report["pads"].values():
        if entry.get("is_supply_pad"):
            use = library["roles"][entry["master"]][entry["terminal"]][1]
            assert f"SUPPLY_CASE {entry['port']} {int(use == 'POWER')}" in run.stdout


def test_bidirectional_pad_terminal_does_not_change_the_logical_input_budget(inputs):
    project, config, native, ports, _ = inputs
    liberty = Path(native["PAD_LIBS"]["*"][0])
    liberty.write_text(liberty.read_text().replace(
        "direction : input;\n   is_pad : true;", "direction : inout;\n   is_pad : true;"))
    result = chip.prepare(project, config)
    wrapper = Path(result["VERILOG_FILES"][-1]).read_text()
    assert "inout wire [5:2] data" in wrapper
    assert "inout wire clk" in wrapper
    assert next(port for port in ports if port["name"] == "data")["direction"] == "input"
    report = json.loads((project / "work/flow/chip/preparation.json").read_text())
    assert next(port for port in report["ports"] if port["name"] == "data")["direction"] == "input"
    sdc = Path(result["PNR_SDC_FILE"]).read_text()
    assert "set_input_delay [sta::time_sta_ui [expr {4.8 * 1e-9}]]" in sdc and r"data\[5\]" in sdc
    assert "set_output_delay [sta::time_sta_ui [expr {4.8 * 1e-9}]]" in sdc


def test_native_bidirectional_receivers_pass_the_normal_verilator_step(tmp_path, native_inputs):
    from librelane.common import Toolbox
    from librelane.flows import Flow
    from librelane.state import State
    from librelane.steps import Step

    core = Path(native_inputs["VERILOG_FILES"][0])
    core.write_text("module unit(input clk, input [3:1] data, output reg q);\n"
                    "always @(posedge clk) q <= ^data; endmodule\n")
    owner = Flow.factory.get("Chip")(native_inputs, design_dir=str(tmp_path),
                                    pdk_root=os.environ["PDK_ROOT"])
    native = owner.config.to_raw_dict()
    library = chip._library(native)
    ports = chip._ports({"modules": {"unit": {"ports": {
        "clk": {"direction": "input", "bits": [2]},
        "data": {"direction": "input", "bits": [3, 4, 5], "offset": 1},
        "q": {"direction": "output", "bits": [6]},
    }}}}, "unit")
    chosen, ordered, supplies, *_ = chip._ring(tmp_path, native, ports, library)
    wrapper = _write(tmp_path / "wrapper.v", chip._wrapper(
        "unit", "unit_chip", ports, chosen, ordered, supplies, native, library))
    config = owner.config.copy(DESIGN_NAME="unit_chip", VERILOG_FILES=[str(core), str(wrapper)])
    result = Step.factory.get("Verilator.Lint")(config, State()).start(
        toolbox=Toolbox(str(tmp_path / "tools")), step_dir=str(tmp_path / "lint"))
    assert result.metrics["design__lint_error__count"] == 0
    assert "inout wire [3:1] data" in wrapper.read_text()


@pytest.mark.parametrize("direction", ["input", "output"])
def test_unidirectional_pad_terminals_keep_their_native_direction(direction):
    port = {"name": "signal", "direction": direction, "width": 1, "indexed": False}
    chosen = {"u_pad": {"port": "signal", "master": "neutral_pad", "terminal": "BOND",
                         "direction": direction, "core_pin": "CORE"}}
    library = {"cells": {"neutral_pad": {"BOND": {"direction": direction}}},
               "pg_pins": {}, "verilog": []}
    native = {"SYNTH_TIEHI_CELL": "neutral_hi/Y", "SYNTH_TIELO_CELL": "neutral_lo/Y"}
    wrapper = chip._wrapper("neutral_core", "neutral_chip", [port], chosen,
                            {"N": ["u_pad"]}, [], native, library)
    assert f"{direction} wire signal" in wrapper
    assert "inout wire signal" not in wrapper


def test_native_output_pad_sdf_has_no_external_driver(tmp_path):
    import shutil
    import subprocess

    for tool in ("sta", "iverilog", "vvp"):
        assert shutil.which(tool), f"Native {tool} is required"
    ports = [{"name": "signal", "direction": "output", "width": 1, "indexed": False},
             {"name": "launch", "direction": "input", "width": 1, "indexed": False}]
    chosen = {"bond": {"port": "signal", "master": "pad", "terminal": "BOND",
                       "direction": "output", "core_pin": "CORE"},
              "receive": {"port": "launch", "master": "receiver", "terminal": "BOND",
                          "direction": "input", "core_pin": "CORE"}}
    library = {"cells": {"pad": {"BOND": {"direction": "inout"}},
                         "receiver": {"BOND": {"direction": "input"}}},
               "pg_pins": {}, "verilog": []}
    native = {"SYNTH_TIEHI_CELL": "high/Y", "SYNTH_TIELO_CELL": "low/Y"}
    wrapper = chip._wrapper("unit", "package_unit", ports, chosen,
                            {"N": ["bond", "receive"]}, [], native, library)
    _write(tmp_path / "design.v", wrapper
        + "module unit(input launch,output signal); assign signal=launch; endmodule\n")
    _write(tmp_path / "pad.lib", 'library(neutral) { time_unit : "1ns"; '
        'cell(pad) { pin(CORE) { direction : input; } '
        'pin(BOND) { direction : inout; function : "CORE"; } } '
        'cell(receiver) { pin(BOND) { direction : input; } '
        'pin(CORE) { direction : output; function : "BOND"; } } }\n')
    _write(tmp_path / "write.tcl", "read_liberty pad.lib\nread_verilog design.v\n"
        "link_design package_unit\nwrite_sdf -include_typ delays.sdf\nexit\n")
    sta = subprocess.run(["sta", "-no_init", "-exit", "write.tcl"], cwd=tmp_path,
                         capture_output=True, text=True)
    assert sta.returncode == 0, sta.stdout + sta.stderr
    _write(tmp_path / "sim.v", '`timescale 1ns/1ps\n'
        "module pad(input CORE,inout BOND); bufif1 #1 (BOND,CORE,1'b1); endmodule\n"
        "module receiver(input BOND,output CORE); assign CORE=BOND; endmodule\n"
        'module workload; reg launch=0; wire signal; package_unit dut(signal,launch); initial begin\n'
        '$sdf_annotate("delays.sdf",dut); #2 launch=1; #2; '
        'if(signal!==1) $fatal(1,"wrong output"); $finish; end endmodule\n')
    built = subprocess.run(["iverilog", "-g2012", "-ginterconnect", "-gspecify", "-s", "workload",
                            "-o", "sim.vvp", "design.v", "sim.v"], cwd=tmp_path,
                           capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    ran = subprocess.run(["vvp", "sim.vvp", "-sdf-info"], cwd=tmp_path,
                         capture_output=True, text=True)
    transcript = ran.stdout + ran.stderr
    assert ran.returncode == 0, transcript
    assert "SDF ERROR:" not in transcript, transcript
    assert "Putting delay:" in transcript, transcript


@pytest.mark.parametrize("wide_side", ["N", "E"])
def test_unbalanced_pad_sides_size_each_die_dimension(inputs, monkeypatch, wide_side):
    project, config, native, ports, doc = inputs
    ports = [{**port, "width": 32, "msb": 33} if port["name"] == "data" else port
             for port in ports]
    other = "E" if wide_side == "N" else "N"
    doc.write_text("# Physical Pad Placement\n| Side | Signal |\n|---|---|\n"
        f"| {chip.SIDES[wide_side]} | `data[33:2]` |\n"
        f"| {chip.SIDES[other]} | `clk` |\n| South | `reset` |\n| West | `result` |\n")
    monkeypatch.setattr(chip, "_native_core", lambda *args: (native, ports, 40.0, []))

    result = chip.prepare(project, config)

    die, core = result["DIE_AREA"], result["CORE_AREA"]
    dimensions = [die[2] - die[0], die[3] - die[1]]
    wide_axis = 0 if wide_side == "N" else 1
    assert dimensions[wide_axis] > 2 * dimensions[1 - wide_axis]
    assert len(result["PAD_" + chip.SIDES[wide_side]]) >= 32
    assert (core[2] - core[0]) * (core[3] - core[1]) >= 40 / .4
    assert native["FP_CORE_UTIL"] == config["FP_CORE_UTIL"] == 40
    (project / "aspect_observation.json").write_text(json.dumps({
        "die": die, "core": core, "die_area_um2": dimensions[0] * dimensions[1],
        "pad_sides": {side: result["PAD_" + side] for side in chip.SIDES.values()}}))


def test_current_geometry_reaches_floorplan_and_reserves_both_ring_rails(inputs, monkeypatch):
    import flow_pdn_current
    project, config, native, _, _ = inputs
    native.update(PDN_CORE_RING=True, PDN_CORE_RING_CONNECT_TO_PADS=False,
                  PDN_CORE_RING_VOFFSET=1, PDN_CORE_RING_HOFFSET=1,
                  PDN_CORE_RING_VWIDTH=1, PDN_CORE_RING_HWIDTH=1,
                  PDN_CORE_RING_VSPACING=1, PDN_CORE_RING_HSPACING=1)
    monkeypatch.setattr(flow_pdn_current, "current_settings", lambda *args: {
        "PDN_VWIDTH": 3.2, "PDN_CORE_RING_VWIDTH": 3.2,
        "PDN_HWIDTH": 2.4, "PDN_CORE_RING_HWIDTH": 2.4})
    result = chip.prepare(project, config)
    assert result["PDN_VWIDTH"] == 3.2
    geometry = json.loads((project / "work/flow/chip/preparation.json").read_text())["geometry"]
    assert geometry["pdn_envelope_um"] == pytest.approx(8.4)
    assert geometry["core_inset_um"] >= 8.4 + geometry["pad_depth_um"]


def test_sized_floorplan_applies_explicit_native_core_override_last(inputs):
    project, config, native, _, _ = inputs
    generated = chip.prepare(project, config)
    unchanged = chip.sized_floorplan(project, {**native, **generated}, {}, 40)
    assert unchanged["DIE_AREA"] == generated["DIE_AREA"]
    assert unchanged["CORE_AREA"] == generated["CORE_AREA"]
    core = [generated["CORE_AREA"][0] + 1, *generated["CORE_AREA"][1:]]
    _write(project / "work/flow/native_overrides.json", json.dumps({"CORE_AREA": core}))
    sized = chip.sized_floorplan(project, {**native, **generated}, {}, 40)
    assert sized["CORE_AREA"] == core
    assert sized["DIE_AREA"] == generated["DIE_AREA"]


def test_floorplan_row_reserves_the_ring_sized_after_initial_preparation(inputs, monkeypatch):
    pytest.importorskip("librelane")
    from types import SimpleNamespace
    from librelane.config import Config
    import flow_engine
    import flow_pdn_current

    project, config, native, _, _ = inputs
    native.update(PDN_CORE_RING=True, PDN_CORE_RING_CONNECT_TO_PADS=False,
                  PDN_CORE_RING_VOFFSET=1, PDN_CORE_RING_HOFFSET=1,
                  PDN_CORE_RING_VWIDTH=1, PDN_CORE_RING_HWIDTH=1,
                  PDN_CORE_RING_VSPACING=1, PDN_CORE_RING_HSPACING=1)
    generated = chip.prepare(project, config)
    initial_inset = generated["CORE_AREA"][0] - generated["DIE_AREA"][0]
    power = project / "steps/pre_layout_timing/result.json"
    _write(power, json.dumps({"native_metrics": {"power__total__corner:nominal": 0.02}}))
    monkeypatch.setattr(flow_pdn_current, "current_settings", lambda *args, **kwargs: {
        "PDN_CORE_RING_VWIDTH": 12, "PDN_CORE_RING_HWIDTH": 12})
    monkeypatch.setattr(chip, "_native_core", lambda *args: pytest.fail("second synthesis"))
    monkeypatch.setattr(chip, "netlist_area", lambda *args: 40)
    chain = flow_engine.NativeChain(project, {"delivery_target": "gds"})
    chain.owner = SimpleNamespace(config=Config({**native, **generated}))
    chain.config = chain.owner.config.to_raw_dict()

    assert chain.prepare(floorplan=True, directory=project / "floorplan") is None

    die, core = chain.config["DIE_AREA"], chain.config["CORE_AREA"]
    inset = min(core[0] - die[0], core[1] - die[1], die[2] - core[2], die[3] - core[3])
    assert inset > initial_inset
    assert inset >= 2 + 20 + 1 + 2 * 12 + 1
    assert (core[2] - core[0]) * (core[3] - core[1]) >= 40 / 0.4
    declaration = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    docs = json.loads(declaration.read_text())
    docs["fields"] = {"die_area_um": generated["DIE_AREA"], "core_area_um": generated["CORE_AREA"]}
    declaration.write_text(json.dumps(docs))
    error = chain.prepare(floorplan=True, directory=project / "floorplan")
    assert isinstance(error, ValueError)
    assert "cannot fit" in str(error)


def test_generated_pad_access_profile_applies_native_current_sizing_at_floorplan(inputs, monkeypatch):
    pytest.importorskip("odb")
    pytest.importorskip("librelane")
    from decimal import Decimal
    from types import SimpleNamespace
    from librelane.config import Config
    from flow_config import _chip_pdn
    from flow_engine import NativeChain

    project, config, native, _, _ = inputs
    config.update(_chip_pdn(project, config["PDK"]))
    native.update(config, DEFAULT_CORNER="nominal", PDN_VERTICAL_LAYER="upper_vertical",
        PDN_HORIZONTAL_LAYER="upper_horizontal", PDN_VWIDTH=1.6, PDN_HWIDTH=1.6,
        PDN_CORE_RING_VWIDTH=1.6, PDN_CORE_RING_HWIDTH=1.6,
        PDN_CORE_RING_VOFFSET=1, PDN_CORE_RING_HOFFSET=1,
        PDN_CORE_RING_VSPACING=1.7, PDN_CORE_RING_HSPACING=1.7,
        PDN_VSPACING=1.7, PDN_HSPACING=1.7, PDN_VPITCH=20, PDN_HPITCH=20)
    tech = Path(native["TECH_LEFS"]["*"])
    text = "VERSION 5.8 ;\n" + tech.read_text()
    for layer, direction in (("upper_vertical", "VERTICAL"), ("upper_horizontal", "HORIZONTAL"),
                             ("pad_access", "HORIZONTAL")):
        text += f"LAYER {layer}\n TYPE ROUTING ;\n DIRECTION {direction} ;\n PITCH 1 ;\n" \
            " WIDTH 0.28 ;\n SPACING 0.28 ;\n THICKNESS 0.54 ;\n" \
            f" DCCURRENTDENSITY AVERAGE 0.67 ;\nEND {layer}\n"
    tech.write_text(text + "END LIBRARY\n")
    lib = Path(native["LIB"]["*"][0])
    lib.write_text(lib.read_text().replace("library (fixture) {", "library (fixture) {\n nom_voltage : 5;"))
    lef = Path(native["PAD_LEFS"][0])
    lef.write_text(lef.read_text().replace("  USE GROUND ;", "  USE GROUND ;\n"
        "  PORT\n   LAYER pad_access ;\n   RECT 0 0 10 1 ;\n  END"))
    generated = chip.prepare(project, config)
    assert "pad_access upper_vertical" in Path(generated["PDN_CFG"]).read_text()
    _write(project / "steps/pre_layout_timing/result.json", json.dumps({
        "native_metrics": {"power__total__corner:nominal": .02}}))
    monkeypatch.setattr(chip, "netlist_area", lambda *args: 40)
    chain = NativeChain(project, {"delivery_target": "gds"})
    chain.owner = SimpleNamespace(config=Config({**native, **generated}))
    chain.config = chain.owner.config.to_raw_dict()

    assert chain.prepare(floorplan=True, directory=project / "floorplan") is None

    assert chain.config["PDN_VWIDTH"] == Decimal("5.98")
    assert chain.config["PDN_CORE_RING_VWIDTH"] == Decimal("5.98")
    core, die = chain.config["CORE_AREA"], chain.config["DIE_AREA"]
    assert core[0] - die[0] >= 2 + 20 + 1 + 2 * 5.98 + 1.7


@pytest.mark.parametrize("route", ["ic", "ip"])
def test_current_scan_netlist_fits_despite_undercounted_yosys_area(inputs, native_inputs, route, monkeypatch):
    from librelane.common import Path as NativePath, Toolbox
    from librelane.flows import Flow
    from librelane.state import State, DesignFormat
    from librelane.steps import Step
    import flow_engine

    project, config, native, _, _ = inputs
    generated = chip.prepare(project, config)
    pad_lef = Path(native["PAD_LEFS"][0])
    pad_lef.write_text(pad_lef.read_text().replace("CLASS ENDCAP BOTTOMLEFT ;", "CLASS ENDCAP TOPLEFT ;"))
    netlist = project / "scan.v"
    netlist.write_text("module unit(input clk, si, se, output so); wire [128:0] chain;\n"
        "assign chain[0]=si; sky130_fd_sc_hd__inv_1 output_inv(.A(chain[128]),.Y(so));\n" + "\n".join(
        f"sky130_fd_sc_hd__sdfxtp_1 scan{i}(.CLK(clk),.D(chain[{i}]),.SCD(chain[{i}]),.SCE(se),.Q(chain[{i+1}]));"
        for i in range(128)) + "\nendmodule\n")
    owner = Flow.factory.get("Classic")({**native_inputs, "VERILOG_FILES": [str(netlist)]},
        design_dir=str(project), pdk_root=os.environ["PDK_ROOT"])
    owner.config = owner.config.copy(**{key: native[key] for key in (
        "PAD_LEFS", "PAD_LIBS", "PAD_CORNER", "PAD_FILLERS", "PAD_EDGE_SPACING", "PAD_SITE_NAME",
        "FP_CORE_UTIL", "FP_ASPECT_RATIO", "PDN_CORE_RING")},
        FP_SIZING="absolute" if route == "ic" else "relative",
        DIE_AREA=generated["DIE_AREA"] if route == "ic" else None,
        CORE_AREA=generated["CORE_AREA"] if route == "ic" else None,
        VDD_NETS=generated["VDD_NETS"], GND_NETS=generated["GND_NETS"])
    toolbox = Toolbox(str(project / "tool_tmp"))
    initial = State({DesignFormat.NETLIST: NativePath(str(netlist))})
    monkeypatch.chdir(project)
    state = Step.factory.get("Yosys.Resynthesis")(owner.config, initial).start(
        toolbox=toolbox, step_dir=str(project / "resynthesis"))
    initial_core = generated["CORE_AREA"]
    initial_core_area = (initial_core[2] - initial_core[0]) * (initial_core[3] - initial_core[1])
    assert float(state.metrics["design__instance__area"]) < initial_core_area
    chain = flow_engine.NativeChain(project, {"delivery_target": "gds" if route == "ic" else "ip_hardmacro"})
    chain.owner, chain.config, chain.state, chain.toolbox = owner, owner.config.to_raw_dict(), state, toolbox
    result = chain.execute(project / "floorplan", {"steps": ["OpenROAD.Floorplan"]})

    assert flow_engine.evaluate(result, []) == "PASS", result
    actual = float(chain.state.metrics["design__instance__area"])
    assert actual > initial_core_area
    assert float(chain.state.metrics["design__core__area"]) >= actual
    assert chain.config["FP_CORE_UTIL"] == native["FP_CORE_UTIL"]
    if route == "ic":
        measured = json.loads((project / "work/flow/chip/preparation.json").read_text())
        assert measured["geometry"]["mapped_cell_area_um2"] == pytest.approx(actual)
        bounds = {key: [float(value) for value in chain.state.metrics[metric].split()]
            for metric, key in (("design__die__bbox", "DIE_AREA"), ("design__core__bbox", "CORE_AREA"))}
        chain.owner.config = chain.owner.config.copy(
            DIE_AREA=generated["DIE_AREA"], CORE_AREA=generated["CORE_AREA"])
        chain.config = chain.owner.config.to_raw_dict()
        chain.restore(project / "floorplan")
        assert chain.config["DIE_AREA"] == bounds["DIE_AREA"]
        assert chain.config["CORE_AREA"] == bounds["CORE_AREA"]


def test_current_sizing_uses_initial_die_before_final_floorplan(inputs, monkeypatch):
    import flow_pdn_current
    project, config, native, _, _ = inputs
    floorplan = chip._floorplan
    events, plans = [], []

    def observed_floorplan(*args):
        events.append(("floorplan", dict(args[0]), args[6] if len(args) > 6 else None))
        result = floorplan(*args)
        plans.append(result)
        return result

    def settings(root, resolved, parallel_length_um=0):
        events.append(("pdn", root, parallel_length_um))
        return {"PDN_VWIDTH": 3.2}

    monkeypatch.setattr(chip, "_floorplan", observed_floorplan)
    monkeypatch.setattr(flow_pdn_current, "current_settings", settings)
    initial_width = native.get("PDN_VWIDTH")
    result = chip.prepare(project, config)
    assert [event[0] for event in events] == ["floorplan", "pdn", "floorplan"]
    first_die = plans[0][0]
    assert events[1] == ("pdn", project, max(first_die[2] - first_die[0], first_die[3] - first_die[1]))
    assert events[0][1].get("PDN_VWIDTH") == initial_width
    assert events[0][2] is None
    assert events[2][1]["PDN_VWIDTH"] == 3.2
    assert events[2][2] == {"PDN_VWIDTH": 3.2}
    assert result["PDN_VWIDTH"] == 3.2
    assert result["DIE_AREA"] == plans[1][0]
    assert result["CORE_AREA"] == plans[1][1]


def test_chip_forwards_generated_clock_wire_budget(inputs, monkeypatch):
    import flow_clock_geometry
    project, config, native, _, _ = inputs
    observed = []

    def settings(resolved):
        observed.append(resolved)
        return {"CTS_CLK_MAX_WIRE_LENGTH": 120}

    monkeypatch.setattr(flow_clock_geometry, "clock_settings", settings)
    result = chip.prepare(project, config)
    assert observed == [native]
    assert result["CTS_CLK_MAX_WIRE_LENGTH"] == 120


def test_native_timing_environment_and_driving_cells_reach_sdc(inputs):
    project, config, native, _, _ = inputs
    native.update(CLOCK_UNCERTAINTY_CONSTRAINT=0.25, CLOCK_TRANSITION_CONSTRAINT=0.15,
                  TIME_DERATING_CONSTRAINT=5, MAX_FANOUT_CONSTRAINT=4,
                  MAX_TRANSITION_CONSTRAINT=3, MAX_CAPACITANCE_CONSTRAINT=0.2, OUTPUT_CAP_LOAD=10,
                  SYNTH_DRIVING_CELL="data_driver/Y", SYNTH_CLK_DRIVING_CELL="clock_driver/Z")
    config.update(MAX_FANOUT_CONSTRAINT=4, MAX_TRANSITION_CONSTRAINT=3,
                  MAX_CAPACITANCE_CONSTRAINT=0.2)
    result = chip.prepare(project, config)
    text = Path(result["PNR_SDC_FILE"]).read_text()
    assert "set_timing_derate -late 1.05" in text
    assert "set_timing_derate -early 0.949999" in text
    assert "set_clock_uncertainty [sta::time_sta_ui [expr {0.25 * 1e-9}]]" in text
    assert "set_clock_transition [sta::time_sta_ui [expr {0.15 * 1e-9}]]" in text
    assert "set_max_transition [sta::time_sta_ui [expr {3 * 1e-9}]] [current_design]" in text
    assert "set_max_capacitance [sta::capacitance_sta_ui [expr {0.2 * 1e-12}]] [current_design]" in text
    assert "set_load [sta::capacitance_sta_ui [expr {10 * 1e-15}]]" in text
    assert "set_driving_cell" not in text
    assert "_chip_pad_max" not in text and "_chip_pad_min" not in text


@pytest.mark.parametrize("hierarchical", [False, True])
def test_native_core_cap_limit_and_pad_liberty_limit_both_remain(tmp_path, hierarchical):
    import shutil
    import subprocess

    sta = shutil.which("sta")
    if sta is None:
        pytest.skip("Native OpenSTA required for capacitance limit checks")
    library = tmp_path / "cells.lib"
    library.write_text('''library (cells) {
      delay_model : table_lookup;
      time_unit : "1ns";
      voltage_unit : "1V";
      current_unit : "1mA";
      capacitive_load_unit (1,pf);
      nom_voltage : 5;
      nom_temperature : 25;
      nom_process : 1;
      cell (receiver) {
        pin (PAD) { direction : input; capacitance : 3.12; }
        pin (Y) { direction : output; function : "PAD"; max_capacitance : 1; }
      }
      cell (driver) {
        pin (A) { direction : input; capacitance : 0.28; }
        pin (PAD) { direction : output; function : "A"; max_capacitance : 4; }
      }
    }''')
    core_library = tmp_path / "core.lib"
    core_library.write_text('''library (core) {
      delay_model : table_lookup; time_unit : "1ns";
      voltage_unit : "1V"; current_unit : "1mA";
      capacitive_load_unit (1,pf);
      nom_voltage : 5; nom_temperature : 25; nom_process : 1;
      cell (buffer) {
        pin (A) { direction : input; capacitance : 0.28; }
        pin (Z) { direction : output; function : "A"; max_capacitance : 1; }
      }
    }''')
    netlist = tmp_path / "chip.v"
    design = '''module chip(input bond_in, output bond_out);
      wire a, b;
      receiver pad_in(.PAD(bond_in), .Y(a));
      buffer core_buf(.A(a), .Z(b));
      driver pad_out(.A(b), .PAD(bond_out));
    endmodule'''
    if hierarchical:
        design = design.replace("driver pad_out", "pad_shell pad_out")
        design += '''\nmodule pad_shell(input A, output PAD);
          driver io_inst(.A(A), .PAD(PAD));
        endmodule'''
    netlist.write_text(design)
    pad_pin = "pad_out/io_inst/PAD" if hierarchical else "pad_out/PAD"
    ports = [{"name": name, "direction": direction, "indexed": False}
             for name, direction in (("bond_in", "input"), ("bond_out", "output"))]
    config = {"PDK": "gf180mcuD", "CLOCK_PORT": ["bond_in"], "CLOCK_PERIOD": 24, "IO_DELAY_CONSTRAINT": 20,
              "MAX_CAPACITANCE_CONSTRAINT": .2, "OUTPUT_CAP_LOAD": 3530, "LIB": [str(core_library)]}
    sdc = tmp_path / "constraints.sdc"
    sdc.write_text(chip._sdc(tmp_path, config, ports, declared=set()))
    script = tmp_path / "check.tcl"
    script.write_text(f'''read_liberty {{{core_library}}}
read_liberty {{{library}}}
read_verilog {{{netlist}}}
link_design chip
read_sdc {{{sdc}}}
puts CORE_AND_PAD_LIMITS
report_check_types -max_capacitance -violators
set_load 4.5 [get_ports bond_out]
puts PAD_OWN_LIMIT_VIOLATION
report_check_types -max_capacitance -violators
exit
''')
    process = subprocess.run([sta, "-no_init", "-no_splash", "-exit", script],
                             capture_output=True, text=True, check=True)
    first, second = process.stdout.split("PAD_OWN_LIMIT_VIOLATION")
    assert "Error" not in process.stdout + process.stderr
    assert any("core_buf/Z" in line and "0.20" in line and "VIOLATED" in line
               for line in first.splitlines()), process.stdout
    assert any("pad_in/Y" in line and "0.20" in line and "VIOLATED" in line
               for line in first.splitlines()), process.stdout
    assert not any(pad_pin in line and "VIOLATED" in line for line in first.splitlines()), process.stdout
    assert any(pad_pin in line and "4.00" in line and "VIOLATED" in line
               for line in second.splitlines()), process.stdout
    sdc.write_text(chip._sdc(tmp_path, config, ports, declared={"MAX_CAPACITANCE_CONSTRAINT"}))
    process = subprocess.run([sta, "-no_init", "-no_splash", "-exit", script],
                             capture_output=True, text=True, check=True)
    first = process.stdout.split("PAD_OWN_LIMIT_VIOLATION")[0]
    assert any(pad_pin in line and "0.20" in line and "VIOLATED" in line
               for line in first.splitlines()), process.stdout


@pytest.mark.parametrize("declared", [None, "0.23"])
def test_pad_table_coverage_does_not_supply_external_edges(inputs, tmp_path, declared):
    import shutil
    import subprocess

    interpreter = shutil.which("tclsh")
    command = [interpreter] if interpreter else [shutil.which("openroad"), "-no_init", "-no_splash", "-exit"]
    if command[0] is None:
        pytest.skip("A native Tcl interpreter is required")
    project, config, native, _, _ = inputs
    original = Path(native["PAD_LIBS"]["*"][0]).read_text()
    paths = []
    for name, bounds in (("fast_view", "0.01, 25"), ("slow_view", "0.10, 1.3")):
        path = tmp_path / (name + ".lib")
        text = original.replace("library (fixture)", f"library ({name})")
        text = text.replace("0.08, 1.0", bounds).replace("default_max_transition : 1;", "default_max_transition : 2;")
        path.write_text(text)
        paths.append(str(path))
    native["PAD_LIBS"] = {"*": paths}
    native.update(SYNTH_DRIVING_CELL="data_driver/Y", SYNTH_CLK_DRIVING_CELL="clock_driver/Z")
    if declared:
        _write(project / "input/docs/L9_edges.md", f"| set_input_transition | {declared} |\n")
    result = chip.prepare(project, config)
    script = tmp_path / "read.sdc.tcl"
    script.write_text('''namespace eval sta {
proc time_sta_ui seconds {expr {$seconds * 1e9}}
proc top_instance {} {return INSTANCE}
proc find_pin {name} {return PIN}
proc pin_sim_logic_value {pin} {return X}
}
proc INSTANCE method {return CELL}
proc CELL {method name} {return PORT}
proc get_ports args {return PORTS}
proc get_clocks args {return CLOCKS}
proc create_clock args {}
proc set_units args {}
proc set_input_delay args {}
proc set_output_delay args {}
proc set_case_analysis args {}
proc set_input_transition args {puts "EDGE $args"}
proc set_driving_cell args {puts "DRIVER $args"}
proc get_libs args {
    if {[lindex $args end] eq $::linked} {return LIB}
    return {}
}
''' + f"set ::linked fast_view\nsource {{{result['PNR_SDC_FILE']}}}\n")
    completed = subprocess.run([*command, str(script)], capture_output=True, text=True, check=True)
    assert "DRIVER " not in completed.stdout
    edges = [line.split() for line in completed.stdout.splitlines() if line.startswith("EDGE ")]
    assert len(edges) == int(declared is not None)
    if declared:
        assert edges[0][2] == "PORTS"
        assert float(edges[0][1]) == pytest.approx(float(declared))


@pytest.mark.parametrize("declared,pin_limit,flagged", [
    ("0.8", None, False), ("1", None, False), ("10", None, True), ("0.8", "0.5", True)])
def test_documented_edge_is_checked_against_receiving_pad_limit(inputs, declared, pin_limit, flagged):
    project, config, native, _, _ = inputs
    if pin_limit:
        liberty = Path(native["PAD_LIBS"]["*"][0])
        receiver = " cell (fixture_io__input) {\n  pin (PAD) {\n"
        liberty.write_text(liberty.read_text().replace(
            receiver, receiver + f"   max_transition : {pin_limit};\n"))
    _write(project / "input/docs/L9_edges.md", f"| set_input_transition | {declared} |\n")
    if flagged:
        with pytest.raises(ValueError, match="fixture_io__input/PAD"):
            chip.prepare(project, config)
    else:
        assert "set_input_transition" in Path(chip.prepare(project, config)["PNR_SDC_FILE"]).read_text()


def test_undeclared_edge_does_not_require_pad_characterization_coverage(inputs):
    project, config, native, ports, _ = inputs
    native.pop("PAD_LIBS")
    text = chip._sdc(project, {**native, **config}, ports)
    assert "set_input_transition" not in text


@pytest.mark.parametrize("clock_driver", [None, "clock_driver/Z"])
@pytest.mark.parametrize("time_unit,cap_unit,scale", [("ns", "pf", 1), ("ps", "ff", 1000)])
@pytest.mark.parametrize("declared_edge", [None, .23])
def test_native_chip_sta_uses_default_or_declared_edge(inputs, tmp_path, clock_driver,
                                                      time_unit, cap_unit, scale, declared_edge):
    import re
    import shutil
    import subprocess

    sta = shutil.which("sta")
    if sta is None:
        pytest.skip("Native OpenSTA required for input-driver checks")
    project, config, native, ports, _ = inputs
    if declared_edge is not None:
        _write(project / "input/docs/L9_edges.md", f"| set_input_transition | {declared_edge} |\n")
    native.update(SYNTH_DRIVING_CELL="data_driver/Y", SYNTH_CLK_DRIVING_CELL=clock_driver,
                  CLOCK_TRANSITION_CONSTRAINT=0.15)
    models = []
    for master, pin in (("data_driver", "Y"), ("clock_driver", "Z"), ("pad_receiver", "Y")):
        cap = 3.12 if master == "pad_receiver" else .01
        models.append(f'''cell ({master}) {{
          pin (A) {{ direction : input; capacitance : {cap * scale}; }}
          pin ({pin}) {{ direction : output; function : "A";
            timing () {{ related_pin : "A"; timing_sense : positive_unate;
              cell_rise (scalar) {{ values ("{0.1 * scale}"); }}
              cell_fall (scalar) {{ values ("{0.1 * scale}"); }}
              rise_transition (scalar) {{ values ("{0.1 * scale}"); }}
              fall_transition (scalar) {{ values ("{0.1 * scale}"); }}
            }}
          }}
        }}''')
    library = _write(tmp_path / "drivers.lib", '''library (drivers) {
      delay_model : table_lookup; time_unit : "1TIME_UNIT";
      capacitive_load_unit (1, CAP_UNIT);
      input_threshold_pct_rise : 50; input_threshold_pct_fall : 50;
      output_threshold_pct_rise : 50; output_threshold_pct_fall : 50;
      slew_lower_threshold_pct_rise : 20; slew_lower_threshold_pct_fall : 20;
      slew_upper_threshold_pct_rise : 80; slew_upper_threshold_pct_fall : 80;
      nom_process : 1; nom_voltage : 1.8; nom_temperature : 25;
    '''.replace("TIME_UNIT", time_unit).replace("CAP_UNIT", cap_unit) + "\n".join(models) + "\n}\n")
    design = _write(tmp_path / "netlist.v", "module logic(input clk, reset, input [5:2] data, "
                    "output result); pad_receiver pad_in(.A(reset), .Y(result)); endmodule\n")
    sdc = _write(tmp_path / "inputs.sdc", chip._sdc(project, {**native, **config}, ports))
    output = tmp_path / "native.sdc"
    script = _write(tmp_path / "inputs.tcl", f'''read_liberty {{{library}}}
read_verilog {{{design}}}
link_design logic
read_sdc {{{sdc}}}
puts "TIME_SCALE [sta::unit_scale time]"
report_checks -from [get_ports reset] -to [get_ports result] -fields slew
write_sdc {{{output}}}
exit
''')
    completed = subprocess.run([sta, "-no_init", "-no_splash", "-exit", str(script)],
                               capture_output=True, text=True, check=True)
    assert "Error" not in completed.stdout + completed.stderr
    written = output.read_text()
    drivers = [line for line in written.splitlines() if line.startswith("set_driving_cell ")]
    assert drivers == [], written
    time_scale = float(re.search(r"TIME_SCALE (\S+)", completed.stdout)[1])
    transition = float(re.search(r"^set_clock_transition ([\d.eE+-]+)", written, re.M)[1])
    assert transition * time_scale == pytest.approx(.15e-9, rel=1e-6, abs=1e-18)
    assert ("set_input_transition" in written) == (declared_edge is not None)
    slew = re.search(r"(?m)^\s*([\d.eE+-]+)\s+[\d.eE+-]+\s+[\d.eE+-]+\s+[v^] reset \(in\)",
                     completed.stdout)
    assert slew is not None, completed.stdout
    assert float(slew[1]) * time_scale == pytest.approx((declared_edge or 0) * 1e-9, rel=1e-6, abs=1e-18)


def test_bus_order_offset_and_single_index_are_preserved():
    header = {"modules": {"core": {"ports": {
        "ascending": {"direction": "input", "offset": 4, "upto": 1, "bits": [2, 3, 4]},
        "single": {"direction": "output", "offset": 7, "bits": [5]},
    }}}}
    ports = chip._ports(header, "core")
    assert chip._bits(ports[0]) == ["ascending[4]", "ascending[5]", "ascending[6]"]
    assert chip._bits(ports[1]) == ["single[7]"]


def test_ring_layers_equal_to_mesh_layers_use_native_connection_once(inputs):
    project, config, native, _, _ = inputs
    for axis, layer in (("VERTICAL", "upper_vertical"), ("HORIZONTAL", "upper_horizontal")):
        native[f"PDN_{axis}_LAYER"] = layer
        config[f"PDN_CORE_{axis}_LAYER"] = layer
    result = chip.prepare(project, config)
    assert "PDN_CORE_VERTICAL_LAYER" not in result
    assert "PDN_CORE_HORIZONTAL_LAYER" not in result


@pytest.mark.parametrize("access,vertical,horizontal,ring", [
    ("pad_access", "mesh_vertical", "mesh_horizontal", None),
    ("lower_contact", "outer_vertical", "outer_horizontal", "ring_vertical"),
])
@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("owned", [False, True])
def test_prepare_connects_core_supply_pad_access_layers(inputs, access, vertical, horizontal, ring, existing, owned):
    project, config, native, _, _ = inputs
    native.update(PDN_CORE_RING=True, PDN_CORE_RING_CONNECT_TO_PADS=True,
                  PDN_VERTICAL_LAYER=vertical, PDN_HORIZONTAL_LAYER=horizontal,
                  PDN_CORE_RING_VOFFSET=1, PDN_CORE_RING_HOFFSET=1,
                  PDN_CORE_RING_VWIDTH=1, PDN_CORE_RING_HWIDTH=1,
                  PDN_CORE_RING_VSPACING=1, PDN_CORE_RING_HSPACING=1)
    if ring:
        native["PDN_CORE_VERTICAL_LAYER"] = ring
    target = ring or vertical
    tech = Path(native["TECH_LEFS"]["*"])
    layers = {access: "HORIZONTAL", vertical: "VERTICAL", horizontal: "HORIZONTAL",
              "signal_access": "HORIZONTAL"}
    if ring:
        layers[ring] = "VERTICAL"
    tech.write_text("VERSION 5.8 ;\n" + tech.read_text() + "".join(
        f"LAYER {layer}\n TYPE ROUTING ;\n DIRECTION {direction} ;\n"
        f" PITCH 1 ;\n WIDTH 0.28 ;\nEND {layer}\n"
        for layer, direction in layers.items()) + "END LIBRARY\n")
    lef = Path(native["PAD_LEFS"][0])
    text = lef.read_text()
    for pin, use, layer in (("VSS", "GROUND", access), ("VDD", "POWER", vertical),
                            ("PAD", "SIGNAL", "signal_access")):
        declaration = f" PIN {pin}\n  DIRECTION INOUT ;\n  USE {use} ;"
        text = text.replace(declaration, declaration + f"\n  PORT\n   LAYER {layer} ;"
                            "\n   RECT 0 0 10 1 ;\n  END")
    lef.write_text(text)
    original = "source $::env(SCRIPTS_DIR)/openroad/common/pdn_cfg.tcl\n"
    reverse = f"add_pdn_connect -grid stdcell_grid -layers {{{target} {access}}}"
    if existing:
        original += reverse + "\n"
    pdn = _write(project / ("work/flow/pdn_cfg.tcl" if owned else "input/pdn.tcl"), original)
    config["PDN_CFG"] = native["PDN_CFG"] = str(pdn)
    result = chip.prepare(project, config)
    generated = Path(result["PDN_CFG"]).read_text()
    command = f"add_pdn_connect -grid stdcell_grid -layers {{{access} {target}}}"
    assert generated.count(command) + generated.count(reverse) == 1
    for ring_layer in {target, horizontal}:
        command = f"add_pdn_connect -grid stdcell_grid -layers {{{access} {ring_layer}}}"
        reverse = f"add_pdn_connect -grid stdcell_grid -layers {{{ring_layer} {access}}}"
        assert generated.count(command) + generated.count(reverse) == 1
    assert "signal_access" not in generated
    assert f"-layers {{{vertical} {vertical}}}" not in generated
    assert generated.startswith(original)
    assert pdn.read_text() == original


def test_dynamic_inout_is_refused():
    with pytest.raises(ValueError, match="inout.*output-enable"):
        chip._ports({"modules": {"core": {"ports": {
            "data": {"direction": "inout", "bits": [2]}}}}}, "core")


def test_placement_conflict_is_refused(inputs):
    project, _, _, ports, doc = inputs
    doc.write_text(doc.read_text().replace("`reset`", "`clk`"))
    with pytest.raises(ValueError, match="Conflicting pad placement"):
        chip._side_ports(project, ports)


def test_unresolved_placement_is_refused(inputs):
    project, _, _, ports, doc = inputs
    doc.write_text(doc.read_text().replace("data[5:2]", "data[UNKNOWN-1:0]"))
    with pytest.raises(ValueError, match="Unresolved pad placement"):
        chip._side_ports(project, ports)


def test_unassigned_signals_are_placed_without_changing_declared_sides(inputs):
    project, _, _, ports, doc = inputs
    doc.write_text(doc.read_text().replace("| South | `reset` |", ""))
    sides, _, _ = chip._side_ports(project, ports)
    assert sides["N"] == ["data[5]", "data[4]", "data[3]", "data[2]"]
    assert sides["S"] == ["reset"]


@pytest.mark.parametrize("missing_document", [False, True])
def test_undeclared_io_delay_uses_resolved_native_default(inputs, missing_document):
    project, config, native, _, _ = inputs
    path = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    if missing_document:
        path.unlink()
    else:
        path.write_text("{}")
    native["IO_DELAY_CONSTRAINT"] = 30
    result = chip.prepare(project, config)
    text = Path(result["PNR_SDC_FILE"]).read_text()
    assert "set_input_delay [sta::time_sta_ui [expr {7.2 * 1e-9}]]" in text
    assert "set_output_delay [sta::time_sta_ui [expr {7.2 * 1e-9}]]" in text


def test_existing_sdc_keeps_clock_names_exceptions_and_budgets(inputs):
    project, config, _, ports, _ = inputs
    original = project / "input/timing.sdc"
    original.write_text("create_clock -name declared_clock -period 24 [get_ports clk]\n"
        "set_clock_uncertainty 0.2 [get_clocks declared_clock]\n"
        "set_input_delay 3 -clock declared_clock [all_inputs -no_clocks]\n"
        "set_output_delay 5 -clock declared_clock [all_outputs]\n")
    config["PNR_SDC_FILE"] = str(original)
    text = chip._sdc(project, config, ports)
    assert "create_clock -name declared_clock -period 24" in text
    assert "[get_clocks declared_clock]" in text
    assert "set_input_delay 3 -clock declared_clock" in text
    assert "set_output_delay 5 -clock declared_clock" in text
    assert "core_clock_0" not in text
    assert "all_inputs" not in text and "all_outputs" not in text


def test_multiple_clock_delays_are_additive(inputs):
    project, config, _, ports, _ = inputs
    config["CLOCK_PORT"] = ["clk", "other_clock"]
    ports = [*ports, {"name": "other_clock", "direction": "input", "width": 1,
                     "indexed": False, "msb": 0, "lsb": 0}]
    text = chip._sdc(project, config, ports)
    assert "-clock core_clock_0 -add_delay" not in text
    assert "set_input_delay [sta::time_sta_ui [expr {4.8 * 1e-9}]] -clock core_clock_1 -add_delay" in text
    assert "set_output_delay [sta::time_sta_ui [expr {4.8 * 1e-9}]] -clock core_clock_1 -add_delay" in text


@pytest.mark.parametrize("existing_sdc", [False, True])
@pytest.mark.parametrize("clock", ["clk", "-quiet", "wild*", "wild?"])
def test_native_sta_constrains_literal_bus_ports(inputs, tmp_path, existing_sdc, clock):
    import shutil
    import subprocess

    sta = shutil.which("sta")
    if not sta:
        pytest.skip("Native OpenSTA is required")
    project, config, _, ports, _ = inputs
    config["CLOCK_PORT"] = clock
    ports = [{**ports[0], "name": clock}, *ports[1:-1],
             {**ports[-1], "width": 2, "msb": 1, "indexed": True}]
    netlist = _write(tmp_path / "ports.v", "module ports(clk,\\-quiet ,\\wild* ,\\wild? ,wild_one,wild_two,reset,data,result,spare_data);\n"
        "input clk,\\-quiet ,\\wild* ,\\wild? ,wild_one,wild_two,reset; input [5:2] data,spare_data; output [1:0] result;\n"
        "assign result = data[3:2]; endmodule\n")
    if existing_sdc:
        import re

        config["PNR_SDC_FILE"] = str(_write(tmp_path / "original.sdc",
            "create_clock -name core_clock_0 -period 24 [get_ports -regexp {^" + re.escape(clock) + "$}]\n"
            "set_input_delay 4.8 -clock core_clock_0 [all_inputs -no_clocks]\n"
            "set_output_delay 4.8 -clock core_clock_0 [all_outputs]\n"))
    sdc = chip._sdc(project, config, ports)
    queries = [line[line.index("[get_ports"):] for line in sdc.splitlines()
               if "[get_ports" in line]
    script = _write(tmp_path / "ports.tcl", f"read_verilog {{{netlist}}}\nlink_design ports\n"
        + "\n".join(f'foreach port {query} {{puts "COLLECTED=[get_full_name $port]"}}'
                    for query in queries) + "\nexit\n")
    result = subprocess.run([sta, "-exit", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    selected = {line.removeprefix("COLLECTED=") for line in result.stdout.splitlines()
                if line.startswith("COLLECTED=")}
    assert selected == {clock, "reset", "data[5]", "data[4]", "data[3]", "data[2]",
                        "result[1]", "result[0]"}, result.stdout + result.stderr


def test_impossible_declared_geometry_is_refused(inputs):
    project, config, native, _, _ = inputs
    native["DIE_AREA"] = [0, 0, 50, 50]
    with pytest.raises(ValueError, match="Declared DIE_AREA"):
        chip.prepare(project, config)


def test_explicit_legal_geometry_is_retained(inputs):
    project, config, native, _, _ = inputs
    native.update(DIE_AREA=[0, 0, 100, 100], CORE_AREA=[22, 22, 78, 78])
    result = chip.prepare(project, config)
    assert result["DIE_AREA"] == native["DIE_AREA"]
    assert result["CORE_AREA"] == native["CORE_AREA"]


@pytest.mark.parametrize("ingested", [False, True])
def test_selected_operator_slot_controls_die_core_and_pad_order(inputs, ingested):
    import submission_template_ingest as ingest

    project, config, native, _, _ = inputs
    generated = chip.prepare(project, config)
    sides = {side: generated["PAD_" + side][:] for side in chip.SIDES.values()}
    sides["NORTH"], sides["EAST"] = sides["EAST"], sides["NORTH"]
    sides["SOUTH"].reverse()
    die, core = [0.125, 0.25, 100.125, 100.25], [22.125, 22.25, 78.125, 78.25]
    source = project / ("operator" if ingested else "input/submission_template/slots")
    slot = {"SLOT": "neutral_slot", "DIE_AREA": die, "CORE_AREA": core,
            **{"PAD_" + side: values for side, values in sides.items()}}
    _write(source / "neutral_slot.yaml", json.dumps(slot))
    _write(project / "input/step_0_5ic_answers.json",
           json.dumps({"operator_template": {"slot": "neutral_slot"}}))
    if ingested:
        assert ingest.main([str(project), "--template", str(source), "--slot", "neutral_slot"]) == 0
    native.update(DIE_AREA=[0, 0, 80, 80], CORE_AREA=[22, 22, 58, 58])

    result = chip.prepare(project, config)

    assert result["DIE_AREA"] == die
    assert result["CORE_AREA"] == core
    assert {side: result["PAD_" + side] for side in sides} == sides
    report = json.loads((project / "work/flow/chip/preparation.json").read_text())
    assert report["operator_slot"] == "neutral_slot"
    wrapper = Path(result["VERILOG_FILES"][-1]).read_text()
    assert all(f" {instance} (" in wrapper for names in sides.values() for instance in names)


@pytest.mark.parametrize("selected", [None, "unavailable_slot"])
def test_supplied_operator_slot_never_defaults_to_another_geometry(inputs, selected):
    project, config, _, _, _ = inputs
    _write(project / "input/submission_template/slots/neutral_slot.yaml", json.dumps({
        "SLOT": "neutral_slot", "DIE_AREA": [0, 0, 100, 100]}))
    if selected:
        _write(project / "input/step_0_5ic_answers.json",
               json.dumps({"operator_template": {"slot": selected}}))
    with pytest.raises(ValueError, match="no slot is selected|0 matching records"):
        chip.prepare(project, config)


def test_operator_slot_pad_names_must_resolve_to_wrapper_pads(inputs):
    project, config, _, _, _ = inputs
    _write(project / "input/submission_template/slots/neutral_slot.yaml", json.dumps({
        "SLOT": "neutral_slot", "DIE_AREA": [0, 0, 100, 100],
        "PAD_NORTH": ["unknown_pad"]}))
    _write(project / "input/step_0_5ic_answers.json",
           json.dumps({"operator_template": {"slot": "neutral_slot"}}))
    with pytest.raises(ValueError, match="does not resolve to one unused wrapper pad"):
        chip.prepare(project, config)


def test_missing_native_fact_is_named(inputs):
    project, config, native, _, _ = inputs
    del native["PAD_FILLERS"]
    with pytest.raises(FileNotFoundError, match="PAD_FILLERS"):
        chip.prepare(project, config)


def test_existing_timing_commands_keep_explicit_collections(inputs):
    project, config, _, ports, _ = inputs
    source = _write(project / "constraints.sdc", """set_units -time ns
create_clock -period 99 [get_ports clk]
set_input_delay 99 -clock clk [all_inputs]
set_clock_uncertainty 0.25 [get_clocks *]
set_false_path -from [all_inputs -no_clocks] -to [all_outputs]
""")
    config["PNR_SDC_FILE"] = str(source)
    sdc = chip._sdc(project, config, ports)
    assert "create_clock -period 99 [get_ports clk]" in sdc
    assert "set_input_delay 99 -clock clk" in sdc
    assert "set_clock_uncertainty 0.25" in sdc
    assert "set_false_path -from [get_ports [list" in sdc
    assert "all_inputs" not in sdc and "all_outputs" not in sdc


def test_escaped_core_identifiers_have_legal_verilog_names(inputs):
    project, config, _, ports, doc = inputs
    doc.unlink()
    ports[2]["name"] = "data.value"
    result = chip.prepare(project, config)
    wrapper = Path(result["VERILOG_FILES"][-1]).read_text()
    assert "input wire [5:2] \\data.value " in wrapper
    assert ".\\data.value (_core_port_2)" in wrapper
    assert ".PAD(\\data.value [5])" in wrapper


@pytest.mark.parametrize("override", [None, 12])
@pytest.mark.parametrize("period_field", ["period_ns", "freq_mhz"])
@pytest.mark.parametrize("clock_count", [1, 2])
def test_each_primary_clock_keeps_its_declared_period_and_io_budget(inputs, override, period_field, clock_count):
    import re

    project, config, _, ports, _ = inputs
    config["CLOCK_PORT"] = ["clk", "other_clock"][:clock_count]
    ports = [*ports, {"name": "other_clock", "direction": "input", "width": 1,
                     "indexed": False, "msb": 0, "lsb": 0}]
    docs = project / "phase1/generated_docs"
    clocks = [
        {"domain_kind": "primary", "source_pin": "clk", "period_ns": 20},
        {"domain_kind": "primary", "source_pin": "other_clock", period_field: 50 if period_field == "period_ns" else 20}]
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_domains": [
        *clocks[:clock_count], {"domain_kind": "generated", "source_pin": "derived_clock", "period_ns": 2}]}))
    if override is not None:
        path = docs / "L19_CONSTRAINTS_PDK.json"
        document = json.loads(path.read_text())
        document.setdefault("fields", {})["clock_target"] = {"period_ns": override}
        path.write_text(json.dumps(document))
    text = chip._sdc(project, config, ports)
    periods = [float(value) for value in re.findall(
        r"create_clock -name \S+ -period \[sta::time_sta_ui \[expr \{([\d.eE+-]+) \* 1e-9\}\]\]", text)]
    assert periods == ([override or 20] if clock_count == 1 else [20, 50])
    budget = ((override or 20) if clock_count == 1 else 50) * 0.2
    clock = f"core_clock_{clock_count - 1}" + (" -add_delay" if clock_count == 2 else "")
    assert f"set_input_delay [sta::time_sta_ui [expr {{{budget:g} * 1e-9}}]] -clock {clock}" in text
    assert f"set_output_delay [sta::time_sta_ui [expr {{{budget:g} * 1e-9}}]] -clock {clock}" in text


@pytest.mark.parametrize("core_overlap", [False, True])
def test_native_pad_extraction_keeps_full_core_geometry(inputs, tmp_path, core_overlap):
    import shutil
    import subprocess
    from librelane.common import Path as NativePath, Toolbox
    from librelane.flows import Flow
    from librelane.state import DesignFormat, State
    from librelane.steps import Step, StepError

    root = os.environ.get("PDK_ROOT")
    rc = Path(root or "/missing") / "sky130A/libs.tech/magic/sky130A.magicrc"
    if not shutil.which("magic") or not rc.is_file():
        pytest.skip("native Magic and installed PDK required")
    project, config, native, _, _ = inputs
    native["MAGICRC"] = str(rc)
    prepared = chip.prepare(project, config)
    layout = tmp_path / "layout"
    layout.mkdir()
    script = layout / "generate.tcl"
    core = "box 0 0 0 0\ngetcell bad_poly\ngetcell bad_res\n" if core_overlap else ""
    script.write_text('''drc off
crashbackups disable
locking disable
load bad_poly -silent
box 0 0 2um 2um
paint poly
load bad_res -silent
box 0 0 2um 2um
paint npolyres
load neutral_pad -silent
box 0 0 0 0
getcell bad_poly
getcell bad_res
load neutral_core -silent
box 0 0 2um 2um
paint metal1
''' + core + '''load neutral_chip -silent
box 0 0 0 0
getcell neutral_pad
box 10um 0 10um 0
getcell neutral_core
gds write fixture.gds
quit -noprompt
''')
    generated = subprocess.run(["magic", "-dnull", "-noconsole", "-rcfile", str(rc), str(script)],
                               cwd=layout, capture_output=True, text=True)
    assert generated.returncode == 0, generated.stdout + generated.stderr
    lef = _write(tmp_path / "pads.lef", '''VERSION 5.8 ;
MACRO neutral_pad
 CLASS PAD INOUT ;
 ORIGIN 0 0 ;
 SIZE 2 BY 2 ;
 PIN PAD
  DIRECTION INOUT ;
  USE SIGNAL ;
  PORT
   LAYER met1 ;
   RECT 0 0 1 1 ;
  END
 END PAD
END neutral_pad
END LIBRARY
''')
    definition = _write(tmp_path / "fixture.def", '''VERSION 5.8 ;
DESIGN neutral_chip ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 20000 20000 ) ;
END DESIGN
''')
    rtl = _write(tmp_path / "neutral_chip.v", "module neutral_chip(); endmodule\n")
    owner = Flow.factory.get("Classic")({"DESIGN_NAME": "neutral_chip", "PDK": "sky130A",
        "VERILOG_FILES": [str(rtl)], "CLOCK_PORT": None, "CLOCK_PERIOD": 10,
        "MAGIC_EXT_USE_GDS": prepared["MAGIC_EXT_USE_GDS"],
        "MAGICRC": prepared.get("MAGICRC", str(rc))}, design_dir=str(tmp_path), pdk_root=root)
    native_config = owner.config.copy(PAD_LEFS=[NativePath(str(lef))])
    state = State({DesignFormat.GDS: NativePath(str(layout / "fixture.gds")),
                   DesignFormat.DEF: NativePath(str(definition))})
    toolbox = Toolbox(str(tmp_path / "tools"))
    extracted = Step.factory.get("Magic.SpiceExtraction")(native_config, state_in=state).start(
        toolbox=toolbox, step_dir=str(tmp_path / "extract"))
    assert extracted.metrics["magic__illegal_overlap__count"] == int(core_overlap)
    spice = Path(extracted[DesignFormat.SPICE]).read_text()
    assert ".subckt neutral_pad PAD" in spice and "Xneutral_pad" in spice
    checker = Step.factory.get("Checker.IllegalOverlap")(native_config, state_in=extracted)
    if core_overlap:
        with pytest.raises(StepError):
            checker.start(toolbox=toolbox, step_dir=str(tmp_path / "check"))
    else:
        checker.start(toolbox=toolbox, step_dir=str(tmp_path / "check"))
        original = native_config.copy(MAGICRC=NativePath(str(rc)))
        full = Step.factory.get("Magic.DRC")(original, state_in=state).start(
            toolbox=toolbox, step_dir=str(tmp_path / "drc-original"))
        unchanged = Step.factory.get("Magic.DRC")(native_config, state_in=state).start(
            toolbox=toolbox, step_dir=str(tmp_path / "drc-prepared"))
        assert full.metrics["magic__drc_error__count"] > 0
        assert unchanged.metrics["magic__drc_error__count"] == full.metrics["magic__drc_error__count"]


@pytest.mark.parametrize("connected", [True, False])
def test_native_extraction_reads_ring_connector_conductivity(inputs, tmp_path, monkeypatch, connected):
    import re
    import shutil
    import subprocess
    from librelane.common import Path as NativePath, Toolbox
    from librelane.flows import Flow
    from librelane.state import DesignFormat, State
    from librelane.steps import Step

    root = os.environ.get("PDK_ROOT")
    rc = Path(root or "/missing") / "sky130A/libs.tech/magic/sky130A.magicrc"
    if not shutil.which("magic") or not rc.is_file():
        pytest.skip("native Magic and installed PDK required")
    project, config, native, _, _ = inputs
    lef = _write(tmp_path / "bridge.lef", """VERSION 5.8 ;
MACRO neutral_bridge
 CLASS PAD SPACER ;
 SIZE 3 BY 1 ;
 PIN L
  DIRECTION INOUT ;
  USE POWER ;
  PORT
   LAYER met1 ;
   RECT 0 0 0.5 1 ;
  END
 END L
 PIN R
  DIRECTION INOUT ;
  USE POWER ;
  PORT
   LAYER met1 ;
   RECT 2.5 0 3 1 ;
  END
 END R
END neutral_bridge
END LIBRARY
""")
    native["PAD_LEFS"].append(str(lef))
    native["MAGICRC"] = str(rc)
    original_ring = chip._ring

    def ring(*args):
        chosen, ordered, *rest = original_ring(*args)
        chosen["u_bridge"] = {"master": "neutral_bridge", "port": "neutral_bridge",
            "terminal": "", "direction": "inout", "is_ring_connector": True,
            "rail_bridges": [["L", "R"]], "supply_connections": {"L": "VDD", "R": "VDD"}}
        ordered["W"].append("u_bridge")
        return chosen, ordered, *rest

    monkeypatch.setattr(chip, "_ring", ring)
    prepared = chip.prepare(project, config)
    layout = tmp_path / "layout"
    layout.mkdir()
    wire = ("box 0 0 3um 1um\npaint metal1\n" if connected else
            "box 0 0 0.5um 1um\npaint metal1\nbox 2.5um 0 3um 1um\npaint metal1\n")
    script = _write(layout / "generate.tcl", "drc off\nload neutral_bridge -silent\n" + wire + """box 0 0 0.5um 1um
label L center metal1
port make 1
box 2.5um 0 3um 1um
label R center metal1
port make 2
load neutral_chip -silent
box 0 0 0 0
getcell neutral_bridge
gds write fixture.gds
quit -noprompt
""")
    run = subprocess.run(["magic", "-dnull", "-noconsole", "-rcfile", str(rc), str(script)],
                         cwd=layout, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    definition = _write(tmp_path / "fixture.def", "VERSION 5.8 ;\nDESIGN neutral_chip ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( 10000 10000 ) ;\nEND DESIGN\n")
    rtl = _write(tmp_path / "neutral_chip.v", "module neutral_chip; endmodule\n")
    owner = Flow.factory.get("Classic")({"DESIGN_NAME": "neutral_chip", "PDK": "sky130A",
        "VERILOG_FILES": [str(rtl)], "CLOCK_PORT": None, "CLOCK_PERIOD": 10,
        "MAGIC_EXT_USE_GDS": True, "MAGICRC": prepared["MAGICRC"]},
        design_dir=str(tmp_path), pdk_root=root)
    state = State({DesignFormat.GDS: NativePath(str(layout / "fixture.gds")),
                   DesignFormat.DEF: NativePath(str(definition))})
    extraction = tmp_path / "extract"
    Step.factory.get("Magic.SpiceExtraction")(
        owner.config.copy(PAD_LEFS=[NativePath(str(lef))]), state_in=state).start(
            toolbox=Toolbox(str(tmp_path / "tools")), step_dir=str(extraction))
    text = (extraction / "extraction/neutral_bridge.ext").read_text()
    equivalent = bool(re.search(r'^equiv "(?:R|L)" "(?:L|R)"$', text, re.M))
    assert equivalent is connected, text
    assert "\nabstract\n" not in text, text


def _gds(path, cells):
    """Write a minimal GDSII stream: {cell: [("box", layer, datatype, x0, y0, x1, y1) |
    ("sref", child)]} in nanometres."""
    import struct

    def real(value):
        if not value:
            return bytes(8)
        exponent = 64
        while value >= 1:
            value, exponent = value / 16, exponent + 1
        while value < 1 / 16:
            value, exponent = value * 16, exponent - 1
        return bytes([exponent]) + int(value * (1 << 56)).to_bytes(7, "big")

    def record(kind, payload=b""):
        return struct.pack(">HH", len(payload) + 4, kind) + payload

    def text(kind, value):
        data = value.encode() + (b"\0" if len(value) % 2 else b"")
        return record(kind, data)

    stamp = struct.pack(">12h", *([2026, 1, 1, 0, 0, 0] * 2))
    stream = record(0x0002, struct.pack(">h", 600)) + record(0x0102, stamp) + text(0x0206, "fixture")
    stream += record(0x0305, real(1e-3) + real(1e-9))
    for name, elements in cells.items():
        stream += record(0x0502, stamp) + text(0x0606, name)
        for element in elements:
            if element[0] == "box":
                _, layer, datatype, x0, y0, x1, y1 = element
                stream += record(0x0800) + record(0x0D02, struct.pack(">h", layer))
                stream += record(0x0E02, struct.pack(">h", datatype))
                stream += record(0x1003, struct.pack(">10i", x0, y0, x1, y0, x1, y1, x0, y1, x0, y0))
            else:
                stream += record(0x0A00) + text(0x1206, element[1])
                stream += record(0x1003, struct.pack(">2i", 0, 0))
            stream += record(0x1100)
        stream += record(0x0700)
    path.write_bytes(stream + record(0x0400))
    return path


def test_native_extraction_reads_sealed_stream_as_vendor_gds(inputs, tmp_path):
    import shutil
    import subprocess
    from librelane.common import Path as NativePath, Toolbox
    from librelane.flows import Flow
    from librelane.state import DesignFormat, State
    from librelane.steps import Step, StepError

    root = os.environ.get("PDK_ROOT")
    rc = Path(root or "/missing") / "sky130A/libs.tech/magic/sky130A.magicrc"
    if not shutil.which("magic") or not rc.is_file():
        pytest.skip("native Magic and installed PDK required")
    project, config, native, _, _ = inputs
    native["MAGICRC"] = str(rc)
    prepared = chip.prepare(project, config)
    # A PDK seal-ring cell: conductor beside foundry marker/mask layers (81/51
    # areaid.critCorner, 23/0 cfom.mask) that the user-facing Magic tech has no type for.
    layout = _gds(tmp_path / "sealed.gds", {
        "neutral_ring": [("box", 81, 51, 0, 0, 4000, 4000), ("box", 23, 0, 0, 0, 4000, 4000),
                         ("box", 68, 20, 0, 0, 4000, 500)],
        "neutral_chip": [("sref", "neutral_ring"), ("box", 68, 20, 6000, 0, 8000, 500)]})
    lef = _write(tmp_path / "pads.lef", "VERSION 5.8 ;\nMACRO neutral_pad\n CLASS PAD INOUT ;\n"
                 " SIZE 2 BY 2 ;\nEND neutral_pad\nEND LIBRARY\n")
    definition = _write(tmp_path / "fixture.def", "VERSION 5.8 ;\nDESIGN neutral_chip ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( 10000 10000 ) ;\nEND DESIGN\n")
    rtl = _write(tmp_path / "neutral_chip.v", "module neutral_chip; endmodule\n")
    owner = Flow.factory.get("Classic")({"DESIGN_NAME": "neutral_chip", "PDK": "sky130A",
        "VERILOG_FILES": [str(rtl)], "CLOCK_PORT": None, "CLOCK_PERIOD": 10,
        "MAGIC_EXT_USE_GDS": True, "MAGICRC": prepared["MAGICRC"]},
        design_dir=str(tmp_path), pdk_root=root)
    native_config = owner.config.copy(PAD_LEFS=[NativePath(str(lef))])
    state = State({DesignFormat.GDS: NativePath(str(layout)),
                   DesignFormat.DEF: NativePath(str(definition))})
    toolbox = Toolbox(str(tmp_path / "tools"))
    # The same stream through the PDK's ordinary rc is the native defect: Magic logs the
    # unknown-layer read errors and LibreLane's own capture fails the extraction.
    with pytest.raises(StepError, match="fatal errors"):
        Step.factory.get("Magic.SpiceExtraction")(native_config.copy(MAGICRC=NativePath(str(rc))),
            state_in=state).start(toolbox=toolbox, step_dir=str(tmp_path / "extract-ordinary"))
    extracted = Step.factory.get("Magic.SpiceExtraction")(native_config, state_in=state).start(
        toolbox=toolbox, step_dir=str(tmp_path / "extract"))
    assert extracted.metrics["magic__illegal_overlap__count"] == 0
    log = (tmp_path / "extract/magic-spiceextraction.log").read_text()
    assert "Error while reading cell" not in log, log
    # Vendor reading changes no extracted content: plain and vendor reads of the stream
    # give the same netlist, and only the plain read reports the unrepresented layers.
    netlists, views = {}, {}
    for mode in ("false", "true"):
        work = tmp_path / f"direct-{mode}"
        work.mkdir()
        script = _write(work / "extract.tcl", f"drc off\ngds readonly {mode}\n"
            f"gds read {{{layout}}}\nload neutral_chip -dereference\nextract do local\n"
            "extract no capacitance\nextract no coupling\nextract no resistance\n"
            "extract all\next2spice lvs\next2spice -o chip.spice neutral_chip.ext\nquit -noprompt\n")
        run = subprocess.run(["magic", "-dnull", "-noconsole", "-rcfile", str(rc), str(script)],
                             cwd=work, capture_output=True, text=True)
        output = run.stdout + run.stderr
        assert run.returncode == 0, output
        assert ("Unknown layer/datatype" in output) is (mode == "false"), output
        netlists[mode] = (work / "chip.spice").read_text()
        views[mode] = [line for line in (work / "neutral_ring.ext").read_text().splitlines()
                       if not line.startswith("timestamp")]
    assert netlists["true"] == netlists["false"]
    assert views["true"] == views["false"] and any(line.startswith("node ") for line in views["true"])
    # Only extraction changes its read; Magic.DRC already reads the stream as vendor GDS.
    text = Path(prepared["MAGICRC"]).read_text()
    block = text[text.index('"Magic.SpiceExtraction"'):]
    assert "gds readonly true" in block and "gds readonly" not in text[:text.index(block)]


@pytest.mark.parametrize("correct_connection", [True, False])
def test_native_lvs_uses_declared_passive_pad_cdl(inputs, tmp_path, correct_connection):
    import shutil
    from librelane.common import Path as NativePath, Toolbox
    from librelane.flows import Flow
    from librelane.state import DesignFormat, State
    from librelane.steps import Step

    root = os.environ.get("PDK_ROOT")
    if not shutil.which("netgen") or not root:
        pytest.skip("native Netgen and installed PDK required")
    project, config, native, _, _ = inputs
    cdl = _write(tmp_path / "pads.cdl", ".SUBCKT neutral_bridge L R\n"
                 "* Passive conductor has no active circuitry.\n.ENDS\n")
    native["PAD_CDLS"] = [str(cdl)]
    prepared = chip.prepare(project, config)
    netlist = _write(tmp_path / "powered.v", """module neutral_chip(input A, output Y, inout VPWR, VGND);
  sky130_fd_sc_hd__inv_1 u_core (.A(A), .Y(Y), .VPWR(VPWR), .VPB(VPWR), .VGND(VGND), .VNB(VGND));
  neutral_bridge u_bridge (.L(VPWR), .R(VPWR));
endmodule
""")
    output = "Y" if correct_connection else "A"
    extracted = _write(tmp_path / "layout.spice", ".subckt neutral_chip A Y VPWR VGND\n"
        f"Xcore A VGND VGND VPWR VPWR {output} sky130_fd_sc_hd__inv_1\n.ends\n")
    owner = Flow.factory.get("Classic")({"DESIGN_NAME": "neutral_chip", "PDK": "sky130A",
        "VERILOG_FILES": [str(netlist)], "CLOCK_PORT": None, "CLOCK_PERIOD": 10,
        "PAD_SPICE_MODELS": prepared.get("PAD_SPICE_MODELS")}, design_dir=str(tmp_path), pdk_root=root)
    state = State({DesignFormat.SPICE: NativePath(str(extracted)),
                   DesignFormat.POWERED_NETLIST: NativePath(str(netlist))})
    result = Step.factory.get("Netgen.LVS")(owner.config, state_in=state).start(
        toolbox=Toolbox(str(tmp_path / "tools")), step_dir=str(tmp_path / "lvs"))
    count = result.metrics["design__lvs_error__count"]
    assert (count == 0) is correct_connection, count


@pytest.mark.parametrize("step_id", ["Magic.SpiceExtraction", "Magic.DRC"])
def test_native_chip_extraction_keeps_internal_rails_out_of_top_ports(inputs, tmp_path, step_id):
    import re
    import shutil
    import subprocess

    root = os.environ.get("PDK_ROOT")
    rc = Path(root or "/missing") / "sky130A/libs.tech/magic/sky130A.magicrc"
    if not shutil.which("magic") or not rc.is_file():
        pytest.skip("native Magic and installed PDK required")
    project, config, native, _, _ = inputs
    native["MAGICRC"] = str(rc)
    prepared = chip.prepare(project, config)
    lef = _write(tmp_path / "load.lef", """VERSION 5.8 ;
MACRO neutral_cell
 CLASS CORE ;
 SIZE 5 BY 1 ;
 PIN PWR
  DIRECTION INOUT ;
  USE POWER ;
  PORT
   LAYER met1 ;
   RECT 0 0 1 1 ;
  END
 END PWR
 PIN A
  DIRECTION INPUT ;
  USE SIGNAL ;
  PORT
   LAYER met1 ;
   RECT 2 0 3 1 ;
  END
 END A
 PIN Y
  DIRECTION OUTPUT ;
  USE SIGNAL ;
  PORT
   LAYER met1 ;
   RECT 4 0 5 1 ;
  END
 END Y
END neutral_cell
END LIBRARY
""")
    environment = _write(tmp_path / "environment.tcl",
        "set ::env(STEP_ID) {" + step_id + "}\nset ::env(PAD_LEFS) {}\n")
    script = _write(tmp_path / "extract.tcl", "lef read {" + str(lef) + "}\n" + """drc off
load neutral_chip -silent
box 0 0 0 0
getcell neutral_cell
box 0 0 1um 1um
paint metal1
label CORE_POWER center metal1
box 2um 0 3um 1um
paint metal1
label A center metal1
port make 1
box 4um 0 5um 1um
paint metal1
label Y center metal1
port make 2
extract no capacitance
extract no coupling
extract no resistance
extract all
ext2spice lvs
ext2spice -o chip.spice neutral_chip.ext
quit -noprompt
""")
    run = subprocess.run(["magic", "-dnull", "-noconsole", "-rcfile", prepared["MAGICRC"], str(script)],
        cwd=tmp_path, env={**os.environ, "_TCL_ENV_IN": str(environment)}, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    spice = (tmp_path / "chip.spice").read_text()
    top = re.search(r'(?m)^\.subckt neutral_chip (.*(?:\n\+.*)*)', spice)
    assert top, spice
    ports = set(top[1].replace("\n+", " ").split())
    assert {"A", "Y"} <= ports, spice
    assert ("CORE_POWER" in ports) is (step_id != "Magic.SpiceExtraction"), spice
    assert any(line.startswith("X") and "CORE_POWER" in line for line in spice.splitlines()), spice


@pytest.mark.parametrize("declared_global", [False, True])
def test_native_default_slew_scope_keeps_core_faces_and_explicit_global_limits(tmp_path, declared_global):
    import shutil
    import subprocess

    sta = shutil.which("sta")
    if sta is None:
        pytest.skip("Native OpenSTA required for slew scope checks")
    header = '''delay_model : table_lookup; time_unit : "1ns";
      voltage_unit : "1V"; current_unit : "1mA";
      capacitive_load_unit (1,pf);
      nom_voltage : 1; nom_temperature : 25; nom_process : 1;
      default_fanout_load : 1;
      lu_table_template (edge) {
        variable_1 : input_net_transition; index_1 ("0.1, 2");
      }
    '''

    def buffer(name, source, sink, slew):
        return f'''cell ({name}) {{
          pin ({source}) {{ direction : input; capacitance : 0.15; max_transition : 25; }}
          pin ({sink}) {{ direction : output; function : "{source}"; max_transition : 25;
            timing () {{ related_pin : "{source}"; timing_sense : positive_unate;
              cell_rise (edge) {{ values ("0.1, 0.1"); }}
              cell_fall (edge) {{ values ("0.1, 0.1"); }}
              rise_transition (edge) {{ values ("{slew}, {slew}"); }}
              fall_transition (edge) {{ values ("{slew}, {slew}"); }}
            }}
          }}
        }}'''

    core = _write(tmp_path / "arbitrary-core-filename.lib",
                  "library (logic_corner) {" + header + buffer("buffer", "A", "Z", 1)
                  + buffer("repair_buffer", "A", "Z", 1) + "}")
    pad = _write(tmp_path / "unrelated-pad-filename.lib", "library (pad_corner) {" + header
                 + buffer("receiver", "PAD", "Y", 1) + buffer("driver", "A", "PAD", 1.2) + "}")
    netlist = _write(tmp_path / "chip.v", '''module chip(input bond_in, output bond_out);
      wire a, b;
      receiver pad_in(.PAD(bond_in), .Y(a));
      buffer core_buf(.A(a), .Z(b));
      wire extra_input, extra_output, extra_core;
      buffer extra_sink_input(.A(a), .Z(extra_input));
      buffer extra_sink_output(.A(b), .Z(extra_output));
      buffer extra_sink_core(.A(b), .Z(extra_core));
      driver pad_out(.A(b), .PAD(bond_out));
    endmodule''')
    config = {"PDK": "neutral", "CLOCK_PORT": ["bond_in"], "CLOCK_PERIOD": 24,
              "IO_DELAY_CONSTRAINT": 20, "MAX_TRANSITION_CONSTRAINT": .75,
              "MAX_FANOUT_CONSTRAINT": 1, "MAX_CAPACITANCE_CONSTRAINT": 0.2,
              "LIB": {"*": [str(core)]}}
    ports = [{"name": name, "direction": direction, "indexed": False}
             for name, direction in (("bond_in", "input"), ("bond_out", "output"))]
    sdc = _write(tmp_path / "constraints.sdc", chip._sdc(
        tmp_path, config, ports, declared={"MAX_TRANSITION_CONSTRAINT", "MAX_FANOUT_CONSTRAINT",
                                          "MAX_CAPACITANCE_CONSTRAINT"} if declared_global else set()))
    script = _write(tmp_path / "check.tcl", f'''read_liberty {{{core}}}
read_liberty {{{pad}}}
read_verilog {{{netlist}}}
link_design chip
read_sdc {{{sdc}}}
set_input_transition 0.1 [get_ports bond_in]
set_propagated_clock [all_clocks]
make_net repaired
make_instance inserted logic_corner/repair_buffer
disconnect_pin b pad_out/A
disconnect_pin b extra_sink_output/A
connect_pin b inserted/A
connect_pin repaired inserted/Z
connect_pin repaired pad_out/A
connect_pin repaired extra_sink_output/A
report_check_types -max_slew -max_fanout -max_capacitance -violators
exit
''')
    run = subprocess.run([sta, "-no_init", "-no_splash", "-exit", script],
                         capture_output=True, text=True, check=True)
    text = run.stdout + run.stderr
    assert "Error" not in text, text
    rows = [row.split() for row in text.splitlines() if "(VIOLATED)" in row]
    assert any(row[:2] == ["core_buf/Z", "0.75"] for row in rows), text
    assert any(row[:2] == ["pad_in/Y", "0.75"] for row in rows), text
    assert any(row[:2] == ["pad_out/PAD", "0.75"] for row in rows) == declared_global, text
    assert any(row[0] == "core_buf/Z" and float(row[1]) == 1 for row in rows), text
    assert any(row[0] == "pad_in/Y" and float(row[1]) == 1 for row in rows), text
    for limit in (0.75, 0.2, 1):
        assert any(row[0] == "inserted/Z" and float(row[1]) == limit for row in rows), text


def test_ring_discovers_connector_across_selected_model_files(tmp_path, monkeypatch):
    definitions = _write(tmp_path / 'definitions.v', '`define BRIDGE_PORTS VCCHIB,VCCD,VSWITCH,VDDIO\n')
    connector = _write(tmp_path / 'connector.v',
        'module lib__bridge(`BRIDGE_PORTS);\n'
        'inout VCCHIB,VCCD,VSWITCH,VDDIO;\n'
        'assign VCCHIB=VCCD; assign VSWITCH=VDDIO; endmodule\n')
    calls = []
    monkeypatch.setattr(chip, '_side_ports', lambda *_: ({s: [] for s in chip.SIDES}, {}, []))
    def resolve(*args, ring_implementation, **kwargs):
        calls.append(ring_implementation['connector_masters'])
        return [], {'ring_rails_without_bond': ['VCCHIB']}, None
    monkeypatch.setattr(chip.electrical, 'resolve_supply_pad_pair', resolve)
    monkeypatch.setattr(chip.electrical, 'connect_bonded_ring_rails', lambda *a, **k: None)
    library = {'classes': {'lib__bridge': 'PAD AREAIO'}, 'sizes': {},
               'roles': {}, 'prefix': 'lib__', 'sources': {}, 'terminals': {},
               'libs': [], 'root': str(tmp_path), 'pdk': 'test',
               'verilog': [definitions, connector], 'conflicts': {}, 'cells': {}}
    native = {'VDD_PIN': 'VPWR', 'GND_PIN': 'VGND', 'LIB': ['core.lib']}
    chip._ring(tmp_path, native, [], library)
    assert calls == [[], ['lib__bridge']]

@pytest.mark.parametrize("section,expect_sdc", [
    ("Integration > Synthesis Constraints (non-SDC)", False),
    ("Integration > Synthesis Constraints (非 SDC)", False),
    ("Integration > Constraints", True),
    ("Integration > not non-SDC", True),
    ("Integration > non-SDC > Design SDC", True),
    ("Integration > non-SDC > Limits", False),
])
def test_prepare_respects_source_fanout_scope(inputs, section, expect_sdc, monkeypatch):
    project, config, _, _, _ = inputs
    monkeypatch.setattr(chip, "_platform_fanout_default", lambda *_: None, raising=False)
    config["MAX_FANOUT_CONSTRAINT"] = 8
    l19 = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    l19.write_text(json.dumps({"constraints": {"io_delay": {"default_fraction_percent": 20}},
        "fields": {"constraint_declarations": [{
            "kind": "flow_setting", "token": "SYNTH_MAX_FANOUT", "value": "8",
            "scope": None, "section": section,
        }]}}))
    result = chip.prepare(project, config)
    sdc = Path(result["PNR_SDC_FILE"]).read_text()
    assert result["MAX_FANOUT_CONSTRAINT"] == 8
    assert ("set_max_fanout 8 [current_design]" in sdc) is expect_sdc
    if not expect_sdc:
        assert "set_max_fanout" not in sdc


def test_synthesis_only_fanout_retains_platform_limit(inputs, monkeypatch):
    project, config, _, _, _ = inputs
    monkeypatch.setattr(chip, "_platform_fanout_default", lambda *_: 10, raising=False)
    config["MAX_FANOUT_CONSTRAINT"] = 8
    l19 = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    doc = json.loads(l19.read_text())
    doc["fields"] = {"constraint_declarations": [{
        "kind": "flow_setting", "token": "SYNTH_MAX_FANOUT", "value": "8",
        "scope": None, "section": "Synthesis (non-SDC)",
    }]}
    l19.write_text(json.dumps(doc))
    result = chip.prepare(project, config)
    sdc = Path(result["PNR_SDC_FILE"]).read_text()
    assert result["MAX_FANOUT_CONSTRAINT"] == 8
    assert "set_max_fanout 10 $_chip_core_objects" in sdc
    assert "set_max_fanout 8 [current_design]" not in sdc


def test_native_platform_fanout_default_does_not_use_synthesis_override(tmp_path, native_inputs):
    native_inputs["MAX_FANOUT_CONSTRAINT"] = 8
    assert chip._platform_fanout_default(tmp_path, native_inputs) == 10
    assert native_inputs["MAX_FANOUT_CONSTRAINT"] == 8


def test_native_chip_fanout_scope_preserves_pdk_default(tmp_path, native_inputs):
    from flow_config import _chip_pdn

    Path(native_inputs["VERILOG_FILES"][0]).write_text(
        "module unit(input clk, output reg q); always @(posedge clk) q <= ~q; endmodule\n")
    native_inputs.update(MAX_FANOUT_CONSTRAINT=8, IO_DELAY_CONSTRAINT=20)
    l19 = tmp_path / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    _write(l19, json.dumps({"fields": {"constraint_declarations": [{
        "kind": "flow_setting", "token": "SYNTH_MAX_FANOUT", "value": 8,
        "scope": None, "section": "Synthesis (non-SDC)",
    }]}}))
    config = {**native_inputs, **_chip_pdn(tmp_path, native_inputs["PDK"])}
    result = chip.prepare(tmp_path, config)
    sdc = Path(result["PNR_SDC_FILE"]).read_text()
    assert result["MAX_FANOUT_CONSTRAINT"] == 8
    assert "set_max_fanout 10 $_chip_core_objects" in sdc
    assert "set_max_fanout 8 [current_design]" not in sdc


def test_explicit_global_fanout_survives_synthesis_only_declaration(inputs, monkeypatch):
    project, config, _, _, _ = inputs
    monkeypatch.setattr(chip, "_platform_fanout_default", lambda *_: None, raising=False)
    config["MAX_FANOUT_CONSTRAINT"] = 8
    l19 = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    doc = json.loads(l19.read_text())
    doc["fields"] = {"constraint_declarations": [
        {"kind": "flow_setting", "token": "SYNTH_MAX_FANOUT", "value": 8,
         "scope": None, "section": "Synthesis (non-SDC)"},
        {"kind": "flow_setting", "token": "MAX_FANOUT_CONSTRAINT", "value": 8,
         "scope": None, "section": "Design-wide"},
    ]}
    l19.write_text(json.dumps(doc))
    result = chip.prepare(project, config)
    assert "set_max_fanout 8 [current_design]" in Path(result["PNR_SDC_FILE"]).read_text()


def test_synthesis_only_setting_keeps_supplied_sdc_without_platform_reload(inputs, monkeypatch):
    project, config, _, _, _ = inputs
    def unexpected_reload(*_):
        raise AssertionError("supplied SDC does not need a platform fanout default")
    monkeypatch.setattr(chip, "_platform_fanout_default", unexpected_reload, raising=False)
    config["MAX_FANOUT_CONSTRAINT"] = 8
    original = _write(project / "input/explicit.sdc", "set_max_fanout 5 [current_design]\n")
    config["PNR_SDC_FILE"] = str(original)
    l19 = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    doc = json.loads(l19.read_text())
    doc["fields"] = {"constraint_declarations": [{
        "kind": "flow_setting", "token": "SYNTH_MAX_FANOUT", "value": 8,
        "scope": None, "section": "Synthesis (non-SDC)",
    }]}
    l19.write_text(json.dumps(doc))
    result = chip.prepare(project, config)
    assert "set_max_fanout 5 [current_design]" in Path(result["PNR_SDC_FILE"]).read_text()


@pytest.mark.parametrize("scoped_global", [True, False])
def test_fanout_scope_uses_the_effective_pdk_declaration(inputs, monkeypatch, scoped_global):
    project, config, _, _, _ = inputs
    monkeypatch.setattr(chip, "_platform_fanout_default", lambda *_: None, raising=False)
    config["MAX_FANOUT_CONSTRAINT"] = 8
    l19 = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    doc = json.loads(l19.read_text())
    doc["fields"] = {"constraint_declarations": [
        {"kind": "flow_setting", "token": "SYNTH_MAX_FANOUT", "value": 8,
         "scope": None if scoped_global else "fixture*", "section": "Synthesis (non-SDC)"},
        {"kind": "flow_setting", "token": "MAX_FANOUT_CONSTRAINT", "value": 8,
         "scope": "fixture*" if scoped_global else None, "section": "Design-wide"},
    ]}
    l19.write_text(json.dumps(doc))
    sdc = Path(chip.prepare(project, config)["PNR_SDC_FILE"]).read_text()
    assert ("set_max_fanout 8 [current_design]" in sdc) is scoped_global


def test_unparseable_pdk_fanout_does_not_override_global_declaration(inputs, monkeypatch):
    project, config, _, _, _ = inputs
    monkeypatch.setattr(chip, "_platform_fanout_default", lambda *_: None, raising=False)
    config["MAX_FANOUT_CONSTRAINT"] = 8
    l19 = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    doc = json.loads(l19.read_text())
    doc["fields"] = {"constraint_declarations": [
        {"kind": "flow_setting", "token": "MAX_FANOUT_CONSTRAINT", "value": 8,
         "scope": None, "section": "Design-wide"},
        {"kind": "flow_setting", "token": "SYNTH_MAX_FANOUT", "value": "unknown",
         "scope": "fixture*", "section": "Synthesis (non-SDC)"},
    ]}
    l19.write_text(json.dumps(doc))
    sdc = Path(chip.prepare(project, config)["PNR_SDC_FILE"]).read_text()
    assert "set_max_fanout 8 [current_design]" in sdc


def test_chip_magic_rc_sources_installed_io_recipe_after_pdk_rc(inputs, tmp_path):
    project, config, native, _, _ = inputs
    rc = _write(tmp_path / "PDK directory/sky130A.magicrc", "# native startup\n")
    native["MAGICRC"] = str(rc)
    prepared = chip.prepare(project, config)
    without_recipe = Path(prepared["MAGICRC"]).read_text()
    native_source = "source " + chip._tcl_word(str(rc)) + "\n"
    assert native_source in without_recipe
    assert "gds_import_io.tcl" not in without_recipe

    recipe = _write(rc.parent / "gds_import_io.tcl", "# installed PDK recipe\n")
    prepared = chip.prepare(project, config)
    with_recipe = Path(prepared["MAGICRC"]).read_text()
    assert with_recipe == without_recipe.replace(
        native_source, native_source + "source " + chip._tcl_word(str(recipe)) + "\n", 1)


def test_chip_magic_rc_reads_pad_gds_in_definition_order(inputs, tmp_path):
    project, config, native, _, _ = inputs
    native["MAGICRC"] = str(_write(tmp_path / "pdk/sky130A.magicrc", "# native startup\n"))
    text = Path(chip.prepare(project, config)["MAGICRC"]).read_text()
    # Applies to every Magic step (stream-out reads PAD_GDS), not only extraction.
    assert "gds ordering true" in text.split("if {[info exists ::env(STEP_ID)]")[0]


@pytest.mark.parametrize("enable_pin", ["OE", "DISABLE"])
def test_native_ring_keeps_functional_enable_binding(receiver_ring, monkeypatch, enable_pin):
    project, native, _, library = receiver_ring
    master = "neutral__receiver"
    library["classes"][master] = "PAD INOUT"
    ports = [{"name": p, "direction": "output", "width": 1, "indexed": False}
             for p in ("data", "release")]
    monkeypatch.setattr(chip, "_side_ports", lambda *args: (
        {"N": ["data", "release"], "E": [], "S": [], "W": []}, None, []))
    _write(project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json", json.dumps({
        "pad_instances": [{"name": "q_pad", "master": master, "terminal": "BOND",
                           "output_enable_sense": "enable-high",
                           "connections": {"BOND": "data", "DRIVER": "data",
                                           enable_pin: "release"}}]}))
    if enable_pin != "OE":
        with pytest.raises(ValueError, match="compatible Liberty enable"):
            chip._ring(project, native, ports, library)
        return
    chosen, ordered, supplies, *_ = chip._ring(project, native, ports, library)
    data = next(p for p in chosen.values() if p["port"] == "data")
    assert data["enable_connections"] == {"OE": ("release", True)}
    assert "OE" not in data["ties"]
    assert data["core_pin"] == "DRIVER"
    native.update(SYNTH_TIEHI_CELL="HIGH/Y", SYNTH_TIELO_CELL="LOW/Y")
    library["pg_pins"] = {}
    wrapper = chip._wrapper("core", "top", ports, chosen, ordered, supplies, native, library)
    assert ".OE(~_core_port_1)" in wrapper


def test_core_ring_connects_only_the_supply_pads_core_side_pin_layers():
    library = {"sizes": {"vssd_pad": (75.0, 197.965), "gpio": (80.0, 197.965)},
               "pin_ports": {"vssd_pad": {"VSSD": [("met3", (0.5, -0.035, 24.5, 39.565)),
                                                   ("met4", (0.0, 39.55, 1.27, 44.2))],
                                          "VCCD": [("met4", (0.0, 6.85, 1.27, 11.5))],
                                          "VCCHIB": [("met4", (0.0, 0.0, 75.0, 5.45))]},
                             "gpio": {"VCCD": [("met4", (0.0, 6.85, 1.27, 11.5))]}}}
    chosen = {"u_pad_supply_1": {"master": "vssd_pad", "is_supply_pad": True,
                                 "supply_connections": {"VSSD": "VGND", "VCCD": "VPWR", "VCCHIB": "VPWR"}},
              "u_pad_signal_0": {"master": "gpio", "power_connections": {"VCCD": "VPWR"}}}
    assert chip._core_side_supply_pin_layers(chosen, library, "VPWR", "VGND") == ["met3"]


@pytest.mark.parametrize("knows,layers,expected", [
    (False, ["met3"], None),          # the running LibreLane does not declare the variable: exactly main
    (True, [], None),                 # no core-side supply pin layer found: exactly main
    (True, ["met3"], ["met3"])])      # both: the core ring connects to those layers only
def test_core_ring_pad_layer_setting_is_absent_unless_known_and_found(inputs, monkeypatch, knows, layers, expected):
    import flow_pdn_current
    project, config, native, _, _ = inputs
    native.update(PDN_CORE_RING=True, PDN_CORE_RING_CONNECT_TO_PADS=True,
                  PDN_CORE_RING_VOFFSET=1, PDN_CORE_RING_HOFFSET=1,
                  PDN_CORE_RING_VWIDTH=1, PDN_CORE_RING_HWIDTH=1,
                  PDN_CORE_RING_VSPACING=1, PDN_CORE_RING_HSPACING=1,
                  PDN_VERTICAL_LAYER="met4", PDN_HORIZONTAL_LAYER="met5")
    monkeypatch.chdir(project)
    Path("retained.tcl").write_text("# retained PDN script\n")
    monkeypatch.setattr(flow_pdn_current, "current_settings", lambda *args: {})
    monkeypatch.setattr(chip, "_librelane_knows", lambda name: knows)
    monkeypatch.setattr(chip, "_core_side_supply_pin_layers", lambda *args: list(layers))
    result = chip.prepare(project, config)
    assert result.get("PDN_CORE_RING_CONNECT_TO_PAD_LAYERS") == expected
    assert ("PDN_CORE_RING_CONNECT_TO_PAD_LAYERS" in result) is (expected is not None)


def test_supply_pads_are_spread_over_the_narrowest_sides_between_signal_pads():
    width = {**{f"s{i}": 80 for i in range(50)}, "p0": 75, "p1": 75, "p2": 75, "p3": 75, "c0": 20, "c1": 20}.get
    ordered = {"N": [f"s{i}" for i in range(16)], "E": ["s16", "s17", "s18"],
               "S": [f"s{i}" for i in range(19, 41)], "W": ["s41", "s42", "s43"]}
    chip._spread_supply_pads(ordered, [["p0", "p1"], ["p2", "p3"], ["c0"], ["c1"]], width)
    assert ordered["E"] == ["s16", "p0", "p1", "s17", "c0", "s18"]
    assert ordered["W"] == ["s41", "p2", "p3", "s42", "c1", "s43"]
    assert len(ordered["N"]) == 16 and len(ordered["S"]) == 22
    # signal order on every side is kept; a pair stays adjacent
    assert [pad for pad in ordered["E"] if pad.startswith("s")] == ["s16", "s17", "s18"]


def test_supply_pads_fill_an_empty_side_in_group_order():
    ordered = {"N": ["a", "b"], "E": [], "S": ["c", "d"], "W": ["e", "f"]}
    chip._spread_supply_pads(ordered, [["p", "g"]], lambda pad: 50)
    assert ordered["E"] == ["p", "g"]


def test_declared_core_pads_share_grid_rails_and_have_separate_bonds(tmp_path):
    pair = [{"port": bond, "terminal": bond, "grid_net": rail,
             "supply_connections": {bond: bond, pin: rail}}
            for bond, pin, rail in (("VCCD_PAD", "VCCD", "VPWR"),
                                    ("VSSD_PAD", "VSSD", "VGND"))]
    assert chip._core_supply_pairs(tmp_path, pair, set()) == ((), [pair])
    answers = tmp_path / "input/step_0_5ic_answers.json"
    answers.parent.mkdir()
    answers.write_text(json.dumps({"core_supply_pad_sides": ["N", "E", "S", "W"]}))
    sides, pairs = chip._core_supply_pairs(tmp_path, pair, {pad["port"] for pad in pair})
    groups = [[pad["port"] for pad in group] for group in pairs]
    assert groups == [["VCCD_PAD", "VSSD_PAD"],
                      *[[f"VCCD_PAD_{side}", f"VSSD_PAD_{side}"] for side in ("E", "S", "W")]]
    for group in pairs:
        for pad, original in zip(group, pair):
            assert pad["grid_net"] == original["grid_net"]
            assert pad["supply_connections"] == {
                **original["supply_connections"], pad["terminal"]: pad["port"]}
    ordered = {side: [f"signal_{side}"] for side in sides}
    chip._spread_supply_pads(ordered, groups, lambda _: 1, core_sides=sides)
    for side, group in zip(sides, groups):
        assert ordered[side] == [*group, f"signal_{side}"]
    with pytest.raises(ValueError, match="already in use"):
        chip._core_supply_pairs(tmp_path, pair, {"VCCD_PAD_E"})

    answers.write_text(json.dumps({"core_supply_pad_sides": ["N", "E", "N", "E", "N"]}))
    sides, pairs = chip._core_supply_pairs(tmp_path, pair, {pad["port"] for pad in pair})
    groups = [[pad["port"] for pad in group] for group in pairs]
    assert groups == [["VCCD_PAD", "VSSD_PAD"],
                      *[[f"VCCD_PAD_{suffix}", f"VSSD_PAD_{suffix}"]
                        for suffix in ("E", "N2", "E2", "N3")]]
    ordered = {side: [f"{side}{i}" for i in range(5)] for side in ("N", "E")}
    chip._spread_supply_pads(ordered, groups, lambda _: 1, core_sides=sides)
    assert ordered["N"] == ["N0", *groups[0], "N1", *groups[2], "N2",
                            "N3", *groups[4], "N4"]
    assert ordered["E"] == ["E0", "E1", *groups[1], "E2", *groups[3], "E3", "E4"]


def test_declared_core_pairs_each_feed_a_bridged_core_rail():
    pairs = [[{"port": "VCCD_PAD"}, {"port": "VSSD_PAD"}],
             [{"port": "VCCD_PAD_E"}, {"port": "VSSD_PAD_E"}]]
    core = {"supply_connections": {"VCCD": "VPWR", "VCCHIB": "VPWR",
                                   "VDDIO": "VDDIO", "VSWITCH": "VDDIO"}}
    auxiliary = {"supply_connections": {"VDDA": "VDDIO", "VDDIO": "VDDIO"}}
    groups, remaining = chip._core_supply_groups(pairs, [auxiliary, core], "VPWR")
    assert groups == [[core, *pair] for pair in pairs]
    assert remaining == [auxiliary]


# Recorded main pad orders (preparation config of the main IC whole runs: spm-ic-whole-v14663-i057-cla,
# pwm4-ic-whole-v14661-i053-cla, subservient-ic-whole-v14650-i053-cla), as signals per side, supply groups and widths.
def _ring_case(signals, supplies, widths):
    ordered = {side: [f"s{n}" for n in names] for side, names in signals.items()}
    width = {**{pad: widths["signal"] for pads in ordered.values() for pad in pads}, **widths["supply"]}.get
    return ordered, supplies, width


RING_CASES = {
    "spm": ({"N": range(0, 32), "E": [32], "S": [33], "W": [34, 35]}, [["sup0", "sup1"]],
            {"signal": 75, "supply": {"sup0": 75, "sup1": 75}},
            {"E": ["s32", "sup0", "sup1"]}),
    "pwm4": ({"N": [0, 1, 2], "E": [3, 4, 5], "S": [6, 7], "W": [8, 9]}, [["sup0", "sup1"]],
             {"signal": 75, "supply": {"sup0": 75, "sup1": 75}},
             {"S": ["s6", "s7", "sup0", "sup1"]}),
    "subservient": ({"N": range(0, 16), "E": [16, 17], "S": range(18, 40), "W": [40]},
                    [["sup0", "sup1"], ["sup2", "sup3"], ["sup4"], ["sup5"]],
                    {"signal": 80, "supply": {"sup0": 75, "sup1": 75, "sup2": 75, "sup3": 75, "sup4": 20, "sup5": 20}},
                    {"W": ["s40", "sup0", "sup1", "sup2", "sup3", "sup4", "sup5"]}),
}


@pytest.mark.parametrize("chip_name", sorted(RING_CASES))
def test_without_the_pad_layer_setting_the_supply_order_is_mains(chip_name):
    signals, supplies, widths, recorded = RING_CASES[chip_name]
    ordered, groups, width = _ring_case(signals, supplies, widths)
    before = {side: list(pads) for side, pads in ordered.items()}
    chip._place_supply_pads(ordered, groups, width, spread=False)
    for side, pads in ordered.items():
        assert pads == recorded.get(side, before[side])


def test_with_the_pad_layer_setting_the_supplies_are_spread():
    signals, supplies, widths, _ = RING_CASES["pwm4"]
    ordered, groups, width = _ring_case(signals, supplies, widths)
    chip._place_supply_pads(ordered, groups, width, spread=True)
    assert ordered["S"] == ["s6", "sup0", "sup1", "s7"]


def test_declared_output_reset_keeps_receiver_and_other_outputs_tied(tmp_path, monkeypatch):
    from _submission_template import DESIGN_ANSWERS_REL

    master = "sky130_ef_io__gpiov2_pad"
    ports = [{"name": name, "direction": direction, "width": 1, "indexed": False}
             for name, direction in (("tick", "input"), ("run_n", "input"), ("flag", "output"))]
    ports.append({"name": "data", "direction": "output", "width": 2, "indexed": True,
                  "msb": 1, "lsb": 0})
    chosen = {}
    for p in ports:
        for bit in chip._bits(p):
            chosen[f"u{len(chosen)}"] = {
                "master": master, "port": bit, "direction": p["direction"], "terminal": "PAD",
                "core_pin": "IN" if p["direction"] == "input" else "OUT",
                "ties": {"ENABLE_H": 1, "ENABLE_VDDIO": 1, "HLD_H_N": 1, "INP_DIS": 0},
                "tie_reasons": {"ENABLE_H": "profile", "ENABLE_VDDIO": "profile"},
                "local_tie_sources": {"ENABLE_H": "TIE_HI_ESD", "HLD_H_N": "TIE_HI_ESD"}}
    chosen["u1"]["ties"].update({"DM[2]": 0, "DM[1]": 0, "DM[0]": 1})
    monkeypatch.setattr(chip.electrical, "io_bus_ports", lambda *a, **kw: {master: {"DM": (2, 0)}})
    cells = {master: {"PAD": {"direction": "inout"}, "IN_H": {"direction": "output"}}}
    sides = {"N": list(chosen)}
    library = {"cells": cells, "pg_pins": {}, "verilog": []}
    native = {"SYNTH_TIEHI_CELL": "high/Y", "SYNTH_TIELO_CELL": "low/Y",
              "SYNTH_BUFFER_CELL": "core_buf/A/X"}
    chip._bind_output_reset(tmp_path, ports, chosen, cells, {})
    assert all(p["ties"]["ENABLE_H"] == 1 for p in chosen.values())
    before = json.loads(json.dumps(chosen))
    path = tmp_path / DESIGN_ANSWERS_REL
    spec = {"reset_n": "run_n", "outputs": ["data"]}
    for invalid in ({"clock": "tick"}, {"buffer_stages": 0}, {"buffer_stages": True},
                    {"buffer_stages": 1, "outputs": []}, {"buffer_stages": 1, "outputs": ["data[1]"]}):
        _write(path, json.dumps({"gpiov2_output_reset": {**spec, **invalid}}))
        with pytest.raises(ValueError, match="gpiov2_output_reset"):
            chip._bind_output_reset(tmp_path, ports, chosen, cells, {})
    _write(path, json.dumps({"gpiov2_output_reset": {**spec, "buffer_stages": 2}}))
    for port in ("data[0]", "data"):
        for pin in ("ENABLE_H", "ENABLE_VDDIO"):
            with pytest.raises(ValueError, match="conflicts"):
                chip._bind_output_reset(tmp_path, ports, json.loads(json.dumps(chosen)), cells,
                                        {port: {pin: 1}})
    for pin in ("INP_DIS", "ENABLE_H", "ENABLE_VDDIO", "HLD_H_N", "DM[0]"):
        disabled = json.loads(json.dumps(chosen))
        disabled["u1"]["ties"][pin] = int(pin == "INP_DIS")
        with pytest.raises(ValueError, match="enabled gpiov2 reset receiver"):
            chip._bind_output_reset(tmp_path, ports, disabled, cells, {})
    # Liberty fixes INP_DIS to zero for IN even if the design disabled it.
    with pytest.raises(ValueError, match="enabled gpiov2 reset receiver"):
        chip._bind_output_reset(tmp_path, ports, chosen, cells, {"run_n": {"INP_DIS": 1}})
    chip._bind_output_reset(tmp_path, ports, chosen, cells, {})
    with pytest.raises(ValueError, match="Output reset wiring changed"):
        chip.keep_built_ring({"ports": ports, "pads": before, "pad_sides": sides},
                             ports, chosen, sides, [], library)
    changed = json.loads(json.dumps(chosen))
    changed["u1"]["output_reset_stages"] += 1
    with pytest.raises(ValueError, match="Output reset wiring changed"):
        chip.keep_built_ring({"ports": ports, "pads": changed, "pad_sides": sides},
                             ports, chosen, sides, [], library)
    wrapper = chip._wrapper("unit", "top", ports, chosen, sides, [], native, library)
    assert "always" not in wrapper
    assert wrapper.count("core_buf ") == 2
    assert "core_buf u_pad_reset_buf_0 (.A(_core_port_1), .X(_pad_reset_n_lv_0));" in wrapper
    assert "core_buf u_pad_reset_buf_1 (.A(_pad_reset_n_lv_0), .X(_pad_reset_n_lv));" in wrapper
    assert wrapper.count(".IN_H(_pad_reset_n_h)") == 1
    assert wrapper.count(".ENABLE_H(_pad_reset_n_h)") == 2
    assert wrapper.count(".ENABLE_VDDIO(_pad_reset_n_lv)") == 2
    assert wrapper.count(".HLD_H_N(") == 5
    assert all(chosen[name]["ties"]["ENABLE_H"] == 1 for name in ("u0", "u1", "u2"))
