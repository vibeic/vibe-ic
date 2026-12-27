"""A design may declare one input port whose pad receiver (IN_H) enables the output pads.

Convention flow/rtl_conventions.json#pad_ring_reset_receiver_enable. Declared nothing, the ring is the
supply-tied enable ring and every generated record and wrapper is what it was before the option existed.
"""
import copy
import json
import re

import pytest

import _tapeout_declaration as declaration
import flow_chip_inputs as chip
import io_pad_chip_top_gen as electrical
import pad_ring_power_up as power_up

MASTER = "sky130_ef_io__gpiov2_pad"
RAILS = {"VCCD": "VPWR", "VCCHIB": "VPWR", "VDDA": "VDDIO", "VDDIO": "VDDIO", "VDDIO_Q": "VDDIO_Q",
         "VSSA": "VSSIO", "VSSD": "VGND", "VSSIO": "VSSIO", "VSSIO_Q": "VSSIO_Q", "VSWITCH": "VDDIO"}


def _receiver_net():
    return power_up.reset_enable_convention()["applies_to"]["net"]


def _pad(port, direction):
    receiver = direction == "input"
    ties = {"ENABLE_H": 1, "HLD_H_N": 1, "ENABLE_VDDIO": 1, "ENABLE_INP_H": 0,
            "INP_DIS": int(not receiver), "DM[2]": int(not receiver), "DM[1]": int(not receiver),
            "DM[0]": int(receiver)}
    return {"port": port, "master": MASTER, "direction": direction, "terminal": "PAD",
            "core_pin": "IN" if direction == "input" else "OUT", "power_connections": dict(RAILS),
            "ties": dict(ties), "tie_reasons": {pin: "profile" for pin in ties},
            "local_tie_sources": {"ENABLE_H": "TIE_HI_ESD", "HLD_H_N": "TIE_HI_ESD", "ENABLE_INP_H": "TIE_LO_ESD"}}


def _ring():
    return {"u_pad_signal_0": _pad("tick", "input"), "u_pad_signal_1": _pad("run_n", "input"),
            "u_pad_signal_2": _pad("dout", "output"), "u_pad_signal_3": _pad("flag", "output")}


def _library():
    pins = {"PAD": {"direction": "inout"}, "IN": {"direction": "output", "function": "(PAD&!INP_DIS)"},
            "IN_H": {"direction": "output", "function": "(PAD&!INP_DIS)"}, "OUT": {"direction": "input"}}
    return {"cells": {MASTER: pins}, "verilog": [], "pg_pins": {MASTER: set(RAILS)}}


def _answers(tmp_path, extra):
    path = tmp_path / "input" / "step_0_5ic_answers.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": declaration.SCHEMA, "answers": {}, **extra}))
    return tmp_path


def test_the_declaration_is_an_additive_contract_field():
    key = "pad_enable_reset_port"
    assert key in declaration.EXTRA_KEYS and declaration.question(key) is None
    blank = declaration.blank_declaration()
    assert key not in blank and key not in blank["answers"]
    assert declaration.validate(blank) == []
    merged, ignored = declaration.merge_answers(copy.deepcopy(blank), {key: "run_n"})
    assert ignored == [] and merged[key] == "run_n" and declaration.answer(merged, key) == "run_n"
    assert declaration.answer(blank, key) == declaration.NOT_DETERMINED


@pytest.mark.parametrize("extra", [None, {}, {"pad_enable_reset_port": declaration.NOT_DETERMINED},
                                   {"pad_enable_reset_port": "  "}])
def test_nothing_declared_means_no_port(tmp_path, extra):
    if extra is not None:
        _answers(tmp_path, extra)
    assert chip._declared_enable_reset_port(tmp_path) is None


def test_a_declared_port_is_read_from_the_structured_answer(tmp_path):
    _answers(tmp_path, {"pad_enable_reset_port": " run_n "})
    assert chip._declared_enable_reset_port(tmp_path) == "run_n"


@pytest.mark.parametrize("value", [3, ["run_n"], {"port": "run_n"}])
def test_a_declared_value_that_is_not_a_port_name_is_refused(tmp_path, value):
    _answers(tmp_path, {"pad_enable_reset_port": value})
    with pytest.raises(ValueError, match="must name an input port"):
        chip._declared_enable_reset_port(tmp_path)


