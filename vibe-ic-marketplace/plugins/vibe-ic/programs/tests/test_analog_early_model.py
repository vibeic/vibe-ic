"""flow109 base_A6.early_model_correlation: the original comparison (full population, native unit)
without the approval/hash layer; no declaration -> NOT_MEASURED METRIC_AUTHORITY_ABSENT."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))
import flow_engine


def _check():
    row = next(step for step in json.loads((PROGRAMS.parent / "flow/steps.json").read_text())["steps"]
               if step["name"] == "analog_pre_layout_nominal_performance")
    return [check for check in row["checks"] if check["metric"] == "early_model_correlation"]


def _native(**points):
    """unit_alpha native block: name -> (value, native unit)."""
    return {"unit_alpha": {"attributed_measurements": [
        {"name": name, "native_value": value, "native_unit": unit, "status": "PASS"}
        for name, (value, unit) in points.items()]}}


def _declare(root, points=("vout",), *, limit=None, reference_value=0.6, unit="V", reference_unit="V",
             reference="input/early.json"):
    (root / "requirements/base_A6").mkdir(parents=True)
    (root / "input").mkdir(exist_ok=True)
    (root / "input/early.json").write_text(json.dumps({
        "measurements": {"unit_alpha": {name: reference_value for name in points}},
        "units": {"unit_alpha": {name: reference_unit for name in points}}}))
    (root / "requirements/base_A6/early_model_correlation.json").write_text(json.dumps({
        "reference": reference, "limits": {"unit_alpha": {name: limit or {"max": 0.01} for name in points}},
        "units": {"unit_alpha": {name: unit for name in points}}}))


def _grade(root, native):
    return flow_engine.measure(_check(), native, {}, {"has_analog": True}, root)


def test_no_declared_early_model_is_not_measured_authority_absent(tmp_path):
    rows = _grade(tmp_path, _native(vout=(0.6, "V")))
    assert [row["status"] for row in rows] == ["NOT_MEASURED"]
    assert rows[0]["missing"] == "METRIC_AUTHORITY_ABSENT: requirements/base_A6/early_model_correlation.json"
    assert rows[0]["source"] == _check()[0]["source"]


@pytest.mark.parametrize("native,expected", [(0.605, "PASS"), (0.65, "FAIL")])
def test_full_declaration_is_graded_against_the_declared_limit(tmp_path, native, expected):
    _declare(tmp_path)
    rows = _grade(tmp_path, _native(vout=(native, "V")))
    assert [(row["metric"], row["status"]) for row in rows] == [("early_model_correlation.unit_alpha.vout", expected)]
    assert rows[0]["value"] == pytest.approx(abs(native - 0.6))
    assert rows[0]["source"] == _check()[0]["source"]


def test_partial_declaration_is_one_not_measured_row_naming_uncovered_points(tmp_path):
    _declare(tmp_path, ("vout",))
    native = _native(vout=(0.6, "V"), iq=(3e-5, "A"))
    native["unit_beta"] = {"attributed_measurements": [{"name": "gain", "native_value": 2.0, "native_unit": "1"}]}
    rows = _grade(tmp_path, native)
    assert [row["status"] for row in rows] == ["NOT_MEASURED"]
    assert "unit_alpha.iq" in rows[0]["missing"] and "unit_beta.gain" in rows[0]["missing"]
    assert rows[0]["uncovered"] == ["unit_alpha.iq", "unit_beta.gain"]


def test_declared_point_without_native_value_is_not_measured(tmp_path):
    _declare(tmp_path, ("vout", "iq"))
    rows = _grade(tmp_path, _native(vout=(0.6, "V")))
    assert [row["status"] for row in rows] == ["NOT_MEASURED"]
    assert "unit_alpha.iq" in rows[0]["missing"]


def test_native_unit_mismatch_fails(tmp_path):
    _declare(tmp_path, unit="mV", reference_unit="mV")
    rows = _grade(tmp_path, _native(vout=(0.6, "V")))
    assert [row["status"] for row in rows] == ["FAIL"]
    assert "native unit" in rows[0]["reason"]


@pytest.mark.parametrize("case", ["native_nonfinite", "native_unit_absent", "reference_absent", "unit_mismatch",
                                  "limit_malformed", "declaration_damaged", "reference_outside"])
def test_declared_early_model_bad_inputs_are_not_measured(tmp_path, case):
    native = _native(vout=(float("nan") if case == "native_nonfinite" else 0.6,
                           None if case == "native_unit_absent" else "V"))
    _declare(tmp_path, unit="V", reference_unit="mV" if case == "unit_mismatch" else "V",
             limit={"max": "0.01"} if case == "limit_malformed" else None,
             reference="../outside.json" if case == "reference_outside" else "input/early.json")
    if case == "reference_absent":
        (tmp_path / "input/early.json").unlink()
    if case == "declaration_damaged":
        path = tmp_path / "requirements/base_A6/early_model_correlation.json"
        path.write_text(path.read_text()[:20])
    rows = _grade(tmp_path, native)
    assert rows and all(row["status"] == "NOT_MEASURED" for row in rows), rows
    assert all(row.get("missing") for row in rows)



# --- extended declaration: source, model role, tolerance basis, not-predicted points, per-block "not needed" ---
import datetime

import analog_early_model as early

DECLARED = "requirements/base_A6/early_model_correlation.json"
SOURCE = {"model": "unit loop equations", "version": "schema 1"}
MARK = {"role": early.MODEL_REFERENCE_ROLE}


def _study(model=9.0, measured=6.0, field="ideal_quantization_bound", marked=True):
    """A native block whose study record carries the flow model value beside the measurement."""
    # like the converter's record, the study also carries a value (`ratio`) that is not a native attributed point
    return {"unit_alpha": {
        "attributed_measurements": [{"name": "res", "native_value": measured, "native_unit": "bit"},
                                    {"name": "iq", "native_value": 3e-5, "native_unit": "A"}],
        "native_measurement_studies": [{"measurements": {"res": measured, "ratio": 40.0},
                                        field: {"res": model, "ratio": 60.0, **(MARK if marked else {})}}]}}


def _plain(**points):
    """Native blocks with no flow model value: block.name -> (value, unit)."""
    blocks = {}
    for key, (value, unit) in points.items():
        block, name = key.split("__")
        blocks.setdefault(block, {"attributed_measurements": []})["attributed_measurements"].append(
            {"name": name, "native_value": value, "native_unit": unit})
    return blocks


def _extended(root, **body):
    path = root / DECLARED
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body))


def _reference(root, values, units, name="input/early.json"):
    (root / "input").mkdir(exist_ok=True)
    (root / name).write_text(json.dumps({"measurements": values, "units": units}))
    return name


def _tolerance(**changes):
    """The tolerance for the flow's model value, with the point the loop does not predict."""
    body = {"limits": {"unit_alpha": {"res": {"max": 3.5}}}, "units": {"unit_alpha": {"res": "bit"}},
            "limit_basis": "error budget EB-1", "limit_decided_by": "design owner", "limit_date": "2026-12-02",
            "not_predicted": {"unit_alpha": {"iq": "the loop equations carry no supply current"}}}
    body.update(changes)
    return {key: value for key, value in body.items() if value is not None}


