import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")
from librelane.state import DesignFormat
from librelane.steps import StepException

import flow_ic_checks as checks


def case(tmp_path, monkeypatch, report, pdk="gf180mcuD", returncode=None):
    from flow_native_adapters import Commands
    import _klayout_launch

    engine = tmp_path / "native/softcheck.py"
    engine.parent.mkdir()
    engine.write_text("native engine\n")
    monkeypatch.setattr(_klayout_launch, "find_engine", lambda *args: engine)
    calls = []

    def run(self, argv, *args, **kwargs):
        calls.append(list(map(str, argv)))
        if report is not None:
            Path(argv[argv.index("--out") + 1]).write_text(json.dumps(report))
        rc = 0 if isinstance(report, dict) and report.get("status") == "PASS" else 1
        return SimpleNamespace(returncode=rc if returncode is None else returncode, stdout="", stderr="")

    monkeypatch.setattr(Commands, "run", run)
    gds = tmp_path / "chip.gds"
    gds.write_bytes(b"layout")
    step = SimpleNamespace(step_dir=str(tmp_path), config={"PDK_ROOT": str(tmp_path), "PDK": pdk,
                                                         "DESIGN_NAME": "chip"})
    return step, {DesignFormat.GDS: str(gds)}, calls


@pytest.mark.parametrize("status,soft,errors", [("PASS", 0, 0), ("FAIL", 2, 2), ("FAIL", 0, 1)])
def test_native_error_counts_are_published(tmp_path, monkeypatch, status, soft, errors):
    report = {"status": status, "soft_connection_errors": soft, "extraction_errors": errors,
              "floating_wells_observation": {"nwell": ["(0,0;1,1)"], "deep_nwell": []}}
    step, state, calls = case(tmp_path, monkeypatch, report)
    _, metrics = checks.WellSoftConnections.run(step, state)
    assert metrics == {"klayout__soft_connection_error__count": soft,
                       "klayout__extraction_error__count": errors, "klayout__floating_well__count": 1}
    argv = calls[0]
    assert argv[argv.index("--cell") + 1] == "chip"
    assert argv[argv.index("--deck") + 1].endswith("gf180mcuD/libs.tech/klayout/tech/lvs/gf180mcu.lvs")
    assert argv[argv.index("--metal-level") + 1] == "5LM"


@pytest.mark.parametrize("report", [None, {"status": "ERROR", "error": "incomplete extraction"}])
def test_incomplete_run_is_not_measured(tmp_path, monkeypatch, report):
    step, state, _ = case(tmp_path, monkeypatch, report)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.WellSoftConnections.run(step, state)


def test_other_pdk_is_not_measured(tmp_path, monkeypatch):
    step, state, calls = case(tmp_path, monkeypatch, {"status": "PASS"}, pdk="unsupported")
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.WellSoftConnections.run(step, state)
    assert calls == []


def test_ihp_uses_native_profile_without_gf180_stack(tmp_path, monkeypatch):
    report = {"status": "PASS", "soft_connection_errors": 0, "extraction_errors": 0,
              "floating_wells_observation": {"nwell": [], "substrate": []}}
    step, state, calls = case(tmp_path, monkeypatch, report, pdk="ihp-sg13g2")
    _, metrics = checks.WellSoftConnections.run(step, state)
    assert metrics["klayout__soft_connection_error__count"] == 0
    argv = calls[0]
    assert argv[argv.index("--pdk") + 1] == "ihp-sg13g2"
    assert argv[argv.index("--deck") + 1].endswith("ihp-sg13g2/libs.tech/klayout/tech/lvs/sg13g2.lvs")
    assert "--metal-level" not in argv and "--metal-top" not in argv


def test_missing_report_cannot_reuse_old_success(tmp_path, monkeypatch):
    step, state, _ = case(tmp_path, monkeypatch, None, pdk="ihp-sg13g2")
    (tmp_path / "softcheck.json").write_text(json.dumps({
        "status": "PASS", "soft_connection_errors": 0, "extraction_errors": 0}))
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.WellSoftConnections.run(step, state)


def test_sky130_uses_installed_profile_default_deck(tmp_path, monkeypatch):
    report = {"status": "PASS", "soft_connection_errors": 0, "extraction_errors": 0,
              "floating_wells_observation": {"nwell": [], "deep_nwell": []}}
    step, state, calls = case(tmp_path, monkeypatch, report, pdk="sky130A")
    _, metrics = checks.WellSoftConnections.run(step, state)
    assert metrics == {"klayout__soft_connection_error__count": 0,
                       "klayout__extraction_error__count": 0,
                       "klayout__floating_well__count": 0}
    argv = calls[0]
    assert argv[argv.index("--pdk") + 1] == "sky130A"
    assert "--deck" not in argv
    assert "--metal-level" not in argv and "--metal-top" not in argv


@pytest.mark.parametrize("report_overrides,returncode", [
    ({}, -9),
    ({"status": "FAIL"}, 1),
    ({"soft_connection_errors": -1}, 0),
    ({"floating_wells_observation": None}, 0),
    ({"floating_wells_observation": {"nwell": "not a list"}}, 0),
])
def test_aborted_or_malformed_report_is_not_measured(tmp_path, monkeypatch, report_overrides, returncode):
    report = {"status": "PASS", "soft_connection_errors": 0, "extraction_errors": 0,
              "floating_wells_observation": {"nwell": [], "deep_nwell": []}, **report_overrides}
    step, state, _ = case(tmp_path, monkeypatch, report, returncode=returncode)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.WellSoftConnections.run(step, state)


def test_non_object_report_is_not_measured(tmp_path, monkeypatch):
    step, state, _ = case(tmp_path, monkeypatch, [])
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.WellSoftConnections.run(step, state)
