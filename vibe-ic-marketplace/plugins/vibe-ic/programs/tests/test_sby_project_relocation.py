from pathlib import Path
import pytest
from formal_property_run import rebind_sby_project_paths


def put(root, relative, text="module dut; endmodule\n"):
    p = root / relative
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_full_project_suffix_binds_files_and_frontend_without_changing_limits(tmp_path):
    root = tmp_path / "active"
    put(root, "phase2/stage1/rtl/dut.sv")
    text = """[tasks]
prove
bmc
[options]
prove: mode prove
bmc: mode bmc
depth 16
timeout 60
[engines]
smtbmc z3
[script]
read_verilog -formal -sv -I/old/design/phase2/stage1/rtl /old/design/phase2/stage1/rtl/dut.sv
prep -top dut
[files]
/old/design/phase2/stage1/rtl/dut.sv
"""
    out = rebind_sby_project_paths(text, root)
    assert out == text.replace("/old/design/phase2/", str(root / "phase2") + "/")
    assert text.split("[script]")[0] == out.split("[script]")[0]


def test_existing_creator_copy_does_not_override_active_project(tmp_path):
    old, current = tmp_path / "old", tmp_path / "current"
    previous = put(old, "phase2/stage1/rtl/dut.sv", "old bytes")
    actual = put(current, "phase2/stage1/rtl/dut.sv", "active bytes")
    text = "[files]\n" + str(previous) + "\n"
    assert str(actual) in rebind_sby_project_paths(text, current)
    assert previous.read_text() == "old bytes"


def test_no_basename_fallback_or_nonproject_rebinding(tmp_path):
    put(tmp_path, "phase2/stage1/rtl/a.sv")
    body = "[files]\n/old/design/phase2/other/a.sv\n/nix/store/lib/a.sv\n"
    assert rebind_sby_project_paths(body, tmp_path) == body


def test_unrelated_embedded_path_and_external_tools_unchanged(tmp_path):
    put(tmp_path, "phase2/stage1/rtl/a.sv")
    body = "[script]\nread_verilog /external/old/design/phase2/stage1/rtl/a.sv\n[files]\n/old/design/phase2/stage1/rtl/a.sv\n"
    out = rebind_sby_project_paths(body, tmp_path)
    assert "/external/old/design/phase2/stage1/rtl/a.sv" in out
    assert str(tmp_path / "phase2/stage1/rtl/a.sv") in out


def test_destination_alias_and_task_qualifier_preserved(tmp_path):
    p = put(tmp_path, "phase2/stage1/rtl/dut.sv")
    text = "[files]\nprove: staged.sv /old/design/phase2/stage1/rtl/dut.sv # source\n"
    assert rebind_sby_project_paths(text, tmp_path) == text.replace("/old/design/phase2/stage1/rtl/dut.sv", str(p))


def test_quoted_paths_with_spaces(tmp_path):
    root = tmp_path / "current project"
    put(root, "phase2/stage1/rtl/dut.sv")
    text = '[files]\n"/old project/phase2/stage1/rtl/dut.sv"\n'
    assert rebind_sby_project_paths(text, root) == '[files]\n"' + str(root / "phase2/stage1/rtl/dut.sv") + '"\n'


def test_symlink_outside_active_project_is_not_used(tmp_path):
    root = tmp_path / "active"
    outside = put(tmp_path, "outside/dut.sv")
    target = root / "phase2/stage1/rtl/dut.sv"
    target.parent.mkdir(parents=True)
    target.symlink_to(outside)
    text = "[files]\n/old/design/phase2/stage1/rtl/dut.sv\n"
    assert rebind_sby_project_paths(text, root) == text
