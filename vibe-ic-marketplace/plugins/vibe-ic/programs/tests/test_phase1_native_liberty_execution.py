"""Staged library names must be read when Phase1 runs outside the EDA image."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
import tempfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import phase1_doc_one_shot_runner as phase1


def test_host_reads_staged_libraries_in_one_native_batch(tmp_path, monkeypatch):
    if importlib.util.find_spec("libparse") is not None:
        pytest.skip("host-only execution boundary: native reader is already installed")
    import librelane_contract

    calls = []
    original = librelane_contract.run_container

    def measured(argv, **kwargs):
        calls.append(argv)
        return original(argv, **kwargs)

    monkeypatch.setattr(librelane_contract, "run_container", measured)
    files = ["input/pdk/cells-a.lib", "input/pdk/cells-b.lib"]
    for rel, name in zip(files, ("native_family_a", "native_family_b")):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'library ("{name}") {{ delay_model : table_lookup; }}\n')
    assert phase1._declared_library_names(tmp_path, files) == [
        (files[0], "native_family_a"), (files[1], "native_family_b")]
    assert len(calls) == 1
    assert files[0] in calls[0][-1] and files[1] in calls[0][-1]


@pytest.mark.parametrize("directory_alias", [False, True], ids=["file-links", "directory-links"])
def test_host_batch_reads_all_external_library_targets(tmp_path, monkeypatch, directory_alias):
    if importlib.util.find_spec("libparse") is not None:
        pytest.skip("host-only execution boundary: native reader is already installed")
    import librelane_contract
    import vibeic_temp

    project = tmp_path / "project"
    regular = project / "input/pdk/cells-a.lib"
    regular.parent.mkdir(parents=True)
    regular.write_text('library ("native_family_a") { delay_model : table_lookup; }\n')
    files = [str(regular.relative_to(project))]
    expected = [(files[0], "native_family_a")]
    calls = []
    original = librelane_contract.run_container

    def measured(argv, **kwargs):
        calls.append(argv)
        return original(argv, **kwargs)

    monkeypatch.setattr(librelane_contract, "run_container", measured)
    with tempfile.TemporaryDirectory(prefix="phase1-library-targets-",
                                     dir=vibeic_temp.root().resolve().parent) as outside:
        external = Path(outside)
        targets = []
        for index, name in enumerate(("native_family_b", "native_family_c")):
            target = external / str(index) / "cells.lib"
            target.parent.mkdir()
            target.write_text(f'library ("{name}") {{ delay_model : table_lookup; }}\n')
            alias = project / "input/pdk" / (f"alias-{index}" if directory_alias else f"cells-{index}.lib")
            alias.symlink_to(target.parent if directory_alias else target,
                             target_is_directory=directory_alias)
            selected = alias / target.name if directory_alias else alias
            files.append(str(selected.relative_to(project)))
            expected.append((files[-1], name))
            targets.append(target)
        duplicate = project / "input/pdk/repeated.lib"
        duplicate.symlink_to(targets[0])
        files.append(str(duplicate.relative_to(project)))
        expected.append((files[-1], "native_family_b"))
        before = {path: path.read_bytes() for path in [regular, *targets]}

        assert phase1._declared_library_names(project, files) == expected
        assert len(calls) == 1
        mounts = [calls[0][index + 1] for index, value in enumerate(calls[0]) if value == "-v"]
        for target in targets:
            assert mounts.count(f"{target}:{target}:ro") == 1
        assert {path: path.read_bytes() for path in before} == before


def test_host_l21_producer_recovers_independent_liberty_supplies(tmp_path):
    if importlib.util.find_spec("libparse") is not None:
        pytest.skip("host-only execution boundary: native reader is already installed")
    from test_issue785_absence_is_not_non_applicability import (
        MACRO_LIB, UNTYPED_LEF, _project)

    project = _project(tmp_path / "host project", lef=UNTYPED_LEF, lib=MACRO_LIB)
    _assert_host_l21_supplies(project, tmp_path)


def _assert_host_l21_supplies(project, tmp_path):
    import json
    import subprocess

    report = tmp_path / "producer.json"
    command = [sys.executable, str(Path(phase1.__file__).with_name(
        "l21_macro_supply_rail_synth.py")), str(project), "--apply", "--json", str(report)]
    result = subprocess.run(command, capture_output=True, text=True)
    (tmp_path / "command.json").write_text(json.dumps(command, indent=2))
    (tmp_path / "stdout.log").write_text(result.stdout)
    (tmp_path / "stderr.log").write_text(result.stderr)
    (tmp_path / "exit.txt").write_text(str(result.returncode) + "\n")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "rail SUPPLY_HI_A" in result.stdout and "rail SUPPLY_LO_A" in result.stdout, (
        result.stdout + result.stderr)
    produced = json.loads(report.read_text())
    assert produced["untyped_abstracts_recovered"] == {
        "NEUTRAL_BLOCK_A": {"SUPPLY_HI_A": "POWER", "SUPPLY_LO_A": "GROUND"}}
    assert produced["untyped_abstracts_unresolved"] == []
    intent = json.loads((project / "phase1/generated_docs/L21_POWER_INTENT.json").read_text())
    domains = intent["fields"]["power_domains"]
    assert {d.get("power_net") for d in domains} - {None} == {"SUPPLY_HI_A"}
    assert {d.get("ground_net") for d in domains} - {None} == {"SUPPLY_LO_A"}


@pytest.mark.parametrize("case", ["external-file", "multiple-external", "directory-root"])
def test_host_l21_recovers_supplies_through_external_sources(tmp_path, case):
    if importlib.util.find_spec("libparse") is not None:
        pytest.skip("host-only execution boundary: native reader is already installed")
    import json
    import shutil
    import uuid
    import vibeic_temp
    from test_issue785_absence_is_not_non_applicability import (
        MACRO_LIB, UNTYPED_LEF, _project)

    project = _project(tmp_path / "host project", lef=UNTYPED_LEF, lib=MACRO_LIB)
    external = [Path("/tmp") / ("cx-dft-pwm4-pg-source-" + uuid.uuid4().hex)
                for _ in range(2 if case == "multiple-external" else 1)]
    mounts = vibeic_temp.docker_mounts()
    covered = [Path(mounts[i + 1].split(":")[1]).resolve()
               for i, value in enumerate(mounts) if value == "-v"]
    covered += [project.resolve(), Path(phase1.__file__).resolve().parent.parent]
    assert not any(path.is_relative_to(mount) for path in external for mount in covered)
    for path in external:
        path.mkdir()
    try:
        library = next(project.rglob("*.lib"))
        if case == "directory-root":
            staged = project / "input/pdk_local"
            shutil.move(str(staged), external[0] / "staged")
            staged.symlink_to(external[0] / "staged", target_is_directory=True)
        else:
            library.unlink()
            sources = ([MACRO_LIB] if case == "external-file" else [
                "library(high) { cell(NEUTRAL_BLOCK_A) { pg_pin(SUPPLY_HI_A) "
                "{ pg_type : primary_power; } } }\n",
                "library(low) { cell(NEUTRAL_BLOCK_A) { pg_pin(SUPPLY_LO_A) "
                "{ pg_type : primary_ground; } } }\n"])
            for index, (folder, text) in enumerate(zip(external, sources)):
                target = folder / "supply.lib"
                target.write_text(text)
                (library.parent / f"supply-{index}.lib").symlink_to(target)
        inputs = {str(path): path.read_bytes().hex()
                  for folder in external for path in folder.rglob("*.lib")}
        (tmp_path / "external-inputs.json").write_text(json.dumps(inputs, indent=2))
        _assert_host_l21_supplies(project, tmp_path)
        assert all(Path(path).read_bytes().hex() == content for path, content in inputs.items())
    finally:
        after = {str(path): path.read_bytes().hex()
                 for folder in external for path in folder.rglob("*.lib")}
        (tmp_path / "external-inputs-after.json").write_text(json.dumps(after, indent=2))
        for path in external:
            shutil.rmtree(path)
