from pathlib import Path
from types import SimpleNamespace
import shutil
import subprocess

import pytest
import path_spice_tool as native

HINT = '* optran 0 0 0 100p 2n 0 ; selected PDK method\n'
FAIL = 'Operating point could not be simulated successfully.'
DECK = ('native retry\n.include "local.inc"\n'
        'Vin in 0 PULSE(0 1 1n 100p 100p 2n 10n)\n'
        '.tran 10p 10n\n.print tran v(in) v(out)\n.end\n')


def fixture(tmp_path):
    deck = tmp_path / 'path.sp'
    deck.write_text(DECK)
    (tmp_path / 'local.inc').write_text('R1 in out 1000\nC1 out 0 100f\n')
    (tmp_path / '.spiceinit').write_text(HINT)
    return deck


@pytest.mark.parametrize('existing', [False, True])
def test_reserved_output_retry_runs_native_and_returns_owned_complete_wave(tmp_path, monkeypatch, existing):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice required')
    deck = fixture(tmp_path)
    profile = HINT + 'source local-startup\n'
    (tmp_path / '.spiceinit').write_text(profile)
    (tmp_path / 'local-startup').write_text('* startup fixture\n.control\necho PDK_PROFILE_LOADED\n.endc\n.end\n')
    prior = deck.with_suffix('.wave')
    if existing:
        prior.write_text('prior data\n')
    calls = []
    def run(_image, _project, _mounts, argv, cwd):
        calls.append((argv, cwd))
        if len(calls) == 1:
            return SimpleNamespace(returncode=0, stdout='', stderr=FAIL)
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    monkeypatch.setattr(native, '_docker', run)
    result = native._simulate(deck, 'ngspice', 'native', tmp_path, [], 1e-11)
    assert len(calls) == 2
    assert calls[1][1] == tmp_path
    retry = result._vibeic_optran_retry
    assert result.returncode == 0 and result._vibeic_transient_complete
    assert 'pdk_profile_loaded' in result.stdout.lower()
    assert result._vibeic_wave_path.is_file() and result._vibeic_wave_path.stat().st_size > 0
    assert result._vibeic_wave_path != Path(retry['first_wave'])
    first_wave = Path(retry['first_wave'])
    assert not first_wave.exists() or first_wave.read_text() == ''
    assert FAIL in Path(retry['first_log']).read_text()
    assert 'optran 0 0 0 100p 2n 0' in Path(retry['retry_script']).read_text()
    assert '.tran 10p 10n' in Path(retry['retry_script']).read_text()
    assert (tmp_path / '.spiceinit').read_text() == profile
    if existing:
        assert prior.read_text() == 'prior data\n'


@pytest.mark.parametrize('profile,error,partial', [
    ('', FAIL, False), (HINT + '* optran 0 0 0 50p 1n 0\n', FAIL, False),
    ('* optran 0 0 0 1e+ 2n 0\n', FAIL, False),
    (HINT, 'unrelated failure', False), (HINT, FAIL, True),
])
def test_only_empty_op_failure_with_unique_hint_retries(tmp_path, monkeypatch, profile, error, partial):
    deck = fixture(tmp_path)
    (tmp_path / '.spiceinit').write_text(profile)
    calls = []
    def run(_image, _project, _mounts, argv, cwd):
        calls.append(argv)
        if partial:
            deck.with_suffix('.wave').write_text('partial waveform\n')
        return SimpleNamespace(returncode=0, stdout='', stderr=error)
    monkeypatch.setattr(native, '_docker', run)
    result = native._simulate(deck, 'ngspice', 'native', tmp_path, [], 1e-11)
    assert len(calls) == 1 and not result._vibeic_transient_complete
    assert not hasattr(result, '_vibeic_optran_retry')


def test_failed_retry_is_not_reported_complete(tmp_path, monkeypatch):
    deck = fixture(tmp_path)
    calls = []
    def run(*args):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='', stderr=FAIL)
    monkeypatch.setattr(native, '_docker', run)
    result = native._simulate(deck, 'ngspice', 'native', tmp_path, [], 1e-11)
    assert len(calls) == 2 and not result._vibeic_transient_complete
    assert not result._vibeic_wave_path.is_file()


def test_op_retry_abort_still_uses_existing_sparse_fallback(tmp_path, monkeypatch):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice required')
    deck = fixture(tmp_path)
    (tmp_path / '.spiceinit').write_text(HINT + 'option klu\n')
    calls = []
    def run(_image, _project, _mounts, argv, cwd):
        calls.append((argv, cwd))
        if len(calls) == 1:
            return SimpleNamespace(returncode=0, stdout='', stderr=FAIL + '\ntran simulation(s) aborted')
        if len(calls) == 2:
            return SimpleNamespace(returncode=0, stdout='', stderr='tran simulation(s) aborted')
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    monkeypatch.setattr(native, '_docker', run)
    result = native._simulate(deck, 'ngspice', 'native', tmp_path, [], 1e-11)
    assert len(calls) == 3 and result.returncode == 0 and result._vibeic_transient_complete
    assert result._vibeic_wave_path.is_file()
    assert 'optran' in result._vibeic_optran_retry
    assert Path(result._vibeic_sparse_retry['retry_log']).is_file()
    assert 'tran simulation(s) aborted' in Path(result._vibeic_optran_retry['retry_log']).read_text()
