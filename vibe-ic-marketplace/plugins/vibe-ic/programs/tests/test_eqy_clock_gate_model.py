"""The equivalence checker must preserve native gated clock edges."""
from pathlib import Path
import gzip
import json
import re
import shutil
import subprocess

import pytest

from flow_native_verification import eqy_clock_gates, eqy_partitions

LIB = '''library(test) {
 cell(actual_gate) {
  clock_gating_integrated_cell : "latch_posedge";
  pin(C) { direction:input; clock_gate_clock_pin:true; }
  pin(E) { direction:input; clock_gate_enable_pin:true; }
  pin(Z) { direction:output; clock_gate_out_pin:true; }
 }
 cell(normal_buffer) { pin(C) {direction:input;clock:true;}
  pin(Z) {direction:output;function:"C";} }
}'''


def test_only_instantiated_declared_icgs_change_the_clock_model(tmp_path):
    lib = tmp_path / "cells.lib"
    lib.write_text(LIB)
    assert eqy_clock_gates({"unrelated", "normal_buffer"}, [lib]) == []
    assert eqy_clock_gates({"actual_gate"}, [lib]) == ["actual_gate"]
    assert eqy_clock_gates({"actual_gate"}, [lib, lib]) == ["actual_gate"]
    with gzip.open(tmp_path / "cells.lib.gz", "wt") as out:
        out.write(LIB)
    assert eqy_clock_gates({"actual_gate"}, [tmp_path / "cells.lib.gz"]) == ["actual_gate"]


def test_clock_pin_alone_is_not_a_clock_gate(tmp_path):
    lib = tmp_path / "cells.lib"
    lib.write_text(LIB.replace("clock_gate_out_pin:true", "clock_gate_out_pin:false"))
    assert eqy_clock_gates({"actual_gate"}, [lib]) == []


def test_flip_flop_edges_are_collected_from_liberty(tmp_path):
    lib = tmp_path / "cells.lib"
    lib.write_text('''library(test) {
 cell(rise_ff) { ff(IQ,IQN) { clocked_on : "CLK"; next_state : "D"; }
  pin(CLK) {direction:input;clock:true;} pin(D) {direction:input;}
  pin(Q) {direction:output;function:"IQ";} }
 cell(fall_ff) { ff(IQ,IQN) { clocked_on : "(!CLKN)"; next_state : "D"; }
  pin(CLKN) {direction:input;clock:true;} pin(D) {direction:input;}
  pin(Q) {direction:output;function:"IQ";} }
}''')
    edges = set()
    assert eqy_clock_gates({"rise_ff"}, [lib], edges) == [] and edges == {"rise"}
    edges = set()
    assert eqy_clock_gates({"rise_ff", "fall_ff"}, [lib], edges) == [] and edges == {"rise", "fall"}
    assert eqy_clock_gates({"rise_ff", "fall_ff"}, [lib]) == []


@pytest.mark.parametrize("wrong", [False, True])
def test_native_edge_model_proves_gating_and_rejects_a_data_defect(tmp_path, wrong):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    (tmp_path / "gold.v").write_text('''module unit(input clk,rst,en,d,output reg q=0);
 always @(posedge clk) if(rst) q<=0; else if(en) q<=d;
endmodule
''')
    (tmp_path / "gate.v").write_text('''module unit(input clk,rst,en,d,output reg q=0);
 reg ce=0; wire gclk=clk&ce;
 always @(*) if(!clk) ce=en|rst;
 always @(posedge gclk) if(rst) q<=0; else q<=%s;
endmodule
''' % ("!d" if wrong else "d"))
    (tmp_path / "proof.eqy").write_text('''[gold]
read_verilog -formal gold.v
[gate]
read_verilog -formal gate.v
[script]
prep -top unit
clk2fflogic
[strategy sat]
use sat
depth 12
''')
    result = subprocess.run(["eqy", "-d", str(tmp_path / "proof"), str(tmp_path / "proof.eqy")],
                            cwd=tmp_path, capture_output=True, text=True, timeout=120)
    status, count, detail, _ = eqy_partitions(tmp_path / "proof")
    if wrong:
        assert result.returncode != 0, result.stdout + result.stderr
        assert status == "FAIL" and count > 0, (status, count, detail, result.stdout)
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert status == "PASS" and count == 0, (status, count, detail)
        assert "DONE (PASS" in result.stdout


_ADAPTER_BANK_GOLD = '''module unit(clk, rst, en, d, q, r, phase);
 input clk, rst, en;
 input [1:0] d;
 output reg [1:0] q;
 output reg [1:0] r;
 output reg phase;
 initial begin q=0; r=0; phase=0; end
 always @(posedge clk) begin
  if (rst) begin q<=0; r<=0; end
  else if (en) begin q<=d; r<=q; end
 end
 always @(posedge clk) phase<=~phase;
endmodule
'''

