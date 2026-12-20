"""Production test-set fault grading: fault universe, bench wrapping, structural classes, coverage bounds."""
import json
import re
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


ALIAS_LOGIC = {**LOGIC, "TIE_HI": {"outputs": {"Z"}, "constant_outputs": {"Z": 1}, "buffer_outputs": {},
                                   "unread_inputs": set()}}


def _alias_chip(body, ports="output y;"):
    return (f"module chip (clk, a, y, so);\n  input clk;\n  input a;\n  {ports}\n  output so;\n"
            f"  wire t0, h, k, n, n1, n2, n3;\n{body}\nendmodule\n")


def test_an_assign_carries_a_tie_to_an_output_port():
    netlist = _alias_chip("  TIE_LO tl (.ZN(t0));\n  FF f0 (.D(a), .CLK(clk), .Q(so));\n  assign y = t0;")
    classes = grader.structural_classes(netlist, "chip", ["tl.ZN sa1", "tl.ZN sa0", "y sa0", "y sa1"],
                                        ALIAS_LOGIC, ["f0"])
    assert classes["tl.ZN sa1"] is None              # the port sees it through the assign
    assert classes["tl.ZN sa0"] == "tied"
    assert classes["y sa0"] == "tied"                # the port carries the tie's constant
    assert classes["y sa1"] is None


def test_an_assign_inside_a_buffer_chain_reaches_a_scan_flop():
    netlist = _alias_chip("  BUF b1 (.I(a), .Z(n1));\n  assign n2 = n1;\n  BUF b2 (.I(n2), .Z(n3));\n"
                          "  FF f0 (.D(n3), .CLK(clk), .Q(so));\n  assign y = so;")
    faults = ["a sa0", "b1.I sa1", "b1.Z sa0", "b2.I sa0"]
    assert grader.structural_classes(netlist, "chip", faults, ALIAS_LOGIC, ["f0"]) == dict.fromkeys(faults)


def test_an_assign_from_a_constant_ties_its_net():
    netlist = _alias_chip("  assign k = 1'b1;\n  BUF b1 (.I(k), .Z(n1));\n  AND2 g0 (.A1(a), .A2(n1), .Z(y));\n"
                          "  FF f0 (.D(a), .CLK(clk), .Q(so));")
    classes = grader.structural_classes(netlist, "chip", ["b1.I sa1", "b1.Z sa1", "b1.Z sa0", "g0.A2 sa1"],
                                        ALIAS_LOGIC, ["f0"])
    assert classes == {"b1.I sa1": "tied", "b1.Z sa1": "tied", "b1.Z sa0": None, "g0.A2 sa1": "tied"}


@pytest.mark.parametrize("assigns", [
    "  assign y[1] = h;\n  assign y[0] = n;",
    "  assign {y[1], y[0]} = {h, n};",
    "  assign y = {h, n};",
    "  assign y[1:0] = {h, n};",
])
def test_bus_bit_select_and_concatenation_assigns_are_wires(assigns):
    netlist = _alias_chip("  TIE_HI th (.Z(h));\n  BUF b1 (.I(a), .Z(n));\n  FF f0 (.D(a), .CLK(clk), .Q(so));\n"
                          + assigns, ports="output [1:0] y;")
    faults = ["th.Z sa0", "th.Z sa1", "b1.Z sa0", "y[1] sa1", "y[1] sa0", "y[0] sa1"]
    assert grader.structural_classes(netlist, "chip", faults, ALIAS_LOGIC, ["f0"]) == {
        "th.Z sa0": None, "th.Z sa1": "tied", "b1.Z sa0": None,
        "y[1] sa1": "tied", "y[1] sa0": None, "y[0] sa1": None}


def _review_chip(ports, body):
    return (f"module chip (clk, a, y, so);\n  input clk;\n{ports}\n  output so;\n{body}\n"
            "  FF f0 (.D(clk), .CLK(clk), .Q(so));\nendmodule\n")


# Assign forms not resolved exactly bit for bit: nothing is tied through them, and every name they mention
# stays observable (where main differs, main called such a fault unobservable).
@pytest.mark.parametrize("netlist, expected", [
    pytest.param(_review_chip("  input signed [3:0] a;\n  output [3:0] y;", "  assign y = a;"),
                 {"y[3] sa0": None, "y[3] sa1": None, "y[0] sa0": None}, id="unknown width: signed"),
    pytest.param(_review_chip("  input [3:0] a;\n  output [3:0] y;\n  reg [3:0] r;",
                              "  BUF b0 (.I(a[3]), .Z(r[3]));\n  assign y = r;"),
                 {"y[3] sa0": None, "b0.Z sa0": None, "b0.Z sa1": None}, id="unknown width: reg"),
    pytest.param(_review_chip("  input [3:0] a;\n  output [3:0] y;\n  wire [3:0] p; wire [3:0] w;",
                              "  BUF b0 (.I(a[3]), .Z(w[3]));\n  assign y = w;"),
                 {"y[3] sa0": None, "y[3] sa1": None, "b0.Z sa0": None}, id="two declarations on one line"),
    pytest.param(_review_chip("  input [1:0] a;\n  output reg [1:0] y;",
                              "  TIE_HI th (.Z(h));\n  BUF b0 (.I(a[0]), .Z(n));\n  assign y = {h, n};"),
                 {"th.Z sa0": None, "th.Z sa1": "tied"}, id="unknown width: output reg target"),
    pytest.param("module chip (clk, a, y, so);\n  input clk;\n  input [1:0] a;\n  output [1:0] y;\n  output so;\n"
                 "  wire signed [1:0] w;\n  TIE_HI th (.Z(h));\n  BUF b0 (.I(a[0]), .Z(w[0]));\n"
                 "  BUF b1 (.I(a[1]), .Z(w[1]));\n  assign y[1:0] = {h, w};\n  FF f0 (.D(clk), .CLK(clk), .Q(so));\n"
                 "endmodule\n",
                 {"y[1] sa1": None, "y[1] sa0": None, "th.Z sa0": None, "b1.Z sa0": None, "b0.Z sa0": None},
                 id="unknown width inside a concatenation"),
    pytest.param(_review_chip("  input a;\n  output [7:0] y;", "  assign y = 4'sb1111;"),
                 {"y[7] sa0": None, "y[7] sa1": None}, id="signed constant"),
    pytest.param(_review_chip("  input a;\n  output [3:0] y;", "  assign y = 4'bx;"),
                 {"y[3] sa0": None, "y[3] sa1": None, "y[0] sa0": None}, id="x constant"),
    pytest.param(_review_chip("  input a;\n  output [3:0] y;", "  assign y = 'bz;"),
                 {"y[3] sa0": None, "y[0] sa0": None}, id="unsized z constant"),
    pytest.param(_review_chip("  input a;\n  output y;", "  BUF b0 (.I(a), .Z(y));\n  // assign y = 1'b0;"),
                 {"y sa0": None, "b0.Z sa0": None}, id="line comment"),
    pytest.param(_review_chip("  input a;\n  output y;",
                              "  BUF b0 (.I(a), .Z(n));\n  /* assign n = 1'b1; */\n  BUF b1 (.I(n), .Z(y));"),
                 {"b0.Z sa1": None, "b1.I sa1": None}, id="block comment"),
    pytest.param(_review_chip("  input a;\n  output y;",
                              "  BUF b0 (.I(a), .Z(n));\n  assign n = 1'b0;\n  BUF b1 (.I(n), .Z(y));"),
                 {"b0.Z sa0": None, "b1.I sa0": None}, id="second driver"),
    pytest.param(_review_chip("  input a;\n  output y;", "  assign a = 1'b0;\n  BUF b1 (.I(a), .Z(y));"),
                 {"a sa0": None, "b1.I sa0": None}, id="input port target"),
    pytest.param(_review_chip("  input [3:0] a;\n  output [3:0] y;\n  wire signed [3:0] n;",
                              "  BUF b0 (.I(a[2]), .Z(n[2]));\n  assign y = ~n[3:0];"),
                 {"b0.Z sa0": None}, id="unread part-select of an unknown width"),
])
def test_an_assign_not_resolved_exactly_is_not_followed(netlist, expected):
    assert grader.structural_classes(netlist, "chip", list(expected), ALIAS_LOGIC, ["f0"]) == expected


@pytest.mark.parametrize("decl, body, expected", [
    # an assign reads its net only where its target is seen: the tie keeps main's parametric verdict
    pytest.param("  wire t0, w;", "  TIE_LO tl (.ZN(t0));\n  PAD p0 (.A(a), .PDRV(t0), .PAD(y));\n  assign w = t0;",
                 {"tl.ZN sa1": "needs_pad_parametric_test", "tl.ZN sa0": "tied"}, id="alias to a dangling wire"),
    # a target that an unread assign also drives is not followed
    pytest.param("  wire h, n;", "  TIE_HI th (.Z(h));\n  BUF b0 (.I(a), .Z(n));\n  assign y = h;\n  assign y = n ^ a;",
                 {"y sa1": None, "b0.Z sa0": None}, id="target of an unread assign too"),
    # a cell the Liberty does not describe may drive any of its nets
    pytest.param("  wire n;", "  XX x0 (.A(a), .Z(y));\n  assign y = 1'b0;", {"y sa0": None},
                 id="cell without logic drives it"),
    # a followed alias that feeds an unread assign keeps its source observable
    pytest.param("  wire n, m;", "  BUF b0 (.I(a), .Z(n));\n  assign m = n;\n  assign y = ~m;",
                 {"b0.Z sa0": None, "b0.Z sa1": None}, id="alias into an unread assign"),
    # a comment mark inside an attribute string hides neither of two drivers
    pytest.param("  wire h, n;", "  TIE_HI th (.Z(h));\n  BUF b0 (.I(a), .Z(n));\n"
                 "  (* src = \"p/*q\" *) assign y = n;\n  /* note */\n  assign y = h;",
                 {"y sa1": None, "b0.Z sa0": None}, id="comment mark in an attribute"),
])
def test_an_assign_is_not_followed_past_another_reader_or_driver(decl, body, expected):
    logic = {**ALIAS_LOGIC, "XX": {},
             "PAD": {"outputs": {"PAD"}, "constant_outputs": {}, "buffer_outputs": {}, "unread_inputs": {"PDRV"}}}
    netlist = _review_chip(f"  input a;\n  output y;\n{decl}", body)
    assert grader.structural_classes(netlist, "chip", list(expected), logic, ["f0"]) == expected


@pytest.mark.parametrize("port, value", [
    pytest.param("inout", 0, id="inout port redeclared as a wire"),
    pytest.param("input", 1, id="input port redeclared as a wire"),
])
def test_an_assign_onto_an_input_or_inout_port_is_not_followed(port, value):
    # `@(*)` is an event control, not an attribute: it must not hide the port declaration that follows it
    netlist = (f"module chip (clk, a, y, so, io);\n  input clk;\n  input a;\n  output y;\n  output so;\n"
               f"  reg r;\n  always @(*) r = a;\n  {port} io;\n  (* keep *) wire k;\n  wire io;\n"
               f"  BUF b0 (.I(io), .Z(y));\n  assign io = 1'b{value};\n  FF f0 (.D(clk), .CLK(clk), .Q(so));\nendmodule\n")
    faults = [f"io sa{value}", f"b0.I sa{value}"]
    assert grader.structural_classes(netlist, "chip", faults, ALIAS_LOGIC, ["f0"]) == dict.fromkeys(faults)


def test_an_assign_the_grader_cannot_read_excludes_nothing():
    netlist = _alias_chip("  BUF b1 (.I(a), .Z(n1));\n  assign y = n1 ^ clk;\n  FF f0 (.D(a), .CLK(clk), .Q(so));")
    assert grader.structural_classes(netlist, "chip", ["b1.Z sa0", "b1.I sa1"], ALIAS_LOGIC, ["f0"]) == {
        "b1.Z sa0": None, "b1.I sa1": None}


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


@pytest.mark.parametrize("lower,upper,verdict", [(98.5, 99.0, "PASS"), (94.0, 94.9, "FAIL"), (97.0, 99.0, "NOT_MEASURED")])
def test_faults_not_graded_on_the_serial_program_count_undetected_low_and_detected_high(tmp_path, monkeypatch, lower,
                                                                                        upper, verdict):
    _production_target(tmp_path, 98.0)
    monkeypatch.setattr(flow_atpg, "_standalone_coverage_checks", lambda project, metric: [])
    checks = flow_atpg.declared_production_test_checks(tmp_path, metrics={
        "production_test_coverage_lower": lower, "production_test_coverage_upper": upper,
        "production_test_not_graded_on_serial_program": 7})
    assert len(checks) == 1
    if verdict == "PASS":        # the lower bound counts them undetected and still reaches the target
        assert checks[0]["metric"] == "production_test_coverage_lower" and checks[0]["limit"] == {"min": 98.0}
    elif verdict == "FAIL":      # the upper bound counts them detected and still misses it
        assert checks[0]["metric"] == "production_test_coverage_upper" and checks[0]["limit"] == {"min": 98.0}
    else:
        assert checks[0]["limit"] is None
        assert "7 stuck_at faults" in checks[0]["missing"] and "whole serial tester program" in checks[0]["missing"]
    assert ("missing" in checks[0]) == (verdict == "NOT_MEASURED")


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


@pytest.mark.parametrize("proof,outcome", [
    ({"status": "PASS", "redundant": {"g.Z sa1": "UNSAT"}, "refused": {}, "testable": 1}, "contradiction"),
    ({"status": "PASS", "redundant": {"u.A sa0": "UNSAT"}, "refused": {}, "testable": 1}, "excluded"),
    ({"status": "NOT_MEASURED", "detail": "no kissat or cadical on PATH", "redundant": {"u.A sa0": "x"}}, "kept"),
])
def test_scan_grading_excludes_only_proven_redundant_faults(tmp_path, monkeypatch, proof, outcome):
    """A proven-redundant fault leaves the lower-bound denominator; one the scan set detects makes the grading
    NOT_MEASURED (the proof contradicts a native detection); an unfinished proof excludes nothing."""
    import flow_native_verification
    import sdf_gate_sim
    import stuck_at_topup
    serial = tmp_path / "replay/run/stuck_at/serial/native_readback"
    serial.mkdir(parents=True)
    (serial / "native_stil_expanded.json").write_text(json.dumps(
        {"signals": [], "cycles": [], "scan_chains": [{"cells": ["f0"]}]}))
    (serial / "stil_roundtrip.json").write_text(json.dumps({"model": "stuck_at", "form": "serial_scan_protocol"}))
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    asked = []
    monkeypatch.setattr(flow_atpg, "_parallel_scan_controls", lambda project, state, config: None)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, netlist: ("lib",))
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, text, config: (Path(nl), []))
    monkeypatch.setattr(sdf_gate_sim, "verilog_model_closure", lambda declared, used: {"files": []})
    monkeypatch.setattr(sdf_gate_sim, "missing_empty_cell_stubs", lambda text, used, models: [])
    monkeypatch.setattr(grader, "liberty_logic", lambda paths: {})
    monkeypatch.setattr(grader, "grade", lambda *args, **kwargs: {
        "status": "PASS", "faults": 4, "detected": 2, "possibly_detected": 0, "fault_coverage_pct": 50.0,
        "classes": {"detected": ["g.Z sa1", "h.A sa0"], "possibly_detected": [], "undetected": ["u.A sa0", "t.ZN sa0"]}})
    monkeypatch.setattr(grader, "structural_classes", lambda text, top, faults, logic, chain: {
        "g.Z sa1": None, "h.A sa0": None, "u.A sa0": None, "t.ZN sa0": "tied"})
    monkeypatch.setattr(stuck_at_topup, "redundancy_proof",
                        lambda text, top, libs, faults, **kw: asked.append(sorted(faults)) or dict(proof))
    metrics, steps, detail = flow_atpg._production_test_grading(
        tmp_path, tmp_path / "replay", state={"nl": str(netlist)}, config={"DESIGN_NAME": "chip"})
    assert asked == [["g.Z sa1", "h.A sa0", "u.A sa0"]]          # detected ones too: they are the control
    report = json.loads((tmp_path / "replay/run/stuck_at/serial/production_test_grade/production_test_grade.json").read_text())
    assert report["redundancy_proof"]["candidates"] == 3
    if outcome == "contradiction":
        assert steps[0]["status"] == "NOT_MEASURED" and metrics == {"production_test_contradictions": 1}
        assert report["contradictions"] == ["g.Z sa1"]
        return
    assert metrics["production_test_undetectable_in_design"] == (2 if outcome == "excluded" else 1)
    assert metrics["production_test_coverage_lower"] == pytest.approx(100.0 * 2 / (2 if outcome == "excluded" else 3))
    assert metrics["production_test_proven_redundant"] == (1 if outcome == "excluded" else 0)
    assert report["structural_classes"]["u.A sa0"] == ("redundant" if outcome == "excluded" else None)
    assert ("proven redundant" if outcome == "excluded" else "Redundancy proof not used") in detail


@pytest.mark.parametrize("controls", ["documented", "undeclared"])
def test_final_replay_grading_takes_the_parallel_scan_load_where_known(tmp_path, monkeypatch, controls):
    import flow_native_verification
    import sdf_gate_sim
    for model in ("stuck_at", "transition"):
        serial = tmp_path / f"replay/run/{model}/serial/native_readback"
        serial.mkdir(parents=True)
        (serial / "native_stil_expanded.json").write_text(json.dumps({"signals": [], "cycles": [], "scan_chains": []}))
        (serial / "stil_roundtrip.json").write_text(json.dumps({"model": model, "form": "serial_scan_protocol"}))
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    scan = {"controls": {"scan_in": "si"}, "shift_value": 1}

    def controls_for(project, state, config):
        if controls == "undeclared":
            raise flow_atpg._CaptureLevelUndeclared("NOT_MEASURED: no capture level")
        return scan
    seen = []

    def grade(*args, **kwargs):
        seen.append((kwargs["model"], kwargs.get("parallel_scan")))
        mode = ({"mode": "parallel_scan_load", "why": "applies"} if kwargs.get("parallel_scan")
                else {"mode": "serial", "why": "the serial program grades every fault"})
        return {"status": "PASS", "faults": 2, "detected": 1, "possibly_detected": 0, "fault_coverage_pct": 50.0,
                "gross_delay_ps": 36000, "not_modeled_sites": [], "fault_simulation": mode,
                "classes": {"detected": ["g.Z sa1" if kwargs["model"] == "stuck_at" else "g.Z str"],
                            "possibly_detected": [], "undetected": ["g.Z sa0" if kwargs["model"] == "stuck_at"
                                                                    else "g.Z stf"], "not_modeled": []}}
    monkeypatch.setattr(flow_atpg, "_parallel_scan_controls", controls_for)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, netlist: ("lib",))
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, text, config: (Path(nl), []))
    monkeypatch.setattr(sdf_gate_sim, "verilog_model_closure", lambda declared, used: {"files": []})
    monkeypatch.setattr(sdf_gate_sim, "missing_empty_cell_stubs", lambda text, used, models: [])
    monkeypatch.setattr(grader, "liberty_logic", lambda paths: {})
    monkeypatch.setattr(grader, "grade", grade)
    regraded = []

    def regrade(report, netlist, top, models, expanded, directory, scan, **options):
        regraded.append((report["classes"]["detected"][0][-3:], scan, options["model"]))
        report["classes"]["detected"].append(report["classes"]["undetected"].pop())
        report.update(detected=2, undetected=0, not_graded_on_serial_program=0,
                      serial_prefix_regrade={"faults": 1, "detected": 1, "cycles": 9, "status": "PASS"})
        return report
    monkeypatch.setattr(grader, "serial_prefix_regrade", regrade)
    monkeypatch.setattr(grader, "structural_classes", lambda text, top, faults, logic, chain: {
        fault: None for fault in faults})
    metrics, steps, detail = flow_atpg._production_test_grading(
        tmp_path, tmp_path / "replay", state={"nl": str(netlist)}, config={"DESIGN_NAME": "chip"})
    expected = scan if controls == "documented" else None
    assert seen == [("stuck_at", expected), ("transition", expected)]
    mode = "parallel_scan_load" if controls == "documented" else "serial"
    assert metrics["production_test_fault_simulation"] == mode
    assert metrics["production_test_transition_fault_simulation"] == mode
    assert [step["status"] for step in steps] == ["PASS", "PASS"]
    # only a parallel grade is re-graded on the serial prefix, for both models
    assert regraded == ([("sa1", scan, "stuck_at"), ("str", scan, "transition")] if controls == "documented" else [])
    assert ("re-graded on the opening part of the serial program" in detail) is (controls == "documented")
    if controls == "documented":
        assert metrics["production_test_serial_prefix_detected"] == 1
        assert metrics["production_test_not_graded_on_serial_program"] == 0
        assert metrics["production_test_transition_not_graded_on_serial_program"] == 0


