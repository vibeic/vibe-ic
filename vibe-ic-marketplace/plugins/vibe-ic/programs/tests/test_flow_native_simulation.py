import json
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import flow_engine
from flow_native_adapters import Commands, execute


@pytest.mark.parametrize("case,status", [
    ("zero", "PASS"), ("absent", "NOT_MEASURED"),
    ("failed", "FAIL"), ("low", "FAIL"),
])
def test_native_empty_coverage_population_keeps_real_failures(tmp_path, monkeypatch, case, status):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native functional and coverage simulators are required")
    import verilator_coverage_measure as coverage

    rtl = tmp_path / "unit.v"
    rtl.write_text("module unit(input wire a, output wire z); assign z=~a; endmodule\n")
    tb = tmp_path / "tb_unit.v"
    drive = "" if case == "low" else "a=1; #1; "
    expected = 0 if case == "failed" else 1
    tb.write_text("module tb_unit; reg a; wire z; unit dut(a,z); initial begin a=0; #1; "
                  f"if (z === 1'b{expected}) $display(\"ORACLE_TB_DONE pass=1/1\"); "
                  "else $display(\"ORACLE_TB_DONE pass=0/1\"); "
                  f"{drive}$finish; end endmodule\n")
    if case == "absent":
        monkeypatch.setattr(coverage, "COVERAGE_INSTRUMENTATION_FLAGS", ())
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "rtl": [str(rtl)], "top": "unit", "testbenches": [str(tb)]}, {})
    row = next(item for item in flow_engine.read_json(flow_engine.TABLE)["steps"]
               if item["name"] == "functional_simulation_and_coverage")
    measured = flow_engine.measure(row["checks"], result["metrics"], {}, {"always": True}, tmp_path)
    verdict = flow_engine.evaluate(flow_engine.ToolResult(**result), measured)
    (tmp_path / "native-result.json").write_text(json.dumps({"tool": result, "checks": measured,
                                                            "status": verdict}, indent=2))
    assert verdict == status, (result, measured)
    if case == "absent":
        assert not list((tmp_path / "output").rglob("coverage.dat"))
        assert not any(key.endswith("_points") for key in result["metrics"])
    elif case == "zero":
        assert result["metrics"]["coverage_branch_points"] == 0
        assert "coverage_branch_pct" not in result["metrics"]
        branch = next(item for item in measured if item["metric"] == "coverage_branch_pct")
        assert branch["status"] == "NOT_APPLICABLE" and branch["points"] == 0
        assert branch["value"] is None and branch["limit"] == 70
    elif case == "low":
        assert result["metrics"]["coverage_toggle_points"] > 0
        assert result["metrics"]["coverage_toggle_pct"] < 60
        assert any(item["status"] == "FAIL" for item in measured)
    else:
        assert result["metrics"]["assertion_failures"] == 1


@pytest.mark.parametrize("report, expected", [
    ("complete", "PASS"), ("missing", "NOT_MEASURED"), ("empty", "NOT_MEASURED"),
    ("header-only", "NOT_MEASURED"),
    ("functional-failure", "FAIL"),
    ("missing-coverage-suite", "NOT_MEASURED"),
    ("skipped-coverage-suite", "NOT_MEASURED"),
])
def test_each_cocotb_bench_supplies_coverage(tmp_path, monkeypatch, report, expected):
    if not all(shutil.which(name) for name in
               ("iverilog", "verilator", "verilator_coverage", "cocotb-config")):
        pytest.skip("Native functional and coverage simulators are required")
    import xml.etree.ElementTree as ET
    import flow_native_adapters as adapters

    rtl = tmp_path / "unit.v"
    rtl.write_text("`timescale 1ns/1ps\nmodule unit(input wire a, output wire z); assign z=~a; endmodule\n")
    benches = [tmp_path / name for name in ("tb_first.py", "tb_second.py")]
    for bench in benches:
        wrong = bench == benches[1] and report == "functional-failure"
        bench.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
                         "@cocotb.test()\nasync def check(dut):\n"
                         "    dut.a.value = 0\n    await Timer(1, unit='ns')\n"
                         f"    assert int(dut.z.value) == {0 if wrong else 1}\n")
    run = adapters.cocotb_run

    def run_bench(directory, bench, *args, **kwargs):
        result = run(directory, bench, *args, **kwargs)
        if bench == benches[1] and directory.name == "coverage":
            data = directory / "coverage.dat"
            if report in {"missing", "functional-failure"}:
                data.unlink(missing_ok=True)
            elif report == "empty":
                data.write_text("")
            elif report == "header-only":
                with data.open("rb") as stream:
                    header = stream.readline()
                    assert header.startswith(b"#") and any(line.startswith(b"C ") for line in stream)
                data.write_bytes(header)
            elif report in {"missing-coverage-suite", "skipped-coverage-suite"}:
                assert data.stat().st_size > 0
                junit = directory / "results.xml"
                if report == "missing-coverage-suite":
                    junit.unlink()
                else:
                    tree = ET.parse(junit)
                    case = next(tree.iter("testcase"))
                    ET.SubElement(case, "skipped")
                    tree.write(junit)
        return result

    monkeypatch.setattr(adapters, "cocotb_run", run_bench)
    result = execute(tmp_path, tmp_path / "output", {"adapter": "simulation", "top": "unit",
        "rtl": [str(rtl)], "testbenches": list(map(str, benches))}, {})
    tool = flow_engine.ToolResult(**result)
    row = flow_engine.read_json(flow_engine.TABLE)["steps"][20]
    measured = flow_engine.measure(row["checks"], tool.metrics, {}, {"has_digital": True}, tmp_path)
    assert flow_engine.evaluate(tool, measured) == expected, (tool, measured)
    if report in {"missing", "empty", "header-only", "missing-coverage-suite", "skipped-coverage-suite"}:
        assert tool.metrics["assertion_failures"] == 0
        assert [s["status"] for s in tool.native_steps if s["name"] == "Verilator.Coverage"] == [
            "PASS", "NOT_MEASURED"]
        assert not any(metric.startswith("coverage_") for metric in tool.metrics)


@pytest.mark.parametrize("report, expected", [
    ("complete", "PASS"), ("short", "NOT_MEASURED"), ("wrong_suite", "NOT_MEASURED"),
    ("failing", "FAIL"),
])
def test_cocotb_verdict_requires_the_declared_testcase_report(tmp_path, monkeypatch, report, expected):
    if not all(shutil.which(name) for name in
               ("iverilog", "verilator", "verilator_coverage", "cocotb-config")):
        pytest.skip("Native functional and coverage simulators are required")
    import xml.etree.ElementTree as ET
    import flow_native_adapters as adapters

    rtl = tmp_path / "unit.v"
    rtl.write_text("`timescale 1ns/1ps\nmodule unit(input wire a, output wire z); assign z=~a; endmodule\n")
    bench = tmp_path / "tb_unit.py"
    bench.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
                     "@cocotb.test()\nasync def check(dut):\n"
                     "    dut.a.value = 0\n    await Timer(1, unit='ns')\n"
                     f"    assert int(dut.z.value) == {0 if report == 'failing' else 1}\n")
    run = adapters.cocotb_run

    def run_bench(directory, *args, **kwargs):
        result = run(directory, *args, **kwargs)
        if directory.name == "functional" and report in {"short", "wrong_suite"}:
            path = directory / "results.xml"
            tree = ET.parse(path)
            suite = next(tree.iter("testsuite"))
            case = next(suite.iter("testcase"))
            if report == "short":
                suite.set("tests", "2")
            else:
                case.set("classname", "another_suite")
            tree.write(path)
        return result

    monkeypatch.setattr(adapters, "cocotb_run", run_bench)
    result = execute(tmp_path, tmp_path / "output", {"adapter": "simulation", "top": "unit",
        "rtl": [str(rtl)], "testbenches": [str(bench)]}, {})
    tool = flow_engine.ToolResult(**result)
    row = flow_engine.read_json(flow_engine.TABLE)["steps"][20]
    measured = flow_engine.measure(row["checks"], tool.metrics, {}, {"has_digital": True}, tmp_path)
    assert flow_engine.evaluate(tool, measured) == expected, (tool, measured)


@pytest.mark.parametrize("exit_code", [0, 7])
def test_commands_publish_output_before_the_process_exits(tmp_path, exit_code):
    release = tmp_path / "release"
    code = ("import pathlib,sys,time; "
            "sys.stdout.write('native output\\r\\n'); sys.stdout.flush(); "
            "sys.stderr.write('native diagnostic\\r'); sys.stderr.flush(); "
            "release=pathlib.Path(sys.argv[1]); "
            "exec('while not release.exists(): time.sleep(0.01)'); "
            "sys.exit(int(sys.argv[2]))")
    commands = Commands(tmp_path)
    log = tmp_path / "command_1.log"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(commands.run, [sys.executable, "-c", code, release, exit_code])
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not pending.done():
                if log.is_file() and all(word in log.read_text() for word in ("native output", "native diagnostic")):
                    break
                time.sleep(0.01)
            assert not pending.done()
            assert log.is_file()
            assert "native output" in log.read_text()
            assert "native diagnostic" in log.read_text()
        finally:
            release.touch()
            completed = pending.result(timeout=5)
    assert completed.returncode == exit_code
    assert completed.stdout == "native output\n"
    assert completed.stderr == "native diagnostic\n"
    assert commands.records == [{"command": list(map(str, completed.args)),
                                 "exit_code": exit_code, "log": str(log),
                                 "seconds": commands.seconds}]
    assert commands.seconds > 0


