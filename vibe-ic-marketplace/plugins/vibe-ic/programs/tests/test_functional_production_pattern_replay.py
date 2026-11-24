"""Without scan, the final pattern replay counts the functional suite's own good-machine errors."""
import json
import re
import shutil
from pathlib import Path

import flow_atpg
import flow_engine
import pytest


def _project(tmp_path, *, inverted, marker=True):
    project = tmp_path / "project"
    generated = project / "phase1/generated_docs"
    generated.mkdir(parents=True)
    (generated / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({
        "fields": {"dft_intent_status": "NOT_REQUIRED", "scan_required": False}}))
    model = project / "cells.v"
    model.write_text("`timescale 1ns/1ps\n"
                     "module buf_cell(input A, output Y); buf drive(Y, A); specify (A=>Y)=(1,1); endspecify endmodule\n"
                     "module inv_cell(input A, output Y); not drive(Y, A); specify (A=>Y)=(1,1); endspecify endmodule\n")
    netlist = project / "unit.v"
    cell = "inv_cell" if inverted else "buf_cell"
    netlist.write_text(f"module unit(a, y); input a; output y;\n{cell} gate(.A(a), .Y(y));\nendmodule\n")
    sdf = project / "unit.sdf"
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (DIVIDER /) (TIMESCALE 1ns)\n'
                   '(CELL (CELLTYPE "unit") (INSTANCE) (DELAY (ABSOLUTE (INTERCONNECT a gate/A (1:1:1)))))\n'
                   f'(CELL (CELLTYPE "{cell}") (INSTANCE gate) '
                   '(DELAY (ABSOLUTE (IOPATH A Y (1:1:1) (1:1:1))))))\n')
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.parent.mkdir(parents=True)
    report = ('$display("ORACLE_TB_DONE pass=%0d/2", passed);' if marker else "")
    bench.write_text("`timescale 1ns/1ps\nmodule tb_unit; reg a; wire y; integer passed;\nunit dut(.a(a), .y(y));\n"
                     "initial begin passed = 0; a = 0; #5; if (y === 1'b0) passed = passed + 1;\n"
                     "a = 1; #5; if (y === 1'b1) passed = passed + 1;\n"
                     f"{report} $finish; end\nendmodule\n")
    state = {"nl": str(netlist), "sdf": {"nom": str(sdf)}}
    config = {"DESIGN_NAME": "unit", "CELL_VERILOG_MODELS": [str(model)], "DEFAULT_CORNER": "nom"}
    return project, state, config


def _row():
    return next(row for row in flow_engine.read_json(flow_engine.TABLE)["steps"]
                if row["name"] == "final_test_pattern_replay")


@pytest.mark.parametrize("inverted,marker,errors,status", [
    (False, True, 0, "PASS"), (True, True, 2, "FAIL"), (False, False, None, "NOT_MEASURED")])
def test_no_scan_replay_reports_native_good_machine_errors(tmp_path, inverted, marker, errors, status):
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    project, state, config = _project(tmp_path, inverted=inverted, marker=marker)
    assert flow_atpg._functional_production(project)
    result = flow_atpg.final_patterns(project, tmp_path / "work", state=state, config=config)
    assert result["metrics"].get("final_pattern_good_machine_errors") == errors, result
    assert "gls_failures" not in result["metrics"]
    rows, (grading,) = result["native_steps"][:-1], result["native_steps"][-1:]
    assert [row["name"] for row in rows] == ["Icarus.GLS"] and rows[0]["corner"] == "nom"
    # No declared SDC tester timing here: the functional pattern set cannot be fault-graded.
    assert grading["name"] == "Icarus.ProductionTestFaultGrade" and grading["status"] == "NOT_MEASURED"
    assert rows[0]["sdf_delays_applied"] > 0
    row = _row()
    table = flow_engine.read_json(flow_engine.TABLE)
    features = flow_engine.design_features(project, {"delivery_target": "shippable_gds",
        "entry_step": table["steps"][0]["name"], "verify_through": table["steps"][-1]["name"]}, table)
    finished = flow_engine.finish_step(project, row, row["tool"], flow_engine.ToolResult(**result), config,
                                       features, elapsed=0)
    check = next(m for m in finished["metrics"] if m["metric"] == "final_pattern_good_machine_errors")
    assert check["value"] == errors and check["limit"] == 0 and check["status"] == status
    # The undeclared coverage floors still keep the row open; a good-machine error still fails it.
    assert finished["status"] == ("FAIL" if status == "FAIL" else "NOT_MEASURED")


