import shutil
import subprocess

import pytest
import parametric_spec_extractor as params
import spec_artifact_dual_pass as dual
import spec_artifact_registry as registry
import dff_edge_synth as emitter


PORTS = "module TopModule(input clk, input req, output reg hit); endmodule\n"
SAMPLE = "Sample on the rising edge of clk. "
EVENT = "Detect the falling edge of req and pulse hit for one cycle."


@pytest.mark.parametrize("text,edge", [
    ("On the falling edge of req, pulse hit. " + SAMPLE, "falling"),
    ("Pulse hit on the falling edge of req. " + SAMPLE, "falling"),
    (EVENT, "falling"), (SAMPLE + EVENT, "falling"),
    ("Pulse hit when req changes from 1 to 0. " + SAMPLE, "falling"),
    ("Detect the rising edge of req on the falling edge of clk.", "rising"),
    ("Detect any edge of req. " + SAMPLE, "any"),
    (SAMPLE, None), ("On the rising edge of clock, copy req to hit.", None),
    ("Do not detect the falling edge of req.", None),
    ("Detect the falling edge of req. Detect the rising edge of ack.", None),
    ("Detect the rising edge of clk.", None),
    ("Detect when the clock signal changes from 0 to 1, set hit.", None),
    ("Detect the rising edge of strobe. Sample on the rising edge of strobe.", None),
    ("Detect the falling edge of req and the rising edge of ack.", None),
    ("Detect the falling edge of the input signal req. " + SAMPLE, "falling"),
])
def test_event(text, edge):
    expected = {"detect": "edge", "edge": edge} if edge else None
    assert params.extract_edge_detector(text) == expected
    assert [r["data"] for r in dual.program_baseline(text)
            if r["element_type"] == "edge_detector"] == ([expected] if edge else [])


@pytest.mark.parametrize("text", [
    "Detect any edge of clk.",
    "Detect when req changes from 1 to 0. The output should be set to 0.",
    "Detect when req changes from 1 to 0. The output should be set to 1 for two cycles.",
    "Detect when clk changes from 0 to 1.",
    "Detect the falling edge of ack and pulse hit for one cycle.",
    "Detect the falling edge of req.",
    "Do not detect the falling edge of req and pulse hit for one cycle.",
    "Detect the falling edge of req and pulse hit for two cycles.",
    "Detect the falling edge of req and pulse hit for one cycle. Sample on the falling edge of clk.",
    "Detect the falling edge of req and pulse hit for one cycle. Sample on the rising edge of other.",
])
def test_unbound(text):
    prompt = PORTS + "Sample on the positive edge of clk. " + text
    assert emitter.synth(prompt) is None
    assert "dff_edge" not in {r["type"] for r in registry.detect(prompt)}
    assert registry.generate(prompt) == (None, None)


def emitted(event=EVENT):
    prompt = PORTS + SAMPLE + event
    kind, rtl = registry.generate(prompt)
    assert kind == "dff_edge" and rtl == emitter.synth(prompt)
    assert "dff_edge" in {r["type"] for r in registry.detect(prompt)}
    return rtl


@pytest.mark.skipif(not shutil.which("verilator"), reason="Verilator unavailable")
def test_lint(tmp_path):
    source = tmp_path / "TopModule.v"
    source.write_text(emitted())
    subprocess.run(["verilator", "--lint-only", source], cwd=tmp_path, check=True)


@pytest.mark.parametrize("event", [EVENT, "Pulse hit on the falling edge of req for one cycle."])
def test_registered_pulse(tmp_path, event):
    source = tmp_path / "test.v"
    source.write_text(emitted(event) + """
module tb;
reg clk=0, req=0;
wire hit;
TopModule dut(clk,req,hit);
task sample(input value, input expected);
begin
  req=value; #2; clk=1; #1;
  if (hit !== expected) $fatal(1,"pulse mismatch");
  clk=0; #1;
end
endtask
initial begin
  #1; clk=1; #1; clk=0; #1;
  sample(1,0); sample(1,0); sample(0,1); sample(0,0);
  sample(1,0); sample(0,1); sample(1,0);
  $finish;
end
endmodule
""")
    subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", source], cwd=tmp_path, check=True)
    subprocess.run(["vvp", "sim"], cwd=tmp_path, check=True)
