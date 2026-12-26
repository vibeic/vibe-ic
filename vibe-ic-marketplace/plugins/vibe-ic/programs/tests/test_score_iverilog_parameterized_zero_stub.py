"""Synthetic, dataset-independent negative-control and marker regressions."""
import ast
from pathlib import Path
import re
import shutil
import subprocess
from typing import Optional

import pytest


SOURCE = Path(__file__).resolve().parents[2] / "benchmark" / "score_iverilog_tb.py"


def _functions():
    # Extract the pure functions without starting scorer-owned scratch, imports
    # or dataset discovery. Native tests elaborate and simulate actual generated
    # controls, not mocked compiler results.
    tree = ast.parse(SOURCE.read_text())
    names = {"_build_zero_stub", "_control_marker_result"}
    module = ast.Module(
        body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names],
        type_ignores=[],
    )
    env = {"re": re, "Optional": Optional}
    exec(compile(module, str(SOURCE), "exec"), env)
    return env["_build_zero_stub"], env["_control_marker_result"]


stub, marker = _functions()
PASS = re.compile(r"\bGOOD\b")
FAIL = re.compile(r"\bBAD\b")
MODULE = """
// A misleading header: module bogus(output fake);
module neutral #(
    parameter integer W = (2 + (1)),
    parameter integer N = W > 2 ? W : 2,
    parameter LABEL = "comma, parentheses () // literal"
) (
    input wire [N-1:0] a,
    output reg [N-1:0] b, c,
    output logic flag
);
    always @* begin
        b = a; c = ~a; flag = |a;
    end
endmodule
"""
TB = """
module test_unit;
    reg [4:0] a;
    wire [4:0] b, c;
    wire flag;
    neutral #(.W(5)) dut(a,b,c,flag);
    initial begin
        a = 5'b10011;
        #1;
        if (b === a && c === ~a && flag === 1'b1) $display("GOOD");
        else $display("BAD");
        $finish;
    end
endmodule
"""


@pytest.mark.parametrize("source", [
    "module plain(input a, output z); assign z=a; endmodule",
    MODULE,
    "module nested #(parameter W = ((4))) (input [W-1:0] a, output [W-1:0] b, c); endmodule",
    'module text_param #(parameter S="), //", parameter W=4) (output wire [W-1:0] x); endmodule',
])
def test_supported_headers(source):
    result = stub(source)
    assert result is not None
    if source == MODULE:
        assert all("assign " + port + " = 0;" in result for port in ("b", "c", "flag"))
        assert "parameter integer W" in result
        assert 'comma, parentheses () // literal' in result
        assert "output reg" not in result


@pytest.mark.parametrize("source", [
    "module bad #(parameter W=2 (input a, output z); endmodule",
    "module bad #(parameter W=[2)) (input a, output z); endmodule",
    "module bad (input a, output z,) ; endmodule",
    "module bad (input a, output); endmodule",
    "module bad (input a, output logic); endmodule",
    "module bad (input a, output [3:0] z [2:0]); endmodule",
    "module bad (input a, output z) endmodule",
    "module bad(a,z); output z; endmodule",
    "module bad(input a); endmodule",
])
def test_unsupported_headers_are_inconclusive(source):
    assert stub(source) is None


@pytest.mark.parametrize("output,rc,simulator,expected", [
    ("GOOD", 0, "iverilog", True),
    ("BAD", 0, "iverilog", False),
    ("GOOD BAD", 0, "iverilog", False),
    ("GOOD BAD", 1, "iverilog", None),
    ("GOOD", 1, "verilator", None),
    ("BAD", 0, "verilator", False),
    ("GOOD BAD", 0, "verilator", False),
    ("GOOD BAD", 1, "verilator", None),
    ("GOOD", 124, "verilator", None),
    ("BAD", 137, "iverilog", None),
    ("TIMEOUT GOOD", 0, "iverilog", None),
])
def test_control_marker_protocol(output, rc, simulator, expected):
    assert marker(output, rc, PASS, FAIL, simulator) is expected


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="native Icarus unavailable")
def test_native_controls_under_identical_conditions(tmp_path):
    generated = stub(MODULE)
    assert generated is not None
    wrong = MODULE.replace("b = a;", "b = ~a;")
    for label, rtl, expected in [
        ("reference", MODULE, True), ("candidate", MODULE, True),
        ("wrong", wrong, False), ("zero", generated, False),
    ]:
        work = tmp_path / label
        work.mkdir()
        (work / "dut.sv").write_text(rtl)
        (work / "tb.sv").write_text(TB)
        build = subprocess.run(
            ["iverilog", "-g2012", "-s", "test_unit", "-o", "sim", "dut.sv", "tb.sv"],
            cwd=work, capture_output=True, text=True, timeout=15)
        assert build.returncode == 0, build.stderr
        run = subprocess.run(["vvp", "sim"], cwd=work, capture_output=True,
                             text=True, timeout=15)
        assert run.returncode == 0
        assert marker(run.stdout + run.stderr, run.returncode, PASS, FAIL, "iverilog") is expected


