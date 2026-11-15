from pathlib import Path
import json
import subprocess
import sys

import pytest


def test_timing_report_without_native_inputs_needs_no_liberty_reader(tmp_path):
    project = tmp_path / "project"
    preparation = project / "work/flow/chip/preparation.json"
    preparation.parent.mkdir(parents=True)
    preparation.write_text(json.dumps({"ports": [{"name": "tx", "direction": "output"}]}))
    directory = tmp_path / "native"
    checks = directory / "tt/checks.rpt"
    checks.parent.mkdir(parents=True)
    checks.write_text("check_setup -verbose\n"
                      "Warning: There is 1 input port missing set_input_delay.\n  tx\n")
    script = Path(__file__).resolve().parents[1] / "flow_native_timing.py"
    code = ("import runpy,sys; sys.modules['libparse']=None; "
            "sys.path.insert(0,sys.argv[1]); sys.argv=sys.argv[2:]; "
            "runpy.run_path(sys.argv[0],run_name='__main__')")
    result = subprocess.run([sys.executable, "-c", code, str(script.parent), str(script),
                             str(directory), "--project", str(project)],
                            capture_output=True, text=True)
    (tmp_path / "argv.json").write_text(json.dumps(result.args, indent=2))
    (tmp_path / "stdout.log").write_text(result.stdout)
    (tmp_path / "stderr.log").write_text(result.stderr)
    (tmp_path / "exit.txt").write_text(str(result.returncode) + "\n")

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["metrics"] == {"unconstrained_endpoints": 0,
                                 "unconstrained_required_paths": 1}
    assert set(report["reports"]) == {str(preparation), str(checks)}
    assert report["observations"] == []
    assert report["native_steps"] == []
    assert report["tool_seconds"] == 0


@pytest.mark.parametrize("content", ["", "/* selected pad library has no entries */\n"],
                         ids=["empty", "comment-only"])
def test_chip_top_refuses_unreadable_selected_liberty(tmp_path, content):
    from test_io_pad_chip_top_gen import GEN, _pdk, _project, _run

    project = _project(tmp_path)
    pdk_root = _pdk(tmp_path / "pdk")
    library = pdk_root / "testpdk/libs.ref/testlib_io/lib/pads.lib"
    library.parent.mkdir()
    library.write_text(content)
    result = _run(GEN, project, pdk_root)
    (tmp_path / "argv.json").write_text(json.dumps(result.args, indent=2))
    (tmp_path / "stdout.log").write_text(result.stdout)
    (tmp_path / "stderr.log").write_text(result.stderr)
    (tmp_path / "exit.txt").write_text(str(result.returncode) + "\n")

    report = project / "reports/phase3/io_pad_chip_top.json"
    assert report.exists(), result.stdout + result.stderr
    record = json.loads(report.read_text())
    assert result.returncode == 1, result.stdout + result.stderr
    assert record["verdict"] == "REFUSE"
    assert record["rule"] == "IO_TIMING_MODEL_UNREADABLE"
    assert any(str(library) in finding and "No entries found in liberty file" in finding
               for finding in record["findings"])


def test_clock_settings_omit_unusable_capacitance_unit(tmp_path):
    from flow_clock_geometry import clock_settings

    library = tmp_path / "cells.lib"
    library.write_text('library(cells) { capacitive_load_unit(1); cell(BUF) { '
                       'pin(A) { direction:input; capacitance:0.01; } '
                       'pin(Y) { direction:output; function:"A"; } } }')
    technology = tmp_path / "technology.lef"
    technology.write_text("MANUFACTURINGGRID 0.005 ;\n")
    config = {"MAX_CAPACITANCE_CONSTRAINT": 0.1, "STA_CORNERS": ["nom"],
              "CLOCK_WIRE_RC_LAYERS": ["M1"],
              "LAYERS_RC": {"*": {"M1": {"cap": 0.01}}},
              "LIB": {"*": [str(library)]}, "TECH_LEFS": [str(technology)]}

    assert clock_settings(config) == {}


def test_chip_top_routes_when_only_liberty_reader_is_missing(tmp_path, monkeypatch):
    import importlib.util
    import io_pad_chip_top_gen as pads
    import librelane_contract as native

    original = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name: None if name == "libparse" else original(name))
    monkeypatch.delenv("EDA_CONTAINER", raising=False)
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setattr(native, "resolve_image", lambda project: "ghcr.io/vibeic/vibeic-eda:0.4.94")

    def native_command(*args, **kwargs):
        raise RuntimeError("ROUTED_MISSING_LIBERTY_READER")

    def local_consumer(*args, **kwargs):
        raise AssertionError("consumer executed without its native Liberty reader")

    monkeypatch.setattr(native, "native_tool_command", native_command)
    monkeypatch.setattr(pads, "run", local_consumer)
    with pytest.raises(RuntimeError, match="ROUTED_MISSING_LIBERTY_READER"):
        pads.main([str(tmp_path)])
