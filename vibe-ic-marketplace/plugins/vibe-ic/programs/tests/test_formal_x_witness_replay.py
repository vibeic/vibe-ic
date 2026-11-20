"""An X-after-reset counterexample is replayed in 4-state simulation to name its X sources (diagnosis only)."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

WITNESS = """$timescale 1ns $end
$var integer 32 t smt_step $end
$scope module wrap $end
$var wire 1 a clk $end
$var wire 1 b rst_n $end
$var wire 4 c d $end
$scope module dut $end
$var wire 4 e state $end
$var wire 1 a clk $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
1a
0b
b0011 c
b0 e
#5
0a
#10
1a
1b
b1010 c
#15
0a
#20
1a
#25
0a
"""

DUMP = """$timescale 1ps $end
$scope module vibeic_witness_replay_tb $end
$scope module dut $end
$var wire 1 ! o $end
$var reg 4 " stale [3:0] $end
$var reg 1 # late $end
$var reg 2 $ busy $end
$scope module sub $end
$var reg 3 % deep $end
$upscope $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
x!
bxxxx "
x#
bxx $
bxxx %
#5000
0!
b10xx "
1#
b00 $
b1xx %
#15000
x!
b1x %
#30000
"""


def test_witness_inputs_are_read_per_step_and_the_clock_is_the_input_toggling_inside_a_step(tmp_path):
    from formal_x_witness_replay import witness_inputs

    trace = tmp_path / "trace.vcd"
    trace.write_text(WITNESS)
    steps, clocks, missing = witness_inputs(trace, [("clk", 1), ("rst_n", 1), ("d", 4), ("absent", 1)])
    assert clocks == ["clk"]
    assert missing == ["absent"]
    assert [step["d"] for step in steps] == ["0011", "1010", "1010"]
    assert [step["rst_n"] for step in steps] == ["0", "1", "1"]


def test_testbench_holds_the_documented_reset_then_drives_the_witness():
    from formal_x_witness_replay import testbench

    steps = [{"clk": "1", "rst_n": "1", "d": "0011"}, {"clk": "1", "rst_n": "1", "d": "1010"}]
    text = testbench("dut", [("clk", 1), ("rst_n", 1), ("d", 4)], [("q", 2)], steps, ["clk"], {"rst_n": 0}, 1)
    body = text[text.index("initial begin"):]
    first, second = body.split("    #5;\n")[0], body.split("    #5;\n")[2]
    assert "rst_n = 1'd0;" in first and "d = 4'b0011;" in first
    assert "rst_n = 1'b1;" in second and "d = 4'b1010;" in second
    assert "dut dut (.clk(clk), .rst_n(rst_n), .d(d), .q(q));" in text
    assert text.count("clk = 1'b1;") == 2


def test_x_sources_are_the_register_bits_never_known_since_reset_release(tmp_path):
    from formal_x_witness_replay import x_sources

    dump = tmp_path / "replay.vcd"
    dump.write_text(DUMP)
    failing, x_out, candidates = x_sources(dump, [("o", 1)], 1)
    assert failing == 2 and x_out == {"o": "0"}
    # stale[1:0] and sub.deep[0] stay X from release (step 1) to the last step; late and busy become known.
    assert candidates == {"stale": "1:0", "sub.deep": "0"}
    # A witness that runs one step past the violation: the failing step is still the first X step.
    dump.write_text(DUMP.replace("#30000\n", "#30000\n0!\n#40000\n"))
    failing, x_out, candidates = x_sources(dump, [("o", 1)], 1)
    assert failing == 2 and x_out == {"o": "0"} and candidates == {"stale": "1:0", "sub.deep": "0"}


def _project(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_and_reset_waveform": {
        "clocks": [{"name": "clk", "edge": "posedge"}], "resets": [{"name": "rst_n", "polarity": "active_low"}]}}))
    rtl = tmp_path / "dut.v"
    rtl.write_text("""module dut(input clk, input rst_n, input load, input show, input [3:0] d, output reg [3:0] q);
  reg [3:0] hold;
  always @(posedge clk) if (load) hold <= d;
  always @(posedge clk)
    if (!rst_n) q <= 4'd0;
    else q <= show ? hold : 4'd0;
endmodule
""")
    return rtl


def test_native_failing_proof_names_the_never_loaded_register(tmp_path):
    if any(shutil.which(tool) is None for tool in ("yosys", "sby", "iverilog", "vvp")):
        from _tool_probes import skip_not_verified
        skip_not_verified("witness replay needs yosys/sby/iverilog", "Run in the pinned EDA image")
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path)
    work = tmp_path / "native"
    work.mkdir()
    row = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["status"] == "FAIL" and row["unknown_after_reset"] == ["q"], row
    replay = row["witness_replay"]
    assert replay["replayed"] is True, replay
    assert replay["x_outputs"].get("q"), replay
    assert "hold" in replay["x_source_candidates"], replay
    assert "witness replay (4-state simulation) reproduces X on q" in row["detail"]


def test_native_passing_proof_has_no_replay(tmp_path):
    if any(shutil.which(tool) is None for tool in ("yosys", "sby")):
        from _tool_probes import skip_not_verified
        skip_not_verified("X-after-reset proof needs yosys/sby", "Run in the pinned EDA image")
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path)
    rtl.write_text(rtl.read_text().replace("always @(posedge clk) if (load) hold <= d;",
                                           "always @(posedge clk) if (!rst_n) hold <= 0; else if (load) hold <= d;"))
    work = tmp_path / "native"
    work.mkdir()
    row = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["status"] == "PASS", row
    assert "witness_replay" not in row


QUALIFIED = """$timescale 1ps $end
$scope module vibeic_witness_replay_tb $end
$scope module dut $end
$var wire 8 ! wd [7:0] $end
$var wire 1 " we $end
$var wire 4 # wa [3:0] $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
bx !
0"
bx #
#10000
b0 #
#20000
1"
#30000
b0 !
0"
#40000
"""


def test_x_payload_counts_only_where_its_proof_assertion_rejects_it(tmp_path):
    from formal_x_witness_replay import x_sources

    dump = tmp_path / "replay.vcd"
    dump.write_text(QUALIFIED)
    # wd is X from the start but its strobe we is known low until step 2; wa is X only at step 0 (reset).
    failing, x_out, _ = x_sources(dump, [("wd", 8), ("we", 1), ("wa", 4)], 1, watch=["wd"],
                                  qualified={"wd": ("we", True)})
    assert failing == 2 and x_out == {"wd": "7:0"}
    # Unqualified, the same payload fails at the first released step.
    failing, x_out, _ = x_sources(dump, [("wd", 8), ("we", 1), ("wa", 4)], 1, watch=["wd"])
    assert failing == 1 and x_out == {"wd": "7:0"}