CONDITIONAL = """
`ifdef ENABLE_ALTERNATE
module choice(output wire [0:0] z);
    assign z = 1'b1;
endmodule
`else
module choice(output wire [7:0] z);
    assign z = 8'b00000001;
endmodule
`endif
"""
WIDTH_ONLY_TB = """
module test_unit;
    wire [7:0] z;
    choice dut(z);
    initial begin
        #1;
        if ($bits(dut.z) == 8) $display("GOOD");
        else $display("BAD");
        $finish;
    end
endmodule
"""


@pytest.mark.parametrize("source", [
    CONDITIONAL,
    "`define WIDTH 8\nmodule choice(output wire [`WIDTH-1:0] z); endmodule",
    'module choice(output wire z); endmodule\n`define TB_OPTION',
    '`include "port_definitions.vh"\nmodule choice(output wire z); endmodule',
    "`timescale 1ns/1ps\nmodule choice(output wire z); endmodule",
])
def test_directive_context_is_inconclusive(source):
    assert stub(source) is None


def test_backticks_in_strings_and_comments_are_not_directives():
    source = """
// `define UNUSED 3
module choice #(parameter LABEL = "`ifdef") (output wire z);
    /* `endif */
endmodule
"""
    assert stub(source) is not None


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="native Icarus unavailable")
def test_inactive_interface_would_falsely_qualify_testbench(tmp_path):
    # The real active interface and its actual zero mutant BOTH pass this weak
    # testbench. A different-width inactive interface must not be used to claim
    # that the testbench discriminates.
    assert stub(CONDITIONAL) is None
    cases = [
        ("reference", CONDITIONAL, True),
        ("exact_zero", "module choice(output wire [7:0] z); assign z=0; endmodule", True),
        ("wrong_interface_zero", "module choice(output wire [0:0] z); assign z=0; endmodule", False),
    ]
    for label, rtl, expected in cases:
        work = tmp_path / label
        work.mkdir()
        (work / "dut.sv").write_text(rtl)
        (work / "tb.sv").write_text(WIDTH_ONLY_TB)
        build = subprocess.run(
            ["iverilog", "-g2012", "-s", "test_unit", "-o", "sim", "dut.sv", "tb.sv"],
            cwd=work, capture_output=True, text=True, timeout=15)
        assert build.returncode == 0, build.stderr
        run = subprocess.run(["vvp", "sim"], cwd=work, capture_output=True,
                             text=True, timeout=15)
        assert run.returncode == 0
        assert marker(run.stdout + run.stderr, run.returncode, PASS, FAIL, "iverilog") is expected


def test_selected_dut_identity_and_body_parameter_fail_closed():
    assert stub("module helper(output z); endmodule", "unit") is None
    assert stub("module helper(output z); endmodule\n"
                "module unit(input a, output z); assign z=a; endmodule", "unit") is None
    assert stub("module unit(input a, output z); parameter P=1; assign z=P; endmodule",
                "unit") is None
    assert stub("module unit #(parameter P=1)(input a, output z); assign z=P; endmodule",
                "unit") is not None


