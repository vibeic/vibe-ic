"""Neutral bidirectional-storage model: real dual-backend stimulus, not a waiver."""
from pathlib import Path
import hashlib
import json
import shutil
import subprocess

import pytest

import _sim_inout_harness as H
from _sim_results_bridge import parse_junit

RTL = """module bus_cell (
    input wire clk, input wire rst, input wire wr,
    input wire [1:0] rd_mask, inout wire [1:0] pad,
    output wire [1:0] stored
);
reg [1:0] q;
always @(posedge clk) begin
    if (rst) q <= 2'b00;
    else if (wr) q <= pad;
end
assign stored = q;
assign pad[0] = rd_mask[0] ? q[0] : 1'bz;
assign pad[1] = rd_mask[1] ? q[1] : 1'bz;
endmodule
"""
MODEL = """VIBEIC_INOUT_HARNESS = True
import cocotb
from cocotb.triggers import Timer
from _inout_observation import drive, observe

async def settle():
    await Timer(2, unit="ns")

async def pulse(dut):
    dut.clk.value = 0
    await settle()
    dut.clk.value = 1
    await settle()
    dut.clk.value = 0
    await settle()

@cocotb.test()
async def all_transactions(dut):
    dut.clk.value = 0
    dut.rst.value = 1
    dut.wr.value = 0
    dut.rd_mask.value = 0
    drive(dut, "pad", 0, 0)
    await pulse(dut)
    assert int(dut.stored.value) == 0
    dut.rst.value = 0
    await settle()
    observe(dut, "pad", 3, 0)
    for datum in (3, 0, 1, 2):
        dut._log.info("TRAFFIC datum=%d", datum)
        drive(dut, "pad", 3, datum)
        dut.wr.value = 1
        await settle()
        observe(dut, "pad", 0, datum)
        await pulse(dut)
        assert int(dut.stored.value) == datum
        dut.wr.value = 0
        drive(dut, "pad", 0, datum)
        await settle()
        observe(dut, "pad", 3, 0)
        for mask in (1, 2, 3):
            dut._log.info("TRAFFIC mask=%d", mask)
            dut.rd_mask.value = mask
            await settle()
            observe(dut, "pad", 3 ^ mask, datum)
        dut.rd_mask.value = 0
        await settle()
        observe(dut, "pad", 3, 0)
    dut._log.info("PROFESSIONAL_TB PASS")
"""
MUTATIONS = {
    "clean": None,
    "wrong_idle_drive": ("rd_mask[0] ? q[0] : 1'bz", "rd_mask[0] ? q[0] : 1'b0"),
    "contending_driver": ("rd_mask[1] ? q[1] : 1'bz", "(rd_mask[1] || wr) ? q[1] : 1'bz"),
    "bad_capture": ("q <= pad", "q <= ~pad"),
    "missing_read_driver": ("rd_mask[1] ? q[1] : 1'bz", "(rd_mask[1] && wr) ? q[1] : 1'bz"),
    "corrupt_read_data": ("rd_mask[0] ? q[0] : 1'bz", "rd_mask[0] ? ~q[0] : 1'bz"),
    "wrong_lane_mask": ("rd_mask[0] ? q[0] : 1'bz", "rd_mask[1] ? q[0] : 1'bz"),
}


def native():
    if not all(shutil.which(tool) for tool in
               ("yosys", "iverilog", "vvp", "verilator", "verilator_coverage", "cocotb-config", "make")):
        pytest.skip("Pinned native RTL simulation tools required")


