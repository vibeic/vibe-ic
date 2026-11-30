"""Activity uses the captured native netlist and the real simulation/power tools."""
import json
from pathlib import Path
import shutil

import pytest

import flow_activity
from flow_engine import ToolResult, evaluate, finish_step
from programs.tests._hostpaths import require_repo


def capture_environment(directory, settings):
    from librelane.common import TclUtils
    from librelane.steps.tclstep import TclStep

    values = {"DESIGN_NAME": "unit", "CLOCK_PERIOD": "10.0", "IO_DELAY_CONSTRAINT": "20.0",
              "TIME_DERATING_CONSTRAINT": "0.0", "MAX_FANOUT_CONSTRAINT": "4",
              "CLOCK_UNCERTAINTY_CONSTRAINT": "0.1", "CLOCK_TRANSITION_CONSTRAINT": "0.15",
              "OUTPUT_CAP_LOAD": "1.0", "SYNTH_DRIVING_CELL": "plain/Y", **settings}
    path = directory / "_env.tcl"
    path.write_text("\n".join(TclUtils.join(["unset", "-nocomplain", f"::env({key})"]
                    if value is None else ["set", f"::env({key})", TclStep.value_to_tcl(value)])
                    for key, value in values.items()) + "\n")
    return path


@pytest.mark.parametrize("mismatch", [None, "top", "netlist", "sdc"])
def test_core_netlist_uses_its_native_consumer_environment(tmp_path, mismatch):
    project = tmp_path / "project"
    native = project / "reports/native/core"
    synthesis, area = native / "yosys_synthesis", native / "openroad_area"
    synthesis.mkdir(parents=True)
    area.mkdir()
    netlist = synthesis / "core.nl.v"
    netlist.write_text("module core; endmodule\n")
    sdc = project / "core.sdc"
    sdc.write_text("create_clock -name core -period 10\n")
    (area / "config.json").write_text(json.dumps({
        "DESIGN_NAME": "other" if mismatch == "top" else "core",
        "FALLBACK_SDC": str(project / "other.sdc" if mismatch == "sdc" else sdc),
        "meta": {"step": "OpenROAD.Floorplan"},
    }))
    (area / "state_in.json").write_text(json.dumps({
        "nl": str(synthesis / "other.nl.v" if mismatch == "netlist" else netlist),
    }))
    environment = area / "_env.tcl"
    environment.write_text("set ::env(CLOCK_PERIOD) 10\n")

    assert flow_activity._native_environment(project, netlist, sdc, "core", "nominal") == (
        environment if mismatch is None else None)


@pytest.fixture
def activity_case(tmp_path):
    library = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic", "programs", "tests",
                           "fixtures", "m2_placed", "input", "pdk", "liberty", "neutral.lib")
    native = tmp_path / "native"
    native.mkdir()
    capture_environment(native, {})
    netlist = native / "netlist.v"
    netlist.write_text("module unit(a, y); input a; output y;\n"
                       "plain buffer0(.A(a), .Y(y)); endmodule\n")
    model = tmp_path / "cells.v"
    model.write_text("module plain(input A, output Y); assign Y=A; endmodule\n")
    sdc = tmp_path / "timing.sdc"
    sdc.write_text("create_clock -name reference -period 10\nset_load 0.1 [all_outputs]\n")
    bench = tmp_path / "workload.v"
    bench.write_text("`timescale 1ns/1ps\nmodule workload; reg a=0; wire y;\n"
        "unit dut(.a(a), .y(y)); initial begin #1 a=1; #1;\n"
        "if(y !== 1) $fatal(1, \"wrong output\"); #1 a=0; #1 $finish; end endmodule\n")
    config = {"DESIGN_NAME": "unit", "DEFAULT_CORNER": "nominal",
              "LIB": {"nominal": [str(library)]}, "CELL_VERILOG_MODELS": [str(model)],
              "SIGNOFF_SDC_FILE": str(sdc)}
    tool = {"testbenches": [str(bench)]}
    return tmp_path, {"nl": str(netlist)}, config, tool


def run_case(case):
    project, state, config, tool = case
    return flow_activity.execute(project, project / "result", tool, {}, state=state, config=config)


def native_tools():
    if any(not shutil.which(name) for name in ("iverilog", "vvp", "sta")):
        pytest.skip("Native Icarus and OpenSTA executables are required")


@pytest.fixture
def native_power_report():
    def render(total):
        groups = {group: {"internal": 0, "switching": 0, "leakage": 0, "total": 0}
                  for group in ("Sequential", "Combinational", "Clock", "Macro", "Pad", "Total")}
        for group in ("Combinational", "Total"):
            groups[group].update(internal=total, total=total)
        return (f"Annotated 1 pin activities.\n"
                f"Total     {total:.9e}  0.000000000e+00  0.000000000e+00  {total:.9e} 100.0%\n",
                json.dumps(groups))
    return render


def _design_power_output(display, payload):
    return f"{display}OPENSTA_DESIGN_POWER_JSON:\n{payload}\nOPENSTA_DESIGN_POWER_JSON_END:\n"


def _grade_workload(tmp_path, stdout, *, core_scope="", bound="< 5 mW"):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "L7_verification_plan.md").write_text(f"| total power(TT) | {bound} |\n")
    metrics, complete, conflicting = flow_activity._workload_power(stdout, core_scope=core_scope, corner="nom_tt")
    steps = [{"ran": True, "exit_code": 0, "status": "PASS"}]
    if not complete:
        steps.append({"ran": False, "exit_code": None, "status": "NOT_MEASURED"})
    steps += [{"name": "OpenSTA alternate Total", "ran": True, "exit_code": 0, "metrics": item}
              for item in conflicting]
    row = {"name": "functional_activity_and_external_loads", "title": "Functional activity", "checks": []}
    tool = {"kind": "adapter", "check_readers": ["flow_config.declared_power_checks"]}
    result = finish_step(tmp_path, row, tool, ToolResult(ran=True, exit_code=0, metrics=metrics,
                         native_steps=steps), {}, {}, elapsed=0)
    failed = [item["value"] for item in result["metrics"] if item["status"] == "FAIL"]
    return result["status"], failed[0] if failed else metrics.get("power__total__corner:nom_tt")


@pytest.mark.parametrize("total,status", [(0.001, "PASS"), (0.008, "FAIL")])
def test_opensta_design_power_grades_native_json(tmp_path, native_power_report, total, status):
    display, payload = native_power_report(total)
    assert _grade_workload(tmp_path, _design_power_output(display, payload)) == (status, total)


@pytest.mark.parametrize("total,status", [(0.001, "PASS"), (0.008, "FAIL")])
def test_opensta_design_power_allows_native_output_after_json(tmp_path, native_power_report, total, status):
    display, payload = native_power_report(total)
    stdout = _design_power_output(display, payload) + "PORT_ACTIVITY: 5.00000e+08 0.500 user\n"
    assert _grade_workload(tmp_path, stdout) == (status, total)


