"""U18 — Step 38: an OPEN item owned by this flow blocks the hand-off gate, and
the flow closes its own item by converting the Step-5 traces into ATE patterns.

THE DEFECT (IC_BLOCKER_AUDIT 2026-09-29, U18; evidence cx_spmic2_run)
====================================================================
`reports/phase3/foundry_handoff_check.json` of the only spm tail run says
verdict PASS while its own `handoff_open_items` lists

    corner_test_vectors.json  PENDING_FOUNDRY_test_patterns  owner=this_flow  OPEN

"conversion of the L10 seeds already listed in this member into ATE patterns
from the cocotb / Verilator traces this flow produced". The foundry, the
operator, the test house and the contract close their items outside this flow;
`this_flow` is us, and a kit that still owes our own deliverable is not
complete. No flow step converted anything: Step 5 wrote no trace at all.

THE RULE NOW
============
* `foundry_handoff_package_check`: a `this_flow` item recorded OPEN is an ERROR
  (FOUNDRY_HANDOFF_THIS_FLOW_ITEM_OPEN). A `this_flow` item recorded CLOSED
  stands only on the files it names, re-hashed, each naming a source trace
  that still hashes to its record (…_CLOSED_WITHOUT_EVIDENCE otherwise).
* `full_stack_functional_tb` (Step 5) dumps each case's DUT scope (depth 1) to
  a VCD through a second simulation top and records it with its sha256.
* `ate_pattern_gen` converts every seed Step 5 PASSED into an event-timed
  pattern; `foundry_handoff_pack_gen` closes the item only when every seed Step
  5 counted as a functional case has one.
"""
from __future__ import annotations

import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PROGRAMS = HERE.parent
sys.path.insert(0, str(PROGRAMS))
sys.path.insert(0, str(HERE))

import ate_pattern_gen as ATE  # noqa: E402
import foundry_handoff_pack_gen as FH  # noqa: E402
import full_stack_functional_tb as FSF  # noqa: E402
import _step5_trace_fixture as S5  # noqa: E402

CHECKER = PROGRAMS / "foundry_handoff_package_check.py"
REAL_KIT_MEMBER = (HERE / "fixtures" / "u18_step38"
                   / "cx_spmic2_run.corner_test_vectors.json")
_GDS_BOUNDARY_RECORD = b"\x00\x04\x08\x00"
OPEN_RULE = "FOUNDRY_HANDOFF_THIS_FLOW_ITEM_OPEN"
CLOSED_RULE = "FOUNDRY_HANDOFF_THIS_FLOW_CLOSED_WITHOUT_EVIDENCE"


def _gate(proj):
    out = proj / "gate.json"
    rc = subprocess.run(
        [sys.executable, str(CHECKER), str(proj), "--json", str(out)],
        capture_output=True, text=True).returncode
    rep = json.loads(out.read_text())
    return rc, rep, {f["rule"] for f in rep["findings"]}


def _project(tmp_path):
    """A complete-but-for-patterns kit: the same shape the owner-taxonomy
    tests use, with a chip GDS that carries geometry and an admission gate."""
    p = tmp_path / "alpha"
    (p / "phase2/stage1/rtl").mkdir(parents=True)
    (p / "phase2/stage1/rtl/chip_top.sv").write_text(
        "module chip_top(input clk);\nendmodule\n")
    (p / "phase2/stage2/synth").mkdir(parents=True)
    (p / "phase2/stage2/synth/netlist.v").write_text(
        "module top(input clk);\n  buf_cell _0_ (.A(clk), .X());\nendmodule\n")
    (p / "phase3/stage3/pnr").mkdir(parents=True)
    (p / "phase3/stage3/pnr/pnr.tcl").write_text(
        "read_liberty /foss/pdks/examplepdk/examplepdk_sc__tt_025C_1v80.lib\n"
        "link_design chip_top\n")
    (p / "phase3/stage4/gds").mkdir(parents=True)
    (p / "phase3/stage4/gds/alpha.gds").write_bytes(
        _GDS_BOUNDARY_RECORD + b"\x00\x06\x00\x02alph")
    (p / "phase1/generated_docs").mkdir(parents=True)
    (p / "phase1/generated_docs/L1_DATASHEET.json").write_text(
        json.dumps({"ic_name": "alpha"}))
    gate = p / "reports/phase3/prestream_gate.json"
    gate.parent.mkdir(parents=True, exist_ok=True)
    gate.write_text(json.dumps({"verdict": "PASS", "layout_digest": "a" * 64}))
    pnr = p / "phase3/stage3/pnr"
    stream = pnr / "alpha.gds"
    stream.write_bytes((p / "phase3/stage4/gds/alpha.gds").read_bytes())
    basis = []
    for filename in ("routed.def", "constraint.sdc"):
        path = pnr / filename
        path.write_text("synthetic layout input\n")
        basis.append(path)
    return p


