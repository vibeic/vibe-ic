"""Generated scan stimulus must not share identifiers with DUT ports."""
import shutil
import subprocess

import pytest


FORMER_HELPERS = ("p", "i", "expected", "errors", "checked", "bit_in", "pulse", "dut")


def run_chain(tmp_path, output, fault, extra_outputs=()):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    from flow_dft_steps import serial_bench

    ports = {"clk": "INPUT", "rst": "INPUT", "sin": "INPUT", "shift": "INPUT",
             output: "OUTPUT", **{name: "OUTPUT" for name in extra_outputs}}
    chain = {"clock": "clk", "scan_in": "sin", "scan_out": output, "scan_enable": "shift"}
    bench = tmp_path / "scan_tb.v"
    bench.write_text(serial_bench("core", ports, chain,
                                  {"signal": "rst", "shift_value": 0}, 4, 20))
    shifted = "{sin,q[3:1]}" if fault != "short_chain" else "{1'b0,sin,q[2:1]}"
    observed = "1'b0" if fault == "stuck_output" else "q[0]"
    extras = "".join(f",output wire {name}" for name in extra_outputs)
    assignments = "".join(f"assign {name}=1'b0;" for name in extra_outputs)
    design = tmp_path / "core.v"
    design.write_text("module core(input clk,rst,sin,shift,output wire " + output + extras + ");"
                      "reg[3:0]q;" + f"always @(posedge clk) if(shift)q<={shifted};"
                      + f"assign {output}={observed};" + assignments + "endmodule\n")
    executable = tmp_path / "scan.vvp"
    compiled = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(executable),
                               str(design), str(bench)], capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    measured = subprocess.run(["vvp", str(executable)], capture_output=True, text=True)
    assert (measured.returncode == 0) == (fault == "healthy"), measured.stdout + measured.stderr
    if fault == "healthy":
        assert "SCAN_FLUSH checked=32 errors=0" in measured.stdout
    else:
        assert "scan flush mismatch" in measured.stdout + measured.stderr


@pytest.mark.parametrize("output", (*FORMER_HELPERS, "serial_result"))
@pytest.mark.parametrize("fault", ("healthy", "stuck_output", "short_chain"))
def test_scan_output_can_use_any_former_helper_name(tmp_path, output, fault):
    run_chain(tmp_path, output, fault)


@pytest.mark.parametrize("fault", ("healthy", "stuck_output", "short_chain"))
def test_private_looking_ports_do_not_claim_the_generator_namespace(tmp_path, fault):
    ports = tuple(f"__vibeic_scan{suffix}_{name}"
                  for suffix in ("", "_") for name in FORMER_HELPERS)
    run_chain(tmp_path, "serial_result", fault, extra_outputs=ports)


@pytest.mark.parametrize("fault", ("healthy", "stuck_output", "short_chain"))
def test_receiver_pads_declared_inout_are_driven_through_a_bridge(tmp_path, fault):
    """A chip whose receiver pads are inout ports: the bench drives them through wires and flushes the chain."""
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    from flow_dft_steps import serial_bench

    ports = {"clk": "INPUT", "rst": "INPUT", "sin": "INPUT", "shift": "INPUT", "so": "OUTPUT"}
    chain = {"clock": "clk", "scan_in": "sin", "scan_out": "so", "scan_enable": "shift"}
    text = serial_bench("core", ports, chain, {"signal": "rst", "shift_value": 0}, 4, 20,
                        bridged={"clk", "rst", "sin", "shift"})
    assert ".clk(__vibeic_scan_pad_" in text and ".so(so)" in text
    (tmp_path / "scan_tb.v").write_text(text)
    shifted = "{sin,q[3:1]}" if fault != "short_chain" else "{1'b0,sin,q[2:1]}"
    observed = "1'b0" if fault == "stuck_output" else "q[0]"
    (tmp_path / "core.v").write_text("module core(inout clk,inout rst,inout sin,inout shift,output wire so);"
                                     f"reg[3:0]q;always @(posedge clk) if(shift)q<={shifted};"
                                     f"assign so={observed};endmodule\n")
    compiled = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(tmp_path / "scan.vvp"),
                               str(tmp_path / "core.v"), str(tmp_path / "scan_tb.v")], capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    measured = subprocess.run(["vvp", str(tmp_path / "scan.vvp")], capture_output=True, text=True)
    assert (measured.returncode == 0) == (fault == "healthy"), measured.stdout + measured.stderr


def test_pad_only_inout_ports_are_left_undriven_and_logical_bidirectionals_refuse():
    from flow_dft_steps import bench_directions
    from librelane.steps import StepException

    ports = {"clk": "INOUT", "d[0]": "INOUT", "d[1]": "INOUT", "q": "OUTPUT", "VCCD_PAD": "INOUT", "VPWR": "INOUT"}
    mapped = {"clk", "d", "q"}
    seen, bridged = bench_directions(ports, {"VPWR": 1}, {"clk": 1, "d": 2}, mapped)
    assert seen == {**ports, "clk": "INPUT", "d[0]": "INPUT", "d[1]": "INPUT"}
    assert bridged == {"clk", "d"}
    with pytest.raises(StepException, match="bidirectional"):
        bench_directions({**ports, "io": "INOUT"}, {"VPWR": 1}, {"clk": 1, "d": 2}, mapped | {"io"})
