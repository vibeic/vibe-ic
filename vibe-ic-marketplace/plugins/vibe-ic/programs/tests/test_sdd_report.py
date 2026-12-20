import json

import pytest

import flow_engine as engine
from flow_engine_evidence import evidence_summary, publishing_html, publishing_text
from sdd_report import read_observations


GRADE = "serial/sdd_fault_grade/production_test_grade.json"
READBACK = "serial/native_transition_serial_readback/stil_roundtrip.json"
GENERATION = "atpg/transition_fault_atpg_run.json"
SCOPE = {"model": "transition", "top": "core", "small_delay_ps": 4000,
         "sdf": {"path": "/native/corner/core.sdf", "mtm": "TYPICAL"}}
SITES = ["a", "b", "c", "d"]
SELECTED_GRADE = "results/selection-1-parallel.grade.json"
SAMPLES = {"parallel_scan_load": "results/parallel.json", "serial": "results/serial.json"}


def put(directory, path, content):
    file = directory / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(content))


def outcomes(*, detected=(), undetected=(), not_modeled=()):
    return {
        "classes": {"detected": list(detected), "possibly_detected": [],
                    "undetected": list(undetected), "not_modeled": list(not_modeled)},
        "detected": len(detected), "possibly_detected": 0, "undetected": len(undetected),
    }


def render(metrics, table=None):
    row = {"name": "small_delay_defect_atpg", "status": "NOT_MEASURED",
           "tool_ran": True, "metrics": [], "native_metrics": metrics}
    document = {"steps": [row]}
    document["evidence_summary"] = evidence_summary(document, table)
    return publishing_text(document, table), publishing_html(document, table)


@pytest.mark.parametrize("case", ["missing", "partial", "zero"])
def test_report_keeps_missing_partial_and_zero_distinct(tmp_path, case):
    transition = tmp_path / "transition"
    if case == "partial":
        put(transition, GRADE, {"status": "NOT_MEASURED", "faults": 8, "ungraded_faults": 6,
                              "sta_screened_fault_ids": [], "sta_screen_error": "<STA failed>"})
        put(transition, GENERATION, {"verdict": "PASS", "launch_capture_pattern_count": 2})
        put(transition, READBACK, {"measured": True, "errors": 1, "readback_patterns": 0})
        put(tmp_path, "input/sdd_observations.json", {"selection": "results/selection.json"})
        put(tmp_path, "results/selection.json", {"pool": [3, 5], "patterns": [], "optimal": False})
    elif case == "zero":
        put(transition, GRADE, {**SCOPE, "status": "PASS", "faults": 8, "detected": 0, "undetected": 8,
                              "transition_fault_class_counts": {"clock": 0, "data": 8},
                              "ordered_fault_sites": SITES, "sta_screened_fault_ids": [], "sta_screen_applied": True})
        put(transition, READBACK, {"measured": True, "errors": 0, "readback_patterns": 0})
        put(tmp_path, "input/sdd_observations.json", {
            "selection": "results/selection.json", "selection_grade": SELECTED_GRADE})
        put(tmp_path, "results/selection.json", {
            "pool": [3, 5], "patterns": [], "optimal": False, "known_ids": [1]})
        put(tmp_path, "results/convergence.json", [{"patterns": [], "missing": []}])
        put(tmp_path, SELECTED_GRADE, {
            **SCOPE, "status": "PASS", "ungraded_faults": 0, "faults": 8,
            "fault_subset": [1], **outcomes(detected=["a stf"]),
            "loc_pattern_ids": [],
            "fault_simulation": {"mode": "parallel_scan_load", "patterns": 0}})
    metrics = read_observations([tmp_path / "sdd_coverage.json"], project=tmp_path)
    assert set(metrics).isdisjoint({"sdd_graded_fault_coverage"})
    text, html = render(metrics)
    for output in (text, html):
        assert f"hard detected={'0' if case == 'zero' else 'NOT_MEASURED'}" in output
        assert f"screened={'0' if case == 'zero' else 'NOT_MEASURED'}" in output
        assert f"serial read back={'0' if case == 'zero' else 'NOT_MEASURED'}" in output
        if case == "zero":
            assert "clock=0, control=NOT_MEASURED" in output
            assert "before selection=2, selected=0, selector optimality=NOT_PROVED" in output
        else:
            assert "before selection=NOT_MEASURED, selected=NOT_MEASURED" in output
    if case == "partial":
        assert "universe=8" in text and "ungraded=6" in text
        assert "generated=2" in text and "serial read back=NOT_MEASURED" in text
        assert "<STA failed>" in text and "&lt;STA failed&gt;" in html


