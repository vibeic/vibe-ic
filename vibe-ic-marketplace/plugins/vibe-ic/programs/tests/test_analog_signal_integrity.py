"""A local sensitive-route target still requires a measured transient."""
import json

import pytest

import flow_engine as engine


@pytest.mark.parametrize("value,limit,status", [
    (8e-6, None, "OBSERVED"),
    (None, None, "NOT_MEASURED"),
    (float("nan"), None, "NOT_MEASURED"),
    (8e-6, {"max": 5e-6}, "FAIL"),
    (4e-6, {"max": 5e-6}, "PASS"),
])
def test_local_voltage_target_never_displaces_a_binding_limit(tmp_path, value, limit, status):
    path = tmp_path / "requirements/analog_top_route/analog_sensitive_route_constraints.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"bound_role": "local_design_target",
                                "per_net_derivation": {"sense": {"epsilon_V": 2e-6}}}))
    metric = "coupling_noise_delay_bounds"
    check = {"metric": metric, "operator": "within_declared_bounds", "limit": limit}
    metrics = {metric: value, "analog_settling_error_V": {"sense": value}}
    checks = engine.measure([check], metrics, {}, {"analog_physical": True}, tmp_path)
    result = checks[-1]
    assert result["status"] == status
    if limit is not None:
        assert checks[0]["status"] == "OBSERVED"
    if status == "OBSERVED":
        assert result["design_target"] == 2e-6 and result["value"] == 8e-6
        assert result["limit"] is None


def test_missing_victim_does_not_disappear_behind_worst_reported_value(tmp_path):
    path = tmp_path / "requirements/analog_top_route/analog_sensitive_route_constraints.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"bound_role": "local_design_target",
                                "per_net_derivation": {net: {"epsilon_V": 2e-6} for net in ("a", "b")}}))
    key = "coupling_noise_delay_bounds"
    checks = engine.measure([{"metric": key, "operator": "within_declared_bounds", "limit": None}],
                            {key: 1e-6, "analog_settling_error_V": {"a": 1e-6}}, {},
                            {"analog_physical": True}, tmp_path)
    assert {item["net"]: item["status"] for item in checks} == {"a": "OBSERVED", "b": "NOT_MEASURED"}


def test_bound_does_not_hide_a_missing_local_receiver(tmp_path):
    path = tmp_path / "requirements/analog_top_route/analog_sensitive_route_constraints.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"bound_role": "local_design_target",
                                "per_net_derivation": {"sense": {"epsilon_V": 2e-6}}}))
    key = "coupling_noise_delay_bounds"
    checks = engine.measure([{"metric": key, "operator": "within_declared_bounds", "limit": {"max": 1e-5}}],
                            {key: 4e-6}, {}, {"analog_physical": True}, tmp_path)
    assert [item["status"] for item in checks] == ["NOT_MEASURED", "PASS"]
