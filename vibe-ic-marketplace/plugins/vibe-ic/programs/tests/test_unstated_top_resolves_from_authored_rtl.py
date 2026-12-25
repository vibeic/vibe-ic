"""Product labels cannot select the authored RTL module."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import phase1_doc_one_shot_runner as phase1
from flow_config import resolve_rtl_inputs


def emit(project, product="PulseBox", declaration=""):
    text = f"# {product}\nA four-channel pulse generator.\n{declaration}\n"
    path = project / "input/docs/design_description.md"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    docs = {str(path): text}
    phase1.gen_l1_datasheet(project, docs)
    l1 = project / "phase1/generated_docs/L1_DATASHEET.json"
    assert json.loads(l1.read_text())["ic_name"] == product
    result = phase1.gen_l9_integration_spec(project, docs, {})
    return Path(result.path)


@pytest.mark.parametrize("product", ["PulseBox", "PacketHub", "SerialDevice"])
def test_product_name_does_not_declare_a_module(tmp_path, product):
    l9 = json.loads(emit(tmp_path, product).read_text())
    assert l9["top_module"] is None
    assert l9["top_module_extraction_strategy"] == phase1.TOP_MODULE_UNDECLARED_STRATEGY
    assert l9["top_module_status"] == phase1.TOP_MODULE_STATUS_UNDECLARED
    assert l9["no_top_module_in_input"] is True


@pytest.mark.parametrize("declaration", [
    "The top module is `documented_shell`.",
    "Top module: `documented_shell`",
])
def test_real_module_declaration_wins_over_product_label(tmp_path, declaration):
    l9 = json.loads(emit(tmp_path, declaration=declaration).read_text())
    assert l9["top_module"] == "documented_shell"
    assert l9["top_module_status"] == phase1.TOP_MODULE_STATUS_DECLARED
    assert l9["no_top_module_in_input"] is False


@pytest.fixture(params=["unstated", "legacy_product", "stale_authored"])
def authored(tmp_path, request):
    path = emit(tmp_path)
    if request.param == "legacy_product":
        l9 = json.loads(path.read_text())
        l9.update(top_module="PulseBox",
                  top_module_extraction_strategy="l1_ic_name_fallback",
                  top_module_status="derived_from_chip_name")
        path.write_text(json.dumps(l9))
    if request.param == "stale_authored":
        l9 = json.loads(path.read_text())
        l9.update(top_module="previous_shell",
                  top_module_extraction_strategy="rtl_authoring_yosys_hierarchy",
                  top_module_status="resolved_from_rtl_authoring")
        path.write_text(json.dumps(l9))
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    # A unique top authored after Phase 1, with a name unrelated to the product.
    (rtl / "chip_top.v").write_text(
        "module chip_top(input wire a, output wire z); assign z=a; endmodule\n")
    return tmp_path, path


def test_authored_top_replaces_unstated_strategy_and_keeps_input_absence(authored):
    project, path = authored
    files, top, _ = resolve_rtl_inputs(project)
    assert top == "chip_top"
    assert files == [project / "phase2/stage1/rtl/chip_top.v"]
    resolved = json.loads(path.read_text())
    assert resolved["top_module"] == top
    assert resolved["top_module_extraction_strategy"] == "rtl_authoring_yosys_hierarchy"
    assert resolved["top_module_status"] == "resolved_from_rtl_authoring"
    assert resolved["top_module_source"]["method"] == "yosys hierarchy -check"
    assert resolved["no_top_module_in_input"] is True


@pytest.mark.parametrize("consumer", ["native_inputs", "professional_interface", "native_lint", "power_intent"])
def test_fresh_consumers_use_authored_top(authored, consumer, monkeypatch):
    project, path = authored
    # Each consumer starts without another consumer having resolved the field.
    if consumer == "native_inputs":
        from flow_native_adapters import inputs
        _, top, _ = inputs(project, {})
    elif consumer == "professional_interface":
        from professional_tb_gen import _native_top_ports
        top, ports, reason = _native_top_ports(project)
        assert reason is None
        assert {port["name"] for port in ports} == {"a", "z"}
    elif consumer == "native_lint":
        from flow_engine_frontend import native_lint
        result = native_lint(project)
        assert result.status == "PASS", result
        report = json.loads((project / "reports/phase2/lint/native_lint.json").read_text())
        top = report["top"]
        assert report["tools"] and all(tool["ran"] for tool in report["tools"])
    else:
        from flow_power import intent
        from flow_native_adapters import Commands
        observed = []
        def run(self, command, **kwargs):
            observed.append(command)
            return SimpleNamespace(returncode=0)
        monkeypatch.setattr(Commands, "run", run)
        directory = project / "power-intent"
        directory.mkdir()
        intent(project, directory, {})
        assert observed
        command, = observed
        top = command[command.index("--top") + 1]
    assert top == "chip_top"
    resolved = json.loads(path.read_text())
    assert resolved["top_module"] == top
    assert resolved["top_module_source"]["step"] == "RTL authoring"


def test_explicit_missing_module_is_not_silently_replaced(authored):
    project, path = authored
    l9 = json.loads(path.read_text())
    l9.update(top_module="declared_but_missing", no_top_module_in_input=False,
              top_module_extraction_strategy="doc_module_decl_or_heading")
    path.write_text(json.dumps(l9))
    with pytest.raises(FileNotFoundError, match="Declared top module declared_but_missing"):
        resolve_rtl_inputs(project)


def test_unstated_top_refuses_multiple_authored_roots(authored):
    project, path = authored
    (project / "phase2/stage1/rtl/other.v").write_text(
        "module other(input wire a, output wire z); assign z=a; endmodule\n")
    before = path.read_bytes()
    with pytest.raises(FileNotFoundError, match="ambiguous candidate top modules: chip_top, other"):
        resolve_rtl_inputs(project)
    assert path.read_bytes() == before


def test_explicit_plugin_declaration_wins_over_legacy_product(authored):
    project, _ = authored
    declaration = project / "plugin_output/declaration.json"
    declaration.parent.mkdir()
    declaration.write_text(json.dumps({"top_module": "declared_but_missing"}))
    with pytest.raises(FileNotFoundError, match="Declared top module declared_but_missing"):
        resolve_rtl_inputs(project)


def test_parameterized_child_is_not_an_additional_root(authored):
    project, _ = authored
    (project / "phase2/stage1/rtl/chip_top.v").write_text(
        "module leaf #(parameter W=1)(input [W-1:0] a, output [W-1:0] z);\n"
        "assign z=a; endmodule\n"
        "module chip_top(input [3:0] a, output [3:0] z);\n"
        "leaf #(.W(4)) u(a,z); endmodule\n")
    _, top, _ = resolve_rtl_inputs(project)
    assert top == "chip_top"


def test_present_authored_top_is_reearned_without_rewriting(authored, monkeypatch):
    import flow_config
    project, path = authored
    resolve_rtl_inputs(project)
    before = path.read_bytes()
    real = flow_config._authored_rtl_top
    calls = []

    def observed_resolution(rtl, container=None):
        calls.append(tuple(rtl))
        return real(rtl, container)

    monkeypatch.setattr(flow_config, "_authored_rtl_top", observed_resolution)
    assert resolve_rtl_inputs(project).top == "chip_top"
    assert len(calls) == 1
    assert path.read_bytes() == before


@pytest.mark.parametrize("declared", ["chip_top", "missing_shell"])
def test_tapeout_declaration_wins_over_stale_authored_top(authored, declared):
    project, path = authored
    l9 = json.loads(path.read_text())
    l9.update(top_module="previous_shell",
              top_module_extraction_strategy="rtl_authoring_yosys_hierarchy",
              top_module_status="resolved_from_rtl_authoring")
    path.write_text(json.dumps(l9))
    l1_path = path.with_name("L1_DATASHEET.json")
    l1 = json.loads(l1_path.read_text())
    l1["tapeout_metadata"] = {"top_cell": declared}
    l1_path.write_text(json.dumps(l1))
    before = path.read_bytes()
    if declared == "missing_shell":
        with pytest.raises(FileNotFoundError, match="Declared top module missing_shell"):
            resolve_rtl_inputs(project)
    else:
        assert resolve_rtl_inputs(project).top == declared
    assert path.read_bytes() == before


def test_inferred_top_reearned_when_retained_helper_becomes_child(tmp_path):
    l9 = emit(tmp_path)
    rtl = tmp_path/"phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    helper = rtl/"helper.v"
    helper.write_text("module helper(input a,output y); assign y=a; endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top == "helper"
    before = helper.read_bytes()
    (rtl/"wrapper.v").write_text(
        "module wrapper(input a,output y); helper u(.a(a),.y(y)); endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top == "wrapper"
    assert helper.read_bytes() == before
    assert json.loads(l9.read_text())["top_module"] == "wrapper"
    from flow_native_adapters import inputs
    assert inputs(tmp_path, {})[1] == "wrapper"
    from professional_tb_gen import _native_top_ports
    top, ports, why = _native_top_ports(tmp_path)
    assert top == "wrapper" and why is None
    assert {p["name"] for p in ports} == {"a","y"}


def test_changed_same_path_reearns_inferred_top(tmp_path):
    l9 = emit(tmp_path)
    rtl = tmp_path/"phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    p = rtl/"all.v"
    old = "module helper(input a,output y); assign y=a; endmodule\n"
    p.write_text(old)
    assert resolve_rtl_inputs(tmp_path).top == "helper"
    p.write_text(old+"module wrapper(input a,output y); helper u(a,y); endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top == "wrapper"


def test_old_present_inferred_top_unbound_is_remeasured(tmp_path):
    l9=emit(tmp_path)
    row=json.loads(l9.read_text())
    row.update(top_module="helper",top_module_extraction_strategy="rtl_authoring_yosys_hierarchy")
    l9.write_text(json.dumps(row))
    rtl=tmp_path/"phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl/"all.v").write_text("module helper(input a,output y); assign y=a; endmodule\n"
                           "module wrapper(input a,output y); helper u(a,y); endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top=="wrapper"


def test_inferred_top_with_include_macro_is_never_reused_unbound(tmp_path):
    l9=emit(tmp_path)
    rtl=tmp_path/"phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    h=rtl/"owner.svh"
    h.write_text("`define A_OUTER\n")
    (rtl/"hierarchy.v").write_text("""`include "owner.svh"
module root_a(input a,output y);
`ifdef A_OUTER
root_b u(a,y);
`else
assign y=a;
`endif
endmodule
module root_b(input a,output y);
`ifdef A_OUTER
assign y=a;
`else
root_a u(a,y);
`endif
endmodule
""")
    assert resolve_rtl_inputs(tmp_path).top=="root_a"
    assert json.loads(l9.read_text())["top_module"] == "root_a"
    h.write_text("`undef A_OUTER\n")
    assert resolve_rtl_inputs(tmp_path).top=="root_b"


