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
    f"CLOCK\tclk\t{PERIOD}", "NET\t7\tn1\t0", M1, VIA, UP, DOWN, *RC,
    f"PIN\tI10\tdrv/Z\t1\t0\t{PERIOD}", f"PIN\tI11\ta/I\t0\t3e-15\t{PERIOD}",
    f"PIN\tI12\tb/I\t0\t5e-15\t{PERIOD}",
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
    return em.judge(parsed, fastest, em.read_capacitances(spef), loads or {}, VOLTAGE, limits)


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
    loads = em.port_loads("set_load -pin_load 0.0729 [get_ports {out[0]}]\n")
    assert loads == {"out[0]": pytest.approx(72.9e-15)}
    bare, loaded = _judge(port, spef)[0][0], _judge(port, spef, loads)[0][0]
    assert loaded["current_a"] - bare["current_a"] == pytest.approx(72.9e-15 * VOLTAGE / PERIOD)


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
    (NETS.replace("\n".join((M1, VIA, UP, DOWN, *RC)) + "\n", ""), SPEF, LIMITS, "no routed metal"),
    (NETS.replace("NET\t7\tn1\t0", "NET\t7\tn1\t1"), SPEF, LIMITS, "special wires"),
    (NETS.replace(f"CLOCK\tclk\t{PERIOD}\n", "").replace(str(PERIOD), ""), SPEF, LIMITS, "no clock"),
    (NETS, SPEF, {"metal1": LIMITS["metal1"]}, "no average current limit"),
    (NETS, SPEF.replace("0.010", "nan"), LIMITS, "finite"),
])
def test_an_input_that_cannot_be_solved_leaves_the_net_unmeasured(nets, spef, limits, reason):
    rows, unmeasured = _judge(nets, spef, limits=limits)
    assert rows == [] and [item["net"] for item in unmeasured] == ["n1"]
    assert reason in unmeasured[0]["reason"]


def test_a_pad_net_without_routed_metal_is_listed_and_not_judged():
    pad = "\n".join((f"CLOCK\tclk\t{PERIOD}", "NET\t7\tn1\t0", f"PIN\tB1\tclk\t1\t0\t{PERIOD}",
                     f"PIN\tI2\tpad/PAD\t0\t3e-12\t{PERIOD}", "END"))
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


def test_without_an_ac_average_the_dc_limit_applies_and_an_rms_limit_is_named():
    limits, unjudged = current_limits_by_kind(
        TECH.replace("ACCURRENTDENSITY AVERAGE 1.00", "ACCURRENTDENSITY RMS 6.1"), "test-pdk")
    assert limits["metal1"]["A_per_unit"] == pytest.approx(0.67e-3)
    assert limits["via1"]["A_per_unit"] == pytest.approx(0.28e-3)  # areal: no per-cut authority
    assert unjudged == ["Metal1 ACCURRENTDENSITY RMS"]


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
