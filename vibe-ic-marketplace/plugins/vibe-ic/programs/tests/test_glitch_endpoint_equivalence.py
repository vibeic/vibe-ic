import pytest

from test_glitch_noise import SPEF, engine, glitch, library, pdk_holding


@pytest.mark.parametrize("renamed", [False, True])
def test_distributed_endpoints_cannot_pass_either_bound(tmp_path, renamed):
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000")
    if renamed:
        text = text.replace("aggr", "source_far").replace("victim", "wire_new")
    path = tmp_path / "fixture.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]

    def run(argv, cwd):
        assert argv[0] != "ngspice", "collapsed linear deck must not run for this case"
        return engine(argv, cwd)

    _, cases, report = glitch.analyze_corner(path, libs, run, tmp_path / "run", pdk_holding(100.0))
    core = [c for c in cases if c["scope"] == "core"]
    assert {c["state"] for c in core} == {"high", "low"}
    assert report["safe_by_bound"] == 0
    assert all(c["reason"] == "pending" for c in core)
    assert all(c["bound_v"] < 1.5 for c in core)  # an estimate is still useful


def test_one_load_instance_connects_both_pins_and_model_must_have_driver_output(tmp_path):
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("*5:Y O *D INV", "*5:Y O *D INV\n*I load:A I *D NAND2\n*I load:B I *D NAND2")
    text = text.replace("1 *5:Y *2:1 10",
                        "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:1 load:A 1\n4 *2:2 load:B 1")
    path = tmp_path / "load.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"],
             "nand2": ["A", "B", "Y", "VDD", "VSS"]}
    assert glitch.deck_gap(case, spef, libs, ports) is None
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp",
                             "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    nand = [row for row in deck.splitlines() if row.lower().endswith(" nand2")]
    assert len(nand) == 1 and nand[0].split()[1:3] == ["n_load_A", "n_load_B"]
    ports["inv"].remove("Y")
    assert "INV/Y" in glitch.deck_gap(case, spef, libs, ports)
    ports["inv"].append("Y")
    ports["inv"].remove("A")
    assert "no transistor model pins: A" in glitch.deck_gap(case, spef, libs, ports)


def test_disconnected_single_endpoint_requires_electrical_evidence(tmp_path):
    text = SPEF.replace("1 *5:Y *2:1 10", "1 *5:Y *2:2 10")
    path = tmp_path / "disconnected.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    assert case["reason"] == "pending"
    assert "aggr:1" in glitch.deck_gap(case, spef, libs)


def test_distributed_timing_sample_cannot_clear_the_case(monkeypatch):
    from test_glitch_two_stage import _deck
    spans = {"a": (1e-9, 2e-9), "b": (3e-9, 4e-9)}
    spef = {"nets": {net: {"driver": {"node": net}} for net in spans}}
    slews = {"_windows": {net: {"rise": span} for net, span in spans.items()},
             "_clocks": {"clk": 10e-9}, "_propagated": {"clk"}}
    monkeypatch.setattr(glitch, "window_bound", lambda *_: ({
        "offsets_s": {"a": 0, "b": 2e-9}, "receivers_bound_v": {"u_r/A": 0.9}}, None))
    case = {"state": "low", "endpoint_gaps": {"a": {}}, "aggressors": [{"net": "a"}, {"net": "b"}],
            "holding_ohm": 100, "holding_basis": glitch.HOLDING_LABEL,
            "receivers": [{"inst": "u_r", "pin": "A", "margin_v": 1.0}]}
    aligned = {**_deck(1.1), "aggressor_crossings_s": {"a": 6e-9, "b": 6e-9}}

    def replay(offsets, shifts):
        start = 6e-9
        return {**_deck(0.8), "aggressor_crossings_s": {n: start + value for n, value in offsets.items()}}

    result = glitch.window_resolve(case, aligned, replay, spef, slews, waveforms=lambda _: {})
    assert result.get("receiver_max_v") is None
    assert result["reason"] == "distributed_window_unresolved"


