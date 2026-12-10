"""Every consumer that stages an authored functional bench on a scan-inserted netlist binds the declared scan ports.

A functional bench written before scan insertion never names scan_enable / scan_in. Left unconnected on the
post-DFT netlist they float: the scan muxes read X (Step 77), the SDF INTERCONNECTs that start at them have no
net (Steps 75 and 96), and a shipped pattern is refused (Step 98). The consumers below are the ones that run an
authored bench on a post-DFT netlist; an RTL consumer needs none, because the RTL has no scan ports."""
import json
import re
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]


def _docs(project, values):
    docs = project / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps(
        {"fields": {"test_mode": {"functional_values": values}}}))


def test_declared_functional_values_keeps_only_levels_a_bench_can_tie(tmp_path):
    from sdf_gate_sim import declared_functional_values
    _docs(tmp_path, {"scan_enable": 0, "test_mode": 1, "pad": "x", "wide": 2, "flag": True})
    assert declared_functional_values(tmp_path) == {"scan_enable": 0, "test_mode": 1}


def test_declared_functional_values_is_empty_without_the_declaration(tmp_path):
    from sdf_gate_sim import declared_functional_values
    assert declared_functional_values(tmp_path) == {}
    _docs(tmp_path / "other", {})
    assert declared_functional_values(tmp_path / "other") == {}


@pytest.mark.parametrize("program, binding", [
    ("flow_activity.py", "declared_functional_values"),
    ("flow_native_verification.py", "declared_functional_values"),
    ("flow_native_verification.py", "connect_undriven_inputs"),
    ("flow_native_verification.py", "cocotb_shim_wrapper"),
    ("ate_pattern_replay.py", "undriven_input_levels"),
])
def test_post_dft_bench_consumers_bind_the_declared_ports(program, binding):
    assert re.search(r"\b" + binding + r"\b", (PROGRAMS / program).read_text()), (program, binding)


POST_DFT = """module unit(input clk, input rst, input [1:0] x, input scan_enable, input scan_in,
                 output p, output scan_out);
endmodule
"""


def _shim(tmp_path, declared):
    from _specrtl_common import parse_rtl_ports
    from flow_native_verification import cocotb_shim_wrapper
    ports = parse_rtl_ports(POST_DFT, "unit")[1]
    driven = {port.name: port.width for port in ports if port.direction == "input"}
    return cocotb_shim_wrapper("unit", ports, driven, False, declared)


def test_cocotb_shim_starts_the_declared_scan_enable_at_its_functional_level(tmp_path):
    shim = _shim(tmp_path, {"scan_enable": 0})
    assert "reg scan_enable = 1'b0;" in shim
    assert "reg scan_in;" in shim and "reg rst;" in shim and "reg [1:0] x;" in shim
    assert "wire p;" in shim and "wire scan_out;" in shim
    assert "unit dut(.clk(clk),.rst(rst),.x(x),.scan_enable(scan_enable),.scan_in(scan_in),.p(p),.scan_out(scan_out));" in shim


def test_cocotb_shim_leaves_every_undeclared_input_as_it_was(tmp_path):
    shim = _shim(tmp_path, {})
    assert " = " not in shim
    assert "reg scan_enable;" in shim and "reg scan_in;" in shim


def test_cocotb_shim_does_not_initialise_an_output_or_a_name_the_netlist_lacks(tmp_path):
    shim = _shim(tmp_path, {"p": 1, "absent": 1, "x": 1})
    assert "wire p;" in shim and "absent" not in shim
    assert "reg [1:0] x = 2'b01;" in shim