_ADAPTER_BANK_GATE = '''module unit(clk, rst, en, d, q, r, phase);
 input clk, rst, en;
 input [1:0] d;
 output reg [1:0] q;
 output reg [1:0] r;
 output reg phase;
 initial begin q=0; r=0; phase=0; end
 wire gated_clk;
 actual_gate icg(.C(clk), .E(en|rst), .Z(gated_clk));
 always @(posedge gated_clk) begin
  if (rst) begin q<=0; r<=0; end
  else begin q<=d; r<=q; end
 end
 always @(posedge clk) phase<=~phase;
endmodule
'''

_ADAPTER_ICG_MODEL = '''module actual_gate(input C, E, output Z);
 reg held=0;
 always @(*) if (!C) held=E;
 assign Z=C & held;
endmodule
'''


def _native_false_output_assertions(scratch):
    failed = set()
    for status in (scratch / "strategies").glob("*/sat/status"):
        if status.read_text().strip() != "FAIL":
            continue
        log, trace = status.parent / "run.log", status.parent / "trace.vcd"
        if (not log.is_file() or not trace.is_file()
                or "model found for base case: FAIL!" not in log.read_text()):
            continue
        codes = {}
        for line in trace.read_text().splitlines():
            words = line.split()
            if line.startswith("$var ") and len(words) >= 6 and words[2] == "1":
                match = re.fullmatch(r"\\__po_(.+)__assert\.okay", words[4])
                if match:
                    codes[words[3]] = match[1]
            elif words and words[0] == "b0" and len(words) == 2 and words[1] in codes:
                failed.add(codes[words[1]])
            elif line.startswith("0") and line[1:] in codes:
                failed.add(codes[line[1:]])
    return failed


@pytest.mark.parametrize("case", ["equivalent", "wrong_data", "wrong_reset"])
def test_actual_eqy_adapter_proves_separate_banks_and_rejects_defects(tmp_path, case):
    from flow_native_adapters import Commands
    from flow_native_verification import eqy
    from librelane.state import DesignFormat, State

    assert shutil.which("eqy") and shutil.which("yosys"), "Native EQY/Yosys are required"
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L8_CLOCK_RESET.json").write_text(json.dumps({"fields": {
        "clocks": [{"name": "clk", "edge": "posedge"}],
        "resets": [{"name": "rst", "polarity": "active_high"}]}}))
    gold, gate = tmp_path / "gold.v", tmp_path / "gate.v"
    gold.write_text(_ADAPTER_BANK_GOLD)
    source = _ADAPTER_BANK_GATE
    if case == "wrong_data":
        source = source.replace("r<=q;", "r<=~q;")
    elif case == "wrong_reset":
        source = source.replace(".E(en|rst)", ".E(en)")
    gate.write_text(source)
    model, liberty = tmp_path / "actual_gate.v", tmp_path / "cells.lib"
    model.write_text(_ADAPTER_ICG_MODEL)
    liberty.write_text(LIB)
    directory = tmp_path / "adapter"
    directory.mkdir()
    state = State(State(), overrides={DesignFormat.NETLIST: str(gate)})
    result = eqy(tmp_path, directory, {}, Commands(directory), state=state, config={
        "DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "USE_SLANG": False,
        "DEFAULT_CORNER": "test", "LIB": {"test": [str(liberty)]},
        "EXTRA_VERILOG_MODELS": [str(model)]})
    scratch = directory / "scratch"
    status, count, detail, _ = eqy_partitions(scratch)
    parts = [json.loads(path.read_text())["partition"]
             for path in (scratch / "partitions").glob("*.json")]
    observed = {(name.split("[")[0], int(match[1]) if (match := re.search(r"\[(\d+)\]$", name)) else bit)
                for part in parts for name, bits in part["outbits"].items() for bit in bits}
    false_outputs = sorted(_native_false_output_assertions(scratch))
    (tmp_path / "adapter-observation.json").write_text(json.dumps({
        "case": case, "native_status": status, "native_count": count, "detail": detail,
        "partitions": parts, "false_native_output_assertions": false_outputs,
        "native_reports": result["reports"]}, indent=2))
    assert {("q", 0), ("q", 1), ("r", 0), ("r", 1), ("phase", 0)} <= observed
    if case == "equivalent":
        assert result["ran"] and status == "PASS" and count == 0, (result, detail)
        passed = {path.parent.parent.name for path in (scratch / "strategies").glob("*/*/status")
                  if path.read_text().strip() == "PASS"}
        assert parts and {part["name"] for part in parts} <= passed
        assert not any("xbits" in line.partition(":")[0].split()[2:]
                       for line in (scratch / "partition.list").read_text().splitlines())
        assert all(not {"q", "r"} <= {name.split("[")[0] for name in part["outbits"]}
                   for part in parts)
    else:
        assert status == "FAIL" and count > 0, (result, detail)
        assert any(name.split("[")[0] in {"q", "r"}
                   for name in false_outputs)
