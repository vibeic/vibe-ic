"""The lane fault simulator gives the records Icarus gives, or steps aside, says why, and Icarus grades."""
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import lane_fault_sim  # noqa: E402
import lane_fault_sim_net  # noqa: E402
import production_test_fault_grade as grader  # noqa: E402
from lane_fault_sim_net import Unsupported, read_vvp  # noqa: E402
from test_production_test_fault_grade import PAR_CONTROLS, PAR_LOGIC, PAR_NETLIST, _par_program  # noqa: E402

GATES = """module AND2 (input A1, input A2, output Z); and (Z, A1, A2); endmodule
module BUF (input I, output Z); buf (Z, I); endmodule
"""
# A scan cell as simple libraries model it: gates around an edge-only sequential UDP.
UDP_MODELS = """`timescale 1ns/1ps
primitive lane_dff (q, d, clk);
  output q; reg q; input d, clk;
  table
    0 p : ? : 0;
    1 p : ? : 1;
    ? n : ? : -;
    * ? : ? : -;
  endtable
endprimitive
module SDFF (input D, input SI, input SE, input CLK, output Q);
  wire nse, a0, a1, m;
  not (nse, SE); and (a0, D, nse); and (a1, SI, SE); or (m, a0, a1);
  lane_dff u (Q, m, CLK);
endmodule
""" + GATES
# As GF180 models it: asynchronous reset and set, a timing-check notifier (never toggled here, so
# x for the whole run), the state x at start-up until the first load.
GF180_MODELS = """`timescale 1ns/1ps
primitive lane_dff_rs (q, d, clk, rn, sn, notifier);
  output q; reg q; input d, clk, rn, sn, notifier;
  table
    ? ? 0 1 ? : ? : 0;
    ? ? 1 0 ? : ? : 1;
    ? ? 0 0 ? : ? : 0;
    0 p 1 1 ? : ? : 0;
    1 p 1 1 ? : ? : 1;
    ? n 1 1 ? : ? : -;
    * ? 1 1 ? : ? : -;
    ? ? p 1 ? : ? : -;
    ? ? 1 p ? : ? : -;
    ? ? ? ? * : ? : x;
  endtable
endprimitive
module SDFF (input D, input SI, input SE, input CLK, input RN, input SETN, output Q);
  reg notifier;
  wire nse, a0, a1, m;
  not (nse, SE); and (a0, D, nse); and (a1, SI, SE); or (m, a0, a1);
  lane_dff_rs u (Q, m, CLK, RN, SETN, notifier);
endmodule
""" + GATES
GF180_NETLIST = PAR_NETLIST.replace(".CLK(clk), .Q(q0)", ".CLK(clk), .RN(1'b1), .SETN(1'b1), .Q(q0)").replace(
    ".CLK(clk), .Q(so)", ".CLK(clk), .RN(1'b1), .SETN(1'b1), .Q(so)")
# A die with its pads: input receivers and three-state output pads with pull devices, each with its own
# fixed delay, a power pin nothing drives, and constant pad controls whose faults float, pull or release the pad.
PAD_MODELS = UDP_MODELS + """
module PADIN (input PAD, output Y, inout VDD); buf #1 (Y, PAD); endmodule
module PADIO (input A, input OE, input IE, input PU, input PD, inout PAD, output Y, inout VDD);
  supply0 gnd; supply1 pwr;
  and #1 (Y, PAD, IE);
  bufif1 #1 (PAD, A, OE);
  rnmos #1 (PAD, gnd, ~OE && ~PU && PD);
  rnmos #1 (PAD, pwr, ~OE && PU && ~PD);
endmodule
"""
_PAD = "PADIO %s (.A(%s), .OE(1'b1), .IE(1'b0), .PU(%s), .PD(%s), .PAD(%s));\n"
PAD_NETLIST = """module chip (clk, se, si, a, so, y);
  input clk;
  input se;
  input si;
  input a;
  output so;
  output y;
  PADIN p0 (.PAD(clk), .Y(clk_i));
  PADIN p1 (.PAD(se), .Y(se_i));
  PADIN p2 (.PAD(si), .Y(si_i));
  PADIN p3 (.PAD(a), .Y(a_i));
  SDFF s0 (.D(a_i), .SI(si_i), .SE(se_i), .CLK(clk_i), .Q(q0));
  AND2 g0 (.A1(q0), .A2(a_i), .Z(d1));
  SDFF s1 (.D(d1), .SI(q0), .SE(se_i), .CLK(clk_i), .Q(q1));
  BUF b0 (.I(q1), .Z(y_i));
""" + _PAD % ("p4", "q1", "1'b0", "1'b1", "so") + _PAD % ("p5", "y_i", "1'b1", "1'b0", "y") + "endmodule\n"
# The same die with a two-bit port on such pads: one bidirectional-switch island in the compiled bench.
VECTOR_NETLIST = PAD_NETLIST.replace("so, y);", "so, y, v);").replace("  output y;\n", "  output y;\n  output [1:0] v;\n").replace(
    "endmodule", _PAD % ("p6", "q0", "1'b0", "1'b0", "v[1]") + _PAD % ("p7", "d1", "1'b1", "1'b0", "v[0]") + "endmodule")
