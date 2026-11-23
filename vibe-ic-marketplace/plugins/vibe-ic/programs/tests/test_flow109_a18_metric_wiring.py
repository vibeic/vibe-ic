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


@pytest.mark.parametrize("lengths", [(11, 9), (9, 11)])
def test_duplicate_route_measurements_do_not_hide_failure(carrier, lengths):
    _, evidence, run = carrier
    evidence["route_measurements"] = [{"net": "VREF", "length_um": value} for value in lengths]
    result = run()
    metric = result["measurements"]["metrics"]["analog_sensitive_route_constraints"]
    assert metric["length_status"] == "FAIL"
    assert result["status"] == "FAIL"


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
    if fault == "wrong_unit":
        row, = result["measurements"]["metrics"]["analog_sensitive_route_constraints"]["routes"]
        assert row["value"] == 9 and row["unit"] == "um"
        assert "declared length unit" in row["missing"]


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
    ({"VREF": 9, "BIAS": 20}, "ELECTRICAL_MISSING"),
    ({"VREF": 9}, "BOUND_AND_UNIT_MISSING"),
])
def test_native_per_net_lengths_reach_public_row(carrier, monkeypatch, lengths, expected):
    import flow_engine as engine
    import flow_native_analog as bridge
    from test_flow_native_analog import CapturedCommands

    project, evidence, run = carrier
    bounds = {"VREF": {"max": 10}, "BIAS": {"min": 20}}
    declaration = {"limits": bounds.copy(), "units": dict.fromkeys(bounds, "um")}
    electrical = expected in ("ELECTRICAL_MISSING", "BOUND_AND_UNIT_MISSING")
    missing_bound = expected == "BOUND_AND_UNIT_MISSING"
    if electrical:
        declaration.update(per_net_derivation={net: {
            "CL_fF": 30, "max_driver_thevenin_ohm": 100, "max_via_series_ohm": 10,
            "epsilon_V": 1e-6} for net in bounds},
            coupling_limits_fF=dict.fromkeys(bounds, 0.01),
            new_electrical_co_requirements=["Supply disturbance input-referred gain <= 1 V/V.",
                                            "Acquisition window and switch Ron must be verified."])
        expected = "NOT_MEASURED"
    if missing_bound:
        del declaration["limits"]["BIAS"]
        del declaration["units"]["BIAS"]
    put(project, LIMITS, declaration)
    put(project, "phase1/generated_docs/L5_ADI_SPEC.json",
        {"analog_blocks": [{"name": "core", "type": "ldo"}, {"name": "peer", "type": "ldo"}]})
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
    screen = route["length_screen"]
    assert screen["status"] == ("PASS" if electrical and not missing_bound else expected)
    if screen["status"] != "NOT_MEASURED":
        assert {item["net"]: item["value"] for item in screen["routes"]} == lengths
        assert {item["net"]: item["limit"] for item in screen["routes"]} == bounds
    if missing_bound:
        bias = next(item for item in screen["routes"] if item["net"] == "BIAS")
        assert bias["status"] == "NOT_MEASURED" and bias["unit"] == "um"
        assert "bound" in bias["missing"] and "unit" in bias["missing"]
    if electrical:
        rows = route["electrical_requirements"]
        assert all(item["status"] == "NOT_MEASURED" and item["value"] is None for item in rows)
        for net in bounds:
            assert {item["requirement"] for item in rows if item.get("net") == net} == {
                "grounded_wire_capacitance", "driver_thevenin_resistance", "via_series_resistance",
                "settling_error", "coupling_charge"}
        assert {item["requirement"] for item in rows if "net" not in item} == set(
            declaration["new_electrical_co_requirements"])

    assert len(result["native_steps"]) == 1 and result["native_steps"][0]["ran"] is True
    assert engine.evaluate(engine.ToolResult(**result), measured) == expected



@pytest.mark.parametrize("ground,via,wire,wanted", [
    (2, 4, 5, ("PASS", "PASS", "PASS")),
    (20, 14, 25, ("FAIL", "NOT_MEASURED", "NOT_MEASURED")),
    (None, None, None, ("NOT_MEASURED", "NOT_MEASURED", "NOT_MEASURED")),
])
def test_native_cr_publishes_only_the_extracted_model(carrier, ground, via, wire, wanted):
    from flow_engine import TABLE, measure, read_json

    project, evidence, run = carrier
    put(project, LIMITS, {"limits": {"VREF": {"max": 10}}, "units": {"VREF": "um"},
        "assumptions": {"C_envelope_fF_per_um": 1, "R_envelope_ohm_per_um": 2},
        "per_net_derivation": {"VREF": {"CL_fF": 30, "tau_max_s": 5e-9,
            "max_via_series_ohm": 10, "max_driver_thevenin_ohm": 100, "epsilon_V": 1e-6}}})
    corner = {"model": "MinMax0", "index": 0, "pdk_default_corner": "nominal"}
    if ground is not None:
        evidence["route_electrical"] = {"corner": corner, "nets": {"VREF": {
            "grounded_C_fF": ground, "via_R_ohm": via, "wire_R_ohm": wire}}}
    rich = run()["measurements"]["metrics"]
    contract = next(row for row in read_json(TABLE)["steps"]
                    if row["name"] == "analog_top_interconnect_pads_and_power")
    record = next(row for row in measure(contract["checks"], rich, {},
                  {"analog_physical": True, "digital_physical": False}, project)
                  if row["metric"] == "analog_sensitive_route_constraints")
    assert record["status"] == ("FAIL" if wanted[0] == "FAIL" else "NOT_MEASURED")
    items = {row["requirement"]: row for row in record["electrical_requirements"]}
    for key, status, value in zip(("grounded_wire_capacitance", "via_series_resistance",
                                  "wire_series_resistance"), wanted, (ground, via, wire)):
        assert items[key]["status"] == status and items[key]["value"] == value
    assert items["settling_error"]["status"] == "NOT_MEASURED"
    assert items["driver_thevenin_resistance"]["status"] == "NOT_MEASURED"
    if ground is not None:
        assert record["extraction"]["corner"] == corner
        assert items["Other PVT corners were not extracted"]["status"] == "NOT_MEASURED"



