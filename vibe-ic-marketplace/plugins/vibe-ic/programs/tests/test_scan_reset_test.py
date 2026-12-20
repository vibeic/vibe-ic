"""Static reset test: document decision, good-machine expectation, serial program and read-back."""
import hashlib
import json
import shutil
import subprocess

import pytest

import scan_reset_test as subject
import serial_scan_stil

FF = {"kind": "ff", "vars": ("IQ", "IQN"), "clocked_on": "CLK", "next_state": "((D&!SE)|(SE&SI))"}
MODELS = {
    "BUF": {"inputs": {"I"}, "outputs": {"Z": {"function": "I"}}, "state": None, "opaque": False},
    "SDFFRN": {"inputs": {"D", "SE", "SI", "CLK", "RN"}, "outputs": {"Q": {"function": "IQ"}},
               "state": {**FF, "clear": "(!RN)"}, "opaque": False},
    "SDFFSN": {"inputs": {"D", "SE", "SI", "CLK", "SETN"}, "outputs": {"Q": {"function": "IQ"}},
               "state": {**FF, "preset": "(!SETN)"}, "opaque": False},
    "DFF": {"inputs": {"D", "CLK"}, "outputs": {"Q": {"function": "IQ"}}, "state": dict(FF), "opaque": False},
}
NETLIST = """module chip (clk, rst_n, se, si, a, so);
 input clk; input rst_n; input se; input si; input a; output so;
 BUF b0 (.I(rst_n), .Z(r1));
 SDFFRN f0 (.D(a), .SE(se), .SI(si), .CLK(clk), .RN(r1), .Q(q0));
 SDFFSN f1 (.D(q0), .SE(se), .SI(q0), .CLK(clk), .SETN(r1), .Q(q1));
 DFF f2 (.D(q1), .CLK(clk), .Q(q2));
 assign so = q1;
endmodule
"""
CONTROLS = {"clock": "clk", "scan_enable": "se", "scan_in": "si", "scan_out": "so"}
RESET = {"signal": "rst_n", "shift_value": 1}
DOCS = ("| rst_n | input | 1 | Active-low asynchronous reset. |\n\n"
        "During scan shifting, hold the reset `rst_n` at 1. Reset assertion lasts at least two system clock periods. "
        "Reset release occurs with A high. Reset release is stable at least 10 ns before and after a rising system "
        "clock edge.\n")


def _docs(tmp_path, text):
    folder = tmp_path / "input/docs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "design.md").write_text(text)
    return tmp_path


@pytest.mark.parametrize("expression, values, result", [
    ("A&B|C", {"A": 1, "B": 0, "C": 1}, 1),
    ("A B", {"A": 1, "B": None}, None),
    ("A B", {"A": 0, "B": None}, 0),
    ("!A+B'", {"A": None, "B": 0}, 1),
    ("A^B&C", {"A": 1, "B": 1, "C": 0}, 0),    # XOR binds tighter than AND: (A^B)&C
    ("(A^B)", {"A": 1, "B": None}, None),
])
def test_liberty_functions_evaluate_in_three_values_with_liberty_precedence(expression, values, result):
    assert subject.evaluate(subject.parse_function(expression), values) == result


def test_the_longest_documented_minimum_assertion_counts_in_clock_periods_or_time(tmp_path):
    project = _docs(tmp_path, "Reset assertion lasts at least two system clock periods. Reset release is stable "
                              "at least 10 ns before a rising clock edge. Drive rst_n low for at least 50 ns.\n")
    assert subject.documented_minimum_ns(project, "rst_n", 40.0)[0] == 80.0
    project = _docs(tmp_path, "Drive `rst_n` low for at least 120 ns, then release it.\n")
    assert subject.documented_minimum_ns(project, "rst_n", 40.0)[0] == 120.0
    project = _docs(tmp_path, "Reset release is stable at least 10 ns before a rising clock edge.\n")
    minimum, reason = subject.documented_minimum_ns(project, "rst_n", 40.0)
    assert minimum is None and "no minimum assertion time" in reason


