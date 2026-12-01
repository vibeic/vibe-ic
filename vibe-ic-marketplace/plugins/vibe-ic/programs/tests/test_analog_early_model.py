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


# --- extended declaration: source, model role, tolerance basis, not-predicted points, explicit "not needed" ---
import analog_early_model as early

DECLARED = "requirements/base_A6/early_model_correlation.json"
SOURCE = {"model": "unit loop equations", "version": "schema 1"}


def _study(model=9.0, measured=6.0, field="ideal_reference"):
    """A native block whose study record carries the flow-computed model value beside the measurement."""
    return {"unit_alpha": {
        "attributed_measurements": [{"name": "res", "native_value": measured, "native_unit": "bit"},
                                    {"name": "iq", "native_value": 3e-5, "native_unit": "A"}],
        "native_measurement_studies": [{"measurements": {"res": measured}, field: {"res": model}}]}}


def _extended(root, **body):
    path = root / DECLARED
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body))


def _full(**changes):
    body = {"source": SOURCE, "model_role": "predictive", "reference": {"native_study_field": "ideal_reference"},
            "limits": {"unit_alpha": {"res": {"max": 3.5}}}, "units": {"unit_alpha": {"res": "bit"}},
            "limit_basis": "error budget EB-1", "limit_date": "2026-12-02",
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


def test_source_declared_without_tolerance_is_not_measured_and_reports_the_observed_difference(tmp_path):
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference={"native_study_field": "ideal_reference"})
    rows = _grade(tmp_path, _study())
    assert _statuses(rows) == ["NOT_MEASURED", "OBSERVED"]
    open_row = next(row for row in rows if row["status"] == "NOT_MEASURED")
    assert (open_row["reference_value"], open_row["native_value"], open_row["observed_difference"]) == (9.0, 6.0, 3.0)
    assert open_row["value"] is None and open_row["limit"] is None
    for text in ("correlation tolerance not declared", "early model 9 bit", "native 6 bit", "3 bit"):
        assert text in open_row["missing"]
    seen = next(row for row in rows if row["status"] == "OBSERVED")
    assert seen["value"] == 3.0 and seen["metric"].endswith(".observed_difference")


def test_registered_source_without_a_declaration_file_is_the_same_open_state(tmp_path):
    assert _register(tmp_path).is_file()
    study = _study(field="ideal_quantization_bound")
    rows = _grade(tmp_path, study)
    assert _statuses(rows) == ["NOT_MEASURED", "OBSERVED"]
    assert "the registered early-model source" not in rows[0]["missing"] and "6 bit" in rows[0]["missing"]
    # the step verdict: an OBSERVED row never stands in for the open comparison
    native = flow_engine.ToolResult(True, 0, {}, [], "")
    assert flow_engine.evaluate(native, [row for row in rows if row["status"] != "OBSERVED"]) == "NOT_MEASURED"


def test_registration_follows_the_loop_declaration(tmp_path):
    path = _register(tmp_path)
    body = json.loads(path.read_text())
    assert body["model_role"] == "predictive" and body["reference"] == {"native_study_field": "ideal_quantization_bound"}
    assert _register(tmp_path, loop=False) is None and not path.exists()       # STALE registration is removed
    rows = _grade(tmp_path, _study(field="ideal_quantization_bound"))
    assert [row["missing"] for row in rows] == [f"METRIC_AUTHORITY_ABSENT: {DECLARED}"]


def test_nothing_declared_and_nothing_registered_is_unchanged(tmp_path):
    rows = _grade(tmp_path, _study(field="ideal_quantization_bound"))
    assert rows == [{**_check()[0], "metric": "early_model_correlation", "value": None, "limit": None,
                     "status": "NOT_MEASURED", "missing": f"METRIC_AUTHORITY_ABSENT: {DECLARED}"}]


