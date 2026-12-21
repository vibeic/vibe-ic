"""Serial scan-protocol STIL: SDC timing, read-back reconstruction and the native CLI round trip."""
import copy
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import serial_scan_stil as subject
from sdc_constraints import bench_input_timing

CONTROLS = {"clock": "clk", "scan_enable": "se", "scan_in": "si", "scan_out": "so"}
PAIRS = [("q0", "q0", "\\q0.d"), ("q1", "q1", "\\q1.d")]


def test_transition_export_selects_original_loc_models_only_when_requested(tmp_path, monkeypatch):
    import atpg_pattern_replay as replay

    original = {"native_two_pattern_models": {"models": ["one", "two", "three"]}}
    monkeypatch.setattr(replay, "_context", lambda *_: SimpleNamespace(controls=CONTROLS))
    monkeypatch.setattr(subject, "scan_enable_level", lambda *_: 1)
    monkeypatch.setattr(replay, "_two_pattern_vectors",
                        lambda _, __, metadata: (metadata["models"], (), 0, 0))
    monkeypatch.setattr(subject, "expected_two_pattern", lambda _, __, meta: meta["models"])
    monkeypatch.setattr(subject, "build_data", lambda _, rows, *a, **kw: (
        " ".join(rows), {"chain_patterns": 2, "cells": 2, "parametric_statements": []}))
    monkeypatch.setattr(subject, "_write", lambda directory, name, data: data)

    def measure(expected, data, *args, **kwargs):
        assert data.split() == expected
        assert kwargs["chain_expected"] == 4
        assert kwargs["pattern_ids"] == ((1, 3) if expected == ["one", "three"] else None)
        return {"vectors": len(expected)}

    monkeypatch.setattr(subject, "measure", measure)
    kwargs = dict(state={}, config={}, model="transition", report=original)
    before = subject.export(tmp_path, tmp_path, **kwargs)
    selected = subject.export(tmp_path, tmp_path, pattern_ids=(1, 3), **kwargs)
    assert before == subject.export(tmp_path, tmp_path, pattern_ids=None, **kwargs)
    assert before[0][0] == "one two three" and selected[0][0] == "one three"
    assert selected[0][1] == {"vectors": 2}
    for invalid in ((), (3, 1), (2, 2), (4,)):
        with pytest.raises(ValueError, match="LOC IDs"):
            subject.export(tmp_path, tmp_path, pattern_ids=invalid, **kwargs)


def _port(name, output=False):
    return {"name": name, "from": 0, "to": 0, "ordinal": 0, "polarity": "output" if output else "input"}


def _document(a=1, q0=1, q1=0, z=1, so=0, d0=0, d1=1):
    golden = z | so << 1 | d0 << 2 | d1 << 3
    return {"inputs": [_port("a"), _port("q0"), _port("q1")],
            "outputs": [_port("z", True), _port("so", True), _port("\\q0.d", True), _port("\\q1.d", True)],
            "coverageList": [{"vector": [["+", a], ["+", q0], ["+", q1]],
                              "goldenOutput": format(golden, "x"), "coverage": {"sa0": [], "sa1": []}}]}


def _cycle(clk, se, si, a, z, so):
    def force(value):
        return [{"event": "U" if value == "1" else "D", "time": "'2ns'"}]
    def strobe(value):
        return [{"event": value, "time": "'8ns'"}]
    clock = ([{"event": "U", "time": "'0ns'"}, {"event": "D", "time": "'5ns'"}] if clk == "P"
             else [{"event": "D", "time": "'0ns'"}])
    pins = {"clk": (clk, clock), "se": (se, force(se)), "si": (si, force(si)), "a": (a, force(a)),
            "z": (z, strobe(z)), "so": (so, strobe(so))}
    return {"period": "'10ns'", "pins": [{"name": json.dumps(name), "wfc": wfc, "events": events}
                                         for name, (wfc, events) in pins.items()]}


