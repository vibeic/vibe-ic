#!/usr/bin/env python3
"""Regression tests for the plain-Phase-1 behavioral-FSM flow-back.

The semantic recognizer is tested in its family suite.  These tests pin the
production runner boundary: plain prose can reach that recognizer, while an
incomplete spec, ambiguous top, non-behavioral registry result, or authored RTL
still DEFERs without touching the project.
"""
import json
import os
from pathlib import Path
import shutil
import sys

import pytest


HERE = Path(__file__).resolve().parent
PROGRAMS = HERE.parent
sys.path.insert(0, str(PROGRAMS))

import design_one_shot_runner as runner  # noqa: E402
import canonical_primitive_synth as canonical_primitive  # noqa: E402

# BIND TO WHAT PRODUCTION CONSULTS, NOT TO WHAT THIS FILE IMPORTED.
# `design_one_shot_runner` does `import rtl_provenance as _rtl_prov` at its
# own import time, and `tests/test_rtl_provenance.py` REPLACES the
# `sys.modules["rtl_provenance"]` entry with a freshly-executed module
# object. Whenever that file is imported AFTER the runner and BEFORE this
# one -- e.g. `pytest test_902_sim_toolchain_provenance.py
# test_rtl_provenance.py test_phase1_behavioral_fsm_flowback.py`, a
# legitimate order -- the name bound above is a DIFFERENT object from the
# one the runner calls. Tests that monkeypatch the module then patch
# something production never consults: the spy is never called, the
# production path still returns PASS, and the test fails on its own
# counter while the code under test is correct. The full alphabetical
# suite happens to import this file first, which is the only reason that
# was invisible.
from _prose_handoff_assertions import (  # noqa: E402
    assert_program_candidate,
    assert_prose_handoff,
)


COMPLETE_DIRECTIONAL_FALL = (
    HERE / "fixtures" / "real_benchmark" /
    "directional_bump_fall_moore_prompt.md").read_text()

CANONICAL_PULSE = (
    "Module name:\n    pulse_detect\n"
    "Pulse detection: when data_in changes from 0 to 1 to 0 this is a pulse.\n"
    "Input ports:\n clk: Clock.\n rst_n: Reset.\n"
    " data_in: One-bit input.\n"
    "Output ports:\n data_out: pulse indicator.\n")

_ACCOUNTED_OPERATOR_SPEC = """
Implement a module named TopModule.
 - input  a
 - input  b
 - output q

The module should implement the function shown in the Karnaugh map below.

       a
  b   0   1
  0 | 0 | 1 |
  1 | 1 | 0 |
"""


_PULSE_UNACCOUNTED_SPANS = [
    (0, 101), (102, 127), (129, 142), (144, 167), (168, 209),
]


def _project(tmp_path, text=COMPLETE_DIRECTIONAL_FALL, source="input_doc"):
    source_dir = tmp_path / "phase1" / source
    source_dir.mkdir(parents=True)
    (source_dir / "design.md").write_text(text)
    return tmp_path


def _canonical_project(tmp_path):
    """Use the canonical consumer's generated-L-doc source, not free prose."""
    docs = tmp_path / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    (docs / "L2_FRS.json").write_text(json.dumps({
        "description": "Module name: pulse_detect. Pulse detection: data_in changes from 0 to 1 to 0.",
        "interface": "clk (input), rst_n (input), data_in (input), data_out (output)",
    }))
    return tmp_path


def _publication_project(tmp_path):
    """A consumed typed arithmetic contract reaches the same step transaction."""
    docs = tmp_path / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    (docs / "L2_FRS.json").write_text(json.dumps({
        "ic_name": "TopModule", "frs_sections": [{"content":
            "serial-parallel multiplier: p = (x * y) mod 2^N; synchronous active-high reset"}],
    }))
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "top_module": "TopModule",
        "top_ports": [
            {"name": "clk", "direction": "input", "width": 1},
            {"name": "rst", "direction": "input", "width": 1},
            {"name": "x", "direction": "input", "width": "size-1:0",
             "width_symbolic": "size-1:0", "msb": "size-1", "lsb": "0"},
            {"name": "y", "direction": "input", "width": 1},
            {"name": "p", "direction": "output", "width": 1},
        ],
    }))
    return tmp_path


