"""A documented asynchronous reset release window reaches the chip SDC; nothing else changes."""
import re
import shutil
import subprocess

import pytest

import flow_chip_inputs as chip
import sdc_constraints
from sdf_gate_sim import bench_input_delays

ROW = "| arst_n | input | 1 | reset | Active-low asynchronous reset. |\n"
NAMED = "The external source drives `arst_n`. "
RULE = NAMED + "Reset release is stable at least 6 ns before and after a rising system clock edge."
PORTS = [{"name": name, "direction": direction, "indexed": False} for name, direction in
         (("ck", "input"), ("arst_n", "input"), ("d", "input"), ("q", "output"))]
CONFIG = {"CLOCK_PORT": "ck", "CLOCK_PERIOD": 25, "IO_DELAY_CONSTRAINT": 20}


@pytest.fixture
def sdc(tmp_path, monkeypatch):
    monkeypatch.setattr(chip, "_clock_periods", lambda project, config: {})

    def write(text, config=CONFIG, ports=PORTS):
        docs = tmp_path / "input/docs"
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "design.md").write_text(text)
        return chip._sdc(tmp_path, config, ports), chip.reset_release(tmp_path, config, ports)
    return write


def windows(text):
    return re.findall(r"set_input_delay \[sta::time_sta_ui \[expr \{(\S+) \* 1e-9\}\]\] "
                      r"-clock core_clock_0 -(rise|fall) -(max|min) .*find_port (\w+)\]", text)


@pytest.mark.parametrize("row,rule,expected", [
    (ROW, RULE, [("19", "rise", "max", "arst_n"), ("6", "rise", "min", "arst_n")]),
    (ROW.replace("low", "high"), RULE, [("19", "fall", "max", "arst_n"), ("6", "fall", "min", "arst_n")]),
    (ROW, "`arst_n` must be deasserted at least 4 ns before the next rising clock edge.",
     [("21", "rise", "max", "arst_n")]),
    # The document's spelling of the port; the clock by its name.
    (ROW, "Arst_n must be deasserted at least 4 ns before the next rising clock edge.",
     [("21", "rise", "max", "arst_n")]),
    (ROW, "- `ARST_N` release is at least 4 ns before the rising edge of `ck`.", [("21", "rise", "max", "arst_n")]),
    (ROW, NAMED + "Reset release must be at least 500 ps after every rising clk edge.", [("0.5", "rise", "min", "arst_n")]),
])
def test_stated_release_time_is_written_with_its_citation(sdc, row, rule, expected):
    before, _ = sdc(row)
    text, record = sdc(row + "\n" + rule + "\n")
    assert windows(text) == expected
    assert record["sources"] == ["input/docs/design.md: " + rule.removeprefix(NAMED)]
    assert "# Documented reset release: input/docs/design.md: " + rule.removeprefix(NAMED) in text.splitlines()
    added = [line for line in text.splitlines() if line not in before.splitlines()]
    assert len(added) == 1 + len(expected)
    assert [line for line in text.splitlines() if line not in added] == before.splitlines()


