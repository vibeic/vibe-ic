"""Read Step 73 observations from native transition ATPG and grading reports.

To include completed optional work on the same implementation, list its report
paths in the project's input/sdd_observations.json. Paths may be absolute or
relative to the project, for example:
{
  "sta_samples": {"parallel_scan_load": "parallel.report.json", "serial": "serial.report.json"},
  "ordered_fault_sites": "sites.json",
  "selection": "selection.json",
  "selection_grade": "selection-1-parallel.grade.json"
}
Selection uses the final convergence.json entry beside selection.json and the
original LOC IDs from the grade's replay input. Supply the grader's original
ordered sites only for retained primary reports that lack them.
Omit any unavailable optional inputs. A `loc_witnesses` path supplies the measured
input to the default native LOC compaction attempt. Its pattern costs, logical
coverage alternatives and timed spans refer to original 1-based LOC IDs.
Native replay checks the fault population, screen roster and detected classes.
"""

import json
from pathlib import Path


def _read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def read(path):
    data = _read_json(path)
    return data if isinstance(data, dict) else {}


def counts(source, *keys):
    return {key: source[key] for key in keys if type(source.get(key)) is int and source[key] >= 0}


def fault_ids(value):
    return isinstance(value, list) and all(type(item) is int and item >= 0 for item in value)


def _referenced_report(project, sources, key):
    path = sources.get(key) if isinstance(sources, dict) else None
    return read(project / path) if isinstance(path, str) and path else {}


def _grading_scope(grade):
    sdf = grade.get("sdf")
    if grade.get("model") != "transition" or not isinstance(sdf, dict):
        return None
    path = sdf.get("path")
    values = (grade.get("top"), grade.get("faults"), grade.get("small_delay_ps"), sdf.get("mtm"))
    if all(values) and isinstance(path, str) and Path(path).name:
        return (*values, Path(path).name)
    return None


def _outcome_counts(grade, population, sites):
    if (not sites or not fault_ids(population) or len(set(population)) != len(population)
            or any(fault >= 2 * len(sites) for fault in population)
            or grade.get("ordered_fault_sites", sites) != sites):
        return {}
    from production_test_fault_grade import transition_fault_name

    classes = grade.get("classes")
    keys = ("detected", "possibly_detected", "undetected", "not_modeled")
    if not isinstance(classes, dict) or any(not isinstance(classes.get(key), list) for key in keys):
        return {}
    records = [name for key in keys for name in classes[key]]
    expected = {transition_fault_name(sites, fault) for fault in population}
    if (len(records) != len(population) or any(not isinstance(name, str) for name in records)
            or len(set(records)) != len(population) or set(records) != expected):
        return {}
    outcomes = {key: len(classes[key]) for key in keys}
    return outcomes if counts(grade, *keys[:3]) == {key: outcomes[key] for key in keys[:3]} else {}


def _ordered_sites(project, sources, grade):
    sites = grade.get("ordered_fault_sites")
    path = sources.get("ordered_fault_sites")
    retained = "ordered_fault_sites" not in grade
    if retained and isinstance(path, str) and path:
        sites = _read_json(project / path)
    if (not isinstance(sites, list) or not sites or 2 * len(sites) != grade.get("faults")
            or any(not isinstance(site, str) or not site for site in sites)
            or len(set(sites)) != len(sites)):
        return None
    if retained:
        population = grade.get("fault_subset", list(range(2 * len(sites))))
        if not _outcome_counts(grade, population, sites):
            return None
    return sites