# ── the RED: the real run's kit, the gate said PASS ────────────────────────



def test_generated_kit_discloses_open_pattern_item(tmp_path):
    proj = _project(tmp_path)
    FH.main([str(proj)])
    kit = json.loads((proj / "phase3/stage4/foundry_handoff/"
                      "corner_test_vectors.json").read_text())
    item = {i["field"]: i for i in kit["open_items"]}[
        "PENDING_FOUNDRY_test_patterns"]
    assert item["status"] == "OPEN"
    assert "PENDING_FOUNDRY_test_patterns" in kit



def test_other_parties_open_items_do_not_block(tmp_path):
    """Negative control: the loadboard (test house), the mask layers (foundry)
    stay OPEN in the passing kit below — only OUR item blocks."""
    proj = _project(tmp_path)
    S5.plant(proj)
    FH.main([str(proj)])
    rc, rep, rules = _gate(proj)
    assert rc == 0, rep
    owners_open = {i["owner"] for i in rep["handoff_open_items"]
                   if i["status"] == "OPEN"}
    assert "this_flow" not in owners_open
    assert {"test_house", "foundry"} <= owners_open


# ── the conversion: real trace in, patterns out, item closed ───────────────

def test_the_step5_trace_is_converted_and_closes_the_item(tmp_path):
    proj = _project(tmp_path)
    S5.plant(proj)
    FH.main([str(proj)])
    kdir = proj / "phase3/stage4/foundry_handoff"
    kit = json.loads((kdir / "corner_test_vectors.json").read_text())
    item = {i["field"]: i for i in kit["open_items"]}[
        "PENDING_FOUNDRY_test_patterns"]
    assert item["status"] == FH.STATUS_CLOSED
    assert "PENDING_FOUNDRY_test_patterns" not in kit
    assert [p["case"] for p in kit["ate_patterns"]] == [S5.CASE]
    head = json.loads((kdir / "ate_patterns" / f"{S5.CASE}.json").read_text())
    assert [c["name"] for c in head["columns"]["drive"]] == \
        ["clk", "rst", "x", "y"]
    assert [c["name"] for c in head["columns"]["expect"]] == ["p"]
    assert head["columns"]["drive"][2]["width"] == 32
    rows = gzip.decompress((kdir / "ate_patterns" / f"{S5.CASE}.vec.gz")
                           .read_bytes()).decode().splitlines()
    assert len(rows) == head["vector_count"]
    # Read off the real iverilog VCD: at 0 ps rst=1, clk=0, output undefined;
    # the pad-ring output settles 2 ns after the first rising clock edge.
    assert rows[0] == "0 0_1_" + "0" * 32 + "_0 x 1_0"
    assert rows[1].startswith("5000 1_1_") and rows[1].split()[2] == "x"
    assert rows[2].startswith("7000 1_1_") and rows[2].split()[2] == "0"
    rc, rep, rules = _gate(proj)
    assert rc == 0, rep
    assert OPEN_RULE not in rules and CLOSED_RULE not in rules


