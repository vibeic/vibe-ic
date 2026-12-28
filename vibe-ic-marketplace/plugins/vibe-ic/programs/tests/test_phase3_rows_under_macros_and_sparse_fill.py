#!/usr/bin/env python3
"""Two floorplan omissions, one consequence each, both measured on a real die.

chip/PDK-AGNOSTIC.
"""
from __future__ import annotations


# ---------------------------------------------------------------------------
# 1. A ROW UNDER A MACRO IS A ROW THE PDN MUST STRAP AND CANNOT.
#
# `initialize_floorplan` lays rows across the whole core and nothing removed
# the ones the macros cover, so `pdngen` saw follow-pin rails inside every
# macro and in the few-micron slivers between macro and core edge, could not
# reach them with a strap, and returned `PDN-0178 Remaining channel …` x7 then
# `[ERROR PDN-0179] Unable to repair all channels` — reported as PDN_NONFATAL,
# which makes the pnr step BLOCKED and SKIPs DRC, LVS and the whole sign-off
# tail. In a hand-run of the same design the rails that DID get built ran
# through the macros' own metal and produced 105 of 151 die DRC violations.
# Measured after: 7 channels -> 0, no PDN-0179, and no PDN ring needed (a ring
# was tried first and left 6 of the 7 — the channels are rows, not a missing
# edge feed).
# ---------------------------------------------------------------------------

def test_rows_are_cut_under_placed_macros_before_the_pdn():
    from flow_engine import TABLE, choose_tool, read_json

    table = read_json(TABLE)["steps"]
    floorplan, pdn = (
        next(index for index, row in enumerate(table) if row["name"] == name)
        for name in ("die_floorplan_and_macros", "io_pad_ring_and_power_distribution")
    )
    assert floorplan < pdn
    for ic, fixed_pinout_wrapper, core_only_die in (
            (True, False, False), (False, False, False), (True, True, False), (True, False, True)):
        features = {"ic": ic, "fixed_pinout_wrapper": fixed_pinout_wrapper, "core_only_die": core_only_die,
                    "analog_physical": False, "digital_physical": True}
        floorplan_tool = choose_tool(table[floorplan]["tool"], features)
        pdn_tool = choose_tool(table[pdn]["tool"], features)
        assert floorplan_tool["kind"] == pdn_tool["kind"] == "librelane"
        steps = floorplan_tool["steps"] + pdn_tool["steps"]
        assert steps.count("OpenROAD.CutRows") == steps.count("OpenROAD.GeneratePDN") == 1
        assert (steps.index("Odb.ManualMacroPlacement") < steps.index("OpenROAD.CutRows")
                < steps.index("OpenROAD.GeneratePDN")), floorplan_tool["selected_profile"]


# ---------------------------------------------------------------------------
# 2. A DESIGN'S OWN DECLARED DIE IS NOT AN EMPTY FIXED WRAPPER.
#
# The sparse-die guard skips full-die fill below a utilization threshold, to
# avoid tiling a wrapper the design does not own. On a design whose L19 states
# its die verbatim and whose core utilization is 0.08%, the skip fired, NO
# filler was placed anywhere, and the sign-off deck reported 6 `NW.b` WELL
# notches — one at every one-site gap between a tie cell and its neighbour.
# The skip's own text says the occupied region is "covered by the downstream
# metal-fill gate", which is true of METAL and false of a WELL.
# ---------------------------------------------------------------------------

_MASTERS = ["x_decap_8", "x_decap_4", "x_fill_8", "x_fill_4", "x_fill_2",
            "x_fill_1"]
