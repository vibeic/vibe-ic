"""Activity uses the captured native netlist and the real simulation/power tools."""
import json
import os
from pathlib import Path
import re
import shutil

import pytest

import flow_activity
from flow_engine import ToolResult, evaluate
from programs.tests._hostpaths import require_repo


def capture_environment(directory, settings):
    from librelane.common import TclUtils
    from librelane.steps.tclstep import TclStep

    values = {"DESIGN_NAME": "unit", "CLOCK_PERIOD": "10.0", "IO_DELAY_CONSTRAINT": "20.0",
              "TIME_DERATING_CONSTRAINT": "0.0", "MAX_FANOUT_CONSTRAINT": "4",
              "CLOCK_UNCERTAINTY_CONSTRAINT": "0.1", "CLOCK_TRANSITION_CONSTRAINT": "0.15",
              "OUTPUT_CAP_LOAD": "1.0", "SYNTH_DRIVING_CELL": "plain/Y", **settings}
    path = directory / "_env.tcl"
    path.write_text("\n".join(TclUtils.join(["unset", "-nocomplain", f"::env({key})"]
                    if value is None else ["set", f"::env({key})", TclStep.value_to_tcl(value)])
                    for key, value in values.items()) + "\n")
    return path


@pytest.mark.parametrize("mismatch", [None, "top", "netlist", "sdc"])
def test_core_netlist_uses_its_native_consumer_environment(tmp_path, mismatch):
    project = tmp_path / "project"
    native = project / "reports/native/core"
    synthesis, area = native / "yosys_synthesis", native / "openroad_area"
    synthesis.mkdir(parents=True)
    area.mkdir()
    netlist = synthesis / "core.nl.v"
    netlist.write_text("module core; endmodule\n")
    sdc = project / "core.sdc"
    sdc.write_text("create_clock -name core -period 10\n")
    (area / "config.json").write_text(json.dumps({
        "DESIGN_NAME": "other" if mismatch == "top" else "core",
        "FALLBACK_SDC": str(project / "other.sdc" if mismatch == "sdc" else sdc),
        "meta": {"step": "OpenROAD.Floorplan"},
    }))
    (area / "state_in.json").write_text(json.dumps({
        "nl": str(synthesis / "other.nl.v" if mismatch == "netlist" else netlist),
    }))
    environment = area / "_env.tcl"
    environment.write_text("set ::env(CLOCK_PERIOD) 10\n")

    assert flow_activity._native_environment(project, netlist, sdc, "core", "nominal") == (
        environment if mismatch is None else None)


@pytest.fixture
def activity_case(tmp_path):
    library = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic", "programs", "tests",
                           "fixtures", "m2_placed", "input", "pdk", "liberty", "neutral.lib")
    native = tmp_path / "native"
    native.mkdir()
    capture_environment(native, {})
    netlist = native / "netlist.v"
    netlist.write_text("module unit(a, y); input a; output y;\n"
                       "plain buffer0(.A(a), .Y(y)); endmodule\n")
    model = tmp_path / "cells.v"
    model.write_text("module plain(input A, output Y); assign Y=A; endmodule\n")
    sdc = tmp_path / "timing.sdc"
    sdc.write_text("create_clock -name reference -period 10\nset_load 0.1 [all_outputs]\n")
    bench = tmp_path / "workload.v"
    bench.write_text("`timescale 1ns/1ps\nmodule workload; reg a=0; wire y;\n"
        "unit dut(.a(a), .y(y)); initial begin #1 a=1; #1;\n"
        "if(y !== 1) $fatal(1, \"wrong output\"); #1 a=0; #1 $finish; end endmodule\n")
    config = {"DESIGN_NAME": "unit", "DEFAULT_CORNER": "nominal",
              "LIB": {"nominal": [str(library)]}, "CELL_VERILOG_MODELS": [str(model)],
              "SIGNOFF_SDC_FILE": str(sdc)}
    tool = {"testbenches": [str(bench)]}
    return tmp_path, {"nl": str(netlist)}, config, tool


def run_case(case):
    project, state, config, tool = case
    return flow_activity.execute(project, project / "result", tool, {}, state=state, config=config)


def native_tools():
    if any(not shutil.which(name) for name in ("iverilog", "vvp", "sta")):
        pytest.skip("Native Icarus and OpenSTA executables are required")


def test_native_core_port_connectivity_uses_internal_terminal(activity_case):
    """A Port is rejected by get_nets; the exact top Pin's Term owns its net."""
    if not shutil.which("sta"):
        pytest.skip("Native OpenSTA executable is required")
    import subprocess

    project, state, config, _ = activity_case
    script = project / "port_terminal.tcl"
    script.write_text("\n".join([
        "read_liberty " + flow_activity._word(config["LIB"]["nominal"][0]),
        "read_verilog " + flow_activity._word(state["nl"]), "link_design unit",
        "set port [lindex [get_ports a] 0]",
        'puts "DIRECT_PORT_REJECTED: [catch {get_nets -of_objects $port} error]"',
        "set pin [[sta::top_instance] find_pin [get_name $port]]",
        'puts "EXTERNAL_PIN_NET: [$pin net]"',
        "set term [$pin term]", "set net [$term net]",
        'foreach sink [get_pins -quiet -of_objects $net -filter "direction!=output"] {',
        '  puts "CORE_SINK: [get_full_name $sink]"',
        "}",
        'puts "MISSING_PIN: [[sta::top_instance] find_pin not_a_port]"',
    ]) + "\n")
    completed = subprocess.run(["sta", "-no_init", "-exit", str(script)], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "DIRECT_PORT_REJECTED: 1" in completed.stdout
    assert "EXTERNAL_PIN_NET: NULL" in completed.stdout
    assert "CORE_SINK: buffer0/A" in completed.stdout
    assert "MISSING_PIN: NULL" in completed.stdout


@pytest.mark.parametrize("binding", [".MODE(0)", "0"])
def test_native_activity_replays_realized_parameterized_case(activity_case, binding):
    native_tools()
    if not shutil.which("yosys"):
        pytest.skip("Native RTL elaboration is required")
    project, _, config, tool = activity_case
    rtl = project / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit #(parameter MODE=0)(input a,output y);\n"
                   "assign y=MODE ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=0"])
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text().replace("unit dut", f"unit #({binding}) dut"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result
    assert result["metrics"]["activity__annotated_pin_count"] > 0
    assert result["metrics"]["power__total__corner:nominal"] >= 0


def test_native_activity_different_same_width_parameter_is_unmeasured(activity_case):
    native_tools()
    if not shutil.which("yosys"):
        pytest.skip("Native RTL elaboration is required")
    project, _, config, tool = activity_case
    rtl = project / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit #(parameter MODE=0)(input a,output y);\n"
                   "assign y=MODE ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=0"])
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text().replace("unit dut", "unit #(.MODE(1)) dut"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    assert result["metrics"] == {}
    assert not (project / "result/power.tcl").exists()


def test_native_activity_parameterized_bench_keeps_local_include(activity_case):
    native_tools()
    if not shutil.which("yosys"):
        pytest.skip("Native RTL elaboration is required")
    project, state, config, tool = activity_case
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("module unit(a, y);",
                                                  "module unit(a, y); parameter MODE=0;"))
    rtl = project / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit #(parameter MODE=0)(input a,output y);\n"
                   "assign y=MODE ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=0"])
    directory = project / "phase2/stage1/sim"
    directory.mkdir()
    (directory / "values.vh").write_text("`define EXPECTED_OUTPUT 1\n")
    bench = directory / "workload.v"
    original = Path(tool["testbenches"][0]).read_text()
    bench.write_text('`include "values.vh"\n' + original.replace("unit dut", "unit #(.MODE(0)) dut")
                     .replace("if(y !== 1)", "if(y !== `EXPECTED_OUTPUT)"))
    tool["testbenches"] = [str(bench)]
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result["detail"]
    assert result["metrics"]["activity__annotated_pin_count"] > 0