def test_a_driver_that_is_also_a_load_keeps_its_plan_and_a_separate_load_copy(tmp_path):
    """The victim driver u_drv also receives the aggressor (u_drv:A on aggr). Wired into the held
    driver, the aggressor edge would drive it (logic, not coupling); the deck keeps u_drv's input on
    its drive plan and puts the extracted load pin on a separate copy of the cell, inputs tied."""
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 *3:A 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D INV\n*I *3:A I *D INV")
    path = tmp_path / "driver_load.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    assert case.get("endpoint_gaps")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    rows = deck.splitlines()
    driver = next(r for r in rows if r.startswith("Xvdrv "))
    assert driver.split()[1:3] == ["vdrv_A", "n_u_drv_Y"]
    assert any(r.split()[0].startswith("VS") and r.split()[1] == "vdrv_A" for r in rows)  # its drive plan
    copy = [r for r in rows if r.startswith("Xload") and "n_u_drv_A" in r.split()]
    assert len(copy) == 1 and copy[0].split()[2] != "n_u_drv_Y"  # the load pin stays, not on the held output


@pytest.mark.parametrize("state, kept", [("high", True), ("low", False)])
def test_a_driver_input_that_cannot_change_the_held_output_stays_connected(tmp_path, state, kept):
    """Victim driver u_drv is a NAND2 whose B input is on the aggressor. Held high, A = 0 holds the
    output whatever B does, so B stays on the aggressor net (its real load and feedthrough); held low,
    B can change the output, so B is split off as before."""
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 *3:B 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D INV\n*I *3:B I *D NAND2")
    text = text.replace("*I *3:Y O *D INV", "*I *3:Y O *D NAND2")
    path = tmp_path / "nand_driver.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == state)
    assert case.get("endpoint_gaps")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"],
             "nand2": ["A", "B", "Y", "VDD", "VSS"]}
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    rows = deck.splitlines()
    driver = next(r for r in rows if r.startswith("Xvdrv ")).split()
    note = next(r for r in rows if r.startswith("* driver_inputs u_drv"))
    if kept:
        assert driver[1:4] == ["vdrv_A", "n_u_drv_B", "n_u_drv_Y"] and "real B" in note
        assert any(r.startswith("VS") and r.split()[1] == "vdrv_A" and float(r.split()[-1]) == 0 for r in rows)  # A = 0 holds it high
        assert not any(r.startswith("Xload") and "n_u_drv_B" in r.split() for r in rows)
    else:
        assert driver[1:4] == ["vdrv_A", "vdrv_B", "n_u_drv_Y"] and "split B" in note
        assert any(r.startswith("Xload") and "n_u_drv_B" in r.split() for r in rows)


def test_an_input_port_with_a_declared_driving_cell_is_a_deck_driver(tmp_path):
    """The aggressor is driven from input port aggr_in, whose constraints declare a driving cell
    (set_driving_cell). The deck instantiates that cell; it has no extracted instance name, which
    is not an inconsistent extraction."""
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("*I *5:Y O *D INV", "*P aggr_in I\n*I u_ld:A I *D INV")  # one load: the port is declared
    text = text.replace("1 *5:Y *2:1 10", "1 aggr_in *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 u_ld:A 1")
    path = tmp_path / "port.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    slews = {"_ports": {"aggr_in": {"cell": "INV", "pin": "Y"}}}
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100), slews)
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    assert case.get("endpoint_gaps") and [a["net"] for a in case["aggressors"]] == ["aggr"]
    assert spef["nets"]["aggr"]["driver"]["declared"] == "set_driving_cell"
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    assert glitch.deck_gap(case, spef, libs, ports) is None
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    assert any(r.startswith("Xadrv0 ") and r.split()[2] == "n_aggr_in" for r in deck.splitlines())
    undeclared = {**spef["nets"]["aggr"]["driver"]}
    undeclared.pop("declared")
    spef["nets"]["aggr"]["driver"] = undeclared  # without a declared cell it is still refused
    assert glitch.deck_gap(case, spef, libs, ports) is not None
