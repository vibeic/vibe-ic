"""A18 consumer controls with synthetic artifacts, never native qualification."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_native_flow as native
from programs.tests.test_analog_macro_top import declaration

RUN_RECORD = "reports/phase3/analog_macro_top_run.json"
LIMITS = "requirements/analog_top_route/analog_sensitive_route_constraints.json"


def put(root, relative, value):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) if isinstance(value, dict) else value)
    return path


@pytest.fixture
def carrier(tmp_path):
    root = tmp_path
    declaration(root)
    core = put(root, "phase3/analog/core/core.gds", "synthetic-core")
    l9_path = root / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9 = json.loads(l9_path.read_text())
    l9["macros"]["stage_alpha"]["gds"] = str(core.relative_to(root))
    l9_path.write_text(json.dumps(l9))
    top = put(root, "top/top.gds", "synthetic-top")
    extracted = put(root, "top/top.extracted.spice", "synthetic-top-pex")
    put(root, LIMITS, {"limits": {"VREF": {"max": 10}}, "units": {"VREF": "um"}})
    evidence = {"component_status": "PASS", "outputs": [str(top), str(extracted)],
        "checks": {"analog_top_pad_core_connectivity_errors": 0},
        "route_measurements": [{"net": "VREF", "length_um": 9}]}

    def run_case(returncode=0, missing_outputs=(), emit_receipt=True):
        def run(*args, **kwargs):
            if emit_receipt:
                put(root, RUN_RECORD, evidence)
            return {"returncode": returncode, "missing_outputs": list(missing_outputs),
                    "outputs": [str(top), str(extracted), str(root / RUN_RECORD)]}
        return native._views("A18", root, {"name": "core"},
            {"features": {}, "config": {"analog_top": {}}}, run)
    return root, evidence, run_case


def test_positive_measured_values(carrier):
    _, _, run = carrier
    result = run()
    assert result["measurements"]["status"] == "PASS", result
    assert result["status"] == "PASS"


def test_missing_pad_core_connection_fails(carrier):
    _, evidence, run = carrier
    evidence["checks"]["analog_top_pad_core_connectivity_errors"] = 1
    result = run()
    assert result["measurements"]["metrics"]["analog_top_pad_core_connectivity_errors"]["status"] == "FAIL"
    assert result["status"] == "FAIL", result


def test_measured_route_exceeds_source_limit_fails(carrier):
    _, evidence, run = carrier
    evidence["route_measurements"][0]["length_um"] = 11
    result = run()
    assert result["measurements"]["metrics"]["analog_sensitive_route_constraints"]["status"] == "FAIL"
    assert result["status"] == "FAIL", result


@pytest.mark.parametrize("fault", ["absent_limits", "absent_measurements", "wrong_unit",
    "nan", "negative_length", "boolean_count", "missing_net", "duplicate_net",
    "boolean_limit", "reversed_limits"])
def test_incomplete_measurements_refuse(carrier, fault):
    root, evidence, run = carrier
    row = evidence["route_measurements"][0]
    limits_path = root / LIMITS
    limits = json.loads(limits_path.read_text())
    if fault == "absent_limits":
        limits_path.unlink()
    elif fault == "absent_measurements":
        evidence.pop("route_measurements")
    elif fault == "wrong_unit":
        limits["units"]["VREF"] = "mm"
    elif fault == "nan":
        row["length_um"] = float("nan")
    elif fault == "negative_length":
        row["length_um"] = -1
    elif fault == "boolean_count":
        evidence["checks"]["analog_top_pad_core_connectivity_errors"] = False
    elif fault == "missing_net":
        row["net"] = "UNDECLARED"
    elif fault == "duplicate_net":
        evidence["route_measurements"].append(dict(row))
    elif fault == "boolean_limit":
        limits["limits"]["VREF"]["max"] = True
    elif fault == "reversed_limits":
        limits["limits"]["VREF"] = {"min": 11, "max": 10}
    if fault != "absent_limits":
        limits_path.write_text(json.dumps(limits))
    result = run()
    assert result["measurements"]["status"] == "NOT_MEASURED", result
    assert result["status"] == "NOT_MEASURED", result


def test_producer_failure_survives_missing_limits(carrier):
    root, evidence, run = carrier
    evidence["component_status"] = "FAIL"
    (root / LIMITS).unlink()
    result = run()
    assert result["measurements"]["status"] == "NOT_MEASURED", result
    assert result["status"] == "FAIL"


@pytest.mark.parametrize("limit,value,status", [
    ({"min": 10}, 9, "FAIL"), ({"min": 10}, 10, "PASS"),
    ({"max": 10}, 10, "PASS"), ({"min": 9, "max": 10}, 9, "PASS"),
])
def test_declared_route_bounds_decide(carrier, limit, value, status):
    root, evidence, run = carrier
    put(root, LIMITS, {"limits": {"VREF": limit}, "units": {"VREF": "um"}})
    evidence["route_measurements"][0]["length_um"] = value
    result = run()
    assert result["measurements"]["status"] == status, result
    assert result["status"] == status, result


@pytest.mark.parametrize("execution", [
    {"returncode": 1}, {"missing_outputs": [RUN_RECORD]},
])
def test_native_execution_failure_still_fails(carrier, execution):
    _, _, run = carrier
    result = run(**execution)
    assert result["measurements"]["status"] == "PASS", result
    assert result["status"] == "FAIL", result


def test_missing_receipt_is_not_measured(carrier):
    _, _, run = carrier
    result = run(emit_receipt=False)
    assert result["measurements"]["status"] == "NOT_MEASURED", result
    assert result["status"] == "NOT_MEASURED", result


def test_partial_measurements_remain_visible(carrier):
    root, _, run = carrier
    (root / LIMITS).unlink()
    result = run()
    rows = result["measurements"]["metrics"]
    assert result["status"] == "NOT_MEASURED", result
    assert result["measurements"]["status"] == "NOT_MEASURED", result
    assert rows["analog_top_pad_core_connectivity_errors"]["status"] == "PASS", result
    assert rows["analog_sensitive_route_constraints"]["status"] == "NOT_MEASURED", result



@pytest.mark.parametrize("lengths,expected", [
    ({"VREF": 9, "BIAS": 20}, "PASS"),
    ({"VREF": 11, "BIAS": 20}, "FAIL"),
    ({"VREF": 9}, "NOT_MEASURED"),
])
def test_native_per_net_lengths_reach_public_row(carrier, monkeypatch, lengths, expected):
    import flow_engine as engine
    import flow_native_analog as bridge
    from test_flow_native_analog import CapturedCommands

    project, evidence, run = carrier
    bounds = {"VREF": {"max": 10}, "BIAS": {"min": 20}}
    put(project, LIMITS, {"limits": bounds, "units": dict.fromkeys(bounds, "um")})
    put(project, "phase1/generated_docs/L5_ADI_SPEC.json",
        {"analog_blocks": [{"name": "core", "type": "ldo"}]})
    evidence["route_measurements"] = [
        {"net": net, "length_um": length} for net, length in lengths.items()
    ]
    monkeypatch.setattr(native, "_dispatch", lambda *args: {**run(), "native_ran": True})
    name = "analog_top_interconnect_pads_and_power"
    row = next(item for item in engine.read_json(engine.TABLE)["steps"] if item["name"] == name)
    output = project / "steps" / name
    output.mkdir(parents=True)
    result = bridge.execute(project, output, {"step": name}, CapturedCommands(output))
    measured = engine.measure(row["checks"], result["metrics"], {},
                              {"analog_physical": True, "digital_physical": False}, project)
    route = next(item for item in measured if item["metric"] == "analog_sensitive_route_constraints")
    assert route["status"] == expected
    if expected != "NOT_MEASURED":
        assert {item["net"]: item["value"] for item in route["routes"]} == lengths
        assert {item["net"]: item["limit"] for item in route["routes"]} == bounds
    assert engine.evaluate(engine.ToolResult(**result), measured) == expected
