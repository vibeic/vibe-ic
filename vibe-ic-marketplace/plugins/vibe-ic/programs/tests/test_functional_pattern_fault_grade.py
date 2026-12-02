"""No scan: the functional suite's chip-pin trace becomes a tester program that Icarus fault-grades."""
import gzip
import json
import shutil

import production_test_fault_grade as grader
import pytest

NETLIST = """module chip (clk, rst, d, q);
  input clk;
  input rst;
  input [1:0] d;
  output q;
  INV i0 (.I(rst), .ZN(rn));
  AND2 g0 (.A1(d[0]), .A2(rn), .Z(n1));
  AND2 g1 (.A1(n1), .A2(d[1]), .Z(n2));
  DFF f0 (.CLK(clk), .D(n2), .Q(q));
endmodule
"""
MODELS = """module INV(input I, output ZN); assign ZN = ~I; endmodule
module AND2(input A1, input A2, output Z); assign Z = A1 & A2; endmodule
module DFF(input CLK, input D, output reg Q); always @(posedge CLK) Q <= D; endmodule
"""
LOGIC = {"INV": {"outputs": {"ZN"}}, "AND2": {"outputs": {"Z"}}, "DFF": {"outputs": {"Q"}}}
SDC = "create_clock -name clk -period 10 [get_ports clk]\nset_output_delay 2 -clock clk [get_ports q]\n"
PORTS = [{"name": "clk", "direction": "input", "left": None, "right": None},
         {"name": "rst", "direction": "input", "left": None, "right": None},
         {"name": "d", "direction": "input", "left": 1, "right": 0},
         {"name": "q", "direction": "output", "left": None, "right": None}]


def _vcd(path, stimulus, *, late_q=False):
    """A zero-delay chip-pin trace (1 ps ticks): clock period 10 ns, inputs 2 ns after each rise."""
    lines = ["$timescale", "  1ps", "$end", "$scope module tb $end", "$scope module dut $end",
             "$var wire 1 ! clk $end", "$var wire 1 \" rst $end", "$var wire 2 # d [1:0] $end",
             "$var wire 1 $ q $end", "$upscope $end", "$upscope $end", "$enddefinitions $end",
             "#0", "0!", "x\"", "bxx #", "x$"]
    q = "x"
    for cycle, (rst, d) in enumerate(stimulus):
        rise = cycle * 10000 + 5000
        if cycle:
            lines += [f"#{rise}", "1!"]
            q = "0" if previous[0] else str(int(previous[1] == "11"))
            lines.append(f"{q}$" if not late_q else "")
            if late_q:
                lines += [f"#{rise + 8000}", f"{q}$"]
        lines += [f"#{rise + 2000}", f"{rst}\"", f"b{d} #", f"#{rise + 5000 if cycle else 10000}", "0!"]
        previous = (rst, d)
    lines.append(f"#{len(stimulus) * 10000 + 5000}")
    with gzip.open(path, "wt") as stream:
        stream.write("\n".join(line for line in lines if line) + "\n")
    return {"vcd": str(path), "scope": "tb/dut"}


STIMULUS = [(1, "00"), (0, "11"), (0, "11"), (0, "10"), (0, "11"), (1, "11"), (0, "00")]


def test_trace_becomes_drive_events_and_one_strobe_per_clock_rise(tmp_path):
    program, facts = grader.functional_program([_vcd(tmp_path / "a.vcd.gz", STIMULUS)], PORTS, SDC, {"clk": 10e-9})
    (cycle,) = program["cycles"]
    pins = {json.loads(pin["name"]): pin["events"] for pin in cycle["pins"]}
    assert set(pins) == {"clk", "rst", "d[0]", "d[1]", "q"} and not program["scan_chains"]
    assert pins["rst"][0] == {"event": "U", "time": "7000ps"}
    assert [event["event"] for event in pins["clk"]][:3] == ["D", "U", "D"]
    # q is compared 8 ns (period - output delay) after every rise; X before the first rise is not compared.
    assert [event["time"] for event in pins["q"]][:2] == ["23000ps", "33000ps"]
    assert facts["strobes"] == len(pins["q"]) == len(STIMULUS) - 1 and facts["masked_strobes"] == 0


