from pathlib import Path
import subprocess

import deterministic_emit_chain as chain
import threshold_ladder_synth as ladder


FIXTURES = Path(__file__).parent / 'fixtures/input_authority'


def test_active_low_load_hands_off_without_guessing():
    prompt = (FIXTURES / 'shift_active_low_load/input.txt').read_text()
    kind, rtl, rejected = chain.try_emit_ex(prompt, top='ShiftNeutral')
    assert rtl is None, (kind, rejected)


def test_reset_outputs_do_not_set_daily_bottom_behavior(tmp_path):
    fixture = FIXTURES / 'ladder_reset_is_not_bottom_override'
    prompt = (fixture / 'input.txt').read_text()
    kind, rtl, rejected = chain.try_emit_ex(prompt, top='LevelNeutral')
    assert kind == 'threshold_ladder', rejected
    assert rtl == ladder.synth(prompt, 'LevelNeutral')
    design, executable = tmp_path / 'design.sv', tmp_path / 'check.vvp'
    design.write_text(rtl)
    subprocess.run(['iverilog', '-g2012', '-s', 'check', '-o', str(executable),
                    str(design), str(fixture / 'check.sv')], check=True, capture_output=True)
    run = subprocess.run(['vvp', str(executable)], check=True, capture_output=True, text=True)
    assert 'downward to Lower expected=0 actual=0' in run.stdout
