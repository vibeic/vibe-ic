import json

from professional_tb_gen import _load_clock_reset


def test_matching_domain_supplies_missing_interface_period(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    interface = {"clocks": [{"name": "clk_i", "period_ns": None}]}
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps(interface))
    timing = {**interface, "clock_domains": [
        {"name": "other", "period_ns": 12},
        {"name": "core", "source_pin": "clk_i", "period_ns": 48},
    ]}
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps(timing))
    assert _load_clock_reset(tmp_path, [{"name": "clk_i"}])["period_ns"] == 48


def test_explicit_interface_period_keeps_precedence(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    timing = {"clocks": [{"name": "clk_i", "period_ns": 16}],
              "clock_domains": [{"name": "clk_i", "period_ns": 32}]}
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps(timing))
    assert _load_clock_reset(tmp_path, [{"name": "clk_i"}])["period_ns"] == 16


def test_unrelated_domains_do_not_supply_a_period(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    timing = {"clocks": [{"name": "clk_i"}], "clock_domains": [
        {"name": "clk_i", "source_pin": "aux_i", "period_ns": 12},
        {"name": "other", "period_ns": 24},
    ]}
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps(timing))
    ports = [{"name": "clk_i"}, {"name": "aux_i"}]
    clock = _load_clock_reset(tmp_path, ports)
    assert (clock["clk"], clock["period_ns"]) == ("clk_i", 10)


def test_explicit_frequency_after_port_beats_domain(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    timing = {"fields": {
        "clocks": [{"name": "tick_i"}, {"name": "tick_i", "freq_hz": 50_000_000}],
        "clock_domains": [{"name": "core", "source_pin": "tick_i", "period_ns": 48}],
    }}
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps(timing))
    assert _load_clock_reset(tmp_path, [{"name": "tick_i"}])["period_ns"] == 20


import pytest
from professional_tb_gen import _emit_common_header


@pytest.mark.parametrize("field,value", [
    ("period_ns", "invalid"), ("period_ns", float("nan")),
    ("period_ns", float("inf")), ("period_ns", -4), ("period_ns", 0),
    ("period_ns", True),
    ("freq_hz", "invalid"), ("freq_hz", float("nan")),
    ("freq_hz", float("inf")), ("freq_hz", -50_000_000),
    ("freq_hz", 0), ("freq_hz", True),
])
def test_unusable_matching_timing_does_not_mask_later_domain(tmp_path, field, value):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    timing = {"clocks": [{"name": "clk_i", field: value}],
              "clock_domains": [{"name": "core", "source_pin": "clk_i", "period_ns": 48}]}
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps(timing))
    cr = _load_clock_reset(tmp_path, [{"name": "clk_i"}])
    assert (cr["clk"], cr["period_ns"]) == ("clk_i", 48)
    assert "\nHALF_NS = 24\n" in _emit_common_header({"top": "unit", "cr": cr})


@pytest.mark.parametrize("clock,domains,expected", [
    ({"period_ns": "bad", "freq_hz": 50_000_000}, [{"name": "clk_i", "period_ns": 48}], 20),
    ({"period_ns": 16, "freq_hz": 50_000_000}, [{"name": "clk_i", "period_ns": 48}], 16),
    ({"period_ns": "nan"}, [{"name": "other", "period_ns": 48}], 10),
    ({"freq_hz": "inf"}, [{"name": "clk_i", "freq_hz": 25_000_000}], 40),
])
def test_usable_timing_precedence_and_default(tmp_path, clock, domains, expected):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    timing = {"clocks": [{"name": "clk_i", **clock}], "clock_domains": domains}
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps(timing))
    cr = _load_clock_reset(tmp_path, [{"name": "clk_i"}])
    assert cr["period_ns"] == expected
    assert f"\nHALF_NS = {expected // 2}\n" in _emit_common_header({"top": "unit", "cr": cr})