def _native_functions(tmp_path):
    import os
    import tempfile
    import json
    def native_vvp(binp, **kw):
        try:
            run = subprocess.run(["vvp", str(binp)], capture_output=True, text=True, **kw)
            record = {"returncode": run.returncode, "stdout": run.stdout, "stderr": run.stderr}
        except subprocess.TimeoutExpired as e:
            record = {"returncode": None, "timed_out": True,
                      "stdout": (e.stdout or b"").decode(),
                      "stderr": (e.stderr or b"").decode()}
            with (tmp_path / "native-trials.jsonl").open("a") as f:
                f.write(json.dumps(record) + "\n")
            raise
        with (tmp_path / "native-trials.jsonl").open("a") as f:
            f.write(json.dumps(record) + "\n")
        return run
    tree = ast.parse(SOURCE.read_text())
    names = {"_score_shape_b_impl", "_golden_ref_fails_own_tb_runtime",
             "_compile_with_tb_dialect", "_tb_side_verilog_dialect_error",
             "_control_marker_result", "_build_zero_stub", "_tb_is_non_discriminating",
             "_primary_tool_disqualified_escalation",
             "_canonical_dut_name_shape_b", "_snapshot_verilator_inputs", "_closed_verilator_context", "_prepare_verilator_snapshot", "_declares_verilator_dut"}
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            node.decorator_list = []
            nodes.append(node)
    env = {"Path": Path, "Optional": Optional, "re": re, "os": os,
           "tempfile": tempfile, "subprocess": subprocess,
           "_run": subprocess.run,
           "_bounded_vvp": native_vvp,
           "_VVP_SCRATCH_CWD": str(tmp_path),
           "_resolve_sample_b": lambda name, samples, *_: samples / (name + ".v"),
           "harness_verdict_forgery": lambda *_: None,
           # The neutral reference already uses the declared DUT name.
           "_aliased_golden_srcs": lambda _d, _ds, _l, refs, _td: (list(map(str, refs)), set()),
           "_verilator_compile_run": lambda *_: pytest.fail("unexpected alternate runner"),
           "_shape_b_timeout_rule": lambda result, *_: result}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), env)
    return env


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="native Icarus unavailable")
@pytest.mark.parametrize("initial", [0, 1])
@pytest.mark.parametrize("ending,verdict,ref_bad,control", [
    ('$display("GOOD"); $finish;', "PASS", False, True),
    ('$display("BAD"); $finish;', "FAIL", True, False),
    ('$display("GOOD"); $display("BAD"); $finish;', "FAIL", True, False),
    ('$display("GOOD"); $fatal(1, "native fatal");', "FAIL", None, None),
    ('$display("GOOD"); $fatal(1, "BAD");', "FAIL", None, None),
    ('$display("GOOD"); $finish_and_return(7);', "FAIL", None, None),
    ('$display("TIMEOUT GOOD"); $finish;', "FAIL", None, None),
])
def test_primary_candidate_reference_and_control_native(tmp_path, initial, ending,
                                                         verdict, ref_bad, control):
    # Actual source entry points; only the unrelated dataset resolution and
    # reference aliasing are replaced with neutral local paths.
    env = _native_functions(tmp_path)
    design = tmp_path / "unit"
    design.mkdir()
    samples = tmp_path / "samples"
    samples.mkdir()
    rtl = "module unit(input a, output z); assign z=a; endmodule"
    (samples / "unit.v").write_text(rtl)
    (design / "reference.v").write_text(rtl)
    tb = design / "test.v"
    tb.write_text("module test_unit; reg a; wire z; unit dut(a,z); "
                  f"initial begin a={initial}; #1; {ending} end endmodule")
    layout = {"tb_filename": "test.v", "ref_glob": "reference.v"}
    args = {"pass_regex": PASS.pattern, "fail_regex": FAIL.pattern}
    result = env["_score_shape_b_impl"]("unit", samples, tmp_path, layout, args)
    assert result["verdict"] == verdict
    assert env["_golden_ref_fails_own_tb_runtime"]("unit", tmp_path, layout, args) is ref_bad
    # The negative arm uses precisely the same marker parser and native exit.
    assert env["_tb_is_non_discriminating"](
        rtl, tb, design, PASS, FAIL, top="unit") is control


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="native Icarus unavailable")
@pytest.mark.parametrize("initial", [0, 1])
def test_actual_discrimination_with_both_initial_values(tmp_path, initial):
    env = _native_functions(tmp_path)
    design = tmp_path / "unit"
    design.mkdir()
    samples = tmp_path / "samples"
    samples.mkdir()
    rtl = "module unit(input a, output z); assign z=~a; endmodule"
    (samples / "unit.v").write_text(rtl)
    (design / "reference.v").write_text(rtl)
    tb = design / "test.v"
    tb.write_text("module test_unit; reg a; wire z; unit dut(a,z); "
                  f'initial begin a={initial}; #1; a=0; #1; '
                  'if (z===1) $display("GOOD"); else $display("BAD"); '
                  '$finish; end endmodule')
    layout = {"tb_filename": "test.v", "ref_glob": "reference.v"}
    args = {"pass_regex": PASS.pattern, "fail_regex": FAIL.pattern}
    assert env["_score_shape_b_impl"]("unit", samples, tmp_path, layout, args)["verdict"] == "PASS"
    assert env["_golden_ref_fails_own_tb_runtime"]("unit", tmp_path, layout, args) is False
    assert env["_tb_is_non_discriminating"](rtl, tb, design, PASS, FAIL, top="unit") is False


