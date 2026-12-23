import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_native_timing as reader
import librelane_prelayout as native


CAL = Path(__file__).resolve().parents[1] / "calibration"
SOURCE = "/tmp/mig92/cal/cal_full.sdc"


def corner(root, name="tt", *, positive=False, checks=True):
    directory = root / name
    directory.mkdir(parents=True)
    log = "sta_prepnr_sdc_bad_port_positive.log" if positive else "sta_prepnr_linked_clean_negative.log"
    transcript = (CAL / log).read_text()
    (directory / "sta.log").write_text(transcript)
    if checks:
        report = transcript.split("%OL_CREATE_REPORT checks.rpt\n", 1)[1].split("%OL_END_REPORT", 1)[0]
        (directory / "checks.rpt").write_text(report)
    return directory




def test_missing_reports_never_become_zero(tmp_path):
    result = reader.read_sta_reports(tmp_path, {})
    assert result["metrics"] == {}
    assert result["reports"] == []
    assert "No native STA corner reports" in result["detail"]


def test_log_without_check_setup_never_becomes_zero(tmp_path):
    directory = tmp_path / "tt"
    directory.mkdir()
    (directory / "sta.log").write_text(f"Reading design constraints file at '{SOURCE}'\n")
    assert reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": SOURCE})["metrics"] == {}


def test_native_empty_warning_sections_report_zero(tmp_path):
    directory = corner(tmp_path)
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": SOURCE})
    assert result["metrics"] == {"unconstrained_endpoints": 0,
                                  "unconstrained_required_paths": 0,
                                  "invalid_timing_exceptions": 0}
    assert set(result["reports"]) == {str(directory / "checks.rpt"), str(directory / "sta.log")}


def test_native_warning_counts_sum_across_corners(tmp_path):
    corner(tmp_path, "tt", positive=True)
    corner(tmp_path, "ss", positive=True)
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": "/tmp/mig92/cal/cal_bad_port.sdc"})
    assert result["metrics"] == {"unconstrained_endpoints": 2,
                                  "unconstrained_required_paths": 4,
                                  "invalid_timing_exceptions": 2}


def test_native_log_can_supply_the_reported_check_setup_section(tmp_path):
    corner(tmp_path, checks=False)
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": SOURCE})
    assert result["metrics"]["unconstrained_required_paths"] == 0


def test_truncated_check_setup_log_does_not_publish_a_clean_corner(tmp_path):
    directory = corner(tmp_path)
    log = directory / "sta.log"
    text = log.read_text()
    end = text.index("%OL_END_REPORT", text.index("check_setup -verbose"))
    log.write_text(text[:end])
    assert reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": SOURCE})["metrics"] == {}


@pytest.mark.parametrize("bad_sdc,expected", [(True, "FAIL"), (False, "NOT_MEASURED")])
def test_incomplete_setup_keeps_only_measured_sdc_findings(tmp_path, bad_sdc, expected):
    import flow_engine as engine

    row = next(r for r in engine.read_json(engine.TABLE)["steps"] if r["name"] == "pre_layout_timing")
    directory = corner(tmp_path / "steps" / row["name"] / "openroad_staprepnr",
                       positive=bad_sdc, checks=False)
    log = directory / "sta.log"
    text = log.read_text()
    log.write_text(text[:text.index("check_setup -verbose")])
    source = reader._SDC_READ.search(text)[1]
    result = engine.finish_step(tmp_path, row, row["tool"], engine.ToolResult(True, 0),
                                {"PNR_SDC_FILE": source}, {"digital_netlist": True}, elapsed=0)
    assert result["status"] == expected
    assert result["native_metrics"] == ({"invalid_timing_exceptions": 1} if bad_sdc else {})


def test_complete_log_preserves_findings_when_checks_file_is_short(tmp_path):
    directory = corner(tmp_path, positive=True)
    (directory / "checks.rpt").write_text("check_setup -verbose\n")
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": "/tmp/mig92/cal/cal_bad_port.sdc"})
    assert result["metrics"]["unconstrained_endpoints"] == 1
    assert result["metrics"]["unconstrained_required_paths"] == 2


def test_a_missing_corner_section_cannot_publish_a_partial_zero(tmp_path):
    corner(tmp_path, "tt")
    directory = tmp_path / "ss"
    directory.mkdir()
    (directory / "sta.log").write_text(f"Reading design constraints file at '{SOURCE}'\n")
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": SOURCE})
    assert result["metrics"] == {}
    assert "ss: native check_setup section is missing" in result["detail"]


