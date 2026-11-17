"""Native-state reporting contract; synthetic unit files never run as a design."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_macro_top_run as producer
from analog_native_flow import _a18_metrics


@pytest.fixture
def execute_report(tmp_path, monkeypatch):
    pytest.importorskip("librelane")
    import librelane.flows
    from librelane.steps import Step
    from librelane.state import State, DesignFormat
    from librelane.common import Path as LanePath
    import analog_macro_top_pdn as pdn

    source = tmp_path / "synthetic-unit-view"
    source.write_text("Synthetic serialization fixture, never native physical evidence.\n")
    generated = {"execution": {"pdk": "native_pdk", "pdk_root": str(tmp_path),
                               "scl": "native_scl", "pad": "native_pad"},
                 "config": {}, "netlist": str(source), "core_module": "supply_core", "inputs": []}
    record = tmp_path / producer.RECORD
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps(generated))
    intent = tmp_path / producer.DEST / "pdn_intent.json"
    intent.parent.mkdir(parents=True)
    intent.write_text(json.dumps({"rails": {"SUPPLY": "POWER", "RETURN": "GROUND"}}))
    (tmp_path / "macro_top").mkdir()
    monkeypatch.setattr(producer.tempfile, "current_run", lambda: tmp_path)
    metrics = {}
    checks = []

    class NativeStateFlow:
        def __init__(self, *args, **kwargs):
            pass

        def start(self, **kwargs):
            formats = (DesignFormat.ODB, DesignFormat.DEF, DesignFormat.NETLIST,
                       DesignFormat.POWERED_NETLIST, DesignFormat.SDC, DesignFormat.KLAYOUT_GDS)
            return State({view: LanePath(str(source)) for view in formats}, metrics=metrics)

    def check(*args):
        checks.append(args)

    monkeypatch.setattr(librelane.flows, "SequentialFlow", NativeStateFlow)
    monkeypatch.setattr(Step.factory, "get", lambda name: object)
    monkeypatch.setattr(Step.factory, "register", lambda: lambda cls: cls)
    monkeypatch.setattr(producer.shutil, "which", lambda value: sys.executable)
    monkeypatch.setattr(pdn, "check", check)

    def run(pg=0, pins=0, fail_check=False, stand_in=False, execution=None):
        generated["stand_in"] = stand_in
        if execution is not None:
            generated["execution"] = execution
        record.write_text(json.dumps(generated))
        metrics.update({"design__power_grid_violation__count": pg,
                        "design__disconnected_pin__count": pins, "route__drc_errors": 0})
        if fail_check:
            def failed(*args):
                raise subprocess.CalledProcessError(1, ["native-postroute-check"])
            monkeypatch.setattr(pdn, "check", failed)
        result = producer.execute(tmp_path)
        assert len(checks) == 1
        assert set(checks[0][1]) == {"SUPPLY", "RETURN"}
        return result

    return run


@pytest.mark.parametrize("pg,pins,expected", [(0, 0, 0), (0, 2, 2), (3, 0, 3), (2, 3, 5)])
def test_postroute_native_counts_reach_existing_metric_consumer(tmp_path, execute_report, pg, pins, expected):
    report = execute_report(pg, pins)
    measured = _a18_metrics(tmp_path, report)["metrics"]
    connectivity = measured["analog_top_pad_core_connectivity_errors"]
    assert connectivity.get("value") == expected
    assert connectivity["status"] == ("PASS" if expected == 0 else "FAIL")
    assert measured["analog_sensitive_route_constraints"]["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("invalid", [False, -1, None, 0.5])
@pytest.mark.parametrize("field", ["pg", "pins"])
def test_invalid_native_count_does_not_become_connectivity_zero(tmp_path, execute_report, invalid, field):
    report = execute_report(**{field: invalid})
    connectivity = _a18_metrics(tmp_path, report)["metrics"]["analog_top_pad_core_connectivity_errors"]
    assert connectivity["status"] == "NOT_MEASURED"
    assert "value" not in connectivity


def test_failed_native_postroute_check_cannot_publish_zero(execute_report):
    with pytest.raises(subprocess.CalledProcessError):
        execute_report(fail_check=True)


def test_declared_standin_cannot_publish_actual_dut_connectivity(tmp_path, execute_report):
    report = execute_report(stand_in=True)
    connectivity = _a18_metrics(tmp_path, report)["metrics"]["analog_top_pad_core_connectivity_errors"]
    assert connectivity["status"] == "NOT_MEASURED"
    assert "value" not in connectivity


@pytest.mark.parametrize("block_count", [1, 3])
@pytest.mark.parametrize("pins", [0, 2])
@pytest.mark.parametrize("executed", [True, False])
def test_die_connectivity_reaches_public_table_once(tmp_path, monkeypatch, execute_report,
                                                   block_count, pins, executed):
    import flow_native_analog as bridge
    import analog_native_flow as native
    from flow_engine import measure
    from test_flow_native_analog import CapturedCommands, project_at

    report = execute_report(pins=pins)
    acceptance = _a18_metrics(tmp_path, report)
    project = project_at(tmp_path)
    blocks = [{"name": "cell_" + str(index), "type": "ldo"} for index in range(block_count)]
    (project / "phase1/generated_docs/L5_ADI_SPEC.json").write_text(json.dumps({"analog_blocks": blocks}))
    output = tmp_path / "public-row"
    output.mkdir()
    calls = []

    def dispatch(*args):
        ran = executed and not calls
        calls.append(args)
        return {"status": acceptance["status"], "measurements": acceptance,
                "native_ran": ran, "outputs": []}

    monkeypatch.setattr(native, "_dispatch", dispatch)
    result = bridge.execute(project, output, {"step": "analog_top_interconnect_pads_and_power"},
                            CapturedCommands(output))
    key = "analog_top_pad_core_connectivity_errors"
    if not executed:
        assert key not in result["metrics"]
    else:
        assert result["metrics"][key] == pins
        metric = measure([{"metric": key, "operator": "==", "limit": 0}],
                         result["metrics"], {}, {"always": True}, project)[0]
        assert metric["value"] == pins
        assert metric["status"] == ("PASS" if pins == 0 else "FAIL")
    assert "analog_sensitive_route_constraints" not in result["metrics"]
