"""Measure a native Level 3 baseline for the design adopted by Level 2."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import time

from flow_config import build_native_config, _load
from flow_ppa_autotuner import DEFAULT_SAMPLES
from flow_engine import TABLE, write_json
from flow_ppa_comparison import compare_fields, trial_fields
from flow_ppa_handoff import prepare_import, measure_import
from flow_ppa_objective import compare_native, final_violation_metrics, numeric, objective_weights
from flow_ppa_record import run_record, trial_record
from librelane_contract import Refusal


def command(argv, log, *, cwd=None, env=None):
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with log.open("w") as stream:
        completed = subprocess.run(argv, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT)
    return {"argv": list(map(str, argv)), "exit_code": completed.returncode,
            "log": str(log), "wall_seconds": time.monotonic() - started}


def copy_project(source, destination):
    source, destination = Path(source), Path(destination)
    shutil.copytree(source, destination, ignore=lambda path, names: {
        name for name in names if Path(path) == source and
        name in {"steps", "reports", "work", "runs", ".git"}})
    for authored in source.glob("work/flow/children/*/phase2"):
        shutil.copytree(authored, destination / authored.relative_to(source))
    for config in source.glob("work/flow/children/*/work/flow/native_overrides.json"):
        target = destination / config.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(config, target)
    origin = source / "work/flow/macro_power_source.json"
    if origin.is_file():
        target = destination / origin.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origin, target)


def librelane_search(project, output, config, *, cpus, flow_kind="Classic"):
    """Hand the native minimum-area strategy to the route's native flow."""
    from librelane.common import slugify
    from flow_ppa_variants import pinned_settings

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    configuration = output / "config.json"
    write_json(configuration, config)
    base = ["librelane", "--manual-pdk", "--pdk-root", os.environ["PDK_ROOT"],
            "--pdk", config["PDK"], "--jobs", str(cpus), "--hide-progress-bar",
            "--design-dir", str(output)]
    exploration = command([*base, "--flow", "SynthesisExploration", "--run-tag", "exploration",
                           str(configuration)], output / "exploration.log")
    report = {"backend": "librelane", "flow": flow_kind, "commands": [exploration], "strategies": [],
              "state": "FAILED", "source": None}
    for path in sorted((output / "runs/exploration").rglob("state_out.json")):
        strategy = next((name for name in [*[f"AREA {i}" for i in range(4)],
                                            *[f"DELAY {i}" for i in range(5)]]
                         if path.parent.name.endswith(slugify("sta-" + name))), None)
        metrics = _load(path).get("metrics", {})
        if strategy and metrics.get("design__instance__area") is not None:
            report["strategies"].append({"strategy": strategy,
                "area": metrics["design__instance__area"], "state": str(path)})
    if exploration["exit_code"] or not report["strategies"]:
        return report
    strategies = report["strategies"]
    if "SYNTH_STRATEGY" in pinned_settings(Path(project)):
        strategies = [row for row in strategies if row["strategy"] == config.get("SYNTH_STRATEGY")]
    winner = min(strategies, key=lambda row: row["area"], default=None)
    if winner is None:
        return {**report, "state": "NOT_MEASURED", "reason": "No native strategy matches the document pin"}
    report.update(selected_strategy=winner["strategy"],
                  selection_basis="Native minimum area highlighted by SynthesisExploration (Optimizing's strategy rule)")
    tag = flow_kind.lower()
    implementation = command([*base, "--flow", flow_kind, "--run-tag", tag, "--override-config",
                       "SYNTH_STRATEGY=" + winner["strategy"], str(configuration)], output / (tag + ".log"))
    report["commands"].append(implementation)
    states = list((output / "runs" / tag).glob("*/state_out.json"))
    if states:
        last = max(states, key=lambda path: int(path.parent.name.split("-", 1)[0]))
        report["source"] = str(last)
    report["state"] = "COMPLETE" if implementation["exit_code"] == 0 else "FAILED"
    return report