LOGIC = {**PAR_LOGIC,
         "PADIN": {"outputs": {"Y"}, "constant_outputs": {}, "buffer_outputs": {"Y": "PAD"}},
         "PADIO": {"outputs": {"PAD", "Y"}, "constant_outputs": {}, "buffer_outputs": {}, "inouts": {"PAD"},
                   "reads": {"PAD": {"A", "OE", "PU", "PD"}, "Y": {"IE"}}}}
DESIGNS = {"udp": (UDP_MODELS, PAR_NETLIST), "gf180": (GF180_MODELS, GF180_NETLIST), "pads": (PAD_MODELS, PAD_NETLIST),
           "vector_pads": (PAD_MODELS, VECTOR_NETLIST)}


def _tools():
    if not (shutil.which("iverilog") and shutil.which("vvp") and (shutil.which("gcc") or shutil.which("cc"))):
        pytest.skip("Icarus and a C compiler are in the EDA image, not on this host")


def _grade(tmp_path, name, models, netlist, model, parallel):
    (tmp_path / "cells.v").write_text(models)
    (tmp_path / "chip.v").write_text(netlist)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))
    # A serial bench is graded by the engine only as the opening part of a program (the prefix re-grade).
    return grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "chip.json",
                        tmp_path / name, jobs=4, logic=LOGIC, model=model, lane_serial_prefix=not parallel,
                        parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1} if parallel else None)


SAME = ("status", "classes", "detected", "possibly_detected", "undetected", "first_detection_time_ps",
        "state_dependent", "fault_coverage_pct")


@pytest.mark.parametrize("design", sorted(DESIGNS))
@pytest.mark.parametrize("model", ["stuck_at", "transition"])
@pytest.mark.parametrize("parallel", [False, True])
def test_the_lane_engine_grades_exactly_what_icarus_grades(tmp_path, monkeypatch, design, model, parallel):
    _tools()
    models, netlist = DESIGNS[design]
    monkeypatch.setenv("VIBEIC_LANE_FAULT_SIM", "0")
    icarus = _grade(tmp_path, "icarus", models, netlist, model, parallel)
    monkeypatch.delenv("VIBEIC_LANE_FAULT_SIM")
    lanes = _grade(tmp_path, "lanes", models, netlist, model, parallel)
    why = {key: (icarus.get(key), lanes.get(key)) for key in ("status", "detail", "lane_fault_sim", "fault_simulation")}
    assert icarus["status"] == "PASS", why
    assert icarus["lane_fault_sim"] == {"used": False, "why": "turned off by VIBEIC_LANE_FAULT_SIM=0"}
    record = lanes["lane_fault_sim"]
    assert record["used"], why
    assert icarus["fault_simulation"]["mode"] == lanes["fault_simulation"]["mode"] == (
        "parallel_scan_load" if parallel else "serial"), why
    for key in SAME:
        assert icarus[key] == lanes[key], key
    assert icarus["detected"] > 0
    # what ran is reported, and nothing that did not run
    assert lanes["fault_simulator"] == "lane_fault_sim"
    assert "vvp_command" not in lanes and "vvp_exits" not in lanes
    assert "vvp_command" in icarus
    assert record["simulator"]["validated_by"]["evidence"]["mismatches"] == 0
    assert "seconds" not in record and str(tmp_path) not in json.dumps(record)
    assert len(record["engine"]["sources_sha256"]) == 64 and record["engine"]["compiler_version"]
    guard = record["guard"]
    assert guard["fault_free_lane"]["engine"] == list(guard["fault_free_lane"]["expected"].values())
    sample = guard["sample"]
    assert all(entry["identical"] and entry["icarus"] == entry["engine"] for entry in sample)
    assert len(sample) >= min(lane_fault_sim.GUARD_MINIMUM, record["faults"])
    detected = sum(entry["stratum"][2] == "detected" for entry in sample)
    assert 2 * detected >= len(sample) or detected == guard["engine_detected"], (detected, guard["engine_detected"])
    roles = {entry["stratum"][1] for entry in sample}
    assert {"primary port", "cell output", "cell input", "sequential cell CLK", "sequential cell Q"} <= roles, roles
    if model == "stuck_at":
        # several faults share one process: every lane's start state was checked
        assert record["start_state_check"]["differ"] == 0