def test_the_same_trace_gives_the_same_pattern_bytes(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        S5.plant(d)
        ATE.emit(d, d / "out", [S5.CASE])
    assert (a / "out" / f"{S5.CASE}.vec.gz").read_bytes() == \
        (b / "out" / f"{S5.CASE}.vec.gz").read_bytes()


def test_unpassed_case_does_not_emit_ate_patterns(tmp_path):
    proj = _project(tmp_path)
    S5.plant(proj, state="failed")
    FH.main([str(proj)])
    kit = json.loads((proj / "phase3/stage4/foundry_handoff/"
                      "corner_test_vectors.json").read_text())
    assert kit["ate_patterns"] == []
    assert kit["ate_patterns_not_converted"][0]["case"] == S5.CASE


@pytest.mark.parametrize("states,status", [
    (("passed", "passed"), "NOT_MEASURED"),
    (("failed", "passed"), "FAIL"),
    (("passed", "failed"), "FAIL"),
])
def test_duplicate_functional_cases_do_not_release_patterns(tmp_path, states, status):
    project = _project(tmp_path)
    rec = S5.plant(project)
    rec["cases"] = [{**rec["cases"][0], "state": state} for state in states]
    (project / ATE.STEP5_RECORD_REL).write_text(json.dumps(rec))

    output = tmp_path / "patterns"
    conversion = ATE.emit(project, output, [S5.CASE])
    assert not conversion["patterns"]
    refusal, = conversion["not_converted"]
    assert "duplicate" in refusal["reason"]
    assert ("failed case" in refusal["reason"]) == (status == "FAIL")
    assert not output.exists()
    assert FH._functional_record(project, {})["status"] == status


@pytest.mark.parametrize("damage", ["empty", "foreign", "non_list", "missing",
                                     "truncated", "non_object"])
def test_release_withholds_pass_for_incomplete_functional_cases(tmp_path, damage):
    project = _project(tmp_path)
    rec = S5.plant(project)
    if damage == "empty":
        rec["cases"] = []
    elif damage == "foreign":
        rec["cases"][0]["name"] = "other_case"
    elif damage == "non_list":
        rec["cases"] = float("nan")
    elif damage == "missing":
        del rec["cases"]
    payload = json.dumps(rec)
    if damage == "truncated":
        payload = payload[:-1]
    elif damage == "non_object":
        payload = json.dumps([rec])
    (project / ATE.STEP5_RECORD_REL).write_text(payload)
    assert FH._functional_record(project, {})["status"] == "NOT_MEASURED"
    conversion = ATE.emit(project, tmp_path / "patterns", [S5.CASE])
    assert not conversion["patterns"]
    assert [row["case"] for row in conversion["not_converted"]] == [S5.CASE]


@pytest.mark.parametrize("state,status", [
    ("passed", "NOT_MEASURED"),
    ("failed", "FAIL"),
])
def test_release_keeps_failure_when_another_selected_case_is_missing(tmp_path, state, status):
    project = _project(tmp_path)
    S5.plant(project, state=state)
    l10 = project / "phase1/generated_docs/L10_TEST_CASES.json"
    l10.write_text(json.dumps({"test_cases": [{"id": S5.CASE}, {"id": "missing_case"}]}))
    assert FH._functional_record(project, {})["status"] == status




def test_a_trace_that_no_longer_matches_step5_is_not_converted(tmp_path):
    proj = _project(tmp_path)
    rec = S5.plant(proj)
    vcd = proj / rec["cases"][0]["trace"]["vcd"]
    vcd.write_text(vcd.read_text() + "#999999\n1o\n")
    res = ATE.emit(proj, tmp_path / "out", [S5.CASE])
    assert res["patterns"] == []
    assert "no longer hashes" in res["not_converted"][0]["reason"]


# ── a status word alone closes nothing ─────────────────────────────────────







# ── Step 5 writes the trace ────────────────────────────────────────────────

def test_step5_dumper_targets_the_single_dut_instance(tmp_path):
    tb = ("module case_3;\n  reg clk;\n  // chip_top ghost (.clk(clk));\n"
          "  chip_top dut (.clk(clk));\nendmodule\n")
    assert FSF.dut_instance_name(tb, "chip_top") == "dut"
    src, trace = FSF.trace_dumper(tb, "case_3", "chip_top", tmp_path)
    assert trace["scope"] == "case_3/dut"
    text = src.read_text()
    assert f"module {FSF.TRACE_TOP};" in text
    assert "$dumpvars(1, case_3.dut);" in text
    assert '$dumpfile("case_3.vcd");' in text
    two = tb + "module x; chip_top a (.clk()); chip_top b (.clk()); endmodule\n"
    src2, trace2 = FSF.trace_dumper(two, "case_3", "chip_top", tmp_path)
    assert src2 is None and trace2["vcd"] is None


def test_step5_records_the_real_trace_with_its_scope_and_hash(tmp_path):
    vcd = tmp_path / "case_3.vcd"
    vcd.write_bytes(S5.trace_bytes())
    rec = FSF.record_trace(tmp_path, {"vcd": vcd, "scope": "case_3/dut",
                                      "dut_module": "chip_top"})
    assert rec["scope_verified"] is True
    assert rec["sha256"] == S5.sha256(vcd)
    bad = FSF.record_trace(tmp_path, {"vcd": vcd, "scope": "case_3/nope",
                                      "dut_module": "chip_top"})
    assert bad["scope_verified"] is False


def test_step5_generate_builds_with_the_trace_top(tmp_path, monkeypatch):
    """Drive `generate` with a dispatch that records argv: the case build names
    the trace top as a second `-s` root and compiles the dumper."""
    seen = []

    def disp(argv, run_dir, container, tool, timeout):
        seen.append(list(argv))
        return 1, "stub: no simulator"

    import testbench_gen as TBG

    def emit(project, core, kind, report, out_dir=None, scaffold=True,
             case_stated=False):
        (Path(out_dir) / "c1.v").write_text(
            "module c1;\n  reg clk;\n  core dut (.clk(clk));\nendmodule\n")
        return 1

    monkeypatch.setattr(TBG, "emit_unit_tbs", emit)
    monkeypatch.setattr(TBG, "load_l10_cases",
                        lambda p: [{"id": "c1", "name": "c1"}])
    monkeypatch.setattr(TBG, "resolve_dut",
                        lambda p, c: ("core", [("input", "", "clk")], ""))
    monkeypatch.setattr(FSF, "required_full_stack_top", lambda p, r=None: {
        "pad_ring": False, "module": "core", "core_module": "core",
        "refusal": None})
    monkeypatch.setattr(TBG, "_detect_ic_class", lambda p: None)
    rec = FSF.generate(tmp_path, None, None, dispatch=disp)
    build = [a for a in seen if a and a[0] == FSF.SIMULATOR][0]
    assert build[build.index("-s", build.index("-s") + 1) + 1] == FSF.TRACE_TOP
    assert build[-2].endswith(f"{FSF.TRACE_TOP}.v")
    assert build[-1].endswith("c1.v")       # the case testbench stays last
    assert rec["dut_ports"] == [{"name": "clk", "direction": "input"}]


# ── round 2: a large member is parsed in full; the vectors are re-hashed ────

def test_large_generated_kit_discloses_open_pattern_item(
        tmp_path):
    """r2 MAJOR 1. The gate parsed `read_text()[:20000]`; a member longer than
    that became a silent non-dict and every rule on it switched off. 120 L10
    seeds and no Step-5 record put corner_test_vectors.json far past the slice
    (each unconverted seed carries its reason) with our item still OPEN."""
    proj = _project(tmp_path)
    l10 = proj / "phase1/generated_docs/L10_TEST_CASES.json"
    l10.write_text(json.dumps({"test_cases": [
        {"id": f"case_{i:03d}"} for i in range(120)]}))
    FH.main([str(proj)])
    member = proj / "phase3/stage4/foundry_handoff/corner_test_vectors.json"
    assert len(member.read_text()) > 20000
    item = {i["field"]: i for i in json.loads(member.read_text())[
        "open_items"]}["PENDING_FOUNDRY_test_patterns"]
    assert item["status"] == "OPEN"



def test_a_member_that_is_not_json_is_refused_by_name(tmp_path):
    proj = _project(tmp_path)
    S5.plant(proj)
    FH.main([str(proj)])
    member = proj / "phase3/stage4/foundry_handoff/corner_test_vectors.json"
    member.write_text(member.read_text()[:-40])
    rc, _rep, rules = _gate(proj)
    assert rc == 1 and "FOUNDRY_HANDOFF_MEMBER_UNPARSEABLE" in rules


# ── tester input timing comes from the declared SDC, never from the caller ──

_SDC = ("set_units -time ns\n"
        "create_clock -name core -period 10 [get_ports {{clk}}]\n"
        "set_input_delay {delay} -clock [get_clocks {{core}}] [get_ports {{a}}]\n")
_WAVE = '''$timescale 1ps $end
$scope module tb $end
$scope module dut $end
$var wire 1 c clk $end
$var wire 1 d a $end
$var wire 1 o y $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0c
0d
xo
#5000
1c
1d
#7000
1o
#10000
0c
#15000
1c
0d
#17000
0o
'''
_PORTS = [{"name": "clk", "direction": "input"}, {"name": "a", "direction": "input"},
          {"name": "y", "direction": "output"}]


def _rows(vec):
    return gzip.decompress(vec.read_bytes()).decode().splitlines()


def test_the_declared_sdc_arrival_moves_each_input_off_its_clock_edge(tmp_path):
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.gz", tmp_path / "c.sdc"
    wave.write_text(_WAVE)
    sdc.write_text(_SDC.format(delay="2"))
    doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)
    assert doc["status"] == "WROTE"
    # a was launched by the clock edges at 5 and 15 ns; the clock stays put.
    assert _rows(vec) == ["0 0_0 x -", "5000 1_0 x -", "7000 1_1 1 -", "10000 0_1 1 -",
                          "15000 1_1 1 -", "17000 1_0 0 -"]
    assert doc["input_arrival"]["ports"] == {"a": {"ns": "2", "trace_units": 2000}}
    assert doc["input_arrival"]["sdc"] == str(sdc)
    assert doc["input_arrival"]["clocks"] == ["clk"]
    # The same trace without a declared SDC is the trace's own timestamps.
    assert ATE.write_pattern(wave, "tb/dut", _PORTS, vec)["status"] == "WROTE"
    assert "input_arrival" not in ATE.write_pattern(wave, "tb/dut", _PORTS, vec)
    assert _rows(vec)[1] == "5000 1_1 x -"