@pytest.mark.parametrize("text,reason", [
    (ROW, "no input document sentence"),
    (ROW + "\nReset release occurs at least 200 ns before any bus transaction.\n", "no input document sentence"),
    (ROW + "\nAfter reset release, `d` is stable at least 6 ns before and after a rising clock edge.\n",
     "no input document sentence"),
    (ROW + "\nReset release need not be stable at least 6 ns before a rising clock edge.\n",
     "no input document sentence"),
    (ROW + "\nDuring scan test, reset release is stable at least 6 ns before and after a rising clock edge.\n",
     "no input document sentence"),
    (ROW.replace("asynchronous", "synchronous") + "\n" + RULE, "one asynchronous reset input"),
    (ROW + ROW.replace("arst_n", "d") + "\n" + RULE, "one asynchronous reset input"),
    (ROW + ROW.replace("low", "high") + "\n" + RULE, "one asynchronous reset input"),
    (ROW + "\n" + RULE.replace("6 ns", "12.5 ns"), "leave no window"),
    # Another reset, another clock, or a denial (review of the first version).
    *((ROW + "\n" + NAMED + sentence, "no input document sentence") for sentence in (
        "Reset release is at least 4 ns after a rising edge of `pwr_ok`.",
        "Reset release must be at least 4 ns after the rising edge of the SPI chip select `cs_n`.",
        "Reset release is at least 4 ns after a rising clock edge of the external flash clock.",
        "Reset release is at least 4 ns after a rising flash clock edge.",
        "The software reset is released at least 4 ns after a rising clock edge.",
        "Watchdog reset release is at least 4 ns after a rising clock edge inside the core.",
        "It is not required that reset release is at least 4 ns after a rising clock edge.",
        "Reset release is not at least 4 ns after a rising clock edge.",
        "Reset release is at least 4 ns after a rising edge.",
        "Reset release is at least 4 ns before a falling clock edge.")),
    (ROW + "\nThe following is not required:\n\n- `arst_n` release is at least 4 ns after a rising clock edge.\n",
     "no input document sentence"),
    (ROW + "\n## Scan test\n\n`arst_n` release is at least 4 ns after a rising clock edge.\n",
     "no input document sentence"),
    (ROW + "\nReset release is at least 4 ns after a rising clock edge.\n", "does not name that input"),
    (ROW + "\n" + NAMED + "The flash reset is separate. " + RULE.removeprefix(NAMED), "names another reset"),
    (ROW + "\n" + NAMED + "The flash clock is 50 MHz. Reset release is at least 4 ns after a rising clock edge.",
     "name another clock"),
    # Only "after" is stated, past the generic 5 ns latest arrival: no consistent window.
    (ROW + "\n`arst_n` release is at least 12 ns after a rising clock edge.\n", "lies outside it"),
    (ROW + "\n`arst_n` release is at least 21 ns before a rising clock edge.\n", "lies outside it"),
])
def test_unread_or_unbound_statement_leaves_the_sdc_unchanged_and_says_why(sdc, text, reason):
    plain, _ = sdc("")
    written, record = sdc(text)
    assert written == plain and not windows(written)
    assert reason in record["not_written"] and "port" not in record


def test_a_second_clock_input_leaves_the_bare_word_clock_unread(sdc):
    ports = [*PORTS, {"name": "spi_sclk", "direction": "input", "indexed": False}]
    text, record = sdc(ROW + "\n`arst_n` release is at least 4 ns after a rising clock edge.\n", ports=ports)
    assert not windows(text) and "name another clock" in record["not_written"]
    assert len(windows(sdc(ROW + "\n" + RULE, ports=ports)[0])) == 2


@pytest.mark.parametrize("hold,setup,looser", [
    ("6 ns", "6 ns", {"removal": "min input delay 5 ns -> 6 ns"}),
    ("4 ns", "6 ns", None),
    ("1 ns", "21 ns", {"recovery": "max input delay 5 ns -> 4 ns"}),
])
def test_a_check_looser_than_the_generic_delay_is_recorded(sdc, hold, setup, looser):
    _, record = sdc(ROW + f"\n`arst_n` release is at least {hold} after a rising clock edge. "
                    f"`arst_n` release is at least {setup} before a rising clock edge.\n")
    assert "port" in record and record.get("looser_than_generic_delay") == looser


def test_two_clocks_and_a_supplied_sdc_are_not_guessed(sdc, tmp_path):
    ports = [*PORTS, {"name": "ck2", "direction": "input", "indexed": False}]
    text, record = sdc(ROW + "\n" + RULE, {**CONFIG, "CLOCK_PORT": ["ck", "ck2"]}, ports)
    assert not windows(text) and "not bound to one of the clocks" in record["not_written"]
    own = tmp_path / "own.sdc"
    own.write_text("create_clock -period 25 [get_ports ck]\n")
    text, record = sdc(ROW + "\n" + RULE, {**CONFIG, "PNR_SDC_FILE": str(own)})
    assert text == own.read_text() and "own SDC" in record["not_written"]


CLOCK = "create_clock -name core_clock_0 -period 25.0000 [get_ports {ck}]\n"


def delays(rows):
    return CLOCK + "".join(f"set_input_delay {value} -clock [get_clocks {{core_clock_0}}]{flags} -add_delay "
                           f"[get_ports {{{port}}}]\n" for value, flags, port in rows)


def arrivals(text):
    return bench_input_delays("`timescale 1ns/1ps", {"clocks_s": {"ck": 25e-9}, "unit_s": 1e-9}, text)


