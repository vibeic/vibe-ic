from pathlib import Path
import json
import importlib
import re
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_native_mixed as mixed
import mixed_signal_m3_run as m3
import mixed_signal_top_lvs_run as lvs
import mixed_signal_power_domain_run as power
import _mixed_signal_native as native
from flow_engine import ToolResult, evaluate



@pytest.fixture(autouse=True)
def current_producer_modules():
    global m3, lvs, power, native
    m3 = importlib.import_module("mixed_signal_m3_run")
    lvs = importlib.import_module("mixed_signal_top_lvs_run")
    power = importlib.import_module("mixed_signal_power_domain_run")
    native = importlib.import_module("_mixed_signal_native")

def invoke(tmp_path, step, **kwargs):
    return mixed.execute(tmp_path, tmp_path / "work", {"step": next(name for name, native in mixed.NATIVE_STEPS.items() if native == step), "top": "unit"}, None, **kwargs)


def test_mixed_top_comes_from_documents_before_rtl_exists(tmp_path):
    document = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    document.parent.mkdir(parents=True)
    document.write_text(json.dumps({"top_module": "unit"}))
    assert mixed._top(tmp_path, {}, {}) == "unit"


@pytest.mark.parametrize('declaration', ['block_list', 'L5'])
@pytest.mark.parametrize('complete', [False, True])
def test_interface_audit_is_documentary(tmp_path, declaration, complete):
    root = tmp_path / "phase3/analog"
    (root / "block").mkdir(parents=True)
    if declaration == 'block_list':
        (root / "analog_block_list.json").write_text('{"blocks":[{"name":"block"}]}')
    else:
        docs = tmp_path / 'phase1/generated_docs'
        docs.mkdir(parents=True)
        (docs / 'L5_ADI_SPEC.json').write_text('{"analog_blocks":[{"name":"block"}]}')
    pin = {"name": "a"}
    if complete:
        pin.update(direction="input", type="analog", voltage_domain="1.8V")
    (root / "block/interface.json").write_text(json.dumps({"pins": [pin]}))
    result = invoke(tmp_path, "M01")
    assert result["ran"] and result["metrics"] == {}
    assert "no electrical measurement" in result["detail"]
    report = json.loads(Path(result["reports"][0]).read_text())
    assert report["summary"]["errors"] == (0 if complete else 1)
    assert report["passed"] is complete
    assert any(item["severity"] == "ERROR" for item in report["findings"]) is not complete
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"


@pytest.mark.parametrize("step", ["M02", "M06", "M08"])
def test_scenarios_keep_native_numbers_and_coverage_gap(tmp_path, monkeypatch, step):
    def produce(project, top, container):
        assert top == "unit" and container == "host"
        for kind, rel in m3.OUTPUTS.items():
            path = project / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"scenarios": [{"id": "s", "metrics": {"voltage": 1.25}}]} if kind == "cosim" else {"blockers": ["noise unavailable"]}))
        return {"verdict": "NOT_MEASURED", "execution": [{"command": ["ngspice"], "exit_code": 0}]}
    monkeypatch.setattr(m3, "produce", produce)
    result = invoke(tmp_path, step)
    assert result["ran"] and result["metrics"]["s.voltage"] == 1.25
    assert "noise unavailable" in result["detail"]
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"


@pytest.mark.parametrize("step", ["M03", "M07"])
def test_lvs_reports_real_comparison(tmp_path, monkeypatch, step):
    monkeypatch.setattr(lvs, "resolve_top", lambda p, top: (top, "declared"))
    monkeypatch.setattr(lvs, "resolve_pdk", lambda p, pdk: (pdk, "declared"))
    def run(project, top, container, pdk, **kwargs):
        assert (top, pdk, container) == ("unit", "tech", "host")
        return {"verdict": "FAIL", "compared": True, "lvs_report": "reports/lvs.rpt", "reason": "net mismatch"}
    monkeypatch.setattr(lvs, "run", run)
    result = invoke(tmp_path, step, config={"PDK": "tech"})
    assert result["ran"] and evaluate(ToolResult(**result), []) == "FAIL"


