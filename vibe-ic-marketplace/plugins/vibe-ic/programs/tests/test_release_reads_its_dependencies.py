"""The design-release row reads its own declared acceptance dependencies (flow109 acceptance_deps).

A release whose own view check passes is not PASS while a dependency it declares failed or was
not measured; no other row is gated this way. No EDA tools run here.
"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine
from _signoff_declared import declare_signoff_inputs

DEPS = ("compliance_and_final_adoption", "ip_release_views_and_documentation", "tapeout_precheck")
IC_SELECTION = {"compliance_and_final_adoption", "tapeout_precheck", "design_release",
                "signoff_aggregation"}


def table_row(name):
    return next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == name)


def position(name):
    return [row["name"] for row in engine.read_json(engine.TABLE)["steps"]].index(name) + 1


def record(project, name, status):
    path = project / "steps" / name / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": name, "status": status}))


def finish(project, name, selection=None):
    declare_signoff_inputs(project)
    row = table_row(name)
    native = engine.ToolResult(True, 0, {"release_required_items": {
        "required": ["lef", "lib", "gds", "nl"], "observed": ["lef", "lib", "gds", "nl"]}},
        native_steps=[{"name": "native report", "ran": True, "exit_code": 0, "status": "PASS"}])
    tool = {k: v for k, v in row["tool"].items() if k != "destination"}
    return engine.finish_step(project, row, tool, native, {}, {"always": True},
                              elapsed=0, selection=selection)


def test_release_declares_compliance_tapeout_and_ip_views():
    row = next(item for item in engine.read_json(engine.FLOW109)["rows"]
               if item["id"] == table_row("design_release")["legacy_id"]["registry"])
    names = {step["legacy_id"]["registry"]: step["name"]
             for step in engine.read_json(engine.TABLE)["steps"] if step.get("legacy_id")}
    assert {names[item] for item in row["acceptance_deps"]} == set(DEPS)


def test_all_dependencies_pass_release_stays_pass(tmp_path):
    for name in ("compliance_and_final_adoption", "tapeout_precheck"):
        record(tmp_path, name, "PASS")
    result = finish(tmp_path, "design_release", IC_SELECTION)
    assert result["status"] == "PASS"
    assert "Declared acceptance dependencies" not in result["detail"]


def test_waived_dependency_counts_as_passed(tmp_path):
    record(tmp_path, "compliance_and_final_adoption", "PASS_WITH_WAIVERS")
    record(tmp_path, "tapeout_precheck", "PASS")
    assert finish(tmp_path, "design_release", IC_SELECTION)["status"] == "PASS"


def test_failed_compliance_fails_release_and_names_the_step(tmp_path):
    record(tmp_path, "compliance_and_final_adoption", "FAIL")
    record(tmp_path, "tapeout_precheck", "PASS")
    result = finish(tmp_path, "design_release", IC_SELECTION)
    assert result["status"] == "FAIL"
    assert (f"step {position('compliance_and_final_adoption')} Compliance and final adoption FAIL"
            in result["detail"])
    assert result["metrics"][0]["status"] == "PASS"  # its own view check is unchanged


@pytest.mark.parametrize("status", ["NOT_MEASURED", None])
def test_unmeasured_or_unrun_dependency_leaves_release_not_measured(tmp_path, status):
    record(tmp_path, "compliance_and_final_adoption", "PASS")
    if status:
        record(tmp_path, "tapeout_precheck", status)
    result = finish(tmp_path, "design_release", IC_SELECTION)
    assert result["status"] == "NOT_MEASURED"
    assert f"step {position('tapeout_precheck')} Tapeout precheck NOT_MEASURED" in result["detail"]


def test_fail_outranks_not_measured(tmp_path):
    record(tmp_path, "compliance_and_final_adoption", "FAIL")
    result = finish(tmp_path, "design_release", IC_SELECTION)
    assert result["status"] == "FAIL"
    assert "Tapeout precheck NOT_MEASURED" in result["detail"]


def test_dependency_outside_the_route_selection_does_not_apply(tmp_path):
    for name in ("compliance_and_final_adoption", "tapeout_precheck"):
        record(tmp_path, name, "PASS")
    assert "ip_release_views_and_documentation" not in IC_SELECTION
    assert finish(tmp_path, "design_release", IC_SELECTION)["status"] == "PASS"


def test_without_a_selection_every_declared_dependency_applies(tmp_path):
    for name in ("compliance_and_final_adoption", "tapeout_precheck"):
        record(tmp_path, name, "PASS")
    assert finish(tmp_path, "design_release")["status"] == "NOT_MEASURED"


def test_other_rows_are_not_gated_by_their_declared_dependencies(tmp_path):
    record(tmp_path, "signoff_aggregation", "FAIL")
    record(tmp_path, "compliance_and_final_adoption", "FAIL")
    row = table_row("ip_release_views_and_documentation")
    native = engine.ToolResult(True, 0, {"ip_endpoint_views": {
        "required": ["lef", "lib", "gds", "nl"], "observed": ["lef", "lib", "gds", "nl"]}},
        native_steps=[{"name": "native report", "ran": True, "exit_code": 0, "status": "PASS"}])
    declare_signoff_inputs(tmp_path)
    result = engine.finish_step(tmp_path, row, {"kind": "adapter"}, native, {}, {"always": True, "ip": True},
                                elapsed=0, selection=IC_SELECTION | {row["name"]})
    assert result["status"] == "PASS"
