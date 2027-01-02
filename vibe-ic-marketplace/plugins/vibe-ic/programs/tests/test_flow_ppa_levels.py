import json
from decimal import Decimal
import random
import shutil
import subprocess

import pytest

import flow_explore as explorer
from _hostpaths import require_repo


def test_level_policy_document_cli_and_default(tmp_path):
    from flow_ppa_variants import selected_level

    assert selected_level(tmp_path) == (2, "default")
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    policy = docs / "policy.md"
    policy.write_text("# PPA\nPPA_LEVEL = 1\n")
    assert selected_level(tmp_path)[0] == 1
    assert selected_level(tmp_path, 0) == (0, "CLI")
    policy.write_text("# PPA\nPPA_LEVEL = 9\n")
    with pytest.raises(ValueError, match="Invalid document"):
        selected_level(tmp_path)
    assert selected_level(tmp_path, 0) == (0, "CLI")
    policy.write_text("# PPA\nDo not use PPA_LEVEL = 1.\n")
    assert selected_level(tmp_path) == (2, "default")


def test_native_candidate_population_and_fixed_document_settings(tmp_path):
    from flow_ppa_variants import native_candidates

    resolved = {"EXTRA_EXCLUDED_CELLS": ["custom*", "*_1"]}
    a = native_candidates(tmp_path, {}, resolved, level=2)
    prior_state = random.getstate()
    random.seed(999)
    b = native_candidates(tmp_path, {}, resolved, level=2)
    random.setstate(prior_state)
    assert a == b and len(a) == 24
    assert a[0] == ("reference", {})
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "constraints.md").write_text("# Physical constraints\n"
        "VIBEIC_PRR_RECOVER_POWER_PCT = 25\nPL_RESIZER_SETUP_MAX_UTIL_PCT = 75\n")
    constrained = native_candidates(tmp_path, {}, resolved, level=1)
    assert all("VIBEIC_PRR_RECOVER_POWER_PCT" not in value
               and "PL_RESIZER_SETUP_MAX_UTIL_PCT" not in value for _, value in constrained)
    assert len(constrained) < 7
    assert native_candidates(tmp_path, {}, resolved, level=0) == [("reference", {})]


def test_level_two_preserves_a_density_declared_through_its_native_alias(tmp_path):
    from flow_ppa_variants import native_candidates, pinned_settings

    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "constraints.md").write_text("PL_TARGET_DENSITY = 0.5\n")
    assert pinned_settings(tmp_path) == {"PL_TARGET_DENSITY_PCT"}
    candidates = native_candidates(tmp_path, {"PL_TARGET_DENSITY_PCT": 90},
        {"PL_TARGET_DENSITY_PCT": "50"}, level=2,
        activity={"steps": ["OpenROAD.GlobalPlacement"]})
    assert all("PL_TARGET_DENSITY_PCT" not in value for _, value in candidates)
    assert candidates[0] == ("reference", {})


def test_level_two_uses_native_effective_padding_and_routing_values(tmp_path):
    from flow_ppa_variants import native_candidates

    resolved = {"EXTRA_EXCLUDED_CELLS": ["*_1"], "GPL_CELL_PADDING": 1,
                "DPL_CELL_PADDING": 0, "GRT_ADJUSTMENT": "0.3",
                "GRT_LAYER_ADJUSTMENTS": ["0", "0", "0"],
                "PL_TARGET_DENSITY_PCT": "50", "PL_TIMING_DRIVEN": False,
                "PL_ROUTABILITY_DRIVEN": True}
    candidates = native_candidates(tmp_path, {}, resolved, level=2,
        activity={"steps": ["OpenROAD.GlobalPlacement", "OpenROAD.GlobalRouting"],
                  "cts_preclustering": False})
    assert 16 <= len(candidates) <= 32
    settings = [value for _, value in candidates]
    assert any(value.get("GPL_CELL_PADDING") == 2 for value in settings)
    assert any(value.get("GRT_ADJUSTMENT") == .1 for value in settings)
    assert all(value.get("GRT_ADJUSTMENT") != .3 for value in settings)
    assert all(value.get("GRT_LAYER_ADJUSTMENTS") != [.3] * 3 for value in settings)
    assert all(value.get("GPL_CELL_PADDING") != 0 for value in settings)
    assert all("CTS_SINK_CLUSTERING_SIZE" not in value for value in settings)