def test_declared_output_pads_take_their_enable_from_the_receiver_and_nothing_else_changes():
    before, chosen = _ring(), _ring()
    chip._bind_reset_receiver_enable(chosen, _library(), "run_n")
    for name in ("u_pad_signal_0", "u_pad_signal_1"):
        assert chosen[name].get("enable_net") is None
        assert {k: v for k, v in chosen[name].items() if k != "receiver_output"} == before[name]
    assert chosen["u_pad_signal_1"]["receiver_output"] == {"IN_H": _receiver_net()}
    assert "receiver_output" not in chosen["u_pad_signal_0"]
    for name in ("u_pad_signal_2", "u_pad_signal_3"):
        pad, old = chosen[name], before[name]
        assert pad["enable_net"] == {"ENABLE_H": _receiver_net()}
        assert "ENABLE_H" not in pad["ties"] and "ENABLE_H" not in pad["local_tie_sources"]
        assert "ENABLE_H" not in pad["tie_reasons"]
        assert pad["ties"] == {k: v for k, v in old["ties"].items() if k != "ENABLE_H"}
        assert pad["local_tie_sources"]["HLD_H_N"] == "TIE_HI_ESD" and pad["ties"]["ENABLE_VDDIO"] == 1
        assert pad["enable_source"]["convention"] == power_up.RESET_ENABLE_CONVENTION


@pytest.mark.parametrize("port, message", [("nothing", "names 0 pads"), ("dout", "output port; it must be an input")])
def test_a_declared_port_that_cannot_be_a_reset_receiver_is_refused(port, message):
    chosen = _ring()
    with pytest.raises(ValueError, match=message):
        chip._bind_reset_receiver_enable(chosen, _library(), port)


def _refused(mutate, port="run_n", clocks=(), match=""):
    chosen = _ring()
    mutate(chosen)
    with pytest.raises(ValueError, match=f"pad_enable_reset_port '{re.escape(port)}'.*{match}"):
        chip._bind_reset_receiver_enable(chosen, _library(), port, clocks)
    assert all("enable_net" not in pad and "receiver_output" not in pad for pad in chosen.values())


def test_an_inout_port_is_refused_as_the_reset_port():
    _refused(lambda c: c["u_pad_signal_1"].update(direction="inout"), match="inout port; it must be an input")


def test_a_bus_bit_is_refused_as_the_reset_port():
    _refused(lambda c: c["u_pad_signal_1"].update(port="address[7]"), port="address[7]", match="bit of a bus")


def test_a_bus_name_is_refused_and_says_it_is_a_bus():
    _refused(lambda c: c["u_pad_signal_1"].update(port="address[7]"), port="address", match=r"names 0 pads.*is a bus")


def test_the_clock_ports_are_the_constraints_clocks_the_core_clock_and_the_declared_tck(tmp_path):
    docs = tmp_path / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_domains": [
        {"domain_kind": "primary", "name": "core", "source_pin": "tick", "period_ns": 10}]}))
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {"jtag_tap": {
        "pins": {"TCK": "jtag_clk"}, "tck_max_hz": 1e7}}}))
    assert chip._declared_clock_ports(tmp_path, {"PDK": "sky130A", "CLOCK_PORT": ["core_clk"]}) \
        == {"tick", "core_clk", "jtag_clk"}
    assert chip._declared_clock_ports(tmp_path, {"PDK": "sky130A", "CLOCK_PORT": "core_clk"}) \
        == {"tick", "core_clk", "jtag_clk"}
    assert "run_n" not in chip._declared_clock_ports(tmp_path, {"PDK": "sky130A"})


def test_a_clock_port_is_refused_as_the_reset_port():
    _refused(lambda c: None, port="tick", clocks={"tick"}, match="clock port of the chip's constraints")
    chip._bind_reset_receiver_enable(_ring(), _library(), "run_n", {"tick"})


@pytest.mark.parametrize("controls, match", [
    ({"INP_DIS": 1}, "INP_DIS is 1 .* only with INP_DIS=0"),
    ({"DM[0]": 0}, "DM is 000; DM=000 disables the input buffer"),
    ({"DM[2]": None, "DM[1]": None, "DM[0]": None}, "DM is not tied"),
    ({"ENABLE_H": 0}, "ENABLE_H is 0 .* only with ENABLE_H=1"),
    ({"ENABLE_H": None}, "ENABLE_H is not tied"),
    ({"HLD_H_N": 0}, "HLD_H_N is 0 .* only with HLD_H_N=1"),
    ({"INP_DIS": None}, "INP_DIS is not tied")])
def test_a_reset_pad_whose_receiver_does_not_follow_the_pad_is_refused(controls, match):
    def mutate(chosen):
        ties = chosen["u_pad_signal_1"]["ties"]
        for pin, level in controls.items():
            ties.pop(pin) if level is None else ties.__setitem__(pin, level)
    _refused(mutate, match=match)