def test_missing_command_does_not_publish_a_run(tmp_path):
    commands = Commands(tmp_path)
    assert commands.run([tmp_path / "missing_executable"]) is None
    assert commands.records == []
    assert not (tmp_path / "command_1.log").exists()
    assert commands.result()["ran"] is False


@pytest.mark.parametrize("context", ["synthesis_guard", "translate_off", "engine_define", "selected_generate", "mixed_generate"])
def test_hdl_binding_uses_the_simulators_selected_context(tmp_path, context):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native functional and coverage simulators are required")
    rtl = tmp_path / "core.sv"
    rtl.write_text("`timescale 1ns/1ps\nmodule core #(parameter WIDTH=3, EXTRA=1)"
        "(input wire [WIDTH-1:0] a, output wire [WIDTH-1:0] z); assign z=~a; endmodule\n")
    headers = {
        "synthesis_guard": "`ifndef SYNTHESIS\n#(parameter WIDTH=3)\n`endif",
        "translate_off": "#(\n// synopsys translate_off\nparameter WIDTH=3\n// synopsys translate_on\n)",
        "engine_define": "#(\n`ifdef __ICARUS__\nparameter WIDTH=3\n`elsif VERILATOR\nparameter WIDTH=3\n`else\nparameter OTHER=3\n`endif\n)",
        "selected_generate": "#(parameter WIDTH=3)",
        "mixed_generate": "#(parameter WIDTH=3)",
    }
    if context in {"selected_generate", "mixed_generate"}:
        body = ("generate if(WIDTH==9) begin core #(.WIDTH(WIDTH)) dut(a,z); end "
                "else begin missing_default dut(a,z); end endgenerate\n")
    else:
        body = "core #(.WIDTH(WIDTH)) dut(a,z);\n"
    bench = tmp_path / "tb_core.sv"
    bench.write_text("`timescale 1ns/1ps\nmodule tb_core\n" + headers[context] + ";\n"
        "reg [8:0] a=0; wire [8:0] z;\n" + body
        + 'initial begin #1; if(z!==511) $fatal(1,"selected binding lost");\n'
        + 'a=511; #1; if(z!==0) $fatal(1,"function changed");\n'
        + '$display("ORACLE_TB_DONE pass=2/2"); $finish; end endmodule\n')
    overrides = tmp_path / "work/flow/native_overrides.json"
    overrides.parent.mkdir(parents=True)
    bindings = ["WIDTH=9", *(["EXTRA=1"] if context == "mixed_generate" else [])]
    overrides.write_text(json.dumps({"SYNTH_PARAMETERS": bindings}))
    original = bench.read_bytes()
    result = execute(tmp_path, tmp_path / "output", {"adapter": "simulation", "rtl": [str(rtl)],
        "top": "core", "testbenches": [str(bench)]}, {})
    assert flow_engine.evaluate(flow_engine.ToolResult(**result), []) == "PASS", result
    assert result["metrics"]["assertion_failures"] == 0
    assert all(row["status"] == "PASS" for row in result["native_steps"])
    assert bench.read_bytes() == original


@pytest.mark.parametrize("failure,exit_code", [("missing_module", 2), ("wrong_function", 1)])
def test_hdl_root_binding_retry_preserves_native_failures(tmp_path, failure, exit_code):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native functional and coverage simulators are required")
    rtl = tmp_path / "core.v"
    rtl.write_text("module core #(parameter WIDTH=3, EXTRA=1)(output wire [WIDTH-1:0] q); assign q=~0; endmodule\n")
    instance = ("missing_actual dut(q);" if failure == "missing_module"
                else "core #(.WIDTH(WIDTH)) dut(q);")
    bench = tmp_path / "tb_core.v"
    bench.write_text("module tb_core #(parameter WIDTH=3); wire [8:0] q;\n" + instance
        + '\ninitial begin #1; if(q!==0) $fatal(1,"function mismatch");\n'
        + '$display("ORACLE_TB_DONE pass=1/1"); $finish; end endmodule\n')
    overrides = tmp_path / "work/flow/native_overrides.json"
    overrides.parent.mkdir(parents=True)
    overrides.write_text('{"SYNTH_PARAMETERS":["WIDTH=9","EXTRA=1"]}')
    result = execute(tmp_path, tmp_path / "output", {"adapter": "simulation", "rtl": [str(rtl)],
        "top": "core", "testbenches": [str(bench)]}, {})
    assert flow_engine.evaluate(flow_engine.ToolResult(**result), []) == "FAIL", result
    assert result["exit_code"] == exit_code, result
    functional = next(row for row in result["native_steps"] if row["name"] == "Icarus.Functional")
    assert functional["status"] == "FAIL" and functional["exit_code"] == exit_code


@pytest.mark.parametrize("language,outcome,status", [
    ("verilog", "pass", "PASS"), ("verilog", "fail", "FAIL"),
    ("python", "pass", "PASS"), ("python", "fail", "FAIL"),
    ("python", "skip", "NOT_MEASURED"),
])
def test_functional_simulation_uses_a_frontend_that_elaborates_the_source(
        tmp_path, monkeypatch, language, outcome, status):
    if not all(shutil.which(name) for name in ("iverilog", "verilator", "verilator_coverage", "cocotb-config")):
        pytest.skip("Native functional and coverage simulators are required")
    completed = []
    run = Commands.run

    def record_run(self, argv, *args, **kwargs):
        icarus = Path(argv[0]).name == "iverilog" or (
            Path(argv[0]).name == "make" and "-f" in argv
            and "SIM = icarus\n" in Path(argv[argv.index("-f") + 1]).read_text())
        result = run(self, argv, *args, **kwargs)
        if result is not None and icarus:
            completed.append(result)
        return result

    monkeypatch.setattr(Commands, "run", record_run)
    package = tmp_path / "unit_pkg.sv"
    package.write_text("package unit_pkg; typedef struct packed {logic bit_value;} value_t; "
        "parameter value_t MASK = '{bit_value:1'b1}; endpackage\n")
    rtl = tmp_path / "unit.sv"
    rtl.write_text("`timescale 1ns/1ps\nmodule unit import unit_pkg::*; "
                   "(input wire a, output wire z); assign z=a^MASK.bit_value; endmodule\n")
    expected = 0 if outcome == "fail" else 1
    tb = tmp_path / ("tb_unit.py" if language == "python" else "tb_unit.v")
    if language == "python":
        tb.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
            f"@cocotb.test(skip={outcome == 'skip'})\n"
            "async def check(dut):\n    dut.a.value=0\n    await Timer(1, unit='ns')\n"
            f"    assert int(dut.z.value)=={expected}\n")
    else:
        tb.write_text("`timescale 1ns/1ps\nmodule tb_unit; reg a; wire z; unit dut(a,z); "
            "initial begin a=0; #1; "
            f"if (z === 1'b{expected}) $display(\"ORACLE_TB_DONE pass=1/1\"); "
            "else $display(\"ORACLE_TB_DONE pass=0/1\"); $finish; end endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {"adapter": "simulation", "top": "unit",
        "rtl": [str(package), str(rtl)], "testbenches": [str(tb)]}, {})
    functional = next(row for row in result["native_steps"] if row["name"] == "Verilator.Functional")
    assert functional["ran"] and functional["status"] == status, result
    if outcome == "skip":
        assert "assertion_failures" not in result["metrics"], result
    else:
        assert result["metrics"]["assertion_failures"] == (outcome == "fail"), result
    if outcome == "pass":
        assert result["exit_code"] == 0, result
    measured = [{"status": status}]
    assert flow_engine.evaluate(flow_engine.ToolResult(**result), measured) == status, result
    logs = "\n".join(Path(path).read_text(errors="replace") for path in result["reports"]
                     if str(path).endswith(".log"))
    assert completed and all(item.returncode != 0 for item in completed)
    for item in completed:
        assert str(rtl) in item.stdout + item.stderr
        assert item.stderr.strip()
        assert all(line in logs for line in item.stderr.splitlines())


