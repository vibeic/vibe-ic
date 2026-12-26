"""A fresh front door whose SoC top is still owed must not crash phase 2.

MEASURED on subservient x gf180mcuD, IC path (DIE), main 90738d258, a fresh
input-only copy on 8HD-3 (2026-09-29): rtl_gen fetched the reused core and
handed the SoC glue to `catalog-glue-author`, so `rtl/` held the core's leaves
and no `subservient` module. The generic full-stack TB
(`tb_subservient_full.v`, `subservient u_dut (`) was compiled inside the EDA
container and iverilog answered

    /foss/designs/<proj>/phase2/stage1/sim_full_stack/tb_subservient_full.v:36:
    error: Unknown module type: subservient

Two defects, one crash:
  1. the step booked that as FAIL "real structural defect" -- a design not
     written yet is not a structural defect;
  2. the detail quoted the stderr in the CONTAINER's spelling of the project,
     `_refuse_relocated_copy_in_record` read `/foss/designs/<proj>/...` as a
     relocated copy, and phase 2 died with `_RecordNamesRelocatedCopy` and no
     report at all.

Now: the top is NOT_MEASURED (awaiting_agent_pass) ONLY on positive evidence
that it is owed in THIS run -- the current rtl_gen result handed authoring to a
skill it staged, passed in by the caller -- AND no module of that name exists
anywhere under rtl/ (recursively, any accepted header form) nor in the TB.
Otherwise it is compiled and an Unknown-module error FAILs (review wave58 S1,
S2, S3, S5). Tool output from the container comes back in host spelling from
the container's own mount table.
The simulator and the docker client are stand-ins; the sources are synthetic.
"""
from __future__ import annotations

import sys
from pathlib import Path


PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))

import design_one_shot_runner as runner  # noqa: E402

CONT_ROOT = "/foss/designs"
TB = """`timescale 1ns/1ps
module tb_soc_top_full;
  reg i_clk = 0;
  reg i_rst = 1;
  wire o_led;
  always #10 i_clk = ~i_clk;
  // the design top instantiated from L9.top_ports
  soc_top u_dut (
    .i_clk(i_clk),
    .i_rst(i_rst),
    .o_led(o_led)
  );
  initial begin #100 $display("FULL_STACK_TB_DONE"); $finish; end
endmodule
"""
LEAF = "module core_leaf(input i_clk, output o_q); assign o_q = i_clk; endmodule\n"
TOP = ("module soc_top(input i_clk, input i_rst, output o_led);\n"
       "  core_leaf u_leaf(.i_clk(i_clk), .o_q(o_led));\nendmodule\n")
SKILL = ("---\nname: catalog-glue-author\ndescription: author the SoC glue\n"
         "---\n")
















def test_a_path_no_mount_covers_is_left_as_printed(monkeypatch):
    monkeypatch.setattr(runner, "_container_mounts",
                        lambda c: [("/data/x", CONT_ROOT),
                                   ("/same", "/same")])
    f = getattr(runner, "_container_text_to_host", None)
    assert f is not None
    text = ("/foss/designs/p/a.v:1: e\n/foss/designsX/p/b.v\n"
            "/foss/pdks/lib.v\n/same/q.v\n'/foss/designs'")
    assert f(text, "c") == ("/data/x/p/a.v:1: e\n/foss/designsX/p/b.v\n"
                            "/foss/pdks/lib.v\n/same/q.v\n'/data/x'")




# ---------------------------------------------------------------------------
# review wave58 (integrity, MAJOR): absence alone never books "owed".
# Each must FAIL (compiled, Unknown module / real error) -- on the old code
# they were NOT_MEASURED.
# ---------------------------------------------------------------------------


UNUSED = "module spare_unused(input a, output b); assign b = a; endmodule\n"