def test_changed_rtl_real_multiple_roots_stays_ambiguous(tmp_path):
    l9=emit(tmp_path)
    rtl=tmp_path/"phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl/"helper.v").write_text("module helper(input a,output y); assign y=a; endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top=="helper"
    old=l9.read_bytes()
    (rtl/"other.v").write_text("module other(input a,output y); assign y=~a; endmodule\n")
    with pytest.raises(FileNotFoundError,match="ambiguous candidate top modules"):
        resolve_rtl_inputs(tmp_path)
    assert l9.read_bytes()==old


def test_explicit_present_top_stays_when_wrapped(tmp_path):
    l9=emit(tmp_path,declaration="The top module is `helper`.")
    rtl=tmp_path/"phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl/"all.v").write_text("module helper(input a,output y); assign y=a; endmodule\n"
                           "module wrapper(input a,output y); helper u(a,y); endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top=="helper"
    assert json.loads(l9.read_text())["top_module"]=="helper"


def test_changed_hierarchy_failure_cannot_reuse_old_root(tmp_path):
    l9=emit(tmp_path)
    rtl=tmp_path/"phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    p=rtl/"helper.v"
    p.write_text("module helper(input a,output y); assign y=a; endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top=="helper"
    before=l9.read_bytes()
    p.write_text("module helper(input a,output y); missing_child u(a,y); endmodule\n")
    with pytest.raises(FileNotFoundError,match="Native Yosys could not resolve"):
        resolve_rtl_inputs(tmp_path)
    assert l9.read_bytes()==before



@pytest.mark.parametrize("malformed", [False, True])
def test_forged_inferred_top_same_rtl_cannot_select_child(tmp_path, malformed):
    l9=emit(tmp_path)
    rtl=tmp_path/"phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl/"all.v").write_text("module helper(input a,output y); assign y=a; endmodule\n"
                           "module wrapper(input a,output y); helper u(a,y); endmodule\n")
    assert resolve_rtl_inputs(tmp_path).top=="wrapper"
    record=json.loads(l9.read_text())
    record["top_module"]="helper"     # RTL files remain unchanged
    if malformed:
        record["top_module_source"]="truthy malformed provenance"
    l9.write_text(json.dumps(record))
    assert resolve_rtl_inputs(tmp_path).top=="wrapper"
    updated=json.loads(l9.read_text())
    assert updated["top_module"]=="wrapper"
    assert isinstance(updated["top_module_source"],dict)