def test_an_arrival_the_sdc_does_not_declare_once_is_refused(tmp_path):
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.gz", tmp_path / "c.sdc"
    wave.write_text(_WAVE)
    for text in ("set_units -time ns\ncreate_clock -name core -period 10 [get_ports {clk}]\n",
                 _SDC.format(delay="2") + "set_input_delay 1.4 -clock [get_clocks {core}] [get_ports {a}]\n"):
        sdc.write_text(text)
        doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)
        assert doc["status"] == "REFUSED" and "declared SDC input arrival" in doc["reason"]
        assert not vec.exists()
    sdc.write_text(_SDC.format(delay="0.0005"))       # half a trace unit
    assert "whole number" in ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["reason"]
    sdc.write_text(_SDC.format(delay="12"))           # past the next 10 ns clock edge
    assert "reaches the next clock edge" in ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["reason"]
    sdc.write_text(_SDC.format(delay="2"))            # a 1 ns pulse of a, shorter than its arrival
    wave.write_text(_WAVE.replace("#7000\n1o\n", "#6000\n0d\n#7000\n1o\n"))
    assert "narrower" in ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["reason"]
    wave.write_text(_WAVE)
    sdc.write_text("create_clock -name core -period 10 [get_ports {clk}]\n")   # no time unit
    assert "cannot be read" in ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["reason"]


