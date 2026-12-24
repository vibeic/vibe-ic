import copy
import math
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch

pytest.importorskip("libparse")

LIBERTY = """library (probe) {
  time_unit : "1ns" ;
  capacitive_load_unit (1, "pf") ;
  nom_voltage : 5 ;
  nom_temperature : 25 ;
  slew_derate_from_library : 0.5 ;
  slew_lower_threshold_pct_rise : 30 ;
  slew_upper_threshold_pct_rise : 70 ;
  slew_lower_threshold_pct_fall : 30 ;
  slew_upper_threshold_pct_fall : 70 ;
  voltage_map (VDD, 5) ;
  voltage_map (VSS, 0) ;
  input_voltage (default) { vil : %(vil)s ; vih : %(vih)s ; vimin : 0 ; vimax : 5 ; }
  output_voltage (default) { vol : 0 ; voh : 5 ; vomin : 0 ; vomax : 5 ; }
  lu_table_template (t2) { variable_1 : input_net_transition ; variable_2 : total_output_net_capacitance ;
    index_1 ("1, 2") ; index_2 ("1, 2, 3") ; }
  cell (INV) {
    pin (A) { direction : input ; capacitance : 0.002 ; }
    pin (Y) { direction : output ; function : "!A" ;
      timing () { related_pin : "A" ;
        cell_rise (t2) { index_1 ("0.02, 1") ; index_2 ("0.001, 0.011, 0.111") ; values ("0.1, 0.2, 1.0", "0.3, 0.4, 1.2") ; }
        cell_fall (t2) { index_1 ("0.02, 1") ; index_2 ("0.001, 0.011, 0.111") ; values ("0.1, 0.15, 0.65", "0.3, 0.35, 0.85") ; }
        rise_transition (t2) { index_1 ("0.02, 1") ; index_2 ("0.001, 0.011, 0.111") ; values ("0.05, 0.2, 1.5", "0.4, 0.5, 1.6") ; }
        fall_transition (t2) { index_1 ("0.02, 1") ; index_2 ("0.001, 0.011, 0.111") ; values ("0.04, 0.1, 1.0", "0.4, 0.5, 1.6") ; }
      }
    }
  }
  cell (DFF) {
    ff (IQ, IQN) { clocked_on : "CLK" ; next_state : "D" ; clear : "!RN" ; }
    pin (D) { direction : input ; capacitance : 0.003 ; }
    pin (RN) { direction : input ; capacitance : 0.003 ; }
    pin (CLK) { direction : input ; clock : true ; capacitance : 0.003 ; }
    pin (Q) { direction : output ; function : "IQ" ; }
  }
  cell (TIEL) {
    pin (Y) { direction : output ; function : "0" ; }
  }
  cell (NAND2) {
    pin (A) { direction : input ; capacitance : 0.002 ; }
    pin (B) { direction : input ; capacitance : 0.002 ; }
    pin (Y) { direction : output ; function : "!(A&B)" ; }
  }
}
"""

SPEF = """*SPEF "ieee 1481-1999"
*DESIGN "probe"
*DIVIDER /
*DELIMITER :
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*NAME_MAP
*1 victim
*2 aggr
*3 u_drv
*4 u_rcv
*5 u_agg
*6 u_ff

*D_NET *1 0.02
*CONN
*I *3:Y O *D INV
*I *4:A I *D INV
*I *6:CLK I *D DFF
*CAP
1 *3:Y 0.001
2 *1:1 0.012
3 *4:A 0.001
4 *1:1 *2:1 0.004
*RES
1 *3:Y *1:1 100
2 *1:1 *4:A 50
3 *1:1 *6:CLK 400
*END

*D_NET *2 0.01
*CONN
*I *5:Y O *D INV
*CAP
1 *2:1 0.006
2 *2:1 *1:1 0.004
*RES
1 *5:Y *2:1 10
*END
"""


def pdk_holding(ohm):
    """A characterization that states the PDK holding resistance of every driver."""
    def characterization(receivers, drivers):
        return {}, {key: ohm for key in drivers}, {}
    return characterization


def library(tmp_path, vil=0, vih=5):
    path = tmp_path / "probe.lib"
    path.write_text(LIBERTY % {"vil": vil, "vih": vih})
    return glitch.read_liberty(path)


def spef(tmp_path):
    path = tmp_path / "probe.spef"
    path.write_text(SPEF)
    return path


def engine(argv, cwd):
    """The fork's documented SI2 closed form, standing in for openroad in unit tests."""
    out = []
    for line in Path(argv[-1]).read_text().splitlines():
        if not line.startswith('puts "GLITCH'):
            continue
        head, call = line.split("[sta::noise_glitch_peak ")
        i, k = head.split()[2:4]
        values = call.rstrip(']"').split()
        args = dict(zip(values[0::2], map(float, values[1::2])))
        cc, cg = args["-coupling_cap"], args["-victim_ground_cap"]
        tau = args["-victim_holding_resistance"] * (cc + cg)
        ramp = args["-aggressor_ramp"]
        factor = 1.0 if ramp <= 0 else (tau / ramp) * (1 - math.exp(-ramp / tau))
        out.append(f"GLITCH {i} {k} {cc / (cc + cg) * args['-aggressor_swing'] * factor}")
    return SimpleNamespace(returncode=0, stdout="\n".join(out), stderr="")


def test_spef_coupling_ground_and_farthest_wire(tmp_path):
    nets = glitch.read_spef(spef(tmp_path))["nets"]
    victim = nets["victim"]
    assert victim["driver"]["cell"] == "INV" and victim["driver"]["inst"] == "u_drv"
    assert victim["coupling_f"] == {"aggr": pytest.approx(4e-15)}
    assert victim["ground_f"] == pytest.approx(4e-15)
    assert victim["wire_ohm"] == pytest.approx(500.0)
    assert nets["aggr"]["coupling_f"] == {"victim": pytest.approx(4e-15)}


def test_holding_resistance_is_steepest_slope_over_ln2(tmp_path):
    lib = library(tmp_path)
    pin = lib["cells"]["INV"]["pins"]["Y"]
    # cell_fall row at the smallest input transition: slopes 5 and 5 ns/pF -> 5 kOhm / ln 2.
    assert glitch.holding_ohm(lib, pin, "low") == pytest.approx(5000 / math.log(2))
    # cell_rise: slopes 10 and 8 ns/pF -> the steeper one.
    assert glitch.holding_ohm(lib, pin, "high") == pytest.approx(10000 / math.log(2))


def test_aggressor_edge_converts_library_transition_to_exponential_time_constant(tmp_path):
    lib = library(tmp_path)
    pin = lib["cells"]["INV"]["pins"]["Y"]
    tau = glitch.edge_tau_s(lib, pin, "rise", 0.011e-12)
    assert tau == pytest.approx(0.2e-9 * 0.5 / math.log(0.7 / 0.3))


def test_linear_ramp_of_the_time_constant_bounds_an_exponential_edge():
    def ramp(length):
        return (1 / length) * (1 - math.exp(-length))

    def exponential(tau):
        times = [i * 0.0005 * max(tau, 1) for i in range(1, 40000)]
        return max((1 / (1 - tau)) * (math.exp(-t) - math.exp(-t / tau)) for t in times)

    for tau in (0.05, 0.3, 0.9, 1.1, 3.0, 20.0):
        assert ramp(tau) >= exponential(tau)


def test_rail_to_rail_library_levels_leave_core_victims_unresolved_not_observed(tmp_path):
    libs = [library(tmp_path)]
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run")
    victim = [c for c in cases if c["net"] == "victim"]
    assert victim and {c["verdict"] for c in victim} == {"NOT_MEASURED"}
    assert {c["reason"] for c in victim} == {"no_margin"}
    assert result["judged"] == len(victim) and result["violations"] == 0
    assert glitch.row_verdict([result]) == (None, {"no_margin": len(victim)})
    assert result["peak_max_v"] > 0

def test_library_margin_judges_and_seeded_aggressor_fails(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run")
    victim = [c for c in cases if c["net"] == "victim"]
    assert all(c["margin_v"] == pytest.approx(1.5) and c["margin_basis"] == "liberty" for c in victim)
    assert result["violations"] == 0
    seeded = tmp_path / "seeded.spef"
    seeded.write_text(SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.040")
                      .replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.040"))
    _, cases, result = glitch.analyze_corner(seeded, libs, engine, tmp_path / "seeded")
    # A bound above the margin proves nothing: the victim waits for simulation.
    assert result["violations"] == 0 and result["not_measured"] >= 1
    pending = [c for c in cases if c["verdict"] == "NOT_MEASURED"]
    assert {c["net"] for c in pending} == {"victim"}
    glitch.resolve([(c, None) for c in pending], 10, lambda case, _: {
        "simulated_v": 2.0, "receiver_max_v": 2.0,
        "receivers_v": {"u_rcv/A": 1.0, "u_ff/CLK": 2.0}, "receivers_level_v": {"u_rcv/A": 1.0, "u_ff/CLK": 2.0}})
    result = glitch.summary(cases, 5)
    assert result["violations"] == len(pending) and result["simulated"] == len(pending)
    worst = result["violation_list"][0]
    assert worst["net"] == "victim" and worst["verdict"] == "FAIL"
    # The flop clock receiver makes the failure a state-changing one, listed first.
    assert result["state_changing_violations"] >= 1
    assert all(r["cell"] == "DFF" for c in pending for r in c["failing_receivers"])


def test_library_margin_is_the_receivers_input_level_from_the_held_rail():
    # A library stating driver output levels inside the rails (VOL 0.5, VOH 4.5): the victim is
    # held at the rail by its modelled driver, so the margin is VIL / VDD - VIH, not VIL - VOL.
    lib = {"voltage": 5.0, "levels": {"input_voltage": {"G": {"vil": 1.5, "vih": 3.5}},
                                       "output_voltage": {"G": {"vol": 0.5, "voh": 4.5}}}}
    pin = {"input_voltage": "G"}
    assert glitch.library_margin(lib, pin, "low") == pytest.approx(1.5)
    assert glitch.library_margin(lib, pin, "high") == pytest.approx(1.5)
    # Rail-to-rail levels (vil 0, vih VDD) state no margin; neither does a pin without a group.
    rails = {"voltage": 5.0, "levels": {"input_voltage": {"default": {"vil": 0.0, "vih": 5.0}},
                                         "output_voltage": {}}}
    assert glitch.library_margin(rails, {}, "low") is None
    assert glitch.library_margin(rails, {}, "high") is None
    assert glitch.library_margin({"voltage": 5.0, "levels": {"input_voltage": {}, "output_voltage": {}}},
                                 {}, "low") is None


def _judged_by_waveform(series, state, margin, vdd=1.95):
    level = glitch.rail_distance(series, state, vdd)
    quiet = series[0]
    bump = max(abs(v - quiet) for v in series)
    case = {"receivers": [{"cell": "X", "inst": "u", "pin": "A", "node": "n", "margin_v": margin,
                           "bound_v": None, "state_changing_input": False}]}
    glitch._decide(case, {"receiver_max_v": bump, "receivers_v": {"u/A": bump},
                          "receivers_level_v": {"u/A": level}, "receiver_level_max_v": level})
    return level, case["verdict"]


def test_simulated_receiver_is_judged_on_its_absolute_level_against_the_liberty_threshold():
    # Liberty levels of the sky130 ff_n40C_1v95 kind: VIL 0.39, VIH 1.56 at VDD 1.95 -> 0.39 from each rail.
    lib = {"voltage": 1.95, "levels": {"input_voltage": {"G": {"vil": 0.39, "vih": 1.56}},
                                        "output_voltage": {"G": {"vol": 0.195, "voh": 1.755}}}}
    low, high = (glitch.library_margin(lib, {"input_voltage": "G"}, s) for s in ("low", "high"))
    assert low == pytest.approx(0.39) and high == pytest.approx(0.39)
    # Low victim, quiet at 0.05 V: a bump to 0.30 V stays below VIL; a bump to 0.45 V crosses it.
    assert _judged_by_waveform([0.05, 0.12, 0.30, 0.10, 0.05], "low", low) == (pytest.approx(0.30), "PASS")
    assert _judged_by_waveform([0.05, 0.20, 0.45, 0.10, 0.05], "low", low) == (pytest.approx(0.45), "FAIL")
    # The quiet level counts: 0.05 + a 0.37 V bump reaches 0.42 V > VIL although the bump alone is < 0.39.
    assert _judged_by_waveform([0.05, 0.42, 0.05], "low", low) == (pytest.approx(0.42), "FAIL")
    # High victim, quiet at 1.90 V: a dip to 1.65 V stays above VIH (0.30 from VDD); a dip to 1.50 V does not.
    assert _judged_by_waveform([1.90, 1.80, 1.65, 1.90], "high", high) == (pytest.approx(0.30), "PASS")
    assert _judged_by_waveform([1.90, 1.70, 1.50, 1.90], "high", high) == (pytest.approx(0.45), "FAIL")


def test_a_load_cell_without_output_or_state_is_not_a_receiver():
    pin = lambda d: {"direction": d, "function": None}  # noqa: E731
    diode = {"pins": {"DIODE": pin("input")}, "state": {}}
    inv = {"pins": {"A": pin("input"), "Y": {"direction": "output", "function": "!A"}}, "state": {}}
    flop = {"pins": {"D": pin("input"), "CLK": pin("input")}, "state": {"IQ": {"kind": "ff"}}}
    assert not glitch.logic_receiver(diode)
    assert glitch.logic_receiver(inv) and glitch.logic_receiver(flop)
    libs = [{"cells": {"DIODE": diode, "INV": inv}}]
    sink = lambda c, i: {"node": f"{i}:A", "inst": i, "cell": c, "pin": "DIODE" if c == "DIODE" else "A"}  # noqa: E731
    spef = {"nets": {"mixed": {"driver": {"cell": "INV"}, "sinks": [sink("DIODE", "d1"), sink("INV", "u1")]},
                     "diode_only": {"driver": {"cell": "INV"}, "sinks": [sink("DIODE", "d2")]},
                     "unknown": {"driver": {"cell": "INV"}, "sinks": [sink("MYSTERY", "m1")]}}}
    assert [r for _, r in glitch.logic_loads(spef["nets"]["mixed"], libs)] == [False, True]
    # An unknown cell stays a receiver (its case needs a margin, else NOT_MEASURED).
    assert [r for _, r in glitch.logic_loads(spef["nets"]["unknown"], libs)] == [True]
    counts = glitch.non_receiver_loads(spef, libs)
    assert counts["non_receiver_pins"] == 2 and counts["nets_without_receiver"] == 1


def test_a_net_whose_bound_was_contradicted_is_never_passed_on_a_bound_alone():
    def case(net, reason, verdict="PASS", exceeded=None):
        return {"net": net, "reason": reason, "verdict": verdict, "bound_exceeded": exceeded}
    # Corner A simulated net "n" and found a receiver above its bound within its margin;
    # corner B passed the same net on the RC bound, another net on the linear bound.
    corner_a = [case("n", "simulated", exceeded=["u/A"])]
    corner_b = [case("n", "bound"), case("m", "linear_bound"), case("k", "simulated")]
    spot = {"rows": [{"net": "m", "bounds": False}, {"net": "z", "bounds": True}]}
    nets = glitch.contradicted_nets([corner_a, corner_b], spot)
    assert nets == {"n", "m"}
    reopened = glitch.reopen_bound_passes(corner_b, nets)
    assert [c["net"] for c in reopened] == ["n", "m"]
    assert all(c["verdict"] == "NOT_MEASURED" and c["reason"] == "pending" for c in reopened)
    assert glitch.reopen_bound_passes(corner_a, nets) == []  # already decided by simulation


def test_a_cell_not_read_in_full_stays_a_receiver():
    # A macro whose outputs sit in a bus group (an SRAM): the reader parses only its scalar inputs,
    # so it must not be taken for an output-less load.
    sram = {"pins": {"clk0": {"direction": "input"}, "csb0": {"direction": "input"}}, "state": {},
            "unparsed_groups": ["bus"]}
    assert glitch.logic_receiver(sram) and glitch.logic_receiver(sram, "clk0")
    assert glitch.logic_receiver(sram, "addr0[3]")
    # A pin without a declared direction, or a connected pin the Liberty does not list: kept.
    assert glitch.logic_receiver({"pins": {"A": {"direction": None}}, "state": {}}, "A")
    diode = {"pins": {"DIODE": {"direction": "input"}}, "state": {}}
    assert not glitch.logic_receiver(diode, "DIODE") and glitch.logic_receiver(diode, "X")


def test_read_liberty_marks_bus_groups_as_unparsed(tmp_path):
    path = tmp_path / "macro.lib"
    path.write_text("""library (m) {
  nom_voltage : 1.8 ;
  type (b4) { base_type : array ; data_type : bit ; bit_width : 4 ; bit_from : 3 ; bit_to : 0 ; }
  cell (MACRO) {
    pin (clk) { direction : input ; capacitance : 0.01 ; }
    bus (dout) { bus_type : b4 ; direction : output ; }
  }
}
""")
    cell = glitch.read_liberty(path)["cells"]["MACRO"]
    assert cell["unparsed_groups"] == ["bus"]
    assert glitch.logic_receiver(cell, "clk")


def test_a_deck_result_without_receiver_levels_is_not_measured():
    case = {"receivers": [{"cell": "X", "inst": "u", "pin": "A", "node": "n", "margin_v": 0.39,
                           "bound_v": None, "state_changing_input": False}]}
    glitch._decide(case, {"receiver_max_v": 0.1, "receivers_v": {"u/A": 0.1}})
    assert case["verdict"] == "NOT_MEASURED" and case["reason"] == "deck_incomplete"


def test_no_driver_arc_falls_back_to_the_capacitive_divider(tmp_path):
    libs = [library(tmp_path)]
    text = SPEF.replace("*I *3:Y O *D INV", "*I *3:Y O *D NAND2")
    path = tmp_path / "nand.spef"
    path.write_text(text)
    _, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "nand")
    case = next(c for c in cases if c["net"] == "victim")
    assert case["holding_basis"].startswith("divider")
    ctot = case["total_f"]
    assert case["peak_v"] == pytest.approx(4e-15 / ctot * 5, rel=1e-6)


def test_engine_failure_is_not_a_result(tmp_path):
    libs = [library(tmp_path)]
    with pytest.raises(RuntimeError):
        glitch.analyze_corner(spef(tmp_path), libs,
                              lambda argv, cwd: SimpleNamespace(returncode=0, stdout="", stderr=""),
                              tmp_path / "empty")


def test_drive_plans_for_combinational_and_flop_cells(tmp_path):
    cells = library(tmp_path)["cells"]
    held = glitch.drive_plan(cells["NAND2"], "Y", 0, toggle=False)
    assert held == {"static": {"A": 1, "B": 1}, "clock": None}
    toggle = glitch.drive_plan(cells["INV"], "Y", 1, toggle=True)
    assert toggle["before"] == {"A": 1} and toggle["after"] == {"A": 0}
    flop = glitch.drive_plan(cells["DFF"], "Q", 1, toggle=True)
    assert flop["clock"] == ("CLK", 0, 1)
    assert flop["before"]["D"] == 0 and flop["after"]["D"] == 1
    assert flop["after"]["RN"] == 1
    assert glitch.state_changing(cells["DFF"], "RN") and glitch.state_changing(cells["DFF"], "CLK")
    assert not glitch.state_changing(cells["DFF"], "D")


def test_enable_flop_plan_loads_from_the_held_state():
    """sky130 edfxtp: next_state reads the flop's own state; the plan loads through DE."""
    pin = lambda **kw: {"direction": "input", "function": None, "clock": False, **kw}
    cell = {"pins": {"D": pin(), "DE": pin(), "CLK": pin(clock=True),
                     "Q": {"direction": "output", "function": "IQ", "clock": False}},
            "state": {"IQ": {"kind": "ff", "clocked_on": "CLK", "next_state": "(D&DE) | (IQ&!DE)"},
                      "IQ_N": {"kind": "ff", "clocked_on": "CLK", "next_state": "(D&DE) | (IQ&!DE)"},
                      "_names": [["IQ", "IQ_N"]]}}
    plan = glitch.drive_plan(cell, "Q", 1, toggle=True)
    assert plan["clock"] == ("CLK", 0, 1) and plan["sequential"]
    assert plan["before"] == {"D": 0, "DE": 1} and plan["after"] == {"D": 1, "DE": 1}


def test_liberty_boolean_functions():
    assert glitch.evaluate("!(A&B)|C", {"A": 1, "B": 1, "C": 0}) == 0
    assert glitch.evaluate("(A B)'", {"A": 1, "B": 1}) == 0
    assert glitch.evaluate("A^B", {"A": 1, "B": 0}) == 1
    assert glitch.evaluate("A+B*C", {"A": 0, "B": 1, "C": 1}) == 1


SUBCKTS = """.subckt NAND2 A B Y VDD VSS
 X1 mid B VSS VSS nfet W=1u L=1u
 X2 Y A mid VSS nfet W=1u L=1u
 X3 Y A VDD VDD pfet W=1u L=1u
 X4 VDD B Y VDD pfet W=1u L=1u
.ends
.subckt TGATE A C Y VDD VSS
 X1 A C Y VSS nfet W=1u L=1u
 X2 A CN Y VDD pfet W=1u L=1u
 X3 CN C VSS VSS nfet W=1u L=1u
 X4 CN C VDD VDD pfet W=1u L=1u
.ends
"""


def test_stage_nodes_follow_static_stages_and_series_stacks_not_pass_gates():
    devices = glitch.cell_devices(SUBCKTS, "VDD", "VSS")
    ports, nand = devices["nand2"]
    assert ports == ["A", "B", "Y", "VDD", "VSS"]
    assert glitch.stage_nodes(nand, "A", "VDD", "VSS") == ["Y"]
    assert glitch.stage_nodes(nand, "B", "VDD", "VSS") == ["Y"]
    _, gate = devices["tgate"]
    assert glitch.stage_nodes(gate, "C", "VDD", "VSS") == ["CN"]
    assert glitch.stage_nodes(gate, "A", "VDD", "VSS") == []


def test_unity_gain_points_of_a_transfer_curve():
    xs = [i * 0.01 for i in range(501)]
    ys = [5 / (1 + math.exp((x - 2.5) * 8)) for x in xs]
    vil, vih = glitch.unity_gain_points(xs, ys, 5)
    assert 1.9 < vil < 2.2 and 2.8 < vih < 3.1
    assert glitch.unity_gain_points(xs, [2.5 + 0.1 * x for x in xs], 5) is None


@pytest.mark.parametrize("slope", (8, -8))
@pytest.mark.parametrize("points", (100, 400, 4000))
@pytest.mark.parametrize("step", (1, -1))
def test_unity_gain_points_never_pass_the_true_crossing(slope, points, step):
    """The margin is not rounded up to the next sweep point (up to 1.7 % too much on gf180mcuD)."""
    share = (1 - math.sqrt(1 - 4 / (5 * abs(slope)))) / 2  # 5 V x slope x share x (1 - share) = 1
    true_vil = 2.5 - math.log((1 - share) / share) / abs(slope)
    xs = [i * 5 / points for i in range(points + 1)][::step]
    ys = [5 / (1 + math.exp((x - 2.5) * slope)) for x in xs]
    vil, vih = glitch.unity_gain_points(xs, ys, 5)
    assert true_vil - 5 / points <= vil <= true_vil
    assert 5 - true_vil <= vih <= 5 - true_vil + 5 / points


def test_unity_gain_point_of_a_sweep_that_starts_steep_is_not_zero():
    xs = [i * 0.5 for i in range(11)]
    assert glitch.unity_gain_points(xs, [5, 3, 1, 0, 0, 0, 0, 0, 0, 0, 0], 5) == (0.5, 2.0)


def test_constant_drivers_hold_only_their_own_rail():
    assert glitch.held_states({"function": "0"}) == ("low",)
    assert glitch.held_states({"function": "1"}) == ("high",)
    assert glitch.held_states({"function": "!A"}) == ("low", "high")


def test_pdk_curve_margin_judges_with_the_convention_label(tmp_path):
    libs = [library(tmp_path)]

    def characterization(receivers, drivers):
        assert ("INV", "A") in receivers and ("DFF", "CLK") in receivers
        margins = {(cell, pin, state): 0.05 for cell, pin in receivers for state in ("low", "high")}
        return margins, {}, {"curves": len(receivers)}

    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run",
                                             characterization)
    victim = [c for c in cases if c["net"] == "victim"]
    assert all(c["margin_basis"] == glitch.CONVENTION_LABEL and c["verdict"] == "NOT_MEASURED" for c in victim)
    assert result["characterization"] == {"curves": 2}