def test_the_level_minimum_and_shift_constraint_are_quoted_from_the_documents(tmp_path):
    record = subject.decide(_docs(tmp_path, DOCS), RESET, 40.0)
    assert record["assert_cycles"] == 2 and record["reset"] == {"signal": "rst_n", "active": 0}
    assert record["minimum_assertion_ns"] == 80.0
    assert any("two system clock periods" in quote for quote in record["minimum_sources"])
    assert record["polarity_sources"] == ["input/docs/design.md: | rst_n | input | 1 | Active-low asynchronous reset."]
    assert record["shift_constraint_sources"] == [
        "input/docs/design.md: During scan shifting, hold the reset `rst_n` at 1."]


@pytest.mark.parametrize("text, reason", [
    ("rst_n is active-low. Hold `rst_n` at 1 throughout production test. Reset assertion lasts at least two clock "
     "periods.\n", "outside scan shifting"),
    ("rst_n is active-low. Keep rst_n high during capture. Reset assertion lasts at least two clock periods.\n",
     "outside scan shifting"),
    ("rst_n is an active-low asynchronous reset.\n", "no minimum assertion time"),
    ("Reset assertion lasts at least two clock periods.\n", "states rst_n's active level"),
    ("rst_n is an active-high reset. Reset assertion lasts at least two clock periods.\n", "not the opposite"),
])
def test_documents_that_do_not_allow_the_test_build_none_and_say_why(tmp_path, text, reason):
    record = subject.decide(_docs(tmp_path, text), RESET, 40.0)
    assert record["built"] is False and reason in record["reason"] and "assert_cycles" not in record


def test_a_design_without_a_documented_reset_keeps_its_program(tmp_path):
    for reset in (None, {}, {"signal": "", "shift_value": 1}):
        assert subject.generate(tmp_path, tmp_path, state={}, config={}, reset=reset, capture_level=0,
                                libraries=()) == ("", None, [])
    assert not (tmp_path / subject.RECORD).exists()


def _built(tmp_path, cells=("f0", "f1")):
    project = _docs(tmp_path, DOCS)
    record = subject.decide(project, RESET, 40.0)
    return subject.build(record, project=project, netlist_text=NETLIST, top="chip", models=MODELS, cells=list(cells),
                         inputs=["rst_n", "se", "si", "a"], clock="clk", controls=CONTROLS, capture_level=0)


def test_the_good_machine_loads_the_opposite_of_what_the_reset_forces(tmp_path):
    record = _built(tmp_path)
    assert record["built"] is True
    pattern = record["patterns"][0]
    assert pattern["load"] == {"f0": "1", "f1": "0"}
    assert pattern["unload"] == {"f0": "L", "f1": "H"}
    assert [frame["rst_n"] for frame in pattern["frames"]] == ["1", "0", "0", "1"]
    assert {frame["a"] for frame in pattern["frames"]} == {"1"}          # "release occurs with A high"
    assert record["release_levels"] == {"a": "1"} and record["release_margin_ns"] == 10.0
    assert len(record["release_sources"]) == 2
    assert {frame["se"] for frame in pattern["frames"]} == {"0"}
    assert (record["cells_reset_to_0"], record["cells_reset_to_1"], record["cells_changed_by_reset"]) == (1, 1, 2)


def test_a_cell_the_reset_does_not_reach_keeps_its_load_and_a_reset_reaching_none_builds_nothing(tmp_path):
    record = _built(tmp_path, cells=("f0", "f1", "f2"))
    assert record["patterns"][0]["unload"]["f2"] == "L" and record["cells_not_reset"] == 1
    record = _built(tmp_path, cells=("f2",))
    assert record["built"] is False and "changes no scan cell" in record["reason"]


def _program_project(tmp_path, record=None):
    project = _docs(tmp_path, DOCS)
    tv = project / subject.TV
    tv.parent.mkdir(parents=True, exist_ok=True)
    tv.write_text("{}")
    record = record or _built(tmp_path)
    record["tv_sha256"] = hashlib.sha256(tv.read_bytes()).hexdigest()
    (project / subject.RECORD).write_text(json.dumps(record))
    return project, record


