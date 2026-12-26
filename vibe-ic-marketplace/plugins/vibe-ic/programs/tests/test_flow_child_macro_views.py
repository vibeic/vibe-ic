"""Declared children must run before the wrapper can consume native views."""
import json
import shutil
from pathlib import Path
import subprocess

import pytest

import flow_engine as engine
import flow_native_adapters as adapters


def run_power_input(path, corner):
    from librelane.common import TclUtils

    tclsh = shutil.which("tclsh")
    openroad = shutil.which("openroad")
    if not (tclsh or openroad):
        pytest.fail("tclsh or OpenROAD is required to check emitted power inputs")
    command = [tclsh] if tclsh else [openroad, "-no_init", "-no_splash", "-exit"]
    driver = path.with_name("exercise_power_input.tcl")
    driver.write_text("namespace eval lln {proc get_corner_names {} {return "
        + TclUtils.escape(corner) + "}}\n"
        + 'proc set_pdnsim_inst_power {args} {puts [list POWER {*}$args]}\n'
        + "if {[catch {source " + TclUtils.escape(str(path)) + "} reason]} {\n"
        + "  puts stderr $reason\n  exit 1\n}\nexit 0\n")
    return subprocess.run([*command, str(driver)], capture_output=True, text=True)

@pytest.fixture(autouse=True)
def isolate_child_scheduling_from_view_reader(monkeypatch):
    # These scheduling tests emit synthetic view contents. The native reader
    # has separate real-tool controls in test_macro_native_view_reads.py.
    import flow_macro_views
    monkeypatch.setattr(flow_macro_views, 'read_native_views',
        lambda project, directory, commands, result, packages=None, *, config=None: result,
        raising=False)


def project(root, child_config=True, hardening=True):
    docs = root / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "neutral_wrapper",
        "hard_macros": [{"name": "compute_tile", "hardening_required": hardening}]}))
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"pdk_target": "sky130A"}))
    source = root / "input/design_src"
    source.mkdir(parents=True)
    (source / "tile.v").write_text("module compute_tile(input a, output z); assign z=a; endmodule\n")
    (source / "wrapper.v").write_text("module neutral_wrapper(input a, output z); "
        "compute_tile u_tile(.a(a), .z(z)); endmodule\n")
    definitions = {k: [str(source / f"views/tile.{ext}")] for k, ext in
                   [("gds", "gds"), ("lef", "lef"), ("nl", "v")]}
    definitions.update(lib={"*": [str(source / "views/tile.lib")]},
                       spef={"min_*": [str(source / "views/tile.min.spef")]},
                       instances={"u_tile": {"location": [48, 24], "orientation": "N"}})
    (source / "wrapper.json").write_text(json.dumps({"DESIGN_NAME": "neutral_wrapper",
        "VERILOG_FILES": [str(source / "wrapper.v")],
        "MACROS": {"compute_tile": definitions}}))
    if child_config:
        (source / "child.json").write_text(json.dumps({"DESIGN_NAME": "compute_tile",
            "VERILOG_FILES": [str(source / "tile.v")], "DEFAULT_CORNER": "nom_neutral"}))
    return source


