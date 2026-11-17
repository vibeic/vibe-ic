import math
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
2 *1:1 0.002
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


def test_rail_to_rail_library_levels_give_no_margin_so_victims_are_observed(tmp_path):
    libs = [library(tmp_path)]
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run")
    assert result["judged"] == 0 and result["violations"] == 0
    assert {c["verdict"] for c in cases} == {"OBSERVED"}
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
        "receivers_v": {"u_rcv/A": 1.0, "u_ff/CLK": 2.0}})
    result = glitch.summary(cases, 5)
    assert result["violations"] == len(pending) and result["simulated"] == len(pending)
    worst = result["violation_list"][0]
    assert worst["net"] == "victim" and worst["verdict"] == "FAIL"
    # The flop clock receiver makes the failure a state-changing one, listed first.
    assert result["state_changing_violations"] >= 1
    assert all(r["cell"] == "DFF" for c in pending for r in c["failing_receivers"])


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
        line = next(l for l in deck.splitlines() if l.startswith("wrdata "))
        wave, *columns = line.split()[1:]
        wave = Path(wave)
        rows = []
        for i in range(401):
            x = 5 * i / 400
            values = [5 / (1 + math.exp((x - 2.5) * 8)) if c.startswith("v(") else -1e-4 for c in columns]
            rows.append(" ".join(f"{v:.7g}" for v in [x, *values]))
        wave.write_text("\n".join(rows) + "\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    margins, holding, detail = glitch.characterize(
        libs, cells, tmp_path / "models.sp", devices, {("NAND2", "A")}, {("TIEL", "Y", "low")},
        "VDD", "VSS", tmp_path / "dc", ngspice, tmp_path)
    assert detail["curves"] == 2 and detail["valid"] == 2
    assert 1.9 < margins[("NAND2", "A", "low")] < 2.2
    assert 1.9 < margins[("NAND2", "A", "high")] < 2.2
    assert holding[("TIEL", "Y", "low")] == pytest.approx(glitch.HOLD_DEVIATION * 5 / 1e-4)
    assert detail["holding"]["level_v"] == pytest.approx(glitch.HOLD_DEVIATION * 5)


def test_bound_below_margin_passes_and_simulation_decides_the_rest(tmp_path):
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run")
    assert result["safe_by_bound"] == result["judged"] and result["not_measured"] == 0
    cases = [dict(c, peak_v=2.0, verdict="NOT_MEASURED", verdict_basis="x") for c in cases if c["net"] == "victim"]
    first, second = cases[0], cases[1]
    stats = glitch.resolve([(first, None)], 60, lambda case, _: {
        "simulated_v": 0.4, "receiver_max_v": 0.4, "receivers_v": {"u_rcv/A": 0.4, "u_ff/CLK": 0.3}}, 4)
    assert first["verdict"] == "PASS" and stats["simulated_decks"] == 1 and stats["workers"] == 4
    stats = glitch.resolve([(second, None)], 0, lambda case, _: {})
    assert second["verdict"] == "NOT_MEASURED" and "wall time" in second["verdict_basis"]
    assert stats["not_reached"] == 1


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
    assert not [c for c in cases if c["net"] == "victim"]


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
    libs = [library(tmp_path)]
    slews = {"u_agg/Y": (0.3e-9, 0.25e-9)}
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / "run", None, slews)
    low = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    assert low["aggressors"][0]["ramp_basis"] == "sta"
    assert low["aggressors"][0]["ramp_s"] == pytest.approx(glitch.slew_tau_s(libs[0], 0.3e-9))
    assert result["aggressor_edges"]["sta"] >= 1
    # A victim whose aggressor edges come from OpenSTA is still a correlation sample.
    samples = glitch.choose_samples(cases, glitch.read_spef(spef(tmp_path)), libs, 10)
    assert any(case is low for case, _ in samples)


def test_core_scope_is_standard_cell_driver_and_receivers(tmp_path):
    cells = tmp_path / "cells.spice"
    cells.write_text(".SUBCKT inv A Y VDD VSS\n.ends\n.subckt nand2 A B Y VDD VSS\n.ends\n")
    names = glitch.subckt_names([cells])
    assert names == {"inv", "nand2"}
    assert glitch.core_case({"driver": "INV", "sinks": [{"cell": "nand2"}]}, names)
    assert not glitch.core_case({"driver": "INV", "sinks": [{"cell": "pad_in"}]}, names)
    assert not glitch.core_case({"driver": "pad_in", "sinks": [{"cell": "inv"}]}, names)
    assert not glitch.core_case({"driver": None, "sinks": [{"cell": "inv"}]}, names)