def test_step38_converts_the_step5_trace_with_the_state_signoff_sdc(tmp_path):
    proj = _project(tmp_path)
    S5.plant(proj)
    plain = tmp_path / "plain"
    ATE.emit(proj, plain, [S5.CASE])
    sdc = tmp_path / "signoff.sdc"
    sdc.write_text("set_units -time ns\ncreate_clock -name core -period 10 [get_ports {clk}]\n"
                   + "".join(f"set_input_delay 2 -clock [get_clocks {{core}}] [get_ports {{{p}}}]\n"
                             for p in ("rst", *(f"x[{i}]" for i in range(32)), "y")))

    class State(dict):
        metrics = {}
    timing = FH._signoff_timing(State(sdc=str(sdc), sdf=None), {})
    FH.main([str(proj)], native_timing=timing)
    kdir = proj / "phase3/stage4/foundry_handoff"
    head = json.loads((kdir / "ate_patterns" / f"{S5.CASE}.json").read_text())
    assert head["input_arrival"]["sdc"] == str(sdc)
    assert set(head["input_arrival"]["ports"]) == {"rst", "x", "y"}
    shifted = _rows(kdir / "ate_patterns" / f"{S5.CASE}.vec.gz")
    original = _rows(plain / f"{S5.CASE}.vec.gz")
    assert shifted[0] == original[0]                   # the initial levels
    clock = lambda rows: [(r.split()[0], r.split()[1].split("_")[0]) for r in rows]
    assert [c for c in clock(shifted) if c[1] == "1"][:1] == [c for c in clock(original) if c[1] == "1"][:1]
    moved = {r.split()[0] for r in shifted} - {r.split()[0] for r in original}
    assert moved and all((int(t) - 2000) in {int(r.split()[0]) for r in original} for t in moved)


# ── the pattern runs at the declared SDC clock, not the bench's own number ──

