import json
from pathlib import Path

import pytest

import flow_explore as explorer
import flow_ppa_knob_probe as knob_probe
import flow_ppa_variants as proposer
import flow_timing_fmax as fmax

CLOCK_RPT = """Clock: clk
Period: 24.000000

===========================================================================
report_clock_min_period
============================================================================
clk period_min = {period} fmax = {fmax}
"""


def _sta(tmp_path, corners, clocks=1, sdc=None):
    step = tmp_path / "openroad_stapostpnr"
    metrics = {}
    for corner, (period, mhz, slack) in corners.items():
        (step / corner).mkdir(parents=True)
        text = CLOCK_RPT.format(period=period, fmax=mhz)
        if clocks > 1:
            text += "\nClock: clk2\n" + "clk2 period_min = 1.00 fmax = 1000.00\n"
        (step / corner / "clock.rpt").write_text(text)
        metrics[f"timing__setup__ws__corner:{corner}"] = slack
    (step / "state_out.json").write_text(json.dumps({"metrics": metrics}))
    config = {"CLOCK_PERIOD": 24, "IO_DELAY_CONSTRAINT": 20, **({"SIGNOFF_SDC_FILE": sdc} if sdc else {})}
    return step, config


def test_fmax_is_the_tools_register_to_register_number_and_effective_period_is_separate(tmp_path):
    step, config = _sta(tmp_path, {"max_ss_125C_4v50": ("6.95", "143.90", 13.392809),
                                   "nom_tt_025C_5v00": ("3.85", "259.89", 15.869359)})
    report = fmax.corner_report(step, config)
    metrics = report["metrics"]
    assert metrics["timing__fmax__clock:clk__corner:max_ss_125C_4v50"] == pytest.approx(143.90e6)
    assert metrics["timing__period_min__clock:clk__corner:max_ss_125C_4v50"] == pytest.approx(6.95)
    assert metrics["timing__effective_period__corner:max_ss_125C_4v50"] == pytest.approx(24 - 13.392809)
    assert metrics["timing__effective_period__corner:nom_tt_025C_5v00"] == pytest.approx(24 - 15.869359)
    assert "register-to-register" in report["detail"]
    assert "scale with the clock" in report["detail"]


def test_design_sdc_is_named_and_multi_clock_has_no_single_effective_period(tmp_path):
    step, config = _sta(tmp_path, {"max_ss": ("6.95", "143.90", 1.0)}, clocks=2, sdc="/x/design.sdc")
    report = fmax.corner_report(step, config)
    assert "timing__effective_period__corner:max_ss" not in report["metrics"]
    assert "timing__fmax__clock:clk2__corner:max_ss" in report["metrics"]
    assert "design SDC design.sdc" in report["detail"]
    assert "no single effective period" in report["detail"]


def test_no_sta_reports_publish_nothing(tmp_path):
    assert fmax.corner_report(tmp_path / "missing", {"CLOCK_PERIOD": 10})["metrics"] == {}


def _synthesis(tmp_path, types):
    synthesis = tmp_path / "yosys_synthesis"
    (synthesis / "reports").mkdir(parents=True)
    (synthesis / "reports/pre_techmap.json").write_text(json.dumps({"design": {"num_cells_by_type": types}}))
    return {"name": "Yosys.Synthesis", "ran": True, "exit_code": 0, "reports": str(synthesis)}


def _resizer(tmp_path, log, utilisation):
    directory = tmp_path / "openroad_resizertimingpostcts"
    directory.mkdir()
    (directory / "openroad-resizertimingpostcts.log").write_text(log)
    (directory / "state_out.json").write_text(json.dumps(
        {"metrics": {"design__instance__utilization": utilisation}}))
    return {"name": "OpenROAD.ResizerTimingPostCTS", "ran": True, "exit_code": 0, "reports": str(directory)}


QUIET = "[INFO RSZ-0098] No setup violations found\n[INFO RSZ-0033] No hold violations found.\n"
BUSY = "[INFO RSZ-0045] Inserted 12 buffers, 3 to split loads.\n[INFO RSZ-0041] Resized 40 instances.\n"


def test_probe_separates_structural_from_reference_point_findings(tmp_path):
    knobs = knob_probe.probe([_synthesis(tmp_path, {"$_SDFF_PP0_": 64, "$_AND_": 40}),
                              _resizer(tmp_path, QUIET, .66)])
    gating = knobs["clock gating"]
    assert (gating["kind"], gating["effect"]) == ("structural", "none")
    assert "64 $_SDFF_PP0_" in gating["evidence"]
    limit = knobs["OpenROAD.ResizerTimingPostCTS max utilisation"]
    assert (limit["kind"], limit["effect"]) == ("reference_point", "none")
    assert "RSZ-0098" in limit["evidence"]
    assert knobs["OpenROAD.ResizerTimingPostCTS setup repair share"]["effect"] == "none"
    here = knob_probe.inert_settings(knobs, keeps_reference_point=True)
    moved = knob_probe.inert_settings(knobs, keeps_reference_point=False)
    assert {"SYNTH_CLOCKGATE_MIN_WIDTH", "PL_RESIZER_SETUP_MAX_UTIL_PCT",
            "PL_RESIZER_SETUP_REPAIR_TNS_PCT"} <= here.keys()
    assert "SYNTH_CLOCKGATE_MIN_WIDTH" in moved
    assert "PL_RESIZER_SETUP_MAX_UTIL_PCT" not in moved


