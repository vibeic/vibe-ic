"""Known-stimulus calibration of the analog measurement bench (row 9).

Positive cases and the negative controls that must not pass: a dropped or
shifted bit, a reference built from the wrong loop, a missing reference
module, an LDO-style measurement off by more than the solver tolerance and a
run that reports no tolerance.
"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_bound_measurements as calibration
import analog_incremental_capture as capture
import analog_incremental_decimator as decimator

HIGH, LOW = 1.1, 0.1
HELD = 0.7  # u = (0.7 - 0.6) / 0.5 = 0.2
WINDOW = 12  # reset period in clocks; 11 active updates per conversion


def _model(c1=0.5, delay=1):
    return {"transition": [[1.0, 0.0], [c1, 1.0]], "input_vector": [0.15, 0.0],
            "feedback_vector": [-0.21, -0.21], "feedback_delay_clocks": delay,
            "feedforward_weights": [0.0, 1.0], "input_feedforward": 0.0,
            "feedback_compensation": 0.0, "quantizer_levels": [-1.0, 1.0],
            "normalization": {"full_scale_over_reference": 1.0}}


def _native_capture(path):
    """Clock period 1, samples at +0.9; reset low one slot per 12; transfer
    pulse in the last 0.4 of every slot. The circuit's output is held low."""
    rows = []
    for tick in range(0, 271):
        t = tick / 10
        reset = 0 if any(r <= t < r + 1 for r in (1.5, 13.5, 25.5)) else 1.2
        transfer = (tick % 10) >= 6
        rows.append(f"{t:.17g} 0 {reset} {HELD} {1.2 if transfer else 0} {0 if transfer else 1.2}")
    path.write_text("time output reset input v(xdut.transfer_n) v(xdut.transfer_p)\n" + "\n".join(rows) + "\n")
    return path


def _record(tmp_path, model=None):
    declaration = {"window_clocks": WINDOW, "order": 2, "coeff": 1.0, "feedback_delay_clocks": 1,
                   "active_transfers": WINDOW - 1, "loop_model": model or _model(),
                   "native_timing": {"kind": "source_derived_sc_transfer_gates_v1",
                                     "columns": ["v(xdut.transfer_n)", "v(xdut.transfer_p)"],
                                     "groups": [{"capacitor": "cs1", "n_gate": "v(xdut.transfer_n)",
                                                 "p_gate": "v(xdut.transfer_p)"}]}}
    settings = {"held_input_v": HELD,
                "nominal_condition": {"voltages": {"reference_high_v": {"value": HIGH},
                                                   "reference_low_v": {"value": LOW}}}}
    point = tmp_path / "point-000"
    point.mkdir()
    record = {"capture": {"path": str(_native_capture(point / "conversion.dat"))}, "clock": [1.0, 1.0, 1.2],
              "incremental_decode": declaration, "settings": settings}
    return record, point / "result.json"


@pytest.fixture
def deltasigma_module():
    return pytest.importorskip("deltasigma")


def _calibrate(tmp_path, **kwargs):
    record, point = _record(tmp_path, **kwargs)
    return capture.decoder_injection_check(record, point)


def test_unchanged_bench_recovers_the_injected_reference(deltasigma_module, tmp_path):
    result = _calibrate(tmp_path)
    assert result["status"] == "PASS" and result["value"] == 0, result
    assert result["expected_conversions"] == 2 and len(result["conversions"]) == 2
    assert all(row["bit_mismatches"] == 0 and row["code_agrees"] for row in result["conversions"])
    # The circuit-vs-ideal count is an observation, never the value.
    assert result["circuit_vs_ideal_loop"]["differing_decisions"] > 0
    assert "not graded" in result["circuit_vs_ideal_loop"]["meaning"]


def test_reference_code_is_the_decoder_identity(deltasigma_module):
    """Decoding the reference bits with the declared weights gives u - x[N]/W."""
    model = _model()
    bits, last, weight, *_ = capture._reference_loop(model, 0.2, 11)
    decoded, _ = decimator.decimate(bits, 11, loop_model=model)
    assert decoded[0] == pytest.approx(0.2 - last / weight, abs=1e-12)


def _shift_samples(monkeypatch, step):
    original = capture.sampled_capture

    def shifted(*args, **kwargs):
        result = original(*args, **kwargs)
        samples = result["samples"]
        moved = samples[step:] + samples[:step] if step > 0 else samples[step:] + samples[:step]
        result["samples"] = [dict(a, decision=b["decision"], output_v=b["output_v"]) for a, b in zip(samples, moved)]
        return result
    monkeypatch.setattr(capture, "sampled_capture", shifted)