def imported_trial(reference_project, output, name, source, backend, config):
    """Each native final layout gets the same measuring path; no carried verdict."""
    project = Path(output) / name
    started = time.monotonic()
    row = {"name": name, "project": str(project), "overrides": {}, "metrics": {},
           "rows": [], "resolved_settings": {}, "violation_metrics": {}, "all_pass": False,
           "state": "NOT_MEASURED", "exit_code": None, "ppa_level": 3}
    try:
        copy_project(reference_project, project)
        prepared = prepare_import(source, project / "work/flow/imported", backend=backend)
        route = _load(Path(reference_project) / "reports/flow_engine.json").get("route")
        from flow_explore import SEARCH_TRIAL
        os.environ[SEARCH_TRIAL] = name
        try:
            measure_import(project, prepared, config=config, route=route)
        finally:
            os.environ.pop(SEARCH_TRIAL, None)
        report = _load(project / "reports/flow_engine.json")
        row.update(metrics=report["native_metrics"], resolved_settings=report["config"],
                   rows=[{"name": step["name"], "status": step["status"]} for step in report["steps"]],
                   all_pass=report["all_pass"], exit_code=0 if report["all_pass"] else 1,
                   state="COMPLETE" if report["all_pass"] else
                         "FAILED" if any(step["status"] == "FAIL" for step in report["steps"]) else "NOT_MEASURED",
                   violation_metrics=final_violation_metrics(report["native_metrics"]),
                   record=trial_record(report["steps"], report["native_metrics"],
                                       {key: report["config"][key] for key in ("FP_SIZING", "FP_CORE_UTIL", "DIE_AREA")
                                        if key in report["config"]}))
    except (ImportError, OSError, ValueError, Refusal, subprocess.CalledProcessError) as exc:
        row["detail"] = str(exc)
    row["wall_seconds"] = time.monotonic() - started
    return row


def explore(project, output, *, cpus, jobs, flow_args, level_source, spool=None, samples=DEFAULT_SAMPLES):
    from flow_explore import explore as levels

    project, output = Path(project), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    # The public entry publishes the Level 2 selection after baseline measurement.
    baseline_input = output / "level2-input"
    copy_project(project, baseline_input)
    level2 = levels(baseline_input, output / "level2", cpus=cpus, jobs=jobs,
                    flow_args=flow_args, ppa_level=2, spool=spool)
    reference_project = Path(level2["variants"][0]["project"])
    rows = list(level2["variants"])
    report = {"ppa_level": 3, "ppa_level_source": level_source, "state": "RUNNING",
              "level2_results": str(output / "level2/results.json"), "native_searches": [],
              "variants": rows, "selected": level2["selected"],
              "selected_project": level2["selected_project"],
              "weights": objective_weights(reference_project), "record": run_record()}
    write_json(output / "results.json", report)
    native_project = reference_project
    route = _load(reference_project / "reports/flow_engine.json").get("route", {})
    if route.get("delivery_target") in {"gds", "shippable_gds", "foundry_handoff"}:
        from flow_ppa_chip import baseline_input
        native_project = baseline_input(reference_project,
            Path(level2["selected_project"]) if level2["selected_project"] else reference_project,
            output / "native-input")
    native = (spooled(native_project, output / "native", cpus=cpus, spool=spool, samples=samples)
              if spool else search_native(native_project, output / "native", cpus=cpus, samples=samples))
    rows.extend(native["variants"])
    report["native_searches"] = native["native_searches"]
    report.update(executor="spool" if spool else "local", wall_seconds=time.monotonic() - started)
    return finish_report(report, level2, output)


