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