@pytest.mark.parametrize("measured,expected", [(6.0, "PASS"), (5.0, "FAIL")])
def test_predictive_model_with_basis_is_graded_only_on_predicted_points(tmp_path, measured, expected):
    _extended(tmp_path, **_full())
    rows = _grade(tmp_path, _study(measured=measured))
    assert [(row["metric"], row["status"]) for row in rows] == [("early_model_correlation.unit_alpha.res", expected)]
    assert rows[0]["value"] == pytest.approx(9.0 - measured) and rows[0]["limit"] == {"max": 3.5}
    assert rows[0]["limit_basis"] == "error budget EB-1" and rows[0]["model_role"] == "predictive"
    assert rows[0]["not_predicted"] == {"unit_alpha.iq": "the loop equations carry no supply current"}


def test_file_reference_grades_as_the_legacy_declaration_does(tmp_path):
    (tmp_path / "input").mkdir()
    (tmp_path / "input/early.json").write_text(json.dumps({"measurements": {"unit_alpha": {"res": 9.0}},
                                                            "units": {"unit_alpha": {"res": "bit"}}}))
    _extended(tmp_path, **_full(reference="input/early.json"))
    rows = _grade(tmp_path, _study())
    assert [(row["status"], row["value"]) for row in rows] == [("PASS", 3.0)]


@pytest.mark.parametrize("change,needle", [
    ({"model_role": "descriptive"}, "descriptive model"),
    ({"model_role": None}, "model_role"),
    ({"model_role": "golden"}, "model_role"),
    ({"source": None, "model_role": "predictive"}, "source"),
    ({"source": {"model": "unit loop equations"}}, "version"),
    ({"limit_basis": None}, "limit_basis"),
    ({"limit_basis": "  "}, "limit_basis"),
    ({"limit_date": "next week"}, "limit_date"),
    ({"not_predicted": None}, "native points not declared: unit_alpha.iq"),
    ({"not_predicted": {"unit_alpha": {"iq": ""}}}, "malformed"),
    ({"not_predicted": {"unit_alpha": {"iq": "no current", "res": "inconvenient"}}}, "unit_alpha.res"),
    ({"limits": {"unit_alpha": {"res": {"max": 3.5}, "iq": {"max": 1.0}}}}, "unit_alpha.iq"),
    ({"limits": {"unit_alpha": {"res": {"max": "3.5"}}}}, "malformed"),
    ({"units": {"unit_alpha": {"res": "dB"}}}, "differ"),
    ({"reference": {"native_study_field": "absent_field"}}, "absent"),
    ({"reference": {"native_study_field": "ideal_reference", "scale": 2}}, "reference"),
    ({"reference": "input/missing.json"}, "unreadable"),
    ({"reference": "../outside.json"}, "outside"),
])
def test_extended_declaration_guards_never_grade(tmp_path, change, needle):
    _extended(tmp_path, **_full(**change))
    rows = _grade(tmp_path, _study())            # 6 bit against 9 bit would PASS the declared 3.5 bit tolerance
    assert rows and not {"PASS", "FAIL", "NOT_APPLICABLE"}.intersection(_statuses(rows)), rows
    assert "NOT_MEASURED" in _statuses(rows)
    assert any(needle in row.get("missing", "") for row in rows), rows


@pytest.mark.parametrize("case", ["damaged", "zero", "short", "two_values", "native_nonfinite"])
def test_open_state_bad_inputs_stay_not_measured(tmp_path, case):
    _extended(tmp_path, source=SOURCE, model_role="predictive", reference={"native_study_field": "ideal_reference"})
    study = _study()
    if case == "damaged":
        path = tmp_path / DECLARED
        path.write_text(path.read_text()[:25])
    if case == "zero":
        study = {}
    if case == "short":
        study["unit_alpha"]["native_measurement_studies"] = [{"measurements": {"res": 6.0}}]
    if case == "two_values":
        study["unit_alpha"]["native_measurement_studies"].append({"measurements": {"res": 6.0},
                                                                  "ideal_reference": {"res": 8.0}})
    if case == "native_nonfinite":
        study["unit_alpha"]["attributed_measurements"][0]["native_value"] = float("inf")
    rows = _grade(tmp_path, study)
    assert _statuses(rows) == ["NOT_MEASURED"] and rows[0]["missing"], rows


