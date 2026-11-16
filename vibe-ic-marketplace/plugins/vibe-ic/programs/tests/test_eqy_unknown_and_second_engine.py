"""An EQY partition every strategy left UNKNOWN is unproved; kepler-formal cross-checks the final netlist."""
import json
import shutil
import subprocess

import pytest

from flow_native_adapters import Commands
from flow_native_verification import eqy_partitions, kepler_lec


def scratch(tmp_path, chains, logs=None):
    root = tmp_path / "scratch"
    (root / "strategies").mkdir(parents=True)
    (root / "partition.list").write_text("".join(f"unit {name} : out\n" for name in chains))
    for name, chain in chains.items():
        for strategy, status in chain:
            folder = root / "strategies" / name / strategy
            folder.mkdir(parents=True)
            if status is not None:
                (folder / "status").write_text(status + "\n")
            if (logs or {}).get((name, strategy)):
                (folder / "run.log").write_text(logs[(name, strategy)])
    return root


@pytest.mark.parametrize("chains, expected", [
    ({"p": [("sat", "UNKNOWN"), ("pdr", "UNKNOWN"), ("bitwuzla", "UNKNOWN")]}, ("FAIL", 1)),
    ({"p": [("sat", "UNKNOWN"), ("pdr", "PASS"), ("bitwuzla", "PASS (cached)")]}, ("PASS", 0)),
    ({"p": [("sat", "UNKNOWN"), ("pdr", "TIMEOUT"), ("bitwuzla", "UNKNOWN")]}, ("NOT_MEASURED", None)),
    ({"p": [("sat", "UNKNOWN"), ("pdr", "ERROR"), ("bitwuzla", None)]}, ("NOT_MEASURED", None)),
    ({"p": [("sat", "UNKNOWN"), ("pdr", None), ("bitwuzla", None)]}, ("NOT_MEASURED", None)),
    ({"p": [("sat", "FAIL")], "q": [("sat", "UNKNOWN"), ("pdr", "UNKNOWN")]}, ("FAIL", 2)),
    ({"p": [("sat", "PASS")], "q": [("sat", "UNKNOWN"), ("pdr", "UNKNOWN")]}, ("FAIL", 1)),
    ({"p": [("sat", "UNKNOWN")], "q": [("sat", None)]}, ("NOT_MEASURED", None)),
], ids=["all-unknown", "pdr-proves", "pdr-timeout", "error", "unfinished", "fail-and-unknown", "one-unknown", "interrupted-population"])
def test_unknown_counts_as_unproved_only_when_every_strategy_completed(tmp_path, chains, expected):
    assert eqy_partitions(scratch(tmp_path, chains))[:2] == expected


def test_sat_solver_timeout_is_not_a_completed_unknown(tmp_path):
    root = scratch(tmp_path, {"p": [("sat", "UNKNOWN")]},
                   {("p", "sat"): "Interrupted SAT solver: TIMEOUT!\n"})
    assert eqy_partitions(root)[0] == "NOT_MEASURED"
    root = scratch(tmp_path / "b", {"p": [("sat", "UNKNOWN")]},
                   {("p", "sat"): "Reached maximum number of time steps -> proof failed.\n"})
    assert eqy_partitions(root)[:2] == ("FAIL", 1)


GOLD = """module unit(input clk, rst, output out);
  reg [1:0] s;
  always @(posedge clk) if (rst) s <= 0; else s <= s + 1;
  assign out = s == 2'd3;
endmodule
"""
GATE = """module unit(input clk, rst, output out);
  reg [3:0] t;
  always @(posedge clk) if (rst) t <= 4'b0001; else t <= {t[2:0], t[3]};
  assign out = t[3];
endmodule
"""


