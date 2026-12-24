"""Describe measured evidence without changing native row verdicts or flow selection."""
from __future__ import annotations

import argparse
import fnmatch
import html
import json
from pathlib import Path


def bound_files(project, paths):
    """Hash the files a native result names, using project-relative identities."""
    from rtl_provenance import sha256_file

    project = Path(project).resolve()
    result = {}
    for value in paths:
        path = project / value
        relative = path.resolve().relative_to(project).as_posix()
        if not path.is_file():
            raise ValueError(f"native evidence is not a file: {relative}")
        result[relative] = sha256_file(path)
    return result


def capture_report_bindings(project, paths, execution):
    """Capture native report bytes before their owned execution is published.

    The destination is determined by this actual Execution, not a report's
    claimed path or an arbitrary external file. Compute the exact permitted
    JSON/TCL relocation. No later hash alone can authorize a native result.
    """
    import hashlib
    import vibeic_temp
    from rtl_provenance import sha256_file

    project = Path(project).resolve()
    if execution is None:
        raw = bound_files(project, paths)
        return raw, raw, None
    source_root = execution.run.resolve()
    destination = (execution.destination / execution.run.name).resolve()
    if not destination.is_relative_to(project / "reports/native"):
        raise ValueError("native publication is not in the project")
    mapping = {str(execution.run): str(destination),
               str(source_root): str(destination)}
    # This is the same authorized mapping Execution._publish constructs for
    # explicitly registered scratch outputs; unknown/future mappings cannot
    # grant evidence because the final byte checks below must still match.
    for path in list(vibeic_temp._outputs):
        if path.is_file() and path.resolve().is_relative_to(execution.tmp.resolve()):
            rel = path.resolve().relative_to(execution.tmp.resolve())
            target = destination / "scratch" / rel
            mapping.update({str(path): str(target), str(path.resolve()): str(target),
                            str(execution.tmp / rel): str(target)})
    if execution.keep:
        mapping.update({str(execution.tmp): str(destination / "scratch"),
                        str(execution.tmp.resolve()): str(destination / "scratch")})
    final, original, custody = {}, {}, {}
    for value in paths:
        path = project / value
        resolved = path.resolve()
        if not path.is_file() or path.is_symlink():
            raise ValueError("native evidence is not a regular file")
        owned = resolved.is_relative_to(source_root)
        if owned:
            target = destination / resolved.relative_to(source_root)
        elif resolved.is_relative_to(project):
            target = resolved
        else:
            raise ValueError("native evidence is outside project and owned execution")
        key = target.relative_to(project).as_posix()
        suffix = resolved.suffix.casefold()
        # Hash and parse the identical captured bytes for relocatable text.
        # Binary/log reports can use the streaming hash without loading them.
        captured = resolved.read_bytes() if suffix in {".json", ".tcl"} else None
        initial = (hashlib.sha256(captured).hexdigest() if captured is not None
                   else sha256_file(resolved))
        expected = initial
        if suffix == ".json":
            try:
                before = json.loads(captured.decode("utf-8"))
            except (ValueError, UnicodeError):
                before = None
            if before is not None:
                after = vibeic_temp.relocate(before, mapping)
                if after != before:
                    # Execution._publish rewrites JSON inside the published
                    # run first; relocate_project rewrites project JSON.
                    raw = (json.dumps(after, indent=2, ensure_ascii=owned) + "\n").encode()
                    expected = hashlib.sha256(raw).hexdigest()
        elif suffix == ".tcl":
            try:
                before = captured.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            except UnicodeDecodeError:
                before = None
            if before is not None:
                after = vibeic_temp.relocate(before, mapping)
                if after != before:
                    expected = hashlib.sha256(after.encode()).hexdigest()
        if key in final and (final[key] != expected or original[key] != initial):
            raise ValueError("conflicting native report publication identity")
        final[key], original[key] = expected, initial
        custody[key] = {"source_sha256": initial, "published_sha256": expected,
                        "source_scope": "owned_execution" if owned else "project"}
    return final, original, custody