@pytest.mark.parametrize("model", ["stuck_at", "transition"])
def test_production_shard_merge_runs_the_same_serial_prefix(tmp_path, monkeypatch, model):
    import flow_native_verification

    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    expanded = tmp_path / "expanded.json"
    scan = {"controls": {"clock": "clk", "scan_enable": "se"}, "shift_value": 1}
    shard_outputs = [tmp_path / "returned.json"]
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *_: ())
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, *_: (nl, ()))
    monkeypatch.setattr(grader, "liberty_logic", lambda *_: {})

    def native_grade():
        return {"status": "PASS", "fault_simulation": {"mode": "parallel_scan_load"},
                "gross_delay_ps": 15000, "not_graded_on_serial_program": None,
                "classes": {"detected": ["y sa0"], "possibly_detected": [], "undetected": []}}

    monkeypatch.setattr(grader, "grade", lambda *args, **options: native_grade())

    def merge(work, paths):
        assert paths == shard_outputs
        return native_grade()

    monkeypatch.setattr(grader, "merge_fault_shards", merge)

    def regrade(report, nl, top, models, program, directory, parallel_scan, **options):
        assert nl == netlist and top == "chip" and program == expanded and parallel_scan == scan
        assert options["model"] == model and options["delay_ps"] == 15000
        report["not_graded_on_serial_program"] = 1
        return report

    monkeypatch.setattr(grader, "serial_prefix_regrade", regrade)
    monkeypatch.setattr(flow_atpg, "_transition_coverage", lambda report, *_args, **_kw: (report, [], ""))
    monkeypatch.setattr(grader, "structural_classes", lambda *_: {"y sa0": "tied"})

    reports = []
    for name, outputs in (("local", None), ("external", shard_outputs)):
        work = tmp_path / name
        report, _, _ = flow_atpg._grade_production_set(
            expanded, work, state={"nl": netlist}, config={"DESIGN_NAME": "chip"},
            model=model, chain=["s0"], parallel_scan=scan, serial_prefix=True, fault_shards=outputs)
        if model == "stuck_at":
            report = json.loads((work / "production_test_grade.json").read_text())
        reports.append(report["not_graded_on_serial_program"])
    assert reports == [1, 1]


COMPILE_MODELS ="""`timescale 1ns/1ps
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
            return Done(0, "FAULT_GRADE -1 0 0 0 1 2 0\n" + finish)
        return Done(-11, "")
    finish = f"{tmp_path}/w/production_fault_grade_tb.v:1: $finish called at 0 (1ps)\n"
    monkeypatch.setattr(grader.subprocess, "run", fake_run)
    monkeypatch.setattr(grader, "bench", lambda *args, **kwargs: ("$finish;\n", {"rows": 1, "times_ps": [0], "pin_names": [],
                                                                       "preload_cycles": 0, "readback_strobes": 0}))
    (tmp_path / "chip.v").write_text("module chip (a);\n  input a;\nendmodule\n")
    (tmp_path / "p.json").write_text(json.dumps({"signals": [], "cycles": []}))
    (tmp_path / "w").mkdir()
    for table in ("events.hex", "events.waits"):
        (tmp_path / "w" / table).write_text("0\n0\n")
    report = grader.grade(tmp_path / "chip.v", "chip", [], tmp_path / "p.json", tmp_path / "w", jobs=1)
    assert report["status"] == "NOT_MEASURED" and "exit -11 on faults 0-1" in report["detail"]
    assert calls.count(0) == 2 and len(report["vvp_crashes"]) == 2
    assert "classes" not in report and "fault_coverage_pct" not in report
    assert report["ungraded_faults"] == 2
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
            return Done(0, "FAULT_GRADE -1 0 0 0 1 2 0\n" + finish)
        attempts.append(first)
        if len(attempts) == 1:
            return Done(-11, "")
        return Done(0, "FAULT_GRADE 0 1 1 0 1 2 1\nFAULT_GRADE 1 0 0 0 2 2 0\n" + finish)
    finish = f"{tmp_path}/w/production_fault_grade_tb.v:1: $finish called at 0 (1ps)\n"
    monkeypatch.setattr(grader.subprocess, "run", fake_run)
    monkeypatch.setattr(grader, "bench", lambda *args, **kwargs: ("$finish;\n", {"rows": 1, "times_ps": [0, 1], "pin_names": [],
                                                                       "preload_cycles": 0, "readback_strobes": 0}))
    (tmp_path / "chip.v").write_text("module chip (a);\n  input a;\nendmodule\n")
    (tmp_path / "p.json").write_text(json.dumps({"signals": [], "cycles": []}))
    (tmp_path / "w").mkdir()
    for table in ("events.hex", "events.waits"):
        (tmp_path / "w" / table).write_text("0\n0\n")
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


@pytest.mark.parametrize("wrong", [False, True])
def test_native_grade_reuses_declared_input_pad_bridge(tmp_path, wrong):
    import shutil
    import subprocess

    if not all(shutil.which(tool) for tool in ("openstil-write", "openstil-read", "iverilog", "vvp")):
        pytest.skip("requires native STIL and Icarus tools")
    rtl = tmp_path / "core.v"
    rtl.write_text("module core(input [1:0] a, output y); assign y = a[0] & ~a[1]; endmodule\n")
    wrapper = "module chip (pad, y);\ninout [1:0] pad;\noutput y;\ncore u (.a(pad), .y(y));\nendmodule\n"
    prep = tmp_path / "work/flow/chip"
    prep.mkdir(parents=True)
    (prep / "wrapper.v").write_text(wrapper)
    (prep / "config.json").write_text(json.dumps({"DESIGN_NAME": "chip", "VERILOG_FILES": ["core.v"]}))
    (prep / "preparation.json").write_text(json.dumps({
        "port_map": {"a": "pad", "y": "y"},
        "ports": [{"name": "a", "direction": "input", "width": 2},
                  {"name": "y", "direction": "output", "width": 1}]}))
    netlist = tmp_path / "routed.v"
    netlist.write_text(wrapper)
    data, stil, expanded = (tmp_path / f"input.{ext}" for ext in ("data", "stil", "json"))
    data.write_text('2ns\n1ns\nI\t"pad[1]"\nI\t"pad[0]"\nO\t"y"\n\n00L\n01'
                    + ('L' if wrong else 'H') + '\n11L\n')
    for tool, source, target in (("openstil-write", data, stil), ("openstil-read", stil, expanded)):
        subprocess.run([tool, "--input", str(source), "--output", str(target)], check=True, capture_output=True)

    off = grader.grade(netlist, "chip", [rtl], expanded, tmp_path / "off")
    assert off["compile_exit"] != 0 and "not a valid l-value" in (tmp_path / "off/compile.log").read_text()
    on = grader.grade(netlist, "chip", [rtl], expanded, tmp_path / "on", project=tmp_path, jobs=2)
    assert on["compile_exit"] == 0 and on["faults"] == off["faults"] == 10
    assert on["fault_free"]["checks"] == 3 and on["fault_free"]["mismatches"] == int(wrong)
    for filename in ("events.hex", "events.waits"):
        assert (tmp_path / "on" / filename).read_bytes() == (tmp_path / "off" / filename).read_bytes()
    if wrong:
        assert on["status"] == "FAIL" and "classes" not in on
    else:
        assert on["status"] == "PASS" and on["ungraded_faults"] == 0
        assert sum(map(len, on["classes"].values())) == on["faults"]
        assert {"pad[0] sa0", "pad[0] sa1", "pad[1] sa1"} <= set(on["classes"]["detected"])

    # Only the declared tester-input binding can authorize a force on an inout.
    (prep / "preparation.json").write_text(json.dumps({
        "port_map": {"a": "pad", "y": "y"},
        "ports": [{"name": "a", "direction": "inout", "width": 2}]}))
    with pytest.raises(ValueError, match="without a declared DUT input binding"):
        grader.grade(netlist, "chip", [rtl], expanded, tmp_path / "unbound", project=tmp_path)


def _pad_control(tmp_path, expression, rows, compare_offset, *, pullup_bit=None, late=False):
    import shutil
    import subprocess

    if not all(shutil.which(tool) for tool in ("openstil-write", "openstil-read", "iverilog", "vvp")):
        pytest.skip("requires native STIL and Icarus tools")
    rtl = tmp_path / "core.v"
    rtl.write_text(f"module core(input [1:0] a, output y); assign y = {expression}; endmodule\n")
    wrapper = ("module chip (pad, y);\n{direction} [1:0] pad;\noutput y;\n"
               + (f"pullup (pad[{pullup_bit}]);\n" if pullup_bit is not None else "") + "core u (.a(pad), .y(y));\nendmodule\n")
    prep = tmp_path / "work/flow/chip"
    prep.mkdir(parents=True)
    (prep / "wrapper.v").write_text(wrapper.format(direction="inout"))
    (prep / "config.json").write_text(json.dumps({"DESIGN_NAME": "chip", "VERILOG_FILES": ["core.v"]}))
    (prep / "preparation.json").write_text(json.dumps({
        "port_map": {"a": "pad", "y": "y"},
        "ports": [{"name": "a", "direction": "input", "width": 2},
                  {"name": "y", "direction": "output", "width": 1}]}))
    for direction in ("inout", "input"):
        (tmp_path / f"{direction}.v").write_text(wrapper.format(direction=direction))
    data, stil, expanded = (tmp_path / f"input.{ext}" for ext in ("data", "stil", "json"))
    sibling = 'O\t"pad[1]"\n' if pullup_bit == 1 else ''
    data.write_text(f'2ns\n{compare_offset}\nI\t"pad[0]"\n{sibling}O\t"y"\n\n' + '\n'.join(rows) + '\n')
    subprocess.run(["openstil-write", "--input", str(data), "--output", str(stil)], check=True, capture_output=True)
    if late:
        # Reproduce the reviewer's native waveform table: low drive at
        # 1.5 ns, after the 1 ns golden sample from the pull-up.
        source = stil.read_text()
        assert source.count("'0ns' D;") == 1
        stil.write_text(source.replace("'0ns' D;", "'1.5ns' D;"))
    subprocess.run(["openstil-read", "--input", str(stil), "--output", str(expanded)], check=True, capture_output=True)
    return rtl, expanded


@pytest.mark.parametrize("sibling, expected", [("H", "PASS"), ("L", "FAIL")])
def test_native_partial_pad_bus_resolves_undriven_sibling(tmp_path, sibling, expected):
    rtl, expanded = _pad_control(tmp_path, "a[0] | a[1]", [f"0{sibling}H"], "1ns", pullup_bit=1)
    report = grader.grade(tmp_path / "inout.v", "chip", [rtl], expanded, tmp_path / "grade", project=tmp_path)
    assert report["status"] == expected
    assert report["fault_free"] == {"exit": 0, "checks": 2, "mismatches": int(expected == "FAIL")}
    if expected == "PASS":
        assert report["ungraded_faults"] == 0
    else:
        mismatch, = report["fault_free_mismatches"]
        assert (mismatch["pin"], mismatch["actual"], mismatch["expected"]) == ("pad[1]", "1", "0")
        assert "classes" not in report


def test_native_same_slot_compare_keeps_existing_edge_order(tmp_path):
    # Compare at the exact tick of the 0->1 drive, after its statement in the
    # walk. The combinational output has not yet settled in the active region.
    # The next strobe sees the new value. The first output is masked at t=0.
    rtl, expanded = _pad_control(tmp_path, "a[0]", ["0X", "1L", "1H"], "0ns")
    reports = {}
    for direction, project in (("input", None), ("inout", tmp_path)):
        work = tmp_path / direction
        reports[direction] = grader.grade(tmp_path / f"{direction}.v", "chip", [rtl], expanded, work, project=project)
        assert reports[direction]["status"] == "PASS"
        assert reports[direction]["fault_free"] == {"exit": 0, "checks": 2, "mismatches": 0}
    for filename in ("events.hex", "events.waits"):
        assert (tmp_path / "inout" / filename).read_bytes() == (tmp_path / "input" / filename).read_bytes()


@pytest.mark.parametrize("late", [True, False], ids=["late-drive", "time-zero-drive"])
def test_native_grade_restarts_tester_before_each_scored_replay(tmp_path, late):
    rtl, expanded = _pad_control(tmp_path, "a[0]", ["0H" if late else "0L"], "1ns", pullup_bit=0, late=late)
    pins = json.loads(expanded.read_text())["cycles"][0]["pins"]
    assert pins[0]["events"] == [{"event": "D", "time": "'1.5ns'" if late else "'0ns'"}]
    assert pins[1]["events"] == [{"event": "H" if late else "L", "time": "'1ns'"}]
    report = grader.grade(tmp_path / "inout.v", "chip", [rtl], expanded, tmp_path / "grade", project=tmp_path)
    assert report["status"] == "PASS"
    assert report["fault_free"] == {"exit": 0, "checks": 1, "mismatches": 0}
    assert report["ungraded_faults"] == 0 and report["faults"] == 10
    assert {"pad[1] sa0", "pad[1] sa1"} <= set(report["classes"]["undetected"])
    assert (report["detected"], report["possibly_detected"], report["undetected"]) == (4, 0, 6)


def test_native_fresh_pad_grade_does_not_create_a_reset_edge(tmp_path):
    import shutil
    import subprocess

    if not all(shutil.which(tool) for tool in ("openstil-write", "openstil-read", "iverilog", "vvp")):
        pytest.skip("requires native STIL and Icarus tools")
    rtl = tmp_path / "core.v"
    rtl.write_text("module core(input [1:0] a, input clk, output y); reg q=1'b1; "
                   "always @(posedge clk) q <= 1'b0; assign y = q & a[0]; endmodule\n")
    wrapper = ("module chip (pad, clk, y);\ninout [1:0] pad;\ninput clk;\noutput y;\n"
               "core u (.a(pad), .clk(clk), .y(y));\nendmodule\n")
    prep = tmp_path / "work/flow/chip"
    prep.mkdir(parents=True)
    (prep / "wrapper.v").write_text(wrapper)
    (prep / "config.json").write_text(json.dumps({"DESIGN_NAME": "chip", "VERILOG_FILES": ["core.v"]}))
    (prep / "preparation.json").write_text(json.dumps({
        "port_map": {"a": "pad", "clk": "clk", "y": "y"},
        "ports": [{"name": "a", "direction": "input", "width": 2},
                  {"name": "clk", "direction": "input", "width": 1},
                  {"name": "y", "direction": "output", "width": 1}]}))
    netlist = tmp_path / "routed.v"
    netlist.write_text(wrapper)
    data, stil, expanded = (tmp_path / f"input.{ext}" for ext in ("data", "stil", "json"))
    data.write_text('2ns\n1ns\nI\t"pad[0]"\nI\t"clk"\nO\t"y"\n\n10H\n')
    for tool, source, target in (("openstil-write", data, stil), ("openstil-read", stil, expanded)):
        subprocess.run([tool, "--input", str(source), "--output", str(target)], check=True, capture_output=True)
    report = grader.grade(netlist, "chip", [rtl], expanded, tmp_path / "grade", project=tmp_path)
    assert report["status"] == "PASS" and report["fresh_replay"]
    assert report["fault_free"] == {"exit": 0, "checks": 1, "mismatches": 0}
    assert report["ungraded_faults"] == 0 and report["faults"] == 14
    assert {"pad[1] sa0", "pad[1] sa1"} <= set(report["classes"]["undetected"])
    # Each fault was run in a new simulator; no multi-fault span or restore.
    assert len(list((tmp_path / "grade").glob("vvp_*.log"))) == 15


@pytest.mark.parametrize("bridged", [False, True], ids=["batched", "independent"])
@pytest.mark.parametrize("mutation", ["flag-2", "truncated", "missing-finish", "duplicate", "nonzero", "dut-error",
                                      "short-table", "inconsistent", "inconsistent-00"])
def test_native_grade_refuses_invalid_or_incomplete_fault_output(tmp_path, monkeypatch, bridged, mutation):
    import re
    import subprocess

    late = mutation == "short-table" and bridged
    rtl, expanded = _pad_control(tmp_path, "a[0]", ["0H"] if late else ["1H", "1H"] if mutation == "short-table" else ["1H"], "1ns",
                                 pullup_bit=0 if late else None, late=late)
    if mutation == "dut-error":
        rtl.write_text("`timescale 1ns/1ps\nmodule core(input [1:0] a, output y); assign y = a[0];\n"
                       'always @(a[0]) if (a[0] === 1\'b0) $error("fault arm");\nendmodule\n')
    direction = "inout" if bridged else "input"
    run = subprocess.run
    hit = []

    def mutated(argv, **kw):
        if mutation == "short-table" and str(argv[0]) == "vvp" and (
                "+FIRST=2" if bridged else "+FIRST=0") in argv:
            # Remove the last native drive row after the valid golden walk.
            # Leave the simulator output untouched, including its warning.
            table = tmp_path / "grade/events.hex"
            saved = table.read_bytes()
            try:
                table.write_bytes(b"".join(saved.splitlines(keepends=True)[:-1]))
                result = run(argv, **kw)
                assert "$readmemh" in result.stdout + result.stderr
                assert "Not enough words" in result.stdout + result.stderr
                hit.append(result.returncode)
                return result
            finally:
                table.write_bytes(saved)
        result = run(argv, **kw)
        if str(argv[0]) != "vvp" or "+FIRST=-1" in argv:
            return result
        if mutation == "dut-error":
            if "ERROR:" in result.stdout + result.stderr:
                hit.append(result.returncode)
            return result
        if mutation == "short-table":
            return result
        # Change one real fault-only transcript, never the golden arm.
        match = re.search(r"^FAULT_GRADE 2 .*\n", result.stdout, re.M)
        if not match:
            return result
        hit.append(result.returncode)
        if mutation == "flag-2":
            result.stdout = result.stdout[:match.start()] + "FAULT_GRADE 2 2 2 0 0 1 0\n" + result.stdout[match.end():]
        elif mutation in ("inconsistent", "inconsistent-00"):
            misses = "00" if mutation == "inconsistent-00" else "0"
            result.stdout = result.stdout[:match.start()] + f"FAULT_GRADE 2 1 1 0 2 1 {misses}\n" + result.stdout[match.end():]
        elif mutation == "truncated":
            result.stdout = result.stdout[:match.end() - 1]
        elif mutation == "missing-finish":
            result.stdout = result.stdout.split("\n" + str(tmp_path / "grade/production_fault_grade_tb.v"))[0] + "\n"
        elif mutation == "duplicate":
            result.stdout = result.stdout[:match.end()] + match[0] + result.stdout[match.end():]
        else:
            result.returncode = 1
        return result

    monkeypatch.setattr(grader.subprocess, "run", mutated)
    report = grader.grade(tmp_path / f"{direction}.v", "chip", [rtl], expanded, tmp_path / "grade",
                          project=tmp_path if bridged else None)
    assert hit and 0 in hit
    checks = 2 if mutation == "short-table" and not bridged else 1
    assert report["fault_free"] == {"exit": 0, "checks": checks, "mismatches": 0}
    assert report["status"] == "NOT_MEASURED" and report["ungraded_faults"] > 0
    assert not ({"classes", "detected", "undetected", "fault_coverage_pct"} & report.keys())


def test_transition_netlist_puts_a_selectable_delay_on_every_reader_of_a_site():
    _ports, sites = grader.fault_sites(NETLIST, "chip")
    text, unmodeled = grader.transition_netlist(NETLIST, "chip", LOGIC, sites, 36000)
    number = {site: index for index, site in enumerate(sites)}
    assert "integer __tf_fault = -1;" in text and text.startswith("`timescale 1ps/1ps")
    # A branch is delayed for its own pin and for the stem that drives it (driving pin, input port).
    branch = re.search(r"assign #\(\(([^)]*)\) \? 36000 : 0, \(([^)]*)\) \? 36000 : 0\) (__pin_\d+) = ai;\n",
                       text.split(".A1(")[0] + text[text.index("assign"):])
    rise = {int(n) for n in re.findall(r"== (\d+)", branch[1])}
    assert {2 * number["g0.A1"], 2 * number["pa.Y"]} <= rise or {2 * number["f0.D"], 2 * number["pa.Y"]} <= rise
    # The tester sees an output port's delay: its driver feeds the port through one delayed assignment.
    assert re.search(r"\.Z\(__drv_\d+\)", text) and re.search(r"assign #\([^;]*\) y = __drv_\d+;", text)
    assert "g0.Z" not in unmodeled and "y" not in unmodeled and "a" not in unmodeled and "g0.A1" not in unmodeled


def test_transition_range_keeps_shared_stems_and_both_base_delays():
    _, sites = grader.fault_sites(NETLIST, "chip")
    args = NETLIST, "chip", LOGIC, sites, 36000, {"g0.A1": (7, 11)}
    full, missing = grader.transition_netlist(*args)
    shared = next(line for line in full.splitlines() if "? 36007 : 7" in line)
    for site in ("pa.Y", "g0.A1"):
        for edge in (0, 1):
            fault = 2 * sites.index(site) + edge
            consumed = set()
            text, other = grader.transition_netlist(*args, consumed, fault_range=range(fault, fault + 1))
            assert shared in text and "assign #(0, 0)" in text
            assert missing == other and consumed == {"g0.A1"}
    outside = 2 * sites.index("bt.Z")
    text, _ = grader.transition_netlist(*args, fault_range=range(outside, outside + 1))
    assert shared not in text and "assign #(7, 11)" in text


def test_a_site_read_outside_the_delay_elements_is_unmodeled():
    netlist = NETLIST.replace("  FILL fill0 ();", "  MYSTERY m0 (.A(ai));\n  assign extra = t1;")
    _ports, sites = grader.fault_sites(netlist, "chip")
    _text, unmodeled = grader.transition_netlist(netlist, "chip", LOGIC, sites, 1000)
    assert "pa.Y" in unmodeled and "bt.Z" in unmodeled      # read by an unknown cell / an assignment
    assert "g0.A1" not in unmodeled and "m0.A" in unmodeled


SEQ_MODELS = """`timescale 1ns/1ps
module BUF(input I, output Z); assign Z = I; endmodule
module DFF(input D, input CLK, output reg Q); always @(posedge CLK) Q <= D; endmodule
"""

SEQ_NETLIST = """module chip (clk, d, q);
  input clk;
  input d;
  output q;
  wire n, qi;
  BUF b0 (.I(d), .Z(n));
  DFF f0 (.D(n), .CLK(clk), .Q(qi));
  BUF b1 (.I(qi), .Z(q));
endmodule
"""

SEQ_LOGIC = {"BUF": {"outputs": {"Z"}}, "DFF": {"outputs": {"Q"}}}


def _seq_cycle(d, q):
    return {"period": "'10ns'", "pins": [_pin("clk", "P", ("U", "'5ns'"), ("D", "'7ns'")),
                                         _pin("d", d, ("U" if d == "1" else "D", "'1ns'")), _pin("q", q, (q, "'9ns'"))]}


def test_transition_faults_grade_in_icarus_by_their_launch_and_capture(tmp_path):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(SEQ_MODELS)
    (tmp_path / "chip.v").write_text(SEQ_NETLIST)
    native = {"signals": [{"name": '"clk"', "role": "In"}, {"name": '"d"', "role": "In"}, {"name": '"q"', "role": "Out"}],
              "cycles": [_seq_cycle("0", "L"), _seq_cycle("0", "L"), _seq_cycle("1", "H"), _seq_cycle("1", "H")]}
    (tmp_path / "patterns.json").write_text(json.dumps(native))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "patterns.json",
                          tmp_path / "work", jobs=2, logic=SEQ_LOGIC, model="transition")
    assert report["compile_exit"] == 0, (tmp_path / "work/compile.log").read_text()
    logs = {path.name: path.read_text()[-2000:] for path in (tmp_path / "work").glob("vvp_*.log")}
    assert report["status"] == "PASS" and report["fault_free"]["mismatches"] == 0, (report, logs)
    assert report["gross_delay_ps"] == 15000 and report["not_modeled_sites"] == []
    detected = set(report["classes"]["detected"])
    # From time zero (no scan state to load), the only data transition is d rising before the third
    # capture: every slow-to-rise on its path fails it; nothing falls, so no slow-to-fall is detected.
    assert report["fresh_replay"] is True
    assert {"d str", "b0.I str", "b0.Z str", "f0.D str"} <= detected
    assert not {"d stf", "b0.I stf", "f0.D stf"} & detected


def _transition_project(tmp_path, monkeypatch, classes, stuck):
    import flow_native_verification
    import sdf_gate_sim
    serial = tmp_path / "replay/run/transition/serial/native_readback"
    serial.mkdir(parents=True)
    (serial / "native_stil_expanded.json").write_text(json.dumps({"signals": [], "cycles": [], "scan_chains": []}))
    (serial / "stil_roundtrip.json").write_text(json.dumps({"model": "transition", "form": "serial_scan_protocol"}))
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, netlist: ("lib",))
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, text, config: (Path(nl), []))
    monkeypatch.setattr(sdf_gate_sim, "verilog_model_closure", lambda declared, used: {"files": []})
    monkeypatch.setattr(sdf_gate_sim, "missing_empty_cell_stubs", lambda text, used, models: [])
    monkeypatch.setattr(grader, "liberty_logic", lambda paths: {})
    total = sum(map(len, classes.values()))
    monkeypatch.setattr(grader, "grade", lambda *args, **kwargs: {
        "status": "PASS", "faults": total, "detected": len(classes["detected"]),
        "possibly_detected": len(classes["possibly_detected"]), "fault_coverage_pct": 0.0, "gross_delay_ps": 36000,
        "not_modeled_sites": sorted({f.rsplit(" ", 1)[0] for f in classes["not_modeled"]}), "classes": classes,
        "model": kwargs.get("model")})
    monkeypatch.setattr(grader, "structural_classes", lambda text, top, faults, logic, chain: {
        fault: stuck.get(fault) for fault in faults})
    return flow_atpg._production_test_grading(tmp_path, tmp_path / "replay", state={"nl": str(netlist)},
                                              config={"DESIGN_NAME": "chip"})


def test_transition_bounds_take_untestable_sites_out_and_keep_unmodeled_ones_in(tmp_path, monkeypatch):
    classes = {"detected": ["g.A str", "g.A stf", "h.Z str"], "possibly_detected": [],
               "undetected": ["h.Z stf", "t.ZN str", "t.ZN stf", "u.I str"], "not_modeled": ["m.A str", "m.A stf"]}
    metrics, steps, detail = _transition_project(tmp_path, monkeypatch, classes,
                                                 {"t.ZN sa0": "tied", "u.I sa1": "unobservable",
                                                  "u.I sa0": "unobservable"})
    assert steps[0]["name"] == "Icarus.ProductionTestFaultGrade (transition)" and steps[0]["status"] == "PASS"
    assert metrics["production_test_transition_undetectable_in_design"] == 3     # t.ZN both, u.I str
    assert metrics["production_test_transition_not_classified"] == 3            # h.Z stf, m.A str/stf
    assert metrics["production_test_transition_coverage_lower"] == pytest.approx(100 * 3 / 6)
    assert metrics["production_test_transition_coverage_upper"] == pytest.approx(100 * 3 / 3)
    assert metrics["production_test_transition_not_modeled"] == 2 and "gross delay 36.0 ns" in detail


def test_a_detected_untestable_transition_fault_is_not_measured(tmp_path, monkeypatch):
    classes = {"detected": ["t.ZN str"], "possibly_detected": [], "undetected": [], "not_modeled": []}
    metrics, steps, _ = _transition_project(tmp_path, monkeypatch, classes, {"t.ZN sa1": "tied"})
    assert steps[0]["status"] == "NOT_MEASURED" and metrics == {"production_test_transition_contradictions": 1}


def test_a_transition_target_is_judged_on_the_transition_bounds(tmp_path, monkeypatch):
    path = tmp_path / "phase1/generated_docs/L24_SIGNOFF.json"
    path.parent.mkdir(parents=True)
    targets = {model: {"declaration": "EXPLICIT_NONE"} for model in ("stuck_at", "path_delay", "small_delay")}
    targets["transition"] = {"declaration": "STATED", "value": 80}
    path.write_text(json.dumps({"fields": {"fault_coverage_targets": targets}}))
    monkeypatch.setattr(flow_atpg, "_standalone_coverage_checks", lambda project, metric: [])
    checks = flow_atpg.declared_production_test_checks(tmp_path, metrics={
        "production_test_transition_coverage_lower": 85.0, "production_test_transition_coverage_upper": 90.0})
    assert [(c["metric"], c["limit"]) for c in checks] == [("production_test_transition_coverage_lower", {"min": 80})]
    failed = flow_atpg.declared_production_test_checks(tmp_path, metrics={
        "production_test_transition_grading_failed": 1})
    assert failed[0]["limit"] is None and "did not complete" in failed[0]["missing"]


SDF_MODELS = """`timescale 1ns/1ps
module BUF(input I, output Z); buf (Z, I); specify (I => Z) = (0.01, 0.01); endspecify endmodule
module DFF(input D, input CLK, output reg Q); always @(posedge CLK) Q <= D; endmodule
"""

SDF_TEXT = """(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip") (DIVIDER .) (TIMESCALE 1ns)
 (CELL (CELLTYPE "chip") (INSTANCE) (DELAY (ABSOLUTE
   (INTERCONNECT clk f0.CLK (0.000::0.000)) (INTERCONNECT d b0.I (0.000::0.000))
   (INTERCONNECT b0.Z f0.D (0.000::0.000)) (INTERCONNECT f0.Q b1.I (0.000::0.000)))))
 (CELL (CELLTYPE "BUF") (INSTANCE b0) (DELAY (ABSOLUTE (IOPATH I Z (2.0::2.0) (2.0::2.0)))))
)
"""


@pytest.mark.parametrize("defect_ps,detected", [(3000, True), (1000, False)])
def test_small_delay_faults_are_graded_against_the_sdf_slack(tmp_path, defect_ps, detected):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(SDF_MODELS)
    (tmp_path / "chip.v").write_text(SEQ_NETLIST)
    (tmp_path / "chip.sdf").write_text(SDF_TEXT)
    native = {"signals": [{"name": '"clk"', "role": "In"}, {"name": '"d"', "role": "In"}, {"name": '"q"', "role": "Out"}],
              "cycles": [_seq_cycle("0", "L"), _seq_cycle("0", "L"), _seq_cycle("1", "H"), _seq_cycle("1", "H")]}
    (tmp_path / "patterns.json").write_text(json.dumps(native))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "patterns.json",
                          tmp_path / "work", jobs=2, logic=SEQ_LOGIC, model="transition", delay_ps=defect_ps,
                          sdf={"path": tmp_path / "chip.sdf", "mtm": "TYPICAL"})
    golden = (tmp_path / "work/vvp_-1_-1.log").read_text()
    if not (report["status"] == "PASS" and report["sdf_delays_applied"] > 0):
        pytest.fail(report.get("detail", "") + "\n" + "\n".join(l for l in golden.splitlines() if "SDF" in l)[:4000],
                    pytrace=False)
    assert report["sdf_errors"] == 0
    # d rises at 21 ns, b0 adds 2 ns of SDF delay, the capture edge is at 25 ns: 2 ns of slack.
    assert report["small_delay_ps"] == defect_ps
    assert ("b0.I str" in report["classes"]["detected"]) is detected


def test_row_35_passes_on_native_small_delay_coverage_and_keeps_the_estimate(tmp_path, monkeypatch):
    import sdd_atpg_run as producer
    source = tmp_path / "reports/phase2/dft/path_delay_coverage.json"
    source.parent.mkdir(parents=True)
    source.write_text("{}")
    monkeypatch.setattr(producer, "run_sdd_atpg", lambda project, args, extra: (0, {
        "verdict": "PASS", "sdd_slack_weighted_coverage_pct": 11.6, "margin_ns": 2.4}))
    seen = {}

    def native(project, directory, *, state, config, margin_ns):
        seen["margin_ns"] = margin_ns
        return ({"sdd_native_coverage_lower": 12.5, "sdd_graded_fault_coverage": 12.5},
                [{"name": "Icarus.SmallDelayFaultGrade", "ran": True, "exit_code": 0, "status": "PASS"}], "graded.")
    monkeypatch.setattr(flow_atpg, "_native_small_delay", native)
    directory = tmp_path / "sdd"
    directory.mkdir()
    result = flow_atpg.small_delay(tmp_path, directory, config={"CLOCK_PORT": "clk", "DESIGN_NAME": "unit"},
                                   state={"nl": "x"})
    assert seen["margin_ns"] == 2.4 and result["metrics"]["sdd_graded_fault_coverage"] == 12.5
    assert result["metrics"]["sdd_slack_weighted_coverage_pct"] == 11.6
    assert [step["status"] for step in result["native_steps"]] == ["PASS", "PASS"] and result["exit_code"] == 0


def test_row_35_without_a_native_coverage_number_stays_not_measured(tmp_path, monkeypatch):
    import sdd_atpg_run as producer
    source = tmp_path / "reports/phase2/dft/path_delay_coverage.json"
    source.parent.mkdir(parents=True)
    source.write_text("{}")
    monkeypatch.setattr(producer, "run_sdd_atpg", lambda project, args, extra: (0, {
        "verdict": "PASS", "sdd_slack_weighted_coverage_pct": 11.6, "margin_ns": 2.4}))
    monkeypatch.setattr(flow_atpg, "_native_small_delay", lambda *a, **k: (
        {}, [{"name": "Icarus.SmallDelayFaultGrade", "ran": True, "exit_code": 0, "status": "PASS"}], "x"))
    directory = tmp_path / "sdd"
    directory.mkdir()
    result = flow_atpg.small_delay(tmp_path, directory, config={"CLOCK_PORT": "clk", "DESIGN_NAME": "unit"})
    assert "sdd_graded_fault_coverage" not in result["metrics"]
    assert result["native_steps"][-1]["status"] == "NOT_MEASURED"


def test_native_small_delay_needs_the_default_corner_sdf(tmp_path):
    metrics, steps, detail = flow_atpg._native_small_delay(
        tmp_path, tmp_path, state={"nl": str(tmp_path / "x.v"), "sdf": {"max_ss": str(tmp_path / "a.sdf")}},
        config={"DEFAULT_CORNER": "nom_tt_025C_5v00"}, margin_ns=2.4)
    assert metrics == {} and steps[0]["status"] == "NOT_MEASURED" and "nom_tt_025C_5v00" in detail


SDF_CLOCK_WIRE = SDF_TEXT.replace("clk f0.CLK (0.000::0.000)", "clk f0.CLK (1.500::1.500)")


def _sdf_grade(tmp_path, sdf_text, defect_ps):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(SDF_MODELS)
    (tmp_path / "chip.v").write_text(SEQ_NETLIST)
    (tmp_path / "chip.sdf").write_text(sdf_text)
    native = {"signals": [{"name": '"clk"', "role": "In"}, {"name": '"d"', "role": "In"}, {"name": '"q"', "role": "Out"}],
              "cycles": [_seq_cycle("0", "L"), _seq_cycle("0", "L"), _seq_cycle("1", "H"), _seq_cycle("1", "H")]}
    (tmp_path / "patterns.json").write_text(json.dumps(native))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "patterns.json",
                          tmp_path / "work", jobs=2, logic=SEQ_LOGIC, model="transition", delay_ps=defect_ps,
                          sdf={"path": tmp_path / "chip.sdf", "mtm": "TYPICAL"})
    golden = (tmp_path / "work/vvp_-1_-1.log").read_text()
    return report, "\n".join(line for line in golden.splitlines() if "SDF" in line)[:4000]


def test_interconnect_delays_reach_the_rewired_clock_and_data_pins(tmp_path):
    # The clock wire delays the capture to 26.5 ns; d's edge reaches f0.D at 21 + 2 + 3 (defect) = 26 ns.
    # Were the INTERCONNECT on the rerouted clock pin dropped, capture stays at 25 ns and the defect is detected.
    report, golden = _sdf_grade(tmp_path, SDF_CLOCK_WIRE, 3000)
    if not (report["status"] == "PASS" and report["sdf_errors"] == 0):
        pytest.fail(report.get("detail", "") + "\n" + golden, pytrace=False)
    assert report["sdf_delays_applied"] >= 3, golden
    assert "b0.I str" not in report["classes"]["detected"]


def test_a_refused_sdf_record_fails_the_small_delay_grading(tmp_path):
    report, golden = _sdf_grade(tmp_path, SDF_TEXT.replace("(INTERCONNECT d b0.I", "(INTERCONNECT d nowhere.I"), 3000)
    assert report["status"] == "FAIL" and report["sdf_errors"] >= 1, (report.get("detail"), golden)
    assert "classes" not in report and report["sdf_error_lines"]


def test_interconnect_delays_are_read_per_load_pin_at_the_selected_corner():
    sdf = SDF_CLOCK_WIRE + '(INTERCONNECT a u\\\\[3\\\\].A (1.0:2.0:3.0) (4.0:5.0:6.0))\n(INTERCONNECT a v.B (1.0::2.0))'
    delays = grader.interconnect_delays(sdf, "TYPICAL")
    assert delays["f0.CLK"] == (1500, 1500) and delays["f0.D"] == (0, 0)
    assert delays["u[3].A"] == (2000, 5000)
    assert "v.B" not in delays            # no typical value and min != max: left to the simulator
    _ports, sites = grader.fault_sites(SEQ_NETLIST, "chip")
    consumed = set()
    text, _ = grader.transition_netlist(SEQ_NETLIST, "chip", SEQ_LOGIC, sites, 3000, delays, consumed)
    assert {"f0.CLK", "f0.D"} <= consumed and "u[3].A" not in consumed
    assert re.search(r"assign #\(\([^)]*\) \? 4500 : 1500, \([^)]*\) \? 4500 : 1500\) __pin_\d+ = clk;", text)


def test_cell_iopath_delays_reach_the_grading_bench(tmp_path):
    # A 6 ns buffer puts d's rise (21 ns) after the 25 ns capture: the fault-free replay itself must miss it.
    report, golden = _sdf_grade(tmp_path, SDF_TEXT.replace("(2.0::2.0) (2.0::2.0)", "(6.0::6.0) (6.0::6.0)"), 1000)
    if report["status"] != "FAIL" or "fault-free replay does not match" not in report.get("detail", ""):
        pytest.fail(f"{report.get('status')}: {report.get('detail')}\n{golden}", pytrace=False)


#: OpenSTA's own header: VOLTAGE/PROCESS/TEMPERATURE as (min::max), PROCESS a quoted string.
OPENSTA_HEADER = ('(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip") (DATE "x") (VENDOR "Parallax") '
                  '(PROGRAM "STA") (VERSION "2.6.0") (DIVIDER .) (VOLTAGE 5.000::5.000) '
                  '(PROCESS "1.000::1.000") (TEMPERATURE 25.000::25.000) (TIMESCALE 1ns)\n')


def test_an_opensta_header_does_not_stop_the_grading(tmp_path):
    sdf = SDF_TEXT.replace(SDF_TEXT.split("\n", 1)[0] + "\n", OPENSTA_HEADER, 1)
    assert '(PROCESS "1.000::1.000")' in grader.fill_sdf_triples(sdf, "TYPICAL")
    report, golden = _sdf_grade(tmp_path, sdf.replace("(2.0::2.0) (2.0::2.0)", "(6.0::6.0) (6.0::6.0)"), 1000)
    if report["status"] != "FAIL" or "fault-free replay does not match" not in report.get("detail", ""):
        pytest.fail(f"{report.get('status')}: {report.get('detail')}\n{golden}", pytrace=False)


def test_the_grader_uses_the_shared_sdf_filler():
    import sdf_gate_sim
    assert grader.fill_sdf_triples is sdf_gate_sim.fill_sdf_triples


def test_an_empty_typical_slot_takes_the_agreeing_corner_values():
    assert grader.fill_sdf_triples("(IOPATH I Z (6.0::6.0) ())", "TYPICAL") == "(IOPATH I Z (6.0:6.0:6.0) ())"
    with pytest.raises(ValueError):
        grader.fill_sdf_triples("(IOPATH I Z (1.0::2.0))", "TYPICAL")


@pytest.mark.parametrize("header,expected", [("(TIMESCALE 1ps)", (2, 5)), ("(TIMESCALE 100ps)", (200, 500)),
                                             ("(TIMESCALE 10 ns)", (20000, 50000)), ("", (2000, 5000))])
def test_interconnect_delays_follow_the_sdf_timescale(header, expected):
    sdf = f'(DELAYFILE (SDFVERSION "3.0") {header} (CELL (CELLTYPE "chip") (INSTANCE) (DELAY (ABSOLUTE ' \
          '(INTERCONNECT a u.A (2.0::2.0) (5.0::5.0))))))'
    assert grader.interconnect_delays(sdf, "TYPICAL")["u.A"] == expected


def test_an_unreadable_sdf_timescale_is_refused(tmp_path):
    with pytest.raises(ValueError, match="TIMESCALE"):
        grader.interconnect_delays('(DELAYFILE (TIMESCALE 3 furlongs))', "TYPICAL")


# ── per-fault warm-up: skipped only when the scan load sets every state element ──

SCAN_NETLIST = """module chip (clk, clk2, se, si, a, so, y);
  input clk;
  input clk2;
  input se;
  input si;
  input a;
  output so;
  output y;
  SDFF s0 (.D(a), .SI(si), .SE(se), .CLK(clk), .Q(so));
  DFF n0 (.D(a), .CLK(clk2), .Q(y));
  PHYS fill0 ();
