"""Input-derived checks of the public Program producer's register convention."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _path_layout as pl
import benchmark_io_adapter as bio
import design_one_shot_runner as runner


@pytest.fixture(autouse=True)
def contract():
    previous = pl._RTL_INPUT
    yield
    pl._RTL_INPUT = previous


def produce(tmp_path, description, ports=" - input clk\n - input [4:0] d\n - output [4:0] q\n"):
    root = tmp_path / "project"
    prompt = "Module name: sample_cell\n" + ports + description
    bio.stage("cvdp", {"id": "neutral", "record": {"input": {"prompt": prompt}}}, root)
    pl.select_rtl_input(root, "original", "1", "1")
    result = runner.step_rtl_gen(root, "unknown")
    path = pl.rtl_dir(root) / "sample_cell.sv"
    return root, result, path


def simulate(tmp_path, rtl, body):
    assert shutil.which("iverilog"), "native Icarus is required for this panel"
    bench = tmp_path / "check.sv"
    bench.write_text("module check; reg clk=0; reg [4:0] d=19; wire [4:0] q;\n"
                     "sample_cell dut(.clk(clk),.d(d),.q(q));\n"
                     "initial begin " + body + " $finish; end endmodule\n")
    image = tmp_path / "sim.vvp"
    build = subprocess.run(["iverilog", "-g2012", "-s", "check", "-o", str(image),
                            str(rtl), str(bench)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run(["vvp", str(image)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.parametrize("description", [
    "A D flip-flop samples d on the positive edge of clk. There is no reset.",
    "A dual-edge D flip-flop samples d on both edges of the clock. There is no reset.",
])
def test_program_silent_startup_is_zero_and_samples_data(tmp_path, description):
    _, result, rtl = produce(tmp_path, description)
    assert result.status == "PASS", result
    simulate(tmp_path, rtl, '#1; if(q !== 0) $fatal(1,"silent startup must be zero, got %b",q); '
             '#1 clk=1; #1; if(q !== 19) $fatal(1,"sampled data changed");')
    assert "flow/rtl_conventions.json" in rtl.read_text()
    assert result.extras["startup_defaults"], result.extras


@pytest.mark.parametrize("value", [0, 7])
def test_program_stated_reset_value_is_retained(tmp_path, value):
    _, result, rtl = produce(tmp_path,
        f"A D flip-flop samples d on the positive edge of clk. A synchronous active-high reset resets to {value}.",
        " - input clk\n - input reset\n - input [4:0] d\n - output [4:0] q\n")
    assert result.status == "PASS", result
    source = rtl.read_text()
    assert "initial" not in source
    bench = tmp_path / "reset.sv"
    bench.write_text('module check; reg clk=0,reset=1; reg [4:0] d=19; wire [4:0] q; '
                     'sample_cell dut(.*); initial begin #1 clk=1; #1; '
                     f'if(q !== 5\'d{value}) $fatal(1,"reset value changed"); '
                     'clk=0;reset=0;#1 clk=1;#1;if(q!==19) $fatal; $finish;end endmodule')
    build = subprocess.run(['iverilog','-g2012','-s','check','-o',str(tmp_path/'reset.vvp'),str(rtl),str(bench)],capture_output=True,text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run(['vvp',str(tmp_path/'reset.vvp')],capture_output=True,text=True)
    assert run.returncode == 0, run.stdout + run.stderr


def test_input_stated_startup_is_not_replaced_by_zero(tmp_path):
    _, result, rtl = produce(tmp_path,
        "A D flip-flop samples d on the positive edge of clk. There is no reset. At startup q starts at 5.")
    # Unsupported startup prose belongs to the existing author fallback, never a
    # zero-default rewrite that would override the supplied value.
    assert result.status == "PASS_WITH_WAIVERS", result
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not rtl.exists()


def test_actual_reviewer_task_makes_missing_default_blocking(tmp_path):
    import test_benchmark_program_first_ai_review as fixture
    _, review = fixture._canonical_task(tmp_path)
    assert "missing required startup default is blocking" in review["rtl_conventions"]


def test_staged_blind_guidance_delivers_blocking_review_rule(tmp_path):
    import json
    program = Path(__file__).resolve().parents[2] / "benchmark/emit_author_context.py"
    prompt = tmp_path / "input.txt"
    prompt.write_text("Implement the interface and behavior in the supplied input.")
    result = subprocess.run([sys.executable, str(program), "--prompt", str(prompt),
                             "--out-dir", str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "flow/rtl_conventions.json#register_initial_value" in result.stdout
    table = json.loads((tmp_path / "author_tools/flow/rtl_conventions.json").read_text())
    review = table["register_initial_value"]["review"]
    assert "missing required startup default is blocking" in review
    assert "initial-only register, never a missing assignment" in review