def test_a_missing_native_corner_directory_cannot_publish_a_partial_zero(tmp_path):
    corner(tmp_path, "tt")
    (tmp_path / "state_out.json").write_text(json.dumps({"metrics": {
        "timing__setup__ws__corner:tt": 1, "timing__setup__ws__corner:ss": 2}}))
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": SOURCE, "STA_CORNERS": ["tt", "ss"]})
    assert result["metrics"] == {}
    assert "ss: native check_setup section is missing" in result["detail"]


def test_a_missing_corner_cannot_hide_a_completed_corners_violations(tmp_path):
    corner(tmp_path, "tt", positive=True)
    (tmp_path / "state_out.json").write_text(json.dumps({"metrics": {
        "timing__setup__ws__corner:tt": 1, "timing__setup__ws__corner:ss": 2}}))
    result = reader.read_sta_reports(tmp_path, {
        "PNR_SDC_FILE": "/tmp/mig92/cal/cal_bad_port.sdc", "STA_CORNERS": ["tt", "ss"]})
    assert result["metrics"] == {"unconstrained_endpoints": 1,
                                  "unconstrained_required_paths": 2,
                                  "invalid_timing_exceptions": 1}


def test_native_output_supplies_the_deduplicated_corner_population(tmp_path):
    corner(tmp_path, "tt")
    config = {"PNR_SDC_FILE": SOURCE, "STA_CORNERS": ["tt", "min_tt", "max_tt"]}
    assert reader.read_sta_reports(tmp_path, config)["metrics"] == {}
    (tmp_path / "state_out.json").write_text(json.dumps({"metrics": {"timing__setup__ws__corner:tt": 1}}))
    assert reader.read_sta_reports(tmp_path, config)["metrics"]["unconstrained_endpoints"] == 0


def test_diagnostics_use_the_sdc_actually_read_not_a_matching_basename(tmp_path):
    directory = corner(tmp_path)
    with (directory / "sta.log").open("a") as stream:
        stream.write(f"\nWarning 366: /other/cal_full.sdc line 2, port 'foreign' not found.\n")
        stream.write(f"Warning 366: {SOURCE} line 3, port 'actual' not found.\n")
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": SOURCE})
    assert result["metrics"]["invalid_timing_exceptions"] == 1


def test_unknown_sdc_source_is_unmeasured_even_with_a_clean_report(tmp_path):
    corner(tmp_path)
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": "/another/cal_full.sdc"})
    assert "invalid_timing_exceptions" not in result["metrics"]
    assert result["metrics"]["unconstrained_endpoints"] == 0


def test_native_config_and_state_supply_the_actual_sdc_context(tmp_path):
    corner(tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({"PNR_SDC_FILE": None, "FALLBACK_SDC": SOURCE}))
    (tmp_path / "state_in.json").write_text(json.dumps({"sdc": "/another/generated.sdc"}))
    result = reader.read_sta_reports(tmp_path, {})
    assert result["metrics"]["invalid_timing_exceptions"] == 0
    assert str(tmp_path / "config.json") in result["reports"]
    assert str(tmp_path / "state_in.json") in result["reports"]


def _test_mode_document(project, *, functional=0, frequency=10):
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    fields = {"scan_required": True,
              "scan_chains": [{"scan_enable": "shift", "clock": "clk",
                               "frequency_mhz": frequency}],
              "test_mode": {"functional_values": {"shift": functional},
                            "reset": {"signal": "rst_n", "shift_value": 1}}}
    (docs / "L20_DFT_SCAN.json").write_text(json.dumps({"fields": fields}))
    return fields


def test_documented_modes_include_shift_period_and_reset(tmp_path):
    _test_mode_document(tmp_path)
    declared, problem = reader.documented_test_modes(tmp_path)
    assert problem == ""
    assert declared["modes"] == {
        "functional": {"case": [("shift", 0)], "clocks": {}},
        "scan_shift": {"case": [("shift", 1), ("rst_n", 1)], "clocks": {"clk": "100.0"}},
        "scan_capture": {"case": [("shift", 0)], "clocks": {}}}


def test_undocumented_shift_frequency_keeps_signoff_clock(tmp_path):
    _test_mode_document(tmp_path, frequency=None)
    declared, problem = reader.documented_test_modes(tmp_path)
    assert problem == ""
    assert declared["modes"]["scan_shift"]["clocks"] == {}


