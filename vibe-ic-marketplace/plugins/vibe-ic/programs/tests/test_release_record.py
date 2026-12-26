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


def test_public_text(project, monkeypatch):
    monkeypatch.setattr(record, "public_commit", lambda head: True)
    for path in project.glob("steps/*/result.json"):
        row = engine.read_json(path)
        row["produced_by"] = {"plugin_version": "1.2.3", "plugin_commit": "a" * 40,
                              "image": {"reference": "registry/image@sha256:" + "b" * 64}}
        engine.write_json(path, row)
    assert len(list((project / "reports/release").glob("*.gz"))) == 1
    output = project.parent / (project.name + "-record")
    record.build(project, output, "Measured on the supplied design.", public=True)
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
        record.build(project, project.parent / "record", "TODO", public=True)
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


def test_authored_bytes(project):
    key = "phase2/stage1/formal/property.sv"
    record.write_authored(project, key, b"first", "model-a", "1.2")
    record.write_authored(project, "phase2/stage1/rtl/top.v", b"second", "model-b", "2.0")
    authors = record.authors(project)
    assert authors[key]["version"] == "1.2"
    assert authors["phase2/stage1/rtl/top.v"]["model"] == "model-b"
    (project / key).write_bytes(b"edited")
    with pytest.raises(ValueError, match="changed"):
        record.authors(project)


def test_public_pins(project, monkeypatch):
    with pytest.raises(ValueError, match="commit"):
        record.build(project, project.parent / "missing", "Limitations reviewed.", public=True)
    monkeypatch.setattr(record, "public_commit", lambda head: False)
    for path in project.glob("steps/*/result.json"):
        row = engine.read_json(path)
        row["produced_by"] = {"plugin_version": "1.2.3", "plugin_commit": "a" * 40,
                              "image": {"reference": "registry/image@sha256:" + "b" * 64}}
        engine.write_json(path, row)
    with pytest.raises(ValueError, match="public"):
        record.build(project, project.parent / "private", "Limitations reviewed.", public=True)
    monkeypatch.setattr(record, "public_commit", lambda head: True)
    output = project.parent / "pinned"
    record.build(project, output, "Limitations reviewed.", public=True)
    text = (output / "RESULT.md").read_text()
    assert "v1.2.3" in text and "a" * 40 in text and "sha256:" + "b" * 64 in text
    commands = (output / "rerun.sh").read_text()
    assert "vibe_ic_one_shot_runner.py" in commands and "docker run" in commands
    assert "sha256:" + "b" * 64 in commands and "a" * 40 in commands
    import subprocess
    subprocess.run(["bash", "-n", str(output / "rerun.sh")], check=True)


def test_capture_digest(monkeypatch):
    import flow_ppa_record
    monkeypatch.setenv("VIBEIC_EDA_IMAGE", "registry/image@sha256:" + "b" * 64)
    assert flow_ppa_record.row_record()["image"]["digest"] == "sha256:" + "b" * 64


def test_mixed_sources_fail_closed(project, monkeypatch):
    public = "a" * 40
    monkeypatch.setattr(record, "public_commit", lambda head: head == public)
    producer = dict(plugin_commit=public, plugin_version="1.2.3",
                    image={"reference": "registry/image@sha256:" + "c" * 64})
    rows = {"a": dict(name="a", produced_by=producer),
            "b": dict(name="b", produced_by=dict(producer, plugin_commit="b" * 40))}
    with pytest.raises(ValueError, match="public"):
        record.replay(project, rows, {"route": {}}, "ip", "process", public=True)
    rows["b"]["produced_by"] = dict(producer, image={"reference": "registry/image:latest"})
    with pytest.raises(ValueError, match="digest"):
        record.replay(project, rows, {"route": {}}, "ip", "process", public=True)


def test_public_commit_lookup(monkeypatch):
    import io
    import urllib.request
    sha = "d" * 40

    def lookup(url):
        assert url == "https://api.github.com/repos/vibeic/vibe-ic/commits/" + sha
        stream = io.BytesIO(json.dumps(dict(sha=sha)).encode())
        stream.status = 200
        return stream

    monkeypatch.setattr(urllib.request, "urlopen", lookup)
    assert record.public_commit(sha)
    assert not record.public_commit(sha + "-dirty")
    assert not record.public_commit(None)


@pytest.mark.parametrize("confidential", [False, True])
def test_offline_release(project, monkeypatch, capsys, confidential):
    def blocked(*args, **kwargs):
        pytest.fail("unexpected network access")
    monkeypatch.setattr(record.socket, "socket", blocked)
    monkeypatch.setattr(record.socket, "getaddrinfo", blocked)
    monkeypatch.setattr(record, "public_commit", blocked)
    (project / "input").mkdir()
    if confidential:
        (project / "input/confidential").touch()
    for path in project.glob("steps/*/result.json"):
        row = engine.read_json(path)
        row["produced_by"] = {"plugin_commit": "a" * 40 + "-dirty", "image": {}}
        engine.write_json(path, row)
    record.announce(project, {"steps": [{"name": "first"}, {"name": "design_release"}],
                              "pass": 2, "selected": 2})
    line = capsys.readouterr().out.lower()
    assert all(word in line for word in ("chip passed", "this machine", "cp -r"))
    assert not any(word in line for word in ("benchmark-data", "publish", "public", "github"))
    monkeypatch.setattr(sys, "argv", ["release_record.py", str(project)])
    record.main()
    output = project.with_name(project.name + "-record")
    for path in project.rglob("*"):
        if path.is_file():
            assert (output / "project" / path.relative_to(project)).read_bytes() == path.read_bytes()
    assert "-dirty" in (output / "RESULT.md").read_text()
    assert "plugin_sha256" in json.loads((output / "MANIFEST.json").read_text())
    assert "git " not in (output / "rerun.sh").read_text()
    if confidential:
        with pytest.raises(ValueError, match="confidential"):
            record.build(project, output, "Reviewed.", public=True)


@pytest.mark.parametrize("nested", [False, True])
def test_confidential_comparison_before_lookup(project, monkeypatch, nested):
    previous = project.parent / (project.name + "-old")
    root = previous / "project" if nested else previous
    (root / "input").mkdir(parents=True)
    (root / "input/confidential").touch()
    monkeypatch.setattr(record, "public_commit", lambda _: pytest.fail("remote lookup"))
    with pytest.raises(ValueError, match="confidential"):
        record.build(project, project.parent / "out", "Checked.", previous, public=True)


def test_local_source_hash_includes_tool_scripts(tmp_path, monkeypatch):
    import flow_ppa_record as producer
    monkeypatch.setattr(producer, "PLUGIN", tmp_path)
    script = tmp_path / "programs/tool.ys"
    script.parent.mkdir()
    try:
        producer.plugin_sha256.cache_clear()
        script.write_text("read_verilog a.v")
        first = producer.plugin_sha256()
        script.write_text("read_verilog b.v")
        producer.plugin_sha256.cache_clear()
        assert producer.plugin_sha256() != first
    finally:
        producer.plugin_sha256.cache_clear()


def test_local_replay_separates_producers(project):
    rows = {key: dict(name=key, produced_by={"plugin_sha256": key * 64}) for key in ("a", "b")}
    _, _, script = record.replay(project, rows, {"route": {}}, "ip", "process")
    assert "VIBEIC_PLUGIN_ROOT:?" in script and "VIBEIC_PLUGIN_ROOT_2:?" in script
    assert script.count("--pull=never --network=none") == 2
    import subprocess
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
