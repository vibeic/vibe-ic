"""cell_model_zero_delay: primitive delays leave the cell model Fault simulates, nothing else does."""
import json
import re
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
   \tand #1 (Y, PAD, IE);
   \tbufif1 #1 (PAD, A, OE);
 \trnmos #1 (PAD, gnd, ~OE && ~PU && PD);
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
    report = {}
    assert z.zero_delay(cells, report) == (cells, 0)
    # the parameter override is not a delay, but the module is outside the modelled set and is named
    assert report == {"modules_stripped": {}, "modules_kept": {"top": "construct not modelled: instance of module wide"}}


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
endmodule
module top (a);
  input a;
  sub #(4) u2 (.a(a));
endmodule
"""
    report = {}
    out, removed = z.zero_delay(text, report)
    assert removed == 3
    assert "buf (strong0, weak1)  (y, a);" in out
    assert "assign  z = a & b;" in out
    assert "my_udp  u1 (w, a);" in out
    assert "sub #(4) u2 (.a(a));" in out
    assert "// buf #5 (y, a);" in out
    assert report["modules_stripped"] == {"m": 3}
    assert report["modules_kept"] == {"top": "construct not modelled: instance of module sub"}


def test_cli_rewrites_in_place_and_reports_the_count(tmp_path):
    model, report = tmp_path / "combined.v", tmp_path / "zero_delay.json"
    model.write_text(PAD)
    assert z.main([str(model), str(report)]) == 0
    written = json.loads(report.read_text())
    assert written["primitive_delays_removed"] == 4
    assert written["modules_stripped"] == {"pad_bidir": 3, "pad_in": 1} and written["modules_kept"] == {}
    assert z.read_report(report) == written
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
    assert len(report["modules_kept"]) == 1 and report["modules_stripped"] == {}
    reason = next(iter(report["modules_kept"].values()))
    assert reason.split()[0] in {"feedback", "bidirectional", "sequential"}


def test_only_the_timing_dependent_module_of_a_library_keeps_its_delays():
    report = {}
    text, removed = z.zero_delay(PAD + LEFT_ALONE["keeper"], report)
    assert removed == 4 and list(report["modules_kept"]) == ["keeper"]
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
    # disclosed in coverage.json: the original model stays listed, the simulated copy and its changes beside it
    assert report["cell_model"] == "/work/cells.v"
    assert report["cell_model_zero_delay"] == {
        "simulated_model": "phase2/stage2/dft/cell_model_combined.v",
        "simulated_by": "fault atpg fault simulation and its output-activation recovery",
        "zero_delay_copy": True, "primitive_delays_removed": 4,
        "modules_stripped": {"pad_bidir": 3, "pad_in": 1}, "modules_kept": {},
        "report": "phase2/stage2/dft/cell_model_zero_delay.json"}


# Closed-world admission: the nine structures an independent review found the
# first version stripped although they hold feedback or stored state. Each
# module must come back byte for byte and be named with the construct.
NOT_MODELLED = {
    "trireg_charge": ("""module c1 (a, en, y);
 input a, en; output y; trireg n;
 bufif1 #1 (n, a, en);
 buf #1 (y, n);
endmodule
""", "trireg net"),
    "net_declaration_assignment_loop": ("""module c2 (en, y);
 input en; output y;
 nand #1 (s, en, r);
 wire r = s;
 buf #1 (y, s);
endmodule
""", "net declaration assignment"),
    "primitive_instance_array_loop": ("""module c3 (en, y);
 input en; output y; wire [0:0] r, s;
 nand #1 (s[0], en, r[0]);
 buf #1 b [0:0] (r, s);
 buf #1 (y, s[0]);
endmodule
""", "primitive instance array"),
    "attributed_instance_loop": ("""module c4 (en, y);
 input en; output y;
 nand #1 (s, en, r);
 (* keep *) buf (r, s);
 buf #1 (y, s);
endmodule
""", "attribute"),
    "macro_delay_loop": ("""`define D 1
module c5 (en, y);
 input en; output y;
 nand #1 (s, en, r);
 buf `D (r, s);
 buf #1 (y, s);
endmodule
""", "macro"),
    "comma_list_assign_loop": ("""module c6 (en, y, p, q);
 input en, q; output y, p;
 nand #1 (s, en, r);
 assign p = q, r = s;
 buf #1 (y, s);
endmodule
""", "comma list in one assign"),
    "submodule_loop": ("""module sub (a, y); input a; output y; buf (y, a); endmodule
module c7 (en, y);
 input en; output y;
 nand #1 (s, en, r);
 sub u (.a(s), .y(r));
 buf #1 (y, s);
endmodule
""", "instance of module sub"),
    "always_block_loop": ("""module c8 (en, y);
 input en; output y; reg r;
 nand #1 (s, en, r);
 always @(s) r = s;
 buf #1 (y, s);
endmodule
""", "reg"),
    "nested_parenthesis_delay_loop": ("""module c9 (en, y);
 input en; output y;
 nand #1 (s, en, r);
 buf #((1)) (r, s);
 buf #1 (y, s);
