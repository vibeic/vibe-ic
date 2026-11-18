"""Native bounded step 35 with benchmark-data's abstract FakeRAM45 model."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from test_flow_dft_dedicated_output import native_design


MACRO = "fakeram45_2048x39"
DECLARATION = {
    "kind": "memory_test", "algorithm": "march_c_minus",
    "instance": "ram", "master": MACRO, "depth": 2048,
    "interface": "sync_1rw_active_high_bit_mask",
    "pins": dict(clk="clk", en="ce_in", we="we_in", addr="addr_in",
                 din="wd_in", mask="w_mask_in", dout="rd_out"),
    "signals": dict(mode="mode", rst_n="rst_n", start="start", done="done", fail="fail"),
}


WRAPPED_REQUESTS = [
    pytest.param({"ram": DECLARATION}, id="keyed-wrapper"),
    pytest.param([[DECLARATION]], id="double-list"),
    pytest.param([{"name": "legacy"}, [DECLARATION]], id="mixed-inventory-and-nested"),
    pytest.param([{"name": "legacy", "metadata": {"ram": DECLARATION}}], id="nested-in-dict-entry"),
    pytest.param({"a": [{"b": [[{"kind": "memory_test"}]]}]}, id="deep-tag-only"),
    pytest.param([{"a": {"b": [{"signals": None}]}}], id="deep-fields-only"),
    pytest.param([DECLARATION, "legacy"], id="request-with-non-object-entry"),
    pytest.param([dict(DECLARATION, extra={"ram": DECLARATION})], id="request-with-nested-request"),
]


# (L20 fields, expected outcome, expected refusal detail when applicable).
REQUEST_CASES = [
    pytest.param({}, "off", None, id="absent"),
    pytest.param({"bist_mbist": []}, "off", None, id="empty"),
    pytest.param({"bist_mbist": [{"name": "mbist0"}]}, "off", None, id="legacy-name"),
    pytest.param({"bist_mbist": [{"name": "memory_test"}]}, "off", None, id="name-is-not-tag"),
    pytest.param({"bist_mbist": [{"kind": "logic_test"}]}, "off", None, id="logic-only"),
    pytest.param({"bist_mbist": [{"kind": "memory_test"}]}, "refuse", "missing attachment fields", id="tag-only"),
    pytest.param({"bist_mbist": {"kind": "memory_test"}}, "refuse", "expected a list", id="tag-only-singleton"),
    pytest.param({"bist_mbist": DECLARATION}, "refuse", "expected a list", id="complete-singleton"),
    pytest.param({"bist_mbist": [{"name": "mbist0", "signals": None}]}, "refuse", "expected kind", id="fields-only"),
    pytest.param({"bist_mbist": [dict(DECLARATION, kind="memory_tests")]}, "refuse", "expected kind", id="mistag"),
    pytest.param({"bist_mbist": [dict(DECLARATION, depth=True)]}, "refuse", "positive integer depth", id="bad-depth"),
    pytest.param({"bist_mbist": [dict(DECLARATION, pins={})]}, "refuse", "named pins", id="bad-pin-table"),
    pytest.param({"bist_mbist": {"ram": [[{"name": "memory_test"}]]}}, "off", None, id="wrapped-inventory"),
    pytest.param({"bist_mbist": [DECLARATION]}, "attach", None, id="valid"),
    pytest.param({"bist_mbist": [{"name": "legacy"}, DECLARATION]}, "attach", None, id="flat-mixed"),
]


@pytest.mark.parametrize("fields, outcome, detail", REQUEST_CASES)
def test_mbist_request_classification(fields, outcome, detail):
    from flow_mbist import declared_memories

    if outcome == "refuse":
        from librelane.steps import StepError

        with pytest.raises(StepError, match=detail):
            declared_memories(fields)
    else:
        assert declared_memories(fields) == ([DECLARATION] if outcome == "attach" else [])


def step35(project, assets, declarations, *, scan=False, tap=False):
    from flow_config import create_native_flow
    from flow_dft_steps import ScanInsertion
    from librelane.common import Path as NativePath, Toolbox
    from librelane.state import DesignFormat, State

    fields = {} if declarations is None else {"bist_mbist": declarations}
    scan_ports, scan_cells = "", ""
    if scan:
        fields["scan_chains"] = [dict(clock="clk", scan_in="scan_in", scan_out="scan_out",
                                      scan_enable="scan_enable")]
        fields["test_mode"] = {"reset": {"signal": "rst_n", "shift_value": 1}}
        scan_ports = ", input scan_in,scan_enable, output scan_out,ff_q"
        scan_cells = "gf180mcu_fd_sc_mcu7t5v0__dffq_1 ff(.CLK(clk),.D(we),.Q(ff_q));"
    if tap:
        fields["jtag_tap"] = {"pins": {"TCK": "clk"}}
    (project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": fields}))
    netlist = project / "mapped.v"
    netlist.write_text(f"""module core(input clk,rst_n,mode,start,ce,we,
    input [10:0] addr, input [38:0] data,mask, output [38:0] q, output done,fail{scan_ports});
    {scan_cells}
    {MACRO} ram(.clk(clk),.ce_in(ce),.we_in(we),.addr_in(addr),
        .wd_in(data),.w_mask_in(mask),.rd_out(q));