def test_one_corrupted_engine_record_ends_in_icarus_results(tmp_path, monkeypatch):
    _tools()
    models, netlist = DESIGNS["udp"]
    monkeypatch.setenv("VIBEIC_LANE_FAULT_SIM", "0")
    icarus = _grade(tmp_path, "icarus", models, netlist, "stuck_at", True)
    monkeypatch.delenv("VIBEIC_LANE_FAULT_SIM")
    sample = lane_fault_sim.guard_sample
    corrupted = []

    def corrupt(found, faults, role):
        picks, seed = sample(found, faults, role)
        fault = picks[len(picks) // 2][0]
        fields = list(found[fault][0])
        fields[1] = fields[2] = "0" if fields[1] == "1" else "1"
        found[fault] = (tuple(fields), *found[fault][1:])
        corrupted.append(fault)
        return picks, seed
    monkeypatch.setattr(lane_fault_sim, "guard_sample", corrupt)
    report = _grade(tmp_path, "lanes", models, netlist, "stuck_at", True)
    assert corrupted
    assert report["lane_fault_sim"]["used"] is False
    assert f"fault {corrupted[0]}" in report["lane_fault_sim"]["why"] and "Icarus differs" in report["lane_fault_sim"]["why"]
    assert "vvp_command" in report and "fault_simulator" not in report
    for key in SAME:
        assert icarus[key] == report[key], key


@pytest.mark.parametrize("edit", [
    # an edge-triggered behavioural flop: event control and a thread in the design
    ("lane_dff u (Q, m, CLK);", "reg r; always @(posedge CLK) r <= m; assign Q = r;"),
    # a model whose task, called once from an initial block, sets a live reg the logic reads
    ("module AND2 (input A1, input A2, output Z); and (Z, A1, A2); endmodule",
     "module AND2 (input A1, input A2, output Z); reg en; task init_task; en = 1'b1; endtask\n"
     "initial init_task; and (Z, A1, A2, en); endmodule"),
], ids=["behavioural_flop", "initial_task"])
def test_design_code_the_engine_does_not_replay_hands_the_grade_to_icarus(tmp_path, edit):
    _tools()
    models, netlist = DESIGNS["udp"]
    report = _grade(tmp_path, "w", models.replace(*edit), netlist, "stuck_at", True)
    assert report["status"] == "PASS", report.get("detail")
    why = report["lane_fault_sim"]["why"]
    assert report["lane_fault_sim"]["used"] is False and "vvp_command" in report
    # Which construct a given Icarus build trips over first may differ; the reason names a design scope and
    # carries nothing a compile picks (no address, no label, no time), so every compile gives the same record.
    assert "production_fault_grade_tb.dut." in why, why
    assert not re.search(r"0x|\bT_\d|\bv0x", why), why
    assert set(report["lane_fault_sim"]) == {"used", "why"}
    again = _grade(tmp_path, "again", models.replace(*edit), netlist, "stuck_at", True)
    assert again["lane_fault_sim"] == report["lane_fault_sim"]


def test_the_agree_command_gives_table_evidence_for_the_build_that_compiled_the_bench(tmp_path):
    _tools()
    models, netlist = DESIGNS["gf180"]
    _grade(tmp_path, "w", models, netlist, "stuck_at", True)
    binary = next((tmp_path / "w").rglob("grade_parallel.vvp"))
    result = lane_fault_sim.agree(binary, list(range(8)), tmp_path / "agree", jobs=2)
    assert result["evidence"]["records_compared"] == 8 and result["evidence"]["mismatches"] == 0, result["differences"]
    # every key the run could read; vvp prints its version line on standard error
    assert set(result["identity"]) == {"store_revision", "vvp_version", "ivl_version"}, result["identity"]
    assert all(isinstance(value, str) and value for value in result["identity"].values()), result["identity"]
    assert result["identity"]["vvp_version"].startswith("Icarus Verilog")
    assert json.loads((tmp_path / "agree" / "agreement.json").read_text())["evidence"] == result["evidence"]


@pytest.mark.parametrize("model", ["stuck_at", "transition"])
def test_the_rows_own_path_grades_the_serial_prefix_with_the_engine(tmp_path, monkeypatch, model):
    # flow_atpg._grade_production_set -> grade (parallel) -> serial_prefix_regrade -> grade (prefix), as the row
    # runs it: the prefix call names the parallel grade's gross delay explicitly.
    _tools()
    import flow_atpg
    import flow_native_adapters

    models, netlist = DESIGNS["gf180"]
    expanded, chip, cells = (tmp_path / name for name in ("program.json", "chip.v", "cells.v"))
    expanded.write_text(json.dumps(_par_program()))
    chip.write_text(netlist)
    cells.write_text(models)
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda **_: 4)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *_: ())
    monkeypatch.setattr(grader, "liberty_logic", lambda *_: PAR_LOGIC)
    prefix_delays = []
    regrade = grader.serial_prefix_regrade

    def spy(*args, **options):
        prefix_delays.append(options.get("delay_ps"))
        return regrade(*args, **options)
    monkeypatch.setattr(grader, "serial_prefix_regrade", spy)
    opts = {"state": {"nl": chip}, "config": {"DESIGN_NAME": "chip", "CELL_VERILOG_MODELS": [str(cells)]},
            "chain": ["s0", "s1"], "model": model, "parallel_scan": {"controls": PAR_CONTROLS, "shift_value": 1},
            "serial_prefix": True}

    def graded(name):
        flow_atpg._grade_production_set(expanded, tmp_path / name, **opts)
        return json.loads((tmp_path / name / "production_test_grade.json").read_text())
    monkeypatch.setenv("VIBEIC_LANE_FAULT_SIM", "0")
    icarus = graded("icarus")
    monkeypatch.delenv("VIBEIC_LANE_FAULT_SIM")
    lanes = graded("lanes")
    assert icarus["status"] == lanes["status"] == "PASS", (icarus.get("detail"), lanes.get("detail"))
    assert lanes["fault_simulation"]["mode"] == "parallel_scan_load"
    assert lanes["lane_fault_sim"]["used"], lanes["lane_fault_sim"]
    prefix = lanes["serial_prefix_regrade"]
    assert prefix["status"] == "PASS" and prefix["regraded"] > 0 and not prefix["whole_program"], prefix
    assert prefix["lane_fault_sim"]["used"], prefix["lane_fault_sim"]
    assert icarus["serial_prefix_regrade"]["lane_fault_sim"]["used"] is False
    if model == "transition":
        assert prefix_delays[-1] == lanes["gross_delay_ps"] is not None     # spelled explicitly by the caller
    for key in SAME + ("not_graded_on_serial_program", "not_graded_faults"):
        assert icarus.get(key) == lanes.get(key), key
    assert icarus["serial_prefix_regrade"]["detected"] == prefix["detected"]


