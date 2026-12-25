"""Neutral tests of native frontend dispatch; native execution is separate."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import shlex

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_config
import synth_frontend


def _module(*, marked=False, children=()):
    return {"attributes": {"top": "00000001"} if marked else {},
            "cells": {str(i): {"type": child} for i, child in enumerate(children)}}


@pytest.fixture
def source(tmp_path):
    pkg = tmp_path / "types.sv"
    pkg.write_text("package p; typedef logic [2:0] word; endpackage\n")
    root = tmp_path / "logic.sv"
    root.write_text("module child import p::*; (input word a, output word y); "
                    "assign y=a; endmodule\n"
                    "module parent import p::*; (input word a, output word y); "
                    "child c(a, y); endmodule\n")
    # Deliberately wrong input order. Native single-unit compilation must
    # receive actual package closure in dependency order.
    return [root, pkg]


def _fake_native(monkeypatch, *, legacy=None, slang=None, slang_rc=0, loadable=False):
    """Model native transport/artifact only; commands must still be correct."""
    calls = []
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.delenv("EDA_CONTAINER", raising=False)
    monkeypatch.setattr(synth_frontend, "_SLANG_PREFIX_CACHE", {})

    def run(command, **kw):
        calls.append(command)
        if command[0] == "bash":
            assert "read_slang" in command[-1]
            if loadable:
                return subprocess.CompletedProcess(command, 1, "", "No such command: read_slang")
            return subprocess.CompletedProcess(command, 0, "1. Executing SLANG frontend.", "")
        assert command[0] == "yosys"
        script = command[-1]
        path = Path(shlex.split(script.rsplit("write_json ", 1)[1])[0])
        if "read_slang" in script:
            if slang_rc:
                return subprocess.CompletedProcess(command, slang_rc, "", "native Slang refused")
            if slang is not None:
                path.write_text(json.dumps({"modules": slang}))
            return subprocess.CompletedProcess(command, 0, "", "")
        if legacy is None:
            return subprocess.CompletedProcess(command, 1, "", "syntax error")
        path.write_text(json.dumps({"modules": legacy}))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(flow_config.subprocess, "run", run)
    return calls


@pytest.mark.parametrize("loadable", [False, True])
def test_valid_sv_uses_actual_ordered_unforced_native_slang(source, monkeypatch, loadable):
    calls = _fake_native(monkeypatch, slang={
        "parent": _module(marked=True, children=["child$parent.c"]),
        "child$parent.c": _module(),
    }, loadable=loadable)
    assert flow_config._authored_rtl_top(source) == ("parent", "yosys read_slang")
    assert len(calls) == 3
    assert "read_verilog -sv" in calls[0][-1]
    script = calls[-1][-1]
    assert ("plugin -i slang;" in script) is loadable
    assert "read_slang --single-unit --keep-hierarchy --no-proc" in script
    assert "--top" not in script and "hierarchy -check" not in script
    assert script.index(str(source[1])) < script.index(str(source[0]))
    assert "-I " + str(source[0].parent) in script


@pytest.mark.parametrize("marks, match", [
    ({"parent": _module(marked=True), "extra": _module(marked=True)}, "extra, parent"),
    ({"parent": _module()}, r"\(none\)"),
])
def test_slang_never_guesses_missing_or_multiple_native_roots(source, monkeypatch, marks, match):
    _fake_native(monkeypatch, slang=marks)
    with pytest.raises(FileNotFoundError, match=match):
        flow_config._authored_rtl_top(source)


@pytest.mark.parametrize("loadable", [False, True])
def test_invalid_or_missing_slang_remains_unresolved(source, monkeypatch, loadable):
    calls = _fake_native(monkeypatch, slang_rc=1, loadable=loadable)
    with pytest.raises(FileNotFoundError, match="native Slang refused"):
        flow_config._authored_rtl_top(source)
    assert len(calls) == 3


def test_no_native_slang_output_is_unresolved(source, monkeypatch):
    _fake_native(monkeypatch)
    with pytest.raises(FileNotFoundError, match="could not resolve"):
        flow_config._authored_rtl_top(source)


def test_ordinary_verilog_uses_unchanged_legacy_path(tmp_path, monkeypatch):
    rtl = tmp_path / "ordinary.v"
    rtl.write_text("module leaf; endmodule\nmodule parent; leaf c(); endmodule\n")
    calls = _fake_native(monkeypatch, legacy={
        "parent": _module(children=["leaf"]), "leaf": _module()})
    assert flow_config._authored_rtl_top([rtl]) == ("parent", "yosys hierarchy -check")
    assert len(calls) == 1
    assert "read_verilog -sv" in calls[0][-1]
    assert "hierarchy -check" in calls[0][-1]


def test_ordinary_ambiguous_hierarchy_does_not_retry_slang(tmp_path, monkeypatch):
    rtl = tmp_path / "ordinary.v"
    rtl.write_text("module one; endmodule\nmodule two; endmodule\n")
    calls = _fake_native(monkeypatch, legacy={"one": _module(), "two": _module()})
    with pytest.raises(FileNotFoundError, match="one, two"):
        flow_config._authored_rtl_top([rtl])
    assert len(calls) == 1


def test_slang_container_route_reads_native_stdout_and_translated_paths(source, monkeypatch):
    import shutil
    from types import SimpleNamespace
    import _container_exec
    import _designs_root

    calls = []
    monkeypatch.setattr(shutil, "which", lambda _: None)
    monkeypatch.setattr(_container_exec, "no_container_route", lambda: False)
    monkeypatch.setattr(_container_exec, "docker_exec_argv",
                        lambda selected, *args, opts=(): ["docker", selected, *opts, *args])
    monkeypatch.setattr(_designs_root, "container_mounts", lambda _: [])
    monkeypatch.setattr(_designs_root, "translate", lambda path, **_: SimpleNamespace(
        ok=True, path="/native/rtl" if Path(path).is_dir() else "/native/rtl/" + Path(path).name))
    monkeypatch.setattr(synth_frontend, "_SLANG_PREFIX_CACHE", {})

    def run(command, **kw):
        calls.append(command)
        assert command[:2] == ["docker", "selected-image"]
        if "bash" in command:
            return subprocess.CompletedProcess(command, 0, "1. Executing SLANG frontend.", "")
        script = command[-1]
        assert script.endswith("write_json /dev/stdout")
        if "read_slang" in script:
            return subprocess.CompletedProcess(command, 0, json.dumps({
                "modules": {"parent": _module(marked=True)}}), "")
        return subprocess.CompletedProcess(command, 1, "", "syntax error")

    monkeypatch.setattr(flow_config.subprocess, "run", run)
    assert flow_config._authored_rtl_top(source, "selected-image") == ("parent", "yosys read_slang")
    assert len(calls) == 3
    script = calls[-1][-1]
    assert "/native/rtl/types.sv /native/rtl/logic.sv" in script
    assert "-I /native/rtl" in script
    assert str(source[0]) not in script


def test_inferred_top_records_actual_native_method_on_existing_l9(source, monkeypatch, tmp_path):
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    for path in source:
        (rtl / path.name).write_bytes(path.read_bytes())
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text("{}")
    _fake_native(monkeypatch, slang={"parent": _module(marked=True)})
    _, top = flow_config._select_rtl_inputs(tmp_path, {})
    assert top == "parent"
    assert json.loads(l9.read_text())["top_module_source"]["method"] == "yosys read_slang"

@pytest.mark.parametrize("attrs", [
    {"top": "00000000"}, {"top": "false"}, {"top": "00000010"},
    {"top": "0000000x"},
])
def test_false_or_noncanonical_mark_cannot_select_a_root(source, monkeypatch, attrs):
    root = _module()
    root["attributes"] = attrs
    _fake_native(monkeypatch, slang={"parent": root})
    with pytest.raises(FileNotFoundError, match="marks disagree"):
        flow_config._authored_rtl_top(source)


@pytest.mark.parametrize("marked_root, marked_child, extra", [
    (False, True, False),  # child mark alone must never select the child
    (True, True, False),   # source-injected child mark conflicts with real root
    (True, False, True),   # a second unmarked root also makes the graph ambiguous
])
def test_native_mark_must_match_actual_module_graph(source, monkeypatch,
                                                    marked_root, marked_child, extra):
    modules = {"parent": _module(marked=marked_root, children=["child$parent.c"]),
               "child$parent.c": _module(marked=marked_child)}
    if extra:
        modules["extra"] = _module()
    _fake_native(monkeypatch, slang=modules)
    with pytest.raises(FileNotFoundError, match="marks disagree"):
        flow_config._authored_rtl_top(source)


def test_false_child_attribute_does_not_count_as_native_top(source, monkeypatch):
    child = _module()
    child["attributes"]["top"] = "00000000"
    _fake_native(monkeypatch, slang={
        "parent": _module(marked=True, children=["child$parent.c"]),
        "child$parent.c": child,
    })
    assert flow_config._authored_rtl_top(source) == ("parent", "yosys read_slang")


@pytest.mark.parametrize("directory", ["source directory", "semi;colon", 'quote"path',
                                      r"back\slash", "control\ncharacter"])
def test_slang_native_unsafe_paths_fail_before_read(tmp_path, monkeypatch, directory):
    rtl = tmp_path / directory
    rtl.mkdir()
    path = rtl / "neutral.sv"
    path.write_text("module parent; endmodule\n")
    calls = _fake_native(monkeypatch, slang={"parent": _module(marked=True)})
    with pytest.raises(FileNotFoundError, match="requires unsafe Yosys command escaping"):
        flow_config._authored_rtl_top([path])
    assert len(calls) == 1  # only the existing legacy attempt; no Slang probe/read


def test_native_root_not_in_authored_source_does_not_record_l9(source, monkeypatch, tmp_path):
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    for path in source:
        (rtl / path.name).write_bytes(path.read_bytes())
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text("{}")
    _fake_native(monkeypatch, slang={"wrong": _module(marked=True)})
    with pytest.raises(FileNotFoundError, match="absent from produced RTL"):
        flow_config._select_rtl_inputs(tmp_path, {})
    assert l9.read_text() == "{}"
