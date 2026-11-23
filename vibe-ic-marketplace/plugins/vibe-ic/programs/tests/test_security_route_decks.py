"""Security decks: shared decks on both routes, <route>/ decks only on their own route."""

import pytest

import flow_native_adapters
import flow_security


@pytest.mark.parametrize("target,expected", [
    ("shippable_gds", {"shared.sby", "chip.sby"}),
    ("gds", {"shared.sby", "chip.sby"}),
    ("ip_hardmacro", {"shared.sby", "macro.sby"}),
    (None, {"shared.sby"}),
])
def test_route_decks(tmp_path, monkeypatch, target, expected):
    shipped = tmp_path / "input/verification/formal/security"
    (shipped / "ic").mkdir(parents=True)
    (shipped / "ip").mkdir()
    (shipped / "shared.sby").write_text("")
    (shipped / "ic/chip.sby").write_text("")
    (shipped / "ip/macro.sby").write_text("")
    seen = {}

    def formal(project, directory, tool, commands):
        seen["paths"] = {p.name for p in tool["properties"]}
        return {"metrics": {}, "detail": "", "native_steps": []}
    monkeypatch.setattr(flow_native_adapters, "formal", formal)
    flow_security.requirements(tmp_path, tmp_path / "work", {"adapter": "security_requirements"},
                               {"delivery_target": target} if target else None)
    assert seen["paths"] == expected


@pytest.mark.parametrize("target,scoped,expected", [
    ("shippable_gds", True, "input/verification/ic/security_requirements.json"),
    ("ip_hardmacro", True, "input/verification/ip/security_requirements.json"),
    ("ip_hardmacro", False, "input/verification/security_requirements.json"),
    (None, True, "input/verification/security_requirements.json"),
])
def test_route_declaration_is_read_on_its_own_route_only(tmp_path, monkeypatch, target, scoped, expected):
    """A route's own declaration replaces the shared one on that route; the checks name the file read."""
    import json
    verification = tmp_path / "input/verification"
    (verification / "formal/security").mkdir(parents=True)
    (verification / "formal/security/shared.sby").write_text("")
    (tmp_path / "input/docs").mkdir()
    (tmp_path / "input/docs/spec.md").write_text("x\n")
    review = [{"file": "docs/spec.md", "sections": ["Security"]}]

    def declaration(claim):
        return json.dumps({"documents_reviewed": review, "quantitative_targets": [],
                           "qualitative_properties": [{"id": claim, "claim": "c",
                                                       "source": {"file": "docs/spec.md", "section": "Security"},
                                                       "checks": []}]})
    (verification / "security_requirements.json").write_text(declaration("SHARED"))
    if scoped:
        for route in ("ic", "ip"):
            (verification / route).mkdir()
            (verification / route / "security_requirements.json").write_text(declaration(route.upper()))
    monkeypatch.setattr(flow_native_adapters, "formal",
                        lambda project, directory, tool, commands: {"metrics": {}, "detail": "", "native_steps": []})
    result = flow_security.requirements(tmp_path, tmp_path / "work", {"adapter": "security_requirements"},
                                        {"delivery_target": target} if target else None)
    assert result["metrics"]["security_declaration_file"] == expected
    checks = flow_security.declared_checks(tmp_path, metrics=result["metrics"])
    claim = json.loads((tmp_path / expected).read_text())["qualitative_properties"][0]["id"]
    assert [c["property_id"] for c in checks if "property_id" in c] == [claim]
    assert checks[0]["source"]["file"] == expected and checks[0]["applicable"] is False
    # A file name the step did not choose is never read.
    forged = flow_security.declared_checks(tmp_path, metrics={"security_declaration_file": "input/docs/spec.md"})
    assert [c["property_id"] for c in forged if "property_id" in c] == ["SHARED"]


def test_outside_scope_entries_stay_in_the_row_as_not_applicable(tmp_path):
    """An excluded countermeasure is listed NOT_APPLICABLE with its reason and source; an exclusion
    without a readable source stays NOT_MEASURED."""
    import json
    verification = tmp_path / "input/verification"
    verification.mkdir(parents=True)
    (tmp_path / "input/docs").mkdir()
    (tmp_path / "input/docs/scope.md").write_text("x\n")
    (verification / "security_requirements.json").write_text(json.dumps({
        "documents_reviewed": [{"file": "docs/scope.md", "sections": ["Scope"]}], "quantitative_targets": [],
        "qualitative_properties": [{"id": "A", "claim": "c", "source": {"file": "docs/scope.md", "section": "Scope"},
                                    "checks": []}],
        "outside_scope": [{"id": "X.TIED", "reason": "input tied off by the chip scope",
                           "source": {"file": "docs/scope.md", "section": "Scope"}},
                          {"id": "Y.NOSRC", "reason": "no source", "source": {"file": "docs/missing.md"}}]}))
    checks = {c.get("property_id"): c for c in flow_security.declared_checks(tmp_path, metrics={})}
    assert checks["X.TIED"]["applicable"] is False and checks["X.TIED"]["reason"] == "input tied off by the chip scope"
    assert checks["X.TIED"]["metric"] == "security_property:X.TIED"
    assert "applicable" not in checks["Y.NOSRC"] and "one of documents_reviewed" in checks["Y.NOSRC"]["missing"]