def fixture(root, variant="clean", owner=False):
    rtl = root / "phase2/stage1/rtl/bus_cell.v" if owner else root / "bus_cell.v"
    rtl.parent.mkdir(parents=True, exist_ok=True)
    mut = MUTATIONS[variant]
    if mut:
        assert RTL.count(mut[0]) == 1
    rtl.write_text(RTL.replace(*mut) if mut else RTL)
    if owner:
        docs = root / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"fields": {
            "top_module": "bus_cell",
            "top_ports": [{"name": name, "dir": direction, "width": width}
                          for name, direction, width in (
                              ("clk", "input", 1), ("rst", "input", 1), ("wr", "input", 1),
                              ("rd_mask", "input", 2), ("pad", "inout", 2), ("stored", "output", 2))],
            "clocks": [{"name": "clk", "edge": "posedge", "period_ns": 6}],
            "reset_domains": [{"name": "rst", "polarity": "active_high", "sync": "sync"}]}}))
        tb = root / "phase2/stage1/sim_professional/bus_cell/expert_reference_tb.py"
    else:
        tb = root / "tb_reference.py"
    tb.parent.mkdir(parents=True, exist_ok=True)
    tb.write_text(MODEL)
    return rtl, tb


def test_render_preserves_ranges_and_binding():
    report = {"modules": {"unit": {"ports": {
        "a": {"direction": "input", "bits": [2]},
        "io": {"direction": "inout", "bits": [3, 4], "offset": 7, "upto": 1},
        "b": {"direction": "output", "bits": [5], "signed": 1},
    }}}}
    generated = H.render(report, "unit", {"DEPTH": "2"})
    assert "input wire [7:8] io__drive_en" in generated
    assert "unit #(.DEPTH(2)) unit(" in generated
    assert "assign io__is_z[7] = (io__bus[7] === 1'bz);" in generated
    assert "assign io__is_z[8] = (io__bus[8] === 1'bz);" in generated
    assert "output wire signed b" in generated
    assert H.verilator_identifier("pad__drive_en") == "pad___05Fdrive_en"
    assert H.native_aliases(["pad__drive_en"])["pad___05Fdrive_en"] == "pad__drive_en"
    with pytest.raises(ValueError):
        H.native_aliases(["pad__drive_en", "pad___05Fdrive_en"])
    assert not H.opted_in('x = "VIBEIC_INOUT_HARNESS"')
    assert H.opted_in(MODEL)
    with pytest.raises(ValueError):
        H.opted_in("VIBEIC_INOUT_HARNESS = bool(1)")


@pytest.mark.parametrize("ports", [
    {"x": {"direction": "input", "bits": [2]}},
    {"x": {"direction": "inout", "bits": ["z"]}},
    {"x": {"direction": "inout", "bits": [2, 2]}},
    {"x": {"direction": "inout", "bits": [2]}, "x__bus": {"direction": "input", "bits": [3]}},
    {"x[0]": {"direction": "inout", "bits": [2]}},
    {"x": {"direction": "inout", "bits": [2]}, "x___05Fdrive_en": {"direction": "input", "bits": [3]}},
    {"x": {"direction": "inout", "bits": [2]}, "y": {"direction": "inout", "bits": [2]}},
])
def test_unsupported_ports_refuse(ports):
    with pytest.raises(ValueError):
        H.render({"modules": {"unit": {"ports": ports}}}, "unit", {})


@pytest.mark.parametrize("variant", MUTATIONS)
def test_direct_native_adapter_both_backends(tmp_path, variant):
    native()
    from flow_native_adapters import Commands, simulation
    import verilator_coverage_measure as V

    rtl, tb = fixture(tmp_path, variant)
    original_rtl = rtl.read_bytes()
    original_model = tb.read_bytes()
    out = tmp_path / "native"
    out.mkdir()
    result = simulation(tmp_path, out, {"rtl": [str(rtl)], "top": "bus_cell",
                        "testbenches": [str(tb)]}, Commands(out))
    (tmp_path / "result.json").write_text(json.dumps(result, indent=2))
    assert rtl.read_bytes() == original_rtl and tb.read_bytes() == original_model
    run = out / "testbench_1"
    four, two = run / "functional/results.xml", run / "coverage/results.xml"
    assert (run / "functional" / H.SOURCE).read_bytes() == (run / "coverage" / H.SOURCE).read_bytes()
    if variant == "clean":
        assert result["exit_code"] == result["metrics"]["assertion_failures"] == 0, result
        assert H.same_passing_suite(four, two, tb.stem)
        assert result["metrics"]["coverage_line_pct"] == 100
        assert result["metrics"]["coverage_toggle_pct"] == 100
        dat = run / "coverage/coverage.dat"
        assert dat.is_file()
        parsed = V.parse_coverage_dat(str(dat))
        line_map, _ = V.lcov_line_union([str(dat)], str(out))
        audit = V.cross_check_line_union(V.union_line_map([str(dat)]), line_map, [str(rtl)])
        assert audit["agree"], audit
        assert all(Path(path).name == rtl.name for path in V.scope_totals(parsed, [str(rtl)])["scope_files"])
        assert H.SOURCE in dat.read_text() and "bus_cell.v" in dat.read_text()
    else:
        assert result["metrics"]["assertion_failures"] == 1, result
        assert parse_junit(four, testcase_classname=tb.stem)["failures"] == 1
        assert parse_junit(two, testcase_classname=tb.stem)["failures"] == 1
        assert not any(key.startswith("coverage_") for key in result["metrics"]), result
        if variant == "contending_driver":
            assert "sample mismatch X1" in four.read_text(), four.read_text()


