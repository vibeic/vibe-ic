"""Supply sequencing states: unprotected domain crossings counted from the declared connectivity."""
import json
import tempfile
from pathlib import Path

import pytest

import flow_engine as engine
import flow_native_adapters as adapters
import power_sequencing_states as seq

SILENT = {"library": "padlib", "off_power_tolerant": [], "source": {"statement": "no off-power tolerance stated"}}


# A pad whose netlist connects both its core (vdd) and IO (iovdd) supplies.
BOTH_RAILS = ".subckt PADA pad padres vdd vss iovdd iovss\nXL pad vdd iovdd vss LEVEL\nXD pad iovdd iovss DIODE\n.ends\n"
VIEWS = Path(tempfile.mkdtemp(prefix="pseq-views-"))
(VIEWS / "pads.spice").write_text(BOTH_RAILS)


def adc_like():
    """A core block drives an output pad and reads an input pad; an LDO on iovdd feeds vldo."""
    l9 = {"instances": [
            {"name": "mod1", "master": "blk", "connections": {"vdd": "core", "vss": "vss", "vin": "in1", "bit_out": "out1"},
             "ports": [{"name": "vdd", "direction": "inout"}, {"name": "vin", "direction": "input"},
                       {"name": "bit_out", "direction": "output"}]},
            {"name": "reg", "master": "ldo", "connections": {"vin": "iovdd", "vss": "vss", "vout": "vldo"},
             "ports": [{"name": "vin", "direction": "inout"}, {"name": "vout", "direction": "output"}]}],
          "pad_instances": [
            {"name": "pad_out1", "master": "PADA",
             "connections": {"vdd": "core", "vss": "vss", "iovdd": "iovdd", "iovss": "vss", "pad": "out1", "padres": "out1"}},
            {"name": "pad_in1", "master": "PADA",
             "connections": {"vdd": "core", "vss": "vss", "iovdd": "iovdd", "iovss": "vss", "pad": "in1", "padres": "in1"}}],
          "macros": {"PADA": {"spice": str(VIEWS / "pads.spice")}}}
    l21 = {"power_domains": [{"name": "c", "power_net": "core", "ground_net": "vss"},
                             {"name": "i", "power_net": "iovdd", "ground_net": "vss"},
                             {"name": "l", "power_net": "vldo", "ground_net": "vss"}]}
    return l9, l21


def test_both_ramp_states_of_the_adc_shape_have_unprotected_crossings():
    report = seq.analyse(*adc_like(), [SILENT])
    assert report["status"] == "MEASURED"
    assert report["external"] == ["core", "iovdd"] and report["derived"] == {"vldo": ["iovdd"]}
    assert report["illegal_power_states"] == 2
    core_only, io_only = report["states"]
    assert core_only["on"] == ["core"]
    into = {row["into"] for row in core_only["unprotected_crossings"]}
    assert {"pad_out1.pad", "pad_in1.pad"} <= into  # core output into a pad on the off iovdd; board input too
    assert io_only["on"] == ["iovdd", "vldo"]
    assert "mod1.vin" in {row["into"] for row in io_only["unprotected_crossings"]}


def test_a_tied_output_alias_is_driven_by_its_target_not_by_the_board():
    l9, l21 = adc_like()
    l9["ties"] = {"dout": "out1"}
    l9["pad_instances"].append({"name": "pad_dout", "master": "PADA", "connections": {
        "vdd": "core", "vss": "vss", "iovdd": "iovdd", "iovss": "vss", "pad": "dout", "padres": "dout"}})
    io_only = seq.analyse(l9, l21, [SILENT])["states"][1]
    assert not [row for row in io_only["unprotected_crossings"] if row["net"] == "out1"]
    core_only = seq.analyse(l9, l21, [SILENT])["states"][0]
    out = [row for row in core_only["unprotected_crossings"] if row["net"] == "out1"]
    assert {row["into"] for row in out} == {"pad_out1.pad", "pad_dout.pad"}
    assert all(row["driven_by"] == ["mod1.bit_out"] for row in out)


