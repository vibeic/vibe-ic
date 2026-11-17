"""Keep the native simulator transcript when its caller is interrupted."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import _plugin_tree  # noqa: F401
import path_spice_tool as pst


def circuit(directory):
    deck = directory / 'path.sp'
    deck.write_text('Native transcript preservation\n'
                    'Vin in 0 PULSE(0 1 1n 100p 100p 2n 10n)\n'
                    'R1 in out 1000\nC1 out 0 100f\n'
                    '.tran 10p 10n\n.print tran v(in) v(out)\n'
                    '.control\necho NATIVE_STDERR_WITNESS > /dev/stderr\n.endc\n.end\n')
    return deck


def test_native_output_survives_interruption_before_result_collection(tmp_path, monkeypatch):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice required')
    deck = circuit(tmp_path)
    native_run = pst._docker
    native_which = shutil.which
    monkeypatch.setattr(shutil, 'which', lambda name: None if name == 'docker' else native_which(name))
    def interrupted(*args, **kwargs):
        result = native_run(*args, **kwargs)
        assert result.returncode == 0, result.stderr
        raise InterruptedError('consumer interrupted before collecting native output')
    monkeypatch.setattr(pst, '_docker', interrupted)
    with pytest.raises(InterruptedError):
        pst._simulate(deck, 'ngspice', 'native', tmp_path, [])
    transcripts = list(tmp_path.glob('*.log'))
    assert transcripts, 'native transcript lost before caller could collect it'
    text = '\n'.join(path.read_text() for path in transcripts)
    assert 'circuit: native transcript preservation' in text.lower()
    assert 'No. of Data Rows' in text
    assert 'NATIVE_STDERR_WITNESS' in text


def test_complete_native_output_and_history_are_still_available(tmp_path, monkeypatch):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice required')
    deck = circuit(tmp_path)
    native_which = shutil.which
    monkeypatch.setattr(shutil, 'which', lambda name: None if name == 'docker' else native_which(name))
    result = pst._simulate(deck, 'ngspice', 'native', tmp_path, [])
    assert result.returncode == 0 and result._vibeic_transient_complete
    assert not pst._ngspice_transient_aborted('ngspice', result)
    assert 'No. of Data Rows' in result.stdout + result.stderr
    assert 'NATIVE_STDERR_WITNESS' in result.stderr
    wave = pst.read_waveform(result._vibeic_wave_path, 'ngspice')
    assert {'in', 'out'} <= wave.keys()
    assert wave['out'][-1][0] == pytest.approx(10e-9)


def test_native_pipe_semantics_and_both_streams_are_preserved(tmp_path, monkeypatch):
    native_which = shutil.which
    monkeypatch.setattr(shutil, 'which', lambda name: None if name == 'docker' else native_which(name))
    script = ("import os\n"
              "os.write(1,b'original stdout\\r\\ncarriage\\rend\\n')\n"
              "os.write(2,b'earlier stderr\\n')\n"
              "with open('/dev/stderr','w') as observer: observer.write('original observer\\n')\n")
    argv = [sys.executable, '-c', script]
    reference = subprocess.run(argv, cwd=tmp_path, capture_output=True, text=True)
    result = pst._docker('native', tmp_path, [], argv, tmp_path)
    assert result.returncode == reference.returncode == 0
    assert result.stdout == reference.stdout == 'original stdout\ncarriage\nend\n'
    assert result.stderr == reference.stderr == 'earlier stderr\noriginal observer\n'
