"""Keep the native simulator transcript when its caller is interrupted."""
from pathlib import Path
import shutil
import subprocess

import pytest
import _plugin_tree  # noqa: F401
import path_spice_tool as pst


def circuit(directory):
    deck = directory / 'path.sp'
    deck.write_text('Native transcript preservation\n'
                    'Vin in 0 PULSE(0 1 1n 100p 100p 2n 10n)\n'
                    'R1 in out 1000\nC1 out 0 100f\n'
                    '.tran 10p 10n\n.print tran v(in) v(out)\n.end\n')
    return deck


def test_native_output_survives_interruption_before_result_collection(tmp_path, monkeypatch):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice required')
    deck = circuit(tmp_path)
    def interrupted(_image, _project, _mounts, argv, cwd):
        result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        raise InterruptedError('consumer interrupted before collecting native output')
    monkeypatch.setattr(pst, '_docker', interrupted)
    with pytest.raises(InterruptedError):
        pst._simulate(deck, 'ngspice', 'native', tmp_path, [])
    transcripts = list(tmp_path.glob('*-ngspice-*.log'))
    assert transcripts, 'native transcript lost before caller could collect it'
    text = '\n'.join(path.read_text() for path in transcripts)
    assert 'circuit: native transcript preservation' in text.lower()
    assert 'No. of Data Rows' in text


def test_complete_native_output_and_history_are_still_available(tmp_path, monkeypatch):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice required')
    deck = circuit(tmp_path)
    monkeypatch.setattr(pst, '_docker', lambda _i, _p, _m, argv, cwd:
                        subprocess.run(argv, cwd=cwd, capture_output=True, text=True))
    result = pst._simulate(deck, 'ngspice', 'native', tmp_path, [])
    assert result.returncode == 0 and result._vibeic_transient_complete
    assert not pst._ngspice_transient_aborted('ngspice', result)
    assert 'No. of Data Rows' in result.stdout + result.stderr
    wave = pst.read_waveform(result._vibeic_wave_path, 'ngspice')
    assert {'in', 'out'} <= wave.keys()
    assert wave['out'][-1][0] == pytest.approx(10e-9)