def search_native(reference_project, output, *, cpus, samples):
    """Run only the native search arms after the public Level 2 reference exists."""
    reference_project, output = Path(reference_project), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    report = {"variants": rows, "native_searches": [], "record": run_record()}
    route = _load(reference_project / "reports/flow_engine.json").get("route", {})
    delivery = route.get("delivery_target", "ip_hardmacro")
    flow_kind = "Chip" if delivery in {"gds", "shippable_gds", "foundry_handoff"} else "Classic"
    if flow_kind == "Chip":
        from flow_ppa_chip import baseline_config
        config = baseline_config(reference_project)
    else:
        config = build_native_config(reference_project, route="ip")
        if not (config.get("PNR_SDC_FILE") or config.get("SIGNOFF_SDC_FILE")):
            floorplan = next((call for step in _load(reference_project / "reports/flow_engine.json").get("steps", [])
                              for call in step.get("native_steps", [])
                              if call["name"] == "OpenROAD.Floorplan" and call.get("ran")
                              and call.get("exit_code") == 0), None)
            sdc = _load(Path(floorplan["reports"]) / "state_out.json").get("sdc") if floorplan else None
            if sdc:
                # Native write_sdc has resolved the reference's fallback Tcl,
                # before CTS introduces implementation-specific clock pins.
                config.update(FALLBACK_SDC=sdc, PNR_SDC_FILE=sdc, SIGNOFF_SDC_FILE=sdc)
    # Resolve platform defaults once; both imported arms use these same corners
    # and electrical constraints, never the tuner's default single corner.
    from flow_config import create_native_flow
    owner = create_native_flow(flow_kind, config, design_dir=str(reference_project),
                               pdk_root=os.environ.get("PDK_ROOT"))
    resolved = owner.config.to_raw_dict()
    for backend in ("librelane", "orfs"):
        try:
            if backend == "librelane":
                native = librelane_search(reference_project, output / "librelane", config,
                                          cpus=cpus, flow_kind=flow_kind)
                if native.get("source"):
                    row = imported_trial(reference_project, output, "librelane-best", native["source"], backend, config)
                    row["backend"] = backend
                    row["native_settings"] = {"SYNTH_STRATEGY": native.get("selected_strategy")}
                    if native["state"] != "COMPLETE":
                        row.update(all_pass=False, state="FAILED",
                                   detail=f"Native {flow_kind} did not pass; see {flow_kind.lower()}.log")
                    rows.append(row)
            else:
                from flow_ppa_autotuner import run
                native = run(reference_project, output / "autotuner", resolved,
                             cpus=cpus, command=command, samples=samples, document_config=config,
                             chip=flow_kind == "Chip")
                # Every finished native layout is measured; native sentinels and
                # pre-route rejections stay in the population without an import.
                for trial in native["trials"]:
                    if trial["finished"] and not trial["native_error_metric"]:
                        row = imported_trial(reference_project, output, "orfs-" + trial["name"],
                                             trial["source"], backend, config)
                        row["backend"] = backend
                        row["native_settings"] = trial["settings"]
                        rows.append(row)
                    else:
                        rows.append({"name": "orfs-" + trial["name"], "project": None,
                            "backend": backend,
                            "state": "FAILED", "exit_code": None, "all_pass": False, "metrics": {},
                            "resolved_settings": {}, "rows": [], "violation_metrics": {},
                            "detail": "Native AutoTuner rejection or no final layout", "native_result": trial})
        except (ImportError, OSError, ValueError, Refusal) as exc:
            native = {"backend": backend, "state": "NOT_MEASURED", "reason": str(exc)}
        report["native_searches"].append(native)
        write_json(output / "results.json", report)
    return report


