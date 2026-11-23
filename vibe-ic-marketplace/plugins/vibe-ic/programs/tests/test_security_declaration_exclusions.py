"""Security declaration: how claims and outside_scope exclusions reach the row (independent-review tests).

Each test builds a design input, calls flow_security.declared_checks, then applies the engine's own split
(applicable False -> observation; everything else -> measure + evaluate), as flow_engine does.
"""
import json
import sys
from pathlib import Path

import pytest

import flow_engine
import flow_native_adapters
import flow_security

DOC = "docs/scope.md"


def _project(tmp_path, *, claims=None, excluded=None, route_files=None, shared=True, extra_files=()):
    inp = tmp_path / "input"
    (inp / "docs").mkdir(parents=True)
    (inp / DOC).write_text("# Scope\n\n## Key loading\nThe chip supports software keys only.\n\n## Unrelated\nText.\n")
    for name in extra_files:
        (inp / name).parent.mkdir(parents=True, exist_ok=True)
        (inp / name).write_text("// not a design document\n")
    review = [{"file": DOC, "sections": ["Key loading"]}]
    if claims is None:
        claims = [{"id": "A.OK", "claim": "c", "source": {"file": DOC, "section": "Key loading"}, "checks": []}]
    body = {"documents_reviewed": review, "quantitative_targets": [], "qualitative_properties": claims}
    if excluded is not None:
        body["outside_scope"] = excluded
    (inp / "verification").mkdir(parents=True, exist_ok=True)
    if shared:
        (inp / "verification/security_requirements.json").write_text(json.dumps(body))
    for route, content in (route_files or {}).items():
        (inp / "verification" / route).mkdir(parents=True, exist_ok=True)
        (inp / "verification" / route / "security_requirements.json").write_text(json.dumps(content or body))
    return tmp_path


def _row(project, metrics):
    """The engine's split and verdict for row 10 (flow_engine.py:1170-1176, 1204, 1229)."""
    observations, checks = [], [{"metric": "security_counterexample_failures", "operator": "==", "limit": 0,
                                 "when": "requires_security"}]
    for check in flow_security.declared_checks(project, metrics=metrics):
        if check.get("applicable") is False:
            observations.append({**check, "status": "NOT_APPLICABLE"})
        else:
            checks.append(check)
    observed = flow_engine.measure(checks, metrics, {}, {"requires_security": True}, project)
    native = flow_engine.ToolResult(ran=True, exit_code=0, metrics=metrics,
                                    native_steps=[{"name": "sby", "status": "PASS", "ran": True, "exit_code": 0}])
    return flow_engine.evaluate(native, observed), observed, observations


def _excl(source, eid="X.EXCL", reason="Chip scope: not bonded out."):
    return [{"id": eid, "reason": reason, "source": source}]


PASSING = {"security_counterexample_failures": 0, "security_property:A.OK": 0}


@pytest.fixture(autouse=True)
def _features(monkeypatch):
    # requires_security is the row's `when`; make the predicate true for these synthetic checks.
    real = flow_engine.predicate
    monkeypatch.setattr(flow_engine, "predicate",
                        lambda expression, features: True if expression == "requires_security" else real(expression, features))


def test_baseline_good_exclusion_is_not_applicable_and_row_passes(tmp_path):
    project = _project(tmp_path, excluded=_excl({"file": DOC, "section": "Key loading"}))
    status, _, observations = _row(project, PASSING)
    assert status == "PASS"
    assert [o["property_id"] for o in observations if o.get("property_id")] == ["X.EXCL"]


def test_bad_exclusion_without_source_keeps_row_not_measured(tmp_path):
    project = _project(tmp_path, excluded=_excl({"file": "docs/missing.md"}))
    status, observed, _ = _row(project, PASSING)
    assert status == "NOT_MEASURED"


# (a) source exists but does not say what the reason says: the program checks only that a file exists.
def test_a_source_section_not_checked_against_reason(tmp_path):
    project = _project(tmp_path, excluded=_excl({"file": DOC, "section": "Unrelated"}))
    status, _, observations = _row(project, PASSING)
    # FINDING 1 (desired): the cited section must be one the declaration says it reviewed.
    assert status == "NOT_MEASURED" and not [o for o in observations if o.get("property_id") == "X.EXCL"]