def test_signal_crossing_between_single_supply_cells_is_analysed():
    l9 = {"instances": [
        {"name": "a", "master": "x", "connections": {"vdd": "s1", "y": "n"},
         "ports": [{"name": "vdd", "direction": "inout"}, {"name": "y", "direction": "output"}]},
        {"name": "b", "master": "z", "connections": {"vdd": "s2", "a": "n"},
         "ports": [{"name": "vdd", "direction": "inout"}, {"name": "a", "direction": "input"}]}]}
    report = seq.analyse(l9, {"power_domains": [{"name": "1", "power_net": "s1"}, {"name": "2", "power_net": "s2"}]}, [])
    assert report["illegal_power_states"] == 2
    kinds = [{row["kind"] for row in state["unprotected_crossings"]} for state in report["states"]]
    assert kinds == [{"back_power"}, {"floating_input"}]


def test_a_library_statement_of_off_power_tolerance_clears_the_pad():
    l9, l21 = adc_like()
    tolerant = {**SILENT, "off_power_tolerant": [{"cells": ["PADA"], "citation": {"doc": "x.pdf", "lines": "3"}}]}
    report = seq.analyse(l9, l21, [tolerant])
    core_only = report["states"][0]
    assert all(not row["into"].startswith("pad_") for row in core_only["unprotected_crossings"])
    assert any(row["cleared_by"]["kind"] == "library statement" for row in core_only["cleared_crossings"])


def test_a_declared_isolation_strategy_alone_clears_nothing():
    l9, l21 = adc_like()
    l21["isolation_cells"] = [{"name": "iso", "elements": ["mod1", "pad_out1", "pad_in1"]}]
    report = seq.analyse(l9, l21, [SILENT])
    assert report["illegal_power_states"] == 2
    assert not any(state["cleared_crossings"] for state in report["states"])


DOMAINS = {"power_domains": [{"name": "1", "power_net": "s1", "ground_net": "vss"},
                             {"name": "2", "power_net": "s2", "ground_net": "vss"}]}


def _blk(name, supply, ports, connections):
    return {"name": name, "master": "blk", "connections": {"vdd": supply, "vss": "vss", **connections},
            "ports": [{"name": "vdd", "direction": "inout"}, *ports] if ports is not None else None}


def test_undeclared_port_directions_leave_the_count_not_measured():
    l9 = {"instances": [_blk("p", "s1", None, {"y": "n"}), _blk("q", "s2", None, {"a": "n"})]}
    report = seq.analyse(l9, DOMAINS, [])
    assert report["status"] == "NOT_MEASURED"
    assert "p.y" in report["reason"] and "q.a" in report["reason"]


def test_a_cell_on_an_undeclared_supply_leaves_the_count_not_measured():
    l9 = {"instances": [_blk("p", "s1", [], {}), _blk("q", "s2", [], {}),
                        _blk("b", "avdd", [{"name": "a", "direction": "input"}], {"a": "in0"})],
          "pad_instances": [{"name": "pad_in0", "master": "PADX", "connections": {"pad": "in0"}}]}
    l21 = {**DOMAINS, "hard_macro_supplies": [{"master": "blk", "pin": "vdd", "rail": "avdd"}]}
    report = seq.analyse(l9, l21, [])
    assert report["status"] == "NOT_MEASURED"
    assert "b.vdd" in report["reason"] and "pad_in0" in report["reason"]


def test_declaring_the_receiver_itself_as_isolation_does_not_clear_it():
    l9 = {"instances": [_blk("p", "s1", [{"name": "y", "direction": "output"}], {"y": "n"}),
                        _blk("q", "s2", [{"name": "a", "direction": "input"}], {"a": "n"})]}
    l21 = {**DOMAINS, "isolation_cells": [{"name": "iso", "elements": ["q"]}]}
    report = seq.analyse(l9, l21, [])
    assert report["status"] == "MEASURED" and report["illegal_power_states"] == 2


