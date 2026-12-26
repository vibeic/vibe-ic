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
