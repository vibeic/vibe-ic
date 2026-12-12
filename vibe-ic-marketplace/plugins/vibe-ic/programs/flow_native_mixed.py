"""Connect mixed-signal rows to their existing producers."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import time
import vibeic_temp


NATIVE_STEPS = dict(zip((
    "mixed_signal_interface_contract", "pre_layout_mixed_signal_verification", "analog_macro_integration",
    "mixed_signal_power_domains", "substrate_and_supply_coupling", "candidate_mixed_signal_scenarios",
    "complete_top_level_layout_assembly", "final_geometry_mixed_signal_scenarios", "mixed_signal_signoff",
), (f"M{number:02d}" for number in range(1, 10))))

#: The table row that publishes the routed digital layout.
LAYOUT_PRODUCER = "routing_and_cell_filler"


def _declared_inputs(project):
    """Files the design's native mixed-signal contract names explicitly."""
    from _mixed_signal_native import CONTRACT
    try:
        data = json.loads((project / CONTRACT).read_text())
    except (OSError, ValueError):
        return set()
    names = set()
    for section in ("digital", "analog", "si"):
        values = data.get(section) if isinstance(data, dict) else None
        if not isinstance(values, dict):
            continue
        for key in ("netlist", "sdc", "spef", "extra_sources", "dependencies", "liberties"):
            value = values.get(key)
            names.update(item for item in (value if isinstance(value, list) else [value]) if isinstance(item, str))
    return {(project / name).resolve() for name in names}


def _earlier_layout(project):
    """Files of the direct-PnR digital layout (phase3/stage3/pnr) that the
    current result of LAYOUT_PRODUCER does not own. The interface, power-domain,
    LVS and co-simulation steps read that layout on their own; no row of the
    public table writes it (the native chain publishes under reports/native and
    steps/), so a file there is an earlier run's layout, not this run's. A file
    the design's native contract names is a declared input, not a lookup."""
    from flow_native_analog_die import _current_result_owns
    import _path_layout as layout
    pnr = layout.pnr_dir(project)
    files = sorted(path for path in pnr.rglob("*") if path.is_file()) if pnr.is_dir() else []
    declared = _declared_inputs(project) if files else set()
    return [path for path in files if path.resolve() not in declared
            and not _current_result_owns(project, LAYOUT_PRODUCER, path)]


#: The analog rows; the one that packages the hardmacros (phase3/analog/hardmacro/<block>).
HARDMACRO_PRODUCER = "analog_characterized_views"
#: Records the mixed path reads from phase3/analog/<block> (_mixed_signal_current).
BLOCK_RECORDS = ("a7_post_layout.json", "pre_vs_post.json", "topology.json")


def _analog_rel(item):
    """The phase3/analog/... part of a path, wherever the project was mounted (pure)."""
    text = Path(str(item)).as_posix()
    index = text.rfind("phase3/analog/")
    return text[index:].rstrip("/") if index >= 0 else None


def _listed_by(project, rows, path):
    """Whether a current steps/<row>/result.json of one of `rows` names `path` or a
    folder that holds it among its reports or outputs."""
    rel = _analog_rel(path)
    for row in rows:
        try:
            result = json.loads((Path(project) / "steps" / row / "result.json").read_text())
        except (OSError, ValueError):
            continue
        owned = [*(result.get("reports") or []), *(result.get("outputs") or [])] if isinstance(result, dict) else []
        for item in owned:
            item = _analog_rel(item) if isinstance(item, str) else None
            if item and (rel == item or rel.startswith(item + "/")):
                return True
    return False


def _earlier_analog(project):
    """Analog records the mixed path reads (the A8 hardmacro views, and the A7/topology/
    netlist records under phase3/analog/<block>) that no current analog row result
    owns. A record found there that this run's analog rows did not publish is an
    earlier run's (no table row writes a7_post_layout.json or pre_vs_post.json); a
    record the native mixed-signal contract names is a declared input."""
    from flow_native_analog import NATIVE_STEPS as ANALOG_ROWS
    root = Path(project) / "phase3/analog"
    if not root.is_dir():
        return []
    hardmacro = root / "hardmacro"
    candidates = [(path, (HARDMACRO_PRODUCER,)) for path in sorted(hardmacro.rglob("*"))
                  if path.is_file() and path.suffix in (".gds", ".v")] if hardmacro.is_dir() else []
    for block in sorted(path for path in root.iterdir() if path.is_dir() and path != hardmacro):
        names = (*BLOCK_RECORDS, block.name + ".sp")
        candidates += [(block / name, tuple(ANALOG_ROWS)) for name in names if (block / name).is_file()]
    declared = _declared_inputs(Path(project)) if candidates else set()
    return [(path, rows) for path, rows in candidates
            if path.resolve() not in declared and not _listed_by(project, rows, path)]