def test_a_whole_serial_program_is_graded_by_icarus(tmp_path):
    _tools()
    models, netlist = DESIGNS["udp"]
    (tmp_path / "cells.v").write_text(models)
    (tmp_path / "chip.v").write_text(netlist)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "chip.json",
                          tmp_path / "w", jobs=2, logic=PAR_LOGIC)
    assert report["status"] == "PASS"
    assert report["lane_fault_sim"] == {"used": False,
                                        "why": "whole serial program: no native agreement check of the engine there yet"}


# ---------------------------------------------------------------- no simulator needed
SHEBANG = "#! /nix/store/0000-iverilog-unstable-bff0879494a5/bin/vvp\n"
HEAD = ':vpi_time_precision - 12;\nS_0x1 .scope module, "top" "top" 2 3, 0 0 0;\n'


def test_reasons_carry_no_compile_specific_text(tmp_path):
    for address in ("0x5e9ffbf9ec20", "0x58ae1f6ed8e0"):
        vvp = tmp_path / "x.vvp"
        vvp.write_text(SHEBANG + HEAD + f"E_{address} .event edge;\n")
        with pytest.raises(Unsupported) as refused:
            read_vvp(vvp)
        assert str(refused.value) == "directive .event (in top)"
    report = {}
    lane_fault_sim.span_results({"binary": tmp_path / "deep" / "dir" / "missing.vvp", "prefix": "parallel"}, [(0, 1)],
                                jobs=1, report=report, native=None, fault_role=str, inert={"first": 0, "checks": 1})
    assert str(tmp_path) not in report["lane_fault_sim"]["why"] and set(report["lane_fault_sim"]) == {"used", "why"}


