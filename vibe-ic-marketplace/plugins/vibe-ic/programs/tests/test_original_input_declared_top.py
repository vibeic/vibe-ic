"""Original public module metadata reaches the existing deterministic producer."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _path_layout as pl
import benchmark_io_adapter as bio
from benchmark_dispatch import _solver_argv
from programs.tests._route_fixture import stage_owner_route
import design_one_shot_runner as runner
import port_parser
from _prose_handoff_assertions import assert_program_candidate


BODY = """All input and output ports are one bit.
 - input x3
 - input x2
 - input x1
 - output f

Implement the combinational circuit described by this complete truth table:
 x3 | x2 | x1 | f
 0 | 0 | 0 | 0
 0 | 0 | 1 | 0
 0 | 1 | 0 | 0
 0 | 1 | 1 | 1
 1 | 0 | 0 | 0
 1 | 0 | 1 | 1
 1 | 1 | 0 | 1
 1 | 1 | 1 | 1
"""


@pytest.mark.parametrize("declaration", ["unique", "missing", "conflicting"])
def test_original_program_emit_uses_only_unique_public_module_name(tmp_path, declaration):
    root = tmp_path / "unrelated_container_name"
    prompt = BODY if declaration == "missing" else "Module name: cedar_vote\n" + BODY
    if declaration == "conflicting":
        prompt += "\nModule name: other_owner\n"
    source = root / "input/phase1_prompt.md"
    source.parent.mkdir(parents=True)
    source.write_text(prompt)
    previous = pl._RTL_INPUT
    try:
        pl.select_rtl_input(root, "original", "1", "1")
        result = runner.step_rtl_gen(root, "unknown")
    finally:
        pl._RTL_INPUT = previous
    files = list((root / "phase2/stage1/rtl").glob("*.sv"))
    if declaration != "unique":
        assert not files
        assert not result.output_files
        assert result.status == "NOT_MEASURED"
        assert "ORIGINAL_PUBLIC_TOP_NOT_UNIQUE" in result.detail
        assert result.extras["fallback_skill"] == "spec-to-rtl"
        return
    assert_program_candidate(result, prompt)
    assert [file.name for file in files] == ["cedar_vote.sv"]
    text = files[0].read_text()
    assert re.search(r"\bmodule\s+cedar_vote\b", text)
    inputs, outputs = port_parser.parse_ports(text)
    assert set(inputs) == {("x3", 1), ("x2", 1), ("x1", 1)}
    assert set(outputs) == {("f", 1)}
    if shutil.which("iverilog"):
        compiled = subprocess.run(["iverilog", "-g2012", "-s", "cedar_vote",
                                   "-o", str(tmp_path / "native.vvp"), str(files[0])],
                                  capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stderr


HEADER = "module cedar_vote(input x3, x2, x1, output f);"
OTHER = "module other_owner(input x3, x2, x1, output f);"
HELPER = "module vote_helper(input x3,x2,x1, output f); assign f=(x3&x2)|(x3&x1)|(x2&x1); endmodule"
TESTBENCH = "module cedar_vote_tb(); reg x3,x2,x1; wire f; cedar_vote dut(x3,x2,x1,f); endmodule"


@pytest.mark.parametrize(("declaration", "extra", "passes"), [
    pytest.param("Module name:\n    cedar_vote\n", "", True, id="indented_field"),
    pytest.param("Implement a module named cedar_vote.\n", "", True, id="legacy_prose"),
    pytest.param("Module name: cedar_vote\n", "\nMODULE NAME: \tcedar_vote\n", True, id="equivalent_fields"),
    pytest.param("Module name: cedar_vote\n", f"\n```verilog\n{HEADER} endmodule\n```\n", True, id="agree_header"),
    pytest.param("Module name: cedar_vote\n", f"\n```verilog\n{HEADER} endmodule {OTHER} endmodule\n```\n",
                 True, id="inline_disagree_header"),
    pytest.param("Module name: cedar_vote\n", f"\n```\n{HEADER} endmodule {OTHER} endmodule\n```\n",
                 True, id="inline_disagree_unlabeled"),
    pytest.param("Module name: cedar_vote\n", f"\n{HEADER} endmodule {OTHER} endmodule\n",
                 True, id="inline_disagree_plain"),
    pytest.param("Module name: cedar_vote\n",
                 f"\n```verilog\n{HEADER} vote_helper u_vote(x3,x2,x1,f); endmodule {HELPER}\n```\n",
                 True, id="connected_helper_inline"),
    pytest.param("Module name: cedar_vote\n",
                 f"\n```verilog\n{HEADER} assign f=(x3&x2)|(x3&x1)|(x2&x1); endmodule {TESTBENCH}\n```\n",
                 True, id="testbench_inline"),
    pytest.param("", "\n```verilog\nmodule cedar_vote; endmodule\n```\n",
                 False, id="new_name_from_portless_fence"),
    pytest.param("", f'\n```verilog\n(* keep_hierarchy = "yes" *) {HEADER} endmodule\n```\n',
                 False, id="new_name_from_inline_fence"),
    pytest.param("Module name: cedar_vote\n", '\n```json\n{"top_module":"other_owner"}\n```\n', False, id="mixed_json"),
    pytest.param("Module name: cedar_vote\n", '\n```json\n{"top_module":"cedar_vote"}\n```\n', True, id="agree_json"),
    pytest.param("Module name: cedar_vote\n", '\n```json\n{"top_module":null}\n```\n', True, id="legit_name_case_json_null"),
])
def test_original_public_name_sources(tmp_path, declaration, extra, passes):
    source = tmp_path / "input/phase1_prompt.md"
    source.parent.mkdir()
    source.write_text(declaration + BODY + extra)
    with pl.rtl_input_view(tmp_path, "original"):
        result = runner.step_rtl_gen(tmp_path, "unknown")
    files = sorted(p.name for p in pl.rtl_dir(tmp_path).rglob("*") if p.is_file())
    if passes:
        assert result.status == "PASS", result
        assert files == ["cedar_vote.sv"]
    else:
        assert result.status == "NOT_MEASURED", result
        assert "ORIGINAL_PUBLIC_TOP_NOT_UNIQUE" in result.detail
        assert not files and not result.output_files


def _public_step1(project, delivery, target=None, *, force=False, timeout=30):
    stage_owner_route(project, delivery)
    entrypoint = Path(runner.__file__).with_name("vibe_ic_one_shot_runner.py")
    cmd = _solver_argv(entrypoint, project, "1", "1", delivery, "original", target)
    if force:
        cmd.append("--force-rtl-regen")
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _public_author_status(project):
    report = json.loads((project / "reports/flow_engine.json").read_text())
    return next(row["status"] for row in report["steps"] if row["name"] == "rtl_authoring")


@pytest.mark.parametrize("delivery", ["ip", "ic"])
@pytest.mark.parametrize(("named", "invalid_finding"), [
    pytest.param(False, False, id="missing_top"),
    pytest.param(True, True, id="real_failure"),
    pytest.param(False, True, id="missing_invalid_report"),
])
def test_original_public_author_verdict_preserves_owner_status(tmp_path, delivery, named, invalid_finding):
    source = tmp_path / "input/phase1_prompt.md"
    source.parent.mkdir()
    source.write_text(("Module name: cedar_vote\n" if named else "") + BODY)
    if invalid_finding:
        finding = tmp_path / "reports/spec_clarification_review.json"
        finding.parent.mkdir()
        finding.write_text("{not JSON")
    proc = _public_step1(tmp_path, delivery)
    assert proc.returncode != 0
    report = json.loads((tmp_path / "reports/orchestrator/phase2_one_shot.json").read_text())
    author = next(row for row in report["steps"] if row["name"] == "rtl_gen")
    expected = "FAIL" if invalid_finding else "NOT_MEASURED"
    assert author["status"] == expected
    assert _public_author_status(tmp_path) == expected
    assert ("Invalid source ambiguity finding" if invalid_finding else "ORIGINAL_PUBLIC_TOP_NOT_UNIQUE") in author["detail"]
    assert not any(p.is_file() for p in pl.rtl_dir(tmp_path).rglob("*"))


def test_prompt_only_verilogeval_still_emits_named_top(tmp_path):
    prompt = Path(__file__).parent / "phase1_fixtures/verilogeval_v2_topmodule/Prob001_zero_prompt.txt"
    bio.stage("verilogeval", {"id": "Prob001_zero", "prompt_path": prompt, "root": prompt.parent}, tmp_path)
    proc = _public_step1(tmp_path, "ip", "rtl")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _public_author_status(tmp_path) == "PASS"
    files = sorted(p.name for p in pl.rtl_dir(tmp_path).rglob("*") if p.is_file())
    assert files == ["TopModule.sv"]


@pytest.mark.parametrize("route", ["direct", "ip", "ic"])
@pytest.mark.parametrize("shape", ["dangling", "directory", "fifo", "loop", "external_link",
                                   "empty", "multi_bad", "nested_dangling"])
def test_unusable_retained_population_refuses_without_touching_it(tmp_path, shape, route):
    project = tmp_path / "project"
    source = project / "input/phase1_prompt.md"
    source.parent.mkdir(parents=True)
    source.write_text("Module name: cedar_vote\n" + BODY)
    rtl = pl.rtl_dir(project)
    bad = rtl / ("nest/bad.sv" if shape == "nested_dangling" else "bad.sv")
    bad.parent.mkdir(parents=True)
    if shape in ("dangling", "multi_bad", "nested_dangling", "loop"):
        bad.symlink_to(bad.name if shape == "loop" else "missing.sv")
    elif shape == "directory":
        bad.mkdir()
    elif shape == "fifo":
        os.mkfifo(bad)
    elif shape == "external_link":
        external = tmp_path / "external.sv"
        external.write_text(HEADER + " endmodule\n")
        bad.symlink_to(external)
    else:
        bad.touch()
    if shape == "multi_bad":
        (rtl / "cedar_vote.sv").write_text(HEADER + " endmodule\n")
    def snapshot():
        return [(p.relative_to(rtl), p.lstat()) for p in sorted(rtl.rglob("*"))]
    before = snapshot()
    if route == "direct":
        with pl.rtl_input_view(project, "original"):
            row = runner.step_rtl_gen(project, "unknown")
        assert row.status == "NOT_MEASURED" and not row.output_files, row
        assert row.extras["refusal"] == "RETAINED_RTL_NOT_REGULAR"
    else:
        proc = _public_step1(project, route, timeout=10)
        assert proc.returncode == 2, proc.stdout + proc.stderr
        report = json.loads((project / "reports/flow_engine.json").read_text())
        row = next(step for step in report["steps"] if step["name"] == "rtl_authoring")
        assert row["status"] == "NOT_MEASURED", row
        assert any(item.get("refusal") == "RETAINED_RTL_NOT_REGULAR" and not item["output_files"]
                   for item in row["native_steps"]), row
    # Atime can change on a directory scan; no entry may be replaced or written.
    assert [(p, s.st_ino, s.st_mode, s.st_mtime_ns) for p, s in snapshot()] == [
        (p, s.st_ino, s.st_mode, s.st_mtime_ns) for p, s in before]


@pytest.mark.parametrize("route", ["direct", "ip", "ic"])
@pytest.mark.parametrize("origin", ["retained", "supplied"])
def test_explicit_force_regen_override_is_reported(tmp_path, route, origin):
    source = tmp_path / "input/phase1_prompt.md"
    source.parent.mkdir()
    source.write_text("Module name: cedar_vote\n" + BODY)
    directory = pl.rtl_dir(tmp_path) if origin == "retained" else tmp_path / "input/rtl"
    directory.mkdir(parents=True)
    rtl = directory / "cedar_vote.sv"
    rtl.write_text(HEADER + " assign f=x3; endmodule\n")
    before = rtl.read_bytes(), rtl.stat().st_mtime_ns
    if route == "direct":
        with pl.rtl_input_view(tmp_path, "original"):
            row = runner.step_rtl_gen(tmp_path, "unknown", force_regen=True)
        assert row.status == "PASS", row
        assert row.extras["force_rtl_regen_overridden"] is True
    else:
        proc = _public_step1(tmp_path, route, force=True)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        report = json.loads((tmp_path / "reports/flow_engine.json").read_text())
        row = next(step for step in report["steps"] if step["name"] == "rtl_authoring")
        assert row["status"] == "PASS", row
        assert any(item.get("force_rtl_regen_overridden") is True for item in row["native_steps"]), row
    assert (rtl.read_bytes(), rtl.stat().st_mtime_ns) == before


@pytest.mark.parametrize(("route", "readable"), [
    pytest.param("direct", False, id="mode-000-direct"),
    pytest.param("ip", False, id="mode-000-ip"),
    pytest.param("ic", False, id="mode-000-ic"),
    pytest.param("direct", True, id="readable-direct"),
])
def test_io_unreadable_retained_tree(tmp_path, route, readable):
    if not readable and os.geteuid() == 0:
        pytest.skip("mode 000 is not a read barrier for root")
    project = tmp_path / "project"
    source = project / "input/phase1_prompt.md"
    source.parent.mkdir(parents=True)
    source.write_text("Module name: cedar_vote\n" + BODY)
    rtl = pl.rtl_dir(project)
    archived = rtl / "archived"
    archived.mkdir(parents=True)
    authored = archived / "author.sv"
    authored.write_text(HEADER + " assign f=(x3&x2)|(x3&x1)|(x2&x1); endmodule\n")
    original = authored.stat()
    original_bytes = authored.read_bytes()
    try:
        if not readable:
            archived.chmod(0)
            with pytest.raises(PermissionError):
                list(archived.iterdir())
        if route == "direct":
            with pl.rtl_input_view(project, "original"):
                row = runner.step_rtl_gen(project, "unknown")
            if readable:
                assert row.status == "PASS" and row.output_files == [str(authored)], row
            else:
                assert row.status == "NOT_MEASURED" and not row.output_files, row
                assert row.extras["output_refusal"]["reason"] == "PROJECT_SNAPSHOT_OPEN_REFUSED"
        else:
            proc = _public_step1(project, route, timeout=15)
            assert proc.returncode == 2, proc.stdout + proc.stderr
            report = json.loads((project / "reports/flow_engine.json").read_text())
            row = next(step for step in report["steps"] if step["name"] == "rtl_authoring")
            assert row["status"] == "NOT_MEASURED", row
            assert any(step.get("refusal") == "PROJECT_SNAPSHOT_OPEN_REFUSED" and not step["output_files"]
                       for step in row["native_steps"]), row
    finally:
        archived.chmod(0o755)
        assert sorted(rtl.rglob("*")) == [archived, authored]
        now = authored.stat()
        assert (now.st_ino, now.st_mode, now.st_mtime_ns) == (original.st_ino, original.st_mode, original.st_mtime_ns)
        assert authored.read_bytes() == original_bytes