@pytest.mark.parametrize("outcome,status", [("pass", "PASS"), ("fail", "FAIL"), ("skip", "NOT_MEASURED")])
def test_declared_runtime_supplies_cocotb_without_host_tools(tmp_path, outcome, status):
    if not (os.environ.get("EDA_CONTAINER") or os.environ.get("VIBEIC_EDA_CONTAINER")) or not shutil.which("docker"):
        pytest.skip("An existing declared tool container with this source and temporary directory mounted is required")
    if shutil.which("cocotb-config"):
        pytest.skip("This regression exercises a host without cocotb")
    rtl = tmp_path / "unit.v"
    rtl.write_text("`timescale 1ns/1ps\nmodule unit(input wire a, output wire z); assign z=~a; endmodule\n")
    tb = tmp_path / "tb_unit.py"
    tb.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
                  f"@cocotb.test(skip={outcome == 'skip'})\n"
                  "async def check(dut):\n    dut.a.value=0\n    await Timer(1, unit='ns')\n"
                  f"    assert int(dut.z.value)=={0 if outcome == 'fail' else 1}\n")
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "rtl": [str(rtl)], "top": "unit", "testbenches": [str(tb)]}, {})
    functional = next(row for row in result["native_steps"] if row["name"] == "Icarus.Functional")
    assert functional["ran"]
    assert functional["status"] == status
    assert all(Path(path).is_file() for path in result["reports"])
    logs = "\n".join(Path(path).read_text(errors="replace") for path in result["reports"]
                     if str(path).endswith(".log"))
    assert "cocotb" in logs
    if outcome == "skip":
        assert "assertion_failures" not in result["metrics"]
    else:
        assert result["metrics"]["assertion_failures"] == (1 if outcome == "fail" else 0)
        assert bool(result["exit_code"]) == (outcome == "fail")


@pytest.mark.parametrize("chip", [
    False, True, pytest.param("retained", id="retained_chip_metadata"),
    pytest.param("incomplete_native", id="incomplete_native_metadata"),
    pytest.param("malformed_legacy", id="malformed_legacy_metadata"),
])
@pytest.mark.parametrize("clock_style", ["constant", "unsupported"])
def test_cocotb_gls_drives_declared_inputs_through_native_interconnect(tmp_path, chip, clock_style):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config", "make")):
        pytest.skip("Native Icarus, cocotb and make are required")
    from flow_native_verification import gls

    project, directory = tmp_path / "project", tmp_path / "run"
    project.mkdir()
    directory.mkdir()
    model = project / "pads.v"
    model.write_text("`timescale 1ns/1ps\n"
        "module input_pad(PAD,Y); inout PAD; output Y; assign Y=PAD;\n"
        "specify (PAD=>Y)=(0,0); endspecify endmodule\n"
        "module output_pad(A,PAD); input A; inout PAD; assign PAD=A;\n"
        "specify (A=>PAD)=(0,0); endspecify endmodule\n")
    top = "chip_unit" if chip is True else "unit"
    header = "pad_clk,pad_data,pad_io,pad_result"
    directions = ("inout pad_clk,pad_data,pad_io,pad_result;\n" if chip is True else
                  "input pad_clk,pad_data; inout pad_io; output pad_result;\n")
    body = ("wire clock_net,data_net,result_net;\n"
            "input_pad clock_input(.PAD(pad_clk),.Y(clock_net));\n"
            "input_pad data_input(.PAD(pad_data),.Y(data_net));\n"
            "output_pad result_output(.A(result_net),.PAD(pad_result));\n")
    netlist = project / "netlist.v"
    netlist.write_text(f"module {top}({header});\n" + directions + body
                       + "assign result_net=data_net;\nendmodule\n")
    if chip is True or chip == "retained":
        rtl = project / "core.v"
        rtl.write_text("module core_unit(clk,data,io,result); input clk,data; inout io; output result; "
                       "assign result=data; endmodule\n")
        preparation = project / "work/flow/chip"
        preparation.mkdir(parents=True)
        chip_top = "retained_chip" if chip == "retained" else top
        (preparation / "config.json").write_text(json.dumps({
            "DESIGN_NAME": chip_top, "VERILOG_FILES": [str(rtl)]}))
        prepared = {
            "pads": {
                "clock_input": {"core_pin": "Y", "terminal": "PAD"},
                "data_input": {"core_pin": "Y", "terminal": "PAD"},
                "result_output": {"core_pin": "A", "terminal": "PAD"}},
            "ports": [{"name": name, "width": 1, "direction": direction}
                      for name, direction in [("clk", "input"), ("data", "input"),
                                              ("io", "inout"), ("result", "output")]]}
        if chip is True:
            prepared["port_map"] = {"clk": "pad_clk", "data": "pad_data", "io": "pad_io", "result": "pad_result"}
        (preparation / "preparation.json").write_text(json.dumps(prepared))
        (preparation / "wrapper.v").write_text(f"module {chip_top}({header});\n" + directions + body
            + "core_unit u_core(.clk(clock_net),.data(data_net),.io(pad_io),.result(result_net));\n"
            "endmodule\n")
    elif chip == "incomplete_native":
        preparation = project / "work/flow/chip"
        preparation.mkdir(parents=True)
        (preparation / "preparation.json").write_text("{}\n")
    elif chip == "malformed_legacy":
        from sdf_gate_sim import CHIP_TOP_RECORD_REL
        record = project / CHIP_TOP_RECORD_REL
        record.parent.mkdir(parents=True)
        record.write_text("{unreadable legacy record\n")
    sdf = project / "timing.sdf"
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "' + top + '") '
        '(DIVIDER /) (TIMESCALE 1ns)\n'
        '(CELL (CELLTYPE "' + top + '") (INSTANCE) (DELAY (ABSOLUTE\n'
        '(INTERCONNECT pad_clk clock_input/PAD (0.1:0.1:0.1))\n'
        '(INTERCONNECT pad_data data_input/PAD (0.1:0.1:0.1)))))\n'
        '(CELL (CELLTYPE "input_pad") (INSTANCE clock_input))\n'
        '(CELL (CELLTYPE "input_pad") (INSTANCE data_input))\n'
        '(CELL (CELLTYPE "output_pad") (INSTANCE result_output)))\n')
    sdc = project / "clock.sdc"
    sdc.write_text("set_units -time ns\ncreate_clock -period 25.9 [get_ports pad_clk]\n")
    bench = project / "tb_boundary.py"
    period = "PERIOD_NS" if clock_style == "constant" else "10"
    expected_ps = 25900 if clock_style == "constant" else 10000
    bench.write_text("import cocotb\nfrom cocotb.clock import Clock\n"
        "from cocotb.triggers import RisingEdge, Timer\n"
        "from cocotb.utils import get_sim_time\nPERIOD_NS=10\n"
        "@cocotb.test()\nasync def check(dut):\n"
        "    dut.pad_data.value=0\n"
        f"    cocotb.start_soon(Clock(dut.pad_clk, {period}, unit='ns').start())\n"
        "    await RisingEdge(dut.pad_clk)\n    first=get_sim_time(unit='ps')\n"
        "    await RisingEdge(dut.pad_clk)\n    measured=get_sim_time(unit='ps')-first\n"
        "    print(f'BOUNDARY_CLOCK_PS={measured}', flush=True)\n"
        f"    assert measured=={expected_ps}\n"
        "    for value in (0,1,0):\n        dut.pad_data.value=value\n"
        "        await Timer(2,unit='ns')\n        assert int(dut.pad_result.value)==value\n"
        "    assert str(dut.pad_io.value).lower()=='z'\n")
    original = bench.read_bytes()
    result = gls(project, directory, {"testbenches": [str(bench)]}, Commands(directory),
                 state={"nl": str(netlist), "sdf": {"nom_tt": str(sdf)}, "sdc": str(sdc)},
                 config={"DESIGN_NAME": top, "PAD_VERILOG_MODELS": [str(model)]})
    row, = result["native_steps"]
    assert row["status"] == ("PASS" if clock_style == "constant" else "NOT_MEASURED"), result
    assert row["sdf_errors"] == 0 and row["sdf_delays_applied"] == 2, result
    assert row["failures"] == 0, result
    assert set(row["input_driver_bridges"]) == {"pad_clk", "pad_data"}
    emitted = (directory / "corner_1/annotation.v").read_text()
    assert "reg pad_clk;" in emitted and "reg pad_data;" in emitted
    assert "tri pad_io;" in emitted
    assert ("tri pad_result;" if chip is True else "wire pad_result;") in emitted
    if chip is not True:
        assert "dut_binding" not in row
    assert bench.read_bytes() == original
    logs = "\n".join(Path(path).read_text(errors="replace") for path in result["reports"]
                     if str(path).endswith(".log"))
    assert f"BOUNDARY_CLOCK_PS={expected_ps}" in logs, logs
    assert "Could not find intermodpath!" not in logs, logs
    assert ("COCOTB_CLOCK_UNBOUND:" in logs) == (clock_style == "unsupported")
    if clock_style == "unsupported":
        assert "gls_failures" not in result["metrics"]


