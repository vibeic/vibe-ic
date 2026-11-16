#!/usr/bin/env python3
"""A declared clock input and digital output carry a native clock-to-output arc.

The A8 Liberty used to declare every non-rail pin `inout; is_analog`, so a
clocked block's logic output reached STA with no arc and the Liberty audit
failed it as the zero-delay defect. These tests pin the producer: the arc comes
from an ngspice transient of the delivered deck, and nothing else.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import analog_a8_hardmacro_emit as E  # noqa: E402
import analog_liberty_nonzero_delay_check as audit  # noqa: E402


def _ramp(times, start, sense, width=2e-9, vdd=1.2):
    low, high = (0.0, vdd) if sense > 0 else (vdd, 0.0)
    return [low if t <= start else high if t >= start + width
            else low + (high - low) * (t - start) / width for t in times]


def test_declared_pin_types_select_the_logic_interface():
    pins = {"vdd": {"type": "power", "direction": "inout"},
            "clk": {"type": "clock", "direction": "input"},
            "q": {"type": "digital", "direction": "output"},
            "vin": {"type": "analog", "direction": "input"},
            "vout": {"type": "analog", "direction": "output"}}
    assert E.digital_interface(pins, ["vdd", "clk", "q", "vin", "vout"]) == (["clk"], ["q"])


def test_each_output_edge_is_timed_from_the_latest_clock_edge():
    edges = E._clock_edges(1e-6, 1e-9, 1e-9, 499e-9, 1e-6, 4e-6)
    times = [i * 0.1e-9 for i in range(40001)]
    rise = _ramp(times, 1.5e-6 + 20e-9, 1)
    fall = _ramp(times, 2.5e-6 + 30e-9, -1)
    values = [r if t < 2.2e-6 else f for t, r, f in zip(times, rise, fall)]
    rows = E._arc_samples([times, values], edges, 1.2)
    assert [(row["clock_edge"], row["output"]) for row in rows] == [("falling", "rise"), ("falling", "fall")]
    assert rows[0]["delay_s"] == pytest.approx(21e-9 - 0.5e-9, abs=1e-12)
    assert rows[1]["delay_s"] == pytest.approx(31e-9 - 0.5e-9, abs=1e-12)
    assert rows[0]["transition_s"] == pytest.approx(1.2e-9, abs=1e-12)


BASE = "\n".join([
    "* delivered deck", "v_vdd vdd 0 dc 1.2", "v_clk clk 0 pulse(0 1.2 1u 1n 1n 499n 1u)",
    "V_A8_supply_0 vdd a8_dut_0 0", "E_A8_unload_2 q 0 a8_dut_2 0 1",
    "XU a8_dut_0 clk a8_dut_2 blk", ".control", "op", ".endc", ".end", ""])


def test_the_delivered_deck_becomes_one_clock_to_output_transient():
    text, clock = E._timing_deck(BASE, ["vdd", "clk", "q"], "clk", ["q"], 1.2, 0.05, "/w/x.txt")
    ramp = 1.2e-9 / 0.6
    assert clock["tr"] == clock["tf"] == pytest.approx(ramp)
    # The clock's 50 % high time is the delivered one.
    assert clock["tr"] / 2 + clock["pw"] + clock["tf"] / 2 == pytest.approx(1e-9 / 2 + 499e-9 + 1e-9 / 2)
    assert "XU a8_dut_0 a8_clock_pin a8_dut_2 blk" in text
    assert "V_A8_clock_pin clk a8_clock_pin 0" in text
    assert "C_A8_load_0 a8_dut_2 0 0.05p" in text
    assert "\nop\n" not in text and "wrdata /w/x.txt v(a8_clock_pin) v(a8_dut_2)" in text


def test_a_clock_without_a_delivered_pulse_is_refused():
    with pytest.raises(ValueError, match="pulse source"):
        E._timing_deck(BASE.replace("pulse(0 1.2 1u 1n 1n 499n 1u)", "dc 0"),
                       ["vdd", "clk", "q"], "clk", ["q"], 0.1, 0.005, "/w/x.txt")


def _record(delay=(4.0, 5.0)):
    out = {"clock_edge": "falling", "transitions": 2}
    points = []
    for transition in E._TIMING_TRANSITIONS_NS:
        for load in E._TIMING_LOADS_PF:
            scale = 1 + load + transition / 10
            points.append({"transition_ns": transition, "load_pf": load,
                           "clock_pin_capacitance_pf": {"rise": 0.011, "fall": 0.012},
                           "outputs": {"q": {**out, "delay_rise_ns": [d * scale for d in delay],
                                             "delay_fall_ns": [3.0 * scale],
                                             "transition_rise_ns": [0.2 * scale],
                                             "transition_fall_ns": [0.1 * scale]}}})
    return {"clock": "clk", "outputs": ["q"], "points": points,
            "thresholds": {"delay": 0.5, "slew": [0.2, 0.8]},
            "grid": {"transition_ns": list(E._TIMING_TRANSITIONS_NS), "load_pf": list(E._TIMING_LOADS_PF)}}


def test_the_liberty_carries_the_measured_arc_and_leaves_analog_pins_analog(tmp_path):
    text = E.interface_liberty("blk", ["vdd", "vss"], ["vin", "clk", "q"],
                               {"liberty_value": 3.0, "liberty_power_unit": "1uW"}, _record())
    assert "pin (vin) {\n      direction : inout;\n      is_analog : true;" in text
    assert "clock : true;" in text and "capacitance : 0.012;" in text
    assert 'related_pin : "clk";' in text and "timing_type : falling_edge;" in text
    first = 5.0 * (1 + E._TIMING_LOADS_PF[0] + E._TIMING_TRANSITIONS_NS[0] / 10)
    assert f'"{first:.6g}, ' in text.split("cell_rise", 1)[1]
    libparse = pytest.importorskip("libparse")
    path = tmp_path / "blk.lib"
    path.write_text(text)
    with path.open() as stream:
        library = libparse.LibertyParser(stream).ast
    has_timing, values, cell = audit.analyze_liberty(library)
    assert cell == "blk" and has_timing and all(value > 0 for value in values)


TOGGLE = """.subckt blk vp vn control out
.model swm sw vt=1.15 vh=0.01 ron=1k roff=1e12
Bnq nq vn V = v(q,vn) > 0.5*v(vp,vn) ? 0 : v(vp,vn)
S1 nq m control vn swm
Cm m vn 20f
Bm mb vn V = v(m,vn)
Bnc nc vn V = v(vp,vn) - v(control,vn)
S2 mb q nc vn swm
Cq q vn 20f
Bo oi vn V = v(q,vn) > 0.5*v(vp,vn) ? v(vp,vn) : 0
Ro oi out 20k
Rbias vp vn 100k
.ends blk
"""


def test_native_transient_times_a_falling_edge_toggle(tmp_path, monkeypatch):
    binary = shutil.which("ngspice")
    if binary is None:
        pytest.skip("native ngspice is required for the clock-to-output transient")
    project = tmp_path / "proj"
    b = project / "phase3/analog/blk"
    b.mkdir(parents=True)
    (b / "models.lib").write_text(".lib nom\n.endl nom\n")
    (b / "blk.sp").write_text(".lib models.lib nom\n" + TOGGLE)
    (b / "extracted.spice").write_text(TOGGLE)
    (b / "tb_blk.sp").write_text(
        ".include blk.sp\nVMAIN vp 0 pwl(0 0 10n 2.3)\nVCK control 0 pulse(0 2.3 100n 1n 1n 249n 500n)\n"
        "XDUT vp 0 control out blk\n.end\n")
    topology = {"ports": ["vp", "vn", "control", "out"], "rails": {"vdd": "vp", "vss": "vn"},
                "interface_pins": [{"name": "vp", "direction": "inout", "type": "power"},
                                   {"name": "vn", "direction": "inout", "type": "ground"},
                                   {"name": "control", "direction": "input", "type": "clock"},
                                   {"name": "out", "direction": "output", "type": "digital"}]}
    monkeypatch.setattr(E, "_selected_native_binary",
                        lambda *a, **k: ({"path": binary, "selection": "discovered"}, ""))
    measurement = {"source_netlist": "phase3/analog/blk/extracted.spice",
                   "power_sources": [{"dc_plateau": "2.3"}],
                   "model_bindings": [{"path": str(b / "models.lib"), "section": "nom"}]}
    record, why, rc = E._native_timing_produce(project, "blk", "", topology, measurement,
                                               ["control"], ["out"])
    assert record is not None and rc == 0, why
    assert json.loads((b / E._A8_TIMING).read_text())["status"] == "MEASURED"
    light, heavy = record["points"][0]["outputs"]["out"], record["points"][1]["outputs"]["out"]
    assert light["clock_edge"] == "falling" and light["transitions"] >= 4
    # 20 kohm drives the load: the heavier load is measurably slower.
    assert max(heavy["delay_rise_ns"]) > max(light["delay_rise_ns"]) > 0
    assert E.load_native_timing(project, "blk", measurement, ["control"], ["out"]) == record