def test_no_scan_grade_stays_open_after_an_unexcused_timing_violation(tmp_path, monkeypatch):
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    from flow_native_adapters import Commands

    run = Commands.run

    def with_violation(self, command, *args, **kwargs):
        completed = run(self, command, *args, **kwargs)
        if command[0] == "vvp" and completed is not None and not completed.returncode:
            completed.stderr += "Timing violation: $width\n"
        return completed

    monkeypatch.setattr(Commands, "run", with_violation)
    project, state, config = _project(tmp_path, inverted=False)
    result = flow_atpg.final_patterns(project, tmp_path / "work", state=state, config=config)
    replay, grade = result["native_steps"]
    assert replay["failures"] == 0
    assert replay["unexcused_timing_violations"] == 1
    assert replay["status"] == "FAIL"
    assert result["metrics"]["final_pattern_good_machine_errors"] == 1
    assert grade["status"] == "NOT_MEASURED"
    assert not grade["ran"]


@pytest.mark.parametrize("slow_delay,errors", [(1, 0), (8, 2)])
def test_no_scan_replay_covers_every_native_sdf_corner(tmp_path, slow_delay, errors):
    """The production replay runs at every corner the flow wrote an SDF for, and a
    corner whose own delays break the suite counts its native failures."""
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    project, state, config = _project(tmp_path, inverted=False)
    nominal = state["sdf"]["nom"]
    slow = project / "unit_slow.sdf"
    slow.write_text(open(nominal).read().replace("(1:1:1) (1:1:1)",
                                                 f"({slow_delay}:{slow_delay}:{slow_delay}) " * 2))
    state["sdf"] = {"nom": nominal, "max_slow": str(slow)}
    result = flow_atpg.final_patterns(project, tmp_path / "work", state=state, config=config)
    rows = [row for row in result["native_steps"] if row["name"] == "Icarus.GLS"]
    assert sorted(row["corner"] for row in rows) == ["max_slow", "nom"], rows
    assert "other native SDF corners unmeasured: []" in result["detail"]
    assert result["metrics"].get("final_pattern_good_machine_errors") == errors, result
    assert {row["corner"]: row["status"] for row in rows}["max_slow"] == ("PASS" if errors == 0 else "FAIL")
    if errors:
        assert {row["corner"]: row["status"] for row in rows}["nom"] == "PASS"
        grading = result["native_steps"][-1]
        assert grading["status"] == "NOT_MEASURED"
        assert f"all-corner good-machine replay reported {errors} errors" in grading["detail"]


LIBERTY = """library (toy) {
  cell (and_cell) { pin (A) { direction : input; } pin (B) { direction : input; }
    pin (Y) { direction : output; function : "(A & B)"; } }
  cell (dff_cell) { ff (IQ, IQN) { clocked_on : "CLK"; next_state : "D"; }
    pin (CLK) { direction : input; } pin (D) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; } }
}
"""