def _register(root, block="unit_alpha", loop=True):
    directory = root / "phase3/analog" / block
    directory.mkdir(parents=True, exist_ok=True)
    return early.register_source(directory, {"block": block, **({"loop_declaration": {
        "schema": 1, "family": "CIFB", "order": 2}} if loop else {})})


def _statuses(rows):
    return sorted(row["status"] for row in rows)


def _closed(rows):
    """The statuses that decide the step (OBSERVED rows are moved to observations by the engine)."""
    assert rows and any(row["status"] != "OBSERVED" for row in rows), "the check returned no row of its own"
    return sorted({row["status"] for row in rows if row["status"] != "OBSERVED"})


def _missing(rows):
    return " | ".join(row.get("missing", "") for row in rows)


def test_registered_source_without_a_declaration_is_open_and_reports_the_observed_difference(tmp_path):
    assert _register(tmp_path).is_file()
    rows = _grade(tmp_path, _study())
    assert _statuses(rows) == ["NOT_MEASURED", "NOT_MEASURED", "OBSERVED"]
    point = next(row for row in rows if row["metric"].endswith(".res"))
    assert (point["reference_value"], point["native_value"], point["observed_difference"]) == (9.0, 6.0, 3.0)
    assert point["value"] is None and point["limit"] is None
    for text in ("registered by the topology step", "tolerance not declared", "early model 9 bit", "native 6 bit"):
        assert text in point["missing"]
    assert "unit_alpha.iq" in rows[0]["missing"]             # the point the model does not cover is named
    seen = next(row for row in rows if row["status"] == "OBSERVED")
    assert seen["value"] == 3.0 and seen["metric"].endswith(".observed_difference")
    native = flow_engine.ToolResult(True, 0, {}, [], "")
    assert flow_engine.evaluate(native, [row for row in rows if row["status"] != "OBSERVED"]) == "NOT_MEASURED"


def test_registration_follows_the_loop_declaration(tmp_path):
    path = _register(tmp_path)
    assert json.loads(path.read_text())["source"]["version"] == "loop_declaration schema 1, CIFB order 2"
    assert _register(tmp_path, loop=False) is None and not path.exists()       # STALE registration is removed
    rows = _grade(tmp_path, _study())
    assert [row["missing"] for row in rows] == [f"METRIC_AUTHORITY_ABSENT: {DECLARED}"]


