"""Enabled flops retain the exported combinational-cone start pin."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import path_spice_tool as pst
import spice_correlation_check as scc
from programs.tests._native_liberty_fixture import library as native_library


ENABLED_FLOPS = ["sky130_fd_sc_hd__edfxtp_1", "sky130_fd_sc_hd__edfxbp_1"]
LIBERTY_TEXT = """
cell (sky130_fd_sc_hd__edfxtp_1) { ff (IQ, IQ_N) { } }
cell (sky130_fd_sc_hd__edfxbp_1) { ff (IQ, IQ_N) { } }
cell (sky130_fd_sc_hd__clkbuf_1) { }
cell (sky130_fd_sc_hd__a2111oi_1) { }
"""



@pytest.mark.parametrize("cell", ENABLED_FLOPS)
def test_enabled_flop_is_not_a_combinational_cell(cell):
    assert scc.is_sequential_cell(cell, libraries=[native_library("library(test) {" + (LIBERTY_TEXT) + "}")])


@pytest.mark.parametrize("cell", ENABLED_FLOPS)
def test_path_starts_at_launch_output_and_excludes_clock_to_q(cell):
    report = f"""Startpoint: launch (rising edge-triggered flip-flop clocked by clk)
Endpoint: capture (rising edge-triggered flip-flop clocked by clk)
    Cap    Slew   Delay    Time   Description
           0.08    0.00    1.00 ^ launch/CLK ({cell})
   0.02    0.28    1.00    2.00 v launch/Q ({cell})
   0.03    0.28    0.02    2.02 v buffer/A (sky130_fd_sc_hd__clkbuf_1)
   0.04    0.20    0.50    2.52 v buffer/X (sky130_fd_sc_hd__clkbuf_1)
           0.20    0.03    2.55 v capture/D (sky130_fd_sc_hd__dfxtp_1)
                           2.55 data arrival time
"""
    path = pst.parse_path_report(report, libraries=[native_library("library(test) {" + (LIBERTY_TEXT) + "}")])
    assert path["start_row"]["pin"] == "launch/Q"
    assert path["path_delay_ns"] == pytest.approx(0.55)
    assert [stage["inst"] for stage in pst.path_stages(path["rows"], libraries=[native_library("library(test) {" + (LIBERTY_TEXT) + "}")])] == ["buffer"]


@pytest.mark.parametrize("cell", ["sky130_fd_sc_hd__clkbuf_1", "sky130_fd_sc_hd__a2111oi_1"])
def test_combinational_cells_remain_combinational(cell):
    assert not scc.is_sequential_cell(cell, libraries=[native_library("library(test) {" + (LIBERTY_TEXT) + "}")])