def test_probe_negative_controls_keep_knobs_that_can_act(tmp_path):
    knobs = knob_probe.probe([_synthesis(tmp_path, {"$_DFFE_PP_": 16, "$_SDFF_PP0_": 4}),
                              _resizer(tmp_path, BUSY, .85)])
    assert knobs["clock gating"]["effect"] == "possible"
    assert "16 flip-flops with a clock enable" in knobs["clock gating"]["evidence"]
    assert knobs["OpenROAD.ResizerTimingPostCTS max utilisation"]["effect"] == "possible"
    assert knobs["OpenROAD.ResizerTimingPostCTS setup repair share"]["effect"] == "possible"


def test_probe_utilisation_below_the_lowest_limit_is_inactive_even_after_repair(tmp_path):
    knobs = knob_probe.probe([_resizer(tmp_path, BUSY, .66)], lowest_limit_pct=80)
    limit = knobs["OpenROAD.ResizerTimingPostCTS max utilisation"]
    assert limit["effect"] == "none" and "0.6600" in limit["evidence"]
    assert knobs["clock gating"]["effect"] is None


def test_missing_reports_are_not_measured_not_dead(tmp_path):
    knobs = knob_probe.probe([{"name": "Yosys.Synthesis", "ran": True, "exit_code": 0,
                               "reports": str(tmp_path / "none")}])
    assert knobs["clock gating"]["effect"] is None
    assert knob_probe.inert_settings(knobs, keeps_reference_point=True) == {}


def test_native_activity_carries_the_probe(tmp_path):
    rows = [{"native_steps": [_synthesis(tmp_path, {"$_SDFF_PP0_": 8})]}]
    activity = explorer.native_activity(rows)
    assert activity["knob_probe"]["clock gating"]["effect"] == "none"


def test_dead_and_inactive_knobs_leave_the_candidates(tmp_path):
    knobs = knob_probe.probe([_synthesis(tmp_path, {"$_SDFF_PP0_": 64}), _resizer(tmp_path, QUIET, .5)])
    activity = {"steps": ["Yosys.Synthesis", "OpenROAD.ResizerTimingPostCTS"], "knob_probe": knobs}
    project = tmp_path / "project"
    project.mkdir()
    level_one = dict(proposer.native_candidates(project, {}, {"SYNTH_STRATEGY": "AREA 0"},
                                                level=1, activity=activity))
    # Only the probed resizer's limits leave; the unprobed post-route limit stays.
    assert level_one["resizer_util_80"] == {"VIBEIC_PRR_MAX_UTIL_PCT": 80}
    assert all(not {"PL_RESIZER_SETUP_MAX_UTIL_PCT", "PL_RESIZER_HOLD_MAX_UTIL_PCT"} & settings.keys()
               for settings in level_one.values())
    axes, skipped = proposer.level_two_axes({"SYNTH_STRATEGY": "AREA 0"}, activity)
    assert "clock_gate" not in axes
    assert skipped["clock gating"].startswith("Structural: no effect on this netlist at any setting")
    assert skipped["OpenROAD.ResizerTimingPostCTS max utilisation"].startswith("Not active at the reference point only")
    level_two = proposer.native_candidates(project, {}, {"SYNTH_STRATEGY": "AREA 0"}, level=2, activity=activity)
    assert all("SYNTH_CLOCKGATE_MIN_WIDTH" not in settings for _, settings in level_two)


def test_without_a_probe_the_candidates_are_unchanged(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    level_one = dict(proposer.native_candidates(project, {}, {}, level=1, activity={}))
    assert "resizer_util_80" in level_one


@pytest.mark.parametrize("missing_rate", ["unavailable", "NaN", "inf"])
def test_invalid_fmax_leaves_other_native_timing_available(tmp_path, missing_rate):
    step, config = _sta(tmp_path, {"max_ss": ("6.95", missing_rate, 13.0),
                                   "nom_tt": ("3.85", "259.89", 15.0)})
    metrics = fmax.corner_report(step, config)["metrics"]
    assert "timing__fmax__clock:clk__corner:max_ss" not in metrics
    assert "timing__period_min__clock:clk__corner:max_ss" not in metrics
    assert metrics["timing__fmax__clock:clk__corner:nom_tt"] == pytest.approx(259.89e6)
    assert metrics["timing__effective_period__corner:max_ss"] == 11.0
