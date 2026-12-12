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


def test_only_recorded_supply_bonds_are_left_undriven():
    from flow_dft_steps import bench_directions
    from librelane.steps import StepException

    ports = {"clk": "INOUT", "d[0]": "INOUT", "d[1]": "INOUT", "q": "OUTPUT", "VCCD_PAD": "INOUT", "VPWR": "INOUT"}
    seen, bridged = bench_directions(ports, {"VPWR": 1}, {"clk": 1, "d": 2}, {"VCCD_PAD"})
    assert seen == {**ports, "clk": "INPUT", "d[0]": "INPUT", "d[1]": "INPUT"}
    assert bridged == {"clk", "d"}
    for extra in ({"io": "INOUT"}, {"OTHER_PAD": "INOUT"}):   # logical bidirectional, or an unrecorded pin
        with pytest.raises(StepException, match="bidirectional"):
            bench_directions({**ports, **extra}, {"VPWR": 1}, {"clk": 1, "d": 2}, {"VCCD_PAD"})


# Independent review (row 13b): an unrecorded inout pin can never let a broken flush pass.
CHAIN13B = {"clock": "clk", "scan_in": "sin", "scan_out": "so", "scan_enable": "shift"}
ALL13B = {"clk": "INOUT", "rst": "INOUT", "sin": "INOUT", "shift": "INOUT", "arst": "INOUT", "so": "OUTPUT",
          "VDDIO_PAD": "INOUT"}
CORE13B = ("module core(inout clk,inout rst,inout sin,inout shift,inout arst,inout VDDIO_PAD,output wire so);"
           "reg[3:0]q;always @(posedge clk or posedge arst) if(arst)q<=0; else if(shift)q<={sin,q[3:1]};"
           "assign so=q[0];endmodule\n")
FULL13B = {"clk": 1, "rst": 1, "sin": 1, "shift": 1, "arst": 1}


def test_supply_bond_left_undriven_flushes_healthy(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    from flow_dft_steps import bench_directions
    ports, bridged = bench_directions(ALL13B, {}, FULL13B, {"VDDIO_PAD"})
    (tmp_path / "tb.v").write_text(serial_bench_text(ports, bridged))
    (tmp_path / "core.v").write_text(CORE13B)
    built = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(tmp_path / "s.vvp"), str(tmp_path / "core.v"),
                            str(tmp_path / "tb.v")], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    ran = subprocess.run(["vvp", str(tmp_path / "s.vvp")], capture_output=True, text=True)
    assert ran.returncode == 0 and "errors=0" in ran.stdout, ran.stdout + ran.stderr


def serial_bench_text(ports, bridged):
    from flow_dft_steps import serial_bench
    return serial_bench("core", ports, CHAIN13B, {"signal": "rst", "shift_value": 0}, 4, 20, {}, bridged)


@pytest.mark.parametrize("missing", ["arst", "shift", "sin", "clk"])
def test_a_functional_pin_missing_from_the_binding_refuses(missing):
    from flow_dft_steps import bench_directions
    from librelane.steps import StepException
    with pytest.raises(StepException, match="bidirectional"):
        bench_directions(ALL13B, {}, {k: v for k, v in FULL13B.items() if k != missing}, {"VDDIO_PAD"})


def test_an_empty_binding_refuses():
    from flow_dft_steps import bench_directions
    from librelane.steps import StepException
    with pytest.raises(StepException, match="bidirectional"):
        bench_directions(ALL13B, {}, {}, set())