@pytest.mark.parametrize("failure,preexisting", [
    (False, "none"), (False, "report"), (False, "overrides"), (False, "native-sizing"),
    (False, "root-hook"),
    (True, "overrides"), ("crash", "none"), ("metric", "none"),
])
def test_child_native_production_and_failure_reach_macro_step(tmp_path, monkeypatch, failure, preexisting):
    source = project(tmp_path)
    calls = []
    original_input = {p.relative_to(tmp_path / "input"): p.read_bytes()
                      for p in (tmp_path / "input").rglob("*") if p.is_file()}
    if preexisting == "report":
        stale = tmp_path / "work/flow/children/compute_tile/reports/flow_engine.json"
        stale.parent.mkdir(parents=True)
        stale.write_text(json.dumps({"fail": 0, "steps": []}))
    if preexisting == "overrides":
        old = tmp_path / "work/flow/children/compute_tile/old"
        old.mkdir(parents=True)
        views = {}
        for kind, extension in [("gds", "gds"), ("lef", "lef"), ("nl", "v"), ("lib", "lib"), ("spef", "spef")]:
            path = old / ("tile." + extension)
            path.write_text("old native output\n")
            views[kind] = {"*": [str(path)]} if kind in {"lib", "spef"} else [str(path)]
        (tmp_path / "work/flow/native_overrides.json").write_text(json.dumps({"MACROS": {"compute_tile": views}}))

    if preexisting == "native-sizing":
        options = {"VIBEIC_PRR_LIMIT_SIZING_AREA": 1, "VIBEIC_PRR_LIMIT_SIZING_LEAKAGE": 1,
                   "VIBEIC_PRR_MAX_UTIL_PCT": 90, "VIBEIC_PRR_RECOVER_POWER_PCT": 50}
        for path in (tmp_path / "work/flow/native_overrides.json",
                     tmp_path / "work/flow/children/compute_tile/work/flow/native_overrides.json"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(options))

    if preexisting == "root-hook":
        hook = tmp_path / "root-only hook.tcl"
        hook.write_text("puts ROOT_AUTHORED\n")
        overrides = tmp_path / "work/flow/native_overrides.json"
        overrides.parent.mkdir(parents=True, exist_ok=True)
        overrides.write_text(json.dumps({"OPENROAD_POST_READ_TCL_FILE": str(hook)}))

    native_run = adapters.Commands.run

    def public_run(commands, argv, **kwargs):
        if argv[0] == "yosys":
            return native_run(commands, argv, **kwargs)
        calls.append(list(map(str, argv)))
        child = Path(argv[2])
        assert (child / "input/rtl/tile.v").read_bytes() == (source / "tile.v").read_bytes()
        if failure == "crash":
            return subprocess.CompletedProcess(argv, 9, "", "public child startup failure")
        report = child / "reports/flow_engine.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"fail": int(bool(failure)), "steps": [{"name": "synthesis",
            "status": "FAIL" if failure else "PASS", "tool_exit_code": 7 if failure is True else 0,
            "detail": "native synthesis failure" if failure else "native outputs",
            "native_steps": [{"name": "Native", "ran": True, "exit_code": 0, "status": "PASS"}]}]}))
        if not failure:
            final = child / "phase3/stage4/hardmacro"
            final.mkdir(parents=True)
            state = {}
            for key, ext in [("gds", "gds"), ("lef", "lef"), ("nl", "v")]:
                path = final / f"tile.{ext}"
                path.write_text(f"native {key}\n" + (source / "tile.v").read_text())
                state[key] = str(path)
            for key, corners, ext in [("lib", ["nom_neutral", "min_neutral"], "lib"),
                                      ("spef", ["min"], "spef")]:
                state[key] = {}
                for corner in corners:
                    path = final / f"tile.{corner}.{ext}"; path.write_text(f"native {key} {corner}\n")
                    state[key][corner] = str(path)
            state["metrics"] = {"power__total__corner:nom_neutral": 0.0027 * len(calls),
                                "power__total__corner:min_neutral": 0.0031 * len(calls)}
            native_step = child / "steps/synthesis"
            native_step.mkdir(parents=True)
            (native_step / "state_out.json").write_text(json.dumps(state))
        return subprocess.CompletedProcess(argv, 1 if failure else 0, "", "")

    monkeypatch.setattr(adapters.Commands, "run", public_run)
    table = engine.read_json(engine.TABLE)
    report = engine.run(tmp_path, table=table,
        route={"delivery_target": "ip_hardmacro", "entry_step": "D1", "verify_through": "37.5ip"},
        from_name="macro_logical_and_timing_views", to_name="macro_logical_and_timing_views")
    row = report["steps"][0]
    # A child that crashed before its first report measured nothing.
    expected = {False: "PASS", "crash": "NOT_MEASURED"}.get(failure, "FAIL")
    assert row["status"] == expected, row.get("detail")
    assert len(calls) == 1 and "--route" in calls[0] and "ip" in calls[0]
    assert "37.5ip" in calls[0] and "compute_tile" in calls[0]
    assert {p.relative_to(tmp_path / "input"): p.read_bytes()
            for p in (tmp_path / "input").rglob("*") if p.is_file()} == original_input
    assert not (source / "views").exists()
    if failure:
        assert ("public entry exited 9" if failure == "crash" else "native synthesis failure") in row["detail"]
        assert not (source / "views/tile.gds").exists()
        assert "MACROS" not in engine.read_json(tmp_path / "work/flow/native_overrides.json")
    else:
        config = engine.read_json(tmp_path / "work/flow/native_overrides.json")
        if preexisting == "native-sizing":
            assert {key: config[key] for key in options} == options
        macro = config["MACROS"]["compute_tile"]
        power_input = Path(config["OPENROAD_POST_READ_TCL_FILE"])
        applied = run_power_input(power_input, "nom_neutral")
        assert applied.returncode == 0, applied.stderr
        assert applied.stdout.splitlines() == ["POWER -corner nom_neutral -inst u_tile -power 0.0027", *(["ROOT_AUTHORED"] if preexisting == "root-hook" else [])]
        if preexisting == "root-hook":
            power_input.unlink()
            power_input.with_suffix(".json").unlink(missing_ok=True)
        old_gds = Path(macro["gds"][0])
        assert old_gds.is_file() and not old_gds.is_symlink()
        assert old_gds.is_relative_to(tmp_path / "work/flow/children/compute_tile")
        assert set(macro["lib"]) == {"nom_neutral", "min_neutral"}
        assert macro["instances"]["u_tile"] == {"location": [48, 24], "orientation": "N"}
        assert Path(macro["lib"]["min_neutral"][0]).read_text() == "native lib min_neutral\n"
        (source / "tile.v").write_text("module compute_tile(input a, output z); assign z=~a; endmodule\n")
        changed_input = {p.relative_to(tmp_path / "input"): p.read_bytes()
                         for p in (tmp_path / "input").rglob("*") if p.is_file()}
        fresh = adapters.execute(tmp_path, tmp_path / "recheck", {"adapter": "macro_views"},
                                 {"delivery_target": "ip_hardmacro"})
        assert engine.evaluate(engine.ToolResult(**fresh), []) == "PASS"
        assert len(calls) == 2 and calls[0][2] != calls[1][2]
        updated = engine.read_json(tmp_path / "work/flow/native_overrides.json")["MACROS"]["compute_tile"]
        assert set(updated["lib"]) == {"nom_neutral", "min_neutral"}
        assert Path(updated["gds"][0]) != old_gds
        assert Path(updated["gds"][0]).read_bytes() != old_gds.read_bytes()
        config = engine.read_json(tmp_path / "work/flow/native_overrides.json")
        applied = run_power_input(Path(config["OPENROAD_POST_READ_TCL_FILE"]), "nom_neutral")
        assert applied.returncode == 0, applied.stderr
        assert applied.stdout.splitlines() == ["POWER -corner nom_neutral -inst u_tile -power 0.0054", *(["ROOT_AUTHORED"] if preexisting == "root-hook" else [])]
        assert {p.relative_to(tmp_path / "input"): p.read_bytes()
                for p in (tmp_path / "input").rglob("*") if p.is_file()} == changed_input


