"""A documented asynchronous reset asserts at the bench time; only its release
gets the SDC input arrival (PWM4-DFT Step 98: a reset asserted 3 ns after a
clock edge was driven at 11 ns, too late for the outputs to settle before their
strobe, and one asserted late in the cycle was refused)."""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import _reset_input_semantics as SEMANTICS  # noqa: E402
import ate_pattern_gen as ATE  # noqa: E402
import ate_pattern_replay as REPLAY  # noqa: E402

_PORTS = [{"name": "clk", "direction": "input"}, {"name": "r", "direction": "input"},
          {"name": "y", "direction": "output"}]
_HEAD = '''$timescale 1ps $end
$scope module tb $end
$scope module dut $end
$var wire 1 c clk $end
$var wire 1 r r $end
$var wire 1 o y $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0c
{idle}r
1o
'''
_CLOCK = {5000: "1c", 10000: "0c", 15000: "1c", 20000: "0c", 25000: "1c", 30000: "0c"}
_LOW = {"r": {"asserted_level": "0", "sources": [{"file": "input/docs/design.md", "line": 3}]}}
_HIGH = {"r": {**_LOW["r"], "asserted_level": "1"}}


def _wave(changes, idle="1"):
    at = {t: [v] for t, v in _CLOCK.items()}
    for t, values in changes.items():
        at.setdefault(t, []).extend(values)
    return _HEAD.format(idle=idle) + "".join(f"#{t}\n" + "\n".join(v) + "\n" for t, v in sorted(at.items()))


def _pattern(tmp_path, changes, resets, arrival=8, idle="1"):
    """Rising edges at 5, 15, 25 ns; y compared 7 ns after each. Returns (header, wants, {time: r})."""
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.vec.gz", tmp_path / "c.sdc"
    wave.write_text(_wave(changes, idle))
    sdc.write_text("set_units -time ns\ncreate_clock -name core -period 10 [get_ports {clk}]\n"
                   + (f"set_input_delay {arrival} -clock [get_clocks {{core}}] [get_ports {{r}}]\n" if arrival else "")
                   + "set_output_delay 3 -clock [get_clocks {core}] [get_ports {y}]\n")
    doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc, asynchronous_resets=resets)
    if doc["status"] != "WROTE":
        return doc, None, None
    wants = {(e[0] + 1) // 2: e[3] for e in REPLAY.replay_events(doc, vec) if e[2] == "C"}
    level, driven = None, {}
    for line in gzip.decompress(vec.read_bytes()).decode().splitlines():
        t, drive = line.split()[:2]
        if drive.split("_")[1] != level:
            level = driven[int(t)] = drive.split("_")[1]
    return doc, wants, driven


#: asserted 1 ns after the edge at 5 ns, released 1 ns after the edge at 15 ns.
_PULSE = {6000: ["0r", "0o"], 16000: ["1r"]}


def test_the_assertion_stays_and_the_release_moves(tmp_path):
    doc, wants, driven = _pattern(tmp_path, _PULSE, _LOW)
    assert driven == {0: "1", 6000: "0", 24000: "1"}
    assert wants == {12000: "0", 22000: "0", 32000: "0"}
    assert doc["input_arrival"]["ports"]["r"] == {"ns": "8", "trace_units": 8000, "asynchronous_reset": {
        "asserted_level": "0", "sources": _LOW["r"]["sources"],
        "assertion": "bench time, no arrival", "release": "declared arrival"}}
    # Negative control: a device whose reset does not clear the output.
    assert [t for t, want in wants.items() if want != "1"] == [12000, 22000, 32000]


def test_an_active_high_reset_asserts_on_its_own_level(tmp_path):
    _doc, _wants, driven = _pattern(tmp_path, {6000: ["1r", "0o"], 16000: ["0r"]}, _HIGH, idle="0")
    assert driven == {0: "0", 6000: "1", 24000: "0"}


@pytest.mark.parametrize("resets", [None, {}])
def test_an_undeclared_reset_moves_on_both_edges_as_before(tmp_path, resets):
    doc, _wants, driven = _pattern(tmp_path, _PULSE, resets)
    assert driven == {0: "1", 14000: "0", 24000: "1"}
    assert doc["input_arrival"]["ports"]["r"] == {"ns": "8", "trace_units": 8000}


def test_an_arrival_that_crosses_a_clock_edge_is_still_refused(tmp_path):
    late_assertion = {12000: ["0r", "0o"]}
    assert _pattern(tmp_path, late_assertion, _LOW)[2] == {0: "1", 12000: "0"}
    assert "reaches the next clock edge" in _pattern(tmp_path, late_assertion, None)[0]["reason"]
    late_release = {6000: ["0r", "0o"], 18000: ["1r"]}
    assert "reaches the next clock edge" in _pattern(tmp_path, late_release, _LOW)[0]["reason"]


def test_an_assertion_launched_by_the_clock_edge_keeps_its_arrival(tmp_path):
    assert _pattern(tmp_path, {15000: ["0r", "0o"]}, _LOW)[2] == {0: "1", 23000: "0"}


def test_an_assertion_before_the_release_is_driven_is_refused(tmp_path):
    changes = {6000: ["0r", "0o"], 16000: ["1r"], 18000: ["0r"]}
    assert "narrower" in _pattern(tmp_path, changes, _LOW)[0]["reason"]


def test_a_release_without_a_declared_arrival_is_still_refused(tmp_path):
    assert "without one declared SDC input arrival" in _pattern(tmp_path, _PULSE, _LOW, arrival=None)[0]["reason"]


def _project(tmp_path, description, *, timing_class="reset", pad_ring=False, record=None):
    """A project whose L9 reset record is written by Phase 1's own reader of `description`."""
    text = f"# Ports\n\n| r | input | 1 | reset | {description} |\n"
    file = "input/docs/design.md"
    port = {"name": "r", "direction": "input", "width": 1, "timing_class": timing_class,
            "timing_class_sources": [{"file": file, "line": 3}]}
    semantics = SEMANTICS.reset_semantics("r", text)
    reset = {"name": "r", "polarity": semantics.get("polarity", "active_low"), "sync": semantics.get("sync", "unknown"),
             "semantic_provenance": SEMANTICS.reset_semantic_provenance("r", {file: text}), **(record or {})}
    clock = {"name": "clk", "direction": "input", "width": 1, "timing_class": "clock",
             "timing_class_sources": [{"file": file, "line": 2}]}
    ports = [clock, port, {"name": "y", "direction": "output", "width": 1}]
    docs, project = tmp_path / "phase1/generated_docs", tmp_path
    docs.mkdir(parents=True)
    (tmp_path / "input").mkdir()
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps(
        {"top_module": "dut", "top_ports": ports, "resets": [reset], "reset_domains": [reset]}))
    if pad_ring:        # the published chip interface carries the port rows only
        chip = tmp_path / "work/flow/chip"
        chip.mkdir(parents=True)
        (chip / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "chip", "top_ports": ports}))
    wave = tmp_path / "w.vcd"
    wave.write_text(_wave(_PULSE))
    return project, {"full_stack_top": {"module": "chip" if pad_ring else "dut", "pad_ring": pad_ring},
                     "dut_ports": _PORTS}, wave, "tb/dut"


