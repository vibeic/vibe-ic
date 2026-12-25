"""Native mount namespace semantics; neutral paths only."""
from pathlib import Path
import _designs_root as dr


def test_longest_destination_shadows_the_requested_host_file(tmp_path):
    original = tmp_path / "orig"
    alternate = tmp_path / "alt"
    mounts = [(original, "/container"), (alternate, "/container/rtl")]
    requested = original / "rtl" / "unit.sv"
    got = dr.translate(requested, mounts=mounts)
    assert not got.ok and "effective bind mount" in got.detail
    assert dr.container_host_spelling("/container/rtl/unit.sv", mounts=mounts).path == str(alternate / "unit.sv")


def test_match_nested_mount_and_nested_source_alias(tmp_path):
    original = tmp_path / "orig"
    nested = original / "rtl"
    for destination in ("/container/rtl", "/independent"):
        mounts = [(original, "/container"), (nested, destination)]
        assert dr.translate(original, mounts=mounts, directory=True).path == "/container"
        assert dr.translate(nested / "unit.sv", mounts=mounts).path == destination + "/unit.sv"


def test_scope_with_alternate_include_or_import_under_mapped_directory(tmp_path):
    original = tmp_path / "orig"
    alternate = tmp_path / "alt"
    mounts = [(original, "/container"), (alternate, "/container/local.svh")]
    assert dr.translate(original, mounts=mounts).ok  # the directory itself maps correctly
    got = dr.translate(original, mounts=mounts, directory=True)
    assert not got.ok and "nested bind mount" in got.detail


def test_equal_destination_conflict_is_not_a_guess(tmp_path):
    original = tmp_path / "orig"
    alternate = tmp_path / "alt"
    mounts = [(original, "/container"), (alternate, "/container")]
    assert not dr.translate(original / "unit.sv", mounts=mounts).ok
    assert not dr.container_host_spelling("/container/unit.sv", mounts=mounts).ok


def test_known_container_path_never_prefers_source_prefix(tmp_path):
    original, separate = tmp_path / "orig", tmp_path / "other"
    mounts = [(original, str(separate)), (separate, "/elsewhere")]
    assert dr.container_host_spelling(separate / "unit.sv", mounts=mounts).path == str(original / "unit.sv")


def test_canonical_host_symlink_maps_without_guessing_container_symlink(tmp_path):
    original = tmp_path / "orig"
    original.mkdir()
    physical = original / "unit.sv"
    physical.touch()
    alias = tmp_path / "link.sv"
    alias.symlink_to(physical)
    assert dr.translate(alias, mounts=[(original, "/container")]).path == "/container/unit.sv"
    alternate = tmp_path / "alt"
    alternate.mkdir()
    (alternate / "unit.sv").symlink_to(physical)
    mounts = [(original, "/container"), (alternate, "/container/unitdir")]
    assert dr.container_host_spelling("/container/unitdir/unit.sv", mounts=mounts).path == str(alternate / "unit.sv")


def test_explicit_destination_with_measured_conflict_is_refused(tmp_path):
    original, alternate = tmp_path / "orig", tmp_path / "alt"
    assert not dr.translate(original / "unit.sv", root=original,
                            explicit_container_root="/container",
                            mounts=[(alternate, "/container")]).ok


def test_predictable_unknown_and_non_normalized_container_paths(tmp_path):
    mounts = [(tmp_path, "/container")]
    assert not dr.translate(tmp_path.parent / "unrelated", mounts=mounts).ok
    assert not dr.container_host_spelling("/elsewhere/unit.sv", mounts=mounts).ok
    assert not dr.container_host_spelling("/container/../unit.sv", mounts=mounts).ok


def test_known_relative_support_link_checks_native_namespace(tmp_path, monkeypatch):
    import subprocess
    import _container_exec
    root = tmp_path / "root"
    root.mkdir()
    real = root / "real.svh"
    real.touch()
    link = root / "local.svh"
    link.symlink_to(real.name)
    calls = []
    monkeypatch.setattr(_container_exec, "docker_exec_argv", lambda _, *args: list(args))
    def readlink(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "/container/real.svh\n", "")
    monkeypatch.setattr(dr.subprocess, "run", readlink)
    assert dr.relative_support_path(link, "native", mounts=[(root, "/container")]).ok
    assert calls == [["readlink", "-f", "--", "/container/local.svh"]]


def test_absolute_link_with_different_container_target_is_unmapped(tmp_path, monkeypatch):
    import subprocess
    import _container_exec
    root, target, substitute = (tmp_path / n for n in ("root", "target", "substitute"))
    for p in (root, target, substitute):
        p.mkdir()
    real = target / "real.svh"
    real.touch()
    (substitute / "real.svh").touch()
    link = root / "local.svh"
    link.symlink_to(real)
    mounts = [(root, "/container"), (target, "/real"), (substitute, str(target))]
    monkeypatch.setattr(_container_exec, "docker_exec_argv", lambda _, *args: list(args))
    monkeypatch.setattr(dr.subprocess, "run", lambda argv, **_: subprocess.CompletedProcess(argv, 0, str(real) + "\n", ""))
    got = dr.relative_support_path(link, "native", mounts=mounts)
    assert not got.ok and "does not resolve" in got.detail


def test_relative_directory_link_inside_enumerated_support(tmp_path, monkeypatch):
    import subprocess
    import _container_exec
    root = tmp_path / "rtl"
    actual = root / "actual"
    actual.mkdir(parents=True)
    (actual / "defs.svh").touch()
    link = root / "inc"
    link.symlink_to(actual.name, target_is_directory=True)
    monkeypatch.setattr(_container_exec, "docker_exec_argv", lambda _, *args: list(args))
    monkeypatch.setattr(dr.subprocess, "run", lambda argv, **_: subprocess.CompletedProcess(argv, 0, "/container/actual\n", ""))
    assert dr.relative_support_path(link, "native", mounts=[(root, "/container")], support_root=root).ok


def test_directory_link_outside_enumerated_tree_cannot_be_measured(tmp_path):
    root, external = tmp_path / "rtl", tmp_path / "outside"
    root.mkdir()
    external.mkdir()
    link = root / "inc"
    link.symlink_to(external, target_is_directory=True)
    got = dr.relative_support_path(link, "native",
                                   mounts=[(root, "/container"), (external, str(external))],
                                   support_root=root)
    assert not got.ok and "outside the enumerated staged RTL tree" in got.detail


def test_dangling_support_link_does_not_open_container_substitute(tmp_path):
    root = tmp_path / "rtl"
    root.mkdir()
    link = root / "inc"
    link.symlink_to(tmp_path / "unavailable", target_is_directory=True)
    got = dr.relative_support_path(link, "native", mounts=[(root, "/container")], support_root=root)
    assert not got.ok and "unresolvable staged RTL support link" in got.detail


def test_directory_link_rejects_shadowed_child_even_with_same_root(tmp_path):
    root = tmp_path / "rtl"
    actual = root / "actual"
    actual.mkdir(parents=True)
    alternate = tmp_path / "outside"
    alternate.touch()
    link = root / "inc"
    link.symlink_to(actual.name, target_is_directory=True)
    mounts = [(root, "/container"), (alternate, "/container/actual/defs.svh")]
    got = dr.relative_support_path(link, "native", mounts=mounts, support_root=root)
    assert not got.ok and "nested bind mount" in got.detail