NOT_NEEDED = {"required": False, "reason": "a resistor divider has no behaviour to model",
              "decided_by": "design owner", "date": "2026-12-02"}


def test_owner_declares_no_early_model_needed_is_not_applicable_with_the_reason(tmp_path):
    _extended(tmp_path, **NOT_NEEDED)
    rows = _grade(tmp_path, _native(vout=(0.6, "V")))
    assert _statuses(rows) == ["NOT_APPLICABLE"]
    for text in (NOT_NEEDED["reason"], "design owner", "2026-12-02"):
        assert text in rows[0]["reason"]


@pytest.mark.parametrize("change", [{"reason": ""}, {"reason": None}, {"decided_by": None}, {"date": None},
                                    {"date": "12/02"}, {"required": True}, {"required": "no"},
                                    {"source": SOURCE}, {"limits": {}}, {"reference": "input/early.json"}])
def test_incomplete_or_contradictory_not_needed_declaration_is_not_measured(tmp_path, change):
    _extended(tmp_path, **{key: value for key, value in {**NOT_NEEDED, **change}.items() if value is not None})
    rows = _grade(tmp_path, _native(vout=(0.6, "V")))
    assert _statuses(rows) == ["NOT_MEASURED"] and rows[0]["missing"], rows


@pytest.mark.parametrize("held", ["registered", "flow_value", "cited_document", "cited_phase1_copy"])
def test_not_needed_is_refused_when_the_project_holds_a_reference_model(tmp_path, held):
    _extended(tmp_path, **NOT_NEEDED)
    native = _native(vout=(0.6, "V"))
    front = "---\nlayer: L5\nsources:\n  - upstream course 1_System (system-level loop model)\n  - top pins\n---\n# spec\n"
    if held == "registered":
        _register(tmp_path)
    if held == "flow_value":
        native["unit_alpha"]["native_measurement_studies"] = [{"measurements": {"res": 6.0},
                                                               "ideal_quantization_bound": {"res": 9.0}}]
    if held == "cited_document":
        (tmp_path / "input/docs").mkdir(parents=True)
        (tmp_path / "input/docs/L5_SPEC.md").write_text(front)
    if held == "cited_phase1_copy":
        (tmp_path / "phase1/input_doc").mkdir(parents=True)
        (tmp_path / "phase1/input_doc/L5_SPEC.txt").write_text(front)
    rows = _grade(tmp_path, native)
    assert _statuses(rows) == ["NOT_MEASURED"], rows
    assert "holds a reference model" in rows[0]["missing"] and rows[0]["reference_models_held"]


def test_document_sources_without_a_model_do_not_refuse(tmp_path):
    _extended(tmp_path, **NOT_NEEDED)
    (tmp_path / "input/docs").mkdir(parents=True)
    (tmp_path / "input/docs/L5_SPEC.md").write_text(
        "---\nsources:\n  - top pins\n---\n# spec\nThe behavioural model is discussed in the body, not cited.\n")
    assert _statuses(_grade(tmp_path, _native(vout=(0.6, "V")))) == ["NOT_APPLICABLE"]


def test_topology_step_registers_the_source_of_a_block_whose_loop_it_declares(tmp_path):
    pytest.importorskip("scipy", reason="the loop producer needs SciPy")
    from _analog_producer_fixture import A1, A2, bdir, block, make_project, run_prog
    from test_analog_ciff import _emit
    project, ir = _emit(tmp_path / "loop")
    registered = json.loads((bdir(project, "mod_alpha") / early.REGISTRATION).read_text())
    assert ir["loop_declaration"]["family"] in registered["source"]["version"]
    assert early.registered_sources(project, {"mod_alpha": {}})["model_role"] == "predictive"
    plain = make_project(tmp_path / "plain", [block("blk_alpha", "comparator")])
    run_prog(A1, plain)
    assert run_prog(A2, plain).returncode == 0
    assert (bdir(plain, "blk_alpha") / "topology.json").is_file()
    assert not (bdir(plain, "blk_alpha") / early.REGISTRATION).exists()