def test_a_receiver_whose_function_is_not_a_product_of_controls_is_refused():
    library = _library()
    library["cells"][MASTER]["IN_H"]["function"] = "PAD+INP_DIS"
    with pytest.raises(ValueError, match="not a product of controls"):
        chip._bind_reset_receiver_enable(_ring(), library, "run_n")


def test_an_enable_the_design_declares_on_an_output_pad_is_not_overridden():
    _refused(lambda c: c["u_pad_signal_2"]["tie_reasons"].update(ENABLE_H="declared by the design"),
             match="explicit design control is not overridden")


def test_an_output_pad_without_a_supply_tied_enable_is_refused_not_skipped():
    def mutate(chosen):
        chosen["u_pad_signal_2"]["ties"]["ENABLE_H"] = 0
        chosen["u_pad_signal_2"]["local_tie_sources"].pop("ENABLE_H")
    _refused(mutate, match="does not have a supply-tied ENABLE_H")


def test_a_master_without_the_receiver_output_is_refused():
    library = _library()
    del library["cells"][MASTER]["IN_H"]
    with pytest.raises(ValueError, match="not an input pad"):
        chip._bind_reset_receiver_enable(_ring(), library, "run_n")


def test_a_ring_with_no_output_pad_to_enable_is_refused():
    chosen = {name: pad for name, pad in _ring().items() if pad["direction"] == "input"}
    with pytest.raises(ValueError, match="no output pad"):
        chip._bind_reset_receiver_enable(chosen, _library(), "run_n")


def test_a_port_that_already_owns_the_reserved_net_name_is_refused():
    chosen = _ring()
    chosen["u_pad_signal_0"]["port"] = _receiver_net()
    with pytest.raises(ValueError, match="collides"):
        chip._bind_reset_receiver_enable(chosen, _library(), "run_n")


def _wrapper(chosen, monkeypatch):
    monkeypatch.setattr(electrical, "io_model_context", lambda *_: ([], [], []))
    monkeypatch.setattr(electrical, "io_bus_ports", lambda *_, **_kwargs: {MASTER: {"DM": (2, 0)}})
    ports = [{"name": n, "direction": d, "indexed": False, "width": 1, "msb": 0, "lsb": 0}
             for n, d in (("tick", "input"), ("run_n", "input"), ("dout", "output"), ("flag", "output"))]
    native = {"SYNTH_TIEHI_CELL": "hi_cell/HI", "SYNTH_TIELO_CELL": "lo_cell/LO"}
    ordered = {"N": list(chosen), "S": [], "E": [], "W": []}
    return chip._wrapper("unit", "unit_chip", ports, chosen, ordered, [], native, _library(), chip_ports=ports)


def test_the_wrapper_connects_the_receiver_to_the_output_enables_only_when_declared(monkeypatch):
    plain = _wrapper(_ring(), monkeypatch)
    declared = _ring()
    chip._bind_reset_receiver_enable(declared, _library(), "run_n")
    text = _wrapper(declared, monkeypatch)
    net = _receiver_net()
    assert net not in plain
    assert f"wire {net};" in text
    assert text.count(f".IN_H({net})") == 1 and text.count(f".ENABLE_H({net})") == 2
    assert text.count(".ENABLE_H(") == 4 and text.count(".HLD_H_N(") == 4
    outputs = [block for block in text.split("(* keep = 1 *)") if "u_pad_signal_2" in block or "u_pad_signal_3" in block]
    assert len(outputs) == 2 and all(f".ENABLE_H({net})" in block for block in outputs)
    assert all(".ENABLE_H(_vibeic_aux_tie" not in block for block in outputs)
    assert plain.count(".ENABLE_H(_vibeic_aux_tie") == 4 and text.count(".ENABLE_H(_vibeic_aux_tie") == 2


def test_a_chip_that_declares_nothing_keeps_the_wrapper_it_had(monkeypatch):
    ring = _ring()
    assert _wrapper(copy.deepcopy(ring), monkeypatch) == _wrapper(ring, monkeypatch)
    assert all(not {"enable_net", "receiver_output", "enable_source"} & set(pad) for pad in ring.values())