def test_owner_generated_bundle_standalone_and_activity(tmp_path):
    native()
    import professional_tb_gen as G
    import verilator_coverage_measure as V
    from flow_activity import _cocotb_activity
    from flow_native_adapters import Commands

    rtl, author = fixture(tmp_path, owner=True)
    # Actual native compiler dependency (not in the explicit RTL source list).
    header = rtl.with_name("bus_reset.vh")
    header.write_text("`define BUS_INITIAL_VALUE 2'b00\n")
    rtl.write_text(f'`include "{header.resolve()}"\n' + RTL.replace("q <= 2'b00", "q <= `BUS_INITIAL_VALUE"))
    source_hash = hashlib.sha256(author.read_bytes()).hexdigest()
    result = G.generate(tmp_path, rtl=[rtl], top="bus_cell")
    assert result["status"] == "PASS", result
    bundle = Path(result["out_dir"])
    tb = bundle / "tb_bus_cell.py"
    assert tb.read_bytes() == author.read_bytes()
    assert "TOPLEVEL = " + H.TOP in (bundle / "Makefile").read_text()
    assert (bundle / H.SOURCE).is_file() and (bundle / H.SUPPORT).is_file()
    made = subprocess.run(["make", "-j2", "SIM=icarus", "COCOTB_TEST_FILTER=",
                           "COCOTB_TESTCASE=", "TESTCASE="], cwd=bundle,
                          text=True, capture_output=True)
    (tmp_path / "generated_make.log").write_text(made.stdout + made.stderr)
    assert made.returncode == 0, made.stdout + made.stderr
    assert parse_junit(bundle / "results.xml")["passed"] == 1

    def native_exec(argv, cwd):
        cp = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        return cp.returncode, cp.stdout, cp.stderr

    dat = Path(V.verilate_professional_tb_and_run([str(rtl)], tb, tmp_path / "build",
                                                  tmp_path / "run", exec_fn=native_exec, build_jobs=2))
    assert V._check_professional_execution(tb, dat) is None
    summary = json.loads((dat.parent / "coverage_cocotb_execution.json").read_text())
    assert summary["observed_functional_input_toggles"]["wr"] > 0
    assert summary["observed_functional_input_toggles"]["pad"] > 0
    assert H.same_passing_suite(dat.parent / "functional_results.xml",
                                dat.parent / "coverage_results.xml", tb.stem)
    line_map, _ = V.lcov_line_union([str(dat)], str(tmp_path))
    assert V.cross_check_line_union(V.union_line_map([str(dat)]), line_map, [str(rtl)])["agree"]
    seal = summary["inout_execution"]
    assert str(header.resolve()) in seal["rtl_dependencies_sha256"]
    assert str(header.resolve()) not in seal["declared_rtl_sha256"]

    # Existing execution evidence must refuse actual substitutions, omissions,
    # changed sources/metadata and stale native artifacts, not just XML counts.
    def refuse_change(path, replacement):
        original = path.read_bytes()
        try:
            if replacement is None:
                path.unlink()
            else:
                path.write_bytes(replacement)
            assert V._check_professional_execution(tb, dat) is not None, str(path)
        finally:
            path.write_bytes(original)
        assert V._check_professional_execution(tb, dat) is None, str(path)

    four_state = dat.parent / "functional_results.xml"
    refuse_change(four_state, (dat.parent / "coverage_results.xml").read_bytes())
    for relative in ("functional_results.xml", "functional_cocotb.log", "functional_build/sim.vvp",
                     H.SOURCE, H.SUPPORT, "functional_rtl_dependencies.txt"):
        refuse_change(dat.parent / relative, None)
    native_interface = dat.parent / "inout_native_interface.json"
    changed = json.loads(native_interface.read_text())
    changed["modules"]["bus_cell"]["ports"]["pad"]["direction"] = "input"
    original_native = native_interface.read_bytes()
    try:
        native_interface.write_text(json.dumps(changed))
        assert V._professional_input_activity(dat, "bus_cell", ["pad"], harness=True) == {}
    finally:
        native_interface.write_bytes(original_native)
    refuse_change(native_interface, json.dumps(changed).encode())
    refuse_change(rtl, rtl.read_bytes() + b"\n// changed original source\n")
    refuse_change(header, header.read_bytes() + b"\n// changed native header\n")
    receipt_path = dat.parent / "coverage_cocotb_execution.json"
    changed = json.loads(receipt_path.read_text())
    changed["inout_execution"]["functional_exit_code"] = 2
    refuse_change(receipt_path, json.dumps(changed).encode())
    changed = json.loads(receipt_path.read_text())
    changed["measurement_status"] = "NOT_MEASURED"
    refuse_change(receipt_path, json.dumps(changed).encode())
    changed = json.loads(receipt_path.read_text())
    changed["coverage_dat"] = str(dat.parent / "different_coverage.dat")
    refuse_change(receipt_path, json.dumps(changed).encode())

    # Mutate only an authentic native record to exercise the narrowly scoped
    # parser and the existing receipt hash. No synthetic positive is credited.
    raw = dat.read_text()
    row = next(line for line in raw.splitlines() if 'v_toggle/bus_cell' in line and 'pad[0]:0->1' in line)
    for malformed in (
        raw.replace(row, row.replace(str(rtl.resolve()), str(tmp_path / "wrong/bus_cell.v")), 1),
        raw + row + "\n",
    ):
        assert malformed != raw
        try:
            dat.write_text(malformed)
            assert V._professional_input_activity(dat, "bus_cell", ["pad", "wr"], harness=True) == {}
            assert V._check_professional_execution(tb, dat) is not None
        finally:
            dat.write_text(raw)
        assert V._check_professional_execution(tb, dat) is None

    activity_dir = tmp_path / "activity"
    activity_dir.mkdir()
    activity = _cocotb_activity([rtl], tb, "bus_cell", activity_dir / "run", Commands(activity_dir))
    assert activity["status"] == "PASS", activity
    assert activity["scope"] == H.TOP + "/bus_cell"
    assert source_hash == hashlib.sha256(author.read_bytes()).hexdigest()