def finish_report(report, level2, output):
    """Render the native baseline and comparison from completed trial reports."""
    rows = report["variants"]
    native_rows = rows[len(level2["variants"]):]
    reference = level2["variants"][0]
    for row in native_rows:
        row["objective"] = compare_native(reference, row, report["weights"])
        row["comparison_to_reference"] = compare_fields(trial_fields(row), trial_fields(reference))
    orfs = next((arm for arm in report["native_searches"] if arm["backend"] == "orfs"), {})
    full_orfs = (orfs.get("state") == "COMPLETE"
                 and orfs.get("requested_samples", 0) >= DEFAULT_SAMPLES)
    orfs_best = "orfs-" + orfs["selected_trial"] if full_orfs and orfs.get("selected_trial") else None
    winner = min((row for row in native_rows if row["objective"]["eligible"]
                  and (row.get("backend") != "orfs" or row["name"] == orfs_best)),
                 key=lambda row: row["objective"]["score"], default=None)
    adopted = next((row for row in level2["variants"] if row["name"] == level2["selected"]), None)
    baseline = None
    comparison = {}
    overall = "NOT_MEASURED"
    lines = ["# PPA Level 3 native baseline", ""]
    if orfs:
        lines += [f"ORFS native search budget: {orfs.get('requested_samples', 0)} samples "
                  f"(Level 3 default {DEFAULT_SAMPLES}); {len(orfs.get('trials', []))} trial results.", ""]
        if not full_orfs:
            lines += ["Bounded or incomplete ORFS search: results are retained as a probe, "
                      "not the tool's best baseline.", ""]
        elif not orfs_best:
            lines += ["ORFS native best selection is unavailable; no best baseline is claimed.", ""]
        else:
            lines += [f"ORFS native selected result: {orfs_best}. Its signoff determines eligibility.", ""]
    if adopted:
        lines += [f"Adopted Level 2 design: {adopted['name']} ({len(adopted['rows'])} rows PASS)", ""]
    else:
        lines += ["Adopted Level 2 design: none", ""]
    if winner:
        views = winner["resolved_settings"]["STA_CORNERS"]
        baseline = {"name": winner["name"], "backend": winner["backend"],
                    "settings": winner["native_settings"], "metrics": winner["metrics"],
                    "rows": winner["rows"], "views": views}
        titles = {row["name"]: f"Step {i} {row['title']}"
                  for i, row in enumerate(_load(TABLE)["steps"], 1)}
        settings = ", ".join(f"{key}={value}" for key, value in baseline["settings"].items())
        lines += [f"Native baseline: {baseline['backend']} {baseline['name']} ({settings})", "",
                  "Measured baseline rows", ""]
        lines += [f"- {titles[row['name']]}: {row['status']}" for row in baseline["rows"]]
        lines += ["", f"Timing and power views ({len(views)}): " + ", ".join(views), ""]
        if adopted and adopted["resolved_settings"].get("STA_CORNERS") == views:
            fields = compare_fields(trial_fields(winner), trial_fields(adopted))
            verdicts = {"SUBJECT_BETTER": "worse", "BASELINE_BETTER": "better",
                        "TIE": "equal", "NOT_MEASURED": "NOT_MEASURED"}
            labels = {"area": ("area", "Total instance area (µm²)", 1),
                      "power": ("power", "Maximum view power (mW)", 1000),
                      "setup_slack": ("setup slack", "Worst setup slack (ns)", 1),
                      "hold_slack": ("hold slack", "Worst hold slack (ns)", 1)}
            lines += ["| Metric | Adopted design | Native baseline | Baseline delta vs adopted | Result |",
                      "|---|---:|---:|---:|---|"]
            for key, (_, label, scale) in labels.items():
                field = fields[key]
                verdict = verdicts[field["verdict"]]
                adopted_value, baseline_value = [f"{value * scale:.7g}" if numeric(value) else "NOT_MEASURED"
                                                 for value in (field["baseline"], field["subject"])]
                if key == "hold_slack":
                    statuses = ["NOT_MEASURED" if not numeric(value) else "met" if value >= 0 else "not met"
                                for value in (field["baseline"], field["subject"])]
                    comparison[key] = {"adopted": field["baseline"], "baseline": field["subject"],
                                       "adopted_status": statuses[0], "baseline_status": statuses[1]}
                    lines.append(f"| {label} | {adopted_value} | {baseline_value} | — | "
                                 f"adopted {statuses[0]} / baseline {statuses[1]} |")
                    continue
                comparison[key] = {"adopted": field["baseline"], "baseline": field["subject"],
                                   "baseline_delta": field["delta"],
                                   "baseline_delta_pct": field["delta_pct"], "verdict": verdict}
                delta = field["delta"]
                if field["delta_pct"] is not None:
                    change = f"{field['delta_pct']:+.2f}%"
                else:
                    change = f"{delta * scale:+.6g}" if delta is not None else "NOT_MEASURED"
                lines.append(f"| {label} | {adopted_value} | {baseline_value} | {change} | {verdict} |")
            # The die is the footprint an integrator places; reported beside the
            # scored rows, not scored, so the adoption rule stays unchanged.
            dies = [(row.get("metrics") or {}).get("design__die__area") for row in (adopted, winner)]
            delta = (f"{(dies[1] / dies[0] - 1) * 100:+.2f}%" if all(numeric(v) for v in dies) and dies[0]
                     else "NOT_MEASURED")
            fixed = all(numeric(v) for v in dies) and dies[0] == dies[1]
            comparison["die_area"] = {"adopted": dies[0], "baseline": dies[1], "baseline_delta_pct": delta,
                                      **({"verdict": "fixed die"} if fixed else {})}
            lines.append("| Die area, macro footprint (µm²) | "
                         + " | ".join(f"{v:.7g}" if numeric(v) else "NOT_MEASURED" for v in dies)
                         + f" | {delta} | " + ("fixed die: same in both, not an area result |" if fixed
                                              else "reported, not scored |"))
            outcomes = [comparison[key]["verdict"] for key in ("area", "power", "setup_slack")]
            if "NOT_MEASURED" not in outcomes:
                overall = "better" if (adopted["all_pass"] and winner["all_pass"]
                                       and comparison["area"]["verdict"] == "better"
                                       and comparison["power"]["verdict"] == "better"
                                       and comparison["setup_slack"]["verdict"] in ("better", "equal")) else "not better"
            lines += ["", f"Overall (adopted design vs native baseline): {overall}."]
            for subject, outcome in (("Native baseline", "worse"), ("Adopted design", "better")):
                wins = [labels[key][0] for key, metric in comparison.items() if metric.get("verdict") == outcome]
                if wins:
                    lines.append(f"{subject} wins on " + " and ".join(wins) + ".")
        else:
            lines.append("Overall: NOT_MEASURED. An adopted design with the same views is unavailable.")
    else:
        lines.append("Native baseline: NOT_MEASURED. No comparable native trial passed its measured rows.")
    lines.append("")
    lines.extend(f"{arm['backend']}: {arm['state']}. {arm.get('reason', '')}"
                 for arm in report["native_searches"])
    report.update(state="COMPLETE", selected=level2["selected"], selected_project=level2["selected_project"],
                  planned_trials=len(rows), baseline=baseline,
                  comparison_to_baseline={"metrics": comparison, "overall": overall})
    write_json(output / "results.json", report)
    (output / "RESULT.md").write_text("\n".join(lines) + "\n")
    return report


