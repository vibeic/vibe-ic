"""Pad port ordering and passive-rail decisions use the actual model context."""
from pathlib import Path

import pytest

import _pad_ring as pads
import io_pad_chip_top_gen as chip


def _ports(tmp_path: Path, text: str):
    model = tmp_path / "pad.v"
    model.write_text(text)
    return chip.io_bus_ports([model.read_text()])


def _pairs(tmp_path: Path, text: str):
    model = tmp_path / "rail.v"
    model.write_text(text)
    return pads.parse_verilog_rail_bridges(model.read_text()).get("rail_join", [])


def test_parameterized_pad_port_range_is_elaborated(tmp_path):
    got = _ports(tmp_path, """module generic_pad(DM);
parameter WIDTH = 3;
input [WIDTH-1:0] DM;
endmodule
""")
    assert got == {"generic_pad": {"DM": (2, 0)}}


def test_pad_port_range_uses_the_active_preprocessor_branch(tmp_path):
    got = _ports(tmp_path, """module generic_pad(DM);
`ifdef NARROW
input [3:0] DM;
`else
input [7:0] DM;
`endif
endmodule
""")
    assert got == {"generic_pad": {"DM": (7, 0)}}


def test_one_bit_indexed_pad_port_keeps_its_connection_range(tmp_path):
    got = _ports(tmp_path, "module generic_pad(DM); input [0:0] DM; endmodule\n")
    assert got == {"generic_pad": {"DM": (0, 0)}}


@pytest.mark.parametrize("timing", ["", "specify\nendspecify\n"])
def test_an_actual_direct_inout_identity_is_a_rail_connection(tmp_path, timing):
    got = _pairs(tmp_path, "module rail_join(A, B); inout A, B;\n"
                 + timing + "assign A = B; endmodule\n")
    assert got == [("A", "B")]


def test_an_inactive_identity_does_not_hide_active_model_behavior(tmp_path):
    got = _pairs(tmp_path, """`ifdef ENABLE_ALIAS
module rail_join(A, B); inout A, B; assign A = B; endmodule
`else
module rail_join(A, B); inout A, B; assign A = ~B; endmodule
`endif
""")
    assert not got


@pytest.mark.parametrize("body", [
    "assign A = B; assign C = 1'b1;",
    "assign #5 A = B;",
    "assign A = ~B;",
    "",
    "wire internal; assign internal = B; assign A = internal;",
])
def test_every_connection_must_be_an_untimed_direct_port_identity(tmp_path, body):
    got = _pairs(tmp_path, f"module rail_join(A, B, C); inout A, B, C; {body} endmodule\n")
    assert not got
