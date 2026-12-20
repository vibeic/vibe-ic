"""cell_model_zero_delay: primitive delays leave the cell model Fault simulates, nothing else does."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cell_model_zero_delay as z

PAD = """`timescale 1ns / 1ps
module pad_bidir (OE, A, PAD, Y, IE, PU, PD);
	input OE, A, IE, PU, PD;
	inout PAD;
	output Y;
	supply0 gnd;
   	and #1 (Y, PAD, IE);
   	bufif1 #1 (PAD, A, OE);
 	rnmos #1 (PAD, gnd, ~OE && ~PU && PD);
specify
(A +=> PAD)=(1.000, 1.000);
endspecify
endmodule
module pad_in (PAD, Y);
	input PAD;
	output Y;
	buf #(1, 2) (Y, PAD);
endmodule
"""


def test_pad_primitive_delays_are_removed_and_logic_kept():
    text, removed = z.zero_delay(PAD)
    assert removed == 4
    assert "#1" not in text and "#(1, 2)" not in text
    for gate in ("and  (Y, PAD, IE);", "bufif1  (PAD, A, OE);", "rnmos  (PAD, gnd, ~OE && ~PU && PD);",
                 "buf  (Y, PAD);"):
        assert gate in text
    # specify blocks and the timescale stay: only primitive delays are touched
    assert "(A +=> PAD)=(1.000, 1.000);" in text and text.startswith("`timescale 1ns / 1ps")


def test_model_without_primitive_delays_is_byte_identical():
    cells = """module inv (I, ZN);
input I; output ZN;
  not MGM_BG_0 (ZN, I);
  specify (I => ZN) = (1.0, 1.0); endspecify
endmodule
module top (a, y);
  input a; output y;
  wide #(.W(8)) u_wide (.a(a), .y(y));
  inv u0 (.I(a), .ZN(y));
endmodule
"""
    assert z.zero_delay(cells) == (cells, 0)


def test_strength_assign_and_udp_delays_but_not_parameters_or_comments():
    text = """primitive my_udp (q, a);
output q; input a;
table 0 : 1 ; 1 : 0 ; endtable
endprimitive
module m (a, b, y, z, w);
  input a, b; output y, z, w;
  // buf #5 (y, a);  a delay in a comment is not a primitive delay
  buf (strong0, weak1) #2 (y, a);
  assign #3 z = a & b;
  my_udp #4 u1 (w, a);
  sub #(4) u2 (.a(a));
endmodule
"""
    out, removed = z.zero_delay(text)
    assert removed == 3
    assert "buf (strong0, weak1)  (y, a);" in out
    assert "assign  z = a & b;" in out
    assert "my_udp  u1 (w, a);" in out
    assert "sub #(4) u2 (.a(a));" in out
    assert "// buf #5 (y, a);" in out


def test_cli_rewrites_in_place_and_reports_the_count(tmp_path):
    model, report = tmp_path / "combined.v", tmp_path / "zero_delay.json"
    model.write_text(PAD)
    assert z.main([str(model), str(report)]) == 0
    assert json.loads(report.read_text())["primitive_delays_removed"] == 4
    assert "#1" not in model.read_text()
    model.write_text("module a; endmodule\n")
    before = model.stat().st_mtime_ns
    assert z.main([str(model), str(report)]) == 0
    assert json.loads(report.read_text())["primitive_delays_removed"] == 0
    assert model.stat().st_mtime_ns == before


def test_fault_atpg_run_simulates_the_zero_delay_model(tmp_path, monkeypatch):
    import subprocess
    import fault_atpg_run as fault

    synth, dft = tmp_path / "phase2/stage2/synth", tmp_path / "phase2/stage2/dft"
    synth.mkdir(parents=True)
    dft.mkdir()
    (tmp_path / "cells.v").write_text(PAD)
    (synth / "netlist.v").write_text("module core(input clk,input d,output q); MYDFF u0(.C(clk),.D(d),.Q(q)); endmodule\n")
    (dft / "cut_netlist.v").write_text("module core(input d,input u0,output q); assign q=d; endmodule\n")
    seen = {}

    def run(project, command, **kwargs):
        text = " ".join(command)
        if text.startswith("fault cut"):
            return 0, "", ""
        if "fault atpg" not in text:
            return 1, "", ""
        # the shell in front of `fault atpg` builds the model Fault will read
        prep = text[:text.index("fault atpg")].rstrip().removesuffix("&&")
        prep = prep.replace("/work", str(tmp_path)).replace("python3 ", f"{sys.executable} ")
        subprocess.run(["bash", "-c", prep], check=True)
        seen["model"] = (dft / "cell_model_combined.v").read_text()
        (dft / "coverage.yml").write_text("ratio: 0.5\nfaultPoints:\n- n0\n")
        (dft / "tv.json").write_text(json.dumps({"outputs": []}))
        return 0, "", ""

    monkeypatch.setattr(fault, "_run_docker", run)
    monkeypatch.setattr(fault, "_atpg_liberty_container_path", lambda *args: None)
    code, report = fault.run_fault(tmp_path, "phase2/stage2/synth/netlist.v", "clk", "custom", None, 4,
                                   cell_model_override="/work/cells.v", dff_cells_override="MYDFF",
                                   run_transition=False)
    assert "bufif1  (PAD, A, OE);" in seen["model"] and "#1" not in seen["model"]
    assert report["cell_model_primitive_delays_removed"] == 4