@pytest.mark.parametrize("code", [1, 9, -9, 0, 2])
@pytest.mark.parametrize("rows", ["measured", "simulation-deferred"])
def test_child_that_stops_without_a_failing_row_is_not_measured(tmp_path, monkeypatch, code, rows):
    """Every row the child wrote passed, but its entry stopped before the final views."""
    project(tmp_path)
    native_run = adapters.Commands.run
    calls = []

    def public_run(commands, argv, **kwargs):
        if argv[0] == "yosys":
            return native_run(commands, argv, **kwargs)
        calls.append(argv)
        child = Path(argv[2])
        steps = [{"name": "synthesis", "status": "PASS", "tool_exit_code": 0, "detail": "native outputs",
                  "native_steps": [{"name": "Native", "ran": True, "exit_code": 0, "status": "PASS"}]}]
        if rows == "simulation-deferred":
            steps.append({"name": "functional_simulation_and_coverage", "status": "NOT_MEASURED",
                          "native_steps": []})
        report = child / "reports/flow_engine.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"fail": 0, "steps": steps}))
        if rows == "simulation-deferred" and code not in (0, 2):
            # Views of an unfinished child: its later rows never judged them.
            state = {}
            for key, ext in [("gds", "gds"), ("lef", "lef"), ("nl", "v"), ("lib", "lib"), ("spef", "spef")]:
                path = child / f"tile.{ext}"
                path.write_text(f"unfinished {key}\n")
                state[key] = {"min_neutral": str(path)} if key in {"lib", "spef"} else str(path)
            state["metrics"] = {"power__total__corner:min_neutral": 0.0031}
            native_step = child / "steps/synthesis"
            native_step.mkdir(parents=True)
            (native_step / "state_out.json").write_text(json.dumps(state))
        return subprocess.CompletedProcess(argv, code, "", "")

    monkeypatch.setattr(adapters.Commands, "run", public_run)
    report = engine.run(tmp_path, table=engine.read_json(engine.TABLE),
        route={"delivery_target": "ip_hardmacro", "entry_step": "D1", "verify_through": "37.5ip"},
        from_name="macro_logical_and_timing_views", to_name="macro_logical_and_timing_views")
    row = report["steps"][0]
    assert len(calls) == 1
    assert row["status"] == "NOT_MEASURED", row["detail"]
    published = tmp_path / "steps/macro_logical_and_timing_views/result.json"
    assert engine.read_json(published)["status"] == "NOT_MEASURED"
    assert "MACROS" not in engine.read_json(tmp_path / "work/flow/native_overrides.json")
    if code in (0, 2):
        assert "no native final State" in row["detail"]
    else:
        assert f"public entry exited {code}" in row["detail"]
        assert row["tool_exit_code"] == code
        assert [step for step in row["native_steps"] if step["status"] != "PASS"] == [
            {"name": "Child compute_tile public entry", "ran": True, "exit_code": code, "status": "NOT_MEASURED"}]