@pytest.mark.parametrize("tail,reason", [
    ("*D_NET", "A18_SPEF_NET_HEADER_MALFORMED"),
    ("*D_NET *2 0.066524\n*CAP\n1 *2:1 0.0234467", "A18_SPEF_NET_INCOMPLETE"),
    ("*D_NET *2 0.066524\n*CAP\n1 *2:1 0.0665240864\n*RES\n1 *2:1 *2:2 20",
     "A18_SPEF_NET_INCOMPLETE"),
    ("*D_NET *2 0.066524\n*CAP\n1 *2:1 0.0234467\n*END",
     "A18_SPEF_CAP_TOTAL_MISMATCH"),
    ("*D_NET *2 0.066524\n*CAP\n1 *2:1 broken\n*END", "A18_SPEF_NET_MALFORMED"),
])
def test_openrcx_reader_refuses_incomplete_net_by_name(tmp_path, tail, reason):
    from analog_macro_top_rc import _spef_terms

    path = tmp_path / "route.spef"
    path.write_text("""*C_UNIT 1 PF
*R_UNIT 1 OHM
*NAME_MAP
*1 intact
*2 affected
*D_NET *1 0.0521845
*CAP
1 *1:1 0.032111
2 *1:1 *2:1 0.0200736
*RES
1 *1:1 *1:2 60
*END
""" + tail)
    terms, refusals = _spef_terms(path, {"intact", "affected"})
    assert terms.keys() == {"intact"}
    assert terms["intact"][0] == pytest.approx([32.111])
    assert terms["intact"][1] == [60]
    assert refusals == {"affected": reason}



@pytest.mark.parametrize("control,reason", [
    ("intact", None),
    ("dropped", "A18_SPEF_CAP_TOTAL_MISMATCH"),
    ("malformed_marker", "A18_SPEF_SECTION_MALFORMED"),
])
def test_openrcx_printed_precision_and_section_markers(tmp_path, control, reason):
    from analog_macro_top_rc import _spef_terms

    terms = ["0.0234467", "4.14817e-05", "0.0234467", "0.00550893", "0.00550893",
             "0.00362288", "0.00366347", "0.00064205", "0.000601463", "4e-07"]
    if control == "dropped":
        terms.pop()
    marker = "*CAP trailing-garbage" if control == "malformed_marker" else "*CAP"
    path = tmp_path / "route.spef"
    rows = [f"{i} sense:{i} {term}" for i, term in enumerate(terms, 1)]
    path.write_text("\n".join(["*C_UNIT 1 PF", "*R_UNIT 1 OHM", "*D_NET sense 0.066483",
                              marker, *rows, "*RES", "1 sense:1 sense:2 20", "*END", ""]))
    values, refusals = _spef_terms(path, {"sense"})
    if reason:
        assert values == {}
        assert refusals == {"sense": reason}
    else:
        assert refusals == {}
        assert sum(values["sense"][0]) == pytest.approx(66.4830047)
        assert values["sense"][1] == [20]


@pytest.mark.parametrize("supply,expected", [
    ({"status": "NOT_MEASURED", "reason": "PDK ships no 1.8 V IOVDD characterization"}, "NOT_MEASURED"),
    ({"status": "PASS", "reason": ""}, "PASS"),
    ({"status": "NOT_APPLICABLE", "reason": "no declared pad supply voltage"}, "PASS")])
def test_uncharacterized_pad_supply_is_never_pass(carrier, monkeypatch, supply, expected):
    _, _, run = carrier
    monkeypatch.setattr(native, "_a18_io_supply", lambda project: supply)
    result = run()
    assert result["status"] == expected, result
    assert result["io_supply_characterization"] == supply
    if expected == "NOT_MEASURED":
        assert supply["reason"] in result["detail"]
    else:
        assert "characterization" not in result["detail"]


def test_uncharacterized_pad_supply_still_lets_a_layout_failure_fail(carrier, monkeypatch):
    _, evidence, run = carrier
    evidence["checks"]["analog_top_pad_core_connectivity_errors"] = 1
    monkeypatch.setattr(native, "_a18_io_supply", lambda project: {
        "status": "NOT_MEASURED", "reason": "PDK ships no 1.8 V IOVDD characterization"})
    assert run()["status"] == "FAIL"


@pytest.mark.parametrize("length,within", [(11, False), (9, True)])
def test_route_numbers_the_design_declares_as_local_targets_are_observed(carrier, length, within):
    root, evidence, run = carrier
    put(root, LIMITS, {"bound_role": "local_design_target",
                       "limits": {"VREF": {"max": 10}}, "units": {"VREF": "um"}})
    evidence["route_measurements"][0]["length_um"] = length
    result = run()
    route = result["measurements"]["metrics"]["analog_sensitive_route_constraints"]
    assert route["status"] == "OBSERVED"
    row, = route["routes"]
    assert row["status"] == "OBSERVED" and row["within_design_target"] is within
    assert row["design_target"] == {"max": 10} and "limit" not in row
    assert result["status"] == "PASS", result