def test_cts_axes_require_an_executed_solution_and_keep_the_fanout_cap(tmp_path):
    from flow_ppa_variants import level_two_axes

    step = tmp_path / "native_cts"
    step.mkdir()
    log = step / "openroad-cts.log"
    rows = [{"native_steps": [{"name": "OpenROAD.CTS", "ran": True,
                               "exit_code": 0, "reports": str(step)}]}]
    log.write_text('[INFO CTS-0060] Register sinks will be clustered in groups of up to 4.\n'
                   '[INFO CTS-0023] Original sink region: [(0,0), (1,1)].\n')
    inactive = explorer.native_activity(rows)
    assert inactive["cts_preclustering"] is False
    assert "cts" not in level_two_axes({}, inactive)[0]
    log.write_text('[INFO CTS-0204] Clustering solution found.\n'
                   '[INFO CTS-0019] Number of sinks after clustering: 200.\n')
    active = explorer.native_activity(rows)
    axes, _ = level_two_axes({"MAX_FANOUT_CONSTRAINT": "4.0"}, active)
    assert {value["CTS_SINK_CLUSTERING_SIZE"] for value in axes["cts"] if value} == {2, 4}
    log.unlink()
    assert explorer.native_activity(rows)["cts_preclustering"] is None


def test_document_custom_step_setting_survives_native_flow_config_filtering(tmp_path):
    from flow_config import native_defaults

    class Config(dict):
        def copy(self, **changes):
            return Config({**self, **changes})

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {
        "constraint_declarations": [{"kind": "flow_setting", "token": "VIBEIC_PRR_RECOVER_POWER_PCT", "value": 25}]}}))
    overrides = tmp_path / "work/flow/native_overrides.json"
    overrides.parent.mkdir(parents=True)
    overrides.write_text(json.dumps({"VIBEIC_PRR_RECOVER_POWER_PCT": 50}))
    configured = native_defaults(Config(DESIGN_DIR=str(tmp_path), PDK="process"))
    assert configured["VIBEIC_PRR_RECOVER_POWER_PCT"] == 25


def test_zero_level_runs_once_without_a_ppa_measurement(tmp_path, monkeypatch):
    calls = []

    def run(project, output, variant, *args):
        calls.append(variant)
        return {"name": variant[0], "project": str(output / variant[0]), "overrides": variant[1],
                "rows": [{"name": "authoring", "status": "PASS"}], "metrics": {},
                "resolved_settings": {}, "all_pass": True, "exit_code": 0}

    monkeypatch.setattr(explorer, "run_variant", run)
    report = explorer.explore(tmp_path / "project", tmp_path / "output", ppa_level=0)
    assert report["selected"] == "reference"
    assert len(calls) == 1 and report["ppa_level"] == 0
    assert report["variants"][0]["objective"]["score"] is None


def test_weighted_native_comparison_preserves_power_area_tradeoff(tmp_path, monkeypatch):
    # Existing explorer API, no new symbol required: this observes the winning
    # value rather than merely noticing that the new option/function exists.
    monkeypatch.setattr(explorer, "variants", lambda project, **kwargs:
                        [("reference", {}), ("lower_power", {"VIBEIC_PRR_RECOVER_POWER_PCT": 50})])

    def run(project, output, variant, *args):
        name, overrides = variant
        return {"name": name, "project": str(output / name), "overrides": overrides,
                "rows": [{"name": "native_analysis", "status": "PASS"}], "exit_code": 0,
                "all_pass": True, "resolved_settings": {"CLOCK_PERIOD": 10,
                    "PDK": "process", "STD_CELL_LIBRARY": "cells", "STA_CORNERS": ["nominal"]},
                "metrics": {"design__instance__area": 110 if name == "lower_power" else 100,
                            "power__total": 1 if name == "lower_power" else 10,
                            "timing__setup__ws": 2}}

    monkeypatch.setattr(explorer, "run_variant", run)
    report = explorer.explore(tmp_path / "project", tmp_path / "output", cpus=2, jobs=2)
    assert report["selected"] == "lower_power"
    assert report["variants"][1]["objective"]["improvement_pct"]["area"] == -10
    assert report["weights"]["source"]["power"] == "inherited, not chosen"