endmodule
"""
SCAN_MODELS = """`timescale 1ns/1ps
module SDFF (input D, input SI, input SE, input CLK, output reg Q); always @(posedge CLK) Q <= SE ? SI : D; endmodule
module DFF (input D, input CLK, output reg Q); always @(posedge CLK) Q <= D; endmodule
module PHYS (); endmodule
"""
SCAN_LOGIC = {"SDFF": {"outputs": {"Q"}, "sequential": True}, "DFF": {"outputs": {"Q"}, "sequential": True}}


def _scan_program(chain_cells, last_y="L"):
    def cycle(drives, strobes, clocks=()):
        pins = [_pin(name, value, ("U" if value == "1" else "D", "'0ns'")) for name, value in drives.items()]
        pins += [_pin(name, "P", ("U", "'5ns'"), ("D", "'8ns'")) for name in clocks]
        pins += [_pin(name, "0") for name in ("clk", "clk2") if name not in clocks]
        pins += [_pin(name, level, (level, "'2ns'")) if level in "HL" else _pin(name, "X") for name, level in strobes.items()]
        return {"period": "'10ns'", "pins": pins}
    signals = [{"name": f'"{n}"', "role": "In"} for n in ("clk", "clk2", "se", "si", "a")]
    signals += [{"name": f'"{n}"', "role": "Out"} for n in ("so", "y")]
    cycles = [cycle({"se": "1", "si": "1", "a": "0"}, {"so": "X", "y": "X"}, ("clk",)),          # shift 1 into s0
              cycle({"se": "0", "si": "0", "a": "1"}, {"so": "H", "y": "X"}, ("clk", "clk2")),  # capture
              cycle({"se": "0", "si": "0", "a": "0"}, {"so": "H", "y": "H"}),
              cycle({"se": "0", "si": "0", "a": "0"}, {"so": "H", "y": "H"}, ("clk2",)),
              cycle({"se": "0", "si": "0", "a": "0"}, {"so": "H", "y": last_y})]
    return {"signals": signals, "cycles": cycles,
            "scan_chains": [{"name": '"c0"', "scan_in": '"si"', "scan_out": '"so"', "clocks": ['"clk"'],
                             "length": len(chain_cells), "cells": [f'"{cell}"' for cell in chain_cells]}]}


def test_scan_load_sets_all_state_only_when_every_state_element_is_a_scan_cell():
    native = _scan_program(["s0"])
    ok, why = grader.scan_load_sets_all_state(SCAN_NETLIST, "chip", SCAN_LOGIC, native, [SCAN_MODELS])
    assert not ok and "n0 (DFF) holds state outside the scan chains" in why
    assert grader.scan_load_sets_all_state(SCAN_NETLIST, "chip", SCAN_LOGIC, _scan_program(["s0", "n0"]),
                                           [SCAN_MODELS])[0]
    # a cell without Liberty facts passes only with a model that has no statement
    assert not grader.scan_load_sets_all_state(SCAN_NETLIST, "chip", SCAN_LOGIC, _scan_program(["s0", "n0"]), [])[0]
    behaving = SCAN_MODELS.replace("module PHYS (); endmodule", "module PHYS (output Z); wire Z = 1'b1; endmodule")
    assert not grader.scan_load_sets_all_state(SCAN_NETLIST, "chip", SCAN_LOGIC, _scan_program(["s0", "n0"]),
                                               [behaving])[0]
    # a latch (a clock-gate latch too) is sequential in the Liberty: off the chains, it keeps the warm-up
    latch = {**SCAN_LOGIC, "DFF": {"outputs": {"Q"}, "sequential": True, "latch": True}}
    assert not grader.scan_load_sets_all_state(SCAN_NETLIST, "chip", latch, native, [SCAN_MODELS])[0]
    assert not grader.scan_load_sets_all_state(SCAN_NETLIST, "chip", SCAN_LOGIC, {**native, "scan_chains": []},
                                               [SCAN_MODELS])[0]


def _grade_scan(tmp_path, chain_cells, name):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(SCAN_MODELS)
    (tmp_path / "chip.v").write_text(SCAN_NETLIST)
    (tmp_path / f"{name}.json").write_text(json.dumps(_scan_program(chain_cells)))
    # one fault per simulator: each scored replay starts from the state its own preparation gives
    return grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / f"{name}.json",
                        tmp_path / name, jobs=64, logic=SCAN_LOGIC)


def test_a_non_scan_flop_keeps_the_warm_up_and_skipping_it_would_change_the_verdict(tmp_path, monkeypatch):
    kept = _grade_scan(tmp_path, ["s0"], "kept")
    assert kept["status"] == "PASS" and kept["per_fault_warm_up"]["run"] is True
    assert "walk(0, " in (tmp_path / "kept/production_fault_grade_tb.v").read_text()
    # n0 never clocks: it holds what the program left (0), so y=L against H is a certain detection
    assert "n0.CLK sa0" in kept["classes"]["detected"]
    # forced past the structural check, the scored replay starts from an unknown n0: only a possible detection
    monkeypatch.setattr(grader, "scan_load_sets_all_state", lambda *a, **k: (True, "forced"))
    skipped = _grade_scan(tmp_path, ["s0"], "skipped")
    assert skipped["per_fault_warm_up"]["run"] is False
    assert "n0.CLK sa0" not in skipped["classes"]["detected"]


def test_without_warm_up_the_scan_load_starts_from_the_program_end_inputs(tmp_path):
    native = _scan_program(["s0", "n0"])
    ports = [{"name": n, "direction": "input", "left": None, "right": None} for n in ("clk", "clk2", "se", "si", "a")]
    ports += [{"name": n, "direction": "output", "left": None, "right": None} for n in ("so", "y")]
    warm, facts = grader.bench(native, "chip", ports, ["a"], tmp_path / "warm.hex")
    cold, _ = grader.bench(native, "chip", ports, ["a"], tmp_path / "cold.hex", warm_up=False)
    assert "quiet = 1; walk(0, %d, 0); walk(" % facts["rows"] in warm
    prelude = next(line for line in cold.split("\n") if line.startswith("if (fault >= 0) begin quiet = 1;"))
    assert "walk(0, " not in prelude
    # every driven input at its last value in the program: clocks low, se=0, si=0, a=0
    for statement in ("clk=1'b0;", "clk2=1'b0;", "se=1'b0;", "si=1'b0;", "a=1'b0;"):
        assert statement in prelude, prelude


def test_scan_only_design_grades_the_same_with_and_without_warm_up(tmp_path, monkeypatch):
    netlist = SCAN_NETLIST.replace("DFF n0 (.D(a), .CLK(clk2), .Q(y));", "SDFF n0 (.D(a), .SI(so), .SE(se), .CLK(clk), .Q(y));")
    (tmp_path / "chip2.v").write_text(netlist)
    reports = {}
    for name, forced in (("auto", None), ("warm", True)):
        if forced:
            monkeypatch.setattr(grader, "scan_load_sets_all_state", lambda *a, **k: (False, "forced warm-up"))
        import shutil
        if not shutil.which("iverilog"):
            pytest.skip("Icarus is in the EDA image, not on this host")
        (tmp_path / "cells.v").write_text(SCAN_MODELS)
        (tmp_path / f"{name}.json").write_text(json.dumps(_scan_program(["s0", "n0"], last_y="H")))
        reports[name] = grader.grade(tmp_path / "chip2.v", "chip", [tmp_path / "cells.v"], tmp_path / f"{name}.json",
                                     tmp_path / name, jobs=3, logic=SCAN_LOGIC)
    assert reports["auto"]["per_fault_warm_up"]["run"] is False and reports["warm"]["per_fault_warm_up"]["run"] is True
    assert reports["auto"]["status"] == reports["warm"]["status"] == "PASS"
    assert reports["auto"]["classes"] == reports["warm"]["classes"]


# ── parallel scan load: faults graded with the scan state set directly ──

PAR_NETLIST = """module chip (clk, se, si, a, so, y);
  input clk;
  input se;
  input si;
  input a;
  output so;
  output y;
  SDFF s0 (.D(a), .SI(si), .SE(se), .CLK(clk), .Q(q0));
  AND2 g0 (.A1(q0), .A2(a), .Z(d1));
  SDFF s1 (.D(d1), .SI(q0), .SE(se), .CLK(clk), .Q(so));
  BUF b0 (.I(so), .Z(y));
endmodule
"""
PAR_MODELS = """`timescale 1ns/1ps
module SDFF (input D, input SI, input SE, input CLK, output reg Q); always @(posedge CLK) Q <= SE ? SI : D; endmodule
module AND2 (input A1, input A2, output Z); assign Z = A1 & A2; endmodule
module BUF (input I, output Z); assign Z = I; endmodule
module DFF (input D, input CLK, output reg Q); always @(posedge CLK) Q <= D; endmodule
"""
PAR_LOGIC = {"SDFF": {"outputs": {"Q"}, "sequential": True},
             "AND2": {"outputs": {"Z"}, "constant_outputs": {}, "buffer_outputs": {}},
             "BUF": {"outputs": {"Z"}, "constant_outputs": {}, "buffer_outputs": {"Z": "I"}}}
PAR_CONTROLS = {"clock": "clk", "scan_enable": "se", "scan_in": "si", "scan_out": "so"}


def _par_program(cells=("s0", "s1")):
    def cycle(se, si, a, pulse, so="X", y="X"):
        pins = [_pin("se", se, ("U" if se == "1" else "D", "'0ns'")), _pin("si", si, ("U" if si == "1" else "D", "'0ns'")),
                _pin("a", a, ("U" if a == "1" else "D", "'0ns'"))]
        pins.append(_pin("clk", "P", ("U", "'5ns'"), ("D", "'8ns'")) if pulse else _pin("clk", "0"))
        pins += [_pin(name, level, (level, "'2ns'")) if level in "HL" else _pin(name, "X") for name, level in (("so", so), ("y", y))]
        return {"period": "'10ns'", "pins": pins}
    signals = [{"name": f'"{n}"', "role": "In"} for n in ("clk", "se", "si", "a")]
    signals += [{"name": f'"{n}"', "role": "Out"} for n in ("so", "y")]
    cycles = [cycle("1", "1", "0", True), cycle("1", "0", "0", True),            # load s1=1, s0=0
              cycle("0", "0", "1", False, so="H", y="H"),
              cycle("0", "0", "1", True, so="H", y="H"),                         # capture: s0=1, s1=0
              cycle("1", "0", "0", True, so="L"), cycle("1", "1", "0", True, so="H"),  # unload; load s0=1, s1=0
              cycle("0", "0", "1", False, so="L", y="L"),
              cycle("0", "0", "0", True, so="L", y="L"),                         # capture: s0=0, s1=0
              cycle("1", "0", "0", True, so="L"), cycle("1", "0", "0", True, so="L")]
    return {"signals": signals, "cycles": cycles,
            "scan_chains": [{"name": '"c0"', "scan_in": '"si"', "scan_out": '"so"', "clocks": ['"clk"'],
                             "length": len(cells), "cells": [f'"{cell}"' for cell in cells]}]}


def _edge_first(program, data_at="'2ns'", fall_at="'6ns'", strobe_at="'9ns'", data_pins=("se", "si", "a")):
    """The same program with the tester timing of a real scan program: the clock rises at the start of the
    cycle and the tester drives the next edge's inputs a little later, before the clock fall. Cycle k pulses
    when cycle k-1 did, drives cycle k's inputs, and strobes what the edge at its start left."""
    cycles = program["cycles"]
    out = []
    for index in range(len(cycles) + 1):
        data = cycles[min(index, len(cycles) - 1)]
        pulse = index and any(pin["name"] == '"clk"' and pin["wfc"] == "P" for pin in cycles[index - 1]["pins"])
        pins = []
        for pin in data["pins"]:
            name = json.loads(pin["name"])
            if name == "clk":
                pins.append(_pin("clk", "P", ("U", "'0ns'"), ("D", fall_at)) if pulse else _pin("clk", "0"))
            elif name in data_pins:
                pins.append(_pin(name, pin["wfc"], (pin["wfc"] if pin["wfc"] in "DU" else
                                                    ("U" if pin["wfc"] == "1" else "D"), data_at)))
            else:
                strobed = index < len(cycles) and pin["wfc"] in "HL"
                pins.append(_pin(name, pin["wfc"], (pin["wfc"], strobe_at)) if strobed else _pin(name, "X"))
        out.append({"period": "'10ns'", "pins": pins})
    return {**program, "cycles": out}