def validate_report_publication(project, rows):
    """Refuse stale/changed output publication; preserve original native verdict."""
    project = Path(project).resolve()
    failures = []
    for row in rows:
        gate = row.get("gate_evidence") or {}
        custody = gate.get("report_publication")
        if custody is None:
            continue
        try:
            references = {(project / p).resolve().relative_to(project).as_posix()
                          for p in row["reports"]}
            expected = gate["reports"]
            if (references != expected.keys() or expected.keys() != custody.keys()
                    or bound_files(project, row["reports"]) != expected
                    or any(custody[key]["published_sha256"] != expected[key] for key in expected)):
                raise ValueError("published reports differ from captured bytes")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            failures.append((row["name"], str(exc)))
    return failures


def rtl_inputs(project):
    """Bind the RTL tree including headers and memories used by native tools."""
    project = Path(project).resolve()
    return bound_files(project, (p for p in (project / "phase2/stage1/rtl").rglob("*")
                                 if p.is_file()))


GROUPS = ("measured_within_limit", "observed_only", "reused_another_step_report", "not_measured")
MILESTONES = ("prototype", "shuttle", "volume")


def diagnostic_path(path):
    path = Path(path)
    return ".flow-diagnostics" in path.parts or ".flow-diagnostics" in path.resolve().parts


def diagnostic_row(row):
    return "evidence_class" in row or "upstream_known_fails" in row or "known_fail" in row


def diagnostic_report(report):
    rows = report.get("steps")
    return "evidence_class" in report or isinstance(rows, list) and any(
        isinstance(row, dict) and diagnostic_row(row) for row in rows
    )


def acceptance_status(row, *, diagnostic=False):
    status = row.get("status", "NOT_MEASURED")
    if diagnostic or diagnostic_row(row):
        return "FAIL" if status == "FAIL" else "NOT_MEASURED"
    return status


def diagnostic_rows(report):
    rows = report.get("steps")
    return [{**row, "status": acceptance_status(row, diagnostic=True)}
            for row in rows if isinstance(row, dict) and row.get("name")] if isinstance(rows, list) else []


def row_evidence(result, definition=None, *, diagnostic=False):
    diagnostic = diagnostic or diagnostic_row(result)
    kind = result.get("tool_kind")
    if not kind and definition:
        kind = definition.get("tool", {}).get("kind")
    checks = [item for item in result.get("metrics", [])
              if item.get("status") not in {"OBSERVED", "NOT_APPLICABLE"}]
    ignored = []
    if definition is not None:
        retained = []
        for check in checks:
            # Declared targets retain their recorded bounds. Literal checks must
            # still exist in the current table before a historical replay calls them limits.
            declared = check.get("declared_limit_from") or check.get("limit_from") or check.get("limit_config")
            current = any(fnmatch.fnmatchcase(check["metric"], item["metric"])
                          and check.get("operator") == item.get("operator")
                          and (item.get("limit") == check.get("limit") or item.get("required_from")
                               or item.get("limit_from") or item.get("limit_config"))
                          for item in definition.get("checks", []))
            (retained if declared or current else ignored).append(check)
        checks = retained
    native_status = result.get("native_result", {}).get("status", result.get("status", "NOT_MEASURED"))
    if diagnostic or not result.get("tool_ran") or native_status == "NOT_MEASURED" or any(
            item.get("status") == "NOT_MEASURED" for item in checks):
        group = "not_measured"
    elif kind in {"native_report", "aggregate"}:
        group = "reused_another_step_report"
    elif native_status == "FAIL" or any(item.get("status") == "FAIL" for item in checks):
        group = None
    elif checks and all(item.get("status") == "PASS" for item in checks):
        group = "measured_within_limit"
    else:
        group = "observed_only"
    qualification = native_qualification(result)
    missing = [item["metric"] for item in checks if item.get("status") == "NOT_MEASURED"]
    missing += [item["metric"] for item in result.get("observations", [])
                if item.get("status") == "NOT_MEASURED"]
    return {"name": result["name"], "title": result.get("title", result["name"]),
            "milestone": (definition or {}).get("milestone"),
            "milestone_reference": (definition or {}).get("milestone_reference"),
            "group": group, "native_status": native_status,
            "acceptance_status": acceptance_status(result, diagnostic=diagnostic),
            **({"evidence_class": "diagnostic"} if diagnostic else {}),
            "waived_findings": 0 if diagnostic else result.get("waived_findings", 0),
            "approved_waivers": [] if diagnostic else result.get("approved_waivers", []),
            "tool_ran": bool(result.get("tool_ran")), "tool_kind": kind,
            "reused_from": result.get("reused_from") or result.get("review_from")
                           or ((definition or {}).get("tool", {}).get("from") if kind == "native_report"
                               else "selected prior results" if kind == "aggregate" else None),
            "unmeasured_subchecks": missing,
            **({"native_qualification": qualification} if qualification else {}),
            "retained_checks": checks,
            "historical_checks_not_in_current_table": ignored}


