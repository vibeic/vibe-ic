"""PDK startup selection and native startup order on an independent RC fixture."""
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import _plugin_tree  # noqa: F401
import path_spice_tool as PST
from programs.tests._native_liberty_fixture import library as native_library


def model_fixture(tmp_path, selected):
    tech = tmp_path / selected / 'libs.tech/ngspice'
    tech.mkdir(parents=True)
    (tech / 'models.ngspice').write_text('.lib ss\n.model fixture_device d\n.endl ss\n')
    profile = (f'* synthetic PDK {selected}\nset ngbehavior=hsa\n'
               f'echo PDK_STARTUP_{selected}\n').encode()
    if selected != 'missing':
        (tech / 'spinit').write_bytes(profile)
    work = tmp_path / 'native_arm'
    work.mkdir(exist_ok=True)
    return tech, work, profile


@pytest.mark.parametrize('selected', ['A', 'B'])
def test_selected_pdk_startup_is_copied_without_rewriting(tmp_path, selected):
    tech, work, profile = model_fixture(tmp_path, selected)
    PST.model_file(tech, str(tech), 'ngspice', 'cells__ss_100C_1v60.lib',
                   {'fixture_device'}, 100, work / 'models_ngspice.sp')
    assert (work / '.spiceinit').read_bytes() == profile
    assert (tech / 'spinit').read_bytes() == profile


def test_missing_pdk_startup_removes_the_native_arms_previous_copy(tmp_path):
    tech, work, _ = model_fixture(tmp_path, 'missing')
    (work / '.spiceinit').write_text('echo PREVIOUS_PDK_STARTUP\n')
    other = tmp_path / 'other_work/.spiceinit'
    other.parent.mkdir()
    other.write_text('echo OTHER_WORK_STARTUP\n')
    PST.model_file(tech, str(tech), 'ngspice', 'cells__ss_100C_1v60.lib',
                   {'fixture_device'}, 100, work / 'models_ngspice.sp')
    assert not (work / '.spiceinit').exists()
    assert other.read_text() == 'echo OTHER_WORK_STARTUP\n'


@pytest.mark.parametrize('selected', ['A', 'B', 'missing'])
def test_native_system_and_selected_pdk_startup_precede_the_deck(tmp_path, monkeypatch, selected):
    if not shutil.which('ngspice'):
        pytest.skip('Native ngspice is required')
    tech, work, profile = model_fixture(tmp_path, selected)
    (work / '.spiceinit').write_text('echo PDK_STARTUP_STALE\n')
    PST.model_file(tech, str(tech), 'ngspice', 'cells__ss_100C_1v60.lib',
                   {'fixture_device'}, 100, work / 'models_ngspice.sp')
    system, fallback = tmp_path / 'system_startup', tmp_path / 'userinit_fallback'
    system.mkdir()
    fallback.mkdir()
    (system / 'spinit').write_text('echo SYSTEM_STARTUP_PRESERVED\n')
    (fallback / '.spiceinit').write_text('echo PDK_STARTUP_missing\n')
    # These test-only paths expose native lookup order. Production must leave
    # system initialization and HOME alone.
    environment = {**os.environ, 'SPICE_SCRIPTS': str(system),
                   'SPICE_USERINIT_DIR': str(fallback)}
    calls = []
    def native(image, project, mounts, argv, cwd, **kwargs):
        assert kwargs.get('env') is None
        calls.append(argv)
        completed = subprocess.run(argv, cwd=cwd, env=environment,
                                   capture_output=True, text=True)
        (work / 'native_startup.log').write_text(completed.stdout + '\n' + completed.stderr)
        return completed
    monkeypatch.setattr(PST, '_docker', native)
    deck = work / 'path_1.sp_1.sp'
    deck.write_text('PDK startup own RC\n.include "models_ngspice.sp"\n'
        'V1 source 0 pwl(0 0 1n 1)\nR1 source sink 1k\nC1 sink 0 1p\n'
        '.tran 1e-11 5e-9\n.print tran v(source) v(sink)\n.end\n')
    completed = PST._simulate(deck, 'ngspice', 'native-fixture', tmp_path, [], step_s=1e-11)
    transcript = completed.stdout + completed.stderr
    assert completed.returncode == 0, transcript
    system_at = transcript.index('SYSTEM_STARTUP_PRESERVED')
    selected_at = transcript.index('PDK_STARTUP_' + selected)
    deck_at = transcript.lower().index('circuit: pdk startup own rc')
    assert system_at < selected_at < deck_at
    assert 'PDK_STARTUP_STALE' not in transcript
    assert ('PDK_STARTUP_missing' in transcript) == (selected == 'missing')
    if selected != 'missing':
        assert (work / '.spiceinit').read_bytes() == profile
    waveform = PST.read_waveform(deck.with_suffix('.wave'), 'ngspice')
    assert waveform['sink'][-1][0] == pytest.approx(5e-9)
    assert waveform['sink'][-1][1] > .9
    assert calls == [['ngspice', '-b', str(deck.with_suffix('.run.sp'))]]


@pytest.mark.parametrize('provided', [False, True])
def test_grid_reference_receives_the_same_native_startup_before_transport(tmp_path, monkeypatch, provided):
    work, reference = tmp_path / 'arm', tmp_path / 'reference'
    work.mkdir()
    reference.mkdir()
    profile = b'echo PDK_REFERENCE_STARTUP\n'
    if provided:
        (work / '.spiceinit').write_bytes(profile)
    (reference / '.spiceinit').write_text('echo PREVIOUS_REFERENCE_STARTUP\n')
    liberty = ('library (fixture) {\noperating_conditions (typ) {}\n'
        'normalized_driver_waveform (rise) {}\n'
        'cell (BUF) { pin (A) { direction : input; }\n'
        'pin (Y) { direction : output; function : "A"; } } }\n')
    source = {'library': native_library(liberty), 'path': str(tmp_path / 'fixture.lib')}
    request = {'identity': {'fixture': 'startup-copy'}, 'cell': 'BUF',
               'toggle_pin': 'A', 'out_pin': 'Y', 'side_inputs': {},
               'input_transition': 'rise', 'transition': 'rise',
               'grid_input_slew_ns': .1, 'grid_output_load_pf': .01}
    arm = {'clock_periods_ns': [10], 'cells': {'path': str(work / 'cells.spice')},
           'models': {'path': str(work / 'models_ngspice.sp')},
           'power': 'VDD', 'ground': 'VSS', 'simulator': 'ngspice',
           'image': 'stopped-fixture', 'project': tmp_path, 'mounts': []}
    calls = []
    def stopped(image, project, mounts, argv, cwd):
        calls.append(argv[0])
        if provided:
            assert (reference / '.spiceinit').read_bytes() == profile
        else:
            assert not (reference / '.spiceinit').exists()
        return SimpleNamespace(returncode=1, stdout='SOURCE_FIXTURE_ONLY transport stopped', stderr='')
    monkeypatch.setattr(PST, '_docker', stopped)
    result = PST._native_grid_reference(arm, reference, source, request)
    assert result['status'] == 'NOT_MEASURED'
    assert calls == ['sta']