def test_characterize_reads_simulated_curves_and_tie_holding(tmp_path):
    libs = [library(tmp_path)]
    cells = tmp_path / "cells.sp"
    cells.write_text(SUBCKTS + """.subckt TIEL Y VDD VSS
 X1 Y G VSS VSS nfet W=1u L=1u
 X2 VDD G G VDD pfet W=1u L=1u
.ends
""")
    devices = glitch.cell_devices(cells.read_text(), "VDD", "VSS")
    libs[0]["cells"]["NAND2"]["pins"]["A"]["direction"] = "input"

    def ngspice(argv, cwd):
        deck = Path(argv[-1]).read_text()
        assert "\n.control\nset num_threads=1\n" in deck
        counts = []
        for line in deck.splitlines():
            if not line.startswith("wrdata "):
                continue
            name, *columns, index = line.split()[1:]
            assert index == "vibeic_sample"
            wave = Path(name)
            rows = []
            for i in range(401):
                if wave.name == "hold.txt":
                    x, values = 3e-9 * i / 400, [-1e-4] * len(columns)
                else:
                    x = 5 * (400 - i if wave.name == "dc_down.txt" else i) / 400
                    values = [5 / (1 + math.exp((x - 2.5) * 8))] * len(columns)
                rows.append(" ".join(f"{v:.7g}" for v in [x, *values, i]))
            wave.write_text("\n".join(rows) + "\n")
            counts.append("No. of Data Rows : 401\n")
        return SimpleNamespace(returncode=0, stdout="".join(counts), stderr="")

    margins, holding, detail = glitch.characterize(
        libs, cells, tmp_path / "models.sp", devices, {("NAND2", "A")}, {("TIEL", "Y", "low")},
        "VDD", "VSS", tmp_path / "dc", ngspice, tmp_path)
    assert detail["sweeps"] == ["down", "up"]
    assert detail["curves"] == 2 and detail["valid"] == 4
    assert 1.9 < margins[("NAND2", "A", "low")] < 2.2
    assert 1.9 < margins[("NAND2", "A", "high")] < 2.2
    assert holding[("TIEL", "Y", "low")] == pytest.approx(glitch.HOLD_DEVIATION * 5 / 1e-4)
    assert detail["holding"]["level_v"] == pytest.approx(glitch.HOLD_DEVIATION * 5)


def test_bound_below_margin_passes_and_simulation_decides_the_rest(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    assert result["safe_by_bound"] == result["judged"] and result["not_measured"] == 0
    assert glitch.row_verdict([result]) == (0, {})
    cases = [dict(c, bound_v=2.0, verdict="NOT_MEASURED", reason="pending") for c in cases if c["net"] == "victim"]
    first, second = cases[0], cases[1]
    settled = []
    stats = glitch.resolve([(first, None)], 60, lambda case, _: {
        "simulated_v": 0.4, "receiver_max_v": 0.4, "receivers_v": {"u_rcv/A": 0.4, "u_ff/CLK": 0.3}, "receivers_level_v": {"u_rcv/A": 0.4, "u_ff/CLK": 0.3}}, 4,
        on_settled=lambda case, result: settled.append((case["verdict"], result["receiver_max_v"])))
    assert settled == [("PASS", 0.4)]
    assert first["verdict"] == "PASS" and first["reason"] == "simulated" and stats["workers"] == 4
    # a victim's budget never keeps it from being judged; an incomplete deck stays NOT_MEASURED
    stats = glitch.resolve([(second, None)], 0, lambda case, _: {})
    assert second["verdict"] == "NOT_MEASURED" and second["reason"] == "deck_incomplete"
    assert stats["not_reached"] == 0 and stats["simulated_decks"] == 1

def test_a_victim_without_a_deck_stays_not_measured(tmp_path):
    libs = [library(tmp_path, vil=0.01, vih=4.99)]
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run")
    pending = [c for c in cases if c["verdict"] == "NOT_MEASURED"]
    assert pending
    glitch.resolve([(c, None) for c in pending], 10, lambda case, _: {"error": "no subcircuit"})
    assert {c["verdict"] for c in pending} == {"NOT_MEASURED"}


def test_zero_extracted_coupling_is_not_an_aggressor(tmp_path):
    path = tmp_path / "zero.spef"
    path.write_text(SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.0")
                    .replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.0"))
    nets = glitch.read_spef(path)["nets"]
    assert nets["victim"]["coupling_f"] == {} and nets["aggr"]["coupling_f"] == {}


def test_tie_driven_neighbours_are_static_not_aggressors(tmp_path):
    libs = [library(tmp_path)]
    path = tmp_path / "tie.spef"
    path.write_text(SPEF.replace("*I *5:Y O *D INV", "*I *5:Y O *D TIEL"))
    _, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "tie")
    victim = [c for c in cases if c["net"] == "victim"]
    assert victim and all(not c["aggressors"] and c["static_neighbours"] == ["aggr"] for c in victim)
    assert {(c["verdict"], c["reason"]) for c in victim} == {("PASS", "uncoupled")}

def test_pdk_holding_resistance_wins_and_caps_the_bound_it_can_pass(tmp_path):
    libs = [library(tmp_path, vil=4.9, vih=0.1)]

    def characterization(receivers, drivers):
        assert ("INV", "Y", "low") in drivers and ("INV", "Y", "high") in drivers
        return {}, {key: 100.0 for key in drivers}, {}

    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", characterization)
    victim = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    assert victim["holding_basis"] == glitch.HOLDING_LABEL
    assert victim["holding_ohm"] == pytest.approx(100.0 + 500.0)


def test_sta_slews_set_the_aggressor_edge(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    slews = {"u_agg/Y": (0.3e-9, 0.25e-9)}
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0), slews)
    low = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    assert low["aggressors"][0]["ramp_basis"] == "sta"
    assert low["aggressors"][0]["ramp_s"] == pytest.approx(glitch.slew_tau_s(libs[0], 0.3e-9))
    assert result["aggressor_edges"]["sta"] >= 1
    # The spot check samples victims the bound passed.
    samples = glitch.choose_samples(cases, glitch.read_spef(spef(tmp_path)), libs, 10)
    assert any(case is low for case, _ in samples)

def test_scope_is_decided_from_pad_identity_before_judging(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    scope = lambda drv, sinks: glitch.net_scope(  # noqa: E731
        {"driver": drv and {"cell": drv}, "sinks": [{"cell": c} for c in sinks]}, {"PADIN"})
    assert scope("INV", ["NAND2"]) == "core"
    assert scope("PADIN", ["INV"]) == "core"  # an input pad's net reaches logic like any other
    assert scope("INV", ["PADIN"]) == scope("PADIN", ["PADIN"]) == scope(None, ["PADIN"]) == "pad"
    assert scope("INV", ["INV", "PADIN"]) == scope("PADIN", ["PADIN", "INV"]) == scope(None, ["PADIN", "INV"]) == "core"
    assert scope(None, ["INV"]) == "core" and scope("INV", []) == "no_receiver"
    # A core victim whose cell has no model is unresolved, not out of scope.
    path = tmp_path / "unknown.spef"
    path.write_text(SPEF.replace("*I *4:A I *D INV", "*I *4:A I *D MYSTERY"))
    _, cases, result = glitch.analyze_corner(path, libs, engine, tmp_path / "u", pdk_holding(100.0))
    victim = [c for c in cases if c["net"] == "victim"]
    assert {c["scope"] for c in victim} == {"core"} and {c["reason"] for c in victim} == {"no_margin"}
    # The same net where every receiver is a pad cell is observed.
    _, cases, result = glitch.analyze_corner(path, libs, engine, tmp_path / "p", pdk_holding(100.0),
                                             pads=frozenset({"MYSTERY", "DFF"}))
    assert {c["verdict"] for c in cases if c["net"] == "victim"} == {"OBSERVED"}
    assert result["observed_by_scope"] == {"pad": 2} and result["judged"] == 0
    seen = result["observed_nets"]["victim"]  # the row names what it does not judge
    assert seen["receivers"] == ["DFF/CLK", "MYSTERY/A"] and seen["driver"] == "INV"
    assert seen["peak_v"] == max(c["peak_v"] for c in cases if c["net"] == "victim")
    assert glitch.row_verdict([result]) == (None, {"no_core_cases": 1})

@pytest.mark.parametrize("driver", ["INV", "PADIN", None])
def test_a_pad_input_on_a_net_never_hides_its_core_receiver(tmp_path, driver):
    """The probe net also ends at an output pad's input. The core flop on it is judged, the pad input is a load."""
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    for name in ("PADIN", "PADOUT"):
        libs[0]["cells"][name] = copy.deepcopy(libs[0]["cells"]["INV"])
    text = SPEF.replace("*I *4:A I *D INV", "*I *4:A I *D PADOUT")
    path = tmp_path / "mixed.spef"
    path.write_text(text.replace("*I *3:Y O *D INV", f"*I *3:Y O *D {driver}" if driver else "*I *3:Y B *D PADIN"))
    _, cases, result = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100.0),
                                             pads=frozenset({"PADIN", "PADOUT"}))
    victim = [c for c in cases if c["net"] == "victim"]
    assert {c["scope"] for c in victim} == {"core"} and result["observed"] == 0 and result["judged"] == len(victim) > 0
    assert {r["cell"] for c in victim for r in c["receivers"]} == {"DFF"}
    assert {(c["verdict"], c["reason"]) for c in victim} == {
        {"INV": ("PASS", "bound"), "PADIN": ("NOT_MEASURED", "pending"), None: ("NOT_MEASURED", "no_driver")}[driver]}
    if driver != "INV":
        assert glitch.row_verdict([result])[0] is None


def _pad_driven(tmp_path):
    """The probe net held by an input pad instead of an inverter: (libs, spef path)."""
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    libs[0]["cells"]["PADIN"] = copy.deepcopy(libs[0]["cells"]["INV"])
    path = tmp_path / "pad_driven.spef"
    path.write_text(SPEF.replace("*I *3:Y O *D INV", "*I *3:Y O *D PADIN"))
    return libs, path


@pytest.mark.parametrize("level, verdict", [(0.4, "PASS"), (1.6, "FAIL"), (None, "NOT_MEASURED")])
def test_a_net_an_input_pad_drives_is_judged_by_a_deck_never_by_a_bound(tmp_path, level, verdict):
    libs, path = _pad_driven(tmp_path)
    asked = set()

    def characterization(receivers, drivers):
        asked.update(drivers)
        return {}, {key: 100.0 for key in drivers}, {}
    # The same net behind an inverter passes on the bound.
    core = glitch.analyze_corner(path, libs, engine, tmp_path / "core", characterization)[1]
    assert {c["reason"] for c in core if c["net"] == "victim"} == {"bound"}
    asked.clear()
    parsed, cases, result = glitch.analyze_corner(path, libs, engine, tmp_path / "pad", characterization,
                                                  pads=frozenset({"PADIN"}))
    victim = [c for c in cases if c["net"] == "victim"]
    assert {c["scope"] for c in victim} == {"core"} and {c["reason"] for c in victim} == {"pending"}
    assert not any(cell == "PADIN" for cell, _, _ in asked)  # no core-supply chord for a pad
    assert result["pad_driven_nets"] == ["victim"] and result["judged"] == 2 and not result["observed"]
    assert glitch.linear_peaks([("fast", cases, None)])["nets"] == 1
    simulated = {"error": "no pad circuit", "reason": "no_deck"} if level is None else {
        key: ({f"{r['inst']}/{r['pin']}": level for r in victim[0]["receivers"]} if key.startswith("receivers") else level)
        for key in ("receivers_v", "receivers_level_v", "receiver_max_v", "receiver_level_max_v", "simulated_v")}
    glitch.resolve([(c, None) for c in victim], 10, lambda case, _: dict(simulated))
    assert {c["verdict"] for c in victim} == {verdict}
    count, reasons = glitch.row_verdict([glitch.summary(cases, 5.0)])
    assert (count, reasons) == {"PASS": (0, {}), "FAIL": (2, {}), "NOT_MEASURED": (None, {"no_deck": 2})}[verdict]


def test_a_pad_without_a_circuit_has_no_deck_and_the_reason_names_it(tmp_path):
    libs, path = _pad_driven(tmp_path)
    parsed, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100.0),
                                             pads=frozenset({"PADIN"}))
    case = next(c for c in cases if c["net"] == "victim")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    assert "victim driver PADIN/Y has no drive plan or PDK subcircuit" in glitch.deck_gap(case, parsed, libs, ports)
    assert glitch.deck_gap(case, parsed, libs, {**ports, "padin": ports["inv"]}) is None