@pytest.mark.parametrize("pad_ring", [False, True])
@pytest.mark.parametrize("words, level", [("Active-low asynchronous reset.", "0"),
                                          ("Active-high asynchronous reset.", "1")])
def test_the_declaration_comes_from_the_documents(tmp_path, words, level, pad_ring):
    assert ATE.declared_asynchronous_resets(*_project(tmp_path, words, pad_ring=pad_ring)) == {
        "r": {"asserted_level": level, "sources": [{"file": "input/docs/design.md", "line": 3}]}}


@pytest.mark.parametrize("words", ["Active-low synchronous reset.", "Active-low reset.", "Asynchronous reset.", "Reset."])
def test_a_synchronous_or_incomplete_declaration_keeps_the_arrival(tmp_path, words):
    assert ATE.declared_asynchronous_resets(*_project(tmp_path, words)) == {}


@pytest.mark.parametrize("change", [
    {"timing_class": "synchronous"},
    {"record": {"name": "other"}},
    {"record": {"semantic_provenance": {}}},
    {"record": {"semantic_provenance": {
        "sync": {"kind": "explicit", "basis": [{"file": "input/docs/other.md", "line": 9}]},
        "polarity": {"kind": "explicit", "basis": [{"file": "input/docs/design.md", "line": 3}]}}}},
    {"record": {"semantic_provenance": {
        "sync": {"kind": "explicit", "basis": [{"file": "input/docs/design.md", "line": 3}]},
        "polarity": {"kind": "convention", "rule": "reset_port_name_polarity"}}}}])
def test_a_record_that_does_not_belong_to_the_port_or_is_not_explicit_declares_nothing(tmp_path, change):
    assert ATE.declared_asynchronous_resets(*_project(tmp_path, "Active-low asynchronous reset.", **change)) == {}