@pytest.mark.parametrize("text, reason", [
    (SHEBANG + HEAD + "L_0x2 .functor XOR 1, C4<0>, C4<1>, C4<0>, C4<0>;\n", "functor type XOR"),
    (SHEBANG + HEAD + "L_0x2 .functor AND 1 [6 2], C4<0>, C4<1>, C4<0>, C4<0>;\n", "drive strength"),
    (SHEBANG + HEAD + "L_0x2 .resolv triand, L_0x3, L_0x4;\n", "resolver triand"),
    (SHEBANG + HEAD + "L_0x2 .resolv tri, L_0x3, L_0x4, L_0x5, L_0x6, L_0x7;\n", "resolver tri of 5 drivers"),
    (SHEBANG + HEAD + "L_0x5 .functor BUFT 1, C4<0>;\nL_0x6 .functor BUFT 1, C4<1>;\n"
     "I0x2 .island tran;\np0x3 .port I0x2, L_0x5;\np0x4 .port I0x2, L_0x6;\n"
     " .tranvp 1 1 0, I0x2, p0x3 p0x4;\n", "not a vector port on three-state pads"),
    (SHEBANG + HEAD + "I0x2 .island tran;\n .tran I0x2, p0x3 p0x4;\n", "compiled line .tran"),
    (SHEBANG + HEAD + "L_0x2 .delay 1 (1000,1000,3000) L_0x2/d;\n", "turn-off time"),
    (SHEBANG + HEAD + "    .something new;\n", "compiled line .something"),
    (SHEBANG + HEAD + "    %load/vec4 v0x9_0;\n", "compiled line %load"),
    (SHEBANG + HEAD + "something unknown\n", "compiled line something"),
    (SHEBANG + ':ivl_delay_selection "MAXIMUM";\n' + HEAD, "delay selection"),
    (SHEBANG + ':vpi_module "/x/lib/ivl/custom.vpi";\n' + HEAD, "VPI module"),
    (SHEBANG + ":ivl_new_header 1;\n" + HEAD, "compiled header :ivl_new_header"),
    (SHEBANG + HEAD + "TD_0x9 ;  top.u.cell_task\n", "outside the bench"),
    (SHEBANG + HEAD + "TD_0x9 ; production_fault_grade_tb.dut.g0.init_task\n", "outside the bench"),
    (SHEBANG + HEAD + "TD_0x9 ; production_fault_grade_tb.extra\n", "outside the bench"),
    (SHEBANG + HEAD + 'v0x5 .array/4u "mem", 0 3, 7 0;\n', "a memory outside the bench"),
    (HEAD, "does not name the vvp"),
])
def test_unknown_compiled_lines_are_named(tmp_path, text, reason):
    vvp = tmp_path / "x.vvp"
    vvp.write_text(text)
    with pytest.raises(Unsupported, match=reason):
        read_vvp(vvp)


@pytest.mark.parametrize("driver, reason", [
    # accepted, so the build goes on to this fragment's missing bench thread
    (".functor BUFZ 1, C4<1>, C4<0>, C4<0>, C4<0>;", "0 bench threads"),   # what the grader's own delay statement compiles to
    (".functor BUFT 1, C8<551>, C4<0>, C4<0>, C4<0>;", "strengths into the fault-selected delay"),   # a pull: vvp delays it as one
])
def test_strengths_into_the_fault_selected_delay_are_refused(tmp_path, driver, reason):
    vvp = tmp_path / "x.vvp"
    words = "".join(f"L_0x{name} .functor BUFT 1, C4<{value:032b}>, C4<0>, C4<0>, C4<0>;\n"
                    for name, value in (("10", 1), ("11", 15000), ("12", 0)))
    vvp.write_text(SHEBANG + HEAD + 'v0x5_0 .var "__tf_fault", 31 0;\n' + words
                   + "L_0x20 .cmp/eq 32, v0x5_0, L_0x10;\n"
                   + "L_0x21 .functor MUXZ 32, L_0x12, L_0x11, L_0x20, C4<>;\n"
                   + f"L_0x30 {driver}\nL_0x31 .delay 1 L_0x30, L_0x21, L_0x21, 0;\n")
    model = read_vvp(vvp)
    with pytest.raises(Unsupported, match=reason):
        lane_fault_sim_net.build(model, set(), model.symbols["v0x5_0"])


def test_only_declared_builds_are_used(tmp_path):
    model = type("M", (), {"first_line": SHEBANG.strip(), "ivl_version": '"14.0 (devel)"'})
    store = "/nix/store/0000-iverilog-unstable-bff0879494a5/bin/vvp"
    identity = lane_fault_sim.simulator_identity(model, (store, "Icarus Verilog runtime version 14.0 (devel) ()"))
    assert identity["store_revision"] == "bff0879494a5" and identity["runs_with"] == "vvp"
    assert lane_fault_sim.validated_build(identity)["identity"] == {"store_revision": "bff0879494"}
    released = store.replace("bff0879494a5", "d7d5faca80d6")     # image 0.5.43
    current = type("M", (), {"first_line": "#! " + released, "ivl_version": '"14.0 (devel)"'})
    assert lane_fault_sim.validated_build(lane_fault_sim.simulator_identity(current, (released, None)))["identity"] == {
        "store_revision": "d7d5faca80"}
    # the vvp that runs the faults decides, and it must be the build that compiled the bench
    other = store.replace("bff0879494a5", "9a325283a2aa")
    with pytest.raises(Unsupported, match="not the build that compiled"):
        lane_fault_sim.simulator_identity(model, (other, None))
    newer = type("M", (), {"first_line": "#! " + other, "ivl_version": '"14.0 (devel)"'})
    assert lane_fault_sim.validated_build(lane_fault_sim.simulator_identity(newer, (other, None))) is None
    # a bench whose first line names no store build steps aside, even when the validated vvp runs it
    local = type("M", (), {"first_line": "#! /usr/local/bin/vvp", "ivl_version": '"14.0 (devel)"'})
    with pytest.raises(Unsupported, match="names no store build"):
        lane_fault_sim.simulator_identity(local, (store, "Icarus Verilog runtime version 14.0 (devel) ()"))
    with pytest.raises(Unsupported, match="names no store build"):
        lane_fault_sim.simulator_identity(type("M", (), {"first_line": "#! /usr/bin/vvp", "ivl_version": None}),
                                          ("/usr/bin/vvp", None))
    # so does a vvp that is not a store build, or none at all
    for running in (("/usr/bin/vvp", None), (None, None)):
        with pytest.raises(Unsupported, match="not a store build"):
            lane_fault_sim.simulator_identity(model, running)
    # an entry may add the version texts to the store revision; an entry without evidence counts for nothing
    version = "Icarus Verilog runtime version 14.0 (devel) ()"
    table = tmp_path / "builds.json"
    table.write_text(json.dumps({"builds": [
        {"identity": {"store_revision": "9a325283a2", "vvp_version": version},
         "evidence": {"records_compared": 5, "mismatches": 0}},
        {"identity": {"store_revision": "9a325283a2"}, "evidence": {"records_compared": 5, "mismatches": 1}}]}))
    tagged = {"store_revision": "9a325283a2aa", "vvp_version": version}
    assert lane_fault_sim.validated_build(tagged, table)["evidence"]["records_compared"] == 5
    assert lane_fault_sim.validated_build({**tagged, "vvp_version": None}, table) is None