@pytest.mark.parametrize("state, kept", [("high", True), ("low", False)])
def test_an_aggressor_driver_input_on_the_victim_stays_connected_at_the_held_value(tmp_path, state, kept):
    """Aggressor driver u_agg is a NAND2 whose B input is on the victim net. Held high, B = 1 and the NAND still
    switches through A, so B stays on the victim net (the aggressor's edge feeds back through it); held low,
    B = 0 blocks the transition, so B is split off as before."""
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000")
    text = text.replace("*I *6:CLK I *D DFF", "*I *6:CLK I *D DFF\n*I *5:B I *D NAND2")
    text = text.replace("3 *1:1 *6:CLK 400", "3 *1:1 *6:CLK 400\n4 *1:1 *5:B 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D NAND2")
    path = tmp_path / "agg_on_victim.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == state)
    assert case.get("endpoint_gaps")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"],
             "nand2": ["A", "B", "Y", "VDD", "VSS"]}
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    rows = deck.splitlines()
    driver = next(r for r in rows if r.startswith("Xadrv0 ")).split()
    note = next(r for r in rows if r.startswith("* driver_inputs u_agg (aggressor)"))
    if kept:
        assert driver[2] == "n_u_agg_B" and "real B" in note
    else:
        assert driver[2] == "adrv0_B" and "split B" in note
        assert any(r.startswith("Xload") and "n_u_agg_B" in r.split() for r in rows)


def test_an_input_that_can_tri_state_the_held_output_is_split():
    """A three-state driver (Liberty three_state "!EN": high impedance while EN = 0) holds its output only while
    enabled: EN can change the held state even where the function alone does not depend on it."""
    cell = {"state": {}, "pins": {"A": {"direction": "input"}, "EN": {"direction": "input"},
                                  "Z": {"direction": "output", "function": "A", "three_state": "!EN"}}}
    assert glitch.holding_independent(cell, "Z", 0, ["EN"], {"A": 0, "EN": 1}) == []
    plain = {"state": {}, "pins": {**cell["pins"], "Z": {"direction": "output", "function": "A"}}}
    assert glitch.holding_independent(plain, "Z", 0, ["EN"], {"A": 0, "EN": 1}) == ["EN"]


# ---------------------------------------- IO cells with many tied control pins (sky130 gpiov2 pad)
PAD_PINS = {**{name: {"direction": "input", "function": "", "capacitance_f": 0} for name in
               ("PAD", "INP_DIS", *[f"CTL{i}" for i in range(12)])},
            "IN": {"direction": "output", "function": "(PAD&!INP_DIS)", "capacitance_f": 0}}
PAD_CELL = {"pins": PAD_PINS, "state": {}}
PAD_TIES = {**{f"CTL{i}": i % 2 for i in range(12)}, "INP_DIS": 0}


def test_a_cell_with_many_tied_inputs_is_planned_over_its_free_inputs_only():
    assert glitch.drive_plan(PAD_CELL, "IN", 1, toggle=True) is None  # 14 free inputs: not enumerable
    plan = glitch.drive_plan(PAD_CELL, "IN", 1, toggle=True, fixed=PAD_TIES)
    assert plan["after"]["PAD"] == 1 and plan["before"]["PAD"] == 0
    assert all(plan["before"][p] == v == plan["after"][p] for p, v in PAD_TIES.items())  # ties are in the plan
    assert glitch.drive_plan(PAD_CELL, "IN", 0, toggle=False, fixed=PAD_TIES)["static"]["PAD"] == 0


