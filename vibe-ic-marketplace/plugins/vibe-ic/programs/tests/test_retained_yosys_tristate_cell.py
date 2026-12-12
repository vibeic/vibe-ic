import pytest

from synth_handoff_netlist_check import _yosys_check_errors


@pytest.mark.parametrize("cell,expected", [("$not", 1), ("$tribuf", 0), ("tbuf_2", 0)])
def test_retained_check_uses_the_driver_type(cell, expected):
    report = [
        "Warning: multiple conflicting drivers for top.tribuf_ready:\n",
        f"    port Y[0] of cell $tribuf_file.v:1$1 ({cell})\n",
        f"    port Y[0] of cell $tribuf_file.v:1$2 ({cell})\n",
        "Found and reported 1 problems.\n",
    ]
    config = {"SYNTH_ELABORATE_ONLY": False, "SYNTH_CHECKS_ALLOW_TRISTATE": True,
              "TRISTATE_CELLS": ["tbuf_*"]}
    assert _yosys_check_errors(report, config) == expected