def _result(name, ran=False, status="NOT_MEASURED", detail="", metrics=None, reports=(), steps=(), elapsed=0):
    code = 1 if status == "FAIL" else 0 if ran else None
    native = list(steps) or [{"name": name, "ran": ran, "exit_code": code,
                               "status": status, "detail": detail}]
    return {"ran": ran, "exit_code": code, "metrics": metrics or {},
            "reports": list(map(str, reports)), "tool_seconds": elapsed,
            "detail": detail, "native_steps": native}


def _top(project, tool, config):
    from flow_config import resolve_rtl_inputs
    top = tool.get("top") or config.get("DESIGN_NAME")
    if top:
        return top
    document = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    if document.is_file():
        data = json.loads(document.read_text())
        top = data.get("top_module") or data.get("fields", {}).get("top_module")
        if top:
            return top
    try:
        _, top, _ = resolve_rtl_inputs(project)
        if top:
            return top
    except FileNotFoundError:
        pass
    from mixed_signal_top_lvs_run import resolve_top
    return resolve_top(project)[0]


def _m01(project, directory):
    import analog_digital_interface_check as audit
    result = audit.run_audit(project)
    report = directory / "mixed_interface.json"
    report.write_text(json.dumps(asdict(result), indent=2) + "\n")
    skipped = result.summary.get("skipped", False)
    detail = ("Interface documentation audit only; no electrical measurement. " +
              (str(result.summary.get("reason")) if skipped else ""))
    return _result("analog_digital_interface_check", True, "NOT_MEASURED", detail,
                   reports=[report])


