"""W5/15.5ic -- the pad-ring audit asks the container the run's tools use.

THE DEFECT. `phase3_one_shot_runner` passes `--pdk-root` naming a path that
resolves INSIDE the EDA container. Every PDK question in `_pad_ring` was asked of
the HOST, so on a host without that PDK the tree list came back empty,
`IoLibrary.resolved` was False, and `pad_ring_check` refused

    PADRING_MASTERS_UNCORROBORATED -- "no PDK IO cell library resolved, so no
    declared master could be shown to be a PDK cell rather than a drawn shape"

about a run whose own in-container command had returned rc 0. The claim the step
exists to make was reported unverifiable because the audit looked in the wrong
filesystem.

THE SEAM is `_pdk_layer_authority._query`, this tree's one answer to "ask the PDK
where the run's tools are": `reader=None` selects `EDA_CONTAINER` when phase 3
published one and falls back to the local filesystem when it did not, and an
unreachable SELECTED container raises OSError instead of answering "absent".
That last property is the point -- absent is exactly what the old code reported
about a library that was simply somewhere else.
"""
import os
import sys
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
if str(PROGRAMS) not in sys.path:
    sys.path.insert(0, str(PROGRAMS))

import _pad_ring as PR                                  # noqa: E402

_ROOT = "/pdks-that-exist-only-in-the-image"
_TREE = "gf180mcuD"                                     # an OPEN PDK


class _ImageReader:
    """A filesystem that exists only inside the container, as a dict of paths."""

    def __init__(self, files):
        self.files = dict(files)
        self.dirs = set()
        for f in self.files:
            parts = Path(f).parts
            for i in range(1, len(parts)):
                self.dirs.add(str(Path(*parts[:i])))
        self.asked = []

    def is_dir(self, path):
        self.asked.append(("is_dir", str(path)))
        return str(path) in self.dirs

    def is_file(self, path):
        self.asked.append(("is_file", str(path)))
        return str(path) in self.files

    def glob(self, root, pattern):
        self.asked.append(("glob", f"{root}/{pattern}"))
        import fnmatch
        names = set(self.files) | self.dirs
        return sorted(n for n in names
                      if str(Path(n).parent) == str(root)
                      and fnmatch.fnmatch(Path(n).name, pattern))

def _native_lefs(tmp_path):
    directory = tmp_path / _TREE / "libs.ref" / "gf180mcu_fd_io" / "lef"
    directory.mkdir(parents=True)
    lef = directory / "io.lef"
    lef.write_text("VERSION 5.8 ;\nUNITS\n DATABASE MICRONS 1000 ;\n"
                   "END UNITS\nMACRO PADX\n CLASS PAD ;\n"
                   " SIZE 75.0 BY 260.0 ;\nEND PADX\n")
    return PR.discover_io_lefs(str(tmp_path), _TREE)


# -- DIRECTION 1: the host does not have it, and says so honestly -------------
def test_a_host_without_the_pdk_resolves_nothing(monkeypatch, tmp_path):
    """Unchanged behaviour, and it must stay unchanged: with no container
    published and no PDK on disk, NOT RESOLVED is the honest answer."""
    monkeypatch.delenv("EDA_CONTAINER", raising=False)
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    assert PR._pdk_trees(_ROOT, _TREE) == []
    assert PR.discover_io_lefs(_ROOT, _TREE) == []
    assert PR.IoLibrary(PR.discover_io_lefs(_ROOT, _TREE)).resolved is False


def test_a_host_that_does_have_the_pdk_still_reads_it(monkeypatch, tmp_path):
    """The local path is not broken by routing through the seam."""
    monkeypatch.delenv("EDA_CONTAINER", raising=False)
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    lef = tmp_path / _TREE / "libs.ref" / "gf180mcu_fd_io" / "lef"
    lef.mkdir(parents=True)
    (lef / "io.lef").write_text(
        "MACRO PADX\n  CLASS PAD ;\n  SIZE 75.0 BY 260.0 ;\nEND PADX\n")
    assert [p.name for p in PR._pdk_trees(str(tmp_path), _TREE)] == [_TREE]
    assert [p.name for p in PR.discover_io_lefs(str(tmp_path), _TREE)] == ["io.lef"]


# -- DIRECTION 2: the container has it, and the audit finds it there ----------
def test_the_container_pdk_is_found_through_the_reader(tmp_path):
    expected = _native_lefs(tmp_path)
    reader = _ImageReader({str(expected[0]): expected[0].read_text()})
    assert PR._pdk_trees(str(tmp_path), _TREE, reader=reader) == [tmp_path / _TREE]
    lefs = PR.discover_io_lefs(str(tmp_path), _TREE, reader=reader)
    assert lefs == expected
    assert PR.IoLibrary(lefs).resolved is True
    assert any(op == "glob" for op, _ in reader.asked), reader.asked


def test_the_masters_come_back_from_the_container_copy(tmp_path):
    lib = PR.IoLibrary(_native_lefs(tmp_path))
    assert "PADX" in lib.masters, sorted(lib.masters)
    assert lib.unread_lefs == [], lib.unread_lefs


def test_a_found_but_unreadable_lef_is_recorded_not_swallowed(tmp_path):
    """The other half of the same defect: `except OSError: continue` made a LEF
    that was FOUND and not READ indistinguishable from a PDK that ships none.
    The path is kept, so `resolved` False can be told from `resolved` False."""
    lefs = _native_lefs(tmp_path)
    assert lefs, "the LEF must still be FOUND"
    lefs[0].unlink()
    lib = PR.IoLibrary(lefs)
    assert lib.resolved is False
    assert [str(q) for q in lib.unread_lefs] == [str(lefs[0])], (
        "a found-but-unread LEF must be named, not counted as absent")


# -- DIRECTION 3: selected-but-unreachable is an UNKNOWN, never an absence ----
def test_an_unreachable_selected_container_raises_rather_than_reporting_absence(
        monkeypatch):
    """The property the whole change turns on. If this returned [], the audit
    would once again refuse PADRING_MASTERS_UNCORROBORATED -- a statement about
    the PDK -- on the strength of a docker failure."""
    monkeypatch.setenv("EDA_CONTAINER", "no-such-container-w5-15-5ic")
    with pytest.raises(OSError) as exc:
        PR._pdk_trees(_ROOT, _TREE)
    assert "no-such-container-w5-15-5ic" in str(exc.value)


def test_selected_container_pdk_is_read_by_native_lef_reader(monkeypatch):
    container = os.environ.get("VIBEIC_TEST_EDA_CONTAINER")
    root = os.environ.get("VIBEIC_TEST_PDK_ROOT")
    if not container or not root:
        pytest.skip("requires a selected EDA container with an image-only PDK")
    assert not Path(root).exists()
    monkeypatch.setenv("EDA_CONTAINER", container)
    lefs = PR.discover_io_lefs(root, _TREE)
    assert lefs
    import _container_exec as cex
    import subprocess
    code = ("import sys; sys.path.insert(0,sys.argv[1]); import _pad_ring as p; "
            "lib=p.IoLibrary([__import__('pathlib').Path(x) for x in sys.argv[2:]]); "
            "assert lib.resolved and not lib.unread_lefs")
    result = subprocess.run(cex.docker_exec_argv(
        container, "python3", "-c", code, str(PROGRAMS), *map(str, lefs)),
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
