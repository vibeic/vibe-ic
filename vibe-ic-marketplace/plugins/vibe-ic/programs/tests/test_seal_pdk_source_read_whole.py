import subprocess

import _seal_ring_margin as margin


def _shell(command):
    result = subprocess.run(['sh', '-c', command], capture_output=True, text=True)
    return result.returncode, result.stdout


def test_seal_width_beyond_previous_read_budget(tmp_path):
    library = tmp_path / 'libs.tech/klayout/sealring.py'
    library.parent.mkdir(parents=True)
    library.write_text('#' + 'x' * 400100 + '\nsealring_edge_width = 16\n')
    value, basis = margin.ring_band_um(str(tmp_path), _shell)
    assert value == 16, basis
    assert str(library) in basis


def test_expanded_clearance_context_keeps_the_whole_source():
    text = '#' + 'x' * 400100 + '\ncomp.separation(guard_ring_mk, 10.um)\n'
    contexts, why = margin._clearance_contexts({'/pdk/guard_ring.rb': text})
    assert why == ''
    assert len(contexts) == 1
    assert contexts[0][1] == text
