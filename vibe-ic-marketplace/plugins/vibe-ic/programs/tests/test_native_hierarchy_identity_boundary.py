"""Native hierarchy identifies a top, never substitutes for downstream lint."""
import json
import subprocess
import shutil
import shlex
from pathlib import Path

import pytest

from flow_config import resolve_rtl_inputs

LATCH = """module helper(input logic a, input logic en, output logic y);
always_comb if(en) y=a;
endmodule
module root(input logic a, input logic en, output logic y);
helper u(.a(a),.en(en),.y(y));
endmodule
"""

GOOD = LATCH.replace("always_comb if(en) y=a;", "always_comb y=en&a;")


def _fixture(project, text):
    rtl=project/"phase2/stage1/rtl/source.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text(text)
    l9=project/"phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text("{}\n")
    return rtl,l9


def test_identity_projection_does_not_hide_actual_latch_failure(tmp_path):
    rtl,l9=_fixture(tmp_path,LATCH)
    before=rtl.read_bytes()
    assert resolve_rtl_inputs(tmp_path).top=="root"
    assert rtl.read_bytes()==before
    assert json.loads(l9.read_text())["top_module_authored_identity"]["scope"]=="hierarchy_identity_only"
    actual=subprocess.run(["yosys","-Q","-T","-q","-p",
         f"read_verilog -sv {rtl}; hierarchy -check -top root; proc"],
         capture_output=True,text=True,check=False)
    assert actual.returncode != 0 and "Latch inferred" in actual.stderr
    from flow_engine_frontend import native_lint
    native_lint(tmp_path)
    report=json.loads((tmp_path/"reports/phase2/lint/native_lint.json").read_text())
    assert report["top"]=="root"
    assert report["metrics"]["design__inferred_latch__count"]>0
    assert rtl.read_bytes()==before


def test_good_hierarchy_native_proc_and_lint_remain_pass(tmp_path):
    rtl,_=_fixture(tmp_path,GOOD)
    assert resolve_rtl_inputs(tmp_path).top=="root"
    actual=subprocess.run(["yosys","-Q","-T","-q","-p",
         f"read_verilog -sv {rtl}; hierarchy -check -top root; proc"],
         capture_output=True,text=True,check=False)
    assert actual.returncode==0,actual.stderr
    from flow_engine_frontend import native_lint
    assert native_lint(tmp_path).status=="PASS"


@pytest.mark.parametrize("text,expected",[
    ("module root; missing u(); endmodule\n","could not resolve"),
    ("module a; endmodule\nmodule b; endmodule\n","ambiguous candidate top modules"),
    ("module broken(input logic x output logic y); endmodule\n","could not resolve")])
def test_missing_multiple_and_invalid_frontend_do_not_acquire_identity(tmp_path,text,expected):
    _,l9=_fixture(tmp_path,text)
    before=l9.read_bytes()
    with pytest.raises(FileNotFoundError,match=expected):
        resolve_rtl_inputs(tmp_path)
    assert l9.read_bytes()==before


def test_explicit_missing_top_not_replaced_by_projection(tmp_path):
    _,l9=_fixture(tmp_path,GOOD)
    l9.write_text(json.dumps({"top_module":"absent","top_module_extraction_strategy":"doc_module_decl_or_heading"}))
    before=l9.read_bytes()
    with pytest.raises(FileNotFoundError,match="Declared top module absent"):
        resolve_rtl_inputs(tmp_path)
    assert l9.read_bytes()==before