def test_sample_and_serial_supplement_are_observations(tmp_path, monkeypatch):
    table = engine.read_json(engine.TABLE)
    row = table["steps"][72]
    assert row["name"] == "small_delay_defect_atpg"
    directory = tmp_path / "adapter" / "native_current" / "transition"
    put(directory, GRADE, {**SCOPE, "faults": 8, "detected": 2, "ordered_fault_sites": SITES,
                           "sta_screened_fault_ids": [0, 1]})
    put(directory, "sdd_fault_grade/production_test_grade.json", {"faults": 9999, "detected": 9999})
    sample = {**SCOPE, "status": "PASS", "faults": 8, "fault_subset": [0, 1], "detected": 0,
              "possibly_detected": 0, "undetected": 2, "ungraded_faults": 0,
              "classes": {"detected": [], "possibly_detected": [], "undetected": ["a str", "a stf"],
                          "not_modeled": []}}
    put(tmp_path, "input/sdd_observations.json", {"sta_samples": SAMPLES})
    put(tmp_path, SAMPLES["serial"], {**sample, "fault_simulation": {"mode": "serial"}})
    put(tmp_path, SAMPLES["parallel_scan_load"], {
        **sample, "fault_subset": [2, 3], "fault_simulation": {"mode": "parallel_scan_load"}})
    supplement = {"status": "PASS", "faults_total": 8, "faults_graded": 3, "serial_hard": 1,
                  "serial_possible": 0, "parallel_hard_in_subset": 0,
                  "serial_only_fault_ids": [4], "parallel_only_fault_ids": []}
    monkeypatch.setattr(engine, "document_value", lambda _project, item:
                        {"min": 50} if item.get("metric") == "sdd_graded_fault_coverage" else None)
    features = {"requires_sdd": True}
    primary = {"sdd_graded_fault_coverage": 25}
    native = engine.ToolResult(
        ran=True, exit_code=0, reports=[str(directory.parent / "sdd_coverage.json")],
        metrics={**primary, "sdd_native_serial_supplement": supplement})
    result = engine.finish_step(tmp_path, row, row["tool"], native, {}, features, elapsed=0)
    assert result["status"] == "FAIL"
    assert result["native_metrics"]["sdd_graded_fault_coverage"] == 25
    assert result["native_metrics"]["sdd_native_fault_counts"] == {"faults": 8, "detected": 2}
    assert result["native_metrics"]["sdd_native_sta_screen"]["serial"]["detected"] == 0
    assert "parallel_scan_load" not in result["native_metrics"]["sdd_native_sta_screen"]
    text, html = render(result["native_metrics"], table)
    for output in (text, html):
        assert "STA screened-fault sample (serial): sampled=2, hard detected=0" in output
        assert "STA screened-fault sample (parallel scan load): sampled=NOT_MEASURED" in output
        assert "serial-only hard=1, parallel-only hard=0" in output
    supplement.update(status="NOT_MEASURED", detail="partial serial subset")
    assert "NOT_MEASURED (partial serial subset)" in render(native.metrics)[0]
    assert "serial-only hard=1" not in render(native.metrics)[0]