@pytest.mark.parametrize("prefix_total,suffix_total,status,expected", [
    (0.001, 0.008, "FAIL", 0.008),
    (0.008, 0.001, "FAIL", 0.008),
    (0.001, 0.001, "NOT_MEASURED", 0.001),
    (None, 0.001, "NOT_MEASURED", 0.001),
    (None, 0.008, "FAIL", 0.008),
])
def test_opensta_display_total_after_json_cannot_pass_or_hide_failure(
        tmp_path, native_power_report, prefix_total, suffix_total, status, expected):
    display, payload = native_power_report(prefix_total or 0.001)
    if prefix_total is None:
        display = display.splitlines(keepends=True)[0]
    suffix = native_power_report(suffix_total)[0].split("\n", 1)[1]
    assert _grade_workload(tmp_path, _design_power_output(display, payload) + suffix) == (status, expected)


@pytest.mark.parametrize("share", ["0.0%", "99.9%", "999.9%"])
@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_opensta_damaged_design_total_share_cannot_pass_or_hide_failure(
        tmp_path, native_power_report, share, total, status):
    display, payload = native_power_report(total)
    stdout = _design_power_output(display.replace("100.0%", share), payload)
    assert _grade_workload(tmp_path, stdout) == (status, total)


def test_opensta_zero_design_total_has_native_zero_share(tmp_path, native_power_report):
    display, payload = native_power_report(0.0)
    stdout = _design_power_output(display.replace("100.0%", "0.0%"), payload)
    assert _grade_workload(tmp_path, stdout) == ("PASS", 0.0)


@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_opensta_extra_group_cannot_pass_or_hide_design_total(tmp_path, native_power_report, total, status):
    display, _ = native_power_report(0.001)
    _, payload = native_power_report(total)
    design = json.loads(payload)
    design["foreign_instance"] = design["Pad"]
    assert _grade_workload(tmp_path, _design_power_output(display, json.dumps(design))) == (status, total)


@pytest.mark.parametrize("suffix", ["Total\n", "  Total"])
@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_bare_duplicate_opensta_total_cannot_pass_or_hide_failure(
        tmp_path, native_power_report, suffix, total, status):
    display, payload = native_power_report(total)
    stdout = _design_power_output(display, payload) + suffix
    assert _grade_workload(tmp_path, stdout) == (status, total)


@pytest.mark.parametrize("damage", [
    "missing", "truncated", "duplicate", "duplicated_frame", "truncated_duplicate", "missing_duplicate_colon",
])
@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_opensta_json_frame_damage_cannot_pass_or_hide_failure(tmp_path, native_power_report, damage, total, status):
    display, payload = native_power_report(total)
    stdout = _design_power_output(display, payload)
    closing = "OPENSTA_DESIGN_POWER_JSON_END:\n"
    if damage == "missing":
        stdout = stdout.removesuffix(closing)
    elif damage == "truncated":
        stdout = stdout[:-8]
    elif damage == "duplicate":
        stdout += closing
    elif damage == "truncated_duplicate":
        stdout += "  " + closing.rstrip()
    elif damage == "missing_duplicate_colon":
        stdout += closing.rstrip(":\n")
    else:
        stdout += _design_power_output("", native_power_report(0.001)[1])
    assert _grade_workload(tmp_path, stdout) == (status, total)


def test_opensta_explicit_zero_annotation_does_not_publish_vectorless_power(tmp_path, native_power_report):
    display, payload = native_power_report(0.008)
    display = display.replace("Annotated 1 pin activities.", "Annotated 0 pin activities.")
    assert _grade_workload(tmp_path, _design_power_output(display, payload)) == ("NOT_MEASURED", None)


@pytest.mark.parametrize("damage", [
    "missing", "empty", "nan", "infinity", "negative", "boolean", "truncated",
    "missing_group", "short_group", "duplicate_total_first", "duplicate_total_last",
    "duplicate_total_field", "foreign_instance", "foreign_extra_document", "duplicate_marker",
    "missing_activity",
])
@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_opensta_incomplete_power_keeps_failure_and_cannot_pass(
        tmp_path, native_power_report, damage, total, status):
    display, payload = native_power_report(total)
    marker = "OPENSTA_DESIGN_POWER_JSON:\n"
    design = json.loads(payload)
    if damage == "missing":
        marker, payload = "", ""
    elif damage == "empty":
        payload = ""
    elif damage == "truncated":
        payload = payload[:-1]
    elif damage == "missing_group":
        del design["Pad"]
        payload = json.dumps(design)
    elif damage == "short_group":
        del design["Total"]["leakage"]
        payload = json.dumps(design)
    elif damage in {"nan", "infinity", "negative", "boolean"}:
        design["Total"]["total"] = {"nan": float("nan"), "infinity": float("inf"),
                                     "negative": -1, "boolean": False}[damage]
        payload = json.dumps(design)
    elif damage.startswith("duplicate_total_"):
        low = '"Total": {"internal": 0, "switching": 0, "leakage": 0, "total": 0}'
        if damage == "duplicate_total_first":
            payload = "{" + low + ", " + payload[1:]
        elif damage == "duplicate_total_last":
            payload = payload[:-1] + ", " + low + "}"
        else:
            payload = payload[:-2] + ', "total": 0}}'
    elif damage == "foreign_instance":
        payload = json.dumps([{"name": "other/pad", **design["Total"]}])
    elif damage == "foreign_extra_document":
        payload += "\n" + native_power_report(0.001)[1]
    elif damage == "duplicate_marker":
        payload += "\n" + marker + native_power_report(0.001)[1]
    elif damage == "missing_activity":
        display = display.split("\n", 1)[1]
    stdout = _design_power_output(display, payload) if marker else display
    assert _grade_workload(tmp_path, stdout) == (status, total)


@pytest.mark.parametrize("damage", ["split_leakage", "bare_share", "duplicate_total"])
def test_opensta_design_json_preserves_failure_with_damaged_display(tmp_path, native_power_report, damage):
    display, payload = native_power_report(0.008)
    if damage == "split_leakage":
        display = display.replace("0.000000000e+00  8.", "0.0000 0000e+00  8.")
    elif damage == "bare_share":
        display = display.replace("0.000000000e+00  8.", "                 8.").replace("100.0%", "0")
    else:
        display = native_power_report(0.001)[0].split("\n", 1)[1] + display
    assert _grade_workload(tmp_path, _design_power_output(display, payload)) == ("FAIL", 0.008)


@pytest.mark.parametrize("damage", ["blank", "nan", "split"])
@pytest.mark.parametrize("suffix", ["missing", "disagreeing"])
@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_damaged_opensta_columns_keep_aligned_total(
        tmp_path, native_power_report, damage, suffix, total, status):
    leakage = {"blank": "               ", "nan": "            NaN", "split": "7.5124 3626e-07"}[damage]
    display = (
        "Annotated 1 pin activities.\n"
        "Group                       Internal       Switching         Leakage           Total\n"
        "                               Power           Power           Power           Power (Watts)\n"
        f"Total                5.923760124e-03 2.136650961e-03 {leakage} {total:.9e} 100.0%\n"
    )
    if suffix == "disagreeing":
        display = _design_power_output(display, native_power_report(0.001)[1])
    assert _grade_workload(tmp_path, display) == (status, total)