def native_qualification(result):
    """What a native PASS rests on when it is not a proof: Step 70 cases passed through standard B rest on the owner's
    declared guard bands over a calibrated method; the row says so, with the guard values."""
    metrics = result.get("native_metrics") or {}
    count = metrics.get("glitch__standard_b__pass__count")
    if not count:
        return None
    prefix = "glitch__standard_b__guard__"
    guards = ", ".join(f"{name[len(prefix):]}={metrics[name]:g}" for name in sorted(metrics) if name.startswith(prefix))
    return (f"{count} case(s) PASS through standard B: resting on declared guard bands over a calibrated method, "
            f"not on a proof ({guards or 'guards not recorded'})")


def evidence_summary(report, table=None):
    definitions = {item["name"]: item for item in (table or {}).get("steps", [])}
    diagnostic = diagnostic_report(report)
    observed = diagnostic_rows(report) if diagnostic else report.get("steps", [])
    results = {item["name"]: item for item in observed}
    if diagnostic:
        for item in observed:
            if item["status"] == "FAIL":
                results[item["name"]] = item
    names = list(dict.fromkeys([*report.get("selected_names", []), *results]))
    rows = [row_evidence(results.get(name, {"name": name}), definitions.get(name),
                         diagnostic=diagnostic) for name in names]
    return {"counts": {group: sum(row["group"] == group for row in rows) for group in GROUPS},
            "native_failures": [row["name"] for row in rows if row["native_status"] == "FAIL"],
            "measured_outside_limit": [row["name"] for row in rows
                                       if any(item.get("status") == "FAIL" for item in row["retained_checks"])],
            "rows": rows,
            "basis": "Captured native verdicts; literal checks absent from the supplied table are diagnostic only. No native result is regraded. Aliases and aggregates reuse reports, not independent measurements. Native FAIL is reported separately and can overlap an alias count."}


