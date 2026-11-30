import json

import pytest

from sdd_serial_supplement import serial_supplement


def _inputs():
    sites = ("ff.clock", "ff.d", "test_en", "scan_out")
    classes = {site: {"class": kind} for site, kind in zip(
        sites, ("clock", "data", "control", "scan_path"))}
    primary = {"status": "PASS", "fault_simulation": {"mode": "parallel_scan_load"},
               "faults": 8, "classes": {"detected": ["ff.clock str", "ff.d str"]}}
    serial = {"status": "PASS", "fault_simulation": {"mode": "serial"}, "faults": 8,
              "classes": {"detected": ["scan_out str"],
                          "possibly_detected": ["ff.clock str"],
                          "undetected": ["ff.clock stf", "test_en str", "test_en stf"],
                          "not_modeled": ["scan_out stf"]}}
    return primary, sites, classes, serial


def test_supplement_is_opt_in_and_primary_bytes_stay_identical():
    primary, sites, classes, serial = _inputs()
    before = json.dumps(primary)
    assert serial_supplement(primary, sites, classes) is None

    def grade(ids):
        assert ids == (0, 1, 4, 5, 6, 7)
        return serial

    result = serial_supplement(primary, sites, classes, serial_grade=grade)
    assert json.dumps(primary) == before
    assert result == {"status": "PASS", "mode": "serial", "faults_total": 8,
                      "faults_graded": 6, "serial_hard": 1, "serial_possible": 1,
                      "parallel_hard_in_subset": 1, "serial_only_fault_ids": [6],
                      "parallel_only_fault_ids": [0]}


@pytest.mark.parametrize("change", ["missing", "duplicate", "zero", "wrong_mode", "short_population"])
def test_incomplete_replay_cannot_yield_serial_counts(change):
    primary, sites, classes, serial = _inputs()
    if change == "wrong_mode":
        serial["fault_simulation"]["mode"] = "parallel_scan_load"
    elif change == "short_population":
        serial["faults"] = 6
    elif change == "zero":
        serial["classes"] = {name: [] for name in serial["classes"]}
    elif change == "missing":
        serial["classes"]["undetected"].pop()
    else:
        serial["classes"]["undetected"].append("scan_out str")
    result = serial_supplement(primary, sites, classes, serial_grade=lambda _: serial)
    assert result["status"] == "NOT_MEASURED"
    assert "serial_hard" not in result


def test_serial_primary_skips_supplement():
    primary, sites, classes, _ = _inputs()
    primary["fault_simulation"]["mode"] = "serial"

    def grade(_):
        pytest.fail("redundant serial replay")

    assert serial_supplement(primary, sites, classes, serial_grade=grade)["status"] == "NOT_APPLICABLE"
