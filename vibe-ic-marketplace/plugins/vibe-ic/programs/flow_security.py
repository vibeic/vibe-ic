"""Run supplied security property decks through the existing native formal adapter.

Decks are read from the design input (input/verification/formal/...) and from the
project's own formal folder. A deck names its sources relative to its own folder,
which is where SymbiYosys is started.
"""
import json
from collections import Counter
from pathlib import Path
from urllib.parse import quote
import xml.etree.ElementTree as ET


DECLARATIONS = "input/verification/security_requirements.json"
ROUTE_DECLARATIONS = {target: f"input/verification/{target}/security_requirements.json" for target in ("ic", "ip")}
TARGET_CHECK = {"metric": "security_metric_targets", "operator": "within_declared_bounds",
    "limit": None, "when": "requires_security",
    "source": {"file": "flow/flow109.json", "line": 5012},
    "limit_from": {"kind": "design_or_pdk", "metric": "security_metric_targets"}}


def _json(path):
    try:
        value = json.loads(Path(path).read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _source_exists(project, source):
    if not isinstance(source, dict) or not isinstance(source.get("file"), str) or not source["file"]:
        return False
    root = project / "input"
    path = root / source["file"]
    return path.resolve().is_relative_to(root.resolve()) and path.is_file()


def _reviewed(project, declaration):
    documents = declaration.get("documents_reviewed")
    return (isinstance(documents, list) and bool(documents) and all(
        _source_exists(project, item) and isinstance(item.get("sections"), list)
        and bool(item["sections"]) and all(isinstance(section, str) and section.strip()
                                          for section in item["sections"])
        for item in documents))


def _property_check(reference, native_steps):
    kind = reference.get("kind")
    matches = [step for step in native_steps if step.get("deck") == reference.get("deck")
        and step.get("task") == reference.get("task")
        and step.get("mode") == ("prove" if kind == "assert" else "cover")]
    result = {**reference, "status": "NOT_MEASURED"}
    if kind not in {"assert", "cover"} or not reference.get("property") or len(matches) != 1:
        return result
    step = matches[0]
    status_path = Path(step.get("status_file") or "")
    words = status_path.read_text().split() if status_path.is_file() else []
    status = words[0] if words else ""
    result.update(native_status=status, status_file=str(status_path), model=step.get("model"))
    if status not in {"PASS", "FAIL"} or step.get("status") not in {"PASS", "FAIL"}:
        return result
    if kind == "assert":
        cells = [cell for module in _json(step.get("model")).get("modules", {}).values()
                 for name, cell in module.get("cells", {}).items()
                 if name == reference["property"] and (cell["type"] == "$assert"
                     or cell["type"] == "$check" and cell.get("parameters", {}).get("FLAVOR") == "assert")]
        if len(cells) == 1 and status == "PASS" and step["status"] == "PASS":
            result["status"] = "PASS"
        elif len(cells) == 1 and status == "FAIL" and step["status"] == "FAIL":
            xml = Path(step.get("property_xml") or "")
            try:
                cases = [case for case in ET.parse(xml).getroot().iter("testcase")
                         if case.get("type") == "ASSERT" and case.get("id") == reference["property"]]
            except (OSError, ET.ParseError):
                return result
            if len(cases) == 1:
                case = cases[0]
                trace = case.get("tracefile")
                if (case.find("failure") is not None and case.find("skipped") is None
                        and case.find("error") is None and trace and (xml.parent / trace).is_file()):
                    result.update(status="FAIL", property_xml=str(xml), trace=str(xml.parent / trace))
        return result
    xml = Path(step.get("property_xml") or "")
    try:
        cases = [case for case in ET.parse(xml).getroot().iter("testcase")
                 if case.get("type") == "COVER" and case.get("id") == reference["property"]]
    except (OSError, ET.ParseError):
        return result
    result["property_xml"] = str(xml)
    if len(cases) != 1:
        return result
    case = cases[0]
    if case.find("failure") is not None:
        result["status"] = "FAIL"
    elif (case.find("skipped") is None and case.find("error") is None
          and case.get("tracefile") and (xml.parent / case.get("tracefile")).is_file()):
        result.update(status="PASS", trace=str(xml.parent / case.get("tracefile")))
    return result


def _claim_metric(identifier):
    return "security_property:" + quote(str(identifier), safe="")


def declaration_file(project, route=None):
    """The delivery route's own declaration (input/verification/<ic|ip>/) when
    the design ships one, else the shared one: a route's integration (an IC chip
    scope, the hard macro's full interface) can claim different properties."""
    scoped = ROUTE_DECLARATIONS.get(route_target(route))
    return scoped if scoped and (Path(project) / scoped).is_file() else DECLARATIONS


def declared_checks(project, *, config=None, metrics=None):
    """Apply declared bounds and retain each claimed qualitative property by name."""
    from flow_engine import document_value

    project, metrics = Path(project), metrics if metrics is not None else {}
    # The file the security step read for this route (requirements()).
    declared = metrics.get("security_declaration_file")
    declared = declared if declared in ROUTE_DECLARATIONS.values() else DECLARATIONS
    declaration = _json(project / declared)
    targets = declaration.get("quantitative_targets")
    claims = declaration.get("qualitative_properties")
    claims = claims if isinstance(claims, list) else []
    reviewed = _reviewed(project, declaration)
    existing = document_value(project, TARGET_CHECK["limit_from"])
    configured = (config or {}).get("security_metric_targets")
    original = dict(TARGET_CHECK)
    if existing is None and configured is not None:
        original["limit"] = configured
    if reviewed and targets == [] and claims and existing is None and configured is None:
        checks = [{**TARGET_CHECK, "applicable": False,
            "documents_reviewed": declaration["documents_reviewed"],
            "no_quantitative_security_target_declared": True,
            "source": {"file": declared, "field": "quantitative_targets"},
            "reason": "The reviewed design documents declare no quantitative security target."}]
    elif reviewed and isinstance(targets, list) and targets:
        checks = []
        for target in targets:
            target = target if isinstance(target, dict) else {}
            cited = (target.get("metric") and _source_exists(project, target.get("source"))
                     and target["source"].get("section"))
            checks.append({"metric": target.get("metric") or "security_metric_targets",
                "operator": "within_declared_bounds", "when": "requires_security",
                "limit": {key: target[key] for key in ("min", "max", "min_exclusive", "max_exclusive")
                          if key in target} if cited else None,
                "unit": target.get("unit"), "source": target.get("source"),
                "documents_reviewed": declaration["documents_reviewed"],
                "missing": "A quantitative security target needs its native measurement and cited original bounds."})
        if existing is not None or configured is not None:
            checks.insert(0, original)
    else:
        checks = [original]
    # A countermeasure the declaration places outside this route's scope stays in the row, NOT_APPLICABLE
    # with its reason and source; the source must be a reviewed document and one of its reviewed sections,
    # otherwise (or without a reason) the entry stays NOT_MEASURED.
    excluded = declaration.get("outside_scope")
    for item in excluded if isinstance(excluded, list) else []:
        item = item if isinstance(item, dict) else {}
        check = {"metric": _claim_metric(item.get("id", "?")), "operator": "==", "limit": 0,
                 "when": "requires_security", "property_id": item.get("id"), "reason": item.get("reason"),
                 "source": item.get("source")}
        source = item.get("source") if isinstance(item.get("source"), dict) else {}
        cited = [doc for doc in (declaration["documents_reviewed"] if reviewed else [])
                 if doc.get("file") == source.get("file") and source.get("section") in doc["sections"]]
        if item.get("id") and item.get("reason") and _source_exists(project, source) and cited:
            check["applicable"] = False
        else:
            check["missing"] = ("An exclusion needs an id, a reason and a cited source that is one of "
                                "documents_reviewed, with one of its reviewed sections.")
        checks.append(check)
    if not claims:
        return checks
    evidence = metrics.get("security_property_checks", {})
    identifiers = Counter(str(claim.get("id")) for claim in claims if isinstance(claim, dict))
    for index, claim in enumerate(claims):
        if not isinstance(claim, dict):
            claim = {"id": str(index), "unmeasured_reason": "Malformed qualitative property declaration."}
        identifier = claim.get("id", str(index))
        check = {"metric": _claim_metric(identifier), "operator": "==", "limit": 0, "when": "requires_security",
            "property_id": identifier, "claim": claim.get("claim"), "source": claim.get("source"),
            "checks": claim.get("checks", []), "native_checks": evidence.get(str(identifier), [])}
        if identifiers[str(identifier)] > 1:
            check["native_checks"] = []
            check["missing"] = "Duplicate qualitative property identifier " + str(identifier)
        elif claim.get("unmeasured_reason"):
            check["missing"] = claim["unmeasured_reason"]
        else:
            check["missing"] = "No complete native proof and cover evidence for " + str(identifier)
        checks.append(check)
    return checks


def route_target(route):
    """'ic' or 'ip' for a delivery route (the signoff-input route mapping), else None."""
    target = (route or {}).get("delivery_target")
    return "ic" if target in {"gds", "shippable_gds", "foundry_handoff"} else (
        "ip" if target == "ip_hardmacro" else None)


def requirements(project, directory, tool, route=None):
    from flow_native_adapters import Commands, formal

    commands = Commands(directory)
    implemented = tool.get("adapter") == "implemented_security"
    root = "phase3/stage3/formal/security" if implemented else "phase2/stage1/formal/security"
    shipped = "input/verification/formal/" + ("implemented_security" if implemented else "security")
    paths = [Path(path) if Path(path).is_absolute() else project / path
             for path in tool.get("properties", [])]
    if not paths:
        # Decks shared by both routes, then the decks of this delivery route only
        # (<shipped>/ic or <shipped>/ip): a route's own integration (an IC chip
        # wrapper, the hard macro's full interface) is verified on that route.
        target = route_target(route)
        paths = (sorted((project / shipped).glob("*.sby"))
                 + (sorted((project / shipped / target).glob("*.sby")) if target else [])
                 + sorted((project / root).glob("*.sby")))
    if not paths:
        return commands.result(detail=f"No security property .sby decks in {shipped} or {root}; a generic reset proof does not measure security.")
    result = formal(project, directory, {**tool, "properties": paths, "x_after_reset": False}, commands)
    failures = result.get("metrics", {}).get("unproved_required_properties")
    if failures is not None:
        metric = "scan_debug_access_violations" if implemented else "security_counterexample_failures"
        result["metrics"][metric] = failures
    if not implemented:
        declared = declaration_file(project, route)
        result["metrics"]["security_declaration_file"] = declared
        declaration = _json(project / declared)
        evidence = {}
        claims = declaration.get("qualitative_properties")
        claims = claims if isinstance(claims, list) else []
        identifiers = Counter(str(claim.get("id")) for claim in claims if isinstance(claim, dict))
        for claim in claims:
            if not isinstance(claim, dict) or not claim.get("id"):
                continue
            if identifiers[str(claim["id"])] > 1:
                result["metrics"][_claim_metric(claim["id"])] = None
                continue
            references = claim.get("checks")
            references = references if isinstance(references, list) else []
            checks = [_property_check(reference, result.get("native_steps", []))
                      for reference in references if isinstance(reference, dict)]
            evidence[str(claim["id"])] = checks
            statuses = [check["status"] for check in checks]
            complete = (checks and len(checks) == len(references)
                        and not claim.get("unmeasured_reason") and _source_exists(project, claim.get("source"))
                        and claim.get("source", {}).get("section") and claim.get("claim"))
            value = 1 if "FAIL" in statuses else 0 if complete and all(s == "PASS" for s in statuses) else None
            result["metrics"][_claim_metric(claim["id"])] = value
        result["metrics"]["security_property_checks"] = evidence
    result["detail"] += " Security scope is the supplied property decks; quantitative and physical security targets need their own native measurements."
    return result