def _assert_gather_refusal(project, reason, finding=None):
    gathered = runner._gather_phase1_plain_spec_text(project)
    if isinstance(gathered, tuple):
        text, sources = gathered
        refusal = None
    else:
        text, sources, refusal = (
            gathered.text, gathered.sources, gathered.refusal)
    assert text == ""
    assert tuple(sources) == ()
    actual_reason = (refusal or {}).get("reason", "SILENT_EMPTY")
    assert actual_reason == reason
    if finding is not None:
        actual_finding = (refusal or {}).get("finding", "SILENT_EMPTY")
        assert actual_finding == finding
    return gathered


def test_step_rtl_gen_calls_phase1_flowback_before_class_fallback(tmp_path):
    project = _project(tmp_path)

    result = runner.step_rtl_gen(project, "deliberately_unregistered_class")

    assert_program_candidate(result, COMPLETE_DIRECTIONAL_FALL)
    assert result.extras['deterministic_generator'] == 'behavioral_fsm'
    assert Path(result.output_files[0]).is_file()


def test_unreadable_project_directory_is_named_blocked_without_writes(
        tmp_path):
    project = _project(tmp_path)
    phase2 = project / "phase2"
    stage1 = phase2 / "stage1"
    stage1.mkdir(parents=True)
    sentinel = stage1 / "sentinel.txt"
    sentinel.write_text("original\n")
    phase2.chmod(0o000)
    try:
        result = runner.step_rtl_gen(
            project, "digital_arithmetic_primitive")

        assert result.status == "NOT_MEASURED"
        assert result.extras["output_refusal"]["reason"] == (
            "PROJECT_SNAPSHOT_OPEN_REFUSED")
        assert phase2.stat().st_mode & 0o777 == 0o000
        assert not any(p.name.startswith(".vibeic-rtl-txn.")
                       for p in project.iterdir())
    finally:
        phase2.chmod(0o755)
    assert sentinel.read_text() == "original\n"
    assert sorted(p.name for p in stage1.iterdir()) == ["sentinel.txt"]


def test_finalize_on_an_already_closed_transaction_is_a_silent_no_op(tmp_path):
    """A second native owner call retains existing RTL byte for byte."""
    project = _project(tmp_path)
    first = runner.step_rtl_gen(project, "deliberately_unregistered_class")
    assert first.status == "PASS", first
    path, = map(Path, first.output_files)
    raw = path.read_bytes()
    assert raw
    second = runner.step_rtl_gen(project, "deliberately_unregistered_class")
    assert second.status == "PASS", second
    assert second.output_files == first.output_files
    assert sorted(path.parent.iterdir()) == [path]
    assert path.read_bytes() == raw




def test_step_preflight_blocks_symlink_before_earlier_canonical_writer(
        tmp_path):
    # Link-based preflight refusal was withdrawn by Leader ruling 2026-11-18.
    project = _project(tmp_path / "project")
    external = tmp_path / "external_canonical_generated.txt"
    external.write_text(CANONICAL_PULSE)
    source = project / "phase1" / "input_doc" / "design.md"
    source.unlink()
    source.symlink_to(external)
    before = external.read_bytes()

    result = runner.step_rtl_gen(project, "deliberately_unregistered_class")

    control = _project(tmp_path / "unlinked", CANONICAL_PULSE)
    for design, outcome in (
            (project, result),
            (control, runner.step_rtl_gen(control, "deliberately_unregistered_class"))):
        assert_prose_handoff(outcome)
        assert (design / "phase2/stage1/fallback_skill.md").is_file()
        assert not (design / "phase2/stage1/rtl").exists()
    assert source.is_symlink()
    assert external.read_bytes() == before