def milestone_readiness(report, table, predicate):
    definitions = table.get("steps", [])
    results = {item["name"]: item for item in report.get("steps", [])}
    applicable, unknown = [], []
    for item in definitions:
        try:
            selected = predicate(item["when"], report.get("features", {}))
        except KeyError:
            unknown.append(item)
            continue
        if selected:
            applicable.append(item)
    stages = {}
    diagnostic = diagnostic_report(report)
    for index, stage in enumerate(MILESTONES):
        required = [item for item in applicable if item.get("milestone") in MILESTONES[:index + 1]]
        rows = [row_evidence(results.get(item["name"], {"name": item["name"]}), item,
                             diagnostic=diagnostic) for item in required]
        unknown_scope = [item["name"] for item in unknown
                         if item.get("milestone") in MILESTONES[:index + 1]
                         or item.get("milestone") not in MILESTONES]
        missing_tags = [item["name"] for item in applicable if item.get("milestone") not in MILESTONES]
        missing = [row["name"] for row in rows if row["group"] == "not_measured"]
        subchecks = {row["name"]: row["unmeasured_subchecks"] for row in rows if row["unmeasured_subchecks"]}
        failures = [row["name"] for row in rows if row["native_status"] == "FAIL"]
        unwaived = [row['name'] for row in rows if row['native_status'] == 'FAIL'
                    and row['acceptance_status'] != 'PASS_WITH_WAIVERS']
        from signoff_waivers import written_acknowledged
        acknowledgements_missing = [dict(step=row['name'], waiver=entry) for row in rows
                                    for entry in row['approved_waivers'] if not written_acknowledged(entry)] if stage == 'volume' else []
        incomplete = bool(diagnostic or missing or unknown_scope or missing_tags or acknowledgements_missing)
        stages[stage] = {"measurement_status": "INCOMPLETE" if incomplete else "COMPLETE",
                         "readiness_status": "INCOMPLETE" if incomplete or unwaived else "READY_WITH_WAIVERS"
                                             if any(row['waived_findings'] for row in rows) else "READY",
                         "unwaived_failures": unwaived,
                         "waivers_without_written_acknowledgement": acknowledgements_missing,
                         "required_rows": [item["name"] for item in required],
                         "not_measured": missing, "unmeasured_subchecks": subchecks,
                         "native_failures": failures, "unknown_applicability": unknown_scope,
                         "acceptance": "Native results remain visible. Owner-approved location-bound waivers permit shuttle readiness. Volume additionally needs foundry or IP-vendor written acknowledgement for every waiver.",
                         "missing_milestone_tags": missing_tags,
                         "counts": {group: sum(row["group"] == group for row in rows) for group in GROUPS}}
    return {"scope": "Cumulative row readiness with owner-approved waivers. Not foundry acceptance, silicon qualification or permission to ship.",
            "milestones": stages}


def implementation_decisions(report):
    """(feature, text) for each feature the flow decided by a recorded implementation decision
    (a choice the design documents did not declare), from the report's structured
    ``implementation_decisions`` record {feature: {status, source, reason}}, so the
    report discloses it whatever the prose of the feature source says."""
    found = []
    for name, record in sorted((report.get("implementation_decisions") or {}).items()):
        if isinstance(record, dict):
            found.append((name, f"{record.get('status', 'applied')} - {record.get('source')}: {record.get('reason')}"))
    return found


def _small_delay_observations(report):
    from sdd_report import descriptions

    for row in report.get("steps", []):
        if row.get("name") == "small_delay_defect_atpg" and row.get("tool_ran"):
            yield from descriptions(row.get("native_metrics") or {})


def publishing_text(report, table=None):
    summary = evidence_summary(report, table) if diagnostic_report(report) else report["evidence_summary"]
    title = "Diagnostic flow evidence" if diagnostic_report(report) else "Flow evidence"
    lines = [title, "", *[f"{group.replace('_', '-')}: {summary['counts'][group]}" for group in GROUPS],
             f"Native FAIL: {len(summary['native_failures'])}", "", summary["basis"], ""]
    lines += [f"Implementation decision ({name}): {source}" for name, source in implementation_decisions(report)]
    lines += [""] if implementation_decisions(report) else []
    readiness = report.get("milestone_readiness", {})
    for stage in ("shuttle", "volume"):
        row = readiness.get("milestones", {}).get(stage)
        if row:
            lines += [f"{stage.capitalize()} row measurement readiness: {row['measurement_status']}",
                      f"{stage.capitalize()} readiness with owner waivers: {row['readiness_status']}",
                      f"Not measured: {', '.join(row['not_measured']) or 'none'}",
                      f"Native FAIL: {', '.join(row['native_failures']) or 'none'}",
                      "Unmeasured subchecks: " + json.dumps(row["unmeasured_subchecks"], ensure_ascii=False), ""]
    lines += [readiness.get("scope", "Milestone scope not supplied."), "",
              "| Row | Evidence | Native status | Acceptance status | Waived findings | Unmeasured subchecks |", "| --- | --- | --- | --- | --- | --- |"]
    for row in summary["rows"]:
        native = row['native_status'] + (f" ({row['native_qualification']})" if row.get('native_qualification') else "")
        lines.append(f"| {row['name']} | {row['group'] or 'measured failure'} | {native} | {row['acceptance_status']} | {row['waived_findings']} | {', '.join(row['unmeasured_subchecks'])} |")
    sdd = list(_small_delay_observations(report))
    if sdd:
        lines.extend(["", "Small-delay-defect ATPG observations", "", *[f"- {item}" for item in sdd]])
    return "\n".join(lines) + "\n"


