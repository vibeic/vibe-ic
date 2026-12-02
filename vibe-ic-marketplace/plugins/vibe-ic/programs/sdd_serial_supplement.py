"""Report serial detections alongside the primary small-delay grade."""

_SERIAL_CLASSES = {"clock", "control", "scan_path"}
_SITE_CLASSES = _SERIAL_CLASSES | {"data"}
_NATIVE_CLASSES = ("detected", "possibly_detected", "undetected", "not_modeled")


def serial_supplement(primary, sites, site_classes, *, serial_grade=None):
    """Call the opt-in native serial grader with the original eligible IDs.

    `serial_grade` receives ordered native IDs and returns their native
    report from the same expanded program, SDF, corner and defect delay.
    The primary grade remains the caller's threshold input.
    """
    if serial_grade is None:
        return None
    mode = (primary.get("fault_simulation") or {}).get("mode")
    if mode == "serial":
        return {"status": "NOT_MEASURED", "detail": "The primary grade already uses serial replay."}
    if (mode != "parallel_scan_load" or primary["status"] != "PASS"
            or "fault_subset" in primary or primary.get("not_graded_faults")):
        return {"status": "NOT_MEASURED", "detail": "No complete primary parallel grade."}

    total = 2 * len(sites)
    if (total != primary["faults"] or len(set(sites)) != len(sites)
            or set(sites) != site_classes.keys()
            or any(entry["class"] not in _SITE_CLASSES for entry in site_classes.values())):
        raise ValueError("classification does not cover the original population")
    eligible = {2 * index + polarity: f"{site} {direction}"
                for index, site in enumerate(sites)
                if site_classes[site]["class"] in _SERIAL_CLASSES
                for polarity, direction in enumerate(("str", "stf"))}
    if not eligible:
        return {"status": "NOT_MEASURED", "detail": "No clock, control or scan-path sites."}

    replay = serial_grade(tuple(eligible))
    if (replay["status"] != "PASS" or replay.get("faults") != total
            or (replay.get("fault_simulation") or {}).get("mode") != "serial"):
        return {"status": "NOT_MEASURED",
                "detail": replay.get("detail") or "No complete native serial subset grade."}
    classes = [replay.get("classes", {}).get(key, []) for key in _NATIVE_CLASSES]
    graded = {fault for faults in classes for fault in faults}
    if graded != set(eligible.values()) or sum(map(len, classes)) != len(eligible):
        return {"status": "NOT_MEASURED", "detail": "Serial records do not match the requested fault IDs."}

    serial = set(replay["classes"]["detected"])
    parallel = set(primary["classes"]["detected"]) & graded
    return {
        "status": "PASS",
        "mode": "serial",
        "faults_total": total,
        "faults_graded": len(eligible),
        "serial_hard": len(serial),
        "serial_possible": len(replay["classes"]["possibly_detected"]),
        "parallel_hard_in_subset": len(parallel),
        "serial_only_fault_ids": [fault for fault, name in eligible.items() if name in serial - parallel],
        "parallel_only_fault_ids": [fault for fault, name in eligible.items() if name in parallel - serial],
    }