def test_a_declared_order_removes_the_states_it_excludes():
    l9, l21 = adc_like()
    l21["power_sequence"] = {"power_up_order": ["iovdd", "core"], "power_down_order": ["core", "iovdd"]}
    report = seq.analyse(l9, l21, [SILENT])
    assert report["states_analysed"] == 1
    assert report["states"][0]["on"] == ["iovdd", "vldo"]
    # the board still drives in1 into the core-off modulator in that state
    assert report["illegal_power_states"] == 1
    l21["power_sequence"]["chip_inputs_driven"] = "undriven_while_any_supply_off"
    report = seq.analyse(l9, l21, [SILENT])
    # iovdd first, inputs only after power-up: nothing drives into the core-off cells in that state
    assert report["illegal_power_states"] == 0
    assert report["states"][0]["unprotected_crossings"] == []


def test_no_intermediate_state_is_never_measured():
    l9 = {"instances": [{"name": "m", "master": "x", "connections": {"vdd": "core"}}]}
    report = seq.analyse(l9, {"power_domains": [{"name": "c", "power_net": "core"}]}, [SILENT])
    assert report["status"] == "NOT_MEASURED"
    l9, l21 = adc_like()
    l9["instances"][1]["connections"]["vin"] = "core"
    l9["pad_instances"] = []
    l21["power_domains"] = [l21["power_domains"][0], l21["power_domains"][2]]  # core and the vldo it feeds
    report = seq.analyse(l9, l21, [SILENT])
    assert report["status"] == "NOT_MEASURED" and "no intermediate supply state" in report["reason"]


def test_shipped_ihp_io_table_states_no_tolerance_and_cites_its_documents():
    table = next(row for row in seq.libraries() if row["library"] == "sg13g2_io")
    assert table["off_power_tolerant"] == []
    assert table["source"]["commit"] and table["source"]["documents"]


def _row_result(tmp_path, l9, l21):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "core_top", **l9}))
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"fields": l21}))
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "power_intent_and_domain_rules")
    directory = tmp_path / "step"
    directory.mkdir()
    native = engine.ToolResult(**adapters.execute(tmp_path, directory, row["tool"], {}))
    return native, engine.evaluate(native, engine.measure(row["checks"], native.metrics, {}, {"has_power_intent": True}))


def test_row_refuses_supply_states_without_connected_instances(tmp_path):
    native, status = _row_result(tmp_path, {}, DOMAINS)
    assert status == "NOT_MEASURED", native
    assert "illegal_power_states" not in native.metrics
    assert "no connected instances or pads" in native.detail


@pytest.mark.parametrize("port, expected, count", [
    pytest.param({}, "NOT_MEASURED", None, id="missing"),
    pytest.param({"direction": None}, "NOT_MEASURED", None, id="null"),
    pytest.param({"direction": ""}, "NOT_MEASURED", None, id="empty"),
    pytest.param({"direction": "outp"}, "NOT_MEASURED", None, id="truncated"),
    pytest.param({"direction": "output"}, "FAIL", 1, id="drives-off-domain"),
])
def test_row_requires_a_direction_for_a_named_signal_pin(tmp_path, port, expected, count):
    l9 = {"instances": [_blk("p", "s1", [{"name": "y", **port}], {"y": "n"}),
                        _blk("q", "s2", [{"name": "a", "direction": "input"}], {"a": "n"})]}
    l21 = {**DOMAINS, "power_sequence": {"power_up_order": ["s1", "s2"], "power_down_order": ["s2", "s1"]}}
    native, status = _row_result(tmp_path, l9, l21)
    assert status == expected, native
    assert native.metrics.get("illegal_power_states") == count
    if count is None:
        assert "p.y" in native.detail


@pytest.mark.parametrize("net, expected, count", [
    ("", "NOT_MEASURED", None), ("   ", "NOT_MEASURED", None),
    ("n", "FAIL", 1),
])
def test_row_requires_a_net_name_for_a_connected_output(tmp_path, net, expected, count):
    l9 = {"instances": [_blk("p", "s1", [{"name": "y", "direction": "output"}], {"y": net}),
                        _blk("q", "s2", [{"name": "a", "direction": "input"}], {"a": "n"})]}
    l21 = {**DOMAINS, "power_sequence": {"power_up_order": ["s1", "s2"], "power_down_order": ["s2", "s1"]}}
    native, status = _row_result(tmp_path, l9, l21)
    assert status == expected, native
    assert native.metrics.get("illegal_power_states") == count
    if count is None:
        assert "p.y" in native.detail