def test_nothing_declared_and_nothing_registered_is_unchanged(tmp_path):
    rows = _grade(tmp_path, _study())
    assert rows == [{**_check()[0], "metric": "early_model_correlation", "value": None, "limit": None,
                     "status": "NOT_MEASURED", "missing": f"METRIC_AUTHORITY_ABSENT: {DECLARED}"}]


def test_the_capture_marks_its_ideal_reference_with_the_role_the_comparison_requires():
    import analog_incremental_capture as capture
    bound = capture.ideal_quantization_bound([], {}, 0, 0)        # refused inputs: no mark, no value
    assert "role" not in bound and bound["status"] == "NOT_MEASURED"
    assert capture.MODEL_REFERENCE_ROLE == early.MODEL_REFERENCE_ROLE == "architecture quantization reference, not a limit"


@pytest.mark.parametrize("registered", [True, False])
@pytest.mark.parametrize("measured,expected", [(6.0, "PASS"), (5.0, "FAIL")])
def test_declared_tolerance_grades_the_flow_model_value(tmp_path, measured, expected, registered):
    if registered:
        _register(tmp_path)
    _extended(tmp_path, **_tolerance())
    rows = _grade(tmp_path, _study(measured=measured))
    assert [(row["metric"], row["status"]) for row in rows] == [("early_model_correlation.unit_alpha.res", expected)]
    assert rows[0]["value"] == pytest.approx(9.0 - measured) and rows[0]["limit"] == {"max": 3.5}
    assert rows[0]["limit_basis"] == "error budget EB-1" and "model_role" not in rows[0]
    assert rows[0]["not_predicted"] == {"unit_alpha.iq": "the loop equations carry no supply current"}
    assert ("unit_alpha" in rows[0]["flow_registered_sources"]) is registered


def test_declared_source_shows_its_role_as_declared_and_grades_its_own_points(tmp_path):
    reference = _reference(tmp_path, {"unit_alpha": {"iq": 2.9e-5}}, {"unit_alpha": {"iq": "A"}})
    _extended(tmp_path, **_tolerance(source=SOURCE, model_role="predictive", reference=reference, not_predicted=None,
                                     limits={"unit_alpha": {"res": {"max": 3.5}, "iq": {"max": 2e-6}}},
                                     units={"unit_alpha": {"res": "bit", "iq": "A"}}))
    rows = _grade(tmp_path, _study())
    assert [(row["name"], row["status"]) for row in rows] == [("iq", "PASS"), ("res", "PASS")]
    assert rows[0]["model_role"] == "predictive" and rows[0]["model_role_basis"] == "as declared"
    assert rows[0]["model_source"] == SOURCE


def test_declared_source_without_tolerance_is_open(tmp_path):
    reference = _reference(tmp_path, {"blk": {"vout": 0.6}}, {"blk": {"vout": "V"}})
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference=reference, blocks={"blk": HAS_MODEL})
    rows = _grade(tmp_path, _plain(blk__vout=(0.65, "V")))
    assert _statuses(rows) == ["NOT_MEASURED", "OBSERVED"]
    assert rows[0]["block_answers"] == {"blk": HAS_MODEL}
    assert "role predictive as declared" in rows[0]["missing"] and rows[0]["observed_difference"] == pytest.approx(0.05)


# The reviewer's three cases (review of 12d5b5db): each PASSED or vanished before the guard; main is NOT_MEASURED.
@pytest.mark.parametrize("registered", [False, True])
def test_b1_the_measurement_cannot_be_named_as_the_model_value(tmp_path, registered):
    if registered:
        _register(tmp_path)
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference={"native_study_field": "measurements"},
              limits={"unit_alpha": {"res": {"max": 0.001}, "iq": {"max": 0.001}}},
              units={"unit_alpha": {"res": "bit", "iq": "A"}}, limit_basis="error budget", limit_decided_by="design owner", limit_date="2026-12-02")
    rows = _grade(tmp_path, _study(marked=registered))
    assert _closed(rows) == ["NOT_MEASURED"] and "'measurements' is not a model value" in _missing(rows)


@pytest.mark.parametrize("field", ["measurements", "ideal_quantization_bound", "decoder", "absent_field"])
def test_b1_only_a_field_the_producer_marked_is_a_run_record_reference(tmp_path, field):
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference={"native_study_field": field},
              **_tolerance())
    study = _study(marked=False)                      # same numbers, no producer mark: 6 vs 9 bit under 3.5 would PASS
    study["unit_alpha"]["native_measurement_studies"][0]["decoder"] = {"res": 6.0}
    rows = _grade(tmp_path, study)
    assert _closed(rows) == ["NOT_MEASURED"] and f"{field!r} is not a model value" in _missing(rows)


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("reference", ["file", "field"])
def test_b2_a_declaration_that_grades_nothing_does_not_close_the_check(tmp_path, reference, registered):
    if registered:
        _register(tmp_path, "blk")
    everything = {"blk": {"vout": "n/a", "iq": "n/a"}}
    _extended(tmp_path, source=SOURCE, model_role="predictive", limit_basis="error budget", limit_decided_by="design owner", limit_date="2026-12-02",
              reference=(_reference(tmp_path, {}, {}) if reference == "file" else {"native_study_field": "nonexistent"}),
              limits={"blk": {}}, units={}, not_predicted=everything)
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V"), blk__iq=(3e-5, "A")))
    assert _closed(rows) == ["NOT_MEASURED"], rows