@pytest.mark.parametrize(("grade_damage", "sample_damage", "missing_text"), [
    ({"classes": ["bad"]}, {}, "not modeled=NOT_MEASURED"),
    ({"transition_fault_class_counts": [1]}, {}, "clock=NOT_MEASURED"),
    ({"sta_screened_fault_ids": [{}]}, {}, "screened=NOT_MEASURED"),
    ({}, {"fault_subset": [{}]}, "sample (serial): sampled=NOT_MEASURED"),
    ({}, {"fault_simulation": None}, "sample (serial): sampled=NOT_MEASURED"),
    ({"sta_screen_error": {"missing_document_targets": 1}}, {}, "STA screen: screened=1"),
])
def test_malformed_observations_do_not_erase_step_73_failure(tmp_path, monkeypatch, grade_damage,
                                                           sample_damage, missing_text):
    table = engine.read_json(engine.TABLE)
    row = table["steps"][72]
    archive = tmp_path / "adapter"
    directory = archive / "transition"
    put(archive, "sdd_coverage.json", {})
    put(directory, GRADE, {
        **SCOPE, "faults": 8, "detected": 2, "sta_screened_fault_ids": [0],
        "classes": {"not_modeled": []}, "transition_fault_class_counts": {"clock": 0},
        **grade_damage,
    })
    put(tmp_path, "input/sdd_observations.json", {"sta_samples": SAMPLES})
    put(tmp_path, SAMPLES["serial"], {
        **SCOPE, "status": "PASS", "faults": 8, "fault_subset": [0],
        "detected": 0, "possibly_detected": 0, "undetected": 1, "ungraded_faults": 0,
        "classes": {"detected": [], "possibly_detected": [], "undetected": ["a str"], "not_modeled": []},
        "fault_simulation": {"mode": "serial"}, **sample_damage,
    })
    monkeypatch.setattr(engine, "document_value", lambda _project, item:
                        {"min": 50} if item.get("metric") == "sdd_graded_fault_coverage" else None)
    native = engine.ToolResult(ran=True, exit_code=0,
                               reports=[str(archive / "sdd_coverage.json"), str(directory / GRADE)],
                               metrics={"sdd_graded_fault_coverage": 25})
    result = engine.finish_step(tmp_path, row, row["tool"], native, {}, {"requires_sdd": True}, elapsed=0)
    assert result["status"] == "FAIL"
    metrics = result["native_metrics"]
    assert metrics["sdd_graded_fault_coverage"] == 25
    assert metrics["sdd_native_fault_counts"]["faults"] == 8
    assert metrics["sdd_native_fault_counts"]["detected"] == 2
    assert "detail" not in metrics.get("sdd_native_sta_screen", {})
    assert all(missing_text in output for output in render(metrics, table))


@pytest.mark.parametrize("case", [
    "intact", "repeated-id", "missing-id", "matching-short-count", "missing-class", "outside-request",
    "foreign-outcome", "no-handoff",
])
def test_sta_sample_reconciles_native_population(tmp_path, monkeypatch, case):
    table = engine.read_json(engine.TABLE)
    row = table["steps"][72]
    transition = tmp_path / "transition"
    sites = [f"pin_{index}" for index in range(6856)]
    put(transition, GRADE, {
        **SCOPE, "faults": 13712, "detected": 172, "fault_subset": [35, 80, 99, 124],
        "ordered_fault_sites": sites,
        "sta_screened_fault_ids": [35, 80, 0 if case == "outside-request" else 99],
    })
    sample = {
        **SCOPE, "status": "PASS", "faults": 13712,
        "detected": 0, "possibly_detected": 0, "undetected": 2, "ungraded_faults": 0,
        **outcomes(undetected=["pin_17 stf", "pin_40 str"], not_modeled=["pin_49 stf"]),
    }
    if case != "no-handoff":
        put(tmp_path, "input/sdd_observations.json", {"sta_samples": SAMPLES})
    put(tmp_path, SAMPLES["parallel_scan_load"], {
        **sample, "fault_subset": [35, 80, 99], "fault_simulation": {"mode": "parallel_scan_load"},
    })
    subset = {"repeated-id": [35, 80, 35], "missing-id": [35, 80],
              "matching-short-count": [35, 80], "outside-request": [35, 80, 0]}.get(case, [35, 80, 99])
    if case == "matching-short-count":
        sample["undetected"] = 1
    if case == "missing-class":
        del sample["classes"]["not_modeled"]
    if case == "foreign-outcome":
        sample["classes"]["undetected"][-1] = "pin_0 str"
    put(tmp_path, SAMPLES["serial"], {
        **sample, "fault_subset": subset, "fault_simulation": {"mode": "serial"},
    })
    coverage = 100 * 172 / 13712
    monkeypatch.setattr(engine, "document_value", lambda _project, item:
                        {"min": 0} if item.get("metric") == "sdd_graded_fault_coverage" else None)
    native = engine.ToolResult(
        ran=True, exit_code=1, reports=[str(tmp_path / "sdd_coverage.json")],
        metrics={"sdd_graded_fault_coverage": coverage},
        native_steps=[{"name": "Icarus.SmallDelayFaultGrade", "ran": True, "exit_code": 1, "status": "FAIL"}],
    )
    result = engine.finish_step(tmp_path, row, row["tool"], native, {}, {"requires_sdd": True}, elapsed=0)
    assert result["status"] == "FAIL"
    metrics = result["native_metrics"]
    assert metrics["sdd_graded_fault_coverage"] == coverage
    assert metrics["sdd_native_fault_counts"]["faults"] == 13712
    screen = metrics.get("sdd_native_sta_screen", {})
    measured = case == "intact"
    assert screen.get("screened_faults") == (None if case == "outside-request" else 3)
    assert ("serial" in screen) is measured
    for output in render(metrics, table):
        parallel = "NOT_MEASURED" if case in ("outside-request", "no-handoff") else "3"
        assert f"STA screened-fault sample (parallel scan load): sampled={parallel}" in output
        expected = "3, hard detected=0, possibly detected=0, undetected=2" if measured else (
            "NOT_MEASURED, hard detected=NOT_MEASURED, possibly detected=NOT_MEASURED, undetected=NOT_MEASURED")
        not_modeled = 1 if measured else "NOT_MEASURED"
        assert f"STA screened-fault sample (serial): sampled={expected}, not modeled={not_modeled}" in output