def _native(cells=("q0", "q1"), load=("1", "0"), pi="1", po=("H", "L"), unload=("L", "H")):
    """One pattern, chain q0 -> q1 -> so, written as the evaluator reports it."""
    cycles = [_cycle("0", "1", "0", "0", "X", "X"),
              _cycle("0", "1", load[1], "0", "X", "X"),      # pre-shift: cell next to so first
              _cycle("P", "1", load[0], "0", "X", "X"),
              _cycle("P", "1", load[0], "0", "X", "X"),      # post-shift edge
              _cycle("0", "0", "0", pi, po[0], po[1]),       # capture frame: outputs before the edge
              _cycle("P", "0", "0", pi, "X", "X"),           # capture edge
              _cycle("0", "1", "0", "0", "X", unload[1]),    # unload: q1 observed first
              _cycle("P", "1", "0", "0", "X", unload[0]),
              _cycle("P", "1", "0", "0", "X", "X")]
    return {"signals": [{"name": json.dumps(n), "role": "Out" if n in ("z", "so") else "In"}
                        for n in ("clk", "se", "si", "a", "z", "so")],
            "scan_chains": [{"name": '"c0"', "scan_in": '"si"', "scan_out": '"so"', "length": len(cells),
                             "clocks": ['"clk"'], "cells": [json.dumps(c) for c in cells]}],
            "cycles": cycles}


def _check(document, native, **kwargs):
    return subject.compare(subject.expected_stuck_at(document, PAIRS), subject.rebuild(native, CONTROLS), **kwargs)


def test_every_flop_is_rebuilt_from_the_native_cycles():
    result = _check(_document(), _native())
    assert result["errors"] == 0, result["mismatches"]
    assert (result["vectors"], result["readback_patterns"], result["scan_cells"]) == (1, 1, 2)


@pytest.mark.parametrize("native, kind", [
    (_native(unload=("H", "H")), "unload"),
    (_native(load=("0", "0")), "load"),
    (_native(pi="0"), "input"),
    (_native(po=("L", "L")), "output"),
    (_native(cells=("q1", "q0")), "load"),
])
def test_a_wrong_native_value_or_order_is_a_mismatch(native, kind):
    result = _check(_document(), native)
    assert result["errors"] > 0
    assert any(item["kind"].endswith(kind) for item in result["mismatches"])


def test_a_missing_capture_is_counted_not_filled():
    native = _native()
    native["cycles"] = native["cycles"][:5]
    result = _check(_document(), native)
    assert result["readback_patterns"] == 0 and result["errors"] >= 1


def test_a_second_capture_edge_is_a_second_frame_and_iddq_points_are_counted():
    native = _native()
    cycles = native["cycles"]
    # launch frame strobes, then the launch edge with its own strobes, then the capture edge
    native["cycles"] = cycles[:5] + [_cycle("P", "0", "0", "1", "L", "H")] + cycles[5:]
    native["cycles"].insert(5, {"iddq": True})
    rebuilt = subject.rebuild(native, CONTROLS)
    assert [len(p["frames"]) for p in rebuilt["patterns"]] == [2]
    assert rebuilt["iddq_patterns"] == [0]
    frames = rebuilt["patterns"][0]["frames"]
    assert frames[1]["outputs"] == {"z": {"L"}, "so": {"H"}}
    expected = subject.expected_stuck_at(_document(), PAIRS)
    expected[0]["frames"].append({"inputs": {"a": "1"}, "outputs": {"z": "L", "so": "H"}})
    assert subject.compare(expected, rebuilt, iddq_expected=1)["errors"] == 0
    assert subject.compare(expected, rebuilt, iddq_expected=0)["errors"] == 1


def test_timed_bench_transcribes_every_native_event_at_its_time(tmp_path):
    from atpg_pattern_replay import Port

    ports = tuple(Port(n, d, 0, 0) for n, d in (("clk", "input"), ("se", "input"), ("si", "input"),
                                                  ("a", "input"), ("z", "output"), ("so", "output")))
    bench, facts = subject.timed_bench(_native(), "chip", ports, {}, tmp_path / "events.hex")
    rows = (tmp_path / "events.hex").read_text().split()
    waits = (tmp_path / "events.waits").read_text().split()
    assert facts["rows"] == len(rows) == len(waits)
    assert facts["checks"] == 4
    assert sum(int(wait, 16) for wait in waits) == (8 * 10 + 8) * 1000  # ps; last strobe of the ninth cycle
    pins = facts["pins"]
    first_strobe = next(int(word, 16) for word in rows if (int(word, 16) >> 4 * pins["so"]) & 15 in (3, 4))
    assert (first_strobe >> 4 * pins["so"]) & 15 == 3   # the first L/H strobe on so: the capture-frame L
    assert "chip dut(" in bench and "check(so," in bench and "ORACLE_TB_DONE" in bench