def test_native_activity_dump_and_vector_power_read_the_state_netlist(activity_case):
    native_tools()
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result
    assert result["metrics"]["activity__annotated_pin_count"] > 0
    assert result["metrics"]["power__total__corner:nominal"] >= 0
    project = activity_case[0]
    assert str(activity_case[1]["nl"]) in (project / "result/power.tcl").read_text()
    manifest = json.loads((project / "result/activity/activity.json").read_text())
    assert manifest["scope"] == "workload/dut"
    assert manifest["scope_verified"] is True
    assert "report_power" in (project / "result/power.tcl").read_text()


@pytest.mark.parametrize("wrong_output", [False, True])
def test_native_activity_keeps_authored_package_and_helper_checks(activity_case, wrong_output):
    native_tools()
    assert shutil.which("sv2v"), "Native sv2v is required"
    project, state, config, tool = activity_case
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "traffic_pkg.sv").write_text(
        "package traffic_pkg; typedef struct packed {logic payload;} message_t; endpackage\n")
    (rtl / "traffic_gen.sv").write_text(
        "module traffic_gen(input traffic_pkg::message_t request, "
        "output traffic_pkg::message_t response); assign response=request; endmodule\n")
    (rtl / "unit.sv").write_text(
        "module unit(input a, output y); assign y=~a; endmodule\n")
    bench = Path(tool["testbenches"][0])
    bench.write_text(
        "`timescale 1ns/1ps\nmodule workload;\n"
        "traffic_pkg::message_t request, response; wire y;\n"
        "traffic_gen support(.request(request), .response(response));\n"
        "unit dut(.a(response.payload), .y(y));\n"
        "initial begin request=traffic_pkg::message_t'(1'b0); #1;\n"
        "request=traffic_pkg::message_t'(1'b1); #1;\n"
        f"if(y !== 1'b{0 if wrong_output else 1}) $fatal(1, \"wrong output\");\n"
        "#1 request=traffic_pkg::message_t'(1'b0); #1 $finish; end endmodule\n")
    original = bench.read_bytes(), Path(state["nl"]).read_bytes()

    result = run_case(activity_case)

    assert evaluate(ToolResult(**result), []) == ("FAIL" if wrong_output else "PASS"), result
    assert any(row["name"] == "iverilog" and row["exit_code"] == 0
               for row in result["native_steps"]), result
    assert any(row["name"] == "vvp" and row["exit_code"] == (1 if wrong_output else 0)
               for row in result["native_steps"]), result
    assert (bench.read_bytes(), Path(state["nl"]).read_bytes()) == original
    if wrong_output:
        assert any("FATAL:" in path.read_text() and "wrong output" in path.read_text()
                   for path in map(Path, result["reports"]) if path.suffix == ".log")
    else:
        assert result["metrics"]["activity__annotated_pin_count"] > 0
        manifest = json.loads((project / "result/activity/activity.json").read_text())
        assert manifest["scope"] == "workload/dut"


@pytest.mark.parametrize("ports", ["empty", "input", "output", "inout", "model_empty",
                                   "model_output", "model_inout", "library_error",
                                   "model_conditional_input", "model_conditional_output"])
def test_native_outputless_blackboxes_preserve_functional_activity(activity_case, ports):
    native_tools()
    assert shutil.which("yosys"), "Native Yosys is required"
    project, state, config, tool = activity_case
    direction = "input" if ports == "library_error" else ports.removeprefix("model_").removeprefix("conditional_")
    declaration = "" if direction == "empty" else f"{direction} P"
    model = Path(config["CELL_VERILOG_MODELS"][0])
    body = f"module ballast({declaration}); endmodule\n"
    if ports.startswith("model_conditional_"):
        other = "output" if direction == "input" else "input"
        body = f"`ifdef SYNTHESIS\nmodule ballast({other} P); endmodule\n`else\n{body}`endif\n"
    model.write_text(model.read_text() + body)
    connections = "" if direction == "empty" else ".P(a)" if direction == "input" else ".P(passive_signal)"
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule",
        f"\nwire passive_signal;\nballast passive({connections});\nendmodule"))
    library = project / "cells.lib"
    text = Path(config["LIB"]["nominal"][0]).read_text()
    pin = "" if direction == "empty" else f"pin(P) {{ direction: {direction}; }}"
    extra = "" if ports.startswith("model_") else f"cell(ballast) {{ {pin} }}"
    library.write_text(text.rsplit("}", 1)[0] + extra + "}\n")
    if ports == "library_error":
        library.write_text("library(neutral) { malformed library\n")
    config["LIB"] = {"nominal": [str(library)]}
    before = netlist.read_bytes()
    result = run_case(activity_case)
    expected = ("FAIL" if ports == "library_error" else "PASS"
                if ports in {"empty", "input", "model_empty", "model_conditional_input"} else "NOT_MEASURED")
    assert evaluate(ToolResult(**result), []) == expected, result
    assert netlist.read_bytes() == before
    if expected == "PASS":
        assert result["metrics"]["activity__annotated_pin_count"] > 0
    else:
        assert result["metrics"] == {}


@pytest.mark.parametrize("case", ["spacers", "unlisted", "corner", "unknown"])
def test_native_sky130_pad_spacer_activity(activity_case, case):
    native_tools()
    pdk = Path(os.environ.get("PDK_ROOT", "/nonexistent")) / "sky130A/libs.ref/sky130_fd_io"
    lef = pdk / "lef/sky130_ef_io.lef"
    model = pdk / "verilog/sky130_ef_io.v"
    if not lef.is_file() or not model.is_file():
        pytest.skip("Stock SKY130 pad LEF and vendor Verilog are required")
    assert shutil.which("yosys"), "Native Yosys is required"

    project, state, config, tool = activity_case
    spacers = [f"sky130_ef_io__com_bus_slice_{width}um" for width in (1, 5, 10, 20)]
    fillers = spacers.copy()
    masters = spacers.copy()
    if case == "unlisted":
        fillers.remove(spacers[-1])
    if case == "corner":
        corner = "sky130_ef_io__corner_pad"
        fillers.append(corner)
        masters.append(corner)
    if case == "unknown":
        unknown = "undefined_pad_master"
        fillers.append(unknown)
        masters.append(unknown)
    config.update(PAD_LEFS=[str(lef)], PAD_FILLERS=fillers, PAD_VERILOG_MODELS=[str(model)])

    netlist = Path(state["nl"])
    instances = "".join(
        f"{master} pad_{i}(.AMUXBUS_A(a), .AMUXBUS_B(ring_b));\n"
        for i, master in enumerate(masters)
    )
    netlist.write_text(netlist.read_text()
        .replace("unit(a, y);", "unit(a, y, ring_b); input ring_b;")
        .replace("endmodule", "\n" + instances + "endmodule"))
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text()
        .replace("unit dut(.a(a), .y(y));", "wire ring_b = ~a; unit dut(.a(a), .y(y), .ring_b(ring_b));")
        .replace("if(y !== 1)", "if(y !== 1 || dut.ring_b !== 0)"))
    before = netlist.read_bytes()
    result = run_case(activity_case)
    expected = "PASS" if case == "spacers" else "NOT_MEASURED"
    assert evaluate(ToolResult(**result), []) == expected, result
    assert netlist.read_bytes() == before
    if case == "spacers":
        assert {"yosys", "iverilog", "vvp", "sta"} <= {row["name"] for row in result["native_steps"]}
        assert (project / "result/library_ports.json").is_file()
        assert result["metrics"]["activity__annotated_pin_count"] > 0
    else:
        rejected = {"unlisted": spacers[-1], "corner": "sky130_ef_io__corner_pad",
                    "unknown": "undefined_pad_master"}[case]
        assert rejected in result["detail"]
        assert result["metrics"] == {}
        assert "vvp" not in {row["name"] for row in result["native_steps"]}


