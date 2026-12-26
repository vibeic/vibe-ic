"""Bounded explicit input clock field, without scorer or benchmark fixtures."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import spec_coverage_check as SC

RTL = """module sample_block(input wire tick_clk, output wire out_clk);
assign out_clk=tick_clk;
endmodule
"""
TB = """`timescale 1ns/1ps
module tb;
reg drive=0; wire observe; time stamp;
sample_block dut(.tick_clk(drive),.out_clk(observe));
always #4 drive=~drive;
initial begin
@(posedge drive); stamp=$time;
@(posedge drive);
if ($time-stamp != 8) $fatal(1,"wrong period");
$finish;
end
endmodule
"""
HEADING = "### Test conditions:\n"
FIELD = "  - **Source Clock Frequency:**\n    - Clock (`tick_clk`): 125 MHz"
TABLE = "Results are listed below.\n\n| Request | Result |\n|---|---|\n| alpha | 17 |\n\n"

def rows(source, tb=TB, rtl=RTL):
    return [row for row in SC.run({"user_prompt":source}, rtl, tb, None, True)["items"]
            if row["kind"] == "clock_frequency"]

@pytest.mark.parametrize("heading", [HEADING, "Verification setup:\n", "  ### Measurement conditions:\n"])
def test_explicit_source_clock_fatal_backed_period_covers(heading):
    result = rows("\n" + heading + FIELD + "\n\n")
    assert len(result) == 1 and result[0]["covered"]
    assert result[0]["clock_source_scope"]["source_clock_field"]["port"] == "tick_clk"
    assert "8 ns" in result[0]["coverage_note"]

@pytest.mark.parametrize("source", [
    "During standby:\n" + HEADING + FIELD,
    TABLE + HEADING + FIELD,
    "| Scope | Condition |\n| --- | --- |\n| All following tests | Only standby |\n\n" + HEADING + FIELD,
    HEADING + "##\n" + FIELD,
    HEADING + FIELD + "\n- Applies only when enabled",
    HEADING + FIELD + "\n  - Reset conditions:\n    - Separate condition",
    HEADING + FIELD + "\n### Additional conditions:\nOnly standby",
    HEADING + FIELD + "\n<!-- comment -->",

    "The following measurements apply only in standby mode.\n" + TABLE + HEADING + FIELD,
    "Unrelated free-form narrative.\n" + TABLE + HEADING + FIELD,
    "```markdown\n" + TABLE + HEADING + FIELD,
    "<!--\n" + TABLE + HEADING + FIELD,
    "    " + HEADING + "\n".join("    " + line for line in FIELD.splitlines()),
    HEADING + FIELD.replace("    - Clock", "   - Clock"),
    HEADING + FIELD + "\n<!-- dedented comment -->\n    - Conditional on standby",
    HEADING + FIELD + "\nDedented text\n    - Conditional on startup",
    TABLE.replace("| alpha |", "    | alpha |") + HEADING + FIELD,

    "## Standby only\n" + TABLE + HEADING + FIELD,
    "During standby:\n" + TABLE + HEADING + FIELD,
    TABLE.replace("|---|---|", "|---|") + HEADING + FIELD,
    HEADING + FIELD.replace("Source Clock Frequency", "Alternative Source Clock Frequency"),
    HEADING + FIELD.replace("    - Clock", "  - Clock"),
    HEADING + FIELD.replace("tick_clk", "other_clk"),
    HEADING + FIELD.replace("tick_clk", "Tick_clk"),
    HEADING + FIELD.replace("tick_clk", "out_clk"),
    HEADING + FIELD + " if enabled",
    HEADING + FIELD + "\n    - Clock (out_clk): 125 MHz",
    HEADING + FIELD + "\n\n    - Clock (out_clk): 125 MHz",
])
def test_ambiguous_or_wrong_source_not_covered(source):
    assert not any(row["covered"] for row in rows(source))

@pytest.mark.parametrize("tb", [
    TB.replace("!= 8", "!= 9"),
    TB.replace("always #4", "always #5"),
    TB.replace("@(posedge drive); stamp=$time;", "@(posedge observe); stamp=$time;")
      .replace("@(posedge drive);\nif", "@(posedge observe);\nif"),
    TB.replace("sample_block dut(", "sample_block other(.tick_clk(drive),.out_clk());\nsample_block dut("),
    TB.replace("if ($time-stamp != 8) $fatal(1,\"wrong period\");", ""),
])
def test_exact_source_still_needs_unique_measured_bound_input(tb):
    assert not any(row["covered"] for row in rows(HEADING + FIELD, tb))

def test_literal_generic_clock_name_does_not_double_count_role_alias():
    source = HEADING + FIELD.replace("tick_clk", "clk")
    result = rows(source, TB.replace("tick_clk", "clk"),
                  RTL.replace("tick_clk", "clk"))
    assert len(result) == 1 and result[0]["covered"]

@pytest.mark.parametrize("other", ["Tick_clk", "TICK_CLK"])
def test_case_mismatched_source_occurrence_remains_uncovered(other):
    source = HEADING + FIELD
    result = SC.run({"user_prompt": source, "l_docs": source.replace("tick_clk", other)},
                    RTL, TB, None, True)
    clocks = [row for row in result["items"] if row["kind"] == "clock_frequency"]
    assert len(clocks) == 2
    assert sum(row["covered"] for row in clocks) == 1

def test_exact_same_named_occurrences_merge_without_losing_provenance():
    source = HEADING + FIELD
    result = SC.run({"user_prompt": source, "l_docs": source}, RTL, TB, None, True)
    clocks = [row for row in result["items"] if row["kind"] == "clock_frequency"]
    assert len(clocks) == 1 and clocks[0]["covered"]
    assert len(clocks[0]["clock_evidence_occurrences"]) == 2


@pytest.mark.parametrize("tb", [
    TB.replace(".tick_clk(", ".Tick_clk("),
    TB.replace(".tick_clk(drive)", ".tick_clk(Drive)"),
    TB.replace(".tick_clk(drive)", ".tick_clk(drive),.Tick_clk(drive)"),
])
def test_explicit_clock_connection_case_mismatch_not_covered(tb):
    assert not any(row["covered"] for row in rows(HEADING + FIELD, tb))


@pytest.mark.parametrize("tb", [
    TB.replace("drive", "Drive"),
    TB.replace(".tick_clk(drive),.out_clk(observe)", "drive,observe"),
    TB.replace("drive", "tick_clk").replace(".tick_clk(tick_clk)", ".tick_clk"),
])
def test_explicit_clock_correct_case_and_connection_forms_remain_covered(tb):
    result = rows(HEADING + FIELD, tb)
    assert len(result) == 1 and result[0]["covered"]