def _plan_of(native, tmp_path):
    ports = [{"name": n, "direction": "input", "left": None, "right": None} for n in ("clk", "se", "si", "a")]
    ports += [{"name": n, "direction": "output", "left": None, "right": None} for n in ("so", "y")]
    _, facts = grader.bench(native, "chip", ports, ["a"], tmp_path / "events.hex")
    nets = grader.scan_chain_nets(PAR_NETLIST, "chip", PAR_LOGIC, "si", "so", ["s0", "s1"])
    return grader.parallel_scan_plan(native, PAR_CONTROLS, 1, nets, facts["times_ps"], facts["rows"]), facts["times_ps"]


def test_parallel_plan_releases_the_forced_state_at_the_testers_clock_fall(tmp_path):
    """The scan state is forced across the load edge and released once the tester's clock has fallen, not at
    the next replay row: with the tester driving its next inputs between the rise and the fall (4.8 ns after a
    rise, fall at 12 ns on the real programs), the next row is that data change, which reaches the cells
    before the clock does on a slow corner (interval 0.207 ns against a 0.89 ns setup)."""
    plan, times = _plan_of(_edge_first(_par_program()), tmp_path)
    assert plan["patterns"]
    for pattern in plan["patterns"]:
        rd, rf, re_ = pattern["rows"]
        assert times[rf - 2] % 10000 == 2000                # the tester's data change, which was the old release
        assert times[rf - 1] % 10000 == 6000                # the clock fall: the last row run with the state forced
        assert rd < rf - 1 < rf < re_
    # the tester timing the existing programs have (data before the rise, fall right after it) is unchanged
    old, old_times = _plan_of(_par_program(), tmp_path)
    for pattern in old["patterns"]:
        assert old_times[pattern["rows"][1] - 1] % 10000 == 8000


def test_parallel_plan_keeps_the_testers_own_data_timing_in_the_capture_window(tmp_path):
    """Only the release moves. The rows of a pattern's launch/capture window keep the tester's spacing, so a
    data change the tester puts inside a capture edge's setup window is replayed where the tester has it."""
    for data_at in ("'2ns'", "'9.8ns'"):
        plan, times = _plan_of(_edge_first(_par_program(), data_at=data_at, strobe_at="'9.9ns'"), tmp_path)
        for pattern in plan["patterns"]:
            _, rf, re_ = pattern["rows"]
            window = times[rf:re_ + 1]
            assert any(time % 10000 == round(float(data_at.strip("'ns")) * 1000) for time in window[:-1]), (data_at, window)
            assert window[-1] % 10000 == 0                   # the next shift edge ends the window


# A slow clock path: the cells see the tester's clock 5 ns after the tester drives it (a clock tree behind a pad on
# a slow corner); every tester input is 5 ns late too (its pad). A data change within 4 ns before a cell's clock
# edge is a setup violation, printed the way the simulator prints one.
SLOW_NETLIST = (PAR_NETLIST
                .replace("SDFF s0 (.D(a), .SI(si), .SE(se),",
                         "PADIN pa (.PAD(a), .Y(a_core));\n  PADIN ps (.PAD(si), .Y(si_core));\n"
                         "  PADIN pe (.PAD(se), .Y(se_core));\n  SDFFX s0 (.D(a_core), .SI(si_core), .SE(se_core),")
                .replace("AND2 g0 (.A1(q0), .A2(a)", "AND2 g0 (.A1(q0), .A2(a_core)")
                .replace("SDFF s1 (.D(d1), .SI(q0), .SE(se),", "SDFFX s1 (.D(d1), .SI(q0), .SE(se_core),"))
SLOW_MODELS = PAR_MODELS + """module PADIN (input PAD, output Y); assign #5 Y = PAD; endmodule
module SDFFX (input D, input SI, input SE, input CLK, output reg Q);
  wire #5 clock = CLK; realtime changed = -100.0; always @(D or SI or SE) changed = $realtime;
  always @(posedge clock) begin
    if ($realtime - changed < 4.0) $display("Timing violation: $setup at %0t, scope=%m", $realtime);
    Q <= SE ? SI : D;
  end
endmodule
"""
SLOW_LOGIC = {**PAR_LOGIC, "SDFFX": {"outputs": {"Q"}, "sequential": True},
              "PADIN": {"outputs": {"Y"}, "reads": {"Y": {"PAD"}}}}


def _slow_control(tmp_path, data_at):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(SLOW_MODELS)
    (tmp_path / "chip.v").write_text(SLOW_NETLIST)
    (tmp_path / "program.json").write_text(json.dumps(_edge_first(_par_program(), data_at=data_at)))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "program.json", tmp_path / "w",
                          jobs=1, logic=SLOW_LOGIC, parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1},
                          parallel_control_only=True)
    return report, report["parallel_control"]


def test_parallel_control_does_not_release_the_forced_state_before_the_clock_reaches_the_cells(tmp_path):
    report, control = _slow_control(tmp_path, "'2ns'")
    why = (report["detail"], report["fault_simulation"].get("why"))
    assert control["timing_violation_lines"] == [], (len(control["timing_violation_lines"]),
                                                    control["timing_violation_lines"][:2])
    assert report["status"] == "PASS" and control["mode"] == "parallel_scan_load", why


def test_parallel_control_still_reports_a_setup_violation_the_tester_timing_causes(tmp_path):
    # The tester itself drives the capture edge's inputs 3 ns before the cell's clock edge (7 ns + the 5 ns pad,
    # the edge reaches the cells at 15 ns): a violation of the tester's own timing, in the capture window.
    report, control = _slow_control(tmp_path, "'7ns'")
    why = (report["detail"], report["fault_simulation"].get("why"))
    assert control["mode"] == "parallel_scan_load", why
    assert control["timing_violation_lines"] and all("$setup" in line for line in control["timing_violation_lines"])


def test_scan_chain_nets_trace_the_buffer_path_and_refuse_anything_else():
    assert grader.scan_chain_nets(PAR_NETLIST, "chip", PAR_LOGIC, "si", "so", ["s0", "s1"]) == [("si", "q0"), ("q0", "so")]
    inverted = PAR_NETLIST.replace("SDFF s1 (.D(d1), .SI(q0)", "INV i0 (.I(q0), .ZN(qn));\n  SDFF s1 (.D(d1), .SI(qn)")
    with pytest.raises(ValueError, match="s0 leaves the chain on 0 outputs"):
        grader.scan_chain_nets(inverted, "chip", {**PAR_LOGIC, "INV": {"outputs": {"ZN"}}}, "si", "so", ["s0", "s1"])
    # an input pad's receiver (output depending on the pad alone) is part of the path
    padded = PAR_NETLIST.replace(".SI(si)", ".SI(si_core)").replace("endmodule", "  PADIN p0 (.PAD(si), .Y(si_core));\nendmodule")
    assert grader.scan_chain_nets(padded, "chip", {**PAR_LOGIC, "PADIN": {"outputs": {"Y"}, "reads": {"Y": {"PAD"}}}},
                                  "si", "so", ["s0", "s1"])[0] == ("si_core", "q0")


def test_transition_fault_classes_respect_branches_and_mixed_fanout():
    netlist = (PAR_NETLIST.replace("input a;", "input a;\n  input test_reset;")
              .replace("  SDFF s0", "  BUF clock_buf (.I(clk), .Z(clock_net));\n  SDFF s0")
              .replace(".CLK(clk)", ".CLK(clock_net)")
              .replace(".SI(si)", ".SI(sib)")
              .replace("endmodule", """  BUF scan_buf (.I(si), .Z(sib));
  BUF reset_buf (.I(test_reset), .Z(rst));
  DFFR reset_sink (.D(clock_net), .CLK(se), .RN(rst), .Q(unused));
endmodule"""))
    logic = {
        **PAR_LOGIC,
        "SDFF": {**PAR_LOGIC["SDFF"], "clock_inputs": {"CLK"}},
        "DFFR": {"outputs": {"Q"}, "sequential": True, "clock_inputs": {"CLK"},
                 "asynchronous_inputs": {"RN"}},
    }
    classes = grader.transition_fault_classes(netlist, "chip", logic, _par_program()["scan_chains"],
                                             control_ports=("se", "test_reset"))
    assert list(classes) == grader.fault_sites(netlist, "chip")[1]
    assert all(row["reason"] for row in classes.values())
    assert {site: classes[site]["class"] for site in (
        "clk", "clock_buf.Z", "reset_sink.D", "se", "s0.SE", "reset_buf.Z",
        "reset_sink.RN", "scan_buf.I", "s1.SI", "s0.Q", "s1.Q", "g0.A1", "y",
    )} == {
        "clk": "clock", "clock_buf.Z": "clock", "reset_sink.D": "data",
        "se": "clock", "s0.SE": "control", "reset_buf.Z": "control",
        "reset_sink.RN": "control", "scan_buf.I": "scan_path", "s1.SI": "scan_path",
        "s0.Q": "data", "s1.Q": "data", "g0.A1": "data", "y": "data",
    }


def test_parallel_plan_reads_load_window_and_unload_from_the_serial_program():
    import serial_scan_stil
    native = _par_program()
    ports = [{"name": n, "direction": "input", "left": None, "right": None} for n in ("clk", "se", "si", "a")]
    ports += [{"name": n, "direction": "output", "left": None, "right": None} for n in ("so", "y")]
    import tempfile
    source, facts = grader.bench(native, "chip", ports, ["a"], Path(tempfile.mkdtemp()) / "events.hex")
    nets = grader.scan_chain_nets(PAR_NETLIST, "chip", PAR_LOGIC, "si", "so", ["s0", "s1"])
    plan = grader.parallel_scan_plan(native, PAR_CONTROLS, 1, nets, facts["times_ps"], facts["rows"])
    assert [p["load"] for p in plan["patterns"]] == [[False, True], [True, False]]
    # the cell next to scan-out is compared by its first unload strobe in the window; s0 directly
    assert [p["expect"] for p in plan["patterns"]] == [[True, None], [False, None]]
    times = facts["times_ps"]
    for pattern in plan["patterns"]:
        rd, rf, re_ = pattern["rows"]
        assert rd < rf < re_ and times[re_] % 10000 == 5000      # the window ends at the next shift edge


def test_parallel_walk_reads_one_word_per_event_without_shadowing_a_pin(tmp_path):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    # Use the proposed local name for a real output strobed at both levels.
    (tmp_path / "cells.v").write_text(PAR_MODELS)
    (tmp_path / "chip.v").write_text(re.sub(r"\by\b", "p_event", PAR_NETLIST))
    (tmp_path / "program.json").write_text(re.sub(r"\by\b", "p_event", json.dumps(_par_program())))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "program.json",
                          tmp_path / "w", logic=PAR_LOGIC, parallel_control_only=True,
                          parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1})
    assert report["status"] == "PASS" and report["parallel_control"]["checks"] == 12
    bench = (tmp_path / "w/parallel_fault_grade_tb.v").read_text()
    assert bench.count("events[row - p_offset]") == 1


def test_serial_control_merge_checks_second_warmup_and_following_unload():
    ranges = [(0, 0, 0, 30, 34), (10, 20, 30, 60, 60)]
    warmup_strobe = (25, "SERIAL_OVERLAP 25 1 1 1")
    unload_strobe = (33, "SERIAL_OVERLAP 33 1 0 0")
    parts = [
        (("-1", "0", "0", "0", "34", "5", "0"), [warmup_strobe, unload_strobe]),
        (("-1", "0", "0", "0", "60", "8", "0"),
         [(11, "SERIAL_OVERLAP 11 1 1 x"), warmup_strobe, unload_strobe]),
    ]
    assert grader._merge_serial_controls(parts, ranges) == (("-1", "0", "0", "0", "60", "13", "0"), "")
    report, strobes = parts[1]
    for index in (1, 2):
        bad = strobes.copy()
        row, line = bad[index]
        bad[index] = (row, line[:-1] + "x")
        record, reason = grader._merge_serial_controls([parts[0], (report, bad)], ranges)
        assert record is None and reason == "chunk 1 differs in the second warm-up or its unload"
    record, reason = grader._merge_serial_controls(parts, [ranges[0], (10, 20, 31, 60, 60)])
    assert record is None and reason == "owned serial row ranges are not contiguous"