def test_b2_no_predicted_point_and_no_limit_is_not_measured_and_says_so(tmp_path):
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference=_reference(tmp_path, {}, {}),
              not_predicted={"blk": {"vout": "n/a"}})
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V")))
    assert _closed(rows) == ["NOT_MEASURED"] and "predicts no point and grades none" in _missing(rows)


def test_b2_an_empty_legacy_population_still_returns_the_check_row(tmp_path):
    _reference(tmp_path, {}, {})
    (tmp_path / "requirements/base_A6").mkdir(parents=True)
    (tmp_path / DECLARED).write_text(json.dumps({"reference": "input/early.json", "limits": {"blk": {}}, "units": {}}))
    rows = _grade(tmp_path, {})
    assert _closed(rows) == ["NOT_MEASURED"] and "grades no point" in _missing(rows)


@pytest.mark.parametrize("registered", [True, False])
def test_b3_not_predicted_cannot_drop_a_point_the_flow_computes(tmp_path, registered):
    if registered:
        _register(tmp_path)
    reference = _reference(tmp_path, {"unit_alpha": {"iq": 3e-5}}, {"unit_alpha": {"iq": "A"}})
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference=reference,
              limits={"unit_alpha": {"iq": {"max": 0.001}}}, units={"unit_alpha": {"iq": "A"}},
              limit_basis="error budget", limit_decided_by="design owner", limit_date="2026-12-02",
              not_predicted={"unit_alpha": {"res": "model does not predict it"}})
    rows = _grade(tmp_path, _study())
    assert _closed(rows) == ["NOT_MEASURED"]
    assert "whose model value the flow computes: unit_alpha.res" in _missing(rows)


def test_b3_a_flow_computed_point_left_out_of_the_limits_is_not_compared_and_keeps_the_check_open(tmp_path):
    _register(tmp_path)
    reference = _reference(tmp_path, {"unit_alpha": {"iq": 3e-5}}, {"unit_alpha": {"iq": "A"}})
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference=reference,
              limits={"unit_alpha": {"iq": {"max": 0.001}}}, units={"unit_alpha": {"iq": "A"}},
              limit_basis="error budget", limit_decided_by="design owner", limit_date="2026-12-02")
    rows = _grade(tmp_path, _study())
    assert _closed(rows) == ["NOT_MEASURED", "PASS"]        # the declared point is graded; the step cannot pass
    assert "no declared tolerance and no stated reason are not compared: unit_alpha.res" in _missing(rows)
    assert [row["name"] for row in rows if row["status"] == "PASS"] == ["iq"]


@pytest.mark.parametrize("form", ["extended", "legacy"])
def test_b3_a_reference_file_cannot_replace_the_flow_model_value(tmp_path, form):
    _register(tmp_path)
    reference = _reference(tmp_path, {"unit_alpha": {"res": 6.0, "iq": 3e-5}}, {"unit_alpha": {"res": "bit", "iq": "A"}})
    body = {"reference": reference, "limits": {"unit_alpha": {"res": {"max": 0.5}, "iq": {"max": 0.001}}},
            "units": {"unit_alpha": {"res": "bit", "iq": "A"}}}
    if form == "extended":
        body.update(source=SOURCE, model_role="predictive", limit_basis="error budget", limit_decided_by="design owner", limit_date="2026-12-02")
    _extended(tmp_path, **body)
    rows = _grade(tmp_path, _study())            # 6 bit against the file's own 6 bit would PASS
    assert _closed(rows) == ["NOT_MEASURED"]
    assert "another value for points whose model value the flow computes: unit_alpha.res" in _missing(rows)


def test_legacy_declaration_that_agrees_with_the_flow_value_keeps_its_path(tmp_path):
    _register(tmp_path)
    reference = _reference(tmp_path, {"unit_alpha": {"res": 9.0, "iq": 3e-5}}, {"unit_alpha": {"res": "bit", "iq": "A"}})
    _extended(tmp_path, reference=reference, limits={"unit_alpha": {"res": {"max": 3.5}, "iq": {"max": 0.001}}},
              units={"unit_alpha": {"res": "bit", "iq": "A"}})
    assert [(row["name"], row["status"]) for row in _grade(tmp_path, _study())] == [("iq", "PASS"), ("res", "PASS")]


NOT_NEEDED = {"required": False, "reason": "a resistor divider has no behaviour to model",
              "decided_by": "design owner", "date": "2026-12-02"}