@pytest.mark.parametrize("summary, extra, status", [
    ("STIL_TIMED_REPLAY rows=2 checks=2 errors=0", "", "PASS"),
    ("STIL_TIMED_REPLAY rows=2 checks=0 errors=0", "", "NOT_MEASURED"),
    ("STIL_TIMED_REPLAY rows=2 checks=1 errors=0", "", "NOT_MEASURED"),
    ("STIL_TIMED_REPLAY rows=2 checks=2 errors=NaN", "", "NOT_MEASURED"),
    ("STIL_TIMED_REPLAY rows=2 checks=2 errors=0suffix", "", "NOT_MEASURED"),
    ("STIL_TIMED_REPLAY rows=2 checks=2 errors=0\nSTIL_TIMED_REPLAY rows=2 checks=2 errors=0", "", "NOT_MEASURED"),
    ("", "STIL_REPLAY_MISMATCH row=1 pin=0 expected=1 actual=0 time=1000", "FAIL"),
    ("STIL_TIMED_REPLAY rows=2 checks=1 errors=1", "", "FAIL"),
])
def test_timed_replay_requires_every_native_compare(tmp_path, monkeypatch, summary, extra, status):
    from flow_native_adapters import Commands

    netlist = tmp_path / "chip.v"
    netlist.write_text("module chip (); endmodule\n")
    sdf = tmp_path / "chip.sdf"
    sdf.write_text("(DELAYFILE)\n")
    expanded = tmp_path / "expanded.json"
    expanded.write_text("{}")
    monkeypatch.setattr(shutil, "which", lambda name: name)
    monkeypatch.setattr(subject, "timed_bench",
                        lambda *args: ("module stil_timed_replay_tb; endmodule\n",
                                       {"rows": 2, "checks": 2, "duration_ns": 2}))

    def run(commands, argv, *args, **kwargs):
        transcript = ("SDF INFO: x.sdf:1: Putting delay: 1.000000 for index 0\n"
                      + summary + "\n" + extra + "\n") if argv[0] == "vvp" else ""
        return SimpleNamespace(returncode=0, stdout=transcript, stderr="")

    monkeypatch.setattr(Commands, "run", run)
    result = subject.timed_replay(tmp_path, tmp_path / "native", expanded,
        state={"nl": str(netlist), "sdf": {"nom_tt": str(sdf)}},
        config={"DESIGN_NAME": "chip"}, context=SimpleNamespace(ports=[], chain=SimpleNamespace(supplies={})))
    assert [row["status"] for row in result["native_steps"]] == [status]
    assert result["metrics"].get("stil_timed_replay_errors") == {"PASS": 0, "FAIL": 1}.get(status)


@pytest.mark.parametrize("change", ["race", "missing_pin", "two_chains", "wrong_scan_in"])
def test_ambiguous_native_data_is_refused(change):
    native = _native()
    if change == "race":
        native["cycles"][2]["pins"][2]["events"][0]["time"] = "'0ns'"
    elif change == "missing_pin":
        native["cycles"][3]["pins"].pop()
    elif change == "two_chains":
        native["scan_chains"].append(copy.deepcopy(native["scan_chains"][0]))
    else:
        native["scan_chains"][0]["scan_in"] = '"a"'
    with pytest.raises(ValueError):
        _check(_document(), native)


SDC = """create_clock -name core -period 24.0000 [get_ports {clk}]
set_input_delay 4.8000 -clock [get_clocks {core}] -add_delay [get_ports {a}]
set_input_delay 3.0 -clock [get_clocks {core}] -add_delay [get_ports {x[1]}]
set_input_delay 1.0 -clock [get_clocks {core}] -min -add_delay [get_ports {a}]
"""


def test_tester_timing_comes_from_the_sdc_clock_and_latest_input_delay():
    timing = bench_input_timing(SDC, ["a", "x[1]"], "clk", 99)
    assert (timing["clock_period_ns"], timing["rise_ns"], timing["fall_ns"], timing["input_arrival_ns"]) == (
        24.0, 0.0, 12.0, 4.8)
    waved = SDC.replace("-period 24.0000", "-period 24.0000 -waveform {6 18}")
    assert bench_input_timing(waved, ["x[1]"], "clk", 24)["input_arrival_ns"] == 9.0


