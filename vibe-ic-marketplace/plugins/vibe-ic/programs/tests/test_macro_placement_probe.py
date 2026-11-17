import json

import pytest

from flow_macro_placement import SETTING
from flow_ppa_knob_probe import inert_settings, probe


METRIC = "design__instance__count__macros"


def _floorplan(tmp_path, metrics, **status):
    directory = tmp_path / "openroad_floorplan"
    directory.mkdir()
    (directory / "state_out.json").write_text(json.dumps({"metrics": metrics}))
    return {"name": "OpenROAD.Floorplan", "reports": str(directory),
            "ran": True, "exit_code": 0, **status}


@pytest.mark.parametrize("keeps_reference_point", [True, False])
def test_no_macro_is_structurally_inert_even_when_reference_point_moves(tmp_path, keeps_reference_point):
    findings = probe([_floorplan(tmp_path, {METRIC: 0})])
    knob = findings["macro placement"]
    assert knob["settings"] == [SETTING]
    assert (knob["kind"], knob["effect"]) == ("structural", "none")
    assert "openroad_floorplan/state_out.json" in knob["evidence"]
    assert f"{METRIC}=0" in knob["evidence"]
    assert SETTING in inert_settings(findings, keeps_reference_point=keeps_reference_point)


@pytest.mark.parametrize("count", [1, 2, 1.0])
def test_macro_count_keeps_placement_axis_available(tmp_path, count):
    findings = probe([_floorplan(tmp_path, {METRIC: count})])
    assert findings["macro placement"]["effect"] == "possible"
    assert SETTING not in inert_settings(findings, keeps_reference_point=True)
    assert SETTING not in inert_settings(findings, keeps_reference_point=False)


@pytest.mark.parametrize("metrics", [{}, {METRIC: None}, {METRIC: "0"}, {METRIC: False},
                                      {METRIC: -1}, {METRIC: 0.5}, {METRIC: float("nan")},
                                      {METRIC: float("inf")}, []])
def test_missing_or_invalid_macro_count_is_not_inferred_as_zero(tmp_path, metrics):
    findings = probe([_floorplan(tmp_path, metrics)])
    knob = findings["macro placement"]
    assert knob["effect"] is None
    assert knob["evidence"].startswith("NOT_MEASURED:")
    assert SETTING not in inert_settings(findings, keeps_reference_point=True)


@pytest.mark.parametrize("status", [{"ran": False}, {"exit_code": 1}])
def test_unsuccessful_floorplan_does_not_publish_structural_none(tmp_path, status):
    knob = probe([_floorplan(tmp_path, {METRIC: 0}, **status)])["macro placement"]
    assert knob["effect"] is None
    assert knob["evidence"].startswith("NOT_MEASURED:")


@pytest.mark.parametrize("contents", [None, "{", "[]", "null"])
def test_missing_or_malformed_floorplan_state_is_not_measured(tmp_path, contents):
    call = _floorplan(tmp_path, {METRIC: 0})
    path = tmp_path / "openroad_floorplan/state_out.json"
    if contents is None:
        path.unlink()
    else:
        path.write_text(contents)
    knob = probe([call])["macro placement"]
    assert knob["effect"] is None
    assert knob["evidence"].startswith("NOT_MEASURED:")


def test_no_floorplan_has_unknown_macro_placement_effect():
    knob = probe([])["macro placement"]
    assert knob["effect"] is None
    assert knob["evidence"].startswith("NOT_MEASURED:")