def _selection_counts(project, sources, scope, sites):
    path = sources.get("selection")
    if scope is None or not sites or not isinstance(path, str) or not path:
        return {}
    selection_file = project / path
    selection = read(selection_file)
    replay = _referenced_report(project, sources, "selection_grade")
    history = _read_json(selection_file.with_name("convergence.json"))
    simulation = replay.get("fault_simulation")
    pool, selected = selection.get("pool"), selection.get("patterns")
    known = selection.get("known_ids")
    replayed = replay.get("loc_pattern_ids")
    if (replay.get("status") != "PASS" or _grading_scope(replay) != scope
            or counts(replay, "ungraded_faults") != {"ungraded_faults": 0}
            or replay.get("sta_screened_fault_ids")
            or not fault_ids(known) or not known or replay.get("fault_subset") != sorted(known)
            or not fault_ids(pool) or not pool or 0 in pool or len(set(pool)) != len(pool)
            or not fault_ids(selected) or len(set(selected)) != len(selected) or not set(selected) <= set(pool)
            or not fault_ids(replayed) or replayed != selected
            or not isinstance(simulation, dict) or simulation.get("mode") != "parallel_scan_load"
            or counts(simulation, "patterns") != {"patterns": len(set(selected))}
            or type(selection.get("optimal")) is not bool
            or not isinstance(history, list) or not history or not isinstance(history[-1], dict)
            or history[-1].get("patterns") != selected):
        return {}
    outcomes = _outcome_counts(replay, known, sites)
    if not outcomes:
        return {}
    observed = {"selection_pool": len(pool), "selected": len(selected)}
    # Grade PASS means the replay completed. Use its actual outcomes before
    # crediting the selector's claim on the known targets.
    if outcomes["detected"] == len(known) and history[-1].get("missing") == []:
        observed["selection_optimal"] = selection["optimal"]
    return observed


def read_observations(reports, *, project):
    # The adapter owns a fresh native work directory outside the project step directory.
    source = next((Path(path) for path in reports if Path(path).name == "sdd_coverage.json"), None)
    if source is None:
        return {}
    directory = source.parent / "transition"
    grade = read(directory / "serial/sdd_fault_grade/production_test_grade.json")
    generation = read(directory / "atpg/transition_fault_atpg_run.json")
    readback = read(directory / "serial/native_transition_serial_readback/stil_roundtrip.json")
    sources = read(project / "input/sdd_observations.json")
    scope = _grading_scope(grade)
    sites = _ordered_sites(project, sources, grade)
    observed = counts(grade, "faults", "detected", "possibly_detected", "undetected", "ungraded_faults")
    classes = grade.get("classes")
    if isinstance(classes, dict) and isinstance(classes.get("not_modeled"), list):
        observed["not_modeled"] = len(classes["not_modeled"])
    requested = grade.get("fault_subset")
    if fault_ids(requested):
        observed["requested_faults"] = len(requested)
    structural = grade.get("transition_fault_class_counts")
    screened = grade.get("sta_screened_fault_ids")
    sta = {}
    universe = counts(grade, "faults").get("faults")
    if (universe is not None and fault_ids(screened) and len(set(screened)) == len(screened)
            and all(fault < universe for fault in screened)
            and ("fault_subset" not in grade or fault_ids(requested) and set(screened) <= set(requested))
            and (screened or grade.get("sta_screen_applied") is True)):
        sta["screened_faults"] = len(screened)
        quiet = grade.get("not_excited_fault_ids", [])
        if (fault_ids(quiet) and len(set(quiet)) == len(quiet) and all(fault < universe for fault in quiet)
                and not set(quiet) & set(screened)
                and ("fault_subset" not in grade or set(quiet) <= set(requested))):
            sta["not_excited_faults"] = len(quiet)
            sta["simulated_faults"] = (len(requested) if fault_ids(requested) else universe) - len(screened) - len(quiet)
        screened = set(screened)
        for mode in ("parallel_scan_load", "serial"):
            sample = _referenced_report(project, sources.get("sta_samples"), mode)
            subset = sample.get("fault_subset")
            simulation = sample.get("fault_simulation")
            if (sample.get("status") != "PASS" or not fault_ids(subset) or not subset
                    or len(set(subset)) != len(subset) or not set(subset) <= screened
                    or sample.get("sta_screened_fault_ids")
                    or counts(sample, "ungraded_faults", "faults") != {"ungraded_faults": 0, "faults": universe}
                    or scope is None or _grading_scope(sample) != scope
                    or not isinstance(simulation, dict) or simulation.get("mode") != mode):
                continue
            if outcomes := _outcome_counts(sample, subset, sites):
                sta[mode] = {"sampled_faults": len(subset), **outcomes}
    screen_error = grade.get("sta_screen_error")
    if isinstance(screen_error, str) and screen_error:
        sta["detail"] = screen_error
    patterns = {}
    if generation.get("verdict") == "PASS":
        compaction = generation.get("loc_compaction")
        if isinstance(compaction, dict):
            patterns["generated"], patterns["loc_cover"] = compaction.get("original"), compaction.get("selected")
        else:
            patterns["generated"] = generation.get("launch_capture_pattern_count")
    if grade.get("status") == "PASS" and fault_ids(grade.get("loc_pattern_ids")) and grade["loc_pattern_ids"]:
        patterns["serial_readback"] = len(grade["loc_pattern_ids"])
    elif readback.get("measured") is True and readback.get("errors") == 0:
        patterns["serial_readback"] = readback.get("readback_patterns")
    metrics = {"sdd_native_fault_counts": observed,
               "sdd_native_fault_class_counts": counts(structural, "clock", "control", "scan_path", "data")
               if isinstance(structural, dict) else {},
               "sdd_native_sta_screen": sta,
               "sdd_native_pattern_counts": {
                   **counts(patterns, "generated", "loc_cover", "serial_readback"),
                   **_selection_counts(project, sources, scope, sites)}}
    return {key: value for key, value in metrics.items() if value}