@pytest.mark.parametrize("step", [1, -1])
def test_bench_sampling_one_clock_late_or_early_fails(deltasigma_module, tmp_path, monkeypatch, step):
    _shift_samples(monkeypatch, step)
    result = _calibrate(tmp_path)
    assert result["status"] == "FAIL" and result["value"] > 0, result


def test_inverted_decision_polarity_fails(deltasigma_module, tmp_path, monkeypatch):
    original = capture.sampled_capture

    def inverted(*args, **kwargs):
        result = original(*args, **kwargs)
        result["samples"] = [dict(s, decision=-s["decision"]) for s in result["samples"]]
        return result
    monkeypatch.setattr(capture, "sampled_capture", inverted)
    result = _calibrate(tmp_path)
    assert result["status"] == "FAIL" and result["value"] > 0


def test_wrong_conversion_length_in_decimation_fails(deltasigma_module, tmp_path, monkeypatch):
    original = decimator.decimate

    def short(bits, window, *args, **kwargs):
        return original(list(bits)[:-1], window - 1, *args, **kwargs)
    monkeypatch.setattr(capture.decimator, "decimate", short)
    result = _calibrate(tmp_path)
    assert result["status"] == "FAIL" and result["value"] > 0
    assert all(not row["code_agrees"] for row in result["conversions"])


def test_wrong_reset_alignment_fails(deltasigma_module, tmp_path, monkeypatch):
    original = capture.sampled_capture

    def late_release(*args, **kwargs):
        result = original(*args, **kwargs)
        result["reset_releases_s"] = [t + 1.0 for t in result["reset_releases_s"]]
        return result
    monkeypatch.setattr(capture, "sampled_capture", late_release)
    result = _calibrate(tmp_path)
    assert result["status"] == "FAIL" and result["value"] > 0


def test_reference_from_a_different_loop_than_the_decoder_is_told_fails(deltasigma_module, tmp_path, monkeypatch):
    original = capture._reference_loop
    monkeypatch.setattr(capture, "_reference_loop", lambda model, u, count: original(_model(c1=0.3), u, count))
    result = _calibrate(tmp_path)
    assert result["status"] == "FAIL" and result["value"] > 0
    assert all(row["bit_mismatches"] == 0 and not row["code_agrees"] for row in result["conversions"])