@pytest.mark.parametrize("sdc, inputs", [
    (SDC, ["a", "unconstrained"]),
    (SDC.replace("-add_delay [get_ports {a}]\n", "-clock_fall -add_delay [get_ports {a}]\n", 1), ["a"]),
    (SDC.replace("create_clock", "#"), ["a"]),
])
def test_missing_or_unsupported_sdc_timing_is_not_guessed(sdc, inputs):
    with pytest.raises(ValueError):
        bench_input_timing(sdc, inputs, "clk", 24)


def _scan_cli():
    writer, reader = shutil.which("openstil-write"), shutil.which("openstil-read")
    if not writer or not reader:
        return None
    probe = subprocess.run([reader, "--help"], capture_output=True, text=True)
    return (writer, reader) if "--expand" in probe.stdout else None


@pytest.mark.skipif(_scan_cli() is None, reason="OpenSTIL scan writer/expanding reader not on PATH")
def test_native_writer_and_reader_round_trip_through_the_plugin_comparison(tmp_path):
    from atpg_pattern_replay import NativeChain, Port, ReplayContext

    ports = tuple(Port(name, direction, 0, 0) for name, direction in (
        ("clk", "input"), ("se", "input"), ("si", "input"), ("a", "input"), ("rst", "input"),
        ("z", "output"), ("so", "output")))
    context = ReplayContext("chip", ports, NativeChain(("q0", "q1"), {}),
                            CONTROLS, {"signal": "rst", "shift_value": 0}, 24.0, (),
                            sdc_text=SDC.replace("{a}]", "{a se si rst}]").replace("{clk}", "{clk}") +
                            "set_output_delay 4.8 -clock [get_clocks {core}] [get_ports {z so}]\n")
    document = _document()
    document["inputs"].append(_port("rst"))
    document["coverageList"][0]["vector"].append(["+", 0])
    from atpg_pattern_replay import Frame, _vectors
    rows, drive, observe, state_offset, width = _vectors(document, ports, context.chain, CONTROLS,
                                                         PAIRS, ("se=0", "si=0"))
    data, facts = subject.build_data(context, rows, (Frame(drive, observe),), state_offset, width)
    assert (facts["patterns"], facts["cells"], facts["strobe_ns"]) == (1, 2, 19.2)
    (tmp_path / "scan.data").write_text(data)
    writer, reader = _scan_cli()
    subprocess.run([writer, "--scan", "--input", tmp_path / "scan.data", "--output", tmp_path / "s.stil"],
                   check=True, capture_output=True)
    subprocess.run([reader, "--expand", "--input", tmp_path / "s.stil", "--output", tmp_path / "s.json"],
                   check=True, capture_output=True)
    native = json.loads((tmp_path / "s.json").read_text())
    assert facts["chain_patterns"] == 2
    clean = _check(document, native, chain_expected=4)
    assert (clean["errors"], clean["chain_test_strobes"]) == (0, 4)
    assert _check(document, native)["errors"] == 4  # chain strobes are counted, never dropped
    text = (tmp_path / "s.stil").read_text()
    corrupt = tmp_path / "c.stil"
    import re
    last = list(re.finditer(r'"so"=([LHX]+);', text))[-1]
    flipped = {"L": "H", "H": "L"}[last[1][0]]
    corrupt.write_text(text[:last.start(1)] + flipped + text[last.start(1) + 1:])
    assert text != corrupt.read_text()
    subprocess.run([reader, "--expand", "--input", corrupt, "--output", tmp_path / "c.json"],
                   check=True, capture_output=True)
    assert _check(document, json.loads((tmp_path / "c.json").read_text()), chain_expected=4)["errors"] == 1
    text = (tmp_path / "s.stil").read_text()
    start = text.index("Pattern ")
    second = list(re.finditer(r'"so"=([LHX]+);', text[start:]))[1]  # observes the first chain pattern
    at = start + second.start(1)
    broken = tmp_path / "chain.stil"
    broken.write_text(text[:at] + {"L": "H", "H": "L"}[text[at]] + text[at + 1:])
    subprocess.run([reader, "--expand", "--input", broken, "--output", tmp_path / "b.json"],
                   check=True, capture_output=True)
    result = _check(document, json.loads((tmp_path / "b.json").read_text()), chain_expected=4)
    assert (result["errors"], result["chain_test_mismatches"]) == (1, 1)


