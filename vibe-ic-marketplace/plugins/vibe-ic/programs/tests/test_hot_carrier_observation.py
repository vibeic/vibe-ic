"""Hot-carrier screen data is an observation at the fastest, highest-voltage corner."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")

import flow_native_timing as timing


def lib(tmp_path, name, voltage, temperature):
    path = tmp_path / f"{name}.lib"
    path.write_text(f"library ({name}) {{\n  nom_temperature : {temperature} ;\n  nom_voltage : {voltage} ;\n}}\n")
    return str(path)


def native_step(tmp_path, corners):
    sta = tmp_path / "openroad_stapostpnr"
    sta.mkdir()
    config = {"STA_CORNERS": corners, "LIB": {
        "*_tt_025C_5v00": [lib(tmp_path, "tt", 5.0, 25)],
        "*_ss_125C_4v50": [lib(tmp_path, "ss", 4.5, 125)],
        "*_ff_n40C_5v50": [lib(tmp_path, "ff", 5.5, -40)],
        "*_ff_125C_5v50": [lib(tmp_path, "ffh", 5.5, 125)]}}
    (sta / "config.json").write_text(json.dumps(config))
    (sta / "state_in.json").write_text("{}")
    return sta


def fake_sta(monkeypatch, rows, seen, fail=False):
    import librelane.config
    import librelane.state
    import librelane.steps

    class Config(dict):
        def copy(self, **changes):
            return Config({**self, **changes})

    class Scene:
        def __init__(self, config, state):
            self.config = config

        def start(self, step_dir):
            seen.append(self.config)
            if fail:
                raise RuntimeError("native STA stopped")
            text = Path(self.config["STA_EXTRA_CORNER_TCL_FILE"]).read_text()
            out = Path(text.split('open "')[1].split("/$corner_name")[0])
            for corner in self.config["STA_CORNERS"]:
                (out / f"{corner}.tsv").write_text("\n".join("\t".join(map(str, row)) for row in rows) + "\n")

    monkeypatch.setattr(librelane.config, "Config", Config)
    monkeypatch.setattr(librelane.state.State, "load", staticmethod(lambda state, validate_path=False: state))
    monkeypatch.setattr(librelane.steps.Step, "factory", SimpleNamespace(get=lambda name: Scene))


CORNERS = ["nom_tt_025C_5v00", "nom_ss_125C_4v50", "nom_ff_n40C_5v50", "max_ff_n40C_5v50", "max_ff_125C_5v50"]


def test_the_highest_voltage_then_coldest_corners_are_timed(monkeypatch, tmp_path):
    seen = []
    fake_sta(monkeypatch, [("n1", 2, 0.4, "u1/I"), ("n2", 12, 1.9, "u7/I"), ("n3", 1, "", "")], seen)
    result = timing.hot_carrier_observation(native_step(tmp_path, CORNERS), {})
    assert seen[0]["STA_CORNERS"] == ["max_ff_n40C_5v50", "nom_ff_n40C_5v50"]
    assert result["metrics"]["hci_observation_worst_load_slew_ns__corner:nom_ff_n40C_5v50"] == 1.9
    assert result["metrics"]["hci_observation_nets_fanout_above_10__corner:max_ff_n40C_5v50"] == 1
    summary = json.loads((tmp_path / "hot_carrier_observation/hot_carrier_observation.json").read_text())
    ranking = summary["corners"]["nom_ff_n40C_5v50"]["slew_x_supply_ranking"]
    assert [row["net"] for row in ranking] == ["n2", "n1"] and ranking[0]["slew_x_supply_ns_v"] == pytest.approx(10.45)
    assert summary["supply_v"] == 5.5 and summary["temperature_c"] == -40
    assert "native_steps" not in result


def test_an_existing_corner_hook_is_still_sourced(monkeypatch, tmp_path):
    seen = []
    fake_sta(monkeypatch, [("n1", 1, 0.2, "u1/I")], seen)
    sta = native_step(tmp_path, CORNERS)
    config = json.loads((sta / "config.json").read_text())
    config["STA_EXTRA_CORNER_TCL_FILE"] = "/derates/ocv.tcl"
    (sta / "config.json").write_text(json.dumps(config))
    timing.hot_carrier_observation(sta, {})
    assert Path(seen[0]["STA_EXTRA_CORNER_TCL_FILE"]).read_text().startswith("source {/derates/ocv.tcl}")


def test_a_stopped_observation_run_never_reaches_the_row_verdict(monkeypatch, tmp_path):
    fake_sta(monkeypatch, [], [], fail=True)
    result = timing.hot_carrier_observation(native_step(tmp_path, CORNERS), {})
    assert result["metrics"] == {} and "native_steps" not in result
    summary = json.loads((tmp_path / "hot_carrier_observation/hot_carrier_observation.json").read_text())
    assert summary["native_step"]["status"] == "NOT_MEASURED"


def test_a_failed_run_never_reads_a_table_an_earlier_run_left(monkeypatch, tmp_path):
    sta = native_step(tmp_path, CORNERS)
    stale = tmp_path / "hot_carrier_observation"
    stale.mkdir()
    (stale / "max_ff_n40C_5v50.tsv").write_text("old\t1\t9.9\tu1/I\n")
    fake_sta(monkeypatch, [], [], fail=True)
    result = timing.hot_carrier_observation(sta, {})
    assert result["metrics"] == {} and not (stale / "max_ff_n40C_5v50.tsv").exists()


def test_a_malformed_table_is_not_measured_not_an_exception(monkeypatch, tmp_path):
    fake_sta(monkeypatch, [("n1", "", 0.4, "u1/I"), ("n2", 3, "nan?", "u2/I")], [])
    result = timing.hot_carrier_observation(native_step(tmp_path, CORNERS), {})
    assert result["metrics"] == {}
    summary = json.loads((tmp_path / "hot_carrier_observation/hot_carrier_observation.json").read_text())
    assert summary["native_step"]["status"] == "NOT_MEASURED" and "malformed" in summary["native_step"]["detail"]


@pytest.mark.parametrize("row", [("n1", 2, "nan", "u1/I"), ("n1", 2, "inf", "u1/I"),
                                 ("n1", -4, -0.5, "u1/I"), ("n1", 2, -0.5, "u1/I"), ("n1", 2, 0.4)])
def test_a_non_finite_or_negative_value_publishes_nothing(monkeypatch, tmp_path, row):
    fake_sta(monkeypatch, [("n0", 1, 0.2, "u0/I"), row], [])
    result = timing.hot_carrier_observation(native_step(tmp_path, CORNERS), {})
    assert result["metrics"] == {}
    text = (tmp_path / "hot_carrier_observation/hot_carrier_observation.json").read_text()
    assert "NaN" not in text and "Infinity" not in text
    assert json.loads(text)["native_step"]["status"] == "NOT_MEASURED"


def test_aged_timing_names_the_missing_aging_model_not_a_tool_gap():
    from flow_engine import TABLE, read_json
    row = next(row for row in read_json(TABLE)["steps"] if row["name"] == "final_electrical_analysis")
    check = next(check for check in row["checks"] if check["metric"] == "aged_timing_margin_targets")
    assert "tool_gap" not in check and "aging models" in check["missing"]
    assert any(item["metric"] == "hot_carrier_screen" and item["limit"] is None for item in row["observations"])