def test_a_pad_that_holds_the_victim_keeps_its_netlist_ties_and_free_outputs(tmp_path):
    """sky130's gpiov2 pad: its DM[2:0] mode pins are a bus the Liberty reader does not parse. At DM = 0 the input
    buffer is off and holds nothing; its other outputs (IN_H, TIE_HI_ESD) must not be shorted to a rail."""
    libs, path = _pad_driven(tmp_path)
    pad = libs[0]["cells"]["PADIN"]
    pad["pins"]["YH"] = copy.deepcopy(pad["pins"]["Y"])
    pad["pins"]["BUS"] = {**copy.deepcopy(pad["pins"]["A"]), "direction": "inout"}
    pad["pins"]["EN"] = copy.deepcopy(pad["pins"]["A"])  # a control input the output's function does not name
    libs[0]["cells"]["TIEH"] = copy.deepcopy(libs[0]["cells"]["TIEL"])
    libs[0]["cells"]["TIEH"]["pins"]["Y"]["function"] = "1"
    parsed, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100.0),
                                             pads=frozenset({"PADIN"}))
    parsed["nets"]["one"] = {"driver": {"cell": "TIEH", "pin": "Y", "inst": "u_tie"}, "sinks": [], "res": [],
                             "caps": [], "pairs": [], "ports": []}
    pins = [f"u_drv{parsed.get('divider', ':')}{pin}" for pin in ("DM[0]", "EN")]
    parsed["node_net"].update(dict.fromkeys(pins, "one"))
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"],
             "padin": ["A", "Y", "YH", "BUS", "EN", "DM[0]", "VDD", "VSS"]}
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    text, _, _ = glitch.deck(case, parsed, libs, "c.sp", "m.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    sources = {row.split()[1]: row.split()[3:] for row in text.splitlines() if re.match(r"VS\d+ vdrv_", row)}
    assert {node: list(map(float, value)) for node, value in sources.items()} == {
        "vdrv_A": [5.0], "vdrv_EN": [5.0], "vdrv_DM[0]": [5.0]}
    assert glitch.deck_gap(case, parsed, libs, ports) is None
    for name, pin in zip(pins, ("DM[0]", "EN")):  # a control pin without a constant: no deck, never a guess
        untied = {**parsed, "node_net": {k: v for k, v in parsed["node_net"].items() if k != name}}
        assert f"no constant to its control pin(s) {pin}: its mode is unknown" in glitch.deck_gap(case, untied, libs, ports)


def test_a_design_without_pad_cells_on_its_nets_is_unchanged(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    runs = [glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / name, pdk_holding(100.0), pads=pads)
            for name, pads in (("none", frozenset()), ("unused", frozenset({"PADIN"})))]
    assert runs[0][1] == runs[1][1]
    assert not any("pad_driven" in case for case in runs[0][1])
    assert runs[0][2]["observed_nets"] == {} and runs[0][2]["pad_driven_nets"] == []


def test_a_round_prepared_when_any_pad_left_a_net_unjudged_cannot_pass(tmp_path):
    libs, path = _pad_driven(tmp_path)
    _, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100.0))
    assert glitch.row_verdict([glitch.summary(cases, 5.0)]) == (0, {})
    for case in cases:  # as the older scope rule left it
        if case["state"] == "low":
            case["scope"], case["verdict"], case["reason"] = "pad", "OBSERVED", "pad"
    assert glitch.row_verdict([glitch.summary(cases, 5.0)]) == (None, {"pad_net_not_judged": 1})
    for case in cases:  # a net only pads receive stays observed
        case["only_pads_receive"] = True
    assert glitch.row_verdict([glitch.summary(cases, 5.0)]) == (0, {})


def test_verdict_order_fail_then_unresolved_then_complete_pass():
    corner = {"violations": 0, "judged": 4, "unresolved_by_reason": {}}
    assert glitch.row_verdict([corner]) == (0, {})
    assert glitch.row_verdict([dict(corner, unresolved_by_reason={"no_deck": 2})]) == (None, {"no_deck": 2})
    # A confirmed failure wins over unresolved cases, which stay reported.
    assert glitch.row_verdict([dict(corner, violations=1, unresolved_by_reason={"no_deck": 2})]) == (1, {"no_deck": 2})
    assert glitch.row_verdict([corner], {"bound_violations": 1}) == (None, {"bound_contradicted": 1})
    assert glitch.row_verdict([dict(corner, judged=0)]) == (None, {"no_core_cases": 1})
    assert glitch.row_verdict([dict(corner, annotation={"checked": True, "unannotated_core_drivers": 3})]) == (
        None, {"unannotated": 3})


def test_every_receiver_needs_its_own_margin(tmp_path):
    libs = [library(tmp_path)]

    def characterization(receivers, drivers):  # only the inverter input has a curve
        return ({("INV", "A", s): 2.0 for s in ("low", "high")}, {key: 100.0 for key in drivers}, {})
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", characterization)
    victim = [c for c in cases if c["net"] == "victim"]
    assert {c["reason"] for c in victim} == {"no_margin"}
    assert all("DFF/CLK" in c["verdict_basis"] for c in victim)


def test_design_stated_margin_takes_precedence(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0),
                                        design={"low": 0.0001, "high": 0.0001})
    victim = [c for c in cases if c["net"] == "victim"]
    assert {r["margin_basis"] for c in victim for r in c["receivers"]} == {glitch.DESIGN_LABEL}
    assert {c["reason"] for c in victim} == {"pending"}


def test_remote_capacitance_behind_a_resistor_cannot_pass_by_bound(tmp_path):
    """The reviewer's control: 20 fF coupling at the receiver, 2 fF local, 2 pF behind 100 kohm.
    The lumped estimate is tiny; the RC bound ignores ground capacitance and stays high."""
    libs = [library(tmp_path, vil=1.925, vih=2.7125)]
    path = tmp_path / "remote.spef"
    path.write_text(SPEF.replace("""*CAP
1 *3:Y 0.001
2 *1:1 0.012
3 *4:A 0.001
4 *1:1 *2:1 0.004
*RES
1 *3:Y *1:1 100
2 *1:1 *4:A 50
3 *1:1 *6:CLK 400""", """*CAP
1 *4:A 0.002
2 *1:2 2.0
3 *4:A *2:1 0.020
*RES
1 *3:Y *4:A 10
2 *4:A *1:2 100000
3 *4:A *6:CLK 10""").replace("2 *2:1 *1:1 0.004", "2 *2:1 *4:A 0.020"))
    _, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "r", pdk_holding(3000.0),
                                        {"u_agg/Y": (0.1e-9, 0.1e-9), "_unannotated": set()})
    low = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    assert low["peak_v"] < 0.2  # the lumped single-pole estimate
    assert low["bound_v"] > 1.925 and low["reason"] == "pending"


def test_coupling_listed_only_in_the_neighbour_block_is_counted(tmp_path):
    path = tmp_path / "one_side.spef"
    path.write_text(SPEF.replace("4 *1:1 *2:1 0.004\n", ""))
    nets = glitch.read_spef(path)["nets"]
    assert nets["victim"]["coupling_f"] == {"aggr": pytest.approx(4e-15)}
    assert nets["aggr"]["coupling_f"] == {"victim": pytest.approx(4e-15)}
    both = glitch.read_spef(spef(tmp_path))["nets"]  # listed in both blocks: one capacitor
    assert both["victim"]["coupling_f"] == {"aggr": pytest.approx(4e-15)}


def test_truncated_spef_block_is_unresolved(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    path = tmp_path / "cut.spef"
    path.write_text(SPEF.replace("3 *1:1 *6:CLK 400\n*END", "3 *1:1 *6:CLK 400"))
    _, cases, result = glitch.analyze_corner(path, libs, engine, tmp_path / "c", pdk_holding(100.0))
    assert {c["reason"] for c in cases if c["net"] == "victim"} == {"spef_incomplete"}
    assert glitch.row_verdict([result])[0] is None


def test_linear_peaks_name_every_net_and_decide_nothing(tmp_path):
    """The observation reads the engine's own peaks: a net above its margin, one without parasitics, one the
    SPEF does not hold and an empty corner are each named; no case verdict moves."""
    libs = [library(tmp_path, vil=0.2, vih=4.8)]
    seeded = tmp_path / "seeded.spef"
    seeded.write_text(SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.040")
                      .replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.040"))
    _, cases, result = glitch.analyze_corner(seeded, libs, engine, tmp_path / "s", pdk_holding(100.0))
    before = [(c["net"], c["state"], c["verdict"], c["reason"]) for c in cases]
    seen = glitch.linear_peaks([("fast", cases, result["annotation"])])
    assert before == [(c["net"], c["state"], c["verdict"], c["reason"]) for c in cases]
    row = seen["peaks"][0]
    ratio = max(c["peak_v"] / c["margin_v"] for c in cases if c["net"] == row["net"])
    assert row["peak_over_margin"] == pytest.approx(ratio) and row["corner"] == "fast"
    assert seen["nets_above_margin"] == sum(r["peak_over_margin"] > 1 for r in seen["peaks"])
    assert seen["nets"] == len({c["net"] for c in cases if c["scope"] == "core"}) and not seen["not_measured"]

    cut = tmp_path / "cut.spef"
    cut.write_text(SPEF.replace("3 *1:1 *6:CLK 400\n*END", "3 *1:1 *6:CLK 400"))
    _, broken, _ = glitch.analyze_corner(cut, libs, engine, tmp_path / "c", pdk_holding(100.0))
    gaps = {"checked": True, "unannotated_core_drivers": 1, "list": [{"driver": "u_x/Y"}]}
    seen = glitch.linear_peaks([("fast", broken, gaps)])
    assert seen["not_measured"]["victim"] == ["SPEF block incomplete"]
    assert "victim" not in {r["net"] for r in seen["peaks"]}
    assert seen["unannotated"] == {"fast": gaps}
    for case in cases:
        case["receivers"] = [{**r, "margin_v": None} for r in case["receivers"]]
    seen = glitch.linear_peaks([("fast", cases, None)])
    assert seen["not_measured"]["victim"] == ["no receiver margin"] and seen["nets_above_margin"] == 0
    assert glitch.linear_peaks([("fast", [], None)])["nets"] == 0


@pytest.mark.parametrize("cell", ["INV", "PADIN"])
def test_unannotated_core_driver_is_an_unresolved_net(tmp_path, cell):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    report = "Found 3 unannotated drivers.\n u_x/Y\n u_q/Y\n in_port\nFound 0 partially unannotated drivers.\n"
    slews = {"_unannotated": glitch.unannotated_drivers(report),
             "_drivers": {"u_x/Y": (2, cell), "u_q/Y": (0, cell)}}
    _, _, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "a", pdk_holding(100.0), slews,
                                         pads=frozenset({"PADIN"}))
    assert result["annotation"]["unannotated_core_drivers"] == 1  # unloaded output and port skipped
    assert glitch.row_verdict([result]) == (None, {"unannotated": 1})
    assert glitch.unannotated_drivers("no report") is None


def _fake_ngspice(stop_at=None, aborted=False, status=0):
    """ngspice standing in: writes each wrdata vector with the aggressor driver switching."""
    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        wave = re.search(r"wrdata (\S+) (.*)", deck)
        *columns, sample_index = wave[2].split()
        assert sample_index == "vibeic_sample"
        t_end = float(re.search(r"tran 2p (\S+)", deck)[1]) if stop_at is None else stop_at
        rows = []
        for i in range(201):
            t = t_end * i / 200
            values = []
            for name in columns:
                if "adrv" in name or "n_u_agg" in name or "asrc" in name:
                    values.append(5.0 if t > 6e-9 else 0.0)
                else:
                    values.append(0.3 if 6e-9 < t < 7e-9 else 0.0)
            rows.append(" ".join(f"{x:.6g}" for x in [t, *values, i]))
        Path(wave[1]).write_text("\n".join(rows) + "\n")
        return SimpleNamespace(returncode=status, stdout="tran simulation(s) aborted\n" if aborted else f"No. of Data Rows : {len(rows)}\n",
                               stderr="")
    return run


def test_partial_or_aborted_transient_is_not_read(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    args = (parsed, libs, "cells.sp", "models.sp", "VDD", "VSS", ports)
    full = glitch.simulate_case(case, *args, tmp_path / "ok", _fake_ngspice(), tmp_path)
    assert full["receiver_max_v"] == pytest.approx(0.3)
    short = glitch.simulate_case(case, *args, tmp_path / "short", _fake_ngspice(stop_at=10e-9), tmp_path)
    assert short["reason"] == "deck_incomplete" and "ended at" in short["error"]
    aborted = glitch.simulate_case(case, *args, tmp_path / "abort", _fake_ngspice(aborted=True), tmp_path)
    assert aborted["reason"] == "deck_incomplete"
    stopped = glitch.simulate_case(case, *args, tmp_path / "stop", _fake_ngspice(status=124), tmp_path)
    assert stopped["reason"] == "deck_timeout"
    glitch._decide(case, stopped)
    assert case["verdict"] == "NOT_MEASURED" and case["reason"] == "deck_timeout"


def test_bounded_runner_stops_decks_at_the_deadline():
    import time
    seen = []
    run = glitch.bounded(lambda argv, cwd: seen.append(argv) or SimpleNamespace(returncode=0), time.monotonic() + 50)
    run(["ngspice", "-b", "x.sp"], ".")
    assert seen[0][:3] == ["timeout", "-k", "10"] and seen[0][-3:] == ["ngspice", "-b", "x.sp"]
    late = glitch.bounded(lambda argv, cwd: pytest.fail("started after the deadline"), time.monotonic() - 1)
    assert late(["ngspice"], ".").returncode == 124


def test_unmodelled_aggressor_driver_is_an_ideal_source_with_its_edge(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    assert glitch.deck_gap(case, parsed, libs, ports) is None
    text, _, drivers = glitch.deck(case, parsed, libs, "c", "m", "VDD", "VSS", {"dff": ports["dff"], "inv": ports["inv"]},
                                   t_switch=6e-9, shifts={})
    assert "Xadrv0" in text
    assert glitch.stepped_aggressors(case, parsed, libs, ports) == set()  # the window bound steps what the deck steps
    del ports["inv"]  # the aggressor's (and victim's) cell has no subcircuit
    assert "victim driver INV/Y" in glitch.deck_gap(case, parsed, libs, ports)
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ports["dff"]}
    agg_spef = glitch.read_spef(spef(tmp_path))
    agg_spef["nets"]["aggr"]["driver"]["cell"] = "PADIN"
    text, _, _ = glitch.deck(case, agg_spef, libs, "c", "m", "VDD", "VSS", ports, t_switch=6e-9, shifts={})
    assert "VA0 asrc_0 0 EXP(0.0 5" in text and "Xadrv0" not in text and "R_aggr" not in text
    assert glitch.stepped_aggressors(case, agg_spef, libs, ports) == {"aggr"}


def test_linear_rc_bound_tier(tmp_path):
    # Margin 1.5 V: the charge-sharing bound (5 V x 4 / 16 fF = 1.25 V) is within it, the
    # resistive value through 1 Mohm is not, and the linear deck (1 mV per aggressor) cannot
    # go below the charge-sharing bound.
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))

    def ngspice(argv, cwd):
        names = re.findall(r"^\.meas tran (\S+) MAX", Path(argv[-1]).read_text(), re.M)
        return SimpleNamespace(returncode=0, stdout="\n".join(f"{n} = 1.0e-03 at= 6e-09" for n in names), stderr="")

    def runner(argv, cwd):
        return ngspice(argv, cwd) if argv[0] == "ngspice" or "ngspice" in argv else engine(argv, cwd)
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, runner, tmp_path / "run", pdk_holding(1e6))
    victim = [c for c in cases if c["net"] == "victim"]
    assert all(c["rc_bound"]["resistive_v"]["u_rcv:A"] > 1.5 for c in victim)
    assert {c["reason"] for c in victim} == {"linear_bound"} and result["safe_by_linear_bound"] == len(victim)
    assert all(c["linear_bound"]["nodes"]["u_rcv:A"] == pytest.approx(1.25) for c in victim)
    text, probes, stop = glitch.linear_deck(victim[:1], parsed)
    assert "RHc0a0_ c0a0_n_u_drv_Y 0 1000000" in text and "Vc0a0_ c0a0_src 0 EXP(0 5" in text
    assert stop > 1e-9 and set(probes[0]) == {"u_drv:Y", "u_rcv:A", "u_ff:CLK"}


PORT_SPEF = SPEF.replace("*I *3:Y O *D INV", "*P in_a I").replace("*3:Y", "in_a")


@pytest.mark.parametrize("case", ["pdk", "split_pin", "sdc", "config", "unavailable", "no_readback"])
def test_glitch_input_driver_precedence(tmp_path, monkeypatch, case):
    Config = pytest.importorskip("librelane.config").Config
    from flow_ic_checks import DesignFormat, GlitchNoise
    from flow_native_adapters import Commands

    def load(data, variables, **kwargs):
        assert (kwargs["pdk_root"], kwargs["pdk"], kwargs["scl"]) == (str(tmp_path), "test", "logic")
        if case == "unavailable":
            raise ValueError("missing PDK")
        if case == "split_pin":
            return {"SYNTH_DRIVING_CELL": "INV", "SYNTH_DRIVING_CELL_PIN": "Y"}, None
        return {"SYNTH_DRIVING_CELL": "DFF/Q" if case in ("sdc", "config") else "INV/Y"}, None

    monkeypatch.setattr(Config, "load", staticmethod(load))
    config = dict(PDK_ROOT=tmp_path, PDK="test", STD_CELL_LIBRARY="logic", DESIGN_NAME="top",
                  DEFAULT_CORNER="nom", STA_CORNERS=["nom"], VDD_PIN="VDD", GND_PIN="VSS")
    if case == "config":
        config["SYNTH_DRIVING_CELL"] = "INV/Y"
    text = "set_input_transition 0.1 [get_ports {in_a}]\n"
    if case == "sdc":
        text += "set_driving_cell -lib_cell INV -pin Y [get_ports {in_a}]\n"
    ports = glitch.resolved_sdc_drivers(text) if case != "no_readback" else None
    monkeypatch.setattr(glitch, "sta_slews", lambda *a: {"_ports": ports, "_unannotated": set()})
    monkeypatch.setattr(Commands, "run", staticmethod(engine))
    path = tmp_path / "input.spef"
    path.write_text(PORT_SPEF)
    library(tmp_path, vil=1.5, vih=3.5)
    owner = SimpleNamespace(config=config, toolbox=SimpleNamespace(
        get_timing_files_categorized=lambda *_: (None, [str(tmp_path / "probe.lib")], None, None),
        filter_views=lambda *_: [path]))
    state = {DesignFormat.SPEF: {"nom": path}, DesignFormat.NETLIST: "top.v", DesignFormat.SDC: "top.sdc"}
    prepared = GlitchNoise.prepare(owner, state, tmp_path, 1, engine)
    _, _, cases, _, _, result, _ = prepared["analysed"][0]
    victim = [c for c in cases if c["port"] == "in_a"]
    if case in ("unavailable", "no_readback"):
        assert {(c["verdict"], c["reason"]) for c in victim} == {("NOT_MEASURED", "no_declared_port_driver")}
    else:
        source = {"sdc": "set_driving_cell", "config": "design_config"}.get(case, "librelane_pdk_default")
        assert {(c["declared_driver"], c["driver"], c["driver_pin"]) for c in victim} == {(source, "INV", "Y")}
        if case != "sdc":
            assert result["input_drivers"]["in_a"] == {"source": source, "cell": "INV", "pin": "Y"}


def test_glitch_input_driver_installed_scl(tmp_path):
    import os
    pytest.importorskip("librelane")
    root = os.environ.get("PDK_ROOT")
    if not root or not (Path(root) / "sky130A").is_dir():
        pytest.skip("needs the installed sky130A PDK")
    from sdc_environment import glitch_input_driver

    driver = glitch_input_driver(dict(PDK_ROOT=root, PDK="sky130A", STD_CELL_LIBRARY="sky130_fd_sc_hd",
                                      DESIGN_NAME="top"), tmp_path)
    assert driver["source"] == "librelane_pdk_default"
    assert driver["cell"].startswith("sky130_fd_sc_hd__") and driver["pin"]