def test_a_source_without_any_section_or_line_is_accepted(tmp_path):
    """A qualitative claim needs source.section (flow_security.py:242); an exclusion does not (:162)."""
    project = _project(tmp_path, excluded=_excl({"file": DOC}))
    status, _, observations = _row(project, PASSING)
    # FINDING 1 (desired): no section -> NOT_MEASURED, as for a claim.
    assert status == "NOT_MEASURED" and not [o for o in observations if o.get("property_id") == "X.EXCL"]


# (b) source outside the design documents.
@pytest.mark.parametrize("cited", [
    "verification/security_requirements.json",            # the declaration cites itself
    "verification/formal/security/harness.sv",            # a testbench / proof harness
    "vendor_rtl/aes/aes.sv",                               # RTL, not a requirement document
])
def test_b_exclusion_citing_a_non_document_becomes_not_applicable(tmp_path, cited):
    """FINDING 1: the hand-in says 'a design-document source'; the program accepts any file under input/."""
    project = _project(tmp_path, excluded=_excl({"file": cited, "section": "x"}),
                       extra_files=[cited] if not cited.endswith("security_requirements.json") else [])
    status, _, observations = _row(project, PASSING)
    excluded = [o for o in observations if o.get("property_id") == "X.EXCL"]
    # FINDING 1 (desired): a source that is not one of documents_reviewed -> NOT_MEASURED.
    # (NOT_APPLICABLE, row PASS).
    assert not excluded and status == "NOT_MEASURED"


@pytest.mark.parametrize("cited", ["../plugin/skills/formal-verify/SKILL.md", "/etc/hostname"])
def test_b_source_outside_input_is_rejected(tmp_path, cited):
    project = _project(tmp_path, excluded=_excl({"file": cited, "section": "x"}))
    status, _, observations = _row(project, PASSING)
    assert status == "NOT_MEASURED" and not [o for o in observations if o.get("property_id") == "X.EXCL"]


# (c) route files never cross routes; a route without its own file uses the shared one, not the other route's.
def _decl(claim_id):
    return {"documents_reviewed": [{"file": DOC, "sections": ["Key loading"]}], "quantitative_targets": [],
            "qualitative_properties": [{"id": claim_id, "claim": "c",
                                        "source": {"file": DOC, "section": "Key loading"}, "checks": []}]}


@pytest.mark.parametrize("target,expected", [("shippable_gds", "input/verification/ic/security_requirements.json"),
                                             ("gds", "input/verification/ic/security_requirements.json"),
                                             ("foundry_handoff", "input/verification/ic/security_requirements.json"),
                                             ("ip_hardmacro", "input/verification/security_requirements.json"),
                                             (None, "input/verification/security_requirements.json")])
def test_c_ic_file_never_applied_to_ip(tmp_path, target, expected):
    project = _project(tmp_path, route_files={"ic": _decl("IC.ONLY")})
    assert flow_security.declaration_file(project, {"delivery_target": target} if target else None) == expected


def test_c_ip_route_without_any_file_is_not_measured(tmp_path):
    """Only an ic/ file, no shared file (AES on benchmark-data today): the IP route reads {} -> NOT_MEASURED."""
    project = _project(tmp_path, shared=False, route_files={"ic": _decl("IC.ONLY")})
    declared = flow_security.declaration_file(project, {"delivery_target": "ip_hardmacro"})
    status, _, _ = _row(project, {"security_counterexample_failures": 0, "security_declaration_file": declared})
    assert status == "NOT_MEASURED"


def test_c_metrics_naming_other_route_file_only_reads_files_in_the_fixed_set(tmp_path):
    project = _project(tmp_path, route_files={"ic": _decl("IC.ONLY")})
    for forged in ("input/verification/../verification/ic/security_requirements.json", "input/docs/scope.md"):
        checks = flow_security.declared_checks(project, metrics={"security_declaration_file": forged})
        assert [c["property_id"] for c in checks if c.get("property_id")] == ["A.OK"]


