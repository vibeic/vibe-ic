"""Signal-net electromigration: charge balance on the routed extraction against the PDK limits."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("librelane")

import flow_signal_em as em  # noqa: E402
from em_current_density_check import current_limits_by_kind  # noqa: E402
from librelane.steps import StepException  # noqa: E402

VOLTAGE, PERIOD = 5.0, 40e-9
LIMITS = {"metal1": {"A_per_unit": 1e-3, "basis": "ac"}, "via1": {"A_per_cut": 0.28e-3, "basis": "ac"},
          "metal2": {"A_per_unit": 1e-3, "basis": "ac"}}
# drv --M1--> J2 --via--> J3, then on M2 up to load a and down to J5, load b
M1 = "WIRE\tMetal1\t0\t0.2\t-100\t-100\t1100\t100"
VIA = "VIA\tVia1\t1\t0.0676\t900\t-100\t1100\t100"
UP = "WIRE\tMetal2\t0\t0.4\t800\t0\t1200\t2100"
DOWN = "WIRE\tMetal2\t0\t0.4\t800\t-2100\t1200\t0"
RC = ("RC\tI10\tJ2\t1000\t0", "RC\tJ2\tJ3\t1000\t0", "RC\tJ3\tI11\t1000\t2000", "RC\tJ3\tJ5\t1000\t-2000",
      "RC\tJ5\tI12\t1000\t-2000")
NETS = "\n".join((
    f"CLOCK\tclk\t{PERIOD}", "NET\t7\tn1\t0\tSIGNAL", M1, VIA, UP, DOWN, *RC,
    "PIN\tI10\tdrv/Z\t1\t0\t", "PIN\tI11\ta/I\t0\t3e-15\t",
    "PIN\tI12\tb/I\t0\t5e-15\t",
    "END"))
SPEF = """*C_UNIT 1 PF
*NAME_MAP
*7 n1
*8 other
*10 drv
*11 a
*12 b
*D_NET *7 0.1
*CONN
*I *10:Z O
*CAP
1 *10:Z 0.001
2 *7:2 0.002
3 *7:3 0.004
4 *11:I 0.010
5 *12:I 0.020
6 *7:5 *8:9 0.006
*RES
1 *10:Z *7:2 1.0
*END
"""


def _judge(nets=NETS, spef=SPEF, loads=None, limits=LIMITS):
    parsed, fastest = em.read_nets(nets)
    return em.judge(parsed, fastest, em.read_capacitances(spef), loads or ({}, set()), VOLTAGE, limits)


def _currents(nets=NETS, currents=None):
    return em.element_currents(em.read_nets(nets)[0][0], currents)


def test_each_element_carries_the_charge_beyond_it_plus_its_near_node():
    assert _currents(currents={"I10": 1.0, "J2": 2.0, "J3": 4.0, "I11": 10.0, "J5": 20.0}) == [
        37.0, 36.0, 14.0, 24.0, 20.0]


def test_a_routed_shape_carries_the_largest_element_ending_in_it_and_otherwise_the_whole_net():
    spare = "WIRE\tMetal2\t0\t0.4\t5000\t5000\t6000\t5200"
    net = em.read_nets(NETS.replace(UP, UP.replace("\t0\t1200", "\t50\t1200") + "\n" + spare))[0][0]
    found = em.shape_currents(net, {"I10": 1.0, "J2": 2.0, "J3": 4.0, "I11": 10.0, "J5": 20.0})
    # M1, the via and the lower wire touch the trunk; the upper wire holds its own end only.
    assert [current for _, current in found] == [37.0, 37.0, 14.0, 37.0, 37.0]
    assert found[3][0]["box"][0] == 5000


def test_a_net_is_judged_at_its_clock_rate_with_pin_loads_and_both_sides_of_the_coupling():
    rows, unmeasured = _judge()
    assert unmeasured == [] and len(rows) == 1
    # 37 fF of ground capacitance, 8 fF of pins, 6 fF of coupling counted for this net and for its neighbour.
    current = (37e-15 + 8e-15 + 2 * 6e-15) * VOLTAGE / PERIOD
    assert rows[0]["layer"] == "Metal1" and rows[0]["segments"] == 4
    assert rows[0]["current_a"] == pytest.approx(current)
    assert rows[0]["utilization_pct"] == pytest.approx(current / 0.2e-3 * 100)


@pytest.mark.parametrize("change,layer", [
    ((SPEF.replace("*11:I 0.010", "*11:I 4.0"), NETS), "Metal1"),
    ((SPEF.replace("*11:I 0.010", "*11:I 4.0"), NETS.replace("Metal1\t0\t0.2", "Metal1\t0\t20.0").replace("Metal2\t0\t0.4", "Metal2\t0\t20.0")), "Via1"),
])
def test_an_overloaded_wire_or_via_is_over_the_limit(change, layer):
    rows, unmeasured = _judge(change[1], change[0])
    assert unmeasured == []
    assert rows[0]["layer"] == layer and rows[0]["utilization_pct"] > 100


def test_two_cuts_carry_twice_the_current_of_one():
    wide = NETS.replace("Metal1\t0\t0.2", "Metal1\t0\t20.0").replace("Metal2\t0\t0.4", "Metal2\t0\t20.0")
    one = _judge(wide)[0][0]
    two = _judge(wide.replace("Via1\t1\t0.0676", "Via1\t2\t0.1352"))[0][0]
    assert one["layer"] == two["layer"] == "Via1"
    assert two["utilization_pct"] == pytest.approx(one["utilization_pct"] / 2)


def test_an_external_port_load_reaches_the_driver():
    port = NETS.replace("PIN\tI12\tb/I\t0\t5e-15", "PIN\tB12\tout[0]\t0\t0").replace("J5\tI12", "J5\tB12")
    spef = SPEF.replace("*12 b", "*12 out\\[0\\]").replace("*12:I", "*12")
    loads = em.external_loads("set_load -pin_load 0.0729 [get_ports {out[0]}]\n")
    assert loads == ({"out[0]": pytest.approx(72.9e-15)}, set())
    bare, loaded = _judge(port, spef)[0][0], _judge(port, spef, loads)[0][0]
    assert loaded["current_a"] - bare["current_a"] == pytest.approx(72.9e-15 * VOLTAGE / PERIOD)


@pytest.mark.parametrize("lines,expected", [
    (("-pin_load -min 1.0000", "-pin_load -max 50.0000"), 50e-12),
    (("-pin_load -rise 3.0000", "-pin_load -fall 2.0000"), 3e-12),
    (("-pin_load -rise -min 1.0000", "-pin_load -rise -max 2.0000", "-pin_load -fall -min 4.0000",
      "-pin_load -fall -max 3.0000", "-wire_load 0.5000"), 4.5e-12),
])
def test_the_largest_external_load_counts_in_every_form_the_tool_writes(lines, expected):
    loads, nets = em.external_loads("".join(f"set_load {line} [get_ports {{out}}]\n" for line in lines))
    assert loads == {"out": pytest.approx(expected)} and nets == set()


def test_a_load_on_a_net_leaves_that_net_unmeasured():
    loads = em.external_loads("set_load  0.5000 [get_nets {n1}]\n")
    assert loads == ({}, {"n1"})
    rows, unmeasured = _judge(loads=loads)
    assert rows == [] and "load on the net itself" in unmeasured[0]["reason"]


@pytest.mark.parametrize("line", [
    "set_load -pin_load 0.5 [get_ports [list a b]]", "set_load -pin_load [get_ports {a}]",
    "set_load -subtract_pin_load 0.5 [get_nets {n1}]", "set_load -pin_load nan [get_ports {a}]",
])
def test_a_load_that_is_not_understood_is_refused(line):
    with pytest.raises(StepException, match="NOT_MEASURED: external load not understood"):
        em.external_loads(line + "\n")


def test_a_load_on_an_unknown_port_is_refused():
    with pytest.raises(StepException, match="NOT_MEASURED: external load on elsewhere"):
        _judge(loads=({"elsewhere": 1e-12}, set()))


def test_every_net_is_rated_at_the_fastest_clock_of_the_design():
    slow = _judge()[0][0]
    fast = _judge(NETS.replace("NET\t7", f"CLOCK\tfast\t{PERIOD / 100}\nNET\t7"))[0][0]
    assert fast["current_a"] == pytest.approx(100 * slow["current_a"])


def test_the_row_names_what_a_pass_does_not_cover(tmp_path):
    import flow_engine as engine

    row = next(row for row in json.loads(engine.TABLE.read_text())["steps"]
               if row["name"] == "candidate_electromigration")
    observations, checks = engine.report_observations(
        row, tmp_path, engine.ToolResult(True, 0), {}, {"ic": False, "hard_ip": True}, tmp_path)
    assert checks == []
    assert {item["metric"]: item["status"] for item in observations} == dict.fromkeys(
        ("signal_em_rms_and_peak_current", "em_contact_and_in_cell_metal_current", "signal_em_glitch_activity"),
        "NOT_MEASURED")
    assert all(item["reason"].startswith("Not ") for item in observations)


def test_elements_inside_a_loop_carry_the_whole_net():
    looped = NETS.replace("PIN\tI10", "RC\tI11\tJ5\t1000\t-2000\nPIN\tI10")
    assert _currents(looped, {"I10": 1.0, "I11": 10.0, "I12": 20.0}) == [31.0, 30.0, 31.0, 31.0, 20.0, 31.0]


def test_the_worst_of_several_drivers_counts():
    both = NETS.replace("PIN\tI11\ta/I\t0", "PIN\tI11\ta/I\t1")
    # From drv, the element to a carries a alone (1); from a, it carries the rest of the net (10 + 1).
    assert _currents(both, {"I10": 9.0, "I11": 1.0, "I12": 1.0}) == [11.0, 9.0, 11.0, 1.0, 1.0]


@pytest.mark.parametrize("nets,spef,limits,reason", [
    (NETS, SPEF.replace("*D_NET *7", "*D_NET *8"), LIMITS, "no extraction"),
    (NETS, SPEF.replace("*7:3 0.004", "*7:99 0.004"), LIMITS, "not in the extracted network"),
    (NETS, SPEF.replace("*7:3 0.004", "*8:3 0.004"), LIMITS, "not on the net"),
    (NETS.replace("\t3e-15\t", "\tnone\t"), SPEF, LIMITS, "no Liberty capacitance"),
    (NETS.replace("RC\tJ3\tJ5", "RC\tJ6\tJ5"), SPEF, LIMITS, "not connected"),
    (NETS.replace("J5\t1000\t-2000", "J5\t1000\t-9000"), SPEF, LIMITS, "outside the routed metal"),
    (NETS.replace(DOWN, DOWN.replace("0.4", "0.0")), SPEF, LIMITS, "no average current limit"),
    (NETS.replace("\n".join((M1, VIA, UP, DOWN)) + "\n", ""), SPEF, LIMITS, "shapes were not read"),
    (NETS.replace("\n".join((M1, VIA, UP, DOWN, *RC)) + "\n", "").replace("\tSIGNAL", "\tSIGNAL\t1"), SPEF, LIMITS,
     "shapes were not read"),
    (NETS.replace("NET\t7\tn1\t0", "NET\t7\tn1\t1"), SPEF, LIMITS, "special wires"),
    (NETS.replace(f"CLOCK\tclk\t{PERIOD}\n", ""), SPEF, LIMITS, "no clock"),
    (NETS, SPEF, {"metal1": LIMITS["metal1"]}, "no average current limit"),
    (NETS, SPEF.replace("0.010", "nan"), LIMITS, "finite"),
    (NETS.replace("SIGNAL", "ANALOG"), SPEF, LIMITS, "the net is analog"),
    (NETS.replace("drv/Z\t1\t0\t", "drv/Z\t1\t0\thas no digital function in Liberty"), SPEF, LIMITS,
     "drv/Z has no digital function in Liberty, so the net may carry a DC current"),
    (NETS.replace("a/I\t0\t3e-15\t", "a/I\t0\t3e-15\tis an analog or supply pin"), SPEF, LIMITS, "DC current"),
])
def test_an_input_that_cannot_be_solved_leaves_the_net_unmeasured(nets, spef, limits, reason):
    rows, unmeasured = _judge(nets, spef, limits=limits)
    assert rows == [] and [item["net"] for item in unmeasured] == ["n1"]
    assert reason in unmeasured[0]["reason"]


def test_a_pad_net_without_routed_metal_is_listed_and_not_judged():
    pad = "\n".join((f"CLOCK\tclk\t{PERIOD}", "NET\t7\tn1\t0\tSIGNAL", "PIN\tB1\tclk\t1\t0\t",
                     "PIN\tI2\tpad/PAD\t0\t3e-12\t", "END"))
    assert _judge(pad) == ([{"net": "n1", "segments": 0}], [])


def test_a_truncated_report_is_refused():
    with pytest.raises(StepException, match="truncated"):
        em.read_nets(NETS.removesuffix("END"))


TECH = """
LAYER Metal1
  TYPE ROUTING ;
  THICKNESS 0.54 ;
  DCCURRENTDENSITY AVERAGE 0.67 ;
  ACCURRENTDENSITY AVERAGE 1.00 ;