_CLOCKED = '''$timescale 1ps $end
$scope module tb $end
$scope module dut $end
$var wire 1 c clk $end
$var wire 1 d a $end
$var wire 1 o y $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0c
0d
xo
#5000
1c
#6000
1d
#7000
1o
#10000
0c
#15000
1c
#20000
0c
#25000
1c
'''
_CLOCK_SDC = ("set_units -time ns\ncreate_clock -name core -period {period} [get_ports {{{port}}}]\n"
              "set_input_delay 2 -clock [get_clocks {{core}}] [get_ports {{a}}]\n")


def test_the_pattern_runs_at_the_declared_clock_period(tmp_path):
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.gz", tmp_path / "c.sdc"
    wave.write_text(_CLOCKED)
    sdc.write_text(_CLOCK_SDC.format(period="14", port="clk"))
    doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)
    assert doc["status"] == "WROTE", doc
    # Every bench time scales by 14/10; the input then arrives 2 ns after that.
    assert _rows(vec) == ["0 0_0 x -", "7000 1_0 x -", "9800 1_0 1 -", "10400 1_1 1 -",
                          "14000 0_1 1 -", "21000 1_1 1 -", "28000 0_1 1 -", "35000 1_1 1 -"]
    assert doc["tester_clock"] == {"sdc": str(sdc), "unit_source": f"{sdc}: set_units -time", "port": "clk",
                                   "declared_period_trace_units": 14000, "bench_period_trace_units": 10000,
                                   "scale": "14000/10000"}
    assert doc["input_arrival"]["ports"] == {"a": {"ns": "2", "trace_units": 2000}}
    plain = ATE.write_pattern(wave, "tb/dut", _PORTS, vec)
    assert "tester_clock" not in plain and _rows(vec)[1] == "5000 1_0 x -"


def test_no_single_declared_periodic_clock_is_refused(tmp_path):
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.gz", tmp_path / "c.sdc"
    wave.write_text(_CLOCKED)
    cases = [(_CLOCK_SDC.format(period="14", port="clk") + "create_clock -name b -period 7 [get_ports {a}]\n",
              "port clocks"),
             (_CLOCK_SDC.format(period="14", port="a"), "not strictly periodic"),
             (_CLOCK_SDC.format(period="14", port="nope"), "not a one-bit drive column"),
             (_CLOCK_SDC.format(period="14.0000005", port="clk"), "whole number")]
    for text, why in cases:
        sdc.write_text(text)
        doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)
        assert doc["status"] == "REFUSED" and why in doc["reason"], (text, doc)
        assert not vec.exists()
    sdc.write_text(_CLOCK_SDC.format(period="14", port="clk"))
    wave.write_text(_CLOCKED.replace("#25000\n1c\n", "#26000\n1c\n"))        # 10 then 11 ns
    assert "not strictly periodic" in ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["reason"]
    sdc.write_text(_CLOCK_SDC.format(period="13", port="clk"))                # 6001 * 13/10
    wave.write_text(_CLOCKED.replace("#6000\n", "#6001\n"))
    assert "whole number" in ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["reason"]