def test_a_build_entry_must_name_the_store_revision(tmp_path):
    # every build of the fork prints the same version texts, so an entry naming only those would match any build
    version = "Icarus Verilog runtime version 14.0 (devel) ()"
    table = tmp_path / "builds.json"
    table.write_text(json.dumps({"builds": [
        {"identity": {"vvp_version": version, "ivl_version": '"14.0 (devel)"'},
         "evidence": {"records_compared": 5, "mismatches": 0}}]}))
    for revision in ("bff0879494a5", "9a325283a2aa"):
        identity = {"store_revision": revision, "vvp_version": version, "ivl_version": '"14.0 (devel)"'}
        assert lane_fault_sim.validated_build(identity, table) is None


def test_the_running_vvp_version_is_read_from_standard_error_and_empty_never_matches(tmp_path):
    fake = tmp_path / "vvp"
    fake.write_text("#!/bin/sh\necho 'Icarus Verilog runtime version 14.0 (devel) (s20221226-x)' >&2\n")
    fake.chmod(0o755)
    real, version = lane_fault_sim.running_vvp(str(fake))
    assert real == str(fake.resolve()) and version == "Icarus Verilog runtime version 14.0 (devel) (s20221226-x)"
    silent = tmp_path / "silent"
    silent.write_text("#!/bin/sh\nexit 0\n")
    silent.chmod(0o755)
    assert lane_fault_sim.running_vvp(str(silent))[1] is None
    assert lane_fault_sim.running_vvp(str(tmp_path / "absent")) == (None, None)
    table = tmp_path / "builds.json"
    table.write_text(json.dumps({"builds": [
        {"identity": {"vvp_version": ""}, "evidence": {"records_compared": 5, "mismatches": 0}},
        {"identity": {"store_revision": ""}, "evidence": {"records_compared": 5, "mismatches": 0}},
        {"identity": {}, "evidence": {"records_compared": 5, "mismatches": 0}}]}))
    for empty in ({}, {"store_revision": "", "vvp_version": "", "ivl_version": ""},
                  {"store_revision": None, "vvp_version": None, "ivl_version": None}, {"vvp_version": "x"}):
        assert lane_fault_sim.validated_build(empty, table) is None, empty
    assert lane_fault_sim.validated_build({"store_revision": "", "vvp_version": None}) is None


@pytest.mark.parametrize("key, delay, engine", [("gross_delay_ps", None, True), ("gross_delay_ps", 15000, True),
                                               ("gross_delay_ps", 14000, False), ("gross_delay_ps", 16000, False),
                                               ("small_delay_ps", 15000, False)])
