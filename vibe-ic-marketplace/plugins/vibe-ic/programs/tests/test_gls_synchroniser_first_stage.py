"""Convention gls_synchroniser_first_stage: the relieved set is CDC evidence only, D-pin setup/hold only."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import _cdc_netlist as cdc  # noqa: E402
import gls_synchronizer_convention as convention  # noqa: E402

SOURCES = [{"file": "phase1/input/docs/design_description.md", "line": 15}]
CLK, RST = 1, 2


def ff(name, d, q, label=None):
    return cdc.Flop(name, "$adff", CLK, 1, [d], [q], arst=RST, label=label or name)


def netlist(flops, ports, cells=None, drivers=None):
    base = {"clk": ("input", [CLK]), "rst_n": ("input", [RST])}
    return cdc.Netlist("top", {**base, **ports}, cells or {}, {}, drivers or {}, flops)


def xor(name, a, b, y):
    return {name: {"type": "$xor", "connections": {"A": [a], "B": [b], "Y": [y]},
                   "port_directions": {"A": "input", "B": "input", "Y": "output"}}}


def records(nl, declared, rejected=None):
    return cdc.declared_async_input_synchronisers(nl, declared, rejected=rejected)


def test_a_clean_two_flop_chain_on_a_declared_input_qualifies():
    nl = netlist([ff("s1", 10, 30), ff("s2", 30, 31)], {"a": ("input", [10])})
    rows = records(nl, {"a": SOURCES})
    assert [(r["port"], r["stage1_cell"], r["stage2_cells"]) for r in rows] == [("a", "s1", ["s2"])]
    assert rows[0]["declaration_sources"] == SOURCES


def test_an_undeclared_input_never_qualifies_whatever_its_name():
    nl = netlist([ff("s1", 10, 30), ff("s2", 30, 31)], {"async_in": ("input", [10])})
    assert records(nl, {}) == []


def test_capture_through_logic_or_without_second_stage_is_not_a_synchroniser():
    cells = xor("x", 12, 13, 20)
    nl = netlist([ff("lone", 11, 32), ff("f1", 20, 33), ff("f2", 33, 34)],
                 {"late": ("input", [11]), "logic": ("input", [12]), "other": ("input", [13])},
                 cells, {20: ("x", "Y")})
    rejected = []
    assert records(nl, {"late": SOURCES, "logic": SOURCES}, rejected) == []
    assert [r["reason"] for r in rejected] == ["no second-stage flop"]


def test_m1_first_stage_feeding_other_logic_is_rejected():
    cells = xor("x", 30, 40, 41)
    nl = netlist([ff("s1", 10, 30), ff("s2", 30, 31), ff("f", 41, 42)],
                 {"a": ("input", [10]), "b": ("input", [40])}, cells, {41: ("x", "Y")})
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert rejected[0]["reason"] == "the first stage feeds more than one flop or logic"


def test_m1_first_stage_feeding_two_second_stages_is_rejected():
    nl = netlist([ff("s1", 10, 30), ff("s2a", 30, 31), ff("s2b", 30, 32)], {"a": ("input", [10])})
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert rejected[0]["reason"] == "the first stage feeds more than one flop or logic"


def test_m1_one_port_bit_captured_by_two_first_stages_is_rejected():
    nl = netlist([ff("s1a", 10, 30), ff("s2a", 30, 31), ff("s1b", 10, 32), ff("s2b", 32, 33)],
                 {"a": ("input", [10])})
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert rejected[0]["reason"] == "the port bit is captured by more than one flop in the domain"


def test_m1_first_stage_reaching_an_output_port_is_rejected():
    nl = netlist([ff("s1", 10, 30), ff("s2", 30, 31)], {"a": ("input", [10]), "o": ("output", [30])})
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert rejected and rejected[0]["stage1_cell"] == "s1"


def test_flattened_liberty_flop_maps_to_its_netlist_instance():
    assert cdc.netlist_instance("$flatten\\_2138_.$auto$liberty.cc:246:create_ff$895") == "_2138_"
    assert cdc.netlist_instance("$procdff$12") == "$procdff$12"


def _cdc_row(project, status, section):
    report = project / "cdc.json"
    report.write_text(json.dumps({"async_input_synchronisers": section}))
    row = project / "steps" / convention.CDC_ROW
    row.mkdir(parents=True)
    (row / "result.json").write_text(json.dumps({"status": status, "reports": [str(report)]}))


RECORD = {"port": "spi_sclk", "port_bit_index": 0, "to_domain": "clk", "stage1_cell": "$flatten\\_2138_.$auto$ff$1",
          "stage1_instance": "_2138_", "stage1_d_index": 0, "stage1_label": "sclk_sync[0]",
          "stage2_cells": ["$flatten\\_2139_.$auto$ff$2"], "stage2_instances": ["_2139_"],
          "stage2_labels": ["sclk_sync[1]"], "declaration_sources": SOURCES}

GATES = """module chip_top (clk, rst_n, spi_sclk, q);
 input clk; input rst_n; input spi_sclk; output q;
 gf180mcu_fd_sc_mcu7t5v0__buf_2 input4 (.I(spi_sclk), .Z(net4));
 gf180mcu_fd_sc_mcu7t5v0__dffrnq_2 _2138_ (.CLK(clknet_0_clk), .D(net4), .RN(net2), .Q(\\sclk_sync[0] ));
 gf180mcu_fd_sc_mcu7t5v0__buf_2 hold119 (.I(\\sclk_sync[0] ), .Z(net119));
 gf180mcu_fd_sc_mcu7t5v0__dffrnq_2 _2139_ (.CLK(clknet_0_clk), .D(net119), .RN(net2), .Q(q));
 gf180mcu_fd_sc_mcu7t5v0__clkbuf_4 clkbuf_0_clk (.I(clk), .Z(clknet_0_clk));
 gf180mcu_fd_sc_mcu7t5v0__buf_2 input1 (.I(rst_n), .Z(net2));
