"""The coverage check count reads one Verilator AST; ask Verilator for that one only."""
import shutil
import subprocess

import pytest

from flow_native_adapters import CHECK_TREE_FLAGS


def test_check_tree_flags_write_only_the_coverage_tree(tmp_path):
    if not shutil.which("verilator"):
        pytest.skip("Native Verilator is required")
    tb = tmp_path / "tb.sv"
    tb.write_text("module tb; reg clk = 0; reg [3:0] q = 0; always #5 clk = ~clk;\n"
                  "always @(posedge clk) q <= q + 1; initial begin #50 $finish; end endmodule\n")
    build = tmp_path / "build"
    run = subprocess.run(["verilator", *CHECK_TREE_FLAGS, "--cc", "--timing", "--coverage",
                          "--coverage-line", "--coverage-toggle", "-Wno-fatal", "--top-module", "tb",
                          "-Mdir", str(build), str(tb)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    trees = sorted(path.name for path in build.glob("*.json"))
    # Exactly what _native_check_counts.measure() globs, and nothing per pass.
    assert len([n for n in trees if n.endswith("_coverage.tree.json")]) == 1, trees
    assert len([n for n in trees if n.endswith(".tree.meta.json")]) == 1, trees
    assert len(trees) == 2, trees