def test_a_bench_drives_the_inout_input_pads_of_the_chip(tmp_path):
    """A pad ring declares the pads of core inputs inout; a testbench variable may not connect to those."""
    import shutil
    import subprocess
    import full_stack_functional_tb as full_stack
    top = ("module chip(inout wire clk, inout wire [1:0] d, output wire [1:0] q);\n"
           "  bufif1 (pull0, pull1) off(clk, 1'b0, 1'b0);\n  core u_core(.clk(clk), .d(d), .q(q));\nendmodule\n"
           "module core(input clk, input [1:0] d, output reg [1:0] q); always @(posedge clk) q <= d; endmodule\n")
    bench = ("module tb; reg clk = 0; reg [1:0] d = 0; wire [1:0] q; always #5 clk = ~clk;\n"
             "  chip u_dut (.clk(clk), .d(d), .q(q));\n"
             "  initial begin d = 2; repeat (2) @(posedge clk); #1 $display(\"q=%0d\", q); $finish; end\nendmodule\n")
    ports = [("input", "", "clk"), ("input", "[1:0]", "d"), ("output", "[1:0]", "q")]
    text = full_stack.drive_inout_inputs(bench, "chip", top, ports)
    assert ".q(q)" in text and ".clk(clk)" not in text and ".d(d)" not in text
    assert full_stack.drive_inout_inputs(bench, "chip", top.replace("inout", "input"), ports) == bench
    unread = bench.replace("chip u_dut", "chip #(.W(2)) u_dut")
    assert full_stack.drive_inout_inputs(unread, "chip", top, ports) == unread
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        return
    (tmp_path / "top.v").write_text(top)
    for name, source, builds in (("authored", bench, False), ("driven", text, True)):
        (tmp_path / f"{name}.v").write_text(source)
        built = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", tmp_path / name, tmp_path / f"{name}.v",
                                tmp_path / "top.v"], capture_output=True, text=True)
        assert (built.returncode == 0) is builds, built.stderr
    assert "q=2" in subprocess.run(["vvp", "-n", tmp_path / "driven"], capture_output=True, text=True).stdout


def test_input_pad_bridge_preserves_open_resolved_nets_and_contention(tmp_path):
    import shutil
    import subprocess
    import full_stack_functional_tb as full_stack
    import pytest
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("native Icarus unavailable")
    # The core-input pads can be open or attached to a resolved testbench net.
    # The chip driver is deliberately enabled in the negative control.
    top = """module chip(inout wire d, inout wire sense, inout wire stimulus);
      assign sense = MUTANT ? 1'b0 : 1'bz;
    endmodule
    """
    bench = """module tb;
      reg stimulus = 1'b1;
      wire sense;
      pullup(sense);
      chip dut (.d(), .sense(sense), .stimulus(stimulus));
      initial begin
        #1;
        if (sense !== 1'b1 || dut.d !== 1'bz || dut.stimulus !== 1'b1)
          $fatal(1, "resolved pad or stimulus mismatch");
        $display("PASS pad");
        $finish;
      end
    endmodule
    """
    ports = [("input", "", name) for name in ("d", "sense", "stimulus")]
    for mutated in (False, True):
        chip = top.replace("MUTANT", "1'b1" if mutated else "1'b0")
        source = full_stack.drive_inout_inputs(bench, "chip", chip, ports)
        assert ".d()" in source and ".sense(sense)" in source
        assert ".stimulus(stimulus)" not in source
        (tmp_path / "chip.v").write_text(chip)
        (tmp_path / "tb.v").write_text(source)
        built = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", tmp_path / "sim",
                                tmp_path / "chip.v", tmp_path / "tb.v"], capture_output=True, text=True)
        assert built.returncode == 0, built.stderr
        result = subprocess.run(["vvp", "-n", tmp_path / "sim"], capture_output=True, text=True)
        assert (result.returncode == 0) is not mutated, result.stdout
        assert ("PASS pad" in result.stdout) is not mutated


def test_input_pad_bridge_preserves_net_actual_and_unreadable_bindings():
    import full_stack_functional_tb as full_stack
    top = "module chip(inout wire d); endmodule"
    ports = [("input", "", "d")]
    for source in (
        "module tb; wire logic d;\n chip dut(.d(d)); endmodule",
        "module tb; wire d; // reg d;\n chip dut(.d(d)); endmodule",
        "module tb; reg d;\n chip dut(.d()); endmodule",
        "module tb; reg d;\n chip dut(/* .d(d) */ .d()); endmodule",
        "module other; reg d; endmodule\nmodule tb; wire d;\n chip dut(.d(d)); endmodule",
        "module tb; reg d;\n if (1) begin: g wire d;\n chip dut(.d(d)); end endmodule",
    ):
        assert full_stack.drive_inout_inputs(source, "chip", top, ports) == source