def test_bench_that_recovers_no_conversion_from_the_reference_fails(deltasigma_module, tmp_path, monkeypatch):
    original = capture.decode_capture

    def blind(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if "calibration-reference" in str(path):
            result["conversions"] = []
        return result
    monkeypatch.setattr(capture, "decode_capture", blind)
    result = _calibrate(tmp_path)
    assert result["status"] == "FAIL" and result["value"] == 2


def test_missing_reference_module_is_not_measured(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "deltasigma", None)
    result = _calibrate(tmp_path)
    assert result["status"] == "NOT_MEASURED" and "value" not in result
    assert "deltasigma" in result["detail"]


def test_undeclared_update_count_uses_the_circuit_transfer_pulses(deltasigma_module, tmp_path):
    record, point = _record(tmp_path)
    del record["incremental_decode"]["active_transfers"]
    result = capture.decoder_injection_check(record, point)
    assert result["status"] == "PASS" and len(result["expected"]) == WINDOW - 1


def test_undefined_decision_reading_is_not_measured(deltasigma_module, tmp_path):
    model = _model()
    model["feedback_compensation"] = 0.1
    result = _calibrate(tmp_path, model=model)
    assert result["status"] == "NOT_MEASURED"


# ---------------------------------------------------------------- continuous .meas bench
BENCH = """* two-port bench
.include "{netlist}"
v1 in 0 dc 1.0 ac 1
xdut in out two
.end
"""
# The real ngspice 0.5.7 `option` listing shape (abridged); its "Truncation
# error correction" heading must not read as a failed analysis.
OPTION = """******************************
* Current simulation options *
******************************

Tolerances (absolute):
abstol      (current) = 1e-12
vntol       (voltage) = 1e-06

Tolerances (relative):
reltol      (current) = 0.001

Truncation error correction, charge based, is selected:
trtol = 7.000000

Default AS: 0.000000
"""


def _bench(tmp_path):
    netlist = tmp_path / "two.sp"
    netlist.write_text(".subckt two a b\nr1 a b 1k\n.ends\n")
    template = tmp_path / "tb.sp"
    template.write_text(BENCH.format(netlist=netlist))
    return netlist, template


def _runner(tmp_path, values, *, option=OPTION):
    def run(program, argv, *, cwd=None, outputs=None, input_text=None):
        log = tmp_path / "ngspice.log"
        lines = [f"MEAS {name}= {value}" if name.startswith("op_") else f"{name} = {value}"
                 for name, value in values.items()]
        log.write_text("\n".join(lines) + "\n" + option)
        return {"returncode": 0, "stdout": "", "stderr": "", "log": str(log)}
    return run


def test_reference_answer_is_the_hand_nodal_solution(tmp_path):
    netlist, template = _bench(tmp_path)
    elements = calibration.bench_elements(template.read_text(), "two", ["a", "b"])
    op = calibration.solve(elements, mode="OP")
    # Stand-in: in-out 1 mS, in-0 2 mS, out-0 3 mS, REFERENCE_C on each port; v1 fixes in = 1 V.
    assert calibration.known_value("v(out)", op)["known"] == pytest.approx(0.25)
    assert calibration.known_value("i(v1)", op)["known"] == pytest.approx(-2.75e-3)
    import cmath, math
    for frequency in (1e3, 1e4):
        ac = calibration.solve(elements, mode="AC", frequency=frequency)
        y = 4e-3 + 2j * math.pi * frequency * calibration.REFERENCE_C
        assert calibration.known_value("-vdb(out)", ac)["known"] == pytest.approx(-20 * math.log10(abs(1e-3 / y)))


def _bindings(tmp_path):
    bindings = {"analysis": {"kind": "OP"},
                "measurements": {"op_out": {"analysis": "OP", "expression": "v(out)"},
                                 "op_drop": {"analysis": "OP", "expression": "v(in)-v(out)"}}}
    return bindings


def test_bench_within_solver_tolerance_passes(tmp_path, monkeypatch):
    monkeypatch.setattr("analog_bound_measurements.consumed_input_views", lambda project, deck: {})
    netlist, template = _bench(tmp_path)
    result = calibration.calibrate_bound_study(tmp_path, netlist, template, _bindings(tmp_path), tmp_path / "out",
                                               _runner(tmp_path, {"op_out": 0.2502, "op_drop": 0.7498}))
    assert result["status"] == "PASS" and result["value"] == 0, result
    assert result["solver_tolerances"] == {"reltol": 1e-3, "vntol": 1e-6, "abstol": 1e-12}
    assert "reltol=0.001" in result["detail"] and "Kundert" in result["detail"]
    deck = Path(result["native"]["deck"]["path"]).read_text()
    assert "\noption\n" in deck and "gref" not in template.read_text()
    stand_in = (tmp_path / "out/reference_dut.sp").read_text()
    assert "gref1 p1 p2 p1 p2 0.001" in stand_in and "gref2 p1 0 p1 0 0.002" in stand_in
    assert f"cref1 p1 0 {calibration.REFERENCE_C:.17g}" in stand_in


def test_measurement_off_by_more_than_solver_tolerance_fails(tmp_path, monkeypatch):
    monkeypatch.setattr("analog_bound_measurements.consumed_input_views", lambda project, deck: {})
    netlist, template = _bench(tmp_path)
    # Per node bound at 0.25 V: 1e-3 * 0.2506 + 1e-6 = 2.516e-4 < 6e-4.
    result = calibration.calibrate_bound_study(tmp_path, netlist, template, _bindings(tmp_path), tmp_path / "out",
                                               _runner(tmp_path, {"op_out": 0.2506, "op_drop": 0.75}))
    assert result["status"] == "FAIL" and result["value"] == 1, result
    assert [row["agrees"] for row in result["rows"]] == [False, True]


def test_run_without_readable_tolerance_is_not_measured(tmp_path, monkeypatch):
    monkeypatch.setattr("analog_bound_measurements.consumed_input_views", lambda project, deck: {})
    netlist, template = _bench(tmp_path)
    result = calibration.calibrate_bound_study(tmp_path, netlist, template, _bindings(tmp_path), tmp_path / "out",
                                               _runner(tmp_path, {"op_out": 0.5, "op_drop": 0.5}, option=""))
    assert result["status"] == "NOT_MEASURED" and "value" not in result
    assert "tolerance" in result["detail"]


def test_bench_element_without_analytic_reference_is_not_measured(tmp_path, monkeypatch):
    monkeypatch.setattr("analog_bound_measurements.consumed_input_views", lambda project, deck: {})
    netlist, template = _bench(tmp_path)
    template.write_text(template.read_text().replace("v1 in 0 dc 1.0 ac 1", "v1 in 0 pulse 0 1 0 1n 1n 1u 2u"))
    result = calibration.calibrate_bound_study(tmp_path, netlist, template, _bindings(tmp_path), tmp_path / "out",
                                               _runner(tmp_path, {"op_out": 0.5, "op_drop": 0.5}))
    assert result["status"] == "NOT_MEASURED"


def test_propagated_bound_of_a_db_ratio():
    solution = {("v", "out"): 0.5 + 0j}
    tolerances = {"reltol": 1e-3, "vntol": 1e-6, "abstol": 1e-12}
    row = calibration.known_value("-vdb(out)", solution, tolerances)
    # d(20 log10|v|)/d|v| * (reltol |v| + vntol)
    expected = 20 / (0.5 * 2.302585093) * (1e-3 * 0.5 + 1e-6)
    assert row["bound_kind"] == "first_order_propagation"
    assert row["propagated_bound"] == pytest.approx(expected, rel=1e-6)


def test_document_declared_calibration_bound_reaches_l5(tmp_path):
    """The L5 emitter projects an explicit JSON declaration of the bound."""
    from phase1_declared_connectivity import apply_declared_fields
    import phase1_doc_one_shot_runner as phase1
    doc = ("# L5\n\n## Measurement-bench calibration\n\n```json\n"
           '{"known_stimulus_calibration": {"min": 0, "max": 0, "unit": "count"}}\n```\n')
    content, evidence = {}, {}
    apply_declared_fields(content, {"L5.md": doc}, phase1._issue3234_position_is_current,
                          {"known_stimulus_calibration": dict}, evidence)
    assert content["known_stimulus_calibration"] == {"min": 0, "max": 0, "unit": "count"}
    source = Path(phase1.__file__).read_text()
    assert '{"known_stimulus_calibration": dict}' in source


def test_ac_measurement_read_at_the_wrong_frequency_fails(tmp_path, monkeypatch):
    """The stand-in has a known frequency response: the PSRR-style bench read at
    another frequency than its binding disagrees beyond the solver tolerance."""
    monkeypatch.setattr("analog_bound_measurements.consumed_input_views", lambda project, deck: {})
    netlist, template = _bench(tmp_path)
    elements = calibration.bench_elements(template.read_text(), "two", ["a", "b"])
    right = calibration.known_value("-vdb(out)", calibration.solve(elements, mode="AC", frequency=1953.125))["known"]
    wrong = calibration.known_value("-vdb(out)", calibration.solve(elements, mode="AC", frequency=2000.0))["known"]
    bindings = {"analysis": {"kind": "AC", "points": 20, "start_hz": 1, "stop_hz": 1e7},
                "measurements": {"psrr": {"analysis": "AC", "expression": "-vdb(out)", "frequency_hz": 1953.125}}}
    for measured, status in ((right, "PASS"), (wrong, "FAIL")):
        result = calibration.calibrate_bound_study(tmp_path, netlist, template, bindings, tmp_path / status,
                                                   _runner(tmp_path, {"psrr": measured}))
        assert result["status"] == status, result


@pytest.mark.parametrize("u", [0.2, 0.1234, -0.3, 0.0])
def test_plugin_ideal_loop_and_simulatedsm_are_bit_identical(deltasigma_module, u):
    """Leader ruling 2026-11-23: Q(0) = +1 in the plugin's ideal-reference loop
    (held_input_decodes' run_loop), so it equals simulateDSM for the same loop."""
    import analog_incremental_resolution as resolution
    model = {"transition": [[1.0, 0.0], [0.4970560594475774, 1.0]], "input_vector": [0.15226759073933827, 0.0],
             "feedback_vector": [-0.2144613954075187, -0.2132839858041017], "feedback_delay_clocks": 1,
             "feedforward_weights": [0.0, 1.0], "input_feedforward": 0.0, "feedback_compensation": 0.0,
             "quantizer_levels": [-1.0, 1.0], "normalization": {"full_scale_over_reference": 1.0}}
    bits = capture._reference_loop(model, u, 511)[0]
    run = resolution.run_loop(511, model["input_vector"][0], [-x for x in model["feedback_vector"]],
                              [0.0, model["transition"][1][0]], 1, lambda n: u, zero_decides_positive=True)
    assert [1.0 if b else -1.0 for b in run["bits"]] == bits


# ---------------------------------------------------------------- row value: in-deck behavioural reference
TOL = {"reltol": 1e-3, "vntol": 1e-6, "abstol": 1e-12}


def _decoded(bits, code, first=1.9, step=1.0):
    return {"conversions": [{"decisions": list(bits), "decoded": code, "first_sample_s": first,
                             "last_sample_s": first + step * (len(bits) - 1)}]}


def test_grade_matching_reference_passes(deltasigma_module):
    model, u = _model(), 0.2
    bits, last, weight, *_ = capture._reference_loop(model, u, 11)
    row = capture.grade_reference(_decoded(bits, u - last / weight), None, model, u, 11, TOL)
    assert row["status"] == "PASS" and row["value"] == 0
    assert row["structural_zero_decisions"] == [0]  # c.x(1) = c.b u = 0 for a CIFB loop


def test_grade_first_mismatch_at_resolvable_decision_fails(deltasigma_module):
    model, u = _model(), 0.2
    bits, last, weight, *_ = capture._reference_loop(model, u, 11)
    y = capture._reference_y(model, u, 11)
    n = next(i for i, v in enumerate(y) if abs(v) > TOL["reltol"] * abs(v) + TOL["vntol"])
    wrong = list(bits)
    wrong[n] = -wrong[n]
    row = capture.grade_reference(_decoded(wrong, 0.0), None, model, u, 11, TOL)
    assert row["status"] == "FAIL" and row["first_mismatch"] == n


def test_grade_mismatch_at_structural_zero_is_not_measured_never_pass(deltasigma_module):
    model, u = _model(), 0.2
    bits, *_ = capture._reference_loop(model, u, 11)
    wrong = [-bits[0]] + list(bits[1:])
    row = capture.grade_reference(_decoded(wrong, 0.0), None, model, u, 11, TOL)
    assert row["status"] == "NOT_MEASURED" and row["first_mismatch"] == 0 and row["y_at_first_mismatch"] == 0.0


def test_grade_code_mismatch_fails_and_no_conversion_fails(deltasigma_module):
    model, u = _model(), 0.2
    bits, last, weight, *_ = capture._reference_loop(model, u, 11)
    assert capture.grade_reference(_decoded(bits, u - last / weight + 1e-6), None, model, u, 11, TOL)["status"] == "FAIL"
    assert capture.grade_reference({"conversions": []}, None, model, u, 11, TOL)["status"] == "FAIL"


def test_behavioural_model_uses_the_bench_node_names_and_the_ruled_comparator(tmp_path):
    record, _ = _record(tmp_path)
    declaration = record["incremental_decode"]
    declaration["native_timing"]["groups"].append({"capacitor": "cf1", "branch": "dac", "n_gate": "v(xdut.fb_n)",
                                                   "p_gate": "v(xdut.fb_p)"})
    settings = {**record["settings"], "reset_node": "xdut.nrstb"}
    roles = {"supply": "vdd", "input": "vin", "reference_high": "vrefp", "reference_low": "vrefn",
             "clock": "clk", "output": "bit_out"}
    text = capture.behavioural_model("dsm", ["vdd", "vss", "vin", "vrefp", "vrefn", "clk", "bit_out"], roles,
                                     declaration, settings, (1.0, 1.0, 1.2), 3, "nqz")
    assert text.startswith("* ideal behavioural reference") and ".subckt dsm vdd vss vin vrefp vrefn clk bit_out" in text
    for node in ("nrstb", "transfer_n", "transfer_p", "fb_n", "fb_p", "nqz", "bit_out"):
        assert f" {node} 0 V=" in text, node
    assert ">= 0) ? 1 : 0" in text  # Q(0) = +1
    assert "mos" not in text.lower()


def test_simulated_calibration_without_deltasigma_is_not_measured(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "deltasigma", None)
    record, point = _record(tmp_path)
    result = capture.simulated_calibration(tmp_path, "dsm", {}, record, point, lambda *a, **k: None)
    assert result["status"] == "NOT_MEASURED" and "deltasigma" in result["detail"]


def test_simulated_calibration_never_raises(deltasigma_module, tmp_path):
    record, point = _record(tmp_path)

    def broken(*args, **kwargs):
        raise RuntimeError("simulator exploded")
    common = {"series_length": 56, "tone_bin": 9, "dc_offset_v": 0.7, "amplitude_v": 0.36,
              "nominal_condition": record["settings"]["nominal_condition"]}
    result = capture.simulated_calibration(tmp_path, "dsm", common, record, point, broken)
    assert result["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("y0,status", [(0.0, "FAIL"), (-1e-9, "NOT_MEASURED")])
def test_unresolvable_mismatch_is_classified_by_the_in_deck_comparator_input(deltasigma_module, tmp_path, y0, status):
    """Decision 0 reads y = 0 exactly. If the in-deck comparator saw 0 (Q = +1,
    as the reference) and the bench still recovered -1, the bench misread: FAIL.
    If the model's own input crossed zero (numerics), it stays NOT_MEASURED."""
    model, u = _model(), 0.2
    bits, *_ = capture._reference_loop(model, u, 11)
    y_ref = capture._reference_y(model, u, 11)
    quantizer = tmp_path / "quantizer.dat"
    quantizer.write_text("time v(xdut.nqz)\n" + "\n".join(
        f"{1.9 + i - 0.05:.17g} {y0 if i == 0 else y:.17g}" for i, y in enumerate(y_ref)) + "\n")
    wrong = [-bits[0]] + list(bits[1:])
    row = capture.grade_reference(_decoded(wrong, 0.0), quantizer, model, u, 11, TOL)
    assert row["status"] == status and row["first_mismatch"] == 0


def test_relocated_deck_resolves_includes_where_it_was_written(tmp_path, monkeypatch):
    """The reused A05 operating-point deck is written beside the netlist and
    archived elsewhere; its relative include must resolve against the block."""
    monkeypatch.setattr("analog_bound_measurements.consumed_input_views", lambda project, deck: {})
    netlist, _ = _bench(tmp_path)
    moved = tmp_path / "archive"
    moved.mkdir()
    deck = moved / "native-op.sp"
    deck.write_text('* reused op\n.include "two.sp"\nv1 in 0 dc 1.0 ac 1\nxdut in out two\n.end\n')
    bindings = {"analysis": {"kind": "OP"}, "measurements": {"op_out": {"analysis": "OP", "expression": "v(out)"}}}
    lost = calibration.calibrate_bound_study(tmp_path, netlist, deck, bindings, tmp_path / "a", _runner(tmp_path, {"op_out": 0.25}))
    assert lost["status"] == "NOT_MEASURED"
    found = calibration.calibrate_bound_study(tmp_path, netlist, deck, bindings, tmp_path / "b",
                                              _runner(tmp_path, {"op_out": 0.25}), include_base=tmp_path)
    assert found["status"] == "PASS", found


def test_transient_sources_enter_the_operating_point_at_time_zero():
    assert calibration._source("pwl(0n 0 100n 1.2 1u 1.2)".split()) == (0.0, 0j)
    assert calibration._source("pulse(0.3 1.2 1n 1n 1n 5n 10n)".split()) == (0.3, 0j)
    assert calibration._source("dc 0.5 sin(0.1 1 1k)".split()) == (0.5, 0j)


def _row9_check():
    import flow_engine
    steps = json.loads((Path(flow_engine.__file__).resolve().parent.parent / "flow/steps.json").read_text())
    steps = steps["steps"] if isinstance(steps, dict) else steps
    return next(check for step in steps if step["name"] == "analog_measurement_testbench"
                for check in step["checks"] if check["metric"] == "known_stimulus_calibration")


@pytest.mark.parametrize("declared,value,status,from_convention", [
    (None, 0, "PASS", True), (None, 1, "FAIL", True),
    ({"min": 0, "max": 2}, 1, "PASS", False)])
def test_calibration_bound_is_a_disclosed_convention_unless_the_documents_declare_one(
        tmp_path, declared, value, status, from_convention):
    """Leader ruling 2026-11-23: 0/0 is the measurement's own exactness criterion,
    recorded in flow/rtl_conventions.json; a declared bound always wins."""
    import flow_engine
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L5_ADI_SPEC.json").write_text(json.dumps({"known_stimulus_calibration": declared} if declared else {}))
    check = _row9_check()
    assert check["limit"] is None and check["operator"] == "within_declared_bounds"  # step table unchanged
    row = flow_engine.measure([check], {"known_stimulus_calibration": value}, {}, {"has_analog": True}, tmp_path)[0]
    assert row["status"] == status
    assert ("limit_source" in row) is from_convention
    if from_convention:
        assert row["limit"] == {"min": 0, "max": 0, "unit": "count"}
        assert "rtl_conventions.json#measurement_bench_calibration" in row["limit_source"]