def test_valid_canonical_dispatch_reuses_one_immutable_operator_read(
        tmp_path, monkeypatch):
    project = _project(_canonical_project(tmp_path), _ACCOUNTED_OPERATOR_SPEC)
    source = project / "phase1" / "input_doc" / "design.md"
    original_read_text = Path.read_text
    source_reads = 0

    def _read_text(path, *args, **kwargs):
        nonlocal source_reads
        if (path.name == source.name
                and path.parent.name == source.parent.name
                and path.parent.parent.name == source.parent.parent.name):
            source_reads += 1
            if source_reads > 1:
                raise OSError("operator prose was read after strict preflight")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _read_text)
    result = runner.step_rtl_gen(project, "deliberately_unregistered_class")

    assert result.status == "PASS"
    assert result.extras["deterministic_generator"] == "karnaugh_map"
    assert source_reads == 1
    assert len(result.output_files) == 1
    rtl = Path(result.output_files[0])
    assert rtl.parent == project / "phase2/stage1/rtl"
    from kmap_grid_synth import synth
    expected = synth(_ACCOUNTED_OPERATOR_SPEC, "TopModule")
    assert expected is not None
    assert expected.strip() in rtl.read_text()


def test_canonical_writer_refuses_root_replaced_after_emit_before_write(
        tmp_path, monkeypatch):
    project = _canonical_project(tmp_path / "project")
    displaced = tmp_path / "project.displaced"
    real_emit = canonical_primitive.emit_rtl

    def _emit_then_replace(shape, desc_text=""):
        # follows canonical_primitive_synth.emit_rtl's call shape, which now
        # carries the description a CONTRACT-composed shape is composed from;
        # the assertions below are unchanged.
        rtl = real_emit(shape, desc_text)
        project.rename(displaced)
        project.mkdir()
        return rtl

    monkeypatch.setattr(canonical_primitive, "emit_rtl", _emit_then_replace)

    result = runner.step_rtl_gen(
        project, "deliberately_unregistered_class")

    assert result.status == "NOT_MEASURED"
    assert result.extras["output_refusal"]["reason"] == (
        "PROJECT_BOUNDARY_REPLACED_DURING_PUBLICATION")
    assert result.extras["write_performed"] is False
    assert result.output_files == []
    assert not list(project.rglob("*"))
    assert not (displaced / "phase2").exists()


def _assert_same_behavioral_output(project, control):
    outputs = []
    for design in (project, control):
        result = runner.step_rtl_gen(design, "deliberately_unregistered_class")
        assert_program_candidate(result)
        assert result.extras["deterministic_generator"] == "behavioral_fsm"
        assert len(result.output_files) == 1
        rtl = Path(result.output_files[0])
        assert rtl.resolve().parent == (design / "phase2/stage1/rtl").absolute()
        outputs.append((rtl.relative_to(design), rtl.read_bytes()))
    assert outputs[0] == outputs[1]


def test_symlinked_phase1_ancestor_cannot_relabel_external_l9_as_program_first(
        tmp_path):
    # Linked-ancestor refusal was withdrawn by Leader ruling 2026-11-18.
    project = _project(tmp_path / "project")
    shutil.rmtree(project / "phase1")
    generated_root = tmp_path / "external_generated_root"
    input_doc = generated_root / "input_doc"
    input_doc.mkdir(parents=True)
    (input_doc / "L9_AI_GENERATED.md").write_text(COMPLETE_DIRECTIONAL_FALL)
    (project / "phase1").symlink_to(generated_root, target_is_directory=True)

    control = _project(tmp_path / "unlinked")
    (control / "phase1/input_doc/design.md").rename(
        control / "phase1/input_doc/L9_AI_GENERATED.md")
    gathered = runner._gather_phase1_plain_spec_text(project)
    assert gathered.refusal is None
    assert gathered.sources == ("phase1/input_doc/L9_AI_GENERATED.md",)
    assert gathered.text == COMPLETE_DIRECTIONAL_FALL
    _assert_same_behavioral_output(project, control)


def test_symlinked_input_root_cannot_cross_the_source_boundary(tmp_path):
    # Linked-docs-root refusal was withdrawn by Leader ruling 2026-11-18.
    project = _project(tmp_path / "project")
    shutil.rmtree(project / "phase1" / "input_doc")
    external = tmp_path / "external_input_doc"
    external.mkdir()
    (external / "design.md").write_text(COMPLETE_DIRECTIONAL_FALL)
    (project / "phase1" / "input_doc").symlink_to(
        external, target_is_directory=True)

    control = _project(tmp_path / "unlinked")
    assert runner._gather_phase1_plain_spec_text(project) == (
        runner._gather_phase1_plain_spec_text(control))
    _assert_same_behavioral_output(project, control)


