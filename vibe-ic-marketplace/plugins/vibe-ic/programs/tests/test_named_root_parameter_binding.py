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


@pytest.mark.parametrize("declared", [True, False])
def test_named_root_reuses_excluded_variant_resolution(tmp_path, declared):
    project = project_with_parameters(tmp_path, [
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
    if declared:
        assert resolve_rtl_inputs(project).parameters == {"SecFeature": "0", "Mode": "0"}
    else:
        with pytest.raises(ValueError, match="FREE CHOICE"):
            resolve_rtl_inputs(project)