END Metal1
LAYER Via1
  TYPE CUT ;
  ACCURRENTDENSITY AVERAGE 0.28 ;
  DCCURRENTDENSITY AVERAGE 0.18 ;
END Via1
VIA Via1_HV DEFAULT
  LAYER Metal1 ;
    RECT -0.19 -0.14 0.19 0.14 ;
  LAYER Via1 ;
    RECT -0.13 -0.13 0.13 0.13 ;
END Via1_HV
"""


def test_the_limits_are_the_published_bi_directional_values():
    limits, unjudged = current_limits_by_kind(TECH, "gf180mcuD")
    assert limits["metal1"]["A_per_unit"] == pytest.approx(1.0e-3)
    assert limits["via1"]["A_per_cut"] == pytest.approx(0.28e-3)
    assert unjudged == []
    with pytest.raises(ValueError, match="differs from the LEF"):
        current_limits_by_kind(TECH.replace("AVERAGE 0.28", "AVERAGE 0.56"), "gf180mcuD")


def test_without_an_ac_average_the_dc_limit_applies_and_the_rms_limit_of_a_wire_is_read():
    limits, unjudged = current_limits_by_kind(
        TECH.replace("ACCURRENTDENSITY AVERAGE 1.00", "ACCURRENTDENSITY RMS 6.1"), "test-pdk")
    assert limits["metal1"]["A_per_unit"] == pytest.approx(0.67e-3)
    assert limits["metal1"]["rms_A_per_unit"] == pytest.approx(6.1e-3)
    assert limits["via1"]["A_per_unit"] == pytest.approx(0.28e-3)  # areal: no per-cut authority
    assert unjudged == []


@pytest.mark.parametrize("old,new,named", [
    ("ACCURRENTDENSITY AVERAGE 1.00", "ACCURRENTDENSITY PEAK 9.0", "Metal1 ACCURRENTDENSITY PEAK"),
    ("ACCURRENTDENSITY AVERAGE 1.00 ;", "ACCURRENTDENSITY RMS\n    FREQUENCY 1 100 ;", "Metal1 ACCURRENTDENSITY RMS"),
    ("ACCURRENTDENSITY AVERAGE 0.28", "ACCURRENTDENSITY RMS 0.5", "Via1 ACCURRENTDENSITY RMS"),
])
def test_a_published_limit_of_another_form_is_named_as_not_judged(old, new, named):
    limits, unjudged = current_limits_by_kind(TECH.replace(old, new), "test-pdk")
    assert unjudged == [named] and not any("rms_A_per_unit" in limit for limit in limits.values())


RMS = {name: {**limit, **({"rms_A_per_unit": 2e-3} if name.startswith("metal") else {})}
       for name, limit in LIMITS.items()}
EDGED = NETS.replace("PIN\tI10", "EDGE\t0.05\nEDGE\t0.04\nPIN\tI10").replace(
    "END", "NET\t8\tother\t0\tSIGNAL\nEDGE\t0.01\nPIN\tI20\tagg/Z\t1\t0\t\nEND")


def _rms(nets=EDGED, factor=0.7, limits=RMS):
    parsed, fastest = em.read_nets(nets)
    rows, unmeasured = em.judge(parsed, fastest, em.read_capacitances(SPEF), ({}, set()), VOLTAGE, limits, factor)
    return [row for row in rows if row["segments"]], unmeasured


def test_the_rms_current_adds_each_charge_with_the_transition_that_moves_it():
    rows, unmeasured = _rms()
    assert unmeasured == []
    # 51 fF move with this net's fastest edge (40 ps), 6 fF of coupling with the neighbour's (10 ps).
    amplitude = VOLTAGE * (2 * 0.7 / PERIOD) ** 0.5 * (51e-15 / 40e-12 ** 0.5 + 6e-15 / 10e-12 ** 0.5)
    assert rows[0]["limit"] == "LEF ACCURRENTDENSITY RMS" and rows[0]["layer"] == "Metal1"
    assert rows[0]["current_a"] == pytest.approx(amplitude)
    assert rows[0]["utilization_pct"] == pytest.approx(amplitude / (2e-3 * 0.2) * 100)
    assert rows[0]["edge_s"] == pytest.approx(40e-12) and rows[0]["edge_from"] == "OpenSTA"


def test_the_rms_limit_can_fail_a_net_that_the_average_limit_passes():
    tight = {**RMS, "metal1": {**RMS["metal1"], "rms_A_per_unit": 1e-4}}
    assert _judge()[0][0]["utilization_pct"] < 100 < _rms(limits=tight)[0][0]["utilization_pct"]


def test_a_net_without_a_transition_takes_the_fastest_of_the_design():
    # OpenSTA gives 0 for a constant driver and its infinity for a pin without a path.
    rows, _ = _rms(EDGED.replace("EDGE\t0.05\nEDGE\t0.04", "EDGE\t0.0\nEDGE\t1e+30"))
    assert rows[0]["edge_s"] == pytest.approx(10e-12) and rows[0]["edge_from"] != "OpenSTA"


@pytest.mark.parametrize("nets,factor,reason", [
    (NETS, 0.7, "no driver has a transition time"),
    (EDGED, None, "no driver has a transition time"),
    (EDGED.replace("EDGE\t0.05\nEDGE\t0.04\nPIN\tI10\tdrv/Z", "PIN\tB10\tin").replace("RC\tI10", "RC\tB10"), 0.7,
     "the input port has no transition time"),
])
def test_without_a_transition_time_the_rms_current_is_not_measured(nets, factor, reason):
    rows, unmeasured = _rms(nets, factor)
    assert rows == [] and reason in unmeasured[0]["reason"]


SLEWS = """
  slew_derate_from_library : 1.0000000000;
  slew_lower_threshold_pct_fall : 20.000000000;
  slew_lower_threshold_pct_rise : 20.000000000;
  slew_upper_threshold_pct_fall : 80.000000000;
  slew_upper_threshold_pct_rise : 80.000000000;