def test_an_output_changing_at_its_strobe_is_not_compared(tmp_path):
    _, facts = grader.functional_program([_vcd(tmp_path / "a.vcd.gz", STIMULUS, late_q=True)], PORTS, SDC,
                                         {"clk": 10e-9})
    with pytest.raises(ValueError, match="no output compare"):
        grader.functional_program([_vcd(tmp_path / "b.vcd.gz", STIMULUS[:1])], PORTS, SDC, {"clk": 10e-9})
    # Every strobe where q changes exactly then is dropped; the ones where q holds its value stay.
    assert facts["masked_strobes"] == 5 and facts["strobes"] + facts["masked_strobes"] == len(STIMULUS) - 1


@pytest.mark.parametrize("clocks", [{}, {"clk": 10e-9, "rst": 10e-9}])
def test_the_program_needs_exactly_one_declared_clock(tmp_path, clocks):
    with pytest.raises(ValueError, match="one declared port clock"):
        grader.functional_program([_vcd(tmp_path / "a.vcd.gz", STIMULUS)], PORTS, SDC, clocks)


def test_functional_program_is_fault_graded_fresh_in_icarus(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(MODELS)
    (tmp_path / "chip.v").write_text(NETLIST)
    traces = [_vcd(tmp_path / "a.vcd.gz", STIMULUS), _vcd(tmp_path / "b.vcd.gz", STIMULUS[:3])]
    program, facts = grader.functional_program(traces, PORTS, SDC, {"clk": 10e-9})
    expanded = tmp_path / "program.json"
    expanded.write_text(json.dumps(program))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], expanded, tmp_path / "work",
                          jobs=2, logic=LOGIC, fresh=True)
    assert report["compile_exit"] == 0, (tmp_path / "work/compile.log").read_text()
    assert report["status"] == "PASS" and report["fresh_replay"] is True
    assert report["fault_free"] == {"exit": 0, "checks": facts["strobes"], "mismatches": 0}
    assert report["ungraded_faults"] == 0 and sum(map(len, report["classes"].values())) == report["faults"]
    detected = set(report["classes"]["detected"])
    assert {"q sa0", "q sa1", "g1.A2 sa0", "g0.A1 sa0", "i0.ZN sa0"} <= detected
    # The suite never drives d[1]=0 while d[0]=1 and reset is low: g1.A2 stuck-at-1 is a real escape.
    assert "g1.A2 sa1" not in detected
    # A detection stops its simulation at the first hard mismatch.
    log = (tmp_path / "work/vvp_0_0.log").read_text()
    assert "FAULT_GRADE 0 " in log


def test_a_suite_whose_trace_disagrees_with_the_netlist_grades_nothing_in_icarus(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    (tmp_path / "cells.v").write_text(MODELS.replace("Q <= D", "Q <= ~D"))
    (tmp_path / "chip.v").write_text(NETLIST)
    program, _ = grader.functional_program([_vcd(tmp_path / "a.vcd.gz", STIMULUS)], PORTS, SDC, {"clk": 10e-9})
    (tmp_path / "program.json").write_text(json.dumps(program))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "program.json",
                          tmp_path / "work", jobs=2, logic=LOGIC, fresh=True)
    assert report["status"] == "FAIL" and "classes" not in report


_FF = {"sequential": True, "latch": False, "clock_inputs": {"CLK"}, "inouts": set()}
SEQ_LOGIC = {"BUF": {"outputs": {"Z"}, "reads": {"Z": {"I"}}, "inouts": set()},
             "AND2": {"outputs": {"Z"}, "reads": {"Z": {"A1", "A2"}}, "inouts": set()},
             "TIEH": {"outputs": {"Z"}, "reads": {"Z": set()}, "constant_outputs": {"Z": 1}, "inouts": set()},
             "DFF": {"outputs": {"Q"}, "reads": {"Q": {"CLK", "D"}}, **_FF},
             "DFFR": {"outputs": {"Q"}, "reads": {"Q": {"CLK", "D", "RN"}}, **_FF, "asynchronous_inputs": {"RN"}},
             # bidirectional pad: Y = IE & PAD, PAD = A when OE
             "BI": {"outputs": {"PAD", "Y"}, "reads": {"PAD": {"A", "OE"}, "Y": {"IE"}}, "inouts": {"PAD"},
                    "three_state_inputs": {"OE"}},
             "LAT": {"outputs": {"Q"}, "reads": {"Q": {"E", "D"}}, "sequential": True, "latch": True,
                     "clock_inputs": set(), "inouts": set()},
             "ICG": {"outputs": {"Q"}, "reads": {"Q": {"E", "CLK"}}, "sequential": True, "latch": False,
                     "statetable": True, "clock_inputs": set(), "inouts": set()},
             "MACRO": {"outputs": {"Q"}, "reads": {"Q": set()}, "inouts": set()}}