def test_postroute_recovery_keeps_separate_setup_and_hold(tmp_path):
    if not shutil.which("tclsh"):
        pytest.skip("Tcl is required to execute the real post-route command construction")
    source = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic", "programs",
                          "librelane_plugins", "librelane_plugin_vibeic", "postroute_sizing.tcl").read_text()
    start = source.index("set sizing_args")
    end = source.index("set changed", start)
    script = '''
proc append_if_exists_argument {variable key flag} {
    upvar 1 $variable args
    if {[info exists ::env($key)]} {lappend args $flag $::env($key)}
}
proc log_cmd {name args} {puts [list $name {*}$args]}
proc block {args} {return {}}
set ::block block
set ::env(VIBEIC_PRR_SETUP_SEQUENCE) default
set ::env(VIBEIC_PRR_SETUP_MARGIN) 0
set ::env(VIBEIC_PRR_HOLD_MARGIN) 0
set ::env(VIBEIC_PRR_SETUP_MAX_BUFFER_PCT) 5
set ::env(VIBEIC_PRR_HOLD_MAX_BUFFER_PCT) 5
'''
    actuator = source[start:end]
    baseline = subprocess.run(["tclsh"], input=script + actuator, text=True, capture_output=True, check=True)
    baseline_lines = baseline.stdout.splitlines()
    assert len([line for line in baseline_lines if line.startswith("repair_timing")]) == 2
    assert not any("recover_power" in line or "set_opt_config" in line for line in baseline_lines)
    optimized = subprocess.run(["tclsh"], input=script + '''
set ::env(VIBEIC_PRR_RECOVER_POWER_PCT) 50
set ::env(VIBEIC_PRR_MAX_UTIL_PCT) 80
set ::env(VIBEIC_PRR_LIMIT_SIZING_AREA) 1
set ::env(VIBEIC_PRR_LIMIT_SIZING_LEAKAGE) 1
''' + actuator, text=True, capture_output=True, check=True)
    lines = optimized.stdout.splitlines()
    assert lines[0] == "set_opt_config -limit_sizing_area 1 -limit_sizing_leakage 1"
    timing = [line for line in lines if line.startswith("repair_timing")]
    assert len(timing) == 3
    assert "-recover_power 50" in timing[0]
    assert "-setup" in timing[1] and "-recover_power" not in timing[1]
    assert "-hold" in timing[2] and "-recover_power" not in timing[2]
    assert all("-max_utilization 80" in line for line in timing)


@pytest.mark.parametrize("keep, slack, fixed, margins", [
    (1, -0.065, 1, "0"), (1, -0.065, 0, "0 1.295"), (1, 0.001, 0, ""), (0, -0.065, 0, "1.295")])
def test_a_kept_route_repairs_only_real_setup_violations_first(keep, slack, fixed, margins):
    """The optimizer margin turned 2 violating endpoints of a finished route into 95 and reopened 102 nets."""
    if not shutil.which("tclsh"):
        pytest.skip("Tcl is required to execute the real post-route command construction")
    source = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic", "programs",
                          "librelane_plugins", "librelane_plugin_vibeic", "postroute_sizing.tcl").read_text()
    body = source[source.index("if {!$rules_only || [worst_slack -max] < 0}"):
                  source.index("if {!$rules_only || [worst_slack -min] < 0}")]
    script = f"""
proc worst_slack arg {{return $::slack}}
proc append_if_exists_argument args {{}}
proc log_cmd {{cmd args}} {{
    lappend ::margins [lindex $args [expr {{[lsearch -exact $args -setup_margin] + 1}}]]
    if {{{fixed}}} {{set ::slack 0.061}}
}}
array set ::env {{VIBEIC_PRR_SETUP_MARGIN 1.295 VIBEIC_PRR_SETUP_SEQUENCE default
    VIBEIC_PRR_SETUP_MAX_BUFFER_PCT 10 VIBEIC_PRR_KEEP_ROUTE {keep}}}
set rules_only 1; set slack {slack}; set margins {{}}
{body}
puts $margins
"""
    assert subprocess.run(["tclsh"], input=script, text=True, capture_output=True, check=True).stdout.strip() == margins


