"""An input the design declares asynchronous has no arrival relative to the
tester clock: its change is placed at the bench time, and refused only when it
falls on a capturing clock edge. Synchronous and unclassified inputs keep the
SDC arrival rule (PWM4 IC Step 109: an asynchronous SPI chip-select edge 7 ns
before a clock edge was refused because an 8 ns SDC arrival was added to it)."""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ate_pattern_gen as ATE  # noqa: E402

_SDC = ("set_units -time ns\n"
        "create_clock -name core -period 10 [get_ports {clk}]\n"
        "set_input_delay 8 -clock [get_clocks {core}] [get_ports {a}]\n")
_HEAD = '''$timescale 1ps $end
$scope module tb $end
$scope module dut $end
$var wire 1 c clk $end
$var wire 1 d a $end
$var wire 1 o y $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0c
0d
xo
#5000
1c
#10000
0c
'''
# a changes 7 ns before the rising edge at 15 ns (8 ns: 8 + 8 >= 15).
_BEFORE_EDGE = _HEAD + "#8000\n1d\n#15000\n1c\n#17000\n1o\n#20000\n0c\n#25000\n1c\n"
# a changes exactly on the rising edge at 15 ns.
_ON_EDGE = _HEAD + "#15000\n1c\n1d\n#17000\n1o\n#20000\n0c\n#25000\n1c\n"
_PORTS = [{"name": "clk", "direction": "input"}, {"name": "a", "direction": "input"},
          {"name": "y", "direction": "output"}]
_SOURCES = [{"file": "input/docs/design_description.md", "line": 15}]


def _write(tmp_path, wave_text, asynchronous=None):
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.gz", tmp_path / "c.sdc"
    wave.write_text(wave_text)
    sdc.write_text(_SDC)
    return ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc, asynchronous_ports=asynchronous), vec


def test_an_asynchronous_edge_before_the_clock_edge_is_placed_at_the_bench_time(tmp_path):
    doc, vec = _write(tmp_path, _BEFORE_EDGE, {"a": _SOURCES})
    assert doc["status"] == "WROTE"
    rows = gzip.decompress(vec.read_bytes()).decode().splitlines()
    assert "8000 0_1 x -" in rows
    assert doc["input_arrival"]["ports"]["a"] == {"timing_class": "asynchronous",
                                                 "placed": "bench time, no arrival",
                                                 "timing_class_sources": _SOURCES}


def test_the_same_edge_on_a_synchronous_input_is_refused_as_before(tmp_path):
    doc, _vec = _write(tmp_path, _BEFORE_EDGE)
    assert doc["status"] == "REFUSED"
    assert "reaches the next clock edge" in doc["reason"]


def test_an_asynchronous_edge_on_the_capturing_clock_edge_is_refused(tmp_path):
    doc, _vec = _write(tmp_path, _ON_EDGE, {"a": _SOURCES})
    assert doc["status"] == "REFUSED"
    assert "on a capturing clock edge" in doc["reason"]


def _project(tmp_path, timing_class):
    project = tmp_path / "proj"
    (project / "input").mkdir(parents=True)
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    rows = [{"name": "clk", "direction": "input", "width": 1, "timing_class": "clock",
             "timing_class_sources": _SOURCES},
            {"name": "y", "direction": "output", "width": 1}]
    a = {"name": "a", "direction": "input", "width": 1}
    if timing_class:
        a.update(timing_class=timing_class, timing_class_sources=_SOURCES)
    rows.insert(1, a)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "dut", "top_ports": rows}))
    wave = tmp_path / "w.vcd"
    wave.write_text(_BEFORE_EDGE)
    record = {"full_stack_top": {"module": "dut", "pad_ring": False}, "dut_ports": _PORTS}
    return project, record, wave


def test_the_class_comes_from_the_step67_reader(tmp_path):
    project, record, wave = _project(tmp_path, "asynchronous")
    assert ATE.declared_asynchronous_inputs(project, record, wave, "tb/dut") == {"a": _SOURCES}


def test_an_unclassified_input_keeps_the_synchronous_rule(tmp_path):
    project, record, wave = _project(tmp_path, None)
    assert ATE.declared_asynchronous_inputs(project, record, wave, "tb/dut") == {}
    project, record, wave = _project(tmp_path / "s", "synchronous")
    assert ATE.declared_asynchronous_inputs(project, record, wave, "tb/dut") == {}


def test_an_unreadable_declaration_keeps_the_synchronous_rule(tmp_path):
    project, record, wave = _project(tmp_path, "asynchronous")
    (project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").write_text("{not json")
    assert ATE.declared_asynchronous_inputs(project, record, wave, "tb/dut") == {}
