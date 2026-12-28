"""Equal case items with opposing branches, against priority and wildcard matching."""
import shutil
import subprocess

import pytest

from rtl_hygiene_lint import rule_case_coverage


def unit(body, head="case (s)", extra=""):
    return ("module pick(input [1:0] s, input a, output reg [3:0] y);\n" + extra +
            f"  always @(*) begin\n    y = 4'd0;\n    {head}\n{body}\n    endcase\n  end\nendmodule\n")


def hits(src):
    return [f for f in rule_case_coverage(src, "pick.sv") if f.rule == "case-duplicate-conflict"]


FULL = "      2'b00: y = 4'd1;\n      2'b01: y = 4'd2;\n      2'b10: y = 4'd3;\n      2'b11: y = 4'd4;\n"
CONFLICTS = {
    "full_coverage": unit(FULL + "      2'b01: y = 4'd9;"),
    "with_default": unit("      2'd1: y = 4'd2;\n      2'b01: y = 4'd9;\n      default: y = 4'd0;"),
    "item_list": unit("      2'd0, 2'd1: y = 4'd2;\n      2'd2, 2'h1: begin y = 4'd9; end\n      default: ;"),
    "same_wildcard": unit("      2'b1?: y = 4'd2;\n      2'b1z: y = 4'd9;\n      default: ;", "casez (s)"),
    "localparam": unit("      GO: y = 4'd2;\n      RUN: y = 4'd9;\n      default: ;",
                       extra="  localparam [1:0] GO = 2'd1, RUN = 2'b01;\n"),
    "same_name": unit("      GO: y = 4'd2;\n      GO: if (a) y = 4'd9;\n      default: ;",
                      extra="  parameter GO = 1;\n"),
    "signed_positive": unit("      2'sd1: y = 4'd2;\n      2'd1: y = 4'd9;\n      default: ;"),
    "same_string": unit("      \"A\": y = 4'd2;\n      \"A\": y = 4'd9;\n      default: ;"),
    "nested": unit("      2'd0: case (a) 1'b0: y = 1; 1'b0: y = 2; default: ; endcase\n      default: ;"),
}
ALLOWED = {
    "distinct": unit(FULL),
    "strings": unit("      \"A\": y = 4'd2;\n      \"B\": y = 4'd9;\n      default: ;"),
    "truncated_localparam": unit("      A: y = 4'd2;\n      4: y = 4'd9;\n      default: ;",
                                 extra="  localparam [1:0] A = 4;\n"),
    "number_inside_string": unit("      1: y = \"8'bAD\";\n      2: y = \"ok\";\n      default: ;"),
    "typed_header_localparam": unit("      A: y = 4'd2;\n      4: y = 4'd9;\n      default: ;").replace(
        "pick(", "pick #(localparam X = 1, localparam logic [1:0] A = 4)("),
    "typed_after_comma": unit("      A: y = 4'd2;\n      4: y = 4'd9;\n      default: ;").replace(
        "pick(", "pick #(localparam X = 1, logic [1:0] A = 4)("),
    "typed_localparam": unit("      A: y = 4'd2;\n      256: y = 4'd9;\n      default: ;",
                             extra="  localparam byte A = 256;\n"),
    "huge_constant": unit("      2'd1: y = 4'd2;\n      2'd2: y = 4'd9;\n      default: ;",
                          extra="  localparam X = " + "1" * 4400 + ";\n"),
    "signed_negative": unit("      2'sd3: y = 4'd2;\n      3'd3: y = 4'd9;\n      default: ;"),
    "same_branch": unit("      2'd1: y = 4'd2;\n      2'b01: begin y = 4'b0010; end // again\n      default: ;"),
    "overlapping_wildcards": unit("      2'b1?: y = 4'd2;\n      2'b11: y = 4'd9;\n      2'b?1: y = 4'd3;\n"
                                  "      default: ;", "casez (s)"),
    "priority_case": unit("      2'd1: y = 4'd2;\n      2'd1: y = 4'd9;\n      default: ;", "priority case (s)"),
    "one_hot_select": unit("      s[0]: y = 4'd2;\n      s[1]: y = 4'd9;\n      default: ;", "case (1'b1)"),
    "x_is_not_z": unit("      2'b1x: y = 4'd2;\n      2'b1z: y = 4'd9;\n      default: ;"),
    "nested_reuse": unit("      2'd0: case (a) 1'b0: y = 1; default: y = 3; endcase\n      2'd1: y = 4'd9;\n      default: ;"),
    "two_cases": unit("      2'd1: y = 4'd2;\n      default: ;\n    endcase\n    case (s)\n      2'd1: y = 4'd9;\n      default: ;"),
    "conditional_build": unit("`ifdef FAST\n      2'd1: y = 4'd2;\n`else\n      2'd1: y = 4'd9;\n`endif\n      default: ;"),
    "overridable": unit("      P: y = 4'd2;\n      Q: y = 4'd9;\n      default: ;",
                        extra="  parameter P = 2'd1, Q = 2'd1;\n"),
    "comment": unit("      2'd1: y = 4'd2;\n      // 2'd1: y = 4'd9;\n      default: ;"),
    "part_select": unit("      2'd1: y[3:2] = 2'd1;\n      2'd2: y[3:2] = a ? 2'd1 : 2'd2;\n      default: ;"),
}


@pytest.mark.parametrize("name", CONFLICTS)
def test_opposing_branches_of_one_item_are_reported(name):
    finding, = hits(CONFLICTS[name])
    assert finding.severity == "WARN" and "never selects" in finding.message


@pytest.mark.parametrize("name", ALLOWED)
def test_ordinary_and_intended_matching_is_silent(name):
    assert hits(ALLOWED[name]) == []


@pytest.mark.skipif(not shutil.which("verilator"), reason="native Verilator is unavailable")
@pytest.mark.parametrize("name", ["full_coverage", "with_default", "item_list", "same_wildcard", "localparam", "distinct"])
def test_native_verilator_agrees(tmp_path, name):
    source = {**CONFLICTS, **ALLOWED}[name]
    (tmp_path / "pick.sv").write_text(source)
    run = subprocess.run(["verilator", "--lint-only", "-Wall", "-Wno-fatal", "pick.sv"], cwd=tmp_path,
                         capture_output=True, text=True)
    assert ("CASEOVERLAP" in run.stderr) is (name in CONFLICTS), run.stderr


@pytest.mark.skipif(not shutil.which("iverilog"), reason="native Icarus Verilog is unavailable")
def test_native_simulation_never_reaches_the_later_branch(tmp_path):
    (tmp_path / "t.sv").write_text(CONFLICTS["full_coverage"] + (
        "module t; reg [1:0] s; wire [3:0] y; pick u(.s(s), .a(1'b0), .y(y)); integer i;\n"
        "initial begin for (i=0;i<4;i=i+1) begin s=i; #1 $display(\"%0d\", y); end $finish; end endmodule\n"))
    subprocess.run(["iverilog", "-g2012", "-o", "t", "t.sv"], cwd=tmp_path, check=True)
    out = subprocess.run(["vvp", "t"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    assert out.split()[:4] == ["1", "2", "3", "4"]
