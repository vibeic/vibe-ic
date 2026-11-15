"""Staged library names must be read when Phase1 runs outside the EDA image."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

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