@pytest.mark.parametrize("conflict", ["mixed-inline", "liberty-masks-output"])
def test_native_sky130_refuses_conflicting_pad_spacer_views(activity_case, conflict):
    native_tools()
    pdk = Path(os.environ.get("PDK_ROOT", "/nonexistent")) / "sky130A/libs.ref/sky130_fd_io"
    lef = pdk / "lef/sky130_ef_io.lef"
    model = pdk / "verilog/sky130_ef_io.v"
    if not lef.is_file() or not model.is_file():
        pytest.skip("Stock SKY130 pad LEF and vendor Verilog are required")
    assert shutil.which("yosys"), "Native Yosys is required"

    project, state, config, tool = activity_case
    master = "sky130_ef_io__com_bus_slice_1um"
    if conflict == "mixed-inline":
        macro = re.search(rf"(?ms)^MACRO\s+{master}\s*$.*?^END\s+{master}\s*$", lef.read_text())[0]
        other = re.sub(r"CLASS\s+PAD\s+SPACER\s*;", "CLASS PAD INPUT ;", macro)
        assert macro != other
        lef = project / "conflicting.lef"
        lef.write_text(f"VERSION 5.8 ;\n{macro}\n{other}\nEND LIBRARY\n")
    else:
        model = project / "pad.v"
        model.write_text(f"module {master}(inout AMUXBUS_A, output AMUXBUS_B); endmodule\n")
        liberty = project / "test.lib"
        stock = Path(config["LIB"]["nominal"][0]).read_text()
        liberty.write_text(stock.rsplit("}", 1)[0] +
                           f"cell({master}) {{ pin(AMUXBUS_A) {{ direction: inout; }} "
                           "pin(AMUXBUS_B) { direction: inout; } } }\n")
        config["LIB"]["nominal"] = [str(liberty)]
    config.update(PAD_LEFS=[str(lef)], PAD_FILLERS=[master], PAD_VERILOG_MODELS=[str(model)])
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text()
        .replace("unit(a, y);", "unit(a, y, ring_b); input ring_b;")
        .replace("endmodule", f"\n{master} pad0(.AMUXBUS_A(a), .AMUXBUS_B(ring_b));\nendmodule"))
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text()
        .replace("unit dut(.a(a), .y(y));", "wire ring_b = ~a; unit dut(.a(a), .y(y), .ring_b(ring_b));")
        .replace("if(y !== 1)", "if(y !== 1 || dut.ring_b !== 0)"))

    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    assert result["metrics"] == {}
    assert master in result["detail"]
    assert "vvp" not in {step["name"] for step in result["native_steps"]}


@pytest.mark.parametrize("backend", ["icarus", "verilator"])
@pytest.mark.parametrize("scenario", ["pass", "failure", "assertion", "skipped", "no_trace"])
def test_native_cocotb_activity_runs_hdl_and_reads_only_its_dump(activity_case, monkeypatch, backend, scenario):
    native_tools()
    if not shutil.which("cocotb-config") or not shutil.which("verilator"):
        pytest.skip("Native cocotb and Verilator are required")
    import flow_native_adapters
    from sim_activity_dump import vcd_scopes

    project,state,config,tool=activity_case
    bench=project/"tb_activity.py"
    bench.write_text("import json, os\nfrom pathlib import Path\nimport cocotb\nfrom cocotb.triggers import Timer\n"
        f"@cocotb.test(skip={scenario=='skipped'})\nasync def workload(dut):\n"
        "    checks = 0\n    for value in (0,1,0,1):\n        dut.a.value=value\n"
        "        await Timer(1,unit='ns')\n        assert int(dut.y.value)==value\n        checks += 1\n"
        "    path = os.environ.get('VIBEIC_COCOTB_COMPARISON_REPORT')\n"
        "    if path:\n"
        "        Path(path).write_text(json.dumps({'completed_checks': checks}))\n"
        + ("    assert False, 'native scenario failure'\n" if scenario=="failure" else ""))
    tool["testbenches"]=[str(bench)]
    if backend=="verilator":
        available=shutil.which
        monkeypatch.setattr(shutil,"which",lambda name: None if name in {"iverilog","vvp"} else available(name))
    if scenario=="assertion":
        Path(config["CELL_VERILOG_MODELS"][0]).write_text(
            "module plain(input A,output Y); assign Y=A;\n"
            "always @* if(A===1'b1) assert(A==0) else $fatal(1,\"native design assertion\"); endmodule\n")
    if scenario=="no_trace":
        run=flow_native_adapters.cocotb_run
        def without_trace(*args,**kwargs):
            kwargs["waves"]=False
            return run(*args,**kwargs)
        monkeypatch.setattr(flow_native_adapters,"cocotb_run",without_trace)
    original=bench.read_bytes()
    result=run_case(activity_case)
    expected="PASS" if scenario=="pass" else "FAIL" if scenario in {"failure","assertion"} else "NOT_MEASURED"
    if backend == "verilator" and scenario == "pass":
        import xml.etree.ElementTree as ET

        activity = project / "result/activity"
        manifest = json.loads((activity / "activity.json").read_text())
        trace = Path(manifest["vcd"]).read_text().splitlines()
        assert "$timescale 1ps $end" in trace
        assert max(int(line[1:]) for line in trace if line.startswith("#")) == 3000
        junit = ET.parse(activity / "verilator/results.xml")
        properties = {p.get("name"): p.get("value") for p in junit.iter("property")}
        assert properties["sim_time_unit"] == "ns"
        assert float(properties["sim_time_stop"]) == 4.0
        assert junit.find(".//testcase/failure") is None
        assert junit.find(".//testcase/error") is None
        expected = "NOT_MEASURED"
        assert "VCD ends before the measured simulation window ends" in result["detail"]
        assert not (project / "result/power.tcl").exists()
    assert evaluate(ToolResult(**result),[])==expected,result
    assert any(r["name"]=="make" for r in result["native_steps"]),result
    assert bench.read_bytes()==original
    if expected=="PASS":
        assert result["metrics"]["activity__annotated_pin_count"]>0,result
        manifest=json.loads((project/"result/activity/activity.json").read_text())
        trace=Path(manifest["vcd"])
        assert trace.is_file() and trace.stat().st_size>0
        assert manifest["scope"] in vcd_scopes(trace)
        assert str(trace) in (project/"result/power.tcl").read_text()
    else:
        assert "activity__annotated_pin_count" not in result["metrics"],result


