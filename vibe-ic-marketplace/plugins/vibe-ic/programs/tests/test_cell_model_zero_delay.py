"""cell_model_zero_delay: primitive delays leave the cell model Fault simulates, nothing else does."""
import json
import sys
from pathlib import Path

import pytest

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


LEFT_ALONE = {
    "latch": """module latch (s, r, q, qn);
  input s, r; output q, qn;
  nand #1 (q, s, qn);
  nand #1 (qn, r, q);
endmodule
""",
    "ring": """module ring (en, y);
  input en; output y; wire a;
  nand #2 (a, en, y);
  not #1 (y, a);
endmodule
""",
    "keeper": """module keeper (a, oe, pad);
  input a, oe; inout pad; wire k;
  bufif1 #1 (pad, a, oe);
  buf (weak0, weak1) #1 (pad, k);
  buf #1 (k, pad);
endmodule
""",
    "assign_loop": """module assign_loop (a, y);
  input a; output y; wire b;
  assign #1 b = a ^ y;
  assign #1 y = b;
endmodule
""",
    "switch": """module switch (a, b, en);
  inout a, b; input en;
  tranif1 #1 (a, b, en);
endmodule
""",
    "seq_udp": """primitive udp_dff (q, d, c);
  output q; reg q; input d, c;
  table ? (01) : ? : 0 ; endtable
endprimitive
module seq (d, c, q);
  input d, c; output q;
  udp_dff #1 u (q, d, c);
endmodule
""",
}


@pytest.mark.parametrize("name", sorted(LEFT_ALONE))
def test_a_module_whose_settled_state_can_depend_on_timing_keeps_its_delays(name):
    report = {}
    text, removed = z.zero_delay(LEFT_ALONE[name], report)
    assert (text, removed) == (LEFT_ALONE[name], 0)
    assert len(report["modules_left_with_delays"]) == 1
    reason = next(iter(report["modules_left_with_delays"].values()))
    assert reason.split()[0] in {"feedback", "bidirectional", "sequential"}


def test_only_the_timing_dependent_module_of_a_library_keeps_its_delays():
    report = {}
    text, removed = z.zero_delay(PAD + LEFT_ALONE["keeper"], report)
    assert removed == 4 and list(report["modules_left_with_delays"]) == ["keeper"]
    assert "bufif1  (PAD, A, OE);" in text and "bufif1 #1 (pad, a, oe);" in text


def test_pull_devices_keep_their_strengths():
    pulls = """module pulls (oe, a, pu, pad);
  input oe, a, pu; inout pad; supply1 pwr;
  bufif1 (strong0, strong1) #1 (pad, a, oe);
  rpmos #2 (pad, pwr, pu);
  pullup (weak1) (pad);
endmodule
"""
    text, removed = z.zero_delay(pulls)
    assert removed == 2
    assert "bufif1 (strong0, strong1)  (pad, a, oe);" in text and "rpmos  (pad, pwr, pu);" in text
    assert "pullup (weak1) (pad);" in text


def _iverilog():
    import shutil
    import subprocess
    exe = shutil.which("iverilog")
    if not exe:
        return None
    try:
        probe = subprocess.run([exe, "-V"], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return exe if probe.returncode == 0 else None


def test_zero_delay_pad_models_settle_to_the_same_values_and_strengths(tmp_path):
    """Exhaustive: every control and data input, the pad driven by the tester at
    0, 1 and z; the settled value and drive strength of every pin (%v) of the
    delayed and the zero-delay pad models must be identical."""
    import subprocess
    exe = _iverilog()
    if exe is None:
        pytest.skip("iverilog not available here (runs in the queued panel)")
    zero, removed = z.zero_delay(PAD)
    assert removed == 4
    rename = lambda text, tag: text.replace("module pad_bidir", f"module pad_bidir_{tag}").replace(
        "module pad_in", f"module pad_in_{tag}").replace("`timescale 1ns / 1ps", "")
    bench = "`timescale 1ns / 1ps\n" + rename(PAD, "d") + rename(zero, "z") + """
module tb;
  reg oe, a, ie, pu, pd; reg [1:0] ext;
  wire pad_d, pad_z, y_d, y_z, iy_d, iy_z;
  assign pad_d = ext == 0 ? 1'b0 : ext == 1 ? 1'b1 : 1'bz;
  assign pad_z = ext == 0 ? 1'b0 : ext == 1 ? 1'b1 : 1'bz;
  pad_bidir_d d (.OE(oe), .A(a), .PAD(pad_d), .Y(y_d), .IE(ie), .PU(pu), .PD(pd));
  pad_bidir_z z (.OE(oe), .A(a), .PAD(pad_z), .Y(y_z), .IE(ie), .PU(pu), .PD(pd));
  pad_in_d id (.PAD(pad_d), .Y(iy_d));
  pad_in_z iz (.PAD(pad_z), .Y(iy_z));
  integer i, bad;
  initial begin
    bad = 0;
    for (i = 0; i < 96; i = i + 1) begin
      {oe, a, ie, pu, pd} = i[4:0]; ext = i / 32;
      #10;
      $display("%0d %v %v %v %v %v %v", i, pad_d, pad_z, y_d, y_z, iy_d, iy_z);
      if ($sformatf("%v", pad_d) != $sformatf("%v", pad_z) || $sformatf("%v", y_d) != $sformatf("%v", y_z)
          || $sformatf("%v", iy_d) != $sformatf("%v", iy_z)) bad = bad + 1;
    end
    $display("BAD %0d", bad);
    $finish;
  end
endmodule
"""
    (tmp_path / "tb.v").write_text(bench)
    subprocess.run([exe, "-g2012", "-o", str(tmp_path / "a.out"), str(tmp_path / "tb.v")], check=True)
    vvp = Path(exe).with_name("vvp")
    out = subprocess.run([str(vvp), str(tmp_path / "a.out")], capture_output=True, text=True, check=True).stdout
    assert "BAD 0" in out, out
    assert len([line for line in out.splitlines() if line[:1].isdigit()]) == 96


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
