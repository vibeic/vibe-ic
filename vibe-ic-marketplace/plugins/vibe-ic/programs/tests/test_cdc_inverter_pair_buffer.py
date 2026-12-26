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
module unit(input logic clk, other_i, input logic [1:0] link_i, output logic [1:0] out_o{tap_port});
  logic [1:0] link, first, second;
  buffer_cell u_buffer(.in_i(link_i), .out_o(link));
  always_ff @(posedge clk) begin
    first <= {data};
    second <= {stage2};
  end
  assign out_o = second;{tap_assign}
endmodule
"""


def build_buffer(tmp_path, out, data, stage2, *, tap=False):
    rtl = tmp_path / "phase2/stage1/rtl/unit.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text(RTL.format(out=out, data=data, stage2=stage2,
                              tap_port=", output logic [1:0] tap_o" if tap else "",
                              tap_assign=" assign tap_o = first;" if tap else ""))
    return cdc.load(cdc.build(tmp_path, [rtl], "unit"))


@pytest.mark.parametrize("out,data,stage2,findings", [
    ("~inv", "link", "first", 0),
    ("~inv", "link", "link", 2),
    ("~inv", "link & {2{other_i}}", "first", 2),
    ("~{inv[0] & inv[1], inv[0]}", "link", "first", 2),
], ids=["synchronised", "no-second-stage", "gate-after-buffer", "gate-inside-buffer"])
def test_inverter_pair_is_a_buffer_and_a_gate_is_not(tmp_path, out, data, stage2, findings):
    netlist = build_buffer(tmp_path, out, data, stage2)
    found = cdc.async_input_findings(netlist, lambda name: name == "link_i", calibrate=False)
    assert len(found) == findings, found


@pytest.mark.parametrize("out,indices", [("~in_i", [0, 1]), ("{~inv[1], inv[0]}", [0])])
def test_single_inversion_is_logic_per_bit(tmp_path, out, indices):
    netlist = build_buffer(tmp_path, out, "link", "first")
    metadata = {}
    cdc.async_input_findings(netlist, lambda name: name == "link_i",
                             calibrate=False, metadata=metadata)
    bits = netlist.ports["link_i"][1]
    assert metadata["port_bits"] == {("link_i", bits[i]) for i in indices}


@pytest.mark.parametrize("tap", [False, True])
def test_declared_synchroniser_requires_private_first_stage(tmp_path, tap):
    netlist = build_buffer(tmp_path, "~inv", "link", "first", tap=tap)
    rejected = []
    records = cdc.declared_async_input_synchronisers(
        netlist, {"link_i": ["L9"]}, rejected=rejected)
    assert {r["port_bit_index"] for r in records} == (set() if tap else {0, 1})
    assert {r["port_bit_index"] for r in rejected} == ({0, 1} if tap else set())