@pytest.mark.parametrize("scoped_sdc", [False, True])
@pytest.mark.parametrize("core_sdc_source", ["state", "config", "missing"])
def test_native_cocotb_core_scenario_annotates_the_wrapper(activity_case, scoped_sdc, core_sdc_source):
    native_tools()
    if not shutil.which("cocotb-config"):
        pytest.skip("Native cocotb is required")
    project,state,config,tool=activity_case
    core_netlist=Path(state["nl"])
    chip=project/"work/flow/chip"
    chip.mkdir(parents=True)
    core_sdc = chip/"core.sdc"
    core_sdc.write_text("current_design unit\n" + Path(config["SIGNOFF_SDC_FILE"]).read_text())
    core_state = {"nl":str(core_netlist)}
    if core_sdc_source == "state":
        core_state["sdc"] = str(core_sdc)
    elif core_sdc_source == "config":
        (chip/"config.json").write_text(json.dumps({"SIGNOFF_SDC_FILE":str(core_sdc)}))
    (chip/"core_state.json").write_text(json.dumps(core_state))
    (chip/"sizing.json").write_text(json.dumps({"top":"unit","state_out":str(chip/"core_state.json")}))
    wrapper="module package_unit(input pad_a,output pad_y); unit compute_stage(.a(pad_a),.y(pad_y)); endmodule\n"
    (chip/"wrapper.v").write_text(wrapper)
    mapped=project/"chip.v"
    mapped.write_text(core_netlist.read_text()+wrapper)
    state["nl"],config["DESIGN_NAME"]=str(mapped),"package_unit"
    capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit"})
    if scoped_sdc:
        Path(config["SIGNOFF_SDC_FILE"]).write_text(
            'current_design package_unit\ncreate_clock -name reference -period 10\n'
            'set_load 0.1 [get_ports pad_y]\nputs "SCOPED_SDC_READ"\n')
    bench=project/"tb_activity.py"
    bench.write_text("import json, os\nfrom pathlib import Path\nimport cocotb\nfrom cocotb.triggers import Timer\n"
        "@cocotb.test()\nasync def workload(dut):\n"
        "    checks = 0\n    for value in (0,1,0,1):\n        dut.a.value=value\n"
        "        await Timer(1,unit='ns')\n        assert int(dut.y.value)==value\n        checks += 1\n"
        "    path = os.environ.get('VIBEIC_COCOTB_COMPARISON_REPORT')\n"
        "    if path:\n"
        "        Path(path).write_text(json.dumps({'completed_checks': checks}))\n")
    tool["testbenches"]=[str(bench)]
    result=run_case(activity_case)
    if core_sdc_source == "missing":
        assert evaluate(ToolResult(**result),[]) == "NOT_MEASURED", result
        assert result["metrics"] == {}
        assert "native core SDC" in result["detail"]
        return
    assert evaluate(ToolResult(**result),[])=="PASS",result
    assert result["metrics"]["activity__annotated_pin_count"]>0,result
    manifest=json.loads((project/"result/activity/activity.json").read_text())
    assert manifest["dut_module"]=="unit"
    assert "compute_stage" in (project/"result/power.tcl").read_text()
    if scoped_sdc:
        native = (project/"result/power.rpt").read_text()
        assert "current_design for other than top cell" not in native
        assert native.count("SCOPED_SDC_READ") == 1


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("complete", [False, True])
def test_native_base_sdc_uses_each_linked_designs_captured_environment(activity_case, wrapped, complete):
    native_tools()
    from librelane.common import get_script_dir

    project, state, config, tool = activity_case
    bench = Path(tool["testbenches"][0])
    bench.write_text("`timescale 1ns/1ps\nmodule workload; reg a=0; wire y;\n"
        "unit dut(.a(a), .y(y)); always #12 a=~a;\n"
        "initial begin repeat(4) @(posedge a); #1; if(y !== a) $fatal(1); $finish; end endmodule\n")
    base = str(Path(get_script_dir()) / "base.sdc")
    settings = {"DESIGN_NAME": "unit", "FALLBACK_SDC": base, "CLOCK_PORT": ["a"],
        "IO_DELAY_CONSTRAINT": 20, "MAX_FANOUT_CONSTRAINT": 4,
        "CLOCK_UNCERTAINTY_CONSTRAINT": 0.1, "CLOCK_TRANSITION_CONSTRAINT": 0.1,
        "OUTPUT_CAP_LOAD": 1, "SYNTH_DRIVING_CELL": "plain/Y", "TIME_DERATING_CONSTRAINT": 0}
    if complete:
        settings["CLOCK_PERIOD"] = 24
    capture_environment(Path(state["nl"]).parent, {**settings, "CLOCK_PERIOD": "24.0" if complete else None,
        "IO_DELAY_CONSTRAINT": "20.0", "ONLY_CORE_CAPTURE": "1"})
    if wrapped:
        chip = project / "work/flow/chip"
        chip.mkdir(parents=True)
        (chip / "core_state.json").write_text(json.dumps(state))
        (chip / "config.json").write_text(json.dumps(settings))
        (chip / "sizing.json").write_text(json.dumps(
            {"top": "unit", "state_out": str(chip / "core_state.json")}))
        wrapper = "module package_unit(input pad_a,output pad_y); unit compute_stage(.a(pad_a),.y(pad_y)); endmodule\n"
        (chip / "wrapper.v").write_text(wrapper)
        mapped = project / "chip.v"
        mapped.write_text(Path(state["nl"]).read_text() + wrapper)
        state["nl"], config["DESIGN_NAME"], config["CLOCK_PERIOD"] = str(mapped), "package_unit", 30
        capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit", "CLOCK_PERIOD": "30.0"})
        Path(config["SIGNOFF_SDC_FILE"]).write_text(
            'current_design package_unit\n'
            'if {$::env(DESIGN_NAME) ne "package_unit" || $::env(CLOCK_PERIOD) != 30} {error "wrong chip configuration"}\n'
            'if {[info exists ::env(ONLY_CORE_CAPTURE)]} {error "core environment leaked"}\n'
            'create_clock -name reference -period $::env(CLOCK_PERIOD)\n')
    else:
        config.pop("SIGNOFF_SDC_FILE")
        config.update(settings)
        config["CLOCK_PERIOD"] = 99
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == ("PASS" if complete else "FAIL"), result
    if complete:
        assert result["metrics"]["activity__annotated_pin_count"] > 0
        native = (project / "result/power.rpt").read_text()
        assert "[INFO] Using clock a" in native
        assert "[INFO] Setting input delay to: 4.8" in native
        assert "[INFO] Setting clock transition to: 0.1\n" in native
    else:
        assert result["metrics"] == {}
        assert 'can\'t read "::env(CLOCK_PERIOD)"' in "\n".join(
            path.read_text() for path in (project / "result").glob("command_*.log"))


@pytest.mark.parametrize("capture", ["producer", "sta", "stale_sta"])
def test_native_captured_environment_uses_the_native_deprecated_sdc_reader(activity_case, capture):
    native_tools()
    project, state, config, tool = activity_case
    environment = Path(state["nl"]).with_name("_env.tcl")
    if capture != "producer":
        step = project / "steps/timing/openroad_staprepnr"
        (step / "nominal").mkdir(parents=True)
        (step / "config.json").write_text(json.dumps({"DESIGN_NAME": "unit",
            "PNR_SDC_FILE": config["SIGNOFF_SDC_FILE"],
            "meta": {"step": "OpenROAD.STAPrePNR"}}))
        (step / "state_in.json").write_text(json.dumps(state))
        sta_environment = capture_environment(step / "nominal",
            {"SYNTH_DRIVING_CELL": "absent/Z"} if capture == "stale_sta" else {})
        if capture == "sta":
            environment.unlink()
            environment = sta_environment
    # This derived pin does not exist in config.json or the captured environment.
    config["SYNTH_DRIVING_CELL"] = "absent/Z"
    Path(config["SIGNOFF_SDC_FILE"]).write_text(
        'puts "NATIVE_DRIVING_PIN $::env(SYNTH_DRIVING_CELL_PIN)"\n'
        'set_driving_cell -lib_cell $::env(SYNTH_DRIVING_CELL) '
        '-pin $::env(SYNTH_DRIVING_CELL_PIN) [all_inputs]\n'
        'create_clock -name reference -period $::env(CLOCK_PERIOD) [get_ports a]\n'
        'set_load 0.1 [all_outputs]\n')
    bench = Path(tool["testbenches"][0])
    bench.write_text("`timescale 1ns/1ps\nmodule workload; reg a=0; wire y;\n"
        "unit dut(.a(a),.y(y)); always #5 a=~a;\n"
        "initial begin repeat(4) @(posedge a); #1; if(y !== a) $fatal(1); $finish; end endmodule\n")
    original = environment.read_bytes()
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result
    assert "NATIVE_DRIVING_PIN Y" in (project / "result/power.rpt").read_text()
    assert str(environment) in (project / "result/power.tcl").read_text()
    assert environment.read_bytes() == original
    assert result["metrics"]["activity__annotated_pin_count"] > 0