def test_the_prefix_regrade_lets_the_engine_grade_only_the_parallel_grades_gross_delay(tmp_path, monkeypatch, key,
                                                                                         delay, engine):
    # the program's period is 10 ns, so 15000 ps is both its gross delay and the floor; 16000 is above the
    # floor but is not the parallel grade's own delay, and a parallel grade with a small delay passes none
    (tmp_path / "chip.v").write_text(PAR_NETLIST)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))
    _, sites = grader.fault_sites(PAR_NETLIST, "chip")
    names = [f"{site} {end}" for site in sites for end in ("str", "stf")]
    report = {"model": "transition", "faults": len(names), "fault_coverage_pct": 0.0, "detected": 0,
              key: 15000, "classes": {"detected": [], "possibly_detected": [], "undetected": list(names)}}
    assert grader.gross_delay_ps(_par_program()) == 15000
    stages = []

    def grade(*args, **kwargs):
        stages.append(kwargs.get("lane_serial_prefix"))
        return {"status": "PASS", "classes": {"detected": [], "possibly_detected": [], "undetected": []}}
    monkeypatch.setattr(grader, "grade", grade)
    logic = {"SDFF": {"outputs": {"Q"}, "sequential": True, "clock_inputs": {"CLK"}, "asynchronous_inputs": set(),
                      "reads": {"Q": {"D", "SI", "SE", "CLK"}}, "inouts": set()},
             "AND2": {"outputs": {"Z"}, "reads": {"Z": {"A1", "A2"}}, "inouts": set(), "constant_outputs": {},
                      "buffer_outputs": {}},
             "BUF": {"outputs": {"Z"}, "reads": {"Z": {"I"}}, "inouts": set(), "constant_outputs": {},
                     "buffer_outputs": {"Z": "I"}}}
    grader.serial_prefix_regrade(report, tmp_path / "chip.v", "chip", [], tmp_path / "chip.json", tmp_path / "w",
                                 {"controls": PAR_CONTROLS, "shift_value": 1}, logic=logic, model="transition",
                                 delay_ps=delay)
    assert stages == [engine]


@pytest.mark.parametrize("key, delay, engine", [("gross_delay_ps", None, True), ("gross_delay_ps", 15000, True),
                                               ("gross_delay_ps", 16000, False), ("small_delay_ps", 15000, False)])
def test_the_whole_program_replay_gets_the_same_engine_flag_as_the_prefix(tmp_path, monkeypatch, key, delay, engine):
    # the shift faults the prefix leaves are replayed on the whole program, one process per fault from time
    # zero like the prefix: the engine (with its per-run native guard) may grade them under the same delay rule
    (tmp_path / "chip.v").write_text(PAR_NETLIST)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))
    _, sites = grader.fault_sites(PAR_NETLIST, "chip")
    names = [f"{site} {end}" for site in sites for end in ("str", "stf")]
    report = {"model": "transition", "faults": len(names), "fault_coverage_pct": 0.0, "detected": 0,
              key: 15000, "classes": {"detected": [], "possibly_detected": [], "undetected": list(names)}}
    stages = []

    def grade(netlist, top, models, program, folder, **kwargs):
        stages.append((Path(folder).name, kwargs.get("lane_serial_prefix")))
        return {"status": "PASS", "classes": {"detected": [], "possibly_detected": [], "undetected": []}}
    monkeypatch.setattr(grader, "grade", grade)
    monkeypatch.setattr(grader, "shift_cone", lambda *args: (lambda site: True))
    graded = grader.serial_prefix_regrade(report, tmp_path / "chip.v", "chip", [], tmp_path / "chip.json",
                                          tmp_path / "w", {"controls": PAR_CONTROLS, "shift_value": 1},
                                          whole_directory=tmp_path / "whole", logic={}, model="transition",
                                          delay_ps=delay)
    assert stages == [("w", engine), ("whole", engine)], stages
    assert graded["serial_whole_regrade"]["faults"] == len(names) and graded["not_graded_on_serial_program"] == 0


@pytest.mark.parametrize("delay, engine", [(15000, True), (14000, False)])
def test_grade_drops_the_prefix_flag_below_its_programs_gross_delay(tmp_path, delay, engine):
    # grade() itself: the flag certifies a gross delay, so a number below this program's gross delay is a
    # small delay defect and only Icarus grades it, whatever the caller certifies
    _tools()
    models, netlist = DESIGNS["gf180"]
    (tmp_path / "cells.v").write_text(models)
    (tmp_path / "chip.v").write_text(netlist)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))
    # one fault per process, as the prefix re-grade passes its targets: without the floor rule both delays would
    # reach the engine, so 14000 ps stepping aside is the floor rule's doing
    _, sites = grader.fault_sites(netlist, "chip")
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "chip.json", tmp_path / "w",
                          jobs=4, logic=PAR_LOGIC, model="transition", delay_ps=delay, lane_serial_prefix=True,
                          fault_subset=list(range(2 * len(sites))))
    assert report["status"] == "PASS", report.get("detail")
    assert report["lane_fault_sim"]["used"] is engine, report["lane_fault_sim"]
    if not engine:
        assert report["lane_fault_sim"]["why"] == "small delay defect"


