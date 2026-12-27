"""Neutral source fixtures exercise the existing record reader, not an EDA score."""
import gzip
import hashlib
import json
from pathlib import Path
import socket
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine
import release_record as record
from flow_engine_evidence import bound_files, rtl_inputs


def make_project(tmp_path, *, ip=False, status="PASS"):
    project = tmp_path / "design"
    name = "ip_release_views_and_documentation" if ip else "design_release"
    definition = next(step for step in engine.read_json(engine.TABLE)["steps"] if step["name"] == name)
    dest = project / definition["tool"]["destination"]
    dest.mkdir(parents=True)
    views = []
    for suffix in definition["tool"]["formats"].values():
        path = dest / ("neutral_top" + suffix)
        path.write_bytes(("neutral native view fixture " + suffix).encode())
        views.append(path)
    (dest / "tool.log").write_text("private tool log")
    rtl = project / "phase2/stage1/rtl/top.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module top; endmodule\n")
    route = dict(entry_step=name, verify_through=name, delivery_target="ip_hardmacro" if ip else "gds")
    features = {"ip": True} if ip else {"hard_ip": False}
    engine.write_json(project / "reports/flow_engine.json", dict(route=route, features=features, steps=[]))
    row = dict(name=name, status=status, tool_ran=True, tool_exit_code=0,
               gate_evidence=dict(rtl=rtl_inputs(project), reports=bound_files(project, views + [dest / "tool.log"])),
               ai_review="FINDING", detail="local private detail, not for export")
    receipt = project / "steps" / name / "result.json"
    engine.write_json(receipt, row)
    return project, receipt, views


def source_bytes(project):
    return {p.relative_to(project).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in project.rglob("*") if p.is_file() and not p.is_symlink()}


@pytest.mark.parametrize("ip", [False, True])
def test_local_record_uses_actual_table_and_existing_report_bindings(tmp_path, ip, monkeypatch):
    project, receipt, views = make_project(tmp_path, ip=ip)
    original = source_bytes(project)
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("unexpected network"))
    output = tmp_path / "local"
    status, selected = record.build(project, output)
    assert status == "PASS" and set(selected) == {p.relative_to(project).as_posix() for p in views}
    for key in selected:
        assert gzip.decompress((output / (key + ".gz")).read_bytes()) == (project / key).read_bytes()
    assert (output / "native-result.json").read_bytes() == receipt.read_bytes()
    assert not list(output.rglob("*.log")) and not list(output.rglob("*manifest*"))
    assert source_bytes(project) == original


def test_selected_raw_views_only_no_native_row_or_unselected_data(tmp_path):
    project, receipt, views = make_project(tmp_path)
    original = source_bytes(project)
    key = next(p.relative_to(project).as_posix() for p in views if p.suffix == ".gds")
    output = tmp_path / "selected"
    assert record.build(project, output, public=True, share_files=[key]) == ("PASS", (key,))
    assert {p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file()} == {key}
    assert (output / key).read_bytes() == (project / key).read_bytes()
    assert source_bytes(project) == original


@pytest.mark.parametrize("damage", ["changed", "missing", "unbound", "rtl", "diagnostic", "row_diagnostic", "failed", "no_native", "rc"])
def test_copy_refusal_does_not_change_recorded_native_verdict(tmp_path, damage):
    project, receipt, views = make_project(tmp_path)
    row = json.loads(receipt.read_text())
    if damage == "changed":
        views[0].write_bytes(b"different view")
    elif damage == "missing":
        views[0].unlink()
    elif damage == "unbound":
        row["gate_evidence"]["reports"].pop(views[0].relative_to(project).as_posix())
    elif damage == "rtl":
        (project / "phase2/stage1/rtl/top.v").write_text("module changed; endmodule\n")
    elif damage == "diagnostic":
        p = project / "reports/flow_engine.json"
        summary = json.loads(p.read_text()); summary["evidence_class"] = "diagnostic"
        engine.write_json(p, summary)
    elif damage == "row_diagnostic":
        row["evidence_class"] = "diagnostic"
    elif damage == "failed":
        row["status"] = "FAIL"
    elif damage == "no_native":
        row["tool_ran"] = False
    elif damage == "rc":
        row["tool_exit_code"] = 1
    engine.write_json(receipt, row)
    original = source_bytes(project)
    output = tmp_path / "rejected"
    with pytest.raises(ValueError):
        record.build(project, output)
    assert not output.exists() and source_bytes(project) == original