@pytest.mark.parametrize("display_total,json_total,bound,verdict", [
    (0.008, 0.001, "< 5 mW", ("FAIL", 0.008)),
    (0.001, 0.008, "< 5 mW", ("FAIL", 0.008)),
    (0.001, 0.008, "> 5 mW", ("FAIL", 0.001)),
    (0.001, 0.002, "< 5 mW", ("NOT_MEASURED", 0.002)),
])
def test_conflicting_opensta_totals_keep_each_original_bound(
        tmp_path, native_power_report, display_total, json_total, bound, verdict):
    display, _ = native_power_report(display_total)
    _, payload = native_power_report(json_total)
    assert _grade_workload(tmp_path, _design_power_output(display, payload), bound=bound) == verdict


@pytest.mark.parametrize("report", [
    "Annotated 1 pin activities.\n  Annotated NaN pin activities.\n",
    "  Annotated 2 pin activit\nAnnotated 1 pin activities.\n",
    "Annotated 1 pin activities.\n  Annotated   pin activities.\n",
])
@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_noncore_annotation_duplicate_cannot_pass_or_hide_failure(
        tmp_path, native_power_report, report, total, status):
    display, payload = native_power_report(total)
    display = report + display.split("\n", 1)[1]
    assert _grade_workload(tmp_path, _design_power_output(display, payload)) == (status, total)


@pytest.mark.parametrize("group", ["Pad", "Total"])
def test_opensta_json_keeps_readable_total_when_other_fields_are_missing(tmp_path, native_power_report, group):
    display, _ = native_power_report(0.001)
    _, payload = native_power_report(0.008)
    design = json.loads(payload)
    del design[group]["leakage"]
    assert _grade_workload(tmp_path, _design_power_output(display, json.dumps(design))) == ("FAIL", 0.008)


@pytest.mark.parametrize("failure_first", [True, False])
@pytest.mark.parametrize("damage", ["frame", "unframed_document", "trailing_document", "group", "field"])
@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_duplicate_native_power_preserves_both_totals(
        tmp_path, native_power_report, failure_first, damage, total, status):
    display, low = native_power_report(0.001)
    _, high = native_power_report(total)
    if damage == "frame":
        first, second = (high, low) if failure_first else (low, high)
        stdout = _design_power_output(display, first) + _design_power_output("", second)
    elif damage == "unframed_document":
        first, second = (high, low) if failure_first else (low, high)
        stdout = _design_power_output(display, first + "\n" + second)
    elif damage == "trailing_document":
        first, second = (high, low) if failure_first else (low, high)
        stdout = _design_power_output(display, first) + second + "\n"
    else:
        low_design, high_design = json.loads(low), json.loads(high)
        first, second = (high_design, low_design) if failure_first else (low_design, high_design)
        if damage == "group":
            payload = json.dumps(first)[:-1] + ', "Total": ' + json.dumps(second["Total"]) + "}"
        else:
            payload = json.dumps(first)[:-2] + f', "total": {second["Total"]["total"]}' + "}}"
        stdout = _design_power_output(display, payload)
    verdict, value = _grade_workload(tmp_path, stdout)
    assert verdict == status
    if status == "FAIL":
        assert value == total


@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_opensta_duplicate_non_total_group_cannot_hide_failure(tmp_path, native_power_report, total, status):
    display, _ = native_power_report(0.001)
    _, high = native_power_report(total)
    stdout = _design_power_output(display, high[:-1] + ', "Pad": {}}')
    assert _grade_workload(tmp_path, stdout) == (status, total)


@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_truncated_opensta_terminator_preserves_readable_total(tmp_path, native_power_report, total, status):
    display, _ = native_power_report(0.001)
    _, payload = native_power_report(total)
    assert _grade_workload(tmp_path, _design_power_output(display, payload)[:-8]) == (status, total)


@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_clipped_opensta_outer_brace_preserves_complete_total(tmp_path, native_power_report, total, status):
    display, _ = native_power_report(0.001)
    _, payload = native_power_report(total)
    assert _grade_workload(tmp_path, _design_power_output(display, payload[:-1])) == (status, total)


@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_damaged_opensta_json_suffix_preserves_readable_total(tmp_path, native_power_report, total, status):
    display, _ = native_power_report(0.001)
    _, payload = native_power_report(total)
    stdout = _design_power_output(display, payload + '\n{"Total":')
    assert _grade_workload(tmp_path, stdout) == (status, total)


@pytest.mark.parametrize("report", [
    "", "CORE_WORKLOAD_ANNOTATIONS: \n", "CORE_WORKLOAD_ANNOTATIONS: NaN\n",
    "CORE_WORKLOAD_ANNOTATIONS: 1.\n", "CORE_WORKLOAD_ANNOTATIONS: 1\n" * 2,
    "CORE_WORKLOAD_ANNOTATIONS: 1\n  CORE_WORKLOAD_ANNOTATIONS:\n",
    "CORE_WORKLOAD_ANNOTATIONS: 1\n  CORE_WORKLOAD_ANNOTATIONS\n",
    "input   1\n user other_instance/a\n", "input   1\n user stale_project/a\n",
])
@pytest.mark.parametrize("total,status", [(0.001, "NOT_MEASURED"), (0.008, "FAIL")])
def test_core_annotation_damage_cannot_pass_or_hide_failure(tmp_path, native_power_report, report, total, status):
    display, payload = native_power_report(total)
    display = report + display.split("\n", 1)[1]
    assert _grade_workload(tmp_path, _design_power_output(display, payload),
                           core_scope="core") == (status, total)


@pytest.mark.parametrize("count,expected", [("0", ("NOT_MEASURED", 0.001)), ("1", ("PASS", 0.001))])
def test_core_annotation_uses_this_invocations_native_destinations(tmp_path, native_power_report, count, expected):
    display, payload = native_power_report(0.001)
    display = (f"Annotated 8 pin activities.\nCORE_WORKLOAD_ANNOTATIONS: {count}\n"
               "input   1\n user other_instance/a\n" + display.split("\n", 1)[1])
    assert _grade_workload(tmp_path, _design_power_output(display, payload), core_scope="core") == expected


def test_core_zero_count_cannot_erase_failure_with_native_user_listing(tmp_path, native_power_report):
    display, payload = native_power_report(0.008)
    display = ("CORE_WORKLOAD_ANNOTATIONS: 0\ninput   1\n user core/a\n"
               + display.split("\n", 1)[1])
    assert _grade_workload(tmp_path, _design_power_output(display, payload),
                           core_scope="core") == ("FAIL", 0.008)


