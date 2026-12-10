"""arith_ss_corner_risk_check reads the worst path that actually missed the corner.

The RTL scan predicts a slow-corner problem from structure alone. A routed
design that missed its corner has a report that says what the path is made of.
Measured on one hash-core datapath: after a bare `+` was left in place, the worst
path was a 29-deep run of majority gates (97 % of its data-path cell delay);
after the adds were rewritten as prefix adds, the worst path was a buffer ladder
behind a step-counter-indexed read (61-78 % buffers). These tests build reports in
OpenSTA's layout and pin that the module names each shape, marks the row
MEASURED, and never turns it into a verdict.
"""
from __future__ import annotations

import arith_ss_corner_risk_check as mod

HEAD = ("Startpoint: _1_ (rising edge-triggered flip-flop clocked by clk)\n"
        "Endpoint: _2_ (rising edge-triggered flip-flop clocked by clk)\n"
        "Path Group: clk\nPath Type: max\n\n")


def _line(delay, pin, cell, fanout=2):
    return f"     {fanout}    0.010000    0.100000    {delay:.6f}   10.000000 ^ {pin} (sky130_fd_sc_hd__{cell})\n"


def _report(cells):
    clock = _line(0.4, "clkbuf_0_clk/X", "clkbuf_16") * 3  # clock path is never counted
    body = _line(0.8, "_1_/Q", "dfxtp_2") + "".join(_line(d, f"_g{i}_/X", c) for i, (c, d) in enumerate(cells))
    return HEAD + clock + body + "\n   30.000000   data arrival time\n\n" + _line(9.0, "clkbuf_x/X", "buf_12") * 3


def test_a_majority_run_is_named_as_a_ripple():
    rows = mod.analyse_worst_path(_report([("maj3_2", 0.9)] * 30 + [("xnor2_4", 0.3)]))
    assert [r.rule for r in rows] == ["worst-path-majority-chain"]
    row = rows[0]
    assert row.measured is True and row.risk == "MED" and row.width == 30
    assert "ripple" in row.message and "rewrite 3" in row.message


def test_a_buffer_ladder_is_named_with_the_control_rewrite():
    rows = mod.analyse_worst_path(_report([("buf_12", 0.4)] * 40 + [("a21oi_1", 0.2), ("xnor2_1", 0.3)]))
    assert [r.rule for r in rows] == ["worst-path-buffer-ladder"]
    assert rows[0].measured is True and "rewrite 4" in rows[0].message


def test_clock_path_and_capture_path_are_not_counted():
    cells = [("a21oi_1", 0.5)] * 6 + [("maj3_1", 0.2)]
    assert mod.analyse_worst_path(_report(cells)) == []


def test_a_report_without_a_launching_flop_or_path_yields_nothing():
    assert mod.analyse_worst_path("") == []
    assert mod.analyse_worst_path(HEAD + _line(1.0, "x/X", "buf_2")) == []


def test_measured_rows_never_set_a_verdict_under_strict(tmp_path):
    report = tmp_path / "max.rpt"
    report.write_text(_report([("maj3_2", 0.9)] * 30))
    assert mod.strict_failing_rows(mod.analyse_worst_path(report.read_text())) == []
    assert mod.main(["--strict", "--timing-report", str(report)]) == 0
