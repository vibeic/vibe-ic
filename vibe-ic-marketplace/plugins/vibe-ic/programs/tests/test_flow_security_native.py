"""Security rows use supplied security proofs and retain unmeasured targets."""
import json
from pathlib import Path
import shutil

import pytest

import flow_engine as engine
import flow_native_adapters as adapters
import flow_security as security


def finished(project, monkeypatch, *, native_steps=(), extra_metrics=None, failures=0):
    root = project / "phase2/stage1/formal/security"
    root.mkdir(parents=True, exist_ok=True)
    (root / "access_control.sby").write_text("")
    monkeypatch.setattr(adapters, "formal", lambda *args: {
        "ran": True, "exit_code": 0,
        "metrics": {"unproved_required_properties": failures, **(extra_metrics or {})},
        "native_steps": list(native_steps), "detail": "Native SBY result"})
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "requirement_derived_security_verification")
    tool = engine.choose_tool(row["tool"], {"has_analog": False, "has_digital": True})
    native = engine.ToolResult(**adapters.execute(project, project / "step", tool, {}))
    return engine.finish_step(project, row, tool, native, {}, {"requires_security": True}, elapsed=0)


def declarations(project, *, checks=(), targets=(), reason=None):
    doc = project / "input/docs/security.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("# Security\nAccess is denied while locked.\n")
    claim = {"id": "ACCESS.LOCK", "claim": "Access is denied while locked.",
        "source": {"file": "docs/security.md", "section": "Security", "line": 2},
        "checks": list(checks)}
    if reason:
        claim["unmeasured_reason"] = reason
    value = {"documents_reviewed": [{"file": "docs/security.md", "sections": ["Security"]}],
        "quantitative_targets": list(targets), "qualitative_properties": [claim]}
    path = project / security.DECLARATIONS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return path


def native_property(project, *, mode="prove", kind="assert", status="PASS", property_id="Locked"):
    root = project / "native" / mode
    root.mkdir(parents=True, exist_ok=True)
    (root / "status").write_text(status + "\n")
    model = {"modules": {"subject": {"cells": {property_id: {
        "type": "$check", "parameters": {"FLAVOR": kind}}}}}}
    (root / "model.json").write_text(json.dumps(model))
    child = '<failure />' if status == "FAIL" else '<skipped />' if status != "PASS" else ''
    trace = ' tracefile="trace.vcd"' if status == "PASS" else ''
    (root / "property.xml").write_text(
        '<testsuites><testsuite><testcase type="' + kind.upper() + '" id="' + property_id
        + '"' + trace + '>' + child + '</testcase></testsuite></testsuites>')
    if trace:
        (root / "trace.vcd").write_text("native witness fixture\n")
    return {"name": "SymbiYosys." + mode, "deck": "access_control.sby", "task": "safety",
        "mode": mode, "ran": True, "exit_code": 0 if status == "PASS" else 16,
        "status": status if status in {"PASS", "FAIL"} else "NOT_MEASURED",
        "status_file": str(root / "status"), "model": str(root / "model.json"),
        "property_xml": str(root / "property.xml")}


def reference(kind="assert", property_id="Locked"):
    return {"deck": "access_control.sby", "task": "safety", "kind": kind, "property": property_id}


@pytest.mark.parametrize("failures,status", [(0, "NOT_MEASURED"), (1, "FAIL"), (None, "NOT_MEASURED")])
def test_security_row_uses_native_formal_count(tmp_path, monkeypatch, failures, status):
    root = tmp_path / "phase2/stage1/formal/security"
    root.mkdir(parents=True)
    deck = root / "access_control.sby"
    deck.write_text("")
    calls = []

    def formal(project, directory, tool, commands):
        calls.append(tool)
        assert tool["properties"] == [deck]
        return {"ran": True, "exit_code": 0,
                "metrics": {"unproved_required_properties": failures} if failures is not None else {},
                "detail": "Native SBY result"}

    monkeypatch.setattr(adapters, "formal", formal)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "requirement_derived_security_verification")
    tool = engine.choose_tool(row["tool"], {"has_analog": False, "has_digital": True})
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", tool, {}))
    assert len(calls) == 1
    assert "security_metric_targets" not in native.metrics
    result = engine.finish_step(tmp_path, row, tool, native, {}, {"requires_security": True}, elapsed=0)
    assert result["status"] == status