def test_step38_runs_the_step5_trace_at_the_state_signoff_clock(tmp_path):
    proj = _project(tmp_path)
    S5.plant(proj)
    plain = tmp_path / "plain"
    ATE.emit(proj, plain, [S5.CASE])
    sdc = tmp_path / "signoff.sdc"
    sdc.write_text("set_units -time ns\ncreate_clock -name core -period 14 [get_ports {clk}]\n"
                   + "".join(f"set_input_delay 2 -clock [get_clocks {{core}}] [get_ports {{{p}}}]\n"
                             for p in ("rst", *(f"x[{i}]" for i in range(32)), "y")))

    class State(dict):
        metrics = {}
    FH.main([str(proj)], native_timing=FH._signoff_timing(State(sdc=str(sdc), sdf=None), {}))
    kdir = proj / "phase3/stage4/foundry_handoff"
    head = json.loads((kdir / "ate_patterns" / f"{S5.CASE}.json").read_text())
    assert (head["tester_clock"]["bench_period_trace_units"], head["tester_clock"]["declared_period_trace_units"]) \
        == (10000, 14000)
    rises = lambda rows: [int(r.split()[0]) for p, r in zip(rows, rows[1:])
                          if p.split()[1][0] == "0" and r.split()[1][0] == "1"]
    scaled = _rows(kdir / "ate_patterns" / f"{S5.CASE}.vec.gz")
    original = _rows(plain / f"{S5.CASE}.vec.gz")
    assert rises(scaled) == [t * 14 // 10 for t in rises(original)]
    bench = {int(r.split()[0]) * 14 // 10 for r in original}
    assert all(int(r.split()[0]) in bench or int(r.split()[0]) - 2000 in bench for r in scaled)


# ── outputs are compared at their declared deadline; the declared duty cycle holds ──

def test_each_output_is_compared_at_its_declared_deadline(tmp_path):
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.gz", tmp_path / "c.sdc"
    wave.write_text(_WAVE)
    sdc.write_text(_SDC.format(delay="2") + "set_output_delay 3 -clock [get_clocks {core}] [get_ports {y}]\n")
    doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)
    assert doc["output_strobe"] == {"clock": "clk", "edge": "rise", "ports": {"y": {
        "ns": 7.0, "trace_units": 7000, "basis": "SDC capturing edge - set_output_delay -max"}}}
    assert doc["strobe"].startswith("each expect column is compared at its output_strobe offset")
    sdc.write_text(_SDC.format(delay="2"))            # no output delay: one tick before the edge
    assert ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["output_strobe"]["ports"]["y"] == {
        "ns": 9.999, "trace_units": 9999, "basis": "one precision tick before capturing edge"}
    assert "output_strobe" not in ATE.write_pattern(wave, "tb/dut", _PORTS, vec)


def test_a_declared_clock_waveform_sets_the_high_time(tmp_path):
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.gz", tmp_path / "c.sdc"
    wave.write_text(_CLOCKED)
    sdc.write_text("set_units -time ns\ncreate_clock -name core -period 14 -waveform {0 4} [get_ports {clk}]\n"
                   "set_input_delay 2 -clock [get_clocks {core}] [get_ports {a}]\n")
    doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)
    assert doc["status"] == "WROTE", doc
    # 5 ns bench high time -> 4 ns declared, 5 ns low -> 10 ns; a arrives 2 ns after its mapped time.
    assert _rows(vec) == ["0 0_0 x -", "7000 1_0 x -", "8600 1_0 1 -", "9800 1_1 1 -",
                          "11000 0_1 1 -", "21000 1_1 1 -", "25000 0_1 1 -", "35000 1_1 1 -"]
    assert (doc["tester_clock"]["waveform_ns"], doc["tester_clock"]["high_trace_units"],
            doc["tester_clock"]["bench_high_trace_units"]) == (["0.0", "4.0"], 4000, 5000)
    wave.write_text(_CLOCKED.replace("#20000\n0c\n", "#21000\n0c\n"))      # 5 then 6 ns high
    assert "no constant high time" in ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["reason"]
    wave.write_text(_CLOCKED)
    sdc.write_text(sdc.read_text().replace("{0 4}", "{0 15}"))
    assert "not one pulse" in ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)["reason"]


def test_an_arrival_the_bench_already_applied_is_not_added_twice(tmp_path):
    """A bench that launches its inputs at their declared arrivals (Step-5
    observation input_delays_ns) already carries that arrival in its trace."""
    wave, vec, sdc = tmp_path / "w.vcd", tmp_path / "v.gz", tmp_path / "c.sdc"
    # The bench drove a 2 ns after each clock edge (5 -> 7, 15 -> 17).
    wave.write_text(_WAVE.replace("#5000\n1c\n1d\n#7000\n1o\n", "#5000\n1c\n#7000\n1d\n1o\n")
                         .replace("#15000\n1c\n0d\n#17000\n0o\n", "#15000\n1c\n#17000\n0d\n0o\n"))
    sdc.write_text(_SDC.format(delay="2"))
    doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc, launched_ns={"a": 2})
    assert doc["status"] == "WROTE", doc
    assert doc["input_arrival"]["ports"]["a"] == {"ns": "2", "trace_units": 2000,
                                                  "bench_applied_ns": 2, "added_trace_units": 0}
    # a changes at its declared 2 ns after the edge, not at 4 ns.
    assert "7000 1_1 1 -" in _rows(vec) and not any(r.startswith("9000 ") for r in _rows(vec))
    # Without the applied arrival it is added a second time.
    ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc)
    assert any(r.startswith("9000 ") for r in _rows(vec))
    # A bench that applied more than the declared arrival is refused.
    doc = ATE.write_pattern(wave, "tb/dut", _PORTS, vec, sdc=sdc, launched_ns={"a": 3})
    assert doc["status"] == "REFUSED" and "exceeds its declared arrival" in doc["reason"]