def test_stale_derived_top_even_if_old_module_still_present(tmp_path):
    rtl,l9=_fixture(tmp_path,GOOD)
    assert resolve_rtl_inputs(tmp_path).top=="root"
    old=json.loads(l9.read_text())
    rtl.write_text(GOOD+"\nmodule wrapper(input a,en,output y); root u(a,en,y); endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top=="wrapper"
    new=json.loads(l9.read_text())
    assert new["top_module_authored_identity"]["rtl_source_sha256"]!=old["top_module_authored_identity"]["rtl_source_sha256"]
    rtl.write_text(rtl.read_text()+"\nmodule independent; endmodule\n")
    before=l9.read_bytes()
    with pytest.raises(FileNotFoundError,match="ambiguous candidate top modules"):
        resolve_rtl_inputs(tmp_path)
    assert l9.read_bytes()==before


def test_derived_l9_field_is_not_native_cache_authority(tmp_path):
    _,l9=_fixture(tmp_path,GOOD)
    assert resolve_rtl_inputs(tmp_path).top=="root"
    doc=json.loads(l9.read_text())
    doc["top_module"]="helper"
    l9.write_text(json.dumps(doc))
    assert resolve_rtl_inputs(tmp_path).top=="root"


def test_changed_include_recomputes_native_hierarchy(tmp_path):
    code="""`include "choice.vh"
module a;
`ifdef A_TOP
b u();
`endif
endmodule
module b;
`ifndef A_TOP
a u();
`endif
endmodule
"""
    rtl,l9=_fixture(tmp_path,code)
    include=rtl.with_name("choice.vh")
    include.write_text("`define A_TOP\n")
    assert resolve_rtl_inputs(tmp_path).top=="a"
    include.write_text("// choose other direction\n")
    assert resolve_rtl_inputs(tmp_path).top=="b"
    assert rtl.read_text()==code


def test_parameterized_child_and_explicit_marked_top(tmp_path):
    rtl,_=_fixture(tmp_path,"""module helper #(parameter W=1)(input [W-1:0] a,output [W-1:0] y); assign y=a; endmodule
module root(input [3:0] a,output [3:0] y); helper #(.W(4)) u(a,y); endmodule
""")
    assert resolve_rtl_inputs(tmp_path).top=="root"
    rtl.write_text("(* top=1 *) module selected(input a,output y); assign y=a; endmodule\nmodule other; endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top=="selected"

def test_stable_launcher_changed_delegate_requires_fresh_native_query(tmp_path,monkeypatch):
    _,l9=_fixture(tmp_path,GOOD)
    real=shutil.which("yosys")
    assert real
    bin_dir=tmp_path/"bin";bin_dir.mkdir()
    wrapper=bin_dir/"yosys";delegate=bin_dir/"delegate"
    wrapper.write_text("#!/bin/sh\nexec "+shlex.quote(str(delegate))+" \"$@\"\n")
    delegate.write_text("#!/bin/sh\nexec "+shlex.quote(real)+" \"$@\"\n")
    wrapper.chmod(0o755);delegate.chmod(0o755)
    monkeypatch.setenv("PATH",str(bin_dir)+":"+__import__("os").environ["PATH"])
    assert resolve_rtl_inputs(tmp_path).top=="root"
    recorded=l9.read_bytes();wrapper_before=wrapper.read_bytes()
    delegate.write_text("#!/bin/sh\necho changed-native-delegate >&2\nexit 1\n")
    assert wrapper.read_bytes()==wrapper_before
    with pytest.raises(FileNotFoundError,match="changed-native-delegate"):
        resolve_rtl_inputs(tmp_path)
    assert l9.read_bytes()==recorded


def test_source_changed_during_native_query_cannot_publish_stale_top(tmp_path,monkeypatch):
    rtl,l9=_fixture(tmp_path,GOOD)
    before=l9.read_bytes()
    import flow_config
    original=flow_config._authored_rtl_top

    def mutate_after_measurement(paths,container=None):
        measured=original(paths,container)
        rtl.write_text(GOOD+"\nmodule wrapper(input a,en,output y); root u(a,en,y); endmodule\n")
        return measured

    monkeypatch.setattr(flow_config,"_authored_rtl_top",mutate_after_measurement)
    with pytest.raises(FileNotFoundError,match="RTL inputs changed"):
        resolve_rtl_inputs(tmp_path)
    assert l9.read_bytes()==before