def _chain_context(cells):
    from atpg_pattern_replay import NativeChain, Port, ReplayContext

    ports = tuple(Port(name, direction, 0, 0) for name, direction in (
        ("clk", "input"), ("se", "input"), ("si", "input"), ("a", "input"), ("rst", "input"),
        ("z", "output"), ("so", "output")))
    return ReplayContext("chip", ports, NativeChain(tuple(cells), {}), CONTROLS,
                         {"signal": "rst", "shift_value": 0}, 24.0, (),
                         sdc_text=SDC.replace("{a}]", "{a se si rst}]")
                         + "set_output_delay 4.8 -clock [get_clocks {core}] [get_ports {z so}]\n")


def _strobed_chain(data, count, late=None):
    """(strobes, mismatches) of the chain test lines on a behavioural chain, one entry per tester
    cycle: load_unload as the native writer expands it (scan-in set and scan-out strobed in a cycle
    without a clock edge, then the edge) and F lines as written. `late` = (cell, value): that
    cell's scan-in pin takes `value` one and a half periods late."""
    lines = [line.split("\t") for line in data.splitlines() if line[:2] in ("L\t", "U\t", "F\t")]
    cycles, unload = [], None      # (clock edge, scan-in or None to hold, scan-out strobe)
    for line in lines + [["L", "0" * count]]:
        if line[0] == "U":
            unload = line[1]
        elif line[0] == "L":
            for index in range(count):
                cycles += [(False, line[1][count - 1 - index], unload[count - 1 - index] if unload else "X"),
                           (True, None, "X")]
            unload = None
        else:
            flag, enable, drive, _, _, other, strobe = line[1]
            assert enable == "1" and other == "X"      # scan enable held, only scan-out strobed
            cycles.append((flag == "P", drive, strobe))
    state, scan_in, history, strobes, wrong = [None] * count, None, [], 0, 0
    for edge, drive, strobe in cycles:
        if edge:
            taken = list(history[-1])
            if late and len(history) > 1 and taken[late[0]] == late[1]:
                # A change made one cycle before the edge has not arrived; one made two cycles before has.
                taken[late[0]] = history[-2][late[0]]
            state = taken
        scan_in = drive if drive is not None else scan_in
        history.append([scan_in, *state[:-1]])
        if strobe != "X":
            strobes += 1
            wrong += state[-1] != {"L": "0", "H": "1"}[strobe]
    return strobes, wrong


def test_only_the_at_speed_chain_test_sees_a_scan_path_one_and_a_half_periods_late():
    count = 7
    context = _chain_context(f"q{index}" for index in range(count))
    frames = (SimpleNamespace(drive=(), observe=()),)
    slow, facts = subject.build_data(context, (), frames, 0, 0)
    assert facts["chain_patterns"] == 2 and "\nF\t" not in slow
    assert _strobed_chain(slow, count) == (2 * count, 0)
    fast, facts = subject.build_data(context, (), frames, 0, 0, chain_at_speed=True)
    assert facts["chain_patterns"] == 4
    assert _strobed_chain(fast, count) == (4 * count, 0)
    for late in ((cell, value) for cell in range(count) for value in "01"):
        # Only the first cell, whose scan-in the tester changes one cycle before the edge, shows it there.
        assert (_strobed_chain(slow, count, late)[1] > 0) == (late[0] == 0), late
        assert _strobed_chain(fast, count, late)[1] > 0, late


@pytest.mark.skipif(_scan_cli() is None, reason="OpenSTIL scan writer/expanding reader not on PATH")
def test_native_tools_carry_the_at_speed_chain_test_at_one_bit_per_period(tmp_path):
    cells = [f"q{index}" for index in range(5)]
    context = _chain_context(cells)
    data, facts = subject.build_data(context, (), (SimpleNamespace(drive=(), observe=()),), 0, 0,
                                     chain_at_speed=True)
    (tmp_path / "scan.data").write_text(data)
    writer, reader = _scan_cli()

    def rebuilt(source, name):
        subprocess.run([writer, "--scan", "--input", source, "--output", tmp_path / f"{name}.stil"],
                       check=True, capture_output=True)
        subprocess.run([reader, "--expand", "--input", tmp_path / f"{name}.stil", "--output", tmp_path / f"{name}.json"],
                       check=True, capture_output=True)
        native = json.loads((tmp_path / f"{name}.json").read_text())
        edges = [any(pin["name"] == '"clk"' and pin["wfc"] == "P" for pin in cycle["pins"])
                 for cycle in native["cycles"]]
        return subject.rebuild(native, CONTROLS), max(len(run) for run in "".join("P" if e else " " for e in edges).split())

    clean, consecutive = rebuilt(tmp_path / "scan.data", "s")
    assert consecutive >= len(cells)
    assert (clean["chain_checks"], clean["chain_mismatches"], clean["extra_strobes"]) == (
        facts["chain_patterns"] * len(cells), 0, [])
    lines = data.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("F\tP") and line[-1] in "LH")
    lines[at] = lines[at][:-1] + {"L": "H", "H": "L"}[lines[at][-1]]
    (tmp_path / "bad.data").write_text("\n".join(lines) + "\n")
    assert rebuilt(tmp_path / "bad.data", "bad")[0]["chain_mismatches"] == 1