def _par_long_program(loads, wrong_strobe=None, shift_outputs=True):
    """A serial program of PAR_NETLIST with one load/capture round per (s1, s0, a) in `loads`; every
    strobe expects what the design does (so = y = s1 before the clock edge). `shift_outputs=False`:
    no compare on y in shift cycles (scan-out only, as a scan tester program has)."""
    def cycle(se, si, a, pulse, so):
        pins = [_pin("se", se, ("U" if se == "1" else "D", "'0ns'")), _pin("si", si, ("U" if si == "1" else "D", "'0ns'")),
                _pin("a", a, ("U" if a == "1" else "D", "'0ns'"))]
        pins.append(_pin("clk", "P", ("U", "'5ns'"), ("D", "'8ns'")) if pulse else _pin("clk", "0"))
        level = "X" if so is None else "HL"[not so]
        pins += [_pin(name, level, (level, "'2ns'")) if level in "HL" and (shift_outputs or name == "so" or se == "0")
                 else _pin(name, "X") for name in ("so", "y")]
        return {"period": "'10ns'", "pins": pins}
    q0 = q1 = None
    cycles, strobes = [], 0

    def step(se, si, a, pulse):
        nonlocal q0, q1, strobes
        expect = q1
        if expect is not None:
            if strobes == wrong_strobe:
                expect = not expect
            strobes += 1
        cycles.append(cycle(str(se), str(si), str(a), pulse, expect))
        if pulse:
            q0, q1 = (si, q0) if se else (a, None if q0 is None else q0 & a)
    for s1, s0, a in loads:
        step(1, s1, 0, True)                  # unload the previous capture while loading
        step(1, s0, 0, True)
        step(0, 0, a, False)
        step(0, 0, a, True)                   # capture
    step(1, 0, 0, True)
    step(1, 0, 0, True)
    signals = [{"name": f'"{n}"', "role": "In"} for n in ("clk", "se", "si", "a")]
    signals += [{"name": f'"{n}"', "role": "Out"} for n in ("so", "y")]
    return {"signals": signals, "cycles": cycles,
            "scan_chains": [{"name": '"c0"', "scan_in": '"si"', "scan_out": '"so"', "clocks": ['"clk"'],
                             "length": 2, "cells": ['"s0"', '"s1"']}]}


def test_serial_warmup_starts_at_the_drive_even_when_the_pulse_has_its_own_cycle():
    import serial_scan_stil

    native = _par_long_program([(1, 0, 1)] * 8)
    roles = {json.loads(pin["name"]): pin["role"] for pin in native["signals"]}

    def ranges():
        times = sorted({int(time * 1000) for _, _, events, _, _ in serial_scan_stil._cycle_events(native, roles)
                        for time, *_ in events})
        return [tuple(times[row] if row < len(times) else None for row in span)
                for span in grader._serial_control_ranges(native, PAR_CONTROLS, 1, times, len(times), 2)]

    # Split the first warm-up shift at its rise, keeping every event at the same absolute time.
    original = ranges()
    assert original == [(0, 0, 0, 160000, 190000), (80000, 120000, 160000, None, None)]
    pins = native["cycles"][8]["pins"]
    drive = [_pin("clk", "0") if p["name"] == '"clk"' else p for p in pins]
    pulse = [_pin("clk", "P", ("U", "'0ns'"), ("D", "'3ns'")) if p["name"] == '"clk"'
             else {**p, "events": []} for p in pins]
    native["cycles"][8:9] = [{"period": "'5ns'", "pins": p} for p in (drive, pulse)]
    assert ranges() == original


@pytest.mark.parametrize("wrong", [None, 30])
def test_zero_delay_serial_control_runs_in_checked_chunks(tmp_path, wrong):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    loads = [(1, 0, 1), (0, 1, 1), (1, 1, 0), (1, 1, 1), (0, 0, 1), (1, 0, 0), (0, 1, 0), (1, 1, 1)]
    (tmp_path / "cells.v").write_text(PAR_MODELS)
    (tmp_path / "chip.v").write_text(PAR_NETLIST)
    logic = {**PAR_LOGIC, "DFF": {"outputs": {"Q"}, "sequential": True}}
    reports = {}
    for name, parallel, jobs in (("whole", None, 1), ("chunked", {"controls": PAR_CONTROLS, "shift_value": 1}, 4)):
        (tmp_path / f"{name}.json").write_text(json.dumps(_par_long_program(loads, wrong)))
        reports[name] = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / f"{name}.json",
                                     tmp_path / name, jobs=jobs, logic=logic, parallel_scan=parallel, golden_only=True)
    whole, chunked = reports["whole"], reports["chunked"]
    if wrong is None:
        assert whole["status"] == chunked["status"] == "PASS", (whole, chunked)
        assert chunked.get("serial_control_chunks", 0) > 1, chunked
        assert chunked["fault_free"] == whole["fault_free"] and whole["fault_free"]["checks"] > 30
    else:
        # A wrong expectation inside a later chunk: no chunked record; the whole program decides FAIL.
        assert whole["status"] == chunked["status"] == "FAIL", (whole, chunked)
        assert "serial_control_chunks" not in chunked and chunked["serial_control_fallback"]
        assert chunked["fault_free"] == whole["fault_free"] and chunked["fault_free"]["mismatches"] > 0


def test_serial_prefix_ends_before_the_second_capture():
    native = _par_program()
    # load (0, 1), capture (3), unload and next load (4, 5); the second capture is cycle 7
    assert grader.serial_prefix_cycles(native, PAR_CONTROLS, 1) == 7
    one = {**native, "cycles": native["cycles"][:7]}
    assert grader.serial_prefix_cycles(one, PAR_CONTROLS, 1) == 7       # one capture: the whole program
    # launch and capture pulses with no shift between them are one capture (a launch-off-capture pair)
    pair = {**native, "cycles": native["cycles"][:4] + native["cycles"][6:]}
    assert grader.serial_prefix_cycles(pair, PAR_CONTROLS, 1) == len(pair["cycles"])
    for opening in (native["cycles"][2:], native["cycles"][2:3]):
        with pytest.raises(ValueError, match="no load before a capture"):
            grader.serial_prefix_cycles({**native, "cycles": opening}, PAR_CONTROLS, 1)


def test_parallel_grade_plus_serial_prefix_detects_what_the_serial_program_detects(tmp_path):
    serial = _grade_par(tmp_path, "serial", PAR_NETLIST, False)
    parallel = _grade_par(tmp_path, "parallel", PAR_NETLIST, True)
    assert parallel["fault_simulation"]["mode"] == "parallel_scan_load"
    missed = set(serial["classes"]["detected"]) - set(parallel["classes"]["detected"])
    assert missed                                    # the shift path the parallel bench does not see
    logic = {**PAR_LOGIC, "DFF": {"outputs": {"Q"}, "sequential": True}}
    combined = grader.serial_prefix_regrade(
        parallel, tmp_path / "parallel.v", "chip", [tmp_path / "cells.v"], tmp_path / "parallel.json",
        tmp_path / "prefix", {"controls": PAR_CONTROLS, "shift_value": 1}, jobs=4, logic=logic, model="stuck_at")
    assert combined["serial_prefix_regrade"]["status"] == "PASS", combined["serial_prefix_regrade"]
    assert set(combined["classes"]["detected"]) == set(serial["classes"]["detected"])
    assert combined["detected"] == serial["detected"] and combined["faults"] == serial["faults"]
    graded = [fault for name in ("detected", "possibly_detected", "undetected") for fault in combined["classes"][name]]
    assert len(graded) == len(set(graded)) == serial["faults"]          # same population, nothing twice
    left = set(combined["classes"]["undetected"]) | set(combined["classes"]["possibly_detected"])
    assert set(combined["not_graded_faults"]) <= left
    assert combined["not_graded_on_serial_program"] == len(combined["not_graded_faults"])


CONE_LOGIC = {"SDFF": {"outputs": {"Q"}, "sequential": True, "clock_inputs": {"CLK"}, "asynchronous_inputs": set(),
                       "reads": {"Q": {"D", "SI", "SE", "CLK"}}, "inouts": set()},
              "AND2": {"outputs": {"Z"}, "reads": {"Z": {"A1", "A2"}}, "inouts": set(), "constant_outputs": {},
                       "buffer_outputs": {}},
              "BUF": {"outputs": {"Z"}, "reads": {"Z": {"I"}}, "inouts": set(), "constant_outputs": {},
                      "buffer_outputs": {"Z": "I"}}}


def test_shift_cone_holds_the_scan_path_controls_and_shift_strobes_only():
    inside = grader.shift_cone(PAR_NETLIST, "chip", CONE_LOGIC, _par_program(), PAR_CONTROLS, 1)
    cone = {"si", "se", "clk", "so", "s0.SI", "s0.SE", "s0.CLK", "s0.Q", "s1.SI", "s1.SE", "s1.CLK", "s1.Q"}
    outside = {"a", "y", "s0.D", "s1.D", "g0.A1", "g0.A2", "g0.Z", "b0.I", "b0.Z"}
    assert {site for site in cone | outside if inside(site)} == cone
    # an output strobed while shifting brings its cone in
    native = _par_program()
    for cycle in native["cycles"]:
        if cycle["pins"][0]["wfc"] == "1":            # scan enable at its shift level
            cycle["pins"][-1] = _pin("y", "L", ("L", "'2ns'"))
    inside = grader.shift_cone(PAR_NETLIST, "chip", CONE_LOGIC, native, PAR_CONTROLS, 1)
    assert inside("y") and inside("b0.I") and inside("b0.Z") and not inside("g0.Z")
    strobed, gap = grader._shift_timing(_par_program(), PAR_CONTROLS, 1)
    assert strobed == {"so"} and gap == 20      # last shift edge 15 ns, capture edge 35 ns


@pytest.mark.parametrize("model,delay,coned", [("stuck_at", None, True), ("transition", 15000, True),
                                               ("transition", 20000, False)])
def test_only_faults_a_shift_can_reveal_stay_not_graded(tmp_path, monkeypatch, model, delay, coned):
    (tmp_path / "chip.v").write_text(PAR_NETLIST)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))
    suffix = ("str", "stf") if model == "transition" else ("sa0", "sa1")
    _, sites = grader.fault_sites(PAR_NETLIST, "chip")
    names = [f"{site} {end}" for site in sites for end in suffix]
    report = {"model": model, "faults": len(names), "fault_coverage_pct": 0.0, "detected": 0,
              "classes": {"detected": [], "possibly_detected": [], "undetected": list(names)}}
    subsets = []

    def grade(*args, **kwargs):
        subsets.append(kwargs["fault_subset"])
        return {"status": "PASS", "classes": {"detected": [], "possibly_detected": [], "undetected": []}}
    monkeypatch.setattr(grader, "grade", grade)
    out = grader.serial_prefix_regrade(report, tmp_path / "chip.v", "chip", [], tmp_path / "chip.json", tmp_path / "w",
                                       {"controls": PAR_CONTROLS, "shift_value": 1}, logic=CONE_LOGIC, model=model,
                                       delay_ps=delay)
    expected = sorted(name for name in names if name.rsplit(" ", 1)[0] in
                      {"si", "se", "clk", "so", "s0.SI", "s0.SE", "s0.CLK", "s0.Q", "s1.SI", "s1.SE", "s1.CLK", "s1.Q"}) \
        if coned else sorted(names)
    assert out["not_graded_faults"] == expected and out["not_graded_on_serial_program"] == len(expected)
    assert ("transition delay is not shorter" in out["serial_prefix_regrade"]["not_graded_why"]) is (not coned)
    # only the faults a shift can reveal go to the serial opening part; without the cone rule, all of them
    assert sorted(names[fault] for fault in subsets[0]) == expected and out["serial_prefix_regrade"]["regraded"] == len(expected)
    # one capture: the prefix is the whole program, nothing is left ungraded
    one = _par_program()
    one["cycles"] = one["cycles"][:7]
    (tmp_path / "one.json").write_text(json.dumps(one))
    report["classes"] = {"detected": [], "possibly_detected": [], "undetected": list(names)}
    out = grader.serial_prefix_regrade(report, tmp_path / "chip.v", "chip", [], tmp_path / "one.json", tmp_path / "w1",
                                       {"controls": PAR_CONTROLS, "shift_value": 1}, logic=CONE_LOGIC, model=model,
                                       delay_ps=delay)
    assert out["serial_prefix_regrade"]["whole_program"] and out["not_graded_on_serial_program"] == 0


def test_shift_upper_counts_open_not_graded_faults_detected():
    report = {"faults": 10, "detected": 5, "not_graded_faults": ["a sa0", "b sa0", "c sa0"]}
    verdicts = {"a sa0": None, "b sa0": "tied", "c sa0": None, "d sa0": None, "e sa0": None}
    # design 1 (b), not proven 4 (a, c, d, e): a and c count detected and leave the unclassified group
    assert flow_atpg._shift_upper(report, verdicts, (), 1, 4) == pytest.approx(100 * 7 / (10 - 1 - 2))
    assert flow_atpg._shift_upper(report, verdicts, ("c sa0",), 1, 3) == pytest.approx(100 * 7 / (10 - 1 - 2))


def _grade_par(tmp_path, name, netlist, parallel, **options):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(PAR_MODELS)
    (tmp_path / f"{name}.v").write_text(netlist)
    (tmp_path / f"{name}.json").write_text(json.dumps(_par_program()))
    logic = {**PAR_LOGIC, "DFF": {"outputs": {"Q"}, "sequential": True}}
    return grader.grade(tmp_path / f"{name}.v", "chip", [tmp_path / "cells.v"], tmp_path / f"{name}.json",
                        tmp_path / name, jobs=4, logic=logic,
                        parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1} if parallel else None, **options)


@pytest.mark.parametrize("damage", [{"scan_chains": 1}, {"scan_chains": [PAR_CONTROLS], "test_mode": None}])
@pytest.mark.parametrize("resolved", [False, True])
def test_timed_parallel_grade_does_not_reread_optional_l20(tmp_path, damage, resolved):
    import shutil

    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    doc = tmp_path / "phase1/generated_docs/L20_TEST.json"
    doc.parent.mkdir(parents=True)
    # Resolve the real adapter controls before the optional document becomes unreadable.
    doc.write_text(json.dumps({
        "scan_chains": [PAR_CONTROLS],
        "test_mode": {"reset": {"signal": "rst_n", "shift_value": 0}, "functional_values": {"se": 0}},
    }))
    parallel = (flow_atpg._parallel_scan_controls(tmp_path, {}, {}) if resolved else
                {"controls": PAR_CONTROLS, "shift_value": 1})
    doc.write_text(json.dumps(damage))
    models = tmp_path / "cells.v"
    models.write_text(PAR_MODELS.replace("assign Z = I; endmodule",
                                         "assign Z = I; specify (I => Z) = (0, 0); endspecify endmodule"))
    netlist = tmp_path / "chip.v"
    netlist.write_text(PAR_NETLIST)
    sdf = tmp_path / "chip.sdf"
    sdf.write_text(
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip") (TIMESCALE 1ns)\n'
        '(CELL (CELLTYPE "BUF") (INSTANCE b0)\n'
        '(DELAY (ABSOLUTE (IOPATH I Z (0.1:0.1:0.1) (0.1:0.1:0.1)))))\n'
        '(CELL (CELLTYPE "chip") (INSTANCE)\n'
        ' (DELAY (ABSOLUTE (INTERCONNECT clk s0.CLK (0.1:0.1:0.1)))))\n'
        ')'
    )
    patterns = tmp_path / "patterns.json"
    patterns.write_text(json.dumps(_par_program()))

    report = grader.grade(netlist, "chip", [models], patterns, tmp_path / "grade", jobs=1,
                          logic=PAR_LOGIC, model="transition", delay_ps=4000,
                          sdf={"path": sdf, "mtm": "TYPICAL", "project": tmp_path}, parallel_scan=parallel)

    assert report["status"] == "PASS", report.get("detail")
    assert report["sdf_errors"] == 0 and report["sdf_delays_applied"] > 0
    assert (report["faults"], report["detected"], report["possibly_detected"], report["undetected"]) == (42, 3, 0, 39)
    assert report["fault_coverage_pct"] == pytest.approx(100 * 3 / 42)
    if resolved:
        assert parallel["reset_port"] == "rst_n"
        assert sum(report["transition_fault_class_counts"].values()) == 42
    else:
        assert "transition_fault_class_counts" not in report


def test_parallel_scan_load_detects_nothing_the_serial_program_does_not(tmp_path):
    serial = _grade_par(tmp_path, "serial", PAR_NETLIST, False)
    parallel = _grade_par(tmp_path, "parallel", PAR_NETLIST, True)
    assert serial["status"] == parallel["status"] == "PASS"
    assert serial["fault_simulation"]["mode"] == "serial"
    assert parallel["fault_simulation"]["mode"] == "parallel_scan_load", parallel["fault_simulation"]
    assert set(parallel["classes"]["detected"]) <= set(serial["classes"]["detected"])
    # what only the serial program detects is on the load path the parallel bench sets directly
    for fault in set(serial["classes"]["detected"]) - set(parallel["classes"]["detected"]):
        assert fault.rsplit(" ", 1)[0] in {"si", "s0.SI", "se", "s0.SE", "s1.SE", "s1.SI"}, fault
    # d1 = q0 & a is 0 at both captures: stuck at 1 shows in s1's unload under both benches
    assert "g0.Z sa1" in parallel["classes"]["detected"] and "g0.Z sa1" in serial["classes"]["detected"]


def test_a_non_scan_state_element_keeps_the_serial_program(tmp_path, monkeypatch):
    netlist = PAR_NETLIST.replace("BUF b0 (.I(so), .Z(y));", "BUF b0 (.I(so), .Z(y));\n  DFF n0 (.D(so), .CLK(clk), .Q(held));")
    seen = []
    real = grader.ThreadPoolExecutor

    class Pool(real):
        def map(self, *args, **kwargs):
            # the fault loop starts here: the mode and the fallback's reason are already on disk
            record = tmp_path / "nonscan" / "fault_simulation.json"
            seen.append(json.loads(record.read_text()) if record.is_file() else None)
            return super().map(*args, **kwargs)
    monkeypatch.setattr(grader, "ThreadPoolExecutor", Pool)
    report = _grade_par(tmp_path, "nonscan", netlist, True)
    assert report["fault_simulation"]["mode"] == "serial"
    assert "n0 (DFF) holds state outside the scan chains" in report["fault_simulation"]["why"]
    assert seen and seen[0] == report["fault_simulation"]

@pytest.mark.parametrize("parallel", [False, True])
def test_fault_matrix_keeps_first_hits_and_supports_subsets_and_shards(tmp_path, parallel):
    def records(directory):
        return {int(match[1]): match.groups()
                for path in directory.glob("*.log")
                if path.name.startswith(("parallel_", "vvp_"))
                and path.name.split("_")[1] != "-1"
                for match in grader._GRADE_RE.finditer(path.read_text())}

    normal = _grade_par(tmp_path, "normal", PAR_NETLIST, parallel, exact_reductions=False)
    matrix = _grade_par(tmp_path, "matrix", PAR_NETLIST, parallel, all_hits=True)
    assert matrix["status"] == normal["status"] == "PASS"
    assert matrix["fault_simulation"]["mode"] == normal["fault_simulation"]["mode"]
    standard = records(tmp_path / "normal")
    scored = records(tmp_path / "matrix")
    hits = matrix["fault_hits"]
    assert hits
    if parallel:
        assert len({hit["pattern"] for hit in hits}) > 1
    for fault in {hit["fault"] for hit in hits if hit["state"] == 0}:
        first = next(hit for hit in hits if hit["fault"] == fault and hit["state"] == 0)
        assert first["row"] == int(standard[fault][4])

    selected = sorted({hit["fault"] for hit in hits})[:2]
    subset = _grade_par(tmp_path, "subset", PAR_NETLIST, parallel, all_hits=True, fault_subset=selected)
    assert subset["status"] == "PASS"
    assert subset["faults"] == normal["faults"]
    assert subset["fault_hits"] == [hit for hit in hits if hit["fault"] in selected]
    assert records(tmp_path / "subset") == {fault: scored[fault] for fault in selected}
    assert subset["fault_coverage_pct"] is None

    _grade_par(tmp_path, "sharded", PAR_NETLIST, parallel, all_hits=True, fault_subset=selected, prepare_shards=2)
    directory = tmp_path / "sharded"
    outputs = []
    for fault in selected:
        output = tmp_path / f"shard-{fault}.json"
        assert grader.run_fault_shard(directory, fault, fault, output)
        outputs.append(output)
    merged = grader.merge_fault_shards(directory, outputs[::-1])
    assert merged["status"] == "PASS"
    assert merged["fault_hits"] == subset["fault_hits"]
    assert grader.merge_fault_shards(directory, outputs + outputs[:1])["status"] == "NOT_MEASURED"

    document = json.loads(outputs[0].read_text())
    native_hits = document["spans"][0]["hits"]
    native_hits.insert(0, native_hits[0])
    outputs[0].write_text(json.dumps(document))
    assert grader.merge_fault_shards(directory, outputs)["status"] == "NOT_MEASURED"




def _prepared_with_damaged_file(work):
    """As if preparation had produced the damaged table: the plan carries its digest."""
    plan = json.loads((work / "fault_shards.json").read_text())
    plan["digests"] = {path: grader._file_digest(path) for path in plan["files"]}
    (work / "fault_shards.json").write_text(json.dumps(plan))


@pytest.mark.parametrize("state", [0, 1])
def test_fault_matrix_refuses_swapped_preload_flags(state):
    flags = ("1", "0") if state == 0 else ("0", "1")
    first_row = "2" if state == 0 else "4"
    native = ("0", *flags, "0", first_row, "2", "1")
    hits = [f"FAULT_HIT 0 {state} 0 2 0", "FAULT_HITS_END 0 1"]
    grader._matrix_records(hits, [native], 4, "vvp")
    swapped = (native[0], *flags[::-1], *native[3:])
    with pytest.raises(ValueError, match="Icarus fault hits disagree with FAULT_GRADE"):
        grader._matrix_records(hits, [swapped], 4, "vvp")