def test_the_program_takes_the_recorded_pattern_in_scan_order(tmp_path):
    project, _ = _program_project(tmp_path)
    patterns, reset = subject.program_patterns(project, ["f1", "f0"], ["rst_n", "se", "si", "a"])
    assert reset == {"signal": "rst_n", "active": 0}
    assert patterns[0]["load"] == ["0", "1"] and patterns[0]["unload"] == ["H", "L"]
    assert patterns[0]["hold"] == {"pin": "rst_n", "level": "0", "cycles": 2, "minimum_ns": 80.0, "release_frame": 3,
                                   "release_margin_ns": 10.0}
    expected = subject.expected(patterns, ["f1", "f0"], reset)
    assert expected[0]["unload"] == {"f1": "H", "f0": "L"}
    assert expected[0]["frames"][0]["inputs"]["rst_n"] == "0"


@pytest.mark.parametrize("case", ["damaged", "stale", "zero", "short", "never_asserted", "no_minimum",
                                  "not_a_record"])
def test_a_bad_reset_record_refuses_the_program(tmp_path, case):
    project, record = _program_project(tmp_path)
    path = project / subject.RECORD
    if case == "damaged":
        path.write_text(path.read_text()[:-5])
    elif case == "stale":
        (project / subject.TV).write_text('{"other": 1}')
    elif case == "zero":
        path.write_text(json.dumps({**record, "patterns": []}))
    elif case == "short":
        del record["patterns"][0]["load"]["f1"]
        path.write_text(json.dumps(record))
    elif case == "never_asserted":
        for frame in record["patterns"][0]["frames"]:
            frame["rst_n"] = "1"
        path.write_text(json.dumps(record))
    elif case == "no_minimum":
        del record["minimum_assertion_ns"]
        path.write_text(json.dumps(record))
    else:
        path.write_text(json.dumps([record]))
    with pytest.raises(ValueError):
        subject.program_patterns(project, ["f0", "f1"], ["rst_n", "se", "si", "a"])


def test_no_record_or_an_unbuilt_record_leaves_the_program_as_it_was(tmp_path):
    assert subject.program_patterns(tmp_path, ["f0"], ["rst_n"]) == ([], None)
    project, record = _program_project(tmp_path)
    (project / subject.RECORD).write_text(json.dumps({**record, "built": False, "reason": "x"}))
    assert subject.program_patterns(project, ["f0", "f1"], ["rst_n", "se", "si", "a"]) == ([], None)


def _cycle(pins, period="'40ns'"):
    """pins: {name: (kind, value)}; kind I (force at 8 ns), C (pulse 0/P), O (strobe at 30 ns)."""
    found = []
    for name, (kind, value) in pins.items():
        if kind == "C":
            events = ([{"event": "U", "time": "'0ns'"}, {"event": "D", "time": "'20ns'"}] if value == "P"
                      else [{"event": "D", "time": "'0ns'"}])
        elif kind == "I":
            events = [{"event": "U" if value == "1" else "D", "time": "'8ns'"}]
        else:
            events = [{"event": value, "time": "'30ns'"}]
        found.append({"name": json.dumps(name), "events": events})
    return {"period": period, "pins": found}


def _reset_program(unload=("H", "L"), declare=True):
    """Chain f0 -> f1 -> so. Load f0=1, f1=0 (f1 first), four clock-idle cycles with rst_n low in
    two, then the unload: f1 (preset) then f0 (cleared)."""
    def cycle(clk, se, si, rst, so):
        return _cycle({"clk": ("C", clk), "se": ("I", se), "si": ("I", si), "rst_n": ("I", rst),
                       "a": ("I", "0"), "so": ("O", so)})
    cycles = [cycle("0", "1", "0", "1", "X"), cycle("P", "1", "1", "1", "X"), cycle("P", "1", "0", "1", "X"),
              cycle("0", "0", "0", "1", "X"), cycle("0", "0", "0", "0", "X"), cycle("0", "0", "0", "0", "X"),
              cycle("0", "0", "0", "1", "X"),
              cycle("0", "1", "0", "1", unload[0]), cycle("P", "1", "0", "1", unload[1]),
              cycle("P", "1", "0", "1", "X")]
    native = {"signals": [{"name": json.dumps(n), "role": "Out" if n == "so" else "In"}
                          for n in ("clk", "se", "si", "rst_n", "a", "so")],
              "scan_chains": [{"name": '"c0"', "scan_in": '"si"', "scan_out": '"so"', "length": 2,
                               "clocks": ['"clk"'], "cells": ['"f0"', '"f1"']}],
              "cycles": cycles}
    if declare:
        native["asynchronous_reset"] = {"signal": "rst_n", "active": 0}
    return native


