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

HIGH, LOW, U = 1.1, 0.1, 0.2137


def _model(c1=1.0, delay=1):
    return {"transition": [[1.0, 0.0], [c1, 1.0]], "input_vector": [0.5, 0.0],
            "feedback_vector": [-0.5, -1.0], "feedback_delay_clocks": delay,
            "feedforward_weights": [0.0, 1.0], "input_feedforward": 0.0,
            "feedback_compensation": 0.0, "quantizer_levels": [-1.0, 1.0],
            "normalization": {"full_scale_over_reference": 1.0}}


def _literal(model, u, count):
    """The declared state equations written out by hand, independently."""
    x, history, out = [0.0, 0.0], [], []
    for n in range(count):
        y = sum(c * s for c, s in zip(model["feedforward_weights"], x))
        v = 1.0 if y >= 0 else -1.0
        d = v if model["feedback_delay_clocks"] == 0 else (history[-1] if history else 0.0)
        x = [sum(a * s for a, s in zip(row, x)) + b * u + g * d
             for row, b, g in zip(model["transition"], model["input_vector"], model["feedback_vector"])]
        history.append(v)
        out.append(v)
    return out


def _record(model, decisions, count=64):
    return ({"incremental_decode": {"loop_model": model, "active_transfers": count},
             "settings": {"nominal_condition": {"voltages": {"reference_high_v": {"value": HIGH},
                                                             "reference_low_v": {"value": LOW}}}}},
            {"conversions": [{"decisions": decisions, "input_v": (HIGH + LOW) / 2 + U * (HIGH - LOW) / 2}]})


@pytest.fixture
def deltasigma_module():
    return pytest.importorskip("deltasigma")


@pytest.mark.parametrize("delay", [0, 1])
def test_bench_recovering_the_declared_loop_is_bit_exact(deltasigma_module, delay):
    model = _model(delay=delay)
    bits = _literal(model, U, 64)
    result = calibration.incremental_calibration(*_record(model, bits))
    assert result["status"] == "PASS" and result["value"] == 0, result
    assert result["expected"] == "".join("1" if b > 0 else "0" for b in bits)


def test_dropped_bit_is_a_mismatch(deltasigma_module):
    model = _model()
    bits = _literal(model, U, 64)
    result = calibration.incremental_calibration(*_record(model, bits[:20] + bits[21:]))
    assert result["status"] == "FAIL" and result["value"] >= 1


def test_shifted_bit_is_a_mismatch(deltasigma_module):
    model = _model()
    bits = _literal(model, U, 64)
    result = calibration.incremental_calibration(*_record(model, [bits[-1]] + bits[:-1]))
    assert result["status"] == "FAIL" and result["value"] >= 1
    flipped = list(bits)
    flipped[30] = -flipped[30]
    result = calibration.incremental_calibration(*_record(model, flipped))
    assert result["status"] == "FAIL" and result["value"] == 1 and result["first_difference_index"] == 30


def test_reference_from_the_wrong_loop_does_not_pass(deltasigma_module):
    bits = _literal(_model(c1=1.0), U, 64)
    result = calibration.incremental_calibration(*_record(_model(c1=0.5), bits))
    assert result["status"] == "FAIL" and result["value"] > 0


def test_missing_reference_module_is_not_measured(monkeypatch):
    monkeypatch.setitem(sys.modules, "deltasigma", None)
    result = calibration.incremental_calibration(*_record(_model(), [1.0] * 64))
    assert result["status"] == "NOT_MEASURED" and "value" not in result
    assert "deltasigma" in result["detail"]


def test_conversion_without_sampled_decisions_is_not_measured(deltasigma_module):
    record, decoded = _record(_model(), [1.0] * 64)
    del decoded["conversions"][0]["decisions"]
    assert calibration.incremental_calibration(record, decoded)["status"] == "NOT_MEASURED"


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
    # Mesh: in-out 1 mS, in-0 1 mS, out-0 1 mS; v1 fixes in = 1 V.
    assert calibration.known_value("v(out)", op)["known"] == pytest.approx(0.5)
    assert calibration.known_value("i(v1)", op)["known"] == pytest.approx(-1.5e-3)
    ac = calibration.solve(elements, mode="AC", frequency=1e3)
    assert calibration.known_value("-vdb(out)", ac)["known"] == pytest.approx(6.020599913)


def _bindings(tmp_path):
    bindings = {"analysis": {"kind": "OP"},
                "measurements": {"op_out": {"analysis": "OP", "expression": "v(out)"},
                                 "op_drop": {"analysis": "OP", "expression": "v(in)-v(out)"}}}
    return bindings


def test_bench_within_solver_tolerance_passes(tmp_path, monkeypatch):
    monkeypatch.setattr("analog_bound_measurements.consumed_input_views", lambda project, deck: {})
    netlist, template = _bench(tmp_path)
    result = calibration.calibrate_bound_study(tmp_path, netlist, template, _bindings(tmp_path), tmp_path / "out",
                                               _runner(tmp_path, {"op_out": 0.5003, "op_drop": 0.4998}))
    assert result["status"] == "PASS" and result["value"] == 0, result
    assert result["solver_tolerances"] == {"reltol": 1e-3, "vntol": 1e-6, "abstol": 1e-12}
    assert "reltol=0.001" in result["detail"] and "Kundert" in result["detail"]
    deck = Path(result["native"]["deck"]["path"]).read_text()
    assert "\noption\n" in deck and "gref" not in template.read_text()
    assert "gref1 p1 p2 p1 p2 0.001" in (tmp_path / "out/reference_dut.sp").read_text()


def test_measurement_off_by_more_than_solver_tolerance_fails(tmp_path, monkeypatch):
    monkeypatch.setattr("analog_bound_measurements.consumed_input_views", lambda project, deck: {})
    netlist, template = _bench(tmp_path)
    # Per node bound at 0.5 V: 1e-3 * 0.5006 + 1e-6 = 5.016e-4 < 6e-4.
    result = calibration.calibrate_bound_study(tmp_path, netlist, template, _bindings(tmp_path), tmp_path / "out",
                                               _runner(tmp_path, {"op_out": 0.5006, "op_drop": 0.5}))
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