@pytest.mark.parametrize("table,checks", [("parallel_events.hex", 12), ("p_rows.hex", 18)])
def test_parallel_shard_refuses_an_incomplete_walk(tmp_path, table, checks):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    program = (_par_program() if table == "parallel_events.hex" else
               _par_long_program([(1, 0, 1), (0, 1, 1), (1, 1, 0)], shift_outputs=False))
    netlist, models, patterns = (tmp_path / name for name in ("chip.v", "cells.v", "program.json"))
    netlist.write_text(PAR_NETLIST)
    models.write_text(PAR_MODELS)
    patterns.write_text(json.dumps(program))
    fault = 2 * grader.fault_sites(PAR_NETLIST, "chip")[1].index("si")
    work = tmp_path / "grade"
    prepared = grader.grade(netlist, "chip", [models], patterns, work, model="transition", delay_ps=2400,
                            logic=PAR_LOGIC, parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1},
                            fault_subset=[fault], prepare_shards=1)
    assert prepared["fault_simulation"]["fault_free_checks"] == checks
    output = tmp_path / "shard.json"
    assert grader.run_fault_shard(work, fault, fault, output)
    complete = grader.merge_fault_shards(work, [output])
    assert complete["status"] == "PASS" and complete["classes"]["undetected"] == ["si str"]

    # A partial final hex word still fills the array. Losing the strobe shortens a miss.
    # Losing the offset produces a hard hit outside the program's compare events.
    path = work / table
    path.write_bytes(path.read_bytes()[:-2])
    with pytest.raises(ValueError, match=f"{table} is missing or differs"):
        grader.run_fault_shard(work, fault, fault, output)
    _prepared_with_damaged_file(work)
    grader.run_fault_shard(work, fault, fault, output)
    log = (tmp_path / f"parallel_{fault}_{fault}.log").read_text()
    assert "$finish called" in log and "$readmemh" not in log
    assert grader.merge_fault_shards(work, [output])["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("model,site,word", [("transition", "si", 7), ("stuck_at", "si", 7)])
def test_serial_shard_refuses_an_incomplete_walk(tmp_path, model, site, word):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    netlist, models, patterns = (tmp_path / name for name in ("chip.v", "cells.v", "program.json"))
    netlist.write_text(PAR_NETLIST)
    models.write_text(PAR_MODELS)
    patterns.write_text(json.dumps(_par_program()))
    fault = 2 * grader.fault_sites(PAR_NETLIST, "chip")[1].index(site)
    work = tmp_path / "grade"
    options = {"delay_ps": 2400} if model == "transition" else {}
    prepared = grader.grade(netlist, "chip", [models], patterns, work, model=model, logic=PAR_LOGIC,
                            fault_subset=[fault], prepare_shards=1, **options)
    assert prepared["status"] == "NOT_MEASURED"
    output = tmp_path / "shard.json"
    assert grader.run_fault_shard(work, fault, fault, output)
    assert grader.merge_fault_shards(work, [output])["status"] == "PASS"

    # The merge needs the plan's compare counts and each span's native walk line.
    plan_path = work / "fault_shards.json"
    plan = json.loads(plan_path.read_text())
    plan_path.write_text(json.dumps({**plan, "facts": {key: value for key, value in plan["facts"].items()
                                                       if key != "row_checks"}}))
    assert grader.merge_fault_shards(work, [output])["detail"].startswith("Foreign Icarus fault shard")
    assert grader.run_fault_shard(work, fault, fault, output)
    assert "per-row compare counts" in grader.merge_fault_shards(work, [output])["detail"]
    plan_path.write_text(json.dumps(plan))
    assert grader.run_fault_shard(work, fault, fault, output)
    document = json.loads(output.read_text())
    for field in ("walk", None):
        returned = {**document, "spans": [{key: value for key, value in span.items() if key != field}
                                          for span in document["spans"]]}
        if field is None:
            returned["spans"][0]["walk"] = []
        output.write_text(json.dumps(returned))
        assert grader.merge_fault_shards(work, [output])["status"] == "NOT_MEASURED"
    output.write_text(json.dumps(document))
    assert grader.merge_fault_shards(work, [output])["status"] == "PASS"

    # Shorten one compare event word. Icarus reads the table without a diagnostic,
    # exits normally and prints $finish, but one compare is never made.
    table = work / "events.hex"
    words = table.read_text().split("\n")
    assert words[word].startswith("44")
    words[word] = words[word][:-1]
    table.write_text("\n".join(words))
    _prepared_with_damaged_file(work)
    grader.run_fault_shard(work, fault, fault, output)
    log = (tmp_path / f"vvp_{fault}_{fault}.log").read_text()
    assert "$finish called" in log and "$readmemh" not in log
    assert grader.merge_fault_shards(work, [output])["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("model", ["stuck_at", "transition"])
@pytest.mark.parametrize("final_unload", [True, False], ids=["late_shift", "missing_final_unload"])
def test_production_shard_native_replay(tmp_path, monkeypatch, model, final_unload):
    import shutil
    import time
    from concurrent.futures import ThreadPoolExecutor

    import flow_native_adapters

    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")

    program = _par_program()
    if not final_unload:
        program["cycles"] = program["cycles"][:-2]
    scan = {"controls": PAR_CONTROLS, "shift_value": 1}
    expanded, netlist, models = (tmp_path / name for name in ("program.json", "chip.v", "cells.v"))
    expanded.write_text(json.dumps(program))
    netlist.write_text(PAR_NETLIST)
    models.write_text(PAR_MODELS)
    workers = 2
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda **_: workers)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *_: ())
    monkeypatch.setattr(grader, "liberty_logic", lambda *_: CONE_LOGIC)
    config = {"DESIGN_NAME": "chip", "CELL_VERILOG_MODELS": [str(models)]}
    opts = {"state": {"nl": netlist}, "config": config, "chain": ["s0", "s1"], "model": model}

    times = {}
    for name, controls in (("serial", None), ("local", scan)):
        started = time.monotonic()
        flow_atpg._grade_production_set(expanded, tmp_path / name, **opts,
                                       parallel_scan=controls, serial_prefix=True)
        times[name] = time.monotonic() - started

    work = tmp_path / "external"
    started = time.monotonic()
    flow_atpg._grade_production_set(expanded, work, **opts, parallel_scan=scan, serial_prefix=True,
                                   shard_spans=8)
    plan = json.loads((work / "fault_shards.json").read_text())
    if model == "transition":
        idle = set(plan["report"]["not_excited_fault_ids"]) | {member for member, _ in plan["report"]["equivalent_faults"]}
        assert plan["spans"] == [[fault, fault] for fault in range(plan["report"]["faults"]) if fault not in idle]

    def dispatch(span):
        lo, hi = span
        output = work / f"shard-{lo}-{hi}.json"
        assert grader.run_fault_shard(work, lo, hi, output)
        return output

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outputs = list(pool.map(dispatch, plan["spans"]))
    flow_atpg._grade_production_set(expanded, work, **opts, parallel_scan=scan, serial_prefix=True,
                                   fault_shards=outputs[::-1])
    times["external"] = time.monotonic() - started
    (tmp_path / "wall-seconds.json").write_text(json.dumps(times))

    def report(name):
        return json.loads((tmp_path / name / "production_test_grade.json").read_text())

    local, external, serial = map(report, ("local", "external", "serial"))
    assert local["status"] == external["status"] == serial["status"] == "PASS"
    if final_unload:
        assert local["fault_simulation"]["mode"] == "parallel_scan_load"
        assert local["serial_prefix_regrade"]["status"] == "PASS"
    assert serial["fault_simulation"]["mode"] == "serial"
    assert external["faults"] == local["faults"] == serial["faults"]

    def roster(result):
        return sorted(fault for population in result["classes"].values() for fault in population)

    assert roster(external) == roster(local) == roster(serial)
    assert len(set(roster(serial))) == serial["faults"]
    for field in ("classes", "state_dependent", "first_detection_time_ps", "not_graded_on_serial_program",
                  "not_graded_faults", "serial_prefix_regrade", "fault_free"):
        assert external.get(field) == local.get(field), field

    def records(directory, prefix):
        return sorted((match.groups() for log in directory.glob(f"{prefix}_[0-9]*.log")
                       for match in grader._GRADE_RE.finditer(log.read_text())), key=lambda row: int(row[0]))

    def simulated(result):
        idle = set(result["not_excited_fault_ids"]) | {member for member, _ in result["equivalent_faults"]}
        return [fault for fault in range(result["faults"]) if fault not in idle]

    prefix = plan["bench"]["prefix"]
    native_local = records(tmp_path / "local", prefix)
    native_external = records(work, prefix)
    assert native_external == native_local
    assert [int(row[0]) for row in native_external] == simulated(external)
    assert Path(external["vvp_command"][2]).name == Path(plan["bench"]["binary"]).name
    native_serial = records(tmp_path / "serial", "vvp")
    assert [int(row[0]) for row in native_serial] == simulated(serial)
    by_fault = {row[0]: row for row in native_serial}
    (tmp_path / "serial-record-deltas.json").write_text(json.dumps([
        {"local": local_row, "serial": by_fault[local_row[0]]}
        for local_row in native_local if local_row[0] in by_fault and local_row != by_fault[local_row[0]]
    ], indent=2))

    assert grader.merge_fault_shards(work, outputs[:-1])["detail"].startswith("Missing Icarus fault spans: 1 of")
    assert "duplicate" in grader.merge_fault_shards(work, outputs + outputs[:1])["detail"]
    retry = json.loads(outputs[0].read_text())
    record = retry["spans"][0]["records"]
    fields = record[0].split()
    fields[2] = "0" if fields[2] == "1" else "1"
    record[0] = " ".join(fields)
    retry_file = work / "conflicting-retry.json"
    retry_file.write_text(json.dumps(retry))
    rejected = grader.merge_fault_shards(work, [retry_file, *outputs])
    assert rejected["status"] == "NOT_MEASURED" and "duplicate" in rejected["detail"]


def test_sta_screen_keeps_undetected_faults_in_full_population(tmp_path):
    sites = ["clk", "gate.I", "gate.Z"]
    report = {"model": "transition", "faults": 6, "sta_screened_fault_ids": [2, 3]}
    spans = list(grader._unscreened_spans(0, 5, {2, 3}))
    assert spans == [(0, 1), (4, 5)]
    records = [(0, [("0", "1", "1", "0", "1", "2", "1"),
                    ("1", "0", "0", "0", "0", "2", "0")]),
               (0, [("4", "0", "0", "0", "0", "2", "0"),
                    ("5", "0", "0", "0", "0", "2", "0")])]
    grade = grader._fault_report(report, sites, {"rows": 1, "times_ps": [10], "preload_cycles": 2,
                                               "readback_strobes": 2},
                                "2", False, spans, records, [], "vvp", tmp_path / "grade.vvp")
    assert grade["status"] == "PASS"
    assert grade["faults"] == 6
    assert grade["fault_coverage_pct"] == 100 / 6
    assert grade["classes"]["detected"] == ["clk str"]
    assert grade["classes"]["undetected"] == ["clk stf", "gate.I str", "gate.I stf", "gate.Z str", "gate.Z stf"]


@pytest.mark.parametrize("wrong", [None, "last unload"])
def test_parallel_control_only_replays_every_capture_and_refuses_a_mismatch(tmp_path, wrong):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    loads = [(1, 0, 1), (0, 1, 1), (1, 1, 0), (1, 1, 1), (0, 0, 1), (1, 0, 0)]
    program = _par_long_program(loads)
    strobes = sum(1 for cycle in program["cycles"] for pin in cycle["pins"]
                  if pin["name"] == '"so"' and pin["wfc"] in "HL")
    # the last unload strobe: the first cell's captured value of the last pattern
    (tmp_path / "cells.v").write_text(PAR_MODELS)
    (tmp_path / "chip.v").write_text(PAR_NETLIST)
    (tmp_path / "program.json").write_text(json.dumps(_par_long_program(loads, strobes - 1 if wrong else None)))
    logic = {**PAR_LOGIC, "DFF": {"outputs": {"Q"}, "sequential": True}}
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "program.json", tmp_path / "w",
                          jobs=1, logic=logic, parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1},
                          parallel_control_only=True)
    assert not list((tmp_path / "w").glob("vvp_*.log"))          # the serial program did not run
    control = report["parallel_control"]
    if wrong is None:
        assert report["status"] == "PASS" and control["mode"] == "parallel_scan_load", report
        # per pattern: so and y strobed in the setup and capture cycles and before the next shift edge (6), and the
        # first scan cell's captured value compared at the cell (the last cell's first unload is the window strobe)
        assert control["patterns"] == len(loads) and control["checks"] == 7 * len(loads)
        assert control["timing_violation_lines"] == []
    else:
        # a wrong expected unload value in a later pattern: the control does not match, so the caller falls back
        assert report["status"] == "NOT_MEASURED" and control["mode"] == "serial", report
        assert "does not match every compare" in report["detail"]


def test_timed_replay_takes_the_split_by_default_and_the_whole_program_when_asked_or_refused(tmp_path, monkeypatch):
    import serial_scan_stil
    import atpg_pattern_replay
    for model in ("stuck_at", "transition"):
        serial = tmp_path / f"replay/run/{model}/serial/native_readback"
        serial.mkdir(parents=True)
        (serial / "native_stil_expanded.json").write_text("{}")
        (serial / "stil_roundtrip.json").write_text(json.dumps({"model": model, "form": "serial_scan_protocol"}))
    calls = []
    monkeypatch.setattr(atpg_pattern_replay, "_context", lambda project, state, config: None)
    monkeypatch.setattr(flow_atpg, "_parallel_scan_controls", lambda project, state, config: {"controls": {}})
    monkeypatch.setattr(serial_scan_stil, "timed_replay", lambda project, target, path, **kw: calls.append(
        ("whole", target.name)) or {"metrics": {"stil_timed_replay_errors": 0}, "native_steps": [
            {"name": "Icarus.STILReplay", "status": "PASS"}], "detail": "whole"})

    def split(project, target, path, model, scan, **kw):
        calls.append(("split", target.name))
        if model == "transition":
            return None, "parallel capture replay refused at tt: compares do not match"
        return {"metrics": {"stil_timed_replay_errors": 1, "stil_timed_replay_opening_cycles": 9},
                "native_steps": [{"name": "Icarus.ParallelCaptureReplay", "status": "FAIL"}], "detail": "split"}, ""
    monkeypatch.setattr(flow_atpg, "_split_timed_replay", split)
    monkeypatch.delenv(flow_atpg.TIMED_REPLAY_OPTION, raising=False)
    metrics, steps, detail = flow_atpg._serial_timed_replay(tmp_path, tmp_path / "replay", state={}, config={})
    # the stuck-at program stays whole; the transition program is split, here refused -> whole
    assert calls == [("whole", "timed_replay_stuck_at"), ("split", "timed_replay_transition"),
                     ("whole", "timed_replay_transition")]
    assert metrics["stil_timed_replay_stuck_at_mode"] == metrics["stil_timed_replay_transition_mode"] == "whole_serial"
    assert "refused" in detail and "stuck-at program is replayed whole" in detail
    # a split that raises anything falls back to the whole replay, never to less
    calls.clear()
    monkeypatch.setattr(flow_atpg, "_split_timed_replay",
                        lambda *a, **k: (_ for _ in ()).throw(KeyError("liberty")))
    metrics, _, detail = flow_atpg._serial_timed_replay(tmp_path, tmp_path / "replay", state={}, config={})
    assert calls == [("whole", "timed_replay_stuck_at"), ("whole", "timed_replay_transition")]
    assert "split timed replay failed (KeyError" in detail
    # an accepted split
    calls.clear()
    monkeypatch.setattr(flow_atpg, "_split_timed_replay", lambda project, target, path, model, scan, **kw: (
        {"metrics": {"stil_timed_replay_errors": 1, "stil_timed_replay_opening_cycles": 9},
         "native_steps": [{"name": "Icarus.ParallelCaptureReplay", "status": "FAIL"}], "detail": "split"}, ""))
    metrics, _, _ = flow_atpg._serial_timed_replay(tmp_path, tmp_path / "replay", state={}, config={})
    assert metrics["stil_timed_replay_transition_mode"] == "opening_serial_plus_parallel_capture"
    assert metrics["stil_timed_replay_errors"] == 1 and metrics["stil_timed_replay_transition_opening_cycles"] == 9
    calls.clear()
    monkeypatch.setenv(flow_atpg.TIMED_REPLAY_OPTION, "whole")
    metrics, _, detail = flow_atpg._serial_timed_replay(tmp_path, tmp_path / "replay", state={}, config={})
    assert [kind for kind, _ in calls] == ["whole", "whole"] and "asked by" in detail


@pytest.mark.parametrize("fault_free,expected", [(0, 0), (2, 2), (None, "absent")])
def test_split_replay_counts_the_whole_program_zero_delay_control(fault_free, expected):
    metrics = {"final_pattern_good_machine_errors": 0,
               **({"production_test_fault_free_mismatches": fault_free} if fault_free is not None else {})}
    timed = {"stil_timed_replay_errors": 0, "stil_timed_replay_stuck_at_mode": "opening_serial_plus_parallel_capture"}
    flow_atpg._good_machine_errors(metrics, timed, [{"status": "PASS"}])
    if expected == "absent":     # no zero-delay replay of the whole program: no clean zero
        assert "final_pattern_good_machine_errors" not in metrics
    else:
        assert metrics["final_pattern_good_machine_errors"] == expected
    whole = {"final_pattern_good_machine_errors": 0}
    flow_atpg._good_machine_errors(whole, {"stil_timed_replay_errors": 0, "stil_timed_replay_stuck_at_mode": "whole_serial"},
                                   [{"status": "PASS"}])
    assert whole["final_pattern_good_machine_errors"] == 0          # today's path unchanged


def _split_project(tmp_path, monkeypatch, native, controls, opening_rows):
    """_split_timed_replay with its native tools replaced: `controls` are the per-corner rows/reports."""
    path = tmp_path / "program.json"
    path.write_text(json.dumps(native))
    netlist = _mock_split_tools(tmp_path, monkeypatch, controls, opening_rows)
    return flow_atpg._split_timed_replay(tmp_path, tmp_path / "out", path, "transition",
                                         {"controls": PAR_CONTROLS, "shift_value": 1},
                                         state={"nl": str(netlist), "sdf": {"c1": "a.sdf", "c2": "b.sdf"}},
                                         config={"DESIGN_NAME": "chip"}, context=None)