def test_the_plan_with_few_inputs_is_unchanged_by_ties():
    inv = {"pins": {"A": {"direction": "input", "function": ""}, "Y": {"direction": "output", "function": "!A"}},
           "state": {}}
    assert glitch.drive_plan(inv, "Y", 1, toggle=True) == glitch.drive_plan(inv, "Y", 1, toggle=True, fixed={})
    assert glitch.drive_plan(inv, "Y", 1, toggle=False, fixed={"A": 1}) is None


def test_a_driver_with_tied_controls_is_modelled_only_through_its_ties():
    libs = [{"cells": {"pad": PAD_CELL}}]
    driver = {"cell": "pad", "pin": "IN"}
    assert glitch._cell(libs, "pad")[1] is PAD_CELL
    assert not glitch._modelled(driver, libs, None, 1, toggle=True)
    assert glitch._modelled(driver, libs, None, 1, toggle=True, ties=PAD_TIES)


CDL = """* header
.SUBCKT pad_wrap PAD IN
Xbase PAD IN
+ top_cell
.ENDS

.SUBCKT unused_pad A B
Xu A B top_cell
.ENDS

.SUBCKT cdl_helper A
R1 A 0 1
.ENDS

.SUBCKT pad_with_helper A
Xh A cdl_helper
.ENDS
"""


def test_only_cdl_only_cells_the_netlist_places_reach_the_deck_cells(tmp_path):
    (tmp_path / "pads.cdl").write_text(CDL)
    (tmp_path / "pads.spice").write_text(".subckt top_cell a b\nR1 a b 1\n.ends\n.subckt unused_pad a b\n.ends\n")
    text = glitch.pad_cdl_cells([tmp_path / "pads.cdl"], [tmp_path / "pads.spice"],
                                "module t; pad_wrap u1 (.IN(x)); pad_with_helper u2 (.A(y)); endmodule")
    names = [line.split()[1] for line in text.splitlines() if line.upper().startswith(".SUBCKT")]
    assert names == ["cdl_helper", "pad_with_helper", "pad_wrap"]  # unused_pad: not placed, and SPICE defines it
    assert "top_cell" not in text.replace("Xbase PAD IN\n+ top_cell", "")  # no SPICE-defined cell is copied
    assert glitch.pad_cdl_cells([tmp_path / "pads.cdl"], [], "module t; endmodule") == ""
    assert glitch.pad_cdl_cells([tmp_path / "missing.cdl"], [], "pad_wrap") == ""