def test_symlinked_descendant_invalidates_the_whole_source_tree(tmp_path):
    # Linked-descendant refusal was withdrawn by Leader ruling 2026-11-18.
    project = _project(tmp_path / "project")
    external = tmp_path / "external_descendant"
    external.mkdir()
    (external / "L9_AI_GENERATED.md").write_text(COMPLETE_DIRECTIONAL_FALL)
    (project / "phase1" / "input_doc" / "nested").symlink_to(
        external, target_is_directory=True)

    gathered = runner._gather_phase1_plain_spec_text(project)
    assert gathered.refusal is None
    assert gathered.text == COMPLETE_DIRECTIONAL_FALL
    assert gathered.sources == ("phase1/input_doc/design.md",)
    _assert_same_behavioral_output(project, _project(tmp_path / "unlinked"))


def test_invalid_utf8_operator_prose_is_named_parse_refusal(tmp_path):
    project = _project(tmp_path)
    source = project / "phase1" / "input_doc" / "design.md"
    source.write_bytes(b"module TopModule(\n\xff\xfe\n")

    _assert_gather_refusal(
        project, "SOURCE_TEXT_PARSE_FAILED",
        "PHASE1_OPERATOR_PROSE_PARSE_REFUSED")
    result = runner.step_rtl_gen(project, "deliberately_unregistered_class")
    assert result.status == "NOT_MEASURED"
    assert result.extras["finding"] == "PHASE1_OPERATOR_PROSE_PARSE_REFUSED"
    assert result.extras["source_refusal"]["reason"] == (
        "SOURCE_TEXT_PARSE_FAILED")
    assert result.extras["write_performed"] is False
    assert not (project / "phase2" / "stage1" / "rtl").exists()


def test_source_refusal_is_repeatable_and_preserves_existing_rtl(tmp_path):
    project = _project(tmp_path)
    source = project / "phase1" / "input_doc" / "design.md"
    source.write_bytes(b"module TopModule(\n\xff\xfe\n")
    authored = project / "phase2" / "stage1" / "rtl" / "authored.sv"
    authored.parent.mkdir(parents=True)
    authored_bytes = b"module authored; // foreign work\nendmodule\n"
    authored.write_bytes(authored_bytes)
    before_entries = sorted(
        str(path.relative_to(project)) for path in project.rglob("*")
        if "__pycache__" not in path.parts)

    first = runner.step_rtl_gen(project, "deliberately_unregistered_class")
    second = runner.step_rtl_gen(project, "deliberately_unregistered_class")

    assert first.status == second.status == "NOT_MEASURED"
    assert first.extras["source_refusal"] == second.extras["source_refusal"]
    assert first.extras["write_performed"] is False
    assert second.extras["write_performed"] is False
    assert authored.read_bytes() == authored_bytes
    after_entries = sorted(
        str(path.relative_to(project)) for path in project.rglob("*")
        if "__pycache__" not in path.parts)
    assert after_entries == before_entries