def _seq(out_logic, flop="DFF f0 (.CLK(ck), .D(d), .Q(n));"):
    return ("module chip (clk, d, a, q);\n  input clk;\n  input d;\n  input a;\n  output q;\n"
            f"  BUF cb (.I(clk), .Z(ck));\n  {flop}\n  {out_logic}\nendmodule\n")


def _program(values):
    events = [{"event": "H" if value else "L", "time": f"{10 * (index + 1)}ns"} for index, value in enumerate(values)]
    return {"signals": [{"name": '"q"', "role": "Out"}],
            "cycles": [{"period": "100ns", "pins": [{"name": '"q"', "events": events}]}]}


CLOCK_FAULTS = ["clk sa0", "cb.I sa1", "cb.Z sa0", "f0.CLK sa1"]


def test_a_held_clock_against_both_strobed_values_is_a_certain_mismatch():
    netlist = _seq("BUF ob (.I(n), .Z(q));")
    found = grader.clock_blocked_detections(netlist, "chip", CLOCK_FAULTS, SEQ_LOGIC, _program([0, 1, 1]))
    assert set(found) == set(CLOCK_FAULTS)
    assert found["f0.CLK sa1"] == {"pin": "q", "strobes": [[10000, 0], [20000, 1]]}


@pytest.mark.parametrize("netlist,values", [
    (_seq("AND2 og (.A1(n), .A2(a), .Z(q));"), [0, 1]),                     # a toggling input reaches q
    (_seq("BUF ob (.I(n), .Z(q));"), [1, 1]),                               # q is only compared at 1
    (_seq("BUF ob (.I(n), .Z(q));", "DFFR f0 (.CLK(ck), .D(d), .RN(a), .Q(n));"), [0, 1]),   # a reset can move it
])
def test_a_faulty_value_that_could_vary_stays_possibly_detected(netlist, values):
    assert grader.clock_blocked_detections(netlist, "chip", CLOCK_FAULTS, SEQ_LOGIC, _program(values)) == {}


def test_only_the_fault_that_holds_the_cone_clock_is_upgraded():
    # f0 is clocked by input a: faults on the clk tree do not hold it; its own stuck clock pin does.
    netlist = _seq("BUF ob (.I(n), .Z(q));", "DFF f0 (.CLK(a), .D(d), .Q(n));")
    found = grader.clock_blocked_detections(netlist, "chip", CLOCK_FAULTS, SEQ_LOGIC, _program([0, 1]))
    assert set(found) == {"f0.CLK sa1"}


FRAME_SDC = SDC + "set_input_delay 2 -clock clk [get_ports {rst d}]\n"
PLAN = [{"pin": "q", "kind": "VOH", "statement": '"q" "VOH"', "drive": 1},
        {"pin": "q", "kind": "VOL", "statement": '"q" "VOL"', "drive": 0},
        {"pin": "rst", "kind": "IIL", "statement": '"rst" "IIL"', "level": 0}]


def test_pad_parametric_plan_becomes_clocked_frames_without_a_chain(tmp_path):
    data, facts = grader.functional_parametric_frames([_vcd(tmp_path / "a.vcd.gz", STIMULUS)], PORTS, FRAME_SDC,
                                                      {"clk": 10e-9}, PLAN)
    lines = data.splitlines()
    assert lines[:4] == ["10ns", "2ns", "8ns", 'C\t"clk"\t0ns\t5ns']
    assert "S" not in [line.split("\t")[0] for line in lines]
    frames = [line for line in lines if line.startswith("F\t")]
    # q is low after the first rising edge (frame 1) and high after the second (frame 2); VOL/VOH follow them.
    assert lines.index('M\t"q" "VOL"') == lines.index(frames[1]) + 1
    assert lines.index('M\t"q" "VOH"') == lines.index(frames[2]) + 1
    assert frames[-1].startswith("F\t0") and lines[-1] == 'M\t"rst" "IIL"'
    assert facts["parametric_measurements"] == 3 and not facts["parametric_unproduced"]


def test_inputs_off_the_declared_arrival_write_no_frames(tmp_path):
    with pytest.raises(ValueError, match="declared input arrival"):
        grader.functional_parametric_frames([_vcd(tmp_path / "a.vcd.gz", STIMULUS)],
                                            PORTS, SDC + "set_input_delay 3 -clock clk [get_ports {rst d}]\n",
                                            {"clk": 10e-9}, PLAN)