HAS_MODEL = {"required": True, "reason": "the system model predicts its output level",
             "decided_by": "design owner", "date": "2026-12-02"}


def _unresolved(case):
    """A registered block whose run record does not hold exactly one marked model value."""
    study = _study()
    if case == "unavailable":       # the capture could not compute it: it writes a status and no mark
        study["unit_alpha"]["native_measurement_studies"][0]["ideal_quantization_bound"] = {
            "status": "NOT_MEASURED", "detail": "ideal quantization bound unavailable"}
    if case == "two_values":
        study["unit_alpha"]["native_measurement_studies"].append(
            {"measurements": {"res": 6.0}, "ideal_quantization_bound": {"res": 8.0, **MARK}})
    return study


@pytest.mark.parametrize("case", ["unavailable", "two_values"])
@pytest.mark.parametrize("form", ["skip_the_point", "fitted_extended", "fitted_legacy", "tolerance_only"])
def test_c1_registered_block_without_one_model_value_is_never_skipped_replaced_or_graded(tmp_path, case, form):
    _register(tmp_path)
    fitted = {"unit_alpha": {"res": 6.0, "iq": 3e-5}}
    units = {"unit_alpha": {"res": "bit", "iq": "A"}}
    extended = dict(source=SOURCE, model_role="predictive", limit_basis="error budget", limit_decided_by="design owner", limit_date="2026-12-02")
    if form == "skip_the_point":
        body = dict(extended, reference=_reference(tmp_path, {"unit_alpha": {"iq": 3e-5}}, {"unit_alpha": {"iq": "A"}}),
                    limits={"unit_alpha": {"iq": {"max": 0.001}}}, units=units, not_predicted={"unit_alpha": {"res": "no"}})
    elif form == "tolerance_only":
        body = _tolerance()
    else:
        body = dict(reference=_reference(tmp_path, fitted, units),
                    limits={"unit_alpha": {"res": {"max": 0.5}, "iq": {"max": 0.001}}}, units=units)
        if form == "fitted_extended":
            body.update(extended)
    _extended(tmp_path, **body)
    rows = _grade(tmp_path, _unresolved(case))        # without the guard: PASS on every graded point
    assert _closed(rows) == ["NOT_MEASURED"], rows
    assert "holds an early model for unit_alpha" in _missing(rows) and rows[0]["unresolved_blocks"] == ["unit_alpha"]


@pytest.mark.parametrize("case", ["unavailable", "two_values"])
def test_c1_registered_block_without_one_model_value_and_no_declaration_names_the_block(tmp_path, case):
    _register(tmp_path)
    rows = _grade(tmp_path, _unresolved(case))
    assert _statuses(rows) == ["NOT_MEASURED"] and "holds an early model for unit_alpha" in _missing(rows)


@pytest.mark.parametrize("held", ["loop_in_topology", "loop_and_stale_value", "no_loop"])
def test_c1_a_block_that_declares_a_loop_cannot_be_exempted_or_skipped_without_its_model_value(tmp_path, held):
    """A state made before the topology step registered sources: the loop declaration itself protects the block."""
    directory = tmp_path / "phase3/analog/unit_alpha"
    directory.mkdir(parents=True)
    (directory / "topology.json").write_text(json.dumps(
        {"block": "unit_alpha", **({} if held == "no_loop" else {"loop_declaration": {"schema": 1, "family": "CIFB"}})}))
    study = _unresolved("unavailable")
    _extended(tmp_path, blocks={"unit_alpha": NOT_NEEDED})
    rows = _grade(tmp_path, study)
    if held == "no_loop":
        assert _closed(rows) == ["NOT_APPLICABLE"]
        return
    assert _closed(rows) == ["NOT_MEASURED"] and "its topology declares a loop" in _missing(rows)
    reference = _reference(tmp_path, {"unit_alpha": {"iq": 3e-5}}, {"unit_alpha": {"iq": "A"}})
    _extended(tmp_path, source=SOURCE, model_role="predictive", limit_basis="error budget", limit_decided_by="design owner", limit_date="2026-12-02",
              reference=reference, limits={"unit_alpha": {"iq": {"max": 0.001}}}, units={"unit_alpha": {"iq": "A"}},
              not_predicted={"unit_alpha": {"res": "no"}})
    rows = _grade(tmp_path, study)
    assert _closed(rows) == ["NOT_MEASURED"] and "holds an early model for unit_alpha" in _missing(rows)


def test_c2_a_date_is_recorded_not_judged_against_the_host_clock(tmp_path):
    _register(tmp_path)
    _extended(tmp_path, **_tolerance(limit_date="2099-01-01"))
    rows = _grade(tmp_path, _study())
    assert [(row["status"], row["limit_date"]) for row in rows] == [("PASS", "2099-01-01")]
    assert "today" not in Path(early.__file__).read_text()


