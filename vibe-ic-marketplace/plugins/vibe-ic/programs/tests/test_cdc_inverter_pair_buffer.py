"""A buffer written as two inverters adds no logic in front of a synchroniser."""
import shutil

import pytest

import _cdc_netlist as cdc

pytestmark = pytest.mark.skipif(not shutil.which("yosys"), reason="native Yosys required")

RTL = """module buffer_cell(input logic [1:0] in_i, output logic [1:0] out_o);
  logic [1:0] inv;
  assign inv = ~in_i;
  assign out_o = {out};
endmodule
module unit(input logic clk, other_i, input logic [1:0] link_i, output logic [1:0] out_o);
  logic [1:0] link, first, second;
  buffer_cell u_buffer(.in_i(link_i), .out_o(link));
  always_ff @(posedge clk) begin
    first <= {data};
    second <= {stage2};
  end
  assign out_o = second;
endmodule
"""


@pytest.mark.parametrize("out,data,stage2,findings", [
    ("~inv", "link", "first", 0),
    ("~inv", "link", "link", 2),
    ("~inv", "link & {2{other_i}}", "first", 2),
    ("~{inv[0] & inv[1], inv[0]}", "link", "first", 2),
], ids=["synchronised", "no-second-stage", "gate-after-buffer", "gate-inside-buffer"])
def test_inverter_pair_is_a_buffer_and_a_gate_is_not(tmp_path, out, data, stage2, findings):
    rtl = tmp_path / "phase2/stage1/rtl/unit.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text(RTL.replace("{out}", out).replace("{data}", data).replace("{stage2}", stage2))
    netlist = cdc.load(cdc.build(tmp_path, [rtl], "unit"))
    found = cdc.async_input_findings(netlist, lambda name: name == "link_i", calibrate=False)
    assert len(found) == findings, found