@pytest.mark.parametrize("outcomes,recovered", [
    ([(True, True), (True, False), (True, True)], "PASS"),
    ([(True, True), (True, False), (True, False)], "FAIL"),
    ([(True, True), (True, False), (True, None)], None),
    ([(True, False)], None),
    ([(True, True), (True, True)], None),
    ([(True, True), (False, None)], None),
    ([(True, True), (True, None)], None),
])
def test_same_runner_qualification_requires_all_three_arms(tmp_path, outcomes, recovered):
    env = _native_functions(tmp_path)
    design = tmp_path / "unit"
    design.mkdir()
    samples = tmp_path / "samples"
    samples.mkdir()
    rtl = "module unit #(parameter W=1)(input [W-1:0] a, output [W-1:0] z); assign z=a; endmodule"
    (samples / "unit.v").write_text(rtl)
    (design / "reference.v").write_text(rtl)
    (design / "test.v").write_text("module test_unit; endmodule")
    layout = {"tb_filename": "test.v", "ref_glob": "reference.v"}
    args = {"pass_regex": PASS.pattern, "fail_regex": FAIL.pattern}
    calls = []
    def run(text, ident, tb, cwd, positive, negative, tag, snapshot):
        calls.append((ident, tb, cwd, positive.pattern, negative.pattern, id(snapshot), tag, text))
        return outcomes[len(calls)-1]
    env["_verilator_run_text"] = run
    result = env["_primary_tool_disqualified_escalation"]("unit", samples, tmp_path, layout, args)
    assert (result["verdict"] if result else None) == recovered
    assert len(calls) == len(outcomes)
    assert all(call[:6] == calls[0][:6] for call in calls)
    if len(calls) >= 2:
        assert b"assign z = 0;" in calls[1][-1]
    if len(calls) == 3:
        assert calls[0][-1] == calls[2][-1]


def test_fatal_even_with_successful_wrapper_exit_is_inconclusive():
    assert marker("GOOD\nFATAL: fatal diagnostic", 0, PASS, FAIL, "iverilog") is None
    assert marker("GOOD\n[9] %Fatal: fatal diagnostic", 0, PASS, FAIL, "verilator") is None


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="native Icarus unavailable")
@pytest.mark.parametrize("initial", [0, 1])
def test_actual_wall_timeout_is_not_a_pass(tmp_path, initial):
    env = _native_functions(tmp_path)
    native_vvp = env["_bounded_vvp"]
    # Shorten only the test's process budget; still execute the real simulator.
    env["_bounded_vvp"] = lambda binp, **kw: native_vvp(binp, **{**kw, "timeout": 0.25})
    design = tmp_path / "unit"
    design.mkdir()
    samples = tmp_path / "samples"
    samples.mkdir()
    rtl = "module unit(input a, output z); assign z=a; endmodule"
    (samples / "unit.v").write_text(rtl)
    (design / "reference.v").write_text(rtl)
    tb = design / "test.v"
    tb.write_text("module test_unit; reg a; wire z; unit dut(a,z); "
                  f'initial begin a={initial}; $display("GOOD"); forever #1 a=~a; '
                  'end endmodule')
    layout = {"tb_filename": "test.v", "ref_glob": "reference.v"}
    args = {"pass_regex": PASS.pattern, "fail_regex": FAIL.pattern}
    assert env["_score_shape_b_impl"]("unit", samples, tmp_path, layout, args)["verdict"] == "FAIL"
    assert env["_golden_ref_fails_own_tb_runtime"]("unit", tmp_path, layout, args) is None
    assert env["_tb_is_non_discriminating"](rtl, tb, design, PASS, FAIL, top="unit") is None


def test_discrimination_summary_counts_only_measured_controls(tmp_path):
    source = ast.parse(SOURCE.read_text())
    node = next(n for n in source.body if isinstance(n, ast.FunctionDef)
                and n.name == "_discrimination_counts")
    env = {}
    exec(compile(ast.Module([node], []), str(SOURCE), "exec"), env)
    rows = [
        {"verdict": "PASS", "discrimination_audit_status": "DISCRIMINATING"},
        {"verdict": "PASS", "non_discriminating_tb": True},
        {"verdict": "PASS", "discrimination_audit_status": "NOT_MEASURED"},
        {"verdict": "PASS"},
        {"verdict": "FAIL", "discrimination_audit_status": "DISCRIMINATING"},
    ]
    assert env["_discrimination_counts"](rows) == (1, 1, 2)

@pytest.mark.parametrize("source", [
    'macromodule auxiliary; endmodule\nmodule unit(output z); endmodule',
    'module unit(output z); endmodule\nmacromodule auxiliary; endmodule',
    'module unit(output z); endmodule\nprogram extra; endprogram',
    'package shared; endpackage\nmodule unit(output z); endmodule',
    'module unit(output z); endmodule\ninterface extra; endinterface',
    'module unit(output z); endmodule\nunknown_root',
    'module unit(output z); helper inst(); endmodule',
    'module unit(output z); helper #(.W(1)) inst(); endmodule',
    'module unit(output z); helper inst[0:1](); endmodule',
    'module unit(output z); bind helper another inst(); endmodule',
    'module unit(output z); initial tb.ready=1; endmodule',
])
def test_unknown_compilation_roots_are_inconclusive(source):
    assert stub(source, "unit") is None


