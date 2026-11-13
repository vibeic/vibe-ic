"""Preserve output variables and comment text through the current lint CLI."""
from pathlib import Path
import sys
import subprocess
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rtl_hygiene_lint as L


def test_output_reg_and_comment_not_flagged(tmp_path):
    src = ("module m (input clk, output reg q);\n"
           "  // input reg is illegal — but this is a comment\n"
           "  always @(posedge clk) q <= ~q;\n"
           "endmodule\n")
    path = tmp_path / "m.v"
    path.write_text(src)
    findings = [f for f in L.lint_file(path) if f.rule == "input-port-reg"]
    assert findings == []

def test_autofix_skips_line_comment(tmp_path):
    p = tmp_path / "m.v"
    p.write_text("module m (input clk); // input reg mention\nendmodule\n")
    result = subprocess.run([sys.executable, L.__file__, "--fix", str(p)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "// input reg mention" in p.read_text()


def test_current_lint_fix_is_idempotent_for_explicit_port_variables(tmp_path):
    path = tmp_path / "ports.sv"
    path.write_text("module m(input reg a, output wire y); assign y=a; endmodule\n")
    for attempt in range(2):
        result = subprocess.run([sys.executable, L.__file__, "--fix", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        if attempt == 0:
            once = path.read_bytes()
        else:
            assert path.read_bytes() == once