@pytest.mark.parametrize("binding", [".MODE(0)", "0"])
def test_native_activity_replays_realized_parameterized_case(activity_case, binding):
    native_tools()
    if not shutil.which("yosys"):
        pytest.skip("Native RTL elaboration is required")
    project, _, config, tool = activity_case
    rtl = project / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit #(parameter MODE=0)(input a,output y);\n"
                   "assign y=MODE ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=0"])
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text().replace("unit dut", f"unit #({binding}) dut"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result
    assert result["metrics"]["activity__annotated_pin_count"] > 0
    assert result["metrics"]["power__total__corner:nominal"] >= 0


def test_native_activity_different_same_width_parameter_is_unmeasured(activity_case):
    native_tools()
    if not shutil.which("yosys"):
        pytest.skip("Native RTL elaboration is required")
    project, _, config, tool = activity_case
    rtl = project / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit #(parameter MODE=0)(input a,output y);\n"
                   "assign y=MODE ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=0"])
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text().replace("unit dut", "unit #(.MODE(1)) dut"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    assert result["metrics"] == {}
    assert not (project / "result/power.tcl").exists()


def test_native_activity_parameterized_bench_keeps_local_include(activity_case):
    native_tools()
    if not shutil.which("yosys"):
        pytest.skip("Native RTL elaboration is required")
    project, state, config, tool = activity_case
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("module unit(a, y);",
                                                  "module unit(a, y); parameter MODE=0;"))
    rtl = project / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit #(parameter MODE=0)(input a,output y);\n"
                   "assign y=MODE ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=0"])
    directory = project / "phase2/stage1/sim"
    directory.mkdir()
    (directory / "values.vh").write_text("`define EXPECTED_OUTPUT 1\n")
    bench = directory / "workload.v"
    original = Path(tool["testbenches"][0]).read_text()
    bench.write_text('`include "values.vh"\n' + original.replace("unit dut", "unit #(.MODE(0)) dut")
                     .replace("if(y !== 1)", "if(y !== `EXPECTED_OUTPUT)"))
    tool["testbenches"] = [str(bench)]
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result["detail"]
    assert result["metrics"]["activity__annotated_pin_count"] > 0


def test_native_activity_dump_and_vector_power_read_the_state_netlist(activity_case):
    native_tools()
    project = activity_case[0]
    report = project / "result/power.rpt"
    report.parent.mkdir()
    report.write_text("OPENSTA_DESIGN_POWER_JSON:\n" + json.dumps({"old_project": True}))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result
    assert result["metrics"]["activity__annotated_pin_count"] > 0
    assert result["metrics"]["power__total__corner:nominal"] >= 0
    assert "old_project" not in report.read_text()
    assert "\nOPENSTA_DESIGN_POWER_JSON:\n" in report.read_text()
    assert str(activity_case[1]["nl"]) in (project / "result/power.tcl").read_text()
    manifest = json.loads((project / "result/activity/activity.json").read_text())
    assert manifest["scope"] == "workload/dut"
    assert manifest["scope_verified"] is True
    assert "report_power" in (project / "result/power.tcl").read_text()


@pytest.mark.parametrize("wrong_output", [False, True])
def test_native_activity_keeps_authored_package_and_helper_checks(activity_case, wrong_output):
    native_tools()
    assert shutil.which("sv2v"), "Native sv2v is required"
    project, state, config, tool = activity_case
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "traffic_pkg.sv").write_text(
        "package traffic_pkg; typedef struct packed {logic payload;} message_t; endpackage\n")
    (rtl / "traffic_gen.sv").write_text(
        "module traffic_gen(input traffic_pkg::message_t request, "
        "output traffic_pkg::message_t response); assign response=request; endmodule\n")
    (rtl / "unit.sv").write_text(
        "module unit(input a, output y); assign y=~a; endmodule\n")
    bench = Path(tool["testbenches"][0])
    bench.write_text(
        "`timescale 1ns/1ps\nmodule workload;\n"
        "traffic_pkg::message_t request, response; wire y;\n"
        "traffic_gen support(.request(request), .response(response));\n"
        "unit dut(.a(response.payload), .y(y));\n"
        "initial begin request=traffic_pkg::message_t'(1'b0); #1;\n"
        "request=traffic_pkg::message_t'(1'b1); #1;\n"
        f"if(y !== 1'b{0 if wrong_output else 1}) $fatal(1, \"wrong output\");\n"
        "#1 request=traffic_pkg::message_t'(1'b0); #1 $finish; end endmodule\n")
    original = bench.read_bytes(), Path(state["nl"]).read_bytes()

    result = run_case(activity_case)

    assert evaluate(ToolResult(**result), []) == ("FAIL" if wrong_output else "PASS"), result
    assert any(row["name"] == "iverilog" and row["exit_code"] == 0
               for row in result["native_steps"]), result
    assert any(row["name"] == "vvp" and row["exit_code"] == (1 if wrong_output else 0)
               for row in result["native_steps"]), result
    assert (bench.read_bytes(), Path(state["nl"]).read_bytes()) == original
    if wrong_output:
        assert any("FATAL:" in path.read_text() and "wrong output" in path.read_text()
                   for path in map(Path, result["reports"]) if path.suffix == ".log")
    else:
        assert result["metrics"]["activity__annotated_pin_count"] > 0
        manifest = json.loads((project / "result/activity/activity.json").read_text())
        assert manifest["scope"] == "workload/dut"


@pytest.mark.parametrize("ports", ["empty", "input", "output", "inout", "model_empty",
                                   "model_output", "model_inout", "library_error",
                                   "model_conditional_input", "model_conditional_output"])
def test_native_outputless_blackboxes_preserve_functional_activity(activity_case, ports):
    native_tools()
    assert shutil.which("yosys"), "Native Yosys is required"
    project, state, config, tool = activity_case
    direction = "input" if ports == "library_error" else ports.removeprefix("model_").removeprefix("conditional_")
    declaration = "" if direction == "empty" else f"{direction} P"
    model = Path(config["CELL_VERILOG_MODELS"][0])
    body = f"module ballast({declaration}); endmodule\n"
    if ports.startswith("model_conditional_"):
        other = "output" if direction == "input" else "input"
        body = f"`ifdef SYNTHESIS\nmodule ballast({other} P); endmodule\n`else\n{body}`endif\n"
    model.write_text(model.read_text() + body)
    connections = "" if direction == "empty" else ".P(a)" if direction == "input" else ".P(passive_signal)"
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule",
        f"\nwire passive_signal;\nballast passive({connections});\nendmodule"))
    library = project / "cells.lib"
    text = Path(config["LIB"]["nominal"][0]).read_text()
    pin = "" if direction == "empty" else f"pin(P) {{ direction: {direction}; }}"
    extra = "" if ports.startswith("model_") else f"cell(ballast) {{ {pin} }}"
    library.write_text(text.rsplit("}", 1)[0] + extra + "}\n")
    if ports == "library_error":
        library.write_text("library(neutral) { malformed library\n")
    config["LIB"] = {"nominal": [str(library)]}
    before = netlist.read_bytes()
    result = run_case(activity_case)
    expected = ("FAIL" if ports == "library_error" else "PASS"
                if ports in {"empty", "input", "model_empty", "model_conditional_input"} else "NOT_MEASURED")
    assert evaluate(ToolResult(**result), []) == expected, result
    assert netlist.read_bytes() == before
    if expected == "PASS":
        assert result["metrics"]["activity__annotated_pin_count"] > 0
    else:
        assert result["metrics"] == {}