def _reset_expected():
    frame = {"inputs": {"se": "0", "si": "0", "rst_n": "0", "a": "0"}, "outputs": {}}
    return [{"load": {"f0": "1", "f1": "0"}, "unload": {"f0": "L", "f1": "H"}, "frames": [frame]}]


def test_the_read_back_takes_a_declared_reset_with_the_clock_idle_as_the_capture():
    rebuilt = serial_scan_stil.rebuild(_reset_program(), CONTROLS)
    assert [len(pattern["frames"]) for pattern in rebuilt["patterns"]] == [1]
    assert serial_scan_stil.compare(_reset_expected(), rebuilt)["errors"] == 0
    wrong = serial_scan_stil.rebuild(_reset_program(unload=("L", "L")), CONTROLS)
    assert serial_scan_stil.compare(_reset_expected(), wrong)["errors"] == 1


def test_without_the_declaration_a_reset_pulse_is_no_capture_and_the_unload_is_a_chain_check():
    rebuilt = serial_scan_stil.rebuild(_reset_program(declare=False), CONTROLS)
    assert rebuilt["patterns"] == [] and rebuilt["chain_mismatches"] == 2
    bad = _reset_program()
    bad["asynchronous_reset"] = {"signal": "clk", "active": 0}
    with pytest.raises(ValueError, match="asynchronous reset"):
        serial_scan_stil.rebuild(bad, CONTROLS)


def _context(sdc_period="40.0"):
    from atpg_pattern_replay import NativeChain, Port, ReplayContext

    ports = tuple(Port(name, direction, 0, 0) for name, direction in (
        ("clk", "input"), ("se", "input"), ("si", "input"), ("rst_n", "input"), ("a", "input"),
        ("so", "output")))
    sdc = (f"create_clock -name core -period {sdc_period} [get_ports {{clk}}]\n"
           "set_input_delay 8.0 -clock [get_clocks {core}] -add_delay [get_ports {se si rst_n a}]\n"
           "set_output_delay 8.0 -clock [get_clocks {core}] [get_ports {so}]\n")
    return ReplayContext("chip", ports, NativeChain(("f0", "f1"), {}), CONTROLS, {"signal": "rst_n", "shift_value": 1},
                         float(sdc_period), (), sdc_text=sdc)


def _no_frame():
    from atpg_pattern_replay import Frame

    return (Frame((), ()),)


def _leading(tmp_path):
    project, _ = _program_project(tmp_path)
    return subject.program_patterns(project, ["f0", "f1"], serial_scan_stil.program_inputs(_context()))


def test_the_reset_pattern_follows_the_chain_test_in_the_writer_input(tmp_path):
    leading, _ = _leading(tmp_path)
    data, facts = serial_scan_stil.build_data(_context(), [], _no_frame(), 0, 0, leading=leading)
    records = [line for line in data.splitlines() if line[:1] in ("L", "F", "U")]
    assert records[4:] == ["L\t10", "F\t00011X", "F\t00001X", "F\t00001X", "F\t00011X", "U\tLH"]
    assert facts["leading_patterns"] == 1
    with pytest.raises(ValueError, match="shorter than the documented"):
        serial_scan_stil.build_data(_context("30.0"), [], _no_frame(), 0, 0, leading=leading)
    leading[0]["hold"]["release_margin_ns"] = 33.0      # 40 ns cycle, inputs at 8 ns: the next edge is 32 ns away
    with pytest.raises(ValueError, match="closer than the documented 33.0 ns"):
        serial_scan_stil.build_data(_context(), [], _no_frame(), 0, 0, leading=leading)


def test_the_documented_release_levels_name_pins_by_name_or_part(tmp_path):
    inputs = ["rst_n", "spi_cs_n", "spi_sclk", "spi_mosi", "scan_enable"]
    project = _docs(tmp_path, "Reset release occurs with CS high and SCLK low, at least 200 ns before any SPI "
                              "transaction. Drive rst_n low for 80 ns with CS high, then release it.\n")
    levels, margin, quotes = subject.documented_release(project, "rst_n", inputs)
    assert levels == {"spi_cs_n": "1", "spi_sclk": "0"} and margin is None and len(quotes) == 2
    project = _docs(tmp_path, "Reset release occurs with SPI high.\n")
    with pytest.raises(ValueError, match="several input pins"):
        subject.documented_release(project, "rst_n", inputs)
    project = _docs(tmp_path, "Reset release occurs with CS high. Release rst_n with CS low.\n")
    with pytest.raises(ValueError, match="both levels"):
        subject.documented_release(project, "rst_n", inputs)


