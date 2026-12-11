"""The clock-net repair keeps the stock post-route margin on slew and capacitance.

Measured on one routed design: the clock net was repaired on placement
parasitics with zero margin, then routed; at the slow max-RC corner the clock
port net and the first clock buffer came out 2 ps over the 0.75 ns slew limit
(0.769 and 0.773 ns) and the design-rule count was not zero. With the margin the
stock post-global-route repair keeps on every other net (10 %), the same state
re-run from clock-tree synthesis had 0 slew violations and the same worst setup
slack (-2.71 against -2.73 ns). Max slew is a hard floor, so the cause is fixed
in the repair rather than filtered from the report. These tests pin that the
step declares the two margins and that its script passes them to the per-net
repair; they read the shipped files.
"""
from __future__ import annotations

import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "librelane_plugins" / "librelane_plugin_vibeic"


def test_the_step_declares_both_margins_with_the_stock_default():
    text = (PLUGIN / "clock_net_repair.py").read_text()
    for name in ("GRT_DESIGN_REPAIR_MAX_SLEW_PCT", "GRT_DESIGN_REPAIR_MAX_CAP_PCT"):
        block = text[text.index(f'"{name}"'):]
        assert re.search(r"default=10\b", block.split("),")[0]), name


def test_the_script_hands_the_margins_to_the_per_net_repair():
    tcl = (PLUGIN / "clock_net_repair.tcl").read_text()
    call = [line for line in tcl.splitlines() if "repair_net_cmd" in line and not line.strip().startswith("#")]
    assert len(call) == 1
    assert "$::env(GRT_DESIGN_REPAIR_MAX_SLEW_PCT)" in call[0]
    assert "$::env(GRT_DESIGN_REPAIR_MAX_CAP_PCT)" in call[0]
    assert not re.search(r"repair_net_cmd \$net 0 0 0", tcl)
