"""Native output retention preserves every observed waveform and owner save-all."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import _plugin_tree  # noqa: F401
import path_spice_tool as PST


_MEASUREMENT = '.meas tran hidden_avg AVG v(mid) FROM=1n TO=2n\n'
_OBSERVERS = {
    'plain': '',
    'measure': _MEASUREMENT,
    'measure-long': _MEASUREMENT.replace('.meas ', '.measure '),
    'control': '.control\nrun\nmeas tran hidden_avg AVG v(mid) FROM=1n TO=2n\n.endc\n',
    'include': '.include "observer.inc"\n',
    'inc': '.inc "observer.inc"\n',
    'incl': '.incl "observer.inc"\n',
    'library': '.lib "observer.lib" section\n',
    'plot': '.plot tran v(mid)\n',
    'four': '.four 333333333 v(mid)\n',
    'probe': '.probe tran v(mid)\n',
    'save-hidden': '.save v(mid)\n',
    'save-internal-and-printed': '.save v(in) v(out) v(mid)\n',
    'save-all': '.save all\n',
    'two-print': '.print tran v(mid)\n',
    'inclu': '.inclu "observer.inc"\n',
    'includ': '.includ "observer.inc"\n',
    'libr': '.libr "observer.lib" section\n',
    'library-long': '.library "observer.lib" section\n',
    'continued-print': '+ v(mid)\n',
}


def _native_ascii_vectors(path):
    header, values = path.read_text().split('Values:\n', 1)
    count = int(re.search(r'No\. Variables:\s*(\d+)', header)[1])
    points = int(re.search(r'No\. Points:\s*(\d+)', header)[1])
    names = [line.split()[1] for line in header.split('Variables:\n', 1)[1].splitlines()
             if line.strip()]
    data = values.split()
    assert len(names) == count
    assert len(data) == points * (count + 1)
    return {name: tuple(data[point * (count + 1) + column + 1] for point in range(points))
            for column, name in enumerate(names)}


@pytest.mark.parametrize('observer', _OBSERVERS)
def test_original_native_observer_matrix(tmp_path, monkeypatch, observer):
    if not shutil.which('ngspice'):
        pytest.skip('Native ngspice is required')
    (tmp_path / 'observer.inc').write_text(_MEASUREMENT)
    (tmp_path / 'observer.lib').write_text('.lib section\n' + _MEASUREMENT + '.endl section\n')
    source = (
        'Independent original observer circuit\n'
        'Vin in 0 PULSE(0 1 0 50p 50p 1n 3n)\n'
        'R1 in mid 1000\nC1 mid 0 1p\nR2 mid out 1000\nC2 out 0 1p\n'
        '.tran 10p 3n\n.print tran v(in) v(out)\n' + _OBSERVERS[observer] + '.end\n')
    deck = tmp_path / 'case.sp'
    deck.write_text(source)
    captures = {}

    def audit(arm):
        return f'set filetype=ascii\nwrite {tmp_path / (arm + ".raw")}\n'

    def native(image, project, mounts, argv, cwd):
        generated = Path(argv[-1]).read_text()
        reference_wave = tmp_path / 'reference.wave'
        control = ('.control\nset wr_vecnames\nset wr_singlescale\nrun\n'
                   f'wrdata {reference_wave} v(in) v(out)\n' + audit('reference') + 'quit\n.endc\n')
        reference = re.sub(r'^\.end\s*$', lambda _: control + '.end', source, flags=re.M)
        candidate = generated.replace('quit\n', audit('candidate') + 'quit\n')
        for arm, text in [('reference', reference), ('candidate', candidate)]:
            path = tmp_path / (arm + '.sp')
            path.write_text(text)
            result = subprocess.run(['ngspice', '-b', str(path)], cwd=cwd,
                                    capture_output=True, text=True)
            transcript = result.stdout + result.stderr
            (tmp_path / (arm + '.log')).write_text(transcript)
            assert result.returncode == 0, transcript
            captures[arm] = (result, re.findall(r'^\s*hidden_avg\s*=\s*(\S+)', transcript, re.M),
                             _native_ascii_vectors(tmp_path / (arm + '.raw')))
        return captures['candidate'][0]

    monkeypatch.setattr(PST, '_docker', native)
    result = PST._simulate(deck, 'ngspice', 'native-fixture', tmp_path, [])
    baseline, original_measures, original_vectors = captures['reference']
    candidate, retained_measures, retained_vectors = captures['candidate']
    assert retained_measures == original_measures, candidate.stdout + candidate.stderr
    if observer in {'measure', 'measure-long', 'control', 'include', 'inc', 'incl',
                    'library', 'inclu', 'includ', 'libr', 'library-long'}:
        assert original_measures == ['3.12738e-01'], baseline.stdout + baseline.stderr
    required = set(retained_vectors) if observer == 'plain' else set(original_vectors)
    assert required <= original_vectors.keys()
    assert required <= retained_vectors.keys(), 'Original native stored vector disappeared'
    for name in required:
        assert retained_vectors[name] == original_vectors[name], name
    reference_wave = tmp_path / 'reference.wave'
    if reference_wave.is_file() and reference_wave.stat().st_size:
        assert result._vibeic_wave_path.read_bytes() == reference_wave.read_bytes()


@pytest.mark.parametrize('owner_save', ['', '.save all\n'])
def test_native_retention_preserves_observed_waveforms(tmp_path, monkeypatch, owner_save):
    if not shutil.which('ngspice'):
        pytest.skip('Native ngspice is required')
    (tmp_path / '.spiceinit').write_text(
        'set ngbehavior=hsa\nset skywaterpdk\nset num_threads=2\nset klu\n')
    nodes = r'v(in) v(out) v(xchain.n32) v(u_core\/a/CLK)'
    chain = ''.join(
        f'R{i} {"a" if i == 0 else f"n{i}"} '
        f'{"z" if i == 63 else f"n{i + 1}"} 100\n'
        f'C{i} {"z" if i == 63 else f"n{i + 1}"} 0 1f\n'
        for i in range(64))
    deck = tmp_path / 'path.sp'
    deck.write_text(
        'Native retention RC fixture\n'
        'Vdd vdd 0 1.8\nVin in 0 PULSE(0 1.8 0.5n 50p 50p 2n 5n)\n'
        'Xchain in out chain\nRalias out u_core\\/a/CLK 100\n'
        'Calias u_core\\/a/CLK 0 1f\nRload out 0 1meg\n'
        '.subckt chain a z\n' + chain + '.ends chain\n'
        '.tran 5p 10n\n.print tran ' + nodes + '\n' + owner_save + '.end\n')
    results = {}

    def native(image, project, mounts, argv, cwd):
        runnable = Path(argv[-1])
        generated = runnable.read_text()
        for arm, save_all in [('bounded', False), ('all', True)]:
            raw = tmp_path / f'{arm}.raw'
            wave = tmp_path / f'{arm}.wave'
            diagnostics = (
                f'write {raw}\n'
                'meas tran vo_avg avg v(out) from=5n to=10n\n'
                'meas tran vo_max max v(out) from=5n to=10n\n'
                'meas tran vo_rise when v(out)=0.9 rise=2\n')
            text = generated.replace(str(deck.with_suffix('.wave')), str(wave))
            text = text.replace('quit\n', diagnostics + 'quit\n')
            if save_all:
                text = text.replace('.control\n', '.save all\n.control\n')
            instrumented = tmp_path / f'{arm}.sp'
            instrumented.write_text(text)
            result = subprocess.run(['ngspice', '-b', str(instrumented)], cwd=cwd,
                                    capture_output=True, text=True)
            transcript = result.stdout + result.stderr
            assert result.returncode == 0, transcript
            assert not re.search(r'\b(?:warning|error)\b', transcript, re.I), transcript
            header = raw.read_bytes().split(b'Values:', 1)[0].split(b'Binary:', 1)[0]
            results[arm] = {
                'completed': result, 'wave': wave.read_bytes(),
                'vectors': int(re.search(rb'No\. Variables:\s*(\d+)', header)[1]),
                'points': int(re.search(rb'No\. Points:\s*(\d+)', header)[1]),
                'measures': dict(re.findall(r'^\s*(vo_(?:avg|max|rise))\s*=\s*(\S+)',
                                            transcript, re.M)),
            }
        return results['bounded']['completed']

    monkeypatch.setattr(PST, '_docker', native)
    PST._simulate(deck, 'ngspice', 'native-fixture', tmp_path, [], step_s=5e-12)
    bounded, all_vectors = results['bounded'], results['all']
    assert bounded['points'] == all_vectors['points'] == 2032
    assert bounded['wave'] == all_vectors['wave']
    assert bounded['measures'] == all_vectors['measures']
    assert set(bounded['measures']) == {'vo_avg', 'vo_max', 'vo_rise'}
    assert all_vectors['vectors'] == 70
    if owner_save:
        assert bounded['vectors'] == all_vectors['vectors']


def test_native_original_startup_observer_of_unprinted_node(tmp_path, monkeypatch):
    if not shutil.which('ngspice'):
        pytest.skip('Native ngspice is required')
    (tmp_path / '.spiceinit').write_text(
        'alias quit meas tran hidden_avg avg v(mid) from=1n to=2n\n')
    source = (
        'Closed RC circuit with startup observer\n'
        'Vin in 0 PULSE(0 1 0 50p 50p 1n 3n)\n'
        'R1 in mid 1000\nC1 mid 0 1p\nR2 mid out 1000\nC2 out 0 1p\n'
        '.tran 10p 3n\n.print tran v(in) v(out)\n.end\n')
    deck = tmp_path / 'startup.sp'
    deck.write_text(source)
    reference_wave = tmp_path / 'reference.wave'
    control = ('.control\nset wr_vecnames\nset wr_singlescale\nrun\n'
               f'wrdata {reference_wave} v(in) v(out)\nquit\n.endc\n')
    reference = tmp_path / 'reference.sp'
    reference.write_text(source.replace('.end\n', control + '.end\n'))
    original = subprocess.run(['ngspice', '-b', str(reference)], cwd=tmp_path,
                              capture_output=True, text=True)
    original_transcript = original.stdout + original.stderr
    (tmp_path / 'original.log').write_text(original_transcript)
    assert original.returncode == 0, original_transcript
    measures = re.findall(r'^\s*hidden_avg\s*=\s*(\S+)', original_transcript, re.M)
    assert measures, original_transcript

    def native(_image, _project, _mounts, argv, cwd):
        result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        (tmp_path / 'producer.log').write_text(result.stdout + result.stderr)
        return result

    monkeypatch.setattr(PST, '_docker', native)
    result = PST._simulate(deck, 'ngspice', 'native-fixture', tmp_path, [])
    transcript = result.stdout + result.stderr
    assert result.returncode == 0, transcript
    assert result._vibeic_transient_complete, transcript
    assert re.findall(r'^\s*hidden_avg\s*=\s*(\S+)', transcript, re.M) == measures, transcript
    assert result._vibeic_wave_path.read_bytes() == reference_wave.read_bytes()


@pytest.mark.parametrize('location', ['deck', 'include', 'library', 'control'])
def test_native_original_measurement_of_unprinted_node(tmp_path, monkeypatch, location):
    if not shutil.which('ngspice'):
        pytest.skip('Native ngspice is required')
    measurement = '.meas tran hidden_avg AVG v(mid) FROM=1n TO=2n\n'
    if location == 'include':
        (tmp_path / 'observe.inc').write_text(measurement)
        observer = '.include "observe.inc"\n'
    elif location == 'library':
        (tmp_path / 'observe.lib').write_text('.lib observation\n' + measurement + '.endl observation\n')
        observer = '.lib "observe.lib" observation\n'
    elif location == 'control':
        observer = '.control\nrun\n' + measurement[1:] + '.endc\n'
    else:
        observer = measurement
    deck = tmp_path / 'hidden.sp'
    deck.write_text('Original native hidden-node measurement\n'
                    'Vin in 0 PULSE(0 1 0 50p 50p 1n 3n)\n'
                    'R1 in mid 1000\nC1 mid 0 1p\nR2 mid out 1000\nC2 out 0 1p\n'
                    '.tran 10p 3n\n.print tran v(in) v(out)\n' + observer + '.end\n')

    def native(_image, _project, _mounts, argv, cwd):
        result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        (cwd / 'native-measurement.log').write_text(result.stdout + result.stderr)
        return result

    monkeypatch.setattr(PST, '_docker', native)
    result = PST._simulate(deck, 'ngspice', 'native-fixture', tmp_path, [])
    transcript = result.stdout + result.stderr
    assert result.returncode == 0, transcript
    assert re.search(r'^hidden_avg\s*=\s*[0-9.eE+-]+', transcript, re.M), transcript
    assert not re.search(r'no such vector|measure.*failed', transcript, re.I), transcript