@pytest.mark.parametrize("receiver, rail, expected, count", [
    ("p", "s2", "NOT_MEASURED", None),
    ("q", "s2", "FAIL", 1),
    ("q", "s1", "PASS", 0),
])
def test_row_cannot_merge_supply_pins_of_same_named_cells(tmp_path, receiver, rail, expected, count):
    l9 = {"instances": [_blk("p", "s1", [{"name": "y", "direction": "output"}], {"y": "n"}),
                        _blk(receiver, rail, [{"name": "a", "direction": "input"}], {"a": "n"})]}
    l21 = {**DOMAINS, "power_sequence": {"power_up_order": ["s1", "s2"], "power_down_order": ["s2", "s1"]}}
    native, status = _row_result(tmp_path, l9, l21)
    assert status == expected, native
    assert native.metrics.get("illegal_power_states") == count


def test_row_fails_on_unprotected_crossings(tmp_path):
    native, status = _row_result(tmp_path, *adc_like())
    assert native.metrics["illegal_power_states"] == 2
    assert status == "FAIL"


def test_row_passes_only_when_no_reachable_state_has_a_crossing(tmp_path):
    l9, l21 = adc_like()
    l21["power_sequence"] = {"power_up_order": ["iovdd", "core"], "power_down_order": ["core", "iovdd"],
                             "chip_inputs_driven": "undriven_while_any_supply_off"}
    native, status = _row_result(tmp_path, l9, l21)
    assert native.metrics["illegal_power_states"] == 0
    assert status == "PASS"


@pytest.mark.parametrize("down, expected, count", [
    (None, "FAIL", 1),
    (["core", "iovdd"], "PASS", 0),
    (["iovdd", "core"], "FAIL", 1),
])
def test_power_up_order_alone_does_not_restrict_shutdown(tmp_path, down, expected, count):
    l9, l21 = adc_like()
    l9["instances"][0]["connections"].pop("vin")
    l9["pad_instances"] = l9["pad_instances"][:1]
    sequence = l21["power_sequence"] = {"power_up_order": ["iovdd", "core"]}
    if down is not None:
        sequence["power_down_order"] = down
    native, status = _row_result(tmp_path, l9, l21)
    assert status == expected, native
    assert native.metrics["illegal_power_states"] == count
    report = next(Path(p) for p in native.reports if Path(p).name == "power_sequencing_states.json")
    states = json.loads(report.read_text())["states"]
    assert len(states) == 1 + count
    if count:
        off = next(state for state in states if state["on"] == ["core"])
        assert off["unprotected_crossings"][0]["driven_by"] == ["mod1.bit_out"]


PAD_NETLIST = """.subckt PADA pad padres vdd vss iovdd iovss
XI0 iovdd iovss pad CLAMP
XI2 pad iovdd iovss DIODE
XR0 vss sub! ptap1 R=22.579
.ends
"""


def test_a_pad_supply_pin_its_netlist_never_connects_is_not_a_supply(tmp_path):
    (tmp_path / "pads.spice").write_text(PAD_NETLIST)
    l9, l21 = adc_like()
    l9["macros"] = {"PADA": {"spice": "pads.spice"}}
    report = seq.analyse(l9, l21, [SILENT], project=tmp_path)
    assert report["supply_pins_not_connected_in_netlist"] == {"PADA": ["vdd"]}
    io_only = report["states"][1]
    # pads now depend on iovdd only: no crossing INTO a pad when only core is off
    assert not [row for row in io_only["unprotected_crossings"] if row["into"].startswith("pad_")]
    # the core-off block is still back-powered by the board
    assert "mod1.vin" in {row["into"] for row in io_only["unprotected_crossings"]}


@pytest.mark.parametrize("tail, expected, count", [
    ("", "NOT_MEASURED", None),
    (".ends\n", "PASS", 0),
    ("RI pad iovdd 1k\n.ends PADA\n", "FAIL", 1),
])
def test_row_requires_complete_pad_subcircuit(tmp_path, tail, expected, count):
    l9, l21 = adc_like()
    l9["instances"][0]["connections"].pop("vin")
    l9["pad_instances"] = l9["pad_instances"][:1]
    l9["macros"]["PADA"]["spice"] = "pads.spice"
    l21["power_sequence"] = {"power_up_order": ["core", "iovdd"],
                             "power_down_order": ["iovdd", "core"]}
    (tmp_path / "pads.spice").write_text(
        ".subckt PADA pad padres vdd vss iovdd iovss\nRC pad vdd 1k\n" + tail)
    native, status = _row_result(tmp_path, l9, l21)
    assert status == expected, native
    assert native.metrics.get("illegal_power_states") == count


