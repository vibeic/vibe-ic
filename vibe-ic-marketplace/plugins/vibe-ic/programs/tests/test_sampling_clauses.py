import shutil
import subprocess

import pytest

import dff_edge_synth as emitter
import spec_artifact_registry as registry


PORTS = "module TopModule(input clk, input req, output reg hit); endmodule\n"
EVENT = "Detect when req changes from 1 to 0. The output is set for one cycle. "
POS = "Sample on the rising edge of clk."


@pytest.mark.parametrize("statement", [
    "Sample on the high-to-low transition of clk.",
    "While clk is low, update hit.",
    "Use the clock's 1 -> 0 transition.",
    "The clock goes low to latch the result.",
    "Sampling occurs at the trailing transition.",
    "Use a low level sensitive clock.",
    "If enabled, sample on the rising edge of clk.",
    POS + " Also update whenever clk goes low.",
    POS + " Ignore that sampling instruction.",
    "Sample on the rising edge of clk only when req is high.",
    "Sample on the rising edge of clk or when it goes low.",
    "Clock cycle starts at logic zero.",
    "Use the clock cycle after the low transition.",
    "Use the high-to-low transition.",
    "On the high phase of sys_clk.",
    POS + " Otherwise use the downward transition.",
])
def test_unknown_clock_clause(statement):
    prompt = PORTS + EVENT + statement
    assert emitter.synth(prompt) is None
    assert registry.generate(prompt) == (None, None)
    assert "dff_edge" not in {r["type"] for r in registry.detect(prompt)}


@pytest.mark.parametrize("statement", ["", POS, "Triggered by the positive edge of the clock."])
def test_data_transition(tmp_path, statement):
    kind, rtl = registry.generate(PORTS + EVENT + statement)
    assert kind == "dff_edge"
    assert ("convention" in rtl) == (not statement)
    source = tmp_path / "TopModule.v"
    source.write_text(rtl + """
module tb;
reg clk=0, req=1;
wire hit;
TopModule dut(clk,req,hit);
initial begin
  #2 clk=1; #2 clk=0; #2 clk=1; #1;
  if (hit !== 0) $fatal;
  req=0; #1 clk=0; #1;
  if (hit !== 0) $fatal;
  #1 clk=1; #1;
  if (hit !== 1) $fatal;
  #1 clk=0; #2 clk=1; #1;
  if (hit !== 0) $fatal;
  $finish;
end
endmodule
""")
    subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", source], cwd=tmp_path, check=True)
    subprocess.run(["vvp", "sim"], cwd=tmp_path, check=True)


@pytest.mark.skipif(not shutil.which("verilator"), reason="Verilator unavailable")
def test_numeric_lint(tmp_path):
    source = tmp_path / "TopModule.v"
    source.write_text(emitter.synth(PORTS + EVENT))
    subprocess.run(["verilator", "--lint-only", source], cwd=tmp_path, check=True)
