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


def test_coupled_transient_uses_every_receiver_and_real_operating_limit(tmp_path):
    import shutil
    import subprocess
    import flow_native_analog_die as die

    source = tmp_path / "input"
    source.mkdir()
    bench = source / "stimulus.sp"
    bench.write_text("""Coupled route test
Vexcite kick 0 pulse(0 1 1n 10p 10p 3n 8n)
Vrail rail 0 1.05
Vgate gate 0 pulse(0 1 1.015n 10p 10p 0.5n 2n)
Vref ideal 0 0
Rsrc ideal sense 1k
.tran 1p 2n
.end
""")
    spef = tmp_path / "route.spef"
    spef.write_text("""*C_UNIT 1 PF
*R_UNIT 1 OHM
*D_NET sense 0.4
*CONN
*P sense I
*I a:in I
*I b:in I
*CAP
1 a:in 0.1
2 b:in 0.1
3 kick a:in 0.2
*RES
1 sense a:in 50
2 sense b:in 600
*END
*D_NET kick 0.2
*CONN
*P kick I
*CAP
1 a:in kick 0.2
*END
""")
    def run(program, argv, *, cwd, outputs):
        assert program == "@ngspice"
        exe = shutil.which("ngspice")
        if not exe:
            pytest.skip("ngspice is unavailable")
        child = subprocess.run([exe, *argv], cwd=cwd, capture_output=True, text=True)
        return {"returncode": child.returncode, "stdout": child.stdout, "stderr": child.stderr}

    samples = {pin: ["when v(gate)=0.5 rise=1", "when v(gate)=0.5 fall=1"] for pin in ("a:in", "b:in")}
    setup = {"bench": "input/stimulus.sp", "start_s": 1e-9, "stop_s": 2e-9,
             "ranges_V": {"rail": {"min": 1.1, "max": 1.3}},
             "activity": ["when v(gate)=0.5 rise=1", "when v(gate)=0.5 fall=1"],
             "victims": {"sense": {"reference": "ideal", "samples": samples}}}
    target = {"sense": {"epsilon_V": 2e-6}}

    def measure():
        return die._coupled_transient(tmp_path, tmp_path, run, spef, setup, target)

    result = measure()
    assert result["status"] == "FAIL"
    assert result["metrics"]["analog_settling_error_V"]["sense"] > 0.1
    assert result["metrics"]["operating_ranges_V"]["rail"]["min"] == pytest.approx(1.05)
    assert sum(line.startswith("Csi") for line in (tmp_path / "coupled.sp").read_text().splitlines()) == 3
    original = bench.read_text()
    bench.write_text(original.replace("1.05", "PWL(0 1.2 1n 1.2 2n 1.4)"))
    assert measure()["status"] == "FAIL"
    good = original.replace("1.05", "1.20")
    bench.write_text(good)
    assert measure()["status"] == "PASS"
    bench.write_text(good.replace("pulse(0 1 1.015n", "pulse(0 0 1.015n"))
    assert measure()["status"] == "NOT_MEASURED"
    bench.write_text(good)
    del samples["b:in"]
    assert measure()["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("log", [
    "No. of Data Rows : 0\nMeasurements for Transient Analysis\nsi_error_0 = 0.1",
    "No. of Data Rows : 15\nsi_error_0 = 0.1",
    "No. of Data Rows : 10\nMeasurements for Transient Analysis\nsi_error_0 = nan\nsi_error_0 = 0.1",
])
def test_incomplete_transient_or_ambiguous_value_is_missing(log):
    from flow_native_analog_die import _transient_values
    assert not _transient_values(log, {"si_error_0"})
