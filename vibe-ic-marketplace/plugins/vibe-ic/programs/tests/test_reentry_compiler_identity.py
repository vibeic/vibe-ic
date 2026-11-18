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
                                 'user-target', 'shadow', 'broken', 'loop', 'legacy',
                                 'relative-root', 'absolute-bench-cwd', 'empty-root'])
def test_compiler_path_components(tmp_path, monkeypatch, case):
    # A stat view permits independent controls on ownership and directory mode
    # without asking developers or the stock queue runner to modify system paths.
    real_tool = shutil.which('iverilog')
    candidate = tmp_path / 'candidate.sv'
    candidate.write_text(PUBLIC_FIXED)
    project, run = Path('/usr/bin/project'), Path('/usr/bin/run')
    root = dict(project=project, run=run, tmp=Path('/tmp'), home=Path('/usr/bin/home')).get(case, Path('/usr/bin'))
    launcher = root / 'iverilog'
    if case == 'empty-root':
        launcher = Path('/iverilog')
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
            return SimpleNamespace(st_mode=mode, st_uid=owner, st_dev=1, st_ino=42)
        return original_lstat(p)
    monkeypatch.setattr(Path, 'lstat', lstat)
    monkeypatch.setattr(Path, 'readlink', lambda p: launcher if case == 'loop' else target)
    if case == 'home':
        monkeypatch.setenv('HOME', str(root))
    monkeypatch.setenv('PATH', str(launcher.parent) + (os.pathsep + str(Path(real_tool).parent) if case == 'shadow' and real_tool else ''))
    if case in {'relative-root', 'empty-root'}:
        monkeypatch.chdir('/')
        monkeypatch.setenv('PATH', 'usr/bin' if case == 'relative-root' else '')
    elif case == 'absolute-bench-cwd':
        monkeypatch.chdir(root)
    if case in {'legacy', 'absolute-bench-cwd', 'relative-root', 'empty-root'}:
        monkeypatch.setattr(rc.os, 'access', lambda *_args, **_kwargs: True)
        original_stat = Path.stat
        monkeypatch.setattr(Path, 'stat', lambda p, **kw:
                            lstat(p) if p == launcher else original_stat(p, **kw))
        realpath = os.path.realpath
        monkeypatch.setattr(os.path, 'realpath', lambda p, **kw:
                            str(launcher) if Path(p) == launcher else realpath(p, **kw))
    if case in {'legacy', 'absolute-bench-cwd'}:
        assert rc._matrix_compiler(project, run) == str(launcher)
    else:
        with pytest.raises((OSError, ValueError)):
            rc._matrix_compiler(project, run)


def test_slash_target_requires_kernel_lookup(tmp_path, monkeypatch):
    executable = tmp_path / 'tool'
    executable.write_text('#!/bin/sh\nexit 0\n')
    executable.chmod(0o755)
    launcher = tmp_path / 'iverilog'
    launcher.symlink_to(str(executable) + '/')
    # Let the actual kernel enforce the link syntax. Model only the protected
    # ownership/mode view so the unit can run in ordinary pytest scratch.
    original_lstat = Path.lstat

    def protected_view(path):
        info = original_lstat(path)
        return SimpleNamespace(st_mode=info.st_mode & ~0o022, st_uid=0,
                               st_dev=info.st_dev, st_ino=info.st_ino)

    monkeypatch.setattr(Path, 'lstat', protected_view)
    with pytest.raises(OSError):
        rc._protected_compiler(launcher, ())


@pytest.mark.parametrize('failure', ['exec-only', 'launch-error'])
def test_compiler_io_failure_is_structured(tmp_path, monkeypatch, failure):
    candidate = tmp_path / 'candidate.sv'
    candidate.write_text(PUBLIC_FIXED)
    compiler = tmp_path / 'iverilog'
    compiler.write_text('not an executable format\n')
    compiler.chmod(0o111 if failure == 'exec-only' else 0o755)
    monkeypatch.setattr(rc, '_matrix_compiler', lambda *roots: str(compiler))
    if failure == 'exec-only':
        read_bytes = Path.read_bytes

        def denied_read(path):
            if path == compiler:
                raise PermissionError('compiler cannot be read')
            return read_bytes(path)

        monkeypatch.setattr(Path, 'read_bytes', denied_read)
    result = rc.run_elaboration_matrix(candidate, 'public_mode_fixture',
        _matrix_decl(PUBLIC_FIXED, PUBLIC_FIXED), original_source=PUBLIC_FIXED)
    assert result['verdict'] == 'REFUSED'
    assert [row['code'] for row in result['findings']] == ['COMPILER_IDENTITY_UNTRUSTED']
    assert result['configurations'] == []


def test_missing_compiler_does_not_measure(tmp_path, monkeypatch):
    monkeypatch.setenv('PATH', str(tmp_path))
    candidate = tmp_path / 'candidate.sv'
    candidate.write_text(PUBLIC_FIXED)
    result = rc.run_elaboration_matrix(candidate, 'public_mode_fixture',
        _matrix_decl(PUBLIC_FIXED, PUBLIC_FIXED), original_source=PUBLIC_FIXED)
    assert result['verdict'] == 'NOT_MEASURED'
    assert any(row['code'] == 'TOOL_UNAVAILABLE' for row in result['findings'])
