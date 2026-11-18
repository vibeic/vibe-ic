"""Production test-set fault grading: fault universe, bench wrapping, structural classes, coverage bounds."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import flow_atpg  # noqa: E402
import production_test_fault_grade as grader  # noqa: E402

NETLIST = """module chip (clk, a, b, y, so);
  input clk;
  input a;
  input b;
  output y;
  output so;
  PAD_IN pa (.PAD(a), .PU(t0), .Y(ai));
  TIE_LO tl (.ZN(t0));
  BUF bt (.I(t0), .Z(t1));
  AND2 g0 (.A1(ai), .A2(b), .Z(y));
  INV spare (.I(t1), .ZN(dangling));
  FF f0 (.D(ai), .SI(b), .CLK(clk), .Q(so));
  FILL fill0 ();
endmodule
"""

LOGIC = {
    "PAD_IN": {"outputs": {"Y"}, "constant_outputs": {}, "buffer_outputs": {"Y": "PAD"}, "unread_inputs": {"PU"}},
    "TIE_LO": {"outputs": {"ZN"}, "constant_outputs": {"ZN": 0}, "buffer_outputs": {}, "unread_inputs": set()},
    "BUF": {"outputs": {"Z"}, "constant_outputs": {}, "buffer_outputs": {"Z": "I"}, "unread_inputs": set()},
    "AND2": {"outputs": {"Z"}, "constant_outputs": {}, "buffer_outputs": {}, "unread_inputs": set()},
    "INV": {"outputs": {"ZN"}, "constant_outputs": {}, "buffer_outputs": {}, "unread_inputs": set()},
    "FF": {"outputs": {"Q"}, "constant_outputs": {}, "buffer_outputs": {}, "unread_inputs": set()},
}


def _production_target(project, value):
    path = project / "phase1/generated_docs/L24_SIGNOFF.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    targets = {model: {"declaration": "EXPLICIT_NONE"} for model in
               ("stuck_at", "transition", "path_delay", "small_delay")}
    if value != "none_stated":
        targets["stuck_at"] = {"declaration": "STATED", "value": value}
    path.write_text(json.dumps({"fields": {"fault_coverage_targets": targets}}))


def test_fault_universe_is_every_pin_connection_and_port_bit():
    ports, sites = grader.fault_sites(NETLIST, "chip")
    assert [port["name"] for port in ports] == ["clk", "a", "b", "y", "so"]
    assert "pa.PU" in sites and "f0.CLK" in sites and "g0.Z" in sites
    assert not any(site.startswith("fill0") for site in sites)
    assert len(sites) == len(set(sites)) == 5 + 15


def test_structural_classes():
    faults = ["tl.ZN sa0", "tl.ZN sa1", "bt.Z sa0", "bt.Z sa1", "pa.PU sa0", "pa.PU sa1",
              "spare.I sa1", "spare.ZN sa0", "g0.A1 sa0", "f0.SI sa1"]
    classes = grader.structural_classes(NETLIST, "chip", faults, LOGIC, ['"f0"'])
    assert classes["tl.ZN sa0"] == "tied"           # stuck at the value it already carries
    assert classes["bt.Z sa0"] == "tied"            # constant followed through a buffer
    assert classes["pa.PU sa0"] == "tied"
    assert classes["pa.PU sa1"] == "needs_pad_parametric_test"   # unread pin, opposite of its tie
    assert classes["spare.ZN sa0"] == "unobservable"
    assert classes["spare.I sa1"] == "unobservable"
    assert classes["bt.Z sa1"] == "unobservable"     # its only load is the spare cell
    assert classes["g0.A1 sa0"] is None              # observable at port y: not classified
    assert classes["f0.SI sa1"] is None              # a scan-chain flop pin is an observation point


def test_tie_output_feeding_only_unread_pins_needs_a_parametric_test():
    netlist = NETLIST.replace("BUF bt (.I(t0), .Z(t1));", "")
    classes = grader.structural_classes(netlist, "chip", ["tl.ZN sa1"], LOGIC, ['"f0"'])
    assert classes["tl.ZN sa1"] == "needs_pad_parametric_test"


def test_coverage_bounds_keep_unclassified_faults_in_the_lower_bound():
    lower, upper = grader.coverage_bounds(total=100, detected=80, undetectable_in_design=10, not_proven=5)
    assert lower == pytest.approx(100 * 80 / 90)
    assert upper == pytest.approx(100 * 80 / 85)


@pytest.mark.parametrize("lower,upper,expected_metric,expected_limit", [
    (98.5, 99.0, "production_test_coverage_lower", {"min": 98.0}),   # PASS on the lower bound
    (94.0, 94.9, "production_test_coverage_upper", {"min": 98.0}),   # FAIL: even the upper bound is below
    (97.0, 99.0, "production_test_coverage_lower", None),           # straddles: NOT_MEASURED
])
def test_declared_target_is_judged_on_the_bounds(tmp_path, monkeypatch, lower, upper, expected_metric, expected_limit):
    _production_target(tmp_path, 98.0)
    monkeypatch.setattr(flow_atpg, "_standalone_coverage_checks",
                        lambda project, metric: [{"metric": "final_test_pattern_coverage", "operator": "within_declared_bounds",
                                          "limit": {"min": 98.0}, "source": {"file": "doc", "line": 1}}])
    checks = flow_atpg.declared_production_test_checks(
        tmp_path, metrics={"production_test_coverage_lower": lower, "production_test_coverage_upper": upper})
    assert len(checks) == 1
    assert checks[0]["metric"] == expected_metric and checks[0]["limit"] == expected_limit
    assert ("missing" in checks[0]) == (expected_limit is None)


def test_no_declared_target_makes_no_check(tmp_path, monkeypatch):
    _production_target(tmp_path, "none_stated")
    monkeypatch.setattr(flow_atpg, "_standalone_coverage_checks", lambda project, metric: [])
    assert flow_atpg.declared_production_test_checks(tmp_path, metrics={}) == []


def test_bench_adds_one_fault_loop_to_the_stil_replay_bench(tmp_path):
    native = {"signals": [{"name": '"a"', "role": "In"}, {"name": '"y"', "role": "Out"}],
              "cycles": [{"period": "'10ns'", "pins": [
                  {"name": '"a"', "wfc": "1", "events": [{"event": "U", "time": "'0ns'"}]},
                  {"name": '"y"', "wfc": "H", "events": [{"event": "H", "time": "'5ns'"}]}]}]}
    ports = [{"name": "a", "direction": "input", "left": None, "right": None},
             {"name": "y", "direction": "output", "left": None, "right": None}]
    source, facts = grader.bench(native, "chip", ports, ["a", "g0.Z"], tmp_path / "events.hex")
    assert facts["rows"] == 2
    assert source.count("force ") == 4 and source.count("release ") == 2
    assert "fault = fault_first; fault <= fault_last" in source
    assert "hit_hard" in source and "STIL_REPLAY_MISMATCH" in source


@pytest.mark.parametrize("returncode,data,valid,expected", [
    (1, {"atpg_exit": 0, "stuck_at_ge_target": False}, True, ("PASS", 0)),   # below the target: observed only
    (1, {"atpg_exit": 70}, False, ("FAIL", 1)),                              # a real tool failure still fails row 74
    (0, {"atpg_exit": 0}, True, ("PASS", 0)),
    (2, {}, False, ("NOT_MEASURED", 2)),
    (None, {}, False, ("NOT_MEASURED", None)),
])
def test_row_74_fails_on_tool_errors_not_on_the_declared_target(returncode, data, valid, expected):
    assert flow_atpg._stuck_at_status(returncode, data, valid) == expected


def test_no_serial_stuck_at_stil_gives_no_production_metrics(tmp_path):
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    assert flow_atpg._production_test_grading(tmp_path, tmp_path, state={"nl": str(netlist)},
                                              config={"DESIGN_NAME": "chip"}) == ({}, [], "")


@pytest.mark.parametrize("capable,reason", [
    ((False, "the image's openstil-write has no scan-protocol mode (unknown option)"),
     "could not be graded: the image's openstil-write has no scan-protocol mode"),
    ((True, ""), "no serial scan-protocol stuck-at STIL"),
])
def test_a_declared_target_without_a_production_grading_reads_not_measured(tmp_path, monkeypatch, capable, reason):
    import flow_engine as engine
    import serial_scan_stil
    _production_target(tmp_path, 98.0)
    (tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({
        "fields": {"dft_intent_status": "REQUIRED", "scan_required": True}}))
    monkeypatch.setattr(serial_scan_stil, "scan_tools_capable", lambda: capable)
    monkeypatch.setattr(flow_atpg, "_standalone_coverage_checks",
                        lambda project, metric: [{"metric": "final_test_pattern_coverage", "operator": "within_declared_bounds",
                                                  "limit": {"min": 98.0}, "source": {"file": "doc", "line": 1}}])
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "final_test_pattern_replay")
    native = engine.ToolResult(True, 0, {"final_pattern_good_machine_errors": 0}, native_steps=[{
        "name": "TestPatternReplay", "ran": True, "exit_code": 0, "status": "PASS"}])
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds"},
                                     engine.read_json(engine.TABLE))
    result = engine.finish_step(tmp_path, row, row["tool"], native, {}, features, elapsed=0)
    assert result["status"] == "NOT_MEASURED"
    check = next(item for item in result["metrics"] if item["metric"] == "production_test_coverage_lower")
    assert check["status"] == "NOT_MEASURED" and reason in check["missing"]


def _pin(name, wfc, *events):
    return {"name": f'"{name}"', "wfc": wfc, "events": [{"event": e, "time": t} for e, t in events]}


def test_scan_preload_applies_the_complete_shift_data_cycle_then_clock_pulse():
    data = {"period": "'24ns'", "pins": [_pin("clk", "0"), _pin("se", "1", ("U", "'4.8ns'")),
                                         _pin("si", "1", ("U", "'4.8ns'")), _pin("so", "H", ("H", "'19.2ns'"))]}
    pulse = {"period": "'24ns'", "pins": [_pin("clk", "P", ("U", "'12ns'"), ("D", "'18ns'")), _pin("se", "1"),
                                          _pin("si", "1"), _pin("so", "X", ("X", "'19.2ns'"))]}
    native = {"signals": [], "cycles": [{"statement": "ParametricMeasure"}, data, pulse],
              "scan_chains": [{"scan_in": '"si"', "scan_out": '"so"', "clocks": ['"clk"'], "length": 3}]}
    load = grader.scan_preload_cycles(native, 0)
    assert len(load) == 6                                   # (data, pulse) per cell
    first = {pin["name"]: pin for pin in load[0]["pins"]}
    assert first['"si"']["events"] == [{"event": "D", "time": "'4.8ns'"}]
    assert all(not pin["events"] for pin in load[0]["pins"] if pin["name"] == '"so"')
    check = grader.scan_preload_cycles(native, 1, compare=True)
    strobes = [event["event"] for cycle in check for pin in cycle["pins"] if pin["name"] == '"so"'
               for event in pin["events"]]
    assert strobes == ["H"] * 6


def test_scan_preload_uses_one_cycle_when_it_applies_data_before_its_clock_rise():
    shift = {"period": "'24ns'", "pins": [_pin("clk", "P", ("U", "'12ns'"), ("D", "'18ns'")),
                                          _pin("si", "1", ("U", "'4.8ns'")), _pin("so", "H", ("H", "'2ns'"))]}
    native = {"signals": [], "cycles": [shift],
              "scan_chains": [{"scan_in": '"si"', "scan_out": '"so"', "clocks": ['"clk"'], "length": 4}]}
    assert len(grader.scan_preload_cycles(native, 1)) == 4
    assert grader.scan_preload_cycles({**native, "scan_chains": []}, 1) == []


def test_absent_pad_parametric_file_covers_nothing(tmp_path):
    assert grader.pad_parametric_detections(tmp_path / grader.PAD_PARAMETRIC_FILE, ["g0.Z sa0"], {}) == ([], [], [])


def test_pad_parametric_detections_credit_faults_the_scan_set_misses(tmp_path):
    path = tmp_path / grader.PAD_PARAMETRIC_FILE
    path.write_text(json.dumps({"detected": ["pa.PU sa1", "po.OE sa0", "g0.Z sa0", "spare.ZN sa0"],
                                "evidence": {"pa.PU sa1": {"cell": "PAD_IN", "pin": "PU"}}}))
    structural = {"pa.PU sa1": "needs_pad_parametric_test", "po.OE sa0": None, "g0.Z sa0": None,
                  "spare.ZN sa0": "unobservable"}
    covered, ignored, contradictions = grader.pad_parametric_detections(path, ["g0.Z sa0"], structural)
    assert covered == ["pa.PU sa1", "po.OE sa0"]       # parametric group and a not-classified fault
    assert ignored == ["g0.Z sa0"]                      # already detected by the scan set
    assert contradictions == ["spare.ZN sa0"]           # classified undetectable in the design
    lower, _ = grader.coverage_bounds(total=100, detected=80 + len(covered), undetectable_in_design=10, not_proven=0)
    assert lower == pytest.approx(100 * 82 / 90)


def test_input_pins_are_graded_on_their_own_branch_wires():
    text, branches = grader.branch_netlist(NETLIST.replace("(.I(t1)", "(.I(\\esc.net[3] )"), "chip", LOGIC)
    assert branches["g0.A1"] and branches["f0.SI"] and "pa.Y" not in branches and "g0.Z" not in branches
    wire = branches["g0.A1"]
    assert f".A1({wire})" in text and f"assign {wire} = ai;" in text
    assert f"assign {branches['spare.I']} = \\esc.net[3] ;" in text   # escaped name keeps its terminating space
    assert grader._reference("g0.A1", [], branches) == f"dut.{wire}"
    assert grader._reference("g0.Z", [], branches) == "dut.g0.Z"


@pytest.mark.parametrize("scan_detected,parametric,named", [
    (["w.I sa0", "g.Z sa1"], None, "w.I sa0"),                  # the scan set detects an unobservable fault
    (["g.Z sa1"], ["s.I sa1"], "s.I sa1"),                      # a pad parametric test does
])
def test_a_detected_fault_classified_undetectable_makes_the_grading_not_measured(
        tmp_path, monkeypatch, scan_detected, parametric, named):
    import flow_native_verification
    import sdf_gate_sim
    serial = tmp_path / "replay/run/stuck_at/serial/native_readback"
    serial.mkdir(parents=True)
    (serial / "native_stil_expanded.json").write_text(json.dumps({"signals": [], "cycles": [], "scan_chains": []}))
    (serial / "stil_roundtrip.json").write_text(json.dumps({"model": "stuck_at", "form": "serial_scan_protocol"}))
    if parametric:
        (serial.parent / grader.PAD_PARAMETRIC_FILE).write_text(json.dumps({"detected": parametric}))
    undetected = [fault for fault in ["w.I sa0", "s.I sa1", "t.ZN sa0"] if fault not in scan_detected]
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, netlist: ("lib",))
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, text, config: (Path(nl), []))
    monkeypatch.setattr(sdf_gate_sim, "verilog_model_closure", lambda declared, used: {"files": []})
    monkeypatch.setattr(sdf_gate_sim, "missing_empty_cell_stubs", lambda text, used, models: [])
    monkeypatch.setattr(grader, "liberty_logic", lambda paths: {})
    monkeypatch.setattr(grader, "grade", lambda *args, **kwargs: {
        "status": "PASS", "faults": 4, "detected": len(scan_detected), "possibly_detected": 0, "fault_coverage_pct": 50.0,
        "classes": {"detected": scan_detected, "possibly_detected": [], "undetected": undetected}})
    monkeypatch.setattr(grader, "structural_classes", lambda text, top, faults, logic, chain: {
        "w.I sa0": "unobservable", "g.Z sa1": None, "s.I sa1": "unobservable", "t.ZN sa0": "tied"})
    metrics, steps, detail = flow_atpg._production_test_grading(
        tmp_path, tmp_path / "replay", state={"nl": str(netlist)}, config={"DESIGN_NAME": "chip"})
    assert steps[0]["status"] == "NOT_MEASURED" and named in detail
    assert metrics == {"production_test_contradictions": 1}
    report = json.loads((tmp_path / "replay/run/stuck_at/serial/production_test_grade/production_test_grade.json").read_text())
    assert report["contradictions"] == [named]


COMPILE_MODELS = """`timescale 1ns/1ps
module BUF(input I, output Z); assign Z = I; endmodule
module AND2(input A1, input A2, output Z); assign Z = A1 & A2; endmodule
module BIDI(input A, input OE, inout PAD); assign PAD = OE ? A : 1'bz; endmodule
module TIEH(output Z); assign Z = 1'b1; endmodule
"""

COMPILE_NETLIST = """module chip (a, x, y, p);
  input a;
  input [1:0] x;
  output y;
  inout p;
  wire \\esc.n[3] ;
  wire [1:0] bus;
  wire n1, hi, dang;
  BUF b0 (.I(a), .Z(\\esc.n[3] ));
  BUF b1 (.I(x[1]), .Z(bus[0]));
  AND2 g0 (.A1(\\esc.n[3] ), .A2(bus[0]), .Z(n1));
  TIEH t0 (.Z(hi));
  AND2 g1 (.A1(n1), .A2(1'b1), .Z(y));
  BUF b2 (.I(), .Z(dang));
  BIDI pd (.A(n1), .OE(hi), .PAD(p));
endmodule
"""

COMPILE_LOGIC = {"BUF": {"outputs": {"Z"}}, "AND2": {"outputs": {"Z"}}, "BIDI": {"outputs": {"PAD"}},
                 "TIEH": {"outputs": {"Z"}, "constant_outputs": {"Z": 1}}}


def _cycle(a, x0, x1, y):
    pins = [_pin("a", a, ("U" if a == "1" else "D", "'0ns'")), _pin("x[0]", x0, ("U" if x0 == "1" else "D", "'0ns'")),
            _pin("x[1]", x1, ("U" if x1 == "1" else "D", "'0ns'")), _pin("y", y, (y, "'5ns'"))]
    return {"period": "'10ns'", "pins": pins}


def test_branch_wired_netlist_compiles_and_grades_in_icarus(tmp_path):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(COMPILE_MODELS)
    (tmp_path / "chip.v").write_text(COMPILE_NETLIST)
    native = {"signals": [{"name": '"a"', "role": "In"}, {"name": '"x[0]"', "role": "In"},
                          {"name": '"x[1]"', "role": "In"}, {"name": '"y"', "role": "Out"}],
              "cycles": [_cycle("1", "0", "1", "H"), _cycle("0", "0", "1", "L"), _cycle("1", "0", "0", "L"),
                         _cycle("1", "1", "1", "H")]}
    (tmp_path / "patterns.json").write_text(json.dumps(native))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "patterns.json",
                          tmp_path / "work", jobs=2, logic=COMPILE_LOGIC)
    assert report["compile_exit"] == 0, (tmp_path / "work/compile.log").read_text()
    assert report["status"] == "PASS" and report["fault_free"]["mismatches"] == 0
    assert "b2.I sa0" not in report["classes"]["detected"] + report["classes"]["undetected"]   # unconnected pin
    detected = set(report["classes"]["detected"])
    assert {"g0.A1 sa0", "g0.A1 sa1", "b1.I sa0", "a sa0"} <= detected
    assert "g1.A2 sa1" not in detected                                   # pin tied to 1, stuck at 1


def test_an_input_read_only_by_an_unloaded_output_is_unobservable():
    netlist = """module chip (a, en, oe, p);
  input a;
  input en;
  input oe;
  inout p;
  BIDI pd (.A(a), .OE(oe), .IE(en), .PAD(p), .Y(unused));
endmodule
"""
    logic = {"BIDI": {"outputs": {"PAD", "Y"}, "constant_outputs": {}, "buffer_outputs": {}, "unread_inputs": set(),
                      "reads": {"PAD": {"A", "OE"}, "Y": {"IE"}}}}
    classes = grader.structural_classes(netlist, "chip", ["pd.IE sa1", "pd.A sa0", "pd.OE sa0"], logic, [])
    assert classes["pd.IE sa1"] == "unobservable"     # read only by Y, and Y has no load
    assert classes["pd.A sa0"] is None and classes["pd.OE sa0"] is None
    without = {"BIDI": {key: value for key, value in logic["BIDI"].items() if key != "reads"}}
    assert grader.structural_classes(netlist, "chip", ["pd.IE sa1"], without, [])["pd.IE sa1"] is None


def test_flip_flop_outputs_read_their_group_pins(tmp_path):
    pytest.importorskip("libparse")
    lib = tmp_path / "cells.lib"
    lib.write_text("""library (t) {
  cell (DFF) {
    ff ("IQ", "IQN") { clocked_on : "CLK"; next_state : "D"; clear : "!RN"; }
    pin (CLK) { direction : input; }
    pin (D) { direction : input; }
    pin (RN) { direction : input; }
    pin (SPARE) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
}
""")
    reads = grader.liberty_logic([lib])["DFF"]["reads"]["Q"]
    assert reads == {"CLK", "D", "RN"}


def test_clock_gate_statetable_inputs_are_read_and_observable_through_gclk(tmp_path):
    pytest.importorskip("libparse")
    lib = tmp_path / "cells.lib"
    lib.write_text("""library (t) {
  cell (ICG) {
    clock_gating_integrated_cell : "latch_posedge";
    statetable ("CLK GATE", "M0") {
      table : "L L : - : L, L H : - : H, H - : - : N";
    }
    pin (CLK) { direction : input; clock_gate_clock_pin : true; }
    pin (GATE) { direction : input; clock_gate_enable_pin : true; }
    pin (M0) { direction : internal; internal_node : "M0"; }
    pin (GCLK) { direction : output; clock_gate_out_pin : true; state_function : "(CLK*M0)"; }
  }
}
""")
    logic = grader.liberty_logic([lib])
    assert logic["ICG"]["unread_inputs"] == set()
    assert logic["ICG"]["reads"]["GCLK"] == {"CLK", "GATE"}
    netlist = ("module chip (clk, en, d, q);\n  input clk;\n  input en;\n  input d;\n  output q;\n"
               "  ICG g0 (.CLK(clk), .GATE(en), .GCLK(gc));\n  SDFF f0 (.D(d), .CLK(gc), .Q(q));\nendmodule\n")
    faults = ["g0.CLK sa0", "g0.GATE sa0", "g0.GATE sa1"]
    classes = grader.structural_classes(netlist, "chip", faults, logic, ["f0"])
    assert classes == {fault: None for fault in faults}      # observable through GCLK, not classed out


RESET_LOGIC = {
    "NOR2": {"outputs": {"ZN"}, "asynchronous_inputs": set()},
    "BUF": {"outputs": {"Z"}, "asynchronous_inputs": set()},
    "SDFF": {"outputs": {"Q"}, "asynchronous_inputs": set()},            # synchronous scan flop
    "DFFR": {"outputs": {"Q"}, "asynchronous_inputs": {"RN"}},           # asynchronous reset pin
}


def _reset_netlist(body):
    return f"module chip (clk, rst, d, q);\n  input clk;\n  input rst;\n  input d;\n  output q;\n{body}endmodule\n"


def test_a_synchronous_reset_reaches_no_asynchronous_pin():
    netlist = _reset_netlist("  BUF b0 (.I(rst), .Z(r1));\n  NOR2 g0 (.A1(r1), .A2(d), .ZN(n));\n"
                             "  SDFF f0 (.D(n), .CLK(clk), .Q(q));\n")
    assert grader.asynchronous_pins_reached(netlist, "chip", "rst", RESET_LOGIC) == []


def test_an_asynchronous_reset_flop_keeps_the_reset_constrained():
    netlist = _reset_netlist("  BUF b0 (.I(rst), .Z(r1));\n  DFFR f0 (.D(d), .CLK(clk), .RN(r1), .Q(q));\n")
    assert grader.asynchronous_pins_reached(netlist, "chip", "rst", RESET_LOGIC) == ["f0.RN"]


def test_a_reset_reaching_one_asynchronous_pin_among_synchronous_gates_keeps_the_constraint():
    netlist = _reset_netlist("  NOR2 g0 (.A1(rst), .A2(d), .ZN(n));\n  SDFF f0 (.D(n), .CLK(clk), .Q(q0));\n"
                             "  SDFF f1 (.D(rst), .CLK(clk), .Q(s));\n  DFFR f2 (.D(d), .CLK(clk), .RN(s), .Q(q));\n")
    assert grader.asynchronous_pins_reached(netlist, "chip", "rst", RESET_LOGIC) == ["f2.RN"]   # through a flop too


def test_a_reset_reaching_a_cell_outside_the_liberty_keeps_the_constraint():
    netlist = _reset_netlist("  BUF b0 (.I(rst), .Z(r1));\n  MACRO u1 (.RN(r1), .D(d), .Q(q));\n")
    assert grader.asynchronous_pins_reached(netlist, "chip", "rst", RESET_LOGIC) == [
        "u1.RN (cell not in Liberty)"]


def test_a_reset_reaching_a_statetable_cell_keeps_the_constraint():
    logic = dict(RESET_LOGIC, ICG={"outputs": {"GCLK"}, "asynchronous_inputs": set(), "statetable": True})
    netlist = _reset_netlist("  BUF b0 (.I(rst), .Z(r1));\n  ICG g1 (.CLK(clk), .GATE(r1), .GCLK(gc));\n"
                             "  SDFF f0 (.D(d), .CLK(gc), .Q(q));\n")
    assert grader.asynchronous_pins_reached(netlist, "chip", "rst", logic) == ["g1.GATE (statetable cell)"]


def test_liberty_marks_clear_and_preset_pins_asynchronous(tmp_path):
    pytest.importorskip("libparse")
    lib = tmp_path / "cells.lib"
    lib.write_text("""library (t) {
  cell (DFFRS) {
    ff ("IQ", "IQN") { clocked_on : "CLK"; next_state : "D"; clear : "!RN"; preset : "!SETN"; }
    pin (CLK) { direction : input; }
    pin (D) { direction : input; }
    pin (RN) { direction : input; }
    pin (SETN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
}
""")
    assert grader.liberty_logic([lib])["DFFRS"]["asynchronous_inputs"] == {"RN", "SETN"}


def test_a_failed_grading_is_not_reported_as_a_missing_stil():
    reason = flow_atpg._ungraded_reason({"production_test_grading_failed": 1})
    assert "grading did not complete" in reason and "no serial" not in reason


def test_a_simulator_signal_death_is_retried_once_and_named(tmp_path, monkeypatch):
    calls = []

    class Done:
        def __init__(self, code, out):
            self.returncode, self.stdout, self.stderr = code, out, ""

    def fake_run(argv, **kwargs):
        if argv[0] == "iverilog":
            return Done(0, "")
        first = int(argv[3].split("=")[1])
        calls.append(first)
        if first == -1:
            return Done(0, "FAULT_GRADE -1 0 0 0 1 2 0\n")
        return Done(-11, "")
    monkeypatch.setattr(grader.subprocess, "run", fake_run)
    monkeypatch.setattr(grader, "bench", lambda *args, **kwargs: ("", {"rows": 1, "times_ps": [0], "pin_names": [],
                                                                       "preload_cycles": 0, "readback_strobes": 0}))
    (tmp_path / "chip.v").write_text("module chip (a);\n  input a;\nendmodule\n")
    (tmp_path / "p.json").write_text(json.dumps({"signals": [], "cycles": []}))
    report = grader.grade(tmp_path / "chip.v", "chip", [], tmp_path / "p.json", tmp_path / "w", jobs=1)
    assert report["status"] == "NOT_MEASURED" and "exit -11 on faults 0-1" in report["detail"]
    assert calls.count(0) == 2 and len(report["vvp_crashes"]) == 2
    assert report["detected"] == 0 and report["undetected"] == 0      # nothing counted as undetected
    assert report["vvp_command"][0] == "vvp"


def test_a_crash_that_passes_on_retry_is_graded_and_disclosed(tmp_path, monkeypatch):
    attempts = []

    class Done:
        def __init__(self, code, out):
            self.returncode, self.stdout, self.stderr = code, out, ""

    def fake_run(argv, **kwargs):
        if argv[0] == "iverilog":
            return Done(0, "")
        first = int(argv[3].split("=")[1])
        if first == -1:
            return Done(0, "FAULT_GRADE -1 0 0 0 1 2 0\n")
        attempts.append(first)
        if len(attempts) == 1:
            return Done(-11, "")
        return Done(0, "FAULT_GRADE 0 1 1 0 1 2 1\nFAULT_GRADE 1 0 0 0 2 2 0\n")
    monkeypatch.setattr(grader.subprocess, "run", fake_run)
    monkeypatch.setattr(grader, "bench", lambda *args, **kwargs: ("", {"rows": 1, "times_ps": [0, 1], "pin_names": [],
                                                                       "preload_cycles": 0, "readback_strobes": 0}))
    (tmp_path / "chip.v").write_text("module chip (a);\n  input a;\nendmodule\n")
    (tmp_path / "p.json").write_text(json.dumps({"signals": [], "cycles": []}))
    report = grader.grade(tmp_path / "chip.v", "chip", [], tmp_path / "p.json", tmp_path / "w", jobs=1)
    assert report["status"] == "PASS" and report["vvp_crashes"] == [{"faults": [0, 1], "attempt": 1, "exit": -11}]
    assert report["detected"] == 1 and report["undetected"] == 1


def test_a_retried_crash_reaches_the_row_detail(tmp_path, monkeypatch):
    import flow_native_verification
    import sdf_gate_sim
    serial = tmp_path / "replay/run/stuck_at/serial/native_readback"
    serial.mkdir(parents=True)
    (serial / "native_stil_expanded.json").write_text(json.dumps({"signals": [], "cycles": [], "scan_chains": []}))
    (serial / "stil_roundtrip.json").write_text(json.dumps({"model": "stuck_at", "form": "serial_scan_protocol"}))
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, netlist: ("lib",))
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, text, config: (Path(nl), []))
    monkeypatch.setattr(sdf_gate_sim, "verilog_model_closure", lambda declared, used: {"files": []})
    monkeypatch.setattr(sdf_gate_sim, "missing_empty_cell_stubs", lambda text, used, models: [])
    monkeypatch.setattr(grader, "liberty_logic", lambda paths: {})
    monkeypatch.setattr(grader, "grade", lambda *args, **kwargs: {
        "status": "PASS", "faults": 2, "detected": 1, "possibly_detected": 0, "fault_coverage_pct": 50.0,
        "vvp_crashes": [{"faults": [0, 1], "attempt": 1, "exit": -11}],
        "classes": {"detected": ["g.Z sa1"], "possibly_detected": [], "undetected": ["g.Z sa0"]}})
    monkeypatch.setattr(grader, "structural_classes", lambda text, top, faults, logic, chain: {f: None for f in faults})
    metrics, steps, detail = flow_atpg._production_test_grading(
        tmp_path, tmp_path / "replay", state={"nl": str(netlist)}, config={"DESIGN_NAME": "chip"})
    assert steps[0]["status"] == "PASS"
    assert "died by a signal 1 time(s)" in detail and "faults 0-1 exit -11" in detail


def _second_simulator_inputs(tmp_path, monkeypatch, *, golden_errors=0, omit_fault=False, golden_checks=2):
    from types import SimpleNamespace
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(a,y);\n input a;\n output y;\n assign y=a;\n endmodule")
    (tmp_path / "production_fault_grade_tb.v").write_text("module production_fault_grade_tb; endmodule")
    (tmp_path / "events.waits").write_text("0000000000000010\n")
    primary = {"netlist": str(netlist), "top": "chip", "fault_free": {"checks": 2, "mismatches": 0}, "classes": {
        "detected": ["a sa0", "y sa0"], "possibly_detected": [], "undetected": ["a sa1", "y sa1"]}}
    monkeypatch.setattr(grader.shutil, "which", lambda name: "/bin/xezim")
    commands = []

    def native(command, **kwargs):
        commands.append(command)
        first = int(next(arg.split("=")[1] for arg in command if arg.startswith("+FIRST=")))
        last = int(next(arg.split("=")[1] for arg in command if arg.startswith("+LAST=")))
        if first < 0:
            text = f"FAULT_GRADE -1 0 0 0 2 {golden_checks} {golden_errors}\n" if golden_checks is not None else ""
        else:
            text = "".join(f"FAULT_GRADE {fault} {int(fault < 2)} {int(fault < 2)} 0 2 2 0\n"
                           for fault in range(first, last + 1) if not (omit_fault and fault == 3))
        return SimpleNamespace(returncode=0, stdout=text, stderr="")

    monkeypatch.setattr(grader.subprocess, "run", native)
    return primary, commands


def test_second_simulator_reports_every_fault_without_changing_primary(tmp_path, monkeypatch):
    primary, commands = _second_simulator_inputs(tmp_path, monkeypatch)
    before = json.dumps(primary)
    observed = grader.second_simulator(primary, [tmp_path / "models.v"], tmp_path, jobs=2)
    assert observed["status"] == "NOT_MEASURED"
    assert observed["qualified"] is False
    assert "not qualified" in observed["detail"]
    assert observed["counts"] == {"both": 1, "first_only": 1, "second_only": 1, "neither": 1}
    assert len(observed["per_fault"]) == 4
    assert {row["fault"] for row in observed["disagreements"]} == {"a sa1", "y sa0"}
    assert json.dumps(primary) == before
    assert all("+nospecify" in command for command in commands)
    assert all(command[command.index("--max-time") + 1].endswith("ps") for command in commands)


@pytest.mark.parametrize("golden_errors,omit_fault,reason", [
    (1, False, "fault-free replay"), (0, True, "did not complete"),
])
def test_incomplete_second_simulation_is_not_an_undetected_fault(tmp_path, monkeypatch, golden_errors,
                                                                 omit_fault, reason):
    primary, commands = _second_simulator_inputs(tmp_path, monkeypatch, golden_errors=golden_errors,
                                                omit_fault=omit_fault)
    observed = grader.second_simulator(primary, [], tmp_path, jobs=2)
    assert observed["status"] == "NOT_MEASURED" and reason in observed["detail"]
    assert "counts" not in observed
    if golden_errors:
        assert len(commands) == 1
    else:
        assert observed["ungraded_faults"] == ["y sa1"]


def test_matching_second_simulator_is_a_measured_comparison(tmp_path, monkeypatch):
    primary, _ = _second_simulator_inputs(tmp_path, monkeypatch)
    primary["classes"] = {"detected": ["a sa0", "a sa1"], "possibly_detected": [],
                          "undetected": ["y sa0", "y sa1"]}
    observed = grader.second_simulator(primary, [], tmp_path, jobs=2)
    assert observed["status"] == "MEASURED" and observed["qualified"] is True
    assert observed["disagreements"] == []


@pytest.mark.parametrize("requested", [False, True, "launch_error", "observation_error"])
def test_second_comparison_is_opt_in_and_keeps_first_verdict(tmp_path, monkeypatch, requested):
    import flow_native_verification
    import sdf_gate_sim
    monkeypatch.delenv("VIBEIC_SECOND_FAULT_SIMULATOR", raising=False)
    if requested:
        monkeypatch.setenv("VIBEIC_SECOND_FAULT_SIMULATOR", "xezim")
    serial = tmp_path / "replay/run/stuck_at/serial/native_readback"
    serial.mkdir(parents=True)
    (serial / "native_stil_expanded.json").write_text(json.dumps({"scan_chains": []}))
    (serial / "stil_roundtrip.json").write_text(json.dumps({"model": "stuck_at", "form": "serial_scan_protocol"}))
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *args: ("lib",))
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, text, config: (Path(nl), []))
    monkeypatch.setattr(sdf_gate_sim, "verilog_model_closure", lambda *args: {"files": []})
    monkeypatch.setattr(sdf_gate_sim, "missing_empty_cell_stubs", lambda *args: [])
    monkeypatch.setattr(grader, "liberty_logic", lambda paths: {})
    monkeypatch.setattr(grader, "grade", lambda *args, **kwargs: {
        "status": "PASS", "faults": 2, "detected": 1, "possibly_detected": 0, "fault_coverage_pct": 50.0,
        "classes": {"detected": ["g.Z sa1"], "possibly_detected": [], "undetected": ["g.Z sa0"]}})
    monkeypatch.setattr(grader, "structural_classes", lambda text, top, faults, logic, chain: {f: None for f in faults})
    calls, primary_saved = [], []
    def compare(*args, **kwargs):
        calls.append(True)
        if isinstance(requested, str):
            saved = next((tmp_path / "replay").rglob("production_test_grade.json"), None)
            primary_saved.append(saved is not None)
            if saved is not None:
                data = json.loads(saved.read_text())
                assert data["status"] == "PASS" and data["detected"] == 1
            if requested == "launch_error":
                raise OSError(8, "Exec format error")
            raise RuntimeError("observer failed")
        return {"status": "NOT_MEASURED", "qualified": False, "detail": "Second engine not qualified: disagreement."}
    monkeypatch.setattr(grader, "second_simulator", compare)
    clock = iter([0.0, 722.0, 3281.0])
    monkeypatch.setattr(flow_atpg.time, "monotonic", lambda: next(clock))
    metrics, steps, detail = flow_atpg._production_test_grading(
        tmp_path, tmp_path / "replay", state={"nl": str(netlist)}, config={"DESIGN_NAME": "chip"})
    assert calls == ([True] if requested else [])
    if isinstance(requested, str):
        assert primary_saved == [True]
    assert steps[0]["status"] == "PASS" and metrics["production_test_detected"] == 1
    report = json.loads(next((tmp_path / "replay").rglob("production_test_grade.json")).read_text())
    assert report["second_simulator"]["status"] == "NOT_MEASURED"
    if requested:
        reason = ("Exec format error" if requested == "launch_error" else
                  "observer failed" if requested == "observation_error" else "not qualified")
        assert reason in detail and "NOT_MEASURED" in detail
        assert metrics["production_test_coverage_lower"] == 50.0
        assert metrics["production_test_coverage_upper"] == 100.0
        assert report["status"] == "PASS" and report["classes"]["detected"] == ["g.Z sa1"]
        assert "722.00 s -> 3281.00 s" in detail and "2559.00 s" in detail
    else:
        assert "not requested" in report["second_simulator"]["detail"]


@pytest.mark.parametrize("first_golden", [{"checks": 20}, {}, {"checks": None}])
def test_second_golden_must_cover_the_first_compare_population(tmp_path, monkeypatch, first_golden):
    primary, commands = _second_simulator_inputs(tmp_path, monkeypatch, golden_checks=1)
    primary["fault_free"] = first_golden
    primary["classes"] = {"detected": ["a sa0", "a sa1"], "possibly_detected": [],
                          "undetected": ["y sa0", "y sa1"]}
    before = json.dumps(primary)
    observed = grader.second_simulator(primary, [], tmp_path, jobs=2)
    assert observed["status"] == "NOT_MEASURED" and observed["qualified"] is False
    assert "golden compare count" in observed["detail"].lower()
    assert "counts" not in observed and len(commands) == 1
    assert json.dumps(primary) == before


def test_missing_second_golden_count_is_not_measured(tmp_path, monkeypatch):
    primary, commands = _second_simulator_inputs(tmp_path, monkeypatch, golden_checks=None)
    observed = grader.second_simulator(primary, [], tmp_path)
    assert observed["status"] == "NOT_MEASURED" and observed["qualified"] is False
    assert "counts" not in observed and len(commands) == 1