@pytest.mark.parametrize("case", ["complete", "mixed-outcomes", "duplicate", "different-patterns",
                                 "same-size-swap", "other-replay", "no-replay-ids"])
def test_selection_uses_the_actual_pattern_ids_and_grade(tmp_path, case):
    put(tmp_path / "transition", GRADE, {**SCOPE, "faults": 8, "ordered_fault_sites": SITES})
    put(tmp_path, "input/sdd_observations.json", {
        "selection": "results/selection.json", "selection_grade": SELECTED_GRADE})
    selected = {"duplicate": [1, 1], "different-patterns": [1, 2], "same-size-swap": [1, 2]}.get(case, [1, 3])
    put(tmp_path, "results/selection.json", {
        "pool": [1, 2, 3], "patterns": selected, "known_ids": [0, 1], "optimal": True})
    put(tmp_path, "results/convergence.json", [
        {"patterns": selected if case == "same-size-swap" else [1, 3], "missing": []}])
    result = (outcomes(detected=["a str"], undetected=["a stf"]) if case == "mixed-outcomes"
              else outcomes(detected=["a str", "a stf"]))
    replayed = [2, 3] if case == "other-replay" else [1, 3]
    put(tmp_path, SELECTED_GRADE, {
        **SCOPE, **result, "faults": 8, "status": "PASS", "ungraded_faults": 0, "fault_subset": [0, 1],
        "pattern_set": "/export-selection-1/native_transition_serial_readback/native_stil_expanded.json",
        **({"loc_pattern_ids": replayed} if case != "no-replay-ids" else {}),
        "fault_simulation": {"mode": "parallel_scan_load", "patterns": 2}})
    metrics = read_observations([tmp_path / "sdd_coverage.json"], project=tmp_path)
    expected = {"selection_pool": 3, "selected": 2} if case in ("complete", "mixed-outcomes") else {}
    if case == "complete":
        expected["selection_optimal"] = True
    assert metrics.get("sdd_native_pattern_counts", {}) == expected


def test_generated_count_is_the_full_set_before_the_loc_cover(tmp_path):
    put(tmp_path / "transition", GENERATION, {"verdict": "PASS", "launch_capture_pattern_count": 433,
                                              "loc_compaction": {"original": 6705, "selected": 433}})
    metrics = read_observations([tmp_path / "sdd_coverage.json"], project=tmp_path)
    assert metrics["sdd_native_pattern_counts"] == {"generated": 6705, "loc_cover": 433}
    text, html = render(metrics)
    assert "generated=6705, kept as LOC cover=433, serial read back=NOT_MEASURED" in text
