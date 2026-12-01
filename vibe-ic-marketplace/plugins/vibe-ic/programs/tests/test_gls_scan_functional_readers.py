"""GLS first-stage binding on a full-scan chip: BASE plus the Step 67 functional-mode overlay.

A reader of a first-stage output is set aside only when Step 67's two Yosys
graphs say so: read in the untied graph, not read with the mode pin at its
documented value. Everything else leaves the record as main's binder left it.
"""
import copy
import json

import pytest

import gls_synchronizer_convention as convention

SOURCES = [{"file": "input/docs/design_description.md", "line": 15}]
DETAIL = "1 clock domain(s). Functional-mode analysis used with scan_enable = 0."

# Three PWM4-shaped chains: the scan chain runs s_a -> s_c -> succ_c and s_b -> succ_b,
# so each first-stage Q also feeds a scan-in pin; s_c is both a scan successor and a first stage.
SCAN = [
    ("sdff", "src", {"CLK": "clk", "D": "x", "SI": "x0", "SE": "scan_enable", "RN": "rst_n", "Q": "r0"}),
    ("sdff", "s_a", {"CLK": "clk", "D": "a", "SI": "r0", "SE": "scan_enable", "RN": "rst_n", "Q": "a1"}),
    ("sdff", "t_a", {"CLK": "clk", "D": "a1", "SI": "x1", "SE": "scan_enable", "RN": "rst_n", "Q": "a2"}),
    ("sdff", "s_c", {"CLK": "clk", "D": "c", "SI": "a1", "SE": "scan_enable", "RN": "rst_n", "Q": "c1"}),
    ("sdff", "t_c", {"CLK": "clk", "D": "c1", "SI": "x2", "SE": "scan_enable", "RN": "rst_n", "Q": "c2"}),
    ("sdff", "succ_c", {"CLK": "clk", "D": "x", "SI": "c1", "SE": "scan_enable", "RN": "rst_n", "Q": "x3"}),
    ("sdff", "s_b", {"CLK": "clk", "D": "b", "SI": "x3", "SE": "scan_enable", "RN": "rst_n", "Q": "b1"}),
    ("sdff", "t_b", {"CLK": "clk", "D": "b1", "SI": "x4", "SE": "scan_enable", "RN": "rst_n", "Q": "b2"}),
    ("sdff", "succ_b", {"CLK": "clk", "D": "x", "SI": "b1", "SE": "scan_enable", "RN": "rst_n", "Q": "q"}),
]
PORTS = [("clk", "input"), ("rst_n", "input"), ("scan_enable", "input"), ("a", "input"),
         ("b", "input"), ("c", "input"), ("x", "input"), ("x0", "input"), ("x1", "input"),
         ("x2", "input"), ("x4", "input"), ("q", "output")]
CHAINS = [("a", "s_a", "t_a"), ("b", "s_b", "t_b"), ("c", "s_c", "t_c")]


def records():
    return [{"port": port, "port_bit_index": 0, "to_domain": "clk",
             "stage1_cell": f"$flatten\\{s}.$auto$ff$1", "stage1_instance": s, "stage1_d_index": 0,
             "stage1_label": f"{s}.Q", "stage2_cells": [f"$flatten\\{t}.$auto$ff$1"],
             "stage2_instances": [t], "stage2_labels": [f"{t}.D"], "declaration_sources": SOURCES,
             "stage1_data_pin": "D", "stage1_clock_pin": "CLK"} for port, s, t in CHAINS]


def verilog(instances, ports=PORTS):
    lines = [f"module chip_top ({', '.join(name for name, _ in ports)});"]
    lines += [f" {direction} {name};" for name, direction in ports]
    lines += [f" {kind} {name} ({', '.join(f'.{p}({n})' for p, n in conns.items())});"
              for kind, name, conns in instances]
    return "\n".join(lines + ["endmodule", ""])