def test_input_pad_bridge_keeps_native_net_resolution(tmp_path):
    import shutil
    import subprocess
    import full_stack_functional_tb as full_stack
    import pytest
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("native Icarus unavailable")
    ports = [("input", "", "d")]
    for source, driver, expected in (
        ("wire d; pulldown(d);", "1'b1", "1"),
        ("wire d; assign d = 1'b1;", "1'bz", "1"),
        ("wire d; assign d = 1'b1;", "1'b0", "x"),
    ):
        top = f"module chip(inout wire d); assign d = {driver}; endmodule"
        bench = f"""module tb; {source}
          chip dut(.d(d));
          initial begin #1; $display("pad=%b", d);
            if (d !== 1'b1) $fatal(1, "contention"); $finish; end
        endmodule"""
        rewritten = full_stack.drive_inout_inputs(bench, "chip", top, ports)
        assert rewritten == bench
        (tmp_path / "chip.v").write_text(top)
        (tmp_path / "tb.v").write_text(rewritten)
        built = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", tmp_path / "sim",
                                tmp_path / "chip.v", tmp_path / "tb.v"], capture_output=True, text=True)
        assert built.returncode == 0, built.stderr
        result = subprocess.run(["vvp", "-n", tmp_path / "sim"], capture_output=True, text=True)
        assert f"pad={expected}" in result.stdout
        assert (result.returncode == 0) is (expected == "1")


def test_input_pad_bridge_requires_procedural_stimulus(tmp_path):
    import shutil
    import subprocess
    import full_stack_functional_tb as full_stack
    import pytest
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("native Icarus unavailable")
    ports = [("input", "", "d")]
    top = "module chip(inout wire d); assign d = 1'b0; endmodule"
    cases = [
        ("logic d; assign d = 1'b1;", False, False),
        ("reg d;", False, False),
        ("wire d;", False, True),
        ("reg d;", True, True),
        ("logic d;", True, True),
    ]
    for decl, procedural, builds in cases:
        # A read-only net must retain DUT observation. An authored variable
        # without procedural input stimulus is not silently converted to a net:
        # the simulator must still reject the illegal inout connection.
        stimulus = "initial d = 1'b0;" if procedural else ""
        actual_check = "dut.d" if procedural else "d"
        bench = f"""module tb; {decl}
          chip dut(.d(d));
          {stimulus}
          initial begin #1; if ({actual_check} !== 1'b0) $fatal(1);
             $display("PASS pad"); $finish; end
        endmodule"""
        actual = full_stack.drive_inout_inputs(bench, "chip", top, ports)
        assert (actual != bench) is procedural
        (tmp_path / "chip.v").write_text(top)
        (tmp_path / "tb.v").write_text(actual)
        built = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", tmp_path / "sim",
                                tmp_path / "chip.v", tmp_path / "tb.v"], capture_output=True, text=True)
        assert (built.returncode == 0) is builds, built.stderr
        if builds:
            run = subprocess.run(["vvp", "-n", tmp_path / "sim"], capture_output=True, text=True)
            assert run.returncode == 0 and "PASS pad" in run.stdout, run.stdout
        elif decl == "reg d;":
            assert "Inout port expression must support continuous assignment" in built.stderr, built.stderr
        else:
            assert any(diagnostic in built.stderr.lower() for diagnostic in (
                "inout port expression must support continuous assignment",
                "unresolved", "multiple drivers", "cannot be driven by")), built.stderr


def test_bridge_refuses_ambiguous_variable_drivers():
    import full_stack_functional_tb as full_stack
    top = "module chip(inout wire d); endmodule"
    ports = [("input", "", "d")]
    for driver in ("assign d=1'b1;", "buf(d,1'b1);", "alias d = other;",
                   "other u(.out(d));", "initial force d=1'b1;"):
        bench = f"module tb; reg d=0; {driver}\n chip dut(.d(d)); endmodule"
        assert full_stack.drive_inout_inputs(bench, "chip", top, ports) == bench