def test_declared_child_without_its_supplied_config_is_unmeasured(tmp_path):
    project(tmp_path, child_config=False)
    result = adapters.execute(tmp_path, tmp_path / "step", {"adapter": "macro_views"},
                              {"delivery_target": "ip_hardmacro"})
    assert engine.evaluate(engine.ToolResult(**result), []) == "NOT_MEASURED"
    assert "compute_tile" in result["detail"] and "supplied" in result["detail"]


def test_non_hardened_macros_still_consume_supplied_views(tmp_path):
    project(tmp_path, child_config=False, hardening=False)
    root = tmp_path / "input/pdk_local/tile"
    root.mkdir(parents=True)
    (root / "tile.lef").write_text("MACRO compute_tile\n CLASS BLOCK ;\nEND compute_tile\n")
    (root / "tile.gds").write_text("existing staged view\n")
    (root / "tile.lib").write_text("library(tile) { cell(compute_tile) {} }\n")
    result = adapters.execute(tmp_path, tmp_path / "step", {"adapter": "macro_views"},
                              {"delivery_target": "ip_hardmacro"})
    assert engine.evaluate(engine.ToolResult(**result), []) == "PASS"
    assert not (tmp_path / "work/flow/children").exists()


@pytest.mark.parametrize("sdc_keys", [
    ("FALLBACK_SDC", "PNR_SDC_FILE", "SIGNOFF_SDC_FILE"),
    ("FALLBACK_SDC_FILE",),
    ("RCX_SDC_FILE",),
])
def test_child_phase1_reads_its_supplied_sdc_without_rewriting_it(tmp_path, sdc_keys):
    from types import SimpleNamespace
    import flow_macro_views as macros
    from phase1_port_extract import annotate_timing_ports

    source = project(tmp_path)
    sdc = source / "child.sdc"
    text = ("# IO ports are assumed to be asynchronous. If synchronous, update IO_SYNC to 1.\n"
            "set ::env(IO_SYNC) 0\n"
            "if { $::env(IO_SYNC) } {\n"
            "set_input_delay 2 -clock clk [get_ports {a}]\n"
            "set_output_delay 2 -clock clk [get_ports {z}]\n}\n"
            "set_output_delay 2 -clock clk [get_ports {parent_only}]\n")
    sdc.write_text(text)
    raw = json.loads((source / "child.json").read_text())
    raw.update({key: [str(sdc)] if key == "FALLBACK_SDC_FILE" else str(sdc)
                for key in sdc_keys})
    found = {}

    def observe(argv):
        child = Path(argv[2])
        document = {"top_module": "compute_tile", "top_ports": [
            {"name": "a", "direction": "input"}, {"name": "z", "direction": "output"},
            {"name": "required", "direction": "input"}]}
        annotate_timing_ports(child, document)
        found.update(document)
        # This unit observes staging; it does not manufacture a child tool result.
        return subprocess.CompletedProcess(argv, 9, "", "staging observed")

    child, summary, code = macros._child(tmp_path, "compute_tile", source / "child.json",
                                         raw, "sky130A", SimpleNamespace(run=observe))
    assert summary == {} and code == 9
    ports = {p["name"]: p for p in found["top_ports"]}
    assert ports["a"].get("timing_class") == ports["z"].get("timing_class") == "asynchronous"
    assert "timing_class" not in ports["required"]
    copies = list((child / "input").rglob("*.sdc"))
    assert len(copies) == 1 and copies[0].read_text() == text
    assert sdc.read_text() == text
    overrides = json.loads((child / "work/flow/native_overrides.json").read_text())
    for key in sdc_keys:
        assert overrides[key] == ([str(sdc)] if key == "FALLBACK_SDC_FILE" else str(sdc))
    assert "parent_only" in copies[0].read_text()
    assert all((child / s["file"]).is_file() and s["line"] in {1, 2, 4, 5}
               for name in ("a", "z") for s in ports[name]["timing_class_sources"])


