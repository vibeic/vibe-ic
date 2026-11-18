"""Compiler provenance is checked before executing an elaboration matrix."""
import os
from pathlib import Path
import shutil
import stat
from types import SimpleNamespace

import pytest

import rtl_repair_contract as rc
import test_program_reentry as fx
from test_issue2852_2853_source_bound_repair import PUBLIC_FIXED, _matrix_decl


def test_stock_compiler_promotes_first_reentry(tmp_path, monkeypatch):
    fx._rt_pair.assume_matching_runtime_pair(monkeypatch)
    monkeypatch.setenv('VIBEIC_CHALLENGE_BACKEND', 'host')
    # An already-authored candidate has a native top binding. Materialize it
    # with the real Step 2 owner before the historical task fingerprints L-docs.
    create_project = fx.fx._project

    def project_with_top(root):
        project = create_project(root)
        seeded = root / 'native-top-seed'
        shutil.copytree(project, seeded)
        runner = Path(fx.bd.__file__).with_name('vibe_ic_one_shot_runner.py')
        argv = fx.bd._solver_argv(runner, seeded, '2', '2', 'ip', 'original', 'rtl')
        outcome = fx.bd._RunnerBudget(1, 1, 1).run(argv)
        assert outcome.rc == 0 and not outcome.error, (outcome.stdout, outcome.stderr)
        relative = Path('phase1/generated_docs/L9_INTEGRATION_SPEC.json')
        shutil.copyfile(seeded / relative, project / relative)
        return project

    monkeypatch.setattr(fx.fx, '_project', project_with_top)
    run, prior, signed, signature, record = fx._stuck(tmp_path, monkeypatch)
    monkeypatch.undo()
    fx._rt_pair.assume_matching_runtime_pair(monkeypatch)
    monkeypatch.setenv('VIBEIC_CHALLENGE_BACKEND', 'host')
    path, _ = fx._request(run, prior, signed)
    assert fx._resume(run, path) == 2
    current, = fx.bd._read_jsonl(run / fx.bd._REVIEW_WORKLIST)
    promotion = current.get('program_regate') or {}
    assert promotion.get('status') == 'FRESH_REVIEW_REQUIRED'
    assert current['review_path'] != prior['review_path']
    assert (Path(promotion['archive_path']) / 'complete.json').is_file()
    assert record.read_bytes() == signature
    assert not Path(current['response_path']).exists()


@pytest.mark.parametrize('case', ['project', 'run', 'tmp', 'home', 'writable-dir',
                                 'user-target', 'shadow', 'broken', 'loop', 'legacy'])
def test_compiler_path_components(tmp_path, monkeypatch, case):
    # A stat view permits independent controls on ownership and directory mode
    # without asking developers or the stock queue runner to modify system paths.
    real_tool = shutil.which('iverilog')
    candidate = tmp_path / 'candidate.sv'
    candidate.write_text(PUBLIC_FIXED)
    project, run = Path('/usr/bin/project'), Path('/usr/bin/run')
    root = dict(project=project, run=run, tmp=Path('/tmp'), home=Path('/usr/bin/home')).get(case, Path('/usr/bin'))
    launcher = root / 'iverilog'
    target = Path('/usr/bin/target')
    if case in {'writable-dir', 'shadow'}:
        launcher = root / 'bin' / 'iverilog'
    link = case in {'user-target', 'broken', 'loop'}
    original_lstat = Path.lstat
    def lstat(p):
        if case == 'broken' and p == target:
            raise FileNotFoundError(p)
        if p in (launcher, target, *launcher.parents):
            owner = 1000 if ((case == 'user-target' and p == target)
                             or (case == 'shadow' and p == launcher.parent)) else 0
            mode = (stat.S_IFLNK | 0o777 if p == launcher and link else
                    stat.S_IFREG | 0o755 if p in (launcher, target) else
                    stat.S_IFDIR | (0o775 if case == 'writable-dir' and p == launcher.parent else 0o755))
            return SimpleNamespace(st_mode=mode, st_uid=owner)
        return original_lstat(p)
    monkeypatch.setattr(Path, 'lstat', lstat)
    monkeypatch.setattr(Path, 'readlink', lambda p: launcher if case == 'loop' else target)
    if case == 'home':
        monkeypatch.setenv('HOME', str(root))
    monkeypatch.setenv('PATH', str(launcher.parent) + (os.pathsep + str(Path(real_tool).parent) if case == 'shadow' and real_tool else ''))
    # Drive the new lookup; real end-to-end native invocation is tested above.
    if case == 'legacy':
        monkeypatch.setattr(rc.os, 'access', lambda *_args, **_kwargs: True)
        assert rc._matrix_compiler(project, run) == str(launcher)
    else:
        with pytest.raises((OSError, ValueError)):
            rc._matrix_compiler(project, run)


def test_missing_compiler_does_not_measure(tmp_path, monkeypatch):
    monkeypatch.setenv('PATH', str(tmp_path))
    candidate = tmp_path / 'candidate.sv'
    candidate.write_text(PUBLIC_FIXED)
    result = rc.run_elaboration_matrix(candidate, 'public_mode_fixture',
        _matrix_decl(PUBLIC_FIXED, PUBLIC_FIXED), original_source=PUBLIC_FIXED)
    assert result['verdict'] == 'NOT_MEASURED'
    assert any(row['code'] == 'TOOL_UNAVAILABLE' for row in result['findings'])