def test_the_power_up_record_names_the_pads_on_the_option_only_when_declared():
    rails = {"VCCD_PAD": "VCCD", "VSSD_PAD": "VSSD", "VDDIO_PAD": "VDDIO", "VSSIO_PAD": "VSSIO"}
    masters = {"VCCD_PAD": "sky130_ef_io__vccd_lvc_clamped_pad", "VSSD_PAD": "sky130_ef_io__vssd_lvc_clamped_pad",
               "VDDIO_PAD": "sky130_ef_io__vddio_hvc_clamped_pad", "VSSIO_PAD": "sky130_ef_io__vssio_hvc_clamped_pad"}
    supply = {f"u_pad_supply_{i}": {"port": port, "master": masters[port], "is_supply_pad": True, "terminal": port,
                                    "supply_connections": {**RAILS, port: port},
                                    "derivation": {"bond": port, "fed_rail": fed}}
              for i, (port, fed) in enumerate(rails.items())}
    plain = {**_ring(), **supply}
    record = power_up.sequence(plain)
    assert record["pads"] == ["u_pad_signal_0", "u_pad_signal_1", "u_pad_signal_2", "u_pad_signal_3"]
    assert "reset_enabled_pads" not in record and "reset_enable_convention" not in record
    declared = {**copy.deepcopy(_ring()), **supply}
    chip._bind_reset_receiver_enable(declared, _library(), "run_n")
    record = power_up.sequence(declared)
    assert record["pads"] == ["u_pad_signal_0", "u_pad_signal_1"]
    assert record["reset_enabled_pads"] == ["u_pad_signal_2", "u_pad_signal_3"]
    assert record["reset_enable_convention"] == "flow/rtl_conventions.json#pad_ring_reset_receiver_enable"
    assert {k: v for k, v in record.items() if k not in {"pads", "reset_enabled_pads", "reset_enable_convention"}} \
        == {k: v for k, v in power_up.sequence(plain).items() if k != "pads"}


def test_the_convention_states_what_it_does_not_change():
    entry = power_up.reset_enable_convention()
    assert entry["applies_to"]["receiver_pin"] == "IN_H" and entry["applies_to"]["enable_pin"] == power_up.convention()["applies_to"]["enable_pin"]
    text = json.dumps(entry)
    for needle in (":684", "5267", "4876", "high impedance", "Caravel"):
        assert needle in text


def test_resize_preserves_only_the_pad_receiver_net():
    chosen = _ring()
    config = {}
    chip._protect_receiver_nets(config, chosen, {})
    assert config == {}
    chip._bind_reset_receiver_enable(chosen, _library(), "run_n")
    net = chosen["u_pad_signal_1"]["receiver_output"]["IN_H"]
    existing = ["existing"]
    config = {"RSZ_DONT_TOUCH_LIST": existing}
    chip._protect_receiver_nets(config, chosen, config)
    assert config["RSZ_DONT_TOUCH_LIST"] == ["existing", net]
    assert existing == ["existing"]


def test_receiver_protection_uses_resolved_resizer_list():
    chosen = _ring()
    chip._bind_reset_receiver_enable(chosen, _library(), "run_n")
    net = chosen["u_pad_signal_1"]["receiver_output"]["IN_H"]
    config = {"RSZ_DONT_TOUCH_LIST": "old"}
    native = {"RSZ_DONT_TOUCH_LIST": ["old"]}
    chip._protect_receiver_nets(config, chosen, native)
    assert config["RSZ_DONT_TOUCH_LIST"] == ["old", net]
    assert native["RSZ_DONT_TOUCH_LIST"] == ["old"]


@pytest.mark.parametrize("function", ["!PAD&!INP_DIS", "!INP_DIS", "PAD&!ENABLE_H", "PAD&INP_DIS&!INP_DIS"])
def test_receiver_requires_unambiguous_positive_pad(function):
    pins = _library()["cells"][MASTER]
    reset = _pad("rst_n", "input")
    assert chip._receiver_refusal(reset, pins, "IN_H", "ENABLE_H") is None
    pins["IN_H"]["function"] = function
    assert chip._receiver_refusal(reset, pins, "IN_H", "ENABLE_H")


def test_receiver_must_be_distinct_from_core_connection():
    reset = _pad("rst_n", "input")
    reset["core_pin"] = "IN_H"
    assert chip._receiver_refusal(reset, _library()["cells"][MASTER], "IN_H", "ENABLE_H")


def test_only_io_receiver_is_protected_from_core_resizing():
    chosen = {"rx": {"receiver_output": {"high": "io_enable"}, "core_pin": "low"}}
    config = {}
    chip._protect_receiver_nets(config, chosen, {"RSZ_DONT_TOUCH_LIST": ["keep"]})
    assert config == {"RSZ_DONT_TOUCH_LIST": ["keep", "io_enable"]}


@pytest.mark.parametrize("condition,drives", [("!ENABLE_H", True), ("ENABLE_H", False), ("control", False)])
def test_receiver_must_drive_under_declared_ties(condition, drives):
    pins = _library()["cells"][MASTER]
    pins["IN_H"]["three_state"] = condition
    reason = chip._receiver_refusal(_pad("rst_n", "input"), pins, "IN_H", "ENABLE_H")
    assert (reason is None) is drives
