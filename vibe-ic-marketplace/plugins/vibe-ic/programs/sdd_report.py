"""Read Step 73 observations from its own transition ATPG and grading reports."""

import json
from pathlib import Path


def read(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def counts(source, *keys):
    return {key: source[key] for key in keys if type(source.get(key)) is int and source[key] >= 0}


def fault_ids(value):
    return isinstance(value, list) and all(type(item) is int and item >= 0 for item in value)


def read_observations(reports):
    # The adapter owns a fresh native work directory outside the project step directory.
    source = next((Path(path) for path in reports if Path(path).name == "sdd_coverage.json"), None)
    if source is None:
        return {}
    directory = source.parent / "transition"
    grade = read(directory / "serial/sdd_fault_grade/production_test_grade.json")
    generation = read(directory / "atpg/transition_fault_atpg_run.json")
    readback = read(directory / "serial/native_transition_serial_readback/stil_roundtrip.json")
    selection = read(directory / "selection.json")
    observed = counts(grade, "faults", "detected", "possibly_detected", "undetected", "ungraded_faults")
    classes = grade.get("classes")
    if isinstance(classes, dict) and isinstance(classes.get("not_modeled"), list):
        observed["not_modeled"] = len(classes["not_modeled"])
    if fault_ids(grade.get("fault_subset")):
        observed["requested_faults"] = len(grade["fault_subset"])
    structural = grade.get("transition_fault_class_counts")
    screened = grade.get("sta_screened_fault_ids")
    sta = {}
    universe = counts(grade, "faults").get("faults")
    if (universe is not None and fault_ids(screened) and len(set(screened)) == len(screened)
            and all(fault < universe for fault in screened)
            and (screened or grade.get("sta_screen_applied") is True)):
        sta["screened_faults"] = len(screened)
        screened = set(screened)
        for mode in ("parallel_scan_load", "serial"):
            sample = read(directory / "sta_screen" / f"{mode}.report.json")
            subset = sample.get("fault_subset")
            simulation = sample.get("fault_simulation")
            if (sample.get("status") != "PASS" or not fault_ids(subset) or not subset
                    or len(set(subset)) != len(subset) or not set(subset) <= screened
                    or sample.get("sta_screened_fault_ids")
                    or counts(sample, "ungraded_faults", "faults") != {"ungraded_faults": 0, "faults": universe}
                    or sample.get("small_delay_ps") != grade.get("small_delay_ps")
                    or not isinstance(simulation, dict) or simulation.get("mode") != mode):
                continue
            outcomes = counts(sample, "detected", "possibly_detected", "undetected")
            classes = sample.get("classes", {})
            not_modeled = classes.get("not_modeled", []) if isinstance(classes, dict) else None
            # Icarus counts simulated but unmodeled faults separately from misses.
            if (len(outcomes) == 3 and isinstance(not_modeled, list)
                    and sum(outcomes.values()) + len(not_modeled) == len(subset)):
                sta[mode] = {"sampled_faults": len(subset), **outcomes, "not_modeled": len(not_modeled)}
    screen_error = grade.get("sta_screen_error")
    if isinstance(screen_error, str) and screen_error:
        sta["detail"] = screen_error
    patterns = {}
    if generation.get("verdict") == "PASS":
        patterns["generated"] = generation.get("launch_capture_pattern_count")
    if readback.get("measured") is True and readback.get("errors") == 0:
        patterns["serial_readback"] = readback.get("readback_patterns")
    pool = selection.get("pool")
    patterns["selection_pool"] = len(pool) if isinstance(pool, list) else pool
    if isinstance(selection.get("patterns"), list):
        patterns["selected"] = len(selection["patterns"])
    if type(selection.get("optimal")) is bool:
        patterns["selection_optimal"] = selection["optimal"]
    metrics = {"sdd_native_fault_counts": observed,
               "sdd_native_fault_class_counts": counts(structural, "clock", "control", "scan_path", "data")
               if isinstance(structural, dict) else {},
               "sdd_native_sta_screen": sta,
               "sdd_native_pattern_counts": {
                   **counts(patterns, "generated", "serial_readback", "selection_pool", "selected"),
                   **({"selection_optimal": patterns["selection_optimal"]} if "selection_optimal" in patterns else {})}}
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
        "STA screen: " + fields(sta, (("screened_faults", "screened"),))
        + (f" ({sta['detail']})" if "detail" in sta else ""),
        "Patterns: " + fields(patterns, (("generated", "generated"), ("serial_readback", "serial read back"),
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
