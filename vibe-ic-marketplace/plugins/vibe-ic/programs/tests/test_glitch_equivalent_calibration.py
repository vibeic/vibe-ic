"""The liberty_equivalent aggressor is not optimistic: against the transistor aggressor on the same case it is never lower by more than
the declared alignment guard band (a fraction of the margin), and where the transistor deck converged the two agree closely."""
import json
from pathlib import Path

import pytest

from _liberty_equivalent_calibration import CALIBRATION

CONVENTIONS = Path(__file__).resolve().parents[2] / "flow" / "rtl_conventions.json"
GUARD = json.loads(CONVENTIONS.read_text())["distributed_glitch_guard_bands"]["g_align_margin_fraction"]
PAIRS = [row for row in CALIBRATION if row["transistor_v"] is not None]


def test_the_calibration_has_converged_pairs_on_both_pdks_and_the_guard_band_is_the_declared_one():
    assert {row["pdk"] for row in PAIRS} == {"sky130A", "gf180mcuD"} and len(PAIRS) >= 3
    assert GUARD == 0.07


@pytest.mark.parametrize("row", PAIRS, ids=lambda row: f"{row['pdk']}-{row['case']}")
def test_the_equivalent_is_not_lower_than_the_transistor_aggressor_by_more_than_the_guard_band(row):
    for level in (row["equivalent_v"], row["equivalent_a_alignment_v"]):
        assert level >= row["transistor_v"] - GUARD * row["margin_v"]
    assert row["equivalent_v"] >= 0.95 * row["transistor_v"]  # measured: within 3.4 % of the level, own alignment


@pytest.mark.parametrize("row", CALIBRATION, ids=lambda row: f"{row['pdk']}-{row['case']}")
def test_the_equivalent_stays_below_the_screen_which_is_its_upper_bound_here(row):
    assert row["equivalent_v"] <= row["screen_v"]