@pytest.mark.parametrize("case,qualified", [
    ("regular", True), ("initial_unknown", True), ("duplicate", False),
    ("conflicting", False), ("unknown", False), ("irregular", False),
    ("insufficient", False), ("wrong_scope", False), ("bus", False),
    ("stopped_tail", False), ("deadline_tail", False), ("valid_tail", True),
    ("body_limit", False), ("multiline_limit", False), ("interrupted", False),
    ("native_warning", False), ("truncated_after_cycles", False), ("stale_end", False),
    ("missing_end", False), ("empty_end", False), ("nan_end", False), ("duplicate_end", False),
])
def test_gls_clock_period_observation_keeps_native_trace_limits(tmp_path, case, qualified):
    from flow_native_verification import _observe_gls_clocks

    trace = tmp_path / "clocks.vcd"
    scope = "elsewhere" if case == "wrong_scope" else "dut"
    width = 2 if case == "bus" else 1
    changes = "#0\n0!\n#12950\n1!\n#25900\n0!\n#38850\n1!\n#51800\n0!\n"
    if case == "initial_unknown":
        changes = "#0\nx!\n" + changes.replace("#0\n", "#1\n", 1)
    elif case == "duplicate":
        changes = changes.replace("#12950\n1!", "#12950\n1!\n1!")
    elif case == "conflicting":
        changes = changes.replace("#12950\n1!", "#12950\n0!\n1!")
    elif case == "unknown":
        changes = changes.replace("#25900\n0!", "#25900\nx!")
    elif case == "irregular":
        changes = changes.replace("#38850", "#38851")
    elif case == "insufficient":
        changes = "#0\n0!\n#12950\n1!\n#25900\n0!\n"
    elif case == "stopped_tail":
        changes += "#777000\n"
    elif case == "deadline_tail":
        changes += "#64750\n"
    elif case == "valid_tail":
        changes += "#60000\n"
    elif case == "body_limit":
        changes += "$comment Dump file limit (1000 bytes) exceeded. $end\n"
    elif case == "multiline_limit":
        changes += "$comment\nDump file\nlimit (1000 bytes) exceeded.\n$end\n"
    elif case == "interrupted":
        changes += "$dumpoff\n$end\n"
    trace.write_text("$timescale 1ps $end\n$scope module flow_sdf_tb $end\n"
        f"$scope module {scope} $end\n$var wire {width} ! tick_pad $end\n"
        "$upscope $end\n$upscope $end\n$enddefinitions $end\n" + changes)
    end_tick = [line[1:] for line in changes.splitlines() if line.startswith("#")][-1]
    diagnostics = f"VIBEIC_ACTIVITY_END_S={end_tick}e-12\n"
    diagnostics = {
        "native_warning": diagnostics + "VCD warning: skipping signal tick_pad",
        "truncated_after_cycles": "VIBEIC_ACTIVITY_END_S=60000e-12\n",
        "stale_end": "VIBEIC_ACTIVITY_END_S=51000e-12\n",
        "missing_end": "",
        "empty_end": "VIBEIC_ACTIVITY_END_S=\n",
        "nan_end": "VIBEIC_ACTIVITY_END_S=NaN\n",
        "duplicate_end": diagnostics * 2,
    }.get(case, diagnostics)
    observed = _observe_gls_clocks(trace, {"tick_pad": 25.9e-9}, diagnostics)
    assert observed["qualified"] is qualified, observed
    assert "native VCD resolution" in observed["detail"]
    if qualified:
        assert observed["clocks"]["tick_pad"]["rise_periods"] == 1
        assert observed["clocks"]["tick_pad"]["fall_periods"] == 1
        assert observed["tick_seconds"] == "1E-12"


@pytest.mark.parametrize("case,qualified", [
    ("native_windows", True), ("stop_on_expected_edge", True), ("float_report_boundary", True),
    ("bad_second_period", False), ("stopped_second_clock", False), ("absent_second_clock", False),
    ("one_tick_wrong_period", False), ("truncated_before_report_stop", False), ("missing_test_bounds", False),
])
def test_gls_clock_observation_native_test_intervals(tmp_path, case, qualified):
    from flow_native_verification import _observe_gls_clocks
    import xml.etree.ElementTree as ET

    events = [(0, "0"), (5, "1"), (10, "0"), (15, "1"), (20, "0"), (25, "1")]
    second = [(31, "0"), (36, "1"), (41, "0"), (46, "1"), (51, "0"),
              (56, "1"), (61, "0"), (66, "1"), (71, "0")]
    if case == "bad_second_period":
        second = [(31 + 4 * i, str(i % 2)) for i in range(11)]
    elif case == "one_tick_wrong_period":
        second = [(31, "0"), (36, "1"), (42, "0"), (47, "1"), (53, "0"),
                  (58, "1"), (64, "0"), (69, "1")]
    elif case == "stopped_second_clock":
        second = second[:5]
    elif case == "absent_second_clock":
        second = []
    elif case == "truncated_before_report_stop":
        second = second[:7]
    stop = 71 if case == "stop_on_expected_edge" else 74
    final = 63 if case == "truncated_before_report_stop" else stop + 1
    trace = tmp_path / "native.vcd"
    trace.write_text("$timescale 1ps $end\n$scope module flow_sdf_tb $end\n"
        "$scope module dut $end\n$var wire 1 ! tick_pad $end\n"
        "$upscope $end\n$upscope $end\n$enddefinitions $end\n"
        + "".join(f"#{t}\n{v}!\n" for t, v in events + second) + f"#{final}\n")
    suite = ET.Element("testsuite", tests="2", failures="0", skipped="0", errors="0")
    intervals = [("0", "0.03", "0.03"), ("0.031", str(stop / 1000), str((stop - 31) / 1000))]
    if case == "float_report_boundary":
        intervals = [("0", "0.030000000000000002", "0.029999999999999999"),
                     ("0.031000000000000004", "0.07400000000000001", "0.043000000000000004")]
    for index, (start, end, duration) in enumerate(intervals):
        props = ET.SubElement(ET.SubElement(suite, "testcase", classname="own", name=str(index)), "properties")
        for key, value in [("sim_time_unit", "ns"), ("sim_time_start", start),
                           ("sim_time_stop", end), ("sim_time_duration", duration)]:
            if case == "missing_test_bounds" and index == 1 and key == "sim_time_stop":
                continue
            ET.SubElement(props, "property", name=key, value=value)
    native_xml = tmp_path / "results.xml"
    ET.ElementTree(suite).write(native_xml)
    observed = _observe_gls_clocks(trace, {"tick_pad": 1e-11}, results_xml=native_xml)
    assert observed["qualified"] is qualified, observed


@pytest.mark.parametrize("case,status", [("correct", "PASS"), ("incorrect", "NOT_MEASURED"),
                                         ("absent", "NOT_MEASURED"), ("stopped", "NOT_MEASURED"),
                                         ("restart", "PASS"), ("restart_incorrect", "NOT_MEASURED"),
                                         ("restart_stopped", "NOT_MEASURED")])
def test_cocotb_gls_observes_unbound_clock_in_the_existing_replay(tmp_path, case, status):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config", "make")):
        pytest.skip("Native Icarus, cocotb and make are required")
    from flow_native_verification import gls
    import gzip

    project, directory = tmp_path / "project", tmp_path / "run"
    project.mkdir()
    directory.mkdir()
    model = project / "model.v"
    model.write_text("`timescale 1ns/1ps\nmodule delay_cell(input A,output Y); buf drive(Y,A); "
                     "specify (A=>Y)=(1,1); endspecify endmodule\n")
    netlist = project / "netlist.v"
    netlist.write_text("module unit(tick_pad,a,y); input tick_pad,a; output y;\n"
                       "delay_cell gate(.A(a),.Y(y));\nendmodule\n")
    sdf = project / "timing.sdf"
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (DIVIDER /) (TIMESCALE 1ns)\n'
        '(CELL (CELLTYPE "unit") (INSTANCE) '
        '(DELAY (ABSOLUTE (INTERCONNECT a gate/A (1:1:1)))))\n'
        '(CELL (CELLTYPE "delay_cell") (INSTANCE gate) '
        '(DELAY (ABSOLUTE (IOPATH A Y (1:1:1) (1:1:1))))))\n')
    sdc = project / "clock.sdc"
    sdc.write_text("set_units -time ns\ncreate_clock -period 25.9 [get_ports tick_pad]\n")
    bench = project / "tb_observed_clock.py"
    half_ns = 12.95 if case in {"correct", "stopped"} or case.startswith("restart") else 5
    cycles = 4 if case == "stopped" else 100
    drive = ("" if case == "absent" else
             f"    cocotb.start_soon(drive(dut.tick_pad, {half_ns}, {cycles}))\n"
             "    await RisingEdge(dut.tick_pad)\n    first=get_sim_time(unit='ps')\n"
             "    await RisingEdge(dut.tick_pad)\n"
             f"    assert get_sim_time(unit='ps')-first=={25900 if half_ns == 12.95 else 10000}\n")
    body = ("    dut.tick_pad.value=0\n    dut.a.value=0\n" + drive
        + "    await Timer(85,unit='ns')\n"
        "    for value in (0,1,0):\n        dut.a.value=value\n"
        "        await Timer(3,unit='ns')\n        assert int(dut.y.value)==value\n")
    bench.write_text("import cocotb\nfrom cocotb.triggers import RisingEdge, Timer\n"
        "from cocotb.utils import get_sim_time\n"
        "async def drive(pin, half_ns, cycles):\n    for _ in range(cycles):\n        pin.value=0\n"
        "        await Timer(half_ns,unit='ns')\n        pin.value=1\n"
        "        await Timer(half_ns,unit='ns')\n"
        "@cocotb.test()\nasync def check(dut):\n" + body)
    if case.startswith("restart"):
        second = body
        if case == "restart_incorrect":
            second = second.replace("12.95, 100", "5, 100").replace("==25900", "==10000")
        elif case == "restart_stopped":
            second = second.replace("12.95, 100", "12.95, 4")
        bench.write_text(bench.read_text() + "\n@cocotb.test()\nasync def check_again(dut):\n" + second)
    original = bench.read_bytes()
    commands = Commands(directory)
    result = gls(project, directory, {"testbenches": [str(bench)], "corners": "all"}, commands,
        state={"nl": str(netlist), "sdf": {"nom_a": str(sdf), "nom_b": str(sdf)}, "sdc": str(sdc)},
        config={"DESIGN_NAME": "unit", "CELL_VERILOG_MODELS": [str(model)]})
    assert [row["status"] for row in result["native_steps"]] == [status, status], result
    assert result["metrics"]["sdf_annotation_errors"] == 0
    assert all(row["sdf_delays_applied"] > 0 for row in result["native_steps"]), result
    assert all(row["failures"] == 0 for row in result["native_steps"]), result
    assert all(row["clock_observation"]["qualified"] == (case in {"correct", "restart"})
               for row in result["native_steps"]), result
    assert bench.read_bytes() == original
    assert sum(record["command"][-1] == "build/sim.vvp" for record in commands.records) == 1
    for path in (directory / "corner_1", directory / "corner_2"):
        emitted = (path / "annotation.v").read_text()
        assert "`timescale" not in emitted
        assert '$dumpfile("flow_clocks.vcd")' in emitted
        assert "$dumpvars(0, dut.\\tick_pad );" in emitted
        assert not (path / "flow_clocks.vcd").exists()
        with gzip.open(path / "flow_clocks.vcd.gz", "rt") as stream:
            variables = [line.split()[4] for line in stream if line.lstrip().startswith("$var")]
        assert variables == ["tick_pad"]