def test_native_optional_recovery_variables_compile_without_eda(tmp_path):
    pytest.importorskip("librelane")
    from librelane.common import GenericDict
    from librelane.config import Config
    from librelane_plugins.librelane_plugin_vibeic.postroute_sizing import PostRouteSizing
    from flow_config import native_defaults

    variables = {var.name: var for var in PostRouteSizing.config_vars}
    overrides = {"VIBEIC_PRR_RECOVER_POWER_PCT": "50", "VIBEIC_PRR_MAX_UTIL_PCT": "80",
                 "VIBEIC_PRR_LIMIT_SIZING_AREA": "1", "VIBEIC_PRR_LIMIT_SIZING_LEAKAGE": "1"}
    (tmp_path / "work/flow").mkdir(parents=True)
    (tmp_path / "work/flow/native_overrides.json").write_text(json.dumps(overrides))
    config = native_defaults(Config({"DESIGN_DIR": str(tmp_path)}))
    for key, raw in overrides.items():
        variable = variables[key]
        assert variable.compile(GenericDict({}), [])[1] is None
        assert variable.compile(GenericDict({key: raw}), [], permissive_typing=True)[1] == Decimal(raw)
        assert variable.compile(config, [], permissive_typing=True)[1] == Decimal(raw)


def test_document_weights_and_unmeasured_reference_are_explicit(tmp_path):
    from flow_ppa_objective import compare_native, objective_weights

    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "policy.md").write_text("# PPA\nPPA_AREA_WEIGHT = 700\nPPA_POWER_WEIGHT = 200\n")
    weights = objective_weights(tmp_path)
    assert weights["values"] == {"performance": 10000, "power": 200, "area": 700}
    assert weights["source"] == {"performance": "inherited, not chosen", "power": "document", "area": "document"}
    reference = {"name": "reference", "metrics": {}, "all_pass": True, "rows": []}
    result = compare_native(reference, reference, weights)
    assert result["score"] is None and not result["eligible"]
    assert "NOT_MEASURED" in result["detail"]


def test_router_history_is_not_a_final_violation_penalty():
    from flow_ppa_objective import final_violation_metrics

    metrics = {"route__drc_errors__iter:0": 87, "route__drc_errors": 3,
               "route__drc_errors_final": 0, "magic__drc_error__count": 0}
    final = final_violation_metrics(metrics)
    assert final == {"route__drc_errors": 0, "magic__drc_error__count": 0}


def test_observed_native_violation_cannot_win_despite_a_passing_summary(tmp_path):
    from flow_ppa_objective import compare_native, objective_weights

    reference = {"name": "reference", "all_pass": True, "rows": [],
                 "resolved_settings": {"CLOCK_PERIOD": 10, "PDK": "process",
                    "STD_CELL_LIBRARY": "cells", "STA_CORNERS": ["nominal"]},
                 "metrics": {"design__instance__area": 100, "power__total": 10,
                             "timing__setup__ws": 2}}
    candidate = {**reference, "violation_metrics": {"magic__drc_error__count": 1}}
    result = compare_native(reference, candidate, objective_weights(tmp_path))
    assert not result["eligible"]
    assert result["score"] > compare_native(reference, reference, objective_weights(tmp_path))["score"]
    candidate["violation_metrics"]["magic__drc_error__count"] = None
    result = compare_native(reference, candidate, objective_weights(tmp_path))
    assert result["score"] is None and not result["eligible"]


@pytest.mark.parametrize("key,value", [("VIBEIC_PRR_SETUP_MARGIN", 0.5),
                                       ("VIBEIC_PRR_HOLD_MARGIN", 0.1)])
def test_per_design_routed_margin_survives_config_filtering(tmp_path, key, value):
    from flow_config import native_defaults, implementation_setting

    class Config(dict):
        def copy(self, **changes):
            return Config({**self, **changes})

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {
        "constraint_declarations": [{"kind": "flow_setting", "token": key, "value": value}]}}))
    assert implementation_setting(key)
    configured = native_defaults(Config(DESIGN_DIR=str(tmp_path), PDK="process"))
    assert configured[key] == value
    other = native_defaults(Config(PDK="process"))
    assert key not in other


