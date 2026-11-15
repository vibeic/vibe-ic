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


@pytest.mark.parametrize("hook", ["valid", "invalid", "absent"])
@pytest.mark.parametrize("explicit", [False, True])
def test_directed_bench_keeps_the_provided_professional_author_input(tmp_path, monkeypatch, hook, explicit):
    project = prepare_project(tmp_path, "NativeUnit")
    directed = project / "phase2/stage1/sim/tb/tb_directed.v"
    directed.parent.mkdir(parents=True)
    directed.write_text("module tb_directed; reg [3:0] d=0; reg en=0; wire [3:0] q; "
        "NativeUnit dut(d,en,q); initial begin #1; if(q!==0) $fatal; "
        "$display(\"ORACLE_TB_DONE pass=1/1\"); $finish; end endmodule\n")
    bundle = project / "phase2/stage1/sim_professional/NativeUnit"
    if hook != "absent":
        bundle.mkdir(parents=True)
        (bundle / "expert_reference_tb.py").write_text(EXPERT if hook == "valid" else "invalid python!")
    selected = []

    class BeforeNativeExecution(Exception):
        pass

    def capture_sources(project, files, top, benches):
        selected.extend(benches)
        raise BeforeNativeExecution()

    monkeypatch.setattr(native, "simulation_sources", capture_sources)
    work = tmp_path / "native"
    work.mkdir()
    commands = native.Commands(work)
    tool = {"testbenches": [str(directed)]} if explicit else {}
    if hook == "invalid" and not explicit:
        result = native.simulation(project, work, tool, commands)
        assert "requires its reference model" in result["detail"], result
        assert selected == [] and commands.records == []
    else:
        with pytest.raises(BeforeNativeExecution):
            native.simulation(project, work, tool, commands)
        assert directed in selected
        if hook == "valid" and not explicit:
            generated = bundle / "tb_NativeUnit.py"
            assert selected == [directed, generated]
            assert generated.read_text() == EXPERT
            plan = json.loads((bundle / "verification_plan.json").read_text())
            assert plan["reference_model_tier"] == "expert_filled"
        else:
            assert selected == [directed]
            assert not (bundle / "verification_plan.json").exists()