@pytest.mark.parametrize("backend", ["icarus", "verilator"])
@pytest.mark.parametrize("scenario", ["pass", "failure", "assertion", "skipped", "no_trace"])
def test_native_cocotb_activity_runs_hdl_and_reads_only_its_dump(activity_case, monkeypatch, backend, scenario):
    native_tools()
    if not shutil.which("cocotb-config") or not shutil.which("verilator"):
        pytest.skip("Native cocotb and Verilator are required")
    import flow_native_adapters
    from sim_activity_dump import vcd_scopes

    project,state,config,tool=activity_case
    bench=project/"tb_activity.py"
    bench.write_text("import json, os\nfrom pathlib import Path\nimport cocotb\nfrom cocotb.triggers import Timer\n"
        f"@cocotb.test(skip={scenario=='skipped'})\nasync def workload(dut):\n"
        "    checks = 0\n    for value in (0,1,0,1):\n        dut.a.value=value\n"
        "        await Timer(1,unit='ns')\n        assert int(dut.y.value)==value\n        checks += 1\n"
        "    path = os.environ.get('VIBEIC_COCOTB_COMPARISON_REPORT')\n"
        "    if path:\n"
        "        Path(path).write_text(json.dumps({'completed_checks': checks}))\n"
        + ("    assert False, 'native scenario failure'\n" if scenario=="failure" else ""))
    tool["testbenches"]=[str(bench)]
    if backend=="verilator":
        available=shutil.which
        monkeypatch.setattr(shutil,"which",lambda name: None if name in {"iverilog","vvp"} else available(name))
    if scenario=="assertion":
        Path(config["CELL_VERILOG_MODELS"][0]).write_text(
            "module plain(input A,output Y); assign Y=A;\n"
            "always @* if(A===1'b1) assert(A==0) else $fatal(1,\"native design assertion\"); endmodule\n")
    if scenario=="no_trace":
        run=flow_native_adapters.cocotb_run
        def without_trace(*args,**kwargs):
            kwargs["waves"]=False
            return run(*args,**kwargs)
        monkeypatch.setattr(flow_native_adapters,"cocotb_run",without_trace)
    original=bench.read_bytes()
    result=run_case(activity_case)
    expected="PASS" if scenario=="pass" else "FAIL" if scenario in {"failure","assertion"} else "NOT_MEASURED"
    if backend == "verilator" and scenario == "pass":
        import xml.etree.ElementTree as ET

        activity = project / "result/activity"
        manifest = json.loads((activity / "activity.json").read_text())
        trace = Path(manifest["vcd"]).read_text().splitlines()
        assert "$timescale 1ps $end" in trace
        assert max(int(line[1:]) for line in trace if line.startswith("#")) == 3000
        junit = ET.parse(activity / "verilator/results.xml")
        properties = {p.get("name"): p.get("value") for p in junit.iter("property")}
        assert properties["sim_time_unit"] == "ns"
        assert float(properties["sim_time_stop"]) == 4.0
        assert junit.find(".//testcase/failure") is None
        assert junit.find(".//testcase/error") is None
        expected = "NOT_MEASURED"
        assert "VCD ends before the measured simulation window ends" in result["detail"]
        assert not (project / "result/power.tcl").exists()
    assert evaluate(ToolResult(**result),[])==expected,result
    assert any(r["name"]=="make" for r in result["native_steps"]),result
    assert bench.read_bytes()==original
    if expected=="PASS":
        assert result["metrics"]["activity__annotated_pin_count"]>0,result
        manifest=json.loads((project/"result/activity/activity.json").read_text())
        trace=Path(manifest["vcd"])
        assert trace.is_file() and trace.stat().st_size>0
        assert manifest["scope"] in vcd_scopes(trace)
        assert str(trace) in (project/"result/power.tcl").read_text()
    else:
        assert "activity__annotated_pin_count" not in result["metrics"],result