def graph(instances, tied, ports=PORTS, keep_mux=(), extra_readers=()):
    """A Yosys JSON graph of the flattened scan flops (mux D/SI by SE, then a DFF).

    `tied` is the functional-mode graph: SE folded to 0, so each mux is gone
    (except instances in `keep_mux`) and the flop reads D."""
    bits, cells, netnames = {}, {}, {}

    def bit(net):
        if tied and net == "scan_enable":
            return "0"
        return bits.setdefault(net, len(bits) + 2)

    module_ports = {name: {"direction": direction, "bits": [bit(name)]} for name, direction in ports}
    for name, _ in ports:
        netnames[name] = {"bits": [bit(name)]}
    for kind, name, conns in instances:
        cells[name] = {"type": "$scopeinfo", "attributes": {"module": kind},
                       "port_directions": {}, "connections": {}}
        for pin, net in conns.items():
            netnames.setdefault(net, {"bits": [bit(net)]})
            netnames[f"{name}.{pin}"] = {"bits": [bit(net)], "attributes": {"hdlname": f"{name} {pin}"}}
        if kind == "sdff":
            if tied and name not in keep_mux:
                d = bit(conns["D"])
            else:
                d = bit(f"{name}.mux")
                cells[f"$flatten\\{name}.$mux$1"] = {
                    "type": "$_MUX_", "port_directions": {"A": "input", "B": "input", "S": "input", "Y": "output"},
                    "connections": {"A": [bit(conns["D"])], "B": [bit(conns["SI"])], "S": [bit(conns["SE"])],
                                    "Y": [d]}}
            cells[f"$flatten\\{name}.$auto$ff$1"] = {
                "type": "$_DFF_PP0_", "port_directions": {"C": "input", "D": "input", "Q": "output", "R": "input"},
                "connections": {"C": [bit(conns["CLK"])], "D": [d], "Q": [bit(conns["Q"])],
                                "R": [bit(conns["RN"])]}}
        else:  # a two-input gate
            cells[f"$flatten\\{name}.$and$1"] = {
                "type": "$_AND_", "port_directions": {"A": "input", "B": "input", "Y": "output"},
                "connections": {"A": [bit(conns["A1"])], "B": [bit(conns["A2"])], "Y": [bit(conns["Z"])]}}
    for name, net in extra_readers:
        cells[name] = {"type": "$_NOT_", "port_directions": {"A": "input", "Y": "output"},
                       "connections": {"A": [bit(net)], "Y": [bit(name + ".y")]}}
    return {"creator": "unit", "modules": {"chip_top": {
        "attributes": {"top": "00000000000000000000000000000001"},
        "ports": module_ports, "netnames": netnames, "cells": cells}}}


def project(tmp_path, untied, tied, detail=DETAIL, listed=True, recs=None):
    native = tmp_path / "native"
    (native / "functional_mode").mkdir(parents=True)
    raw = native / "graph_raw.json"
    pins = native / "functional_mode" / "graph_functional_pins.json"
    normalized = native / "functional_mode" / "graph.json"
    for path, data in ((raw, untied), (pins, tied)):
        path.write_text(data if isinstance(data, str) else json.dumps(data))
    reduced = graph(SCAN, True)
    module = reduced["modules"]["chip_top"]
    module["netnames"] = {k: v for k, v in module["netnames"].items() if not k.endswith(".Q")}
    normalized.write_text(json.dumps(reduced))
    report = native / "functional_mode" / "cdc.json"
    report.write_text(json.dumps({"async_input_synchronisers": {
        "traversal_complete": True, "netlist": "chip_top.nl.v",
        "synchronisers": records() if recs is None else recs}}))
    row = tmp_path / "steps" / convention.CDC_ROW
    row.mkdir(parents=True)
    reports = [str(native / "command_1.log"), *([str(raw), str(pins)] if listed else []),
               str(normalized), str(report)]
    (row / "result.json").write_text(json.dumps({"status": "PASS", "reports": reports, "detail": detail}))
    return convention.qualified_first_stages(tmp_path)


def summary(selection):
    return ([(r["port"], r["gls_data_pin"], r.get("gls_functional_mode", {}).get("set_aside"))
             for r in selection["records"]], [r["port"] for r in selection["unbound"]])


