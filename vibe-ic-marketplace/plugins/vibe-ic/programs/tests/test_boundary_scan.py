"""IEEE 1149.1 boundary scan: declaration, BSDL round trip and SVF coverage."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import boundary_scan as bsc  # noqa: E402
from l20_dft_scan_topology_extract import extract_dft_scan_topology  # noqa: E402

DECLARATION = """# Boundary scan

This revision adds an IEEE 1149.1 test access port for board test.

| Parameter | Value |
|---|---|
| IDCODE | `0x10A5C0DB` |
| TCK maximum frequency | 10 MHz |

| Signal | Direction | Pad side | Package pin | JTAG role |
|---|---|---|---|---|
| `tck` | input | East | 12 | TCK |
| `tms` | input | East | 13 | TMS |
| `tdi` | input | East | 14 | TDI |
| `tdo` | output | East | 15 | TDO |
| `trst_n` | input | East | 16 | TRST |
"""

FUNCTIONAL = """# Interface

| Signal | Direction | Pad side | Package pin |
|---|---|---|---|
| `clk` | input | West | 1 |
| `a[i]`, for each `i` from 0 through 3 | input | North | `i + 2` |
| `y` | output | South | 6 |
"""

PADS = {
    "u_clk": {"port": "clk", "direction": "input", "core_pin": "Y"},
    **{f"u_a{i}": {"port": f"a[{i}]", "direction": "input", "core_pin": "Y"} for i in range(4)},
    "u_y": {"port": "y", "direction": "output", "core_pin": "A"},
    "u_tck": {"port": "tck", "direction": "input", "core_pin": "Y"},
    "u_tms": {"port": "tms", "direction": "input", "core_pin": "Y"},
    "u_tdi": {"port": "tdi", "direction": "input", "core_pin": "Y"},
    "u_tdo": {"port": "tdo", "direction": "output", "core_pin": "A"},
    "u_trst": {"port": "trst_n", "direction": "input", "core_pin": "Y"},
    "u_vdd": {"port": "VDD", "direction": "inout", "supply_connections": {"VDD": "VDD"}, "is_supply_pad": True},
    "u_vss": {"port": "VSS", "direction": "inout", "supply_connections": {"VSS": "VSS"}, "is_supply_pad": True},
}


def project(tmp_path, *texts):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    for index, text in enumerate(texts):
        (docs / f"doc{index}.md").write_text(text)
    return tmp_path


def described(tmp_path):
    root = project(tmp_path, DECLARATION, FUNCTIONAL)
    tap = bsc.declared_tap(root)
    register, unsupported = bsc.cells(PADS, tap["pins"], {"clk"})
    ports = {"clk": "in", **{f"a[{i}]": "in" for i in range(4)}, "y": "out",
             "tck": "in", "tms": "in", "tdi": "in", "tdo": "out", "trst_n": "in",
             "VDD": "linkage", "VSS": "linkage"}
    text = bsc.bsdl("chip", ports, register, tap, bsc.package_pins(root, tap["package_pins"]), PADS)
    return tap, register, unsupported, text


def test_declared_tap_reads_roles_idcode_and_frequency(tmp_path):
    tap = bsc.declared_tap(project(tmp_path, DECLARATION))
    assert tap["pins"] == {"TCK": "tck", "TMS": "tms", "TDI": "tdi", "TDO": "tdo", "TRST": "trst_n"}
    assert tap["idcode"] == 0x10A5C0DB and tap["tck_max_hz"] == 10e6
    assert bsc.questions(tap) == []


def test_design_without_declaration_has_no_tap(tmp_path):
    root = project(tmp_path, FUNCTIONAL)
    assert bsc.declared_tap(root) is None
    assert "jtag_tap" not in (extract_dft_scan_topology(root) or {})


def test_missing_or_illegal_idcode_is_a_question(tmp_path):
    tap = bsc.declared_tap(project(tmp_path, DECLARATION.replace("| IDCODE | `0x10A5C0DB` |\n", "")))
    assert tap["idcode"] is None and any("IDCODE" in item for item in bsc.questions(tap))
    tap["idcode"] = 0x10A5C0DA
    assert any("bit 0 = 1" in item for item in bsc.questions(tap))


def test_l20_carries_the_declared_tap(tmp_path):
    found = extract_dft_scan_topology(project(tmp_path, DECLARATION))
    assert found["jtag_tap"]["idcode"] == 0x10A5C0DB


def test_bsdl_round_trip_matches_register(tmp_path):
    tap, register, unsupported, text = described(tmp_path)
    assert not unsupported
    info = bsc.read_bsdl(text)
    assert info["idcode"] == tap["idcode"]
    assert [cell["port"] for cell in info["cells"]] == [cell["port"] for cell in register]
    assert {cell["cell"] for cell in info["cells"] if cell["port"] == "clk"} == {"BC_4"}
    assert '"a:(5,4,3,2)," &' in text and '"tck:12," &' in text


def test_svf_checks_every_cell_at_both_values(tmp_path):
    tap, register, _, text = described(tmp_path)
    info = bsc.read_bsdl(text)
    steps = bsc.vectors(bsc.svf(info, tap["tck_max_hz"]), {cell["port"]: "INPUT" for cell in register})
    driven = {}
    for step in steps:
        if step[0] in ("drive", "expect"):
            driven.setdefault(step[1], set()).add(step[2])
    assert all(driven[cell["port"]] == {0, 1} for cell in register)
    checks = [step for step in steps if step[0] == "cycle" and step[3] is not None]
    assert len(checks) >= 32 + 32 + 8 + 2 * len(register)


def test_rtl_has_one_cell_per_register_entry(tmp_path):
    tap, register, _, _ = described(tmp_path)
    text = bsc.rtl(tap, register)
    assert f"32'h{tap['idcode']:08X}" in text
    assert text.count("assign in_core_") == sum(cell["kind"] == "input" for cell in register)
    assert text.count("assign out_pad_") == sum(cell["kind"] == "output" for cell in register)
    # Yosys proc maps an asynchronous reset only from an if statement on the reset.
    assert all("if (!trst_n)" in line for line in text.splitlines() if "negedge trst_n" in line)


def test_declared_tck_is_its_own_asynchronous_clock(tmp_path):
    import json
    from flow_chip_inputs import _tap_sdc

    assert _tap_sdc(tmp_path, {"IO_DELAY_CONSTRAINT": 20}) == ""
    docs = tmp_path / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    tap = bsc.declared_tap(project(tmp_path / "doc", DECLARATION, FUNCTIONAL))
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {"jtag_tap": tap}}))
    text = _tap_sdc(tmp_path, {"IO_DELAY_CONSTRAINT": 20})
    assert "create_clock -name jtag_tck -period [sta::time_sta_ui [expr {100 * 1e-9}]]" in text
    assert "set_clock_groups -asynchronous -group [get_clocks jtag_tck]" in text
    assert "set_output_delay [sta::time_sta_ui [expr {20 * 1e-9}]] -clock jtag_tck" in text
    assert text.count("set_input_delay") == 2


def test_frequencies_in_prose_are_never_read(tmp_path):
    text = DECLARATION.replace("| TCK maximum frequency | 10 MHz |\n", "") + (
        "\nThe TCK limit is not yet specified; the core clock runs at 40 MHz.\n"
        "The device identification register holds IDCODE `0x12345679`.\n")
    tap = bsc.declared_tap(project(tmp_path, text))
    assert tap["tck_max_hz"] is None and tap["idcode"] == 0x10A5C0DB
    assert any("TCK frequency" in item for item in bsc.questions(tap))


def test_unreadable_parameter_value_is_a_question(tmp_path):
    tap = bsc.declared_tap(project(tmp_path, DECLARATION.replace("| 10 MHz |", "| up to 10 MHz, see board spec |")))
    assert tap["tck_max_hz"] is None
    assert any("not a value of that kind" in item for item in bsc.questions(tap))


def test_tdo_enable_follows_shift_states_on_falling_tck(tmp_path):
    tap, register, _, _ = described(tmp_path)
    for level in (0, 1):
        text = bsc.rtl(tap, register, enable_level=level)
        assert f"if (!trst_n) tdo_enable <= 1'b{1 - level};" in text
        assert f"(state == SIR || state == SDR) ? 1'b{level} : 1'b{1 - level}" in text
        assert "always @(negedge tck or negedge trst_n) if (!trst_n) tdo_enable" in text


def test_replay_expects_tdo_released_outside_shift(tmp_path):
    tap, register, _, text = described(tmp_path)
    program = bsc.svf(bsc.read_bsdl(text), tap["tck_max_hz"])
    steps = bsc.vectors(program, {cell["port"]: "INPUT" for cell in register})
    cycles = [step for step in steps if step[0] == "cycle"]
    # Walk the IEEE TAP state machine independently and compare each expectation.
    state, seen = "TLR", set()
    for _, tms, _, expected in cycles:
        if state in ("SDR", "SIR"):
            assert expected in (0, 1, "driven")
        else:
            assert expected == "z"
            seen.add(state)
        state = bsc._TAP[state][tms]
    assert {"TLR", "RTI", "E1D", "E1I", "PDR", "PIR", "E2D", "E2I", "UDR", "UIR", "CDR", "CIR"} <= seen
    bench = bsc.bench("chip", {cell["port"]: "INPUT" for cell in register} | {"tdo": "OUTPUT", "tck": "INPUT",
                      "tms": "INPUT", "tdi": "INPUT", "trst_n": "INPUT"}, {}, tap, steps, 100.0)
    assert "tdo!==1'bz" in bench and "tdo===1'bz" in bench and "TDO changed on rising TCK" in bench and "TDO not released in reset" in bench
