"""Non-address table values are not addressed registers."""
import hashlib
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import spec_regmap_extract as source
import spec_coverage_check as coverage
from benchmark_dispatch import _program_review_coverage_result

STATUS = """A combinational status display maps its input to a status code.

| Condition | Expected status | Previously observed status |
| --- | --- | --- |
| enabled | Ready (0x09) | Incorrect (0x02) |
| disabled | Idle (0x00) | Idle (0x00) |
"""
PIPELESS = """Condition | Status
--- | ---
enabled | Ready (0x09)
disabled | Idle (0x00)
"""
REGMAP = """| Register | Offset | Access |
| --- | --- | --- |
| CTRL | 0x18 | RW |
| STATUS | 0x1C | RO |
"""
RTL = """module status_display(input enabled, output [3:0] code);
assign code=enabled ? 4'h9:4'h0;
endmodule
"""
TB = """module tb;
reg enabled; wire [3:0] code;
status_display dut(.enabled(enabled),.code(code));
initial begin
enabled=0; #1; if(code!==4'h0)$fatal(1);
enabled=1; #1; if(code!==4'h9)$fatal(1);
$display("NATIVE_PASS");$finish;
end
endmodule
"""

@pytest.mark.parametrize("text",[STATUS,PIPELESS])
def test_non_address_table_not_reinterpreted_as_inline_register_list(text):
    assert source.extract(text)==[]


def test_inline_registers_outside_non_address_table_remain_visible():
    text=STATUS+"\nRegisters:\nCTRL (0x18): Control\nSTATUS (0x1C): Status\n"
    assert [(x["name"],x["offset"]) for x in source.extract(text)]==[("CTRL","0x18"),("STATUS","0x1C")]


def test_genuine_addressed_register_table_unchanged():
    assert [(x["name"],x["offset"]) for x in source.extract(REGMAP+"\n"+STATUS)]==[("CTRL","0x18"),("STATUS","0x1C")]


def test_true_address_label_in_non_register_table_is_not_inline_authority():
    text="Observation\n\n| Context | Details |\n|---|---|\n| Example | Address: 0x18 |\n"
    assert source.extract(text)==[]


def test_native_status_proof_no_phantom_register_obligations(tmp_path):
    rtl=tmp_path/'dut.sv'; tb=tmp_path/'tb.sv'; sim=tmp_path/'proof.vvp'
    rtl.write_text(RTL);tb.write_text(TB)
    command=["iverilog","-g2012","-s","tb","-o",str(sim),str(rtl),str(tb)]
    proc=subprocess.run(command,capture_output=True,text=True,timeout=20)
    assert proc.returncode==0,proc.stderr
    result=subprocess.run(["vvp",str(sim)],capture_output=True,text=True,timeout=20)
    assert result.returncode==0 and "NATIVE_PASS" in result.stdout
    candidate={"rtl_paths":[str(rtl)]}
    challenges=[{"path":str(tb),"sha256":hashlib.sha256(tb.read_bytes()).hexdigest()}]
    report=_program_review_coverage_result(STATUS,candidate,challenges)
    rtl.write_text(RTL.replace("4'h9","4'h8"))
    assert subprocess.run(command,capture_output=True,timeout=20).returncode==0
    assert subprocess.run(["vvp",str(sim)],capture_output=True,timeout=20).returncode!=0
    assert report["status"]=="PASS" and not report["blocking_gap_items"]


@pytest.mark.parametrize("text",[
    "Register | Description\n--- | ---\nCTRL (0x18) | Enables writeback\nSTATUS (0x1C) | Read only\n",
    "| Register |\n| --- |\n| CTRL (0x18): Control |\n| STATUS (0x1C): Read only |\n",
    "| Mnemonic | Offset | Description |\n| --- | --- | --- |\n| CTRL (0x18) | 0x18 | Control |\n| STATUS | 0x1C | Read only |\n",
    "| Register / Offset | Description |\n|---|---|\n| CTRL (0x18) | Control |\n| STATUS (0x1C) | Read only |\n",
])
def test_source_owned_combined_register_name_and_address(text):
    assert [(x["name"],x["offset"]) for x in source.extract(text)]==[("CTRL","0x18"),("STATUS","0x1C")]