def test_c_requirements_records_the_route_file(tmp_path, monkeypatch):
    project = _project(tmp_path, route_files={"ic": _decl("IC.ONLY"), "ip": _decl("IP.ONLY")})
    (project / "input/verification/formal/security").mkdir(parents=True)
    (project / "input/verification/formal/security/s.sby").write_text("")
    monkeypatch.setattr(flow_native_adapters, "formal",
                        lambda p, d, t, c: {"metrics": {"unproved_required_properties": 0}, "detail": "",
                                            "native_steps": []})
    for target, claim in (("shippable_gds", "IC.ONLY"), ("ip_hardmacro", "IP.ONLY")):
        result = flow_security.requirements(project, project / "w", {"adapter": "security_requirements"},
                                            {"delivery_target": target})
        ids = [c["property_id"] for c in flow_security.declared_checks(project, metrics=result["metrics"])
               if c.get("property_id")]
        assert ids == [claim]


# (e) a declaration that excludes every claim.
def test_e_everything_excluded_is_not_pass(tmp_path):
    project = _project(tmp_path, claims=[], excluded=_excl({"file": DOC, "section": "Key loading"}, "X1")
                       + _excl({"file": DOC, "section": "Key loading"}, "X2"))
    status, observed, observations = _row(project, {"security_counterexample_failures": 0})
    assert status == "NOT_MEASURED"
    assert any(o["metric"] == "security_metric_targets" and o["status"] == "NOT_MEASURED" for o in observed)


# (f) duplicate / conflicting entries.
def test_f_claim_also_excluded_is_still_judged(tmp_path):
    project = _project(tmp_path, excluded=_excl({"file": DOC, "section": "Key loading"}, "A.OK"))
    status, observed, observations = _row(project, {"security_counterexample_failures": 0,
                                                    "security_property:A.OK": 1})
    assert status == "FAIL"
    status, _, _ = _row(project, {"security_counterexample_failures": 0})
    assert status == "NOT_MEASURED"


def test_f_duplicate_exclusions_do_not_hide_anything(tmp_path):
    good = _excl({"file": DOC, "section": "Key loading"}, "X")
    bad = _excl({"file": "docs/none.md"}, "X")
    status, _, _ = _row(_project(tmp_path, excluded=good + bad), PASSING)
    assert status == "NOT_MEASURED"   # the bad copy is not overwritten by the good one


# (g) unknown claim name.
def test_g_unknown_claim_name_is_listed_not_applicable(tmp_path):
    project = _project(tmp_path, excluded=_excl({"file": DOC, "section": "Key loading"}, "NO.SUCH.CLAIM"))
    status, _, observations = _row(project, PASSING)
    assert status == "PASS" and observations[-1]["property_id"] == "NO.SUCH.CLAIM"


@pytest.mark.parametrize("eid", ["X*", "X?", "[X]", "security_property:*"])
def test_g_glob_like_ids_cannot_match_other_metrics(tmp_path, eid):
    """measure() matches metric names with fnmatch; the id is percent-quoted so no glob reaches it."""
    project = _project(tmp_path, excluded=_excl({"file": "docs/none.md"}, eid))
    status, observed, _ = _row(project, {**PASSING, "security_property:X1": 0})
    assert status == "NOT_MEASURED"


def test_g_bad_exclusion_with_id_of_a_passing_claim_is_absorbed_by_the_claim(tmp_path):
    """A malformed exclusion that reuses a measured claim's id measures that claim's value (harmless)."""
    project = _project(tmp_path, excluded=_excl({"file": "docs/none.md"}, "A.OK"))
    status, _, _ = _row(project, PASSING)
    assert status == "PASS"


# (h) NOT_APPLICABLE never counted as a measured PASS downstream.
def test_h_row_evidence_ignores_not_applicable(tmp_path):
    from flow_engine_evidence import row_evidence
    project = _project(tmp_path, claims=[], excluded=_excl({"file": DOC, "section": "Key loading"}))
    status, observed, observations = _row(project, {"security_counterexample_failures": 0})
    evidence = row_evidence({"name": "requirement_derived_security_verification", "status": status,
                             "tool_ran": True, "metrics": observed, "observations": observations,
                             "tool_kind": "adapter"})
    assert evidence["group"] == "not_measured"
