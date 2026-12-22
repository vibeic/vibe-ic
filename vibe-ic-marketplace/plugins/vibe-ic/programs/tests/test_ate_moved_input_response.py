"""An output change that answers a moved input edge is not expected before the
tester drives that edge (PWM4-DFT Step 98: reset asserted between two clock
edges, moved 8 ns by its SDC arrival, and the strobe 2 ns after the bench's own
reset time expected the cleared outputs of a device still out of reset)."""
from __future__ import annotations

import gzip
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ate_pattern_gen as ATE  # noqa: E402
import ate_pattern_replay as REPLAY  # noqa: E402

_PORTS = [{"name": n, "direction": d} for n, d in
          (("clk", "input"), ("rst_n", "input"), ("b", "input"), ("y", "output"))]
_HEAD = '''$timescale 1ps $end
$scope module tb $end
$scope module dut $end
$var wire 1 c clk $end
$var wire 1 r rst_n $end
$var wire 1 b b $end
$var wire 2 o y [1:0] $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0c
1r
0b
b11 o
'''
_CLOCK = {5000: "1c", 10000: "0c", 15000: "1c", 20000: "0c", 25000: "1c", 30000: "0c"}


def _pattern(tmp_path, changes, strobe_ns, arrivals=(("rst_n", 3), ("b", 1))):
    """Rising edges at 5, 15, 25 ns; y is compared `strobe_ns` after each."""
    at = {t: [v] for t, v in _CLOCK.items()}
    for t, values in changes.items():
        at.setdefault(t, []).extend(values)
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.vec.gz", tmp_path / "c.sdc"
    wave.write_text(_HEAD + "".join(f"#{t}\n" + "\n".join(v) + "\n" for t, v in sorted(at.items())))
    sdc.write_text("set_units -time ns\ncreate_clock -name core -period 10 [get_ports {clk}]\n"
                   + "".join(f"set_input_delay {d} -clock [get_clocks {{core}}] [get_ports {{{p}}}]\n"
                             for p, d in arrivals)
                   + f"set_output_delay {round(10 - strobe_ns, 3)} -clock [get_clocks {{core}}] [get_ports {{y}}]\n")
    doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)
    assert doc["status"] == "WROTE", doc
    # {strobe time: expected bits}, exactly as the replay compares them.
    wants = {(e[0] + 1) // 2: e[3] for e in REPLAY.replay_events(doc, vec) if e[2] == "C"}
    return doc, wants, gzip.decompress(vec.read_bytes()).decode().splitlines()


#: reset asserted at 11 ns, between the falling edge and the next rising edge; driven at 14 ns.
_ASSERT = {11000: ["0r", "b01 o"]}


def _mismatches(wants, device):
    return sorted(t for t, want in wants.items()
                  if any(w in "01" and w != g for w, g in zip(want, device(t))))


def test_the_old_value_is_expected_until_the_reset_is_driven(tmp_path):
    doc, wants, rows = _pattern(tmp_path, _ASSERT, 7)
    assert wants == {12000: "11", 22000: "01", 32000: "01"}
    assert doc["moved_input_response"] == {"y": {"held": 1, "masked": 0}}
    assert "11000 0_1_0 11 -" in rows and "14000 0_0_0 01 -" in rows
    # A good device answers the driven edge.
    assert _mismatches(wants, lambda t: "01" if t > 14000 else "11") == []
    # Negative controls: a reset that does not clear the output, and an output that falls with no reset driven.
    assert _mismatches(wants, lambda t: "11") == [22000, 32000]
    assert _mismatches(wants, lambda t: "01") == [12000]


@pytest.mark.parametrize("strobe_ns, want, changed", [
    (6, "11", False),       # on the bench's reset time: the trace itself still holds the old value
    (6.001, "11", True), (9, "11", True),       # the last one is exactly on the driven edge
    (9.001, "01", False)])
def test_a_strobe_on_either_boundary(tmp_path, strobe_ns, want, changed):
    doc, wants, _rows = _pattern(tmp_path, _ASSERT, strobe_ns)
    assert wants[5000 + round(strobe_ns * 1000)] == want
    assert ("moved_input_response" in doc) is changed


def test_a_release_edge_is_held_the_same_way(tmp_path):
    _doc, wants, _rows = _pattern(tmp_path, {**_ASSERT, 21000: ["1r", "b11 o"]}, 7)
    assert wants == {12000: "11", 22000: "01", 32000: "11"}


def test_a_change_on_the_clock_edge_masks_only_the_bit_that_changed(tmp_path):
    # Reset asserted together with the falling clock edge: the clock is not moved, the reset is.
    doc, wants, _rows = _pattern(tmp_path, {10000: ["0r", "b01 o"]}, 7)
    assert wants == {12000: "x1", 22000: "01", 32000: "01"}
    assert doc["moved_input_response"] == {"y": {"held": 0, "masked": 1}}


def test_a_clocked_change_strobed_after_the_arrival_is_untouched(tmp_path):
    doc, wants, _rows = _pattern(tmp_path, {15000: ["0r", "b01 o"]}, 7)
    assert wants == {12000: "11", 22000: "01", 32000: "01"} and "moved_input_response" not in doc


@pytest.mark.parametrize("strobe_ns, want", [
    (7, "11"),          # b is driven at 12 ns, the strobe's own time: nothing reached the pins yet
    (8, "x1"),          # b was driven, reset was not: either can be the cause
    (9.5, "01")])       # both were driven
def test_two_inputs_moved_by_different_arrivals(tmp_path, strobe_ns, want):
    _doc, wants, _rows = _pattern(tmp_path, {11000: ["0r", "1b", "b01 o"]}, strobe_ns)
    assert wants[5000 + round(strobe_ns * 1000)] == want


def test_a_later_input_that_arrives_first_masks_what_changed_since_the_earlier_one(tmp_path):
    # reset at 11 -> 14 ns, b at 12 -> 13 ns; at 14 ns the chip saw b without the reset.
    _doc, wants, _rows = _pattern(tmp_path, {11000: ["0r", "b01 o"], 12000: ["1b", "b00 o"]}, 9)
    assert wants[14000] == "xx" and wants[24000] == "00"


def test_an_unmoved_input_changing_with_the_moved_one_masks_the_bit(tmp_path):
    _doc, wants, _rows = _pattern(tmp_path, {11000: ["0r", "1b", "b01 o"]}, 7, arrivals=(("rst_n", 3), ("b", 0)))
    assert wants == {12000: "x1", 22000: "01", 32000: "01"}


def test_an_output_change_with_no_stimulus_of_its_own_is_masked(tmp_path):
    _doc, wants, _rows = _pattern(tmp_path, {11000: ["0r"], 11500: ["b01 o"]}, 7)
    assert wants[12000] == "x1" and wants[22000] == "01"