def bind(selection, instances):
    return convention.bind(selection, verilog(instances), None)


def test_scan_successors_set_aside_three_chains_bind(tmp_path):
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True))
    base = convention._bind_base(selection, verilog(SCAN), None)
    assert [r["port"] for r in base["unbound"]] == ["a", "b", "c"] and not base["records"]
    bound = bind(selection, SCAN)
    assert summary(bound) == ([
        ("a", "D", ["s_a.SE", "s_a.SI", "s_c.SI"]),
        ("b", "D", ["s_b.SE", "s_b.SI", "succ_b.SI"]),
        ("c", "D", ["s_c.SE", "s_c.SI", "succ_c.SI"]),
    ], [])
    mode = bound["records"][0]["gls_functional_mode"]
    assert (mode["pin"], mode["value"]) == ("scan_enable", 0)
    assert mode["untied_graph"].endswith("graph_raw.json")
    assert mode["functional_graph"].endswith("graph_functional_pins.json")
    assert bound["reason"] is None
    # The list file and observer are main's: one line per bound first stage, its D pin.
    names = convention.write_list(bound["records"], "tb", "dut", tmp_path / "list.txt")
    assert names == ["tb.dut.s_a", "tb.dut.s_b", "tb.dut.s_c"]
    assert [line for line in (tmp_path / "list.txt").read_text().splitlines()
            if not line.startswith("#")] == ["tb.dut.s_a D", "tb.dut.s_b D", "tb.dut.s_c D"]


def test_a_real_functional_reader_next_to_the_scan_successor_stays_unbound(tmp_path):
    design = SCAN + [("and2", "user", {"A1": "a1", "A2": "x", "Z": "x5"})]
    ports = PORTS + [("x5", "output")]
    selection = project(tmp_path, graph(design, False, ports), graph(design, True, ports))
    bound = convention.bind(selection, verilog(design, ports), None)
    assert summary(bound)[1] == ["a"]
    assert [r["port"] for r in bound["records"]] == ["b", "c"]


def test_functional_graph_missing_one_reader_cell_does_not_relieve_its_source(tmp_path):
    design = SCAN + [("and2", "user", {"A1": "a1", "A2": "x", "Z": "x5"})]
    ports = PORTS + [("x5", "output")]
    tied = graph(design, True, ports)
    del tied["modules"]["chip_top"]["cells"][r"$flatten\user.$and$1"]
    selection = project(tmp_path, graph(design, False, ports), tied)
    result = convention.bind(selection, verilog(design, ports), None)
    assert summary(result)[1] == ["a"]
    assert [r["port"] for r in result["records"]] == ["b", "c"]


def test_functional_graph_missing_scan_successor_driver_keeps_native_finding(tmp_path):
    tied = graph(SCAN, True)
    del tied["modules"]["chip_top"]["cells"][r"$flatten\succ_b.$auto$ff$1"]
    result = bind(project(tmp_path, graph(SCAN, False), tied), SCAN)
    list_path = tmp_path / "first-stages.txt"
    names = convention.write_list(result["records"], "tb", "dut", list_path)
    finding = (
        "Timing violation: $setup at 1.5 (module units), interval=0.236 limit=0.291, "
        "model.v:1, scope=tb.dut.s_b (notifier off)\n"
    )
    acknowledgement = (
        f"TCHK INFO: notifier off for {4 * len(names)} $setup/$hold check(s) "
        f"in {len(names)} of {len(names)} listed instance(s) from {list_path}\n"
    )
    observed = convention.observe(acknowledgement + finding, result, names, list_path)
    assert finding.count(convention.VIOLATION_PREFIX) - observed["first_stage_violations"] == 1
    assert summary(result)[1] == ["b"]