def test_no_scan_chain_leaves_native_sta_unchanged(tmp_path):
    directory = tmp_path / "sta"
    directory.mkdir()
    (directory / "state_in.json").write_text("{}")
    assert reader.test_mode_scenes(directory, {}, project=tmp_path) == {}


def test_undocumented_functional_level_leaves_every_scene_unmeasured(tmp_path):
    _test_mode_document(tmp_path, functional=None)
    directory = tmp_path / "sta"
    directory.mkdir()
    (directory / "state_in.json").write_text("{}")
    (directory / "state_out.json").write_text(json.dumps({"metrics": {
        "timing__setup__ws__corner:tt": 1, "timing__setup__ws__corner:ss": 1}}))
    (directory / "config.json").write_text("{}")
    result = reader.test_mode_scenes(directory, {}, project=tmp_path)
    assert len(result["metrics"]) == 3 * 2 * 4
    assert set(result["metrics"].values()) == {None}
    assert result["native_steps"][0]["status"] == "NOT_MEASURED"
    assert "functional level of shift" in result["detail"]


def test_mode_sdc_requires_exact_top_port_and_source_clock():
    text = reader._mode_sdc("create_clock -period 8 [get_ports clk]\n", "scan_shift",
                            {"case": [("shift", 1)], "clocks": {"clk": "100.0"}}, "L20")
    assert text.startswith("create_clock -period 8 [get_ports clk]\n")
    assert "get_ports -quiet {shift}" in text
    assert "if {[llength $_vibeic_ports] != 1} {error" in text
    assert "set_case_analysis 1 $_vibeic_ports" in text
    assert "get_ports -quiet {clk}" in text
    assert "if {[llength $_vibeic_names] != 1} {error" in text
    assert "-period 100.0 $_vibeic_source" in text


@pytest.mark.parametrize("functional", [0, 1])
def test_scene_checks_grade_modes_without_matching_merged_patterns(functional):
    import flow_engine
    table = json.loads((Path(__file__).resolve().parents[2] / "flow/steps.json").read_text())
    checks = next(row["checks"] for row in table["steps"] if row["name"] == "final_electrical_analysis")
    checks = [check for check in checks if check["metric"].startswith("timing__setup_vio__count")]
    features = {"requires_scan": True, "digital_physical": True, "assembly_only": False}
    metrics = {"timing__setup_vio__count__corner:tt": 0,
               "timing__setup_vio__count__mode:functional__corner:tt": 0,
               "timing__setup_vio__count__mode:scan_shift__corner:tt": functional,
               "timing__setup_vio__count__mode:scan_capture__corner:tt": None}
    observed = flow_engine.measure(checks, metrics, {"SETUP_VIOLATION_CORNERS": ["tt"]}, features)
    assert len(observed) == 4
    assert {item["metric"]: item["status"] for item in observed} == {
        "timing__setup_vio__count__corner:tt": "PASS",
        "timing__setup_vio__count__mode:functional__corner:tt": "PASS",
        "timing__setup_vio__count__mode:scan_shift__corner:tt": "FAIL" if functional else "PASS",
        "timing__setup_vio__count__mode:scan_capture__corner:tt": "NOT_MEASURED"}




if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Compare actual native STA reports with expected counts.")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--expected", type=json.loads, required=True)
    args = parser.parse_args()
    result = reader.read_sta_reports(args.directory, {})
    assert result["metrics"] == args.expected, result
    print(json.dumps(result, indent=2))


def test_signoff_sdc_follows_the_order_the_native_sta_reads():
    assert reader.signoff_sdc({"SIGNOFF_SDC_FILE": "s", "PNR_SDC_FILE": "p", "FALLBACK_SDC": "f"}) == "s"
    assert reader.signoff_sdc({"SIGNOFF_SDC_FILE": None, "PNR_SDC_FILE": "p", "FALLBACK_SDC": "f"}) == "p"
    assert reader.signoff_sdc({"SIGNOFF_SDC_FILE": None, "PNR_SDC_FILE": None, "FALLBACK_SDC": "f"}) == "f"
    assert reader.signoff_sdc({}) is None


