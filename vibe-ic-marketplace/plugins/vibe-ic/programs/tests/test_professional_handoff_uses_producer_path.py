import json
from pathlib import Path

import pytest

import benchmark_dispatch as dispatch
import benchmark_io_adapter as adapter
import flow_native_adapters as native
import professional_tb_gen as professional


EXPERT = """import cocotb
from cocotb.triggers import Timer

@cocotb.test()
async def source_behavior(dut):
    for en in range(2):
        for value in range(16):
            dut.en.value = en
            dut.d.value = value
            await Timer(2, units="ns")
            assert int(dut.q.value) == (value ^ (15 if en else 0))
    print("PROFESSIONAL_TB PASS")
"""


def prepare_project(root, public_top="PublicUnit"):
    project = root / "project"
    prompt = project / "input/phase1_prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("The provided four-bit logic produces q = en ? ~d : d.\n")
    adapter._stage_public_original("neutral", prompt.read_text(), {}, project)
    rtl = project / "phase2/stage1/rtl/NativeUnit.sv"
    rtl.parent.mkdir(parents=True)
    source = """module NativeUnit(input [3:0] d, input en, output logic [3:0] q);
always @* begin
    if (en) q = ~d;
    else q = d;
end
endmodule
"""
    if public_top != "NativeUnit":
        source += f"""module {public_top}(input [3:0] d, input en, output [3:0] q);
NativeUnit logic_unit(.d(d), .en(en), .q(q));
endmodule
"""
    rtl.write_text(source)
    l9 = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text(json.dumps({"top_module": "NativeUnit", "top_ports": [
        {"name": "d", "dir": "input", "width": 4},
        {"name": "en", "dir": "input", "width": 1},
        {"name": "q", "dir": "output", "width": 4}]}))
    return project


def make_task(root, project, public_top="PublicUnit", exit_step="4"):
    return dispatch._make_ai_backup_task("neutral", project, ["testbench-gen"],
        "route_declaration", "Source behavior needs functional verification.",
        "neutral", root / "inputs", root / "run", required_top=public_top,
        exit_step=exit_step)


def request_model(root, project):
    work = root / "native"
    work.mkdir()
    result = native.simulation(project, work, {}, native.Commands(work))
    report = project / "reports/phase2/gates/professional_tb.json"
    assert str(report) in result["reports"], result
    return json.loads(report.read_text())


def test_no_producer_path_is_predicted_from_public_top(tmp_path):
    project = prepare_project(tmp_path)
    task = make_task(tmp_path, project)
    assert task["required_top_module"] == "PublicUnit"
    assert "reference_model_handoff" not in task


@pytest.mark.parametrize("public_top", ["PublicUnit", "NativeUnit"])
def test_actual_producer_handoff_reaches_model_loader(tmp_path, public_top):
    project = prepare_project(tmp_path, public_top)
    produced = request_model(tmp_path, project)
    task = make_task(tmp_path, project, public_top)
    handoff = task["reference_model_handoff"]
    assert handoff["artifact_path"] == produced["reference_model_handoff"]["artifact_path"]
    assert task["required_top_module"] == public_top
    Path(handoff["artifact_path"]).write_text(EXPERT)
    consumed = professional.generate(project)
    assert consumed["reference_model_tier"] == "expert_filled", consumed
    assert "reference_model_handoff" not in consumed


def test_model_handoff_stays_outside_a_lint_only_window(tmp_path):
    project = prepare_project(tmp_path)
    request_model(tmp_path, project)
    assert "reference_model_handoff" not in make_task(tmp_path, project, exit_step="2")
