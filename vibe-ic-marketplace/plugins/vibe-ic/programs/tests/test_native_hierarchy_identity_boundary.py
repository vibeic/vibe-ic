"""The authored top is read from the hierarchy alone; an RTL defect does not hide its name."""
import json
import shutil

import pytest

from flow_config import resolve_rtl_inputs

pytestmark = pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed")

ROOT = """module root(input logic clk, input logic a, input logic en, output logic y);
helper u(.clk(clk), .a(a), .en(en), .y(y));
endmodule
"""
PORTS = "helper(input logic clk, input logic a, input logic en, output logic y);\n"
LATCH = "module " + PORTS + "always_comb if (en) y = a;\nendmodule\n" + ROOT
CORRECT = "module " + PORTS + "always_comb y = en & a;\nendmodule\n" + ROOT
WHITEBOX = "(* whitebox *) module " + PORTS + "always_ff @(posedge clk) if (en) y <= a;\nendmodule\n" + ROOT


def _project(root, text):
    rtl = root / "phase2/stage1/rtl/source.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text(text)
    l9 = root / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text("{}")
    return rtl, l9


@pytest.mark.parametrize("text", [LATCH, CORRECT, WHITEBOX], ids=["latch", "correct", "whitebox"])
def test_the_root_is_named_and_recorded_and_the_rtl_is_unchanged(tmp_path, text):
    rtl, l9 = _project(tmp_path, text)
    assert resolve_rtl_inputs(tmp_path).top == "root"
    recorded = json.loads(l9.read_text())
    assert recorded["top_module"] == "root"
    assert recorded["top_module_status"] == "resolved_from_rtl_authoring"
    assert rtl.read_text() == text


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator is not installed")
def test_native_lint_still_reports_the_latch(tmp_path):
    from flow_engine_frontend import native_lint
    rtl, _ = _project(tmp_path, LATCH)
    native_lint(tmp_path)
    report = json.loads((tmp_path / "reports/phase2/lint/native_lint.json").read_text())
    assert report["top"] == "root"
    assert report["metrics"]["design__inferred_latch__count"] > 0
    assert rtl.read_text() == LATCH


@pytest.mark.parametrize("text,message", [
    ("module root; missing u(); endmodule\n", "could not resolve"),
    ("module root(input logic a output logic y); endmodule\n", "could not resolve"),
    ("module a; endmodule\nmodule b; endmodule\n", "ambiguous candidate top modules"),
    ("module a; endmodule\nmodule b; logic x; initial x = 1'b0; endmodule\n",
     "ambiguous candidate top modules"),
], ids=["missing-child", "syntax-error", "two-roots", "root-with-only-an-initial-process"])
def test_an_unresolved_or_ambiguous_hierarchy_still_names_no_top(tmp_path, text, message):
    _, l9 = _project(tmp_path, text)
    with pytest.raises(FileNotFoundError, match=message):
        resolve_rtl_inputs(tmp_path)
    assert l9.read_text() == "{}"