def _mock_split_tools(tmp_path, monkeypatch, controls, opening_rows):
    """Replace the split's native tools (the parallel corners, the opening replay); the netlist path."""
    import concurrent.futures
    import flow_native_verification
    import sdf_gate_sim
    import serial_scan_stil
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, nl: ("lib",))
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, text, config: (Path(nl), []))
    monkeypatch.setattr(sdf_gate_sim, "verilog_model_closure", lambda declared, used: {"files": []})
    monkeypatch.setattr(sdf_gate_sim, "missing_empty_cell_stubs", lambda text, used, models: [])
    monkeypatch.setattr(sdf_gate_sim, "corner_mtm", lambda corner: "typ")
    monkeypatch.setattr(grader, "liberty_logic", lambda paths: {})
    monkeypatch.setattr(flow_atpg, "_pad_binding_project", lambda simulated, config: None)

    class Inline:
        def __init__(self, max_workers=None, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def map(self, fn, jobs):
            return [controls[job[1]] for job in jobs]

        def submit(self, fn, job):
            future = concurrent.futures.Future()
            row, report = controls[job[1]]
            future.set_result(({**row, "worker_peak_rss_bytes": 4 * 1024**3}, report))
            return future
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", Inline)
    monkeypatch.setattr(flow_atpg, "_capture_memory_headroom", lambda: None, raising=False)
    monkeypatch.setattr(serial_scan_stil, "timed_replay", lambda *a, **k: {
        "metrics": {"stil_timed_replay_errors": 0, "sdf_delays_applied": 5}, "native_steps": opening_rows, "detail": "o"})
    return netlist


@pytest.mark.parametrize("worker_loss,fallback_errors,expected", [
    ("killed", 0, 1),
    ("not_admitted", 0, 1),
    ("pool_memoryerror", 0, 1),
    ("serial_memoryerror", 0, 1),
    ("other_corner_fail", 2, 3),
    ("same_corner_capture_fail", 2, 3),
    ("killed_clean", 0, None),
    ("opening_incomplete", 1, 1),
    ("opening_incomplete", 3, 3),
])
def test_timed_replay_keeps_native_observations_on_fallback(tmp_path, monkeypatch, worker_loss, fallback_errors, expected):
    import concurrent.futures
    from concurrent.futures import ProcessPoolExecutor
    import multiprocessing
    import os
    import signal
    import subprocess
    import sys
    from types import ModuleType

    import flow_native_adapters
    import serial_scan_stil

    corners = ("c1", "c2", "c3")
    controls = {corner: _control_row(corner) for corner in corners}
    if worker_loss in ("not_admitted", "pool_memoryerror", "serial_memoryerror",
                       "other_corner_fail", "same_corner_capture_fail"):
        controls["c1"] = _control_row("c1", "FAIL", violations=1)
    netlist = _mock_split_tools(tmp_path, monkeypatch, controls, [])
    monkeypatch.delenv(flow_atpg.TIMED_REPLAY_OPTION, raising=False)
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda **kwargs: 3)
    monkeypatch.setattr(flow_atpg, "_parallel_scan_controls", lambda *args: {
        "controls": PAR_CONTROLS, "shift_value": 1,
    })
    context = ModuleType("atpg_pattern_replay")
    context._context = lambda *args: None
    monkeypatch.setitem(sys.modules, context.__name__, context)
    steps = ModuleType("librelane.steps")
    steps.StepException = type("StepException", (Exception,), {})
    monkeypatch.setitem(sys.modules, steps.__name__, steps)

    path = tmp_path / "transition" / "serial" / "readback" / "native_stil_expanded.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_par_long_program([(1, 0, 1), (0, 1, 1), (1, 1, 0)], shift_outputs=False)))
    (path.parent / "stil_roundtrip.json").write_text('{"model":"transition"}')

    if worker_loss in ("not_admitted", "serial_memoryerror", "other_corner_fail", "same_corner_capture_fail"):
        headroom = iter([None, 1])
        monkeypatch.setattr(flow_atpg, "_capture_memory_headroom", lambda: next(headroom))
    if worker_loss == "pool_memoryerror":
        pool = flow_atpg._capture_pool

        def allocate(batch, workers):
            if batch[0][1] != "c1":
                raise MemoryError("cannot allocate the next worker pool")
            return pool(batch, workers)

        monkeypatch.setattr(flow_atpg, "_capture_pool", allocate)
    if worker_loss.startswith("killed"):
        monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", lambda **kwargs: ProcessPoolExecutor(
            mp_context=multiprocessing.get_context("fork"), **kwargs))

        def capture(job):
            corner = job[1]
            if corner == "c2":
                previous = list(tmp_path.glob("child-*"))
                for marker in previous:
                    assert not Path(f"/proc/{marker.read_text()}").exists()
                child = subprocess.Popen([sys.executable, "-c", "import signal; signal.alarm(15); signal.pause()"])
                (tmp_path / f"child-{len(previous)}").write_text(str(child.pid))
                os.kill(os.getpid(), signal.SIGKILL)
            with (tmp_path / f"completed-{corner}").open("a") as marker:
                marker.write("completed\n")
            if corner == "c1" and worker_loss == "killed":
                return _control_row(corner, "FAIL", violations=1)
            return controls[corner]

        monkeypatch.setattr(flow_atpg, "_parallel_capture_control", capture)

    def serial_replay(project, target, native_path, **kwargs):
        opening = native_path.name == "opening_program.json"
        if worker_loss == "serial_memoryerror":
            raise MemoryError("cannot allocate the serial replay bench")
        present = corners[:1] if worker_loss.startswith("killed") else corners
        counts = [1, 0, 0] if opening else [fallback_errors, 0, 0]
        if worker_loss == "other_corner_fail":
            present = corners[1:]
            counts = [fallback_errors, 0]
        rows = [{"name": "Icarus.STILReplay", "corner": c, "ran": True, "exit_code": 0,
                 "status": "FAIL" if count else "PASS", "timing_violations": count,
                 "timing_violation_lines": ["Timing violation: $setup at 5, scope=tb.dut.u"] if count else []}
                for c, count in zip(present, counts)]
        if opening and worker_loss == "opening_incomplete":
            rows[1]["status"] = "NOT_MEASURED"
        return {"native_steps": rows, "metrics": {"stil_timed_replay_errors": sum(counts)}}

    monkeypatch.setattr(serial_scan_stil, "timed_replay", serial_replay)
    timed, rows, detail = flow_atpg._serial_timed_replay(
        tmp_path, tmp_path, state={"nl": str(netlist), "sdf": dict.fromkeys(corners, "chip.sdf")},
        config={"DESIGN_NAME": "chip"})
    metrics = {"final_pattern_good_machine_errors": 0}
    flow_atpg._good_machine_errors(metrics, timed, rows)
    assert metrics.get("final_pattern_good_machine_errors") == expected
    assert all(row.get("split_applied") is False for row in rows)
    failures = [row for row in rows if row["status"] == "FAIL"]
    if worker_loss == "opening_incomplete":
        assert len(failures) == 2
        assert {row["name"] for row in failures} == {
            "Icarus.STILReplay (transition)", "Icarus.STILReplay opening part (transition)",
        }
        assert failures[0]["timing_violation_lines"] == failures[1]["timing_violation_lines"]
    if worker_loss.startswith("killed"):
        assert "parallel capture retry failed" in detail
        assert (tmp_path / "completed-c1").read_text() == "completed\n"
        children = list(tmp_path.glob("child-*"))
        assert len(children) == 2
        assert all(not Path(f"/proc/{marker.read_text()}").exists() for marker in children)
        assert {row["corner"] for row in rows if row["status"] == "NOT_MEASURED"} == {"c2", "c3"}
    if worker_loss == "not_admitted":
        assert "insufficient cgroup memory" in detail
        assert len(failures) == 1
    if worker_loss == "other_corner_fail":
        assert {row["corner"]: row["timing_violations"] for row in failures} == {"c1": 1, "c2": 2}
        assert {row["corner"] for row in rows if row["status"] == "NOT_MEASURED"} == {"c1"}
    if worker_loss == "same_corner_capture_fail":
        assert [(row["corner"], row["timing_violations"]) for row in failures] == [("c1", 2), ("c1", 1)]


def test_timed_capture_admits_and_retries_only_unfinished_corners(monkeypatch):
    calls = []
    gib = 1024**3
    jobs = [(i, f"c{i}") for i in range(4)]
    headroom = iter([None, 9 * gib, 5 * gib])
    monkeypatch.setattr(flow_atpg, "_capture_memory_headroom", lambda: next(headroom))

    def pool(batch, workers):
        calls.append(([job[0] for job in batch], workers))
        retry = batch[1:2] if len(calls) == 2 else []
        return ({index: ({"worker_peak_rss_bytes": 4 * gib, "corner": corner}, {})
                 for index, corner in batch if (index, corner) not in retry}, retry, [])

    monkeypatch.setattr(flow_atpg, "_capture_pool", pool)
    rows, reason = flow_atpg._timed_capture_controls(jobs, 4)
    assert not reason
    assert calls == [([0], 1), ([1, 2, 3], 2), ([2], 1)]
    assert [row["corner"] for row, _ in rows] == ["c0", "c1", "c2", "c3"]


def _control_row(corner, status="PASS", violations=0):
    return ({"name": "Icarus.ParallelCaptureReplay", "corner": corner, "status": status, "checks": 10, "patterns": 2,
             "timing_violations": violations, "sdf_errors": 0, "fatal": 0, "sdf_delays_applied": 3},
            {"status": "PASS"})


@pytest.mark.parametrize("case", ["clean", "violation", "refused corner", "opening corner missing",
                                  "undecided corner", "late timing unseen", "compare outside windows"])
def test_split_timed_replay_counts_and_falls_back(tmp_path, monkeypatch, case):
    native = _par_long_program([(1, 0, 1), (0, 1, 1), (1, 1, 0)], shift_outputs=False)
    controls = {corner: _control_row(corner) for corner in ("c1", "c2")}
    opening = [{"name": "Icarus.STILReplay", "corner": corner, "status": "PASS"} for corner in ("c1", "c2")]
    if case == "violation":
        controls["c2"] = _control_row("c2", "FAIL", violations=3)
    elif case == "refused corner":
        controls["c2"] = ({"name": "Icarus.ParallelCaptureReplay", "corner": "c2", "status": "NOT_MEASURED",
                           "detail": "does not match every compare"}, {"status": "NOT_MEASURED"})
    elif case == "opening corner missing":
        opening = opening[:1]
    elif case == "undecided corner":
        controls["c1"] = _control_row("c1", "NOT_MEASURED")
    elif case == "late timing unseen":
        native["cycles"][-1]["period"] = "'20ns'"         # a faster table after the opening part
    elif case == "compare outside windows":
        # a capture-level cycle with strobes after the last unload and no capture: the serial program
        # compares it, no parallel capture window holds it (its timing is one the opening part has)
        native["cycles"].append(json.loads(json.dumps(native["cycles"][2])))
    result, why = _split_project(tmp_path, monkeypatch, native, controls, opening)
    if case in ("clean", "violation"):
        assert why == "" and result["metrics"]["stil_timed_replay_errors"] == (3 if case == "violation" else 0)
        assert [row["status"] for row in result["native_steps"]].count("FAIL") == (case == "violation")
        assert "Not replayed with timing" in result["detail"] and "stuck-at program's whole timed replay" in result["detail"]
    else:
        assert why
        if case in ("late timing unseen", "compare outside windows"):
            assert result is None
        else:
            assert result["native_steps"] and all(row["status"] == "PASS" for row in result["native_steps"])
        expected = {"refused corner": "refused", "opening corner missing": "not replayed at every corner",
                    "undecided corner": "no PASS or FAIL", "late timing unseen": "event timing the opening part",
                    "compare outside windows": "neither in a pattern's timed capture window"}[case]
        assert expected in why


@pytest.mark.parametrize("edit", [None, 8, 6])
def test_split_guard_counts_every_compare_the_parallel_bench_does_not_check(tmp_path, edit):
    """The split's guard is computed from the rows the parallel bench runs: a compare in the row after a
    load's last shift edge (scan enable falling and an output strobed there, inside the quiet walk) is
    checked by the whole timed replay only, so the guard must count it and the split refuse."""
    from bisect import bisect_left
    loads = [(1, 0, 1), (0, 1, 1), (1, 1, 0), (1, 1, 1)]
    program = _par_long_program(loads, shift_outputs=False)
    if edit is not None:
        for k in range(len(loads)):
            pins = {pin["name"].strip('"'): pin for pin in program["cycles"][4 * k + 1]["pins"]}
            pins["se"]["events"] = [{"event": "U", "time": "'0ns'"}, {"event": "D", "time": f"'{edit}ns'"}]
            pins["y"]["events"] = [{"event": "H", "time": f"'{edit}ns'"}]
    scan = {"controls": PAR_CONTROLS, "shift_value": 1}
    cut = grader.serial_prefix_cycles(program, PAR_CONTROLS, 1)
    orphans = flow_atpg._compares_outside_capture_windows(program, scan, cut)
    ports, _ = grader.top_ports(PAR_NETLIST, "chip")
    _, facts = grader.bench(program, "chip", ports, ["a"], tmp_path / "events.hex")
    nets = grader.scan_chain_nets(PAR_NETLIST, "chip", PAR_LOGIC, "si", "so", ["s0", "s1"])
    plan = grader.parallel_scan_plan(program, PAR_CONTROLS, 1, nets, facts["times_ps"], facts["rows"])
    quiet = [(rd, rf) for rd, rf, _ in (pattern["rows"] for pattern in plan["patterns"])]
    if edit is None:
        assert orphans == 0
    else:
        # the y compares after the opening part (cycles 9 and 13) fall in the bench's quiet walks
        moved = [90000 + 1000 * edit, 130000 + 1000 * edit]
        assert [ps for ps in moved if any(rd <= bisect_left(facts["times_ps"], ps) < rf for rd, rf in quiet)] == moved
        assert orphans == 2


@pytest.mark.parametrize("case", ["pass", "violation", "no delays", "refused", "refused violation"])
def test_parallel_capture_control_row(monkeypatch, tmp_path, case):
    refused = case.startswith("refused")
    violations = ["Timing violation: $setup at 5 (module units), scope=tb.dut.u"] if "violation" in case else []
    control = {"mode": "parallel_scan_load", "patterns": 2, "checks": 12, "sdf_delays_applied": 4,
               "sdf_nonzero_delays": 0 if case == "no delays" else 4, "sdf_errors": 0, "fatal": 0,
               "timing_violation_lines": violations}
    monkeypatch.setattr(grader, "grade", lambda *a, **k: {
        "status": "NOT_MEASURED" if refused else "PASS", "parallel_control": control,
        "detail": "does not match every compare"})
    row, report = flow_atpg._parallel_capture_control(
        (0, "c1", "a.sdf", "typ", tmp_path / "chip.v", [], tmp_path / "p.json", tmp_path / "w", {}, {}, tmp_path,
         "nl", "chip", None))
    expected = {"pass": "PASS", "violation": "FAIL", "no delays": "NOT_MEASURED", "refused": "NOT_MEASURED",
                "refused violation": "FAIL"}[case]
    assert row["status"] == expected and report["status"] == ("NOT_MEASURED" if refused else "PASS")
    if violations:
        assert row["timing_violations"] == 1
        assert row["timing_violation_lines"] == violations


def test_timing_diagnostic_after_interrupted_control(tmp_path, monkeypatch):
    import subprocess

    violation = "Timing violation: setup on clk"
    replies = iter([subprocess.CompletedProcess([], -11, "FAULT_GRADE -1 0 0 0 0 3 ", violation),
                    subprocess.CompletedProcess([], 0, "FAULT_GRADE -1 0 0 0 0 4 0\n", "")])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: next(replies))
    bench = {"binary": "grade_parallel.vvp", "prefix": "parallel"}
    grader._run_vvp_span("vvp", tmp_path, (-1, -1), bench, [], [])
    assert (tmp_path / "parallel_-1_-1.log").read_text().splitlines() == [
        "FAULT_GRADE -1 0 0 0 0 3 ", violation, "FAULT_GRADE -1 0 0 0 0 4 0"]


def test_step98_sequence_runs_on_with_the_split_active(tmp_path, monkeypatch):
    """Step 98's own sequence after the split, in the same run folder: the real split, then the real
    scan-mode power reader, the real fault grade's file search and grading, the good-machine count
    and the export scan (native simulators replaced)."""
    import atpg_pattern_replay
    from librelane_plugins.librelane_plugin_vibeic import TestPatternReplay
    corners = ("c1", "c2")
    netlist = _mock_split_tools(tmp_path, monkeypatch, {corner: _control_row(corner) for corner in corners},
                                [{"name": "Icarus.STILReplay", "corner": corner, "status": "PASS"} for corner in corners])
    program = _par_long_program([(1, 0, 1), (0, 1, 1), (1, 1, 0)], shift_outputs=False)
    readbacks = {}

    def manifest(project, directory, *, state, config):
        for model in ("stuck_at", "transition"):
            folder = directory / model / "serial" / f"native_{model}_serial_readback"
            folder.mkdir(parents=True)
            (folder / "native_stil_expanded.json").write_text(json.dumps(program))
            (folder / "stil_roundtrip.json").write_text(json.dumps({"model": model, "form": "serial_scan_protocol"}))
            readbacks[model] = folder / "native_stil_expanded.json"
        (directory / "pattern_replay.json").write_text("{}")
        return directory / "pattern_replay.json", [], ""

    def replay(step, views):
        (Path(step.step_dir) / "pattern_replay_results.json").write_text(json.dumps({"good_machine_errors": 0}))
        return None, {}
    graded = []

    def grade(netlist_path, top, models, expanded, work, **kwargs):
        graded.append((kwargs["model"], Path(expanded)))
        return {"status": "PASS", "faults": 2, "detected": 1, "possibly_detected": 0, "fault_coverage_pct": 50.0,
                "gross_delay_ps": 36000, "not_modeled_sites": [], "fault_free": {"exit": 0, "checks": 40, "mismatches": 0},
                "fault_simulation": {"mode": "serial", "why": "test"},
                "classes": {"detected": ["g.Z sa1" if kwargs["model"] == "stuck_at" else "g.Z str"], "possibly_detected": [],
                            "undetected": ["g.Z sa0" if kwargs["model"] == "stuck_at" else "g.Z stf"], "not_modeled": []}}
    monkeypatch.setattr(flow_atpg, "_functional_production", lambda project: False)
    monkeypatch.setattr(flow_atpg, "_native_pattern_manifest", manifest)
    monkeypatch.setattr(TestPatternReplay, "run", replay)
    monkeypatch.setattr(atpg_pattern_replay, "_context", lambda project, state, config: None)
    monkeypatch.setattr(flow_atpg, "_parallel_scan_controls",
                        lambda project, state, config: {"controls": PAR_CONTROLS, "shift_value": 1})
    monkeypatch.setattr(grader, "grade", grade)
    monkeypatch.setattr(grader, "structural_classes", lambda text, top, faults, logic, chain: {f: None for f in faults})
    monkeypatch.delenv(flow_atpg.TIMED_REPLAY_OPTION, raising=False)
    result = flow_atpg._final_patterns(tmp_path, tmp_path / "step", state={"nl": str(netlist), "sdf": {
        corner: f"{corner}.sdf" for corner in corners}}, config={"DESIGN_NAME": "chip"})
    metrics = result["metrics"]
    assert metrics["stil_timed_replay_transition_mode"] == "opening_serial_plus_parallel_capture", result["detail"]
    assert metrics["stil_timed_replay_stuck_at_mode"] == "whole_serial"
    # the fault grade found exactly the readback program of each model, not the split's opening part
    assert graded == [("stuck_at", readbacks["stuck_at"]), ("transition", readbacks["transition"])]
    split_files = list((readbacks["transition"].parent.parent / "timed_replay_transition").rglob("*"))
    assert split_files and not [f for f in split_files if f.name in ("native_stil_expanded.json", "stil_roundtrip.json")
                                or f.suffix == ".stil"]
    assert metrics["production_test_transition_fault_free_mismatches"] == 0
    assert metrics["final_pattern_good_machine_errors"] == 0
    assert "Not replayed with timing" in result["detail"]


def test_serial_soft_error_needs_a_compare_besides_the_hard_hit():
    facts = {"rows": 2, "row_checks": [0, 1, 2]}
    # The soft flag covers both walks. A prior soft compare on either walk suffices.
    for first, last, valid in [(1, 1, False), (2, 1, True), (1, 2, True)]:
        log = (f"FAULT_GRADE 0 1 1 1 {first} {last} {last}\n"
               f"STIL_TIMED_REPLAY rows={last} checks={last} errors={last}\n")
        assert grader._scan_walk(grader._GRADE_RE.findall(log), log, {"prefix": "vvp"}, facts) is valid


@pytest.mark.parametrize("stage,damage,expected", [
    ("parallel", "clean", "PASS"), ("parallel", "blank", "PASS"),
    ("parallel", "retry", "FAIL"), ("parallel", "cut", "FAIL"),
    ("parallel", "less", "NOT_MEASURED"), ("parallel", "bad-hit", "NOT_MEASURED"),
    ("serial_whole", "early", "PASS"), ("serial_whole", "different", "PASS"),
    ("serial_whole", "one-bit", "NOT_MEASURED"), ("serial_whole", "two-bit", "PASS"),
    ("serial_whole", "prior-soft", "PASS"),
    ("serial_whole", "clock", "NOT_MEASURED"), ("serial_whole", "short-hit", "NOT_MEASURED"),
    ("serial_whole", "last-clock", "NOT_MEASURED"), ("serial_whole", "missing-end", "NOT_MEASURED"),
    ("serial_prefix", "short-walk", "NOT_MEASURED"), ("serial_prefix", "early", "PASS"),
    *[(part, damage, status) for part in ("serial_prefix", "serial_whole")
      for damage, status in (("retry", "FAIL"), ("cut", "FAIL"), ("corrupt-count", "FAIL"),
                             ("blank", "PASS"), ("less", "NOT_MEASURED"), ("short-retry", "NOT_MEASURED"),
                             ("missing", "NOT_MEASURED"), ("stale", "NOT_MEASURED"), ("short", "NOT_MEASURED"))],
])
def test_serial_shift_replay(tmp_path, monkeypatch, stage, damage, expected):
    """Use both real scan benches. Only the simulator responses are scripted."""
    import subprocess
    import flow_native_adapters

    scan = {"controls": PAR_CONTROLS, "shift_value": 1}
    monkeypatch.setattr(flow_atpg, "_parallel_scan_controls", lambda *_: scan)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *_: ())
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda **_: 1)
    monkeypatch.setattr(grader, "liberty_logic", lambda *_: CONE_LOGIC)
    monkeypatch.setattr(grader, "transition_netlist", lambda text, *_, **__: (text, []))
    monkeypatch.setattr(grader, "structural_classes", lambda text, top, names, *_: dict.fromkeys(names))
    net = tmp_path / "chip.v"
    net.write_text(PAR_NETLIST)
    folder = tmp_path / "transition/serial/readback"
    folder.mkdir(parents=True)
    program = _par_program()
    # A masked output during load supplies two readback strobes per initialization.
    program["cycles"][0]["pins"][-2] = _pin("so", "X", ("X", "'2ns'"))
    (folder / "native_stil_expanded.json").write_text(json.dumps(program))
    (folder / "stil_roundtrip.json").write_text(json.dumps(dict(model="transition", form="serial_scan_protocol")))
    attempts, selected = [], []

    def respond(cmd, **kwargs):
        if cmd[0] == "iverilog":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        assert cmd[0] == "vvp"
        binary = Path(cmd[2])
        work = binary.parent
        parallel = binary.name == "grade_parallel.vvp"
        part = "parallel" if parallel else work.name
        tb = work / ("parallel_fault_grade_tb.v" if parallel else "production_fault_grade_tb.v")
        end = f"{tb}:{tb.read_text().splitlines().index('$finish;') + 1}: $finish called at 1 (1ps)\n"
        i = int(cmd[3].split("=")[1])
        active = stage == part
        prefix = part == "serial_prefix"
        rows, checks = (23, 8) if prefix else (35, 12)
        if i == -1:
            if active:
                attempts.append(part)
            count = (12 if parallel else checks + 4) - int(active and damage == "less")
            first = 0 if parallel else rows
            line = f"FAULT_GRADE -1 0 0 0 {first} {count} 0\n"
            if not parallel:
                line += f"STIL_TIMED_REPLAY rows={rows+28} checks={count} errors=0\n"
            if active and len(attempts) == 1:
                if damage == "missing":
                    raise FileNotFoundError
                if damage == "stale":
                    (work / "vvp_-1_-1.log").write_text(line + end)
                    line = end = ""
                if damage in ("cut", "retry", "corrupt-count"):
                    error = "STIL_REPLAY_MISMATCH row=8 pin=4 expected=0 actual=1 time="
                    if damage == "corrupt-count":
                        line = error + "12\n" + line
                    else:
                        return subprocess.CompletedProcess(cmd, -11, error + ("12\n" if damage == "retry" else ""), "")
                if damage in ("blank", "short-retry"):
                    return subprocess.CompletedProcess(cmd, -11, "" if damage == "blank" else
                                                       f"FAULT_GRADE -1 0 0 0 {rows-1} {count} ", "")
        elif parallel:
            # Leave just one scan input fault for serial grading.
            line = ("FAULT_GRADE 14 0 0 0 0 12 0\n" if i == 14 else
                    f"FAULT_GRADE {i} 1 1 0 {8 if damage == 'bad-hit' else 9} 2 1\n")
        else:
            selected.append((part, i))
            assert i == 14
            hit = int(not prefix or (active and damage == "early"))
            first = last = (19 if prefix else 33) if hit else rows
            if active and damage in ("early", "different"):
                first = 15 if prefix else 25
                if damage == "early":
                    last, checks = first, 5 if prefix else 10
            if active and damage in ("clock", "short-walk"):
                first -= 1
            if active and damage == "last-clock":
                last += 1
            checks -= int(active and damage == "short-hit")
            if active and damage == "one-bit":
                first = 25  # Two compares on the first walk, only one at the final stop.
            if active and damage == "two-bit":
                last, checks = 25, 10
            soft = int(active and damage == "prior-soft")
            errors = 2 if active and damage in ("one-bit", "two-bit", "prior-soft") else hit
            line = f"FAULT_GRADE {i} {hit} {hit} {soft} {first} {checks} {errors}\n"
            if not (active and damage == "missing-end"):
                line += f"STIL_TIMED_REPLAY rows={last} checks={checks} errors={errors}\n"
            if active and damage == "short":
                line = ""
        return subprocess.CompletedProcess(cmd, 0, line + end, "")

    monkeypatch.setattr(grader.subprocess, "run", respond)
    metrics, steps, _ = flow_atpg._production_test_grading(
        tmp_path, tmp_path, state={"nl": str(net)}, config={"DESIGN_NAME": "chip"})
    assert steps[0]["status"] == expected, steps
    for mode in ("whole_serial", "opening_serial_plus_parallel_capture"):
        result = dict(metrics, final_pattern_good_machine_errors=0)
        flow_atpg._good_machine_errors(result, {"stil_timed_replay_transition_mode": mode}, [])
        if expected == "FAIL":
            assert result["final_pattern_good_machine_errors"] == 1
        elif damage in ("less", "short-retry", "missing", "stale"):
            assert "final_pattern_good_machine_errors" not in result
    if expected != "PASS":
        assert "production_test_transition_coverage_lower" not in metrics
        if stage != "serial_whole":
            assert ("serial_whole", 14) not in selected
    else:
        assert metrics["production_test_transition_detected"] == metrics["production_test_transition_faults"] == 42
        assert metrics["production_test_transition_coverage_lower"] == 100
        assert selected == [("serial_prefix", 14)] + ([] if stage == "serial_prefix" and damage == "early"
                                                      else [("serial_whole", 14)])