def publishing_html(report, table=None):
    esc = html.escape
    summary = evidence_summary(report, table) if diagnostic_report(report) else report["evidence_summary"]
    parts = ['<section class="flow-evidence">']
    if diagnostic_report(report):
        parts.append('<p>Diagnostic flow evidence</p>')
    parts.append('<dl>')
    for group in GROUPS:
        parts.append(f'<dt>{esc(group.replace("_", "-"))}</dt><dd>{summary["counts"][group]}</dd>')
    parts.append(f'</dl><p>Native FAIL: {len(summary["native_failures"])}</p>')
    parts.append(f'<p>{esc(summary["basis"])}</p>')
    for name, source in implementation_decisions(report):
        parts.append(f'<p>Implementation decision ({esc(name)}): {esc(source)}</p>')
    readiness = report.get("milestone_readiness", {})
    for stage in ("shuttle", "volume"):
        value = readiness.get("milestones", {}).get(stage)
        if value:
            parts.append(f'<p>{stage.capitalize()} row measurement readiness: {esc(value["measurement_status"])}. '
                         f'Owner-waiver readiness: {esc(value["readiness_status"])}. '
                         f'Unmeasured rows: {esc(", ".join(value["not_measured"]) or "none")}. '
                         f'Native FAIL: {esc(", ".join(value["native_failures"]) or "none")}.</p>')
    parts.append(f'<p>{esc(readiness.get("scope", "Milestone scope not supplied."))}</p>')
    parts.append('<details><summary>Row evidence and milestone sources</summary><table><thead><tr>'
                 '<th>Row</th><th>Evidence</th><th>Native status</th><th>Acceptance status</th><th>Waived findings</th><th>Measure before</th>'
                 '<th>Unmeasured subchecks</th></tr></thead><tbody>')
    for row in summary["rows"]:
        reference = row.get("milestone_reference") or {}
        milestone = esc(row.get("milestone") or "not reported")
        if reference.get("url", "").startswith("https://"):
            milestone = f'<a href="{esc(reference["url"], quote=True)}">{milestone}</a>'
        parts.append('<tr>' + ''.join(f'<td>{esc(str(value))}</td>' for value in
                     (row["title"], row["group"] or "measured failure",
                      row["native_status"] + (f" ({row['native_qualification']})" if row.get("native_qualification") else ""),
                      row['acceptance_status'], row['waived_findings']))
                     + f'<td>{milestone}</td><td>{esc(", ".join(row["unmeasured_subchecks"]))}</td></tr>')
    parts.append('</tbody></table></details>')
    sdd = list(_small_delay_observations(report))
    if sdd:
        parts.append('<details><summary>Small-delay-defect ATPG observations</summary><ul>')
        parts.extend(f'<li>{esc(item)}</li>' for item in sdd)
        parts.append('</ul></details>')
    parts.append('</section>')
    return "\n".join(parts) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--table", type=Path)
    parser.add_argument("--format", choices=("json", "markdown", "html"), default="json")
    args = parser.parse_args()
    import flow_engine
    table = json.loads((args.table or flow_engine.TABLE).read_text())
    report = json.loads(args.report.read_text())
    if diagnostic_path(args.report) or diagnostic_report(report):
        rows = diagnostic_rows(report)
        failed = sum(row["status"] == "FAIL" for row in rows)
        report.update(steps=rows, run=len(rows), fail=failed, not_measured=len(rows) - failed,
                      evidence_class="diagnostic", **{"pass": 0, "pass_with_waivers": 0})
    report["evidence_summary"] = evidence_summary(report, table)
    report["milestone_readiness"] = milestone_readiness(report, table, flow_engine.predicate)
    if args.format == "json":
        print(json.dumps(report, indent=2))
    elif args.format == "markdown":
        print(publishing_text(report, table), end="")
    else:
        print(publishing_html(report, table), end="")


if __name__ == "__main__":
    main()
