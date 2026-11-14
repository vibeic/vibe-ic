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


def predictor_input(bits=2, stated=""):
    # A small independent source contract: 3-bit address/history, eight entries.
    return f"""Module name: direction_unit
 - input clk
 - input reset
 - input predict_valid
 - input [2:0] predict_pc
 - output predict_taken
 - output [2:0] predict_history
 - input train_valid
 - input train_taken
 - input train_mispredicted
 - input [2:0] train_history
 - input [2:0] train_pc
A branch predictor uses global history XOR hashing and an 8-entry PHT of {bits}-bit saturating counters.
predict_index = history xor predict_pc[2:0]. train_index = train_history xor train_pc[2:0].
predict_taken = pht[predict_index][{bits-1}]. predict_valid=0: outputs are unspecified.
train_taken=1 increments; train_taken=0 decrements.
On the positive clock edge, predict_valid=1: history = (history << 1) | predict_taken.
train_valid=1 and train_mispredicted=1: history = (train_history << 1) | train_taken.
Training takes precedence. Prediction sees the PHT state before training.
Reset is asynchronous active-high.
{stated}
"""


@pytest.mark.parametrize("bits,stated,pht_value,history_value", [
    (2, "", 1, 0),  # published two-bit counter convention
    (3, "", 0, 0),  # no registered convention for this counter width
    (2, "PHT counters reset to 2'b11. The global history register resets to 3'b101.", 3, 5),
    (2, "PHT counters reset to 2'b00. The global history register resets to 0.", 0, 0),
])
def test_program_reset_precedence_is_input_then_class_then_zero(
        tmp_path, bits, stated, pht_value, history_value):
    root = tmp_path / "predictor"
    bio.stage("cvdp", {"id": "neutral", "record": {"input": {
        "prompt": predictor_input(bits, stated)}}}, root)
    pl.select_rtl_input(root, "original", "1", "1")
    result = runner.step_rtl_gen(root, "unknown")
    assert result.status == "PASS", result
    rtl = pl.rtl_dir(root) / "direction_unit.sv"
    check = tmp_path / "direction_check.sv"
    check.write_text(f"""module check;
reg clk=0,reset=0,predict_valid=1,train_valid=0,train_taken=0,train_mispredicted=0;
reg [2:0] predict_pc=0,train_pc=0,train_history=0;
wire predict_taken; wire [2:0] predict_history;
direction_unit dut(.*);
integer i;
initial begin #1 reset=1; #1;
for(i=0;i<8;i=i+1) if(dut.pht[i] !== {bits}'d{pht_value}) $fatal(1,"wrong reset choice");
if(dut.history_r !== 3'd{history_value}) $fatal(1,"wrong history reset");
reset=0;train_valid=1;train_taken=1;#1 clk=1;#1;
if(dut.pht[0] !== {bits}'d{min(pht_value+1,(1<<bits)-1)}) $fatal(1,"training changed");
clk=0;train_valid=0;#1 reset=1;#1;
if(dut.pht[0] !== {bits}'d{pht_value}) $fatal(1,"later reset lost convention");
$finish;end endmodule
""")
    build = subprocess.run(['iverilog','-g2012','-s','check','-o',str(tmp_path/'direction.vvp'),str(rtl),str(check)],capture_output=True,text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run(['vvp',str(tmp_path/'direction.vvp')],capture_output=True,text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    if not stated:
        assert "flow/rtl_conventions.json" in rtl.read_text()
    choices = result.extras.get('startup_defaults', [])
    if not stated:
        assert {r['register']:r['value'] for r in choices} == {'pht[*]':pht_value, 'history_r':history_value}
    else:
        assert choices == []


def test_actor_precedence_text_matches_table():
    import json
    plugin = Path(__file__).resolve().parents[2]
    table = json.loads((plugin/'flow/rtl_conventions.json').read_text())['register_initial_value']
    assert table['precedence'] == ['input_stated_value', 'recognized_class_convention', 'zero']
    for relative in ["agents/ic-expert-agent.md",
                     *[f"skills/{s}/SKILL.md" for s in ['spec-to-rtl','rtl-repair','rtl-review','phase2-rtl-verify','catalog-glue-author']],
                     *[f"benchmark/blind_instructions_shape_{s}.md" for s in ['b','c','d','cvdp']]]:
        text = (plugin/relative).read_text()
        assert "recognized circuit-class convention" in text
        assert "Otherwise every register defaults to zero" not in text


def test_unhandled_stated_startup_keeps_the_author_path(tmp_path):
    root = tmp_path / "predictor"
    bio.stage("cvdp", {"id": "neutral", "record": {"input": {
        "prompt": predictor_input(stated="At startup the PHT counters start at 2'b11.")}}}, root)
    pl.select_rtl_input(root, "original", "1", "1")
    result = runner.step_rtl_gen(root, "unknown")
    assert result.status == "PASS_WITH_WAIVERS", result
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not list(pl.rtl_dir(root).glob("*.sv"))


@pytest.mark.parametrize("stated", [
    "On reset, every PHT entry is 2'b11. The global history register resets to 0.",
    "Reset clears every PHT entry. The global history register resets to 0.",
    "PHT counters reset to 2'b11. On reset, the history register is 3'b101.",
    "At power-on the PHT counters are 2'b11. The global history register resets to 0.",
    "On reset, all stored state is zero.",
    "Reset clears all state.",
])
def test_unparsed_register_startup_cue_keeps_main_author_path(tmp_path, stated):
    import gshare_predictor_synth as predictor
    prompt = predictor_input(stated=stated)
    assert predictor.synth(prompt, "direction_unit") is None
    root = tmp_path / "predictor"
    bio.stage("cvdp", {"id": "neutral", "record": {"input": {"prompt": prompt}}}, root)
    pl.select_rtl_input(root, "original", "1", "1")
    result = runner.step_rtl_gen(root, "unknown")
    assert result.status == "PASS_WITH_WAIVERS", result
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not list(pl.rtl_dir(root).glob("*.sv"))