@pytest.mark.parametrize("selection", ["empty", "duplicate", "log", "rtl", "absolute", "traversal", "unbound"])
def test_explicit_local_export_allowlist(tmp_path, selection):
    project, receipt, views = make_project(tmp_path)
    key = views[0].relative_to(project).as_posix()
    unbound = views[0].parent / "another.gds"
    unbound.write_bytes(b"not bound")
    keys = {"empty": [], "duplicate": [key,key], "log": [(views[0].parent / "tool.log").relative_to(project).as_posix()],
            "rtl": ["phase2/stage1/rtl/top.v"], "absolute": [str(views[0])], "traversal": ["../" + key],
            "unbound": [unbound.relative_to(project).as_posix()]}[selection]
    output = tmp_path / "rejected"
    with pytest.raises(ValueError):
        record.build(project, output, public=True, share_files=keys)
    assert not output.exists()


@pytest.mark.parametrize("linked", ["symlink", "hardlink", "directory"])
def test_linked_export_artifact_is_refused(tmp_path, linked):
    project, receipt, views = make_project(tmp_path)
    target = views[0]
    external = tmp_path / "external"
    external.write_bytes(target.read_bytes())
    key = target.relative_to(project).as_posix()
    if linked == "symlink":
        target.unlink(); target.symlink_to(external)
    elif linked == "hardlink":
        import os
        target.unlink(); os.link(external, target)
    else:
        folder = target.parent
        outside = tmp_path / "outside-folder"
        folder.rename(outside); folder.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        record.build(project, tmp_path / "rejected", public=True, share_files=[key])
    assert not (tmp_path / "rejected").exists()


@pytest.mark.parametrize("public", [False, True])
def test_copied_snapshot_bytes_must_match_existing_binding(tmp_path, public, monkeypatch):
    project, receipt, views = make_project(tmp_path)
    selected = views[0]
    key = selected.relative_to(project).as_posix()
    original = source_bytes(project)
    copy = record.shutil.copyfile

    def corrupted_copy(source, destination, *args, **kwargs):
        result = copy(source, destination, *args, **kwargs)
        if Path(source) == selected:
            Path(destination).write_bytes(b"corrupted while copying")
        return result

    monkeypatch.setattr(record.shutil, "copyfile", corrupted_copy)
    output = tmp_path / "rejected"
    with pytest.raises(ValueError, match="Bound native release file changed"):
        record.build(project, output, public=public, share_files=[key])
    assert not output.exists() and source_bytes(project) == original


def test_confidential_marker_refuses_export_but_allows_local_backup(tmp_path):
    project, receipt, views = make_project(tmp_path)
    marker = project / "input/confidential"; marker.parent.mkdir(); marker.touch()
    key = views[0].relative_to(project).as_posix()
    with pytest.raises(ValueError, match="confidential"):
        record.build(project, tmp_path / "public", public=True, share_files=[key])
    assert not (tmp_path / "public").exists()
    assert record.build(project, tmp_path / "local")[0] == "PASS"


def test_explicit_backup_preserves_symlinks_and_existing_verdict(tmp_path):
    project, receipt, views = make_project(tmp_path, status="PASS_WITH_WAIVERS")
    external = tmp_path / "outside"; external.write_text("outside")
    (project / "link").symlink_to(external)
    output = tmp_path / "backup"
    assert record.build(project, output, copy_project=True)[0] == "PASS_WITH_WAIVERS"
    assert (output / "project/link").is_symlink()
    assert (output / "project/link").readlink() == external
    assert (output / "native-result.json").read_bytes() == receipt.read_bytes()
    with pytest.raises(ValueError):
        record.build(project, tmp_path / "public", public=True, share_files=[views[0].relative_to(project).as_posix()], copy_project=True)


def test_output_never_overwrites_or_writes_inside_source(tmp_path):
    project, receipt, views = make_project(tmp_path)
    present = tmp_path / "present"; present.mkdir(); (present / "keep").write_text("existing")
    for output in (present, project / "inside"):
        with pytest.raises(ValueError):
            record.build(project, output)
    assert (present / "keep").read_text() == "existing" and not (project / "inside").exists()