def _clocked(tmp_path, *, b_values):
    """A clocked no-scan chip with a self-checking suite, SDF and SDC (one port clock)."""
    project, _, _ = _project(tmp_path, inverted=False)
    models = project / "cells_seq.v"
    models.write_text("`timescale 1ns/1ps\n"
                      "module and_cell(input A, input B, output Y); and g(Y, A, B);\n"
                      "  specify (A=>Y)=(1,1); (B=>Y)=(1,1); endspecify endmodule\n"
                      "module dff_cell(input CLK, input D, output reg Q); always @(posedge CLK) Q <= D;\n"
                      "  specify (posedge CLK => (Q +: D))=(1,1); endspecify endmodule\n")
    liberty = project / "toy.lib"
    liberty.write_text(LIBERTY)
    netlist = project / "chip.v"
    netlist.write_text("module chip(clk, a, b, q);\ninput clk;\ninput a;\ninput b;\noutput q;\n"
                       "and_cell g0(.A(a), .B(b), .Y(n));\ndff_cell f0(.CLK(clk), .D(n), .Q(q));\nendmodule\n")
    sdf = project / "chip.sdf"
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip") (DIVIDER /) (TIMESCALE 1ns)\n'
                   '(CELL (CELLTYPE "chip") (INSTANCE) (DELAY (ABSOLUTE (INTERCONNECT a g0/A (1:1:1)) '
                   '(INTERCONNECT b g0/B (1:1:1)))))\n'
                   '(CELL (CELLTYPE "and_cell") (INSTANCE g0) (DELAY (ABSOLUTE (IOPATH A Y (1:1:1) (1:1:1)) '
                   '(IOPATH B Y (1:1:1) (1:1:1)))))\n'
                   '(CELL (CELLTYPE "dff_cell") (INSTANCE f0) (DELAY (ABSOLUTE '
                   '(IOPATH (posedge CLK) Q (1:1:1) (1:1:1))))))\n')
    sdc = project / "chip.sdc"
    sdc.write_text("create_clock -name clk -period 10 [get_ports clk]\n"
                   "set_input_delay 2 -clock clk [get_ports {a b}]\nset_output_delay 2 -clock clk [get_ports q]\n")
    bench = project / "phase2/stage1/sim/tb_unit.v"
    pairs = [(a, b) for a in (0, 1) for b in b_values]
    steps = "".join(f"@(negedge clk); a = {a}; b = {b}; @(posedge clk); #3; if (q === {a & b}) passed = passed + 1;\n"
                    for a, b in pairs)
    bench.write_text("`timescale 1ns/1ps\nmodule tb_unit; reg clk = 0; reg a, b; wire q; integer passed = 0;\n"
                     "chip dut(.clk(clk), .a(a), .b(b), .q(q));\nalways #5 clk = ~clk;\n"
                     f"initial begin\n{steps}@(negedge clk); @(posedge clk); #9;\n"
                     f"$display(\"ORACLE_TB_DONE pass=%0d/{len(pairs)}\", passed); $finish; end\n"
                     "endmodule\n")
    state = {"nl": str(netlist), "sdf": {"nom": str(sdf)}, "sdc": str(sdc)}
    config = {"DESIGN_NAME": "chip", "CELL_VERILOG_MODELS": [str(models)], "DEFAULT_CORNER": "nom", "LIB": [str(liberty)]}
    return project, state, config


@pytest.mark.parametrize("summary", [
    "", "TCHK SUMMARY: built=2", "TCHK SUMMARY: built=0 executed=0 retained=0",
], ids=["missing", "truncated", "zero-built"])
def test_no_scan_grade_requires_a_census_when_sdf_defines_timing_checks(tmp_path, monkeypatch, summary):
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    from flow_native_adapters import Commands

    project, state, config = _clocked(tmp_path, b_values=(0, 1))
    sdf = Path(state["sdf"]["nom"])
    text = sdf.read_text().rstrip().removesuffix("))")
    sdf.write_text(text + " (TIMINGCHECK (SETUP D (posedge CLK) (1:1:1)))))\n")
    model = Path(config["CELL_VERILOG_MODELS"][0])
    model.write_text(model.read_text().replace(
        "specify (posedge CLK", "specify $setup(D, posedge CLK, 1); (posedge CLK"))

    run = Commands.run

    def with_incomplete_census(self, command, *args, **kwargs):
        completed = run(self, command, *args, **kwargs)
        if command[0] == "vvp" and completed is not None and not completed.returncode:
            completed.stdout = re.sub(r"^TCHK SUMMARY: .*?$", "", completed.stdout, flags=re.M)
            completed.stderr = re.sub(r"^TCHK SUMMARY: .*?$", "", completed.stderr, flags=re.M)
            completed.stderr += f"\n{summary}\n"
        return completed

    monkeypatch.setattr(Commands, "run", with_incomplete_census)
    result = flow_atpg.final_patterns(project, tmp_path / "work", state=state, config=config)
    replay, grade = result["native_steps"]
    assert replay["tests"] == replay["passed"] == 4
    assert replay["port_trace"]
    assert replay["delay_and_functional_replay"] == "PASS"
    assert replay["dynamic_timing_checks"]["status"] == replay["status"] == "NOT_MEASURED"
    assert "final_pattern_good_machine_errors" not in result["metrics"]
    assert grade["status"] == "NOT_MEASURED" and not grade["ran"]


