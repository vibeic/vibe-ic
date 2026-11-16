"""The incremental CIFB loop is modelled with the emitted circuit's decision
instant, and its per-stage coefficient is chosen by measured resolution.

1. A delayed feedback branch carries a decision strobed in the charge-transfer
   phase, i.e. read from the state AFTER that transfer (measured on the
   emitted netlist; see `analog_incremental_resolution`).
2. The coefficient's overflow bounds describe an unscaled loop; the drawn
   swing is set by diagonal state scaling. The coefficient still sets the
   loop's shape, so it is the best-resolving power-of-two multiple of the
   bounded value, measured on that recurrence.

No chip / SKU / foundry literal.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import analog_a2_topology_emit as a2                 # noqa: E402
import analog_incremental_resolution as R            # noqa: E402

CONSTS = {"integrator_swing_fraction_of_vdd": 0.833}
DECL = {"osr": 512.0, "vref": 1.0, "vdd": 1.2}


def _post_transfer_bits(window, coeff, u):
    """Independent CIFB2: decision from the state after transfer k, applied
    at transfer k+1, no charge at the first transfer."""
    x1 = x2 = 0.0
    d = 0.0
    bits = []
    for _ in range(window):
        x1, x2 = x1 + coeff * (u - d), x2 + coeff * (x1 - d)
        v = 1.0 if x2 > 0.0 else -1.0
        bits.append(1 if v > 0 else 0)
        d = v
    return bits


@pytest.mark.parametrize("u", [0.31, -0.62, 0.87])
def test_a_delayed_branch_decides_on_the_post_transfer_state(u):
    a = 0.2499
    got = R.run_loop(512, a, [a, a], [0.0, a], 1, R._dc(u))["bits"]
    assert got == _post_transfer_bits(512, a, u)


def test_the_delayed_and_delay_free_loops_resolve_alike():
    """Both decide on the latest integrated state; only the first transfer
    and the decision's index differ."""
    d1 = R.achievable(512, 2, 0.2499, 1)["bits"]
    d0 = R.achievable(512, 2, 0.2499, 0)["bits"]
    assert abs(d1 - d0) < 0.3


def test_the_coefficient_is_the_best_measured_multiple_of_the_bound():
    got = a2._incremental_cifb_coefficients(
        2, dict(DECL), dict(CONSTS, feedback_delay_clocks=1.0))
    rec = a2._COEFFICIENT_BOUNDS_SEEN[-1]
    bounded = rec["a_bounded"]
    assert bounded == pytest.approx(1.2 * 0.833 / 4.0)
    assert len(set(got)) == 1
    bits = rec["bits_by_coefficient"]
    assert bits[repr(got[0])] == max(bits.values())
    assert got[0] == pytest.approx(2.0 * bounded)
    assert bits[repr(got[0])] > bits[repr(bounded)] + 0.5
    assert all(float(k) <= 1.0 for k in bits)


def test_without_a_stated_delay_the_bounded_value_is_kept():
    got = a2._incremental_cifb_coefficients(2, dict(DECL), dict(CONSTS))
    assert got == [pytest.approx(1.2 * 0.833 / 4.0)] * 2
    assert a2._COEFFICIENT_BOUNDS_SEEN[-1]["bits_by_coefficient"] == {}


def test_order_one_keeps_the_bounded_value():
    """A first-order bitstream does not depend on its coefficient."""
    got = a2._incremental_cifb_coefficients(
        1, dict(DECL), dict(CONSTS, feedback_delay_clocks=1.0))
    assert got == [pytest.approx(1.2 * 0.833 / 4.0)]


def test_the_emitted_loop_takes_the_measured_shape_and_is_scaled():
    spec = {"order": 2.0, "order_min": 1.0, "order_max": 3.0,
            "vdd": 1.2, "vdd_min": 1.1, "vdd_max": 1.3,
            "osr": 256.0, "osr_min": 64.0, "osr_max": 512.0,
            "enob": 14.0, "vref": 1.0, "vref_min": 0.8, "vref_max": 1.2,
            "vindiff": 1.0, "fclk": 1.0, "fclk_max": 1.0}
    measured = {"cap_area_ff_per_um2": 1.5, "rsheet_ohm_per_sq": 260.0,
                "vth_n_extracted_v": 0.42, "cap_perim_ff_per_um": 0.04}
    ir = a2.build_ir("mod", "delta_sigma", {}, a2.LIBRARY["delta_sigma"],
                     spec, None, Path("."), "sky130", {},
                     measured_params=measured)
    coeffs = ir["stage_expansion"]["coefficients"]
    assert coeffs == [pytest.approx(2.0 * 1.2 * 0.833 / 4.0)] * 2
    sw = ir["loop_swing"]
    assert sw["feasible"] and sw["bitstream_identical"] and sw["within_x_lim"]
    choice = ir["graded_range_choice"]
    assert choice["chosen"]["window_clocks"] == 512 and choice["met"] is True
    # the drawn loop's shape: direct DAC step into stage 2 over the step
    # through stage 1 is 1/a (= 2.0), whatever the scaling did
    A, b, g = (ir["loop_declaration"][k] for k in ("A", "input_vector", "feedback_vector"))
    assert g[1] / (g[0] * A[1][0]) == pytest.approx(1.0 / coeffs[0], rel=1e-9)
    assert b[0] / g[0] == pytest.approx(-sw["b1_over_a1"], rel=1e-9)
    assert math.isfinite(sw["u_stable"]) and sw["b1_over_a1"] > 0.5
