"""A source row with no numeric bound is reported as an observation.

Controls for the rule that an acceptance limit comes only from the source,
the PDK or the owner: a measured value without a stated bound is reported and
counted as measured, never compared with an unstated number and never
relabelled NOT_MEASURED. Also covers the declared loop's ideal quantization
reference and the pad supply characterization the analog top row reads.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
import analog_declared_pvt as declared_pvt  # noqa: E402
import analog_incremental_capture as capture  # noqa: E402
import analog_incremental_resolution as resolution  # noqa: E402
import analog_native_sim as sim  # noqa: E402
import analog_topology_measurements as topology  # noqa: E402
import io_pad_chip_top_gen as top  # noqa: E402

#: The second-order CIFB declared by an emitted incremental topology
#: (capacitor-ratio coefficients, one-clock DAC delay, 1-bit decision).
CIFB2 = {
    "transition": [[1.0, 0.0], [0.4970560594475774, 1.0]],
    "input_vector": [0.1550873609382149, 0.0],
    "feedback_vector": [-0.2184329027298802, -0.21723368924491848],
    "feedback_delay_clocks": 1, "feedforward_weights": [0.0, 1.0],
    "input_feedforward": 0.0, "feedback_compensation": 0.0, "quantizer_levels": [-1, 1],
    "decision_encoding": {"output_nodes": ["bit_out"], "codes": [[[0], -1], [[1], 1]],
                          "threshold_fractions": [0.5]},
    "normalization": {"state_and_input": "relative to vcm, divided by DAC full scale",
                      "dac_output_levels": [-1, 1], "full_scale_over_reference": 1.0},
    "family": "CIFB"}


def test_source_enob_minimum_is_read_only_when_stated():
    assert capture.source_enob_min({"specs": [{"name": "ENOB", "min": 14.0}]}) == 14.0
    assert capture.source_enob_min({"specs": [{"name": "ENOB", "target": 14.0}]}) is None
    with pytest.raises(ValueError):
        capture.source_enob_min({"specs": []})
    with pytest.raises(ValueError):
        capture.source_enob_min({"specs": [{"name": "enob", "min": 12}, {"name": "ENOB", "min": 14}]})
    with pytest.raises(ValueError):
        capture.source_enob_min({"specs": [{"name": "enob", "min": True}]})


def test_coherent_fit_reports_an_observation_without_a_minimum():
    values = [0.5 * math.sin(2 * math.pi * 9 * k / 56) + 1e-3 * (k % 3) for k in range(56)]
    observed = capture.fit_coherent_sndr(values, 9, None)
    limited = capture.fit_coherent_sndr(values, 9, 14.0)
    assert observed["measurements"] == limited["measurements"]
    assert observed["status"] == "PASS" and observed["enob_limit"] is None
    assert limited["status"] == "FAIL" and "enob_limit" not in limited


def test_ideal_held_input_decode_of_the_declared_cifb():
    inputs = [(0.7 + 0.36 * math.sin(2 * math.pi * 9 * k / 56) - 0.6) / 0.5 for k in range(56)]
    decoded = resolution.held_input_decodes(CIFB2, 511, inputs)
    assert max(abs(a - b) for a, b in zip(decoded, inputs)) < 2e-4
    fit = capture.fit_coherent_sndr(decoded, 9, None)
    assert 14.5 < fit["measurements"]["enob"] < 15.5
    shorter = capture.fit_coherent_sndr(resolution.held_input_decodes(CIFB2, 127, inputs), 9, None)
    assert shorter["measurements"]["enob"] < fit["measurements"]["enob"] - 2


@pytest.mark.parametrize("change", [{"family": "CIFF"}, {"feedforward_weights": [0.5, 1.0]},
                                    {"input_feedforward": 0.1}])
def test_ideal_decode_refuses_a_model_it_does_not_describe(change):
    with pytest.raises(ValueError, match=resolution.NOT_CIFB_RECURRENCE):
        resolution.held_input_decodes({**CIFB2, **change}, 511, [0.1])


def test_ideal_bound_is_computed_from_the_points_own_declaration():
    voltages = {"reference_high_v": {"node": "vrefp", "value": 1.1},
                "reference_low_v": {"node": "vrefn", "value": 0.1}}
    points = [{"incremental_decode": {"loop_model": CIFB2},
               "settings": {"nominal_condition": {"voltages": voltages}}} for _ in range(56)]
    conversions = {k: {"active_update_clocks": 511,
                       "input_v": 0.7 + 0.36 * math.sin(2 * math.pi * 9 * k / 56)} for k in range(56)}
    bound = capture.ideal_quantization_bound(points, conversions, 56, 9)
    assert bound["active_updates"] == 511 and bound["order"] == 2
    assert 14.5 < bound["enob"] < 15.5
    assert math.isclose(bound["textbook_ceiling_bits"], math.log2(math.comb(511, 2)))
    points[0] = {**points[0], "settings": {}}
    assert capture.ideal_quantization_bound(points, conversions, 56, 9)["status"] == "NOT_MEASURED"


@pytest.fixture
def spec_path(tmp_path):
    return tmp_path / "spec.json"


def test_attributed_measurement_without_bound_is_observed(spec_path):
    spec_path.write_text(json.dumps({"specs": [{"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"},
                                               {"name": "psrr", "target": 40, "unit": "dB"}]}))
    bindings = {"measurements": {"psrr": {"spec_key": "psrr", "unit": "dB", "analysis": "AC"},
                                 "vout": {"spec_key": "vout", "unit": "V", "analysis": "OP"}}}
    rows = {row["label"]: row for row in sim.attributed_study_measurements(
        spec_path, bindings, {"psrr": 12.0, "vout": 1.2})}
    assert rows["psrr"]["status"] == "OBSERVED" and rows["psrr"]["violation"] is False
    assert rows["psrr"]["limit"] is None and rows["psrr"]["value"] == 12.0
    assert rows["vout"]["status"] == "PASS"
    coverage = sim._source_measurement_coverage(spec_path, list(rows.values()))
    assert "psrr" in coverage["measured"] and "psrr" not in coverage["missing"]


@pytest.mark.parametrize("vout,expected", [(1.2, "OBSERVED"), (1.0, "NOT_MEASURED")])
def test_unbounded_dropout_is_observed_only_while_regulated(spec_path, vout, expected):
    spec_path.write_text(json.dumps({"specs": [{"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"},
                                               {"name": "dropout", "target": 0.5, "unit": "V"}]}))
    bindings = {"measurements": {
        "headroom": {"spec_key": "dropout", "unit": "V", "analysis": "DC", "at": 1.6,
                     "interpretation": "upper_bound_when_regulated", "regulation_measurement": "regulated_vout"},
        "regulated_vout": {"spec_key": "vout", "unit": "V", "analysis": "DC", "at": 1.6}}}
    rows = sim.attributed_study_measurements(spec_path, bindings, {"headroom": 0.7, "regulated_vout": vout})
    assert rows[0]["status"] == expected and rows[0]["violation"] is False


@pytest.fixture
def stage(tmp_path):
    root = tmp_path / "project"
    block = root / "phase3" / "analog" / "stage"
    block.mkdir(parents=True)
    (block / "stage.sp").write_text("* delivered circuit\n.subckt stage in out\nr1 in out 1k\n.ends stage\n")
    (block / "tb_stage.sp").write_text(
        '* delivered DUT stimulus\n.include "stage.sp"\nxdut in out stage\nv1 in 0 1\n'
        '.control\ntran 1n 1u\nmeas tran level avg v(out) from=100n to=1u\n.endc\n.end\n')
    entry = {"kind": "incremental_capture", "settings": "settings.json", "result": "series/score.json"}
    (block / "measurement_studies.json").write_text(json.dumps([entry]))
    return root


@pytest.mark.parametrize("row,expected,attributed", [
    ({"name": "enob", "unit": "bit"}, "PASS", "OBSERVED"),
    ({"name": "enob", "min": 14, "unit": "bit"}, "FAIL", "PASS")])
def test_nominal_row_reports_measured_enob_against_only_a_stated_minimum(
        stage, monkeypatch, row, expected, attributed):
    (stage / "phase3/analog/stage/spec.json").write_text(json.dumps({"specs": [row]}))
    monkeypatch.setattr(capture, "consume_study", lambda *arguments: {
        "status": "PASS", "measurements": {"enob": 8.58}, "definitions": ["enob"],
        "analyses": [".op", ".tran"], "outputs": [], "executions": [], "native_inputs": {}})
    result = sim.run_step("A07", stage, {"name": "stage"},
                          {"container": "native-tool", "pdk": "project-process", "config": {},
                           "active_blocks": ["stage"]},
                          lambda *a, **k: (_ for _ in ()).throw(AssertionError("no native launch")))
    assert result["status"] == expected
    assert result["metrics"]["enob"] == 8.58
    assert [r["status"] for r in result["metrics"]["attributed_measurements"]] == [attributed]


def test_enob_without_minimum_creates_no_noise_obligation(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    spec = {"specs": [{"name": "ENOB", "target": 14.0, "unit": "bit"}]}
    (docs / "L5_ADI_SPEC.json").write_text(json.dumps(
        {"analog_blocks": [{"name": "modulator", "type": "delta_sigma", "spec": spec}]}))
    assert topology.compare(tmp_path, {}) == []
    spec["specs"][0]["min"] = 14.0
    (docs / "L5_ADI_SPEC.json").write_text(json.dumps(
        {"analog_blocks": [{"name": "modulator", "type": "delta_sigma", "spec": spec}]}))
    assert [row["status"] for row in topology.compare(tmp_path, {})] == ["NOT_MEASURED"]


def _pad_liberty(path: Path, *, core: float, io: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'''library (pad_{str(io).replace(".", "p")}) {{
  time_unit : "1ns";
  capacitive_load_unit (1, pf);
  voltage_map (vdd, {core});
  voltage_map (iovdd, {io});
  voltage_map (vss, 0);
  voltage_map (iovss, 0);
  cell (analog_pad) {{
    pg_pin (vdd) {{ voltage_name : vdd; pg_type : primary_power; }}
    pg_pin (iovdd) {{ voltage_name : iovdd; pg_type : primary_power; }}
    pg_pin (vss) {{ voltage_name : vss; pg_type : primary_ground; }}
    pg_pin (iovss) {{ voltage_name : iovss; pg_type : primary_ground; }}
  }}
}}
''')
    return path


@pytest.fixture
def pad_pdk(tmp_path):
    root = tmp_path / "pdk-root"
    lib = root / "testpdk/libs.ref/test_io/lib"
    slow = _pad_liberty(lib / "slow.lib", core=1.08, io=3.0)
    typical = _pad_liberty(lib / "typ.lib", core=1.2, io=3.3)
    _pad_liberty(lib / "dummy.lib", core=1.2, io=1.8)  # not in the PDK roster
    config = root / "testpdk/libs.tech/librelane/test_io/config.tcl"
    config.parent.mkdir(parents=True)
    config.write_text("set ::env(PAD_LIBS) [dict create]\n"
                      f'dict set ::env(PAD_LIBS) "*_slow" "{slow}"\n'
                      f'dict set ::env(PAD_LIBS) "*_typ" "{typical}"\n')
    return root


PADS = [{"name": "pad_in1", "master": "analog_pad",
         "connections": {"vdd": "core", "iovdd": "iovdd", "vss": "vss", "iovss": "vss", "pad": "in1"}}]


@pytest.mark.parametrize("io,status,reason", [
    (1.8, "NOT_MEASURED", "PDK ships no 1.8 V IOVDD characterization"),
    (3.3, "PASS", "")])
def test_pad_supply_must_have_a_vendor_characterization(pad_pdk, io, status, reason):
    rails = {"iovdd": {"rail": "IOVDD", "voltage_v": io}, "core": {"rail": "CORE", "voltage_v": 1.2}}
    result = top.io_supply_characterization(str(pad_pdk), "testpdk", PADS, rails)
    assert result["status"] == status
    assert result["reason"] == reason
    assert not any(path.endswith("dummy.lib") for path in result["views"])


def test_pad_supply_combination_without_one_view_is_not_measured(pad_pdk):
    rails = {"iovdd": {"rail": "IOVDD", "voltage_v": 3.0}, "core": {"rail": "CORE", "voltage_v": 1.2}}
    result = top.io_supply_characterization(str(pad_pdk), "testpdk", PADS, rails)
    assert result["status"] == "NOT_MEASURED"
    assert result["reason"].startswith("PDK ships no pad view characterizing the declared supply combination")


def test_pad_supply_without_declared_voltage_is_not_applicable(pad_pdk):
    result = top.io_supply_characterization(str(pad_pdk), "testpdk", PADS, {})
    assert result["status"] == "NOT_APPLICABLE"


def test_declared_pvt_corner_reports_an_unbounded_row_as_measured():
    limits = {"vout": {"min": 1.1, "max": 1.3}}
    observed = ["psrr"]  # the source row states no min/max
    assert declared_pvt.measurement_state(["vout", "psrr"], limits, {"vout": 1.2, "psrr": 45.0}, observed) == ([], [], [])
    assert declared_pvt.measurement_state(["vout", "psrr"], limits, {"vout": 1.4, "psrr": 45.0}, observed) == ([], [], ["vout"])
    assert declared_pvt.measurement_state(["vout", "psrr"], limits, {"vout": 1.2}, observed) == (["psrr"], [], [])
    assert declared_pvt.measurement_state(["vout"], {"vout": {}}, {"vout": 1.2}, ["vout"]) == ([], ["vout"], [])
    # Without the source saying so, a key absent from the effective limits stays malformed.
    assert declared_pvt.measurement_state(["vout", "psrr"], limits, {"vout": 1.2, "psrr": 45.0}) == ([], ["psrr"], [])


def test_limits_override_that_omits_a_source_bound_is_not_an_observation(tmp_path, monkeypatch):
    """A config `limits` override is not the source: an omitted source-bounded row stays unmeasured."""
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"specs": [{"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"},
                                          {"name": "iq", "max": 50, "unit": "uA"}]}))
    required = ["iq", "vout"]
    config = {"limits": {"iq": {"max": 50}}}
    limits = sim._bounds(spec, config, required)
    observed = sorted(set(required) - set(sim._bounds(spec, {}, required)))
    assert observed == []
    missing, malformed, breach = declared_pvt.measurement_state(required, limits, {"vout": 0.5, "iq": 30.0}, observed)
    assert malformed == ["vout"] and breach == []  # the corner is NOT_MEASURED, never PASS


@pytest.mark.parametrize("cell,expected", [
    ("> 40", {"min": 40.0}), (">= 40", {"min": 40.0}), ("\u2265 40", {"min": 40.0}),
    ("\u2a7e 40", {"min": 40.0}), ("&gt; 40", {"min": 40.0}), ("&gt;= 40", {"min": 40.0}),
    ("&ge; 40", {"min": 40.0}), ("\\> 40", {"min": 40.0}),
    ("< 50", {"max": 50.0}), ("<= 50", {"max": 50.0}), ("\u2264 50", {"max": 50.0}),
    ("\u2a7d 50", {"max": 50.0}), ("&lt; 50", {"max": 50.0}), ("&lt;= 50", {"max": 50.0}),
    ("&le; 50", {"max": 50.0}), ("40", {"target": 40.0})])
def test_phase1_table_reads_every_comparator_spelling_as_a_bound(cell, expected):
    import phase1_doc_one_shot_runner as phase1
    assert phase1._v455_coerce_spec_value(cell, "\u2014") == expected
    if "target" not in expected:
        assert phase1._v455_coerce_spec_value("1", cell) == {"target": 1.0, **expected}