@pytest.mark.parametrize("slow_hold, expected", [
    (None, "NOT_MEASURED"), (0, "PASS"), (1, "FAIL"),
])
def test_signoff_does_not_lose_a_corners_missing_violation_count(slow_hold, expected):
    from flow_engine import TABLE, ToolResult, evaluate, measure, read_json
    from timing_corner_coverage import PLANNED

    checks = [check for check in read_json(TABLE)["steps"][93]["checks"]
              if check.get("when") == "otherwise"]
    metrics = {PLANNED: ["tt", "ss"]}
    for check in checks:
        prefix = check["metric"].removesuffix("*")
        metrics[prefix + "tt"] = metrics[prefix + "ss"] = 0
    hold = "timing__hold_vio__count__corner:ss"
    if slow_hold is None:
        del metrics[hold]
    else:
        metrics[hold] = slow_hold
    result = ToolResult(True, 0, metrics)
    observed = measure(checks, metrics, {"HOLD_VIOLATION_CORNERS": ["*"]}, {})
    assert evaluate(result, observed) == expected
    assert evaluate(result, measure(checks, metrics, {"HOLD_VIOLATION_CORNERS": ["tt"]}, {})) == "PASS"


@pytest.mark.parametrize("ic,damaged", [(False, False), (False, True), (True, False)])
def test_only_chip_timing_reads_pad_preparation(tmp_path, ic, damaged):
    import flow_engine as engine

    prep = tmp_path / "work/flow/chip/preparation.json"
    prep.parent.mkdir(parents=True)
    prep.write_text("{" if damaged else json.dumps({"ports": [{"name": "tx", "direction": "output"}]}))
    row = next(r for r in engine.read_json(engine.TABLE)["steps"] if r["name"] == "pre_layout_timing")
    native_corner = corner(tmp_path / "steps" / row["name"] / "openroad_staprepnr", positive=True)
    source = reader._SDC_READ.search((native_corner / "sta.log").read_text())[1]
    result = engine.finish_step(tmp_path, row, row["tool"], engine.ToolResult(True, 0),
                                {"PNR_SDC_FILE": source},
                                {"digital_netlist": True, "ic": ic, "hard_ip": not ic}, elapsed=0)
    assert (str(prep) in result["reports"]) is ic
    assert result["native_metrics"]["invalid_timing_exceptions"] > 0
    assert result["status"] == "FAIL"
    assert "reset release window" not in result["detail"]


def test_the_timing_row_names_the_written_reset_release_window(tmp_path):
    prep = tmp_path / "work/flow/chip/preparation.json"
    prep.parent.mkdir(parents=True)
    corner(tmp_path / "sta", positive=True)
    for release, stated in (({"port": "arst_n", "edge": "rise", "max_ns": 123.333333}, True),
                            ({"not_written": "no sentence"}, False)):
        prep.write_text(json.dumps({"ports": [], "reset_release": release}))
        detail = reader.read_sta_reports(tmp_path / "sta", {}, project=tmp_path)["detail"]
        assert ("Input delay -max 123.333 ns on arst_n (rise) is the documents' reset release window: "
                f"reset_release in {prep}." in detail) is stated


@pytest.mark.parametrize("bad_sdc,expected", [(True, "FAIL"), (False, "PASS")])
def test_fixed_pinout_wrapper_ignores_stale_die_pad_preparation(tmp_path, bad_sdc, expected):
    import flow_engine as engine

    prep = tmp_path / "work/flow/chip/preparation.json"
    prep.parent.mkdir(parents=True)
    prep.write_text("{")
    row = next(r for r in engine.read_json(engine.TABLE)["steps"] if r["name"] == "pre_layout_timing")
    directory = corner(tmp_path / "steps" / row["name"] / "openroad_staprepnr", positive=bad_sdc)
    source = reader._SDC_READ.search((directory / "sta.log").read_text())[1]
    result = engine.finish_step(tmp_path, row, row["tool"], engine.ToolResult(True, 0),
                                {"PNR_SDC_FILE": source}, {"digital_netlist": True, "ic": True,
                                "fixed_pinout_wrapper": True}, elapsed=0)
    assert str(prep) not in result["reports"]
    assert result["status"] == expected


def test_sdc_filename_with_spaces_keeps_native_warning(tmp_path):
    directory = corner(tmp_path, positive=True)
    log = directory / "sta.log"
    log.write_text(log.read_text().replace("cal_bad_port.sdc", "top io.sdc"))
    source = str(Path(SOURCE).with_name("top io.sdc"))
    result = reader.read_sta_reports(tmp_path, {"PNR_SDC_FILE": source})
    assert result["metrics"]["invalid_timing_exceptions"] == 1