def descriptions(metrics):
    """Render observations with missing values distinct from measured zeros."""
    def fields(data, labels):
        return ", ".join(f"{label}={data.get(key, 'NOT_MEASURED')}" for key, label in labels)

    faults = metrics.get("sdd_native_fault_counts") or {}
    classes = metrics.get("sdd_native_fault_class_counts") or {}
    sta = metrics.get("sdd_native_sta_screen") or {}
    patterns = metrics.get("sdd_native_pattern_counts") or {}
    lines = [
        "Primary fault counts: " + fields(faults, (
            ("faults", "universe"), ("detected", "hard detected"), ("possibly_detected", "possibly detected"),
            ("undetected", "undetected"), ("not_modeled", "not modeled"), ("ungraded_faults", "ungraded")))
        + (f", requested subset={faults['requested_faults']}" if "requested_faults" in faults else ""),
        "Fault classes (full universe): " + fields(classes, (
            ("clock", "clock"), ("control", "control"), ("scan_path", "scan path"), ("data", "data"))),
        "STA screen: " + fields(sta, (("screened_faults", "screened"), ("not_excited_faults", "not excited"),
                                      ("simulated_faults", "simulated")))
        + (f" ({sta['detail']})" if "detail" in sta else ""),
        "Patterns: " + fields(patterns, (("generated", "generated"),
                                       *((("loc_cover", "kept as LOC cover"),) if "loc_cover" in patterns else ()),
                                       ("serial_readback", "serial read back"),
                                       ("selection_pool", "before selection"), ("selected", "selected")))
        + ", selector optimality=" + {True: "PROVED", False: "NOT_PROVED"}.get(
            patterns.get("selection_optimal"), "NOT_MEASURED"),
    ]
    for mode, label in (("parallel_scan_load", "parallel scan load"), ("serial", "serial")):
        lines.append(f"STA screened-fault sample ({label}): " + fields(sta.get(mode) or {}, (
            ("sampled_faults", "sampled"), ("detected", "hard detected"),
            ("possibly_detected", "possibly detected"), ("undetected", "undetected"),
            ("not_modeled", "not modeled"))))
    serial = metrics.get("sdd_native_serial_supplement")
    if serial:
        if serial.get("status") == "PASS":
            differences = {key: len(serial[key]) for key in ("serial_only_fault_ids", "parallel_only_fault_ids")
                           if isinstance(serial.get(key), list)}
            lines.append("Serial supplement (observation only): " + fields({**serial, **differences}, (
                ("faults_total", "primary universe"), ("faults_graded", "eligible graded"),
                ("serial_hard", "serial hard"), ("serial_possible", "serial possible"),
                ("parallel_hard_in_subset", "parallel hard in subset"),
                ("serial_only_fault_ids", "serial-only hard"), ("parallel_only_fault_ids", "parallel-only hard"))))
        else:
            lines.append("Serial supplement (observation only): NOT_MEASURED"
                         + (f" ({serial['detail']})" if serial.get("detail") else ""))
    return lines