endmodule
"""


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


def test_m2_only_the_d_pin_reaching_the_port_is_listed(tmp_path):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [RECORD]})
    selection = convention.bind(convention.qualified_first_stages(tmp_path), GATES, None)
    assert [(r["gls_instance"], r["gls_data_pin"]) for r in selection["records"]] == [("_2138_", "D")]
    names = convention.write_list(selection["records"], "tb", "dut", tmp_path / "list.txt")
    listed = [line for line in (tmp_path / "list.txt").read_text().splitlines() if not line.startswith("#")]
    assert names == ["tb.dut._2138_"] and listed == ["tb.dut._2138_ D"]  # not RN, not CLK, not _2139_


def test_a_record_that_does_not_bind_to_the_simulated_netlist_is_not_exempted(tmp_path):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [{**RECORD, "port": "spi_mosi"}]})
    selection = convention.bind(convention.qualified_first_stages(tmp_path), GATES, None)
    assert selection["records"] == [] and selection["unbound"] and "bound" in selection["reason"]


def test_observation_and_row_disclosure(tmp_path):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [RECORD]})
    selection = convention.bind(convention.qualified_first_stages(tmp_path), GATES, None)
    names = ["tb.dut._2138_"]
    transcript = (
        "TCHK INFO: notifier off for 4 $setup/$hold check(s) in 1 of 1 listed instance(s) from l.txt\n"
        "Timing violation: $setup at 301.5 (module units), interval=0.236 limit=0.291, m.v:9712, "
        "scope=tb.dut._2138_ (notifier off)\n"
        "Timing violation: $recovery at 340.7 (module units), interval=0.05 limit=0.2, m.v:9716, scope=tb.dut._2138_\n")
    row = convention.observe(transcript, selection, names, tmp_path / "l.txt")
    assert row["applied"] and row["first_stage_violations"] == 1 and row["notifier_off_checks"] == 4
    assert row["instances"][0]["data_pin"] == "D"
    metrics, detail = convention.row_disclosure([{"synchroniser_first_stage": row}])
    assert metrics == {"synchroniser_first_stage_relieved_flops": 1, "synchroniser_first_stage_violations": 1}
    assert convention.CONVENTION in detail and "_2138_ D" in detail and "1 timing-check violation" in detail
    twice, _ = convention.row_disclosure([{"synchroniser_first_stage": row},
                                          {"synchroniser_first_stage": {**row, "instances": [
                                              {**row["instances"][0], "instance": "tb2.dut._2138_"}]}}])
    assert twice["synchroniser_first_stage_relieved_flops"] == 1  # one flop across benches
    old = convention.observe("Timing violation: $setup at 1 (module units), interval=0 limit=1, m.v:1, "
                             "scope=tb.dut._2138_\n", selection, names, tmp_path / "l.txt")
    assert old["applied"] is False and "does not support" in old["reason"]
    assert convention.row_disclosure([{"synchroniser_first_stage": old}]) == ({}, "")
