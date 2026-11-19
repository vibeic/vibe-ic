"""Without scan, the final pattern replay counts the functional suite's own good-machine errors."""
import json
import shutil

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
    rows = result["native_steps"]
    assert [row["name"] for row in rows] == ["Icarus.GLS"] and rows[0]["corner"] == "nom"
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
    rows = result["native_steps"]
    assert sorted(row["corner"] for row in rows) == ["max_slow", "nom"], rows
    assert "other native SDF corners unmeasured: []" in result["detail"]
    assert result["metrics"].get("final_pattern_good_machine_errors") == errors, result
    assert {row["corner"]: row["status"] for row in rows}["max_slow"] == ("PASS" if errors == 0 else "FAIL")