def _tools(tmp_path, monkeypatch, capable):
    folder = tmp_path / "bin"
    folder.mkdir()
    writer = ('echo "openstil-write: Cannot open input data" >&2; exit 1' if capable else
              'echo "openstil-write: Usage: openstil-write --input DATA --output STIL" >&2; exit 1')
    reader = ('echo "Usage: openstil-read --input FILE.stil --output FILE.json"; '
              + ('echo "       openstil-read --expand --input FILE.stil --output FILE.json"' if capable else "true"))
    for name, body in (("openstil-write", writer), ("openstil-read", reader)):
        (folder / name).write_text("#!/bin/sh\n" + body + "\n")
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ["PATH"])


def test_a_writer_without_the_scan_mode_leaves_the_row_as_it_was(tmp_path, monkeypatch):
    import flow_atpg
    _tools(tmp_path, monkeypatch, capable=False)
    monkeypatch.setattr(subject, "export", lambda *a, **k: pytest.fail("no export without the tool's scan mode"))
    detail, steps = flow_atpg._serial_stil(tmp_path, tmp_path, state={}, config={})
    assert steps == [] and "has no scan-protocol mode" in detail


def test_a_capable_writer_whose_export_fails_decides_the_row_as_not_measured(tmp_path, monkeypatch):
    import flow_atpg
    _tools(tmp_path, monkeypatch, capable=True)
    def refused(*args, **kwargs):
        raise ValueError("native serial STIL writer unavailable or refused the patterns")
    monkeypatch.setattr(subject, "export", refused)
    detail, steps = flow_atpg._serial_stil(tmp_path, tmp_path, state={}, config={})
    assert [step["status"] for step in steps] == ["NOT_MEASURED"]
    assert "refused the patterns" in steps[0]["detail"]


def test_our_own_errors_are_not_reported_as_a_missing_file(tmp_path, monkeypatch):
    import flow_atpg
    _tools(tmp_path, monkeypatch, capable=True)
    def broken(*args, **kwargs):
        raise KeyError("scan_out")
    monkeypatch.setattr(subject, "export", broken)
    with pytest.raises(KeyError):
        flow_atpg._serial_stil(tmp_path, tmp_path, state={}, config={})


def test_a_read_back_mismatch_fails_the_row(tmp_path, monkeypatch):
    import flow_atpg
    _tools(tmp_path, monkeypatch, capable=True)
    readback = {"measured": True, "errors": 2, "chain_test_strobes": 4, "chain_test_mismatches": 0,
                "iddq_points": 0, "tester_cycles": 10, "test_time_ns": 240.0}
    facts = {"chain_patterns": 2, "patterns": 1, "cells": 2, "frames": 1, "period_ns": 24.0}
    monkeypatch.setattr(subject, "export", lambda *a, **k: [(tmp_path / "s.stil", readback, facts)])
    _, steps = flow_atpg._serial_stil(tmp_path, tmp_path, state={}, config={})
    assert [(step["status"], step["exit_code"]) for step in steps] == [("FAIL", 1)]


@pytest.mark.parametrize("damage", ["pin", "conflicting-pin", "reverse-conflicting-pin",
                                    "event", "event-and-fail"])