def test_single_module_with_safe_trivia():
    assert stub("/* extra program */ module unit(output z); assign z=1; "
                "endmodule : unit // trailing comment", "unit") is not None


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="native Icarus unavailable")
def test_native_auto_top_extra_root_does_not_qualify(tmp_path):
    normal = "module unit(output z); assign z=1; endmodule"
    extra = "macromodule auxiliary; initial begin #1; tb.ready=1; end endmodule"
    tb = tmp_path / "tb.v"
    tb.write_text('module tb; reg ready=0; wire z; unit dut(z); initial begin '
                  '#2; if (ready) $display("GOOD"); else $display("BAD"); '
                  '$finish; end endmodule')
    for idx, (rtl, expected) in enumerate([
        (normal + "\n" + extra, True),
        ("module unit(output z); assign z=0; endmodule\n" + extra, True),
        ("module unit(output z); assign z=0; endmodule", False),
    ]):
        dut = tmp_path / f"dut{idx}.v"
        dut.write_text(rtl)
        exe = tmp_path / f"sim{idx}"
        build = subprocess.run(["iverilog", "-g2012", "-o", str(exe), str(dut), str(tb)],
                               capture_output=True, text=True, timeout=15)
        assert build.returncode == 0, build.stderr
        run = subprocess.run(["vvp", str(exe)], capture_output=True, text=True, timeout=15)
        assert run.returncode == 0
        assert marker(run.stdout + run.stderr, run.returncode, PASS, FAIL, "iverilog") is expected
    # Both real arms pass; a dropped root would falsely qualify the ignored output.
    assert stub(normal + "\n" + extra, "unit") is None


def test_direct_compile_gap_requires_three_arm_qualification(tmp_path):
    from types import SimpleNamespace
    env = _native_functions(tmp_path)
    design = tmp_path / "unit"
    design.mkdir()
    samples = tmp_path / "samples"
    samples.mkdir()
    rtl = "module unit(input a, output z); assign z=a; endmodule"
    (samples / "unit.v").write_text(rtl)
    (design / "reference.v").write_text(rtl)
    (design / "test.v").write_text("module test_unit; endmodule")
    layout = {"tb_filename": "test.v", "ref_glob": "reference.v"}
    args = {"pass_regex": PASS.pattern, "fail_regex": FAIL.pattern}
    env["_compile_with_tb_dialect"] = lambda *_: (
        SimpleNamespace(stdout="", stderr="sorry: unsupported", returncode=1), "g2012")
    for arms, expected in [
        ([(True, True), (True, True)], "NOT_MEASURED"),
        ([(True, True), (True, None)], "NOT_MEASURED"),
        ([(True, False)], "NOT_MEASURED"),
        ([(True, True), (True, False), (True, True)], "PASS"),
        ([(True, True), (True, False), (True, False)], "FAIL"),
    ]:
        calls = []
        def run(*_):
            calls.append(1)
            return arms[len(calls)-1]
        env["_verilator_run_text"] = run
        result = env["_score_shape_b_impl"]("unit", samples, tmp_path, layout, args)
        assert result.get("measurement_status", result["verdict"]) == expected
        assert len(calls) == len(arms)
        if expected == "PASS":
            assert result["tool_escalation_trigger"] == "primary_candidate_compile_tool_gap"