def test_child_authored_native_config_survives_fresh_workspace(tmp_path):
    from types import SimpleNamespace
    import flow_macro_views as macros

    source = project(tmp_path)
    root = tmp_path / "work/flow/children/compute_tile"
    authored = root / "work/flow/native_overrides.json"
    authored.parent.mkdir(parents=True)
    pins = root / "pins.cfg"
    pins.write_text("#N\na\n#S\nz\n")
    authored.write_text(json.dumps({"FP_PIN_ORDER_CFG": str(pins)}))
    parent = tmp_path / "work/flow/native_overrides.json"
    parent.write_text(json.dumps({"FP_PIN_ORDER_CFG": "parent-must-not-leak.cfg"}))
    raw = json.loads((source / "child.json").read_text())
    raw["FP_PIN_ORDER_CFG"] = str(source / "obsolete.cfg")
    observed = []

    def observe(argv):
        child = Path(argv[2])
        native = json.loads((child / "work/flow/native_overrides.json").read_text())
        observed.append(native["FP_PIN_ORDER_CFG"])
        assert Path(native["FP_PIN_ORDER_CFG"]).read_text() == pins.read_text()
        # Observe input staging, not a fabricated EDA result.
        return subprocess.CompletedProcess(argv, 9, "", "staging observed")

    for _ in range(2):
        _, summary, code = macros._child(tmp_path, "compute_tile", source / "child.json",
                                        raw, "sky130A", SimpleNamespace(run=observe))
        assert summary == {} and code == 9
    assert observed == [str(pins), str(pins)]
    assert json.loads(authored.read_text()) == {"FP_PIN_ORDER_CFG": str(pins)}
    assert json.loads(parent.read_text())["FP_PIN_ORDER_CFG"] == "parent-must-not-leak.cfg"