@pytest.mark.parametrize("instance", ["compute_stage", "signal_core"])
@pytest.mark.parametrize("flattened", [False, True, "yosys", "renamed", "boundary", "fully_flattened"])
def test_native_core_scenario_annotates_the_wrapper_core(activity_case, monkeypatch, instance, flattened):
    native_tools()
    from flow_native_adapters import Commands
    import re

    project, state, config, tool = activity_case
    core_netlist = Path(state["nl"])
    core_netlist.write_text("module unit(input [1:0] a, output [1:0] y);\n"
        "plain buffer0(.A(a[0]), .Y(y[0])); plain buffer1(.A(a[1]), .Y(y[1])); endmodule\n")
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text().replace("reg a=0", "reg [1:0] a=0").replace("wire y;", "wire [1:0] y;"))
    chip = project / "work/flow/chip"
    chip.mkdir(parents=True)
    core_state = chip / "core_state.json"
    core_sdc = chip / "core.sdc"
    core_sdc.write_text("current_design unit\n" + Path(config["SIGNOFF_SDC_FILE"]).read_text())
    core_state.write_text(json.dumps({"nl": str(core_netlist), "sdc": str(core_sdc)}))
    (chip / "sizing.json").write_text(json.dumps({"top": "unit", "state_out": str(core_state)}))
    wrapper = f"module package_unit(input [1:0] pad_a, output [1:0] pad_y); unit {instance}(.a(pad_a), .y(pad_y)); endmodule\n"
    (chip / "wrapper.v").write_text(wrapper)
    mapped = project / "chip.v"
    if flattened == "fully_flattened":
        # Neither input nor output retains a core net name. The exact driver pin
        # still has the core instance prefix, which the native linked design can prove.
        wrapper = (f"module package_unit(input [1:0] pad_a, output [1:0] pad_y); wire [1:0] link;\n"
                   f"unit {instance}(.a(pad_a), .y(link)); assign pad_y = link; endmodule\n")
        (chip / "wrapper.v").write_text(wrapper)
        mapped.write_text("module package_unit(input [1:0] pad_a, output [1:0] pad_y);\n"
            "wire [1:0] link; plain r0(.A(link[0]), .Y(pad_y[0])); plain r1(.A(link[1]), .Y(pad_y[1]));\n"
            f"plain \\{instance}.buffer0 (.A(pad_a[0]), .Y(link[0])); "
            f"plain \\{instance}.buffer1 (.A(pad_a[1]), .Y(link[1])); endmodule\n")
    elif flattened == "boundary":
        # Only the input retains core scope. Both output bits need the wrapper connection.
        wrapper = (f"module package_unit(input [1:0] pad_a, output [1:0] pad_y); wire [1:0] link;\n"
                   f"unit {instance}(.a(pad_a), .y(link)); assign pad_y = link; endmodule\n")
        (chip / "wrapper.v").write_text(wrapper)
        mapped.write_text("module package_unit(input [1:0] pad_a, output [1:0] pad_y);\n"
            "wire [1:0] link; plain r0(.A(link[0]), .Y(pad_y[0])); plain r1(.A(link[1]), .Y(pad_y[1]));\n"
            f"wire \\{instance}.a[0] ; plain receiver(.A(pad_a[0]), .Y(\\{instance}.a[0] ));\n"
            f"plain d0(.A(\\{instance}.a[0] ), .Y(link[0])); plain d1(.A(pad_a[1]), .Y(link[1])); endmodule\n")
    elif flattened in ("yosys", "renamed"):
        import subprocess
        if not shutil.which("yosys"):
            pytest.skip("Native Yosys is required for flattened naming")
        library = config["LIB"]["nominal"][0]
        rename = (f"select -module package_unit; rename {instance}.buffer0 rewritten_0; "
                  f"rename {instance}.buffer1 rewritten_1; ") if flattened == "renamed" else ""
        subprocess.run(["yosys", "-Q", "-T", "-p", f"read_liberty -lib {library}; "
            f"read_verilog {core_netlist} {chip / 'wrapper.v'}; hierarchy -top package_unit; "
            f"flatten; {rename}write_verilog {mapped}"], cwd=project, check=True, capture_output=True, text=True)
        if flattened == "renamed":
            assert "plain rewritten_0" in mapped.read_text()
            assert f"wire [1:0] \\{instance}.y " in mapped.read_text()
    else:
        mapped.write_text((f"module package_unit(input [1:0] pad_a, output [1:0] pad_y);\n"
            f"wire [1:0] \\{instance}/a ; wire [1:0] \\{instance}/y ;\n"
            f"assign \\{instance}/a = pad_a; assign pad_y = \\{instance}/y ;\n"
            f"plain \\{instance}/buffer0 (.A(\\{instance}/a [0]), .Y(\\{instance}/y [0]));\n"
            f"plain \\{instance}/buffer1 (.A(\\{instance}/a [1]), .Y(\\{instance}/y [1])); endmodule\n")
            if flattened else core_netlist.read_text() + wrapper)
    state["nl"], config["DESIGN_NAME"] = str(mapped), "package_unit"
    capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit"})
    original = bench.read_bytes()
    run = Commands.run
    def probe(self, argv, cwd=None):
        if argv[0] == "sta" and Path(argv[-1]).name == "power.tcl":
            script = Path(argv[-1])
            script.write_text(script.read_text() + '\nputs "CORE_ACTIVITY: [get_property [get_pins {'
                + ('d0/Y' if flattened == 'boundary' else 'rewritten_0/Y' if flattened == "renamed" else instance
                   + ("." if flattened in ("yosys", "fully_flattened") else "/") + 'buffer0/Y') + '}] activity]"\n')
            if flattened in ("boundary", "fully_flattened"):
                with script.open("a") as stream:
                    pin = "d1/Y" if flattened == "boundary" else f"{instance}.buffer1/Y"
                    stream.write('puts "QUIET_BIT: [get_property [get_pins {' + pin + '}] activity]"\n')
        return run(self, argv, cwd=cwd)
    monkeypatch.setattr(Commands, "run", probe)

    result = run_case(activity_case)

    assert evaluate(ToolResult(**result), []) == "PASS", result
    assert result["metrics"]["activity__annotated_pin_count"] > 0
    measured = re.search(r"CORE_ACTIVITY:\s+(\S+)\s+(\S+)\s+user", (project / "result/power.rpt").read_text())
    assert measured and float(measured[1]) > 0
    if flattened in ("boundary", "fully_flattened"):
        quiet = re.search(r"QUIET_BIT:\s+(\S+)\s+(\S+)\s+user", (project / "result/power.rpt").read_text())
        assert quiet and float(quiet[1]) == 0
    assert bench.read_bytes() == original
    assert json.loads((project / "result/activity/activity.json").read_text())["dut_module"] == "unit"
    (chip / "wrapper.v").write_text(wrapper.replace(instance, "absent_core"))
    missing = flow_activity.execute(project, project / "missing_result", tool, {}, state=state, config=config)
    assert evaluate(ToolResult(**missing), []) == "NOT_MEASURED", missing
    assert missing["metrics"] == {}
    if flattened == "boundary":
        (chip / "wrapper.v").write_text(wrapper)
        mapped.write_text(mapped.read_text().replace(f"\\{instance}.a[0] ", "unscoped"))
        anonymous = flow_activity.execute(project, project / "anonymous", tool, {}, state=state, config=config)
        assert evaluate(ToolResult(**anonymous), []) == "NOT_MEASURED", anonymous
        assert anonymous["metrics"] == {}
    elif flattened == "fully_flattened":
        monkeypatch.setattr(Commands, "run", run)
        (chip / "wrapper.v").write_text(wrapper)
        valid = mapped.read_text()
        # A similar-looking instance name does not establish driver identity.
        mapped.write_text(valid.replace(f"{instance}.buffer", f"{instance}_other.buffer"))
        wrong = flow_activity.execute(project, project / "wrong_driver", tool, {}, state=state, config=config)
        assert evaluate(ToolResult(**wrong), []) == "NOT_MEASURED", wrong
        assert wrong["metrics"] == {}
        # Even an exact surviving driver name is ambiguous when another drives the alias.
        mapped.write_text(valid.replace("endmodule",
            "plain extra0(.A(pad_a[0]), .Y(link[0])); "
            "plain extra1(.A(pad_a[1]), .Y(link[1])); endmodule"))
        multi = flow_activity.execute(project, project / "multiple_drivers", tool, {}, state=state, config=config)
        assert evaluate(ToolResult(**multi), []) == "NOT_MEASURED", multi
        assert multi["metrics"] == {}


@pytest.mark.parametrize("missing", ["netlist", "library", "scenario", "models", "sdc", "environment"])
def test_missing_activity_inputs_are_not_measured(activity_case, missing):
    project, state, config, tool = activity_case
    if missing == "netlist":
        state.clear()
    elif missing == "library":
        config["LIB"] = {}
    elif missing == "scenario":
        tool["testbenches"] = []
    elif missing == "models":
        config["CELL_VERILOG_MODELS"] = [str(project / "absent.v")]
    elif missing == "sdc":
        config["SIGNOFF_SDC_FILE"] = str(project / "absent.sdc")
    else:
        Path(state["nl"]).with_name("_env.tcl").unlink()
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    assert result["metrics"] == {}
    assert result["ran"] is False