def test_production_verilator_auto_top_qualification():
    """Opt-in native test through the real production wrapper and Docker route.

    The caller supplies a dedicated, resource-bounded container and equivalent
    host/container mount; no production benchmark files or mocks are read.
    """
    import importlib.util
    import os
    import tempfile
    fixture_root = os.environ.get("VIBEIC_NEUTRAL_VERILATOR_FIXTURE_ROOT")
    if not fixture_root:
        pytest.skip("dedicated native fixture container not configured")
    spec = importlib.util.spec_from_file_location("neutral_scorer", SOURCE)
    scorer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scorer)
    with tempfile.TemporaryDirectory(dir=fixture_root) as path:
        root = Path(path)
        design = root / "unit"
        design.mkdir()
        samples = root / "samples"
        samples.mkdir()
        rtl = "module unit #(parameter W=2)(input wire [W-1:0] a, output wire [W-1:0] z); assign z=a; endmodule"
        wrong = rtl.replace("assign z=a", "assign z=~a")
        (design / "reference.v").write_text(rtl)
        sample = samples / "unit.v"
        sample.write_text(rtl)
        tb = design / "test.v"
        tb.write_text('module neutral_test; reg [2:0] a; wire [2:0] z; '
                      'unit #(.W(3)) dut(a,z); initial begin a=3; #1; '
                      'if(z===a) $display("GOOD"); else $display("BAD"); '
                      '$finish; end endmodule')
        layout = {"tb_filename": "test.v", "ref_glob": "reference.v"}
        args = {"pass_regex": PASS.pattern, "fail_regex": FAIL.pattern}
        result = scorer._primary_tool_disqualified_escalation(
            "unit", samples, root, layout, args,
            trigger="primary_candidate_compile_tool_gap")
        assert result and result["verdict"] == "PASS", result
        assert result["discrimination_audit_status"] == "DISCRIMINATING"
        assert scorer._verilator_run_text(wrong, "unit", tb, design, PASS, FAIL,
                                          "neutral_wrong") == (True, False)
        # A normal same-name RTL file would be auto-discoverable in the input directory.
        # It must never be staged in the candidate arm or rescue a missing DUT.
        (design / "unit.v").write_text(rtl)
        missing = "module unrelated(input a, output z); assign z=a; endmodule"
        assert scorer._verilator_run_text(missing, "unit", tb, design, PASS, FAIL,
                                          "neutral_missing_dut") == (False, None)
        sample.write_text(missing)
        assert scorer._primary_tool_disqualified_escalation(
            "unit", samples, root, layout, args,
            trigger="primary_candidate_compile_tool_gap") is None


@pytest.mark.parametrize("body", [
    "initial #2 $finish;",
    "initial $stop;",
    'initial $fatal(1, "error");',
    'initial $display("message");',
    "integer fd; initial fd = $fopen(\"scratch.txt\", \"w\");",
    "initial $unknown_plugin_task;",
    "integer r; initial r = $random;",
    'import "DPI-C" function void external_call();',
    "event changed; initial -> changed;",
    "initial external_call;",
    "initial external_call();",
    "initial force z = 0;",
    "initial assert (z);",
])
def test_non_interface_observable_or_uncertain_body_is_inconclusive(body):
    assert stub("module unit(input a, output z); " + body + " endmodule") is None


def test_pure_value_system_functions_allowed_and_strings_are_not_tasks():
    source = """
module unit #(parameter W = $clog2(16), parameter LABEL = "$finish")
    (input [W-1:0] a, output [W-1:0] z);
    // $display("ignored");
    assign z = $unsigned(a);
endmodule
"""
    assert stub(source) is not None
    assert stub("module unit(input clk, input a, output reg z); "
                "always @(posedge clk) z <= a; endmodule") is not None
    assert stub("module unit(input a, output reg z); always @(*) z=a; endmodule") is not None


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="native Icarus unavailable")
@pytest.mark.parametrize("side_effect,tb_source", [
    ("initial #2 $finish;", 'initial begin #1; $display("GOOD"); #2; $display("BAD"); $finish; end'),
    ('initial $display("GOOD");', 'initial begin #1; $finish; end'),
])
def test_termination_or_console_effect_cannot_qualify_a_weak_testbench(tmp_path, side_effect, tb_source):
    rtl = "module unit(input a, output z); assign z=a; " + side_effect + " endmodule"
    # This is the old generator's exact interface-only output for these inputs.
    stripped_zero = "module unit (input a, output z);\n    assign z = 0;\nendmodule\n"
    tb = "module test_unit; reg a=1; wire z; unit dut(a,z); " + tb_source + " endmodule"
    for label, dut, expected in [
        ("reference", rtl, True),
        ("candidate", rtl, True),
        ("actual_wrong", rtl.replace("assign z=a;", "assign z=0;"), True),
        ("stripped_zero", stripped_zero, False),
    ]:
        work = tmp_path / label
        work.mkdir()
        (work / "dut.sv").write_text(dut)
        (work / "tb.sv").write_text(tb)
        built = subprocess.run(
            ["iverilog", "-g2012", "-s", "test_unit", "-o", "sim", "dut.sv", "tb.sv"],
            cwd=work, capture_output=True, text=True, timeout=15)
        assert built.returncode == 0, built.stderr
        run = subprocess.run(["vvp", "sim"], cwd=work, capture_output=True, text=True, timeout=15)
        assert marker(run.stdout + run.stderr, run.returncode, PASS, FAIL, "iverilog") is expected
    # The source-based eligibility gate abstains before compiling the invalid
    # negative control, including via the actual Icarus control entry point.
    env = _native_functions(tmp_path)
    assert stub(rtl, "unit") is None
    assert env["_tb_is_non_discriminating"](
        rtl, tmp_path / "reference" / "tb.sv", tmp_path / "reference",
        PASS, FAIL, top="unit") is None

