"""The closing design-rule pass keeps the stock capacitance share for the dummy metal fill.

Measured on one routed design (SPM scan IC, gf180mcuD): the closing pass reads
the final route, which has no dummy metal fill, and repaired with zero margin.
One wire buffer was left at 0.197503 pF against its 0.2 pF limit; the layout
with the fill added as grounded metal (the row 94 fill bound) had it at
0.201154 pF, so the capacitance count was 1 at max_tt_025C_5v00 and
max_ss_125C_4v50 in every mode. Across the 43 nets of that route above 50 fF
the fill added between -0.5 % and 14.1 % (median 1.0 %). The margin is a
reserve, not a proof: the fill bound still judges the original limit. These
tests pin that the pass declares the share with the stock default and hands it
to repair_design, and that the slew margin stays off; they read the shipped files.
"""
from __future__ import annotations

import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "librelane_plugins" / "librelane_plugin_vibeic"


def test_the_sizing_steps_declare_the_capacitance_share_with_the_stock_default():
    text = (PLUGIN / "postroute_sizing.py").read_text()
    block = text[text.index('"GRT_DESIGN_REPAIR_MAX_CAP_PCT"'):].split("),")[0]
    assert re.search(r"default=10\b", block)


def test_the_closing_pass_keeps_the_share_and_leaves_the_slew_margin_off():
    tcl = (PLUGIN / "postroute_sizing.tcl").read_text()
    closing = tcl[tcl.index("if {$rules_only} {"):].split("\n}\n")[0]
    assert "unset -nocomplain ::env(VIBEIC_PRR_SLEW_MARGIN_PCT) ::env(VIBEIC_PRR_CAP_MARGIN_PCT)" in closing
    assert "set ::env(VIBEIC_PRR_CAP_MARGIN_PCT) $::env(GRT_DESIGN_REPAIR_MAX_CAP_PCT)" in closing
    assert "SLEW_MARGIN_PCT) $" not in closing
    # the margin is set before the repair_design arguments are built from it
    assert tcl.index("set ::env(VIBEIC_PRR_CAP_MARGIN_PCT)") < tcl.index(
        "append_if_exists_argument rd_args VIBEIC_PRR_CAP_MARGIN_PCT -cap_margin")
