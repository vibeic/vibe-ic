"""Retained RTL ownership after a requested interface edit is withdrawn."""
import shutil
import subprocess

import pytest

import benchmark_dispatch as dispatch
import benchmark_io_adapter as adapter
from modify_complete_synth import unserved_owned_port_addition


RTL = "module relay(input a, output y); assign y=a; endmodule\n"
ONE = "Modify module relay to add output port echo. "
TWO = ONE + "Add input port enable. "


def reason(prompt, rtl=RTL):
    return unserved_owned_port_addition(prompt, {"relay.v": rtl})


@pytest.mark.parametrize("tail", [
    "The new port is no longer required.",
    "It isn't needed anymore.",
    "We no longer need this addition.",
    "Please drop the new output port.",
    "There is no need to add echo.",
    "The request to add echo is withdrawn.",
    "Do not add it after all.",
    "Cancel both additions.",
])
def test_withdrawal(tail):
    assert reason((TWO if "both" in tail else ONE) + tail) is None


@pytest.mark.parametrize("tail,remaining", [
    ("The output port echo is no longer needed.", "enable"),
    ("Disregard the addition of `echo`.", "enable"),
    ("Do not add enable.", "echo"),
    ("The request to add enable is withdrawn.", "echo"),
    ("Cancel the first addition.", "enable"),
    ("Drop the second port.", "echo"),
    ("The reset is no longer required.", "echo"),
    ("Drive echo low when enable is no longer asserted.", "echo"),
    ("Do not cancel the addition of echo.", "echo"),
])
def test_scoped_withdrawal(tail, remaining):
    assert f"relay.{remaining}" in reason(TWO + tail)


def test_unresolved_reference_needs_author():
    result = reason(TWO + "It is no longer required.")
    assert result and "relay." not in result


@pytest.mark.parametrize("withdraw,served", [("echo", True), ("y", False)])
def test_collection(tmp_path, withdraw, served):
    prompt = ONE + f"Add output port y. Omit port {withdraw}."
    (tmp_path / "input").mkdir()
    (tmp_path / "input/phase1_prompt.md").write_text(prompt)
    public = adapter._stage_public_original("neutral", prompt, {"relay.v": RTL}, tmp_path)
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "relay.v").write_text(RTL)
    task = {"id": "neutral", "prompt_sha256": dispatch._sha256_text(prompt),
            "public_original_input": public}
    route = {"nature": "functional_modification", "route_receipt": {"input_contract": "original"},
             "plugin_entry": {"name": "modify_loop", "ai_backup": ["rtl-repair"]}}
    got = dispatch._apply_program_collection_ownership(
        {"id": "neutral", "ok": True}, tmp_path, task, route, None)
    assert got["ok"] is served
    if not served:
        assert "relay.echo" in got["reason"]


@pytest.mark.parametrize("tool", [
    pytest.param(tool, marks=pytest.mark.skipif(not shutil.which(tool), reason=f"{tool} unavailable"))
    for tool in ("iverilog", "verilator")
])
def test_remaining_interface(tmp_path, tool):
    prompt = TWO + "Cancel the addition of enable. Drive echo from a."
    complete = RTL.replace("output y);", "output y, output echo); assign echo=a;")
    bench = """module tb;
    reg a;
    wire echo, y;
    relay dut(.a(a), .y(y), .echo(echo));
    initial begin
        a=0; #1; if ({echo,y} !== 2'b00) $fatal;
        a=1; #1; if ({echo,y} !== 2'b11) $fatal;
        $finish;
    end
endmodule
"""
    args = (["iverilog", "-g2012", "-s", "tb", "-o", "sim"] if tool == "iverilog"
            else ["verilator", "--lint-only", "--timing", "--top-module", "tb"])
    for source in (RTL, complete):
        (tmp_path / "relay.sv").write_text(source + bench)
        run = subprocess.run([*args, "relay.sv"], cwd=tmp_path, capture_output=True, text=True)
        if source == RTL:
            assert run.returncode and "echo" in run.stderr
            assert "relay.echo" in reason(prompt, source)
        else:
            assert run.returncode == 0, run.stderr
            if tool == "iverilog":
                subprocess.run(["vvp", "sim"], cwd=tmp_path, check=True)
            assert reason(prompt, source) is None


@pytest.mark.parametrize("tail,remaining", [
    ("We no longer need to add echo.", "enable"),
    ("The new output is no longer needed.", "enable"),
    ("The requirement for echo has been withdrawn.", "enable"),
    ("The reset is not required.", "echo"),
    ("Do not add one to a.", "echo"),
    ("The first port isn't needed. The second port isn't needed.", None),
    ("Neither addition is needed.", None),
    ("Drop echo and enable.", None),
    ("The requirement for echo is withdrawn. Add output port echo.", "enable"),
])
def test_followup_scope(tail, remaining):
    result = reason(TWO + tail)
    if remaining:
        assert f"relay.{remaining}" in result
    else:
        assert result is None


@pytest.mark.parametrize("tail", [
    "Do not add echo if a is high.",
    "The input port echo is withdrawn.",
    "The new port echo is not needed after reset.",
])
def test_uncertain_scope(tail):
    result = reason(TWO + tail)
    assert result and "relay." not in result


@pytest.mark.parametrize("tail", [
    "The first input port is no longer necessary.",
    "The second addition is no longer needed.",
    "We don't need the new input anymore.",
])
def test_retain_other_edit(tail):
    assert "relay.echo" in reason(TWO + tail)


@pytest.mark.parametrize("tail", [
    "I withdraw my request to add echo.",
    "We retract the request for echo.",
    "You no longer need to add echo.",
    "The echo port is no longer required.",
    "echo is no longer required.",
])
def test_named_request(tail):
    assert "relay.enable" in reason(TWO + tail)