def _m3(project, directory, top, container):
    import mixed_signal_m3_run as m3
    result = m3.produce(project, top, container)
    steps = []
    for row in result.get("execution", []):
        command = row.get("command") or []
        code = row.get("exit_code")
        started = row.get("started") is not False
        steps.append({"name": Path(command[0]).name if command else "mixed_signal_m3_run",
                      "ran": started, "exit_code": code if started else None,
                      "status": ("FAIL" if code else "PASS") if started else "NOT_MEASURED",
                      "detail": row.get("stage", "") if started else f"{row.get('stage', '')}: tool did not start"})
    reports, metrics, reasons = [], {}, []
    for kind, path in m3.OUTPUTS.items():
        file = project / path
        if not file.is_file():
            reasons.append(f"{kind} report absent")
            continue
        reports.append(file)
        data = json.loads(file.read_text())
        reasons.extend(data.get("blockers", []))
        for scenario in data.get("scenarios", []):
            if scenario.get("reason"):
                reasons.append(str(scenario["reason"]))
            for key, value in scenario.get("metrics", {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    metrics[f"{scenario.get('id', 'scenario')}.{key}"] = value
            for criterion in scenario.get("criteria", []):
                key = criterion.get("native_metric") or criterion.get("metric")
                if not key:
                    continue
                prefix = f"{scenario.get('id', 'scenario')}.{key}"
                for field in ("measured", "min", "max"):
                    value = criterion.get(field)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        metrics[prefix if field == "measured" else f"{prefix}.{field}"] = value
    ran = bool(steps)
    status = result.get("verdict", "NOT_MEASURED")
    status = status if status in ("FAIL", "PASS") and ran else "NOT_MEASURED"
    if status == "PASS" and not result.get("full_design_verified", False):
        status = "NOT_MEASURED"
        reasons.append("Native mixed-signal scenario is bounded; full design verification was not measured")
    if status == "NOT_MEASURED":
        steps.append({"name": "mixed_signal_coverage", "ran": False, "exit_code": None,
                      "status": status, "detail": "; ".join(reasons) or "Mixed-signal coverage not measured"})
    elif status == "FAIL":
        steps.append({"name": "mixed_signal_measurement", "ran": True, "exit_code": 1,
                      "status": "FAIL", "detail": "; ".join(reasons) or "A native scenario or interface measurement failed"})
    return _result("mixed_signal_m3_run", ran, status, "; ".join(reasons), metrics, reports, steps)


def _lvs(project, top, pdk, container):
    import mixed_signal_top_lvs_run as lvs
    resolved_top, ts = lvs.resolve_top(project, top)
    resolved_pdk, ps = lvs.resolve_pdk(project, pdk)
    result = lvs.run(project, resolved_top, container, resolved_pdk, pdk_source=ps, top_source=ts)
    compared = bool(result.get("compared")) or (result.get("verdict") in ("PASS", "FAIL") and bool(result.get("lvs_report")))
    ran = compared or bool(result.get("ran")) or bool(result.get("merge_provenance"))
    status = result.get("verdict") if compared else "NOT_MEASURED"
    status = status if status in ("PASS", "FAIL") else "NOT_MEASURED"
    report = result.get("lvs_report")
    return _result("mixed_signal_top_lvs_run", ran, status, result.get("reason", ""),
                   reports=[project / report] if report else [])


def _power(project, directory, top, container):
    import mixed_signal_power_domain_run as power
    paths, libs = power.inputs(project, top)
    power.power_model(paths["upf"], top)
    power.library_cells(libs)
    script, native = directory / "power_domain.ys", directory / "netlist.json"
    quote = lambda p: json.dumps(str(p))
    script.write_text("\n".join([*[f"read_liberty -lib {quote(p)}" for p in libs],
                                 f"read_verilog {quote(paths['netlist'])}",
                                 f"hierarchy -check -top {top}", f"write_json {quote(native)}"]) + "\n")
    code = power.run_tool(script, directory, container)
    if code:
        return _result("yosys", True, "FAIL", f"Yosys rc={code}", reports=[directory / "yosys.log", script])
    if not native.is_file():
        return _result("yosys", True, "NOT_MEASURED", "Yosys did not produce a netlist", reports=[script])
    try:
        evidence = power.derive(paths, libs, top, power.read_json(native))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        reason = getattr(exc, "rule", "")
        status = "FAIL" if reason in {"MISSING_LEVEL_SHIFTER", "MISSING_ISOLATION_CELL", "UNCONNECTED_PROTECTION_CONTROL"} else "NOT_MEASURED"
        return _result("yosys", True, status, (f"{reason}: " if reason else "") + str(exc), reports=[directory / "yosys.log", script, native])
    report = directory / "power_domain.json"
    report.write_text(json.dumps(evidence, indent=2) + "\n")
    measured = evidence.get("power_domain.json", {})
    metrics = {"examined_cells": measured["examined_cells"]} if "examined_cells" in measured else {}
    return _result("yosys", True, "PASS", "Placed structural protection paths only; no electrical or dynamic signoff.", metrics,
                   [directory / "yosys.log", script, native, report])



def _signoff(project, state):
    """Reuse earlier native results, while disclosing their physical scope."""
    files = {
        "lvs": "complete_top_level_layout_assembly",
        "scenarios": "final_geometry_mixed_signal_scenarios",
        "drc": "final_physical_verification",
        "antenna": "antenna_checks",
        "density": "metal_density_fill",
    }
    counts = {
        "drc": ("magic__drc_error__count", "klayout__drc_error__count"),
        "lvs": ("design__lvs_error__count", "design__lvs_unmatched_device__count",
                "design__lvs_unmatched_net__count", "design__lvs_unmatched_pin__count",
                "klayout__lvs_error__count"),
        "antenna": ("antenna__violating__nets", "antenna__violating__pins", "klayout__antenna_error__count"),
        "density": ("klayout__density_error__count", "magic__density_error__count"),
    }
    state_metrics = getattr(state, "metrics", None)
    if state_metrics is None and isinstance(state, dict):
        state_metrics = state.get("metrics", {})
    state_metrics = state_metrics or {}
    steps, reports, numbers, reasons = [], [], {}, []
    for kind, name in files.items():
        path = project / "steps" / name / "result.json"
        row = {}
        try:
            row = json.loads(path.read_text())
            if not isinstance(row, dict):
                raise ValueError("result is not an object")
        except (OSError, ValueError) as exc:
            row = {}
            reason = f"{kind}: native result absent or unreadable ({path}: {exc})"
            if kind in ("lvs", "scenarios"):
                # A reports/native packet is read only when the producer row's
                # current result owns it; an earlier run's packet is not this run's.
                from flow_native_analog_die import _current_result_owns
                # Legacy worker output is available before publication. If the
                # producer already published an unreadable result, an old
                # worker file beside it cannot stand in for that result.
                worker_roots = [vibeic_temp.current_run()]
                if not path.exists():
                    worker_roots.append(project / "steps")
                raw = sorted([*(path for parent in worker_roots
                                for path in (parent / name).glob("**/mixed_results.json")),
                              *(path for path in (project / "reports/native").glob(f"*/{name}/**/mixed_results.json")
                                if _current_result_owns(project, name, path))],
                             key=lambda item: item.stat().st_mtime_ns, reverse=True)
                expected = "M07" if kind == "lvs" else "M08"
                for candidate in raw:
                    try:
                        packet = json.loads(candidate.read_text())
                        if packet.get("step") != expected:
                            continue
                        value = packet["result"]
                        native = value.get("native_steps", [])
                        status = ("FAIL" if any(item.get("status") == "FAIL" for item in native)
                                  else "NOT_MEASURED" if not value.get("ran") or any(
                                      item.get("status") == "NOT_MEASURED" for item in native)
                                  else "PASS")
                        row = {"status": status, "tool_ran": value.get("ran"),
                               "tool_exit_code": value.get("exit_code"),
                               "native_metrics": value.get("metrics", {}), "detail": value.get("detail", "")}
                        path = candidate
                        break
                    except (OSError, ValueError, KeyError, TypeError):
                        continue
        if row:
            reports.append(path)
            reason = f"{kind}: reused {name}"
        measured = dict(state_metrics)
        measured.update(row.get("native_metrics") or {})
        if kind == "scenarios":
            for key, value in (row.get("native_metrics") or {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    numbers[key] = value
        else:
            for key in counts[kind]:
                value = measured.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    numbers[key] = value
        ran = bool(row.get("tool_ran"))
        status = row.get("status", "NOT_MEASURED") if ran else "NOT_MEASURED"
        if status not in ("PASS", "FAIL"):
            status = "NOT_MEASURED"
        if kind in ("drc", "antenna", "density"):
            status = "NOT_MEASURED"
            reason += "; merged-top " + kind.upper() + " was not measured"
        elif kind == "scenarios" and status == "PASS":
            status = "NOT_MEASURED"
            reason += "; bounded scenarios do not establish full physical mixed-signal coverage"
        elif status == "NOT_MEASURED":
            reason += "; " + (row.get("detail") or "native result not measured")
        if kind in counts and any(key in numbers for key in counts[kind]):
            reason += "; State/source native counts are reported as reused"
        reasons.append(reason)
        steps.append({"name": name, "ran": ran, "exit_code": row.get("tool_exit_code") if ran else None,
                      "status": status, "detail": reason, "reused": bool(row)})
    failed = any(step["status"] == "FAIL" for step in steps)
    ran = any(step["ran"] for step in steps)
    status = "FAIL" if failed else "NOT_MEASURED"
    return _result("mixed_signal_signoff", ran, status, "; ".join(reasons), numbers, reports, steps)

def execute(project, directory, tool, commands, *, state=None, config=None, route=None):
    project, directory, config = Path(project).resolve(), Path(directory).resolve(), config or {}
    directory.mkdir(parents=True, exist_ok=True)
    step = NATIVE_STEPS.get(tool.get("step", ""), "")
    start = time.monotonic()
    try:
        if step == "M01":
            result = _m01(project, directory)
        elif step == "M09":
            result = _signoff(project, state)
        elif step == "M05":
            result = _result("substrate_supply_coupling", detail="M05_SUBSTRATE_SUPPLY_MODEL_UNSUPPORTED_OPEN_DEFAULT: physical substrate and supply coupling extraction model unavailable")
        else:
            top = _top(project, tool, config)
            if not top:
                result = _result(step, detail="Design top is absent from the documents and native configuration")
                result["tool_seconds"] = time.monotonic() - start
                (directory / "mixed_results.json").write_text(json.dumps({"step": step, "result": result}, indent=2) + "\n")
                return result
            container = tool.get("container") or config.get("VIBEIC_EDA_CONTAINER") or "host"
            earlier = _earlier_layout(project)
            analog = _earlier_analog(project) if step in ("M02", "M03", "M06", "M07", "M08") else []
            if earlier:
                result = _result(step, detail=f"The digital layout {earlier[0].parent} is not this run's result of "
                                 f"{LAYOUT_PRODUCER} and is not used.")
            elif analog:
                path, rows = analog[0]
                owner = rows[0] if len(rows) == 1 else "any analog row"
                result = _result(step, detail=f"The analog record {path} is not this run's result of {owner} "
                                 f"and is not used ({len(analog)} such record(s)).")
            elif step in ("M02", "M06", "M08"):
                result = _m3(project, directory, top, container)
            elif step in ("M03", "M07"):
                result = _lvs(project, top, tool.get("pdk") or config.get("PDK"), container)
            elif step == "M04":
                result = _power(project, directory, top, container)
            else:
                result = _result(step, detail=f"Unknown mixed-signal step {step}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        rule = getattr(exc, "rule", "")
        result = _result(step, detail=(f"{rule}: " if rule else "") + str(exc))
    result["tool_seconds"] = time.monotonic() - start
    (directory / "mixed_results.json").write_text(json.dumps({"step": step, "result": result}, indent=2) + "\n")
    return result
