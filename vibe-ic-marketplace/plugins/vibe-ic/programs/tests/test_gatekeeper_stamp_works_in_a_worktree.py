"""Landing from a worktree was impossible, and the failure named neither cause.

`gatekeeper-land.sh` writes the verified commit to a stamp; the pre-push hook
refuses a push to main whose stamp does not name the commit being pushed. Both
computed the path as `$(git rev-parse --show-toplevel)/.git/gatekeeper-stamp`.

In a WORKTREE `.git` is a FILE — a `gitdir:` pointer — so:

    writer   `git rev-parse HEAD > .../batch/.git/gatekeeper-stamp`
             -> bash: .../batch/.git/gatekeeper-stamp: Not a directory
             -> no stamp, and the landing script had already printed
                "=== ALL GATES PASS — stamped <sha> ==="
    reader   `[ ! -f "$REPO_ROOT/.git/gatekeeper-stamp" ]` -> true
             -> "the full suites have not been run for this commit"

Every gate had passed. The message said they had not been run. The two halves
agreed on a broken path, so neither could see the other's problem, and the one
observable symptom — a redirect error on stderr — appeared AFTER the success
line.

MEASURED in the worktree that found it:

    old expression   write fails "Not a directory"   stamp present: NO
    new expression   write succeeds                  stamp present: yes, == HEAD

`--absolute-git-dir` is PER-WORKTREE (.git/worktrees/<name>), which is what this
stamp must be: two worktrees at different commits must not share one, or a gate
run in one would authorise a push from the other. In the main checkout it
resolves to the same `.git` as before, so the previously-working case is
unchanged.
"""
from __future__ import annotations

import pathlib
import re

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _progress_run as _pr  # noqa: E402

_PROGRAMS = pathlib.Path(__file__).resolve().parents[1]
_REPO = _PROGRAMS.parents[3]
_LAND = _REPO / "tools/gatekeeper-land.sh"
_HOOK = _REPO / "tools/git-hooks/pre-push"

_EXPR = "git rev-parse --absolute-git-dir"


def _bodies():
    out = []
    for p in (_LAND, _HOOK):
        src = p.read_text(encoding="utf-8")
        out.append((p.name, "\n".join(l for l in src.splitlines()
                                      if not l.lstrip().startswith("#"))))
    return out


def test_it_resolves_to_a_real_directory_here(tmp_path):
    """RUN, not read: whatever this repo is checked out as — main clone or
    worktree — the expression must name a directory that can be written."""
    d = _pr.run(["git", "-C", str(_REPO), "rev-parse",
                        "--absolute-git-dir"],
                       capture_output=True, text=True)
    assert d.returncode == 0, d.stderr
    p = pathlib.Path(d.stdout.strip())
    assert p.is_dir(), f"{p} is not a directory"


def test_a_worktree_gets_its_own_stamp_not_a_shared_one():
    """Per-worktree is the point, not an accident of the expression: a shared
    stamp would let a gate run in one worktree authorise a push of a DIFFERENT
    commit from another."""
    def _rp(flag):
        out = _pr.run(["git", "-C", str(_REPO), "rev-parse", flag],
                             capture_output=True, text=True).stdout.strip()
        # RESOLVE BOTH. `--git-common-dir` answers RELATIVE (".git") in a main
        # checkout while `--absolute-git-dir` is absolute, so comparing the raw
        # strings says "these differ" about one directory — and this test then
        # asserted the main checkout was a worktree. Measured: it failed in the
        # main checkout while passing in every worktree, which is the one place
        # a stamp test must not be wrong.
        return (_REPO / out).resolve()

    common, own = _rp("--git-common-dir"), _rp("--absolute-git-dir")
    if own == common:
        return                      # main checkout: they coincide, by design
    assert "worktrees" in own.as_posix(), own