def _two_inputs(body, ports="input a;\n  input b;", faults=("x.I sa0", "g.A1 sa0")):
    netlist = f"module chip (a, b, e, d, clk, q);\n  {ports}\n  input e;\n  input d;\n  input clk;\n  output q;\n{body}\nendmodule\n"
    return grader.clock_blocked_detections(netlist, "chip", list(faults), SEQ_LOGIC, _program([0, 1]))


@pytest.mark.parametrize("ports,body,faults", [
    # a bidirectional input pad reads its PAD: q follows the chip inputs behind it
    ("inout a;\n  inout b;", "  TIEH t (.Z(one));\n  BI pa (.PAD(a), .IE(one), .Y(ya));\n"
     "  BI pb (.PAD(b), .IE(one), .Y(yb));\n  AND2 g (.A1(ya), .A2(yb), .Z(q));\n  BUF x (.I(zz), .Z(zzz));",
     ("x.I sa0", "g.A1 sa0")),
    # a latch whose enable is held active is transparent
    ("input a;\n  input b;", "  LAT l (.E(e), .D(d), .Q(n));\n  BUF o (.I(n), .Z(q));", ("e sa1", "l.E sa1")),
    # a clock gate (statetable) in the cone has no edge-triggered clock to hold
    ("input a;\n  input b;", "  ICG c (.E(e), .CLK(clk), .Q(q));", ("clk sa0", "c.CLK sa0")),
    # an output whose read pins are unknown is not a constant
    ("input a;\n  input b;", "  MACRO m (.Q(n));\n  BUF o (.I(n), .Z(q));", ("clk sa0",)),
    # a flop with no identified clock pin
    ("input a;\n  input b;", "  LAT l (.E(e), .D(d), .Q(n));\n  BUF o (.I(n), .Z(q));", ("e sa0",)),
    # the fault can disable the output driver: P floats, it does not hold a level
    ("input a;\n  input b;", "  TIEH t (.Z(one));\n  DFF f0 (.CLK(clk), .D(d), .Q(n));\n"
     "  BI po (.A(n), .OE(oe), .IE(one), .PAD(q), .Y(yq));\n  BUF eb (.I(clk), .Z(oe));", ("clk sa0",)),
    # a multiply driven net
    ("input a;\n  input b;", "  TIEH t (.Z(one));\n  DFF f0 (.CLK(clk), .D(d), .Q(q));\n  BUF o2 (.I(a), .Z(q));",
     ("clk sa0",)),
])
def test_review_counterexamples_stay_possibly_detected(ports, body, faults):
    assert _two_inputs(body, ports, faults) == {}


def test_a_held_clock_behind_an_enabled_bidirectional_driver_is_detected():
    found = _two_inputs("  TIEH t (.Z(one));\n  DFF f0 (.CLK(clk), .D(d), .Q(n));\n"
                        "  BI po (.A(n), .OE(one), .IE(one), .PAD(q), .Y(yq));", faults=("clk sa0", "f0.CLK sa1"))
    assert set(found) == {"clk sa0", "f0.CLK sa1"}


LIBERTY = """library (toy) {
  cell (dff) { ff (IQ, IQN) { clocked_on : "CLK"; next_state : "D"; }
    pin (CLK) { direction : input; } pin (D) { direction : input; } pin (Q) { direction : output; function : "IQ"; } }
  cell (lat) { latch (IQ, IQN) { enable : "E"; data_in : "D"; }
    pin (E) { direction : input; } pin (D) { direction : input; } pin (Q) { direction : output; function : "IQ"; } }
  cell (bi) { pin (A) { direction : input; } pin (OE) { direction : input; } pin (IE) { direction : input; }
    pin (PAD) { direction : inout; function : "A"; three_state : "!OE"; }
    pin (Y) { direction : output; function : "(IE * PAD)"; } }
}
"""


def test_liberty_facts_name_clocks_latches_bidirectional_and_enable_pins(tmp_path):
    pytest.importorskip("libparse")
    (tmp_path / "toy.lib").write_text(LIBERTY)
    logic = grader.liberty_logic([tmp_path / "toy.lib"])
    assert logic["dff"]["sequential"] and logic["dff"]["latch"] is False and logic["dff"]["clock_inputs"] == {"CLK"}
    assert logic["lat"]["latch"] is True and logic["lat"]["clock_inputs"] == set()
    assert logic["bi"]["inouts"] == {"PAD"} and logic["bi"]["three_state_inputs"] == {"OE"}
    assert logic["bi"]["sequential"] is False


