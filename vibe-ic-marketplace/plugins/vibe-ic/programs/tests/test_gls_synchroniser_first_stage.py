"""Convention gls_synchroniser_first_stage: the relieved set is CDC evidence only, D-pin setup/hold only."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import _cdc_netlist as cdc  # noqa: E402
import gls_synchronizer_convention as convention  # noqa: E402

SOURCES = [{"file": "phase1/input/docs/design_description.md", "line": 15}]
CLK, RST = 1, 2


def ff(name, d, q, label=None, clk=CLK, srst=None):
    return cdc.Flop(name, "$adff", clk, 1, [d], [q], arst=RST, srst=srst, label=label or name)


def netlist(flops, ports, cells=None, drivers=None):
    """Flops are also netlist cells, as load() produces them."""
    base = {"clk": ("input", [CLK]), "rst_n": ("input", [RST])}
    cells = dict(cells or {})
    drivers = dict(drivers or {})
    for f in flops:
        cells[f.name] = {"type": "$adff", "connections": {"CLK": [f.clk], "ARST": [RST], "D": f.d, "Q": f.q},
                         "port_directions": {"CLK": "input", "ARST": "input", "D": "input", "Q": "output"}}
        drivers.update({bit: (f.name, "Q") for bit in f.q})
    return cdc.Netlist("top", {**base, **ports}, cells, {}, drivers, flops)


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
    assert rejected[0]["reason"] == "the first stage has a sink other than one second-stage D"


def test_first_stage_feeding_a_buffered_macro_pin_is_rejected():
    cells = {}
    drivers = {}
    # A second reader is still observable beyond the former 64-visit limit.
    for source in range(30, 94):
        name = f"buffer_{source}"
        destination = source + 1
        cells[name] = {"type": "$_BUF_", "connections": {"A": [source], "Y": [destination]},
                       "port_directions": {"A": "input", "Y": "output"}}
        drivers[destination] = (name, "Y")
    cells["monitor"] = {"type": "monitor", "connections": {"sense": [94]},
                        "port_directions": {"sense": "input"}}
    nl = netlist([ff("s1", 10, 30), ff("s2", 30, 200)], {"a": ("input", [10])}, cells, drivers)
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert rejected[0]["reason"] == "the first stage has a sink other than one second-stage D"


@pytest.mark.parametrize("direct_second_stage", [False, True])
def test_incomplete_raw_reader_walk_never_certifies_first_stage(direct_second_stage):
    cells = {}
    drivers = {}
    for destination in range(100, 170):
        name = f"buffer_{destination}"
        cells[name] = {"type": "$_BUF_", "connections": {"A": [30], "Y": [destination]},
                       "port_directions": {"A": "input", "Y": "output"}}
        drivers[destination] = (name, "Y")
    second_d = 30 if direct_second_stage else 100
    nl = netlist([ff("s1", 10, 30), ff("s2", second_d, 200)], {"a": ("input", [10])},
                 cells, drivers)
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert len(rejected) == 1
    assert [f["rule"] for f in cdc.async_input_findings(
        nl, lambda name: name == "a", require_private_stage=True)] == ["ASYNC_INPUT_NO_SYNC"]


def test_m1_first_stage_feeding_two_second_stages_is_rejected():
    nl = netlist([ff("s1", 10, 30), ff("s2a", 30, 31), ff("s2b", 30, 32)], {"a": ("input", [10])})
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert rejected[0]["reason"] == "the first stage has a sink other than one second-stage D"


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


def test_r1_first_stage_used_as_a_synchronous_reset_select_is_rejected():
    # s1 <= a; s2 <= s1; if (s1) cnt <= 0; else cnt <= b;  -- the srst select is not in any data cone
    mux = {"m": {"type": "$mux", "connections": {"A": [50], "B": ["0"], "S": [30], "Y": [51]},
                 "port_directions": {"A": "input", "B": "input", "S": "input", "Y": "output"}}}
    nl = netlist([ff("s1", 10, 30), ff("s2", 30, 31), ff("cnt", 51, 52, srst=30)],
                 {"a": ("input", [10]), "b": ("input", [50])}, mux, {51: ("m", "Y")})
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert rejected[0]["reason"] == "the first stage has a sink other than one second-stage D"


def test_r1_first_stage_gating_a_clock_is_rejected():
    # assign gclk = clk & s1;  -- a clock reached through logic
    gate = {"g": {"type": "$and", "connections": {"A": [30], "B": [CLK], "Y": [60]},
                  "port_directions": {"A": "input", "B": "input", "Y": "output"}}}
    nl = netlist([ff("s1", 10, 30), ff("s2", 30, 31), ff("gf", 61, 62, clk=60)],
                 {"a": ("input", [10]), "d": ("input", [61])}, gate, {60: ("g", "Y")})
    rejected = []
    assert records(nl, {"a": SOURCES}, rejected) == []
    assert rejected[0]["reason"] == "the first stage has a sink other than one second-stage D"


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


@pytest.mark.parametrize("bad", ["NaN", "1", "\"true\"", "false", "null", "{}"])
def test_traversal_requires_json_true(tmp_path, bad):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [RECORD]})
    report = tmp_path / "cdc.json"
    report.write_text(report.read_text().replace('"traversal_complete": true', f'"traversal_complete": {bad}'))
    assert convention.qualified_first_stages(tmp_path)["records"] == []


@pytest.mark.parametrize("first,last", [("FAIL", "PASS"), ("PASS", "FAIL"), ("PASS", "PASS")])
def test_duplicate_status_exempts_nothing(tmp_path, first, last):
    _cdc_row(tmp_path, last, {"traversal_complete": True, "synchronisers": [RECORD]})
    result = tmp_path / "steps" / convention.CDC_ROW / "result.json"
    result.write_text('{"status": ' + json.dumps(first) + ", " + result.read_text()[1:])
    assert convention.qualified_first_stages(tmp_path)["records"] == []


@pytest.mark.parametrize("duplicate", [RECORD, {**RECORD, "port": "different_port"}])
@pytest.mark.parametrize("chip_scope", [{}, {"stage1_data_pin": "D", "stage1_clock_pin": "CLK"}])
def test_duplicate_first_stage_refuses_the_roster(tmp_path, duplicate, chip_scope):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True,
                               "synchronisers": [{**RECORD, **chip_scope}, {**duplicate, **chip_scope}]})
    assert convention.qualified_first_stages(tmp_path)["records"] == []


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


def test_r1_bind_rejects_a_first_stage_that_fans_out_in_the_simulated_netlist(tmp_path):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [RECORD]})
    fanned = GATES.replace("endmodule", " gf180mcu_fd_sc_mcu7t5v0__and2_2 extra (.A1(\\sclk_sync[0] ), .A2(net2), .Z(o2));\nendmodule")
    selection = convention.bind(convention.qualified_first_stages(tmp_path), fanned, None)
    assert selection["records"] == [] and selection["unbound"][0]["gls_data_pin"] is None


CHIP_GATES = """module chip_top (clk, rst_n, spi_sclk, external, q);
 input clk, rst_n, spi_sclk, external;
 output q;
 pad clk_pad (.PAD(clk), .PU(1'b0), .PD(1'b0), .Y(core_clk));
 pad rst_pad (.PAD(rst_n), .PU(1'b0), .PD(1'b0), .Y(core_rst));
 pad data_pad (.PAD(spi_sclk), .PU(1'b0), .PD(data_pull), .Y(core_data));
 tie data_tie (.Y(data_pull));
 buf_cell clkbuf (.I(core_clk), .Z(clock_leaf));
 buf_cell resetbuf (.I(core_rst), .Z(reset_leaf));
 dff _2138_ (.CLK(clock_leaf), .D(core_data), .RN(reset_leaf), .Q(stage1_q));
 buf_cell hold (.I(stage1_q), .Z(stage2_d));
 dff _2139_ (.CLK(clock_leaf), .D(stage2_d), .RN(reset_leaf), .Q(q));
endmodule
"""

TIE_MODEL = "module tie(output Y); assign Y = 1'b0; endmodule\n"
LOAD_MODELS = ("module pad(input PAD, PU, PD, output Y); endmodule\n"
               "module gate(input PAD, PU, PD, output Y); endmodule\n")


@pytest.fixture
def tie_models(tmp_path):
    model = tmp_path / "cells.v"
    model.write_text(TIE_MODEL + LOAD_MODELS + "module antenna(input I); endmodule\n"
                     "module and2(input A, B, output Y); endmodule\n")
    return (model,)


@pytest.mark.parametrize("extra", [
    "",
    "logic_gate reader (.A(stage1_q), .B(core_rst), .Y(extra));",
    "scan_ff successor (.D(core_data), .SI(stage1_q), .CLK(clock_leaf), .Q(extra));",
], ids=["delivered_shape", "second_reader", "scan_successor"])
def test_chip_binding_crosses_tied_cells_and_keeps_q_exclusive(extra, tie_models):
    netlist = CHIP_GATES.replace("endmodule", f" {extra}\nendmodule")
    for pad, literal in (("clk_pad", "clk"), ("rst_pad", "rst_n")):
        netlist = netlist.replace(
            f"{pad} (.PAD({literal}), .PU(1'b0)",
            f"{pad} (.PAD({literal}), .PU({pad}_pull)",
        ).replace("endmodule", f" tie {pad}_tie (.Y({pad}_pull));\nendmodule")
    record = {**RECORD, "stage1_data_pin": "D", "stage1_clock_pin": "CLK"}
    selection = convention.bind({"records": [record]}, netlist, None, tie_models)
    if not extra:
        assert [r["gls_data_pin"] for r in selection["records"]] == ["D"]
    else:
        assert not selection["records"] and len(selection["unbound"]) == 1


def test_chip_binding_matches_literal_and_tied_gate_input(tie_models):
    record = {**RECORD, "stage1_data_pin": "D", "stage1_clock_pin": "CLK"}
    tied = CHIP_GATES.replace("pad data_pad", "gate data_logic")
    literal = tied.replace(".PD(data_pull)", ".PD(1'b0)").replace(" tie data_tie (.Y(data_pull));\n", "")
    for netlist in (tied, literal):
        selection = convention.bind({"records": [record]}, netlist, None, tie_models)
        assert [r["gls_data_pin"] for r in selection["records"]] == ["D"]


@pytest.mark.parametrize("replace, replacement, extra", [
    ("tie data_tie (.Y(data_pull));", "antenna protection (.I(data_pull));",
     "buf_cell load (.I(data_pull), .Z(leaf));"),
    ("external, q);\n input clk, rst_n, spi_sclk, external;",
     "external, data_pull, q);\n input clk, rst_n, spi_sclk, external, data_pull;", ""),
    (".PU(1'b0), .PD(data_pull)", ".PU(data_pull), .PD(data_pull)", ""),
], ids=["antenna_with_three_connections", "module_port", "same_tie_read_by_two_pins"])
def test_chip_binding_does_not_walk_through_non_tie_nets(replace, replacement, extra, tie_models):
    netlist = CHIP_GATES.replace(replace, replacement).replace("endmodule", f" {extra}\nendmodule")
    record = {**RECORD, "stage1_data_pin": "D", "stage1_clock_pin": "CLK"}
    selection = convention.bind({"records": [record]}, netlist, None, tie_models)
    assert not selection["records"] and len(selection["unbound"]) == 1


@pytest.mark.parametrize("fault", [
    "gated_data", "q_reader_on_port", "q_reader_with_antenna_load", "assigned_data_with_antenna_load",
    "q_reader_with_wired_or_output",
])
def test_chip_binding_keeps_the_setup_finding_through_a_multi_input_gate(fault, tie_models):
    if fault == "gated_data":
        netlist = CHIP_GATES.replace(
            "pad data_pad (.PAD(spi_sclk), .PU(1'b0), .PD(data_pull), .Y(core_data));",
            "gate data_logic (.A(spi_sclk), .B(external), .Y(core_data));",
        )
    elif fault == "assigned_data_with_antenna_load":
        netlist = CHIP_GATES.replace(
            "pad data_pad (.PAD(spi_sclk), .PU(1'b0), .PD(data_pull), .Y(core_data));",
            "wire data_pull;\n assign data_pull = external;\n"
            " gate data_logic (.A(spi_sclk), .B(data_pull), .Y(core_data));",
        ).replace("tie data_tie (.Y(data_pull));", "antenna protection (.I(data_pull));")
    else:
        reader = " gate extra_reader (.A(stage1_q), .B(external), .Y(extra));\n"
        if fault == "q_reader_with_antenna_load":
            reader += " antenna protection (.I(extra));\n"
        elif fault == "q_reader_with_wired_or_output":
            reader = (" wor extra;\n and2 extra_reader (.A(stage1_q), .B(external), .Y(extra));\n"
                      " tie other_driver (.Y(extra));\n")
        netlist = CHIP_GATES.replace(".RN(reset_leaf), .Q(stage1_q)", ".RN(q), .Q(stage1_q)").replace(
            "endmodule", reader + "endmodule",
        )
    record = {**RECORD, "stage1_data_pin": "D", "stage1_clock_pin": "CLK"}
    selection = convention.bind({"records": [record]}, netlist, None, tie_models)
    assert not selection["records"] and len(selection["unbound"]) == 1
    finding = "Timing violation: $setup at 10 (module units), interval=0.1 limit=1, test.v:7, scope=tb.dut._2138_"
    observed = convention.observe(finding, selection, [], None)
    assert finding.count(convention.VIOLATION_PREFIX) - observed.get("first_stage_violations", 0) == 1


@pytest.mark.parametrize("model_source", [
    None, "", "module other(output Y); endmodule",
    "module tie(input Y); endmodule",
    "module tie(output Y, input A); endmodule",
    "module tie(output Z); endmodule",
    "module tie(output Y);",
    "module tie(output Y); endmodule\nmodule tie(input Y); endmodule",
], ids=["missing", "empty", "absent_module", "input_pin", "unconnected_input",
        "other_pin", "truncated", "duplicate"])
def test_chip_binding_requires_a_zero_input_driver(tmp_path, model_source):
    path = tmp_path / "cells.v"
    if model_source is not None:
        path.write_text(LOAD_MODELS + "\n" + model_source)
    record = {**RECORD, "stage1_data_pin": "D", "stage1_clock_pin": "CLK"}
    for models in ((), (path,)):
        selection = convention.bind({"records": [record]}, CHIP_GATES, None, models)
        assert not selection["records"] and len(selection["unbound"]) == 1


@pytest.mark.parametrize("model_source", [
    None, "", "NaN", "module other(input PD); endmodule",
    "module pad(output PD); endmodule",
    "module pad(inout PD); endmodule",
    "module pad(input OTHER); endmodule",
    "module pad(input PD);",
    "module pad(input PD); endmodule\nmodule pad(output PD); endmodule",
    "module pad(output PD); endmodule\nmodule pad(input PD); endmodule",
], ids=["missing", "empty", "nan", "foreign_cell", "output", "inout", "other_pin",
        "truncated", "duplicate_input_first", "duplicate_input_last"])
def test_chip_binding_requires_a_model_input_at_the_other_end(tmp_path, model_source):
    tie = tmp_path / "tie.v"
    tie.write_text(TIE_MODEL)
    load = tmp_path / "load.v"
    if model_source is not None:
        load.write_text(model_source)
    record = {**RECORD, "stage1_data_pin": "D", "stage1_clock_pin": "CLK"}
    selection = convention.bind({"records": [record]}, CHIP_GATES, None, (tie, load))
    assert not selection["records"] and len(selection["unbound"]) == 1
    finding = "Timing violation: $setup at 10 (module units), interval=0.1 limit=1, test.v:7, scope=tb.dut._2138_"
    observed = convention.observe(finding, selection, [], None)
    assert finding.count(convention.VIOLATION_PREFIX) - observed.get("first_stage_violations", 0) == 1


def test_observation_and_row_disclosure(tmp_path):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [RECORD]})
    selection = convention.bind(convention.qualified_first_stages(tmp_path), GATES, None)
    names = ["tb.dut._2138_"]
    transcript = (
        f"TCHK INFO: notifier off for 4 $setup/$hold check(s) in 1 of 1 listed instance(s) from {tmp_path / 'l.txt'}\n"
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
    assert "set aside" not in detail
    scan_row = {**row, "instances": [{**row["instances"][0], "cdc_record": {
        **row["instances"][0]["cdc_record"],
        "gls_functional_mode": {"pin": "scan_enable", "value": 0, "set_aside": ["_2138_.SE", "_2139_.SI"]}}}]}
    scan_metrics, scan_detail = convention.row_disclosure([{"synchroniser_first_stage": scan_row},
                                                           {"synchroniser_first_stage": scan_row}])
    assert scan_metrics["synchroniser_first_stage_own_scan_pins_set_aside"] == 1
    assert scan_metrics["synchroniser_first_stage_scan_readers_set_aside"] == 1
    assert "1 own scan-only input pin(s) of the first stages [_2138_.SE]" in scan_detail
    assert "1 scan-only reader pin(s) of their outputs [_2139_.SI]" in scan_detail


def test_only_complete_marked_setup_hold_at_bound_scope_are_excused(tmp_path):
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [RECORD]})
    selection = convention.bind(convention.qualified_first_stages(tmp_path), GATES, None)
    scope = "tb.dut._2138_"
    info = f"TCHK INFO: notifier off for 4 $setup/$hold check(s) in 1 of 1 listed instance(s) from {tmp_path / 'l.txt'}\n"
    prefix = "Timing violation: $hold at 1 (module units), interval=0.1 limit=0.2, cell.v:7, "
    accepted = prefix + f"scope={scope} (notifier off)\n"
    transcript = (
        info + accepted
        + prefix + f"\n scope={scope} (notifier off)\n"
        + prefix + "scope=tb.dut._213 (notifier off)\n"
        + accepted.replace("$hold", "$recovery")
        + prefix + f"scope={scope} " + accepted
    )
    row = convention.observe(transcript, selection, [scope], tmp_path / "l.txt")
    assert transcript.count(convention.VIOLATION_PREFIX) == 6
    assert row["first_stage_violations"] == 3


@pytest.mark.parametrize("checks, applied", [(4, 1), (1, 2)], ids=["short", "inconsistent"])
def test_incomplete_notifier_acknowledgement_keeps_finding(tmp_path, checks, applied):
    names = ["tb.dut.first_a", "tb.dut.first_b"]
    listing = tmp_path / "first_stages.txt"
    transcript = (
        f"TCHK INFO: notifier off for {checks} $setup/$hold check(s) in {applied} "
        f"of 2 listed instance(s) from {listing}\n"
        "Timing violation: $setup at 1 (module units), interval=0 limit=1, "
        "cell.v:7, scope=tb.dut.first_a (notifier off)\n"
    )
    row = convention.observe(transcript, {"records": [{"gls_data_pin": "D"} for _ in names]}, names, listing)
    assert transcript.count(convention.VIOLATION_PREFIX) - row.get("first_stage_violations", 0) == 1


@pytest.mark.parametrize("port, declaration, reader", [
    ("debug", "output debug;", "buf_cell debug_buf (.I(first_q), .Z(debug));"),
    ("first_q", "output first_q;", ""),
    ("debug", "output [3:0] debug;", "buf_cell debug_buf (.I(first_q), .Z(debug[2]));"),
    ("debug", "inout debug;", "buf_cell debug_buf (.I(first_q), .Z(debug));"),
    (r"\debug.port ", r"output \debug.port ;", r"buf_cell debug_buf (.I(first_q), .Z(\debug.port ));"),
    (r"\debug,port ", r"inout wire \debug,port ;", r"buf_cell debug_buf (.I(first_q), .Z(\debug,port ));"),
    (r"\debug.port ", r"output [3:0] \debug.port ;", r"buf_cell debug_buf (.I(first_q), .Z(\debug.port [2]));"),
    (r"\first.q ", r"output \first.q ;", ""),
], ids=["buffered_output", "direct_output", "bus_bit", "inout",
        "escaped_output", "escaped_inout", "escaped_bus_bit", "direct_escaped_output"])
def test_ip_binding_refuses_first_stage_with_a_top_level_reader(port, declaration, reader):
    first_q = port if port.startswith(r"\first") else "first_q"
    netlist = GATES.replace(r"\sclk_sync[0] ", first_q).replace(
        "spi_sclk, q);", f"spi_sclk, q, {port});",
    ).replace("endmodule", f" {declaration}\n {reader}\nendmodule")
    selection = convention.bind({"records": [RECORD]}, netlist, None)
    assert not selection["records"] and len(selection["unbound"]) == 1


def test_input_control_still_traces_through_a_buffer():
    assert convention.feeds_only(GATES, "_2138_", "D", "_2139_")


def test_existing_output_reader_is_preserved_for_dollar_named_alias():
    routed = GATES.replace(r"\sclk_sync[0] ", "first_q").replace(
        "spi_sclk, q);", "spi_sclk, q, first_q$debug);",
    ).replace("endmodule", " wire first_q;\n output first_q$debug;\n assign first_q$debug = first_q;\nendmodule")
    selection = convention.bind({"records": [RECORD]}, routed, None)
    assert not selection["records"] and len(selection["unbound"]) == 1


def test_stale_chip_record_cannot_hide_a_real_output_pad_reader(tie_models, tmp_path):
    model, = tie_models
    model.write_text(model.read_text() + "module output_pad(input A, OE, inout PAD); endmodule\n")
    routed = CHIP_GATES.replace("external, q);", "external, q, debug);").replace(
        ".Q(q)", ".Q(second_q)",
    ).replace(
        "endmodule",
        " output debug;\n"
        " output_pad normal (.A(second_q), .OE(normal_enable), .PAD(q));\n"
        " output_pad debug_pad (.A(second_q), .OE(debug_enable), .PAD(debug));\n"
        " tie normal_tie (.Y(normal_enable));\n"
        " tie debug_tie (.Y(debug_enable));\nendmodule",
    )
    record = {**RECORD, "stage1_data_pin": "D", "stage1_clock_pin": "CLK"}
    _cdc_row(tmp_path, "PASS", {"traversal_complete": True, "synchronisers": [record]})
    selected = convention.qualified_first_stages(tmp_path)
    assert [r["gls_data_pin"] for r in convention.bind(selected, routed, None, tie_models)["records"]] == ["D"]

    changed = routed.replace("debug_pad (.A(second_q)", "debug_pad (.A(stage1_q)")
    bound = convention.bind(selected, changed, None, tie_models)
    list_path = tmp_path / "list.txt"
    names = convention.write_list(bound["records"], "tb", "dut", list_path)
    finding = "Timing violation: $setup at 10 (module units), interval=0.1 limit=1, test.v:7, scope=tb.dut._2138_"
    transcript = finding + " (notifier off)\n" if names else finding + "\n"
    if names:
        transcript += ("TCHK INFO: notifier off for 1 $setup/$hold check(s) in "
                       f"1 of 1 listed instance(s) from {list_path}\n")
    observed = convention.observe(transcript, bound, names, list_path)
    assert transcript.count(convention.VIOLATION_PREFIX) - observed.get("first_stage_violations", 0) == 1
    assert not bound["records"]