def test_security_row_does_not_substitute_generic_formal(tmp_path, monkeypatch):
    root = tmp_path / "phase2/stage1/formal"
    root.mkdir(parents=True)
    (root / "reset.sby").write_text("")
    monkeypatch.setattr(adapters, "formal", lambda *args: pytest.fail("Generic reset proof was selected"))
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "requirement_derived_security_verification")
    tool = engine.choose_tool(row["tool"], {"has_analog": False, "has_digital": True})
    result = adapters.execute(tmp_path, tmp_path / "step", tool, {})
    assert not result["ran"] and result["metrics"] == {}


def test_declared_absence_does_not_hide_an_unchecked_qualitative_claim(tmp_path, monkeypatch):
    declarations(tmp_path)
    result = finished(tmp_path, monkeypatch)
    assert result["status"] == "NOT_MEASURED"
    observation = next(o for o in result["observations"] if o["metric"] == "security_metric_targets")
    assert observation["status"] == "NOT_APPLICABLE"
    assert observation["no_quantitative_security_target_declared"] is True
    assert observation["documents_reviewed"] == [{"file": "docs/security.md", "sections": ["Security"]}]
    claim = next(c for c in result["metrics"] if c.get("property_id") == "ACCESS.LOCK")
    assert claim["status"] == "NOT_MEASURED" and claim["claim"] == "Access is denied while locked."


def test_exact_proof_and_cover_results_check_the_named_claim(tmp_path, monkeypatch):
    declarations(tmp_path, checks=[reference(), reference("cover", "LockedReached")])
    proof = native_property(tmp_path)
    cover = native_property(tmp_path, mode="cover", kind="cover", property_id="LockedReached")
    result = finished(tmp_path, monkeypatch, native_steps=[proof, cover])
    assert result["status"] == "PASS"
    claim = next(c for c in result["metrics"] if c.get("property_id") == "ACCESS.LOCK")
    assert claim["status"] == "PASS"
    assert {c["status"] for c in claim["native_checks"]} == {"PASS"}


@pytest.mark.parametrize("field,value", [("deck", "other.sby"), ("task", "other"),
    ("property", "OtherProperty"), ("kind", "cover")])
def test_wrong_native_property_binding_stays_unmeasured(tmp_path, monkeypatch, field, value):
    ref = {**reference(), field: value}
    declarations(tmp_path, checks=[ref])
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path)])
    assert result["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("status", ["ERROR", "TIMEOUT", "UNKNOWN"])
def test_native_unfinished_task_never_becomes_property_credit(tmp_path, monkeypatch, status):
    declarations(tmp_path, checks=[reference()])
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path, status=status)])
    assert result["status"] == "NOT_MEASURED"


def test_native_failure_is_not_cleared_by_quantitative_inapplicability(tmp_path, monkeypatch):
    declarations(tmp_path, checks=[reference()])
    result = finished(tmp_path, monkeypatch, failures=1,
                      native_steps=[native_property(tmp_path, status="FAIL")])
    assert result["status"] == "FAIL"


@pytest.mark.parametrize("case,expected", [
    ("exact", "FAIL"), ("other_property", "NOT_MEASURED"),
    ("missing_trace", "NOT_MEASURED"), ("duplicate", "NOT_MEASURED"),
    ("skipped", "NOT_MEASURED"),
])
def test_named_assertion_refutation_requires_its_native_failure_and_trace(tmp_path, case, expected):
    step = native_property(tmp_path, status="FAIL")
    xml = Path(step["property_xml"])
    identifier = "Other" if case == "other_property" else "Locked"
    child = '<failure />' + ('<skipped />' if case == 'skipped' else '')
    entry = f'<testcase type="ASSERT" id="{identifier}" tracefile="trace.vcd">{child}</testcase>'
    xml.write_text('<testsuites><testsuite>' + entry + (entry if case == 'duplicate' else '')
                   + '</testsuite></testsuites>')
    if case != "missing_trace":
        (xml.parent / "trace.vcd").write_text("native counterexample fixture\n")
    assert security._property_check(reference(), [step])["status"] == expected


def test_named_claim_reports_refutation_even_with_other_unfinished_checks(tmp_path, monkeypatch):
    declarations(tmp_path, checks=[reference(), reference("cover", "LockedReached")])
    proof = native_property(tmp_path, status="FAIL")
    xml = Path(proof["property_xml"])
    xml.write_text('<testsuites><testsuite><testcase type="ASSERT" id="Locked" '
                   'tracefile="trace.vcd"><failure /></testcase></testsuite></testsuites>')
    (xml.parent / "trace.vcd").write_text("native counterexample fixture\n")
    result = finished(tmp_path, monkeypatch, native_steps=[proof])
    claim = next(c for c in result["metrics"] if c.get("property_id") == "ACCESS.LOCK")
    assert claim["status"] == "FAIL"
    assert [c["status"] for c in claim["native_checks"]] == ["FAIL", "NOT_MEASURED"]