@pytest.mark.parametrize("b_values,complete", [((0, 1), True), ((1,), False)])
def test_no_scan_functional_suite_is_fault_graded_at_the_chip_pins(tmp_path, b_values, complete):
    """The suite's own chip-pin waveform is the tester program: a stimulus that never
    sets b low leaves b stuck-at-1 undetected, and the coverage says so."""
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    pytest.importorskip("libparse")
    project, state, config = _clocked(tmp_path, b_values=b_values)
    result = flow_atpg.final_patterns(project, tmp_path / "work", state=state, config=config)
    assert result["metrics"].get("final_pattern_good_machine_errors") == 0, result["detail"]
    grading = result["native_steps"][-1]
    assert grading["name"] == "Icarus.ProductionTestFaultGrade" and grading["status"] == "PASS", result["detail"]
    metrics = result["metrics"]
    assert metrics["production_test_faults"] >= metrics["production_test_detected"] > 0
    # The held clock of q's only flop makes q a constant while q is compared at 0 and at 1.
    assert {"clk sa0", "clk sa1", "f0.CLK sa0", "f0.CLK sa1"} <= set(
        json.loads(next(project.rglob("production_test_grade.json")).read_text())["clock_blocked_detections"])
    report = json.loads(next(project.rglob("production_test_grade.json")).read_text())
    assert report["fresh_replay"] is True and report["fault_free"]["mismatches"] == 0
    undetected = set(report["classes"]["undetected"]) | set(report["classes"]["possibly_detected"])
    assert ("b sa1" in undetected) is not complete
    assert ("b sa0" in undetected) is False


def test_a_functional_set_below_the_stated_floor_is_judged_on_the_shared_bounds(tmp_path):
    """The stated floor is judged on the scan route's test-coverage bounds: below it with only
    unclassified escapes left, the row stays open on them (not PASS); the floor is no longer a question."""
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    pytest.importorskip("libparse")
    project, state, config = _clocked(tmp_path, b_values=(1,))
    cite = [{"document": "input/docs/spec.md", "line": 1, "text": "floor"}]
    (project / "phase1/generated_docs/L24_SIGNOFF.json").write_text(json.dumps({"fields": {"fault_coverage_targets": {
        "stuck_at": {"declaration": "STATED", "value": 98, "citations": cite},
        **{model: {"declaration": "EXPLICIT_NONE", "citations": cite}
           for model in ("transition", "path_delay", "small_delay")}}}}))
    result = flow_atpg.final_patterns(project, tmp_path / "work", state=state, config=config)
    row = _row()
    table = flow_engine.read_json(flow_engine.TABLE)
    features = flow_engine.design_features(project, {"delivery_target": "shippable_gds",
        "entry_step": table["steps"][0]["name"], "verify_through": table["steps"][-1]["name"]}, table)
    finished = flow_engine.finish_step(project, row, row["tool"], flow_engine.ToolResult(**result), config,
                                       features, elapsed=0)
    check = next(m for m in finished["metrics"] if m["metric"] == "production_test_coverage_lower")
    assert check["value"] < 98 and check["status"] == "NOT_MEASURED" and "straddle" in check["missing"]
    assert finished["status"] == "NOT_MEASURED"
    assert not [m for m in finished["metrics"] if m["metric"].startswith("signoff_input:fault_coverage_targets")]
