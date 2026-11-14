"""Keep negative branches from retired record-key alias expectation tests."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'benchmark'))
import cvdp_gate as gate
import tb_toplevel_alias as aliases


@pytest.mark.parametrize('key,bare', [
    ('cvdp_copilot_top_0001', 'top'),
    ('cvdp_copilot_core_0001', 'core'),
    ('cvdp_copilot_dut_0001', 'dut'),
    ('cvdp_copilot_16qam_mapper_0001', '16qam_mapper'),
    ('cvdp_copilot_64b66b_encoder_0001', '64b66b_encoder'),
])
def test_retained_no_generic_or_invalid_bare_name_from_key(key, bare):
    assert bare not in gate.candidate_tops_from_id(key)


@pytest.mark.parametrize('supplied', ['top', 'core', 'dut'])
def test_generic_name_is_allowed_when_explicitly_supplied(tmp_path, supplied):
    if not shutil.which('iverilog'):
        pytest.skip('native Icarus unavailable')
    source = 'module authored(input a, output y); assign y = a; endmodule\n'
    out = aliases.maybe_alias_completion(source, supplied, gate.completion_module_names)
    assert supplied in gate.completion_module_names(out)
    assert out.startswith(source)
    path = tmp_path / 'interface.sv'
    path.write_text(out)
    result = subprocess.run(['iverilog', '-g2012', '-s', supplied, '-o',
                             str(tmp_path / 'interface.vvp'), str(path)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