@pytest.mark.parametrize("scoped_sdc", [False, True])
@pytest.mark.parametrize("core_sdc_source", ["state", "config", "missing"])
def test_native_cocotb_core_scenario_annotates_the_wrapper(activity_case, scoped_sdc, core_sdc_source):
    native_tools()
    if not shutil.which("cocotb-config"):
        pytest.skip("Native cocotb is required")
    project,state,config,tool=activity_case
    core_netlist=Path(state["nl"])
    chip=project/"work/flow/chip"
    chip.mkdir(parents=True)
    core_sdc = chip/"core.sdc"
    core_sdc.write_text("current_design unit\n" + Path(config["SIGNOFF_SDC_FILE"]).read_text())
    core_state = {"nl":str(core_netlist)}
    if core_sdc_source == "state":
        core_state["sdc"] = str(core_sdc)
    elif core_sdc_source == "config":
        (chip/"config.json").write_text(json.dumps({"SIGNOFF_SDC_FILE":str(core_sdc)}))
    (chip/"core_state.json").write_text(json.dumps(core_state))
    (chip/"sizing.json").write_text(json.dumps({"top":"unit","state_out":str(chip/"core_state.json")}))
    wrapper="module package_unit(input pad_a,output pad_y); unit compute_stage(.a(pad_a),.y(pad_y)); endmodule\n"
    (chip/"wrapper.v").write_text(wrapper)
    mapped=project/"chip.v"
    mapped.write_text(core_netlist.read_text()+wrapper)
    state["nl"],config["DESIGN_NAME"]=str(mapped),"package_unit"
    capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit"})
    if scoped_sdc:
        Path(config["SIGNOFF_SDC_FILE"]).write_text(
            'current_design package_unit\ncreate_clock -name reference -period 10\n'
            'set_load 0.1 [get_ports pad_y]\nputs "SCOPED_SDC_READ"\n')
    bench=project/"tb_activity.py"
    bench.write_text("import json, os\nfrom pathlib import Path\nimport cocotb\nfrom cocotb.triggers import Timer\n"
        "@cocotb.test()\nasync def workload(dut):\n"
        "    checks = 0\n    for value in (0,1,0,1):\n        dut.a.value=value\n"
        "        await Timer(1,unit='ns')\n        assert int(dut.y.value)==value\n        checks += 1\n"
        "    path = os.environ.get('VIBEIC_COCOTB_COMPARISON_REPORT')\n"
        "    if path:\n"
        "        Path(path).write_text(json.dumps({'completed_checks': checks}))\n")
    tool["testbenches"]=[str(bench)]
    result=run_case(activity_case)
    if core_sdc_source == "missing":
        assert evaluate(ToolResult(**result),[]) == "NOT_MEASURED", result
        assert result["metrics"] == {}
        assert "native core SDC" in result["detail"]
        return
    assert evaluate(ToolResult(**result),[])=="PASS",result
    assert result["metrics"]["activity__annotated_pin_count"]>0,result
    manifest=json.loads((project/"result/activity/activity.json").read_text())
    assert manifest["dut_module"]=="unit"
    assert "compute_stage" in (project/"result/power.tcl").read_text()
    if scoped_sdc:
        native = (project/"result/power.rpt").read_text()
        assert "current_design for other than top cell" not in native
        assert native.count("SCOPED_SDC_READ") == 1


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("complete", [False, True])
def test_native_base_sdc_uses_each_linked_designs_captured_environment(activity_case, wrapped, complete):
    native_tools()
    from librelane.common import get_script_dir

    project, state, config, tool = activity_case
    bench = Path(tool["testbenches"][0])
    bench.write_text("`timescale 1ns/1ps\nmodule workload; reg a=0; wire y;\n"
        "unit dut(.a(a), .y(y)); always #12 a=~a;\n"
        "initial begin repeat(4) @(posedge a); #1; if(y !== a) $fatal(1); $finish; end endmodule\n")
    base = str(Path(get_script_dir()) / "base.sdc")
    settings = {"DESIGN_NAME": "unit", "FALLBACK_SDC": base, "CLOCK_PORT": ["a"],
        "IO_DELAY_CONSTRAINT": 20, "MAX_FANOUT_CONSTRAINT": 4,
        "CLOCK_UNCERTAINTY_CONSTRAINT": 0.1, "CLOCK_TRANSITION_CONSTRAINT": 0.1,
        "OUTPUT_CAP_LOAD": 1, "SYNTH_DRIVING_CELL": "plain/Y", "TIME_DERATING_CONSTRAINT": 0}
    if complete:
        settings["CLOCK_PERIOD"] = 24
    capture_environment(Path(state["nl"]).parent, {**settings, "CLOCK_PERIOD": "24.0" if complete else None,
        "IO_DELAY_CONSTRAINT": "20.0", "ONLY_CORE_CAPTURE": "1"})
    if wrapped:
        chip = project / "work/flow/chip"
        chip.mkdir(parents=True)
        (chip / "core_state.json").write_text(json.dumps(state))
        (chip / "config.json").write_text(json.dumps(settings))
        (chip / "sizing.json").write_text(json.dumps(
            {"top": "unit", "state_out": str(chip / "core_state.json")}))
        wrapper = "module package_unit(input pad_a,output pad_y); unit compute_stage(.a(pad_a),.y(pad_y)); endmodule\n"
        (chip / "wrapper.v").write_text(wrapper)
        mapped = project / "chip.v"
        mapped.write_text(Path(state["nl"]).read_text() + wrapper)
        state["nl"], config["DESIGN_NAME"], config["CLOCK_PERIOD"] = str(mapped), "package_unit", 30
        capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit", "CLOCK_PERIOD": "30.0"})
        Path(config["SIGNOFF_SDC_FILE"]).write_text(
            'current_design package_unit\n'
            'if {$::env(DESIGN_NAME) ne "package_unit" || $::env(CLOCK_PERIOD) != 30} {error "wrong chip configuration"}\n'
            'if {[info exists ::env(ONLY_CORE_CAPTURE)]} {error "core environment leaked"}\n'
            'create_clock -name reference -period $::env(CLOCK_PERIOD)\n')
    else:
        config.pop("SIGNOFF_SDC_FILE")
        config.update(settings)
        config["CLOCK_PERIOD"] = 99
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == ("PASS" if complete else "FAIL"), result
    if complete:
        assert result["metrics"]["activity__annotated_pin_count"] > 0
        native = (project / "result/power.rpt").read_text()
        assert "[INFO] Using clock a" in native
        assert "[INFO] Setting input delay to: 4.8" in native
        assert "[INFO] Setting clock transition to: 0.1\n" in native
    else:
        assert result["metrics"] == {}
        assert 'can\'t read "::env(CLOCK_PERIOD)"' in "\n".join(
            path.read_text() for path in (project / "result").glob("command_*.log"))


@pytest.mark.parametrize("capture", ["producer", "sta", "stale_sta"])
def test_native_captured_environment_uses_the_native_deprecated_sdc_reader(activity_case, capture):
    native_tools()
    project, state, config, tool = activity_case
    environment = Path(state["nl"]).with_name("_env.tcl")
    if capture != "producer":
        step = project / "steps/timing/openroad_staprepnr"
        (step / "nominal").mkdir(parents=True)
        (step / "config.json").write_text(json.dumps({"DESIGN_NAME": "unit",
            "PNR_SDC_FILE": config["SIGNOFF_SDC_FILE"],
            "meta": {"step": "OpenROAD.STAPrePNR"}}))
        (step / "state_in.json").write_text(json.dumps(state))
        sta_environment = capture_environment(step / "nominal",
            {"SYNTH_DRIVING_CELL": "absent/Z"} if capture == "stale_sta" else {})
        if capture == "sta":
            environment.unlink()
            environment = sta_environment
    # This derived pin does not exist in config.json or the captured environment.
    config["SYNTH_DRIVING_CELL"] = "absent/Z"
    Path(config["SIGNOFF_SDC_FILE"]).write_text(
        'puts "NATIVE_DRIVING_PIN $::env(SYNTH_DRIVING_CELL_PIN)"\n'
        'set_driving_cell -lib_cell $::env(SYNTH_DRIVING_CELL) '
        '-pin $::env(SYNTH_DRIVING_CELL_PIN) [all_inputs]\n'
        'create_clock -name reference -period $::env(CLOCK_PERIOD) [get_ports a]\n'
        'set_load 0.1 [all_outputs]\n')
    bench = Path(tool["testbenches"][0])
    bench.write_text("`timescale 1ns/1ps\nmodule workload; reg a=0; wire y;\n"
        "unit dut(.a(a),.y(y)); always #5 a=~a;\n"
        "initial begin repeat(4) @(posedge a); #1; if(y !== a) $fatal(1); $finish; end endmodule\n")
    original = environment.read_bytes()
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result
    assert "NATIVE_DRIVING_PIN Y" in (project / "result/power.rpt").read_text()
    assert str(environment) in (project / "result/power.tcl").read_text()
    assert environment.read_bytes() == original
    assert result["metrics"]["activity__annotated_pin_count"] > 0