def test_bmc_is_not_an_unbounded_assertion_proof(tmp_path, monkeypatch):
    declarations(tmp_path, checks=[reference()])
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path, mode="bmc")])
    assert result["status"] == "NOT_MEASURED"


def test_partial_claim_stays_unmeasured_with_a_passing_component_check(tmp_path, monkeypatch):
    declarations(tmp_path, checks=[reference()], reason="This checks only the input mux, not full clearing.")
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path)])
    assert result["status"] == "NOT_MEASURED"


def test_duplicate_claim_id_cannot_overwrite_an_unchecked_claim(tmp_path, monkeypatch):
    path = declarations(tmp_path)
    value = json.loads(path.read_text())
    value["qualitative_properties"].append({**value["qualitative_properties"][0], "checks": [reference()]})
    path.write_text(json.dumps(value))
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path)])
    claims = [c for c in result["metrics"] if c.get("property_id") == "ACCESS.LOCK"]
    assert result["status"] == "NOT_MEASURED"
    assert len(claims) == 2 and all(c["status"] == "NOT_MEASURED" for c in claims)
    assert all(c["missing"] == "Duplicate qualitative property identifier ACCESS.LOCK" for c in claims)


def test_assertion_xml_entry_is_not_a_cover_result(tmp_path, monkeypatch):
    declarations(tmp_path, checks=[reference("cover")])
    step = native_property(tmp_path, mode="cover", kind="assert")
    result = finished(tmp_path, monkeypatch, native_steps=[step])
    assert result["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("value,status", [(None, "NOT_MEASURED"), (4, "PASS"), (6, "FAIL")])
def test_declared_quantitative_bounds_are_unchanged(tmp_path, monkeypatch, value, status):
    declarations(tmp_path, checks=[reference()], targets=[{"metric": "leakage",
        "max": 5, "unit": "mW", "source": {"file": "docs/security.md", "section": "Security"}}])
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path)],
                      extra_metrics={} if value is None else {"leakage": value})
    assert result["status"] == status
    assert next(c for c in result["metrics"] if c["metric"] == "leakage")["limit"] == {"max": 5}


@pytest.mark.parametrize("bad_review", [[], [{"file": "docs/missing.md", "sections": ["Security"]}],
    [{"file": "docs/security.md", "sections": []}]])
def test_absence_requires_reviewed_document_files_and_sections(tmp_path, monkeypatch, bad_review):
    path = declarations(tmp_path, checks=[reference()])
    value = json.loads(path.read_text()); value["documents_reviewed"] = bad_review
    path.write_text(json.dumps(value))
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path)])
    assert result["status"] == "NOT_MEASURED"
    assert not any(o.get("status") == "NOT_APPLICABLE" for o in result["observations"])


def test_existing_document_target_cannot_be_hidden_by_empty_target_list(tmp_path, monkeypatch):
    declarations(tmp_path, checks=[reference()])
    doc = tmp_path / "phase1/generated_docs/L23_SECURITY.json"
    doc.parent.mkdir(parents=True)
    doc.write_text(json.dumps({"fields": {"security_metric_targets": {"max": 5}}}))
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path)],
                      extra_metrics={"security_metric_targets": 6})
    assert result["status"] == "FAIL"
    assert not any(o.get("status") == "NOT_APPLICABLE" for o in result["observations"])


@pytest.mark.parametrize("metric", ["security_metric_targets", "alternate_target"])
def test_additional_targets_cannot_replace_an_original_stricter_bound(tmp_path, monkeypatch, metric):
    declarations(tmp_path, checks=[reference()], targets=[{"metric": metric, "max": 100,
        "source": {"file": "docs/security.md", "section": "Security"}}])
    doc = tmp_path / "phase1/generated_docs/L23_SECURITY.json"
    doc.parent.mkdir(parents=True)
    doc.write_text(json.dumps({"fields": {"security_metric_targets": {"max": 10}}}))
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path)],
                      extra_metrics={"security_metric_targets": 20, "alternate_target": 20})
    assert result["status"] == "FAIL"
    assert any(c["metric"] == "security_metric_targets" and c["limit"] == {"max": 10}
               and c["status"] == "FAIL" for c in result["metrics"])


def test_malformed_additional_target_is_not_dropped_when_original_bound_passes(tmp_path, monkeypatch):
    declarations(tmp_path, checks=[reference()], targets=[{"metric": "extra_target", "max": 100}])
    doc = tmp_path / "phase1/generated_docs/L23_SECURITY.json"
    doc.parent.mkdir(parents=True)
    doc.write_text(json.dumps({"fields": {"security_metric_targets": {"max": 10}}}))
    result = finished(tmp_path, monkeypatch, native_steps=[native_property(tmp_path)],
                      extra_metrics={"security_metric_targets": 5, "extra_target": 5})
    assert result["status"] == "NOT_MEASURED"
    assert any(c["metric"] == "extra_target" and c["status"] == "NOT_MEASURED"
               for c in result["metrics"])