@pytest.mark.parametrize("strategies, expected", [
    ("[strategy sat]\nuse sat\ndepth 1\n", "FAIL"),
    ("[strategy sat]\nuse sat\ndepth 1\n\n[strategy pdr]\nuse sby\nengine abc pdr\n", "PASS"),
], ids=["k-induction-cannot-close", "pdr-fallback-proves"])
def test_native_eqy_unknown_and_pdr_fallback(tmp_path, strategies, expected):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    (tmp_path / "gold.v").write_text(GOLD)
    (tmp_path / "gate.v").write_text(GATE)
    (tmp_path / "proof.eqy").write_text("[gold]\nread_verilog -formal gold.v\n[gate]\nread_verilog -formal gate.v\n"
                                        "[script]\nprep -top unit\nasync2sync\n\n" + strategies)
    subprocess.run(["eqy", "-f", "-d", "proof", "proof.eqy"], cwd=tmp_path, capture_output=True, timeout=300)
    assert eqy_partitions(tmp_path / "proof")[0] == expected


LIB = """library(cells) {
  cell(AND2) { pin(A) { direction : input; } pin(B) { direction : input; }
    pin(Y) { direction : output; function : "A&B"; } }
  cell(OR2) { pin(A) { direction : input; } pin(B) { direction : input; }
    pin(Y) { direction : output; function : "A|B"; } }
  cell(BUF) { pin(A) { direction : input; } pin(Y) { direction : output; function : "A"; } }
  cell(DFF) { ff(IQ, IQN) { next_state : "D"; clocked_on : "CLK"; }
    pin(D) { direction : input; } pin(CLK) { direction : input; clock : true; }
    pin(Q) { direction : output; function : "IQ"; } }
}
"""
NETLIST = """module top(clk, a, b, y);
  input clk, a, b; output y;
  wire n1, q, m;
  AND2 g1 (.A(a), .B(b), .Y(n1));
  DFF r (.D(n1), .CLK(clk), .Q(q));
  BUF g2 (.A(q), .Y(m));
  BUF g3 (.A(m), .Y(y));
endmodule
"""


def final_row(tmp_path, gate_text, scan_mode=None):
    project, directory = tmp_path / "project", tmp_path / "final"
    directory.mkdir(parents=True)
    gold, gate, liberty = tmp_path / "gold.v", tmp_path / "gate.v", tmp_path / "cells.lib"
    gold.write_text(NETLIST.replace("  BUF g2 (.A(q), .Y(m));\n  BUF g3 (.A(m), .Y(y));", "  BUF g2 (.A(q), .Y(y));"))
    gate.write_text(gate_text)
    liberty.write_text(LIB)
    earlier = project / "steps/netlist_equivalence/result.json"
    earlier.parent.mkdir(parents=True)
    earlier.write_text(json.dumps({"native_steps": [{"name": "Yosys.EQY", "logical_netlist": str(gold)}]}))
    commands = Commands(directory)
    result = commands.result({"final_lec_unproved": 0}, [], "EQY proved all 1 partition(s).")
    result["native_steps"] = [{"name": "Yosys.EQY", "status": "PASS"}]
    kepler_lec(project, directory, gate, [str(liberty)], [], scan_mode, commands, result, "PASS")
    return result


@pytest.mark.parametrize("mutate, expected", [(False, "PASS"), (True, "FAIL")], ids=["buffered", "and-to-or"])
def test_kepler_cross_checks_the_final_netlist(tmp_path, mutate, expected):
    if not shutil.which("kepler-formal"):
        pytest.skip("Native kepler-formal is required")
    result = final_row(tmp_path, NETLIST.replace("AND2 g1", "OR2 g1") if mutate else NETLIST)
    step = result["native_steps"][-1]
    assert step["name"] == "kepler-formal.LEC" and step["status"] == expected
    assert step["agrees_with_eqy"] is (expected == "PASS")
    assert (result["metrics"]["kepler_lec_differing_outputs"] > 0) is mutate
    assert (result["metrics"]["final_lec_unproved"] > 0) is mutate


def test_kepler_is_not_measured_for_a_scan_design(tmp_path):
    result = final_row(tmp_path, NETLIST, scan_mode={"chain": {}, "value": 0})
    assert [step["name"] for step in result["native_steps"]] == ["Yosys.EQY"]
    assert "kepler_lec_differing_outputs" not in result["metrics"]
    assert "kepler-formal NOT_MEASURED" in result["detail"]