@pytest.mark.parametrize("instance", ["compute_stage", "signal_core"])
@pytest.mark.parametrize("flattened", [False, True, "yosys", "renamed"])
def test_native_core_scenario_annotates_the_wrapper_core(activity_case, monkeypatch, instance, flattened):
    native_tools()
    from flow_native_adapters import Commands
    import re

    project, state, config, tool = activity_case
    core_netlist = Path(state["nl"])
    core_netlist.write_text("module unit(input [1:0] a, output [1:0] y);\n"
        "plain buffer0(.A(a[0]), .Y(y[0])); plain buffer1(.A(a[1]), .Y(y[1])); endmodule\n")
    bench = Path(tool["testbenches"][0])
    bench.write_text(bench.read_text().replace("reg a=0", "reg [1:0] a=0").replace("wire y;", "wire [1:0] y;"))
    chip = project / "work/flow/chip"
    chip.mkdir(parents=True)
    core_state = chip / "core_state.json"
    core_sdc = chip / "core.sdc"
    core_sdc.write_text("current_design unit\n" + Path(config["SIGNOFF_SDC_FILE"]).read_text())
    core_state.write_text(json.dumps({"nl": str(core_netlist), "sdc": str(core_sdc)}))
    (chip / "sizing.json").write_text(json.dumps({"top": "unit", "state_out": str(core_state)}))
    wrapper = f"module package_unit(input [1:0] pad_a, output [1:0] pad_y); unit {instance}(.a(pad_a), .y(pad_y)); endmodule\n"
    (chip / "wrapper.v").write_text(wrapper)
    mapped = project / "chip.v"
    if flattened in ("yosys", "renamed"):
        import subprocess
        if not shutil.which("yosys"):
            pytest.skip("Native Yosys is required for flattened naming")
        library = config["LIB"]["nominal"][0]
        rename = (f"select -module package_unit; rename {instance}.buffer0 rewritten_0; "
                  f"rename {instance}.buffer1 rewritten_1; ") if flattened == "renamed" else ""
        subprocess.run(["yosys", "-Q", "-T", "-p", f"read_liberty -lib {library}; "
            f"read_verilog {core_netlist} {chip / 'wrapper.v'}; hierarchy -top package_unit; "
            f"flatten; {rename}write_verilog {mapped}"], cwd=project, check=True, capture_output=True, text=True)
        if flattened == "renamed":
            assert "plain rewritten_0" in mapped.read_text()
            assert f"wire [1:0] \\{instance}.y " in mapped.read_text()
    else:
        mapped.write_text((f"module package_unit(input [1:0] pad_a, output [1:0] pad_y);\n"
            f"wire [1:0] \\{instance}/a ; wire [1:0] \\{instance}/y ;\n"
            f"assign \\{instance}/a = pad_a; assign pad_y = \\{instance}/y ;\n"
            f"plain \\{instance}/buffer0 (.A(\\{instance}/a [0]), .Y(\\{instance}/y [0]));\n"
            f"plain \\{instance}/buffer1 (.A(\\{instance}/a [1]), .Y(\\{instance}/y [1])); endmodule\n")
            if flattened else core_netlist.read_text() + wrapper)
    state["nl"], config["DESIGN_NAME"] = str(mapped), "package_unit"
    capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit"})
    original = bench.read_bytes()
    run = Commands.run
    def probe(self, argv, cwd=None):
        if argv[0] == "sta" and Path(argv[-1]).name == "power.tcl":
            script = Path(argv[-1])
            script.write_text(script.read_text() + '\nputs "CORE_ACTIVITY: [get_property [get_pins {'
                + ('rewritten_0/Y' if flattened == "renamed" else instance
                   + ("." if flattened == "yosys" else "/") + 'buffer0/Y') + '}] activity]"\n')
        return run(self, argv, cwd=cwd)
    monkeypatch.setattr(Commands, "run", probe)

    result = run_case(activity_case)

    assert evaluate(ToolResult(**result), []) == "PASS", result
    assert result["metrics"]["activity__annotated_pin_count"] > 0
    measured = re.search(r"CORE_ACTIVITY:\s+(\S+)\s+(\S+)\s+user", (project / "result/power.rpt").read_text())
    assert measured and float(measured[1]) > 0
    assert bench.read_bytes() == original
    assert json.loads((project / "result/activity/activity.json").read_text())["dut_module"] == "unit"
    (chip / "wrapper.v").write_text(wrapper.replace(instance, "absent_core"))
    missing = flow_activity.execute(project, project / "missing_result", tool, {}, state=state, config=config)
    assert evaluate(ToolResult(**missing), []) == "NOT_MEASURED", missing
    assert missing["metrics"] == {}


@pytest.mark.parametrize("missing", ["netlist", "library", "scenario", "models", "sdc", "environment"])
def test_missing_activity_inputs_are_not_measured(activity_case, missing):
    project, state, config, tool = activity_case
    if missing == "netlist":
        state.clear()
    elif missing == "library":
        config["LIB"] = {}
    elif missing == "scenario":
        tool["testbenches"] = []
    elif missing == "models":
        config["CELL_VERILOG_MODELS"] = [str(project / "absent.v")]
    elif missing == "sdc":
        config["SIGNOFF_SDC_FILE"] = str(project / "absent.sdc")
    else:
        Path(state["nl"]).with_name("_env.tcl").unlink()
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    assert result["metrics"] == {}
    assert result["ran"] is False