def test_native_level_two_search_includes_both_routed_slew_repairs(tmp_path):
    from flow_ppa_variants import native_candidates, level_two_axes, SLEW_REPAIR, L2_SETTINGS
    activity={'steps':['Vibeic.PostRouteSizing']}
    axes, _=level_two_axes({},activity)
    assert axes['routed_slew']==[None,{SLEW_REPAIR:20},{SLEW_REPAIR:40}]
    assert SLEW_REPAIR in L2_SETTINGS
    candidates=native_candidates(tmp_path,{}, {},level=2,activity=activity)
    assert candidates[0]==('reference',{})
    assert len(candidates)<=24
    assert ("routed_slew_1",{SLEW_REPAIR:20}) in candidates
    assert ("routed_slew_2",{SLEW_REPAIR:40}) in candidates
    assert all('MAX_TRANSITION_CONSTRAINT' not in choice for _,choice in candidates)


def test_routed_slew_search_is_only_offered_when_native_repair_ran():
    from flow_ppa_variants import level_two_axes
    assert 'routed_slew' not in level_two_axes({}, {'steps':[]})[0]


def test_routed_slew_search_preserves_document_pinned_margin(tmp_path):
    from flow_ppa_variants import native_candidates, SLEW_REPAIR
    docs=tmp_path/'phase1/generated_docs';docs.mkdir(parents=True)
    (docs/'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields':{
        'constraint_declarations':[{'kind':'flow_setting','token':SLEW_REPAIR,'value':30}]}}))
    candidates=native_candidates(tmp_path,{SLEW_REPAIR:30},{SLEW_REPAIR:30},level=2,
        activity={'steps':['Vibeic.PostRouteSizing']})
    assert all(SLEW_REPAIR not in choice for _,choice in candidates)


def _disable_clock_gate_axis(monkeypatch):
    from flow_ppa_variants import level_two_axes

    def ordinary_axes(*args, **kwargs):
        axes, skipped = level_two_axes(*args, **kwargs)
        return {name: options for name, options in axes.items() if name != "clock_gate"}, skipped

    monkeypatch.setattr("flow_ppa_variants.level_two_axes", ordinary_axes)


def test_public_clock_gate_axis_keeps_ordinary_arms(tmp_path, monkeypatch):
    from flow_ppa_variants import level_two_axes, native_candidates

    original = {"FP_CORE_UTIL": 40, "SYNTH_CLOCKGATE_SYNC_RESET": False}
    resolved = {"SYNTH_STRATEGY": "DELAY 2", "SYNTH_CLOCKGATE_SYNC_RESET": False}
    activity = {"steps": ["Yosys.Synthesis"]}
    axes, _ = level_two_axes(resolved, activity)
    assert axes["clock_gate"] == [None, *[{
        "SYNTH_STRATEGY": "DELAY 2", "SYNTH_CLOCKGATE_MIN_WIDTH": width,
        "SYNTH_CLOCKGATE_SYNC_RESET": True} for width in (4, 8, 16)]]
    candidates = native_candidates(tmp_path, original, resolved, level=2, activity=activity)
    assert candidates[0] == ("reference", original)
    assert dict(candidates)["clock_gate_1"] == {
        **original, **axes["clock_gate"][1]}
    assert len(candidates) <= 24
    assert candidates == native_candidates(tmp_path, original, resolved, level=2, activity=activity)
    for level in (0, 1):
        ordinary = native_candidates(tmp_path, original, resolved, level=level, activity=activity)
        with monkeypatch.context() as control:
            _disable_clock_gate_axis(control)
            expected = native_candidates(tmp_path, original, resolved, level=level, activity=activity)
        assert ordinary == expected
        assert not any(name.startswith("clock_gate_") for name, _ in ordinary)
        assert all("SYNTH_CLOCKGATE_MIN_WIDTH" not in settings
                   and settings["SYNTH_CLOCKGATE_SYNC_RESET"] is False for _, settings in ordinary)
    assert original == {"FP_CORE_UTIL": 40, "SYNTH_CLOCKGATE_SYNC_RESET": False}
    assert resolved == {"SYNTH_STRATEGY": "DELAY 2", "SYNTH_CLOCKGATE_SYNC_RESET": False}