def test_active_low_scan_uses_the_other_mux_branch(tmp_path):
    untied, tied = graph(SCAN, False), graph(SCAN, True)
    for cell in untied["modules"]["chip_top"]["cells"].values():
        if cell["type"] == "$_MUX_":
            pins = cell["connections"]
            pins["A"], pins["B"] = pins["B"], pins["A"]
    tied_module = tied["modules"]["chip_top"]
    tied_module["ports"]["scan_enable"]["bits"] = ["1"]
    for entry in tied_module["netnames"].values():
        if entry["bits"] == ["0"]:
            entry["bits"] = ["1"]
    selection = project(tmp_path, untied, tied, detail=DETAIL.replace("= 0", "= 1"))
    assert summary(bind(selection, SCAN))[1] == []


def test_a_reader_in_the_simulated_netlist_and_in_neither_graph_stays_unbound(tmp_path):
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True))
    simulated = SCAN + [("and2", "probe", {"A1": "a1", "A2": "x", "Z": "x5"})]
    bound = convention.bind(selection, verilog(simulated, PORTS + [("x5", "output")]), None)
    assert summary(bound)[1] == ["a"]


def test_same_top_graphs_cannot_relieve_a_rewired_scan_reader(tmp_path):
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True))
    simulated = copy.deepcopy(SCAN)
    scan_reader = next(conns for _, name, conns in simulated if name == "s_c")
    scan_reader["SE"] = "x"
    assert summary(bind(selection, simulated)) == (
        [("b", "D", ["s_b.SE", "s_b.SI", "succ_b.SI"])], ["a", "c"],
    )


def test_same_top_graphs_cannot_relieve_a_replaced_scan_reader(tmp_path):
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True))
    simulated = [
        ("sdff_inverted_select" if name == "succ_b" else kind, name, conns)
        for kind, name, conns in SCAN
    ]
    assert summary(bind(selection, simulated))[1] == ["b"]


def test_same_top_graphs_cannot_relieve_a_chain_with_rewired_capture_clock(tmp_path):
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True))
    simulated = copy.deepcopy(SCAN)
    second_stage = next(conns for _, name, conns in simulated if name == "t_b")
    second_stage["CLK"] = "x"
    assert summary(bind(selection, simulated))[1] == ["b"]


def test_a_scan_pin_read_in_both_graphs_stays_unbound(tmp_path):
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True, keep_mux=("succ_b",)))
    assert summary(bind(selection, SCAN))[1] == ["b"]


def test_a_graph_reader_without_an_instance_pin_stays_unbound(tmp_path):
    untied = graph(SCAN, False, extra_readers=[("$not$top", "a1")])
    tied = graph(SCAN, True, extra_readers=[("$not$top", "a1")])
    assert summary(bind(project(tmp_path, untied, tied), SCAN))[1] == ["a"]


def test_reader_sets_that_differ_between_the_graphs_stay_unbound(tmp_path):
    tied = graph(SCAN, True)
    del tied["modules"]["chip_top"]["netnames"]["succ_b.SI"]
    assert summary(bind(project(tmp_path, graph(SCAN, False), tied), SCAN))[1] == ["b"]


def _damaged(kind):
    untied, tied = graph(SCAN, False), graph(SCAN, True)
    text = json.dumps(untied)
    if kind == "truncated":
        return text[:-2], tied
    if kind == "nan":
        return text.replace('"bits": [2]', '"bits": [NaN]', 1), tied
    if kind == "duplicate_keys":
        return text.replace('"cells":', '"cells": {}, "cells":', 1), tied
    if kind == "another_top":
        tied["modules"]["other"] = tied["modules"].pop("chip_top")
        return untied, tied
    if kind == "two_tops":
        tied["modules"]["other"] = copy.deepcopy(tied["modules"]["chip_top"])
        return untied, tied
    if kind == "not_tied":
        return untied, graph(SCAN, False)
    if kind == "empty":
        return "", tied
    raise AssertionError(kind)


@pytest.mark.parametrize("kind", ["missing", "truncated", "nan", "duplicate_keys", "another_top",
                                  "two_tops", "not_tied", "empty"])