def test_same_suite_refuses_mismatched_names_and_skips(tmp_path):
    a, b = tmp_path / "a.xml", tmp_path / "b.xml"
    def write(path, name, inside=""):
        path.write_text(f'<testsuite tests="1"><testcase classname="model" name="{name}">{inside}</testcase></testsuite>')
    write(a, "one")
    write(b, "two")
    assert not H.same_passing_suite(a, b, "model")
    write(b, "one", "<skipped/>")
    assert not H.same_passing_suite(a, b, "model")
    write(b, "one")
    assert H.same_passing_suite(a, b, "model")


def test_native_sv_parameter_binding(tmp_path):
    native()
    from flow_native_adapters import Commands, simulation
    rtl, bench = fixture(tmp_path)
    parameterized = RTL.replace("module bus_cell (", "module bus_cell #(parameter W=4) (").replace("[1:0]", "[W-1:0]")
    sv = rtl.with_suffix(".sv")
    sv.write_text(parameterized)
    rtl.unlink()
    override = tmp_path / "work/flow/native_overrides.json"
    override.parent.mkdir(parents=True)
    override.write_text(json.dumps({"SYNTH_PARAMETERS": ["W=2"]}))
    out = tmp_path / "native"
    out.mkdir()
    result = simulation(tmp_path, out, {"rtl": [str(sv)], "top": "bus_cell",
                         "testbenches": [str(bench)]}, Commands(out))
    (tmp_path / "result.json").write_text(json.dumps(result, indent=2))
    assert result["metrics"]["assertion_failures"] == 0, result
    assert result["metrics"]["coverage_toggle_pct"] == 100, result
    for sim in ("functional", "coverage"):
        wrapper = out / "testbench_1" / sim / H.SOURCE
        text = wrapper.read_text()
        assert "bus_cell #(.W(2)) bus_cell(" in text
        assert "input wire [1:0] pad__drive_en" in text