@pytest.mark.parametrize("change,needle", [
    ({"limit_basis": None}, "limit_basis"),
    ({"limit_basis": "  "}, "limit_basis"),
    ({"limit_decided_by": None}, "limit_decided_by"),
    ({"limit_decided_by": " "}, "limit_decided_by"),
    ({"limits": None, "units": None, "limit_basis": None, "limit_date": None}, "none are declared"),
    ({"limit_date": "next week"}, "limit_date"),
    ({"not_predicted": {"unit_alpha": {"iq": ""}}}, "malformed"),
    ({"not_predicted": {"unit_alpha": {}}}, "at least one"),
    ({"limits": {"unit_alpha": {}}}, "at least one"),
    ({"limits": {"unit_alpha": {"res": {"max": 3.5}, "iq": {"max": 1.0}}}}, "unit_alpha.iq"),
    ({"limits": {"unit_alpha": {"res": {"max": "3.5"}}}}, "malformed"),
    ({"units": {"unit_alpha": {"res": "dB"}}}, "differ"),
    ({"units": None}, "units"),
    ({"model_role": "predictive"}, "none is declared"),
    ({"reference": "input/early.json"}, "none is declared"),
    ({"source": SOURCE, "model_role": "descriptive", "reference": {"native_study_field": "ideal_quantization_bound"}},
     "descriptive model"),
    ({"source": SOURCE, "reference": {"native_study_field": "ideal_quantization_bound"}}, "model_role"),
    ({"source": SOURCE, "model_role": "golden", "reference": {"native_study_field": "ideal_quantization_bound"}},
     "model_role"),
    ({"source": {"model": "unit loop equations"}, "model_role": "predictive",
      "reference": {"native_study_field": "ideal_quantization_bound"}}, "version"),
    ({"source": SOURCE, "model_role": "predictive",
      "reference": {"native_study_field": "ideal_quantization_bound", "scale": 2}}, "reference"),
    ({"source": SOURCE, "model_role": "predictive", "reference": "input/missing.json"}, "unreadable"),
    ({"source": SOURCE, "model_role": "predictive", "reference": "../outside.json"}, "outside"),
    ({"approved_by": "someone"}, "keys not accepted: approved_by"),
    ({"required": False, "reason": "r", "decided_by": "d", "date": "2026-12-02"}, "per block"),
])
def test_extended_declaration_guards_never_grade(tmp_path, change, needle):
    _extended(tmp_path, **_tolerance(**change))
    rows = _grade(tmp_path, _study())            # 6 bit against 9 bit would PASS the declared 3.5 bit tolerance
    assert _closed(rows) == ["NOT_MEASURED"], rows
    assert needle in _missing(rows), rows


@pytest.mark.parametrize("case", ["damaged", "zero", "short", "two_values", "native_nonfinite", "unit_absent"])
def test_open_state_bad_inputs_stay_not_measured(tmp_path, case):
    _register(tmp_path)
    study = _study()
    if case == "damaged":
        (tmp_path / "phase3/analog/unit_alpha" / early.REGISTRATION).write_text('{"source": {"model": "ide')
    if case == "zero":
        study = {"unit_alpha": {"attributed_measurements": [], "native_measurement_studies": []}}
    if case == "short":
        study["unit_alpha"]["native_measurement_studies"] = [{"measurements": {"res": 6.0}}]
    if case == "two_values":
        study["unit_alpha"]["native_measurement_studies"].append(
            {"measurements": {"res": 6.0}, "ideal_quantization_bound": {"res": 8.0, **MARK}})
    if case == "native_nonfinite":
        study["unit_alpha"]["attributed_measurements"][0]["native_value"] = float("inf")
    if case == "unit_absent":
        study["unit_alpha"]["attributed_measurements"][0]["native_unit"] = None
    rows = _grade(tmp_path, study)
    assert _statuses(rows) == ["NOT_MEASURED"] and rows[0]["missing"], rows


def test_owner_declares_a_block_needs_no_early_model_is_not_applicable_with_the_reason(tmp_path):
    _extended(tmp_path, blocks={"blk": NOT_NEEDED})
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V")))
    assert [(row["metric"], row["status"]) for row in rows] == [("early_model_correlation.blk", "NOT_APPLICABLE")]
    for text in ("blk", NOT_NEEDED["reason"], "design owner", "2026-12-02"):
        assert text in rows[0]["reason"]


def test_not_needed_is_per_block_and_leaves_the_other_blocks_open(tmp_path):
    _extended(tmp_path, blocks={"blk": NOT_NEEDED})
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V"), other__gain=(2.0, "1")))
    assert _statuses(rows) == ["NOT_APPLICABLE", "NOT_MEASURED", "NOT_MEASURED"]
    assert "no early-model source is declared for: other" in _missing(rows)
    assert "no answer whether other has an early model" in _missing(rows)


