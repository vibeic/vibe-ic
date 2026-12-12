"""The selected system row executes produced benches and reads native checks."""
import json
import shutil
import subprocess

import pytest

import flow_engine as engine
import flow_native_adapters as adapters


@pytest.mark.parametrize("code,output,expected", [
    (0, "ORACLE_TB_DONE pass=4/4", "PASS"),
    (0, "ORACLE_TB_DONE pass=3/4", "FAIL"),
    (0, "ORACLE_TB_DONE pass=3/4\nORACLE_TB_DONE pass=4/4", "FAIL"),
    (0, "ORACLE_TB_DONE pass=4/4\nORACLE_TB_DONE pass=4/4", "NOT_MEASURED"),
    (0, "ORACLE_TB_DONE pass=4/4 truncated", "NOT_MEASURED"),
    (0, "ORACLE_TB_DONE pass=0/0", "NOT_MEASURED"),
    (0, "Simulation finished", "NOT_MEASURED"),
    (1, "ERROR invalid transaction", "FAIL"),
    (None, "", "NOT_MEASURED"),
])
def test_system_row_runs_native_icarus(tmp_path, monkeypatch, code, output, expected):
    rtl = tmp_path / "core.v"
    rtl.write_text("module core; endmodule\n")
    bench = tmp_path / "phase2/stage1/sim_full_stack/tb_system.v"
    bench.parent.mkdir(parents=True)
    bench.write_text("module tb_system; core dut(); endmodule\n")
    monkeypatch.setattr(adapters, "inputs", lambda *args: ([rtl], "core", {}))
    monkeypatch.setattr(adapters, "simulation_sources", lambda *args: ([rtl], []))
    calls = []

    def run(self, argv, **kwargs):
        assert "timeout" not in kwargs
        calls.append(list(map(str, argv)))
        if code is None:
            return None
        rc, text = (0, "") if len(calls) == 1 else (code, output)
        self.records.append({"exit_code": rc, "log": str(self.directory / f"{len(calls)}.log")})
        return subprocess.CompletedProcess(argv, rc, text, "")

    monkeypatch.setattr(adapters.Commands, "run", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "system_and_software_scenarios")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {}))
    assert len(calls) == (1 if code is None else 2)
    assert calls[0][0] == "iverilog"
    measured = engine.measure(row["checks"], native.metrics, {}, {"requires_system_scenarios": True})
    assert engine.evaluate(native, measured) == expected
    if "ORACLE_TB_DONE" in output and expected != "NOT_MEASURED":
        failures = int(expected == "FAIL")
        assert native.metrics["blocking_system_scenario_failures"] == failures
        assert native.metrics["boot_workload_protocol_errors"] == failures
    else:
        assert native.metrics == {}


@pytest.mark.parametrize("summary,expected", [
    ("ARITH_SCENARIO_DONE transactions=2 comparisons=4 errors=0 held_edges=1", "PASS"),
    ("ARITH_SCENARIO_DONE transactions=2 comparisons=4 errors=1 held_edges=1", "FAIL"),
    ("ARITH_SCENARIO_DONE transactions=2 comparisons=4 errors=0 held_edges=1\n"
     "ARITH_SCENARIO_DONE transactions=2", "NOT_MEASURED"),
    ("ARITH_SCENARIO_DONE transactions=2\nORACLE_TB_DONE pass=1/1", "NOT_MEASURED"),
    ("ARITH_SCENARIO_DONE transactions=2 comparisons=4 errors=0 held_edges=1\n"
     "ORACLE_TB_DONE pass=0/1", "FAIL"),
])
def test_arithmetic_summary_cannot_hide_incomplete_or_failed_execution(summary, expected):
    from full_stack_functional_tb import score_transcript

    states = {"PASS": "passed", "FAIL": "failed", "NOT_MEASURED": "errored"}
    result = score_transcript("tb_system", 0, f"{summary}\n[TB tb_system] PASS\n")
    assert result["state"] == states[expected]


def test_system_bench_compiles_its_included_header(tmp_path):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "core"}))
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "core.v").write_text("module core(output wire q); assign q=1; endmodule\n")
    benches = tmp_path / "phase2/stage1/sim_full_stack"
    benches.mkdir(parents=True)
    (benches / "expected.svh").write_text("`define EXPECTED 1'b1\n")
    (benches / "tb_system.v").write_text('''`include "expected.svh"
module tb_system;
wire q; core dut(.q(q));
initial begin #1; if(q !== `EXPECTED) $fatal(1,"mismatch");
$display("ORACLE_TB_DONE pass=1/1"); $finish; end
endmodule
''')
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "system_and_software_scenarios")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {}))
    measured = engine.measure(row["checks"], native.metrics, {}, {"requires_system_scenarios": True})
    assert engine.evaluate(native, measured) == "PASS"


@pytest.mark.parametrize("binding", ["fixed", "local", "forwarded"])
def test_system_bench_uses_its_own_parameter_scope(tmp_path, binding):
    if not all(shutil.which(tool) for tool in ("yosys", "iverilog", "vvp")):
        pytest.skip("Native HDL frontends are required")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text('{"top_module":"core"}')
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "core.v").write_text("module core #(parameter WIDTH=3)(output wire [WIDTH-1:0] q);\n"
        "assign q={WIDTH{1'b1}}; endmodule\n")
    overrides = tmp_path / "work/flow/native_overrides.json"
    overrides.parent.mkdir(parents=True)
    overrides.write_text('{"SYNTH_PARAMETERS":["WIDTH=9"]}')
    benches = tmp_path / "phase2/stage1/sim_full_stack"
    benches.mkdir(parents=True)
    bench = benches / "tb_system.v"
    header = "#(parameter WIDTH=3)" if binding == "forwarded" else ""
    local = "localparam WIDTH=9;" if binding == "local" else ""
    width = "9" if binding == "fixed" else "WIDTH"
    bench.write_text(f"`timescale 1ns/1ps\nmodule tb_system {header};\n{local}\n"
        + f"wire [8:0] q; core #(.WIDTH({width})) dut(.q(q));\n"
        + 'initial begin #1; if ($bits(dut.q)!=9 || q!=511) $fatal(1,"width lost");\n'
        + '$display("ORACLE_TB_DONE pass=1/1"); $finish; end endmodule\n')
    original = bench.read_bytes()
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "system_and_software_scenarios")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {}))
    measured = engine.measure(row["checks"], native.metrics, {}, {"requires_system_scenarios": True})
    assert engine.evaluate(native, measured) == "PASS", native
    assert native.metrics["blocking_system_scenario_failures"] == 0
    assert native.metrics["boot_workload_protocol_errors"] == 0
    assert bench.read_bytes() == original


def test_system_root_binding_retry_preserves_a_native_compile_error(tmp_path):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    rtl = tmp_path / "core.v"
    rtl.write_text("module core #(parameter WIDTH=3, EXTRA=1); endmodule\n")
    bench = tmp_path / "tb_system.v"
    bench.write_text("module tb_system #(parameter WIDTH=3); missing_actual dut(); endmodule\n")
    overrides = tmp_path / "work/flow/native_overrides.json"
    overrides.parent.mkdir(parents=True)
    overrides.write_text('{"SYNTH_PARAMETERS":["WIDTH=9","EXTRA=1"]}')
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "system_and_software_scenarios")
    tool = {**row["tool"], "rtl": [str(rtl)], "top": "core", "testbenches": [str(bench)]}
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", tool, {}))
    assert native.exit_code == 2, native
    assert native.native_steps[0]["status"] == "FAIL"
