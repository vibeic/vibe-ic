from pathlib import Path
from types import SimpleNamespace
import subprocess
import shutil
import pytest
import path_spice_tool as p


def test_native_retry_is_isolated_and_keeps_requested_transient(tmp_path, monkeypatch):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice is required')
    startup = tmp_path / '.spiceinit'
    profile = 'set ngbehavior=hsa\noption klu             ; select KLU\n'
    startup.write_text(profile)
    (tmp_path / 'local.inc').write_text('R1 in out 1000\nC1 out 0 100f\n')
    deck = tmp_path / 'path_1.sp_1.sp'
    deck.write_text('Sparse retry native\n.include "local.inc"\n'
                    'Vin in 0 PULSE(0 1 1n 100p 100p 2n 10n)\n'
                    '.tran 10p 10n\n.print tran v(in) v(out)\n.end\n')
    attempts = []
    def native(_image, _project, _mounts, argv, cwd):
        attempts.append((argv, cwd))
        if len(attempts) == 1:
            deck.with_suffix('.wave').write_text('partial first waveform\n')
            return SimpleNamespace(returncode=0, stdout='', stderr='tran simulation(s) aborted')
        assert cwd != tmp_path
        assert 'option klu' not in (cwd / '.spiceinit').read_text()
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    monkeypatch.setattr(p, '_docker', native)
    result = p._simulate(deck, 'ngspice', 'native', tmp_path, [], step_s=1e-11)
    assert len(attempts) == 2 and startup.read_text() == profile
    assert result.returncode == 0 and result._vibeic_transient_complete
    assert not p._ngspice_transient_aborted('ngspice', result)
    assert (attempts[1][1] / 'klu.wave').read_text() == 'partial first waveform\n'
    assert 'tran simulation(s) aborted' in (attempts[1][1] / 'klu.log').read_text()
    assert (attempts[1][1] / 'sparse.log').is_file()
    assert '10n' in Path(attempts[1][0][-1]).read_text()


def test_abort_without_explicit_klu_does_not_retry(tmp_path, monkeypatch):
    (tmp_path / '.spiceinit').write_text('set ngbehavior=hsa\n')
    deck = tmp_path / 'path.sp'
    deck.write_text('no retry\n.tran 10p 10n\n.print tran v(in)\n.end\n')
    calls = []
    def fail(*args):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='', stderr='tran simulation(s) aborted')
    monkeypatch.setattr(p, '_docker', fail)
    result = p._simulate(deck, 'ngspice', 'native', tmp_path, [], step_s=1e-11)
    assert len(calls) == 1 and p._ngspice_transient_aborted('ngspice', result)
