import json
from pathlib import Path

import pytest

import thermal_elmer as thermal


def test_missing_thermal_declarations_name_every_missing_value(tmp_path):
    result = thermal.solve(tmp_path, [], {"package_type": "bare die"}, None)
    assert result["status"] == "NOT_MEASURED"
    assert set(result["missing_declarations"]) == set(thermal.REQUIRED)
    assert "hottest_temperature_c" not in result


def test_theta_ja_alone_is_not_a_spatial_package_model(tmp_path):
    result = thermal.solve(tmp_path, [], {"theta_ja_k_per_w": 100, "ambient_temperature_c": 25}, None)
    assert result["status"] == "NOT_MEASURED"
    assert "package_top_to_ambient_resistance_k_per_w" in result["missing_declarations"]


def test_native_temperature_json_converts_kelvin(tmp_path):
    p = tmp_path / "temperature.dat.json"
    p.write_text(json.dumps({"names": ["max temperature", "min temperature"], "values": [[498.8167, 498.15]]}))
    temp = thermal._temperatures(p)
    assert temp["max"] == pytest.approx(225.6667)
    assert temp["min"] == pytest.approx(225)


def test_uncompleted_native_temperature_is_not_admitted(tmp_path):
    p = tmp_path / "temperature.dat.json"
    p.write_text(json.dumps({"names": ["max temperature"], "values": [[400]]}))
    with pytest.raises(ValueError, match="min/max"):
        thermal._temperatures(p)


def test_region_overlaps_or_holes_are_not_a_die_tiling():
    region = {"name": "r", "x0_m": 0, "x1_m": 1, "y0_m": 0, "y1_m": 1, "power_w": 1}
    with pytest.raises(ValueError, match="tile"):
        thermal._regions([region, region])