endmodule
""", "delay it cannot parse"),
    # further constructs outside the modelled set
    "always_block": ("""module c10 (a, y);
 input a; output y;
 buf #1 (y, a);
 always @(a) $display(a);
endmodule
""", "always"),
    "string_literal_in_initial": ("""module c11 (a, y);
 input a; output y;
 buf #1 (y, a);
 initial $display("x;buf #1 (q, a);");
endmodule
""", "initial"),
    "net_delay": ("""module c12 (a, y);
 input a; output y; wire #1 n;
 buf #1 (n, a);
 buf (y, n);
endmodule
""", "net delay"),
    "tri0_net": ("""module c13 (a, en, y);
 input a, en; output y; tri0 n;
 bufif1 #1 (n, a, en);
 buf #1 (y, n);
endmodule
""", "tri0 net"),
    "list_of_instances": ("""module c14 (a, y, z);
 input a; output y, z;
 buf #1 (y, a), (z, a);
endmodule
""", "list of buf instances"),
    "parameter": ("""module c15 (a, y);
 input a; output y; parameter D = 1;
 buf #D (y, a);
endmodule
""", "parameter"),
    "parameter_port_list": ("""module c16 #(parameter D = 1) (a, y);
 input a; output y;
 buf #D (y, a);
endmodule
""", "module header"),
    "generate_block": ("""module c17 (a, y);
 input a; output y;
 generate buf #1 (y, a); endgenerate
endmodule
""", "generate"),
    "define_inside_module": ("""module c18 (a, y);
 input a; output y;
`define W 1
 buf #1 (y, a);
endmodule
""", "compiler directive `define"),
    "function_call_in_assign": ("""module c19 (a, y);
 input a; output y;
 function f; input x; f = x; endfunction
 assign #1 y = f(a);
endmodule
""", "function"),
    "concatenated_assign_target": ("""module c20 (a, y, z);
 input a; output y, z;
 assign #1 {y, z} = {a, a};
endmodule
""", "assign target is not a single net"),
    "delay_with_unit": ("""module c21 (a, y);
 input a; output y;
 buf #1ns (y, a);
endmodule
""", "delay it cannot parse"),
    "default_nettype_trireg": ("""`default_nettype trireg
module c22 (a, en, y);
 input a, en; output y;
 bufif1 #1 (n, a, en);
 buf #1 (y, n);
endmodule
""", "default_nettype trireg"),
    "ansi_trireg_port": ("""module c23 (input a, en, inout trireg n, output y);
 bufif1 #1 (n, a, en);
 buf #1 (y, n);
endmodule
""", "module header"),
    "ansi_reg_port": ("""module c24 (input a, output reg y, output z);
 buf #1 (z, a);
endmodule
""", "module header"),
}


@pytest.mark.parametrize("name", sorted(NOT_MODELLED))
def test_a_module_with_a_construct_outside_the_modelled_set_is_kept_and_named(name):
    text, construct = NOT_MODELLED[name]
    report = {}
    assert z.zero_delay(text, report) == (text, 0)
    assert report["modules_stripped"] == {}
    reasons = [reason for module, reason in report["modules_kept"].items() if module != "sub"]
    assert len(reasons) == 1 and reasons[0].startswith("construct not modelled: ") and construct in reasons[0], reasons


FEEDBACK = {
    # a loop through a bit select of a vector is a loop of the vector
    "bit_select": """module f1 (en, y);
 input en; output y; wire [1:0] s; wire r;
 nand #1 (s[0], en, r);
 buf #1 (r, s[1]);
 buf (y, s[0]);
endmodule
""",
    # the index of a select is read too
    "select_index": """module f2 (a, y);
 input [1:0] a; output y; wire b;
 assign #1 y = a[b];
 assign b = y;
endmodule
""",
    # escaped identifiers holding characters that would split a statement
    "escaped_names": """module f3 (en, y);
 input en; output y;
 nand #1 (\\s;1 , en, \\r(0) );
 buf (\\r(0) , \\s;1 );
 buf (y, \\s;1 );
endmodule
""",
    "self_loop": """module f4 (y);
 output y;
 not #1 (y, y);
endmodule
""",
    "pull_device_into_loop": """module f5 (en, y);
 input en; output y;
 pullup (weak1) (r);
 nand #1 (r, en, y);
 not (y, r);
endmodule
""",
}


@pytest.mark.parametrize("name", sorted(FEEDBACK))
def test_feedback_is_found_through_selects_escaped_names_and_pull_devices(name):
    report = {}
    assert z.zero_delay(FEEDBACK[name], report) == (FEEDBACK[name], 0)
    assert next(iter(report["modules_kept"].values())).startswith("feedback through net ")