@pytest.mark.parametrize("strategy,exit_code", [(None, 0), ("unknown", 0), ("AREA 0", 1)])
def test_clock_gate_axis_requires_successful_synthesis_and_its_resolved_strategy(strategy, exit_code):
    from flow_ppa_variants import level_two_axes

    activity = explorer.native_activity([{"native_steps": [{
        "name": "Yosys.Synthesis", "ran": True, "exit_code": exit_code}]}])
    axes, skipped = level_two_axes({"SYNTH_STRATEGY": strategy}, activity)
    assert "clock_gate" not in axes
    assert "clock gating" in skipped
    assert "clock_gate" not in level_two_axes({"SYNTH_STRATEGY": "AREA 0"}, {"steps": []})[0]


@pytest.mark.parametrize("token,value", [
    ("SYNTH_CLOCKGATE_MIN_WIDTH", 8),
    ("SYNTH_CLOCKGATE_SYNC_RESET", False),
    ("SYNTH_CLOCKGATE_SYNC_RESET", True),
])
def test_document_pin_suppresses_the_whole_clock_gate_axis(tmp_path, token, value):
    from flow_ppa_variants import native_candidates, pinned_settings

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {
        "constraint_declarations": [{"kind": "flow_setting", "token": token, "value": value}]}}))
    original = {"SYNTH_CLOCKGATE_MIN_WIDTH": 8, "SYNTH_CLOCKGATE_SYNC_RESET": False}
    expected = {key: setting for key, setting in original.items() if key != token}
    candidates = native_candidates(tmp_path, original, {"SYNTH_STRATEGY": "AREA 0"},
        level=2, activity={"steps": ["Yosys.Synthesis"]})
    assert token in pinned_settings(tmp_path)
    assert not any(name.startswith("clock_gate_") for name, _ in candidates)
    for _, settings in candidates:
        assert token not in settings
        assert {key: settings[key] for key in expected} == expected


@pytest.mark.parametrize("recovery,has_gate", [(None, False), (50, True)])
def test_clock_gate_probe_keeps_reserved_probes_and_the_existing_cap(tmp_path, monkeypatch, recovery, has_gate):
    from flow_ppa_variants import RECOVERY, native_candidates

    lef = tmp_path / "native.lef"
    lef.write_text("MANUFACTURINGGRID 0.005 ;\n")
    resolved = {"TECH_LEFS": {"*": str(lef)}, "DEFAULT_CORNER": "nominal",
        "VDD_PIN": "P", "GND_PIN": "G", "PDN_VWIDTH": 1.6, "PDN_HWIDTH": 1.6,
        "PDN_VSPACING": 1.7, "PDN_HSPACING": 1.7, "PDN_VPITCH": 153.6,
        "PDN_HPITCH": 153.18, "PDN_CFG": None, "PDN_CORE_RING_CONNECT_TO_PADS": False,
        "SYNTH_STRATEGY": "AREA 2", "EXTRA_EXCLUDED_CELLS": []}
    if recovery is not None:
        resolved[RECOVERY] = recovery
    activity = {"steps": ["OpenROAD.GeneratePDN", "Vibeic.PostRouteSizing", "Yosys.Synthesis"],
                "em_worst_utilization_pct": 664.63, "fanout_violations": 1,
                "cts_preclustering": True}
    with monkeypatch.context() as control:
        _disable_clock_gate_axis(control)
        before = native_candidates(tmp_path, {}, resolved, level=2, activity=activity)
    after = native_candidates(tmp_path, {}, resolved, level=2, activity=activity)
    reserved = lambda rows: [(name, settings) for name, settings in rows
                             if name.startswith(("routed_slew_", "pdn_capacity_", "electrical_"))]
    assert reserved(after) == reserved(before)
    assert len(after) == len(before) == 24
    assert any(name == "clock_gate_1" for name, _ in after) is has_gate
    if not has_gate:
        assert after == before


