import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flow_config import design_parameters, parameter_args, resolve_rtl_inputs


def project_with_parameters(project, parameters):
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "word_buffer"}))
    (docs / "L8_RTL_CONSTANTS.json").write_text(json.dumps({"parameters": parameters}))
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "word_buffer.sv").write_text(
        "module word_buffer #(parameter int WIDTH = 8) "
        "(input [WIDTH-1:0] a, output [WIDTH-1:0] y); assign y = a; endmodule\n")
    return project


def test_named_root_honors_stated_parameter_override(tmp_path):
    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
        {"name": "CHILD_ONLY", "value": "2", "override": True},
    ])
    assert resolve_rtl_inputs(project).parameters == {"WIDTH": "4"}
    assert design_parameters(project) == {"WIDTH": "4"}


def test_documented_default_does_not_override_named_root(tmp_path):
    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": False},
    ])
    assert resolve_rtl_inputs(project).parameters == {}


@pytest.mark.parametrize("runtime", ["6", "12"])
def test_native_parameter_binding_retains_precedence(tmp_path, runtime):
    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
    ])
    assert design_parameters(project, {"SYNTH_PARAMETERS": [f"WIDTH={runtime}"]}) == {"WIDTH": runtime}


def test_native_overrides_remain_available_before_rtl_authoring(tmp_path):
    assert design_parameters(tmp_path, {"SYNTH_PARAMETERS": ["WIDTH=6"]}) == {"WIDTH": "6"}


def test_stated_root_binding_reaches_native_netlist_width(tmp_path):
    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
    ])
    inputs = resolve_rtl_inputs(project)
    output = tmp_path / "netlist.json"
    script = "read_verilog -sv -defer " + shlex.quote(str(inputs.files[0]))
    script += "; hierarchy -top word_buffer " + " ".join(parameter_args(inputs.parameters, "yosys"))
    script += "; proc; write_json " + shlex.quote(str(output))
    result = subprocess.run(["yosys", "-Q", "-T", "-p", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    ports = json.loads(output.read_text())["modules"]["word_buffer"]["ports"]
    assert len(ports["a"]["bits"]) == len(ports["y"]["bits"]) == 4


def project_with_excluded_variant(project, declared):
    project = project_with_parameters(project, [
        {"name": "SecFeature", "value": "0", "override": declared},
    ])
    rtl = project / "phase2/stage1/rtl"
    (rtl / "word_buffer.sv").write_text("""
module word_buffer #(parameter bit SecFeature = 1, parameter int Mode = 2)
  (input a, output y);
  variant #(.Mode(Mode)) u_variant (.a(a), .y(y));
endmodule
module variant #(parameter int Mode = 0)(input a, output y);
  localparam bit Feature = (Mode == 2) ? 1'b1 : 1'b0;
  if (Feature) begin : gen_feature
    absent_leaf u_leaf (.a(a), .y(y));
  end else begin : gen_plain
    plain_leaf u_leaf (.a(a), .y(y));
  end
endmodule
module plain_leaf(input a, output y); assign y = a; endmodule
""")
    excluded = project / "input/absent_leaf.sv.unused-feature-excluded"
    excluded.parent.mkdir()
    excluded.write_text("module absent_leaf(input a, output y); assign y = a; endmodule\n")
    return project


@pytest.mark.parametrize("declared", [True, False])
def test_named_root_reuses_excluded_variant_resolution(tmp_path, declared):
    project = project_with_excluded_variant(tmp_path, declared)
    if declared:
        assert resolve_rtl_inputs(project).parameters == {"SecFeature": "0", "Mode": "0"}
    else:
        with pytest.raises(ValueError, match="FREE CHOICE"):
            resolve_rtl_inputs(project)


@pytest.mark.parametrize("explicit_files", [True, False])
def test_child_selection_does_not_analyze_a_refused_root(tmp_path, explicit_files):
    from flow_native_adapters import inputs

    project = project_with_excluded_variant(tmp_path, False)
    leaf = project / "phase2/stage1/rtl/leaf.v"
    leaf.write_text("module leaf(input a, output y); assign y=a; endmodule\n")
    tool = {"top": "leaf"}
    if explicit_files:
        tool["rtl"] = [str(leaf)]
    assert inputs(project, tool).parameters == {}
    with pytest.raises(ValueError, match="FREE CHOICE"):
        resolve_rtl_inputs(project)


@pytest.mark.parametrize("explicit_files", [True, False])
def test_explicit_child_top_does_not_inherit_root_document_parameters(tmp_path, explicit_files):
    from flow_native_adapters import inputs

    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
    ])
    leaf = project / "phase2/stage1/rtl/leaf.v"
    leaf.write_text("module leaf(input a, output y); assign y=a; endmodule\n")
    tool = {"top": "leaf"}
    if explicit_files:
        tool["rtl"] = [str(leaf)]
    assert inputs(project, tool).parameters == {}
    assert resolve_rtl_inputs(project).parameters == {"WIDTH": "4"}


@pytest.mark.parametrize("binding", [[], ["WIDTH=6"]])
def test_native_child_configuration_keeps_its_selected_binding(tmp_path, binding):
    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
    ])
    config = {"DESIGN_NAME": "leaf", "SYNTH_PARAMETERS": binding}
    assert design_parameters(project, config) == dict(value.split("=", 1) for value in binding)


@pytest.mark.parametrize("parameterized", [False, True])
@pytest.mark.parametrize("root_available", [False, True])
def test_native_cdc_child_retains_its_own_parameter_binding(tmp_path, parameterized, root_available):
    from flow_native_adapters import execute

    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
    ])
    if not root_available:
        (project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").write_text(
            json.dumps({"top_module": "not_authored"}))
    leaf = project / "phase2/stage1/rtl/leaf.v"
    header = "#(parameter WIDTH=3)" if parameterized else ""
    width = "[WIDTH-1:0]" if parameterized else ""
    leaf.write_text(f"module leaf {header}(input {width} a, output {width} y); assign y=a; endmodule\n")
    directory = project / "child_cdc"
    result = execute(project, directory, {"adapter": "cdc", "rtl": [str(leaf)], "top": "leaf"}, {})
    assert result["exit_code"] == 0, result
    assert result["metrics"]["unresolved_crossings"] == 0
    graph_path = next(Path(path) for path in result["reports"] if Path(path).name == "graph.json")
    graph = json.loads(graph_path.read_text())
    assert len(graph["modules"]["leaf"]["ports"]["a"]["bits"]) == (3 if parameterized else 1)