def test_native_simulation_failure_remains_fail(activity_case):
    native_tools()
    project = activity_case[0]
    bench = Path(activity_case[3]["testbenches"][0])
    bench.write_text(bench.read_text().replace("if(y !== 1)", "if(y === 1)"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "FAIL", result
    assert result["metrics"] == {}
    assert not (project / "result/power.tcl").exists()


def test_native_opensta_failure_remains_fail(activity_case):
    native_tools()
    Path(activity_case[2]["SIGNOFF_SDC_FILE"]).write_text("unknown_native_command\n")
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "FAIL", result
    assert result["metrics"] == {}


def test_zero_annotation_is_not_vector_power(activity_case, monkeypatch):
    native_tools()
    from flow_native_adapters import Commands

    original = Commands.run
    def wrong_scope(self, argv, cwd=None):
        if argv[0] == "sta":
            path = Path(argv[-1])
            path.write_text(path.read_text().replace("workload/dut", "workload/absent"))
        return original(self, argv, cwd=cwd)
    monkeypatch.setattr(Commands, "run", wrong_scope)
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    assert result["metrics"] == {}


def test_instance_port_nets_reads_the_core_instance_connections():
    wrapper = ("module chip(inout pa, output py); wire c_a; wire c_y;\n"
               "iopad p0 (.PAD(pa), .IN(c_a)); // unit decoy(.a(x));\n"
               "unit #(.W(2)) u_core (.a(c_a), .y(c_y), .k({c_a, c_y})); endmodule\n")
    assert flow_activity._instance_port_nets(wrapper, "unit", "u_core") == {"a": "c_a", "y": "c_y"}
    assert flow_activity._instance_port_nets(wrapper, "unit", "absent") == {}


@pytest.mark.parametrize("pad", [True, False])
def test_native_chip_input_port_takes_the_scenario_activity_through_its_pad(activity_case, monkeypatch, pad):
    """The workload drives the core input; the pad feeding it from a chip port gets the same
    activity instead of OpenSTA's default input activity. Without a pad between them the
    port's load keeps the default."""
    native_tools()
    from flow_native_adapters import Commands
    import re

    project, state, config, tool = activity_case
    padlib = project / "pad.lib"
    padlib.write_text("library(padlib) {\n  cell(iopad) {\n    area : 1;\n"
                      "    pin(PAD) { direction : inout; }\n"
                      "    pin(IN) { direction : output; function : \"PAD\"; }\n  }\n}\n")
    config["LIB"]["nominal"].append(str(padlib))
    models = Path(config["CELL_VERILOG_MODELS"][0])
    models.write_text(models.read_text() + "module iopad(inout PAD, output IN); assign IN=PAD; endmodule\n")
    core_netlist = Path(state["nl"])
    chip = project / "work/flow/chip"
    chip.mkdir(parents=True)
    core_state = chip / "core_state.json"
    core_sdc = chip / "core.sdc"
    core_sdc.write_text("current_design unit\n" + Path(config["SIGNOFF_SDC_FILE"]).read_text())
    core_state.write_text(json.dumps({"nl": str(core_netlist), "sdc": str(core_sdc)}))
    (chip / "sizing.json").write_text(json.dumps({"top": "unit", "state_out": str(core_state)}))
    driver = "iopad p0 (.PAD(pad_a), .IN(c_a));" if pad else "assign c_a = pad_a;"
    (chip / "wrapper.v").write_text("module package_unit(inout pad_a, output pad_y); wire c_a;\n"
                                    f"{driver}\nunit u_core (.a(c_a), .y(pad_y)); endmodule\n")
    mapped = project / "chip.v"
    mapped.write_text("module package_unit(pad_a, pad_y); inout pad_a; output pad_y; wire c_a;\n"
        + ("iopad p0 (.PAD(pad_a), .IN(c_a));\n" if pad else "")
        + "wire \\u_core/y ; assign pad_y = \\u_core/y ;\n"
        + f"plain \\u_core/buffer0 (.A({'c_a' if pad else 'pad_a'}), .Y(\\u_core/y )); endmodule\n")
    state["nl"], config["DESIGN_NAME"] = str(mapped), "package_unit"
    capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit"})
    run = Commands.run
    def probe(self, argv, cwd=None):
        if argv[0] == "sta" and Path(argv[-1]).name == "power.tcl":
            script = Path(argv[-1])
            script.write_text(script.read_text() + '\nputs "PORT_ACTIVITY: [get_property [get_pins {'
                              + ('p0/PAD' if pad else 'u_core/buffer0/A') + '}] activity]"\n')
        return run(self, argv, cwd=cwd)
    monkeypatch.setattr(Commands, "run", probe)

    result = run_case(activity_case)

    report = project / "result/power.rpt"
    assert evaluate(ToolResult(**result), []) == "PASS", (result.get("detail"),
                                                          report.read_text()[-3000:] if report.is_file() else None)
    measured = re.search(r"PORT_ACTIVITY:\s+(\S+)\s+(\S+)\s+(\S+)", (project / "result/power.rpt").read_text())
    assert measured, (project / "result/power.rpt").read_text()[-2000:]
    assert "CORE_INPUT_PORTS_FROM_VCD: 1" in report.read_text()
    assert f"CHIP_INPUT_PADS_FROM_VCD: {int(pad)}" in report.read_text()
    assert (measured[3] == "user") is pad, measured[0]


def test_native_input_pad_with_lowercase_terminal_takes_the_scenario_activity(activity_case, monkeypatch):
    native_tools()
    from flow_native_adapters import Commands
    import re

    project, state, config, tool = activity_case
    padlib = project / "pad.lib"
    padlib.write_text("library(padlib) {\n  cell(iopad) {\n    area : 1;\n"
                      "    pin(pad) { direction : inout; }\n"
                      "    pin(p2c) { direction : output; function : \"pad\"; }\n  }\n}\n")
    config["LIB"]["nominal"].append(str(padlib))
    models = Path(config["CELL_VERILOG_MODELS"][0])
    models.write_text(models.read_text() + "module iopad(inout pad, output p2c); assign p2c=pad; endmodule\n")
    core_netlist = Path(state["nl"])
    chip = project / "work/flow/chip"
    chip.mkdir(parents=True)
    core_state = chip / "core_state.json"
    core_sdc = chip / "core.sdc"
    core_sdc.write_text("current_design unit\n" + Path(config["SIGNOFF_SDC_FILE"]).read_text())
    core_state.write_text(json.dumps({"nl": str(core_netlist), "sdc": str(core_sdc)}))
    (chip / "sizing.json").write_text(json.dumps({"top": "unit", "state_out": str(core_state)}))
    (chip / "wrapper.v").write_text("module package_unit(inout pad_a, output pad_y); wire c_a;\n"
                                    "iopad p0 (.pad(pad_a), .p2c(c_a));\nunit u_core (.a(c_a), .y(pad_y)); endmodule\n")
    mapped = project / "chip.v"
    mapped.write_text("module package_unit(pad_a, pad_y); inout pad_a; output pad_y; wire c_a;\n"
                      "iopad p0 (.pad(pad_a), .p2c(c_a));\n"
                      "wire \\u_core/y ; assign pad_y = \\u_core/y ;\n"
                      "plain \\u_core/buffer0 (.A(c_a), .Y(\\u_core/y )); endmodule\n")
    state["nl"], config["DESIGN_NAME"] = str(mapped), "package_unit"
    capture_environment(mapped.parent, {"DESIGN_NAME": "package_unit"})
    run = Commands.run

    def probe(self, argv, cwd=None):
        if argv[0] == "sta" and Path(argv[-1]).name == "power.tcl":
            script = Path(argv[-1])
            script.write_text(script.read_text() + '\nputs "PORT_ACTIVITY: [get_property [get_pins p0/pad] activity]"\n')
        return run(self, argv, cwd=cwd)
    monkeypatch.setattr(Commands, "run", probe)

    result = run_case(activity_case)
    report = (project / "result/power.rpt").read_text()
    assert evaluate(ToolResult(**result), []) == "PASS", result.get("detail")
    assert "CHIP_INPUT_PADS_FROM_VCD: 1" in report, report[-2000:]
    measured = re.search(r"PORT_ACTIVITY:\s+(\S+)\s+(\S+)\s+(\S+)", report)
    assert measured and measured[3] == "user", report[-2000:]


def test_native_power_row_writes_the_per_block_table(activity_case):
    """The workload power row also reports where the power goes (report only). The netlist carries
    a cell whose output is unconnected: OpenSTA returns the NULL object for that pin's net (as for a
    sky130 pad's IN_H), which aborted the first table on the real SHA256 chip."""
    native_tools()
    netlist = Path(activity_case[1]["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", "plain spare(.A(a), .Y()); endmodule"))
    result = run_case(activity_case)
    assert evaluate(ToolResult(**result), []) == "PASS", result
    project = activity_case[0]
    table = json.loads((project / "result/power-blocks.json").read_text())
    assert table["blocks"] and {row["block"] for row in table["blocks"]} <= {
        "clock network", "macros and pads", "combinational"} | {row["block"] for row in table["blocks"]
                                                                 if row["block"].startswith("register ")}
    assert "POWER_BLOCKS_NOT_WRITTEN" not in (project / "result/power.rpt").read_text()
    assert sum(row["cells"] for row in table["blocks"]) == 2  # buffer0 and the unconnected spare
    assert any(str(path).endswith("power-blocks.md") for path in result["reports"])
