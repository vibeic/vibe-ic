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


ANALOG_CHIP = dict(ic=True, hard_ip=False, owner_die=True, physical=True, die_physical=True,
                   analog_physical=True, digital_physical=False, has_digital=False, has_analog=True,
                   requires_perc=True)


def _violating(check):
    """A native value that breaks the check's own original limit."""
    limit = check["limit"]
    return limit + 1


def _finish(tmp_path, row, metrics, features):
    tool = engine.choose_tool(row["tool"], features)
    native = engine.ToolResult(ran=True, exit_code=0, metrics=dict(metrics), reports=[], detail="",
                               native_steps=[{"name": step, "ran": True, "exit_code": 0, "status": "PASS"}
                                             for step in die.NATIVE[row["name"]]["steps"]])
    (tmp_path / "steps" / row["name"]).mkdir(parents=True)
    return tool, engine.finish_step(tmp_path, row, tool, native, {}, features, elapsed=0.0)


def _applicable(row, features):
    return [check for check in row["checks"]
            if check.get("when", "always") == "otherwise" or engine.predicate(check.get("when", "always"), features)]


@pytest.mark.parametrize("position,name", sorted(ROWS.items()))
def test_analog_profile_fails_on_each_check_violation_at_finish_step(tmp_path, position, name):
    row = _table()["steps"][position - 1]
    features = _features(**ANALOG_CHIP)
    checks = _applicable(row, features)
    assert checks, name
    for index, check in enumerate(checks):
        metric = check["metric"].replace("*", "magic")
        metrics = {other["metric"].replace("*", "magic"): other["limit"] for other in checks}
        metrics[metric] = _violating(check)
        tool, result = _finish(tmp_path / f"v{index}", row, metrics, features)
        assert tool["adapter"] == "analog"
        assert result["status"] == "FAIL", (name, metric, result["metrics"])
        failed = {item["metric"] for item in result["metrics"] if item["status"] == "FAIL"}
        assert metric in failed


@pytest.mark.parametrize("position,name", sorted(ROWS.items()))
def test_analog_profile_missing_metric_is_not_measured_at_finish_step(tmp_path, position, name):
    row = _table()["steps"][position - 1]
    features = _features(**ANALOG_CHIP)
    checks = _applicable(row, features)
    for index, check in enumerate(checks):
        metrics = {other["metric"].replace("*", "magic"): other["limit"] for other in checks
                   if other is not check}
        _, result = _finish(tmp_path / f"m{index}", row, metrics, features)
        assert result["status"] == "NOT_MEASURED", (name, check["metric"], result["metrics"])


def test_final_physical_verification_keeps_all_six_checks_on_the_analog_profile():
    row = _table()["steps"][89 - 1]
    features = _features(**ANALOG_CHIP)
    tool = engine.choose_tool(row["tool"], features)
    assert tool["selected_profile"] == "analog_physical and not digital_physical and ic"
    metrics = {check["metric"] for check in row["checks"]
               if check.get("when") != "otherwise" or tool.get("selected_profile", "otherwise") == "otherwise"}
    assert metrics == {"magic__drc_error__count", "klayout__drc_error__count", "magic__illegal_overlap__count",
                       "design__lvs_error__count", "klayout__soft_connection_error__count",
                       "klayout__extraction_error__count"}


@pytest.mark.parametrize("position,name", sorted(ROWS.items()))
def test_analog_profile_clean_metrics_pass_every_row_check_at_finish_step(tmp_path, position, name):
    row = _table()["steps"][position - 1]
    features = _features(**ANALOG_CHIP)
    checks = _applicable(row, features)
    metrics = {check["metric"].replace("*", "magic"): check["limit"] for check in checks}
    _, result = _finish(tmp_path, row, metrics, features)
    graded = {item["metric"]: item["status"] for item in result["metrics"]
              if any(item["metric"] == check["metric"].replace("*", "magic") or item["metric"] == check["metric"]
                     for check in checks)}
    assert graded and set(graded.values()) == {"PASS"}, (name, result["metrics"])
    assert result["status"] != "FAIL"


MAIN_TOOLS = {81: "otherwise", 86: "otherwise", 87: "analog_physical and not digital_physical",
              89: "otherwise", 90: "otherwise"}


@pytest.mark.parametrize("position,name", sorted(ROWS.items()))
def test_analog_hard_macro_keeps_mains_tool_on_every_touched_row(position, name):
    """The ruling covers the analog-only chip die; an analog hard macro runs main's tool."""
    import json
    import subprocess

    row = _table()["steps"][position - 1]
    hard_macro = {**ANALOG_CHIP, "ic": False, "hard_ip": True}
    tool = engine.choose_tool(row["tool"], _features(**hard_macro))
    assert tool.get("adapter") != "analog"
    assert tool.get("selected_profile", "otherwise") == MAIN_TOOLS[position]
    root = Path(engine.TABLE).parents[3]
    main_table = json.loads(subprocess.run(
        ["git", "-C", str(root), "show", "origin/main:" + str(Path(engine.TABLE).relative_to(root))],
        capture_output=True, text=True).stdout or "null") if (root / ".git").exists() else None
    if main_table:
        main_row = next(item for item in main_table["steps"] if item["name"] == name)
        main_tool = engine.choose_tool(main_row["tool"], _features(**hard_macro))
        strip = lambda item: {key: value for key, value in item.items() if key != "selected_profile"}
        assert strip(tool) == strip(main_tool)
