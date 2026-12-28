import json
import pytest

import parametric_spec_extractor as params
import spec_artifact_registry as registry
import spec_electrical_extract as electrical
import l8_doc_clock_freq_synth as clocks
import phase1_doc_one_shot_runner as runner


@pytest.mark.parametrize("literal,expected", [
    ("1,200 kHz", "1200kHz"), ("1,200,000 Hz", "1200000Hz"),
    ("1200000 Hz", "1200000Hz"), ("12,345.678900 MHz", "12345.678900MHz"),
    ("2.40 ghz", "2.40GHz"), ("1_200 kHz", "1200kHz"),
    ("1,25 MHz", None), ("1.234,56 MHz", None), ("0,125 MHz", None),
    ("1,23,456 Hz", None), ("10 MHzExtra", None), ("1e-3 MHz", None),
    ("-12 MHz", None), ("1.2.3 MHz", None), ("2/3 MHz", None),
    ("1 200 kHz", None), ("1, 200 kHz", None), ("1  200 kHz", None), ("1   200 kHz", None),
    ("clk2 120 MHz", "120MHz"), ("10 mHz", None), ("2 MHz/s", None),
])
def test_complete_rate(literal, expected):
    text = "Clock frequency is " + literal
    data = {"frequency": expected} if expected else None
    assert params.extract_timing_constraints(text) == data
    assert [r["structured"] for r in registry.detect(text)
            if r["type"] == "timing_constraints"] == ([data] if data else [])


def test_period_is_not_divisor():
    text = "Clock generator with period of 1,250.00 ps"
    assert params.extract_timing_constraints(text) == {"period": "1250.00ps"}
    assert "divisor" not in params.extract_clock_generator(text)
    assert params.extract_clock_generator("Clock generator period 1,024 cycles")["divisor"] == 1024
    assert params.extract_timing_constraints("period 1,25 ns") is None
    assert params.extract_timing_constraints("period 20 nsfoo") is None


def test_other_clock_readers():
    assert clocks._row_frequencies(["1,250 kHz"]) == [(1250000, "1,250 kHz")]
    assert clocks._row_frequencies(["1,250", "kHz"]) == [(1250000, "1,250")]
    assert clocks._period_row("tick clock period is 1,250 ps", {"tick": "tick"})[1][0] == 8e8
    assert electrical.extract("| clock | 1,250 | kHz |")[0]["value"] == 1250
    assert not electrical.extract("Clock frequency 1,25 MHz")
    assert electrical.extract("Clock frequency 1,250 kHz")[0]["value"] == 1250


@pytest.mark.parametrize("literal", ["1,250 kHz", "1,250,000 Hz"])
def test_clock_domain(tmp_path, literal):
    source = tmp_path / "input/docs/product_overview.md"
    source.parent.mkdir(parents=True)
    source.write_text("Clock frequency is " + literal + ".")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L1_DATASHEET.json").write_text(json.dumps({"pin_table": [{"name": "clk", "mode": "input"}]}))
    result = runner.gen_l8_timing_waveform(tmp_path, {source.name: source.read_text()})
    runner._post_emit_typed_clock_domains(tmp_path)
    runner._v1_6_295_post_emit_l8_clock_mhz_back_fill(tmp_path)
    domains = json.loads(result.path.read_text())["clock_domains"]
    assert {d["freq_mhz"] for d in domains} == {1.25}


@pytest.mark.parametrize("literal,expected", [
    ("1,250,000 Hz", 1.25), ("1,250.0005 kHz", 1.2500005), ("1,25 MHz", None),
])
def test_table_to_sdc(tmp_path, literal, expected):
    import sdc_gen
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    source = "| Clock | Target |\n|---|---|\n| tick | " + literal + " |\n"
    (docs / "spec.md").write_text(source)
    generated = tmp_path / "phase1/generated_docs"
    generated.mkdir(parents=True)
    path = generated / "L8_TIMING_WAVEFORM.json"
    path.write_text(json.dumps({"clock_domains": [
        {"name": "tick", "source_pin": "tick", "direction": "input", "role": "master"}]}))
    result = clocks.derive(tmp_path)
    if expected is None:
        assert not result["bindings"]
        return
    clocks._apply(tmp_path, result)
    data = json.loads(path.read_text())
    assert data["clock_domains"][0]["freq_hz"] == expected * 1e6
    assert sdc_gen._clock_mhz_from_l8_domains(data) == expected


@pytest.mark.parametrize("rate", ["1,250 kHz", "1,250,000 Hz", "1.25 MHz"])
def test_prose_rates(rate):
    text = "Clock runs at " + rate
    assert runner._v1_6_380_rescue_prose_fmax_from_fpga_row(text, "input.md")["value"] == "1.25"
    assert [v for v, _, _ in runner._v1_6_570_iter_prose_fmax_matches(text)] == [1.25]
