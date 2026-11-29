#!/usr/bin/env python3
"""Compare public native runs on copies; adopt the best passing native override.

Arguments after -- go to the public entry. The chosen settings are written to
work/flow/native_overrides.json; native measurements remain in the chosen copy.
"""
from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from flow_config import _load
from flow_ppa_autotuner import DEFAULT_SAMPLES
from flow_ppa_comparison import compare_fields, trial_fields
from flow_ppa_objective import compare_native, final_violation_metrics, objective_weights
from flow_ppa_knob_probe import probe as knob_probe
from flow_ppa_record import run_record, trial_record
from flow_ppa_variants import (L2_SETTINGS, MAX_UTIL, RECOVERY, SAMPLE_SEED, SIZING,
                               level_two_axes, native_candidates, pinned_settings, selected_level)


ENTRY = Path(__file__).with_name("vibe_ic_one_shot_runner.py")
OVERRIDES = Path("work/flow/native_overrides.json")
#: Set in a search trial's environment; full-run-only observations skip there.
SEARCH_TRIAL = "VIBEIC_PPA_SEARCH_TRIAL"
METRICS = {
    "Cells": "design__instance__count", "Area (um2)": "design__instance__area",
    "Std-cell area (um2)": "design__instance__area__stdcell",
    "Utilisation": "design__instance__utilization",
    "Std-cell utilisation": "design__instance__utilization__stdcell",
    "Core (um2)": "design__core__area", "Die (um2)": "design__die__area",
    "Power (W)": "power__total",
    "Wirelength (um)": "route__wirelength",
    "Setup slack (ns)": "timing__setup__ws", "Hold slack (ns)": "timing__hold__ws",
    "Slew violations": "design__max_slew_violation__count",
    "Cap violations": "design__max_cap_violation__count",
    "Fanout violations": "design__max_fanout_violation__count",
}


from flow_ppa_pdn import CONTEXT as PDN_CONTEXT, SETTINGS as PDN_SETTINGS


def variants(project, *, level=1, resolved=None, activity=None):
    original = _load(project / OVERRIDES)
    return native_candidates(project, original, resolved or {}, level=level, activity=activity)


def native_activity(rows):
    calls = [call for row in rows for call in row.get("native_steps", [])
             if call.get("ran") and call.get("exit_code") == 0]
    activity = {"steps": sorted({call["name"] for call in calls}), "cts_preclustering": None,
                "knob_probe": knob_probe(calls)}
    em = []
    for row in rows:
        measured = row.get("native_metrics", {})
        value = measured.get("em_worst_utilization_pct")
        if isinstance(value, (int, float)) and math.isfinite(value):
            em.append(value)
        fanout = measured.get("design__max_fanout_violation__count")
        if isinstance(fanout, (int, float)) and math.isfinite(fanout):
            activity["fanout_violations"] = fanout
        setup = measured.get("timing__setup__ws")
        if isinstance(setup, (int, float)) and math.isfinite(setup):
            # The last measurement is the routed one; the original limit is 0 ns.
            activity["setup_violated"] = setup < 0
    if em:
        activity["em_worst_utilization_pct"] = max(em)
    for call in calls:
        if call["name"] != "OpenROAD.CTS":
            continue
        path = Path(call["reports"]) / "openroad-cts.log"
        if path.is_file():
            text = path.read_text()
            if re.search(r"CTS-020[46]\]", text) and "CTS-0019]" in text:
                activity["cts_preclustering"] = True
            elif "CTS-0023]" in text and activity["cts_preclustering"] is None:
                activity["cts_preclustering"] = False
    return activity


