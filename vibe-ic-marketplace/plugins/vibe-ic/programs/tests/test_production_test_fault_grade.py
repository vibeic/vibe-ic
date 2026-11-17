"""Production test-set fault grading: fault universe, bench wrapping, structural classes, coverage bounds."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import flow_atpg  # noqa: E402
import production_test_fault_grade as grader  # noqa: E402

NETLIST = """module chip (clk, a, b, y, so);
  input clk;
  input a;
  input b;
  output y;
  output so;
  PAD_IN pa (.PAD(a), .PU(t0), .Y(ai));
  TIE_LO tl (.ZN(t0));
  BUF bt (.I(t0), .Z(t1));
  AND2 g0 (.A1(ai), .A2(b), .Z(y));
  INV spare (.I(t1), .ZN(dangling));
  FF f0 (.D(ai), .SI(b), .CLK(clk), .Q(so));
  FILL fill0 ();
endmodule
"""

LOGIC = {
    "PAD_IN": {"outputs": {"Y"}, "constant_outputs": {}, "buffer_outputs": {"Y": "PAD"}, "unread_inputs": {"PU"}},
    "TIE_LO": {"outputs": {"ZN"}, "constant_outputs": {"ZN": 0}, "buffer_outputs": {}, "unread_inputs": set()},
    "BUF": {"outputs": {"Z"}, "constant_outputs": {}, "buffer_outputs": {"Z": "I"}, "unread_inputs": set()},
    "AND2": {"outputs": {"Z"}, "constant_outputs": {}, "buffer_outputs": {}, "unread_inputs": set()},
    "INV": {"outputs": {"ZN"}, "constant_outputs": {}, "buffer_outputs": {}, "unread_inputs": set()},
    "FF": {"outputs": {"Q"}, "constant_outputs": {}, "buffer_outputs": {}, "unread_inputs": set()},
}


def test_fault_universe_is_every_pin_connection_and_port_bit():
    ports, sites = grader.fault_sites(NETLIST, "chip")
    assert [port["name"] for port in ports] == ["clk", "a", "b", "y", "so"]
    assert "pa.PU" in sites and "f0.CLK" in sites and "g0.Z" in sites
    assert not any(site.startswith("fill0") for site in sites)
    assert len(sites) == len(set(sites)) == 5 + 15


def test_structural_classes():
    faults = ["tl.ZN sa0", "tl.ZN sa1", "bt.Z sa0", "bt.Z sa1", "pa.PU sa0", "pa.PU sa1",
              "spare.I sa1", "spare.ZN sa0", "g0.A1 sa0", "f0.SI sa1"]
    classes = grader.structural_classes(NETLIST, "chip", faults, LOGIC, ['"f0"'])
    assert classes["tl.ZN sa0"] == "tied"           # stuck at the value it already carries
    assert classes["bt.Z sa0"] == "tied"            # constant followed through a buffer
    assert classes["pa.PU sa0"] == "tied"
    assert classes["pa.PU sa1"] == "needs_pad_parametric_test"   # unread pin, opposite of its tie
    assert classes["spare.ZN sa0"] == "unobservable"
    assert classes["spare.I sa1"] == "unobservable"
    assert classes["bt.Z sa1"] == "unobservable"     # its only load is the spare cell
    assert classes["g0.A1 sa0"] is None              # observable at port y: not classified
    assert classes["f0.SI sa1"] is None              # a scan-chain flop pin is an observation point


def test_tie_output_feeding_only_unread_pins_needs_a_parametric_test():
    netlist = NETLIST.replace("BUF bt (.I(t0), .Z(t1));", "")
    classes = grader.structural_classes(netlist, "chip", ["tl.ZN sa1"], LOGIC, ['"f0"'])
    assert classes["tl.ZN sa1"] == "needs_pad_parametric_test"


def test_coverage_bounds_keep_unclassified_faults_in_the_lower_bound():
    lower, upper = grader.coverage_bounds(total=100, detected=80, undetectable_in_design=10, not_proven=5)
    assert lower == pytest.approx(100 * 80 / 90)
    assert upper == pytest.approx(100 * 80 / 85)


@pytest.mark.parametrize("lower,upper,expected_metric,expected_limit", [
    (98.5, 99.0, "production_test_coverage_lower", {"min": 98.0}),   # PASS on the lower bound
    (94.0, 94.9, "production_test_coverage_upper", {"min": 98.0}),   # FAIL: even the upper bound is below
    (97.0, 99.0, "production_test_coverage_lower", None),           # straddles: NOT_MEASURED
])
def test_declared_target_is_judged_on_the_bounds(monkeypatch, lower, upper, expected_metric, expected_limit):
    monkeypatch.setattr(flow_atpg, "_standalone_coverage_checks",
                        lambda project, metric: [{"metric": "final_test_pattern_coverage", "operator": "within_declared_bounds",
                                          "limit": {"min": 98.0}, "source": {"file": "doc", "line": 1}}])
    checks = flow_atpg.declared_production_test_checks(
        Path("."), metrics={"production_test_coverage_lower": lower, "production_test_coverage_upper": upper})
    assert len(checks) == 1
    assert checks[0]["metric"] == expected_metric and checks[0]["limit"] == expected_limit
    assert ("missing" in checks[0]) == (expected_limit is None)


def test_no_declared_target_makes_no_check(monkeypatch):
    monkeypatch.setattr(flow_atpg, "_standalone_coverage_checks", lambda project, metric: [])
    assert flow_atpg.declared_production_test_checks(Path("."), metrics={}) == []


def test_bench_adds_one_fault_loop_to_the_stil_replay_bench(tmp_path):
    native = {"signals": [{"name": '"a"', "role": "In"}, {"name": '"y"', "role": "Out"}],
              "cycles": [{"period": "'10ns'", "pins": [
                  {"name": '"a"', "wfc": "1", "events": [{"event": "U", "time": "'0ns'"}]},
                  {"name": '"y"', "wfc": "H", "events": [{"event": "H", "time": "'5ns'"}]}]}]}
    ports = [{"name": "a", "direction": "input", "left": None, "right": None},
             {"name": "y", "direction": "output", "left": None, "right": None}]
    source, facts = grader.bench(native, "chip", ports, ["a", "g0.Z"], tmp_path / "events.hex")
    assert facts["rows"] == 2
    assert source.count("force ") == 4 and source.count("release ") == 2
    assert "fault = fault_first; fault <= fault_last" in source
    assert "hit_hard" in source and "STIL_REPLAY_MISMATCH" in source