def test_child_without_a_bench_defers_only_simulation_rows_to_the_parent():
    from flow_macro_views import parent_context_rows

    def rows(**status):
        return [{"name": name, "status": value} for name, value in status.items()]

    unmeasured = dict(synthesis="PASS", functional_simulation_and_coverage="NOT_MEASURED",
                      candidate_gate_level_simulation="NOT_MEASURED",
                      final_sdf_gate_level_replay="NOT_MEASURED",
                      signoff_aggregation="FAIL", compliance_and_final_adoption="FAIL")
    assert parent_context_rows(rows(**unmeasured)) == [
        "functional_simulation_and_coverage", "candidate_gate_level_simulation",
        "final_sdf_gate_level_replay"]
    # A native failure, or an unmeasured row the parent does not simulate, stays a child failure.
    assert parent_context_rows(rows(**{**unmeasured, "final_electrical_analysis": "FAIL"})) == []
    assert parent_context_rows(rows(**{**unmeasured, "final_sdf_gate_level_replay": "FAIL"})) == []
    assert parent_context_rows(rows(**{**unmeasured, "final_physical_verification": "NOT_MEASURED"})) == []
    assert parent_context_rows(rows(synthesis="PASS", signoff_aggregation="FAIL")) == []
    assert parent_context_rows(rows(synthesis="PASS")) == []


@pytest.mark.parametrize("code,complete", [(0, True), (2, False), (1, False), (1, True)])
def test_parent_and_child_are_built_from_the_one_produced_rtl(tmp_path, monkeypatch, code, complete):
    source = project(tmp_path)
    produced = tmp_path / "phase2/stage1/rtl"
    produced.mkdir(parents=True)
    (produced / "tile.v").write_text("module compute_tile(input a, output z); assign z=~a; endmodule\n")
    (produced / "wrapper.v").write_text((source / "wrapper.v").read_text())
    native_run = adapters.Commands.run

    def public_run(commands, argv, **kwargs):
        if argv[0] == "yosys":
            return native_run(commands, argv, **kwargs)
        child = Path(argv[2])
        # The child hardens the definition its parent elaborated, not a stale supplied copy.
        assert (child / "input/rtl/tile.v").read_bytes() == (produced / "tile.v").read_bytes()
        report = child / "reports/flow_engine.json"
        report.parent.mkdir(parents=True)
        steps = [{"name": "synthesis", "status": "PASS", "tool_exit_code": 0, "native_steps": []}]
        if code == 1:
            steps.extend([{"name": "functional_simulation_and_coverage", "status": "NOT_MEASURED"},
                          {"name": "signoff_aggregation", "status": "FAIL"}])
        selected = [row["name"] for row in steps] + ["ip_release_views_and_documentation"]
        if complete:
            steps.append({"name": selected[-1], "status": "PASS"})
        report.write_text(json.dumps({"fail": int(code == 1), "steps": steps, "selected_names": selected}))
        final = child / "phase3/stage4/hardmacro"
        final.mkdir(parents=True)
        state = {}
        for key, ext in [("gds", "gds"), ("lef", "lef"), ("nl", "v"), ("pnl", "pnl.v")]:
            path = final / f"tile.{ext}"
            path.write_text(f"native {key}\n" + (produced / "tile.v").read_text())
            state[key] = str(path)
        for key, corners, ext in [("lib", ["nom_neutral", "min_neutral"], "lib"), ("spef", ["min"], "spef")]:
            state[key] = {}
            for corner in corners:
                path = final / f"tile.{corner}.{ext}"
                path.write_text(f"native {key} {corner}\n")
                state[key][corner] = str(path)
        native_step = child / "steps/synthesis"
        native_step.mkdir(parents=True)
        (native_step / "state_out.json").write_text(json.dumps(state))
        return subprocess.CompletedProcess(argv, code, "", "")

    monkeypatch.setattr(adapters.Commands, "run", public_run)
    for attempt in ("first", "again"):
        fresh = adapters.execute(tmp_path, tmp_path / attempt, {"adapter": "macro_views"},
                                 {"delivery_target": "ip_hardmacro"})
        if not complete:
            assert engine.evaluate(engine.ToolResult(**fresh), []) == "NOT_MEASURED"
            assert "MACROS" not in engine.read_json(tmp_path / "work/flow/native_overrides.json")
            continue
        assert engine.evaluate(engine.ToolResult(**fresh), []) == "PASS"
        config = engine.read_json(tmp_path / "work/flow/native_overrides.json")
        # The hardened child is read from MACROS; its produced RTL leaves the parent's sources.
        assert config["VERILOG_FILES"] == [str(produced / "wrapper.v")]
        powered = config["MACROS"]["compute_tile"]["pnl"]
        assert len(powered) == 1 and Path(powered[0]).read_text().startswith("native pnl\n")