def test_native_simulation_failure_remains_fail(activity_case):
    native_tools()
    project = activity_case[0]
    bench = Path(activity_case[3]["testbenches"][0])
    bench.write_text(bench.read_text().replace("if(y !== 1)", "if(y === 1)"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "FAIL", result
    assert result["metrics"] == {}
    assert not (project / "result/power.tcl").exists()


def test_native_opensta_failure_remains_fail(activity_case):
    native_tools()
    Path(activity_case[2]["SIGNOFF_SDC_FILE"]).write_text("unknown_native_command\n")
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "FAIL", result
    assert result["metrics"] == {}


def test_zero_annotation_is_not_vector_power(activity_case, monkeypatch):
    native_tools()
    from flow_native_adapters import Commands

    original = Commands.run
    def wrong_scope(self, argv, cwd=None):
        if argv[0] == "sta":
            path = Path(argv[-1])
            path.write_text(path.read_text().replace("workload/dut", "workload/absent"))
        return original(self, argv, cwd=cwd)
    monkeypatch.setattr(Commands, "run", wrong_scope)
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    assert result["metrics"] == {}


def test_instance_port_nets_reads_the_core_instance_connections():
    wrapper = ("module chip(inout pa, output py); wire c_a; wire c_y;\n"
               "iopad p0 (.PAD(pa), .IN(c_a)); // unit decoy(.a(x));\n"
               "unit #(.W(2)) u_core (.a(c_a), .y(c_y), .k({c_a, c_y})); endmodule\n")
    core = "module unit(input a, output y); endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u_core", core) == {"a": "c_a", "y": "c_y"}
    assert flow_activity._instance_port_nets(wrapper, "unit", "absent", core) == {}


@pytest.mark.parametrize("core,wrapper", [
    ("module unit(input a,b, output y); endmodule",
     "module chip(input p,q, output r); unit u(.a(p), .b(q), .y(r)); endmodule"),
    ("module unit(a,b,y); input a,b; output y; endmodule",
     "module chip(p,q,r); input p,q; output r; unit u(.a(p), .b(q), .y(r)); endmodule"),
])
def test_wrapper_activity_preserves_grouped_ports(core, wrapper):
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {
        "a": "p", "b": "q", "y": "r"}


@pytest.mark.parametrize("core,wrapper", [
    ("module unit(input a,b[1:0], output y); endmodule",
     "module chip(input p,q, output r); unit u(.a(p), .b(q), .y(r)); endmodule"),
    ("module unit(a,b,y); input a,b[1:0]; output y; endmodule",
     "module chip(p,q,r); input p,q; output r; unit u(.a(p), .b(q), .y(r)); endmodule"),
    ("module unit(input a,b, output y); endmodule",
     "module chip(input p,q[1:0], output r); unit u(.a(p), .b(q), .y(r)); endmodule"),
    ("module unit(input a,b, output y); endmodule",
     "module chip(p,q,r); input p,q[1:0]; output r; unit u(.a(p), .b(q), .y(r)); endmodule"),
])
def test_wrapper_activity_refuses_unpacked_port_identity(core, wrapper):
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {"a": "p", "y": "r"}


def test_wrapper_activity_refuses_ranges_from_another_module():
    core = "module unit(input a, output [1:0] y); endmodule"
    wrapper = ("module chip(input a); wire [0:1] link; unit u(.a(a), .y(link)); endmodule\n"
               "module other(); wire [1:0] link; endmodule")
    assert "y" not in flow_activity._instance_port_nets(wrapper, "unit", "u", core)


@pytest.mark.parametrize("bounds", ["[0:1]", "[2:1]", "[3:0]", "[W:0]", ""])
def test_wrapper_activity_refuses_unproven_bit_identity(bounds):
    core = "module unit(input a, output [1:0] y); endmodule"
    wrapper = f"module chip(input a); wire {bounds} link; unit u(.a(a), .y(link)); endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {"a": "a"}
    same = "module chip(input a); wire [1:0] link; unit u(.a(a), .y(link)); endmodule"
    assert flow_activity._instance_port_nets(same, "unit", "u", core) == {"a": "a", "y": "link"}


@pytest.mark.parametrize("pad", [True, False])
@pytest.mark.parametrize("fully_flattened", [False, True])
def test_native_chip_input_port_takes_the_scenario_activity_through_its_pad(activity_case, monkeypatch, pad, fully_flattened):
    """The workload drives the core input; the pad feeding it from a chip port gets the same
    activity instead of OpenSTA's default input activity. Without a pad between them the
    port's load keeps the default."""
    native_tools()
    from flow_native_adapters import Commands
    import re

    project, state, config, tool = activity_case
    padlib = project / "pad.lib"
    padlib.write_text("library(padlib) {\n  cell(iopad) {\n    area : 1;\n"
                      "    pin(PAD) { direction : inout; }\n"
                      "    pin(IN) { direction : output; function : \"PAD\"; }\n  }\n}\n")
    config["LIB"]["nominal"].append(str(padlib))
    models = Path(config["CELL_VERILOG_MODELS"][0])
    models.write_text(models.read_text() + "module iopad(inout PAD, output IN); assign IN=PAD; endmodule\n")
    core_netlist = Path(state["nl"])
    chip = project / "work/flow/chip"
    chip.mkdir(parents=True)
    core_state = chip / "core_state.json"
    core_sdc = chip / "core.sdc"
    core_sdc.write_text("current_design unit\n" + Path(config["SIGNOFF_SDC_FILE"]).read_text())
    core_state.write_text(json.dumps({"nl": str(core_netlist), "sdc": str(core_sdc)}))
    (chip / "sizing.json").write_text(json.dumps({"top": "unit", "state_out": str(core_state)}))
    driver = "iopad p0 (.PAD(pad_a), .IN(c_a));" if pad else "assign c_a = pad_a;"
    (chip / "wrapper.v").write_text("module package_unit(inout pad_a, output pad_y); wire c_a;\n"
                                    f"{driver}\nunit u_core (.a(c_a), .y(pad_y)); endmodule\n")
    mapped = project / "chip.v"
    mapped.write_text("module package_unit(pad_a, pad_y); inout pad_a; output pad_y; wire c_a;\n"
        + ("iopad p0 (.PAD(pad_a), .IN(c_a));\n" if pad else "")
        + "wire \\u_core/y ; assign pad_y = \\u_core/y ;\n"
        + f"plain \\u_core/buffer0 (.A({'c_a' if pad else 'pad_a'}), .Y(\\u_core/y )); endmodule\n")
    if fully_flattened:
        mapped.write_text(mapped.read_text().replace(
            "wire \\u_core/y ; assign pad_y = \\u_core/y ;\n", "").replace("\\u_core/y ", "pad_y"))
    state["nl"], config["DESIGN_NAME"] = str(mapped), "package_unit"
    capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit"})
    run = Commands.run
    def probe(self, argv, cwd=None):
        if argv[0] == "sta" and Path(argv[-1]).name == "power.tcl":
            script = Path(argv[-1])
            script.write_text(script.read_text() + '\nputs "PORT_ACTIVITY: [get_property [get_pins {'
                              + ('p0/PAD' if pad else 'u_core/buffer0/A') + '}] activity]"\n')
        return run(self, argv, cwd=cwd)
    monkeypatch.setattr(Commands, "run", probe)

    result = run_case(activity_case)

    report = project / "result/power.rpt"
    assert evaluate(ToolResult(**result), []) == "PASS", (result.get("detail"),
                                                          report.read_text()[-3000:] if report.is_file() else None)
    measured = re.search(r"PORT_ACTIVITY:\s+(\S+)\s+(\S+)\s+(\S+)", (project / "result/power.rpt").read_text())
    assert measured, (project / "result/power.rpt").read_text()[-2000:]
    assert "CORE_INPUT_PORTS_FROM_VCD: 1" in report.read_text()
    assert f"CHIP_INPUT_PADS_FROM_VCD: {int(pad)}" in report.read_text()
    assert (measured[3] == "user") is pad, measured[0]
    if pad and fully_flattened:
        # The input pad and wrapper net still exist, but the claimed core does not.
        wrapper = chip / "wrapper.v"
        wrapper.write_text(wrapper.read_text().replace("unit u_core", "unit absent_core"))
        missing = flow_activity.execute(project, project / "absent_pad_core", tool, {}, state=state, config=config)
        assert evaluate(ToolResult(**missing), []) == "NOT_MEASURED", missing
        assert missing["metrics"] == {}
        missing_report = (project / "absent_pad_core/power.rpt").read_text()
        assert "CHIP_INPUT_PADS_FROM_VCD: 0" in missing_report
        assert not re.search(r"PORT_ACTIVITY:\s+\S+\s+\S+\s+user", missing_report)


def test_native_input_pad_with_lowercase_terminal_takes_the_scenario_activity(activity_case, monkeypatch):
    native_tools()
    from flow_native_adapters import Commands
    import re

    project, state, config, tool = activity_case
    padlib = project / "pad.lib"
    padlib.write_text("library(padlib) {\n  cell(iopad) {\n    area : 1;\n"
                      "    pin(pad) { direction : inout; }\n"
                      "    pin(p2c) { direction : output; function : \"pad\"; }\n  }\n}\n")
    config["LIB"]["nominal"].append(str(padlib))
    models = Path(config["CELL_VERILOG_MODELS"][0])
    models.write_text(models.read_text() + "module iopad(inout pad, output p2c); assign p2c=pad; endmodule\n")
    core_netlist = Path(state["nl"])
    chip = project / "work/flow/chip"
    chip.mkdir(parents=True)
    core_state = chip / "core_state.json"
    core_sdc = chip / "core.sdc"
    core_sdc.write_text("current_design unit\n" + Path(config["SIGNOFF_SDC_FILE"]).read_text())
    core_state.write_text(json.dumps({"nl": str(core_netlist), "sdc": str(core_sdc)}))
    (chip / "sizing.json").write_text(json.dumps({"top": "unit", "state_out": str(core_state)}))
    (chip / "wrapper.v").write_text("module package_unit(inout pad_a, output pad_y); wire c_a;\n"
                                    "iopad p0 (.pad(pad_a), .p2c(c_a));\nunit u_core (.a(c_a), .y(pad_y)); endmodule\n")
    mapped = project / "chip.v"
    mapped.write_text("module package_unit(pad_a, pad_y); inout pad_a; output pad_y; wire c_a;\n"
                      "iopad p0 (.pad(pad_a), .p2c(c_a));\n"
                      "wire \\u_core/y ; assign pad_y = \\u_core/y ;\n"
                      "plain \\u_core/buffer0 (.A(c_a), .Y(\\u_core/y )); endmodule\n")
    state["nl"], config["DESIGN_NAME"] = str(mapped), "package_unit"
    capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit"})
    run = Commands.run

    def probe(self, argv, cwd=None):
        if argv[0] == "sta" and Path(argv[-1]).name == "power.tcl":
            script = Path(argv[-1])
            script.write_text(script.read_text() + '\nputs "PORT_ACTIVITY: [get_property [get_pins p0/pad] activity]"\n')
        return run(self, argv, cwd=cwd)
    monkeypatch.setattr(Commands, "run", probe)

    result = run_case(activity_case)
    report = (project / "result/power.rpt").read_text()
    assert evaluate(ToolResult(**result), []) == "PASS", result.get("detail")
    assert "CHIP_INPUT_PADS_FROM_VCD: 1" in report, report[-2000:]
    measured = re.search(r"PORT_ACTIVITY:\s+(\S+)\s+(\S+)\s+(\S+)", report)
    assert measured and measured[3] == "user", report[-2000:]


def test_native_power_row_writes_the_per_block_table(activity_case):
    """The workload power row also reports where the power goes (report only). The netlist carries
    a cell whose output is unconnected: OpenSTA returns the NULL object for that pin's net (as for a
    sky130 pad's IN_H), which aborted the first table on the real SHA256 chip."""
    native_tools()
    netlist = Path(activity_case[1]["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", "plain spare(.A(a), .Y()); endmodule"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result
    project = activity_case[0]
    table = json.loads((project / "result/power-blocks.json").read_text())
    assert table["blocks"] and {row["block"] for row in table["blocks"]} <= {
        "clock network", "macros and pads", "combinational"} | {row["block"] for row in table["blocks"]
                                                                 if row["block"].startswith("register ")}
    assert "POWER_BLOCKS_NOT_WRITTEN" not in (project / "result/power.rpt").read_text()
    assert sum(row["cells"] for row in table["blocks"]) == 2  # buffer0 and the unconnected spare
    assert any(str(path).endswith("power-blocks.md") for path in result["reports"])


def declare_functional_values(project, values):
    docs = project / "phase1" / "generated_docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps(
        {"doc_id": "L20", "fields": {"test_mode": {"functional_values": values}}}))


SCAN_NETLIST = ("module unit(a, se, si, y); input a, se, si; output y;\n"
                "assign y = se ? si : a; endmodule\n")


def test_declared_functional_inputs_are_held_on_a_scan_inserted_core(tmp_path):
    declare_functional_values(tmp_path, {"se": 0})
    bench = tmp_path / "workload.v"
    bench.write_text("module workload; reg a; wire y;\nunit dut(.a(a), .y(y));\nendmodule\n")
    staged, held = flow_activity._hold_declared_functional_inputs(
        tmp_path, [bench], "unit", SCAN_NETLIST, tmp_path)
    text = Path(staged[0]).read_text()
    assert held == staged != [str(bench)]
    assert re.search(r"assign flow_functional_0 = 1'b0;", text)
    assert ".se(flow_functional_0)" in text and ".a(a)" in text and ".y(y)" in text
    assert ".si(" not in text
    assert bench.read_text().count("se") == 0


def test_authored_connection_and_undeclared_inputs_are_left_alone(tmp_path):
    declare_functional_values(tmp_path, {"se": 0})
    authored = tmp_path / "authored.v"
    authored.write_text("module workload; reg a, s; wire y;\nunit dut(.a(a), .se(s), .y(y));\nendmodule\n")
    assert flow_activity._hold_declared_functional_inputs(
        tmp_path, [authored], "unit", SCAN_NETLIST, tmp_path) == ([str(authored)], [])
    declare_functional_values(tmp_path, {})
    bare = tmp_path / "bare.v"
    bare.write_text("module workload; reg a; wire y;\nunit dut(.a(a), .y(y));\nendmodule\n")
    assert flow_activity._hold_declared_functional_inputs(
        tmp_path, [bare], "unit", SCAN_NETLIST, tmp_path) == ([str(bare)], [])


def test_native_activity_holds_scan_enable_at_its_declared_functional_value(activity_case):
    native_tools()
    project, state, config, tool = activity_case
    Path(state["nl"]).write_text(
        "module unit(a, se, si, y); input a, se, si; output y;\n"
        "scanmux mux0(.A(a), .S(se), .B(si), .Y(y)); endmodule\n")
    Path(config["CELL_VERILOG_MODELS"][0]).write_text(
        "module scanmux(input A, input S, input B, output Y); assign Y = S ? B : A; endmodule\n")
    Path(tool["testbenches"][0]).write_text(
        "`timescale 1ns/1ps\nmodule workload; reg a=0; wire y;\n"
        "unit dut(.a(a), .y(y)); initial begin #1 a=1; #1;\n"
        "if(y !== 1) $fatal(1, \"wrong output\"); #1 a=0; #1 $finish; end endmodule\n")
    assert evaluate(ToolResult(**run_case(activity_case)), []) == "FAIL"
    declare_functional_values(project, {"se": 0})
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result


@pytest.mark.parametrize("failing_second_case", [False, True])
def test_activity_cocotb_does_not_inherit_a_test_filter(tmp_path, monkeypatch, failing_second_case):
    import subprocess

    monkeypatch.setenv("COCOTB_TEST_FILTER", "workload$")
    bench = tmp_path / "tb_activity.py"
    bench.write_text("import cocotb\n"
                     "@cocotb.test()\nasync def workload(dut):\n    assert True\n"
                     "@cocotb.test()\nasync def additional_case(dut):\n"
                     f"    assert {not failing_second_case}\n")

    class Make:
        def run(self, argv, *, cwd):
            selected = "" if "COCOTB_TEST_FILTER=" in argv else os.environ["COCOTB_TEST_FILTER"]
            cases = '<testcase name="workload"/>'
            if not selected:
                failure = "<failure/>" if failing_second_case else ""
                cases += f'<testcase name="additional_case">{failure}</testcase>'
            (cwd / "results.xml").write_text(f"<testsuite>{cases}</testsuite>")
            (cwd / "native.vcd").write_text("$scope module unit $end\n$enddefinitions $end\n")
            return subprocess.CompletedProcess(argv, 0)

    result = flow_activity._cocotb_activity([], bench, "unit", tmp_path / "activity", Make())
    assert result["status"] == ("FAIL" if failing_second_case else "PASS")


@pytest.mark.parametrize("body", [
    "wire [0:1] n; wire [1:0] n; unit u(.y(n));",
    "wire [1:0] n; wire [1:0] m; unit u(.y(n), .y(m));",
    "wire [1:0] n; unit u(.y(n)); unit u(.y(n));",
    "wire [1:0] n; unit u(.y(n), .z(n));",
])
def test_wrapper_activity_rejects_ambiguous_aliases(body):
    core = "module unit(output [1:0] y,z); endmodule"
    wrapper = f"module chip(); {body} endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {}


def test_wrapper_activity_wire_cannot_override_port_range():
    wrapper = "module chip(output [0:1] n); wire [1:0] n; unit u(.y(n)); endmodule"
    core = "module unit(output [1:0] y); endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {}


def test_activity_transfer_requires_one_known_driver(tmp_path):
    import subprocess

    if not shutil.which("tclsh"):
        pytest.skip("Tcl interpreter required")
    script = tmp_path / "drivers.tcl"
    script.write_text(flow_activity._ACTIVITY_DRIVER + """
proc get_pins {quiet of net} {return $net}
proc get_property {pin property} {return $pin}
foreach pins {{input output} {tristate input} {output tristate} {output output}
              {input} {unknown output} {inout output}} {
    puts "<[activity_driver $pins]>"
}
""")
    run = subprocess.run(["tclsh", str(script)], check=True, capture_output=True, text=True)
    assert run.stdout.splitlines() == ["<output>", "<tristate>", "<>", "<>", "<>", "<>", "<>"]


def test_wrapper_activity_preserves_generated_wires_with_conditional_supplies():
    wrapper = """module chip(inout wire pad, inout wire supply);
    wire [1:0] link;
    (* keep = 1 *)
    io pad0 (.PAD(pad), .D(link[0])
`ifdef USE_POWER_PINS
        , .VPWR(supply)
`endif
    );
    unit u(.y(link));
    endmodule"""
    core = "module unit(y); output [1:0] y; wire [1:0] y; endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {"y": "link"}


@pytest.mark.parametrize("direction", ["input", "inout"])
def test_wrapper_activity_rejects_conflicting_source_direction(direction):
    wrapper = "module chip(output n); unit u(.y(n)); endmodule"
    core = f"module unit({direction} y); endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {}


def test_wrapper_activity_rejects_conflicting_core_wire():
    wrapper = "module chip(output [1:0] n); unit u(.y(n)); endmodule"
    core = "module unit(y); output [1:0] y; wire [0:1] y; endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {}


@pytest.mark.parametrize("nested", [
    "generate if (1) begin : other wire [1:0] link; end endgenerate",
    "if (1) begin : other wire [1:0] link; end",
    "generate if (1) wire [1:0] link; endgenerate",
    "function automatic f; wire [1:0] link; endfunction",
])
def test_wrapper_activity_refuses_nested_wire_identity(nested):
    core = "module unit(output [1:0] y); endmodule"
    wrapper = f"module chip(); {nested} unit u(.y(link)); endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {}


@pytest.mark.parametrize("declaration_first", [True, False])
@pytest.mark.parametrize("nested", [
    "generate if (1) begin : other wire [0:1] link; end endgenerate",
    "if (1) begin : other wire [0:1] link; end",
])
def test_wrapper_activity_preserves_top_level_wire_across_nested_scope(declaration_first, nested):
    core = "module unit(output [1:0] y); endmodule"
    wire = "wire [1:0] link;"
    body = f"{wire} {nested}" if declaration_first else f"{nested} {wire}"
    wrapper = f"module chip(); {body} unit u(.y(link)); endmodule"
    assert flow_activity._instance_port_nets(wrapper, "unit", "u", core) == {"y": "link"}


def test_gate_package_parameters_keep_type_and_value_across_elaborations():
    from sim_activity_dump import _parameter_members

    def read(dtype, value="1", target="logic[1:0]"):
        types = {dtype: {"kind": "TypeAlias", "target": target}}
        return _parameter_members({"members": [
            {"kind": "Parameter", "name": "MODE", "type": dtype, "value": value}]}, types)

    actual = read("100342000864368 modes::mode_t")
    assert actual == read("106025724644120 modes::mode_t")
    assert actual != read("106025724644120 other::mode_t")
    assert actual != read("106025724644120 modes::other_t")
    assert actual != read("106025724644120 modes::mode_t", "0")
    assert read("logic[7:0]") != read("logic[6:0]")
    assert actual != read("106025724644120 modes::mode_t", target="logic[0:1]")


def test_gate_enum_parameter_compares_native_members_and_base():
    from sim_activity_dump import _package_types, _parameter_type

    def resolve(addr, base="integer", value="1"):
        members = [{"kind": "TypeAlias", "name": "mode_t", "addr": addr,
                    "target": f"{addr+1} modes::mode_t"},
                   {"kind": "EnumType", "name": "mode_t", "addr": addr+1, "baseType": base,
                    "members": [{"kind": "EnumValue", "name": "on", "addr": addr+2, "value": value}]}]
        package = {"kind": "Package", "name": "modes", "members": members}
        types = _package_types({"members": [{"kind": "CompilationUnit", "members": [package]}]})
        return _parameter_type(f"{addr} modes::mode_t", types)

    assert resolve(101) == resolve(201)
    assert resolve(101) != resolve(201, base="int")
    assert resolve(101) != resolve(201, value="2")
    with pytest.raises(ValueError, match="Unresolved"):
        _parameter_type("101 modes::mode_t", {})


@pytest.mark.parametrize("value,expected", [(0, "PASS"), (1, "NOT_MEASURED")])
def test_native_activity_package_parameter(activity_case, value, expected):
    native_tools()
    if not shutil.which("yosys"):
        pytest.skip("Native RTL elaboration is required")
    project, _, config, tool = activity_case
    rtl = project / "phase2/stage1/rtl/unit.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("package modes; typedef logic [1:0] mode_t; endpackage\n"
                   "module unit #(parameter modes::mode_t MODE=0)(input a,output y);\n"
                   "assign y=MODE ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=0"])
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text().replace("unit dut", f"unit #(.MODE({value})) dut"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == expected, result
    if value:
        assert result["metrics"] == {}
    else:
        assert result["metrics"]["activity__annotated_pin_count"] > 0


def test_native_activity_rejects_reversed_package_parameter_range(activity_case):
    native_tools()
    if not shutil.which("yosys"):
        pytest.skip("Native RTL elaboration is required")
    project, _, config, tool = activity_case
    rtl = project / "phase2/stage1/rtl/unit.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("package modes;\n`ifdef __pnr__\n"
                   "typedef logic [1:0] mode_t;\n`else\n"
                   "typedef logic [0:1] mode_t;\n`endif\nendpackage\n"
                   "module unit #(parameter modes::mode_t MODE=2)(input a,output y);\n"
                   "assign y=MODE[0] ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=2"])
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text().replace("unit dut", "unit #(.MODE(2)) dut"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    assert "native DUT binding differs" in result["detail"]
    assert result["metrics"] == {}