@pytest.mark.parametrize("body", [
    "assign {a,z}=2'b11;",
    "assign {z,a}=2'b11;",
    "wire x; assign {z,a,x}=3'b111;",
    "wire x; assign {z,{a,x}}=3'b111;",
    "wire x; assign {z,{a[0],x}}=3'b111;",
    "assign a[0]=1;",
    "assign unknown=1;",
    "initial a=1;",
    "always @* {a,z}=2'b11;",
    "always @* {z,{a,z}}<=3'b111;",
    "integer i; initial for(i=0;i<2;i=i+1) a <= 1;",
    "initial a++;",
    "initial ++a;",
    "initial a <<= 1;",
    "wire a=1;",
    "tri1 a;",
])
def test_unproven_write_target_requires_abstention(body):
    assert stub("module unit(input [0:0] a, output z); " + body + " endmodule") is None


@pytest.mark.parametrize("body", [
    "wire x; assign {z,x}=2'b11;",
    "wire [1:0] x; assign {z,{x[0],x[1]}}=3'b111;",
    "wire x=a; assign z=x;",
    "localparam N=1; assign z=N;",
    "assign z=(a<=1);",
    "assign z=a<=1;",
    "integer i; always @* begin for(i=0;i<2;i++) z=a; end",
    "always @* if(a<=1) z=a;",
])
def test_supported_ordinary_write_targets(body):
    assert stub("module unit(input a, output reg z); " + body + " endmodule") is not None


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="native Icarus unavailable")
@pytest.mark.parametrize("drives_input", [True, False])
def test_native_concat_target_fidelity(tmp_path, drives_input):
    rtl = ("module unit(input a, output z); assign {a,z}=2'b11; endmodule"
           if drives_input else
           "module unit(input a, output z); wire x; assign {x,z}=2'b11; endmodule")
    wrong = rtl.replace("2'b11", "2'b10")
    stripped_zero = "module unit(input a, output z); assign z=0; endmodule"
    condition = "a===1'b1" if drives_input else "z===1'b1"
    tb = ("module test_unit; wire a,z; unit dut(a,z); initial begin #1; "
          f'if ({condition}) $display("GOOD"); else $display("BAD"); '
          "$finish; end endmodule")
    for label, dut, expected in [
        ("reference", rtl, True), ("candidate", rtl, True),
        ("actual_wrong", wrong, drives_input), ("stripped_zero", stripped_zero, False),
    ]:
        work = tmp_path / label
        work.mkdir()
        (work / "dut.sv").write_text(dut)
        (work / "tb.sv").write_text(tb)
        built = subprocess.run(
            ["iverilog", "-g2012", "-s", "test_unit", "-o", "sim", "dut.sv", "tb.sv"],
            cwd=work, capture_output=True, text=True, timeout=15)
        assert built.returncode == 0, built.stderr
        run = subprocess.run(["vvp", "sim"], cwd=work, capture_output=True,
                             text=True, timeout=15)
        assert marker(run.stdout + run.stderr, run.returncode, PASS, FAIL, "iverilog") is expected
    env = _native_functions(tmp_path)
    assert (stub(rtl, "unit") is None) is drives_input
    assert env["_tb_is_non_discriminating"](
        rtl, tmp_path / "reference" / "tb.sv", tmp_path / "reference",
        PASS, FAIL, top="unit") is (None if drives_input else False)


def test_alternate_qualification_freezes_exact_crlf_candidate_and_input_tree(tmp_path):
    env = _native_functions(tmp_path)
    design = tmp_path / "unit"; design.mkdir()
    samples = tmp_path / "samples"; samples.mkdir()
    rtl = b"module unit(input a, output z);\r\nassign z=a;\r\nendmodule\r\n"
    sample = samples / "unit.v"; sample.write_bytes(rtl)
    (design / "reference.v").write_bytes(rtl.replace(b"\r\n", b"\n"))
    tb = design / "test.v"; tb.write_text('module test_unit; reg [7:0] data[0:0]; initial $readmemh("data.hex",data); endmodule')
    auxiliary = design / "data.hex"; auxiliary.write_bytes(b"aa\n")
    calls = []
    def run(data, ident, tb, cwd, positive, negative, tag, snapshot):
        calls.append((data, tag, snapshot))
        assert snapshot[1]["data.hex"] == b"aa\n"
        if len(calls) == 1:
            auxiliary.write_bytes(b"bb\n")
            sample.write_bytes(b"changed after admission")
        return True, tag != "qualify_stub"
    env["_verilator_run_text"] = run
    out = env["_primary_tool_disqualified_escalation"]("unit", samples, tmp_path,
        {"tb_filename": "test.v", "ref_glob": "reference.v"},
        {"pass_regex": PASS.pattern, "fail_regex": FAIL.pattern})
    assert out["verdict"] == "PASS"
    assert calls[2][0] == rtl
    assert calls[0][2] is calls[1][2] is calls[2][2]