def test_input_port_net_without_a_declared_driver_is_unresolved(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    path = tmp_path / "port.spef"
    path.write_text(PORT_SPEF)
    _, cases, result = glitch.analyze_corner(path, libs, engine, tmp_path / "p", pdk_holding(100.0),
                                             {"_unannotated": set(), "_ports": {}})
    victim = [c for c in cases if c["net"] == "victim"]
    assert {(c["scope"], c["verdict"], c["reason"]) for c in victim} == {("core", "NOT_MEASURED", "no_declared_port_driver")}
    assert all("in_a" in c["verdict_basis"] for c in victim)
    assert glitch.row_verdict([result])[0] is None


@pytest.mark.parametrize("coupled", [False, True])
@pytest.mark.parametrize("rise", [0, 2])
def test_zero_drive_with_partial_transition_does_not_hold_a_port(tmp_path, coupled, rise):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    path = tmp_path / "port.spef"
    path.write_text(PORT_SPEF if coupled else PORT_SPEF.replace("0.004", "0"))
    parsed = glitch.read_spef(path)
    ports = glitch.resolved_sdc_drivers(
        "set_input_transition -fall -min 0.0700 [get_ports {in_a}]\n"
        f"set_drive -rise -max {rise} [get_ports {{in_a}}]\n"
        "set_drive -fall -max 0 [get_ports {in_a}]\n")
    glitch.declare_port_drivers(parsed, libs, ports)
    cases = glitch.judge(glitch.victims(parsed, libs), libs)
    victim = [c for c in cases if c["port"] == "in_a"]
    assert {c["state"] for c in victim} == {"low", "high"}
    assert all(bool(c["aggressors"]) == coupled and c["holding_ohm"] is None for c in victim)
    assert {(c["verdict"], c["reason"]) for c in victim} == {("NOT_MEASURED", "no_declared_port_driver")}


@pytest.mark.parametrize("source", ["design_config", "librelane_pdk_default"])
def test_distributed_port_driver_identity(tmp_path, source):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    path = tmp_path / "port.spef"
    path.write_text(PORT_SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *5:Y 0.002")
                    .replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *5:Y *1:1 0.002"))
    parsed = glitch.read_spef(path)
    glitch.declare_port_drivers(parsed, libs, {}, fallback={"cell": "INV", "pin": "Y", "source": source})
    case = next(c for c in glitch.victims(parsed, libs) if c["net"] == "victim")
    assert case["endpoint_gaps"]["aggr"]["reason"] == "coupling terminals are distinct in the extracted circuit"
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    assert glitch.deck_gap(case, parsed, libs, ports) is None
    del parsed["nets"]["victim"]["driver"]["declared"]
    assert "inconsistent extracted instance" in glitch.deck_gap(case, parsed, libs, ports)


def test_declared_port_driver_holds_the_victim(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    path = tmp_path / "port.spef"
    path.write_text(PORT_SPEF)
    sdc = ("set_driving_cell -lib_cell INV -pin {Y} -input_transition_rise 0 [get_ports {in_a}]\n"
           "set_drive -rise 2.5 [get_ports {in_b}]\nset_drive -fall 2 [get_ports {in_b}]\n")
    ports = glitch.resolved_sdc_drivers(sdc)
    assert ports == {"in_a": {"cell": "INV", "pin": "Y"}, "in_b": {"ohm": {"high": 2.5, "low": 2.0}}}
    _, cases, result = glitch.analyze_corner(path, libs, engine, tmp_path / "c", pdk_holding(100.0),
                                             {"_unannotated": set(), "_ports": ports})
    victim = [c for c in cases if c["net"] == "victim"]
    assert {(c["driver"], c["declared_driver"], c["holding_basis"]) for c in victim} == {
        ("INV", "set_driving_cell", glitch.HOLDING_LABEL)}
    assert {c["reason"] for c in victim} == {"bound"}
    # A declared resistance: the case is held by it (library resistance unit = time / capacitance).
    ports = {"in_a": {"ohm": {"low": 2.0, "high": 2.5}}}
    _, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "r", None,
                                        {"_unannotated": set(), "_ports": ports})
    low = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    assert low["holding_basis"] == glitch.DECLARED_LABEL
    assert low["holding_ohm"] - low["wire_ohm"] == pytest.approx(2000.0)
    parsed = glitch.read_spef(path)
    glitch.declare_port_drivers(parsed, libs, ports)
    ports_map = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    assert glitch.deck_gap(low, parsed, libs, ports_map) is None
    text, _, _ = glitch.deck(low, parsed, libs, "c", "m", "VDD", "VSS", ports_map, t_switch=6e-9, shifts={})
    assert "RDECL n_in_a 0 2000" in text and "Xvdrv" not in text


def test_tier2_deck_aligns_ideal_aggressor_edges_in_one_pass(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    text, _, _ = glitch.deck(case, parsed, libs, "c", "m", "VDD", "VSS", ports, t_switch=6e-9, shifts={}, ideal=True)
    tau = case["aggressors"][0]["ramp_s"]
    assert "Xadrv0" not in text and f"EXP(0.0 5.0 {round((6e-9 - tau * math.log(2)) / 1e-15) * 1e-15:.9g} {tau:.9g}" in text
    seen = []

    def run(argv, cwd):
        seen.append(Path(argv[-1]).name)
        return _fake_ngspice()(argv, cwd)
    result = glitch.simulate_case(case, parsed, libs, "c", "m", "VDD", "VSS", ports, tmp_path / "d", run, tmp_path,
                                  ideal=True)
    assert seen == ["aligned.sp"] and result["receiver_max_v"] == pytest.approx(0.3)


def test_a_contradiction_counts_only_where_the_receiver_stays_within_its_margin():
    case = {"receivers": [{"cell": "INV", "inst": "a", "pin": "A", "margin_v": 1.0, "bound_v": 0.5,
                           "state_changing_input": False}]}
    glitch._decide(case, {"receiver_max_v": 3.0, "receivers_v": {"a/A": 3.0}, "receivers_level_v": {"a/A": 3.0}})
    assert case["verdict"] == "FAIL" and case["bound_exceeded"] == []  # switched: Miller is outside the bound
    glitch._decide(case, {"receiver_max_v": 0.8, "receivers_v": {"a/A": 0.8}, "receivers_level_v": {"a/A": 0.8}})
    assert case["verdict"] == "PASS" and case["bound_exceeded"] == ["a/A"]


def test_window_offsets_move_aggressor_edges_and_reuse_the_probe(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    decks = []

    def run(argv, cwd):
        decks.append((Path(argv[-1]).name, Path(argv[-1]).read_text()))
        return _fake_ngspice()(argv, cwd)
    aligned = glitch.simulate_case(case, parsed, libs, "c", "m", "VDD", "VSS", ports, tmp_path / "a", run, tmp_path)
    # one aggressor: no shift, so the aligned deck is the probe deck itself and ngspice runs once
    assert [name for name, _ in decks] == ["probe.sp"] and aligned["shifts"] == {"aggr": 0.0}
    probe_text = decks[0][1]
    assert glitch.deck(case, parsed, libs, "c", "m", "VDD", "VSS", ports, t_switch=6e-9, shifts={})[0] == \
        glitch.deck(case, parsed, libs, "c", "m", "VDD", "VSS", ports, t_switch=6e-9, shifts=aligned["shifts"])[0]
    assert "\n.control\nset num_threads=1\n" in probe_text
    assert "tran 2p 2e-08" in probe_text and aligned["receiver_max_v"] == pytest.approx(0.3)
    decks.clear()
    # moved 2 ns earlier: the deck is 2 ns longer and the earliest edge stays at 6 ns
    moved = glitch.simulate_case(case, parsed, libs, "c", "m", "VDD", "VSS", ports, tmp_path / "w", run, tmp_path,
                                 offsets={"aggr": -2e-9}, shifts=aligned["shifts"])
    assert [name for name, _ in decks] == ["aligned.sp"]
    assert "tran 2p 2.2e-08" in decks[0][1] and re.search(r"VS\d+ adrv0_A 0 PWL\(0 \S+ 6e-09 ", decks[0][1])
    assert moved["receiver_max_v"] == pytest.approx(0.3)
    decks.clear()
    glitch.simulate_case(case, parsed, libs, "c", "m", "VDD", "VSS", ports, tmp_path / "delayed", run,
                         tmp_path, offsets={"aggr": -2e-9}, shifts=aligned["shifts"], start_delay=7e-9)
    assert [name for name, _ in decks] == ["aligned.sp"]
    assert "tran 2p 2.9e-08" in decks[0][1]
    assert re.search(r"VS\d+ adrv0_A 0 PWL\(0 \S+ 1.3e-08 ", decks[0][1])


def _measured_0051(step_ramp_s=None):
    """Subservient IC, max_ss_100C, victim _0051_ held low by nor2_1 (gn40-sub-ic-force7):
    holding 5389.5 ohm, 1.111 fF of coupling to 5 aggressors, 3.927 fF in all, swing 1.6 V,
    a resistive value of 0.0525 V; the tier-2 deck gave 0.155 V at _1198_/D (margin 0.7515 V)."""
    total, coupling, ohm, swing = 3.9267933e-15, 1.1113343e-15, 5389.538620442177, 1.6
    tau = coupling * swing / (0.05248261355109899 / ohm)  # the OpenSTA edge giving that value
    nets = [f"a{k}" for k in range(5)]
    entry = {"res": [], "caps": [("v:1", total - coupling)], "driver": {"node": "v:1"},
             "pairs": [("v:1", f"{n}:1", n, coupling / 5) for n in nets]}
    case = {"sinks": [{"node": "v:1"}],
            "aggressors": [{"net": n, "cc_f": coupling / 5, "swing_v": swing, "ramp_s": tau} for n in nets]}
    return case, entry, ohm, swing, tau, total


def test_resistive_value_under_predicts_an_aggressor_the_deck_switches_as_a_step():
    case, entry, ohm, swing, tau, total = _measured_0051()
    resistive = glitch.resistive_bound(case, entry, ohm, swing)["nodes"]["v:1"]
    assert resistive == pytest.approx(0.05248, rel=1e-3)
    # The deck's measured bump on _0051_ (0.155 V) is above it, and so is the lumped victim with
    # one of the five aggressors switched as the deck's near step (1 ps) instead of its edge.
    assert 0.155 > resistive
    taus = [tau] * 4 + [1e-12]
    cc, v, peak, t, dt = entry["pairs"][0][3], 0.0, 0.0, 0.0, 1e-14
    while t < 3e-9:
        injected = sum(cc * swing / k * math.exp(-t / k) for k in taus)
        v += dt * (injected - v / ohm) / total
        peak, t = max(peak, v), t + dt
    assert peak > 1.5 * resistive


def test_tier1_bound_holds_for_any_edge_and_never_drops_below_the_resistive_value():
    case, entry, ohm, swing, _, total = _measured_0051()
    bound = glitch.rc_bound(case, entry, ohm, swing)
    shared = 1.1113343e-15 / total * swing
    assert bound["charge_sharing_v"] == pytest.approx(shared)
    assert bound["nodes"]["v:1"] == pytest.approx(shared) and bound["driver_v"] == pytest.approx(shared)
    assert bound["nodes"]["v:1"] >= 0.155  # the simulated bump of _0051_
    assert bound["nodes"]["v:1"] >= glitch.resistive_bound(case, entry, ohm, swing)["nodes"]["v:1"]
    # Every aggressor a step, every one at the worst instant: the lumped victim stays below it.
    v = shared  # all charge shared at once, the holding driver only discharges it afterwards
    assert v <= bound["nodes"]["v:1"] * (1 + 1e-12)
    # A distributed victim: the divider of the node an aggressor couples to, not the net's average.
    entry = {"res": [("v:1", "v:2", 500.0)], "caps": [("v:1", 9e-15), ("v:2", 1e-16)], "driver": {"node": "v:1"},
             "pairs": [("v:2", "a0:1", "a0", 1e-15)]}
    case = {"sinks": [{"node": "v:2"}], "aggressors": [{"net": "a0", "cc_f": 1e-15, "swing_v": 1.6, "ramp_s": 1e-9}]}
    assert glitch.charge_sharing_bound(case, entry, 1.6) == pytest.approx(1.6 * 1e-15 / 1.1e-15)
    assert glitch.rc_bound(case, entry, 1000.0, 1.6)["nodes"]["v:2"] == pytest.approx(1.6 * 1e-15 / 1.1e-15)


# ------------------------------------------- two-stage tier-2 numerics (owner step-70 plan D4)
def _two_stage_case(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    return case, (parsed, libs, "cells.sp", "models.sp", "VDD", "VSS", ports)


def test_original_numerics_deck_is_unchanged_and_candidate_only_adds_step_and_options(tmp_path):
    case, args = _two_stage_case(tmp_path)
    decks = {}

    def run(argv, cwd):
        decks[argv[-1]] = Path(argv[-1]).read_text()
        return _fake_ngspice()(argv, cwd)
    original = glitch.simulate_case(case, *args, tmp_path / "o", run, tmp_path)
    candidate = glitch.simulate_case(case, *args, tmp_path / "c", run, tmp_path,
                                     numerics=glitch.TWO_STAGE["gf180mcuD"])
    texts = {Path(k).parent.name + "/" + Path(k).name: v for k, v in decks.items()}
    base, cand = texts["o/probe.sp"], texts["c/probe.sp"]
    assert re.search(r"(?m)^tran 2p \S+$", base) and "\n.option method=gear\n" in base
    entry = glitch.TWO_STAGE["gf180mcuD"]
    assert re.search(rf"(?m)^tran 2p \S+ 0 {entry['tmax']}$", cand)
    assert f"\n.option method=gear {entry['options']}\n" in cand
    # the two decks differ only in those two lines and the output folder
    strip = lambda t: re.sub(r"(?m)^(tran .*|\.option method=gear.*|wrdata \S+)", "", t)  # noqa: E731
    assert strip(base) == strip(cand)
    assert original["receiver_max_v"] == pytest.approx(candidate["receiver_max_v"])


def test_sharded_round_requires_each_prepared_case_once(tmp_path, monkeypatch):
    import json
    import pytest

    from glitch_shards import GlitchShards, IncompleteRound

    shards = GlitchShards(tmp_path)
    first, second, third = ({"reason": "pending"} for _ in range(3))
    analysed = [
        ("tt", {}, [first, second], [], (), {}, {}),
        ("ss", {}, [third], [], (), {}, {}),
        ("ff", {}, [], [], (), {}, {}),
    ]
    pending = [(case, None) for case in (first, second, third)]
    shards.save({"analysed": analysed, "slews": {"_unannotated": {"u/A"}, "u/A": (0.0, 1.0)}})
    assert shards.load()["analysed"] == analysed
    assert shards.load()["slews"] == {"_unannotated": {"u/A"}, "u/A": (0.0, 1.0)}
    monkeypatch.setattr(shards, "_prepare_views", lambda *_: None)

    def merge(**options):
        return shards.merge("tier2", analysed, pending, {}, 8, **options)

    with pytest.raises(IncompleteRound, match="0/3"):
        merge()
    results = tmp_path / "tier2" / "results"

    def publish(name, corner, offset, index, round_name="tier2"):
        path = results / f"{name}.json"
        native = [[index, {"error": f"native case {index}"}, 2.0, 0.0]]
        path.write_text(json.dumps([round_name, corner, offset, offset + 1, 2, native]))
        return path

    publish("1-third", 1, 0, 2)
    publish("2-second", 0, 1, 1)
    with pytest.raises(IncompleteRound, match="2/3"):
        merge()
    assert first == second == third == {"reason": "pending"}
    def simulate_missing(cases, *, collect_records):
        assert cases == [(first, None)]
        collect_records([(0, {"error": "native case 0"}, 2.0, 0.0)])

    partial = merge(simulate_missing=simulate_missing)
    assert partial["simulated_decks"] == 3
    assert [case["simulation"]["error"] for case, _ in pending] == [
        "native case 0", "native case 1", "native case 2"]

    publish("3-first", 0, 0, 0)
    duplicate = publish("4-duplicate", 0, 0, 0)
    with pytest.raises(IncompleteRound, match="duplicate"):
        merge(simulate_missing=simulate_missing)
    duplicate.unlink()
    wrong_round = publish("5-wrong-round", 0, 0, 0, round_name="tier2_reopen_1")
    with pytest.raises(IncompleteRound, match="invalid range"):
        merge()
    wrong_round.unlink()

    result = merge()
    assert result["workers"] == 2 and result["simulated_decks"] == 3
    assert [case["simulation"]["error"] for case, _ in pending] == [
        "native case 0", "native case 1", "native case 2"]
    assert all(case["verdict"] == "NOT_MEASURED" for case, _ in pending)


def test_two_stage_clear_pass_still_records_shadow_alignment(tmp_path, monkeypatch):
    import glitch_judgement_shadow as shadow

    case, (spef, libs, cells, models, power, ground, ports) = _two_stage_case(tmp_path)
    settings = glitch.TWO_STAGE["gf180mcuD"]
    trial = {"receiver_max_v": 0.1, "passes": [], "shifts": {"source": 0.0}}
    calls = []
    candidate_models = tmp_path / "candidate_models.sp"
    candidate_models.touch()

    def simulate(case, spef, libs, cells, models, *args, **kwargs):
        calls.append((models, kwargs["numerics"]))
        return trial

    def alignment(case, aligned, spef, slews, waveforms, replay, trigger_band=None, reference_levels=None):
        assert aligned is trial
        assert trigger_band(0.5) == max(2 * settings["candidate_error_v"], 0.005)
        assert replay({"source": 1e-9}, aligned["shifts"])["shadow_numerics"] == "candidate"
        return {"status": "PASS"}

    monkeypatch.setattr(glitch, "spice_views", lambda *_: (cells, models, ports))
    monkeypatch.setattr(glitch, "deck_gap", lambda *_: None)
    monkeypatch.setattr(glitch, "simulate_case", simulate)
    monkeypatch.setattr(glitch, "candidate_decides", lambda *_: True)
    monkeypatch.setattr(
        glitch, "resolve", lambda pending, seconds, simulate, workers, **kwargs: simulate(*pending[0]),
    )
    monkeypatch.setattr(shadow, "alignment", alignment)

    def native(*_):
        pytest.fail("the stub replaces the native transient")

    replays = {}
    result = glitch.settle([(case, ("corner", spef, libs, None))], cell_sources=[], tech_dir=tmp_path,
                           power=power, ground=ground, folder=tmp_path, run=native, seconds=None,
                           workers=1, two_stage=settings, judgement_shadow=replays,
                           prepared_views={"corner": (tmp_path, cells, models, ports)})
    assert result["numerics"] == settings["candidate"]
    assert result["receiver_max_v"] == trial["receiver_max_v"]
    assert case["alignment_shadow"] == {"status": "PASS"}
    assert id(case) in replays
    assert calls == [(candidate_models, settings), (candidate_models, settings)]


def test_shadow_alignment_detects_owner_two_source_counterexample():
    import math
    from glitch_judgement_shadow import alignment_ratios

    dt, horizon = 1e-12, 20e-9
    def response(tau, c):
        decay = 1e-9
        return [c * decay / (decay - tau) * (math.exp(-age / decay) - math.exp(-age / tau))
                for i in range(23000) for age in (i * dt,)]

    case = {"aggressors": [{"net": "fast", "ramp_s": 0.1e-9}, {"net": "slow", "ramp_s": 4e-9}],
            "receivers": [{"node": "victim", "inst": "rx", "pin": "A", "margin_v": 0.230}],
            "holding_basis": glitch.HOLDING_LABEL, "holding_ohm": 1000, "wire_ohm": 0}
    curves = {"dt": dt, "h": {"fast": {"victim": response(0.1e-9, 0.2)},
                             "slow": {"victim": response(4e-9, 0.5)}}}
    windows = ({"fast": (5e-9, 5e-9), "slow": (5e-9, 6.110724311e-9)}, 10e-9)
    plan = alignment_ratios(case, curves, horizon, windows)["rx/A"]
    assert plan["aligned_linear_v"] == pytest.approx(0.2257847, abs=1e-6)
    assert plan["worst_linear_v"] == pytest.approx(0.2335977, abs=1e-6)
    assert plan["offsets_s"]["slow"] - plan["offsets_s"]["fast"] == pytest.approx(1.110724311e-9, abs=1e-12)


def test_shadow_alignment_owner_counterexample_native(tmp_path):
    import shutil
    from subprocess import run

    if not shutil.which("ngspice"):
        pytest.skip("native ngspice is not installed")

    def peak(slow_start):
        deck = tmp_path / f"rc-{slow_start}.sp"
        deck.write_text(
            "* Two-aggressor alignment counterexample\n"
            "Rhold v 0 1k\nCg v 0 0.3p\nCfast v f 0.2p\nCslow v s 0.5p\n"
            "Vfast f 0 EXP(0 1 4.930685282n 0.1n 1 0.1n)\n"
            f"Vslow s 0 EXP(0 1 {slow_start}n 4n 1 4n)\n"
            ".tran 1p 20n 0 1p\n.meas tran peak MAX v(v)\n.end\n"
        )
        result = run(["ngspice", "-b", str(deck)], cwd=tmp_path, capture_output=True, text=True, check=True)
        return float(re.search(r"(?m)^peak\s*=\s*([-+\deE.]+)", result.stdout)[1])

    aligned, delayed = peak(2.227411278), peak(3.338135589)
    assert aligned == pytest.approx(0.2257847, abs=1e-6)
    assert delayed == pytest.approx(0.2335977, abs=1e-6)
    assert aligned < 0.230 < delayed


def test_near_step_shadow_uses_ref_b_only_inside_calibrated_error():
    from glitch_judgement_shadow import near_step_numerics

    case = {"receivers": [{"inst": "u", "pin": "A", "margin_v": 0.230},
                          {"inst": "v", "pin": "B", "margin_v": 0.230}]}
    baseline = {"receivers_level_v": {"u/A": 0.227, "v/B": 0.219}}
    ref_b = lambda: {"receivers_level_v": {"u/A": 0.231, "v/B": 0.239}}
    assert near_step_numerics(case, baseline, {"a"})["status"] == "NOT_MEASURED"
    assert near_step_numerics(case, baseline, {"a"}, 0.01, ref_b)["status"] == "NOT_APPLICABLE"
    assert near_step_numerics(case, baseline, {"a"}, 0.02, ref_b)["failing_receivers"] == ["u/A"]
    assert near_step_numerics(case, baseline, {"a"}, 0.02, lambda: {})["status"] == "NOT_MEASURED"


def test_upstream_shadow_reuses_native_pulse_on_the_same_held_pin(tmp_path):
    from glitch_judgement_shadow import _input_pulse

    deck = tmp_path / "aligned.sp"
    deck.write_text("VS1 vdrv_A 0 1\nVS2 vdrv_B 0 1\n.control\ntran 2p 2e-8\n.endc\n")
    run = _input_pulse("A", 8e-9, [(-1e-9, 0), (0, -0.2), (1e-9, 0)],
                       lambda argv, cwd: Path(argv[-1]).read_text())
    text = run(["ngspice", "-b", deck], tmp_path)
    assert "VS1 vdrv_A 0 PWL(0 1 5e-9 1" in text
    assert "+ 8e-09 0.8" in text
    assert "VS2 vdrv_B 0 1" in text


def test_upstream_shadow_keeps_signed_excursion_at_permitted_offsets(tmp_path):
    from glitch_judgement_shadow import _receiver_pulse

    deck = tmp_path / "aligned.sp"
    wave = tmp_path / "aligned.txt"
    deck.write_text(f"wrdata {wave} v(n_rx) vibeic_sample\n")
    wave.write_text("0 1 0\n5.4e-9 1 1\n6e-9 1.03 2\n6.5e-9 1.10 3\n7e-9 0.96 4\n")
    pulse = _receiver_pulse({"node": "rx"}, [deck])

    assert pulse[0][0] == pytest.approx(-1.1e-9, abs=1e-15)
    assert pulse[2] == pytest.approx((0, 0.10))
    assert pulse[-1][1] == pytest.approx(-0.04)


@pytest.mark.parametrize("transient_suffix", ["", " 0 8p"])
def test_upstream_shadow_delays_local_edges_to_fit_the_complete_pulse(tmp_path, monkeypatch, transient_suffix):
    import glitch_judgement_shadow as shadow

    upstream = {"receivers": [{"inst": "u", "pin": "A"}]}
    victim = {"receivers": [{"inst": "v", "pin": "B", "margin_v": 0.3}],
              "simulation": {"receivers_level_v": {"v/B": 0.1}}}
    match = {"net": "source", "state": "high", "receiver": "u/A", "pin": "A"}
    offsets = {"late": 2e-9}
    monkeypatch.setattr(shadow, "_receiver_offsets", lambda *_: offsets)
    monkeypatch.setattr(shadow, "_receiver_pulse", lambda *_: [(-8e-9, 0), (0, -0.2), (14e-9, 0)])
    deck = tmp_path / "aligned.sp"
    deck.write_text(f"VS1 vdrv_A 0 1\ntran 2p 2e-8{transient_suffix}\n")

    def replay(received_offsets, instrument, start_delay):
        assert received_offsets == offsets
        assert start_delay == pytest.approx(8e-9, abs=1e-15)
        text = instrument(lambda *_: deck.read_text())(["ngspice", "-b", deck], tmp_path)
        points = [tuple(map(float, row.split()[1:3])) for row in text.splitlines() if row.startswith("+")]
        assert points[0] == pytest.approx((6e-9, 1), abs=1e-15)
        assert points[1] == pytest.approx((14e-9, 0.8), abs=1e-15)
        assert f"tran 2p 2.8e-08{transient_suffix}\n" in text
        return {"receivers_level_v": {"v/B": 0.2}}

    result = shadow._replay_upstream(
        victim, [match], [], {("source", "high"): upstream},
        {id(upstream): lambda *_: {"receiver_max_v": 0.2}, id(victim): replay})
    assert result["status"] == "PASS"


def test_upstream_shadow_keeps_pin_offsets_after_full_alignment_failed(monkeypatch):
    import glitch_judgement_shadow as shadow

    pin = {"inst": "u", "pin": "A", "node": "rx", "margin_v": 0.32}
    case = {"receivers": [pin], "holding_basis": shadow.glitch.HOLDING_LABEL,
            "holding_ohm": 2, "wire_ohm": 1, "aggressors": [{"ramp_s": 1e-9}]}
    aligned = {"receiver_max_v": 0.34, "receivers_level_v": {"u/A": 0.34}}
    offsets = {"aggressor": -2e-9}
    monkeypatch.setattr(shadow.glitch, "_window_spans", lambda *_: (({}, 20e-9), None))
    monkeypatch.setattr(shadow.glitch, "linear_deck", lambda *_: (None, None, 20e-9))
    monkeypatch.setattr(shadow, "alignment_ratios", lambda *_: {"u/A": {"offsets_s": offsets}})

    case["alignment_shadow"] = shadow.alignment(
        case, aligned, {}, {}, lambda _: {}, lambda *_: pytest.fail("not an aligned PASS"))
    assert case["alignment_shadow"]["status"] == "NOT_APPLICABLE"
    assert case["alignment_shadow"]["receivers"] == {}
    assert shadow._receiver_offsets(case, "u/A") == offsets


@pytest.mark.parametrize("damage", ["missing", "damaged", "stale", "zero", "short"])
def test_shadow_ratio_requires_a_fresh_complete_native_transient(tmp_path, monkeypatch, damage):
    from glitch_judgement_shadow import linear_waveforms

    folder = tmp_path / "linear"
    def fake_linear(case, spef, directory, run, period):
        deck = directory / "window_linear.sp"
        deck.write_text(f"wrdata {directory / 'window_linear.txt'} v(rx)\n")
        run(["ngspice", "-b", deck], directory)
        pytest.fail("incomplete linear waveform reached the ratio calculation")

    def native(argv, cwd):
        rows = {"damaged": "0 0\n1e-12 broken\n", "short": "0 0\n1e-12 0.1\n", "zero": ""}
        if damage in rows:
            (cwd / "window_linear.txt").write_text(rows[damage])
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 3\n", stderr="")

    if damage == "stale":
        folder.mkdir()
        (folder / "window_linear.txt").write_text("0 0\n1e-12 0.1\n2e-12 0.2\n")
    monkeypatch.setattr(glitch, "linear_waveforms", fake_linear)
    with pytest.raises((ValueError, FileExistsError)):
        linear_waveforms({}, {}, folder, native, 10e-9)


def _shadow_settle(tmp_path, monkeypatch, simulate, alignment, **settings_options):
    import glitch_judgement_shadow as shadow

    case, (spef, libs, cells, models, power, ground, ports) = _two_stage_case(tmp_path)
    settings = glitch.TWO_STAGE["gf180mcuD"]
    monkeypatch.setattr(glitch, "spice_views", lambda *_: (cells, models, ports))
    monkeypatch.setattr(glitch, "deck_gap", lambda *_: None)
    monkeypatch.setattr(glitch, "simulate_case", simulate)
    monkeypatch.setattr(
        glitch, "resolve", lambda pending, seconds, simulate, workers, **kwargs: simulate(*pending[0]),
    )
    monkeypatch.setattr(shadow, "alignment", alignment)

    def native(*_):
        pytest.fail("the stub replaces the native transient")

    replays = {}
    result = glitch.settle([(case, ("corner", spef, libs, None))], cell_sources=[], tech_dir=tmp_path,
                           power=power, ground=ground, folder=tmp_path, run=native, seconds=None,
                           workers=1, two_stage=settings, judgement_shadow=replays,
                           prepared_views={"corner": (tmp_path, cells, models, ports)}, **settings_options)
    return case, settings, models, result, replays


def test_shadow_replay_follows_the_native_d4_stages(tmp_path, monkeypatch):
    """A candidate replay inside the guard band goes to the original transient, and an original PASS
    within the original numerics' error of the margin goes to REF-B, as the native decision does."""
    trial = {"receiver_max_v": 0.1, "passes": [], "shifts": {"source": 0.0}, "stage": "trial"}
    calls, seen = [], {}
    (tmp_path / "candidate_models.sp").touch()

    def simulate(case, spef, libs, cells, models, *args, **kwargs):
        numerics = kwargs["numerics"]
        calls.append((Path(models).name, numerics))
        if not kwargs.get("offsets"):
            return trial
        stage = ("original" if numerics is None else "candidate" if numerics is glitch.TWO_STAGE["gf180mcuD"]
                 else "reference")
        return {"receiver_max_v": 0.2, "passes": [], "receivers_level_v": {}, "stage": stage}

    def alignment(case, aligned, spef, slews, waveforms, replay, trigger_band=None, reference_levels=None):
        seen["result"] = replay({"source": 1e-9}, aligned["shifts"])
        return {"status": "PASS"}

    monkeypatch.setattr(glitch, "candidate_decides", lambda case, result, two_stage: result is trial)
    monkeypatch.setattr(glitch, "reference_decides", lambda case, result, error: result["stage"] == "original")
    case, settings, models, result, _ = _shadow_settle(tmp_path, monkeypatch, simulate, alignment)
    assert result["numerics"] == settings["candidate"]
    assert seen["result"]["shadow_numerics"] == "reference"
    assert seen["result"]["stage"] == "reference"
    assert calls[1:] == [("candidate_models.sp", settings), (Path(models).name, None),
                         (Path(models).name, {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS})]


def test_shadow_replay_keeps_an_original_fail_without_ref_b(tmp_path, monkeypatch):
    trial = {"receiver_max_v": 0.1, "passes": [], "shifts": {"source": 0.0}}
    calls, seen = [], {}

    def simulate(case, spef, libs, cells, models, *args, **kwargs):
        calls.append(kwargs["numerics"])
        return trial if not kwargs.get("offsets") else {"receiver_max_v": 0.9, "passes": [], "level": "high"}

    def alignment(case, aligned, spef, slews, waveforms, replay, trigger_band=None, reference_levels=None):
        seen["result"] = replay({"source": 1e-9}, aligned["shifts"])
        return {"status": "FAIL"}

    monkeypatch.setattr(glitch, "candidate_decides", lambda case, result, two_stage: result is trial)
    monkeypatch.setattr(glitch, "reference_decides", lambda *_: False)
    _, settings, _, _, _ = _shadow_settle(tmp_path, monkeypatch, simulate, alignment)
    assert seen["result"]["shadow_numerics"] == "original"
    assert calls[1:] == [settings, None]


@pytest.mark.parametrize("error", [TypeError("t"), ZeroDivisionError(), IndexError("i")])
def test_a_shadow_error_never_changes_the_row(tmp_path, monkeypatch, error):
    trial = {"receiver_max_v": 0.1, "passes": [], "shifts": {"source": 0.0}}

    def simulate(case, spef, libs, cells, models, *args, **kwargs):
        return trial

    def alignment(*args, **kwargs):
        raise error

    monkeypatch.setattr(glitch, "candidate_decides", lambda *_: True)
    case, settings, _, result, replays = _shadow_settle(tmp_path, monkeypatch, simulate, alignment)
    assert result["numerics"] == settings["candidate"]
    assert result["receiver_max_v"] == trial["receiver_max_v"]
    assert case["alignment_shadow"]["status"] == "NOT_MEASURED"
    assert type(error).__name__ in case["alignment_shadow"]["reason"]
    assert id(case) not in replays


def test_a_shadow_report_error_is_the_shadows_not_measured(monkeypatch):
    import glitch_judgement_shadow as shadow

    def broken(*_):
        raise ZeroDivisionError()

    monkeypatch.setattr(shadow, "report_cases", broken)
    report = shadow.guarded_report([], {"nets": {}}, [], {})
    assert report["status"] == "NOT_MEASURED" and report["evidence_class"] == "diagnostic"


def test_shadow_alignment_replays_inside_the_trigger_band():
    import glitch_judgement_shadow as shadow

    case = {"receivers": [{"inst": "rx", "pin": "A", "node": "n", "margin_v": 0.5}],
            "holding_basis": glitch.HOLDING_LABEL, "holding_ohm": 1000, "wire_ohm": 0,
            "aggressors": [{"net": "a", "ramp_s": 1e-10}]}
    aligned = {"receiver_max_v": 0.49, "receivers_level_v": {"rx/A": 0.49}, "shifts": {}}
    plan = {"rx/A": {"ratio": 1.0, "aligned_linear_v": 1.0, "worst_linear_v": 1.0, "offsets_s": {}, "instant_s": None}}
    replayed = []

    def replay(offsets, shifts):
        replayed.append(offsets)
        return {"receivers_level_v": {"rx/A": 0.495}}

    import unittest.mock as mock
    with mock.patch.object(shadow, "alignment_ratios", lambda *a, **k: plan), \
            mock.patch.object(glitch, "_window_spans", lambda *a: (None, "no window")), \
            mock.patch.object(glitch, "linear_deck", lambda *a: (None, None, 2e-8)), \
            mock.patch.object(glitch, "LINEAR_ALLOWANCE", 1.0):
        without = shadow.alignment(case, aligned, {}, None, lambda *_: None, replay)
        assert replayed == [] and without["receivers"]["rx/A"]["replayed"] is False
        banded = shadow.alignment(case, aligned, {}, None, lambda *_: None, replay,
                                  trigger_band=lambda margin: 0.02)
    assert replayed == [{}]
    assert banded["receivers"]["rx/A"]["replay_line_v"] == pytest.approx(0.48)
    assert banded["receivers"]["rx/A"]["status"] == "PASS"


def test_original_path_shadow_uses_the_ref_b_band_and_levels(tmp_path, monkeypatch):
    """On a case the original numerics measured and REF-B re-decided, the shadow starts from the REF-B
    levels and lowers its replay line by base_error_v, as the native reference_decides does."""
    aligned = {"receiver_max_v": 0.38, "passes": [], "shifts": {"source": 0.0},
               "receivers_level_v": {"rx/A": 0.38}}
    seen = {}

    def simulate(case, spef, libs, cells, models, *args, **kwargs):
        numerics = kwargs.get("numerics")
        if numerics is glitch.TWO_STAGE["gf180mcuD"]:
            return {"receiver_max_v": 0.38, "passes": []}
        if numerics:  # REF-B
            return {"receiver_max_v": 0.388, "passes": [], "receivers_level_v": {"rx/A": 0.388}}
        return aligned

    def alignment(case, levels, spef, slews, waveforms, replay, trigger_band=None, reference_levels=None):
        seen.update(levels=levels, band=trigger_band(0.39), reference=reference_levels)
        return {"status": "PASS"}

    monkeypatch.setattr(glitch, "candidate_decides", lambda *_: False)
    monkeypatch.setattr(glitch, "reference_decides", lambda *_: True)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *_: ())
    monkeypatch.setattr(glitch, "window_resolve", lambda case, aligned, *a, **k: aligned)
    case, settings, _, result, _ = _shadow_settle(tmp_path, monkeypatch, simulate, alignment)
    assert result["numerics"] == "REF-B"
    assert seen["levels"] is aligned
    assert seen["band"] == settings["base_error_v"]
    assert seen["reference"] == {"rx/A": 0.388}


@pytest.mark.parametrize("ref_b, replayed, status", [(0.388, True, "FAIL"), (0.395, None, None)])
def test_shadow_alignment_reviewer_example_sky130a(ref_b, replayed, status):
    """sky130A, margin 390 mV, original 380 mV, R 0.99: the plan replays (REF-B 388 mV gives
    388 x 0.99 x 1.02 = 391.8 mV >= 390 mV); a REF-B level above the margin is a FAIL by itself."""
    import unittest.mock as mock
    import glitch_judgement_shadow as shadow

    base_error = glitch.TWO_STAGE["sky130A"]["base_error_v"]
    case = {"receivers": [{"inst": "rx", "pin": "A", "node": "n", "margin_v": 0.39}],
            "holding_basis": glitch.HOLDING_LABEL, "holding_ohm": 1000, "wire_ohm": 0,
            "aggressors": [{"net": "a", "ramp_s": 1e-10}]}
    aligned = {"receiver_max_v": 0.38, "receivers_level_v": {"rx/A": 0.38}, "shifts": {}}
    plan = {"rx/A": {"ratio": 0.99, "aligned_linear_v": 1.0, "worst_linear_v": 0.99, "offsets_s": {},
                     "instant_s": None}}
    replays = []

    def replay(offsets, shifts):
        replays.append(offsets)
        return {"receivers_level_v": {"rx/A": 0.3905}}

    band = lambda margin: base_error if base_error > 0.01 * margin else 0.0
    with mock.patch.object(shadow, "alignment_ratios", lambda *a, **k: plan), \
            mock.patch.object(glitch, "_window_spans", lambda *a: (None, "no window")), \
            mock.patch.object(glitch, "linear_deck", lambda *a: (None, None, 2e-8)):
        # Without the band and the REF-B level (the rejected behaviour) the pin is not replayed.
        before = shadow.alignment(case, aligned, {}, None, lambda *_: None, replay)
        assert before["receivers"]["rx/A"]["replayed"] is False and replays == []
        result = shadow.alignment(case, aligned, {}, None, lambda *_: None, replay,
                                  trigger_band=band, reference_levels={"rx/A": ref_b})
    rows = result["receivers"]
    if ref_b > 0.39:
        assert rows == {} and result["status"] == "NOT_APPLICABLE"
        return
    row = rows["rx/A"]
    assert row["original_level_v"] == pytest.approx(ref_b)
    assert row["replay_line_v"] == pytest.approx(0.39 - base_error)
    assert row["replayed"] is replayed and replays == [{}]
    assert row["status"] == status


@pytest.mark.parametrize("reference", [{}, {"rx/A": float("nan")}, {"other/B": 0.30}])
def test_shadow_alignment_without_a_ref_b_reading_is_not_measured(reference):
    import glitch_judgement_shadow as shadow

    case = {"receivers": [{"inst": "rx", "pin": "A", "node": "n", "margin_v": 0.39}],
            "holding_basis": glitch.HOLDING_LABEL, "holding_ohm": 1000, "wire_ohm": 0,
            "aggressors": [{"net": "a", "ramp_s": 1e-10}]}
    aligned = {"receiver_max_v": 0.38, "receivers_level_v": {"rx/A": 0.38}, "shifts": {}}
    result = shadow.alignment(case, aligned, {}, None, lambda *_: pytest.fail("no waveform"),
                              lambda *_: pytest.fail("no replay"), reference_levels=reference)
    assert result["status"] == "NOT_MEASURED" and "REF-B did not read" in result["reason"]


def test_several_driving_cells_for_one_port_take_the_worst_for_each_role(tmp_path):
    """-min/-max (or -rise/-fall) set_driving_cell lines for one port: the weakest cell holds the
    victim, the strongest switches the net as an aggressor; set_drive keeps the largest resistance."""
    import copy
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    strong = copy.deepcopy(libs[0]["cells"]["INV"])
    for arc in strong["pins"]["Y"]["arcs"]:
        for key in ("cell_rise", "cell_fall"):
            arc[key]["values"] = [[v / 4 for v in row] for row in arc[key]["values"]]
    libs[0]["cells"]["INVS"] = strong
    sdc = ("set_driving_cell -lib_cell INVS -pin {Y} -min [get_ports {in_a}]\n"
           "set_driving_cell -lib_cell INV -pin {Y} -max [get_ports {in_a}]\n"
           "set_drive -rise -max 3 [get_ports {in_b}]\nset_drive -rise -min 2 [get_ports {in_b}]\n")
    ports = glitch.resolved_sdc_drivers(sdc)
    assert ports["in_a"]["cells"] == [("INVS", "Y"), ("INV", "Y")] and ports["in_b"]["ohm"] == {"high": 3.0}
    path = tmp_path / "port.spef"
    path.write_text(PORT_SPEF)
    parsed = glitch.read_spef(path)
    glitch.declare_port_drivers(parsed, libs, ports)
    driver = parsed["nets"]["victim"]["driver"]
    assert (driver["cell"], driver["aggressor"]) == ("INV", {"cell": "INVS", "pin": "Y"})
    assert glitch._switching(driver)["cell"] == "INVS" and glitch._switching({"cell": "INV"}) == {"cell": "INV"}

def test_netlist_ties_set_load_inputs_and_constrain_driver_plans(tmp_path):
    """An input the routed netlist ties to a constant (tie-high / tie-low cell) takes that value in the deck:
    a load's tied input is no longer forced to 0, and a driver plan never sets a tied input otherwise."""
    import copy
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    tieh = copy.deepcopy(libs[0]["cells"]["TIEL"])
    tieh["pins"]["Y"]["function"] = "1"
    libs[0]["cells"]["TIEH"] = tieh
    spef = {"divider": ":", "node_net": {"u_p:B": "one", "u_q:B": "zero", "u_r:B": "sig"},
            "nets": {"one": {"driver": {"cell": "TIEH", "pin": "Y"}}, "zero": {"driver": {"cell": "TIEL", "pin": "Y"}},
                     "sig": {"driver": {"cell": "INV", "pin": "Y"}}}}
    assert glitch.tied_value(spef, libs, "u_p", "B") == 1 and glitch.tied_value(spef, libs, "u_q", "B") == 0
    assert glitch.tied_value(spef, libs, "u_r", "B") is None and glitch.tied_value(spef, libs, None, "B") is None
    nand = libs[0]["cells"]["NAND2"]
    assert glitch.drive_plan(nand, "Y", 1, toggle=False)["static"] == {"A": 0, "B": 0}
    assert glitch.drive_plan(nand, "Y", 1, toggle=False, fixed={"A": 1})["static"] == {"A": 1, "B": 0}
    toggle = glitch.drive_plan(nand, "Y", 0, toggle=True, fixed={"A": 1})
    assert toggle["before"] == {"A": 1, "B": 0} and toggle["after"] == {"A": 1, "B": 1}
    assert glitch.drive_plan(nand, "Y", 0, toggle=False, fixed={"A": 0}) is None


def test_a_load_keeps_its_three_state_output_disabled(tmp_path):
    """A load whose output is three-state (an IO pad: high impedance while !OE) is held with the output off; the
    deck says so. Its input loading is what the deck net sees."""
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    text, _, _ = glitch.deck(case, parsed, libs, "c", "m", "VDD", "VSS", ports, t_switch=6e-9, shifts={})
    assert "load_output_disabled" not in text
    libs[0]["cells"]["DFF"]["pins"]["Q"] = {**libs[0]["cells"]["DFF"]["pins"]["Q"], "three_state": "RN"}
    text, _, _ = glitch.deck(case, parsed, libs, "c", "m", "VDD", "VSS", ports, t_switch=6e-9, shifts={})
    assert "* load_output_disabled" in text and "RN=1" in text
    assert re.search(r"^VS\d+ \w+_RN 0 5(\.0)?$", text, re.M)


def test_port_loads_come_from_the_written_back_constraints():
    sdc = ("set_load -pin_load 0.0334 [get_ports {pwm_out[0]}]\n"
           "set_load -min 0.01 [get_ports {a b}]\nset_load 0.02 [get_ports a]\n")
    assert glitch.resolved_sdc_loads(sdc) == {"pwm_out[0]": 0.0334, "a": 0.02, "b": 0.01}


# ---------------------------------------------- an IO-cell aggressor that never converges
def _io_aggressor_fixture(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    driver = parsed["nets"][case["aggressors"][0]["net"]]["driver"]
    cell = libs[0]["cells"][driver["cell"]]
    table = {"slew": [0.0], "load": [0.0, 1.0], "values": [[0.1, 0.3]]}
    cell["pins"][driver["pin"]]["arcs"] = [{"related": "A", "type": "combinational", "cell_rise": table,
                                            "cell_fall": table, "rise_transition": table, "fall_transition": table}]
    for pin in cell["pins"].values():
        pin["related_power"] = "VIO" if pin.get("direction") == "input" else None
    libs[0].update(time_s=1e-9, cap_f=1e-12, slew={"lower": 0.2, "upper": 0.8, "derate": 1.0})
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    return case, (parsed, libs, "cells.sp", "models.sp", "VDD", "VSS", ports), driver


def _transistor_never_converges(tmp_path):
    good = _fake_ngspice()
    failing = _fake_ngspice(aborted=True)

    def run(argv, cwd):
        return failing(argv, cwd) if "Xadrv" in Path(argv[-1]).read_text() else good(argv, cwd)
    return run


@pytest.mark.parametrize("level, verdict, reason", [
    (0.3, "PASS", "simulated"), (2.0, "NOT_MEASURED", "pad_model"), (None, "NOT_MEASURED", "deck_incomplete")])
def test_a_pad_whose_circuit_never_completes_is_a_near_step_that_can_only_clear(tmp_path, monkeypatch, level, verdict, reason):
    case, args, driver = _io_aggressor_fixture(tmp_path)
    case["receivers"] = [{**r, "margin_v": 1.5} for r in case["receivers"]]
    net, native = case["aggressors"][0]["net"], glitch._simulate_case
    decks = {}

    def simulate(case, *rest, near_step=frozenset(), **options):
        kind = "pad_step" if near_step else "circuit"
        good = native(case, *rest[:7], tmp_path / kind, _fake_ngspice(), *rest[9:], near_step=near_step, **options)
        decks[kind] = (tmp_path / kind / "probe.sp").read_text()
        if kind == "circuit" or level is None:
            return {"error": f"{kind} did not complete", "reason": "deck_incomplete", "passes": good["passes"]}
        pins = {f"{r['inst']}/{r['pin']}": level for r in case["receivers"]}
        return {**good, "receivers_v": pins, "receivers_level_v": pins, "receiver_max_v": level}
    monkeypatch.setattr(glitch, "_simulate_case", simulate)
    result = glitch.simulate_case(case, *args, tmp_path / "case", _fake_ngspice(), tmp_path)
    assert result["aggressor_model"] == {"model": glitch.PAD_STEP, "nets": [net], "transistor_deck": "circuit did not complete"}
    assert "Xadrv0" in decks["circuit"] and "Xadrv0" not in decks["pad_step"] and re.search(
        r"(?m)^VA0 asrc_0 0 EXP", decks["pad_step"])
    glitch._decide(case, result)
    assert (case["verdict"], case["reason"]) == (verdict, reason)
    # Every deck on a model says so, not the circuit decks before it: a case keeps its passes for all samples, so the
    # mark stays where another sample decides (standard_b_decision) and "aggressor_model" is gone.
    marks = [item.get("pad_models") for item in result["passes"]]
    assert marks[0] is None and marks[-1] == [net] and glitch.modelled_pads(result) == [net]
    assert "aggressor_model" in glitch._brief(case) and glitch._brief(case)["pad_models"] == [net]
    assert glitch.summary([case], 5.0)["pad_model_list"] == [
        {"net": "victim", "state": "low", "verdict": verdict, "pad_models": [net]}]


@pytest.mark.parametrize("pads, marked, verdict", [(["aggr"], False, "NOT_MEASURED"), (None, False, "NOT_MEASURED"),
                                                   ([], False, "PASS"), (["aggr"], True, "PASS")])
def test_an_unmarked_record_whose_pad_circuit_was_given_up_in_another_sample_decides_nothing(
        tmp_path, pads, marked, verdict):
    """The deciding sample ran on the circuit; the passes show that another one was repeated on something else."""
    case, _, _ = _io_aggressor_fixture(tmp_path)
    case["receivers"] = [{**r, "margin_v": 1.5} for r in case["receivers"]]
    case["pad_aggressors"] = pads
    pins = {f"{r['inst']}/{r['pin']}": 0.3 for r in case["receivers"]}
    run = lambda rows, retry: {"attempt": "window", "retry": retry, "reused_probe": False, "rows": rows}  # noqa: E731
    result = {"receivers_v": pins, "receivers_level_v": pins, "receiver_max_v": 0.3,
              "passes": [run(None, False), run(None, True), run(None, True), run(900, False)],
              **({"pads_marked": True} if marked else {})}
    assert glitch.pad_circuit_given_up(result) and not glitch.pad_circuit_given_up({"passes": result["passes"][3:]})
    glitch._decide(case, result)
    assert (case["verdict"], case["reason"]) == (verdict, "pad_model" if verdict == "NOT_MEASURED" else "simulated")
    assert not glitch.pad_circuit_given_up({"passes": [run(None, False), run(None, True), run(900, True)]})


@pytest.mark.parametrize("numerics, holds, given_up", [
    ("original", 0, False), ("REF-B", 0, False), ("reference_retry", 0, False), ("C2", 0, True), (None, 0, True),
    ("original", 2, False)])  # the original decks after candidate ones are the same hold's
def test_a_candidate_deck_that_decided_nothing_does_not_void_the_decks_that_did(tmp_path, numerics, holds, given_up):
    """A candidate deck with a retry never decides (candidate_decides): the original or REF-B decks after it do, and
    their own passes and mark say whether they stand on a pad's circuit."""
    case, _, _ = _io_aggressor_fixture(tmp_path)
    case.update(receivers=[{**r, "margin_v": 1.5} for r in case["receivers"]], pad_aggressors=["aggr"])
    pins = {f"{r['inst']}/{r['pin']}": 0.3 for r in case["receivers"]}
    run = lambda attempt, rows, retry: {"attempt": attempt, "retry": retry, "reused_probe": False, "rows": rows}  # noqa: E731
    result = {"receivers_v": pins, "receivers_level_v": pins, "receiver_max_v": 0.3, **({"numerics": numerics} if numerics else {}),
              **({"hold_scenarios": [{"tier": None}] * holds} if holds else {}),
              "passes": [run("candidate_probe", 900, False), run("candidate_aligned", None, False),
                         run("candidate_aligned", None, True), run("candidate_aligned", None, True),
                         run("candidate_aligned", 900, False), run("probe", 900, False), run("aligned", 900, False)]}
    assert glitch.pad_circuit_given_up(result) == given_up
    glitch._decide(case, result)
    assert case["verdict"] == ("NOT_MEASURED" if given_up else "PASS")
    decided = {**result, "passes": [*result["passes"][:5], run("aligned", None, False), run("aligned", None, True),
                                    run("aligned", None, True), run("aligned", 900, False)]}
    assert glitch.pad_circuit_given_up(decided)  # a deck of the deciding numerics was


@pytest.mark.parametrize("passes, holds, samples, repeated", [
    # (attempt, rows); a circuit that ran but did not switch, or whose waveform was unreadable, was repeated as well
    ([("probe", 900), ("aligned", 900)], 0, 0, False), ([("probe", 900), ("probe", 900), ("aligned", 900)], 0, 0, True),
    ([("probe", 900), ("aligned", 900), ("probe", 900), ("aligned", 900)], 0, 0, True),
    ([("probe", 900), ("aligned", 900), ("window", 900)], 0, 0, False),
    ([("probe", 900), ("aligned", 900), ("window", 900), ("window", 900)], 0, 0, True),
    ([("probe", 900), ("aligned", 0), ("window", 900)], 0, 0, True),
    # standard B: a stopped probe before the complete one, and as many window decks as samples after the first
    ([("probe", 90), ("probe", 900), ("aligned", 900)] + [("window", 900)] * 3, 0, 4, False),
    ([("probe", 90), ("probe", 900), ("probe", 90), ("aligned", 900)] + [("window", 900)] * 3, 0, 4, True),
    ([("probe", 90), ("aligned", 900)] + [("window", 900)] * 4, 0, 4, True),
    ([("probe", 90), ("aligned", 900), ("window", 900)] * 2, 2, 4, False),
    ([("probe", 90), ("aligned", 900)] * 3, 2, 4, True),
    # a complete probe in which the pad did not switch, then the model's stopped one: the first is not the shorter
    ([("probe", 900), ("probe", 90), ("aligned", 900)] + [("window", 900)] * 3, 0, 4, True),
    ([("probe", 900), ("probe", 900), ("aligned", 900)] + [("window", 900)] * 3, 0, 4, True),
    ([("probe", None), ("probe", 900), ("aligned", 900)] + [("window", 900)] * 3, 0, 4, False)])
@pytest.mark.parametrize("numerics", ["original", "REF-B", "C2"])
def test_a_deck_repeated_after_a_waveform_counts_as_a_given_up_circuit(passes, holds, samples, repeated, numerics):
    """The decks after it took their shifts from the library model, with no mark of their own."""
    prefix = "candidate_" if numerics == "C2" else "reference_" if numerics == "REF-B" and samples else ""
    result = {"numerics": numerics, "shifts": {"a": 0.0, "b": 0.0}, **({"hold_scenarios": [{}] * holds} if holds else {}),
              **({"standard_b": {"samples": [{}] * samples}} if samples else {}),
              "passes": [{"attempt": prefix + a, "retry": False, "reused_probe": False, "rows": rows} for a, rows in passes]}
    assert glitch.pad_circuit_given_up(result) == repeated


@pytest.mark.parametrize("shifts, samples, first, repeated", [
    ({"a": 0.0, "b": 0.0}, 4, 90, False), ({"a": 0.0, "b": 0.0}, 4, None, False),
    ({"a": 0.0}, 4, 90, True), ({"a": 0.0}, 4, None, True),  # one aggressor: its probe is never stopped early
    ({"a": 0.0, "b": 0.0}, 0, 90, True), ({"a": 0.0, "b": 0.0}, 0, None, True)])
def test_a_second_candidate_probe_is_a_repeat_unless_the_first_was_stopped(shifts, samples, first, repeated):
    result = {"numerics": "C2", "shifts": shifts, **({"standard_b": {"samples": [{}] * samples}} if samples else {}),
              "passes": [{"attempt": attempt, "retry": False, "reused_probe": False, "rows": rows}
                         for attempt, rows in (("candidate_probe", first), ("candidate_probe", 900), ("candidate_aligned", 900))]}
    assert glitch.pad_circuit_given_up(result) == repeated


_CLEAN = [("probe", 90), ("aligned", 200)] + [("window", 200)] * 3


@pytest.mark.parametrize("holds, samples, repeated", [
    ([_CLEAN, _CLEAN], 4, False), ([_CLEAN, [], _CLEAN], 4, False),
    ([_CLEAN + [("window", 200)], _CLEAN], 4, True), ([_CLEAN, _CLEAN + [("window", 200)]], 4, True),
    # candidate decks decided one hold and REF-B the other: a repeat of the first is not hidden by the second
    ([_CLEAN, [("candidate_" + name, rows) for name, rows in _CLEAN[:2] + _CLEAN]], 4, True),
    ([_CLEAN, [("candidate_" + name, rows) for name, rows in _CLEAN]], 4, False),
    # one pad aggressor: its aligned deck is its probe, read again
    ([[("probe", 200), ("aligned", None)]] * 2, 0, False),
    ([[("probe", 200), ("probe", 200), ("aligned", None)], [("probe", 200), ("aligned", None)]], 0, True),
    ([[("candidate_probe", 200), ("candidate_aligned", None), ("probe", 200), ("aligned", None)]] * 2, 0, False),
    ([[("probe", 90), ("probe", 200), ("aligned", None)] + _CLEAN[2:]] * 2, 4, False),
    ([[("probe", 200), ("aligned", 200)]] * 3, 0, False)])
@pytest.mark.parametrize("counted", [True, False])
def test_a_repeated_deck_is_looked_for_in_each_hold_scenario(holds, samples, repeated, counted):
    passes = [[{"attempt": attempt, "retry": False, "reused_probe": rows is None, "rows": rows or 200} for attempt, rows in hold]
              for hold in holds]
    records = [{"decks": sum(not item["reused_probe"] for item in hold) if counted else None} for hold in passes]
    result = {"numerics": "REF-B", "shifts": {"a": 0.0, "b": 0.0}, "hold_scenarios": records, "hold_scenario_decided": 0,
              **({"standard_b": {"samples": [{}] * samples}} if samples else {}), "passes": sum(passes, [])}
    assert glitch.pad_circuit_given_up(result) == repeated


@pytest.mark.parametrize("holds, samples, repeated", [
    # (attempt, retry, rows). The REF-B deck after the original ones, once and twice
    ([[("probe", 0, 200), ("aligned", 0, 200), ("reference_aligned", 0, 200)]] * 2, 0, False),
    ([[("probe", 0, 200), ("aligned", 0, 200)] + [("reference_aligned", 0, 200)] * 2, [("probe", 0, 200), ("aligned", 0, 200)]], 0, True),
    # a deck without rails of an IO cell has one retry only: it may have the waveform, or a repeat follows
    ([[("probe", 0, 200), ("aligned", 0, None), ("aligned", 1, 200)]] * 2, 0, False),
    ([[("probe", 0, 200), ("aligned", 0, 200), ("reference_aligned", 0, None), ("reference_aligned", 1, None),
       ("reference_aligned", 0, 200)]] * 2, 0, True),
    ([[("probe", 0, 200), ("aligned", 0, 200), ("window", 0, None), ("window", 1, None), ("window", 0, 200)]] * 2, 4, True),
    # no arrival windows: every hold plans one window deck
    ([[("probe", 0, 90), ("aligned", 0, 200), ("window", 0, 200)]] * 2, 2, False),
    ([[("probe", 0, 90), ("aligned", 0, 200), ("window", 0, 200), ("window", 0, 200)],
      [("probe", 0, 90), ("aligned", 0, 200), ("window", 0, 200)]], 2, True),
    # two edge plans coincide in the deciding hold only
    ([[("probe", 0, 90), ("aligned", 0, 200)] + [("window", 0, 200)] * 3, [("probe", 0, 90), ("aligned", 0, 200)] + [("window", 0, 200)] * 2],
     3, False),
    ([[("probe", 0, 90), ("aligned", 0, 200)] + [("window", 0, 200)] * n for n in (2, 3)], 3, True),
    # candidate decks that were given up, then the original ones, which decided
    ([[("candidate_probe", 0, 200), ("candidate_aligned", 0, None), ("candidate_aligned", 1, None),
       ("candidate_probe", 0, 200), ("candidate_aligned", 0, 200), ("probe", 0, 200), ("aligned", 0, 200)],
      [("candidate_probe", 0, 200), ("candidate_aligned", 0, 200)]], 0, False),
    ([[("probe", 0, 200), ("aligned", 0, 200), ("unknown", 0, 200)]], 0, True)])
def test_only_the_decks_of_a_run_without_a_repeat_clear_a_record(holds, samples, repeated):
    passes = [{"attempt": attempt, "retry": bool(retry), "reused_probe": False, "rows": rows}
              for hold in holds for attempt, retry, rows in hold]
    result = {"numerics": "REF-B", "shifts": {"a": 0.0, "b": 0.0}, "hold_scenarios": [{"decks": None}] * len(holds),
              "hold_scenario_decided": len(holds) - 1, **({"standard_b": {"samples": [{}] * samples}} if samples else {}),
              "passes": passes}
    assert glitch.pad_circuit_given_up(result) == repeated


@pytest.mark.parametrize("seconds, repeated", [((120, 130, 140, 90), False), ((120, 130, 140, 2), True), ((60, 60, 60, 15), True), ((5, 5, 5, .3), True), ((.5, .5, .5, .1), False),
                                               ((120, 120, 372, 120), False)])  # that deck has three times the rows
def test_a_repeat_among_as_many_decks_as_planned_shows_in_its_time(seconds, repeated):
    """The other hold planned one window deck less than the deciding one; the last of its three is the repeat."""
    decks = [{"attempt": attempt, "retry": False, "reused_probe": False, "rows": rows} for attempt, rows in _CLEAN]
    timed = [decks[0], *({**item, "ngspice_seconds": time, "rows": 600 if time > 300 else 200}
                         for item, time in zip(decks[1:], seconds))]
    result = {"numerics": "REF-B", "shifts": {"a": 0.0, "b": 0.0}, "standard_b": {"samples": [{}] * 4},
              "hold_scenarios": [{"decks": 5}] * 2, "hold_scenario_decided": 1, "passes": timed + decks}
    assert glitch.pad_circuit_given_up(result) == repeated


def test_a_repeat_is_not_taken_for_the_decks_of_a_hold_that_the_screen_passed():
    passes = [{"attempt": attempt, "retry": False, "reused_probe": False, "rows": rows} for attempt, rows in _CLEAN[:2] + _CLEAN * 2]
    result = {"numerics": "REF-B", "shifts": {"a": 0.0, "b": 0.0}, "standard_b": {"samples": [{}] * 4}, "passes": passes,
              "hold_scenarios": [{"decks": 7}, {"decks": 0}, {"decks": 5}], "hold_scenario_decided": 2}
    assert glitch.pad_circuit_given_up(result)


@pytest.mark.parametrize("given_up_at", [1, 2, None])
def test_every_sample_of_a_case_has_one_pad_model_with_shifts_of_its_own(tmp_path, monkeypatch, given_up_at):
    """A shift contains the pad's delay: the samples on the near step never get one of a circuit deck."""
    case, args, _ = _io_aggressor_fixture(tmp_path)
    parsed, libs, *_ = args
    case.update(endpoint_gaps={"aggr": {"reason": "test", "terminals": []}}, bound_v=5.0, verdict="NOT_MEASURED",
                reason="pending", receivers=[{**r, "margin_v": 1.5} for r in case["receivers"]])
    pins = {f"{r['inst']}/{r['pin']}": 0.3 for r in case["receivers"]}
    calls = []

    def simulate(case, *rest, shifts=None, near_step=frozenset(), **options):
        calls.append(("step" if near_step else "circuit", shifts))
        if not near_step and len(calls) == given_up_at:
            return {"error": "x", "reason": "deck_incomplete", "passes": []}
        return {"receivers_v": pins, "receivers_level_v": pins, "receiver_max_v": 0.3, "passes": [],
                "shifts": {"aggr": -1e-12 if near_step else -1e-9}, "aggressor_crossings_s": {"aggr": 6e-9}}
    monkeypatch.setattr(glitch, "_simulate_case", simulate)
    monkeypatch.setattr(glitch, "deck_gap", lambda *a, **k: None)
    monkeypatch.setattr(glitch, "spice_views", lambda *a, **k: ("c.sp", "m.sp", args[-1]))
    monkeypatch.setattr(glitch, "window_resolve", lambda case, aligned, window, *a, **k: {
        **window({"aggr": 0.0}, aligned["shifts"]), "stepped": set(k["stepped"])})
    glitch.settle([(case, ("corner", parsed, libs, {}))], cell_sources=[], tech_dir="t", power="VDD", ground="VSS",
                  folder=tmp_path / "decks", run=None, seconds=None, workers=1)
    circuit, step = [("circuit", None), ("circuit", {"aggr": -1e-9})], [("step", None), ("step", {"aggr": -1e-12})]
    assert calls == (circuit if given_up_at is None else circuit[:given_up_at] + step)
    model = case["simulation"].get("aggressor_model")
    assert (model and model["model"]) == (None if given_up_at is None else glitch.PAD_STEP)
    assert case["simulation"]["stepped"] >= (set() if given_up_at is None else {"aggr"})


def test_a_neighbour_swings_at_least_by_the_core_supply(tmp_path):
    """An IO library may state another nom_voltage than the core supply of the corner; its pad drives the core rail."""
    libs, parsed = [library(tmp_path)], glitch.read_spef(spef(tmp_path))
    io = {**libs[0], "cells": {"PAD": libs[0]["cells"]["INV"]}, "supplies": {"VDD": 5.0}}
    parsed["nets"]["aggr"]["driver"]["cell"] = "PAD"
    for stated, swing in ((4.5, 5.0), (5.5, 5.5)):
        case, *_ = glitch.victims(parsed, [libs[0], {**io, "voltage": stated, "supplies": {}}])
        assert [a["swing_v"] for a in case["aggressors"]] == [swing]


def test_a_near_step_after_a_circuit_deck_with_given_shifts_finds_its_own(tmp_path, monkeypatch):
    case, args, _ = _io_aggressor_fixture(tmp_path)
    seen = []

    def simulate(case, *rest, shifts=None, near_step=frozenset(), **options):
        seen.append((bool(near_step), shifts))
        return {"error": "x", "reason": "deck_incomplete", "passes": []}
    monkeypatch.setattr(glitch, "_simulate_case", simulate)
    glitch.simulate_case(case, *args, tmp_path / "eq", None, tmp_path, shifts={"aggr": -1e-9}, offsets={"aggr": 0.0})
    assert seen == [(False, {"aggr": -1e-9}), (True, None)]


def test_a_pad_cell_the_held_net_feeds_gets_no_near_step(tmp_path):
    """The held net also enters the pad that drives the neighbour: that path is not in a step at the capacitors."""
    case, args, driver = _io_aggressor_fixture(tmp_path)
    args[0]["nets"]["victim"]["sinks"].append({"inst": driver["inst"], "cell": driver["cell"], "pin": "A", "node": "x"})
    result = glitch.simulate_case(case, *args, tmp_path / "eq", _transistor_never_converges(tmp_path), tmp_path)
    assert result["reason"] == "deck_incomplete" and not (tmp_path / "eq" / "pad_step").exists()


def test_a_pad_net_that_also_enters_a_cell_of_the_held_net_gets_no_near_step(tmp_path):
    """The step sits on the coupling capacitors, so the path through the shared cell would be missing."""
    case, args, _ = _io_aggressor_fixture(tmp_path)
    parsed, net = args[0], case["aggressors"][0]["net"]
    shared = parsed["nets"]["victim"]["sinks"][0]
    parsed["nets"][net]["sinks"].append({"inst": shared["inst"], "cell": shared["cell"], "pin": "B", "node": "x"})
    result = glitch.simulate_case(case, *args, tmp_path / "eq", _transistor_never_converges(tmp_path), tmp_path)
    assert result["reason"] == "deck_incomplete" and "aggressor_model" not in result
    assert not (tmp_path / "eq" / "pad_step").exists()


@pytest.mark.parametrize("level", [0.3, 2.0])
def test_a_record_on_the_old_library_pad_model_decides_nothing(tmp_path, level):
    """That model put the library's slew at the net's load through a drive resistance into the same load: 1.6 to 2.5
    times slower than the library on Subservient IC."""
    case, args, _ = _io_aggressor_fixture(tmp_path)
    case["receivers"] = [{**r, "margin_v": 1.5} for r in case["receivers"]]
    pins = {f"{r['inst']}/{r['pin']}": level for r in case["receivers"]}
    glitch._decide(case, {"receivers_v": pins, "receivers_level_v": pins, "receiver_max_v": level,
                          "standard_b": {"tier": "decision", "verdict": "PASS"},
                          "aggressor_model": {"model": "liberty_equivalent pad driver", "nets": ["aggr"]}})
    assert (case["verdict"], case["reason"], case["standard_b"]["verdict"]) == ("NOT_MEASURED", "pad_model", "NOT_MEASURED")


def test_the_transistor_deck_is_kept_when_it_completes_and_a_cell_without_io_rail_is_not_replaced(tmp_path):
    case, args, driver = _io_aggressor_fixture(tmp_path)
    ok = glitch.simulate_case(case, *args, tmp_path / "ok", _fake_ngspice(), tmp_path)
    assert "aggressor_model" not in ok and ok["receiver_max_v"] == pytest.approx(0.3) and glitch.modelled_pads(ok) == []
    for pin in args[1][0]["cells"][driver["cell"]]["pins"].values():
        pin["related_power"] = None  # an ordinary core cell
    failed = glitch.simulate_case(case, *args, tmp_path / "core", _fake_ngspice(aborted=True), tmp_path)
    assert failed["reason"] == "deck_incomplete" and "aggressor_model" not in failed


def test_a_deck_with_io_rails_gets_ngspices_extra_convergence_aids_before_the_model_changes(tmp_path):
    case, args, driver = _io_aggressor_fixture(tmp_path)
    args[1][0].setdefault("supplies", {})["VIO"] = 5.5
    args[-1]["inv"].append("VIO")
    result = glitch.simulate_case(case, *args, tmp_path / "aids", _transistor_never_converges(tmp_path), tmp_path)
    aids = (tmp_path / "aids" / "probe_aids.sp").read_text()
    assert "rshunt=1e12" in aids and "gminsteps=100" in aids and "srcsteps=100" in aids
    assert "VR_adrv0_VIO" in aids and result["aggressor_model"]["model"] == glitch.PAD_STEP


def _pad_circuit(aborts):
    """A runner whose decks with a pad's rails abort while `aborts`(deck text) says so."""
    good, failing = _fake_ngspice(), _fake_ngspice(aborted=True)

    def run(argv, cwd):
        text = Path(argv[-1]).read_text()
        return (failing if "VR_adrv0_VIO" in text and aborts(text) else good)(argv, cwd)
    return run


RELAXED = glitch.PAD_RELAXED["sky130A"]
REF_B = {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS, "relaxed": RELAXED}


@pytest.mark.parametrize("numerics, aborts, attempts, relaxed", [
    (REF_B, lambda text: False, ["probe.sp"], False),
    (REF_B, lambda text: "chgtol=1e-17" in text, ["probe.sp", "probe_relaxed.sp"], True),
    # the relaxed deck aborts too: the convergence aids under the REF-B tolerances, as before
    (REF_B, lambda text: "gminsteps=100" not in text, ["probe.sp", "probe_relaxed.sp", "probe_retry.sp", "probe_aids.sp"], False),
    # a PDK without a measured error, and other numerics, have no relaxed retry: the REF-B decks after them decide
    ({"tmax": "50p", "options": "trtol=1 reltol=1e-4 chgtol=1e-16"}, lambda text: "itl4" not in text, ["probe.sp", "probe_retry.sp"], False),
    ({**REF_B, "relaxed": None}, lambda text: "itl4" not in text, ["probe.sp", "probe_retry.sp"], False),
    (None, lambda text: "itl4" not in text, ["probe.sp", "probe_retry.sp"], False)])
def test_a_pad_circuit_that_aborts_under_ref_b_runs_once_at_the_relaxed_setting(tmp_path, numerics, aborts, attempts, relaxed):
    case, args, _ = _io_aggressor_fixture(tmp_path)
    args[1][0].setdefault("supplies", {})["VIO"] = 5.5
    args[-1]["inv"].append("VIO")
    ran, inner = [], _pad_circuit(aborts)
    result = glitch.simulate_case(case, *args, tmp_path / "d", lambda argv, cwd: ran.append(Path(argv[-1]).name) or inner(argv, cwd),
                                  tmp_path, numerics=numerics)
    assert [name for name in ran if name.startswith("probe")] == attempts and "aggressor_model" not in result
    assert bool(glitch.relaxed_decks(result)) == bool(result.get("relaxed")) == relaxed
    if relaxed:
        deck = (tmp_path / "d" / "probe_relaxed.sp").read_text()
        stock = (tmp_path / "d" / "probe.sp").read_text()
        assert deck == stock.replace(glitch.REFERENCE_OPTIONS, RELAXED["options"]) != stock
        assert "trtol" not in deck and "chgtol" not in deck and " 0 2p" in deck
        first, second = result["passes"][:2]
        assert (first["rows"], first.get("relaxed"), second["retry"], second["relaxed"]) == (
            None, None, True, {"options": RELAXED["options"], "error_v": RELAXED["error_v"]})


@pytest.mark.parametrize("room_mv, sample, verdict, reason", [
    (5.1, True, "PASS", "simulated"), (4.9, True, "NOT_MEASURED", "pad_accuracy"),
    (4.9, False, "NOT_MEASURED", "pad_accuracy"),  # another sample or hold was relaxed
    (-100, True, "NOT_MEASURED", "pad_accuracy"),  # above the margin: it cannot fail either
    (-100, False, "FAIL", "simulated")])  # the failing deck itself ran at REF-B
def test_a_relaxed_deck_clears_only_with_its_error_below_the_margin(tmp_path, room_mv, sample, verdict, reason):
    case, _, _ = _io_aggressor_fixture(tmp_path)
    case["receivers"] = [{**r, "margin_v": 1.5} for r in case["receivers"]]
    case["pad_aggressors"] = ["aggr"]
    pins = {f"{r['inst']}/{r['pin']}": 1.5 - room_mv * 1e-3 for r in case["receivers"]}
    result = {"receivers_v": {key: 0.1 for key in pins}, "receivers_level_v": pins, "receiver_max_v": 0.1,
              "pads_marked": glitch.PADS_STRICT, **({"relaxed": True} if sample else {}),
              "passes": [{"attempt": "aligned", "retry": True, "reused_probe": False, "rows": 9,
                          "relaxed": {"options": "x", "error_v": 5e-3}}]}
    glitch._decide(case, result)
    assert (case["verdict"], case["reason"]) == (verdict, reason)
    if verdict != "FAIL":
        assert glitch.summary([case], 5.0)["relaxed_list"][0]["decks"] == 1


def test_an_io_cell_anywhere_in_a_deck_is_offered_the_relaxed_setting(tmp_path):
    case, (parsed, libs, *_), driver = _io_aggressor_fixture(tmp_path)
    assert glitch._has_io_rails(case, parsed, libs, "VDD", "VSS")
    victim = parsed["nets"][case["net"]]
    for pin in libs[0]["cells"][driver["cell"]]["pins"].values():
        pin["related_power"] = None
    assert not glitch._has_io_rails(case, parsed, libs, "VDD", "VSS")
    load = next(s["cell"] for s in victim["sinks"] if s["cell"] != driver["cell"])
    for pin in libs[0]["cells"][load]["pins"].values():
        pin["related_power"] = "VIO"
    assert glitch._has_io_rails(case, parsed, libs, "VDD", "VSS")


def test_a_retry_after_an_aborted_relaxed_deck_is_still_named_a_retry():
    run = lambda rows, retry, **more: {"attempt": "reference_aligned", "retry": retry, "reused_probe": False, "rows": rows, **more}  # noqa: E731
    assert glitch._reference_retry({"passes": [run(None, False), run(None, True, options="x"), run(9, True)]})
    assert not glitch._reference_retry({"passes": [run(None, False), run(None, True, options="x"), run(None, True), run(9, True)]})


@pytest.mark.parametrize("level, relaxed, status", [(0.9, False, "PASS"), (1.1, False, "FAIL"), (0.9, True, "PASS"),
                                                    (0.997, True, "NOT_MEASURED"), (1.1, True, "NOT_MEASURED")])
def test_a_diagnostic_grades_a_relaxed_level_as_the_verdict_does(level, relaxed, status):
    deck = {"passes": [{"attempt": "aligned", "rows": 9, **({"relaxed": {"options": "x", "error_v": 5e-3}} if relaxed else {})}]}
    assert glitch.relaxed_grade(level, 1.0, {}, deck) == status


def test_a_relaxed_standard_b_decision_keeps_its_guard_and_the_error(tmp_path):
    from test_glitch_standard_b import TEST_ONLY
    case, _, _ = _io_aggressor_fixture(tmp_path)
    case["receivers"] = [{**r, "margin_v": 1.0} for r in case["receivers"]]
    case["pad_aggressors"] = ["aggr"]
    guard = glitch._align_guard(TEST_ONLY, 1.0)
    for level, residual, verdict in [(1 - guard - 6e-3, 0.0, "PASS"), (1 - guard - 4e-3, 0.0, "NOT_MEASURED"),
                                     (1 - guard - 6e-3, 2e-3, "NOT_MEASURED")]:
        pins = {f"{r['inst']}/{r['pin']}": level for r in case["receivers"]}
        standard = {"tier": "decision", "verdict": "PASS", "guards": TEST_ONLY, "samples": [{}],
                    **({"legal_search": {"residual_v": {key: residual for key in pins}}} if residual else {})}
        glitch._decide(judged := dict(case), {
            "receivers_v": pins, "receivers_level_v": pins, "receiver_max_v": level, "pads_marked": glitch.PADS_STRICT,
            "standard_b": standard, "passes": [{"attempt": "reference_aligned", "retry": True, "reused_probe": False,
                                                "rows": 9, "relaxed": {"options": "x", "error_v": 5e-3}}]})
        assert (judged["verdict"], judged["standard_b"]["verdict"]) == (verdict, verdict), level


@pytest.mark.parametrize("view,second,expected", [
    ("nl", "", 1.2), ("pnl", "NAND2 n(.B(alias_wire));", 0.7),
    ("missing", "", None), ("unused", "", "mixed"), ("nl", "UNKNOWN u(.A(alias_wire));", None),
    ("alone", "", "unloaded"), ("feedthrough", "assign y = data[2];", None),
])
def test_macro_receiver_margin(tmp_path, monkeypatch, view, second, expected):
    from flow_ic_checks import GlitchNoise, DesignFormat
    from flow_native_adapters import Commands

    nl = tmp_path / "child.v"
    output = ", output y" if view == "feedthrough" else ""
    nl.write_text(f"""module child(input [2:1] data{output});
        wire alias_wire;
        assign alias_wire = data[1];
        INV i(.A(alias_wire));
        {second}
    endmodule
    """)
    bit = 2 if view in ("unused", "alone", "feedthrough") else 1
    path = spef(tmp_path)
    network = SPEF.replace("*I *6:CLK I *D DFF\n", "") if view == "alone" else SPEF
    path.write_text(network.replace("*4:A I *D INV", f"*4:data[{bit}] I *D child")
                    .replace("*4:A", f"*4:data[{bit}]"))
    lib = library(tmp_path)
    lib["levels"]["input_voltage"]["tight"] = {"vil": 0.7, "vih": 4.3}
    lib["cells"]["NAND2"]["pins"]["B"]["input_voltage"] = "tight"
    macro = SimpleNamespace(nl=[] if view in ("missing", "pnl") else [nl],
                            pnl=[nl] if view == "pnl" else [])
    (tmp_path / "test/libs.tech/ngspice").mkdir(parents=True)
    owner = SimpleNamespace(config={"MACROS": {"child": macro}, "DEFAULT_CORNER": "nom",
        "STA_CORNERS": ["nom"], "PDK_ROOT": tmp_path, "PDK": "test", "CELL_SPICE_MODELS": ["cells.sp"],
        "VDD_PIN": "VDD", "GND_PIN": "VSS"}, toolbox=SimpleNamespace(
            get_timing_files_categorized=lambda *_: (None, ["probe.lib"], None, None),
            filter_views=lambda *_: [path]))
    def characterize(receivers, drivers):
        return {(cell, pin, state): (1.2 if cell == "INV" else 2.0)
                for cell, pin in receivers if cell in ("INV", "DFF")
                for state in ("low", "high")}, {}, {}

    run = Commands.run
    monkeypatch.setattr(Commands, "run", lambda self, argv, cwd:
                        engine(argv, cwd) if argv[0] == "openroad" else run(self, argv, cwd))
    monkeypatch.setattr(glitch, "read_liberty", lambda _: lib)
    monkeypatch.setattr(glitch, "characterizer", lambda *args: characterize)
    monkeypatch.setattr("sdc_environment.glitch_input_driver", lambda *_: None)
    prepared = GlitchNoise.prepare(owner, {DesignFormat.SPEF: {"nom": path}}, tmp_path, 1, engine)
    cases = prepared["analysed"][0][2]
    assert {case["state"] for case in cases} == {"low", "high"}
    for case in cases:
        if expected == "unloaded":
            assert (case["verdict"], case["reason"]) == ("NOT_APPLICABLE", "no_receiver")
            assert not case["receivers"]
            continue
        if expected == "mixed":
            assert [r["cell"] for r in case["receivers"]] == ["DFF"]
            assert case["margin_v"] == 2.0
            assert case["reason"] not in ("no_receiver", "no_margin")
            continue
        receiver = next(r for r in case["receivers"] if r["cell"] == "child")
        if expected is None:
            assert receiver["margin_v"] is None
            assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "no_margin")
        else:
            assert case["margin_v"] == pytest.approx(expected)
            assert case["margin_basis"] == "macro_internal_receiver"
            assert receiver["internal_cell"] == ("NAND2" if second else "INV")
            assert receiver["internal_pin"] == ("B" if second else "A")
    if expected == "unloaded":
        report = glitch.summary(cases, 5)
        assert report["judged"] == report["not_measured"] == 0
        assert [c["margin_basis"] for c in report["not_applicable_list"]] == ["macro_pin_unloaded"] * 2


@pytest.fixture
def macro_deck(tmp_path):
    from copy import deepcopy

    lib = library(tmp_path, vil=1.5, vih=3.5)
    lib["cells"]["child"] = deepcopy(lib["cells"]["INV"])
    lib["cells"]["BUF"] = deepcopy(lib["cells"]["INV"])
    lib["cells"]["BUF"]["pins"]["Y"]["function"] = "A"
    path = spef(tmp_path)
    path.write_text(SPEF.replace("*4:A I *D INV", "*4:A I *D child").replace("*I *6:CLK I *D DFF\n", ""))
    nl = tmp_path / "child.v"
    nl.write_text("module child(input A); BUF b0(.A(A)); BUF b1(.A(A)); endmodule\n")
    connections = glitch.macro_connections({"child": SimpleNamespace(nl=[nl], pnl=[])},
                                            tmp_path, glitch.subprocess_runner)
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "buf": ["A", "Y", "VDD", "VSS"]}

    def analyze(known=True):
        parsed, cases, _ = glitch.analyze_corner(path, [lib], engine, tmp_path / "run", pdk_holding(100.0),
                                                 connections=connections if known else {})
        case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
        return parsed, case, [lib], ports
    return analyze


@pytest.mark.parametrize("full", [False, True])
def test_macro_deck_keeps_both_buffer_inputs(macro_deck, full):
    parsed, case, libs, ports = macro_deck()
    if full:
        case["endpoint_gaps"] = True
    assert glitch.deck_gap(case, parsed, libs, ports) is None
    text, _, _ = glitch.deck(case, parsed, libs, "c", "m", "VDD", "VSS", ports, t_switch=6e-9, shifts={})
    inputs = [line.split()[1] for line in text.splitlines() if line.startswith("X") and line.endswith(" BUF")]
    assert inputs == [glitch._node("u_rcv:A")] * 2


@pytest.mark.parametrize("missing", ["connection", "subckt", "pin"])
def test_macro_missing_model_has_no_deck(tmp_path, macro_deck, missing):
    parsed, case, libs, ports = macro_deck(known=missing != "connection")
    if missing == "subckt":
        del ports["buf"]
    if missing == "pin":
        ports["buf"].remove("A")
    glitch.settle([(case, ("corner", parsed, libs, None))], cell_sources=[], tech_dir=tmp_path,
                  power="VDD", ground="VSS", folder=tmp_path, run=glitch.subprocess_runner,
                  seconds=None, workers=1, prepared_views={"corner": (tmp_path, "c", "m", ports)})
    assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "no_deck")


def test_macro_spot_check_measures_extracted_pin(tmp_path, monkeypatch, macro_deck):
    parsed, case, libs, ports = macro_deck()
    cells, models = tmp_path / "cells.sp", tmp_path / "models.sp"
    models.write_text("* Linear test cells\n")
    cells.write_text(""".subckt INV A Y VDD VSS
Edrive n VSS VDD A 1
Rout n Y 100
.ends INV
.subckt BUF A Y VDD VSS
Cin A VSS 2f
Edrive Y VSS A VSS 1
.ends BUF
""")
    monkeypatch.setattr(glitch, "spice_views", lambda *_: (cells, models, ports))
    result = glitch.correlate(parsed, [case], libs, [cells], tmp_path, "VDD", "VSS", tmp_path,
                              glitch.subprocess_runner, seconds=None)
    assert result["decks"] == result["simulated"] == 1, result
    assert result["rows"][0]["receivers_v"]["u_rcv/A"] > 0


@pytest.mark.parametrize("drivers", [1, 0, 2])
@pytest.mark.parametrize("victim", [False, True])
def test_macro_output_deck_requires_unique_internal_driver(tmp_path, macro_deck, drivers, victim):
    parsed, case, libs, ports = macro_deck()
    entry = parsed["nets"]["victim" if victim else "aggr"]
    driver = entry["driver"]
    node = driver["node"]
    driver.update(cell="child", pin="out[3]")
    case["endpoint_gaps"] = True
    nl = tmp_path / "output.v"
    cells = " ".join(f"BUF b{i}(.A(A), .Y(out[3]));" for i in range(drivers))
    nl.write_text(f"module child(input A, output [4:3] out); {cells} INV load(.A(out[3])); endmodule\n")
    connections = glitch.macro_connections({"child": SimpleNamespace(nl=[nl], pnl=[])},
                                            tmp_path, glitch.subprocess_runner)
    glitch._macro_deck_loads(parsed, connections, libs)
    if drivers != 1:
        assert glitch.deck_gap(case, parsed, libs, ports)
        return
    assert entry["driver"]["node"] == node
    assert entry["driver"]["cell"] == "BUF" and entry["driver"]["pin"] == "Y"
    assert glitch.deck_gap(case, parsed, libs, ports) is None
    text, _, _ = glitch.deck(case, parsed, libs, "c", "m", "VDD", "VSS", ports, t_switch=6e-9, shifts={})
    assert any(line.endswith(" BUF") and line.split()[2] == glitch._node(node) for line in text.splitlines())


def _slow_corner_libraries(rails):
    """A 1.6 V core library and a pad library that states nom_voltage 1.8 beside `rails` (sky130's clamp pads)."""
    pad = lambda **pin: {"three_state": None, "capacitance_f": 1e-15, "clock": False, "input_voltage": None,
                         "output_voltage": None, "related_power": "VCCD", "function": None, "arcs": [], **pin}
    common = {"temperature": 100.0, "time_s": 1e-9, "cap_f": 1e-12,
              "slew": {"lower": 0.2, "upper": 0.8, "derate": 1.0}}
    levels = {"input_voltage": {"default": {"vil": 0.4, "vih": 1.2}}, "output_voltage": {}}
    core = {**common, "path": "core_ss_1v60.lib", "voltage": 1.6, "levels": levels,
            "supplies": {"VPWR": 1.6, "VGND": 0.0},
            "cells": {"INV": {"state": {}, "pins": {"A": pad(direction="input"),
                                                    "Y": pad(direction="output", function="!A")}}}}
    io = {**common, "path": "pad_ss_1v60_3v00.lib", "voltage": 1.8, "levels": levels, "supplies": rails,
          "cells": {"PAD": {"state": {}, "pins": {"IN": pad(direction="input")}}}}
    stubs = {**common, "path": "stubs.lib", "voltage": 0.0, "supplies": {"VCCD": 1.95, "VDDIO": 5.5},
             "levels": {"input_voltage": {}, "output_voltage": {}}, "cells": {}}
    return [core, io, stubs]


def test_the_core_supply_is_the_core_librarys_not_the_highest_nom_voltage(tmp_path):
    libs = _slow_corner_libraries({"VCCD": 1.6, "VDDIO": 3.0, "VSSD": 0.0})
    assert glitch.core_supply(libs) == 1.6
    case = {"net": "v", "state": "high", "scope": "core", "driver": "INV", "driver_inst": "d", "driver_pin": "Y",
            "holding_ohm": 1.0, "holding_basis": "x", "aggressors": [], "spef_complete": True, "peak_v": 0.0,
            "rc_bound": {}, "ground_f": 0.0, "total_f": 0.0, "wire_ohm": 0.0, "static_neighbours": [],
            "sinks": [{"cell": "PAD", "inst": "p", "pin": "IN", "node": "p:IN"},
                      {"cell": "INV", "inst": "u", "pin": "A", "node": "u:A"}]}
    glitch.judge([case], libs)
    assert [r["margin_v"] for r in case["receivers"]] == pytest.approx([0.4, 0.4])  # 1.6 - 1.2 at both
    decks = []
    with pytest.raises(RuntimeError):  # no simulator here: only the deck is read
        glitch.hold_resistance(libs, "cells.sp", "models.sp", {"inv": (["A", "Y", "VPWR", "VGND"], [])},
                               {("INV", "Y", "low")}, "VPWR", "VGND", tmp_path,
                               lambda argv, cwd: decks.append(Path(argv[-1]).read_text()), tmp_path)
    assert decks and "VSUP vdd 0 1.6\n" in decks[0]


@pytest.mark.parametrize("rails", [{"VCCD": 1.8, "VDDIO": 3.0},                 # no rail at the core supply
                                   {"VPWR": 1.8, "VCCD": 1.6, "VDDIO": 3.0}])  # the core rail at another voltage
def test_a_library_that_contradicts_the_core_supply_is_refused(rails):
    with pytest.raises(ValueError, match="core supply contradiction.*pad_ss_1v60_3v00.lib"):
        glitch.core_supply(_slow_corner_libraries(rails))


def _late_net_ngspice(late, ready, ends, rest=5.0):
    """ngspice standing in: every net rests at `rest`, the nets whose vector holds `late` only from `ready` on; the
    aggressor crosses at the edge (14 ns before the end) and gives the victim a 0.3 V bump."""
    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        wave = re.search(r"wrdata (\S+) (.*)", deck)
        *columns, _ = wave[2].split()
        end = float(re.search(r"tran 2p (\S+)", deck)[1])
        ends.append(end)
        edge, rows = end - 14e-9, []
        for i in range(401):
            t = end * i / 400
            values = []
            for name in columns:
                away = 5.0 if "adrv" in name or "n_u_agg" in name else 0.3 if t < edge + 1e-9 else 0.0
                value = rest if t <= edge else abs(rest - away)
                values.append(5.0 - rest if late in name and t < ready else value)
            rows.append(" ".join(f"{x:.6g}" for x in [t, *values, i]))
        Path(wave[1]).write_text("\n".join(rows) + "\n")
        return SimpleNamespace(returncode=0, stdout=f"No. of Data Rows : {len(rows)}\n", stderr="")
    return run


@pytest.mark.parametrize("late, ready, verdict", [("rcv", 2e-9, "PASS"), ("rcv", 12e-9, "PASS"), ("rcv", 1.0, "NOT_MEASURED"),
                                                  ("agg", 12e-9, "PASS"), ("agg", 1.0, "NOT_MEASURED")])
def test_a_net_that_starts_late_gets_later_edges_or_stays_not_measured(tmp_path, late, ready, verdict):
    # The victim is held high; its own net (a pad holds it) or its aggressor (a pad drives it) comes up at `ready`.
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "high")
    inverter = libs[0]["cells"]["INV"]
    if late == "agg":  # an IO cell: an input on another rail than the core's
        pad = {**inverter, "pins": {**inverter["pins"], "A": {**inverter["pins"]["A"], "related_power": "VDDIO"}}}
        libs[0]["cells"]["PAD"] = pad
        parsed["nets"]["aggr"]["driver"]["cell"] = "PAD"
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"], "pad": ["A", "Y", "VDD", "VSS"]}
    ends = []
    glitch.settle([(case, ("corner", parsed, libs, {}))], cell_sources=[], tech_dir=tmp_path, power="VDD", ground="VSS",
                  folder=tmp_path / "settle", run=_late_net_ngspice(late, ready, ends), seconds=None, workers=1,
                  prepared_views={"corner": (tmp_path, tmp_path / "cells.sp", tmp_path / "models.sp", ports)})
    assert case["verdict"] == verdict, (case["reason"], case.get("simulation"))
    if ready < 5e-9:
        assert "settling_s" not in case and set(ends) == {20e-9}
        return
    assert case["settling_s"] == case["simulation"]["settling_s"] == glitch.SETTLING_S
    first = ends.index(40e-9)
    assert first == 1 and set(ends[first:]) == {40e-9}  # one deck finds it, then every deck of the case moves
    if verdict == "NOT_MEASURED":
        assert case["reason"] == "not_settled"


def test_a_core_library_without_nom_voltage_is_refused():
    libs = _slow_corner_libraries({"VCCD": 1.6, "VDDIO": 3.0, "VSSD": 0.0})
    libs[0]["voltage"] = 0.0  # what read_liberty() gives for a missing nom_voltage; the grounds would confirm it
    with pytest.raises(ValueError, match="no core supply: core_ss_1v60.lib"):
        glitch.core_supply(libs)


def test_a_pad_that_has_not_settled_is_no_incomplete_pad_circuit(tmp_path):
    # NotSettled passes through one_pad_model(): the later edges, never the near step, answer a late pad.
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "high")
    inverter = libs[0]["cells"]["INV"]
    libs[0]["cells"]["PAD"] = {**inverter, "pins": {**inverter["pins"], "A": {**inverter["pins"]["A"],
                                                                              "related_power": "VDDIO"}}}
    parsed["nets"]["aggr"]["driver"]["cell"] = "PAD"
    ports = {"dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"], **dict.fromkeys(("inv", "pad"), ["A", "Y", "VDD", "VSS"])}
    ends = []
    glitch.settle([(case, ("corner", parsed, libs, {}))], cell_sources=[], tech_dir=tmp_path, power="VDD", ground="VSS",
                  folder=tmp_path / "settle", run=_late_net_ngspice("agg", 12e-9, ends), seconds=None, workers=1,
                  prepared_views={"corner": (tmp_path, tmp_path / "cells.sp", tmp_path / "models.sp", ports)})
    simulation = case["simulation"]
    assert case["verdict"] == "PASS" and simulation["settling_s"] == glitch.SETTLING_S and ends[-1] == 40e-9
    assert "aggressor_model" not in simulation and not glitch.modelled_pads(simulation)