def _scan_cli():
    writer, reader = shutil.which("openstil-write"), shutil.which("openstil-read")
    if not writer or not reader:
        return None
    probe = subprocess.run([reader, "--help"], capture_output=True, text=True)
    return (writer, reader) if "--expand" in probe.stdout else None


@pytest.mark.skipif(_scan_cli() is None, reason="OpenSTIL scan writer/expanding reader not on PATH")
def test_native_writer_and_reader_carry_the_reset_pattern_with_zero_mismatches(tmp_path):
    leading, reset = _leading(tmp_path)
    data, facts = serial_scan_stil.build_data(_context(), [], _no_frame(), 0, 0, leading=leading)
    (tmp_path / "scan.data").write_text(data)
    writer, _reader = _scan_cli()
    subprocess.run([writer, "--scan", "--input", tmp_path / "scan.data", "--output", tmp_path / "s.stil"],
                   check=True, capture_output=True)
    expected = subject.expected(leading, ["f0", "f1"], reset)
    report = serial_scan_stil.measure(expected, tmp_path / "s.stil", CONTROLS, tmp_path / "rb", model="stuck_at",
                                      chain_expected=facts["chain_patterns"] * facts["cells"], reset_pulse=reset)
    assert report["measured"] is True, report.get("reason")
    assert (report["errors"], report["reset_test_patterns"]) == (0, 1), report["mismatches"]
    expansion = json.loads((tmp_path / "rb/native_stil_expanded.json").read_text())
    assert expansion["asynchronous_reset"] == reset
    without = serial_scan_stil.measure(expected, tmp_path / "s.stil", CONTROLS, tmp_path / "rb2", model="stuck_at",
                                       chain_expected=facts["chain_patterns"] * facts["cells"])
    assert without["errors"] > 0


LIBERTY = """library (tiny) {
  cell (BUF) { pin (I) { direction : input; } pin (Z) { direction : output; function : "I"; } }
  cell (SDFFRN) {
    ff ("IQ", "IQN") { next_state : "((D&!SE)|(SE&SI))"; clocked_on : "CLK"; clear : "(!RN)"; }
    pin (D) { direction : input; } pin (SE) { direction : input; } pin (SI) { direction : input; }
    pin (CLK) { direction : input; } pin (RN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (SDFFSN) {
    ff ("IQ", "IQN") { next_state : "((D&!SE)|(SE&SI))"; clocked_on : "CLK"; preset : "(!SETN)"; }
    pin (D) { direction : input; } pin (SE) { direction : input; } pin (SI) { direction : input; }
    pin (CLK) { direction : input; } pin (SETN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (DFF) {
    ff ("IQ", "IQN") { next_state : "D"; clocked_on : "CLK"; }
    pin (D) { direction : input; } pin (CLK) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
}
"""


def test_the_liberty_reader_gives_the_same_answer_as_the_hand_models(tmp_path):
    pytest.importorskip("libparse")
    path = tmp_path / "tiny.lib"
    path.write_text(LIBERTY)
    models = subject.liberty_models([path])
    assert models["SDFFRN"]["state"]["clear"] == "(!RN)" and models["SDFFRN"]["state"]["vars"] == ("IQ", "IQN")
    assert models["SDFFSN"]["state"]["preset"] == "(!SETN)" and models["BUF"]["outputs"]["Z"]["function"] == "I"
    project = _docs(tmp_path, DOCS)
    record = subject.build(subject.decide(project, RESET, 40.0), project=project, netlist_text=NETLIST, top="chip", models=models,
                           cells=["f0", "f1"], inputs=["rst_n", "se", "si", "a"], clock="clk", controls=CONTROLS,
                           capture_level=0)
    assert record["patterns"][0]["unload"] == {"f0": "L", "f1": "H"}