@pytest.mark.parametrize("card, expected, count, disconnected", [
    ("D1 PAD VSS clip", "NOT_MEASURED", None, None),
    ("D1 PAD VSS VDD", "NOT_MEASURED", None, None),
    ("D1 PAD VSS IOVDD", "NOT_MEASURED", None, None),
    ("D1 PAD VSS\n+ VDD area=2", "NOT_MEASURED", None, None),
    ("d1 vdd! PAD IOVDD", "PASS", 0, "IOVDD"),
    ("D1 PAD IOVDD VDD", "FAIL", 1, "VDD"),
    ("D1 PAD $ clamp\n+ IOVDD clip", "FAIL", 1, "VDD"),
    ("D1 ( PAD IOVDD ) clip", "FAIL", 1, "VDD"),
    ("D1 PAD VDD", "NOT_MEASURED", None, None),
    ("D1 PAD VDD\n+ area = 2", "NOT_MEASURED", None, None),
    ("R1 PAD VDD 1k\nD1 PAD, $ clamp\n+ IOVDD clip", "FAIL", 1, None),
    ("R1 PAD VDD 1k\nD1 PAD,$ clamp\n+ IOVDD clip", "FAIL", 1, None),
    ("D1 PAD VDD,$ missing model", "NOT_MEASURED", None, None),
    ("D1 PAD IOVDD\n* clamp\n+ clip", "FAIL", 1, "VDD"),
    ("D1 \\\\\n PAD IOVDD clip", "FAIL", 1, "VDD"),
    ("D1 PAD,$ clamp\n+ VDD clip", "PASS", 0, "IOVDD"),
    ("D1 PAD VSS\n$ VDD\n\n+ IOVDD", "NOT_MEASURED", None, None),
    ("D1 PAD,$ VDD\n+ IOVDD,$ VDD\n+ clip", "FAIL", 1, "VDD"),
    ("D1 PAD VDD \\\\", "NOT_MEASURED", None, None),
    ("D1 PAD VDD \\", "NOT_MEASURED", None, None),
    ("D1 PAD,IOVDD clip", "FAIL", 1, "VDD"),
    ("D1 PAD VDD,clip", "NOT_MEASURED", None, None),
    ("D1 PAD VDD\n+ * missing", "NOT_MEASURED", None, None),
    ("D1 PAD$local IOVDD clip", "FAIL", 1, "VDD"),
    ("D1 (PAD VDD) clip", "NOT_MEASURED", None, None),
    ("D1 ( PAD VDD) clip", "NOT_MEASURED", None, None),
])
def test_pad_diode_supply_comes_from_its_terminals(tmp_path, card, expected, count, disconnected):
    l9 = {"pad_instances": [{"name": "p", "master": "PADX", "terminal": "PAD",
                             "connections": {"PAD": "in1", "VDD": "CORE", "IOVDD": "IO", "VSS": "VSS"}}],
          "macros": {"PADX": {"spice": "pad.spi"}}}
    l21 = {"power_domains": [{"name": n, "power_net": n, "ground_net": "VSS"} for n in ("CORE", "IO")],
           "power_sequence": {"power_up_order": ["CORE", "IO"], "power_down_order": ["IO", "CORE"]}}
    (tmp_path / "pad.spi").write_text(
        ".subckt PADX PAD VDD IOVDD VSS\n.model clip D\n.model VDD D\n.model IOVDD D\n"
        + card + "\n.ends PADX\n")
    native, status = _row_result(tmp_path, l9, l21)
    assert status == expected, native
    assert native.metrics.get("illegal_power_states") == count
    if count is not None:
        report = next(Path(p) for p in native.reports if Path(p).name == "power_sequencing_states.json")
        states = json.loads(report.read_text())
        assert states["states_analysed"] == 1
        assert states["supply_pins_not_connected_in_netlist"] == ({"PADX": [disconnected]} if disconnected else {})