# No ordinary functional inputs: only the bidirectional external drive can
# qualify standalone input activity. The second model has a genuinely
# toggling DUT pad but never enables external drive.
BUS_ONLY_RTL = """module bus_only(inout wire [1:0] pad, output wire seen);
assign seen = pad[0];
assign pad[1] = (pad[0] === 1'b1) ? 1'b1 : 1'bz;
endmodule
"""
BUS_ONLY_MODEL = """VIBEIC_INOUT_HARNESS = True
import cocotb
from cocotb.triggers import Timer
from _inout_observation import drive, observe

@cocotb.test()
async def externally_driven(dut):
    drive(dut, "pad", 0, 0)
    await Timer(2, unit="ns")
    observe(dut, "pad", 3, 0)
    for data in (0, 1, 0, 1):
        drive(dut, "pad", 1, data)
        await Timer(2, unit="ns")
        observe(dut, "pad", 0 if data else 2, 3 if data else 0)
        assert int(dut.seen.value) == data
        drive(dut, "pad", 0, 0)
        await Timer(2, unit="ns")
        observe(dut, "pad", 3, 0)
    dut._log.info("PROFESSIONAL_TB PASS")
"""
DUT_ONLY_RTL = """module dut_only(input wire clk, input wire rst,
    inout wire pad, output wire seen);
reg q;
always @(posedge clk) begin
    if (rst) q <= 0;
    else q <= !q;
end
assign pad = q;
assign seen = q;
endmodule
"""
DUT_ONLY_MODEL = """VIBEIC_INOUT_HARNESS = True
import cocotb
from cocotb.triggers import Timer
from _inout_observation import drive, observe

@cocotb.test()
async def no_external_drive(dut):
    drive(dut, "pad", 0, 0)
    dut.clk.value = 0
    dut.rst.value = 1
    await Timer(2, unit="ns")
    dut.clk.value = 1
    await Timer(2, unit="ns")
    assert int(dut.seen.value) == 0
    dut.rst.value = 0
    for data in (1, 0, 1, 0):
        # Deliberate actual data movement while the external driver remains
        # disabled. The DUT alone changes the resolved pin.
        drive(dut, "pad", 0, data)
        dut.clk.value = 0
        await Timer(2, unit="ns")
        dut.clk.value = 1
        await Timer(2, unit="ns")
        observe(dut, "pad", 0, data)
        assert int(dut.seen.value) == data
    dut._log.info("PROFESSIONAL_TB PASS")
"""