def test_lvs_refusal_is_not_a_comparison(tmp_path, monkeypatch):
    monkeypatch.setattr(lvs, "resolve_top", lambda p, top: (top, "declared"))
    monkeypatch.setattr(lvs, "resolve_pdk", lambda p, pdk: (None, "unknown"))
    monkeypatch.setattr(lvs, "run", lambda *a, **k: {"verdict": "FAIL", "compared": False, "reason": "missing GDS"})
    result = invoke(tmp_path, "M03")
    assert not result["ran"] and "missing GDS" in result["detail"]
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"


def test_power_uses_native_structural_producer(tmp_path, monkeypatch):
    monkeypatch.setattr(power, "inputs", lambda p, top: ({"upf": p / "unit.upf", "netlist": p / "unit.v"}, [p / "cells.lib"]))
    monkeypatch.setattr(power, "power_model", lambda *a: None)
    monkeypatch.setattr(power, "library_cells", lambda *a: None)
    def run(script, work, container):
        (work / "netlist.json").write_text('{}')
        (work / "yosys.log").write_text('done')
        return 0
    monkeypatch.setattr(power, "run_tool", run)
    monkeypatch.setattr(power, "derive", lambda *a: {"power_domain.json": {"examined_cells": 7}})
    result = invoke(tmp_path, "M04")
    assert result["ran"] and result["metrics"]["examined_cells"] == 7
    assert evaluate(ToolResult(**result), []) == "PASS"



def test_power_missing_protection_is_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(power, "inputs", lambda p, top: ({"upf": p / "unit.upf", "netlist": p / "unit.v"}, [p / "cells.lib"]))
    monkeypatch.setattr(power, "power_model", lambda *a: None)
    monkeypatch.setattr(power, "library_cells", lambda *a: None)
    def run(script, work, container):
        (work / "netlist.json").write_text('{}')
        return 0
    monkeypatch.setattr(power, "run_tool", run)
    def derive(*args):
        raise power.Refusal("MISSING_ISOLATION_CELL", "unprotected crossing")
    monkeypatch.setattr(power, "derive", derive)
    result = invoke(tmp_path, "M04")
    assert result["ran"] and "MISSING_ISOLATION_CELL" in result["detail"]
    assert evaluate(ToolResult(**result), []) == "FAIL"


def test_substrate_gap_is_explicit(tmp_path):
    result = invoke(tmp_path, "M05")
    assert not result["ran"] and "M05_SUBSTRATE_SUPPLY_MODEL_UNSUPPORTED_OPEN_DEFAULT" in result["detail"]


def test_signoff_reports_missing_native_sources(tmp_path):
    result = invoke(tmp_path, "M09")
    assert not result["ran"]
    for name in ("drc", "lvs", "antenna", "density", "scenarios"):
        assert name + ": native result absent" in result["detail"]
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"


def test_signoff_reuses_lvs_and_preserves_state_count_scope(tmp_path):
    path = tmp_path / "steps/complete_top_level_layout_assembly/result.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"status": "PASS", "tool_ran": True,
                                "tool_exit_code": 0, "native_metrics": {}}))
    state = {"metrics": {"magic__drc_error__count": 3}}
    result = invoke(tmp_path, "M09", state=state)
    assert result["ran"] and result["metrics"]["magic__drc_error__count"] == 3
    assert "merged-top DRC was not measured" in result["detail"]
    assert result["native_steps"][0]["reused"]
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"


def test_signoff_preserves_failed_merged_lvs(tmp_path):
    path = tmp_path / "steps/complete_top_level_layout_assembly/result.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"status": "FAIL", "tool_ran": True,
                                "tool_exit_code": 1, "native_metrics": {}}))
    result = invoke(tmp_path, "M09")
    assert result["ran"] and evaluate(ToolResult(**result), []) == "FAIL"