@pytest.mark.parametrize("four_state,failures", [(True, 0), (False, 1)])
def test_icarus_result_judges_functional_checks_when_exit_is_zero(tmp_path, four_state, failures):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native Icarus and Verilator tools are required")
    rtl = tmp_path / "unit.v"
    rtl.write_text("module unit(input wire a, output wire z); assign z = ~a; endmodule\n")
    tb = tmp_path / "tb_unit.v"
    condition = "a === 1'bx" if four_state else "z === 1'b1"
    tb.write_text("module tb_unit; reg a; wire z; unit dut(a,z); initial begin "
                  "a=0; #1; a=1; #1; a=1'bx; #1; "
                  f"if ({condition}) $display(\"ORACLE_TB_DONE pass=1/1\"); "
                  "else $display(\"ORACLE_TB_DONE pass=0/1\"); $finish; end endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "rtl": [str(rtl)], "top": "unit", "testbenches": [str(tb)]}, {})
    assert result["metrics"]["assertion_failures"] == failures
    logs = [Path(path).read_text(errors="replace") for path in result["reports"] if path.endswith(".log")]
    assert any("ORACLE_TB_DONE pass=0/1" in text for text in logs)
    assert result["native_steps"][0]["name"] == "Icarus.Functional"
    measured = [{"status": "PASS" if failures == 0 else "FAIL"}]
    assert flow_engine.evaluate(flow_engine.ToolResult(**result), measured) == ("PASS" if failures == 0 else "FAIL")


@pytest.mark.parametrize("different", [False, True])
def test_declared_scenarios_run_beside_existing_sample_bench(tmp_path, different):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native Icarus and Verilator tools are required")
    from test_serial_parallel_declared_function_oracle import _declared_scenario_project
    import arith_oracle_tb_gen as arithmetic

    project = tmp_path / "design"
    cases = _declared_scenario_project(project, mode="wrong_product" if different else "good")
    cases[1].update(name="random_pairs", stimulus="At least 10000 random operand pairs",
                    coverage_scope="At least 10000 random operand pairs")
    docs = project / "phase1/generated_docs/L10_TEST_CASES.json"
    docs.write_text(json.dumps({"test_cases": cases}))
    sample, code = arithmetic.generate(project, "digital_arithmetic_primitive")
    assert code == 0 and sample["vector_count"] == 28
    tool = {"adapter": "simulation"}
    if not different:
        tool["testbenches"] = [sample["tb"]]
    result = execute(project, project / "output", tool, {})
    logs = "\n".join(Path(path).read_text(errors="replace") for path in result["reports"]
                     if str(path).endswith(".log"))
    assert "ARITH_SCENARIO_DONE transactions=10000 comparisons=80000" in logs
    assert "ARITH_SCENARIO_DONE transactions=9 comparisons=72" in logs
    assert "ARITH_SCENARIO_DONE transactions=180 comparisons=1440" in logs
    statuses = [row["status"] for row in result["native_steps"] if row["name"] == "Icarus.Functional"]
    assert len(statuses) == 4
    assert set(statuses) == ({"FAIL"} if different else {"PASS"})
    if different:
        assert result["exit_code"] != 0
    else:
        assert result["metrics"]["assertion_failures"] == 0
        assert result["exit_code"] == 0


def test_unresolved_declared_scenario_does_not_use_sample_success(tmp_path):
    from test_serial_parallel_declared_function_oracle import _public_scenario_input
    import arith_oracle_tb_gen as arithmetic

    project, _ = _public_scenario_input(tmp_path, "Consecutive transactions", choices=False)
    _, code = arithmetic.generate(project, "digital_arithmetic_primitive")
    assert code == 0
    result = execute(project, project / "output", {"adapter": "simulation"}, {})
    assert result["metrics"] == {}
    assert not result["ran"]
    assert "transaction_rearm" in result["detail"]


def test_adding_an_idle_bench_does_not_reduce_design_coverage(tmp_path):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native Icarus and Verilator tools are required")
    rtl = tmp_path / "unit.v"
    rtl.write_text("module unit(input wire [1:0] a, output reg [1:0] z); "
                   "always @* if (a[0]) z = ~a; else z = a; endmodule\n")
    active = tmp_path / "tb_active.v"
    active.write_text("module tb_active; reg [1:0] a; wire [1:0] z; unit dut(a,z); "
                      "initial begin a=0; #1; a=1; #1; a=2; #1; a=3; #1; a=0; #1; "
                      "$display(\"ORACLE_TB_DONE pass=1/1\"); $finish; end endmodule\n")
    idle = tmp_path / "tb_idle.v"
    idle.write_text("module tb_idle; reg [1:0] a=0; wire [1:0] z; unit dut(a,z); "
                    "initial begin #5; $display(\"ORACLE_TB_DONE pass=1/1\"); "
                    "$finish; end endmodule\n")
    tool = {"adapter": "simulation", "rtl": [str(rtl)], "top": "unit"}
    single = execute(tmp_path, tmp_path / "single", {**tool, "testbenches": [str(active)]}, {})
    suite = execute(tmp_path, tmp_path / "suite", {
        **tool, "testbenches": [str(active), str(idle)]}, {})
    assert single["metrics"]["assertion_failures"] == suite["metrics"]["assertion_failures"] == 0
    for category in ("line", "toggle", "branch"):
        metric = f"coverage_{category}_pct"
        assert single["metrics"][metric] > 0
        assert suite["metrics"][metric] >= single["metrics"][metric]


def debug_counter(project, *, different=False):
    rtl = project / "phase2/stage1/rtl/counter_unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module counter_unit(input clk, reset_n, output reg [3:0] count);\n"
                   "always @(posedge clk) if(!reset_n) count<=0; "
                   f"else count<=count+{2 if different else 1}; endmodule\n")
    return rtl


@pytest.mark.parametrize("clocked", [False, True])
def test_debug_interface_without_documents_issues_the_normal_model_handoff(tmp_path, clocked):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    if clocked:
        rtl = debug_counter(tmp_path)
    else:
        rtl = tmp_path / "phase2/stage1/rtl/counter_unit.v"
        rtl.parent.mkdir(parents=True)
        rtl.write_text("module counter_unit(output [3:0] count); assign count=4'd7; endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "rtl": [str(rtl)], "top": "counter_unit"}, {})
    assert "requires its reference model" in result["detail"], result
    assert result["metrics"] == {} and not result["ran"]
    report_path = tmp_path / "reports/phase2/gates/professional_tb.json"
    report = json.loads(report_path.read_text())
    assert report["status"] == "INCOMPLETE"
    assert report["reference_model_tier"] == "hook_unfilled"
    handoff = report["reference_model_handoff"]
    assert handoff["status"] == "REQUIRED" and handoff["fallback_skill"] == "testbench-gen"
    assert Path(handoff["artifact_path"]).parent.is_dir()
    assert (Path(handoff["artifact_path"]).parent / "tb_counter_unit.py").is_file()
    assert str(report_path) in result["reports"]


def test_incomplete_arithmetic_producer_keeps_its_normal_handoff(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "top_module": "logic_unit", "ic_class": "digital_arithmetic_primitive", "top_ports": [
            {"name": name, "direction": direction, "width": 4}
            for name, direction in (("a", "input"), ("b", "input"), ("y", "output"))]}))
    rtl = tmp_path / "phase2/stage1/rtl/logic_unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module logic_unit(input [3:0] a,b, output [3:0] y); assign y=a&b; endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "rtl": [str(rtl)], "top": "logic_unit"}, {})
    assert "requires its reference model" in result["detail"], result
    assert result["metrics"] == {} and not result["ran"]
    report = json.loads((tmp_path / "reports/phase2/gates/professional_tb.json").read_text())
    assert report["reference_model_tier"] == "hook_unfilled"
    assert report["reference_model_handoff"]["status"] == "REQUIRED"
    assert Path(report["reference_model_handoff"]["artifact_path"]).parent.is_dir()