def test_the_guard_sample_covers_every_stratum_and_is_half_detected():
    faults = list(range(200))
    found = {f: (("x", "1", "1") if f % 7 == 0 else ("x", "0", "0"), None, None) for f in faults}
    roles = ["primary port", "cell output", "cell input", "sequential cell D"]
    picks, seed = lane_fault_sim.guard_sample(found, faults, lambda f: roles[f % 4])
    strata = {(("0/rise", "1/fall")[f % 2], roles[f % 4], "detected" if f % 7 == 0 else "not detected") for f in faults}
    assert {tuple(stratum) for _, stratum in picks} == strata
    assert len(picks) >= lane_fault_sim.GUARD_MINIMUM
    assert 2 * sum(stratum[2] == "detected" for _, stratum in picks) >= len(picks)
    assert lane_fault_sim.guard_sample(found, faults, lambda f: roles[f % 4]) == (picks, seed)   # no clock in it
    assert lane_fault_sim.guard_sample(found, faults[1:], lambda f: roles[f % 4])[1] != seed
    # fewer detected faults than half the sample: every one of them is drawn
    scarce = {f: (("x", "1", "1") if f in (3, 50, 101) else ("x", "0", "0"), None, None) for f in faults}
    picks, _ = lane_fault_sim.guard_sample(scarce, faults, lambda f: roles[f % 4])
    assert len(picks) == lane_fault_sim.GUARD_MINIMUM
    assert {f for f, stratum in picks if stratum[2] == "detected"} == {3, 50, 101}


def test_any_failure_of_the_engine_path_hands_the_grade_to_icarus(tmp_path):
    report = {}
    assert lane_fault_sim.span_results({"binary": tmp_path / "missing.vvp", "prefix": "parallel"}, [(0, 1)], jobs=1,
                                       report=report, native=None, fault_role=str, inert={"first": 0, "checks": 1}) is None
    assert report["lane_fault_sim"]["used"] is False
    assert "FileNotFoundError" in report["lane_fault_sim"]["why"]


def test_the_switch_and_caller_reasons_keep_icarus(tmp_path, monkeypatch):
    report = {}
    monkeypatch.setenv("VIBEIC_LANE_FAULT_SIM", "0")
    assert lane_fault_sim.span_results({"binary": tmp_path / "grade.vvp", "prefix": "vvp"}, [(0, 1)], jobs=1,
                                       report=report, native=None) is None
    assert report["lane_fault_sim"]["why"] == "turned off by VIBEIC_LANE_FAULT_SIM=0"
    monkeypatch.delenv("VIBEIC_LANE_FAULT_SIM")
    assert lane_fault_sim.span_results({"binary": tmp_path / "grade.vvp", "prefix": "vvp"}, [(0, 1)], jobs=1,
                                       report=report, native=None, refuse="SDF delays") is None
    assert report["lane_fault_sim"] == {"used": False, "why": "SDF delays"}


def _benches(model, warm_up=False):
    native = _par_program()
    ports = [{"name": n, "direction": "input", "left": None, "right": None} for n in ("clk", "se", "si", "a")]
    ports += [{"name": n, "direction": "output", "left": None, "right": None} for n in ("so", "y")]
    folder = Path(tempfile.mkdtemp())
    serial, facts = grader.bench(native, "chip", ports, ["a", "g0.Z"], folder / "events.hex", model=model,
                                 warm_up=warm_up)
    nets = grader.scan_chain_nets(PAR_NETLIST, "chip", PAR_LOGIC, "si", "so", ["s0", "s1"])
    plan = grader.parallel_scan_plan(native, PAR_CONTROLS, 1, nets, facts["times_ps"], facts["rows"])
    parallel = grader.parallel_bench(serial, plan, nets, folder / "events.hex")
    return folder, serial, parallel


@pytest.mark.parametrize("model", ["stuck_at", "transition"])
def test_the_benches_the_grader_writes_today_pass_the_template_check(model):
    # A generator edit that changes the bench text switches the engine off; this test says so first.
    folder, serial, parallel = _benches(model)
    for kind, text, name in (("S", serial, "production_fault_grade_tb.v"), ("P", parallel, "parallel_fault_grade_tb.v")):
        (folder / name).write_text(text)
        bench = lane_fault_sim._Bench(folder / name, kind)
        assert bench.sections["faults"][0] == ("var" if model == "transition" else "force")
    edited = folder / "edited_tb.v"
    edited.write_text(serial.replace("soft_any = soft_any | hit_soft;", "soft_any = soft_any | hit_soft | hit_hard;"))
    with pytest.raises(Unsupported, match="differs from the template"):
        lane_fault_sim._Bench(edited, "S")
    # a per-fault warm-up walk over the whole program is not replayed: the engine steps aside
    folder, serial, _ = _benches(model, warm_up=True)
    (folder / "production_fault_grade_tb.v").write_text(serial)
    with pytest.raises(Unsupported, match="warm-state preload"):
        lane_fault_sim._Bench(folder / "production_fault_grade_tb.v", "S")
