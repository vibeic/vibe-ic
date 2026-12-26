import gzip
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine
import release_record as record


@pytest.fixture
def project(tmp_path, monkeypatch):
    tool = {"kind": "adapter", "destination": "kit", "formats": {"gds": ".gds", "nl": ".v"}}
    selected = [{"name": "first", "tool": {"kind": "command"}}, {"name": "design_release", "tool": tool}]
    monkeypatch.setattr(engine, "select_steps", lambda *args: selected)
    (tmp_path / "kit").mkdir()
    for suffix in (".gds", ".v"):
        (tmp_path / "kit" / ("top" + suffix)).write_bytes(b"layout")
    files = record.retain(tmp_path, tool, "top")
    for step in selected:
        row = dict(name=step["name"], status="PASS", tool_ran=True, tool_exit_code=0,
                   metrics=[], detail="/scratch/private_user/work/secret user@worker.local")
        if row["name"] == "design_release":
            row.update(release_files=files)
        engine.write_json(tmp_path / "steps" / row["name"] / "result.json", row)
    engine.write_json(tmp_path / "reports/flow_engine.json", dict(route={}, features={}, steps=[]))
    return tmp_path


@pytest.mark.parametrize("damage", ["missing", "changed", "NOT_MEASURED", "archive"])
def test_refuse(project, damage):
    layout = project / "kit/top.gds"
    if damage == "missing":
        layout.unlink()
    elif damage == "changed":
        layout.write_bytes(b"edited")
    elif damage == "archive":
        next((project / "reports/release").glob("*.gz")).write_bytes(gzip.compress(b"edited"))
    else:
        path = project / "steps/first/result.json"
        engine.write_json(path, dict(json.loads(path.read_text()), status=damage))
    with pytest.raises(ValueError):
        record.check(project)


def test_public_text(project):
    assert len(list((project / "reports/release").glob("*.gz"))) == 1
    output = project.parent / (project.name + "-record")
    record.build(project, output, "Measured on the supplied design.")
    row = json.loads((output / "steps/first/result.json").read_text())
    assert "private_user" not in row["detail"] and "worker.local" not in row["detail"]
    assert row["status"] == "PASS"


def test_distinct_private_keys_and_identity():
    data = {"host": "worker.internal", "user": "private_name", "login": None,
            "/scratch/sample/a": 1, "/scratch/sample/b": 2}
    text = record.clean(json.dumps(data))
    assert "worker.internal" not in text and "private_name" not in text
    assert "sample" not in text and len(json.loads(text)) == len(data)


def test_announce_and_author(project, capsys):
    report = dict(steps=[dict(name="design_release")], selected=1)
    report["pass"] = 1
    record.announce(project, report)
    line = capsys.readouterr().out
    assert "Chip passed" in line and "reports/release" in line and "release_record.py" in line
    with pytest.raises(ValueError, match="author"):
        record.build(project, project.parent / "record", "TODO")
    (project / "kit/top.gds").unlink()
    record.announce(project, report)
    assert not capsys.readouterr().out


def test_legacy_needs_original_hashes(project):
    path = project / "steps/design_release/result.json"
    row = json.loads(path.read_text())
    row.pop("release_files")
    engine.write_json(path, row)
    with pytest.raises(ValueError):
        record.check(project)


def test_remote_report():
    raw = '{"host":"7build.internal","cwd":"/scratch/alice/My Project/design","user":"guest42"}'
    text = record.clean(raw)
    assert not any(value in text for value in ("7build", "alice", "My Project", "guest42"))
    json.loads(text)


def test_stale_rtl_or_non_execution(project):
    path = project / "steps/design_release/result.json"
    row = json.loads(path.read_text())
    row["gate_evidence"] = {"rtl": {}}
    engine.write_json(path, row)
    rtl = project / "phase2/stage1/rtl/top.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module top; endmodule")
    with pytest.raises(ValueError):
        record.check(project)
    rtl.unlink()
    row["native_steps"] = [{"name": "reader", "ran": False}]
    engine.write_json(path, row)
    with pytest.raises(ValueError):
        record.check(project)


@pytest.mark.parametrize("index", [106, 108])
@pytest.mark.parametrize("legacy", [True, False])
def test_retained_verdict(tmp_path, index, legacy):
    step = engine.read_json(engine.TABLE)["steps"][index]
    tool = step["tool"]
    root = tmp_path / tool["destination"]
    root.mkdir(parents=True)
    for suffix in tool["formats"].values():
        (root / ("part" + suffix)).write_bytes(b"view")
    files = record.retain(tmp_path, tool, "part")
    path = tmp_path / "steps" / step["name"] / "result.json"
    row = dict(name=step["name"], status="PASS", release_files=files,
               gate_evidence={"reports": {key: item["sha256"] for key, item in files.items()}})
    if legacy:
        row.pop("release_files")
    engine.write_json(path, row)
    assert engine.retained_step_result(path)["status"] == "PASS"
    (root / "part.gds").write_bytes(b"edit")
    assert engine.retained_step_result(path)["status"] == "NOT_MEASURED"
    assert engine.read_json(path)["status"] == "PASS"


def test_announce_adopted_project(project, monkeypatch, capsys):
    import flow_explore
    chosen = project.parent / (project.name + "-trial")
    engine.write_json(chosen / "reports/flow_engine.json", {
        "route": {}, "features": {}, "steps": [{"name": "design_release"}], "selected": 1, "pass": 1})
    monkeypatch.setattr(flow_explore, "explore", lambda *args, **kwargs: {
        "selected_project": str(chosen), "selected": "winner", "variants": []})
    assert flow_explore.explore_public(project, level=1, level_source="test") == 0
    line = capsys.readouterr().out
    assert str(project / "reports/release") in line and str(chosen) not in line


def test_preserve_path_separator():
    assert record.clean('DIVIDERCHAR "/" ;') == 'DIVIDERCHAR "/" ;'
