from pathlib import Path
import subprocess

import mux_compare_synth as comparator
import spec_artifact_registry as registry


def test_comparison_operands_follow_source_relations(tmp_path):
    fixture = Path(__file__).parent / 'fixtures/input_authority/comparator_operand_binding'
    record = {'input': {'prompt': (fixture / 'input.txt').read_text(), 'context': {}}}
    rtl = registry.generate_from_record(record)
    assert rtl is not None
    assert rtl == comparator.solve(record)
    design, executable = tmp_path / 'design.sv', tmp_path / 'check.vvp'
    design.write_text(rtl)
    subprocess.run(['iverilog', '-g2012', '-s', 'check', '-o', str(executable),
                    str(design), str(fixture / 'check.sv')], check=True, capture_output=True)
    run = subprocess.run(['vvp', str(executable)], check=True, capture_output=True, text=True)
    assert 'expected flags=100 actual=100' in run.stdout