def test_an_output_value_first_reached_in_a_later_bench_takes_the_benches_in_order(tmp_path):
    low_only = [(1, "00"), (0, "00"), (0, "10")]
    traces = [_vcd(tmp_path / "a.vcd.gz", low_only), _vcd(tmp_path / "b.vcd.gz", STIMULUS)]
    data, facts = grader.functional_parametric_frames(traces, PORTS, FRAME_SDC, {"clk": 10e-9}, PLAN)
    frames = [line for line in data.splitlines() if line.startswith("F\t")]
    assert not facts["parametric_unproduced"]
    # the first bench never drives q high: VOH follows a frame of the second bench
    assert data.index('M\t"q" "VOH"') > data.index(frames[len(low_only) + 1])


def test_a_held_clock_freezes_exactly_the_flops_it_clocks():
    two = _seq("AND2 og (.A1(n), .A2(m), .Z(q));\n  DFF f1 (.CLK(ck), .D(a), .Q(m));")
    assert grader.held_clock_flops(two, "chip", CLOCK_FAULTS, SEQ_LOGIC) == {
        "clk sa0": [["f0", "Q"], ["f1", "Q"]], "cb.I sa1": [["f0", "Q"], ["f1", "Q"]],
        "cb.Z sa0": [["f0", "Q"], ["f1", "Q"]], "f0.CLK sa1": [["f0", "Q"]]}
    # a set/reset can move the flop; a fault on a data pin or on the flop's own output freezes nothing
    reset = _seq("BUF ob (.I(n), .Z(q));", "DFFR f0 (.CLK(ck), .D(d), .RN(a), .Q(n));")
    assert grader.held_clock_flops(reset, "chip", ["clk sa0"], SEQ_LOGIC) == {}
    assert grader.held_clock_flops(two, "chip", ["d sa0", "f0.D sa1", "og.A1 sa0"], SEQ_LOGIC) == {}
    # a clock gated by a data input is not held: the gate output reads two pins
    gated = ("module chip (clk, d, a, q);\n  input clk;\n  input d;\n  input a;\n  output q;\n"
             "  AND2 cg (.A1(clk), .A2(a), .Z(ck));\n  DFF f0 (.CLK(ck), .D(d), .Q(q));\nendmodule\n")
    assert grader.held_clock_flops(gated, "chip", ["clk sa1"], SEQ_LOGIC) == {}



def test_an_unconnected_spare_flop_on_a_tied_clock_does_not_hide_the_frozen_flops():
    # A spare flip-flop whose clock and data are tied and whose output is unconnected is held for every
    # fault. It drives nothing, so it must neither join a frozen set nor cancel the search for the others.
    spare = _seq("BUF ob (.I(n), .Z(q));\n  TIEH ts (.Z(one));\n  DFF spare (.CLK(one), .D(one));")
    assert grader.held_clock_flops(spare, "chip", ["clk sa0", "f0.CLK sa1", "f0.D sa0"], SEQ_LOGIC) == {
        "clk sa0": [["f0", "Q"]], "f0.CLK sa1": [["f0", "Q"]]}
    # the same spare flop with its output driving a net is still a flop the fault freezes
    used = spare.replace(".D(one));", ".D(one), .Q(s));")
    assert grader.held_clock_flops(used, "chip", ["clk sa0"], SEQ_LOGIC) == {"clk sa0": [["f0", "Q"], ["spare", "Q"]]}

def _power_up(tmp_path, stimulus, frozen):
    tmp_path.mkdir()
    (tmp_path / "cells.v").write_text(MODELS)
    (tmp_path / "chip.v").write_text(NETLIST)
    program, _ = grader.functional_program([_vcd(tmp_path / "a.vcd.gz", stimulus)], PORTS, SDC, {"clk": 10e-9})
    expanded = tmp_path / "program.json"
    expanded.write_text(json.dumps(program))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], expanded, tmp_path / "work",
                          jobs=2, logic=LOGIC, fresh=True)
    return grader.power_up_state_detections(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], expanded,
                                            tmp_path / "power_up", frozen, report, logic=LOGIC, jobs=2)