@pytest.mark.parametrize("case", ["overload", "no_gain", "pinned", "within_limit"])
def test_measured_grid_overload_gets_one_followup_trial(tmp_path, monkeypatch, case):
    project = tmp_path / "project"
    if case == "pinned":
        docs = project / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {"constraint_declarations": [
            {"kind": "flow_setting", "token": "PDN_VPITCH", "value": 150}]}}))
    lef = tmp_path / "tech.lef"
    lef.write_text("MANUFACTURINGGRID 0.005 ;\n")
    grid = {"PDN_VWIDTH": 1.6, "PDN_HWIDTH": 1.6, "PDN_VPITCH": 150, "PDN_HPITCH": 150,
            "PDN_VSPACING": 1.7, "PDN_HSPACING": 1.7}
    monkeypatch.setattr(explorer, "variants", lambda project, **kwargs:
                        [("reference", {}), ("dense", {"FP_CORE_UTIL": 45})])
    ran = []

    def run(project, output, variant, *args):
        name, overrides = variant
        ran.append((name, overrides))
        dense = name != "reference"
        overloaded = dense and "PDN_VPITCH" not in overrides and case != "within_limit"
        failed = name == "dense"
        return {"name": name, "project": str(output / name), "overrides": overrides,
                "rows": [{"name": "native_grid", "status": "FAIL" if failed else "PASS"}],
                "exit_code": 1 if failed else 0, "all_pass": not failed,
                "native_activity": {"steps": ["OpenROAD.GeneratePDN"],
                                    "em_worst_utilization_pct": 160 if overloaded else 80},
                "resolved_settings": {"CLOCK_PERIOD": 10, "PDK": "process", "STD_CELL_LIBRARY": "cells",
                    "STA_CORNERS": ["nominal"], "DEFAULT_CORNER": "nominal", "TECH_LEFS": {"nominal": str(lef)},
                    "VDD_NETS": ["VDD"], "GND_NETS": ["VSS"], **grid,
                    **{key: value for key, value in overrides.items() if key in grid}},
                "metrics": {"design__instance__area": (120 if case == "no_gain" else 80) if dense else 100,
                            "power__total": 10, "timing__setup__ws": 2}}

    monkeypatch.setattr(explorer, "run_variant", run)
    report = explorer.explore(project, tmp_path / "output", cpus=2, jobs=2)
    names = [name for name, _ in ran]
    if case == "overload":
        # Its own measured overload of 160 % asks for twice the strap density.
        assert names == ["reference", "dense", "dense_grid"]
        assert ran[2][1] == {"FP_CORE_UTIL": 45, "PDN_VWIDTH": 1.6, "PDN_VPITCH": 75.0, "PDN_HPITCH": 75.0}
        followup = report["variants"][2]
        assert followup["grid_followup_of"] == "dense" and followup["all_pass"]
        assert report["selected"] == "dense_grid" and report["planned_trials"] == 3
        assert report["variants"][1]["all_pass"] is False
    else:
        assert names == ["reference", "dense"]
        assert report["selected"] == "reference"


def test_adding_an_axis_leaves_the_other_coordinates_of_every_draw(tmp_path, monkeypatch):
    import flow_ppa_variants as proposer

    placement = {"placement": [None, {"GPL_CELL_PADDING": 2}, {"GPL_CELL_PADDING": 4}],
                 "routing": [None, {"GRT_ADJUSTMENT": 0.1}, {"GRT_ADJUSTMENT": 0.5}]}
    added = {"routed_slew": [None, {proposer.SLEW_REPAIR: 20}, {proposer.SLEW_REPAIR: 40}]}

    def draws(axes):
        monkeypatch.setattr(proposer, "level_two_axes", lambda resolved, activity: (dict(axes), {}))
        return {name: settings for name, settings in
                proposer.native_candidates(tmp_path, {}, {}, level=2) if name.startswith("native_")}

    before, after = draws(placement), draws({**placement, **added})
    shared = before.keys() & after.keys()
    assert len(shared) >= 3
    for name in shared:
        kept = {key: value for key, value in after[name].items() if key != proposer.SLEW_REPAIR}
        assert kept == before[name], name
    # The new axis is really drawn, and a draw keeps its number as its name.
    assert any(proposer.SLEW_REPAIR in settings for settings in after.values())
    assert draws(placement) == before