def test_damaged_graph_keeps_base(tmp_path, kind):
    untied, tied = _damaged("truncated" if kind == "missing" else kind)
    selection = project(tmp_path, untied, tied)
    if kind == "missing":
        (tmp_path / "native" / "graph_raw.json").unlink()
    result = bind(selection, SCAN)
    assert result == convention._bind_base(selection, verilog(SCAN), None)
    assert not result["records"] and len(result["unbound"]) == 3


@pytest.mark.parametrize("change", ["no_sentence", "not_listed", "two_sentences", "wrong_value"])
def test_overlay_not_adopted_keeps_base(tmp_path, change):
    detail = {"no_sentence": "1 clock domain(s).",
              "two_sentences": DETAIL + " Functional-mode analysis used with other = 1.",
              "wrong_value": DETAIL.replace("= 0", "= 1")}.get(change, DETAIL)
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True), detail=detail,
                        listed=change != "not_listed")
    result = bind(selection, SCAN)
    assert result == convention._bind_base(selection, verilog(SCAN), None)
    assert not result["records"]
    if change in ("no_sentence", "two_sentences"):
        assert "cdc_functional_mode" not in selection


@pytest.mark.parametrize("detail", [None, "", {}, {"mode": 0}, float("nan")])
def test_unusable_mode_detail_keeps_native_finding(tmp_path, detail):
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True), detail=detail)
    assert "cdc_functional_mode" not in selection
    result = bind(selection, SCAN)
    assert not result["records"] and len(result["unbound"]) == 3
    transcript = (
        "Timing violation: $setup at 1.5 (module units), interval=0.236 limit=0.291, "
        "model.v:1, scope=tb.dut.s_b\n"
    )
    observed = convention.observe(transcript, result, [], None)
    assert transcript.count(convention.VIOLATION_PREFIX) - observed.get("first_stage_violations", 0) == 1


NO_SCAN = [
    ("dff", "s_a", {"CLK": "clk", "D": "a", "RN": "rst_n", "Q": "a1"}),
    ("dff", "t_a", {"CLK": "clk", "D": "a1", "RN": "rst_n", "Q": "a2"}),
    ("dff", "s_b", {"CLK": "clk", "D": "b", "RN": "rst_n", "Q": "b1"}),
    ("dff", "t_b", {"CLK": "clk", "D": "b1", "RN": "rst_n", "Q": "q"}),
    ("dff", "s_c", {"CLK": "clk", "D": "c", "RN": "rst_n", "Q": "c1"}),
    ("dff", "t_c", {"CLK": "clk", "D": "c1", "RN": "rst_n", "Q": "c2"}),
]


@pytest.mark.parametrize("route", ["chip", "ip"])
@pytest.mark.parametrize("adopted", [False, True])
def test_no_scan_and_ip_records_equal_main(tmp_path, route, adopted):
    recs = records() if route == "chip" else [
        {k: v for k, v in r.items() if k not in ("stage1_data_pin", "stage1_clock_pin")} for r in records()]
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True), recs=recs,
                        detail=DETAIL if adopted else "1 clock domain(s).")
    plain = {k: v for k, v in selection.items() if k != "cdc_functional_mode"}
    for design in (NO_SCAN, SCAN):
        main = convention._bind_base(plain, verilog(design), None)
        head = bind(selection if adopted else plain, design)
        if design is NO_SCAN or not adopted:
            assert json.dumps({k: v for k, v in head.items() if k != "cdc_functional_mode"},
                              sort_keys=True) == json.dumps(main, sort_keys=True)
    if not adopted:
        assert selection == plain
    assert [r["gls_data_pin"] for r in convention.bind(plain, verilog(NO_SCAN), None)["records"]] == ["D"] * 3


def test_ip_records_on_the_scan_chip_bind_through_the_same_overlay(tmp_path):
    recs = [{k: v for k, v in r.items() if k not in ("stage1_data_pin", "stage1_clock_pin")} for r in records()]
    selection = project(tmp_path, graph(SCAN, False), graph(SCAN, True), recs=recs)
    assert [p for p, *_ in summary(bind(selection, SCAN))[0]] == ["a", "b", "c"]