@pytest.mark.parametrize("different", [False, True])
def test_debug_reference_model_is_consumed_without_changing_the_rtl(tmp_path, different):
    if not all(shutil.which(name) for name in ("yosys", "iverilog", "vvp", "cocotb-config", "verilator")):
        pytest.skip("Native Yosys, Icarus, cocotb and Verilator are required")
    rtl = debug_counter(tmp_path, different=different)
    tool = {"adapter": "simulation", "rtl": [str(rtl)], "top": "counter_unit"}
    first = execute(tmp_path, tmp_path / "first", tool, {})
    assert "requires its reference model" in first["detail"], first
    report_path = tmp_path / "reports/phase2/gates/professional_tb.json"
    handoff = json.loads(report_path.read_text())["reference_model_handoff"]
    expert = Path(handoff["artifact_path"])
    expert.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
        "@cocotb.test()\nasync def counter_behavior(dut):\n"
        "    dut.clk.value=0\n    dut.reset_n.value=0\n    await Timer(1,unit='ns')\n"
        "    dut.clk.value=1\n    await Timer(1,unit='ns')\n    assert int(dut.count.value)==0\n"
        "    dut.clk.value=0\n    dut.reset_n.value=1\n    await Timer(1,unit='ns')\n"
        "    for expected in range(1,4):\n        dut.clk.value=1\n        await Timer(1,unit='ns')\n"
        "        assert int(dut.count.value)==expected\n        dut.clk.value=0\n        await Timer(1,unit='ns')\n"
        "    print('PROFESSIONAL_TB PASS')\n")
    original = rtl.read_bytes()
    result = execute(tmp_path, tmp_path / "second", tool, {})
    assert rtl.read_bytes() == original
    functional = [row for row in result["native_steps"] if row["name"] == "Icarus.Functional"]
    assert [row["status"] for row in functional] == ["FAIL" if different else "PASS"], result
    assert (result["metrics"]["assertion_failures"] > 0) is different
    assert "reference_model_handoff" not in json.loads(report_path.read_text())


@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("source_layout", ["input_only", "mirrored", "header_directory"])
def test_testbench_helper_closure_does_not_change_silicon_sources(tmp_path, different, source_layout):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native Icarus and Verilator tools are required")
    from flow_config import resolve_rtl_inputs

    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    dut = rtl / "silicon_unit.v"
    dut.write_text("module silicon_unit(input a, output z); assign z=~a; endmodule\n")
    vendor = tmp_path / "input/vendor_rtl"
    vendor.mkdir(parents=True)
    helper = vendor / "stimulus_helper.v"
    helper.write_text("module stimulus_helper(input a, output expected); "
                      f"assign expected={'a' if different else '~a'}; endmodule\n")
    if source_layout == "mirrored":
        (rtl / helper.name).write_text(helper.read_text())
        helper.write_text("module stimulus_helper(input a, output expected); "
                          f"assign expected={'~a' if different else 'a'}; endmodule\n")
    elif source_layout == "header_directory":
        headers = vendor / "include"
        headers.mkdir()
        (headers / "helper_defs.vh").write_text(f"`define EXPECTED_VALUE {'a' if different else '~a'}\n")
        helper.write_text('`include "helper_defs.vh"\n'
                          "module stimulus_helper(input a, output expected); "
                          "assign expected=`EXPECTED_VALUE; endmodule\n")
    mirror = vendor / "unrelated/nested"
    mirror.mkdir(parents=True)
    (mirror / "unused_stimulus.v").write_text("Unrelated source that must not be compiled.\n")
    (mirror / dut.name).write_text("module silicon_unit(input a, output z); assign z=a; endmodule\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "silicon_unit"}))
    benches = tmp_path / "phase2/stage1/sim/tb"
    benches.mkdir(parents=True)
    tb = benches / "tb_unit.v"
    tb.write_text("module tb_unit; reg a; wire z, expected; integer passed=0; "
                  "silicon_unit dut(a,z); stimulus_helper helper(a,expected); "
                  "initial begin a=0; #1; if(z===expected) passed=passed+1; "
                  "a=1; #1; if(z===expected) passed=passed+1; "
                  "$display(\"ORACLE_TB_DONE pass=%0d/2\",passed); $finish; end endmodule\n")
    original, top, parameters = resolve_rtl_inputs(tmp_path)
    assert original == [dut]
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "testbenches": [str(tb)]}, {})
    assert resolve_rtl_inputs(tmp_path) == (original, top, parameters)
    functional = [row for row in result["native_steps"] if row["name"] == "Icarus.Functional"]
    assert [row["status"] for row in functional] == ["FAIL" if different else "PASS"], result
    assert result["metrics"]["assertion_failures"] == (2 if different else 0)
    assert result["native_steps"][1]["name"] == "Verilator.Coverage"
    assert result["native_steps"][1]["status"] == "PASS", result


@pytest.mark.parametrize("different", [False, True])
def test_cocotb_closure_carries_supplied_header_directories(tmp_path, different):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config", "verilator")):
        pytest.skip("Native Icarus, cocotb and Verilator are required")
    rtl = tmp_path / "phase2/stage1/rtl/silicon_unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text('`include "signal_defs.vh"\n'
                   "module silicon_unit(input a, output z); assign z=`OUTPUT_VALUE; endmodule\n")
    headers = tmp_path / "input/vendor_rtl/include"
    headers.mkdir(parents=True)
    (headers / "signal_defs.vh").write_text(f"`define OUTPUT_VALUE {'a' if different else '~a'}\n")
    bench = tmp_path / "tb_signal.py"
    bench.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
                     "@cocotb.test()\nasync def signal_behavior(dut):\n"
                     "    for value in (0,1):\n        dut.a.value=value\n"
                     "        await Timer(1,unit='ns')\n        assert int(dut.z.value)==1-value\n")
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "rtl": [str(rtl)], "top": "silicon_unit",
        "testbenches": [str(bench)]}, {})
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result
    assert result["metrics"]["assertion_failures"] == (1 if different else 0)
    if not different:
        assert result["native_steps"][1]["status"] == "PASS", result


@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("header_layout", ["unique", "mirrored", "selected_parent"])
@pytest.mark.parametrize("suffix", [".vh", pytest.param(".sv", id="source_suffix")])
def test_macro_closure_uses_only_selected_provider(tmp_path, different, header_layout, suffix):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native Icarus and Verilator tools are required")
    staged = tmp_path / "phase2/stage1/rtl"
    vendor = tmp_path / "input/vendor_rtl"
    staged.mkdir(parents=True)
    vendor.mkdir(parents=True)
    rtl, shadow = (vendor, staged) if header_layout == "selected_parent" else (staged, vendor)
    dut = rtl / "silicon_unit.v"
    dut.write_text(f'`include "helper_defs{suffix}"\n'
                   "module silicon_unit(input a, output z); `DRIVE_HELPER endmodule\n")
    (rtl / f"helper_defs{suffix}").write_text("`define DRIVE_HELPER selected_helper u(a,z);\n")
    helper = rtl / "selected_helper.v"
    helper.write_text("module selected_helper(input a, output z); "
                      f"assign z={'a' if different else '~a'}; endmodule\n")
    (shadow / (f"shadow_defs{suffix}" if header_layout == "unique" else f"helper_defs{suffix}")).write_text(
        "`define DRIVE_HELPER unrelated_helper u(a,z);\n")
    (shadow / "unrelated_helper.v").write_text(
        "module unrelated_helper(input a, output z); assign z = ; endmodule\n")
    tb = tmp_path / "tb_unit.v"
    tb.write_text("module tb_unit; reg a; wire z; integer passed=0; silicon_unit dut(a,z); "
                  "initial begin a=0; #1; if(z===1'b1) passed=passed+1; "
                  "a=1; #1; if(z===1'b0) passed=passed+1; "
                  "$display(\"ORACLE_TB_DONE pass=%0d/2\",passed); $finish; end endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "rtl": [str(dut), str(helper)], "top": "silicon_unit",
        "testbenches": [str(tb)]}, {})
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result
    assert result["metrics"]["assertion_failures"] == (2 if different else 0)
    assert result["native_steps"][1]["status"] == "PASS", result


@pytest.mark.parametrize("different", [False, True])
def test_macro_closure_keeps_distinct_relative_headers(tmp_path, different):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native Icarus and Verilator tools are required")
    rtl = tmp_path / "phase2/stage1/rtl"
    for name in ("left", "right"):
        (rtl / name).mkdir(parents=True)
    (rtl / "left/signal_defs.vh").write_text("`define LEFT_VALUE a\n")
    (rtl / "right/signal_defs.vh").write_text(f"`define RIGHT_VALUE 1'b{0 if different else 1}\n")
    dut = rtl / "silicon_unit.v"
    dut.write_text('`include "left/signal_defs.vh"\n`include "right/signal_defs.vh"\n'
                   "module silicon_unit(input a, output z); assign z=`LEFT_VALUE^`RIGHT_VALUE; endmodule\n")
    tb = tmp_path / "tb_unit.v"
    tb.write_text("module tb_unit; reg a; wire z; integer passed=0; silicon_unit dut(a,z); "
                  "initial begin a=0; #1; if(z===1'b1) passed=passed+1; "
                  "a=1; #1; if(z===1'b0) passed=passed+1; "
                  "$display(\"ORACLE_TB_DONE pass=%0d/2\",passed); $finish; end endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "simulation", "rtl": [str(dut)], "top": "silicon_unit",
        "testbenches": [str(tb)]}, {})
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result
    assert result["metrics"]["assertion_failures"] == (2 if different else 0)
    assert result["native_steps"][1]["status"] == "PASS", result