def test_isolated_alternate_runner_stages_same_relative_paths_and_exact_bytes(tmp_path, monkeypatch):
    import importlib.util, shlex
    spec = importlib.util.spec_from_file_location("neutral_isolation", SOURCE)
    scorer = importlib.util.module_from_spec(spec); spec.loader.exec_module(scorer)
    design = tmp_path / "inputs"; design.mkdir()
    tb = design / "check.sv"
    tb.write_text('module check; reg [7:0] data[0:0]; initial begin $readmemh("data.hex",data); $display("GOOD"); $finish; end endmodule')
    asset = design / "data.hex"; asset.write_bytes(b"aa\n")
    (design / "unit.v").write_bytes(b"module unit(output z); assign z=1; endmodule")
    snapshot = scorer._snapshot_verilator_inputs(tb, design)
    assert snapshot is not None
    assert "unit.v" not in snapshot[1]
    crlf = b"module unit(output z);\r\nassign z=0;\r\nendmodule\r\n"
    copied, commands = [], []
    monkeypatch.setattr(scorer, "_host_designs_root", lambda _: design)
    monkeypatch.setattr(scorer, "_to_container", lambda p, _: p)
    def fake(argv, **kwargs):
        if argv[:2] == ["docker", "cp"]:
            work = Path(argv[2]); assert not (work / "unit.v").exists()
            copied.append((work, (work / "__vibeic_control_dut.v").read_bytes(), (work / "data.hex").read_bytes()))
            (work / "data.hex").write_bytes(b"mutated only inside one arm")
        if "bash" in argv:
            commands.append(shlex.split(argv[-1])); return subprocess.CompletedProcess(argv, 0, "__VBUILT__\nGOOD", "")
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(scorer, "_run", fake)
    for tag in ("qualify_golden", "qualify_stub", "qualify_candidate"):
        assert scorer._verilator_run_text(crlf, "unit", tb, design, PASS, FAIL, tag, snapshot) == (True, True)
    assert len({x[0] for x in copied}) == 3
    assert all(x[1:] == (crlf, b"aa\n") for x in copied)
    assert len({c[c.index("cd")+1] for c in commands}) == 3
    assert all("./__vibeic_control_dut.v" in c and "./check.sv" in c for c in commands)
    assert asset.read_bytes() == b"aa\n"
    assert all(not x[0].exists() for x in copied)
    # Dynamic/external paths, macros/DPI, and symlinks are not a closed context.
    for stmt in [b'$readmemh("../x", data);', b'$readmemh(filename, data);', b'$readmemh("data.hex" + x, data);', b'$fopen("data.hex", "w");', b'`include "external.v"', b'$display(`__FILE__);', b'import "DPI-C" function int foo();']:
        assert not scorer._closed_verilator_context(stmt, snapshot[1])
    (design / "link").symlink_to(asset)
    assert scorer._snapshot_verilator_inputs(tb, design) is None


def test_reference_rtl_cannot_supply_missing_dut_or_become_data(tmp_path):
    env = _native_functions(tmp_path)
    design = tmp_path / "unit"; design.mkdir()
    samples = tmp_path / "samples"; samples.mkdir()
    ref = design / "unit.v"
    ref.write_text("module unit(input a, output z); assign z=a; endmodule")
    (design / "test.v").write_text("module test_unit; endmodule")
    sample = samples / "unit.v"
    sample.write_text("module unrelated(input a, output z); assign z=a; endmodule")
    env["_verilator_run_text"] = lambda *_: pytest.fail("missing DUT must not reach any native arm")
    layout = {"tb_filename": "test.v", "ref_glob": "unit.v"}
    args = {"pass_regex": PASS.pattern, "fail_regex": FAIL.pattern}
    assert env["_primary_tool_disqualified_escalation"]("unit", samples, tmp_path, layout, args) is None
    snapshot = env["_snapshot_verilator_inputs"](design / "test.v", design, (ref,))
    assert snapshot is not None and "unit.v" not in snapshot[1]
    assert env["_prepare_verilator_snapshot"](snapshot, (b'$readmemh("unit.v", data);',)) is None