def test_a_rail_the_folding_left_is_held_at_the_cells_own_liberty_level(tmp_path):
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 *3:A 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D INV\n*I *3:A I *D INV")
    path = tmp_path / "rail.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    libs[0]["supplies"] = {**libs[0].get("supplies", {}), "VIO": 5.5}
    ports = {"inv": ["A", "Y", "VDD", "VSS", "VIO"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    assert any(r.startswith("VR_vdrv_VIO vdrv_VIO 0 PWL(0 0 1n 5.5)") for r in deck.splitlines())


def test_a_pin_the_liberty_reader_skips_is_held_at_its_netlist_tie(tmp_path, monkeypatch):
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 *3:A 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D INV\n*I *3:A I *D INV")
    path = tmp_path / "bus.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    monkeypatch.setattr(glitch, "tied_value", lambda spef, libs, inst, port: 1 if port == "DM[0]" else None)
    ports = {"inv": ["A", "Y", "VDD", "VSS", "DM[0]"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    rows = deck.splitlines()
    held = {r.split()[1]: r.split()[3] for r in rows if r.split()[0].startswith("VS") and r.split()[1].endswith("_DM[0]")}
    assert held["adrv0_DM[0]"] == "5.0"  # the instance that carries an extracted name: its tie (1) x VDD


def test_an_input_related_to_an_io_rail_swings_to_that_rail_and_a_core_input_to_the_core_supply(tmp_path):
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 *3:A 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D INV\n*I *3:A I *D INV")
    path = tmp_path / "rail_in.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    cell = libs[0]["cells"]["inv"] if "inv" in libs[0]["cells"] else libs[0]["cells"]["INV"]
    libs[0]["supplies"] = {**libs[0].get("supplies", {}), "VIO": 3.0}
    cell["pins"]["A"]["related_power"] = "VIO"
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    rows = {r.split()[1]: r for r in deck.splitlines() if r.split()[0].startswith("VS")}
    assert any(" 3.0" in r for n, r in rows.items() if n.endswith("_A")) and not any(
        " 5.0" in r for n, r in rows.items() if n.endswith("_A") and n.startswith("vdrv"))


# A switching neighbour that is an input of the held victim's driver also couples through that cell's transistors,
# where a hold state lets the pin switch. The calculated ceiling leaves this path out, so such a case never passes on it: it
# takes the full-load deck and every hold state. On constructed circuits with little wire coupling the native level was
# above the ceiling. No EDA tool runs.
PATH_PORTS = {"inv": ["A", "Y", "VDD", "VSS"], "nand2": ["A", "B", "Y", "VDD", "VSS"],
         "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}


def _cases(tmp_path, load, driver="*3:Y", cell="NAND2", load_cell=None):
    """The victim is driven by `cell` and coupled a thousand times weaker than in SPEF; `load` receives the aggressor."""
    text = SPEF.replace("*I *3:Y O *D INV", f"*I *3:Y O *D {cell}").replace("*1:1 *2:1 0.004", "*1:1 *2:1 0.000004")
    text = text.replace("*2:1 *1:1 0.004", "*2:1 *1:1 0.000004")
    text = text.replace("*I *5:Y O *D INV", f"*I *5:Y O *D INV\n*I {load} I *D {load_cell or cell}")
    text = text.replace("1 *5:Y *2:1 10", f"1 *5:Y *2:1 10\n2 *2:1 {load} 1").replace("*3:Y", driver)
    path = tmp_path / "gate_path.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100.0))
    return spef, libs, {c["state"]: c for c in cases if c["net"] == "victim"}


def _deck(case, spef, libs):
    text, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", PATH_PORTS, shifts={}, t_switch=6e-9)
    return text


def _driver(text):
    return next(row for row in text.splitlines() if row.startswith("Xvdrv ")).split()


def _stays_on_the_ceiling(case, spef, libs, plan=("vdrv_A", "vdrv_B")):
    assert "endpoint_gaps" not in case
    assert (case["verdict"], case["reason"]) == ("PASS", "bound")
    text = _deck(case, spef, libs)
    assert _driver(text)[1:1 + len(plan)] == list(plan)  # the plan's constant sources, as before
    assert "Xload" not in text


def test_a_neighbour_with_a_path_through_the_held_driver_never_passes_on_the_ceiling(tmp_path):
    """NAND2 held high, A on the aggressor: B = 0 lets A switch."""
    spef, libs, cases = _cases(tmp_path, "*3:A")
    high = cases["high"]
    assert list(high["endpoint_gaps"]) == ["aggr"] and high["endpoint_gaps"]["aggr"]["terminals"] == ["u_drv:A"]
    # the ceiling is far below every margin, and still decides nothing
    assert high["bound_v"] < 0.01 * min(r["margin_v"] for r in high["receivers"])
    assert (high["verdict"], high["reason"]) == ("NOT_MEASURED", "pending")
    assert glitch.deck_gap(high, spef, libs, PATH_PORTS) is None
    wired = [plan for plan, kept in glitch.victim_hold_scenarios(high, spef, libs, PATH_PORTS) if kept == ["A"]]
    assert len(wired) == 1 and wired[0]["static"]["B"] == 0
    row = _driver(_deck(dict(high, hold_scenario={"static": wired[0]["static"], "kept": ["A"]}), spef, libs))
    assert row[1] == "n_u_drv_A" and row[2] == "vdrv_B"


def test_an_input_that_cannot_switch_while_the_driver_holds_keeps_ceiling_and_deck(tmp_path):
    """The same NAND2 held low: only A = B = 1 holds it, so A cannot switch and there is no path."""
    spef, libs, cases = _cases(tmp_path, "*3:A")
    _stays_on_the_ceiling(cases["low"], spef, libs)


def test_a_neighbour_that_is_no_input_of_the_driver_keeps_ceiling_and_deck(tmp_path):
    spef, libs, cases = _cases(tmp_path, "*7:A")
    for case in cases.values():
        _stays_on_the_ceiling(case, spef, libs)


def test_a_sequential_driver_gets_the_full_deck(tmp_path):
    """Whether D reaches the held Q is not in the cell's combinational logic: treated as a path."""
    spef, libs, cases = _cases(tmp_path, "*3:D", driver="*3:Q", cell="DFF")
    for case in cases.values():
        assert list(case["endpoint_gaps"]) == ["aggr"]
        assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "pending")


def _cell(function, inputs="AB", state=None, **output):
    return {"state": state or {}, "pins": {**{p: {"direction": "input"} for p in inputs},
                                           "Y": {"direction": "output", "function": function, **output}}}


@pytest.mark.parametrize("cell, target, ties, path", [
    (_cell("(A|B)"), 1, {}, True),               # B = 1 holds
    (_cell("(A|B)"), 0, {}, False),              # needs A = 0
    (_cell("(A|B)"), 1, {"B": 0}, False),        # the tie leaves only A = 1
    (_cell("(A^B)"), 1, {}, False),              # every input always matters
    (_cell("(A^B)"), 1, {"A": 0, "B": 0}, True),  # the ties leave no holding state
    (None, 1, {}, True),
    (_cell(None), 1, {}, True),
    (_cell("(A|Z)"), 0, {}, True),               # a name that is no pin
    (_cell("(A|B)", three_state="B"), 0, {}, True),
    (_cell("IQ", state={"IQ": {"kind": "ff"}}), 0, {}, True),
    (_cell("(A|B)", state={"_unsupported": "statetable"}), 0, {}, True),
    (_cell("(" + "|".join("ABCDEFGHI") + ")", "ABCDEFGHI"), 0, {}, True),  # nine free inputs
    (_cell("(B|C)", "BC"), 0, {}, True),         # the pin is not in the library cell
])
def test_only_a_known_combinational_cell_can_rule_the_path_out(cell, target, ties, path):
    assert glitch._input_can_switch(cell, "Y", target, "A", ties) is path


def test_a_net_without_neighbours_and_a_port_driver_have_no_such_input():
    inputs = {"u": {"n": [{"pin": "B", "node": "u:B"}]}}
    case = {"net": "n", "state": "low", "driver_inst": "u", "aggressors": []}
    assert glitch._driver_input_gaps(case, inputs, None, None) == {}
    assert glitch._driver_input_gaps({**case, "driver_inst": None, "aggressors": [{"net": "x"}]}, inputs, None, None) == {}


# The same for a neighbour on another input of a cell that receives the victim net (u_ff, whose CLK is on the victim).
def test_a_neighbour_on_another_input_of_the_receiver_never_passes_on_the_ceiling(tmp_path):
    spef, libs, cases = _cases(tmp_path, "*6:D", load_cell="DFF")
    assert set(cases) == {"low", "high"}
    for case in cases.values():
        assert list(case["endpoint_gaps"]) == ["aggr"] and case["endpoint_gaps"]["aggr"]["terminals"] == ["u_ff:D"]
        assert case["bound_v"] < 0.01 * min(r["margin_v"] for r in case["receivers"])
        assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "pending")
        assert glitch.deck_gap(case, spef, libs, PATH_PORTS) is None
        receiver = [r.split() for r in _deck(case, spef, libs).lower().splitlines()
                    if r.startswith("xload") and r.endswith(" dff")]
        assert len(receiver) == 1 and {receiver[0][1], receiver[0][3]} == {"n_u_ff_d", "n_u_ff_clk"}  # one instance


def test_a_neighbour_on_another_instance_of_the_receiver_cell_keeps_ceiling_and_deck(tmp_path):
    spef, libs, cases = _cases(tmp_path, "*7:D", load_cell="DFF")
    assert set(cases) == {"low", "high"}
    for case in cases.values():
        _stays_on_the_ceiling(case, spef, libs)


def test_only_a_switching_neighbour_on_a_receiver_counts():
    pins = {"u": {"n": [{"pin": "A", "node": "u:A"}], "x": [{"pin": "B", "node": "u:B"}, {"pin": "C", "node": "u:C"}],
                  "quiet": [{"pin": "D", "node": "u:D"}]}, "w": {"x": [{"pin": "A", "node": "w:A"}]}}
    case = {"net": "n", "sinks": [{"inst": "u"}, {"inst": None}], "aggressors": [{"net": "x"}, {"net": "far"}]}
    gaps = glitch._receiver_input_gaps(case, pins)
    assert {net: gap["terminals"] for net, gap in gaps.items()} == {"x": ["u:B", "u:C"]}
    assert glitch._receiver_input_gaps({**case, "aggressors": []}, pins) == {}


# The same for a neighbour driven by a cell that receives the victim net (u_agg, an inverter).
def _feedback_cases(tmp_path, pin):
    text = SPEF.replace("*1:1 *2:1 0.004", "*1:1 *2:1 0.000004").replace("*2:1 *1:1 0.004", "*2:1 *1:1 0.000004")
    text = text.replace("*I *6:CLK I *D DFF", f"*I *6:CLK I *D DFF\n*I {pin} I *D INV")
    text = text.replace("3 *1:1 *6:CLK 400", f"3 *1:1 *6:CLK 400\n4 *1:1 {pin} 1")
    path = tmp_path / "feedback.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100.0))
    return spef, libs, {c["state"]: c for c in cases if c["net"] == "victim"}


def test_a_neighbour_driven_by_the_receiver_never_passes_on_the_ceiling(tmp_path):
    spef, libs, cases = _feedback_cases(tmp_path, "*5:A")
    assert set(cases) == {"low", "high"}
    for case in cases.values():
        assert list(case["endpoint_gaps"]) == ["aggr"] and case["endpoint_gaps"]["aggr"]["terminals"] == ["u_agg:A"]
        assert case["bound_v"] < 0.01 * min(r["margin_v"] for r in case["receivers"])
        assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "pending")
        assert glitch.deck_gap(case, spef, libs, PATH_PORTS) is None
        assert any(r.startswith("Xload") and "n_u_agg_A" in r.split() for r in _deck(case, spef, libs).splitlines())


def test_a_neighbour_driven_by_another_instance_keeps_ceiling_and_deck(tmp_path):
    spef, libs, cases = _feedback_cases(tmp_path, "*7:A")
    assert set(cases) == {"low", "high"}
    for case in cases.values():
        _stays_on_the_ceiling(case, spef, libs, plan=["vdrv_A"])


def test_only_a_neighbour_with_a_known_driver_on_a_receiver_counts():
    nets = {"x": {"driver": {"inst": "u"}}, "far": {"driver": {"inst": "w"}}, "port": {"driver": {"inst": None}}, "none": {}}
    case = {"sinks": [{"inst": "u", "node": "u:B"}, {"inst": "u", "node": "u:A"}, {"inst": None, "node": "p"}],
            "aggressors": [{"net": n} for n in ("x", "far", "port", "none", "absent")]}
    gaps = glitch._receiver_output_gaps(case, nets)
    assert {net: gap["terminals"] for net, gap in gaps.items()} == {"x": ["u:A", "u:B"]}