@pytest.mark.parametrize("affinity, quota, expected", [(16, "max 100000", 16), (16, "800000 100000", 8),
                                                       (4, "2400000 100000", 4), (8, "150000 100000", 2),
                                                       (8, None, 8)])
def test_container_cpus_is_the_affinity_capped_by_the_cgroup_quota(monkeypatch, tmp_path, affinity,
                                                                   quota, expected):
    import flow_native_adapters as adapters

    limit = tmp_path / "cpu.max"
    if quota is not None:
        limit.write_text(quota + "\n")
    monkeypatch.setattr(adapters.os, "sched_getaffinity", lambda pid: set(range(affinity)))
    monkeypatch.delenv('_OPENLANE_MAX_CORES', raising=False)
    monkeypatch.setattr(adapters, "Path", lambda path: limit)
    assert adapters.container_cpus() == expected
    monkeypatch.setenv('_OPENLANE_MAX_CORES', '1')
    assert adapters.container_cpus() == 1
    # Side-by-side single-threaded processes use the whole grant, not the tool-thread budget.
    assert adapters.container_cpus(thread_budget=False) == expected


def test_changed_top_regenerates_the_managed_professional_bench(tmp_path):
    """The actual Step21 consumer must not reuse a generated prior-top smoke."""
    if not all(shutil.which(name) for name in
               ("iverilog", "verilator", "verilator_coverage", "cocotb-config", "yosys")):
        pytest.skip("Native simulation and hierarchy tools are required")
    import flow_native_adapters as adapters
    rtl_dir = tmp_path / "phase2/stage1/rtl"
    rtl_dir.mkdir(parents=True)
    old = rtl_dir / "leaf.v"
    old.write_text("module leaf(input a, output z); assign z=~a; endmodule\n")
    spec = tmp_path / "phase1/generated_docs"
    spec.mkdir(parents=True)
    # No declared top: the production resolver must infer the root.
    request = {"adapter": "simulation"}
    first = execute(tmp_path, tmp_path / "first", request, {})
    old_dir = tmp_path / "phase2/stage1/sim_professional/leaf"
    old_bench = old_dir / "tb_leaf.py"
    old_plan = old_dir / "verification_plan.json"
    assert first["ran"] is False and "expert_reference_tb.py" in first["detail"]
    assert old_bench.is_file() and old_plan.is_file()
    original = {path: path.read_bytes() for path in old_dir.iterdir() if path.is_file()}

    # A real new root retains the old helper, which must remain an RTL child.
    wrapper = rtl_dir / "root.v"
    wrapper.write_text("module root(input a, output z); leaf u(a,z); endmodule\n")
    current = execute(tmp_path, tmp_path / "second", request, {})
    current_dir = tmp_path / "phase2/stage1/sim_professional/root"
    current_interface = tmp_path / "reports/phase2/professional_interface/interface.json"
    modules = json.loads(current_interface.read_text())["modules"]
    assert int(modules["root"]["attributes"]["top"], 2) == 1
    current_hook = current_dir / "expert_reference_tb.py"
    assert not current["ran"] and str(current_hook) in current["detail"], current
    assert str(old_bench) in current["detail"]
    assert "retained on disk" in current["detail"]
    assert all(path.read_bytes() == data for path, data in original.items())

    # Deliberately selecting the old top and generated bench still reaches
    # its own normal reference handoff, not the automatic stale exclusion.
    explicit = execute(tmp_path, tmp_path / "explicit_old", {
        "adapter": "simulation", "top": "leaf", "rtl": [str(old), str(wrapper)],
        "testbenches": [str(old_bench)]}, {})
    assert not explicit["ran"] and str(old_dir / "expert_reference_tb.py") in explicit["detail"], explicit
    assert "retained on disk" not in explicit["detail"]
    assert old_bench.read_bytes() == original[old_bench]
    assert old_plan.read_bytes() == original[old_plan]
    # Explicit prior-top regeneration may legitimately update its Makefile's
    # RTL closure; snapshot that intentional generation before automatic replay.
    original = {path: path.read_bytes() for path in old_dir.iterdir() if path.is_file()}

    expert = ("import cocotb\nfrom cocotb.triggers import Timer\n"
              "@cocotb.test()\nasync def check(dut):\n"
              "    for a in (0, 1):\n"
              "        dut.a.value = a\n        await Timer(1, unit='ns')\n"
              "        assert int(dut.z.value) == (1-a)\n"
              "    print('PROFESSIONAL_TB PASS')\n")
    current_hook.write_text(expert)
    # Keep genuine authored benches including a user-named test in the old
    # directory. Only the producer's exact old-top output is stale.
    authored = old_dir / "tb_additional_user.py"
    authored.write_text(expert)
    result = execute(tmp_path, tmp_path / "third", request, {})
    assert result["metrics"]["assertion_failures"] == 0, result
    assert [s["status"] for s in result["native_steps"] if ".Functional" in s["name"]] == ["PASS", "PASS"]
    assert str(old_bench) in result["detail"]
    assert authored.read_text() == expert
    assert all(path.read_bytes() == data for path, data in original.items())
    modules = json.loads(current_interface.read_text())["modules"]
    assert int(modules["root"]["attributes"]["top"], 2) == 1
    assert adapters.testbenches(tmp_path, {"testbenches": [str(old_bench)]}) == [old_bench]



