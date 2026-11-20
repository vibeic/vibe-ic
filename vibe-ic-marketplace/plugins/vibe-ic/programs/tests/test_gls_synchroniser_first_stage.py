"""Convention gls_synchroniser_first_stage: the exempted flop set is CDC evidence only."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import _cdc_netlist as cdc  # noqa: E402
import gls_synchronizer_convention as convention  # noqa: E402

SOURCES = [{"file": "phase1/input/docs/design_description.md", "line": 15}]


def chain_netlist():
    """async_in -> s1 -> s2 (synchroniser); late_in -> lone (one flop); logic_in -> xor -> f1 -> f2."""
    clk, rst = 1, 2
    async_in, late_in, logic_in, other = 10, 11, 12, 13
    xor_out = 20
    cells = {"x": {"type": "$xor", "connections": {"A": [logic_in], "B": [other], "Y": [xor_out]},
                   "port_directions": {"A": "input", "B": "input", "Y": "output"}}}
    flops = [cdc.Flop("s1", "$adff", clk, 1, [async_in], [30], arst=rst, label="sclk_sync[0]"),
             cdc.Flop("s2", "$adff", clk, 1, [30], [31], arst=rst, label="sclk_sync[1]"),
             cdc.Flop("lone", "$adff", clk, 1, [late_in], [32], arst=rst, label="lone"),
             cdc.Flop("f1", "$adff", clk, 1, [xor_out], [33], arst=rst, label="f1"),
             cdc.Flop("f2", "$adff", clk, 1, [33], [34], arst=rst, label="f2")]
    ports = {"clk": ("input", [clk]), "rst_n": ("input", [rst]), "async_in": ("input", [async_in]),
             "late_in": ("input", [late_in]), "logic_in": ("input", [logic_in]),
             "other": ("input", [other])}
    return cdc.Netlist("top", ports, cells, {}, {xor_out: ("x", "Y")}, flops)


def test_only_declared_inputs_with_two_flop_chains_qualify():
    declared = {"async_in": SOURCES, "late_in": SOURCES, "logic_in": SOURCES}
    records = cdc.declared_async_input_synchronisers(chain_netlist(), declared)
    assert [(r["port"], r["stage1_cell"], r["stage2_cells"]) for r in records] == [
        ("async_in", "s1", ["s2"])]
    assert records[0]["declaration_sources"] == SOURCES


def test_an_undeclared_input_never_qualifies_whatever_its_name():
    assert cdc.declared_async_input_synchronisers(chain_netlist(), {}) == []


def _cdc_row(project, status, section):
    report = project / "cdc.json"
    report.write_text(json.dumps({"async_input_synchronisers": section}))
    row = project / "steps" / convention.CDC_ROW
    row.mkdir(parents=True)
    (row / "result.json").write_text(json.dumps({"status": status, "reports": [str(report)]}))


RECORD = {"port": "async_in", "port_bit_index": 0, "to_domain": "clk", "stage1_cell": "_2138_",
          "stage1_d_index": 0, "stage1_label": "sclk_sync[0]", "stage2_cells": ["_2139_"],
          "stage2_labels": ["sclk_sync[1]"], "declaration_sources": SOURCES}


def test_no_cdc_record_exempts_nothing(tmp_path):
    selection = convention.qualified_first_stages(tmp_path)
    assert selection["records"] == [] and "no implemented_netlist_cdc_and_rdc result" in selection["reason"]


def test_a_failed_or_incomplete_cdc_row_exempts_nothing(tmp_path):
    _cdc_row(tmp_path, "FAIL", {"traversal_complete": True, "synchronisers": [RECORD]})
    assert convention.qualified_first_stages(tmp_path)["records"] == []
    other = tmp_path / "other"
    other.mkdir()
    _cdc_row(other, "PASS", {"traversal_complete": False, "synchronisers": [RECORD]})
    assert convention.qualified_first_stages(other)["records"] == []


def test_only_first_stages_are_listed(tmp_path):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [RECORD]})
    selection = convention.qualified_first_stages(tmp_path)
    names = convention.write_list(selection["records"], "tb", "dut", tmp_path / "list.txt")
    assert names == ["tb.dut._2138_"]
    listed = [line for line in (tmp_path / "list.txt").read_text().splitlines() if not line.startswith("#")]
    assert listed == ["tb.dut._2138_"]  # the second stage _2139_ keeps its notifier


def test_observation_counts_first_stage_violations_and_reports_absence(tmp_path):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [RECORD]})
    selection = convention.qualified_first_stages(tmp_path)
    names = ["tb.dut._2138_"]
    transcript = (
        "TCHK INFO: notifier off for 6 timing check(s) in 1 of 1 listed instance(s) from l.txt\n"
        "Timing violation: $setup at 301.5 (module units), interval=0.236 limit=0.291, m.v:9712, "
        "scope=tb.dut._2138_ (notifier off)\n"
        "Timing violation: $hold at 340.7 (module units), interval=0.05 limit=0.13, m.v:9700, scope=tb.dut._2139_\n")
    row = convention.observe(transcript, selection, names, tmp_path / "l.txt")
    assert row["applied"] and row["first_stage_violations"] == 1 and row["notifier_off_checks"] == 6
    assert row["instances"][0]["cdc_records"] == [RECORD]
    old = convention.observe("Timing violation: $setup at 1 (module units), interval=0 limit=1, m.v:1, "
                             "scope=tb.dut._2138_\n", selection, names, tmp_path / "l.txt")
    assert old["applied"] is False and "does not support" in old["reason"]


def test_flattened_liberty_flop_maps_to_its_netlist_instance():
    assert cdc.netlist_instance("$flatten\\_2138_.$auto$liberty.cc:246:create_ff$895") == "_2138_"
    assert cdc.netlist_instance("$procdff$12") == "$procdff$12"