def test_parent_binds_parameters_on_a_hardened_child(tmp_path):
    """A hardened netlist has no parameters; the parent RTL still binds them."""
    import flow_macro_views as views
    netlist = tmp_path / "child.nl.v"
    netlist.write_text("/* generated */\nmodule child(a,\n  y);\n  input [3:0] a;\n  wire [3:0] a;\n"
                       "  output y;\n  buf_1 u (.A(a[0]), .X(y));\nendmodule\n")
    powered = tmp_path / "child.pnl.v"
    powered.write_text("module child (vdd, vss, a, y);\n  inout vdd;\n  inout vss;\n  input [3:0] a;\n"
                       "  output y;\n  buf_1 u (.VPWR(vdd), .A(a[0]), .X(y));\nendmodule\n")
    definition = {"nl": [str(netlist)], "pnl": [str(powered)], "lib": {"*": ["child.lib"]}}
    views.interface_header("child", definition, {"BITS": "32", "MODE": "2'b01"}, tmp_path / "step", "USE_PG")
    assert definition["nl"] == [str(netlist)] and definition["pnl"] == [str(powered)]
    header = Path(definition["vh"][0])
    assert header == tmp_path / "step/interface_headers/child.vh"
    assert header.read_text() == (
        "module child (\n`ifdef USE_PG\n  vdd,\n  vss,\n`endif\n  a,\n  y\n);\n"
        "  parameter BITS = 32;\n  parameter MODE = 2'b01;\n"
        "`ifdef USE_PG\n  inout vdd;\n  inout vss;\n`endif\n"
        "  input [3:0] a;\n  output y;\nendmodule\n")

    untouched = {"nl": [str(netlist)]}
    views.interface_header("child", untouched, {}, tmp_path / "step", "USE_PG")
    assert untouched == {"nl": [str(netlist)]}
    with pytest.raises(FileNotFoundError, match="does not define module other"):
        views.interface_header("other", {"nl": [str(netlist)]}, {"BITS": "32"}, tmp_path / "step", "USE_PG")


def test_equivalence_reads_the_macro_netlist_with_its_bound_parameters(tmp_path):
    from flow_native_verification import parameterized_macro_netlist

    netlist = tmp_path / "child.nl.v"
    netlist.write_text("module child (a,\n    y);\n input a;\n output y;\nendmodule\n")
    header = tmp_path / "child.vh"
    header.write_text("module child (\n  a,\n  y\n);\n  parameter BITS = 32;\n  input a;\n  output y;\nendmodule\n")
    plain = {"MACROS": {"child": {"nl": [str(netlist)]}}}
    assert parameterized_macro_netlist(tmp_path, "child", [netlist], plain) == [netlist]
    bound = parameterized_macro_netlist(
        tmp_path, "child", [netlist], {"MACROS": {"child": {"nl": [str(netlist)], "vh": [str(header)]}}})
    assert bound != [netlist]
    assert bound[0].read_text() == (
        "module child (a,\n    y);\n  parameter BITS = 32;\n input a;\n output y;\nendmodule\n")
    assert "parameter" not in netlist.read_text()