def run_variant(project, output, variant, cpus, flow_args, ppa_level=0, *, entry_level=0):
    name, overrides = variant
    destination = output / name
    row = {"name": name, "project": str(destination), "overrides": overrides,
           "exit_code": None, "rows": [], "metrics": {}, "all_pass": False,
           "state": "RUNNING", "resolved_settings": {}, "ppa_level": ppa_level}
    started = time.monotonic()
    try:
        from flow_ppa_native import copy_project

        copy_project(project, destination)
        (destination / OVERRIDES).parent.mkdir(parents=True, exist_ok=True)
        (destination / OVERRIDES).write_text(json.dumps(overrides, indent=2) + "\n")
        command = [sys.executable, str(ENTRY),
                   str(destination), *flow_args, "--ppa-level", str(entry_level)]
        environment = {**os.environ, "_OPENLANE_MAX_CORES": str(cpus), SEARCH_TRIAL: name}
        environment.setdefault("OMP_NUM_THREADS", str(cpus))
        with (output / (name + ".log")).open("w") as log:
            with subprocess.Popen(command, cwd=destination, env=environment,
                                  stdout=log, stderr=subprocess.STDOUT) as completed:
                _, status, usage = os.wait4(completed.pid, 0)
                completed.returncode = os.waitstatus_to_exitcode(status)
                row["cpu_seconds"] = usage.ru_utime + usage.ru_stime
                row["cpu_hours"] = row["cpu_seconds"] / 3600
        report = _load(destination / "reports/flow_engine.json")
        rows = report.get("steps", [])
        metrics = {}
        settings = {}
        floorplan = {}
        for step in rows:
            metrics.update(step.get("native_metrics", {}))
            for call in step.get("native_steps", []):
                directory = call.get("reports")
                if isinstance(directory, str):
                    config = _load(Path(directory) / "config.json")
                    settings.update({key: config[key] for key in (
                        "CLOCK_PERIOD", "PDK", "STD_CELL_LIBRARY", "STA_CORNERS", "SYNTH_STRATEGY",
                        "EXTRA_EXCLUDED_CELLS", "MAX_FANOUT_CONSTRAINT",
                        RECOVERY, *MAX_UTIL, *SIZING, *L2_SETTINGS, *PDN_CONTEXT, *PDN_SETTINGS)
                        if key in config})
                    if call["name"] == "OpenROAD.Floorplan":
                        settings.update({key: config[key] for key in (
                            "FP_CORE_UTIL", "DIE_AREA", "CORE_AREA", "FP_DEF_TEMPLATE") if key in config})
                        floorplan.update({key: config[key] for key in (
                            "FP_SIZING", "FP_CORE_UTIL", "DIE_AREA") if key in config})
                    if call["name"] == "OpenROAD.CTS":
                        settings.update({key: config[key] for key in (
                            "CTS_MAX_CAP", "CTS_MAX_SLEW") if key in config})
        row.update(exit_code=completed.returncode,
            rows=[{"name": step["name"], "status": step["status"]} for step in rows],
            metrics={key: metrics.get(key) for key in METRICS.values()},
            resolved_settings=settings,
            native_activity=native_activity(rows),
            violation_metrics=final_violation_metrics(metrics),
            record=trial_record(rows, metrics, floorplan),
            state="COMPLETED" if completed.returncode == 0 else "FAILED",
            all_pass=completed.returncode == 0 and bool(rows) and all(step["status"] == "PASS" for step in rows))
    except (OSError, ValueError) as exc:
        row["detail"] = str(exc)
        row["state"] = "NOT_MEASURED"
    row["wall_seconds"] = time.monotonic() - started
    return row