def test_a_frozen_flop_is_detected_only_when_every_power_up_value_mismatches_in_icarus(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    frozen = {"f0.CLK sa0": [["f0", "Q"]], "clk sa1": [["f0", "Q"]]}
    upgraded, refused = _power_up(tmp_path / "both", STIMULUS, frozen)
    # q is strobed at 0 and at 1: a frozen f0 mismatches whichever value it powered up with
    assert set(upgraded) == set(frozen) and not refused
    assert upgraded["f0.CLK sa0"] == {"flops": ["f0.Q"], "states": 2}
    # q is only ever strobed at 0: a flop that powered up at 0 is never seen
    upgraded, refused = _power_up(tmp_path / "low", [(1, "00"), (0, "00"), (0, "01"), (0, "10")], frozen)
    assert upgraded == {} and refused == {fault: "state 0: no hard mismatch" for fault in frozen}



def test_a_frozen_output_that_clocks_another_flop_is_not_enumerated():
    # reviewer counterexample: forcing f0.Q at time zero would be an edge that clocks f1 (buffered) and f2 (inverted)
    logic = {**SEQ_LOGIC, "INV": {"outputs": {"ZN"}, "reads": {"ZN": {"I"}}, "inouts": set()},
             "OR2": {"outputs": {"Z"}, "reads": {"Z": {"A1", "A2"}}, "inouts": set()}}
    derived = ("module chip (clk, d, a, q);\n  input clk; input d; input a; output q;\n"
               "  BUF cb (.I(clk), .Z(ck));\n  DFF f0 (.CLK(ck), .D(d), .Q(n));\n  BUF b1 (.I(n), .Z(c1));\n"
               "  INV i2 (.I(n), .ZN(c2));\n  TIEH t (.Z(one));\n  DFF f1 (.CLK(c1), .D(one), .Q(m1));\n"
               "  DFF f2 (.CLK(c2), .D(one), .Q(m2));\n  OR2 o (.A1(m1), .A2(m2), .Z(q));\nendmodule\n")
    assert grader.held_clock_flops(derived, "chip", ["clk sa0", "f0.CLK sa1"], logic) == {}
    # the same frozen output feeding only data pins is still enumerated
    data = derived.replace(".CLK(c1)", ".CLK(ck)").replace(".CLK(c2)", ".CLK(ck)")
    assert grader.held_clock_flops(data, "chip", ["f0.CLK sa1"], logic) == {"f0.CLK sa1": [["f0", "Q"]]}


def test_more_frozen_outputs_than_the_search_size_are_recorded_and_never_simulated(tmp_path):
    many = [[f"f{index}", "Q"] for index in range(grader.POWER_UP_FLOPS_ENUMERATED + 1)]
    upgraded, refused = grader.power_up_state_detections(
        tmp_path / "missing.v", "chip", [], tmp_path / "missing.json", tmp_path / "work", {"clk sa0": many}, {},
        logic=LOGIC, iverilog="/nonexistent/iverilog", vvp="/nonexistent/vvp")
    assert upgraded == {} and set(refused) == {"clk sa0"}
    assert "more than 10 are not enumerated" in refused["clk sa0"] and not (tmp_path / "work").exists()


def test_a_fault_on_a_set_reset_pin_releases_its_flop_at_the_first_clock_edge():
    reset = _seq("BUF ob (.I(n), .Z(q));", "DFFR f0 (.CLK(ck), .D(d), .RN(a), .Q(n));")
    assert grader.reset_held_flops(reset, "chip", ["f0.RN sa1", "f0.RN sa0", "f0.D sa0", "a sa1", "ob.I sa0"],
                                   SEQ_LOGIC) == {"f0.RN sa1": [["f0", "Q", "CLK"]], "f0.RN sa0": [["f0", "Q", "CLK"]]}
    # a flop without a set/reset, and a latch, are not this case
    assert grader.reset_held_flops(_seq("BUF ob (.I(n), .Z(q));"), "chip", ["f0.CLK sa1"], SEQ_LOGIC) == {}


# A toggle flop with an asynchronous clear: q <= q ^ d[0], cleared while rst is high.
TOGGLE = """module chip (clk, rst, d, q);
  input clk;
  input rst;
  input [1:0] d;
  output q;
  INV i0 (.I(rst), .ZN(rn));
  XOR2 x0 (.A1(q), .A2(d[0]), .Z(nd));
  DFFR f0 (.CLK(clk), .D(nd), .RN(rn), .Q(q));
endmodule
"""
TOGGLE_MODELS = """module INV(input I, output ZN); assign ZN = ~I; endmodule
module XOR2(input A1, input A2, output Z); assign Z = A1 ^ A2; endmodule
module DFFR(input CLK, input D, input RN, output reg Q); always @(posedge CLK or negedge RN) if (!RN) Q <= 1'b0; else Q <= D; endmodule
"""
TOGGLE_LOGIC = {"INV": {"outputs": {"ZN"}, "reads": {"ZN": {"I"}}, "inouts": set()},
                "XOR2": {"outputs": {"Z"}, "reads": {"Z": {"A1", "A2"}}, "inouts": set()},
                "DFFR": {"outputs": {"Q"}, "reads": {"Q": {"CLK", "D", "RN"}}, **_FF, "asynchronous_inputs": {"RN"}}}


def _toggle_vcd(path, stimulus):
    """Chip-pin trace of TOGGLE: inputs 2 ns after each rise; the clear acts when rst rises."""
    lines = ["$timescale", "  1ps", "$end", "$scope module tb $end", "$scope module dut $end",
             "$var wire 1 ! clk $end", "$var wire 1 \" rst $end", "$var wire 2 # d [1:0] $end",
             "$var wire 1 $ q $end", "$upscope $end", "$upscope $end", "$enddefinitions $end",
             "#0", "0!", "x\"", "bxx #", "x$"]
    q, rst, d = "x", None, None
    for cycle, (new_rst, new_d) in enumerate(stimulus):
        rise = cycle * 10000 + 5000
        if cycle:
            lines += [f"#{rise}", "1!"]
            if rst == 0:
                q = "x" if q == "x" else str(int(q) ^ int(d[1]))
                lines.append(f"{q}$")
        lines += [f"#{rise + 2000}", f"{new_rst}\"", f"b{new_d} #"]
        if new_rst == 1:
            q = "0"
            lines.append("0$")
        lines += [f"#{rise + 5000 if cycle else 10000}", "0!"]
        rst, d = new_rst, new_d
    lines.append(f"#{len(stimulus) * 10000 + 5000}")
    with gzip.open(path, "wt") as stream:
        stream.write("\n".join(lines) + "\n")
    return {"vcd": str(path), "scope": "tb/dut"}


def test_a_flop_kept_out_of_reset_is_graded_at_each_power_up_value_in_icarus(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    ports = [{"name": "clk", "direction": "input", "left": None, "right": None},
             {"name": "rst", "direction": "input", "left": None, "right": None},
             {"name": "d", "direction": "input", "left": 1, "right": 0},
             {"name": "q", "direction": "output", "left": None, "right": None}]

    def grade(name, stimulus):
        work = tmp_path / name
        work.mkdir()
        (work / "cells.v").write_text(TOGGLE_MODELS)
        (work / "chip.v").write_text(TOGGLE)
        program, _ = grader.functional_program([_toggle_vcd(work / "a.vcd.gz", stimulus)], ports, SDC, {"clk": 10e-9})
        expanded = work / "program.json"
        expanded.write_text(json.dumps(program))
        report = grader.grade(work / "chip.v", "chip", [work / "cells.v"], expanded, work / "work",
                              jobs=2, logic=TOGGLE_LOGIC, fresh=True)
        assert report["status"] == "PASS", {k: report.get(k) for k in ("status", "detail", "fault_free_mismatches")}
        held = grader.reset_held_flops(TOGGLE, "chip", report["classes"]["possibly_detected"], TOGGLE_LOGIC)
        return report, held, grader.power_up_state_detections(work / "chip.v", "chip", [work / "cells.v"], expanded,
                                                              work / "power_up", held, report, logic=TOGGLE_LOGIC,
                                                              jobs=2)
    # clear, toggle once, hold, clear again: the faulty flop ends opposite the good one for either power-up value
    both = [(1, "00"), (0, "01"), (0, "00"), (1, "00"), (0, "00"), (0, "00")]
    report, held, (upgraded, refused) = grade("both", both)
    assert "f0.RN sa1" in report["classes"]["possibly_detected"] and "f0.RN sa1" in held
    assert "f0.RN sa1" in upgraded and upgraded["f0.RN sa1"]["states"] == 2
    # never toggled: a flop that powered up at 0 is the good flop
    _, held, (upgraded, refused) = grade("never", [(1, "00"), (0, "00"), (1, "00"), (0, "00"), (0, "00")])
    assert "f0.RN sa1" not in upgraded and refused.get("f0.RN sa1", "").startswith("state 0")


def test_a_flop_with_a_second_set_reset_pin_is_not_released_at_its_first_edge():
    # silicon leaves the power-up value as soon as the other pin acts; a constant forced to the edge is not that
    logic = {**SEQ_LOGIC, "DFFRS": {"outputs": {"Q"}, "reads": {"Q": {"CLK", "D", "RN", "SETN"}}, **_FF,
                                    "asynchronous_inputs": {"RN", "SETN"}}}
    two = _seq("BUF ob (.I(n), .Z(q));", "DFFRS f0 (.CLK(ck), .D(d), .RN(a), .SETN(a), .Q(n));")
    assert grader.reset_held_flops(two, "chip", ["f0.RN sa1", "f0.SETN sa1"], logic) == {}


def test_receiver_pads_declared_as_inputs_are_input_pins_of_the_program(tmp_path):
    pads = [{**port, "direction": "inout"} if port["direction"] == "input" else port for port in PORTS]
    with pytest.raises(ValueError, match="bidirectional"):
        grader.functional_program([_vcd(tmp_path / "a.vcd.gz", STIMULUS)], pads, SDC, {"clk": 10e-9})
    with pytest.raises(ValueError, match="bidirectional"):
        grader.functional_program([_vcd(tmp_path / "a.vcd.gz", STIMULUS)],
                                  grader.logical_ports(pads, {"clk": 1, "rst": 1}), SDC, {"clk": 10e-9})
    trace = [_vcd(tmp_path / "b.vcd.gz", STIMULUS)]
    assert grader.functional_program(trace, grader.logical_ports(pads, {"clk": 1, "rst": 1, "d": 2}),
                                     SDC, {"clk": 10e-9}) == grader.functional_program(trace, PORTS, SDC, {"clk": 10e-9})


INOUT_NETLIST = NETLIST.replace("input clk;", "inout clk;").replace("input rst;", "inout rst;").replace(
    "input [1:0] d;", "inout [1:0] d;")


def _bound_chip_project(root):
    """A design directory with the chip producer's records: the core's logical ports and the wrapper."""
    chip = root / "work/flow/chip"
    chip.mkdir(parents=True)
    (root / "core.v").write_text("module core (input clk, input rst, input [1:0] d, output q); endmodule\n")
    (chip / "config.json").write_text(json.dumps({"DESIGN_NAME": "chip", "VERILOG_FILES": [str(root / "core.v")]}))
    (chip / "preparation.json").write_text(json.dumps({"pads": {}, "ports": [
        {"name": "clk", "direction": "input", "width": 1}, {"name": "rst", "direction": "input", "width": 1},
        {"name": "d", "direction": "input", "width": 2}, {"name": "q", "direction": "output", "width": 1}]}))
    (chip / "wrapper.v").write_text("module chip (clk, rst, d, q);\n  inout clk;\n  inout rst;\n  inout [1:0] d;\n"
                                    "  output q;\n  core u_core (.clk(clk), .rst(rst), .d(d), .q(q));\nendmodule\n")
    return root


def test_receiver_pads_are_graded_through_the_declared_binding_in_icarus(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("needs Icarus")
    import flow_atpg
    results = {}
    for name, netlist in (("pads", INOUT_NETLIST), ("plain", NETLIST)):
        root = tmp_path / name
        project = _bound_chip_project(root)
        (root / "cells.v").write_text(MODELS)
        (root / "chip.v").write_text(netlist)
        ports, _ = grader.top_ports(netlist, "chip")
        bound = flow_atpg._pad_binding_project(root / "chip.v", {"DESIGN_NAME": "chip", "DESIGN_DIR": str(project)})
        assert (bound is not None) == (name == "pads")
        program, _ = grader.functional_program([_vcd(root / "a.vcd.gz", STIMULUS)],
                                               grader.logical_ports(ports, {"clk": 1, "rst": 1, "d": 2}),
                                               SDC, {"clk": 10e-9})
        (root / "program.json").write_text(json.dumps(program))
        results[name] = grader.grade(root / "chip.v", "chip", [root / "cells.v"], root / "program.json",
                                     root / "work", jobs=2, logic=LOGIC, fresh=True, project=bound)
    pads, plain = results["pads"], results["plain"]
    assert pads["compile_exit"] == 0 and pads["status"] == "PASS", pads
    assert pads["fault_free"]["mismatches"] == 0
    assert set(pads["classes"]["detected"]) == set(plain["classes"]["detected"])
