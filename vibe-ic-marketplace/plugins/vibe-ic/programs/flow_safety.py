"""Invoke the existing diagnostic injection producer and read its measurements."""
import json
import re
import time
from types import SimpleNamespace


def plan_declarations(layers):
    """Return explicit safety targets with their design-document pointers."""
    declarations = []
    absent = {'', 'NONE', 'NULL', 'N/A', 'UNKNOWN', 'NOT_APPLICABLE',
              'NOT_DETERMINED', 'NOT_STATED', 'NOT_YET_EXTRACTED', 'NOT_REQUIRED', 'NO', 'FALSE'}
    fields = {
        **dict.fromkeys(('asil', 'asil_target', 'safety_asil', 'target_asil'), 'asil'),
        **dict.fromkeys(('sil', 'sil_target', 'safety_sil', 'target_sil'), 'sil'),
        **dict.fromkeys(('safety_standard', 'safety_standards',
                         'functional_safety_standard', 'functional_safety_standards'), 'standard'),
    }
    for payload, path, prefix in layers:
        scopes = [(payload, prefix)]
        scopes.extend((payload[key], prefix + key + '/')
                      for key in ('functional_safety', 'safety_requirements')
                      if isinstance(payload.get(key), dict))
        for scope, pointer in scopes:
            for key, value in scope.items():
                kind = fields.get(key)
                if scope is not payload and key in ('standard', 'standards'):
                    kind = 'standard'
                if kind is None:
                    continue
                values = list(enumerate(value)) if isinstance(value, list) else [(None, value)]
                for index, item in values:
                    text = str(item).strip().upper() if isinstance(item, (str, int)) and not isinstance(item, bool) else ''
                    if kind == 'standard':
                        valid = isinstance(item, str) and text not in absent
                    else:
                        pattern = r'(?:ASIL[ _-]*)?[ABCD]' if kind == 'asil' else r'(?:SIL[ _-]*)?[1-4]'
                        valid = re.fullmatch(pattern, text)
                    if valid:
                        declarations.append({'kind': kind, 'value': item,
                            'source': path + '#/' + pointer + key +
                                      ('/' + str(index) if index is not None else '')})
    return declarations


def injection(project, directory, tool):
    from flow_native_adapters import Commands
    import _fmeda_mechanisms as mechanisms
    import fmeda_fault_injection_coverage as producer

    manifest = project / mechanisms.MANIFEST
    if not manifest.is_file():
        return Commands(directory).result(detail="No produced FMEDA engineering mechanism input; diagnostic injection is unmeasured.")
    data = json.loads(manifest.read_text())
    options = SimpleNamespace(asil=tool.get("asil", data.get("asil")),
        min_dc=tool.get("min_dc", data.get("min_dc")), max_vectors=tool.get("max_vectors", 64),
        enc_module=None, dec_module=None)
    started = time.perf_counter()
    code, report = producer.run(project, options)
    output = directory / "fmeda_coverage.json"
    canonical = producer._report_path(project, None)
    for path in (output, canonical):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2) + "\n")
    metrics = {}
    rows = report.get("mechanisms", [])
    if len(rows) == 1 and rows[0].get("measured"):
        metrics = {key: rows[0][key] for key in ("injected_faults", "detected_faults",
                   "diagnostic_coverage_pct", "baseline_valid", "per_site_total", "per_site_covered")}
    elif rows:
        metrics["mechanisms"] = rows
    if options.min_dc is None:
        metrics["missing_document_targets"] = ["mechanism_dc_target_pct"]
    metrics["injection_campaign"] = report.get("campaign", {})
    reports = [str(output), str(canonical), *report.get("native_hierarchy", {}).get("reports", [])]
    reports.extend(str(project / row["raw_evidence"]["path"]) for row in rows)
    status = report["verdict"]
    return {"ran": True, "exit_code": code, "metrics": metrics, "reports": reports,
            "tool_seconds": time.perf_counter() - started,

            "native_steps": [{"name": "fmeda_fault_injection_coverage", "ran": True,
                              "exit_code": code, "status": status}],
            "detail": report.get("reason", "") + " Whole required-fault population and diagnostic latency have no native measurement."}


def safety_case(project, directory, tool):
    from flow_native_adapters import Commands
    import fmeda_coverage_check as reader
    import fmeda_fault_injection_coverage as producer

    source = producer._report_path(project, None)
    if not source.is_file():
        return Commands(directory).result(detail="No native FMEDA injection report; diagnostic coverage and DFA are unmeasured.")
    try:
        native = json.loads(source.read_text())
        if not isinstance(native, dict):
            raise ValueError("expected a JSON object")
    except (OSError, ValueError) as exc:
        return Commands(directory).result(reports=[source], detail=f"Unreadable FMEDA injection report: {exc}")
    report = reader.check(native, tool.get("asil"), tool.get("min_dc"), project)
    output = directory / "fmeda_coverage_check.json"
    output.write_text(json.dumps(report, indent=2) + "\n")
    metrics = {key: report[key] for key in ("injected_faults", "detected_faults", "dc_floor_pct",
               "baseline_valid", "mechanisms") if key in report}
    if "recomputed_dc_pct" in report:
        metrics["diagnostic_coverage_pct"] = report["recomputed_dc_pct"]
    status = report["verdict"]
    code = 0 if report["passed"] else 2 if status == "NOT_MEASURED" else 1
    return {"ran": True, "exit_code": code, "metrics": metrics,
            "reports": [str(source), str(output)], "tool_seconds": 0.0,
            "native_steps": [{"name": "fmeda_coverage_check", "ran": True,
                              "exit_code": code, "status": status}],
            "detail": report["reason"] + ". Reads retained native counts without rerunning injection. Diagnostic coverage does not measure redundancy separation or DFA."}