def test_register_description_values_do_not_own_offsets():
    text="| Register | Description |\n|---|---|\n| CTRL (0x18) | Enabled (0x03) |\n"
    assert [(x["name"],x["offset"]) for x in source.extract(text)]==[("CTRL","0x18")]


def test_conflicting_combined_and_separate_address_not_silently_selected():
    text="| Mnemonic | Offset | Description |\n|---|---|---|\n| CTRL (0x18) | 0x20 | Control |\n"
    rows=source.extract(text)
    assert len(rows)==1 and rows[0]["coverage_tokens"]==[]
    assert "conflicting register address" in rows[0]["requirement"]
    assert "0x18" in rows[0]["requirement"] and "0x20" in rows[0]["requirement"]
    report=coverage.run({"user_prompt":text},RTL,TB,None,True)
    assert report["blocking_gaps"]==1


def test_mnemonic_without_address_is_not_a_register_column():
    assert source.extract("| Mnemonic | Meaning |\n|---|---|\n| READY (0x18) | State |\n")==[]


@pytest.mark.parametrize("text",[
    "| Register | Offset | Description |\n|---|---|---|\n| CTRL (0x18) [RW] | 0x18 | Control |\n",
    "| Register | Description |\n|---|---|\n| CTRL (0x18) [RW] | Control |\n",
    "### Register map\n\n| Name | Description |\n|---|---|\n| CTRL (0x18) [RW] | Control |\n",
    "| Name | Register | Description |\n|---|---|---|\n| Label (0x02) | CTRL (0x18) [RW] | Control |\n",
])
def test_register_owner_precedence_access_and_explicit_section(text):
    rows=source.extract(text)
    assert [(r["name"],r["offset"],r["access"]) for r in rows]==[("CTRL","0x18","RW")]


@pytest.mark.parametrize("heading",["### Status examples","### Register map\n\n#### Diagnostic statuses"])
def test_generic_table_outside_exact_register_map_section_is_not_owned(heading):
    text=heading+"\n\n| Name | Description |\n|---|---|\n| Ready (0x09) | State |\n"
    assert source.extract(text)==[]


@pytest.mark.parametrize("suffix,width,access",[
    ("(read-only)","32","RO"),
    ("[31:0]","32","RO"),
    ("(implementation detail)","32","RO"),
    ("(reset value 0x00)","32","RO"),
])
def test_agreeing_independent_offset_cannot_be_vetoed_by_descriptive_suffix(suffix,width,access):
    text=f"| Register | Offset | Width | Access |\n|---|---|---|---|\n| STATUS (0x1C) {suffix} | 0x1C | {width} | {access} |\n"
    rows=source.extract(text)
    assert [(r["name"],r["offset"],r["width"],r["access"]) for r in rows]==[("STATUS","0x1C",width,access)]


def test_combined_owned_cell_access_metadata_not_address_policy():
    rows=source.extract("| Register |\n|---|\n| STATUS (0x1C) (read-only) |\n")
    assert [(r["name"],r["offset"],r["access"]) for r in rows]==[("STATUS","0x1C","RO")]


@pytest.mark.parametrize("row",[
    "| STATUS (0x1C) (read-only) | 0x20 | RO |",
    "| STATUS (0x1C) [31:0] | 0x20 | RO |",
    "| STATUS (0x1C) | 0x1C / 0x20 | RO |",
    "| STATUS (0x1C) (Address: 0x20) | 0x1C | RO |",
])
def test_conflict_visible_before_suffix_handling(row):
    text="| Register | Offset | Access |\n|---|---|---|\n"+row+"\n"
    rows=source.extract(text)
    assert len(rows)==1 and rows[0]["coverage_tokens"]==[]
    assert "conflicting register address" in rows[0]["requirement"]
    assert coverage.run({"user_prompt":text},RTL,TB,None,True)["blocking_gaps"]==1


def test_ambiguous_combined_only_second_hex_remains_unresolved():
    text="| Register |\n|---|\n| STATUS (0x1C) (0x20) |\n"
    rows=source.extract(text)
    assert len(rows)==1 and rows[0]["coverage_tokens"]==[]