def test_a_declared_netlist_that_cannot_be_read_is_not_measured(tmp_path):
    l9, l21 = adc_like()
    l9["macros"] = {"PADA": {"spice": "missing.spice"}}
    report = seq.analyse(l9, l21, [SILENT], project=tmp_path)
    assert report["status"] == "NOT_MEASURED" and "pad_out1" in report["reason"]
    (tmp_path / "other.spice").write_text(".subckt PADA pad vdd\nR1 pad vdd 1\n.ends\n")
    l9["macros"] = {"PADA": {"spice": "other.spice"}}
    assert seq.analyse(l9, l21, [SILENT], project=tmp_path)["status"] == "NOT_MEASURED"  # pins not declared


def test_inputs_held_low_neither_float_nor_back_power(tmp_path):
    (tmp_path / "pads.spice").write_text(PAD_NETLIST)
    l9, l21 = adc_like()
    l9["macros"] = {"PADA": {"spice": "pads.spice"}}
    l9["instances"][0]["connections"]["vdd"] = "vldo"  # the block on the regulated supply
    l21["power_sequence"] = {"power_up_order": ["iovdd", "core"], "power_down_order": ["core", "iovdd"],
                             "chip_inputs_driven": "held_low_while_any_supply_off"}
    report = seq.analyse(l9, l21, [SILENT], project=tmp_path)
    assert report["states_analysed"] == 1 and report["states"][0]["on"] == ["iovdd", "vldo"]
    assert report["illegal_power_states"] == 0
    l21["power_sequence"]["chip_inputs_driven"] = "undriven_while_any_supply_off"
    floating = seq.analyse(l9, l21, [SILENT], project=tmp_path)["states"][0]["unprotected_crossings"]
    assert {row["kind"] for row in floating} == {"floating_input"}  # undriven is not held low


def test_a_black_box_pad_view_does_not_drop_every_supply(tmp_path):
    (tmp_path / "pads.spice").write_text(".subckt PADA pad padres vdd vss iovdd iovss\n.ends\n")
    l9, l21 = adc_like()
    l9["macros"] = {"PADA": {"spice": "pads.spice"}}
    report = seq.analyse(l9, l21, [SILENT], project=tmp_path)
    assert report["status"] == "NOT_MEASURED" and "black-box" in report["reason"]


def test_a_pad_view_that_connects_none_of_its_supplies_is_not_measured(tmp_path):
    (tmp_path / "pads.spice").write_text(".subckt PADA pad padres vdd vss iovdd iovss\nR1 pad padres 10\n.ends\n")
    l9, l21 = adc_like()
    l9["macros"] = {"PADA": {"spice": "pads.spice"}}
    report = seq.analyse(l9, l21, [SILENT], project=tmp_path)
    assert report["status"] == "NOT_MEASURED" and "connects none" in report["reason"]


def test_a_global_supply_name_in_the_pad_netlist_counts_as_connected(tmp_path):
    (tmp_path / "pads.spice").write_text(".subckt PADA pad padres vdd vss iovdd iovss\nD1 pad iovdd! DIO\n.ends\n")
    l9, l21 = adc_like()
    l9["macros"] = {"PADA": {"spice": "pads.spice"}}
    report = seq.analyse(l9, l21, [SILENT], project=tmp_path)
    assert report["supply_pins_not_connected_in_netlist"] == {"PADA": ["vdd"]}


def test_review_r2_case_of_a_supply_name_in_the_body_does_not_drop_it(tmp_path):
    """SPICE node names are case-insensitive: a body that writes IOVDD ties the port iovdd."""
    (tmp_path / "pads.spice").write_text(
        ".subckt PADA pad padres vdd vss iovdd iovss\nD1 pad IOVDD DIO\nD2 vdd pad DIO\n.ends\n")
    l9, l21 = adc_like()
    l9["macros"] = {"PADA": {"spice": "pads.spice"}}
    report = seq.analyse(l9, l21, [SILENT], project=tmp_path)
    assert report["status"] == "NOT_MEASURED" or not report["supply_pins_not_connected_in_netlist"], report