def test_parser_cases_of_the_review_strip_only_the_delay():
    cases = {
        "assign_strength_delay": ("""module c (a, y);
 input a; output y;
 assign (weak0, weak1) #1 y = a;
 pullup (y);
endmodule
""", ["assign (weak0, weak1)  y = a;", "pullup (y);"], 1),
        "comment_mix": ("""module c (a, y);
 input a; output y; /* buf #1 (z, a); */
 buf /* c */ #1 (y, a);
endmodule
""", ["/* buf #1 (z, a); */", "buf /* c */  (y, a);"], 1),
        "mintypmax": ("""module c (a, e, y);
 input a, e; output y;
 bufif1 #(1:2:3, 4:5:6, 7:8:9) (y, a, e);
 notif0 # (1.5, 2.5) (y, a, e);
endmodule
""", ["bufif1  (y, a, e);", "notif0  (y, a, e);"], 2),
        "udp_delay": ("""primitive u_and (o, a, b);
 output o; input a, b;
 table 1 1 : 1; 0 ? : 0; ? 0 : 0; endtable
endprimitive
module c (a, b, y);
 input a, b; output y;
 u_and #2 (y, a, b);
endmodule
""", ["u_and  (y, a, b);"], 1),
        "escaped_and_ansi": ("""module c (input wire a, input b, output \\y.out );
 cmos #(1, 2) \\g$1 (\\y.out , a, b, 1'b0);
 assign #(1:1:2) w = {a, b[0]} == 2'b10 ? a : ~b;
endmodule
""", ["cmos  \\g$1 (\\y.out , a, b, 1'b0);", "assign  w = {a, b[0]} == 2'b10 ? a : ~b;"], 2),
    }
    for name, (text, kept_lines, count) in cases.items():
        report = {}
        out, removed = z.zero_delay(text, report)
        assert removed == count and report["modules_kept"] == {}, (name, report)
        for line in kept_lines:
            assert line in out, (name, out)
        # nothing but the delays (and the blank after each) changed
        squeeze = lambda t: re.sub(r"\s+", " ", t)
        expected = re.sub(r"/\*.*?\*/|#\s*(?:\([^()]*\)|[\w.]+)\s*",
                          lambda m: m.group(0) if m.group(0).startswith("/*") else " ", text)
        assert squeeze(out) == squeeze(expected), (name, out)


def test_read_report_is_none_unless_complete(tmp_path):
    path = tmp_path / "r.json"
    assert z.read_report(path) is None                      # missing
    for body in ("", "{", "[]", '{"primitive_delays_removed": 3}',
                 '{"primitive_delays_removed": "3", "modules_stripped": {}, "modules_kept": {}}',
                 '{"primitive_delays_removed": null, "modules_stripped": {}, "modules_kept": {}}',
                 '{"primitive_delays_removed": -1, "modules_stripped": {}, "modules_kept": {}}',
                 '{"primitive_delays_removed": 1, "modules_stripped": [], "modules_kept": {}}'):
        path.write_text(body)
        assert z.read_report(path) is None, body
    path.write_text('{"primitive_delays_removed": 0, "modules_stripped": {}, "modules_kept": {}}')
    assert z.read_report(path)["primitive_delays_removed"] == 0


def test_disclosure_names_the_copy_the_stripped_and_the_kept_modules():
    summary = {"zero_delay_copy": True, "primitive_delays_removed": 10,
               "modules_stripped": {"pad_in": 1, "pad_bidir": 4},
               "modules_kept": {"keeper": "feedback through net k"}}
    text = z.disclosure(summary)
    assert "zero-delay copy of the cell model: 10 primitive delays removed from pad_bidir, pad_in" in text
    assert "original models stay listed in coverage.json" in text
    assert "Modules left with their delays: keeper (feedback through net k)." in text
    assert z.disclosure({"primitive_delays_removed": 0, "modules_stripped": {}, "modules_kept": {}}) == ""
    assert "No primitive delay was removed" in z.disclosure(
        {"primitive_delays_removed": 0, "modules_stripped": {}, "modules_kept": {"top": "construct not modelled: reg"}})
    assert "not known" in z.disclosure(None)


@pytest.mark.parametrize("driver,reader", [(r"\r ", "r"), ("r", r"\r ")])
def test_escaped_alias_closes_feedback_loop(driver, reader):
    text = f"""module ring (input en, output y);
 nand #1 (s, en, {reader});
 buf #1 ({driver}, s);
 buf #1 (y, s);
endmodule
"""
    report = {}
    assert z.zero_delay(text, report) == (text, 0)
    assert report["modules_kept"]["ring"].startswith("feedback through net ")


@pytest.mark.parametrize("nettype", ["wire", "trireg"])
def test_default_nettype_after_endmodule(nettype):
    text = f"""module first; endmodule `default_nettype {nettype}
module pad (input a, en, output y);
 bufif1 #1 (\\n , a, en);
 buf #1 (y, n);
endmodule
"""
    report = {}
    result = z.zero_delay(text, report)
    if nettype == "wire":
        assert result == (text.replace("#1", ""), 2)
    else:
        assert result == (text, 0)
        assert "default_nettype trireg" in report["modules_kept"]["pad"]