endmodule
""")
    sdc = project / "clock.sdc"
    sdc.write_text("create_clock -name core_clock -period 20 [get_ports clk]\n")
    owner = create_native_flow("Classic", {
        "DESIGN_NAME": "core", "PDK": "gf180mcuD", "VERILOG_FILES": [str(netlist)],
        "CLOCK_PORT": "clk", "CLOCK_PERIOD": 20,
        "EXTRA_LEFS": [str(assets / f"{MACRO}.lef")],
        "EXTRA_LIBS": [str(assets / f"{MACRO}.lib")]}, design_dir=str(project),
        pdk_root=os.environ["PDK_ROOT"])
    state = State({DesignFormat.NETLIST: NativePath(str(netlist)), DesignFormat.SDC: NativePath(str(sdc))})
    config = owner.config.copy(CELL_VERILOG_MODELS=[
        *owner.config["CELL_VERILOG_MODELS"], NativePath(str(assets / f"{MACRO}.v"))])
    step = ScanInsertion(config, state)
    result = step.start(toolbox=Toolbox(str(project / "tool_tmp")), step_dir=str(project / "step35"))
    return step, result


@pytest.fixture(scope="module")
def fakeram_assets():
    folder = os.environ.get("VIBEIC_TEST_FAKERAM45")
    if not folder:
        pytest.skip("Set VIBEIC_TEST_FAKERAM45 to benchmark-data's edge_llm_accel FakeRAM45 asset directory")
    assets = Path(folder)
    for ext in ("v", "lef", "lib"):
        assert (assets / f"{MACRO}.{ext}").is_file()
    assert shutil.which("yosys")
    return assets


@pytest.mark.parametrize("inventory,label", [
    (None, "absent"), ([], "off"), ([{"name": "mbist0"}], "legacy"),
    ([{"name": "memory_test"}], "name-not-tag"),
    ({"ram": [[{"name": "memory_test"}]]}, "wrapped-inventory"),
], ids=["absent", "empty", "legacy", "name-not-tag", "wrapped-inventory"])
def test_step35_off(native_design, fakeram_assets, inventory, label):
    from librelane.state import DesignFormat

    _, state = step35(native_design, fakeram_assets, inventory, scan=True)
    assert state.metrics["scan_test_protocol_integrity"] == 0
    assert state.metrics["dft__scan__checked_edges"] > 0
    assert "dft__mbist__attached" not in state.metrics
    evidence = os.environ.get("VIBEIC_MBIST_EVIDENCE")
    for fmt in (DesignFormat.NETLIST, DesignFormat.POWERED_NETLIST, DesignFormat.ODB):
        path = Path(state[fmt])
        assert path.is_file()
        if evidence:
            shutil.copyfile(path, Path(evidence) / f"{label}-{path.name}")
    assert not (native_design / "step35/mbist").exists()


def test_mbist_missing_macro_is_not_measured(native_design, fakeram_assets):
    from librelane.steps import StepException

    with pytest.raises(StepException, match="NOT_MEASURED: MBIST cannot find macro absent"):
        step35(native_design, fakeram_assets, [dict(DECLARATION, instance="absent")])


@pytest.mark.parametrize("declaration", [DECLARATION, [dict(DECLARATION, kind="memory_tests")],
                                         [{"name": "mbist0", "signals": {}}],
                                         {"kind": "memory_test"}, [{"kind": "memory_test"}]],
                         ids=["singleton", "mistag", "fields-only", "tag-singleton", "tag-list"])
def test_mbist_malformed_request_does_not_fall_back_to_scan(native_design, fakeram_assets, declaration):
    from librelane.steps import StepError

    with pytest.raises(StepError, match="MBIST invalid L20 bist_mbist"):
        step35(native_design, fakeram_assets, declaration, scan=True)
    assert not (native_design / "step35/scan.tcl").exists()


@pytest.mark.parametrize("declaration", WRAPPED_REQUESTS)
def test_mbist_wrapped_request_refused_before_scan(native_design, fakeram_assets, declaration):
    from librelane.steps import StepError

    with pytest.raises(StepError, match="MBIST invalid L20 bist_mbist: expected a list of typed entries"):
        step35(native_design, fakeram_assets, declaration, scan=True)
    assert not (native_design / "step35/scan.tcl").exists()
    assert not (native_design / "step35/mbist").exists()


def test_mbist_rejects_overlapping_macro_terminals(native_design, fakeram_assets):
    from librelane.steps import StepError

    declaration = dict(DECLARATION, pins=dict(DECLARATION["pins"], en="addr_in[0]"))
    with pytest.raises(StepError, match=r"multiple roles resolve to ram/addr_in\[0\]"):
        step35(native_design, fakeram_assets, [declaration])
    assert not (native_design / "step35/mbist/merged.odb").exists()


@pytest.mark.parametrize("combined", ["scan", "tap"])
def test_mbist_combined_replay_is_not_measured(native_design, fakeram_assets, combined):
    from librelane.steps import StepException

    with pytest.raises(StepException, match="NOT_MEASURED: combined scan/TAP and MBIST replay is unsupported"):
        step35(native_design, fakeram_assets, [DECLARATION], **{combined: True})
    assert not (native_design / "step35/scan.tcl").exists()
    assert not (native_design / "step35/mbist").exists()


def test_mbist_native_attachment_is_not_a_coverage_pass(attached):
    from flow_engine import ToolResult, finish_step
    from flow_mbist import ATTACHED

    netlist, _, _, metrics = attached
    assert metrics[ATTACHED] == 1
    registry = Path(__file__).resolve().parents[2] / "flow/steps.json"
    row = next(row for row in json.loads(registry.read_text())["steps"]
               if row["name"] == "dft_architecture_and_insertion")
    native = ToolResult(ran=True, exit_code=0, metrics=dict(metrics),
                        native_steps=[{"name": "VibeIC.ScanInsertion", "status": "PASS",
                                       "ran": True, "exit_code": 0}])
    result = finish_step(netlist.parent, row, row["tool"], native, {},
                         {"always": True, "requires_scan": False, "requires_boundary_scan": False}, elapsed=0)
    assert result["native_steps"][0]["status"] == "PASS"
    assert result["status"] == "NOT_MEASURED"
    check, = result["metrics"]
    assert (check["metric"], check["status"], check["value"], check["missing"]) == (
        "mbist_fault_coverage", "NOT_MEASURED", None,
        "attached; March run on the real macro not performed in the flow")
    if evidence := os.environ.get("VIBEIC_MBIST_EVIDENCE"):
        fields = ("status", "native_steps", "metrics", "detail")
        (Path(evidence) / "step35-verdict.json").write_text(json.dumps(
            {key: result[key] for key in fields}, indent=2))


@pytest.fixture(scope="module")
def attached(tmp_path_factory, fakeram_assets):
    project = tmp_path_factory.mktemp("fake_ram_step35")
    (project / "phase1/generated_docs").mkdir(parents=True)
    step, state = step35(project, fakeram_assets, [DECLARATION])
    from librelane.state import DesignFormat
    from sdf_gate_sim import netlist_used_cells, verilog_model_closure

    netlist = Path(state[DesignFormat.NETLIST])
    models = verilog_model_closure([p for p in step.config["CELL_VERILOG_MODELS"]
                                    if Path(p).name != f"{MACRO}.v"],
                                   netlist_used_cells(netlist.read_text()))["files"]
    assert models
    if evidence := os.environ.get("VIBEIC_MBIST_EVIDENCE"):
        for p in (netlist, *sorted((project / "step35/mbist").glob("*.yosys.log"))):
            shutil.copyfile(p, Path(evidence) / p.name)
    return netlist, models, project / "step35/mbist/vibeic_mbist_0.v", state.metrics


# Each mutant modifies one named bit or a single pair of addresses in the
# benchmark model, not the test schedule, compared data or the controller.
FAULTS = {
    "stuck-at-0": "if (addr_in == 17) mem[17][4] <= 1'b0;",
    "stuck-at-1": "if (addr_in == 23) mem[23][9] <= 1'b1;",
    "transition-up": "if (addr_in == 19 && !mem[19][3] && wd_in[3]) mem[19][3] <= 1'b0;",
    "transition-down": "if (addr_in == 31 && mem[31][8] && !wd_in[8]) mem[31][8] <= 1'b1;",
    "coupling-up": "if (addr_in == 12 && !mem[12][2] && wd_in[2]) mem[13][2] <= ~mem[13][2];",
    "coupling-down": "if (addr_in == 19 && mem[19][7] && !wd_in[7]) mem[18][7] <= ~mem[18][7];",
    "address-decoder-low": (16, 17),
    "address-decoder-high": (1023, 2047),
}


def mutate(model, fault):
    injection = FAULTS.get(fault)
    if isinstance(injection, tuple):
        a, b = injection
        assert model.count("mem[addr_in]") == 3
        return model.replace("mem[addr_in]", f"mem[(addr_in == {a}) ? 11'd{b} : addr_in]")
    if injection:
        write = "mem[addr_in] <= (wd_in & w_mask_in) | (mem[addr_in] & ~w_mask_in);"
        assert model.count(write) == 1
        return model.replace(write, f"begin\n{write}\n{injection}\nend")
    return model


BENCH = """`timescale 1ns/1ps
module tb;
    reg clk=0, rst_n=0, mode=0, start=0, ce=0, we=0;
    reg [10:0] addr=0;
    reg [38:0] data=0, mask=0;
    wire [38:0] q;
    wire done,fail;
    core uut(.*);
    always #10 clk=~clk;
    initial begin
        // Verify functional write, masked write, and synchronous read with mode low.
        @(negedge clk); ce=1; we=1; addr=42; data=39'h12; mask='1;
        @(negedge clk); data=39'h1; mask=39'h1;
        @(negedge clk); we=0;
        @(negedge clk); if (q !== 39'h13) $fatal(1,"functional pass-through");
        ce=0; mode=1;
        @(negedge clk); rst_n=1; start=1;
        @(negedge clk); start=0;
        wait (done === 1'b1);
        @(negedge clk);
        case (fail)
            1'b0: $display("MBIST_DONE fail=0");
            1'b1: $display("MBIST_DONE fail=1");
            default: $fatal(1, "unknown MBIST verdict");
        endcase
        mode=0; ce=1; we=1; addr=42; data=39'h1c; mask='1;
        @(negedge clk); we=0;
        @(negedge clk); if (q !== 39'h1c) $fatal(1,"functional restore");
        $finish;
    end
    initial begin
        // March C- has 10 operations (5 registered reads) per address.
        repeat (15*2048+32) @(negedge clk);
        $fatal(1,"MBIST did not complete");
    end
endmodule
"""


@pytest.mark.parametrize("fault", ["clean", *FAULTS])
def test_step35_march_c_minus(tmp_path, attached, fakeram_assets, fault):
    netlist, models, _, _ = attached
    text = (fakeram_assets / f"{MACRO}.v").read_text()
    completed(tmp_path, [*models, netlist], mutate(text, fault), fault, int(fault != "clean"))


def completed(tmp_path, sources, model_text, label, expected):
    model = tmp_path / "macro.v"
    model.write_text(model_text)
    bench = tmp_path / "tb.v"
    bench.write_text(BENCH)
    executable = tmp_path / "sim.vvp"
    subprocess.run(["iverilog", "-g2012", "-DFUNCTIONAL", "-s", "tb", "-o", executable,
                    *sources, model, bench], check=True, timeout=60)
    sim = subprocess.run(["vvp", executable], check=True, timeout=60, capture_output=True, text=True)
    if evidence := os.environ.get("VIBEIC_MBIST_EVIDENCE"):
        (Path(evidence) / f"{label}.vvp.log").write_text(sim.stdout + sim.stderr)
    assert [line for line in sim.stdout.splitlines() if line.startswith("MBIST_DONE ")] == [
        f"MBIST_DONE fail={expected}"]
    return sim.stdout


@pytest.mark.parametrize("unknown", [False, True], ids=["clean", "returns-x"])
def test_mbist_generated_rtl_fails_unknown_read(tmp_path, attached, fakeram_assets, unknown):
    # Use the actual RTL emitted in step 35. Logic gates cannot distinguish
    # simulator X in silicon; this is specifically a four-state RTL test.
    _, _, controller, _ = attached
    wrapper = tmp_path / "core.v"
    wrapper.write_text(f"""module core(input clk,rst_n,mode,start,ce,we,
    input [10:0] addr, input [38:0] data,mask, output [38:0] q, output done,fail);
    wire ren, rwe;
    wire [10:0] ra;
    wire [38:0] rd, rm;
    vibeic_mbist_0 ctrl(.clk(clk),.rst_n(rst_n),.mode(mode),.start(start),.done(done),.fail(fail),
        .func_en(ce),.func_we(we),.func_addr(addr),.func_din(data),.func_mask(mask),.mb_dout(q),
        .ram_en(ren),.ram_we(rwe),.ram_addr(ra),.ram_din(rd),.ram_mask(rm));
    {MACRO} ram(.clk(clk),.ce_in(ren),.we_in(rwe),.addr_in(ra),
        .wd_in(rd),.w_mask_in(rm),.rd_out(q));
endmodule
""")
    text = (fakeram_assets / f"{MACRO}.v").read_text()
    if unknown:
        read = "rd_out <= mem[addr_in];"
        assert text.count(read) == 1
        text = text.replace(read, """if (addr_in == 17) begin
            rd_out <= 39'bx;
            $display("MBIST_MODEL_READ_X");
        end else """ + read)
    log = completed(tmp_path, [controller, wrapper], text,
                    "rtl-returns-x" if unknown else "rtl-clean", int(unknown))
    assert ("MBIST_MODEL_READ_X" in log) == unknown