def test_native_scenarios_do_not_require_schema_or_unrelated_input_binding(tmp_path, monkeypatch):
    path = tmp_path / "input/mixed_signal/native.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "digital": {"netlist": "input/mixed_signal/design.v", "clock": "clk", "reset_n": "rst",
                    "drive": "drive", "sense": "sense", "response": "response"},
        "analog": {"netlist": "input/mixed_signal/model.sp", "subckt": "receiver", "ports": ["drive", "sense"],
                   "drive_low_v": 0, "drive_high_v": 1.2, "drive_transition_ns": 0.1,
                   "adc_low_v": 0.95, "adc_high_v": 1.1}}))
    (path.parent / "design.v").write_text("module unit(input clk,rst,sense,output drive,response); endmodule\n")
    (path.parent / "model.sp").write_text(".subckt receiver drive sense\nR1 drive sense 1k\n.ends receiver\n")
    rows = [{"id": "s", "native": {"clock_period_ns": 10, "tran_step_ns": 1,
                "measure_from_ns": 1, "cycles": 3},
             "criteria": [{"native_metric": "settled_voltage_min_v", "min": 1.0}]}]
    monkeypatch.setattr(m3, "plan", lambda project: rows)
    def forbidden(*args):
        raise AssertionError("unrelated hash census was requested")
    monkeypatch.setattr(m3, "inputs", forbidden)
    calls = []
    class Engine:
        def __init__(self, *args):
            self.execution, self.versions = [], {}
        def version(self, *args):
            pass
        def run(self, command, log, stage, cwd=None):
            calls.append(command[0])
            work = log.parent
            if command[0] == "vvp":
                tb = work / ("drive_tb.v" if "drive.vvp" in command[1] else "response_tb.v")
                token = re.search(r"M3RUN ([a-f0-9]+)", tb.read_text()).group(1)
                observations = (f"M3RUN {token}\n" + "".join(
                    f"M3OBS k={k} t={5 + 10*k}.000 drive=0 sense=0 response=0\n" for k in range(3))
                    + f"M3DONE {token}\n")
                log.write_text(observations)
            elif command[0] == "ngspice":
                (work / "wave.txt").write_text("0 0.9\n1e-8 0.9\n2e-8 0.9\n3e-8 0.9\n")
            self.execution.append({"command": command, "exit_code": 0, "stage": stage,
                                   "peak_rss_kib": 1000, "peak_rss_basis": "this child"})
    monkeypatch.setattr(native, "Engine", Engine)
    monkeypatch.setattr(native, "interface_si", lambda *args: {"verdict": "NOT_MEASURED", "blockers": ["noise absent"]})
    result = invoke(tmp_path, "M02")
    assert calls == ["iverilog", "vvp", "ngspice", "iverilog", "vvp"]
    assert result["ran"] and result["metrics"]["s.settled_voltage_min_v"] == 0.9
    assert result["metrics"]["s.settled_voltage_min_v.min"] == 1.0
    assert evaluate(ToolResult(**result), []) == "FAIL"
    assert not (tmp_path / m3.RECEIPT).exists()


def test_signoff_reads_worker_output_before_result_publication(tmp_path):
    path = tmp_path / "steps/complete_top_level_layout_assembly/native_1/mixed_results.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"step": "M07", "result": {"ran": True, "exit_code": 1,
        "metrics": {}, "detail": "LVS mismatch", "native_steps": [{"status": "FAIL"}]}}))
    result = invoke(tmp_path, "M09")
    assert result["ran"] and str(path) in result["reports"]
    assert evaluate(ToolResult(**result), []) == "FAIL"


def test_native_contract_preserves_declared_top(tmp_path):
    path = tmp_path / "input/mixed_signal/native.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"top": "wrapper", "scope": "declared_model_component"}))
    assert native.contract(tmp_path, "different_top")["top"] == "wrapper"


def _earlier_run_layout(tmp_path):
    """A direct-PnR layout an earlier (phase-3 runner) run left, and this run's
    routing row, which failed and published nothing there."""
    pnr = tmp_path / "phase3/stage3/pnr"
    pnr.mkdir(parents=True)
    (pnr / "routed.def").write_text("DESIGN unit ;\n")
    (pnr / "unit_pnr.v").write_text("module unit; endmodule\n")
    result = tmp_path / "steps" / mixed.LAYOUT_PRODUCER / "result.json"
    result.parent.mkdir(parents=True)
    result.write_text(json.dumps({"status": "FAIL", "outputs": [
        f"/work/project/reports/native/20261123-new/{mixed.LAYOUT_PRODUCER}/native_a/openroad.log"]}))