def test_not_needed_block_beside_a_block_graded_on_the_flow_value(tmp_path):
    _register(tmp_path)
    _extended(tmp_path, blocks={"blk": NOT_NEEDED}, **_tolerance())
    study = {**_study(), **_plain(blk__vout=(0.6, "V"))}
    assert [(row["metric"].split(".", 1)[1], row["status"]) for row in _grade(tmp_path, study)] == [
        ("blk", "NOT_APPLICABLE"), ("unit_alpha.res", "PASS")]


@pytest.mark.parametrize("entry,needle", [
    ({"reason": ""}, "reason"), ({"reason": None}, "exactly"), ({"decided_by": None}, "exactly"),
    ({"date": None}, "exactly"), ({"date": "12/02"}, "date"),
    ({"required": "no"}, "exactly"), ({"required": 0}, "exactly"), ({"required": None}, "exactly"),
    ({"limit_basis": "none needed"}, "keys not accepted: limit_basis"),
    ({"model_role": "predictive"}, "keys not accepted: model_role"),
])
def test_incomplete_or_contradictory_not_needed_entry_is_refused_by_name(tmp_path, entry, needle):
    _extended(tmp_path, blocks={"blk": {key: value for key, value in {**NOT_NEEDED, **entry}.items()
                                         if value is not None}})
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V")))
    assert _closed(rows) == ["NOT_MEASURED"] and needle in _missing(rows), rows


@pytest.mark.parametrize("extra,needle", [
    ({"limits": {"blk": {"vout": {"max": 1}}}, "units": {"blk": {"vout": "V"}}, "limit_basis": "b",
      "limit_decided_by": "owner", "limit_date": "2026-12-02"}, "also named under limits"),
    ({"not_predicted": {"blk": {"vout": "n/a"}}}, "also named under not_predicted"),
    ({"limit_basis": "none"}, "none are declared"),
    ({"reason": "simple", "decided_by": "owner", "date": "2026-12-02", "required": False}, "per block"),
    ({"blocks": {}}, "must name each block"),
    ({"blocks": {"ghost": NOT_NEEDED}}, "ghost is not a block"),
])
def test_keys_that_contradict_a_not_needed_block_are_refused_by_name(tmp_path, extra, needle):
    _extended(tmp_path, **{"blocks": {"blk": NOT_NEEDED}, **extra})
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V")))
    assert _closed(rows) == ["NOT_MEASURED"] and needle in _missing(rows), rows


@pytest.mark.parametrize("held", ["registered", "flow_value", "both"])
def test_not_needed_is_refused_when_the_flow_holds_a_model_for_the_block(tmp_path, held):
    _extended(tmp_path, blocks={"unit_alpha": NOT_NEEDED})
    if held in ("registered", "both"):
        _register(tmp_path)
    rows = _grade(tmp_path, _study(marked=held != "registered"))
    assert _closed(rows) == ["NOT_MEASURED"], rows
    assert "holds a reference model for it" in rows[0]["missing"] and rows[0]["reference_models_held"]


def test_topology_step_registers_the_source_of_a_block_whose_loop_it_declares(tmp_path):
    pytest.importorskip("scipy", reason="the loop producer needs SciPy")
    from _analog_producer_fixture import A1, A2, bdir, block, make_project, run_prog
    from test_analog_ciff import _emit
    project, ir = _emit(tmp_path / "loop")
    registered = early.registered_sources(project, {"mod_alpha": {}})
    assert ir["loop_declaration"]["family"] in registered["mod_alpha"]["version"]
    plain = make_project(tmp_path / "plain", [block("blk_alpha", "comparator")])
    run_prog(A1, plain)
    assert run_prog(A2, plain).returncode == 0
    assert (bdir(plain, "blk_alpha") / "topology.json").is_file()
    assert not (bdir(plain, "blk_alpha") / early.REGISTRATION).exists()


# Action 6, second half: every native block answers "is there an early model, and if not why".

def test_a_block_that_says_nothing_is_not_measured_by_name_and_never_not_applicable(tmp_path):
    _register(tmp_path)
    _extended(tmp_path, **_tolerance())
    rows = _grade(tmp_path, {**_study(measured=5.0), **_plain(ldo__vout=(1.2, "V"))})
    assert "NOT_APPLICABLE" not in _statuses(rows)
    unanswered = [row for row in rows if row.get("unanswered_blocks")]
    assert [row["unanswered_blocks"] for row in unanswered] == [["ldo"]]
    assert "no answer whether ldo has an early model" in unanswered[0]["missing"]
    assert _closed(rows) == ["FAIL", "NOT_MEASURED"]                # the graded point still fails by name
    assert [row["metric"] for row in rows if row["status"] == "FAIL"] == ["early_model_correlation.unit_alpha.res"]


