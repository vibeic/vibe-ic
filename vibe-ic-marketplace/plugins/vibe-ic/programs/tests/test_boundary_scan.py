"""IEEE 1149.1 boundary scan: declaration, BSDL round trip and SVF coverage."""
import sys

import pytest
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
    assert "reg trst_n=1;" in bench
    assert "tdo!==1'bz" in bench and "tdo===1'bz" in bench and "BSCAN_COUNTS" in bench and "TDO changed on rising TCK" in bench and "TDO not released in reset" in bench


def _replay_chip(tmp_path, register, tap, edit=lambda bench: bench):
    """Run the generated bench on a small chip: the emitted TAP behind a tri-state TDO."""
    import re
    import shutil
    import subprocess
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("Native Icarus is required")
    tmp_path.mkdir(parents=True, exist_ok=True)
    pins = []
    for index, cell in enumerate(register):
        port = cell["port"]
        if cell["kind"] == "observe":
            pins.append(f".obs_pad_{index}({port})")
        elif cell["kind"] == "input":
            pins += [f".in_pad_{index}({port})", f".in_core_{index}()"]
        else:
            pins += [f".out_core_{index}(1'b0)", f".out_pad_{index}({port})"]
    chip = (bsc.rtl(tap, register) + "module chip(input clk, input [3:0] a, output y, input tck, tms, tdi, trst_n, "
            "output tdo);\nwire tdo_q, tdo_enable; reg fight = 0, stuck = 0;\nwire tdo_en_net = stuck | tdo_enable;\n"
            "vibeic_bscan u(.tck(tck), .tms(tms), .tdi(tdi), .trst_n(trst_n), .tdo(tdo_q), .tdo_enable(tdo_enable), "
            + ", ".join(pins) + ");\nassign tdo = tdo_en_net ? tdo_q : 1'bz;\n"
            "assign tdo = fight ? ~tdo_q : 1'bz;  // a second, opposing driver\nendmodule\n")
    ports = {"clk": "INPUT", **{f"a[{i}]": "INPUT" for i in range(4)}, "y": "OUTPUT",
             "tck": "INPUT", "tms": "INPUT", "tdi": "INPUT", "trst_n": "INPUT", "tdo": "OUTPUT"}
    info = bsc.read_bsdl(bsc.bsdl("chip", {name: "in" if d == "INPUT" else "out" for name, d in ports.items()},
                                  register, tap, {}, PADS))
    steps = bsc.vectors(bsc.svf(info, tap["tck_max_hz"]), ports)
    (tmp_path / "chip.v").write_text(chip)
    (tmp_path / "tb.v").write_text(edit(bsc.bench("chip", ports, {}, tap, steps, 100.0, enable=("tdo_en_net", 1))))
    subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(tmp_path / "tb.vvp"), str(tmp_path / "chip.v"),
                    str(tmp_path / "tb.v")], check=True, capture_output=True, text=True)
    log = subprocess.run(["vvp", "-n", str(tmp_path / "tb.vvp")], capture_output=True, text=True).stdout
    counts = dict((key, int(value)) for key, value in re.findall(r"(\w+)=(\d+)", re.search(r"BSCAN_COUNTS (.*)", log)[1]))
    errors = int(re.search(r"BSCAN_REPLAY checked=\d+ errors=(\d+)", log)[1])
    return counts, errors, log


@pytest.mark.parametrize("text", [
    "BSCAN_REPLAY checked=0 errors=0",
    "BSCAN_REPLAY checked=2 errors=0",
    "BSCAN_COUNTS compared=1 masked_non_z=0\nBSCAN_REPLAY checked=2 errors=0",
    "BSCAN_COUNTS compared=1 masked_non_z=0 released=0 enable=0 stable=0 pad=0\n"
    "BSCAN_REPLAY checked=2 errors=0",
])
def test_incomplete_replay_population_is_unmeasured(text):
    with pytest.raises(ValueError, match="incomplete boundary-scan replay population"):
        bsc.replay_counts(text)
    assert bsc.replay_counts("BSCAN_REPLAY checked=2 errors=1")[:2] == (2, 1)


def test_replay_counts_each_kind_and_catches_a_stuck_enable(tmp_path):
    tap, register, _, _ = described(tmp_path)
    counts, errors, log = _replay_chip(tmp_path / "clean", register, tap)
    assert errors == 0, log
    assert bsc.replay_counts(log) == (sum(counts.values()), 0, counts)
    assert counts["masked_non_z"] > 0 and counts["released"] > 0 and counts["enable"] > 0 and counts["compared"] > 0
    counts, errors, log = _replay_chip(tmp_path / "stuck", register, tap,
                                       lambda bench: bench.replace("initial begin\n", "initial begin\ndut.stuck=1;\n", 1))
    assert errors > 0 and "TDO not released in reset" in log and "TDO pad enable expected 0" in log


def test_contention_on_a_masked_sample_is_not_measured(tmp_path):
    """The reviewer's control: a second driver fights TDO during the masked shift samples.

    The replay reports those samples only as non-Z observations with the intended
    pad enable asserted; contention is outside what it measures (errors stay 0).
    """
    tap, register, _, _ = described(tmp_path)

    def fight(bench):
        return "\n".join("dut.fight=1;" + line.replace("held=", "dut.fight=1; held=") + " dut.fight=0;"
                         if "masked_non_z=masked_non_z+1" in line else line for line in bench.splitlines())
    counts, errors, log = _replay_chip(tmp_path / "fight", register, tap, fight)
    assert errors == 0 and counts["masked_non_z"] > 0, log