@pytest.mark.parametrize("damage,expected", [("cut", "FAIL"), ("short", "NOT_MEASURED"), ("blank", "PASS")])
def test_scan_control_fallback_keeps_observations(tmp_path, monkeypatch, damage, expected):
    import subprocess

    net, program = tmp_path / "chip.v", tmp_path / "program.json"
    net.write_text(PAR_NETLIST)
    program.write_text(json.dumps(_par_long_program([(1, 0, 1), (0, 1, 1), (1, 1, 0), (1, 1, 1)] * 2)))
    work = tmp_path / "grade"

    def reply(cmd, **kwargs):
        if cmd[0] == "iverilog":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        assert cmd[0] == "vvp"
        if "+CONTROL_ID=0" in cmd:
            out = {"cut": "STIL_REPLAY_MISMATCH row=8 pin=4 expected=0 actual=1 time=",
                   "short": "FAULT_GRADE -1 0 0 0 63 28 ", "blank": ""}[damage]
            return subprocess.CompletedProcess(cmd, -11, out, "")
        chunk = "+CONTROL_ID=1" in cmd
        tb = work / ("serial_control_tb.v" if chunk else "production_fault_grade_tb.v")
        count = 36 if chunk else 64
        out = (f"FAULT_GRADE -1 0 0 0 118 {count} 0\nSTIL_TIMED_REPLAY rows=142 checks={count} errors=0\n"
               f"{tb}:{tb.read_text().splitlines().index('$finish;') + 1}: $finish called at 1 (1ps)\n")
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(grader.subprocess, "run", reply)
    report = grader.grade(net, "chip", [], program, work, logic=CONE_LOGIC, jobs=2, golden_only=True,
                          parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1}, exact_reductions=False)
    assert report["serial_control_fallback"]
    assert report["status"] == expected


@pytest.mark.parametrize("decision", ["skip", "replay", "none"])
def test_whole_program_replay_is_skipped_only_for_faults_the_decision_names(tmp_path, monkeypatch, decision):
    (tmp_path / "chip.v").write_text(PAR_NETLIST)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))
    _, sites = grader.fault_sites(PAR_NETLIST, "chip")
    names = [f"{site} {end}" for site in sites for end in ("str", "stf")]
    report = {"model": "transition", "faults": len(names), "fault_coverage_pct": 0.0, "detected": 0,
              "classes": {"detected": [], "possibly_detected": [], "undetected": list(names), "not_modeled": []}}
    subsets, seen = [], []

    def grade(*args, **kwargs):
        subsets.append(kwargs["fault_subset"])
        return {"status": "PASS", "classes": {"detected": [], "possibly_detected": [], "undetected": []}}

    def decided(classes, not_graded):
        seen.append((len(classes["detected"]), list(not_graded)))
        return (list(not_graded), "already decided") if decision == "skip" else ([], None)
    monkeypatch.setattr(grader, "grade", grade)
    out = grader.serial_prefix_regrade(report, tmp_path / "chip.v", "chip", [], tmp_path / "chip.json", tmp_path / "w",
                                       {"controls": PAR_CONTROLS, "shift_value": 1}, whole_directory=tmp_path / "whole",
                                       logic=CONE_LOGIC, model="transition", delay_ps=15000,
                                       **({} if decision == "none" else {"whole_decided": decided}))
    shift = subsets[0]
    if decision == "skip":
        # Only the prefix ran; the named faults stay not graded on the whole program, with the reason.
        assert len(subsets) == 1 and seen == [(0, sorted(names[f] for f in shift))]
        assert out["serial_whole_regrade"] == {"faults": 0, "detected": 0, "skipped": len(shift),
                                               "skipped_why": "already decided", "status": "PASS"}
        assert out["not_graded_on_serial_program"] == len(shift)
    else:
        # Undecided or no decision: every remaining shift fault is replayed on the whole program, as before.
        assert subsets == [shift, shift] and out["not_graded_on_serial_program"] == 0
        assert "skipped" not in out["serial_whole_regrade"]


def _decide(monkeypatch, verdicts, target, total=10):
    import flow_atpg

    monkeypatch.setattr(grader, "structural_classes", lambda text, top, faults, logic, chain: {
        fault: verdicts.get(fault.rsplit(" ", 1)[0], "testable") for fault in faults})
    return flow_atpg._whole_replay_decided(target, total, "", "chip", {}, [])


def test_whole_replay_decision_follows_the_declared_bounds_only(monkeypatch):
    detected = [f"d{i} str" for i in range(6)]
    classes = {"detected": detected, "possibly_detected": [], "undetected": ["a str", "b str", "t str", "u str"],
               "not_modeled": []}
    # 10 faults, 6 detected, t tied (design 1), a b u unclassified: lower 6/9 = 66.7 %.
    decide = _decide(monkeypatch, {"t": "tied"}, 60)
    skipped, why = decide(classes, ["a str", "t str"])
    # Decided pass. The tied fault is still replayed, so a contradiction shows exactly as in a full replay.
    assert skipped == ["a str"] and why == f"the lower bound {600 / 9} % already meets the declared 60 % target"
    decide = _decide(monkeypatch, {"t": "tied"}, 90)
    assert decide(classes, ["a str", "t str"]) == ([], None)          # undecided: 66.7 % < 90 % <= 100 % upper
    # Decided fail: with faults outside every class (total 14) even detecting a keeps the upper bound low.
    decide = _decide(monkeypatch, {"t": "tied"}, 90, total=14)
    skipped, why = decide(classes, ["a str"])
    assert skipped == ["a str"] and why == ("with all 1 of them detected the upper bound "
                                            f"{100.0 * 7 / 11} % is still below the declared 90 % target")
    assert decide(classes, ["t str"]) == ([], None)                    # nothing unclassified to skip


def test_whole_replay_decision_needs_a_declared_number(tmp_path, monkeypatch):
    import flow_atpg
    import signoff_inputs

    monkeypatch.setattr(signoff_inputs, "resolve", lambda *a, **k: {"inputs": {"fault_coverage_targets": {
        "value": {"transition": 80, "stuck_at": "none_stated"}, "pending_models": {"path_delay": {}}}}})
    assert flow_atpg._declared_coverage_target(tmp_path, "transition") == 80
    assert flow_atpg._declared_coverage_target(tmp_path, "stuck_at") is None
    assert flow_atpg._declared_coverage_target(tmp_path, "path_delay") is None
    seen = []
    monkeypatch.setattr(grader, "serial_prefix_regrade", lambda report, *a, **options: seen.append(options) or report)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *_: ())
    import flow_native_verification
    monkeypatch.setattr(flow_native_verification, "hierarchy_netlist", lambda work, nl, *_: (nl, ()))
    monkeypatch.setattr(grader, "liberty_logic", lambda *_: {})
    monkeypatch.setattr(grader, "merge_fault_shards", lambda work, paths: {
        "status": "PASS", "faults": 2, "fault_simulation": {"mode": "parallel_scan_load"}, "gross_delay_ps": 15000,
        "classes": {"detected": [], "possibly_detected": [], "undetected": [], "not_modeled": []}})
    monkeypatch.setattr(flow_atpg, "_transition_coverage", lambda report, *_a, **_k: ({}, [], ""))
    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip(); endmodule\n")
    for target in (None, 80):
        flow_atpg._grade_production_set(tmp_path / "x.json", tmp_path / f"w{target}", state={"nl": netlist},
                                        config={"DESIGN_NAME": "chip"}, model="transition", chain=[],
                                        parallel_scan={"controls": {}, "shift_value": 1}, serial_prefix=True,
                                        fault_shards=[], coverage_target=target)
    assert "whole_decided" not in seen[0] and callable(seen[1]["whole_decided"])


def test_skipped_whole_replay_is_disclosed_in_the_row_text():
    import flow_atpg

    metrics = {}
    report = {"not_graded_on_serial_program": 3,
              "serial_prefix_regrade": {"faults": 5, "detected": 1, "regraded": 4, "cycles": 9, "status": "PASS"},
              "serial_whole_regrade": {"faults": 0, "detected": 0, "skipped": 3, "status": "PASS",
                                       "skipped_why": "the lower bound 85.0 % already meets the declared 80 % target"}}
    text = flow_atpg._serial_prefix_note(report, "production_test_transition_", metrics)
    assert metrics["production_test_transition_serial_whole_skipped"] == 3
    assert ("3 unclassified shift faults were not replayed on the original serial program because the declared "
            "target is already decided: the lower bound 85.0 % already meets the declared 80 % target") in text
    assert "upper bound detected" in text and "The original serial program detected" not in text


HELD_NETLIST = PAR_NETLIST.replace("  BUF b0 (.I(so), .Z(y));\n", """  TIE0 t0 (.Z(k));
  AND2 g1 (.A1(k), .A2(q0), .Z(n1));
  OR2 o1 (.A1(so), .A2(n1), .Z(w));
  INV i1 (.I(w), .ZN(m));
  INV i2 (.I(m), .ZN(y));
""")
HELD_MODELS = PAR_MODELS + """module INV (input I, output ZN); assign ZN = ~I; endmodule
module OR2 (input A1, input A2, output Z); assign Z = A1 | A2; endmodule
module TIE0 (output Z); assign Z = 1'b0; endmodule
"""
HELD_LOGIC = {**PAR_LOGIC, "DFF": {"outputs": {"Q"}, "sequential": True},
              "INV": {"outputs": {"ZN"}, "constant_outputs": {}, "buffer_outputs": {}, "inverter_outputs": {"ZN": "I"}},
              "OR2": {"outputs": {"Z"}, "constant_outputs": {}, "buffer_outputs": {}},
              "TIE0": {"outputs": {"Z"}, "constant_outputs": {"Z": 0}, "buffer_outputs": {}}}


def test_equivalence_joins_single_branch_stems_and_buffer_or_inverter_pins_only():
    # y = so through OR2 with a held-0 input and two inverters, as PAR_NETLIST's buffer does.
    _, sites = grader.fault_sites(HELD_NETLIST, "chip")
    name = {fault: f"{sites[fault // 2]} {fault % 2}" for fault in range(2 * len(sites))}

    def classes(through_cells):
        groups, _ = grader.fault_equivalence(HELD_NETLIST, "chip", HELD_LOGIC, sites, through_cells=through_cells)
        found = {}
        for fault, first in enumerate(groups):
            found.setdefault(first, set()).add(name[fault])
        return sorted(sorted(group) for group in found.values() if len(group) > 1)

    stems = [["g0.Z", "s1.D"], ["t0.Z", "g1.A1"], ["g1.Z", "o1.A2"], ["o1.Z", "i1.I"], ["i1.ZN", "i2.I"],
             ["i2.ZN", "y"], ["s1.Q", "so"], ["s0.SI", "si"]]
    pairs = [[f"{one} {edge}", f"{other} {edge}"] for one, other in stems for edge in (0, 1)]
    assert classes(False) == sorted(sorted(group) for group in pairs)
    # Through an inverter the polarity flips: o1.Z v = i1.I v = i1.ZN !v = i2.I !v = i2.ZN v = y v.
    chain = [[f"o1.Z {v}", f"i1.I {v}", f"i1.ZN {1 - v}", f"i2.I {1 - v}", f"i2.ZN {v}", f"y {v}"] for v in (0, 1)]
    rest = [pair for pair in pairs if not pair[0].startswith(("o1.Z", "i1.", "i2."))]
    assert classes(True) == sorted(sorted(group) for group in [*chain, *rest])


THREE_STATE_NETLIST = """module chip (a, e, c, y, z);
  input a;
  input e;
  input c;
  output y;
  output z;
  BUFZ u0 (.I(a), .EN(e), .Z(n0));
  AND2 g0 (.A1(n0), .A2(c), .Z(y));
  BUF b0 (.I(c), .Z(n1));
  AND2 g1 (.A1(n1), .A2(a), .Z(z));
endmodule
"""
THREE_STATE_LOGIC = {**PAR_LOGIC,
                     "BUFZ": {"outputs": {"Z"}, "constant_outputs": {}, "buffer_outputs": {"Z": "I"},
                              "three_state_inputs": {"EN"}}}


def _classes(netlist, logic, **options):
    _, sites = grader.fault_sites(netlist, "chip")
    groups, _ = grader.fault_equivalence(netlist, "chip", logic, sites, **options)
    found = {}
    for fault, first in enumerate(groups):
        found.setdefault(first, set()).add(f"{sites[fault // 2]} {fault % 2}")
    return sorted(sorted(group) for group in found.values() if len(group) > 1)


def test_buffer_equivalence_skips_three_state_cells():
    # Disabled, BUFZ's output fault drives n0 while its input fault leaves n0 floating: not equivalent.
    found = _classes(THREE_STATE_NETLIST, THREE_STATE_LOGIC, through_cells=True)
    assert ["b0.I 0", "b0.Z 0", "c 0", "g1.A1 0"] not in found          # the plain buffer still joins its stems
    assert any({"b0.I 0", "b0.Z 0"} <= set(group) for group in found)
    assert not any({"u0.I 0", "u0.Z 0"} <= set(group) or {"u0.I 1", "u0.Z 1"} <= set(group) for group in found)


MULTI_OUTPUT_NETLIST = """module chip (a, b, y, w);
  input a;
  input b;
  output y;
  output w;
  HA h0 (.A(a), .B(b), .S(s), .CO(co));
  BUF b0 (.I(s), .Z(y));
  BUF b1 (.I(co), .Z(w));
endmodule
"""
MULTI_OUTPUT_LOGIC = {**PAR_LOGIC, "HA": {"outputs": {"S", "CO"}, "constant_outputs": {}, "buffer_outputs": {}}}


def test_stem_equivalence_for_stuck_at_needs_a_single_output_cell():
    # A model of HA may read its own S port to compute CO; a fault forced on that port is then not its branch's.
    stuck = _classes(MULTI_OUTPUT_NETLIST, MULTI_OUTPUT_LOGIC, through_cells=False, stuck_at=True)
    assert not any(any(name.startswith(("h0.S ", "h0.CO ")) for name in group) for group in stuck)
    assert ["b0.Z 0", "y 0"] in stuck                                  # a single-output stem still joins
    transition = _classes(MULTI_OUTPUT_NETLIST, MULTI_OUTPUT_LOGIC, through_cells=False)
    assert ["b0.I 0", "h0.S 0"] in transition and ["b1.I 1", "h0.CO 1"] in transition


def test_a_later_detection_leaves_the_not_excited_list():
    report = {"not_excited": {"label": grader.NOT_EXCITED_LABEL, "faults": 3, "sources": []},
              "not_excited_fault_ids": [2, 5, 9], "not_excited_faults": ["a sa0", "b sa1", "c sa0"]}
    grader._drop_contradicted_not_excited(report, {"b sa1", "x sa0"})
    assert report["not_excited_fault_ids"] == [2, 9] and report["not_excited_faults"] == ["a sa0", "c sa0"]
    assert report["not_excited_contradicted"] == ["b sa1"] and report["not_excited"]["faults"] == 2
    untouched = {"not_excited_fault_ids": [1], "not_excited_faults": ["a sa0"]}
    assert grader._drop_contradicted_not_excited(dict(untouched), {"x sa0"}) == untouched


def test_every_not_excited_source_books_into_one_field():
    report = grader.book_not_excited({}, [4, 1], source="static held pins", rule="held")
    grader.book_not_excited(report, [], source="monitored fault-free control", why="no monitor")
    grader.book_not_excited(report, [1, 7], source="monitored fault-free control")
    assert report["not_excited_fault_ids"] == [1, 4, 7]
    assert report["not_excited"]["label"] == grader.NOT_EXCITED_LABEL and report["not_excited"]["faults"] == 3
    assert [(entry["source"], entry["applied"], entry.get("faults")) for entry in report["not_excited"]["sources"]] == [
        ("static held pins", True, 2), ("monitored fault-free control", False, None),
        ("monitored fault-free control", True, 2)]


def test_not_excited_reads_changes_for_transitions_and_held_values_for_stuck_at():
    # bits: changed to 1, changed to 0, held X/Z, held 1, held 0
    selections = [("__pin_0", [0]), ("__pin_1", [1, 2]), ("__pin_2", [2])]
    assert grader.not_excited_faults("transition", ["a", "b", "c"], selections, [0b00001, 0b10011, 0b01001]) == [0, 1, 3]
    assert grader.not_excited_faults("transition", ["a"], [("__pin_0", [0])], [0b00100]) == []
    assert grader.not_excited_faults("stuck_at", ["a", "b", "c"], None, [0b00001, 0b01011, 0b00100]) == [0]


@pytest.mark.parametrize("model", ["stuck_at", "transition"])
@pytest.mark.parametrize("jobs", [1, 4])
def test_exact_reductions_change_no_verdict(tmp_path, model, jobs):
    import shutil
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    loads = [(1, 0, 1), (0, 1, 1), (1, 1, 0), (1, 1, 1), (0, 0, 1), (1, 0, 0), (0, 1, 0), (1, 1, 1)]
    (tmp_path / "cells.v").write_text(HELD_MODELS)
    (tmp_path / "chip.v").write_text(HELD_NETLIST)
    (tmp_path / "patterns.json").write_text(json.dumps(_par_long_program(loads)))
    reports = {}
    for reduced in (False, True):
        reports[reduced] = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "patterns.json",
                                        tmp_path / str(reduced), jobs=jobs, logic=HELD_LOGIC, model=model,
                                        parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1},
                                        exact_reductions=reduced)
    full, reduced = reports[False], reports[True]
    assert full["status"] == reduced["status"] == "PASS", [(report["status"], report.get("detail"), report.get("fault_free"),
                                                            report.get("fault_free_mismatches"), report.get("not_excited"))
                                                           for report in (full, reduced)]
    assert {name: sorted(faults) for name, faults in reduced["classes"].items()} == {
        name: sorted(faults) for name, faults in full["classes"].items()}
    assert reduced["fault_coverage_pct"] == full["fault_coverage_pct"]
    assert [entry["applied"] for entry in reduced["not_excited"]["sources"]] == [True], reduced["not_excited"]
    held = ([f"{site} {edge}" for site in ("t0.Z", "g1.A1", "g1.Z", "o1.A2") for edge in ("str", "stf")]
            if model == "transition" else [f"{site} sa0" for site in ("t0.Z", "g1.A1", "g1.Z", "o1.A2")])
    assert sorted(reduced["not_excited_faults"]) == sorted(held)
    assert reduced["fault_equivalence"]["copied"] > 0
    assert (any(rule.startswith("buffer and inverter") for rule in reduced["fault_equivalence"]["rules"])
            == (model == "stuck_at"))
    # The fault-free control ran on the grading build; the monitored build matched it in a run of its own.
    assert reduced["not_excited_control"] == {"build": "monitored", "matches_grading_build": True}
    assert reduced["fault_free"] == full["fault_free"]
    work = tmp_path / "True"
    assert (work / "vvp_-1_-1.log").is_file()
    assert (work / ("serial_control_excite_0.log" if jobs > 1 else "excite_-1_-1.log")).is_file()
    if jobs > 1:
        assert reduced.get("serial_control_chunks", 0) > 1, reduced