def test_a_block_that_says_nothing_without_a_tolerance_is_not_measured(tmp_path):
    _extended(tmp_path, source=SOURCE, model_role="predictive",
              reference=_reference(tmp_path, {"blk": {"vout": 0.6}}, {"blk": {"vout": "V"}}))
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V")))
    assert _closed(rows) == ["NOT_MEASURED"] and "no answer whether blk has an early model" in _missing(rows)


def test_a_block_answering_yes_is_graded_on_its_declared_model(tmp_path):
    reference = _reference(tmp_path, {"blk": {"vout": 0.6}}, {"blk": {"vout": "V"}})
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference=reference, blocks={"blk": HAS_MODEL},
              limits={"blk": {"vout": {"max": 0.1}}}, units={"blk": {"vout": "V"}}, limit_basis="error budget",
              limit_decided_by="design owner", limit_date="2026-12-02")
    rows = _grade(tmp_path, _plain(blk__vout=(0.65, "V")))
    assert [(row["metric"], row["status"]) for row in rows] == [("early_model_correlation.blk.vout", "PASS")]
    assert rows[0]["block_answers"] == {"blk": HAS_MODEL} and rows[0]["limit_decided_by"] == "design owner"


def test_a_block_answering_yes_without_a_model_value_is_not_measured_not_exempt(tmp_path):
    _extended(tmp_path, blocks={"blk": HAS_MODEL})
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V")))
    assert _closed(rows) == ["NOT_MEASURED"] and "NOT_APPLICABLE" not in _statuses(rows)
    assert "no early-model source is declared for: blk" in _missing(rows)


@pytest.mark.parametrize("entry,needle", [
    ({"reason": ""}, "reason"), ({"reason": None}, "exactly"), ({"decided_by": " "}, "decided"),
    ({"decided_by": None}, "exactly"), ({"date": "soon"}, "date"), ({"required": "yes"}, "exactly"),
    ({"required": 1}, "exactly"), ({"limits": {}}, "keys not accepted: limits"),
])
def test_incomplete_yes_answer_is_refused_by_name(tmp_path, entry, needle):
    _extended(tmp_path, blocks={"blk": {key: value for key, value in {**HAS_MODEL, **entry}.items()
                                         if value is not None}})
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V")))
    assert _closed(rows) == ["NOT_MEASURED"] and needle in _missing(rows), rows


def test_a_yes_answer_for_a_block_the_flow_holds_a_model_for_agrees_and_is_graded(tmp_path):
    _register(tmp_path)
    _extended(tmp_path, blocks={"unit_alpha": HAS_MODEL}, **_tolerance())
    rows = _grade(tmp_path, _study())
    assert [(row["metric"], row["status"]) for row in rows] == [("early_model_correlation.unit_alpha.res", "PASS")]


def test_a_block_the_flow_holds_a_model_for_needs_no_entry(tmp_path):
    _register(tmp_path)
    _extended(tmp_path, **_tolerance())
    assert not any(row.get("unanswered_blocks") for row in _grade(tmp_path, _study()))


def test_no_declaration_never_reads_not_applicable(tmp_path):
    rows = _grade(tmp_path, _plain(blk__vout=(0.6, "V")))
    assert _statuses(rows) == ["NOT_MEASURED"] and "METRIC_AUTHORITY_ABSENT" in rows[0]["missing"]


# Owner-declared tolerance (12-02): each declared point is graded; undeclared points keep the check open.

@pytest.mark.parametrize("measured,closed", [(6.0, ["NOT_MEASURED", "PASS"]), (5.0, ["FAIL", "NOT_MEASURED"])])
def test_a_point_without_tolerance_or_reason_is_one_row_beside_the_graded_point(tmp_path, measured, closed):
    import flow_engine
    _register(tmp_path)
    _extended(tmp_path, **_tolerance(not_predicted=None))
    rows = _grade(tmp_path, _study(measured=measured))
    assert _closed(rows) == closed
    gap = [row for row in rows if row.get("uncovered")]
    assert [row["uncovered"] for row in gap] == [["unit_alpha.iq"]] and gap[0]["status"] == "NOT_MEASURED"
    tool = flow_engine.ToolResult(ran=True, exit_code=0, native_steps=[{"ran": True, "status": "PASS", "exit_code": 0}])
    assert flow_engine.evaluate(tool, rows) == ("FAIL" if measured == 5.0 else "NOT_MEASURED")


def test_a_declared_point_without_native_value_is_named_beside_the_graded_point(tmp_path):
    _register(tmp_path)
    _extended(tmp_path, **_tolerance(limits={"unit_alpha": {"res": {"max": 3.5}, "ghost": {"max": 1}}},
                                     units={"unit_alpha": {"res": "bit", "ghost": "V"}}))
    rows = _grade(tmp_path, _study())
    assert _closed(rows) == ["NOT_MEASURED", "PASS"]
    assert "declared points with no native value: unit_alpha.ghost" in _missing(rows)