def test_benches_and_testers_keep_the_single_delay_beside_a_release_window():
    flat = delays([("5.0000", "", "arst_n"), ("5.0000", "", "d")])
    window = delays([("6.0000", " -rise -min", "arst_n"), ("19.0000", " -rise -max", "arst_n"),
                     ("5.0000", " -fall -min", "arst_n"), ("5.0000", " -fall -max", "arst_n"), ("5.0000", "", "d")])
    assert arrivals(window) == arrivals(flat) == {"arst_n": "5", "d": "5"}
    timing = [sdc_constraints.bench_input_timing(text, ["arst_n", "d"], "ck", 25) for text in (window, flat)]
    assert timing[0] == timing[1] and timing[0]["input_arrival_ns"] == 5


def test_other_nonuniform_delays_are_still_not_guessed():
    for rows in ([("6", " -min", "d"), ("19", " -max", "d")],
                 [("6", " -rise -min", "d"), ("19", " -rise -max", "d"),
                  ("5", " -fall -min", "d"), ("7", " -fall -max", "d")]):
        text = delays(rows)
        assert "d" not in arrivals(text)
        assert sdc_constraints.bench_input_timing(text, ["d"], "ck", 25)["input_arrival_ns"] == 19


def test_a_designs_own_sdc_keeps_its_input_arrivals():
    rows = [("2", " -rise -min", "d"), ("12", " -rise -max", "d"), ("5", " -fall -min", "d"), ("5", " -fall -max", "d")]
    for text in (delays(rows).replace("core_clock_0", "core"), delays([*rows, ("7", "", "arst_n")])):
        assert "d" not in arrivals(text)
        assert sdc_constraints.bench_input_timing(text, ["d"], "ck", 25)["input_arrival_ns"] == 12


def test_opensta_checks_recovery_and_removal_at_the_window(sdc, tmp_path):
    sta = shutil.which("sta")
    if sta is None:
        pytest.skip("Native OpenSTA required")
    table = 'rise_constraint (scalar) { values ("0.5"); }'
    (tmp_path / "cell.lib").write_text(f'''library (l) {{ delay_model : table_lookup; time_unit : "1ns";
      voltage_unit : "1V"; current_unit : "1mA"; capacitive_load_unit (1,pf);
      cell (ff) {{ ff (IQ,IQN) {{ clocked_on : "C"; next_state : "D"; clear : "!R"; }}
        pin (C) {{ direction : input; clock : true; }} pin (D) {{ direction : input; }}
        pin (R) {{ direction : input;
          timing () {{ related_pin : "C"; timing_type : recovery_rising; {table} }}
          timing () {{ related_pin : "C"; timing_type : removal_rising; {table} }} }}
        pin (Q) {{ direction : output; function : "IQ"; }} }} }}''')
    (tmp_path / "chip.v").write_text(
        "module chip(input ck, arst_n, d, output q); ff f(.C(ck), .D(d), .R(arst_n), .Q(q)); endmodule\n")

    def slacks(text):
        (tmp_path / "chip.sdc").write_text(text)
        (tmp_path / "run.tcl").write_text(f'''read_liberty {tmp_path}/cell.lib
read_verilog {tmp_path}/chip.v
link_design chip
read_sdc {tmp_path}/chip.sdc
report_checks -from [get_ports arst_n] -path_delay max
report_checks -from [get_ports arst_n] -path_delay min
write_sdc -no_timestamp {tmp_path}/out.sdc
exit
''')
        run = subprocess.run([sta, "-no_init", "-no_splash", "-exit", str(tmp_path / "run.tcl")],
                             capture_output=True, text=True, check=True)
        assert "Error" not in run.stdout + run.stderr, run.stdout + run.stderr
        return [float(value) for value in re.findall(r"(-?[\d.]+)\s+slack", run.stdout)], (tmp_path / "out.sdc").read_text()

    generic, plain = slacks(sdc(ROW)[0])
    stated, written = slacks(sdc(ROW + "\n" + RULE)[0])
    assert generic == pytest.approx([19.5, 4.5]) and stated == pytest.approx([5.5, 5.5])
    # The benches read the SDC OpenSTA writes back: unchanged by the window.
    assert arrivals(written) == arrivals(plain) == {"arst_n": "5", "d": "5"}
