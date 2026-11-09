"""The equivalence checker must preserve native gated clock edges."""
from pathlib import Path
import gzip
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