def spooled(project, output, *, cpus, spool, samples):
    """Queue native searches after Level 2 has already fanned out and returned."""
    from _eda_pin import image_reference
    from flow_ppa_spool import publish, collect, deadline, discard_job, not_returned

    outbox, results = map(Path, spool)
    output.mkdir(parents=True, exist_ok=True)
    expires = deadline()
    job = publish(project, outbox, ("native-level3", {}), cpus=cpus,
                  flow_args=(), level=3,
                  image=os.environ.get("VIBEIC_EDA_IMAGE") or image_reference(),
                  entry_level=3, native_samples=samples)
    write_json(output / "results.json", {"ppa_level": 3, "state": "QUEUED", "spool_job": job})
    row = None
    while row is None:
        row = collect(job, results, output / "project")
        if row is None and time.monotonic() >= expires:
            row = not_returned(job, output / "project", ("native-level3", {}))
        if row is None:
            time.sleep(1)
    result = row.get("native_report")
    if not result:
        result = {"variants": [row], "native_searches": [{"backend": "native-level3",
                  "state": "NOT_MEASURED", "reason": row.get("detail", "Returned native job has no search report")} ]}
    result.update(executor="spool", spool_job=job)
    write_json(output / "results.json", result)
    discard_job(outbox, job)
    discard_job(results, job)
    return result
