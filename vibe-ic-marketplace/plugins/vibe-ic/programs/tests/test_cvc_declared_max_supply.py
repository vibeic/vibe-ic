"""CVC over-voltage at the declared maximum supply: same deck, same rating table, only rail voltages change."""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

import signoff_inputs


SENTENCE = ("the chip runs from one supply, VDD, for core and IO, at minimum 4.50 V, "
            "typical 5.00 V and maximum 5.50 V.")


def stated(monkeypatch, *sentences):
    citations = [{"document": "input/docs/signoff_requirements.md", "line": line, "text": text,
                  "value": {"value": value, "unit": "V"}}
                 for line, (text, values) in enumerate(sentences, 1) for value in values]
    record = {"status": "STATED", "value": [c["value"] for c in citations], "citations": citations}
    monkeypatch.setattr(signoff_inputs, "resolve",
                        lambda project, route: {"inputs": {"operating_supply_voltage_range": record}})


def test_single_declared_range_sets_the_rail_to_its_maximum(monkeypatch, tmp_path):
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    assert signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0}) == ({"VDD": 5.5}, "STATED")


def test_a_rail_no_declared_range_covers_is_not_measured(monkeypatch, tmp_path):
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    maxima, reason = signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0, "/VDD33": 3.3})
    assert maxima is None and "/VDD33 at 3.3 V: no declared range covers it" in reason


def test_each_domain_takes_the_range_that_covers_it(monkeypatch, tmp_path):
    stated(monkeypatch, ("core 3.0 V to 3.6 V", [3.0, 3.6]), ("IO 4.5 V to 5.5 V", [4.5, 5.5]))
    assert signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 3.3, "DVDD": 5.0})[0] == {
        "VDD": 3.6, "DVDD": 5.5}


def test_an_undeclared_supply_range_is_not_measured(monkeypatch, tmp_path):
    monkeypatch.setattr(signoff_inputs, "resolve", lambda project, route: {"inputs": {
        "operating_supply_voltage_range": {"status": "QUESTION", "question": "What supply?"}}})
    maxima, reason = signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0})
    assert maxima is None and reason.startswith("operating_supply_voltage_range is not declared")


def test_an_answered_range_in_millivolts(monkeypatch, tmp_path):
    monkeypatch.setattr(signoff_inputs, "resolve", lambda project, route: {"inputs": {
        "operating_supply_voltage_range": {"status": "ANSWERED",
                                           "value": {"min": 1620, "max": 1980, "unit": "mV"}}}})
    assert signoff_inputs.declared_supply_maxima(tmp_path, {"VPWR": 1.8})[0] == {"VPWR": 1.98}


ERROR_BLOCK = """! Checking Vgs overvoltage errors

Overvoltage Error:Gate vs Source/Drain: Vgs=3.63
/MSEEDOV M nfet_03v3 w=1u l=0.28u (r=1960)
G: VDD
 Min: VDD@5500 r=0
 Sim: VDD@5500 r=0
 Max: VDD@5500 r=0
S: VSS
 Min: VSS@0 r=0
 Max: VSS@0 r=0

! Finished
"""


def test_overvoltage_blocks_name_the_instance_model_rating_and_voltages():
    pytest.importorskip("librelane")
    import flow_ic_checks
    [error] = flow_ic_checks.overvoltage_errors(ERROR_BLOCK)
    assert error["device"] == "/MSEEDOV" and error["model"] == "nfet_03v3"
    assert error["check"] == "Gate vs Source/Drain" and error["rating"] == "Vgs=3.63"
    assert error["terminals"]["G"] == {"net": "VDD", "min": "VDD@5500", "max": "VDD@5500"}


def test_rerun_uses_the_same_deck_with_only_the_rails_raised(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    import flow_ic_checks
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    (tmp_path / "top.power").write_text("VSS power 0.0\nVDD power 5.0\n#define std_input min@VSS max@VDD\n")
    cvcrc = (f"CVC_MODEL_FILE = {tmp_path / 'models'}\nCVC_POWER_FILE = {tmp_path / 'top.power'}\n"
             f"CVC_REPORT_FILE = {tmp_path / 'report.rpt'}\n")
    seen = []

    def run(argv):
        seen.append(Path(argv[1]).read_text())
        (tmp_path / "report.declared_max.rpt").write_text(
            "CVC: 1(1) instances, 3(3) nets, 2(2) devices.\nCVC: Overvoltage-VBG:       1\n"
            "CVC: Overvoltage-VGS:       1\nCVC: Leaks:                 0\nCVC: Total:                 2\nCVC: End: now\n")
        with gzip.open(tmp_path / "report.declared_max.rpt.error.gz", "wt") as stream:
            stream.write(ERROR_BLOCK)
        return SimpleNamespace(returncode=0)

    metrics = flow_ic_checks.declared_max_supply_overvoltage(
        tmp_path, cvcrc, SimpleNamespace(run=run), tmp_path)
    assert metrics == {"cvc_overvoltage_errors_at_declared_max_supply": 2}
    assert seen == [cvcrc.replace("top.power", "top.declared_max.power").replace("report.rpt", "report.declared_max.rpt")]
    assert f"CVC_MODEL_FILE = {tmp_path / 'models'}" in seen[0]
    assert (tmp_path / "top.declared_max.power").read_text() == (
        "VSS power 0.0\nVDD power 5.5\n#define std_input min@VSS max@VDD\n")


def test_no_declared_maximum_reruns_nothing(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    import json
    import flow_ic_checks
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    (tmp_path / "top.power").write_text("VSS power 0.0\nVDD power 1.8\n")
    run = lambda argv: pytest.fail("CVC must not rerun without a declared maximum")
    assert flow_ic_checks.declared_max_supply_overvoltage(tmp_path, "", SimpleNamespace(run=run), tmp_path) == {}
    record = json.loads((tmp_path / "cvc_declared_max_supply.json").read_text())
    assert "VDD at 1.8 V: no declared range covers it" in record["not_measured"]