def test_removed_top_requires_current_expert_and_preserves_old_inputs(tmp_path):
    """A replacement root must not execute the former unfilled generator output."""
    if not all(shutil.which(name) for name in
               ("iverilog", "verilator", "verilator_coverage", "cocotb-config", "yosys")):
        pytest.skip("Native simulation and hierarchy tools are required")
    import flow_native_adapters as adapters
    rtl_dir = tmp_path / "phase2/stage1/rtl"
    rtl_dir.mkdir(parents=True)
    rtl = rtl_dir / "design.v"
    rtl.write_text("module former(input a, output z); assign z=~a; endmodule\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    l9 = docs / "L9_INTEGRATION_SPEC.json"
    l9.write_text('{"top_module":"former"}\n')
    req = {"adapter": "simulation"}
    first = execute(tmp_path, tmp_path / "first", req, {})
    old_dir = tmp_path / "phase2/stage1/sim_professional/former"
    old_tb = old_dir / "tb_former.py"
    old_hook = old_dir / "expert_reference_tb.py"
    assert not first["ran"] and str(old_hook) in first["detail"], first
    old_hook.write_text("import cocotb\n@cocotb.test()\nasync def wrong_root(dut):\n"
                        "    assert int(dut.a.value) == 999\n"
                        "    print('PROFESSIONAL_TB PASS')\n")
    before = {p: p.read_bytes() for p in old_dir.iterdir() if p.is_file()}
    native_report = tmp_path / "reports/phase2/professional_interface/interface.json"
    prior_interface = native_report.read_bytes()

    # An interface replacement (not an old module retained as a child).
    rtl.write_text("module replacement(input b, input c, output y); assign y=b^c; endmodule\n")
    l9.write_text('{"top_module":"replacement"}\n')
    current = execute(tmp_path, tmp_path / "second", req, {})
    new_dir = tmp_path / "phase2/stage1/sim_professional/replacement"
    new_hook = new_dir / "expert_reference_tb.py"
    assert not current["ran"] and str(new_hook) in current["detail"], current
    assert str(old_tb) in current["detail"] and "retained on disk" in current["detail"]
    assert not new_hook.exists()
    assert all(p.read_bytes() == b for p, b in before.items())
    retained = old_dir / "native_interface.json"
    assert retained.read_bytes() == prior_interface
    assert int(json.loads(native_report.read_bytes())["modules"]["replacement"]["attributes"]["top"], 2) == 1

    expert = ("import cocotb\nfrom cocotb.triggers import Timer\n"
              "@cocotb.test()\nasync def truth_table(dut):\n"
              "    for b in (0,1):\n        for c in (0,1):\n"
              "            dut.b.value=b\n            dut.c.value=c\n"
              "            await Timer(1,unit='ns')\n"
              "            assert int(dut.y.value)==(b^c)\n"
              "    print('PROFESSIONAL_TB PASS')\n")
    new_hook.write_text(expert)
    # A separately authored test under the former bundle remains in scope.
    user_tb = old_dir / "tb_user_check.py"
    user_tb.write_text(expert.replace("truth_table", "independent_user_test"))
    done = execute(tmp_path, tmp_path / "third", req, {})
    assert done["metrics"]["assertion_failures"] == 0, done
    assert [step["status"] for step in done["native_steps"] if ".Functional" in step["name"]] == ["PASS", "PASS"], done
    assert str(old_tb) in done["detail"]
    assert (new_dir / "tb_replacement.py").read_text() == expert
    assert user_tb.read_text() == expert.replace("truth_table", "independent_user_test")
    assert all(p.read_bytes() == b for p, b in before.items())
    assert retained.read_bytes() == prior_interface
    assert adapters.testbenches(tmp_path, {"testbenches": [str(old_tb)]}) == [old_tb]

    # A wrong current reference must fail natively; the old source cannot be
    # supplied as a substitute for it.
    new_hook.write_text(expert.replace("(b^c)", "(1-(b^c))"))
    failed = execute(tmp_path, tmp_path / "fourth", req, {})
    assert any(step["status"] == "FAIL" for step in failed["native_steps"]
               if ".Functional" in step["name"]), failed
    assert all(p.read_bytes() == b for p, b in before.items())


def test_removed_top_preserves_edited_smoke_and_invalid_owner_plan(tmp_path):
    from flow_native_adapters import _obsolete_professional_bench
    from professional_tb_gen import generate
    if not shutil.which("yosys"):
        pytest.skip("Native hierarchy tool is required")
    rtl = tmp_path / "design.v"
    rtl.write_text("module former(input clk, input a, output z); assign z=~a; endmodule\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    l9 = docs / "L9_INTEGRATION_SPEC.json"
    l9.write_text('{"clocks":[{"name":"clk","period_ns":10}]}')
    result = generate(tmp_path, rtl=[rtl], top="former")
    bundle = Path(result["out_dir"])
    bench = bundle / "tb_former.py"
    plan = bundle / "verification_plan.json"
    before, plan_before = bench.read_bytes(), plan.read_bytes()
    rtl.write_text("module replacement(input clk, input x, output y); assign y=x; endmodule\n")
    l9.write_text('{"clocks":[{"name":"clk","period_ns":12}]}')
    # New source timing must never redefine former generated ownership.
    assert json.loads(plan_before)["clock_reset"]["period_ns"] == 10
    assert _obsolete_professional_bench(tmp_path, bench, "replacement", [rtl])
    for mutant in (before + b"\nassert False, 'authored guard'\n",
                   before.replace(b"Clock(", b"OtherClock("),
                   before.replace(b"HALF_NS = 5", b"HALF_NS = 6"),
                   before.replace(b"DUT_INPUTS = ['a']", b"DUT_INPUTS = ['other']")):
        assert mutant != before
        bench.write_bytes(mutant)
        assert not _obsolete_professional_bench(tmp_path, bench, "replacement", [rtl])
    bench.write_bytes(before)
    plan.write_bytes(b'{"top":"former","dut_kind":"generic","reference_model_tier":"hook_unfilled"}')
    assert not _obsolete_professional_bench(tmp_path, bench, "replacement", [rtl])
    plan.write_bytes(plan_before)
    legacy = json.loads(plan_before)
    del legacy["clock_reset"]
    plan.write_text(json.dumps(legacy, indent=2) + "\n")
    assert not _obsolete_professional_bench(tmp_path, bench, "replacement", [rtl])
    plan.write_bytes(plan_before)
    # No actual prior native interface means no exact ownership proof.
    evidence = tmp_path / "reports/phase2/professional_interface/interface.json"
    prior = evidence.read_bytes()
    evidence.rename(evidence.with_name("unavailable-interface.json"))
    assert not _obsolete_professional_bench(tmp_path, bench, "replacement", [rtl])
    evidence.with_name("unavailable-interface.json").rename(evidence)
    assert evidence.read_bytes() == prior
    # A current top with an unresolved dependency is not a replacement root.
    rtl.write_text("module replacement(input clk, input x, output y); missing u(x,y); endmodule\n")
    assert not _obsolete_professional_bench(tmp_path, bench, "replacement", [rtl])
    assert bench.read_bytes() == before and plan.read_bytes() == plan_before

def test_prior_smoke_exclusion_requires_exact_current_producer_bytes(tmp_path):
    from flow_native_adapters import _obsolete_professional_bench
    from professional_tb_gen import generate
    if not shutil.which("yosys"):
        pytest.skip("Native hierarchy tool is required")
    rtl_dir = tmp_path / "phase2/stage1/rtl"
    rtl_dir.mkdir(parents=True)
    leaf = rtl_dir / "leaf.v"
    root = rtl_dir / "root.v"
    leaf.write_text("module leaf(input a, output z); assign z=~a; endmodule\n")
    generated = generate(tmp_path, rtl=[leaf], top="leaf")
    out = Path(generated["out_dir"])
    bench = out / "tb_leaf.py"
    plan = out / "verification_plan.json"
    before = bench.read_bytes()
    plan_before = plan.read_bytes()
    leaf_before = leaf.read_bytes()
    report_dir = tmp_path / "reports/phase2/professional_interface"
    report_before = {path: path.read_bytes() for path in report_dir.iterdir()}
    root.write_text("module root(input a, output z); leaf u(a,z); endmodule\n")
    files = [leaf, root]
    assert _obsolete_professional_bench(tmp_path, bench, "root", files)
    assert not _obsolete_professional_bench(tmp_path, bench, "leaf", files)
    assert not _obsolete_professional_bench(tmp_path, bench, None, files)
    # A legacy owner plan can still be re-earned if the prior RTL root is
    # retained and native elaboration reproduces its original template.
    legacy = json.loads(plan_before)
    del legacy["clock_reset"]
    legacy_bytes = (json.dumps(legacy, indent=2) + "\n").encode()
    plan.write_bytes(legacy_bytes)
    assert _obsolete_professional_bench(tmp_path, bench, "root", files)
    bench.write_bytes(before.replace(b"HALF_NS = 5", b"HALF_NS = 6"))
    assert not _obsolete_professional_bench(tmp_path, bench, "root", files)
    bench.write_bytes(before)
    assert not _obsolete_professional_bench(tmp_path, bench, "root", [root])
    assert plan.read_bytes() == legacy_bytes
    plan.write_bytes(plan_before)
    for addition in (b"\nassert False, 'edited user assertion'\n",
                     b"\nthis is invalid Python syntax !\n"):
        bench.write_bytes(before + addition)
        assert not _obsolete_professional_bench(tmp_path, bench, "root", files)
    bench.write_bytes(before)
    for malformed in (b"not json", b"[]", b'{"top":"leaf"}',
                      b'{"top":"leaf","dut_kind":"generic","reference_model_tier":"hook_unfilled"}'):
        plan.write_bytes(malformed)
        assert not _obsolete_professional_bench(tmp_path, bench, "root", files)
    plan.write_bytes(plan_before)
    expert = out / "expert_reference_tb.py"
    expert.write_text("# distinguish authored pending reference from generated smoke")
    assert not _obsolete_professional_bench(tmp_path, bench, "root", files)
    expert.unlink()
    leaf.write_text("module leaf(input a, input b, output z); assign z=a^b; endmodule\n")
    assert not _obsolete_professional_bench(tmp_path, bench, "root", files)
    assert not _obsolete_professional_bench(tmp_path, bench, "root", [root])
    leaf.write_bytes(leaf_before)
    assert _obsolete_professional_bench(tmp_path, bench, "root", files)
    assert bench.read_bytes() == before and plan.read_bytes() == plan_before
    assert set(report_dir.iterdir()) == set(report_before)
    assert all(path.read_bytes() == data for path, data in report_before.items())


def test_modified_old_generated_bench_remains_in_native_population(tmp_path):
    if not all(shutil.which(name) for name in ("iverilog", "verilator",
                                              "verilator_coverage", "cocotb-config", "yosys")):
        pytest.skip("Native simulation and hierarchy tools are required")
    from professional_tb_gen import generate
    rtl_dir = tmp_path / "phase2/stage1/rtl"
    rtl_dir.mkdir(parents=True)
    leaf = rtl_dir / "leaf.v"
    leaf.write_text("module leaf(input a, output z); assign z=~a; endmodule\n")
    prior = Path(generate(tmp_path, rtl=[leaf], top="leaf")["out_dir"]) / "tb_leaf.py"
    # Preserve the generated header and all previous text. A real appended
    # user assertion must remain selected rather than being recognized as
    # the original unfilled smoke and silently omitted.
    with prior.open("a") as stream:
        stream.write("\n@cocotb.test()\nasync def explicit_user_check(dut):\n"
                     "    dut.a.value = 0\n    await Timer(1, unit='ns')\n"
                     "    assert int(dut.z.value) == 0, 'deliberately failing user check'\n")
    old_bytes = prior.read_bytes()
    root = rtl_dir / "root.v"
    root.write_text("module root(input a, output z); leaf u(a,z); endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {"adapter": "simulation"}, {})
    assert result["ran"] and "retained on disk" not in result["detail"]
    assert prior.read_bytes() == old_bytes
    xmls = [Path(path) for path in result["reports"] if Path(path).name == "results.xml"]
    import xml.etree.ElementTree as ET
    assert any(case.get("name") == "explicit_user_check" and case.find("failure") is not None
               for xml in xmls for case in ET.parse(xml).iter("testcase")), result