@pytest.mark.parametrize("external", [True, False])
def test_standalone_inout_only_stimulus_requires_actual_external_enable(tmp_path, external):
    native()
    import professional_tb_gen as G
    import verilator_coverage_measure as V

    top = "bus_only" if external else "dut_only"
    rtl = tmp_path / f"phase2/stage1/rtl/{top}.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text(BUS_ONLY_RTL if external else DUT_ONLY_RTL)
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    ports = [{"name": "pad", "dir": "inout", "width": 2 if external else 1},
             {"name": "seen", "dir": "output", "width": 1}]
    fields = {"top_module": top, "top_ports": ports}
    if not external:
        ports.extend([{"name": "clk", "dir": "input", "width": 1},
                      {"name": "rst", "dir": "input", "width": 1}])
        fields["clocks"] = [{"name": "clk", "edge": "posedge", "period_ns": 4}]
        fields["reset_domains"] = [{"name": "rst", "polarity": "active_high", "sync": "sync"}]
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"fields": fields}))
    bundle = tmp_path / f"phase2/stage1/sim_professional/{top}"
    bundle.mkdir(parents=True)
    (bundle / "expert_reference_tb.py").write_text(BUS_ONLY_MODEL if external else DUT_ONLY_MODEL)
    generated = G.generate(tmp_path, rtl=[rtl], top=top)
    assert generated["status"] == "PASS", generated
    tb = bundle / f"tb_{top}.py"
    audit = V.functional_stimulus_audit(tb)
    assert audit["decidable"] and audit["driven"] == ["pad"], audit

    def native_exec(argv, cwd):
        c = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        return c.returncode, c.stdout, c.stderr

    args = ([str(rtl)], tb, tmp_path / "build", tmp_path / "run")
    if external:
        dat = Path(V.verilate_professional_tb_and_run(*args, exec_fn=native_exec, build_jobs=2))
        assert V._check_professional_execution(tb, dat) is None
        summary = json.loads((dat.parent / "coverage_cocotb_execution.json").read_text())
        # Native lane 1 is DUT-driven. Its movements remain real silicon
        # coverage, but cannot be counted as external stimulus on lane 1.
        lane_hits, host_hits = [0, 0], [0, 0]
        for line in dat.read_text().splitlines():
            record = V.COVERAGE_LINE_RE.match(line)
            if not record or int(record[2]) <= 0:
                continue
            fields = dict(item.split("\x02", 1) for item in record[1].split("\x01") if "\x02" in item)
            for i in (0, 1):
                name = fields.get("o", "")
                if (fields.get("page") == f"v_toggle/{top}" and fields.get("h") == f"{H.TOP}.{top}"
                        and name.startswith(f"pad[{i}]:")):
                    lane_hits[i] += int(record[2])
                if fields.get("page") == f"v_toggle/{H.TOP}" and fields.get("h") == H.TOP:
                    if any(name.startswith(H.verilator_identifier(f"pad{suffix}") + f"[{i}]:")
                           for suffix in ("__driving_zero", "__driving_one")):
                        host_hits[i] += int(record[2])
        assert all(lane_hits), lane_hits
        assert host_hits[0] > 0 and host_hits[1] == 0, host_hits
        assert summary["observed_functional_input_toggles"]["pad"] == host_hits[0]
    else:
        # The exact same complete passing functional suites can have useful
        # DUT-driven pad coverage, but no external activity was exercised.
        with pytest.raises(SystemExit, match="INPUT_ACTIVITY_UNOBSERVED"):
            V.verilate_professional_tb_and_run(*args, exec_fn=native_exec, build_jobs=2)
        attempts = [p for p in V.tempfile.current_run().rglob("coverage_cocotb_execution.json")
                    if json.loads(p.read_text()).get("testbench") == str(tb)]
        assert len(attempts) == 1
        dat = attempts[0].parent / "coverage.dat"
        assert H.same_passing_suite(dat.parent / "functional_results.xml",
                                    dat.parent / "coverage_results.xml", tb.stem)
        assert V._professional_input_activity(dat, top, ["pad"], harness=True) == {}
        assert any("v_toggle/dut_only" in line and "pad:" in line and line.rsplit(" ", 1)[-1] != "0"
                   for line in dat.read_text().splitlines())
        assert any(H.verilator_identifier("pad__drive_data") + ":" in line and line.rsplit(" ", 1)[-1] != "0"
                   for line in dat.read_text().splitlines())
        host_records = [line for line in dat.read_text().splitlines()
                        if "v_toggle/" + H.TOP in line and any(H.verilator_identifier("pad" + suffix) + ":" in line
                         for suffix in ("__driving_zero", "__driving_one"))]
        assert host_records and all(line.rsplit(" ", 1)[-1] == "0" for line in host_records)