def test_operator_prose_read_failure_is_named_and_retained(
        tmp_path, monkeypatch):
    project = _project(tmp_path)
    source = project / "phase1" / "input_doc" / "design.md"
    original_read_text = Path.read_text

    def _read_text(path, *args, **kwargs):
        if (path.name == source.name
                and path.parent.name == source.parent.name
                and path.parent.parent.name == source.parent.parent.name):
            raise OSError("injected operator-prose read failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _read_text)
    _assert_gather_refusal(
        project, "SOURCE_READ_FAILED",
        "PHASE1_OPERATOR_PROSE_READ_REFUSED")
    result = runner.step_rtl_gen(project, "deliberately_unregistered_class")
    assert result.status == "NOT_MEASURED"
    assert result.extras["finding"] == "PHASE1_OPERATOR_PROSE_READ_REFUSED"
    assert result.extras["source_refusal"]["reason"] == "SOURCE_READ_FAILED"
    assert result.extras["write_performed"] is False
    assert not (project / "phase2" / "stage1" / "rtl").exists()


def test_io_unreadable_source_subtree(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("mode 000 is not a read barrier for root")
    project = _project(tmp_path, _ACCOUNTED_OPERATOR_SPEC)
    nested = project / "phase1/input_doc/nested"
    nested.mkdir()
    (nested / "requirements.md").write_text("All design requirements must be read.\n")
    nested.chmod(0)
    try:
        with pytest.raises(PermissionError):
            # Verify that the test process really cannot read this directory.
            list(nested.iterdir())
        result = runner.step_rtl_gen(project, "__neutral_logic__")
        assert result.status == "NOT_MEASURED", result.detail
        assert result.extras["source_refusal"]["reason"] == "SOURCE_READ_FAILED"
        assert result.extras["source_refusal"]["path"] == str(nested)
        assert not result.output_files
        assert not (project / "phase2").exists()
    finally:
        nested.chmod(0o755)


def test_io_retained_probe_exception(tmp_path, monkeypatch):
    project = _project(tmp_path, _ACCOUNTED_OPERATOR_SPEC)

    def unreadable(path):
        raise PermissionError("retained RTL inventory cannot be read")

    # The exact r1 head used an inline probe.
    if hasattr(runner, "retained_rtl_candidates"):
        monkeypatch.setattr(runner, "retained_rtl_candidates", unreadable)
    else:
        original = Path.rglob

        def rglob(path, pattern):
            if path == runner._pl.rtl_dir(project):
                unreadable(path)
            return original(path, pattern)

        monkeypatch.setattr(Path, "rglob", rglob)
    result = runner.step_rtl_gen(project, "__neutral_logic__")
    assert result.status == "NOT_MEASURED", result.detail
    assert result.extras["output_refusal"]["reason"] == "PROJECT_SNAPSHOT_OPEN_REFUSED"
    assert not result.output_files
    assert not (project / "phase2").exists()


@pytest.mark.parametrize("malformed", [False, True], ids=["readable", "invalid-utf8"])
def test_io_l9_interface_text(tmp_path, malformed):
    project = _project(tmp_path, _ACCOUNTED_OPERATOR_SPEC)
    l9 = runner._pl.generated_docs_dir(project) / "L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir()
    data = b'{"top_module": "TopModule"}'
    l9.write_bytes(data + (b"\xff" if malformed else b""))
    result = runner.step_rtl_gen(project, "__neutral_logic__")
    if malformed:
        assert result.status == "NOT_MEASURED", result.detail
        assert result.extras["refusal"] == "L9_INTERFACE_PARSE_REFUSED"
        assert not result.output_files
        assert not (project / "phase2").exists()
    else:
        assert result.status == "PASS", result.detail
        assert (runner._pl.rtl_dir(project) / "TopModule.sv").is_file()


def test_io_regular_retained_rtl_stays_unchanged(tmp_path):
    project = _project(tmp_path, _ACCOUNTED_OPERATOR_SPEC)
    candidate = runner._pl.rtl_dir(project) / "retained.sv"
    candidate.parent.mkdir(parents=True)
    authored = b"module retained; endmodule\n"
    candidate.write_bytes(authored)
    result = runner.step_rtl_gen(project, "__neutral_logic__")
    assert result.status == "PASS", result.detail
    assert result.output_files == [str(candidate)]
    assert list(candidate.parent.iterdir()) == [candidate]
    assert candidate.read_bytes() == authored


@pytest.mark.parametrize("layout", ["linked-docs-root", "unselected-asset"])
def test_io_readable_sources_keep_pass(tmp_path, layout):
    project = _project(tmp_path, _ACCOUNTED_OPERATOR_SPEC)
    docs = project / "phase1/input_doc"
    if layout == "linked-docs-root":
        target = docs.rename(project / "operator-docs")
        docs.symlink_to(target, target_is_directory=True)
    else:
        asset = project / "diagram.svg"
        asset.write_bytes(b"\xff")  # Not a selected .md or .txt source.
        (docs / "diagram.svg").symlink_to(asset)
    result = runner.step_rtl_gen(project, "__neutral_logic__")
    assert result.status == "PASS", result.detail
    assert (runner._pl.rtl_dir(project) / "TopModule.sv").is_file()