def test_security_row_reads_decks_shipped_with_the_documents(tmp_path, monkeypatch):
    shipped = tmp_path / "input/verification/formal/security"
    produced = tmp_path / "phase2/stage1/formal/security"
    shipped.mkdir(parents=True)
    produced.mkdir(parents=True)
    (shipped / "supplied.sby").write_text("")
    (produced / "produced.sby").write_text("")
    seen = []

    def formal(project, directory, tool, commands):
        seen.extend(tool["properties"])
        return {"ran": True, "exit_code": 0, "metrics": {"unproved_required_properties": 0}, "detail": "Native SBY result"}

    monkeypatch.setattr(adapters, "formal", formal)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "requirement_derived_security_verification")
    tool = engine.choose_tool(row["tool"], {"has_analog": False, "has_digital": True})
    result = adapters.execute(tmp_path, tmp_path / "step", tool, {})
    assert seen == [shipped / "supplied.sby", produced / "produced.sby"]
    assert result["metrics"]["security_counterexample_failures"] == 0
    (produced / "supplied.sby").write_text("")
    seen.clear()
    clash = adapters.execute(tmp_path, tmp_path / "step2", tool, {})
    assert seen == [shipped / "supplied.sby", produced / "produced.sby", produced / "supplied.sby"]
    assert clash["metrics"]["security_counterexample_failures"] == 0


def test_same_named_deck_property_reference_uses_the_qualified_path(tmp_path):
    steps = [native_property(tmp_path / "shipped"), native_property(tmp_path / "produced")]
    paths = ["input/verification/formal/security/access_control.sby",
             "phase2/stage1/formal/security/access_control.sby"]
    for step, path in zip(steps, paths):
        step["deck"] = path
    assert security._property_check(reference(), steps)["status"] == "NOT_MEASURED"
    for path in paths:
        assert security._property_check({**reference(), "deck": path}, steps)["status"] == "PASS"


def test_same_named_security_decks_keep_both_native_task_results(tmp_path):
    if any(shutil.which(tool) is None for tool in ("yosys", "sby")):
        from _tool_probes import skip_not_verified
        skip_not_verified("same-name security deck test needs yosys/sby", "Run in the pinned EDA image")
    shipped = tmp_path / "input/verification/formal/security"
    produced = tmp_path / "phase2/stage1/formal/security"
    for root, comparison in ((shipped, "!="), (produced, "==")):
        root.mkdir(parents=True)
        (root / "fixture.sv").write_text(f"""module fixture(input clk);
  reg valid = 0;
  reg q = 0;
  always @(posedge clk) begin
    valid <= 1;
    q <= !q;
    if (valid) Check: assert(q {comparison} $past(q));
  end
endmodule
""")
        (root / "same.sby").write_text("""[tasks]
safety
[options]
mode prove
depth 8
timeout 60
aigsmt none
multiclock on
[engines]
abc pdr
[script]
read_verilog -formal -sv fixture.sv
prep -top fixture
[files]
fixture.sv
""")
    directory = tmp_path / "native"
    directory.mkdir()
    result = security.requirements(tmp_path, directory, {"top": "fixture"})
    rows = [row for row in result["native_steps"] if row.get("mode") == "prove"]
    shipped_path = (shipped / "same.sby").relative_to(tmp_path).as_posix()
    produced_path = (produced / "same.sby").relative_to(tmp_path).as_posix()
    assert [(row["deck"], row["status"]) for row in rows] == [
        (shipped_path, "PASS"), (produced_path, "FAIL")], result
    assert len({row["name"] for row in rows}) == 2
    assert {row["deck_path"] for row in rows} == {shipped_path, produced_path}
    assert [Path(row["status_file"]).parent.name for row in rows] == ["proof_1_1", "proof_2_1"]
    assert [Path(row["status_file"]).read_text().split()[0] for row in rows] == ["PASS", "FAIL"]
    assert result["metrics"]["security_counterexample_failures"] == 1, result
    assert result["exit_code"] != 0, result
    coverage = result["metrics"]["proof_partition_coverage"]
    assert len(coverage["required"]) == len(set(coverage["required"]))
    assert set(coverage["required"]) == set(coverage["observed"])
    assert {f"{path}:safety" for path in (shipped_path, produced_path)} <= set(coverage["required"])
