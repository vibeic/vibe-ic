"""Preservation across bounded preceding edits, not global quote presence."""
import shutil
import subprocess

import pytest

from rtl_repair_contract import SCHEMA_PRESERVATION, sha256_text, validate_preservation_declaration

ORIGINAL = """module sample(input wire a, b, c, output wire x,y,z);
assign x = a;
assign y = b ^ c;
assign z = a & b;
endmodule
"""
EDIT = "assign x = a;"
QUOTE = "assign z = a & b;"
FIXED = ORIGINAL.replace(EDIT, "assign x = (a | b) & c;")


def report(candidate, *, regions=None, source_hash=None):
    if regions is None:
        n = ORIGINAL.index(EDIT)
        regions = [{"start": n, "end": n+len(EDIT)}]
    declaration = {"schema": SCHEMA_PRESERVATION, "sources": [{
        "path": "sample.v", "source_sha256": source_hash or sha256_text(ORIGINAL),
        "candidate_sha256": sha256_text(candidate), "authorized_edit_regions": regions,
        "preserved_executable_fragments": [{"quote": QUOTE}]}]}
    return validate_preservation_declaration({"sample.v": ORIGINAL},
                                             {"sample.v": candidate}, declaration)


def test_preceding_authorized_expression_growth_preserves_position():
    assert report(FIXED)["verdict"] == "PASS"


def test_preceding_authorized_shrink_preserves_position():
    candidate = ORIGINAL.replace(EDIT, "assign x=a;") # formatting
    assert report(candidate)["verdict"] == "PASS"
    expanded = ORIGINAL.replace(EDIT, "assign x = a | b;")
    assert report(expanded)["verdict"] == "PASS"


@pytest.mark.parametrize("candidate", [
    FIXED.replace(QUOTE, "").replace("endmodule", "endmodule\n" + QUOTE),
    FIXED.replace("endmodule", QUOTE + "\nendmodule"),
    FIXED.replace("assign y = b ^ c;", "assign y = b & c | a;"),
    FIXED.replace(QUOTE, "assign z = a | b;"),
])
def test_shifted_quote_needs_unique_unchanged_anchor(candidate):
    assert report(candidate)["verdict"] != "PASS"


def test_shift_without_authorized_region_is_rejected():
    assert report(FIXED, regions=[])["verdict"] != "PASS"


def test_stale_source_hash_is_rejected():
    assert report(FIXED, source_hash="0"*64)["verdict"] != "PASS"


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"), reason="native tools")
def test_real_native_correct_and_mutant(tmp_path):
    tb = tmp_path / "tb.v"
    tb.write_text("""module tb;
reg a,b,c; wire x,y,z; sample dut(a,b,c,x,y,z);
integer i; initial begin
for(i=0;i<8;i=i+1)begin
 {a,b,c}=i; #1;
 if(x!==((a|b)&c) || y!==(b^c) || z!==(a&b)) $fatal(1,"mismatch");
end
$finish; end endmodule
""")
    for rtl, good in [(FIXED, True), (FIXED.replace(QUOTE, "assign z=a|b;"), False)]:
        src = tmp_path / "sample.v"; src.write_text(rtl)
        exe = tmp_path / "sim"
        subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(exe), str(src), str(tb)], check=True)
        result = subprocess.run(["vvp", str(exe)], capture_output=True)
        assert (result.returncode == 0) == good
        assert (report(rtl)["verdict"] == "PASS") == good
