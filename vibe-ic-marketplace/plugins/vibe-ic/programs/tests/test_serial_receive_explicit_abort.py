"""A retaining receiver must not override an explicit transaction boundary."""
import subprocess

import pytest

import deterministic_emit_chain as chain
import design_one_shot_runner as runner
import serdes_width_synth as serdes


def prompt(rule):
    return f"""Implement a serial-to-parallel conversion circuit, MSB first.
{rule}
After three valid bits, output the completed word on the following cycle.
That output cycle ignores the input even when data_valid is high.
Reset asynchronously clears the receiver state and outputs.
Module name:
 boundary_word
Input ports:
 clk: Clock signal.
 rst_n: Active-low reset.
 serial_data: Serial input data.
 data_valid: Input valid.
Output ports:
 word_data: Parallel data output (3 bits wide).
 word_valid: Output valid.
"""


@pytest.mark.parametrize("rule", [
    "Collect 3 consecutive valid input bits. If data_valid is low while receiving "
    "a partial word, discard the partial word and restart the group.",
    "Collect 3 valid input bits. Abort the partial group if data_valid is low.",
    "Collect 3 valid input bits. Cancel the partial group if data_valid is low.",
    "Collect 3 valid input bits. When data_valid is low, discard the partial word.",
    "Collect 3 valid input bits. If data_valid is low while receiving a partial "
    "word, reset the bit counter to zero before collecting the next group.",
    "Collect 3 valid input bits. If data_valid is low, reset the bit counter to "
    "zero before collecting the next group.",
    "Collect 3 valid input bits. If data_valid == 0, set the bit counter to zero "
    "before collecting the next group.",
    "Collect 3 valid input bits. If data_valid\n is low, reset the bit counter to "
    "zero before collecting the next group.",
])
def test_explicit_transaction_boundary_is_correct_or_handed_to_ai(tmp_path, rule):
    source = prompt(rule)
    kind, rtl, rejected = chain.try_emit_ex(source, top="boundary_word")
    if rtl:
        (tmp_path / "dut.sv").write_text(rtl)
        (tmp_path / "check.sv").write_text("""module check;
reg clk=0,rst_n=1,serial_data=0,data_valid=0;
wire [2:0] word_data; wire word_valid;
boundary_word dut(.*);
task tick(input v,b,ev,input [2:0] ew);
begin data_valid=v; serial_data=b; #2; clk=1; #1;
 if(word_valid!==ev) $fatal(1,"partial transaction survived cancellation");
 if(ev && word_data!==ew) $fatal(1,"wrong completed word");
 clk=0; #1; end endtask
initial begin #1; rst_n=0; #1; rst_n=1;
tick(1,1,0,0); tick(0,0,0,0);
tick(1,0,0,0); tick(1,1,0,0); tick(1,0,0,0);
tick(0,0,1,3'b010); tick(0,0,0,0);
$display("CHECK_PASS"); $finish; end endmodule
""")
        built = subprocess.run([
            "iverilog", "-g2012", "-s", "check", "-o", str(tmp_path / "sim"),
            str(tmp_path / "dut.sv"), str(tmp_path / "check.sv"),
        ], capture_output=True, text=True, timeout=20)
        assert built.returncode == 0, built.stdout + built.stderr
        result = subprocess.run(["vvp", str(tmp_path / "sim")],
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "CHECK_PASS" in result.stdout
    else:
        assert kind is None and rejected == []
        assert serdes.synth(source) is None
        project = (tmp_path / "project").resolve()
        document = project / "phase1/input_doc/design_description.txt"
        document.parent.mkdir(parents=True)
        document.write_text(source)
        result = runner.step_rtl_gen(project, "generic")
        assert result.status == "PASS_WITH_WAIVERS", result
        assert result.extras["fallback_skill"] == "spec-to-rtl"
        assert not list(project.rglob("*.sv"))


def test_explicit_invalid_input_policy_uses_the_conservative_ai_boundary():
    source = prompt("Collect 3 valid input bits. Discard invalid input bits.")
    kind, rtl, rejected = chain.try_emit_ex(source, top="boundary_word")
    assert kind is None and rtl is None and rejected == []


def test_identifiers_do_not_declare_transaction_cancellation():
    source = prompt("Collect 3 valid input bits.").replace("boundary_word", "abort_word")
    source = source.replace("serial_data", "cancel_data")
    kind, rtl, rejected = chain.try_emit_ex(source, top="abort_word")
    # Names do not state the missing clock sampling edge.
    assert kind is None and rtl is None and rejected == []


@pytest.mark.parametrize("rule", [
    "Collect 3 valid input bits, preserving the partial word across stalls.",
    "Collect 3 valid input bits. When data_valid is low, keep the receiver state.",
])
def test_unparsed_input_state_policy_uses_the_conservative_ai_boundary(tmp_path, rule):
    source = prompt(rule)
    kind, rtl, rejected = chain.try_emit_ex(source, top="boundary_word")
    assert kind is None and rtl is None and rejected == []
    project = (tmp_path / "project").resolve()
    document = project / "phase1/input_doc/design_description.txt"
    document.parent.mkdir(parents=True)
    document.write_text(source)
    result = runner.step_rtl_gen(project, "generic")
    assert result.status == "PASS_WITH_WAIVERS", result
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not list(project.rglob("*.sv"))