"""


def test_the_edge_shape_follows_the_liberty_thresholds():
    import math

    assert em.edge_shape([SLEWS]) == pytest.approx(math.log(4) / 2)
    assert em.edge_shape([SLEWS, SLEWS.replace("20.0", "10.0").replace("80.0", "90.0")]) == pytest.approx(math.log(9) / 2)


@pytest.mark.parametrize("libraries", [[], [""], [SLEWS.replace("library : 1.0", "library : 0.5")],
                                       [SLEWS.replace("80.0", "10.0")]])
def test_unusable_slew_thresholds_are_refused(libraries):
    with pytest.raises(StepException, match="NOT_MEASURED: RMS current needs"):
        em.edge_shape(libraries)


@pytest.mark.parametrize("emitted,expected", [
    ({"em_violations": 0, "em_worst_utilization_pct": 12.0}, "PASS"),
    ({"em_violations": 1, "em_worst_utilization_pct": 140.0}, "FAIL"),
    ({"signal_em_partial_worst_utilization_pct": 12.0}, "NOT_MEASURED"),
    (None, "NOT_MEASURED"),
])
def test_one_corner_decides_the_row(tmp_path, monkeypatch, emitted, expected):
    from types import SimpleNamespace

    import flow_engine as engine
    import flow_ir_corners

    def native(step, report, config, state, kwargs, directory):
        if config["DEFAULT_CORNER"] == "hot":
            if emitted is None:
                raise StepException("tool failed")
            return emitted, directory, {}
        return {"em_violations": 0, "em_worst_utilization_pct": 5.0}, directory, {}

    monkeypatch.setattr(flow_ir_corners, "_run_native", native)

    class Config(dict):
        def copy(self, **changes):
            return Config(self, **changes)

    step = SimpleNamespace(step_dir=str(tmp_path), config=Config(), warn=lambda message: None)
    metrics = em.measure_corners(step, None, ["cold", "hot"], {"cold": 25.0, "hot": 125.0}, 125.0, None, None)
    row = next(row for row in json.loads(engine.TABLE.read_text())["steps"]
               if row["name"] == "candidate_electromigration")
    supplies = {"em_violations": 0, "em_worst_utilization_pct": 5.0, "em_corners_above_pdk_basis": 0,
                "em_derated_worst_utilization_pct": 5.0}
    observed = engine.measure(row["checks"], {**supplies, **metrics}, {}, {"ic": True, "hard_ip": False})
    assert engine.evaluate(engine.ToolResult(True, 0), observed) == expected


IO_LIBRARY = """library ("io") {
  %s
  voltage_map("VCCD", 1.95); voltage_map("VDDIO", 5.5); voltage_map("VSSD", 0.0);
  cell ("pad") {
    pg_pin (VCCD) { voltage_name : "VCCD"; } pg_pin (VDDIO) { voltage_name : "VDDIO"; }
    bus (DM) { related_power_pin : "VCCD"; pin ("DM[2]") { direction : "input"; } }
    pin (OUT) { related_power_pin : "VCCD"; }
    pin (PAD) { related_power_pin : "VDDIO"; }
    pin (BARE) { direction : "inout"; }
  }
}
"""


def _supplies(text, tmp_path):
    parser = pytest.importorskip("libparse").LibertyParser
    path = tmp_path / "io.lib"
    path.write_text(text)
    with path.open() as stream:
        return em.pin_supplies(parser(stream).ast)


def test_each_io_pin_has_the_supply_of_its_own_rail(tmp_path):
    found = _supplies(IO_LIBRARY % "nom_voltage : 1.95;", tmp_path)
    assert found["pad/OUT"] == found["pad/DM[2]"] == 1.95 and found["pad/PAD"] == found["pad/BARE"] == 5.5


def test_a_library_without_nom_voltage_uses_its_supply_map_and_one_without_both_has_no_supply(tmp_path):
    found = _supplies(IO_LIBRARY % "", tmp_path)
    assert found["pad/OUT"] == 1.95 and found["pad/PAD"] == found["pad/BARE"] == 5.5
    bare = "\n".join(line for line in (IO_LIBRARY % "").splitlines() if "voltage_map" not in line)
    assert _supplies(bare, tmp_path) == {}


def test_a_net_swings_to_the_highest_supply_of_its_pins_and_an_unknown_pin_leaves_it_unmeasured():
    nets = NETS.replace("PIN\tI10\tdrv/Z\t1\t0\t", "PIN\tI10\tdrv/Z\t1\t0\t\tbuf/Z").replace(
        "3e-15\t", "3e-15\t\tpad/PAD").replace("5e-15\t", "5e-15\t\tpad/DM[1]")
    parsed, fastest = em.read_nets(nets)
    supplies = {"buf/Z": 1.95, "pad/PAD": 5.5, "pad/DM": 1.95}
    assert em.net_swings(parsed, supplies) == {"n1": 5.5}
    assert em.net_swings(parsed, {k: v for k, v in supplies.items() if k != "pad/PAD"}) == {}
    rows, unmeasured = em.judge(parsed, fastest, em.read_capacitances(SPEF), ({}, set()), {}, LIMITS)
    assert rows == [] and "no supply voltage" in unmeasured[0]["reason"]


def test_a_neighbour_couples_with_its_own_swing():
    parsed, fastest = em.read_nets(NETS)
    current = lambda swings: em.judge(parsed, fastest, em.read_capacitances(SPEF), ({}, set()), swings,
                                      LIMITS)[0][0]["current_a"]
    # 51 fF move with this net, 6 fF of coupling with the neighbour.
    assert current({"n1": 2.0, "other": 5.5}) == pytest.approx((51e-15 * 2.0 + 6e-15 * 5.5) / PERIOD)
    assert current({"n1": 2.0, "third": 5.5}) == current({"n1": 2.0, "other": 5.5})  # unknown: the highest


def test_a_pin_whose_stated_supply_has_no_value_has_no_supply(tmp_path):
    # An analog pad library names the rail in lower case and has no voltage_map; its nom_voltage is not the pad's swing.
    text = (IO_LIBRARY % "nom_voltage : 1.60;").replace('related_power_pin : "VDDIO"', 'related_power_pin : "vddio"')
    found = _supplies("\n".join(line for line in text.splitlines() if "voltage_map" not in line), tmp_path)
    assert "pad/PAD" not in found and "pad/OUT" not in found and found["pad/BARE"] == 1.60


def test_a_net_never_swings_below_the_core_supply():
    parsed, _ = em.read_nets(NETS.replace("drv/Z\t1\t0\t", "drv/Z\t1\t0\t\tsram/dout").replace(
        "3e-15\t", "3e-15\t\tsram/din").replace("5e-15\t", "5e-15\t\tsram/din"))
    assert em.net_swings(parsed, {"sram/dout": 1.8, "sram/din": 1.8}, 1.95) == {"n1": 1.95}


def test_only_an_output_with_a_constant_function_and_no_enable_is_constant(tmp_path):
    parser = pytest.importorskip("libparse").LibertyParser
    path = tmp_path / "ties.lib"
    path.write_text('''library ("ties") {
  cell ("t") {
    pin (HI) { direction : "output"; function : "1"; }
    pin (LO) { direction : "output"; function : "0"; }
    pin (EN) { direction : "output"; function : "1"; three_state : "!A"; }
    pin (IO) { direction : "inout"; function : "1"; }
    pin (Y) { direction : "output"; function : "A"; }
    pin (A) { direction : "input"; }
    pin (Q) { direction : "output"; }
  }
}
''')
    with path.open() as stream:
        roles = em.pin_roles(parser(stream).ast)
    assert roles == {"t/HI": "constant", "t/LO": "constant", "t/EN": "other", "t/IO": "other", "t/Y": "other",
                     "t/A": "input", "t/Q": "other"}


ROLES = {"tie/HI": "constant", "buf/Z": "other", "buf/A": "input", "pad/IO": "other"}
TIED = NETS.replace("drv/Z\t1\t0\t", "drv/Z\t1\t0\t\ttie/HI").replace("3e-15\t", "3e-15\t\tbuf/A").replace(
    "5e-15\t", "5e-15\t\tbuf/A")


@pytest.mark.parametrize("nets,constant", [
    (TIED, True),
    (TIED.replace("a/I\t0\t3e-15\t\tbuf/A", "a/I\t1\t3e-15\t\tbuf/Z"), False),  # a second, real driver
    (TIED.replace("a/I\t0\t3e-15\t\tbuf/A", "a/I\t0\t3e-15\t\tpad/IO"), False),  # a pin that can drive
    (TIED.replace("a/I\t0\t3e-15\t\tbuf/A", "a/I\t0\t3e-15\t\tnew/X"), False),  # a pin Liberty does not describe
    (TIED.replace("PIN\tI11\ta/I\t0", "PIN\tB11\tin\t1").replace("3e-15\t\tbuf/A", "3e-15\t\t"), False),  # an input port
    (TIED.replace("tie/HI", "buf/Z"), False),
])
def test_a_net_is_constant_only_when_every_driver_is(nets, constant):
    assert em.constant_nets(em.read_nets(nets)[0], ROLES) == ({"n1"} if constant else set())


def _tied(spef=SPEF, limits=LIMITS, factor=None, nets=TIED):
    parsed, fastest = em.read_nets(nets)
    return em.judge(parsed, fastest, em.read_capacitances(spef), ({}, set()), {"n1": 2.0, "other": 5.5}, limits, factor,
                    em.constant_nets(parsed, ROLES))


def test_a_constant_net_carries_only_the_charge_of_its_neighbours():
    rows, unmeasured = _tied()
    assert unmeasured == [] and rows[0]["current_a"] == pytest.approx(6e-15 * 5.5 / PERIOD)
    edged = EDGED.replace("drv/Z\t1\t0\t", "drv/Z\t1\t0\t\ttie/HI").replace("3e-15\t", "3e-15\t\tbuf/A").replace(
        "5e-15\t", "5e-15\t\tbuf/A")
    parsed, fastest = em.read_nets(edged)
    rows, unmeasured = em.judge(parsed, fastest, em.read_capacitances(SPEF), ({}, set()), VOLTAGE, RMS, 0.7, {"n1"})
    row = next(row for row in rows if row["net"] == "n1")
    assert row["current_a"] == pytest.approx(VOLTAGE * (2 * 0.7 / PERIOD) ** 0.5 * 6e-15 / 10e-12 ** 0.5)
    assert row["edge_from"].startswith("constant driver")


def test_a_constant_net_beside_a_strong_neighbour_is_still_over_the_limit():
    rows, unmeasured = _tied(SPEF.replace("*8:9 0.006", "*8:9 4.0"))
    assert unmeasured == [] and rows[0]["utilization_pct"] > 100


def test_a_constant_net_without_coupling_is_judged_and_one_without_extraction_is_not():
    rows, unmeasured = _tied(SPEF.replace("6 *7:5 *8:9 0.006\n", ""))
    assert unmeasured == [] and rows[0]["utilization_pct"] == 0 and rows[0]["segments"] == 4
    assert _tied(SPEF.replace("*D_NET *7", "*D_NET *8"))[1][0]["reason"] == "the net has routed metal and no extraction"
    assert "finite" in _tied(SPEF.replace("0.010", "nan"))[1][0]["reason"]


def test_a_net_that_joins_cell_pins_without_routed_metal_is_listed_and_one_with_a_single_via_is_judged():
    bare = NETS.replace("\n".join((M1, VIA, UP, DOWN, *RC)) + "\n", "")
    assert _judge(bare) == ([{"net": "n1", "segments": 0}], [])
    # One via and nothing else: it is metal, so an extraction that does not fit it leaves the net unmeasured.
    rows, unmeasured = _judge(bare.replace("PIN\tI10", VIA + "\nPIN\tI10"))
    assert rows == [] and len(unmeasured) == 1
    # With its extraction the via is judged.
    one = "\n".join((f"CLOCK\tclk\t{PERIOD}", "NET\t7\tn1\t0\tSIGNAL\t1", VIA, "RC\tI10\tI11\t1000\t0",
                     "PIN\tI10\tdrv/Z\t1\t0\t", "PIN\tI11\ta/I\t0\t3e-15\t", "END"))
    spef = "\n".join(line for line in SPEF.splitlines() if not line.startswith(("2 ", "3 ", "5 ", "6 ")))
    rows, unmeasured = _judge(one, spef)
    assert unmeasured == [] and rows[0]["segments"] == 1 and rows[0]["layer"] == "Via1"