@pytest.mark.parametrize("fault", ("healthy", "stuck_output"))
def test_an_active_low_scan_enable_shifts_at_the_opposite_of_its_functional_level(tmp_path, fault):
    """L20 functional level 1 (active-low enable): the bench shifts with the enable at 0."""
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    import json
    from flow_dft_steps import serial_bench, shift_level

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    chain = {"clock": "clk", "scan_in": "sin", "scan_out": "so", "scan_enable": "shift_n"}
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [chain], "test_mode": {"functional_values": {"shift_n": 1}}}}))
    level = shift_level(tmp_path, chain)
    assert level == 0
    ports = {"clk": "INPUT", "rst": "INPUT", "sin": "INPUT", "shift_n": "INPUT", "so": "OUTPUT"}
    (tmp_path / "scan_tb.v").write_text(serial_bench("core", ports, chain, {"signal": "rst", "shift_value": 0},
                                                     4, 20, shift_level=level))
    observed = "1'b0" if fault == "stuck_output" else "q[0]"
    (tmp_path / "core.v").write_text("module core(input clk,rst,sin,shift_n,output wire so);reg[3:0]q;"
                                     "always @(posedge clk) if(!shift_n)q<={sin,q[3:1]};"
                                     f"assign so={observed};endmodule\n")
    compiled = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(tmp_path / "s.vvp"),
                               str(tmp_path / "core.v"), str(tmp_path / "scan_tb.v")], capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    ran = subprocess.run(["vvp", str(tmp_path / "s.vvp")], capture_output=True, text=True)
    assert (ran.returncode == 0) == (fault == "healthy"), ran.stdout + ran.stderr


def test_without_a_documented_functional_level_the_enable_shifts_at_1(tmp_path):
    from flow_dft_steps import shift_level
    assert shift_level(tmp_path, {"scan_enable": "se"}) == 1


@pytest.mark.parametrize(("transcript", "verdict"), [
    ("SCAN_FLUSH checked=32 errors=0\n", "PASS"),
    ("SCAN_FLUSH checked=32 errors=1\n", "FAIL"),
    ("", "NOT_MEASURED"),
    ("SCAN_FLUSH checked=32 errors=0", "NOT_MEASURED"),
    ("SCAN_FLUSH checked=0 errors=0\n", "NOT_MEASURED"),
    ("SCAN_FLUSH checked=31 errors=0\n", "NOT_MEASURED"),
    ("SCAN_FLUSH checked=32 errors=0\nSCAN_FLUSH checked=32 errors=0\n", "NOT_MEASURED"),
])
def test_physical_scan_replay_requires_complete_flush(tmp_path, monkeypatch, transcript, verdict):
    from types import SimpleNamespace

    import flow_dft_steps as scan
    from librelane.state import DesignFormat
    from librelane.steps import StepException

    chain = {"clock": "clk", "scan_in": "sin", "scan_out": "so", "scan_enable": "shift"}
    reset = {"signal": "rst", "shift_value": 0}
    config = {"DESIGN_NAME": "core", "DESIGN_DIR": tmp_path, "CLOCK_PERIOD": 20}
    step = SimpleNamespace(config=config, step_dir=tmp_path)
    cell = SimpleNamespace(getBits=lambda: 4)
    group = SimpleNamespace(getScanInsts=lambda: [cell])
    partition = SimpleNamespace(getScanLists=lambda: [group])
    item = SimpleNamespace(getScanPartitions=lambda: [partition])
    dft = SimpleNamespace(getScanChains=lambda: [item])
    block = SimpleNamespace(getDft=lambda: dft)
    monkeypatch.setattr(scan, "scan_intent", lambda *_a, **_kw: (chain, reset))
    monkeypatch.setattr(scan, "_block", lambda _path: (None, block))
    ports = {port: "OUTPUT" if port == "so" else "INPUT" for port in (*chain.values(), "rst")}
    monkeypatch.setattr(scan, "_interface", lambda *_: (ports, {}))
    monkeypatch.setattr(scan, "shift_level", lambda *_: 1)
    monkeypatch.setattr(scan, "simulate", lambda *_: transcript)
    state = {DesignFormat.ODB: tmp_path / "core.odb"}

    if verdict == "NOT_MEASURED":
        with pytest.raises(StepException, match="NOT_MEASURED"):
            scan.replay(step, state, scan.PhysicalScan.metric)
    else:
        result = scan.replay(step, state, scan.PhysicalScan.metric)
        assert result["dft__scan__checked_edges"] == 32
        assert result["scan_flush_errors"] == (verdict == "FAIL")