def _neutral_stated_bus_pad_bench():
    """Current real stated-vector emitter on a wholly neutral bus fixture."""
    import stated_vector_bus_oracle_gen as emitter
    bus = {"clk": "clk", "rst": "reset_n", "cs": "cs", "we": "we",
           "address": "address", "write_data": "write_data", "read_data": "read_data",
           "error": None, "address_bits": 8, "rst_active_low": True}
    cmd = {"mode_bit": None, "init_bit": 0, "next_bit": None, "ctrl_name": "CTRL",
           "init_field": "start", "next_field": None, "mode_field": None,
           "status_name": "STATUS", "valid_field": "valid", "ready_field": None,
           "ctrl_addr": 0, "status_addr": 4, "ready_bit": None, "valid_bit": 0}
    # Neutral contract: empty source payload frames as 0x80,0x00; the device's
    # independently specified answer is their XOR plus XOR mask 0x25 = 0xA5.
    plan = {"bus": bus, "cmd": cmd, "case": "neutral_bus", "word_bits": 8,
            "in_window": {"addresses": [16, 17], "base": "IN"},
            "out_window": {"addresses": [32], "base": "OUT"}, "answer_words": 1,
            "mode_value": None, "mode_evidence": None, "blocks": 1,
            "message": {"kind": "literal", "hex": "", "bytes": 0},
            "message_source": "neutral fixture declaration", "answer_bits": 8,
            "answer_source": "neutral fixture declaration", "block_bits": 16,
            "len_field_bits": 8, "message_bits": 0, "poll_budget": 16,
            "answer_hex": "a5"}
    text, why = emitter.emit_stated_vector_bus_tb(plan, "chip")
    assert text and not why and "<= #(drive_delay)" in text
    ports = [(direction, "[7:0]" if port in ("address", "write_data", "read_data") else "", port)
             for direction, port in (("input", "clk"), ("input", "reset_n"),
             ("input", "cs"), ("input", "we"), ("input", "address"),
             ("input", "write_data"), ("output", "read_data"))]
    top = """module chip(inout wire clk,reset_n,cs,we,
      inout wire [7:0] address,write_data, output wire [7:0] read_data);
      reg [7:0] byte_a=0,byte_b=0,result=0; reg valid=0;
      always @(posedge clk) begin
        if (!reset_n) begin byte_a<=0; byte_b<=0; result<=0; valid<=0; end
        else if (cs && we) case(address)
          8'h10: byte_a<=write_data;
          8'h11: byte_b<=write_data;
          8'h00: if (write_data[0]) begin
            result<=byte_a ^ byte_b ^ 8'h25; valid<=1; end
        endcase
      end
      assign read_data=address==8'h04 ? {7'b0,valid} :
                       address==8'h20 ? result : 8'b0;
    endmodule"""
    return text, top, ports


def test_current_stated_bus_delay_preserves_procedural_pad_bridge():
    import full_stack_functional_tb as runner
    import re
    text, top, ports = _neutral_stated_bus_pad_bench()
    transformed = runner.drive_inout_inputs(text, "chip", top, ports)
    for direction, _, name in ports:
        direct = re.search(r"\." + name + r"\s*\(\s*" + name + r"\s*\)", transformed)
        assert bool(direct) is (direction == "output"), name
    assert transformed.count("<= #(drive_delay)") == text.count("<= #(drive_delay)")
    # A read of the resolved pad variable or a complex/unrecognized delay cannot
    # authorize a unilateral bridge; all other unchanged owners stay independent.
    observed = text.replace("endmodule", 'initial $display("%b",cs);\nendmodule')
    complex_delay = text.replace("cs <= #(drive_delay)", "cs <= #(drive_delay+1)")
    for source in (observed, complex_delay):
        actual = runner.drive_inout_inputs(source, "chip", top, ports)
        assert re.search(r"\.cs\s*\(\s*cs\s*\)", actual)


def test_current_stated_bus_delay_native_pad_bridge(tmp_path):
    import full_stack_functional_tb as runner
    import shutil
    import subprocess
    import pytest
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("native Icarus unavailable")
    text, top, ports = _neutral_stated_bus_pad_bench()
    driven = runner.drive_inout_inputs(text, "chip", top, ports)
    for name, bench, rtl, should_compile, should_pass in (
            ("unadapted", text, top, False, False),
            ("adapted", driven, top, True, True),
            ("wrong_result", driven, top.replace("8'h25", "8'h24"), True, False)):
        bench_path, rtl_path, binary = (tmp_path / f"{name}.tb.v", tmp_path / f"{name}.rtl.v", tmp_path / name)
        bench_path.write_text(bench); rtl_path.write_text(rtl)
        built = subprocess.run(["iverilog", "-g2012", "-s", "neutral_bus", "-o", binary, rtl_path, bench_path],
                               capture_output=True, text=True)
        assert (built.returncode == 0) is should_compile, built.stderr
        if should_compile:
            result = subprocess.run(["vvp", "-n", binary], capture_output=True, text=True)
            assert (result.returncode == 0 and "PASS:" in result.stdout) is should_pass, result.stdout