@pytest.mark.parametrize("definition_kind", ["liberty", "verilog"])
def test_equivalence_defines_the_physical_only_cells_inside_a_macro_netlist(tmp_path, definition_kind):
    from flow_native_verification import macro_physical_cell_stubs

    netlist = tmp_path / "child.nl.v"
    netlist.write_text("module child (a, y);\n input a;\n output y;\n"
                       " tap_1 TAP_0 ();\n fill_2 FILLER_0 ();\n buf_1 _1_ (.A(a), .X(y));\nendmodule\n")
    liberty = tmp_path / "cells.lib"
    liberty.write_text("library (l) {\n  cell (buf_1) {\n  }\n  cell (fill_2) {\n  }\n}\n")
    model = tmp_path / "models.v"
    model.write_text("module fill_2 (); endmodule\nmodule buf_1 (); endmodule\n")
    libraries = [liberty] if definition_kind == "liberty" else []
    models = [model] if definition_kind == "verilog" else []
    classes = {"tap_1": "CORE WELLTAP", "fill_2": "CORE SPACER", "buf_1": "CORE"}
    stubs = macro_physical_cell_stubs(tmp_path, [netlist], classes, liberty_files=libraries, model_files=models)
    assert stubs.read_text() == "module tap_1 (); endmodule\n"
    assert macro_physical_cell_stubs(tmp_path, [], classes, liberty_files=libraries, model_files=models) is None


def test_native_power_input_preserves_corner_instances_and_authored_commands(tmp_path):
    import flow_macro_views as macros

    authored = tmp_path / 'original hook.tcl'
    authored.write_text('puts AUTHORED\n')
    states = {'tile': {'metrics': {'power__total__corner:fast_corner': 0.0034,
                                  'power__total__corner:slow_corner': 0.0019}}}
    definitions = {'tile': {'instances': {'left': {}, 'right': {}}}}
    path = macros.native_macro_power_input(tmp_path, states, definitions, authored)
    applied = run_power_input(path, 'slow_corner')
    assert applied.returncode == 0, applied.stderr
    assert applied.stdout.splitlines() == [
        'POWER -corner slow_corner -inst left -power 0.0019',
        'POWER -corner slow_corner -inst right -power 0.0019', 'AUTHORED']


def test_native_power_input_cannot_substitute_zero_for_a_missing_corner(tmp_path):
    import flow_macro_views as macros

    path = macros.native_macro_power_input(tmp_path,
        {'tile': {'metrics': {'power__total__corner:fast_corner': 0.0034}}},
        {'tile': {'instances': {'left': {}}}})
    applied = run_power_input(path, 'absent_corner')
    assert applied.returncode != 0
    # The OpenROAD Tcl shell sends Tcl's stderr to its console output.
    output = applied.stdout + applied.stderr
    assert 'has no native STA power for the loaded corner absent_corner' in output
    assert 'POWER' not in output


def test_unknown_native_option_is_not_removed_to_prepare_views(tmp_path):
    project(tmp_path)
    overrides = tmp_path / "work/flow/native_overrides.json"
    overrides.parent.mkdir(parents=True)
    overrides.write_text(json.dumps({"NOT_A_NATIVE_CONFIGURATION_VARIABLE": True}))
    result = adapters.execute(tmp_path, tmp_path / "step", {"adapter": "macro_views"},
                              {"delivery_target": "ip_hardmacro"})
    assert engine.evaluate(engine.ToolResult(**result), []) == "NOT_MEASURED"
    assert "NOT_A_NATIVE_CONFIGURATION_VARIABLE" in result["detail"]
    assert engine.read_json(overrides)["NOT_A_NATIVE_CONFIGURATION_VARIABLE"] is True