def explore(project, output, *, cpus=8, jobs=2, flow_args=(), ppa_level=None, spool=None,
            native_samples=DEFAULT_SAMPLES):
    project, output = Path(project).resolve(), Path(output).resolve()
    if native_samples < 1:
        raise ValueError("Native AutoTuner sample budget must be positive")
    if output.is_relative_to(project) and not output.is_relative_to(project / "reports"):
        raise ValueError("Exploration output must be outside the project or under its excluded reports directory.")
    level, level_source = selected_level(project, ppa_level)
    if level == 3:
        from flow_ppa_native import explore as native_explore
        return native_explore(project, output, cpus=cpus, jobs=jobs, flow_args=flow_args,
                              level_source=level_source, spool=spool, samples=native_samples)
    if level == 4:
        raise ValueError("Level4 requires a native Level3 result; no Level4 search is implemented")
    weights = objective_weights(project)
    output.mkdir(parents=True, exist_ok=True)
    cpus = min(cpus, 8, len(os.sched_getaffinity(0)))
    workers = min(jobs, 1 if level == 0 else 2, cpus)
    budgets = [cpus // workers + (index < cpus % workers) for index in range(workers)]
    started = time.monotonic()
    baseline = variants(project, level=0)[0]
    report_path = output / "results.json"
    if spool:
        from flow_ppa_spool import (collect, deadline, discard_job, larger_memory, memory_killed,
                                    not_returned, publish, trial_resources)
        from _eda_pin import image_reference
        outbox, result_directory = (Path(path).resolve() for path in spool)
        if outbox == result_directory or any(path.is_relative_to(project)
                                              for path in (outbox, result_directory)):
            raise ValueError("Spool output and results must be distinct and outside the project")
        image = os.environ.get("VIBEIC_EDA_IMAGE") or image_reference()
        reference = None

        def submit_spool(candidate, measured=True, memory_gib=None):
            average = None
            if reference and reference.get("cpu_seconds") and reference.get("wall_seconds"):
                average = max(1, min(cpus, reference["cpu_seconds"] / reference["wall_seconds"]))
            resources = trial_resources(reference) if measured else {}
            if memory_gib:
                resources["memory_gib"] = memory_gib
            return publish(project, outbox, candidate, cpus=cpus,
                           flow_args=flow_args, level=level, image=image, avg_cpus=average, **resources)

        reference_deadline = deadline()
        reference_job = submit_spool(baseline)
        report_path.write_text(json.dumps({"state": "REFERENCE_PENDING", "ppa_level": level,
            "executor": "spool", "spool_job": reference_job}, indent=2) + "\n")
        while reference is None:
            reference = collect(reference_job, result_directory, output / baseline[0])
            if reference is None and time.monotonic() >= reference_deadline:
                reference = not_returned(reference_job, output / baseline[0], baseline)
            if reference is not None and larger_memory(reference):
                # Our own memory limit stopped the job; the need is above it.
                discard_job(outbox, reference_job)
                discard_job(result_directory, reference_job)
                shutil.rmtree(output / baseline[0], ignore_errors=True)
                reference_job = submit_spool(baseline, measured=False, memory_gib=larger_memory(reference))
                reference_deadline, reference = deadline(), None
                report_path.write_text(json.dumps({"state": "REFERENCE_PENDING", "ppa_level": level,
                    "executor": "spool", "spool_job": reference_job}, indent=2) + "\n")
            if reference is None:
                time.sleep(1)
        if not reference["rows"]:
            report_path.write_text(json.dumps({"state": "REFERENCE_NOT_MEASURED", "ppa_level": level,
                "executor": "spool", "variants": [reference]}, indent=2) + "\n")
            discard_job(outbox, reference_job)
            discard_job(result_directory, reference_job)
            raise ValueError("The reference job produced no native public report; see its returned diagnostics")
    else:
        reference = run_variant(project, output, baseline, budgets[0], flow_args, level)
    activity = reference.get("native_activity", {})
    candidates = variants(project, level=level, resolved=reference["resolved_settings"], activity=activity)
    document_pins = pinned_settings(project)
    if any("FP_CORE_UTIL" in overrides for _, overrides in candidates[1:]):
        document_pins.discard("FP_CORE_UTIL")
    rows = [reference, *[{"name": name, "project": str(output / name), "overrides": overrides,
                          "state": "PROPOSED", "exit_code": None, "rows": [],
                          "metrics": {}, "all_pass": False} for name, overrides in candidates[1:]]]
    report = {"selected": None, "selected_project": None, "state": "RUNNING",
              "ppa_level": level, "ppa_level_source": level_source,
              "planned_trials": len(candidates), "reference": reference["name"],
              "cpu_budget": cpus, "jobs": workers, "public_args": list(flow_args),
              "executor": "spool" if spool else "local", "weights": weights, "variants": rows,
              "record": run_record(),
              "sampling_seed": SAMPLE_SEED if level == 2 else None,
              "pinned_native_settings": sorted(document_pins),
              "knob_families": ["minimum drive exclusion", "recover_power", "resizer max utilization",
                                "candidate cell sizing area/leakage limits"],
              "native_activity": activity}
    if any(name in ("synthesis_area_2", "synthesis_delay") for name, _ in candidates):
        report["knob_families"].append("synthesis strategy")
    if any(name.startswith("compact") for name, _ in candidates):
        report["knob_families"].append("compact mapping and floorplan")
    if level == 2:
        axes, skipped = level_two_axes(reference["resolved_settings"], activity)
        report.update(knob_families=report["knob_families"] + sorted(axes), skipped_knobs=skipped)
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    def run_population(indices):
        if spool:
            pending_jobs, first_attempts = {}, {}
            report.update(spool_output=str(outbox), spool_results=str(result_directory),
                          cpu_budget_per_job=cpus, jobs=None)
            for index in indices:
                job = submit_spool(candidates[index])
                pending_jobs[index] = (job, deadline())
                rows[index].update(state="QUEUED", spool_job=job)
                report_path.write_text(json.dumps(report, indent=2) + "\n")
            discard_job(outbox, reference_job)
            discard_job(result_directory, reference_job)
            while pending_jobs:
                for index, (job, expires) in list(pending_jobs.items()):
                    completed = collect(job, result_directory, output / rows[index]["name"])
                    if completed is None and time.monotonic() >= expires:
                        completed = not_returned(job, output / rows[index]["name"], candidates[index])
                    larger = larger_memory(completed) if completed is not None else None
                    if larger or (completed is not None and index not in first_attempts
                                  and memory_killed(completed) and "memory_gib" in trial_resources(reference)):
                        # Our own limit stopped this container: the kill is not a
                        # result. Run again with twice the memory it filled, or
                        # once at the reference's request when it left no usage.
                        first_attempts.setdefault(index, {"spool_job": job, **{key: completed.get(key) for key in (
                            "exit_code", "state", "detail", "resource_request", "resource_usage")}})
                        discard_job(outbox, job)
                        discard_job(result_directory, job)
                        shutil.rmtree(output / rows[index]["name"], ignore_errors=True)
                        job = submit_spool(candidates[index], measured=False, memory_gib=larger)
                        pending_jobs[index] = (job, deadline())
                        rows[index] = {"name": rows[index]["name"], "project": str(output / rows[index]["name"]),
                                       "overrides": candidates[index][1], "state": "QUEUED", "exit_code": None,
                                       "rows": [], "metrics": {}, "all_pass": False, "spool_job": job,
                                       "memory_limit_first_attempt": first_attempts[index]}
                        report_path.write_text(json.dumps(report, indent=2) + "\n")
                        continue
                    if completed is not None:
                        if index in first_attempts:
                            completed["memory_limit_first_attempt"] = first_attempts[index]
                        rows[index] = completed
                        del pending_jobs[index]
                        report_path.write_text(json.dumps(report, indent=2) + "\n")
                        discard_job(outbox, job)
                        discard_job(result_directory, job)
                if pending_jobs:
                    time.sleep(1)
        else:
            pending = iter([(index, candidates[index]) for index in indices])
            with ThreadPoolExecutor(max_workers=workers) as pool:
                active = {}

                def submit(budget):
                    item = next(pending, None)
                    if item is not None:
                        index, candidate = item
                        active[pool.submit(run_variant, project, output, candidate,
                                           budget, flow_args, level)] = (index, budget)

                for budget in budgets:
                    submit(budget)
                while active:
                    finished, _ = wait(active, return_when=FIRST_COMPLETED)
                    for future in finished:
                        index, budget = active.pop(future)
                        rows[index] = future.result()
                        submit(budget)
                    report_path.write_text(json.dumps(report, indent=2) + "\n")
                report_path.write_text(json.dumps(report, indent=2) + "\n")
    run_population(range(1, len(candidates)))
    # A trial whose own measured supply-grid current density is over the limit
    # gets one more ordinary trial with the grid its measurement asks for,
    # when its PPA would beat the best passing trial. The same native checks
    # and limits decide; the first result stays in the report.
    from flow_ppa_pdn import capacity_options
    # The score a trial would have without its failed rows and violation counts.
    scores = {index: compare_native(reference, {**row, "rows": [], "violation_metrics": {}}, weights)["score"]
              for index, row in enumerate(rows)}
    passing = [scores[index] for index, row in enumerate(rows) if row["all_pass"] and scores[index] is not None]
    followups = []
    for index, row in enumerate(rows[1:], 1):
        if row["all_pass"] or not row["rows"] or scores[index] is None:
            continue
        if passing and scores[index] >= min(passing):
            continue
        grids, _ = capacity_options(row.get("resolved_settings") or {}, row.get("native_activity") or {})
        if len(grids) > 1 and not set(grids[1]) & document_pins:
            followups.append((row["name"] + "_grid", {**row["overrides"], **grids[1]}, row["name"]))
    if followups:
        first = len(candidates)
        for name, overrides, source in followups:
            candidates.append((name, overrides))
            rows.append({"name": name, "project": str(output / name), "overrides": overrides,
                         "state": "PROPOSED", "exit_code": None, "rows": [], "metrics": {},
                         "all_pass": False, "grid_followup_of": source})
        report["planned_trials"] = len(candidates)
        run_population(range(first, len(candidates)))
        for index, (name, overrides, source) in enumerate(followups, first):
            rows[index]["grid_followup_of"] = source
    for row in rows:
        row["objective"] = compare_native(reference, row, weights)
        row["comparison_to_reference"] = compare_fields(trial_fields(row), trial_fields(reference))
    eligible = [row for row in rows if row["all_pass"] and
                (level == 0 or row["objective"]["eligible"] and row["objective"]["score"] is not None)]
    winner = (next(iter(eligible), None) if level == 0 else
              min(eligible, key=lambda row: row["objective"]["score"], default=None))
    if winner is not None:
        (project / OVERRIDES).parent.mkdir(parents=True, exist_ok=True)
        (project / OVERRIDES).write_text(json.dumps(winner["overrides"], indent=2) + "\n")
    report.update(selected=winner["name"] if winner else None,
                  selected_project=winner["project"] if winner else None,
                  state="COMPLETE", wall_seconds=time.monotonic() - started,
                  public_invocations=sum(row.get("exit_code") is not None for row in rows))
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    lines = [f"PPA level {level} ({level_source}); {len(rows)} planned trials, "
             f"{report['public_invocations']} public invocations; executor {report['executor']}.", "",
             "Weights: " + json.dumps(weights) + ".", "",
             "| Variant | Passing rows | Score (lower) | " + " | ".join(METRICS) + " |",
             "|---|---|---|" + "---|" * len(METRICS)]
    for row in rows:
        passing = sum(step["status"] == "PASS" for step in row["rows"])
        values = [str(row["metrics"].get(key)) if row["metrics"].get(key) is not None else "NOT_MEASURED"
                  for key in METRICS.values()]
        score = row["objective"]["score"]
        lines.append(f"| {row['name']} | {passing}/{len(row['rows'])} | "
                     + (str(score) if score is not None else "NOT_MEASURED") + " | " + " | ".join(values) + " |")
    lines += ["", "Per-field comparisons against the reference (raw native trial scope):", "",
              "| Variant | Field | Subject | Reference | Delta | Result |",
              "|---|---|---:|---:|---:|---|"]
    for row in rows[1:]:
        for field, comparison in row["comparison_to_reference"].items():
            values = [str(comparison[key]) if comparison[key] is not None else "NOT_MEASURED"
                      for key in ("subject", "baseline", "delta")]
            lines.append(f"| {row['name']} | {field} | " + " | ".join(values)
                         + f" | {comparison['verdict']} |")
    lines += ["", "Selected: " + (winner["name"] if winner else "none; no comparable all-PASS native PPA result."),
              "", "Area is native design__instance__area (including physical fill when present); "
              "standard-cell area, utilisation and die are reported beside it; a die that is the same "
              "in both trials is a fixed die, not an area result. "
              "power is native power__total. Only the winning native overrides are adopted into the source project. "
              "Measured outputs remain in the selected project copy; scope is the public run window. "
              "Objective percentages use native instance area/power and ORFS's clipped effective period, "
              "not percentage change of signed slack or ORFS utilization-complement area. "
              "Native failures remain ineligible regardless of score. Candidate populations shrink when "
              "documents pin settings; they are not padded with duplicate runs."]
    (output / "RESULT.md").write_text("\n".join(lines) + "\n")
    return report


def explore_public(project, *, level, level_source, flow_args=(), spool=None, native_samples=DEFAULT_SAMPLES):
    """Publish the adopted trial into the public project's canonical outputs."""
    import vibeic_temp
    from _atomic_output import atomic_output

    started = time.monotonic()
    project = Path(project).resolve()
    output = project / "reports/ppa" / ("run-" + str(time.time_ns()))
    if level == 4:
        output.mkdir(parents=True, exist_ok=True)
        pending = {"ppa_level": level, "ppa_level_source": level_source,
                   "state": "NOT_MEASURED", "reason": "Final native-tool Stage A handoff is required before Stage B execution"}
        (output / "results.json").write_text(json.dumps(pending, indent=2) + "\n")
        summary = {**pending, "steps": [], "fail": 0, "not_measured": 1,
                   "ppa": {"results": str(output / "results.json"), "selected": None}}
        (project / "reports/flow_engine.json").write_text(json.dumps(summary, indent=2) + "\n")
        return 2
    options = {"spool": spool} if spool else {}
    result = explore(project, output, ppa_level=level, flow_args=flow_args,
                     native_samples=native_samples, **options)
    chosen = result.get("selected_project")
    diagnostic = chosen or result["variants"][0]["project"]
    if diagnostic is None:
        (project / "reports/flow_engine.json").write_text(json.dumps({
            "ppa_level": level, "steps": [], "not_measured": 1,
            "ppa": {"results": str(output / "results.json"), "selected": None}}, indent=2) + "\n")
        return 2
    source = Path(diagnostic)
    if chosen:
        relocation = {str(source): str(project)}

        def publish_file(src, dst):
            # Only the source trial defines the files being adopted.
            if Path(src).suffix == ".json":
                try:
                    before = json.loads(Path(src).read_text())
                except (ValueError, OSError):
                    return shutil.copy2(src, dst)
                after = vibeic_temp.relocate(before, relocation)
                if before != after:
                    with atomic_output(dst) as target:
                        target.write_text(json.dumps(after, indent=2) + "\n")
                        shutil.copystat(src, target)
                    return dst
            return shutil.copy2(src, dst)

        for folder in ("phase1", "phase2", "phase3", "steps", "work", "reports"):
            if (source / folder).is_dir():
                shutil.copytree(source / folder, project / folder, dirs_exist_ok=True,
                                copy_function=publish_file,
                                ignore=lambda path, names: {"ppa"} & set(names)
                                if Path(path) == source / "reports" else set())
    summary = _load(source / "reports/flow_engine.json")
    if chosen:
        summary = vibeic_temp.relocate(summary, {str(source): str(project)})
    summary.update(ppa_level=level, ppa_level_source=level_source,
                   public_wall_seconds=time.monotonic() - started,
                   ppa={"results": str(output / "results.json"), "selected": result["selected"],
                        "selected_project": chosen, "native_trial_wall_seconds": summary.get("wall_seconds"),
                        "native_child_cpu_hours": (sum(row["cpu_hours"] for row in result["variants"])
                                                   if all("cpu_hours" in row for row in result["variants"]) else None)})
    (project / "reports/flow_engine.json").write_text(json.dumps(summary, indent=2) + "\n")
    return 0 if chosen else 1 if any(row["status"] == "FAIL"
                                   for row in summary.get("steps", [])) else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cpus", type=int, choices=range(1, 9), default=8)
    parser.add_argument("--jobs", type=int, choices=range(1, 3), default=2)
    parser.add_argument("--ppa-level", type=int, choices=range(5),
                        help="CLI overrides document PPA_LEVEL; default2. Level3 runs native searches.")
    parser.add_argument("--native-samples", type=int, default=DEFAULT_SAMPLES,
                        help="Native AutoTuner sample budget for Level3 (default150).")
    parser.add_argument("--spool", nargs=2, type=Path, metavar=("OUTPUT", "RESULTS"),
                        help="Publish self-contained native jobs and read their returned results; default is local.")
    args, forwarded = parser.parse_known_args()
    if args.native_samples < 1:
        parser.error("--native-samples must be positive")
    if forwarded[:1] == ["--"]:
        forwarded = forwarded[1:]
    try:
        result = explore(args.project, args.output, cpus=args.cpus, jobs=args.jobs,
                         flow_args=forwarded, ppa_level=args.ppa_level, spool=args.spool,
                         native_samples=args.native_samples)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print("Selected: " + (result["selected"] or "none"))
    return 0 if result["selected"] is not None else 2


if __name__ == "__main__":
    raise SystemExit(main())
