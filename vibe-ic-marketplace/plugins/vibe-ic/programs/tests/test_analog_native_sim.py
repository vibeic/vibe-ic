"""Behavioral controls for the Default native A06--A10 consumers."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))
import analog_native_sim as sim
from _hostpaths import require_repo


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    block = root / "phase3" / "analog" / "stage"
    block.mkdir(parents=True)
    (block / "stage.sp").write_text("* delivered circuit\n.subckt stage in out\nr1 in out 1k\n.ends stage\n")
    (block / "tb_stage.sp").write_text(
        '* delivered DUT stimulus\n.include "stage.sp"\nxdut in out stage\nv1 in 0 1\n'
        '.control\ntran 1n 1u\nmeas tran level avg v(out) from=100n to=1u\n.endc\n.end\n')
    (block / "spec.json").write_text(json.dumps({"specs": [{"name": "level", "min": 0.9, "max": 1.1, "unit": "V"}]}))
    return root


def _options(**updates):
    return {"container": "native-tool", "pdk": "project-process", "config": {}, **updates}


def _never(*args, **kwargs):
    raise AssertionError("a native producer must not have been launched")


def _calibration_only(program, argv, **kwargs):
    """A06 may launch only the known-stimulus calibration of a graded bench
    (an ideal-reference run); the adopted native study itself is never re-run."""
    if program != "analog_bound_measurements.py" or "--calibrate" not in argv:
        raise AssertionError("a native producer must not have been launched")
    return {"returncode": 2}


def test_a06_validates_actual_delivered_dut(project):
    result = sim.run_step("A06", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "PASS"
    assert result["metrics"]["required_measurements"] == ["level"]


def test_a06_rejects_include_without_dut_instantiation(project):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    deck.write_text(deck.read_text().replace("xdut in out stage", "* xd ut is omitted"))
    result = sim.run_step("A06", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "FAIL"
    assert "never instantiates" in result["detail"]


@pytest.mark.parametrize("window_end,errors,status", [("1u", 0, "PASS"), ("2u", 1, "FAIL")])
def test_a06_publishes_its_measurement_window_error_count(project, window_end, errors, status):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    deck.write_text(deck.read_text().replace("to=1u", "to=" + window_end))
    result = sim.run_step("A06", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == status
    assert result["metrics"]["measurement_window_errors"] == errors


def test_attributed_measurement_marks_a_native_unit_that_cannot_reach_the_source_unit(project):
    spec = project / "phase3/analog/stage/spec.json"
    spec.write_text(json.dumps({"specs": [{"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"}]}))
    rows = sim.attributed_study_measurements(spec, {"measurements": {
        "vout": {"analysis": "OP", "unit": "dB"}}}, {"vout": 1.2})
    assert rows[0]["unit_mismatch"] is True and rows[0]["status"] == "NOT_MEASURED"
    rows = sim.attributed_study_measurements(spec, {"measurements": {
        "vout": {"analysis": "OP", "unit": "mV"}}}, {"vout": 1200.0})
    assert rows[0]["unit_mismatch"] is False and rows[0]["value"] == pytest.approx(1.2)


def test_a06_missing_measurement_is_unmeasured(project):
    options = _options(config={"blocks": {"stage": {"required_measurements": ["level", "resolution"]}}})
    result = sim.run_step("A06", project, {"name": "stage"}, options, _never)
    assert result["status"] == "NOT_MEASURED"
    assert "resolution" in result["detail"]


def test_a06_rejects_measurement_beyond_actual_record(project):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    deck.write_text(deck.read_text().replace("to=1u", "to=2u"))
    result = sim.run_step("A06", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "FAIL"
    assert "beyond" in result["detail"]


def _op_deck(project, expression="v(out)"):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    deck.write_text('* delivered OP stimulus\n.include "stage.sp"\n'
                    'xdut in out stage\nv1 in 0 1\n.control\nop\n'
                    f'let sensed = {expression}\necho "MEAS level=" $&sensed\n.endc\n.end\n')
    return deck


def test_a06_accepts_existing_native_op_echo_shape(project):
    _op_deck(project)
    result = sim.run_step("A06", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "PASS"
    assert result["metrics"]["required_measurements"] == ["level"]


def test_a06_does_not_call_literal_echo_a_dut_measure(project):
    _op_deck(project, expression="1.0")
    result = sim.run_step("A06", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "NOT_MEASURED"


def test_native_ac_probe_and_actual_endpoint_alias_are_measured_definitions():
    text = ('ac dec 20 1 1Meg\nlet transfer = -vdb(vout)\n'
            'let endpoint = transfer[length(transfer)-1]\necho "MEAS psrr=" $&endpoint\n')
    assert sim._measurement_names(text) == ["psrr"]


@pytest.mark.parametrize("transcript,expected", [("MEAS level=1.0\n", "PASS"),
                                                  ("MEAS level=\n", "NOT_MEASURED"),
                                                  ("MEAS level=nan\n", "NOT_MEASURED"),
                                                  ("Error: &sensed: no such variable\nMEAS level=0\n", "FAIL")])
def test_a07_native_op_echo_uses_spec_bounds_and_requires_actual_value(project, transcript, expected):
    _op_deck(project)
    result = sim.run_step("A07", project, {"name": "stage"}, _options(),
                          lambda *a, **k: {"returncode": 0, "stdout": transcript})
    assert result["status"] == expected


def test_a07_compares_the_rendered_load_current_probe_the_deck_carries(project):
    """The topology keeps a load-current placeholder; the delivered deck has its rendered probe."""
    bdir = project / "phase3/analog/stage"
    (bdir / "spec.json").write_text(json.dumps({"specs": [
        {"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"},
        {"name": "iq", "max": 50, "unit": "uA"},
        {"name": "iout", "target": 0.5, "unit": "mA"}]}))
    (bdir / "topology.json").write_text(json.dumps({"block": "stage", "block_type": "ldo", "testbench": {
        "current_load": {"spec": "iout", "instance": "i_load", "positive": "out", "negative": "0"},
        "measurements": {"vout": {"analysis": "OP", "expression": "v(out)", "unit": "V"},
                         "iq": {"analysis": "OP", "expression": "-i(v1)-({load_current})", "unit": "A"}}}}))
    (bdir / "tb_stage.sp").write_text(
        '* delivered OP stimulus\n.include "stage.sp"\nxdut in out stage\nv1 in 0 1\ni_load out 0 0.0005\n'
        '.control\nop\nlet bound_vout = v(out)\necho "MEAS vout=" $&bound_vout\n'
        'let bound_iq = -i(v1)-(@i_load[current])\necho "MEAS iq=" $&bound_iq\n.endc\n.end\n')
    result = sim.run_step("A07", project, {"name": "stage"}, _options(),
                          lambda *a, **k: {"returncode": 0, "stdout": "MEAS vout=1.2\nMEAS iq=3e-05\n"})
    assert result["status"] == "PASS", result["detail"]
    measured = {row["name"]: row["value"] for row in result["metrics"]["attributed_measurements"]}
    assert measured["vout"] == 1.2 and abs(measured["iq"] - 30.0) < 1e-9


def _source_performance_spec(project):
    spec = project / "phase3/analog/stage/spec.json"
    spec.write_text(json.dumps({"specs": [
        {"name": "dropout", "max": 0.5, "unit": "V"},
        {"name": "iq", "max": 50, "unit": "uA"},
        {"name": "psrr", "min": 40, "unit": "dB"},
        {"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"},
        {"name": "vin", "min": 1.6, "max": 2.0, "unit": "V"},
        {"name": "iout", "min": 0.1, "max": 1.0, "unit": "mA"},
    ]}))
    return spec


def test_a06_and_a07_refuse_missing_source_definitions_without_native_launch(project):
    deck = _op_deck(project)
    deck.write_text(deck.read_text().replace("MEAS level=", "MEAS vout="))
    _source_performance_spec(project)
    for step in ("A06", "A07"):
        result = sim.run_step(step, project, {"name": "stage"}, _options(), _never)
        assert result["status"] == "NOT_MEASURED"
        assert result["executions"] == []
        assert result["metrics"]["measurement_definition_coverage"]["missing"] == ["dropout", "iq", "psrr"]
        assert result["metrics"]["analysis_coverage"] == {
            "source_required": [".op", ".dc", ".ac"], "observed": [".op"], "missing": [".ac", ".dc"]}


def _performance_deck(project, *, analyses=True, definitions=True):
    deck = _op_deck(project)
    text = deck.read_text().replace("v1 in 0 1", "v1 in 0 1 ac 1").replace("MEAS level=", "MEAS vout=")
    extra = ""
    if analyses:
        extra += "dc v1 0 1 0.1\nac dec 10 1 1Meg\n"
    if definitions:
        text = text.replace('.endc', 'let draw = -i(v1)\necho "MEAS iq=" $&draw\n.endc')
        extra += ('meas dc dropout find v(in) at=0.9\n'
                  'meas ac psrr find vdb(out) at=1\n')
    deck.write_text(text.replace(".endc", extra + ".endc"))
    return deck


def _declared_performance_inputs(project):
    _source_performance_spec(project)
    text = _performance_deck(project).read_text()
    # Keep the canonical producer's OP-only deck as the negative control.
    deck = _op_deck(project)
    deck.write_text(deck.read_text().replace("MEAS level=", "MEAS vout="))
    declaration = project / "declared-inputs.json"
    declaration.write_text(json.dumps({"block": "stage", "ports": ["in", "out"],
        "testbench": {"supply_exprs": ["1"], "stimulus": ["v1 in 0 {supply} ac 1"],
        "control": text.split(".control\n")[1].split(".endc")[0].splitlines() + [
            "let monitored = v(in)", 'echo "MEAS supply_monitor=" $&monitored']}}))
    return declaration


@pytest.mark.parametrize("source", ["config", "sidecar"])
@pytest.mark.parametrize("vout,expected", [(1.2, "PASS"), (1.5, "FAIL")])
def test_a07_declared_inputs_render_and_measure_without_changing_canonical_deck(
        project, source, vout, expected):
    declaration = _declared_performance_inputs(project)
    config = {"blocks": {"stage": {"testbench_inputs": str(declaration.relative_to(project))}}}
    if source == "sidecar":
        target = project / "phase3/analog/stage/testbench_inputs.json"
        declaration.rename(target)
        declaration, config = target, {}
    canonical = project / "phase3/analog/stage/tb_stage.sp"
    before = canonical.read_bytes()
    calls = []
    def run(program, argv, **kwargs):
        calls.append(Path(argv[1]))
        assert program == "@ngspice"
        assert "meas ac psrr" in calls[-1].read_text()
        assert sim._validate_deck(project / "phase3/analog/stage/stage.sp", calls[-1], {})[0] == "PASS"
        return _native_context_output(f"MEAS vout={vout} iq=2e-5 supply_monitor=1\n", [
            {"name": "dropout", "analysis": "dc", "type": "find", "pass": True, "value": 0.3},
            {"name": "psrr", "analysis": "ac", "type": "find", "pass": True, "value": 50}])(program, argv, **kwargs)
    result = sim.run_step("A07", project, {"name": "stage"}, _options(config=config), run)
    assert result["status"] == expected, result
    assert len(calls) == 1 and calls[0] != canonical
    assert result["metrics"]["iq"] == 2e-5
    assert result["native_inputs"]["testbench_inputs"]["path"] == str(declaration)
    assert canonical.read_bytes() == before


@pytest.mark.parametrize("fault", ["missing", "malformed", "wrong_block", "wrong_ports", "unbound_supply"])
def test_a07_invalid_explicit_declaration_never_falls_back_or_launches(project, fault):
    declaration = _declared_performance_inputs(project)
    data = json.loads(declaration.read_text())
    if fault == "missing":
        declaration.unlink()
    elif fault == "malformed":
        declaration.write_text("{")
    else:
        if fault == "wrong_block": data["block"] = "other"
        if fault == "wrong_ports": data["ports"] = ["out", "in"]
        if fault == "unbound_supply": data["testbench"]["supply_exprs"] = ["undefined_supply"]
        declaration.write_text(json.dumps(data))
    result = sim.run_step("A07", project, {"name": "stage"}, _options(config={
        "blocks": {"stage": {"testbench_inputs": str(declaration)}}}), _never)
    assert result["status"] == "NOT_MEASURED"
    assert "declared testbench" in result["detail"]


def test_a07_repo_declared_op_only_testbench_keeps_source_coverage_refusal(project):
    fixture = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic", "programs", "tests",
                           "fixtures", "a8_native_rc_wrapper")
    ir = json.loads((fixture / "topology.json").read_text())
    ir["block"] = "stage"
    bdir = project / "phase3/analog/stage"
    (bdir / "stage.sp").write_text(f".subckt stage {' '.join(ir['ports'])}\n.ends stage\n")
    (bdir / "spec.json").write_bytes((fixture / "spec.json").read_bytes())
    (bdir / "testbench_inputs.json").write_text(json.dumps(ir))
    result = sim.run_step("A07", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "NOT_MEASURED"
    assert result["metrics"]["measurement_definition_coverage"]["missing"] == ["dropout", "iq", "psrr"]
    rendered = Path(result["native_inputs"]["testbench"]["path"])
    assert rendered != bdir / "tb_stage.sp"
    assert "r_load vout 0 1k" in rendered.read_text()


@pytest.mark.parametrize("analyses,definitions", [(False, True), (True, False)])
def test_a06_and_a07_require_both_source_analyses_and_measurement_definitions(project, analyses, definitions):
    _source_performance_spec(project)
    _performance_deck(project, analyses=analyses, definitions=definitions)
    for step in ("A06", "A07"):
        result = sim.run_step(step, project, {"name": "stage"}, _options(), _never)
        assert result["status"] == "NOT_MEASURED"
        assert bool(result["metrics"]["analysis_coverage"]["missing"]) is not analyses
        assert bool(result["metrics"]["measurement_definition_coverage"]["missing"]) is not definitions


def test_a07_long_transient_with_unmeasured_source_requirement_is_not_launched(project):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    deck.write_text(deck.read_text().replace("tran 1n 1u", "tran 5n 28m"))
    (project / "phase3/analog/stage/spec.json").write_text(json.dumps({"specs": [{"name": "enob", "min": 14}]}))
    result = sim.run_step("A07", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "NOT_MEASURED"
    assert result["metrics"]["measurement_definition_coverage"]["missing"] == ["enob"]


def test_bad_dut_stays_fail_before_missing_source_coverage(project):
    _source_performance_spec(project)
    deck = _op_deck(project)
    deck.write_text(deck.read_text().replace("xdut in out stage", "* DUT omitted"))
    for step in ("A06", "A07"):
        result = sim.run_step(step, project, {"name": "stage"}, _options(), _never)
        assert result["status"] == "FAIL"
        assert "never instantiates" in result["detail"]


@pytest.mark.parametrize("vout,expected", [(1.2, "NOT_MEASURED"), (1.5, "FAIL")])
def test_a07_complete_deck_retains_measured_failure_despite_missing_runtime_output(project, vout, expected):
    _performance_deck(project)
    _source_performance_spec(project)
    result = sim.run_step("A07", project, {"name": "stage"}, _options(),
        lambda *a, **k: {"returncode": 0, "stdout": f"MEAS vout={vout}\n"})
    assert result["status"] == expected
    assert result["metrics"]["vout"] == vout
    assert result["metrics"]["source_measurement_coverage"]["missing"] == ["dropout", "iq", "psrr"]
    assert len(result["executions"]) == 1


def test_a07_all_source_metrics_measured_and_within_bounds_pass(project):
    _performance_deck(project)
    _source_performance_spec(project)
    a06 = sim.run_step("A06", project, {"name": "stage"}, _options(), _never)
    assert a06["status"] == "PASS"
    assert a06["metrics"]["analysis_coverage"]["missing"] == []
    assert a06["metrics"]["measurement_definition_coverage"]["missing"] == []
    result = sim.run_step("A07", project, {"name": "stage"}, _options(), _native_context_output(
        "MEAS vout=1.2 iq=2e-5\n", [
            {"name": "dropout", "analysis": "dc", "type": "find", "pass": True, "value": 0.3},
            {"name": "psrr", "analysis": "ac", "type": "find", "pass": True, "value": 50}]))
    assert result["status"] == "PASS"
    assert result["metrics"]["source_measurement_coverage"]["missing"] == []


@pytest.mark.parametrize("role,expected", [("applied_condition", "PASS"), (None, "NOT_MEASURED")])
def test_a07_declared_applied_condition_row_is_not_a_required_measurement(project, role, expected):
    _performance_deck(project)
    spec = _source_performance_spec(project)
    rows = json.loads(spec.read_text())
    condition = {"name": "vref", "min": 0.8, "max": 1.2, "unit": "V"}
    if role:
        condition.update(role=role, note="Applied condition: `v(p)-v(n)`")
    rows["specs"].append(condition)
    spec.write_text(json.dumps(rows))
    result = sim.run_step("A07", project, {"name": "stage"}, _options(), _native_context_output(
        "MEAS vout=1.2 iq=2e-5\n", [
            {"name": "dropout", "analysis": "dc", "type": "find", "pass": True, "value": 0.3},
            {"name": "psrr", "analysis": "ac", "type": "find", "pass": True, "value": 50}]))
    assert result["status"] == expected, result["detail"]
    assert ("vref" in result["detail"]) is (role is None)
@pytest.mark.parametrize("vout,iq,records,expected", [
    (1.2, "2e-5", ("dropout", "psrr"), "PASS"),
    (1.5, "2e-5", ("dropout", "psrr"), "FAIL"),
    (1.2, "2e-5", ("dropout",), "NOT_MEASURED"),
    (1.2, "nan", ("dropout", "psrr"), "NOT_MEASURED"),
])
def test_a07_observation_rows_without_source_limit_are_measured_not_graded(project, vout, iq, records, expected):
    # A source row with no min/max (here: dropout, iq, psrr) is an observation. A finite native
    # value measures it; the verdict comes from the limited rows; an absent or non-finite
    # observation still leaves the block NOT_MEASURED.
    _performance_deck(project)
    spec = _source_performance_spec(project)
    rows = json.loads(spec.read_text())
    for row in rows["specs"]:
        if row["name"] in ("dropout", "iq", "psrr"):
            row.pop("min", None)
            row.pop("max", None)
            row["target"] = 1
            row["l5_trace"] = {"source_line": 1}  # traced row, range cell empty
    spec.write_text(json.dumps(rows))
    native = {"dropout": {"name": "dropout", "analysis": "dc", "type": "find", "pass": True, "value": 0.3},
              "psrr": {"name": "psrr", "analysis": "ac", "type": "find", "pass": True, "value": 50}}
    result = sim.run_step("A07", project, {"name": "stage"}, _options(), _native_context_output(
        f"MEAS vout={vout} iq={iq}\n", [native[name] for name in records]))
    assert result["status"] == expected, result["detail"]
    if expected == "NOT_MEASURED":
        assert "absent or non-finite" in result["detail"]
        assert ("psrr" in result["detail"]) is ("psrr" not in records)
        assert ("iq" in result["detail"]) is (iq == "nan")


def _observation_case(project, trace, *, config=None, l5=None):
    _performance_deck(project)
    spec = _source_performance_spec(project)
    rows = json.loads(spec.read_text())
    for row in rows["specs"]:
        if row["name"] in ("dropout", "iq", "psrr"):
            row.pop("min", None)
            row.pop("max", None)
            row.update(target=1, l5_name=row["name"].upper())
            if trace is not None:
                row["l5_trace"] = trace if row["name"] == "psrr" else {"source_line": 1}
    spec.write_text(json.dumps(rows))
    if l5 is not None:
        docs = project / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L5_ADI_SPEC.json").write_text(json.dumps({"analog_blocks": [{"name": "stage", "spec": {"specs": [
            {"name": name.upper(), "range_raw": l5 if name == "psrr" else "\u2014", "target": 1}
            for name in ("dropout", "iq", "psrr")]}}]}))
    options = _options(config=config or {})
    return sim.run_step("A07", project, {"name": "stage"}, options, _native_context_output(
        "MEAS vout=1.2 iq=2e-5\n", [
            {"name": "dropout", "analysis": "dc", "type": "find", "pass": True, "value": 0.3},
            {"name": "psrr", "analysis": "ac", "type": "find", "pass": True, "value": 50}]))


@pytest.mark.parametrize("trace,l5,expected", [
    ({"source_line": 1, "qualifier": "Range: \u2265 40 (1 kHz)"}, None, "NOT_MEASURED"),   # written, not read
    ({"source_line": 1, "qualifier": "Min (dB): 1100\u20131300 mV"}, None, "NOT_MEASURED"),
    ({"source_line": 1, "qualifier": "at 1 kHz"}, None, "PASS"),                         # remark, no range cell
    (None, "\u2014", "PASS"),                                                            # untraced row, L5 cell dash
    (None, "\u2264 50 \u00b5A typ", "NOT_MEASURED"),                                       # untraced row, L5 cell written
    (None, None, "NOT_MEASURED"),                                                         # nothing to trace
])
def test_a07_unread_source_range_is_never_a_silent_observation(project, trace, l5, expected):
    result = _observation_case(project, trace, l5=l5)
    assert result["status"] == expected, result["detail"]
    if expected == "NOT_MEASURED":
        assert "could not be read" in result["detail"] and "psrr" in result["detail"]


def test_a07_pass_needs_a_graded_limit_bearing_row(project):
    _performance_deck(project)
    spec = _source_performance_spec(project)
    rows = json.loads(spec.read_text())
    for row in rows["specs"]:
        row.pop("min", None)
        row.pop("max", None)
        row.update(target=1, l5_trace={"source_line": 1})
    spec.write_text(json.dumps(rows))
    options = _options(config={"blocks": {"stage": {"limits": {"unrelated": {"max": 1}}}}})
    result = sim.run_step("A07", project, {"name": "stage"}, options, _native_context_output(
        "MEAS vout=1.2 iq=2e-5\n", [
            {"name": "dropout", "analysis": "dc", "type": "find", "pass": True, "value": 0.3},
            {"name": "psrr", "analysis": "ac", "type": "find", "pass": True, "value": 50}]))
    assert result["status"] == "NOT_MEASURED", result["detail"]
    assert result["detail"] == "no limit-bearing measurement was graded"


def _retained_native_study(project, vout=1.2):
    import analog_bound_measurements as producer
    bdir = project / "phase3/analog/stage"
    _source_performance_spec(project)
    deck = _op_deck(project)
    deck.write_text(deck.read_text().replace("MEAS level=", "MEAS vout="))
    template = bdir / "study_tb.sp"
    template.write_text(deck.read_text().replace('.include "stage.sp"', f'.include "{bdir / "stage.sp"}"'))
    bindings = {"analysis": {"kind": "OP"}, "measurements": {
        "vout": {"analysis": "OP", "expression": "v(out)", "unit": "V"},
        "iq": {"analysis": "OP", "expression": "-i(v1)*1e6", "unit": "uA"}}}
    binding_path = bdir / "study-bindings.json"
    binding_path.write_text(json.dumps(bindings))
    destination = project / "study-results"
    def run(*args, **kwargs):
        log = destination / "native.log"
        log.write_text(f"MEAS vout={vout} iq=20\n")
        return {"returncode": 0, "log": str(log), "log_sha256": producer.sha(log)}
    record = producer.run_measurements(project, bdir / "stage.sp", template, bindings, destination, run)
    record["native_inputs"]["bindings"] = {"path": str(binding_path), "sha256": producer.sha(binding_path)}
    result_path = destination / "result.json"
    result_path.write_text(json.dumps(record))
    return {"testbench": str(template), "bindings": str(binding_path), "result": str(result_path)}


def _completed_a05(project, *, iq=30e-6, extra_specs=()):
    block = project / "phase3/analog/stage"
    (block / "spec.json").write_text(json.dumps({"specs": [
        {"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"},
        {"name": "iq", "max": 50, "unit": "µA"}, *extra_specs]}))
    scratch = project / "reports/native/scratch"
    scratch.mkdir(parents=True)
    deck, log, stdout = (scratch / name for name in ("native-op.sp", "ngspice.log", "command.log"))
    deck.write_text('.include "stage.sp"\nxdut in out stage\nv1 in 0 1\n.control\nop\n'
                    'let output = v(out)\nlet current = -i(v1)\n'
                    'echo "MEAS vout=" $&output\necho "MEAS iq=" $&current\n.endc\n.end\n')
    log.write_text(f'Doing analysis at TEMP = 27 and TNOM = 27\nMEAS vout=1.2 iq={iq}\n')
    stdout.write_text('Batch mode; comments and warnings go to log-file\n')
    execution = {"program": "@ngspice", "args": ["-b", "-o", str(log), str(deck)],
                 "returncode": 0, "log": str(stdout), "outputs": [str(deck), str(log)]}
    row = {"step": "A05", "block": "stage", "status": "PASS", "detail": "operating point only",
           "outputs": [str(deck), str(log)], "executions": [execution],
           "metrics": {"op_measurements": {"vout": 1.2, "iq": iq},
                       "op_units": {"vout": "V", "iq": "A"}}}
    return _options(previous_results={"A05": {"stage": row}}), row


def _native_context_output(transcript, records):
    def run(program, argv, **kwargs):
        report = next((arg.split("=", 1)[1] for arg in argv if arg.startswith("--json-measure=")), None)
        if report is not None and records is not None:
            Path(report).write_text(json.dumps(records))
        return {"returncode": 0, "stdout": transcript}
    return run


def _canonical_context_case(project, *, analysis="OP", statistic="AVG", start=0):
    options, prior = _completed_a05(project, extra_specs=[{
        "name": "settling", "max": 1, "unit": "s",
        "measurement": {"analysis": "TRAN", "expression": "time", "unit": "s",
                        "statistic": "AVG", "from_s": 0, "to_s": 1e-6}}])
    block = project / "phase3/analog/stage"
    source = json.loads((block / "spec.json").read_text())
    binding = {"analysis": analysis, "expression": "-i(v1)", "unit": "A"}
    if analysis == "TRAN":
        binding.update(statistic="AVG", from_s=0, to_s=1e-6)
        prior["metrics"]["op_measurements"].pop("iq")
        prior["metrics"]["op_units"].pop("iq")
    source["specs"][1]["measurement"] = binding
    (block / "spec.json").write_text(json.dumps(source))
    (block / "tb_stage.sp").write_text(
        '.include "stage.sp"\nxdut in out stage\nv1 in 0 1\n.control\nop\n'
        'let current=-i(v1)\necho "MEAS iq=" $&current\ntran 1n 1u\n'
        f'meas tran settling {statistic} time from={start} to=1u\n.endc\n.end\n')
    return options


@pytest.mark.parametrize("payload,analysis,expected", [
    ("MEAS iq=6e-5\n", "OP", "FAIL"),
    ("MEAS iq=3e-5\n", "OP", "PASS"),
    ("", "OP", "NOT_MEASURED"),
    ("MEAS iq=nan\n", "OP", "NOT_MEASURED"),
    ("MEAS iq=inf\n", "OP", "NOT_MEASURED"),
    ("MEAS iq=3e-5\n", "TRAN", "NOT_MEASURED"),
])
def test_canonical_current_outcome_does_not_borrow_another_native_context(project, payload, analysis, expected):
    options = _canonical_context_case(project, analysis=analysis)
    result = sim.run_step("A07", project, {"name": "stage"}, options,
        _native_context_output(payload + "settling = 0.2\n", [
            {"name": "settling", "analysis": "tran", "type": "avg", "unit": "",
             "pass": True, "value": 0.2}]))
    assert result["status"] == expected, result["detail"]
    if expected == "NOT_MEASURED":
        assert "iq" in result["metrics"]["source_measurement_coverage"]["missing"]


def test_completed_op_primary_scalar_is_not_replaced_by_node_inventory(project):
    options, prior = _completed_a05(project)
    log = Path(prior["executions"][0]["args"][2])
    log.write_text("vout = 1.2000000000123\n" + log.read_text())
    result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
    assert result["status"] == "PASS", result["detail"]
    assert result["metrics"]["op_measurements"]["vout"] == 1.2


@pytest.mark.parametrize("records,expected", [
    (None, "NOT_MEASURED"),
    ([{"name": "settling", "analysis": "op", "type": "avg", "pass": True, "value": 0.2}], "NOT_MEASURED"),
    ([{"name": "settling", "analysis": "tran", "type": "max", "pass": True, "value": 0.2}], "NOT_MEASURED"),
    ([{"name": "settling", "analysis": "tran", "type": "avg", "pass": False, "value": None}], "NOT_MEASURED"),
    ([{"name": "settling", "analysis": "tran", "type": "avg", "pass": True, "value": None}], "NOT_MEASURED"),
    ([{"name": "settling", "analysis": "tran", "type": "avg", "pass": True, "value": 0.2},
      {"name": "settling", "analysis": "tran", "type": "avg", "pass": True, "value": 1.2}], "FAIL"),
    ([{"name": "settling", "analysis": "tran", "type": "avg", "pass": True, "value": 0.2},
      {"name": "settling", "analysis": "tran", "type": "avg", "pass": False, "value": None}], "NOT_MEASURED"),
])
def test_canonical_native_report_keeps_analysis_failure_and_duplicate_outcomes(project, records, expected):
    options = _canonical_context_case(project)
    result = sim.run_step("A07", project, {"name": "stage"}, options,
        _native_context_output("MEAS iq=3e-5\nsettling = 0.2\n", records))
    assert result["status"] == expected, result["detail"]


@pytest.mark.parametrize("statistic,start", [("MAX", 0), ("AVG", "100n")])
def test_source_statistic_and_window_are_not_supplied_by_another_method(project, statistic, start):
    options = _canonical_context_case(project, statistic=statistic, start=start)
    result = sim.run_step("A07", project, {"name": "stage"}, options,
        _native_context_output("MEAS iq=3e-5\nsettling = 0.2\n", [
            {"name": "settling", "analysis": "tran", "type": statistic.lower(),
             "pass": True, "value": 0.2}]))
    assert result["status"] == "NOT_MEASURED", result["detail"]


@pytest.mark.parametrize("step", ["A06", "A07"])
def test_completed_a05_op_is_consumed_without_sidecar_or_duplicate_execution(project, step):
    options, row = _completed_a05(project)
    result = sim.run_step(step, project, {"name": "stage"}, options, _calibration_only)
    assert result["status"] == "PASS", result["detail"]
    assert result["reused_native"] is True
    assert result["metrics"]["op_measurements"] == {"vout": 1.2, "iq": 30e-6}
    assert result["metrics"]["op_units"] == {"vout": "V", "iq": "A"}
    assert set(row["outputs"]) <= set(result["outputs"])
    graded = {item["name"]: item for item in result["metrics"]["attributed_measurements"]}
    assert graded["iq"]["value"] == pytest.approx(30)
    assert graded["iq"]["native_value"] == 30e-6
    assert graded["iq"]["unit"] == "µA"


@pytest.mark.parametrize("step", ["A06", "A07"])
@pytest.mark.parametrize("iq,expected", [(30e-6, "NOT_MEASURED"), (60e-6, "FAIL")])
def test_partial_completed_op_keeps_missing_analyses_and_original_violation(project, step, iq, expected):
    options, _ = _completed_a05(project, iq=iq, extra_specs=[
        {"name": "psrr", "min": 40, "unit": "dB"}, {"name": "dropout", "max": 0.5, "unit": "V"}])
    result = sim.run_step(step, project, {"name": "stage"}, options, _calibration_only)
    assert result["status"] == expected, result["detail"]
    assert result["metrics"]["source_measurement_coverage"]["missing"] == ["dropout", "psrr"]
    assert result["metrics"]["analysis_coverage"]["missing"] == [".ac", ".dc"]
    assert result["metrics"]["measured_spec_violations"] == ([] if iq < 50e-6 else ["iq"])


@pytest.mark.parametrize("defect", ["missing_log", "missing_deck", "missing_unit", "mismatch", "nonfinite"])
def test_completed_op_requires_native_values_methods_and_units(project, defect):
    options, row = _completed_a05(project)
    if defect == "missing_log":
        Path(row["executions"][0]["args"][2]).unlink()
    elif defect == "missing_deck":
        Path(row["executions"][0]["args"][-1]).unlink()
    elif defect == "missing_unit":
        row["metrics"]["op_units"].clear()
    elif defect == "mismatch":
        row["metrics"]["op_measurements"]["iq"] = 0
    else:
        Path(row["executions"][0]["args"][2]).write_text("MEAS vout=nan iq=nan\n")
    result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
    assert result["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("status,code,diagnostic,expected", [
    ("FAIL", 0, "", "FAIL"), ("PASS", 1, "", "FAIL"),
    ("PASS", 0, "Error: operating point analysis failed\n", "FAIL"),
    ("PASS", 143, "", "NOT_MEASURED")])
def test_completed_op_preserves_native_failure_and_interruption(project, status, code, diagnostic, expected):
    options, row = _completed_a05(project)
    row["status"] = status
    row["executions"][0]["returncode"] = code
    log = Path(row["executions"][0]["args"][2])
    log.write_text(log.read_text() + diagnostic)
    result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
    assert result["status"] == expected


@pytest.mark.parametrize("binding", [None, {},
    {"analysis": "TRAN", "expression": "v(out)", "unit": "V"},
    {"analysis": "OP", "expression": "1", "unit": "V"},
    {"analysis": "OP", "expression": "unknown", "unit": "V"},
    {"analysis": "OP", "expression": "v(out)\ninvalid", "unit": "V"},
])
def test_completed_op_does_not_override_source_owned_non_op_or_invalid_method(project, binding):
    options, _ = _completed_a05(project)
    spec = project / "phase3/analog/stage/spec.json"
    source = json.loads(spec.read_text())
    source["specs"][0]["measurement"] = binding
    spec.write_text(json.dumps(source))
    result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
    assert result["status"] == "NOT_MEASURED"
    assert "vout" in result["metrics"]["source_measurement_coverage"]["missing"]


def test_completed_op_does_not_skip_delivered_non_op_work(project):
    options, row = _completed_a05(project, extra_specs=[{
        "name": "settling", "max": 1, "unit": "s",
        "measurement": {"analysis": "TRAN", "expression": "time", "unit": "s",
                        "statistic": "AVG", "from_s": 0, "to_s": 1e-6}}])
    deck = project / "phase3/analog/stage/tb_stage.sp"
    deck.write_text(deck.read_text().replace("meas tran level", "meas tran settling")
                   .replace("avg v(out)", "avg time").replace("from=100n", "from=0"))
    calls = []
    def run(program, argv, **kwargs):
        calls.append((program, argv))
        return _native_context_output("settling = 0.2\n", [{"name":"settling", "analysis":"tran", "type":"avg", "pass":True, "value":0.2}])(program, argv, **kwargs)
    result = sim.run_step("A07", project, {"name": "stage"}, options, run)
    assert len(calls) == 1 and calls[0][0] == "@ngspice"
    assert str(deck) in calls[0][1]
    assert row["executions"][0]["args"][-1] not in calls[0][1]
    assert result["status"] == "PASS", result["detail"]
    assert result["metrics"]["source_measurement_coverage"]["missing"] == []
    assert result["metrics"]["measurement_definition_coverage"]["missing"] == []
    assert result["metrics"]["analysis_coverage"]["missing"] == []


def test_completed_op_cannot_overwrite_a_new_canonical_measurement_violation(project):
    options, row = _completed_a05(project, extra_specs=[{
        "name": "settling", "max": 1, "unit": "s",
        "measurement": {"analysis": "TRAN", "expression": "time", "unit": "s",
                        "statistic": "AVG", "from_s": 0, "to_s": 1e-6}}])
    spec = project / "phase3/analog/stage/spec.json"
    source = json.loads(spec.read_text())
    source["specs"][0]["measurement"] = {"analysis": "OP", "expression": "v(out)", "unit": "V"}
    spec.write_text(json.dumps(source))
    deck = project / "phase3/analog/stage/tb_stage.sp"
    deck.write_text(deck.read_text().replace(".control\n", ' .control\nop\nlet output = v(out)\necho "MEAS vout=" $&output\n'.lstrip())
        .replace("meas tran level", "meas tran settling")
        .replace("avg v(out)", "avg time").replace("from=100n", "from=0"))
    result = sim.run_step("A07", project, {"name": "stage"}, options,
        _native_context_output("MEAS vout=1.5\nsettling = 0.2\n", [{"name":"settling", "analysis":"tran", "type":"avg", "pass":True, "value":0.2}]))
    assert result["status"] == "FAIL", result["detail"]
    assert result["metrics"]["vout"] == 1.5
    assert result["metrics"]["op_measurements"]["vout"] == 1.2


@pytest.mark.parametrize("unit,native_value,expected,source_value,limits", [
    ("A", 30e-6, "PASS", 30, None), ("A", 60e-6, "FAIL", 60, None),
    ("mA", 0.06, "FAIL", 60, None), ("µA", 30, "PASS", 30, None),
    ("V", 60e-6, "NOT_MEASURED", None, None),
    ("", 60e-6, "NOT_MEASURED", None, None),
    ("A", 60e-6, "FAIL", 60, {"iq": {"max": 100, "unit": "µA"},
        "vout": {"min": 1.1, "max": 1.3, "unit": "V"}, "settling": {"max": 1, "unit": "s"}}),
])
@pytest.mark.parametrize("binding_source", ["source", "topology"])
def test_new_canonical_current_uses_its_native_unit_before_source_limits(
        project, unit, native_value, expected, source_value, limits, binding_source):
    options, _ = _completed_a05(project, extra_specs=[{
        "name": "settling", "max": 1, "unit": "s",
        "measurement": {"analysis": "TRAN", "expression": "time", "unit": "s",
                        "statistic": "AVG", "from_s": 0, "to_s": 1e-6}}])
    if limits is not None:
        options["config"] = {"blocks": {"stage": {"limits": limits}}}
    bdir = project / "phase3/analog/stage"
    source = json.loads((bdir / "spec.json").read_text())
    expression = {"mA": "-i(v1)*1e3", "µA": "-i(v1)*1e6", "V": "v(out)"}.get(unit, "-i(v1)")
    binding = {"analysis": "OP", "expression": expression, "unit": unit}
    if binding_source == "source":
        source["specs"][1]["measurement"] = binding
    else:
        (bdir / "topology.json").write_text(json.dumps({
            "testbench": {"measurements": {"iq": binding}}}))
    (bdir / "spec.json").write_text(json.dumps(source))
    (bdir / "tb_stage.sp").write_text(
        '.include "stage.sp"\nxdut in out stage\nv1 in 0 1\n.control\nop\n'
        f'let current={expression}\necho "MEAS iq=" $&current\n'
        'tran 1n 1u\nmeas tran settling avg time from=0 to=1u\n.endc\n.end\n')
    calls = []
    def run(*args, **kwargs):
        calls.append(args)
        return _native_context_output(f"MEAS iq={native_value}\nsettling = 0.2\n", [{"name":"settling", "analysis":"tran", "type":"avg", "pass":True, "value":0.2}])(*args, **kwargs)
    result = sim.run_step("A07", project, {"name": "stage"}, options, run)
    assert len(calls) == 1
    assert result["status"] == expected, result["detail"]
    assert result["metrics"]["iq"] == native_value
    current = next(item for item in reversed(result["metrics"]["attributed_measurements"])
                   if item["name"] == "iq")
    assert current["name"] == "iq"
    assert current["native_value"] == native_value
    assert current["native_unit"] == unit
    assert current["unit"] == "µA"
    if source_value is None:
        assert current["status"] == "NOT_MEASURED"
        assert "iq" in result["metrics"]["source_measurement_coverage"]["missing"]
    else:
        assert current["value"] == pytest.approx(source_value)
        assert current["violation"] is (expected == "FAIL")


@pytest.mark.parametrize("binding", [None, {}, {"analysis": "OP", "expression": "1", "unit": "A"}])
def test_invalid_source_unit_binding_never_borrows_topology_units(project, binding):
    options, _ = _completed_a05(project, extra_specs=[{
        "name": "settling", "max": 1, "unit": "s",
        "measurement": {"analysis": "TRAN", "expression": "time", "unit": "s",
                        "statistic": "AVG", "from_s": 0, "to_s": 1e-6}}])
    bdir = project / "phase3/analog/stage"
    source = json.loads((bdir / "spec.json").read_text())
    source["specs"][1]["measurement"] = binding
    (bdir / "spec.json").write_text(json.dumps(source))
    (bdir / "topology.json").write_text(json.dumps({"testbench": {"measurements": {
        "iq": {"analysis": "OP", "expression": "-i(v1)", "unit": "A"}}}}))
    (bdir / "tb_stage.sp").write_text(
        '.include "stage.sp"\nxdut in out stage\nv1 in 0 1\n.control\nop\n'
        'let current=-i(v1)\necho "MEAS iq=" $&current\n'
        'tran 1n 1u\nmeas tran settling avg time from=0 to=1u\n.endc\n.end\n')
    result = sim.run_step("A07", project, {"name": "stage"}, options,
        lambda *args, **kwargs: {"returncode": 0, "stdout": "MEAS iq=6e-5\nsettling = 0.2\n"})
    assert result["status"] == "NOT_MEASURED", result["detail"]
    assert "iq" in result["metrics"]["source_measurement_coverage"]["missing"]


def test_completed_op_method_coverage_does_not_invent_numeric_limits(project):
    options, _ = _completed_a05(project)
    spec = project / "phase3/analog/stage/spec.json"
    source = json.loads(spec.read_text())
    source["specs"][0] = {"name": "vout", "target": 1.2, "unit": "V"}
    spec.write_text(json.dumps(source))
    methods = sim.run_step("A06", project, {"name": "stage"}, options, _calibration_only)
    assert methods["status"] == "PASS"
    assert methods["metrics"]["measurement_definition_coverage"]["missing"] == []
    measured = sim.run_step("A07", project, {"name": "stage"}, options, _calibration_only)
    # A nominal value without bounds is reported as an observation: measured,
    # never compared with an invented limit and never relabelled NOT_MEASURED.
    assert measured["metrics"]["source_measurement_coverage"]["missing"] == []
    assert measured["metrics"]["observed_without_source_limit"] == ["vout"]
    assert measured["metrics"]["measured_spec_violations"] == []
    assert measured["status"] == "PASS"


@pytest.mark.parametrize("overrides", [
    {"nominal_testbench": "phase3/analog/stage/tb_stage.sp"},
    {"testbench": "phase3/analog/stage/tb_stage.sp"},
    {"netlist": "phase3/analog/stage/stage.sp"},
    {"spec": "phase3/analog/stage/spec.json"},
])
def test_completed_op_does_not_supply_an_explicit_different_nominal_view(project, overrides):
    options, _ = _completed_a05(project)
    options["config"] = {"blocks": {"stage": overrides}}
    result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
    assert result["status"] == "NOT_MEASURED"
    assert not result.get("reused_native")


def test_completed_op_does_not_override_explicit_a05_custom_deck(project):
    options, row = _completed_a05(project)
    options["config"] = {"steps": {"A05": {"op_deck": row["outputs"][0]}}}
    result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
    assert result["status"] == "NOT_MEASURED"
    assert not result.get("reused_native")


def test_completed_op_native_pass_cannot_erase_an_explicit_study_violation(project):
    entry = _retained_native_study(project, vout=1.5)
    options, _ = _completed_a05(project)
    options["config"] = {"blocks": {"stage": {"measurement_studies": [entry]}}}
    result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
    assert result["status"] == "FAIL"
    assert "vout" in result["metrics"]["measured_spec_violations"]


def test_completed_op_wrong_native_dimension_is_unmeasured(project):
    options, row = _completed_a05(project)
    row["metrics"]["op_units"]["iq"] = "V"
    result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
    assert result["status"] == "NOT_MEASURED"
    assert "iq" in result["metrics"]["source_measurement_coverage"]["missing"]


@pytest.mark.parametrize("step", ["A06", "A07"])
def test_completed_op_cannot_remove_an_explicit_additional_measurement(project, step):
    options, _ = _completed_a05(project)
    options["config"] = {"blocks": {"stage": {"required_measurements": ["vout", "iq", "extra"]}}}
    result = sim.run_step(step, project, {"name": "stage"}, options, _calibration_only)
    assert result["status"] == "NOT_MEASURED"
    assert "extra" in result["detail"]


@pytest.mark.parametrize("source", ["sidecar", "config", "previous"])
def test_incomplete_a06_a07_adopt_exact_retained_native_studies_without_duplicate_execution(project, source):
    entry = _retained_native_study(project)
    config = {"blocks": {"stage": {"measurement_studies": [entry]}}}
    if source == "sidecar":
        (project / "phase3/analog/stage/measurement_studies.json").write_text(json.dumps([entry]))
        config = {}
    launched = []

    def calibration_only(program, argv, **kwargs):
        # The retained study is adopted, never re-run; only the known-stimulus
        # calibration of its bench (a different, ideal-reference run) may launch.
        launched.append(program)
        if program != "analog_bound_measurements.py" or "--calibrate" not in argv:
            raise AssertionError("a native producer must not have been launched")
        return {"returncode": 2}
    result = sim.run_step("A06", project, {"name": "stage"}, _options(config=config), calibration_only)
    assert launched == ["analog_bound_measurements.py"]
    assert result["status"] == "NOT_MEASURED"
    assert result["metrics"]["vout"] == 1.2 and result["metrics"]["iq"] == 20
    assert "known_stimulus_calibration" not in result["metrics"]
    assert result["metrics"]["source_measurement_coverage"]["missing"] == ["dropout", "psrr"]
    if source == "previous":
        entry.pop("result")
    nominal = sim.run_step("A07", project, {"name": "stage"},
        _options(config=config, previous_results={"A06": {"stage": result}}), _never)
    assert nominal["status"] == "NOT_MEASURED"
    assert nominal["metrics"]["native_measurement_studies"][0]["reused"] is True
    assert nominal["metrics"]["vout"] == 1.2 and nominal["metrics"]["iq"] == 20
    assert nominal["executions"] == []  # No canonical PRE claim from a different stimulus.


def test_partial_native_study_retains_real_failure_before_missing_performance(project):
    entry = _retained_native_study(project, vout=1.5)
    result = sim.run_step("A07", project, {"name": "stage"},
        _options(config={"blocks": {"stage": {"measurement_studies": [entry]}}}), _never)
    assert result["status"] == "FAIL"
    assert result["metrics"]["measured_spec_violations"] == ["vout"]
    assert result["metrics"]["source_measurement_coverage"]["missing"] == ["dropout", "psrr"]


def test_stale_or_changed_native_transcript_cannot_supply_retained_values(project):
    entry = _retained_native_study(project)
    record = json.loads(Path(entry["result"]).read_text())
    Path(record["executions"][0]["log"]).write_text("MEAS vout=0 iq=0\n")
    calls = []
    def run(program, argv, **kwargs):
        calls.append(program)
        return {"returncode": 2}
    result = sim.run_step("A07", project, {"name": "stage"},
        _options(config={"blocks": {"stage": {"measurement_studies": [entry]}}}), run)
    assert calls == ["analog_bound_measurements.py"]
    assert result["status"] == "NOT_MEASURED" and "vout" not in result["metrics"]


@pytest.mark.parametrize('actual_temperature,reuse', [(-40, True), (27, False), (None, False)])
def test_retained_native_study_requires_actual_requested_temperature(project, actual_temperature, reuse):
    entry = _retained_native_study(project)
    result_path, bindings_path = Path(entry['result']), Path(entry['bindings'])
    record, bindings = json.loads(result_path.read_text()), json.loads(bindings_path.read_text())
    bindings['analysis']['temperature_c'] = -40
    bindings_path.write_text(json.dumps(bindings))
    record['bindings'] = bindings
    record['native_inputs']['bindings']['sha256'] = hashlib.sha256(bindings_path.read_bytes()).hexdigest()
    execution = record['executions'][0]
    log = Path(execution['log'])
    if actual_temperature is not None:
        log.write_text(f'Doing analysis at TEMP = {actual_temperature:.6f} and TNOM = 27\n' + log.read_text())
    execution['log_sha256'] = hashlib.sha256(log.read_bytes()).hexdigest()
    result_path.write_text(json.dumps(record))
    calls = []
    def run(program, argv, **kwargs):
        calls.append(program)
        return {'returncode': 2}
    result = sim.run_step('A07', project, {'name': 'stage'},
        _options(config={'blocks': {'stage': {'measurement_studies': [entry]}}}), run)
    assert calls == ([] if reuse else ['analog_bound_measurements.py'])
    assert ('vout' in result['metrics']) == reuse


@pytest.mark.parametrize("rc,diagnostic,expected", [
    (1, "", "FAIL"), (0, ";;RESIDUAL_FAIL worst_ratio=2.5\n", "FAIL"),
    (0, "Error: native AC analysis failed\n", "FAIL"), (143, "", "NOT_MEASURED")])
def test_cached_pass_word_cannot_hide_actual_native_failure_or_interruption(project, rc, diagnostic, expected):
    entry = _retained_native_study(project)
    path = Path(entry["result"])
    record = json.loads(path.read_text())
    record["status"] = "PASS"
    execution = record["executions"][0]
    execution["returncode"] = rc
    log = Path(execution["log"])
    log.write_text(log.read_text() + diagnostic)
    execution["log_sha256"] = hashlib.sha256(log.read_bytes()).hexdigest()
    path.write_text(json.dumps(record))
    result = sim.run_step("A07", project, {"name": "stage"},
        _options(config={"blocks": {"stage": {"measurement_studies": [entry]}}}), _never)
    assert result["status"] == expected
    assert result["metrics"]["native_measurement_studies"][0]["status"] == expected
    assert "vout" not in result["metrics"] and "iq" not in result["metrics"]


@pytest.mark.parametrize("transcript,returncode,expected", [
    ("level = 1.0 from=1e-7 to=1e-6\n", 0, "PASS"),
    pytest.param("MEAS level=1.0e+\n", 0, "NOT_MEASURED", id="truncated-echo"),
    pytest.param("level =\n1.0\n", 0, "NOT_MEASURED", id="split-native-record"),
    pytest.param("MEAS level=1.0e+00\n", 0, "PASS", id="complete-echo"),
    pytest.param("MEAS level=1.5e+00\n", 0, "FAIL", id="violating-echo"),
    ("level = 1.5\n", 0, "FAIL"),
    ("level = 1.0\nError: transient analysis failed\n", 0, "FAIL"),
    ("level = 1.0\ntran simulation(s) aborted\n", 0, "FAIL"),
    ("level = 1.0\n;;RESIDUAL_FAIL worst_ratio=2.5\n", 0, "FAIL"),
    ("simulation ended\n", 0, "NOT_MEASURED"),
    ("level = 1.0\n", 1, "FAIL"),
])
def test_a07_uses_native_result_and_propagates_failure(project, transcript, returncode, expected):
    calls = []
    def run(program, argv, **kwargs):
        calls.append((program, argv, kwargs))
        return {"returncode": returncode, "stdout": transcript, "stderr": ""}
    result = sim.run_step("A07", project, {"name": "stage"}, _options(), run)
    assert result["status"] == expected
    assert calls[0][0] == "@ngspice"
    log = result["executions"][0]["stdout_path"]
    assert calls[0][1][:4] == ["-b", str(project / "phase3/analog/stage/tb_stage.sp"), "-o", log]
    assert calls[0][1][4].startswith("--json-measure=")
    assert calls[0][2]["outputs"] == [log]
    assert len(result["executions"]) == 1


def test_a07_never_scores_a_metric_without_source_limit(project):
    (project / "phase3/analog/stage/spec.json").write_text('{"specs": []}')
    result = sim.run_step("A07", project, {"name": "stage"}, _options(),
                          lambda *a, **k: {"returncode": 0, "stdout": "level = 1.0\n"})
    assert result["status"] == "NOT_MEASURED"
    assert result["metrics"] == {"level": 1.0}


def test_a07_override_inputs_reach_native_execution(project):
    block = project / "phase3/analog/stage"
    netlist, deck, spec = (block / leaf for leaf in ("alternate.sp", "nominal.sp", "alternate_spec.json"))
    netlist.write_text((block / "stage.sp").read_text())
    deck.write_text((block / "tb_stage.sp").read_text().replace('"stage.sp"', '"alternate.sp"'))
    spec.write_text((block / "spec.json").read_text())
    expected = {role: {"path": str(path)}
                for role, path in (("netlist", netlist), ("testbench", deck), ("spec", spec))}
    def run(program, argv, **kwargs):
        assert argv[:4] == ["-b", str(deck), "-o", kwargs["outputs"][0]]
        assert argv[4].startswith("--json-measure=")
        deck.write_text("* changed after native execution started\n")
        return {"returncode": 0, "stdout": "level = 1.0\n"}
    options = _options(config={"blocks": {"stage": {
        "netlist": str(netlist.relative_to(project)), "nominal_testbench": str(deck.relative_to(project)),
        "spec": str(spec.relative_to(project))}}})
    result = sim.run_step("A07", project, {"name": "stage"}, options, run)
    assert result["status"] == "PASS"
    assert result["metrics"]["level"] == 1.0
    assert result["native_inputs"] == expected


def test_a07_input_drift_does_not_erase_measured_failure(project):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    def run(*args, **kwargs):
        deck.write_text("* changed after native execution started\n")
        return {"returncode": 0, "stdout": "level = 1.5\n"}
    result = sim.run_step("A07", project, {"name": "stage"}, _options(), run)
    assert result["status"] == "FAIL"
    assert "outside declared spec limit" in result["detail"]


@pytest.mark.parametrize("rc", [130, 137, 143, -9, -15])
def test_a07_interruption_without_measured_failure_is_unmeasured(project, rc):
    result = sim.run_step("A07", project, {"name": "stage"}, _options(),
                          lambda *a, **k: {"returncode": rc, "stdout": "", "stderr": "interrupted"})
    assert result["status"] == "NOT_MEASURED"
    assert "interrupted" in result["detail"]


def test_a07_measured_failure_precedes_another_missing_or_malformed_limit(project):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    deck.write_text(deck.read_text().replace(".endc", "meas tran other avg v(out)\n.endc"))
    options = _options(config={"blocks": {"stage": {"limits": {
        "level": {"min": 0.9, "max": 1.1}, "other": {"max": "unknown"}}}}})
    result = sim.run_step("A07", project, {"name": "stage"}, options,
                          lambda *a, **k: {"returncode": 0, "stdout": "level = 1.5\nother = 1.0\n"})
    assert result["status"] == "FAIL"
    assert "outside declared spec limit: level" in result["detail"]


def _process_starttime(pid):
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])


@contextmanager
def _live_process(executable, deck, log):
    # Popen can return while /proc/<pid>/cmdline is still empty. Establish
    # readiness independently of the guard whose refusal this fixture tests.
    argv = [str(executable), "-c", "import time; print('LIVE_READY', flush=True); time.sleep(30)",
            "-b", str(deck), "-o", str(log)]
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline() == "LIVE_READY\n"
        yield process, argv
    finally:
        process.terminate()
        process.wait()
        process.stdout.close()


def test_selected_local_ngspice_identity_comes_from_current_resolver(monkeypatch):
    selected = Path(sys.executable).resolve()
    monkeypatch.setattr(shutil, "which", lambda name: str(selected) if name == "ngspice" else None)
    assert sim._selected_ngspice_identity({"container": ""}) == {
        "scope": "host", "path": str(selected)}


def test_selected_container_ngspice_identity_uses_remote_digest_not_host_foss(
        monkeypatch):
    selected = "/foss/tools/ngspice/bin/ngspice"
    monkeypatch.setattr(sim.sweep, "_resolve_ngspice", lambda container: selected)
    assert sim._selected_ngspice_identity({"container": "native-container"}) == {
        "scope": "container", "path": selected}


def test_running_native_work_is_retained_without_duplicate_launch(project, monkeypatch, tmp_path):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    # sys.executable may be a launcher that execs a different ELF after Popen
    # returns. Bind the actual interpreter, as the live-process guard does.
    executable = Path("/proc/self/exe").resolve()
    selected = {"scope": "host", "path": str(executable)}
    monkeypatch.setattr(sim, "_selected_ngspice_identity", lambda options: selected)
    log = tmp_path / "native.log"
    log.write_text("running\n")
    with _live_process(executable, deck, log) as (process, argv):
        record = {"pid": process.pid, "starttime": _process_starttime(process.pid), "argv": argv,
                  "executable": str(executable.resolve()),
                  "deck": str(deck),
                  "log": str(log)}
        options = _options(container="", config={"active_runs": {"stage": [record]}})
        result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
        assert result["status"] == "NOT_MEASURED"
        assert result["executions"] == [{**record, "transport_identity": "VERIFIED",
                                         "selected_tool": selected}]
        assert "existing native jobs" in result["detail"]


def test_unrelated_live_pid_cannot_suppress_native_launch(project):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    record = {"pid": os.getpid(), "starttime": _process_starttime(os.getpid()),
              "argv": ["ngspice", "-b", str(deck), "-o", "existing.log"],
              "executable": sys.executable,
              "deck": str(deck),
              "log": "existing.log"}
    calls = []
    result = sim.run_step("A07", project, {"name": "stage"},
                          _options(container="", config={"active_runs": {"stage": [record]}}),
                          lambda *a, **k: calls.append((a, k)) or {"returncode": 0, "stdout": "level = 1.0\n"})
    assert result["status"] == "PASS"
    assert calls and calls[0][0][0] == "@ngspice"


@pytest.mark.parametrize("mutation", ["starttime", "argv", "log", "selected_tool", "container", "cmdline_unobservable"])
def test_active_run_requires_complete_live_transport_identity(project, monkeypatch, tmp_path, mutation):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    executable = Path("/proc/self/exe").resolve()
    selected = {"scope": "host", "path": str(executable)}
    monkeypatch.setattr(sim, "_selected_ngspice_identity", lambda options: selected)
    log = tmp_path / "native.log"
    log.write_text("running\n")
    with _live_process(executable, deck, log) as (process, argv):
        record = {"pid": process.pid, "starttime": _process_starttime(process.pid), "argv": argv,
                  "executable": str(executable.resolve()),
                  "deck": str(deck),
                  "log": str(log)}
        options = _options(container="", config={"active_runs": {"stage": [record]}})
        assert sim._active_runs(options, "stage") == [
            {**record, "transport_identity": "VERIFIED", "selected_tool": selected}]
        changed = dict(record)
        if mutation == "starttime":
            changed["starttime"] += 1
        elif mutation == "argv":
            changed["argv"] = [*argv, "--not-live"]
        elif mutation == "log":
            changed["log"] = str(tmp_path / "other.log")
        elif mutation == "selected_tool":
            monkeypatch.setattr(sim, "_selected_ngspice_identity", lambda options: {
                **selected, "path": str(tmp_path / "different-native-tool")})
        elif mutation == "cmdline_unobservable":
            read_bytes = Path.read_bytes
            cmdline = Path("/proc") / str(process.pid) / "cmdline"
            monkeypatch.setattr(Path, "read_bytes", lambda path:
                b"" if path == cmdline else read_bytes(path))
        else:
            changed["container"] = "claimed-container"
            changed["cid"] = "claimed-cid"
        changed_options = _options(container=("required-container" if mutation == "container" else ""),
                                   config={"active_runs": {"stage": [changed]}})
        assert sim._active_runs(changed_options, "stage") == []


def test_copied_python_named_ngspice_is_not_selected_native_tool(project, monkeypatch, tmp_path):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    selected_executable = Path(sys.executable).resolve()
    selected = {"scope": "host", "path": str(selected_executable)}
    monkeypatch.setattr(sim, "_selected_ngspice_identity", lambda options: selected)
    renamed = tmp_path / "ngspice"
    shutil.copy2(sys.executable, renamed)
    log = tmp_path / "renamed.log"
    log.write_text("not native ngspice\n")
    with _live_process(renamed, deck, log) as (process, argv):
        record = {"pid": process.pid, "starttime": _process_starttime(process.pid), "argv": argv,
                  "executable": str(renamed.resolve()),
                  "deck": str(deck),
                  "log": str(log)}
        options = _options(container="", config={"active_runs": {"stage": [record]}})
        assert sim._active_runs(options, "stage") == []


def test_unobservable_selected_tool_protects_plausible_active_job_without_verifying_it(
        project, monkeypatch, tmp_path):
    deck = project / "phase3/analog/stage/tb_stage.sp"
    executable = Path("/proc/self/exe").resolve()
    monkeypatch.setattr(sim, "_selected_ngspice_identity", lambda options: None)
    log = tmp_path / "unverified.log"
    log.write_text("running\n")
    with _live_process(executable, deck, log) as (process, argv):
        record = {"pid": process.pid, "starttime": _process_starttime(process.pid), "argv": argv,
                  "executable": str(executable),
                  "deck": str(deck),
                  "log": str(log)}
        options = _options(container="", config={"active_runs": {"stage": [record]}})
        active = sim._active_runs(options, "stage")
        assert active == [{**record, "transport_identity": "UNVERIFIED",
                           "reason": "selected ngspice identity is not currently observable"}]
        result = sim.run_step("A07", project, {"name": "stage"}, options, _never)
        assert result["status"] == "NOT_MEASURED"
        assert result["executions"] == active


def test_a08_requires_nominal_pass_before_native_pvt(project):
    result = sim.run_step("A08", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "NOT_MEASURED"
    assert "nominal A07" in result["detail"]


@pytest.mark.parametrize('step', ['A08', 'A09'])
@pytest.mark.parametrize('state', ['PASS', 'FAIL'])
def test_execution_input_sidecar_routes_existing_native_consumers(project, step, state):
    directory = project / 'phase3/analog/stage'
    (directory/'spec.json').write_text(json.dumps({'specs':[{'name':'vout','min':.9,'max':1.1,'unit':'V'}]}))
    reference = {'path':'actual-native.json','sha256':'bound-native-source'}
    key, filename = ('pvt','pvt_inputs.json') if step == 'A08' else ('statistics','statistics_inputs.json')
    settings = {'result':reference} if step == 'A08' else {'n':3,'references':[reference]}
    (directory/filename).write_text(json.dumps({key:settings}))
    seen = []
    def run(program, argv, **kwargs):
        seen.append(program)
        assert program == 'analog_native_physical.py'
        selected = json.loads(argv[argv.index('--settings')+1])
        expected = {'result':dict(reference,path=str(project/reference['path']))} if step == 'A08' else {
            'stage':'PRE','samples':3,'references':[dict(reference,path=str(project/reference['path']))]}
        assert selected == expected
        metrics = {'stage':'PRE','verdict':state,'mc_runs':3,
            'spec_yield':{'vout':{'runs_scored':3,'yield_pct':100}},'total_corners':9,'corners_executed':9,
            'full_pvt_sweep_executed':True,'design_traceable':True,
            'source_context_coverage':{'vout':{'required_contexts':9,'measured_contexts':9,'missing_contexts':[]}}}
        Path(kwargs['outputs'][0]).write_text(json.dumps({'status':state,'metrics':metrics,'outputs':[]}))
        return {'returncode':0 if state == 'PASS' else 1}
    result = sim.run_step(step,project,{'name':'stage'},_options(previous_results={'A07':{'stage':{'status':'PASS'}}}),run)
    assert result['status'] == state and len(seen) == 1


@pytest.mark.parametrize('step', ['A08', 'A09'])
@pytest.mark.parametrize('location', ['block', 'global_step', 'block_step'])
def test_execution_input_explicit_configuration_overrides_sidecar_defaults(project, step, location):
    directory = project / 'phase3/analog/stage'
    key, filename = ('pvt','pvt_inputs.json') if step == 'A08' else ('statistics','statistics_inputs.json')
    sidecar = {'result':{'path':'unused.json','sha256':'unused'}} if step == 'A08' else {'n':3,'references':[{'path':'unused.json','sha256':'unused'}]}
    (directory/filename).write_text(json.dumps({key:sidecar}))
    # An explicit invalid reference must refuse; it cannot fall back to the valid local default.
    explicit = {key:{'result':{}} if step == 'A08' else {'n':1,'references':[{'path':'explicit','sha256':'h'}]}}
    config = {'blocks':{'stage':explicit}} if location == 'block' else {'steps':{step:explicit}} if location == 'global_step' else {'blocks':{'stage':{'steps':{step:explicit}}}}
    result = sim.run_step(step,project,{'name':'stage'},_options(config=config,
        previous_results={'A07':{'stage':{'status':'PASS'}}}),_never)
    assert result['status'] == 'NOT_MEASURED'


@pytest.mark.parametrize('step', ['A08', 'A09'])
@pytest.mark.parametrize('body', ['{', '[]', 'null'])
def test_execution_input_malformed_sidecar_refuses_before_native(project, step, body):
    filename = 'pvt_inputs.json' if step == 'A08' else 'statistics_inputs.json'
    (project/'phase3/analog/stage'/filename).write_text(body)
    result = sim.run_step(step,project,{'name':'stage'},_options(previous_results={'A07':{'stage':{'status':'PASS'}}}),_never)
    assert result['status'] == 'NOT_MEASURED' and filename in result['detail']


def _incremental_pvt_manifest(project, fault=None):
    bdir = project / 'phase3/analog/stage'
    (bdir / 'spec.json').write_text(json.dumps({'specs': [
        {'name': 'ENOB', 'min': 14, 'unit': 'bit'},
        {'name': 'Vref', 'min': 0.8, 'max': 1.2, 'unit': 'V'}]}))
    views = {role: {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
             for role, path in zip(('netlist', 'testbench', 'spec'), sim._inputs(project, 'stage', {}))}
    manifest = {'kind': 'incremental_capture_pvt', 'stage': 'PRE', 'block': 'stage',
                'project': str(project), 'image': 'actual-pin', 'native_inputs': views}
    if fault in ('project', 'block', 'image'):
        manifest[fault] = 'another-source'
    elif fault == 'dut':
        views['netlist']['sha256'] = 'other-dut'
    elif fault == 'views_list':
        manifest['native_inputs'] = ['not-an-object']
    elif fault == 'role_list':
        views['spec'] = ['not-a-view']
    path = project / 'incremental-pvt-manifest.json'
    path.write_text(json.dumps(manifest))
    reference = {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    if fault == 'digest':
        reference['sha256'] = 'changed-manifest'
    return _options(image='actual-pin', workers=3, cpus=3,
        previous_results={'A07': {'stage': {'status': 'PASS'}}},
        config={'blocks': {'stage': {'pvt': {'kind': 'incremental_capture', 'manifest': reference}}}})


@pytest.mark.parametrize('fault', ['project', 'block', 'views_list', 'role_list'])
def test_a08_incremental_pvt_refuses_another_source_or_runtime_before_launch(project, fault):
    result = sim.run_step('A08', project, {'name': 'stage'}, _incremental_pvt_manifest(project, fault), _never)
    assert result['status'] == 'NOT_MEASURED'


@pytest.mark.parametrize('state,fault,expected', [
    ('PASS', None, 'PASS'), ('FAIL', None, 'FAIL'),
    ('PASS', 'missing_vref', 'NOT_MEASURED'), ('PASS', 'vref_gaps', 'NOT_MEASURED'),
    ('PASS', 'native_rc', 'NOT_MEASURED'), ('FAIL', 'post', 'NOT_MEASURED')])
def test_a08_incremental_pvt_uses_real_series_driver_and_requires_both_source_outputs(
        project, state, fault, expected):
    options = _incremental_pvt_manifest(project)
    def run(program, argv, **kwargs):
        assert program == 'analog_incremental_pvt.py'
        assert argv[:1] == ['run']
        assert argv[argv.index('--workers') + 1] == '3'
        assert argv[argv.index('--cpus') + 1] == '3'
        assert argv[argv.index('--image') + 1] == 'actual-pin'
        coverage = {key: {'required_contexts': 9, 'measured_contexts': 9, 'missing_contexts': []}
                    for key in ('enob', 'vref')}
        if fault == 'missing_vref':
            coverage.pop('vref')
        if fault == 'vref_gaps':
            coverage['vref']['gaps'] = ['missing actual reference table']
        Path(kwargs['outputs'][0]).write_text(json.dumps({'status': state, 'metrics': {
            'stage': 'POST' if fault == 'post' else 'PRE', 'total_corners': 9, 'corners_executed': 9,
            'full_pvt_sweep_executed': True, 'design_traceable': True, 'source_context_coverage': coverage},
            'outputs': ['native-series-directory'], 'native_inputs': {'actual-native': {'path': 'source', 'sha256': 'bytes'}}}))
        return {'returncode': 1 if state == 'FAIL' or fault == 'native_rc' else 0}
    result = sim.run_step('A08', project, {'name': 'stage'}, options, run)
    assert result['status'] == expected
    assert 'native-series-directory' in result['outputs']
    assert 'actual-native' in result['native_inputs']


@pytest.mark.parametrize("native_status,gate_rc,expected", [("PASS", 0, "PASS"), ("FAIL", 1, "FAIL"), ("NOT_MEASURED", 0, "NOT_MEASURED")])
def test_a08_runs_existing_native_sweep_and_consumer(project, native_status, gate_rc, expected):
    spec = project / "phase3/analog/stage/spec.json"
    spec.write_text(json.dumps({"specs": [{"name": "vout", "min": 0.9, "max": 1.1, "unit": "V"}]}))
    calls = []
    def run(program, argv, **kwargs):
        calls.append(program)
        if program == "analog_real_corner_sweep.py":
            output = Path(kwargs["outputs"][0])
            output.write_text(json.dumps({"full_pvt_sweep_executed": True, "design_traceable": True,
                                          "total_corners": 9, "corners_executed": 9,
                                          "spec_results": [{"name": "vout", "status": native_status, "value": 1.0}]}))
            return {"returncode": 0}
        Path(kwargs["outputs"][0]).write_text(json.dumps({"verdict": native_status}))
        return {"returncode": gate_rc}
    options = _options(previous_results={"A07": {"stage": {"status": "PASS"}}})
    result = sim.run_step("A08", project, {"name": "stage"}, options, run)
    assert result["status"] == expected
    assert calls == ["analog_real_corner_sweep.py", "analog_a4_corner_sweep_check.py"]


@pytest.mark.parametrize("current,status,expected", [(True, "FAIL", "FAIL"),
    (True, "PASS", "NOT_MEASURED"), (False, "FAIL", "NOT_MEASURED")])
def test_a08_nonzero_producer_preserves_only_current_explicit_spec_failure(project, current, status, expected):
    output = project / "phase3/analog/stage/corner_results.json"
    record = {"spec_results": [{"name": "level", "value": 1.5, "status": status}]}
    if not current:
        output.write_text(json.dumps(record))
    def run(program, argv, **kwargs):
        assert program == "analog_real_corner_sweep.py"
        if current:
            output.write_text(json.dumps(record))
        return {"returncode": 2, "log": "native-pvt.log"}
    result = sim.run_step("A08", project, {"name": "stage"},
        _options(previous_results={"A07": {"stage": {"status": "PASS"}}}), run)
    assert result["status"] == expected
    assert result["executions"][0]["returncode"] == 2
    if current:
        assert result["metrics"]["spec_results"] == record["spec_results"]


@pytest.mark.parametrize("complete,expected", [(False, "NOT_MEASURED"), (True, "PASS")])
def test_a08_requires_all_source_performance_metrics_but_not_input_conditions(project, complete, expected):
    spec = project / "phase3/analog/stage/spec.json"
    spec.write_text(json.dumps({"specs": [
        {"name": "dropout", "max": 0.5, "unit": "V"},
        {"name": "iq", "max": 50, "unit": "uA"},
        {"name": "psrr", "min": 40, "unit": "dB"},
        {"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"},
        {"name": "vin", "min": 1.6, "max": 2.0, "unit": "V"},
        {"name": "iout", "min": 0.1, "max": 1.0, "unit": "mA"},
    ]}))
    rows = [{"name": "vout", "status": "PASS", "value": 1.2}]
    if complete:
        rows += [{"name": "dropout", "status": "PASS", "value": 0.3},
                 {"name": "iq", "status": "PASS", "value": 20},
                 {"name": "psrr", "status": "PASS", "value": 50}]
    def run(program, argv, **kwargs):
        output = Path(kwargs["outputs"][0])
        if program == "analog_real_corner_sweep.py":
            output.write_text(json.dumps({"full_pvt_sweep_executed": True, "design_traceable": True,
                                          "total_corners": 9, "corners_executed": 9,
                                          "spec_results": rows}))
        else:
            output.write_text('{"verdict": "PASS"}')
        return {"returncode": 0}
    options = _options(previous_results={"A07": {"stage": {"status": "PASS"}}})
    result = sim.run_step("A08", project, {"name": "stage"}, options, run)
    assert result["status"] == expected
    coverage = result["metrics"]["source_measurement_coverage"]
    assert coverage["required"] == ["dropout", "iq", "psrr", "vout"]
    assert coverage["missing"] == ([] if complete else ["dropout", "iq", "psrr"])
    assert result["metrics"]["corners_executed"] == 9


@pytest.mark.parametrize("verdict,rc,runs,expected", [("PASS", 0, 8, "PASS"), ("FAIL", 0, 8, "FAIL"), ("UNSCOREABLE", 2, 0, "NOT_MEASURED"), ("PASS", 0, 0, "NOT_MEASURED")])
def test_a09_preserves_native_mc_verdict_even_with_rc_zero(project, verdict, rc, runs, expected):
    (project / "phase3/analog/stage/spec.json").write_text(json.dumps({"specs": [{"name": "vout", "min": 0.9, "max": 1.1}]}))
    def run(program, argv, **kwargs):
        assert program == "analog_native_sim.py" and argv[0] == "mc"
        assert argv[argv.index("--pdk") + 1] == "project-process"
        Path(kwargs["outputs"][0]).write_text(json.dumps({"verdict": verdict, "mc_runs": runs, "mc_yield_pct": 100 if verdict == "PASS" else 0,
            "spec_yield": {"vout": {"runs_scored": runs, "yield_pct": 100 if verdict == "PASS" else 0}}}))
        return {"returncode": rc}
    result = sim.run_step("A09", project, {"name": "stage"},
                          _options(previous_results={"A07": {"stage": {"status": "PASS"}}}), run)
    assert result["status"] == expected


def test_a09_does_not_launch_mc_for_unresolved_nominal(project):
    result = sim.run_step("A09", project, {"name": "stage"}, _options(), _never)
    assert result["status"] == "NOT_MEASURED"
    assert "nominal A07" in result["detail"]


def _incremental_statistics_manifest(project, fault=None):
    options = _incremental_pvt_manifest(project, fault)
    config = options['config']['blocks']['stage']
    reference = config.pop('pvt')['manifest']
    path = Path(reference['path'])
    body = json.loads(path.read_text())
    body.update(kind='incremental_capture_statistics', requested_samples=2)
    path.write_text(json.dumps(body))
    if fault != 'digest':
        reference['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    config['statistics'] = {'kind': 'incremental_capture', 'n': 2, 'manifest': reference}
    return options


@pytest.mark.parametrize('fault', ['project', 'block', 'views_list', 'role_list'])
def test_a09_incremental_statistics_refuses_another_source_or_runtime_before_launch(project, fault):
    result = sim.run_step('A09', project, {'name': 'stage'}, _incremental_statistics_manifest(project, fault), _never)
    assert result['status'] == 'NOT_MEASURED'


@pytest.mark.parametrize('state,fault,expected', [
    ('PASS', None, 'PASS'), ('FAIL', None, 'FAIL'),
    ('PASS', 'activation', 'NOT_MEASURED'), ('PASS', 'sample_count', 'NOT_MEASURED'),
    ('PASS', 'missing_vref', 'NOT_MEASURED'), ('PASS', 'gaps', 'NOT_MEASURED'),
    ('PASS', 'native_rc', 'NOT_MEASURED'), ('FAIL', 'post', 'NOT_MEASURED'),
    ('FAIL', 'sample_count', 'FAIL')])
def test_a09_incremental_statistics_routes_real_cohorts_and_keeps_native_failure(
        project, state, fault, expected):
    options = _incremental_statistics_manifest(project)
    def run(program, argv, **kwargs):
        assert program == 'analog_incremental_statistics.py'
        assert argv[0] == 'run'
        assert argv[argv.index('--workers') + 1] == '3'
        assert argv[argv.index('--cpus') + 1] == '3'
        assert argv[argv.index('--image') + 1] == 'actual-pin'
        yields = {key: {'runs_scored': 2, 'yield_pct': 100} for key in ('enob', 'vref')}
        if fault == 'missing_vref':
            yields.pop('vref')
        Path(kwargs['outputs'][0]).write_text(json.dumps({'status': state, 'metrics': {
            'stage': 'POST' if fault == 'post' else 'PRE', 'requested_samples': 2,
            'samples_executed': 1 if fault == 'sample_count' else 2,
            'native_activation_proven': fault != 'activation',
            'gaps': ['missing chip'] if fault == 'gaps' else [],
            'spec_yield': yields, 'scope': 'actual native selected chip cohort'},
            'outputs': ['native-chip-directory'], 'native_inputs': {'actual-chip': {'path': 'source', 'sha256': 'bytes'}}}))
        return {'returncode': 1 if state == 'FAIL' or fault == 'native_rc' else 0}
    result = sim.run_step('A09', project, {'name': 'stage'}, options, run)
    assert result['status'] == expected
    if fault != 'post':
        assert 'native-chip-directory' in result['outputs']
        assert 'actual-chip' in result['native_inputs']


def test_a09_incremental_statistics_requires_the_explicit_prepared_population_count(project):
    options = _incremental_statistics_manifest(project)
    options['config']['blocks']['stage']['statistics']['n'] = 3
    assert sim.run_step('A09', project, {'name': 'stage'}, options, _never)['status'] == 'NOT_MEASURED'


@pytest.mark.parametrize('stage,verdict,runs,expected', [
    ('PRE', 'PASS', 3, 'PASS'), ('PRE', 'FAIL', 3, 'FAIL'),
    ('PRE', 'PASS', 2, 'NOT_MEASURED'), ('POST', 'PASS', 3, 'NOT_MEASURED')])
def test_a09_routes_actual_bound_studies_to_pre_population_and_exports_native_artifacts(
        project, stage, verdict, runs, expected):
    spec = project / 'phase3/analog/stage/spec.json'
    spec.write_text(json.dumps({'specs': [{'name': 'vout', 'min': 0.9, 'max': 1.1, 'unit': 'V'}]}))
    reference = {'path': 'native-source.json', 'sha256': 'abc'}
    views = {'source': {'path': str(spec), 'sha256': 'native-source-hash'}}
    def run(program, argv, **kwargs):
        assert program == 'analog_native_physical.py' and argv[0] == 'population'
        settings = json.loads(argv[argv.index('--settings') + 1])
        assert settings == {'stage': 'PRE', 'samples': 3, 'references': [
            dict(reference, path=str(project / 'native-source.json'))]}
        Path(kwargs['outputs'][0]).write_text(json.dumps({'status': verdict, 'metrics': {
            'stage': stage, 'verdict': verdict, 'mc_runs': runs,
            'spec_yield': {'vout': {'runs_scored': runs, 'yield_pct': 100}}},
            'outputs': ['actual-native-population'], 'native_inputs': views}))
        return {'returncode': 1 if verdict == 'FAIL' else 0}
    result = sim.run_step('A09', project, {'name': 'stage'}, _options(
        previous_results={'A07': {'stage': {'status': 'PASS'}}},
        config={'blocks': {'stage': {'statistics': {'n': 3, 'references': [reference]}}}}), run)
    assert result['status'] == expected
    if stage == 'PRE':
        assert 'actual-native-population' in result['outputs']
        assert result['native_inputs'] == views


@pytest.mark.parametrize('statistics', [{'n': 1, 'references': [{'path': 'r', 'sha256': 'h'}]},
    {'n': 3, 'references': []}, {'n': 3, 'references': [{}]}])
def test_a09_invalid_bound_sampling_plan_refuses_before_native_launch(project, statistics):
    result = sim.run_step('A09', project, {'name': 'stage'}, _options(
        previous_results={'A07': {'stage': {'status': 'PASS'}}},
        config={'blocks': {'stage': {'statistics': statistics}}}), _never)
    assert result['status'] == 'NOT_MEASURED'

@pytest.mark.parametrize("complete,expected", [(False, "NOT_MEASURED"), (True, "PASS")])
def test_a09_requires_source_metric_coverage_and_all_actual_samples(project, complete, expected):
    _source_performance_spec(project)
    yields = {"vout": {"runs_scored": 3, "yield_pct": 100}}
    for name in ("dropout", "iq", "psrr"):
        yields[name] = {"runs_scored": 3 if complete else 0, "yield_pct": 100 if complete else None}
    def run(program, argv, **kwargs):
        Path(kwargs["outputs"][0]).write_text(json.dumps({"verdict": "PASS", "mc_runs": 3,
            "mc_yield_pct": 100, "spec_yield": yields}))
        return {"returncode": 0}
    result = sim.run_step("A09", project, {"name": "stage"},
        _options(previous_results={"A07": {"stage": {"status": "PASS"}}}), run)
    assert result["status"] == expected
    assert result["metrics"]["mc_runs"] == 3
    assert result["metrics"]["source_measurement_coverage"]["missing"] == ([] if complete else ["dropout", "iq", "psrr"])


def test_mc_cli_uses_existing_native_api_without_legacy_cli_pdk_restriction(project, monkeypatch):
    import analog_mc_yield_run as mc
    calls = []
    payload = {"rc": 0, "verdict": "FAIL", "mc_runs": 3, "mc_yield_pct": 20,
               "reason": "Mānoa 目標"}
    def native(*args):
        calls.append(args)
        return payload
    monkeypatch.setattr(mc, "run_block", native)
    report = project / "native-mc.json"
    rc = sim.main(["mc", str(project), "--block", "stage", "--container", "native-tool", "--pdk", "project-process", "--n", "3", "--json", str(report)])
    assert calls == [(project, "stage", "native-tool", "project-process", 3)]
    assert rc == 0 and report.read_bytes() == (json.dumps(payload, indent=2) + "\n").encode()


def test_mc_cli_interrupted_publication_keeps_current_reader_on_complete_report(project, monkeypatch):
    import _atomic_artefact as atomic
    import analog_mc_yield_run as mc
    report = project / "native-mc.json"
    previous = {"rc": 0, "verdict": "PASS", "mc_runs": 2}
    report.write_text(json.dumps(previous, indent=2) + "\n")
    monkeypatch.setattr(mc, "run_block", lambda *args: {
        "rc": 1, "verdict": "FAIL", "mc_runs": 3, "reason": "replacement"})
    real_open = open

    class InterruptedFile:
        def __init__(self, handle):
            self.handle = handle

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def write(self, data):
            self.handle.write(data[:max(1, len(data) // 2)])
            raise KeyboardInterrupt("publication interrupted")

    def interrupted_open(path, *args, **kwargs):
        handle = real_open(path, *args, **kwargs)
        return InterruptedFile(handle) if atomic.is_temp_artefact(path) else handle

    monkeypatch.setattr(atomic, "open", interrupted_open, raising=False)
    with pytest.raises(KeyboardInterrupt, match="publication interrupted"):
        sim.main(["mc", str(project), "--block", "stage", "--container", "native-tool",
                  "--pdk", "project-process", "--n", "3", "--json", str(report)])
    assert json.loads(report.read_text()) == previous
    assert not atomic.temp_name_for(report).exists()


def test_a10_only_explicit_inapplicability_gets_na(project):
    absent = sim.run_step("A10", project, {"name": "stage"}, _options(), _never)
    declared = sim.run_step("A10", project, {"name": "stage"}, _options(config={"features": {"analog_trim": False}}), _never)
    assert absent["status"] == "NOT_MEASURED"
    assert declared["status"] == "NOT_APPLICABLE"
    derived = sim.run_step("A10", project, {"name": "stage"}, _options(features={"analog_trim": False}), _never)
    assert derived["status"] == "NOT_APPLICABLE"


def test_a10_runs_source_calibration_on_the_delivered_dut(project):
    options = _options(config={"blocks": {"stage": {"calibration": {
        "applicable": True, "testbench": "phase3/analog/stage/tb_stage.sp",
        "limits": {"level": {"min": 0.9, "max": 1.1}}, "required_measurements": ["level"]}}}})
    result = sim.run_step("A10", project, {"name": "stage"}, options,
                          lambda *a, **k: {"returncode": 0, "stdout": "level = 1.0\n"})
    assert result["status"] == "PASS"


def test_real_shipped_native_measurement_deck_is_parsed_without_changing_it():
    path = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic", "programs", "calibration", "ngspice47_cal_meas_rows.sp")
    original = path.read_bytes()
    assert sim._MEASURE.findall(sim._deck_text(path)) == ["cal_avg", "cal_max", "cal_at"]
    assert sim._ANALYSIS.search(sim._deck_text(path)).group(1).casefold() == "tran"
    assert path.read_bytes() == original


def test_explicit_metric_attribution_keeps_every_native_context(project):
    spec = project / 'phase3/analog/stage/spec.json'
    spec.write_text(json.dumps({'specs': [{'name': 'vout', 'min': 1.1, 'max': 1.3, 'unit': 'V'},
                                         {'name': 'psrr', 'min': 40, 'unit': 'dB'}]}))
    bindings = {'measurements': {
        'vout_low': {'spec_key': 'vout', 'unit': 'V'},
        'vout_nominal': {'spec_key': 'vout', 'unit': 'V'},
        'psrr_1hz': {'unit': 'dB'}}}
    rows = sim.attributed_study_measurements(spec, bindings, {
        'vout_low': 1.05, 'vout_nominal': 1.2, 'psrr_1hz': 60})
    assert [row['label'] for row in rows] == ['vout_low', 'vout_nominal']
    assert [row['violation'] for row in rows] == [True, False]
    coverage = sim._source_measurement_coverage(spec, rows)
    assert coverage['missing'] == ['psrr']


@pytest.mark.parametrize('headroom,vout,point,expected,violations', [
    (0.4, 1.2, 1.6, 'PASS', []),
    (-0.1, 1.2, 1.6, 'NOT_MEASURED', []),
    (0.6, 1.2, 1.6, 'NOT_MEASURED', []),
    (0.4, 1.0, 1.6, 'NOT_MEASURED', ['regulated_vout']),
    (0.4, 1.2, 1.8, 'NOT_MEASURED', []),
])
def test_dropout_upper_bound_needs_same_point_regulation_and_cannot_prove_failure(
        project, headroom, vout, point, expected, violations):
    spec = project / 'phase3/analog/stage/spec.json'
    spec.write_text(json.dumps({'specs': [{'name': 'vout', 'min': 1.1, 'max': 1.3, 'unit': 'V'},
                                         {'name': 'dropout', 'max': 0.5, 'unit': 'V'}]}))
    bindings = {'measurements': {
        'headroom': {'spec_key': 'dropout', 'unit': 'V', 'analysis': 'DC', 'at': 1.6,
            'interpretation': 'upper_bound_when_regulated', 'regulation_measurement': 'regulated_vout'},
        'regulated_vout': {'spec_key': 'vout', 'unit': 'V', 'analysis': 'DC', 'at': point}}}
    rows = sim.attributed_study_measurements(spec, bindings, {'headroom': headroom, 'regulated_vout': vout})
    assert rows[0]['status'] == expected
    assert [row['label'] for row in rows if row['violation']] == violations


@pytest.mark.parametrize('step,metrics,analyses,expected', [
    ('A06', {}, ['.op', '.tran'], 'PASS'),
    ('A06', {}, ['.tran'], 'NOT_MEASURED'),
    ('A07', {}, ['.op', '.tran'], 'NOT_MEASURED'),
    ('A07', {'enob': 14.2}, ['.op', '.tran'], 'PASS'),
    ('A07', {'enob': 14.2}, ['.tran'], 'NOT_MEASURED'),
    ('A07', {'enob': 12.0}, ['.op', '.tran'], 'FAIL')])
def test_incremental_consumer_distinguishes_method_from_measured_enob_and_ignores_old_density_guard(
        project, monkeypatch, step, metrics, analyses, expected):
    import analog_incremental_capture as incremental
    spec = project / 'phase3/analog/stage/spec.json'
    spec.write_text(json.dumps({'specs': [{'name': 'enob', 'min': 14, 'unit': 'bit'}]}))
    entry = {'kind': 'incremental_capture', 'settings': 'settings.json', 'result': 'series/score.json'}
    (project / 'phase3/analog/stage/measurement_studies.json').write_text(json.dumps([entry]))
    calls = []
    def consume(*arguments):
        calls.append(arguments[-1])
        return {'status': 'PASS', 'measurements': metrics, 'definitions': ['enob'],
                'analyses': analyses, 'outputs': [], 'executions': [], 'native_inputs': {}}
    monkeypatch.setattr(incremental, 'consume_study', consume)
    result = sim.run_step(step, project, {'name': 'stage'}, _options(active_blocks=['stage']), _never)
    assert calls == [step]
    assert result['status'] == expected
    assert result['metrics'].get('enob') == metrics.get('enob')
    if not metrics:
        assert result['metrics']['source_measurement_coverage']['missing'] == ['enob']


@pytest.mark.parametrize("transcript,expected", [
    ("MEAS level=1.0\n", "PASS"),
    ("MEAS level=1.5\n", "FAIL"),
    ("Error: &sensed: no such variable\nMEAS level=0\n", "FAIL"),
])
def test_nominal_producer_owns_live_log_and_consumes_native_stream(project, transcript, expected):
    calls = []

    def native(program, argv, **kwargs):
        calls.append((program, argv, kwargs))
        assert program == "@ngspice"
        assert argv[:2] == ["-b", str(project / "phase3/analog/stage/tb_stage.sp")]
        assert "-o" in argv, "normal producer must create the live log required by retention"
        log = Path(argv[argv.index("-o") + 1])
        assert not log.exists(), "native output must not be prefilled"
        assert kwargs["outputs"] == [str(log)]
        log.write_text(transcript)
        return {"returncode": 0, "stdout": "Batch mode\n", "stderr": ""}

    first = sim.run_step("A07", project, {"name": "stage"}, _options(), native)
    second = sim.run_step("A07", project, {"name": "stage"}, _options(), native)
    assert first["status"] == second["status"] == expected
    assert first["metrics"]["level"] == second["metrics"]["level"]
    assert first["executions"][0]["stdout_path"] != second["executions"][0]["stdout_path"]
    assert len(calls) == 2


def test_opt_in_nominal_binary_waveform_preserves_native_measurement(project, monkeypatch):
    if not shutil.which("ngspice"):
        pytest.skip("native ngspice required")
    deck = project / "phase3/analog/stage/tb_stage.sp"
    source = deck.read_text()
    calls = []

    def run(program, argv, *, cwd, outputs):
        assert program == "@ngspice"
        calls.append((Path(argv[1]), outputs))
        proc = subprocess.run(["ngspice", *argv], cwd=cwd, capture_output=True, text=True)
        return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}

    block = {"name": "stage"}
    monkeypatch.delenv("VIBEIC_KEEP_NOMINAL_RAW", raising=False)
    baseline = sim.run_step("A07", project, block, _options(), run)
    monkeypatch.setenv("VIBEIC_KEEP_NOMINAL_RAW", "1")
    retained = sim.run_step("A07", project, block, _options(), run)
    assert baseline["status"] == "PASS", baseline
    assert retained["status"] == "PASS", Path(retained["executions"][0]["stdout_path"]).read_text()
    assert baseline["metrics"] == retained["metrics"]
    assert calls[0][0] == deck
    assert len(calls[0][1]) == 1
    assert calls[1][0] != deck
    assert deck.read_text() == source
    waveform = Path(calls[1][1][1])
    assert waveform.name == "transient.raw"
    assert b"Binary:\n" in waveform.read_bytes()
    assert b"Plotname: Transient Analysis" in waveform.read_bytes()


def test_kept_waveform_closure_covers_nested_include_lib_source_and_sourcepath(tmp_path):
    (tmp_path / "m").mkdir()
    (tmp_path / "m/models.lib").write_text(".lib tt\n.include sub.inc\n.endl\n")
    (tmp_path / "m/sub.inc").write_text("* device\n")
    (tmp_path / "with space").mkdir()
    (tmp_path / "with space/x.lib").write_text("* spaced\n")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib/found_on_sourcepath.inc").write_text("* sourcepath\n")
    (tmp_path / "c.sp").write_text(".subckt c a b\n.ends\n")
    (tmp_path / "ctl.sp").write_text("* control source\n")
    deck = tmp_path / "tb.sp"
    deck.write_text('.include "c.sp"\n.lib m/models.lib tt\n.lib "with space/x.lib" tt\n'
                    '.include found_on_sourcepath.inc\n.control\nsource ctl.sp\ntran 1n 1u\n.endc\n.end\n')
    before = sim._deck_closure(deck, search=[tmp_path / "lib"])
    expected = {deck, tmp_path / "c.sp", tmp_path / "m/models.lib", tmp_path / "m/sub.inc",
                tmp_path / "with space/x.lib", tmp_path / "lib/found_on_sourcepath.inc", tmp_path / "ctl.sp"}
    assert set(before) == {str(path.resolve()) for path in expected}
    assert all(before.values())
    (tmp_path / "lib/found_on_sourcepath.inc").write_text("* sourcepath edited\n")
    assert sim._deck_closure(deck, search=[tmp_path / "lib"]) != before


def test_kept_waveform_identity_covers_simulator_startup_and_osdi(tmp_path, monkeypatch):
    import glitch_deck_cache as cache
    monkeypatch.setattr(cache, "simulator_id", lambda executable=None: '{"version": "ngspice-A"}')
    deck = tmp_path / "tb.sp"
    deck.write_text("v1 a 0 1\n.control\ntran 1n 1u\n.endc\n.end\n")
    init = tmp_path / "init"
    init.mkdir()
    (tmp_path / "models").mkdir()
    (tmp_path / "models/m.osdi").write_bytes(b"osdi-1")
    (init / ".spiceinit").write_text("osdi '$MODEL_ROOT/m.osdi'\n")
    environment = {"SPICE_USERINIT_DIR": str(init), "MODEL_ROOT": str(tmp_path / "models")}
    # (ngspice's own spinit, when ngspice is installed, adds its bundled models too)
    mine = lambda identity: {key: value for key, value in identity["osdi"].items() if key.startswith(str(tmp_path))}
    first = sim._kept_waveform_identity("raw", deck, environment)
    assert mine(first) == {str((tmp_path / "models/m.osdi").resolve()): hashlib.sha256(b"osdi-1").hexdigest()}
    (tmp_path / "models/m.osdi").write_bytes(b"osdi-2")
    assert sim._kept_waveform_identity("raw", deck, environment)["osdi"] != first["osdi"]
    monkeypatch.setattr(cache, "simulator_id", lambda executable=None: '{"version": "ngspice-B"}')
    assert sim._kept_waveform_identity("raw", deck, environment)["simulator"] != first["simulator"]
    (init / ".spiceinit").write_text("if $?osdi_enabled\n osdi '$MODEL_ROOT/missing.osdi'\nend\n")
    absent = mine(sim._kept_waveform_identity("raw", deck, environment))
    assert absent == {str(tmp_path / "models/missing.osdi"): None}
    (tmp_path / "models/missing.osdi").write_bytes(b"appeared")
    assert mine(sim._kept_waveform_identity("raw", deck, environment)) != absent


def _ngspice_run(calls):
    def run(program, argv, *, cwd, outputs):
        assert program == "@ngspice"
        calls.append((Path(argv[1]), outputs))
        proc = subprocess.run(["ngspice", *argv], cwd=cwd, capture_output=True, text=True)
        return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    return run


@pytest.mark.parametrize("damage", [None, "missing", "truncated", "stale_deck", "zero", "included_circuit_edited",
                                    "raw_bytes_changed", "identity_missing", "simulator_changed",
                                    "startup_changed"])
def test_regrade_from_retained_nominal_waveform_runs_no_analysis(project, monkeypatch, tmp_path, damage):
    if not shutil.which("ngspice"):
        pytest.skip("native ngspice required")
    calls, block = [], {"name": "stage"}
    monkeypatch.setenv("VIBEIC_KEEP_NOMINAL_RAW", "1")
    monkeypatch.setenv("VIBEIC_NOMINAL_RAW_DIR", str(tmp_path / "kept"))
    original = sim.run_step("A07", project, block, _options(), _ngspice_run(calls))
    assert original["status"] == "PASS", original
    rawfile = Path(calls[0][1][1])
    assert rawfile.parent == tmp_path / "kept" and rawfile.is_file()
    original_log = Path(original["executions"][0]["stdout_path"]).with_name("measures.json").read_bytes()
    if damage == "missing":
        rawfile.unlink()
    elif damage == "truncated":
        rawfile.write_bytes(rawfile.read_bytes()[:-8])
    elif damage == "stale_deck":
        deck = project / "phase3/analog/stage/tb_stage.sp"
        deck.write_text(deck.read_text().replace("from=100n", "from=200n"))
    elif damage == "included_circuit_edited":
        circuit = project / "phase3/analog/stage/stage.sp"
        circuit.write_text(circuit.read_text().replace("r1 in out 1k", "r1 in out 2k"))
    elif damage == "raw_bytes_changed":
        data = bytearray(rawfile.read_bytes())
        data[-1] ^= 0x01
        rawfile.write_bytes(bytes(data))
    elif damage == "identity_missing":
        Path(str(rawfile) + ".identity.json").unlink()
    elif damage == "simulator_changed":
        import glitch_deck_cache as cache
        real = cache.simulator_id()
        monkeypatch.setattr(cache, "simulator_id",
                            lambda executable=None: json.dumps({**json.loads(real), "version": "other ngspice"}))
    elif damage == "startup_changed":
        (project / "phase3/analog/stage/.spiceinit").write_text("* startup edited after the waveform was kept\n")
    elif damage == "zero":
        data = rawfile.read_bytes()
        head, _, _ = data.partition(b"Binary:\n")
        rawfile.write_bytes(re.sub(rb"No\. Points:\s*\d+", b"No. Points: 0", head) + b"Binary:\n")
    monkeypatch.delenv("VIBEIC_KEEP_NOMINAL_RAW")
    monkeypatch.setenv("VIBEIC_REGRADE_NOMINAL_RAW", str(rawfile))
    regraded = sim.run_step("A07", project, block, _options(), _ngspice_run(calls))
    if damage:
        assert regraded["status"] == "NOT_MEASURED", regraded
        assert not regraded["detail"].startswith("re-graded")
        # bytes and presence are refused before ngspice; deck, simulator and
        # startup after the load-only run, whose result is then discarded
        assert len(calls) == (2 if damage in ("included_circuit_edited", "simulator_changed",
                                              "startup_changed") else 1)
        return
    assert regraded["status"] == "PASS", regraded
    assert regraded["detail"].startswith("re-graded from kept waveform, no simulation (" + str(rawfile.resolve()))
    assert regraded["native_inputs"]["kept_waveform"]["path"] == str(rawfile.resolve())
    assert regraded["metrics"]["regraded_from"]["sha256"] == regraded["native_inputs"]["kept_waveform"]["sha256"]
    assert "regraded_from" not in original["metrics"] and not original["detail"].startswith("re-graded")
    deck = calls[1][0].read_text()
    assert "run " not in deck and "\ntran " not in deck and "load $vibeic_nominal_raw" in deck
    assert {k: v for k, v in regraded["metrics"].items() if k != "regraded_from"} == original["metrics"]
    assert Path(regraded["executions"][0]["stdout_path"]).with_name("measures.json").read_bytes() == original_log


def test_real_ngspice_measurement_json_preserves_analysis_and_original_limit(project):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice required')
    bdir = project / 'phase3/analog/stage'
    (bdir / 'spec.json').write_text(json.dumps({'specs': [
        {'name': 'vout', 'min': 0.9, 'max': 1.1, 'unit': 'V',
         'measurement': {'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}},
        {'name': 'settling', 'min': 0.9, 'max': 1.1, 'unit': 'V',
         'measurement': {'analysis': 'TRAN', 'expression': 'v(out)', 'unit': 'V',
                         'statistic': 'AVG', 'from_s': 0, 'to_s': 1e-6}}]}))
    (bdir / 'tb_stage.sp').write_text(
        '.include "stage.sp"\nxdut in out stage\nv1 in 0 1\nrload out 0 1e9\n'
        '.control\nop\nlet voltage=v(out)\necho "MEAS vout=" $&voltage\n'
        'tran 1n 1u\nmeas tran settling avg v(out) from=0 to=1u\n.endc\n.end\n')
    def run(program, argv, **kwargs):
        assert program == '@ngspice'
        result = subprocess.run(['ngspice', *argv], cwd=kwargs['cwd'], capture_output=True, text=True)
        return {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
    result = sim.run_step('A07', project, {'name': 'stage'}, _options(), run)
    assert result['status'] == 'PASS', result
    rows = {row['name']: row for row in result['metrics']['attributed_measurements']}
    assert rows['vout']['analysis'] == 'OP'
    assert rows['settling']['analysis'] == 'TRAN'
    assert rows['settling']['value'] == pytest.approx(1, abs=1e-4)


def test_canonical_wrong_signal_cannot_claim_source_measurement(project):
    options = _canonical_context_case(project)
    deck = project / 'phase3/analog/stage/tb_stage.sp'
    deck.write_text(deck.read_text().replace('let current=-i(v1)', 'let current=v(out)'))
    result = sim.run_step('A07', project, {'name': 'stage'}, options,
        _native_context_output('MEAS iq=3e-5\nsettling = 0.2\n', [
            {'name': 'settling', 'analysis': 'tran', 'type': 'avg', 'pass': True, 'value': 0.2}]))
    assert result['status'] == 'NOT_MEASURED', result
    assert 'iq' in result['metrics']['source_measurement_coverage']['missing']


def test_topology_unit_cannot_be_borrowed_for_a_different_signal(project):
    options = _canonical_context_case(project)
    bdir = project / 'phase3/analog/stage'
    source = json.loads((bdir / 'spec.json').read_text())
    source['specs'][1].pop('measurement')
    (bdir / 'spec.json').write_text(json.dumps(source))
    (bdir / 'topology.json').write_text(json.dumps({'testbench': {'measurements': {
        'iq': {'analysis': 'OP', 'expression': '-i(v1)', 'unit': 'A'}}}}))
    deck = bdir / 'tb_stage.sp'
    deck.write_text(deck.read_text().replace('let current=-i(v1)', 'let current=v(out)'))
    result = sim.run_step('A07', project, {'name': 'stage'}, options,
        _native_context_output('MEAS iq=3e-5\nsettling = 0.2\n', [
            {'name': 'settling', 'analysis': 'tran', 'type': 'avg', 'pass': True, 'value': 0.2}]))
    assert result['status'] == 'NOT_MEASURED', result
    assert 'iq' in result['metrics']['source_measurement_coverage']['missing']


@pytest.mark.parametrize('reverse', [False, True])
def test_source_aliases_with_conflicting_methods_stay_unmeasured(project, reverse):
    spec = project / 'phase3/analog/stage/spec.json'
    rows = [
        {'name': 'Vout', 'min': 1.1, 'max': 1.3, 'unit': 'V', 'measurement':
            {'analysis': 'OP', 'expression': 'v(out)', 'unit': 'V'}},
        {'name': 'output voltage', 'min': 1.1, 'max': 1.3, 'unit': 'V', 'measurement':
            {'analysis': 'OP', 'expression': 'v(other)', 'unit': 'V'}},
    ]
    spec.write_text(json.dumps({'specs': rows[::-1] if reverse else rows}))
    required, _ = sim._measurement_requirements(spec)
    assert required['vout']['analysis'] is None


def test_analysis_method_matching_is_case_insensitive():
    assert sim._method_matches({'analysis': 'op'}, {'analysis': 'OP', 'native': True})


def test_conditional_duplicate_measurement_does_not_claim_wrong_window(project):
    if not shutil.which('ngspice'):
        pytest.skip('native ngspice required')
    bdir = project / 'phase3/analog/stage'
    (bdir / 'spec.json').write_text(json.dumps({'specs': [
        {'name': 'vout', 'min': 0.9, 'max': 1.1, 'unit': 'V',
         'measurement': {'analysis': 'TRAN', 'expression': 'v(out)', 'unit': 'V',
                         'statistic': 'AVG', 'from_s': 0, 'to_s': 1e-6}}]}))
    (bdir / 'tb_stage.sp').write_text(
        'conditional duplicate\n.include "stage.sp"\nxdut in out stage\n'
        'v1 in 0 PWL(0 2 1u 2 1.001u 1 2u 1)\nrload out 0 1e9\n'
        '.control\nop\ntran 1n 2u\nif 0\nmeas tran vout avg v(out) from=0 to=1u\n'
        'end\nmeas tran vout avg v(out) from=1.001u to=2u\n.endc\n.end\n')
    log = bdir / 'duplicate.log'
    report = bdir / 'duplicate.json'
    native = subprocess.run(['ngspice', '-b', str(bdir / 'tb_stage.sp'), '-o', str(log),
                             '--json-measure=' + str(report)], cwd=bdir, capture_output=True, text=True)
    assert native.returncode == 0, native.stderr
    transcript = log.read_text()
    assert '1.00100e-06' in transcript and '2.00000e-06' in transcript, transcript
    observations = json.loads(report.read_text())
    assert len(observations) == 1 and observations[0]['value'] == pytest.approx(1, abs=1e-4)
    def run(program, argv, **kwargs):
        result = subprocess.run(['ngspice', *argv], cwd=kwargs['cwd'], capture_output=True, text=True)
        return {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
    result = sim.run_step('A07', project, {'name': 'stage'}, _options(), run)
    assert result['status'] == 'NOT_MEASURED', result
    assert 'vout' not in result['metrics'] or result['metrics']['vout'] is None, result


@pytest.mark.parametrize('native_state,expected', [('PASS','PASS'), ('FAIL','FAIL')])
def test_a09_manifest_population_is_not_overruled_by_default_100(project,native_state,expected):
    options = _incremental_statistics_manifest(project)
    del options['config']['blocks']['stage']['statistics']['n']
    calls = []
    def run(program, argv, **kwargs):
        calls.append(program)
        assert program == 'analog_incremental_statistics.py'
        Path(kwargs['outputs'][0]).write_text(json.dumps({'status':native_state,'metrics':{
            'stage':'PRE','requested_samples':2,'samples_executed':2,
            'native_activation_proven':True,'gaps':[],
            'spec_yield':{key:{'runs_scored':2,'yield_pct':100} for key in ('enob','vref')}}}))
        return {'returncode':0}
    result=sim.run_step('A09',project,{'name':'stage'},options,run)
    assert calls == ['analog_incremental_statistics.py']
    assert result['status'] == expected
    assert result['metrics']['requested_samples'] == 2
    assert result['metrics']['mc_runs'] == 2


@pytest.mark.parametrize('samples',[None,True,'2',1,0])
def test_a09_omitted_count_still_requires_valid_original_population(project,samples):
    options=_incremental_statistics_manifest(project)
    stats=options['config']['blocks']['stage']['statistics']
    del stats['n']
    path=Path(stats['manifest']['path'])
    body=json.loads(path.read_text());body['requested_samples']=samples
    path.write_text(json.dumps(body))
    result=sim.run_step('A09',project,{'name':'stage'},options,_never)
    assert result['status']=='NOT_MEASURED'


@pytest.mark.parametrize("op_status,published", [("NOT_MEASURED", None), ("PASS", 0)])
def test_reused_a05_op_bench_needs_its_own_calibration_before_the_count_is_published(
        project, monkeypatch, op_status, published):
    """rev-row9 B1: the reused A05 operating point is graded in A06, so the block's
    known_stimulus_calibration is published only when that bench is calibrated too."""
    options, _ = _completed_a05(project)
    entry = _retained_native_study(project)
    options["config"] = {"blocks": {"stage": {"measurement_studies": [entry]}}}
    benches = []

    def calibrate(project_, name, step, netlist, template, bindings_path, options_, run, *, destination=None, **_):
        benches.append("op" if destination is not None else "study")
        status = op_status if destination is not None else "PASS"
        return ({"status": status, "detail": "test", "report": str(project / "calibration.json"),
                 **({"value": 0} if status == "PASS" else {})}, {"returncode": 0})
    monkeypatch.setattr(sim, "_calibrate_bench", calibrate)
    result = sim.run_step("A06", project, {"name": "stage"}, options, _never)
    assert sorted(benches) == ["op", "study"]
    assert result["metrics"].get("known_stimulus_calibration") == published
    rows = result["metrics"]["known_stimulus_calibration_studies"]
    assert any(row.get("bench") == "reused A05 operating point" and row["status"] == op_status for row in rows)


@pytest.mark.parametrize("unit,status,definitions,analyses,expected", [
    ("bit", "PASS", ["enob"], [".tran"], 0),
    ("bits", "PASS", ["enob"], [".tran"], 0),
    ("ratio", "PASS", ["enob"], [".tran"], 1),
    ("count", "PASS", ["enob"], [".tran"], 1),
    ("1", "PASS", ["enob"], [".tran"], 1),
    ("V", "PASS", ["enob"], [".tran"], 1),
    (None, "PASS", ["enob"], [".tran"], None),
    (" ", "PASS", ["enob"], [".tran"], None),
    ("bit", "NOT_MEASURED", ["enob"], [".tran"], None),
    ("bit", "PASS", [], [".tran"], None),
    ("bit", "PASS", ["enob"], [], None),
])
def test_a06_incremental_method_units_without_nominal_value(
        project, monkeypatch, unit, status, definitions, analyses, expected):
    import analog_incremental_capture as incremental

    source = {"name": "enob", "target": 12}
    if unit is not None:
        source["unit"] = unit
    (project / "phase3/analog/stage/spec.json").write_text(json.dumps({"specs": [source]}))
    monkeypatch.setattr(incremental, "consume_study", lambda *args: {
        "native_inputs": {"spec": {"path": str(project / "phase3/analog/stage/spec.json"),
                                   "sha256": sim._sha256_file(project / "phase3/analog/stage/spec.json")}},
        "status": status, "definitions": definitions, "analyses": analyses, "measurements": {},
        "calibration": {"status": "PASS", "value": 0}})
    config = {"blocks": {"stage": {"measurement_studies": [{"kind": "incremental_capture"}]}}}
    metrics = sim.run_step("A06", project, {"name": "stage"}, _options(config=config), _never)["metrics"]
    assert metrics["source_measurement_coverage"]["measured"] == []
    assert "enob" not in metrics
    if expected is None:
        assert "unit_mismatches" not in metrics
    else:
        assert metrics["unit_mismatches"] == expected


@pytest.mark.parametrize("source,roles,expected", [
    (None, ["measurement"], None),
    ("other.json", ["measurement"], None),
    ("spec.json", ["applied_condition"], None),
    ("spec.json", ["measurement", "applied_condition"], False),
    ("spec.json", ["measurement", "measurement"], None),
])
def test_incremental_method_binds_native_source_and_role(tmp_path, source, roles, expected):
    spec = tmp_path / "spec.json"
    rows = [{"name": "enob", "unit": "bit", "role": role} for role in roles]
    spec.write_text(json.dumps({"specs": rows}))
    study = {"status": "PASS", "definitions": ["enob"], "analyses": [".tran"]}
    if source:
        study["native_inputs"] = {"spec": {"path": str(tmp_path / source), "sha256": sim._sha256_file(spec)}}
    assert sim._incremental_method_mismatch(spec, study) is expected


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("unit,expected", [("ratio", 1), ("bit", None)])
def test_a06_proved_unit_mismatch_survives_an_unresolved_increment(project, monkeypatch, reverse, unit, expected):
    import analog_incremental_capture as incremental
    spec = project / "phase3/analog/stage/spec.json"
    spec.write_text(json.dumps({"specs": [{"name": "enob", "min": 12, "unit": unit}]}))
    known = {"status": "PASS", "definitions": ["enob"], "analyses": [".tran"],
             "native_inputs": {"spec": {"path": str(spec.resolve()), "sha256": sim._sha256_file(spec)}},
             "measurements": {}}
    unknown = {"status": "NOT_MEASURED", "definitions": ["enob"], "analyses": [".tran"], "measurements": {}}
    rows = iter([unknown, known] if reverse else [known, unknown])
    monkeypatch.setattr(incremental, "consume_study", lambda *args: next(rows))
    config = {"blocks": {"stage": {"measurement_studies": [{"kind": "incremental_capture"}] * 2}}}
    result = sim.run_step("A06", project, {"name": "stage"}, _options(config=config), _never)
    assert result["status"] == "NOT_MEASURED"
    metrics = result["metrics"]
    assert metrics.get("unit_mismatches") == expected
    assert "enob" not in metrics and metrics["source_measurement_coverage"]["measured"] == []


def test_incremental_method_refuses_path_only_or_changed_spec_bytes(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"specs": [{"name": "enob", "unit": "bit"}]}))
    study = {"status": "PASS", "definitions": ["enob"], "analyses": [".tran"],
             "native_inputs": {"spec": {"path": str(spec.resolve())}}}
    assert sim._incremental_method_mismatch(spec, study) is None
    study["native_inputs"]["spec"]["sha256"] = sim._sha256_file(spec)
    assert sim._incremental_method_mismatch(spec, study) is False
    spec.write_text(json.dumps({"specs": [{"name": "enob", "unit": "ratio"}]}))
    assert sim._incremental_method_mismatch(spec, study) is None