def _settle_beside_a_pad(tmp_path, state, driver, ready):
    """settle() of the victim held `state` with its aggressor driven by `driver`: (case, end times of its decks)."""
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(spef(tmp_path))
    inverter = libs[0]["cells"]["INV"]  # PAD: an IO cell, an input on another rail than the core's
    libs[0]["cells"]["PAD"] = {**inverter, "pins": {**inverter["pins"], "A": {**inverter["pins"]["A"],
                                                                              "related_power": "VDDIO"}}}
    parsed["nets"]["aggr"]["driver"]["cell"] = driver
    path, ends = tmp_path / "run", []
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, path, pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == state)
    for aggressor in case["aggressors"]:
        aggressor["driver"] = driver
    ports = {"dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"], **dict.fromkeys(("inv", "pad"), ["A", "Y", "VDD", "VSS"])}
    glitch.settle([(case, ("corner", parsed, libs, {}))], cell_sources=[], tech_dir=tmp_path, power="VDD", ground="VSS",
                  folder=tmp_path / "settle", run=_late_net_ngspice("agg", ready, ends, 5.0 if state == "high" else 0.0),
                  seconds=None, workers=1,
                  prepared_views={"corner": (tmp_path, tmp_path / "cells.sp", tmp_path / "models.sp", ports)})
    assert case["verdict"] == "PASS", (case["reason"], case.get("simulation"))
    return case, ends


def test_the_start_up_of_a_pad_neighbour_is_not_its_edge(tmp_path):
    # Up at 3.83 ns (sky130 tt), settled well before the edges at 6 ns: no later edges, and only the edge counts.
    case, ends = _settle_beside_a_pad(tmp_path, "high", "PAD", 3.83e-9)
    assert set(ends) == {20e-9}
    assert min(case["simulation"]["aggressor_crossings_s"].values()) >= 6e-9


@pytest.mark.parametrize("driver, end", [("INV", 20e-9), ("PAD", 40e-9)])
def test_a_pad_neighbour_of_a_net_held_low_gets_later_edges_at_once(tmp_path, driver, end):
    # 0 V before the edge is a settled pad or one that is still off: no waveform tells, so the time is given.
    case, ends = _settle_beside_a_pad(tmp_path, "low", driver, 0.0)
    assert set(ends) == {end}
    assert min(case["simulation"]["aggressor_crossings_s"].values()) >= end - 14e-9