def test_duplicate_pin_records_or_events_fail_readback(damage):
    failing_output = damage in ("conflicting-pin", "reverse-conflicting-pin", "event-and-fail")
    native = _native(po=("L", "L")) if failing_output else _native()
    pins = native["cycles"][4]["pins"]
    if damage.endswith("pin"):
        passing_pin = copy.deepcopy(_native()["cycles"][4]["pins"][-2])
        if damage == "reverse-conflicting-pin":
            pins.insert(0, passing_pin)
        else:
            pins.append(passing_pin)
    else:
        pin = pins[-1] if failing_output else pins[-2]
        pin["events"].append(copy.deepcopy(pin["events"][0]))

    result = _check(_document(), native)
    assert result["duplicate_pin_records_or_events"] == 1
    assert result["errors"] >= 1
    if failing_output:
        assert any(item["kind"] == "frame0_output" for item in result["mismatches"])


def _compact(native):
    table = []
    indices = []
    for cycle in native["cycles"]:
        if cycle not in table:
            table.append(cycle)
        indices.append(table.index(cycle))
    return {**native, "cycle_table": table, "cycles": indices}


@pytest.mark.parametrize("damage", ["missing", "empty", "nan", "truncated", "duplicate-key",
                                    "missing-table", "bad-index", "stale"])
def test_compact_measure_requires_current_complete_native_output(tmp_path, monkeypatch, damage):
    from flow_native_adapters import Commands

    decoded = tmp_path / "native_stil_expanded.json"
    compact = _compact(_native())
    valid = json.dumps(compact)
    if damage == "stale":
        decoded.write_text(valid)
    broken = {
        "missing": None, "empty": "", "nan": json.dumps({**compact, "cycles": [float("nan")]}),
        "truncated": valid[:-1], "duplicate-key": valid[:-1] + ', "cycles": [0]}',
        "missing-table": json.dumps(_native()), "bad-index": json.dumps({**compact, "cycles": [-1]}),
        "stale": None,
    }[damage]

    def run(self, argv):
        if argv[1] == "--help":
            return subprocess.CompletedProcess(argv, 0, "Usage: openstil-read --expand-compact --input")
        assert argv[1] == "--expand-compact"
        assert not decoded.exists()
        if broken is not None:
            decoded.write_text(broken)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subject.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(Commands, "run", run)
    result = subject.measure(subject.expected_stuck_at(_document(), PAIRS), tmp_path / "test.stil",
                             CONTROLS, tmp_path, model="stuck_at")
    assert not result["measured"]
    assert "errors" not in result


@pytest.mark.parametrize("case", ["clean", "short", "short-and-failing", "foreign-instance", "foreign-pattern"])
def test_compact_readback_keeps_the_existing_mismatch_count(tmp_path, case):
    from native_stil_readback import read_expanded

    native = _native(cells=("r0", "r1")) if case == "foreign-instance" else _native()
    if case in ("foreign-pattern", "short-and-failing"):
        native["cycles"][4] = _native(po=("L", "L"))["cycles"][4]
    if case in ("short", "short-and-failing"):
        del native["cycles"][7]
    path = tmp_path / "compact.json"
    path.write_text(json.dumps(_compact(native)))
    flat = _check(_document(), native)
    assert _check(_document(), read_expanded(path, compact_required=True)) == flat
    assert (flat["errors"] == 0) == (case == "clean")
    if case == "short-and-failing":
        assert any(item["kind"] == "frame0_output" for item in flat["mismatches"])


@pytest.mark.parametrize("damage", ["pin", "conflicting-pin", "reverse-conflicting-pin",
                                    "event", "event-and-fail"])
def test_compact_duplicate_pin_records_or_events_fail_readback(tmp_path, damage):
    failing_output = damage in ("conflicting-pin", "reverse-conflicting-pin", "event-and-fail")
    native = _native(po=("L", "L")) if failing_output else _native()
    pins = native["cycles"][4]["pins"]
    if damage.endswith("pin"):
        passing_pin = copy.deepcopy(_native()["cycles"][4]["pins"][-2])
        if damage == "reverse-conflicting-pin":
            pins.insert(0, passing_pin)
        else:
            pins.append(passing_pin)
    else:
        pin = pins[-1] if failing_output else pins[-2]
        pin["events"].append(copy.deepcopy(pin["events"][0]))

    from native_stil_readback import read_expanded

    path = tmp_path / "compact.json"
    path.write_text(json.dumps(_compact(native)))
    result = _check(_document(), read_expanded(path, compact_required=True))
    assert result["duplicate_pin_records_or_events"] == 1
    assert result["errors"] >= 1
    if failing_output:
        assert any(item["kind"] == "frame0_output" for item in result["mismatches"])
