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
