"""Bounded native serial reference for Step 98, also usable by shard tests."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import production_test_fault_grade as grader


NETLIST = """`timescale 1ns/1ps
module chip (clk, se, si, a, gate, oe, xm, so, late_y, end_y, xz, probe);
  input clk;
  input se;
  input si;
  input a;
  input gate;
  input oe;
  input xm;
  output so;
  output late_y;
  output end_y;
  output xz;
  output probe;
  wire q0;
  SDFF s0 (.D(a), .SI(si), .SE(se), .CLK(clk), .Q(q0));
  SDFF s1 (.D(q0), .SI(q0), .SE(se), .CLK(clk), .Q(so));
  BUF late_buf (.I(so), .Z(late_y));
  BUF end_buf (.I(so), .Z(end_y));
  XZ tx (.OE(oe), .XM(xm), .Z(xz));
  AND2 obs (.A(q0), .B(gate), .Z(probe));
endmodule
"""
MODELS = """`timescale 1ns/1ps
module SDFF (input D, SI, SE, CLK, output reg Q);
  always @(posedge CLK) Q <= SE ? SI : D;
endmodule
module BUF (input I, output Z); assign Z = I; endmodule
module XZ (input OE, XM, output Z); assign Z = !OE ? 1'bz : XM ? 1'bx : 1'b0; endmodule
module AND2 (input A, B, output Z); assign Z = A & B; endmodule
"""
LOGIC = {
    "SDFF": {"outputs": {"Q"}, "sequential": True},
    "BUF": {"outputs": {"Z"}, "buffer_outputs": {"Z": "I"}},
    "XZ": {"outputs": {"Z"}},
    "AND2": {"outputs": {"Z"}},
}
SCAN = {"controls": {"clock": "clk", "scan_enable": "se", "scan_in": "si", "scan_out": "so"},
        "shift_value": 1}
# Expected first outcomes follow the selected branch's only compare(s) and the schedule below.
STUCK_AT_WITNESSES = {
    "late_buf.I sa1": (1, 1, 0, 62_000),
    "end_buf.I sa0": (1, 1, 0, 92_000),
    "s1.Q sa1": (1, 1, 0, 22_000),
    "tx.OE sa0": (0, 0, 1, None),  # high impedance
    "tx.XM sa1": (0, 0, 1, None),  # unknown
    "obs.B sa1": (0, 1, 0, None),  # only the all-one preload exposes this branch
    "gate sa0": (0, 0, 0, None),
}


def _pin(name, level, events=()):
    return {"name": f'"{name}"', "wfc": level,
            "events": [{"event": event, "time": time} for event, time in events]}


def ordered_case(path, *, late_strobe=6):
    """Three complete load/capture rounds and both final unload shifts."""
    path.mkdir(parents=True)
    netlist, cells, expanded = (path / name for name in ("chip.v", "cells.v", "ordered.json"))
    netlist.write_text(NETLIST)
    cells.write_text(MODELS)
    inputs = ("clk", "se", "si", "a", "gate", "oe", "xm")
    outputs = ("so", "late_y", "end_y", "xz", "probe")
    schedule = [
        # SE, SI, A, expected pre-edge SO
        (1, 0, 0, None), (1, 0, 0, None), (0, 0, 0, 0),
        (1, 0, 0, 0), (1, 0, 0, 0), (0, 0, 1, 0),
        (1, 0, 0, 0), (1, 1, 0, 1), (0, 0, 0, 0),
        (1, 0, 0, 1), (1, 0, 0, 0),
    ]
    cycles = []
    comparisons = []
    for index, (se, si, a, so) in enumerate(schedule):
        drive = dict(zip(inputs[1:], (se, si, a, 0, 1, 0), strict=True))
        compare = {}
        if so is not None:
            compare["so"] = so
        if index in (late_strobe, 10):
            compare["late_y"] = 0
        if index == 9:
            compare["end_y"] = 1
        if index == 0:
            compare.update(xz=0, probe=0)
        pins = [_pin(name, str(value), (("UD"[not value], "'0ns'"),))
                for name, value in drive.items()]
        pins.append(_pin("clk", "P", (("U", "'5ns'"), ("D", "'8ns'"))))
        pins.extend(_pin(name, "HL"[not compare[name]], (("HL"[not compare[name]], "'2ns'"),))
                    if name in compare else _pin(name, "X", (("X", "'2ns'"),) if name == "so" else ())
                    for name in outputs)
        cycles.append({"period": "'10ns'", "pins": pins})
        comparisons.append(compare)
    program = {
        "signals": [{"name": f'"{name}"', "role": role}
                    for role, names in (("In", inputs), ("Out", outputs)) for name in names],
        "cycles": cycles,
        "scan_chains": [{"name": '"chain"', "scan_in": '"si"', "scan_out": '"so"', "clocks": ['"clk"'],
                         "length": 2, "cells": ['"s0"', '"s1"']}],
    }
    expanded.write_text(json.dumps(program, indent=2) + "\n")
    ports, sites = grader.fault_sites(NETLIST, "chip")
    _, facts = grader.bench(program, "chip", ports, sites, path / "row-index.hex", model="transition")
    return {"netlist": netlist, "cells": cells, "expanded": expanded, "sites": sites,
            "times_ps": facts["times_ps"][:facts["rows"]], "comparisons": comparisons}


def fault_ids(case, model):
    polarity_ids = {"sa0": 0, "sa1": 1} if model == "stuck_at" else {"sa0": 1, "sa1": 0}
    return sorted(2 * case["sites"].index(site) + polarity_ids[polarity]
                  for site, polarity in (name.split() for name in STUCK_AT_WITNESSES))


def run_serial(case, directory, model, **options):
    """Native serial runner over the complete ordered program on one process per selected ID."""
    return grader.grade(case["netlist"], "chip", [case["cells"]], case["expanded"], directory,
                        model=model, logic=LOGIC, fault_subset=fault_ids(case, model), **options)


def native_records(directory):
    return [tuple(map(int, line.split()[1:]))
            for log in sorted(directory.glob("vvp_*.log"))
            for line in log.read_text().splitlines() if line.startswith("FAULT_GRADE ")
            and int(line.split()[1]) >= 0]


def native_snapshot(case, report, records):
    classes = {name: classification for classification, names in report["classes"].items() for name in names}
    suffixes = ("sa0", "sa1") if report["model"] == "stuck_at" else ("str", "stf")
    found = {}
    for fault, hard0, hard1, possible, row, _, _ in records:
        assert fault not in found, f"duplicate fault ID {fault}"
        name = f'{case["sites"][fault // 2]} {suffixes[fault % 2]}'
        found[fault] = {
            "name": name, "hard0": hard0, "hard1": hard1, "possible": possible,
            "class": classes[name], "first_hard_row": row if hard0 else None,
            "first_hard_time_ps": case["times_ps"][row - 1] if hard0 else None,
        }
    assert set(found) == set(report["fault_subset"])
    assert set(classes) == {entry["name"] for entry in found.values()}
    return {"denominator": report["faults"],
            "not_graded_on_serial_program": report.get("not_graded_on_serial_program", 0),
            "not_graded_faults": sorted(report.get("not_graded_faults", [])),
            "faults": found}


def assert_same_native(expected, actual):
    for key in ("denominator", "not_graded_on_serial_program", "not_graded_faults"):
        assert actual[key] == expected[key], key
    assert actual["faults"].keys() == expected["faults"].keys(), "fault IDs"
    for fault, record in expected["faults"].items():
        for key, value in record.items():
            assert actual["faults"][fault][key] == value, f"fault {fault} ({record['name']}): {key}"


def _record(case, directory, report):
    assert report["status"] == "PASS", report
    assert report["fault_simulation"]["mode"] == "serial"
    assert report["fault_free"]["mismatches"] == 0
    assert report["fault_free"]["checks"] == sum(map(len, case["comparisons"])) + 4
    assert report["preload_cycles"] == report["scan_load_readback_strobes"] == 2
    assert not report["ungraded_faults"]
    assert report["fault_coverage_pct"] is None  # subset retains denominator, no full-coverage claim
    snapshot = native_snapshot(case, report, native_records(directory))
    assert snapshot["denominator"] == 64
    assert snapshot["not_graded_on_serial_program"] == 0
    assert report["first_detection_time_ps"] == {
        record["name"]: record["first_hard_time_ps"]
        for record in snapshot["faults"].values() if record["class"] == "detected"
    }
    (directory / "reference.json").write_text(json.dumps(snapshot, indent=2) + "\n")
    (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return snapshot


@pytest.fixture(autouse=True)
def native_icarus():
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("requires native Icarus Verilog")


@pytest.mark.parametrize("model", ["stuck_at", "transition"])
def test_full_ordered_serial_reference(tmp_path, model):
    case = ordered_case(tmp_path / "case")
    directory = tmp_path / "serial"
    reference = _record(case, directory, run_serial(case, directory, model))
    matrix_dir = tmp_path / "all-hits"
    matrix = run_serial(case, matrix_dir, model, all_hits=True)
    assert_same_native(reference, _record(case, matrix_dir, matrix))
    for fault, record in reference["faults"].items():
        for state in (0, 1):
            hits = [hit for hit in matrix["fault_hits"] if hit["fault"] == fault and hit["state"] == state]
            assert bool(hits) == bool(record[f"hard{state}"])
            if hits and state == 0:
                assert hits[0]["row"] == record["first_hard_row"]
        if model == "stuck_at":
            assert tuple(record[key] for key in ("hard0", "hard1", "possible", "first_hard_time_ps")) == (
                STUCK_AT_WITNESSES[record["name"]])
            expected_class = ("detected" if record["hard0"] == record["hard1"] == 1 else
                              "possibly_detected" if record["hard1"] or record["possible"] else "undetected")
            assert record["class"] == expected_class


def test_equal_coverage_cannot_hide_first_observation(tmp_path):
    original = ordered_case(tmp_path / "original")
    earlier = ordered_case(tmp_path / "earlier", late_strobe=3)
    original_dir, earlier_dir = tmp_path / "original-grade", tmp_path / "earlier-grade"
    left = run_serial(original, original_dir, "stuck_at")
    right = run_serial(earlier, earlier_dir, "stuck_at")
    baseline, changed = _record(original, original_dir, left), _record(earlier, earlier_dir, right)
    assert left["classes"] == right["classes"]
    expected, actual = (next(entry for entry in summary["faults"].values() if entry["name"] == "late_buf.I sa1")
                        for summary in (baseline, changed))
    assert (expected["first_hard_time_ps"], actual["first_hard_time_ps"]) == (62_000, 32_000)
    with pytest.raises(AssertionError, match=r"late_buf\.I sa1.*first_hard_row"):
        assert_same_native(baseline, changed)


def test_comparator_rejects_swapped_preloads_and_duplicate_fault(tmp_path):
    case = ordered_case(tmp_path / "case")
    directory = tmp_path / "serial"
    report = run_serial(case, directory, "stuck_at")
    baseline = _record(case, directory, report)
    swapped = deepcopy(baseline)
    record = next(entry for entry in swapped["faults"].values() if entry["name"] == "obs.B sa1")
    assert (record["hard0"], record["hard1"]) == (0, 1)
    record["hard0"], record["hard1"] = record["hard1"], record["hard0"]
    with pytest.raises(AssertionError, match=r"obs\.B sa1.*hard0"):
        assert_same_native(baseline, swapped)
    records = native_records(directory)
    with pytest.raises(AssertionError, match="duplicate fault ID"):
        native_snapshot(case, report, records + records[:1])


def test_native_fault_span_retries_with_same_record(tmp_path):
    case = ordered_case(tmp_path / "case")
    baseline_dir, retry_dir = tmp_path / "baseline", tmp_path / "retry"
    expected = _record(case, baseline_dir, run_serial(case, baseline_dir, "transition"))
    selected = fault_ids(case, "transition")[0]
    first_attempt = tmp_path / "first-attempt.log"
    wrapper = tmp_path / "vvp-retry"
    wrapper.write_text(f"""#!{sys.executable}
import os
from pathlib import Path
import signal
import subprocess
import sys
result = subprocess.run([{shutil.which("vvp")!r}, *sys.argv[1:]], capture_output=True)
first_attempt = Path({str(first_attempt)!r})
if "+FIRST={selected}" in sys.argv and not first_attempt.exists():
    assert result.returncode == 0
    first_attempt.write_bytes(result.stdout)
    os.kill(os.getpid(), signal.SIGTERM)
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
sys.exit(result.returncode)
""")
    wrapper.chmod(0o755)
    report = run_serial(case, retry_dir, "transition", vvp=str(wrapper))
    actual = _record(case, retry_dir, report)
    assert report["vvp_crashes"] == [{"faults": [selected, selected], "attempt": 1, "exit": -signal.SIGTERM}]
    assert first_attempt.read_bytes() == (retry_dir / f"vvp_{selected}_{selected}.log").read_bytes()
    assert_same_native(expected, actual)
