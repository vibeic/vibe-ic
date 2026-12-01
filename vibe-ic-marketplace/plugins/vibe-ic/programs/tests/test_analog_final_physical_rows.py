"""An analog-only die runs its final physical rows on its analog State.

Rows 81, 86, 87, 89 and 90 used to enter the LibreLane chain that is built
from digital RTL, so an analog-only chip stopped at "No produced RTL" before
any native tool ran. They now take the analog adapter, which runs the same
native steps on the State the analog macro-top producer published. Nothing
the adapter cannot measure is given a number: the row's own checks decide.
"""
from pathlib import Path

import pytest

import flow_engine as engine
import flow_native_analog as analog
import flow_native_analog_die as die

ROWS = {81: "candidate_reliability_and_esd", 86: "seal_ring_and_die_identification",
        87: "metal_density_fill", 89: "final_physical_verification",
        90: "final_perc_esd_and_latch_up"}


def _table():
    return engine.read_json(engine.TABLE)


def _features(**overrides):
    table = _table()
    features = engine.design_features(Path("/nonexistent"), {"delivery_target": "shippable_gds"}, table)
    features.update(overrides)
    return features


@pytest.mark.parametrize("position,name", sorted(ROWS.items()))
def test_analog_only_chip_die_takes_the_analog_state_path(position, name):
    row = _table()["steps"][position - 1]
    assert row["name"] == name
    # An analog-only chip die: ic, owner die, analog physical, no digital.
    tool = engine.choose_tool(row["tool"], _features(ic=True, owner_die=True, physical=True,
                                                     analog_physical=True, digital_physical=False,
                                                     has_digital=False, requires_perc=True))
    assert {key: tool[key] for key in ("kind", "adapter", "step")} == {
        "kind": "adapter", "adapter": "analog", "step": name}
    assert name in analog.BRANCHES


@pytest.mark.parametrize("position,name", sorted(ROWS.items()))
def test_digital_and_mixed_dies_keep_their_native_profile(position, name):
    row = _table()["steps"][position - 1]
    for digital in (dict(analog_physical=False, digital_physical=True),
                    dict(analog_physical=True, digital_physical=True)):
        tool = engine.choose_tool(row["tool"], _features(ic=True, owner_die=True, physical=True,
                                                         requires_perc=True, **digital))
        assert tool.get("adapter") != "analog"
        assert tool["kind"] == "librelane"


@pytest.mark.parametrize("position,name", sorted(ROWS.items()))
def test_analog_adapter_runs_the_digital_profiles_native_steps(position, name):
    row = _table()["steps"][position - 1]
    digital = engine.choose_tool(row["tool"], _features(ic=True, owner_die=True, physical=True,
                                                        analog_physical=False, digital_physical=True,
                                                        requires_perc=True))
    if name == "metal_density_fill":
        # The density top-up and Magic density count are SKY130-specific; the
        # analog profile keeps the generic filler and guideline steps.
        assert die.NATIVE[name]["steps"] == ["KLayout.Filler", "VibeIC.FillGuidelines"]
    else:
        assert die.NATIVE[name]["steps"] == digital["steps"]
        assert die.NATIVE[name]["imports"] == digital["imports"]


@pytest.mark.parametrize("name", sorted(ROWS.values()))
def test_without_an_analog_state_the_row_is_not_measured_and_never_asks_for_rtl(tmp_path, name):
    result = die.execute(name, tmp_path, tmp_path / "work", None,
                         route={"delivery_target": "shippable_gds"})
    assert result["status"] == "NOT_MEASURED"
    assert not result["native_ran"]
    assert "RTL" not in result["detail"]
    assert "Native physical State has not been produced" in result["detail"]


def test_density_count_absent_on_the_analog_path_stays_not_measured():
    row = _table()["steps"][87 - 1]
    # The analog native steps ran and reported no density count.
    observed = engine.measure(row["checks"], {"klayout__fill__count": 12}, {}, {"ic": True})
    density = [item for item in observed if item["metric"].endswith("density_error__count")]
    assert density and all(item["status"] == "NOT_MEASURED" for item in density)
    assert all(item["limit"] == 0 for item in density)
    tool = engine.ToolResult(ran=True, exit_code=0, metrics={}, reports=[], detail="",
                             native_steps=[{"name": "KLayout.Filler", "ran": True, "exit_code": 0,
                                            "status": "PASS"}])
    assert engine.evaluate(tool, observed) == "NOT_MEASURED"