@pytest.mark.parametrize("step", ["M02", "M03", "M04", "M06", "M07", "M08"])
def test_a_digital_layout_an_earlier_run_left_is_not_read(tmp_path, monkeypatch, step):
    _earlier_run_layout(tmp_path)
    def forbidden(*args, **kwargs):
        raise AssertionError("an earlier run's layout must not reach the tool")
    for module, name in ((m3, "produce"), (lvs, "run"), (power, "inputs")):
        monkeypatch.setattr(module, name, forbidden)
    result = invoke(tmp_path, step, config={"PDK": "tech"})
    assert not result["ran"] and mixed.LAYOUT_PRODUCER in result["detail"]
    assert "phase3/stage3/pnr" in result["detail"]
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"


def test_signoff_does_not_reuse_an_earlier_runs_native_packet(tmp_path):
    # The assembly row has no current result; a packet an earlier run left in
    # reports/native is not this run's LVS and must not FAIL (or pass) signoff.
    old = tmp_path / "reports/native/20261117-old/complete_top_level_layout_assembly/native_a/mixed_results.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"step": "M07", "result": {"ran": True, "exit_code": 1,
        "metrics": {}, "detail": "LVS mismatch", "native_steps": [{"status": "FAIL"}]}}))
    result = invoke(tmp_path, "M09")
    assert str(old) not in result["reports"]
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"


def test_signoff_reuses_the_native_packet_its_producers_result_owns(tmp_path):
    # Without a readable result.json the packet must still be owned by that
    # row's current result; with it, the result itself is read (main's path).
    packet = tmp_path / "reports/native/20261117-old/complete_top_level_layout_assembly/native_a/mixed_results.json"
    packet.parent.mkdir(parents=True)
    packet.write_text(json.dumps({"step": "M07", "result": {"ran": True, "exit_code": 1,
        "metrics": {}, "detail": "LVS mismatch", "native_steps": [{"status": "FAIL"}]}}))
    result = tmp_path / "steps/complete_top_level_layout_assembly/result.json"
    result.parent.mkdir(parents=True)
    result.write_text(json.dumps({"status": "FAIL", "tool_ran": True, "tool_exit_code": 1,
        "native_metrics": {}, "detail": "LVS mismatch", "outputs": [str(packet)]}))
    signoff = invoke(tmp_path, "M09")
    assert str(result) in signoff["reports"]
    assert evaluate(ToolResult(**signoff), []) == "FAIL"


def test_a_netlist_the_native_contract_declares_is_an_input_not_a_lookup(tmp_path, monkeypatch):
    # The declared-component contract names its digital netlist, which may sit
    # in the phase-3 directory; reading what the design input names is not a
    # lookup. Any other layout file there is still an earlier run's.
    _earlier_run_layout(tmp_path)
    (tmp_path / "phase3/stage3/pnr/routed.def").unlink()
    contract = tmp_path / "input/mixed_signal/native.json"
    contract.parent.mkdir(parents=True)
    contract.write_text(json.dumps({"top": "unit", "digital": {"netlist": "phase3/stage3/pnr/unit_pnr.v",
                                                                "extra_sources": []},
                                    "analog": {"netlist": "input/mixed_signal/receiver.sp", "dependencies": []}}))
    calls = []
    def produce(project, top, container):
        calls.append(top)
        return {"verdict": "NOT_MEASURED", "execution": [{"command": ["ngspice"], "exit_code": 0}]}
    monkeypatch.setattr(m3, "produce", produce)
    assert mixed._earlier_layout(tmp_path) == []
    invoke(tmp_path, "M02")
    assert calls == ["unit"]
    (tmp_path / "phase3/stage3/pnr/routed.def").write_text("DESIGN unit ;\n")
    result = invoke(tmp_path, "M02")
    assert calls == ["unit"] and mixed.LAYOUT_PRODUCER in result["detail"] and "routed.def" not in str(result["reports"])


