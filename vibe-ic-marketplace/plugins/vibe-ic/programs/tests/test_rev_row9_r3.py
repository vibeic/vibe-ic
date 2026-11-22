"""rev-row9 round 3: production simulated_calibration must not PASS on an empty input series."""
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_incremental_capture as capture


def _capture(path):
    rows = []
    for tick in range(0, 271):
        t = tick / 10
        reset = 0 if any(r <= t < r + 1 for r in (1.5, 13.5, 25.5)) else 1.2
        rows.append(f"{t:.17g} 0 {reset} 0.7")
    path.write_text("time output reset input\n" + "\n".join(rows) + "\n")
    return path


def _inputs(tmp_path, length):
    model = {"transition": [[1.0, 0.0], [0.5, 1.0]], "input_vector": [0.15, 0.0],
             "feedback_vector": [-0.21, -0.21], "feedback_delay_clocks": 1,
             "feedforward_weights": [0.0, 1.0], "input_feedforward": 0.0,
             "feedback_compensation": 0.0, "quantizer_levels": [-1.0, 1.0],
             "normalization": {"full_scale_over_reference": 1.0}}
    control = {"incremental_decode": {"window_clocks": 12, "active_transfers": 11, "loop_model": model},
               "capture": {"path": str(_capture(tmp_path / "conversion.dat"))}, "clock": [1.0, 1.0, 1.2]}
    common = {"series_length": length,
              "nominal_condition": {"voltages": {"reference_high_v": {"value": 1.1}, "reference_low_v": {"value": 0.1}}}}
    return control, common


@pytest.mark.parametrize("length", [0])
def test_must_not_pass_with_no_declared_input(tmp_path, length):
    pytest.importorskip("deltasigma")
    control, common = _inputs(tmp_path, length)
    launched = []
    result = capture.simulated_calibration(tmp_path, "delta_sigma", common, control, tmp_path / "result.json",
                                           lambda *a, **k: launched.append(a) or {"returncode": 1})
    assert launched == []
    assert result["status"] == "NOT_MEASURED", result