def _earlier_run_analog(tmp_path):
    """Analog records an earlier run left: the A8 hardmacro views and the A7 post-layout
    record (written only by the standalone analog runner, never by a table row)."""
    hard = tmp_path / "phase3/analog/hardmacro/blk"
    hard.mkdir(parents=True)
    (hard / "blk.gds").write_text("gds")
    (hard / "blk.v").write_text("module blk(input a); endmodule\n")
    block = tmp_path / "phase3/analog/blk"
    block.mkdir(parents=True)
    (block / "a7_post_layout.json").write_text(json.dumps({"corners": []}))
    # This run's views row ran and published nothing under the hardmacro folder.
    result = tmp_path / "steps" / mixed.HARDMACRO_PRODUCER / "result.json"
    result.parent.mkdir(parents=True)
    result.write_text(json.dumps({"status": "FAIL", "reports": [
        "/work/project/reports/native/20261123-new/analog_characterized_views/native_a/analog_results.json"]}))
    return hard, block


@pytest.mark.parametrize("step", ["M02", "M03", "M06", "M07", "M08"])
def test_analog_records_an_earlier_run_left_are_not_read(tmp_path, monkeypatch, step):
    _earlier_run_analog(tmp_path)
    def forbidden(*args, **kwargs):
        raise AssertionError("an earlier run's analog record must not reach the tool")
    for module, name in ((m3, "produce"), (lvs, "run")):
        monkeypatch.setattr(module, name, forbidden)
    result = invoke(tmp_path, step, config={"PDK": "tech"})
    assert not result["ran"] and "phase3/analog/" in result["detail"]
    assert "not this run's result" in result["detail"]
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"


def test_analog_records_this_runs_rows_published_are_read(tmp_path, monkeypatch):
    # The views row's current result names the package folder (as the analog adapter
    # publishes it, under the container's project path); the A7 record is a declared
    # input of the native contract.
    hard, block = _earlier_run_analog(tmp_path)
    result = tmp_path / "steps" / mixed.HARDMACRO_PRODUCER / "result.json"
    result.write_text(json.dumps({"status": "PASS", "reports": ["/work/project/phase3/analog/hardmacro/blk"]}))
    contract = tmp_path / "input/mixed_signal/native.json"
    contract.parent.mkdir(parents=True)
    contract.write_text(json.dumps({"top": "unit", "digital": {"netlist": "x.v"},
                                    "analog": {"netlist": "y.sp", "dependencies": ["phase3/analog/blk/a7_post_layout.json"]}}))
    assert mixed._earlier_analog(tmp_path) == []
    calls = []
    monkeypatch.setattr(lvs, "run", lambda *args, **kwargs: calls.append(args) or {"verdict": "SKIP", "reason": "x"})
    invoke(tmp_path, "M03", config={"PDK": "tech"})
    assert calls
    # Without the declaration, the A7 record (no table row writes it) is refused.
    contract.unlink()
    assert [path for path, _ in mixed._earlier_analog(tmp_path)] == [block / "a7_post_layout.json"]


def test_the_power_domain_step_does_not_read_analog_records(tmp_path, monkeypatch):
    _earlier_run_analog(tmp_path)
    calls = []
    monkeypatch.setattr(power, "inputs", lambda *args, **kwargs: calls.append(1) or (_ for _ in ()).throw(ValueError("stop")))
    invoke(tmp_path, "M04")
    assert calls == [1]


@pytest.mark.parametrize("current, expected", [
    ('{"status":', "NOT_MEASURED"),
    ('[]', "NOT_MEASURED"),
    ('{"status": "FAIL", "tool_ran": true, "tool_exit_code": 1}', "FAIL"),
])
def test_signoff_does_not_replace_damaged_result_with_unowned_worker_output(tmp_path, current, expected):
    producer = tmp_path / "steps/complete_top_level_layout_assembly"
    packet = producer / "native_old/mixed_results.json"
    packet.parent.mkdir(parents=True)
    packet.write_text(json.dumps({"step": "M07", "result": {"ran": True, "exit_code": 1,
        "metrics": {}, "detail": "Old LVS mismatch", "native_steps": [{"status": "FAIL"}]}}))
    (producer / "result.json").write_text(current)

    result = invoke(tmp_path, "M09")
    assert evaluate(ToolResult(**result), []) == expected
    assert str(packet) not in result["reports"]
