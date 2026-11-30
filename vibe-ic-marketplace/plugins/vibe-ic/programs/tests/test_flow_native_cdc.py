import json
from pathlib import Path
import shutil

import pytest

from flow_native_adapters import execute


@pytest.mark.parametrize("declared", [True, False])
def test_declared_synchronous_reset_needs_no_intermediate_intent_file(tmp_path, declared):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    rtl = tmp_path / "unit.v"
    rtl.write_text("module unit(input clk,reset_n,d,output reg q); "
                   "always @(posedge clk) if(!reset_n) q<=0; else q<=d; endmodule\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L8.json").write_text(json.dumps({"reset_domains": [
        {"name": "reset_n", "polarity": "active_low", **({"sync": "synchronous"} if declared else {})}]}))
    result = execute(tmp_path, tmp_path / "output", {"adapter": "cdc", "rtl": [str(rtl)], "top": "unit"}, {})
    report = next(Path(p) for p in result["reports"] if p.endswith("cdc.json"))
    actual = json.loads(report.read_text())
    assert result["metrics"]["unresolved_crossings"] == 0
    assert actual["resets"]["unresolved_role_candidates"] == 0


def test_native_asynchronous_reset_cycle_still_fails(tmp_path):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    rtl = tmp_path / "cycle.v"
    rtl.write_text("module cycle(input clk,d,output reg q,r); "
                  "always @(posedge clk or posedge r) if(r) q<=0; else q<=d; "
                  "always @(posedge clk or posedge q) if(q) r<=0; else r<=d; endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {"adapter": "cdc", "rtl": [str(rtl)], "top": "cycle"}, {})
    assert result["metrics"]["unresolved_crossings"] > 0


@pytest.mark.parametrize("fanout", ["private", "output", "extra_register"])
def test_implemented_async_input_requires_private_first_stage(tmp_path, monkeypatch, fanout):
    import sys
    from types import SimpleNamespace

    from flow_native_adapters import Commands

    netlist = tmp_path / "mapped.v"
    netlist.write_text("module unit; endmodule\n")
    liberty = tmp_path / "storage.lib"
    liberty.write_text("library(example) {}\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "top_module": "unit", "top_ports": [
            {"name": "clk", "direction": "input"},
            {"name": "datum", "direction": "input", "timing_class": "asynchronous",
             "timing_class_sources": [{"file": "input/interface.md", "line": 2}]},
            {"name": "out", "direction": "output"},
        ],
    }))

    def dff(d, q):
        return {"type": "$_DFF_P_", "connections": {"C": [2], "D": [d], "Q": [q]},
                "port_directions": {"C": "input", "D": "input", "Q": "output"}}

    ports = {"clk": {"direction": "input", "bits": [2]},
             "datum": {"direction": "input", "bits": [3]},
             "out": {"direction": "output", "bits": [5]}}
    cells = {"first": dff(3, 4), "second": dff(4, 5)}
    if fanout == "output":
        ports["tap"] = {"direction": "output", "bits": [4]}
    elif fanout == "extra_register":
        cells["extra"] = dff(4, 6)
    graph = {"modules": {"unit": {"ports": ports, "cells": cells, "netnames": {}}}}
    output = tmp_path / "run"

    def provide_graph(self, argv):
        name = "graph_raw.json" if Path(argv[-1]).name == "elaborate.ys" else "graph.json"
        (self.directory / name).write_text(json.dumps(graph))
        return SimpleNamespace(returncode=0)

    library = SimpleNamespace(id="library", children=[])
    monkeypatch.setitem(sys.modules, "libparse",
                        SimpleNamespace(LibertyParser=lambda _: SimpleNamespace(ast=library)))
    monkeypatch.setattr(Commands, "run", provide_graph)
    result = execute(tmp_path, output, {"adapter": "implemented_cdc"}, {},
                     state={"nl": str(netlist)}, config={
                         "DESIGN_NAME": "unit", "DEFAULT_CORNER": "typical",
                         "LIB": {"typical": [str(liberty)]},
                     })
    assert result["metrics"].get("new_unexplained_crossings") == int(fanout != "private"), result
    path = next(Path(p) for p in result["reports"] if p.endswith("/cdc.json"))
    report = json.loads(path.read_text())
    assert [row["rule"] for row in report["findings"]] == (
        [] if fanout == "private" else ["ASYNC_INPUT_NO_SYNC"])


@pytest.mark.parametrize("unsafe", [False, True])
def test_native_async_declaration_cannot_bind_output(tmp_path, unsafe):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    rtl = tmp_path / "unit.v"
    sampled = "external_async" if unsafe else "datum"
    rtl.write_text("module unit(input clk,datum,external_async,output reg q); "
                   f"always @(posedge clk) q <= {sampled}; endmodule\n")
    (tmp_path / "input").mkdir()
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "top_module": "unit", "top_ports": [
            {"name": "clk", "direction": "input"},
            {"name": "q", "direction": "input", "timing_class": "asynchronous",
             "timing_class_sources": [{"file": "input/interface.md", "line": 2}]},
        ],
    }))
    result = execute(tmp_path, tmp_path / "output", {"adapter": "cdc", "rtl": [str(rtl)], "top": "unit"}, {})
    assert result["exit_code"] == 0, result
    assert result["metrics"].get("unresolved_crossings") == (1 if unsafe else None), result
    report = next(Path(p) for p in result["reports"] if p.endswith("/cdc.json"))
    findings = json.loads(report.read_text())["findings"]
    assert [row["rule"] for row in findings] == (["ASYNC_INPUT_NO_SYNC"] if unsafe else [])
    assert "declared asynchronous ports absent as inputs from unit: q" in result["detail"]


@pytest.mark.parametrize("fault", [None, "crossing", "reset_cycle", "async_output"])
def test_implemented_cdc_uses_liberty_functions_with_udp_models(tmp_path, fault):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    netlist, liberty, model = [tmp_path / name for name in ("unit.v", "cells.lib", "cells.v")]
    clock = "other_clk" if fault == "crossing" else "clk"
    reset_q, reset_r = ("r", "q") if fault == "reset_cycle" else ("reset_n", "reset_n")
    data = "signal_raw" if fault == "async_output" else "d"
    netlist.write_text(f"module unit(input clk,other_clk,reset_n,{data},output q,r); "
                      f"storage first(.CLK(clk),.RSTN({reset_q}),.D({data}),.Q(q)); "
                      f"storage second(.CLK({clock}),.RSTN({reset_r}),.D(q),.Q(r)); endmodule\n")
    liberty.write_text('library(neutral) { cell(storage) { '
                       'ff(IQ,IQN) { clocked_on: "CLK"; next_state: "D"; clear: "!RSTN"; } '
                       'pin(CLK) { direction: input; clock: true; } '
                       'pin(RSTN) { direction: input; } pin(D) { direction: input; } '
                       'pin(Q) { direction: output; function: "IQ"; } } }\n')
    model.write_text("primitive storage_udp(q,clk,d); output q; reg q; input clk,d; "
                     "table (01) 0 : ? : 0; (01) 1 : ? : 1; endtable endprimitive\n"
                     "module storage(input CLK,RSTN,D,output Q); storage_udp ff(Q,CLK,D); endmodule\n")
    config = {"DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]},
              "CELL_VERILOG_MODELS": [str(model)]}
    result = execute(tmp_path, tmp_path / "output",
                     {"adapter": "implemented_cdc", "rtl": [str(netlist)], "top": "unit"},
                     {}, state={"nl": str(netlist)}, config=config)
    assert result["exit_code"] == 0, result
    report = next(Path(p) for p in result["reports"] if p.endswith("cdc.json"))
    actual = json.loads(report.read_text())
    assert actual["crossings"]["decoded_flops"] == 2
    expected = {None: set(), "crossing": {"CDC_REG_NO_SYNC"},
                "reset_cycle": {"CIRCULAR_RESET_DEPENDENCY"}, "async_output": {"ASYNC_INPUT_NO_SYNC"}}
    assert {finding["rule"] for finding in actual["findings"]} == expected[fault]
    assert (result["metrics"]["new_unexplained_crossings"] > 0) == bool(fault)
    assert result["metrics"]["new_unexplained_crossings"] == result["metrics"]["unresolved_crossings"]


@pytest.mark.parametrize("crossing", [False, True])
def test_implemented_cdc_reads_pad_bus_interfaces_as_native_library(tmp_path, crossing):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    pads, cells, netlist = [tmp_path/name for name in ("pads.lib","cells.lib","mapped.v")]
    pads.write_text('library(pads) { type(mode_bus) { base_type: array; data_type: bit; '
        'bit_width: 2; bit_from: 1; bit_to: 0; downto: true; } '
        'cell(PADBUF) { pin(PAD) {direction: input;} pin(Y) {direction: output; function:"PAD";} '
        'bus(MODE) {bus_type:mode_bus; direction:input;} }}\n')
    cells.write_text('library(neutral) { cell(STORAGE) { '
        'ff(IQ,IQN) {clocked_on:"C"; next_state:"D";} '
        'pin(C) {direction:input; clock:true;} pin(D) {direction:input;} '
        'pin(Q) {direction:output; function:"IQ";} }}\n')
    netlist.write_text('module unit(input clk,other_clk,data,output q); wire internal_clk,stored;\n'
        'PADBUF clock_pad(.PAD(clk),.MODE(2\'b00),.Y(internal_clk));\n'
        'STORAGE source_state(.C(internal_clk),.D(data),.Q(stored));\n'
        f'STORAGE destination_state(.C({"other_clk" if crossing else "internal_clk"}),.D(stored),.Q(q));\n'
        'endmodule\n')
    config = {"DESIGN_NAME":"unit","DEFAULT_CORNER":"typical",
              "LIB":{"typical":[str(cells)]},"PAD_LIBS":{"typical":[str(pads)]}}
    result = execute(tmp_path,tmp_path/"native",{"adapter":"implemented_cdc"},{},
                     state={"nl":str(netlist)},config=config)
    assert (result["metrics"].get("new_unexplained_crossings",-1)>0)==crossing,result
    assert result["metrics"].get("new_unexplained_crossings")==int(crossing),result
    graph_path = next(Path(p) for p in result["reports"] if p.endswith("/graph.json"))
    graph = json.loads(graph_path.read_text())["modules"]["unit"]
    pad = graph["cells"]["clock_pad"]
    assert pad["type"]=="PADBUF"
    assert pad["port_directions"]=={"PAD":"input","Y":"output","MODE":"input"}
    assert pad["connections"]["PAD"]==graph["ports"]["clk"]["bits"]
    assert pad["connections"]["MODE"]==["0","0"]
    cdc = json.loads((graph_path.parent/"cdc.json").read_text())
    assert cdc["crossings"]["decoded_flops"]==2


@pytest.mark.parametrize("lef_key", ["PAD_LEFS", "EXTRA_LEFS"])
@pytest.mark.parametrize("crossing", [False, True])
def test_implemented_cdc_keeps_unmodeled_pad_lef_pins(tmp_path, lef_key, crossing):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    lef, liberty, netlist = [tmp_path/n for n in ("pads.lef", "cells.lib", "mapped.v")]
    lef.write_text('VERSION 5.8 ;\nBUSBITCHARS "[]" ;\nMACRO BUS_SLICE\n CLASS PAD SPACER ;\n'
        + ''.join(f' PIN {pin}\n  DIRECTION {direction} ;\n  USE SIGNAL ;\n END {pin}\n'
                  for pin, direction in [("AMUX_A", "INOUT"), ("AMUX_B", "INOUT"),
                                         ("MODE[0]", "INPUT"), ("MODE[1]", "INPUT"), ("MON", "OUTPUT")])
        + 'END BUS_SLICE\n')
    liberty.write_text('library(neutral) {cell(STORAGE) {ff(IQ,IQN) {clocked_on:"C";next_state:"D";} '
        'pin(C) {direction:input;clock:true;} pin(D) {direction:input;} '
        'pin(Q) {direction:output;function:"IQ";} }}\n')
    netlist.write_text('module unit(input clk,other_clk,d,input [1:0] mode,'
        'inout amux_a,amux_b,output monitor,q);wire stored;\n'
        'BUS_SLICE slice(.AMUX_A(amux_a),.AMUX_B(amux_b),.MODE(mode),.MON(monitor));\n'
        'STORAGE first(.C(clk),.D(d),.Q(stored));\n'
        f'STORAGE second(.C({"other_clk" if crossing else "clk"}),.D(stored),.Q(q));endmodule\n')
    result = execute(tmp_path, tmp_path/"native", {"adapter":"implemented_cdc"}, {},
        state={"nl":str(netlist)}, config={"DESIGN_NAME":"unit", "DEFAULT_CORNER":"typical",
        "LIB":{"typical":[str(liberty)]}, lef_key:[lef.name]})
    assert result["metrics"].get("new_unexplained_crossings") == int(crossing), result
    graph = json.loads(next(Path(p).read_text() for p in result["reports"]
                           if p.endswith("/graph.json")))["modules"]["unit"]
    pad = graph["cells"]["slice"]
    assert pad["type"] == "BUS_SLICE"
    assert pad["port_directions"] == {"AMUX_A":"inout", "AMUX_B":"inout", "MODE":"input", "MON":"output"}
    for pin, port in [("AMUX_A", "amux_a"), ("AMUX_B", "amux_b"), ("MODE", "mode"), ("MON", "monitor")]:
        assert pad["connections"][pin] == graph["ports"][port]["bits"]


@pytest.mark.parametrize("load,timing_class,expected", [
    ("sync_data", "asynchronous", 0),
    ("pad_output", "synchronous", None),
    ("pad_output", "asynchronous", 1),
    ("datum", "asynchronous", 1),
])
def test_native_packaged_cdc_checks_opaque_pad_fanout(tmp_path, load, timing_class, expected):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    from flow_chip_inputs import _publish_chip_l9
    from l_doc_consumer_contract import L9_INTERFACE

    lef, liberty, routed = [tmp_path / name for name in ("pad.lef", "cells.lib", "routed.v")]
    lef.write_text("""VERSION 5.8 ;
MACRO OPAQUE_PAD
 CLASS PAD INPUT ;
 SIZE 1 BY 1 ;
 PIN PAD
  DIRECTION INPUT ;
  USE SIGNAL ;
 END PAD
 PIN Y
  DIRECTION OUTPUT ;
  USE SIGNAL ;
 END Y
END OPAQUE_PAD
""")
    liberty.write_text('library(neutral) { cell(STORAGE) { '
                       'ff(IQ,IQN) { clocked_on:"C"; next_state:"D"; } '
                       'pin(C) { direction:input; clock:true; } pin(D) { direction:input; } '
                       'pin(Q) { direction:output; function:"IQ"; } } }\n')
    routed.write_text('module unit_chip(input clk, datum, sync_data, output q);\n'
                      'wire pad_output;\n'
                      '(* keep *)\n'
                      'OPAQUE_PAD retained_pad(.PAD(datum), .Y(pad_output));\n'
                      f'STORAGE capture(.C(clk), .D({load}), .Q(q));\n'
                      'endmodule\n')
    ports = [{"name": name, "direction": "output" if name == "q" else "input", "width": 1}
             for name in ("clk", "datum", "sync_data", "q")]
    source = [{"file": "input/interface.md", "line": 2}]
    rows = [ports[0], {**ports[1], "timing_class": timing_class, "timing_class_sources": source},
            {**ports[2], "timing_class": "synchronous", "timing_class_sources": source}, ports[3]]
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / L9_INTERFACE).write_text(json.dumps(
        {"top_module": "unit", "top_ports": rows, "ports": rows, "top_module_pins": rows}))
    chip = tmp_path / "work/flow/chip"
    chip.mkdir(parents=True)
    published = _publish_chip_l9(tmp_path, chip, "unit", "unit_chip", ports, ports)
    result = execute(tmp_path, tmp_path / "native", {"adapter": "implemented_cdc"},
                     {"delivery_target": "gds"},
                     state={"nl": str(routed)},
                     config={"DESIGN_NAME": "unit_chip", "DEFAULT_CORNER": "typical",
                             "LIB": {"typical": [str(liberty)]}, "PAD_LEFS": [str(lef)]},
                     chip_l9=published)
    reports = {Path(path).name: Path(path) for path in result["reports"]}
    assert result["exit_code"] == 0, "\n".join(
        path.read_text()[-3000:] for name, path in reports.items() if name.endswith(".log"))
    for name in ("graph_raw.json", "graph.json"):
        cells = json.loads(reports["graph.json"].with_name(name).read_text())["modules"]["unit_chip"]["cells"]
        assert cells["retained_pad"]["type"] == "OPAQUE_PAD"
    cdc = json.loads(reports["cdc.json"].read_text())
    assert cdc["crossings"]["decoded_flops"] == 1
    violations = [finding for finding in cdc["findings"] if finding["rule"] == "ASYNC_INPUT_NO_SYNC"]
    assert [finding["evidence"]["port"] for finding in violations] == (["datum"] if expected == 1 else [])
    if violations:
        assert violations[0]["evidence"]["direct"] == (load == "datum")
    declaration_problem = cdc["async_input_synchronisers"].get("declaration_problem")
    if load == "pad_output":
        assert declaration_problem == "classified inputs reach unexpanded pad models"
    else:
        assert declaration_problem is None
    assert result["metrics"].get("new_unexplained_crossings") == expected, result


@pytest.mark.parametrize("source,physical,pad_role", [
    ("core_rtl", False, None), ("netlist_only", False, None),
    ("explicit", True, None), ("core_rtl", True, "PAD_LIBS"),
    ("core_rtl", True, "EXTRA_LIBS"), ("explicit", False, "UNUSED_PAD_LIBS"),
])
def test_implemented_cdc_uses_native_top_and_empty_physical_cells(tmp_path, source, physical, pad_role):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    if source == "core_rtl":
        rtl = tmp_path / "phase2/stage1/rtl"
        rtl.mkdir(parents=True)
        (rtl / "core.v").write_text("module core(input clk,d,output reg q); always @(posedge clk) q<=d; endmodule\n")
        docs = tmp_path / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "core"}))
    netlist, liberty = tmp_path / "native.v", tmp_path / "cells.lib"
    extra = "physical_only tap();\n" if physical else ""
    used_pad = pad_role in {"PAD_LIBS", "EXTRA_LIBS"}
    clock = "core_clock" if used_pad else "clk"
    pad = "wire core_clock;\npad_input clock_pad(.PAD(clk),.Y(core_clock));\n" if used_pad else ""
    netlist.write_text("module chip_unit(input clk,d,output q);\n" + pad
                      + f"storage first(.CLK({clock}),.D(d),.Q(q));\n" + extra + "endmodule\n")
    liberty.write_text('library(neutral) { cell(storage) { '
                       'ff(IQ,IQN) { clocked_on: "CLK"; next_state: "D"; } '
                       'pin(CLK) { direction: input; clock: true; } '
                       'pin(D) { direction: input; } '
                       'pin(Q) { direction: output; function: "IQ"; } } }\n')
    config = {"DESIGN_NAME": "chip_unit", "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}}
    if pad_role:
        pad_liberty = tmp_path / "pads.lib"
        pad_liberty.write_text('library(pads) { cell(pad_input) { '
                               'pin(PAD) { direction: input; } '
                               'pin(Y) { direction: output; function: "PAD"; } } }\n')
        if not used_pad:
            pad_liberty.write_text('library(pads) { type(bus2) { base_type: array; '
                'data_type: bit; bit_width: 2; bit_from: 1; bit_to: 0; downto: true; } '
                'cell(unused_pad) { bus(PAD) { bus_type: bus2; direction: input; } '
                'pin(Y) { direction: output; function: "PAD[0]"; } } }\n')
        config["EXTRA_LIBS" if pad_role == "EXTRA_LIBS" else "PAD_LIBS"] = (
            {"typical": [str(pad_liberty)]} if pad_role != "EXTRA_LIBS"
                            else [str(pad_liberty)])
    tool = {"adapter": "implemented_cdc"}
    if source == "explicit":
        tool.update(rtl=[str(netlist)], top="chip_unit")
    result = execute(tmp_path, tmp_path / "output", tool, {},
                     state={"nl": str(netlist)}, config=config)
    assert result["exit_code"] == 0, result
    assert result["metrics"]["new_unexplained_crossings"] == 0, result
    report = next(Path(p) for p in result["reports"] if p.endswith("cdc.json"))
    assert json.loads(report.read_text())["crossings"]["decoded_flops"] == 1


@pytest.mark.parametrize("with_lef", [False, True])
def test_implemented_cdc_does_not_stub_connected_unknown_storage(tmp_path, with_lef):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    netlist, liberty = tmp_path / "native.v", tmp_path / "cells.lib"
    netlist.write_text("module chip_unit(input clk,d,output q);\n"
                      "unknown_storage first(.CLK(clk),.D(d),.Q(q));\nendmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME":"chip_unit", "DEFAULT_CORNER":"typical", "LIB":{"typical":[str(liberty)]}}
    if with_lef:
        lef = tmp_path / "storage.lef"
        lef.write_text("MACRO unknown_storage\n CLASS CORE ;\n PIN CLK\n DIRECTION INPUT ;\n END CLK\n"
                       " PIN D\n DIRECTION INPUT ;\n END D\n PIN Q\n DIRECTION OUTPUT ;\n END Q\n"
                       "END unknown_storage\n")
        config["EXTRA_LEFS"] = [str(lef)]
    result = execute(tmp_path, tmp_path / "output",
        {"adapter": "implemented_cdc", "rtl": [str(netlist)], "top": "chip_unit"}, {},
        state={"nl": str(netlist)}, config=config)
    assert result["exit_code"] != 0, result
    assert result["metrics"] == {}, result
    logs = "\n".join(Path(p).read_text() for p in result["reports"] if p.endswith(".log"))
    assert "unknown_storage" in logs and "not part of the design" in logs


@pytest.mark.parametrize("implemented", [False, True])
@pytest.mark.parametrize("kind", ["and", "or", "mux", "cascade", "fork", "unrelated",
                                  "clock_mux", "clock_mux_gated", "clock_mux_fork", "declared_async"])
def test_combinational_clock_gates_preserve_domains(tmp_path, implemented, kind):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    rtl, liberty = tmp_path/"unit.v", tmp_path/"cells.lib"
    gate = {"and":"assign clocked=clk_i & enable;",
            "or":"assign clocked=clk_i | enable;",
            "mux":"assign clocked=enable ? clk_i : 1'b0;",
            "cascade":"wire first=clk_i & enable;assign clocked=first | inhibit;",
            "fork":"assign clocked=clk_i & enable;",
            "unrelated":"assign clocked=other_i;",
            "clock_mux":"assign clocked=enable ? clk_i : other_i;",
            "clock_mux_gated":"wire selected=enable ? clk_i : other_i;assign clocked=selected & inhibit;",
            "clock_mux_fork":"wire selected=enable ? clk_i : other_i;assign clocked=selected & inhibit;",
            "declared_async":"assign clocked=clk_i & enable;"}[kind]
    receive = "sibling" if kind in {"fork", "clock_mux_fork"} else "clk_i"
    sibling = "selected" if kind == "clock_mux_fork" else "clk_i"
    sibling_enable = "enable" if kind == "clock_mux_fork" else "inhibit"
    rtl.write_text("module unit(input clk_i,other_i,enable,inhibit,d,output reg q,r);wire clocked;\n"
        +gate+f"\nwire sibling={sibling} & {sibling_enable};\n"
        "always @(posedge clocked)q<=d;\n"
        f"always @(posedge {receive})r<=q;endmodule\n")
    if kind=="declared_async":
        docs=tmp_path/"phase1/generated_docs";docs.mkdir(parents=True)
        (docs/"L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_groups":[
            {"name":"independent", "clocks":["clk_i","clocked"], "relationship":"asynchronous"}]}))
    liberty.write_text("library(neutral) {}\n")
    config={"DESIGN_NAME":"unit", "DEFAULT_CORNER":"typical", "LIB":{"typical":[str(liberty)]},
            "CLOCK_PORT":["clk_i","other_i"] if kind.startswith("clock_mux") else "clk_i"}
    result=execute(tmp_path,tmp_path/"output",{"adapter":"implemented_cdc" if implemented else "cdc",
        "rtl":[str(rtl)],"top":"unit"},{},state={"nl":str(rtl)},config=config)
    expected=int(kind in {"unrelated","clock_mux","clock_mux_gated","declared_async"})
    assert result["metrics"].get("unresolved_crossings")==expected,result


@pytest.mark.parametrize("kind,unresolved", [
    ("alias", 0), ("latched", 0), ("opposite_phase", 0),
    ("other_latch_clock", 0), ("raw_gate", 0), ("independent", 1),
])
@pytest.mark.parametrize("suffix", [".v", ".sv"])
def test_rtl_cdc_clock_ancestry_uses_native_latch_phase(tmp_path, kind, unresolved, suffix):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    import _cdc_netlist as native
    gate = {
        "alias": "assign clocked=clk_i;",
        "latched": "reg held; always @* if(!clk_i) held=enable_i; assign clocked=clk_i & held;",
        "opposite_phase": "reg held; always @* if(clk_i) held=enable_i; assign clocked=clk_i & held;",
        "other_latch_clock": "reg held; always @* if(!other_i) held=enable_i; assign clocked=clk_i & held;",
        "raw_gate": "assign clocked=clk_i & enable_i;",
        "independent": "assign clocked=other_i;",
    }[kind]
    rtl = tmp_path / ("unit" + suffix)
    if suffix == ".sv":
        gate = gate.replace(" & ", " && ")
    rtl.write_text("module leaf(input clk,d,output reg q); always @(posedge clk) q<=d; endmodule\n"
                   "module unit(input clk_i,other_i,enable_i,d,output q,r); wire clocked; "
                   + gate + " leaf launch(.clk(clocked),.d(d),.q(q)); "
                   "leaf receive(.clk(clk_i),.d(q),.q(r)); endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {
        "adapter": "cdc", "rtl": [str(rtl)], "top": "unit"}, {})
    assert result["exit_code"] == 0, result
    assert result["metrics"]["unresolved_crossings"] == unresolved, result
    graph = next(Path(path) for path in result["reports"] if path.endswith("graph.json"))
    model = native.load(graph, "unit")
    assert len(model.flops) == 2
    if kind == "latched":
        assert native.reg_crossing_findings(model, calibrate=False)
        native._load_latched_clock_gates(model)
        bit = next(f.clk for f in model.flops if f.clk != model.ports["clk_i"][1][0])
        assert model.root(bit) == bit
        assert model.root(bit, clock=True) == model.ports["clk_i"][1][0]
        assert native.reg_crossing_findings(model, calibrate=False) == []


@pytest.mark.parametrize("kind,unresolved", [
    ("integrated", 0), ("opposite_phase", 0), ("other_latch_clock", 0),
    ("raw_gate", 0), ("independent", 1), ("inverted_gate", 0),
])
@pytest.mark.parametrize("suffix", [".v", ".sv"])
def test_implemented_cdc_clock_ancestry_uses_native_library_latch(tmp_path, kind, unresolved, suffix):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    import _cdc_netlist as native
    liberty = tmp_path / "cells.lib"
    liberty.write_text('library(neutral) { '
        'cell(pulse_gate) { clock_gating_integrated_cell: "latch_posedge"; '
        'pin(CK) { direction: input; clock: true; clock_gate_clock_pin: true; } '
        'pin(E) { direction: input; clock_gate_enable_pin: true; } '
        'pin(GCK) { direction: output; clock_gate_out_pin: true; state_function: "CK*held"; } '
        'pin(held) { direction: internal; internal_node: "held"; } } '
        'cell(hold_high) { latch(IQ,IQN) { enable: "CK"; data_in: "D"; } '
        'pin(CK) { direction: input; } pin(D) { direction: input; } '
        'pin(Q) { direction: output; function: "IQ"; } } '
        'cell(hold_low) { latch(IQ,IQN) { enable: "!CK"; data_in: "D"; } '
        'pin(CK) { direction: input; } pin(D) { direction: input; } '
        'pin(Q) { direction: output; function: "IQ"; } } '
        'cell(merge) { pin(A) { direction: input; } pin(B) { direction: input; } '
        'pin(Y) { direction: output; function: "A*B"; } } '
        'cell(invert) { pin(A) { direction: input; } '
        'pin(Y) { direction: output; function: "!A"; } } '
        'cell(storage) { ff(IQ,IQN) { clocked_on: "CK"; next_state: "D"; } '
        'pin(CK) { direction: input; clock: true; } pin(D) { direction: input; } '
        'pin(Q) { direction: output; function: "IQ"; } } }\n')
    gate = {
        "integrated": "pulse_gate gate(.CK(clk_i),.E(enable_i),.GCK(clocked));",
        "opposite_phase": "wire held; hold_high latch(.CK(clk_i),.D(enable_i),.Q(held)); "
                          "merge gate(.A(clk_i),.B(held),.Y(clocked));",
        "other_latch_clock": "wire held; hold_low latch(.CK(other_i),.D(enable_i),.Q(held)); "
                             "merge gate(.A(clk_i),.B(held),.Y(clocked));",
        "raw_gate": "merge gate(.A(clk_i),.B(enable_i),.Y(clocked));",
        "independent": "assign clocked=other_i;",
        "inverted_gate": "wire held,inverted; hold_low latch(.CK(clk_i),.D(enable_i),.Q(held)); "
                         "invert polarity(.A(clk_i),.Y(inverted)); "
                         "merge gate(.A(inverted),.B(held),.Y(clocked));",
    }[kind]
    netlist = tmp_path / ("unit" + suffix)
    netlist.write_text("module unit(input clk_i,other_i,enable_i,d,output q,r); wire clocked; "
        + gate + " storage launch(.CK(clocked),.D(d),.Q(q)); "
        "storage receive(.CK(clk_i),.D(q),.Q(r)); endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {"adapter": "implemented_cdc"}, {},
        state={"nl": str(netlist)}, config={"DESIGN_NAME": "unit", "DEFAULT_CORNER": "typical",
                                           "LIB": {"typical": [str(liberty)]}})
    assert result["exit_code"] == 0, result
    assert result["metrics"]["new_unexplained_crossings"] == unresolved, result
    graph = next(Path(path) for path in result["reports"] if path.endswith("graph.json"))
    model = native.load(graph, "unit")
    assert len(model.flops) == 2
    if kind == "integrated":
        assert {"$_AND_", "$_DLATCH_N_"}.issubset({cell["type"] for cell in model.cells.values()})
        assert native.reg_crossing_findings(model, calibrate=False)
        native._load_latched_clock_gates(model)
        bit = next(f.clk for f in model.flops if f.clk != model.ports["clk_i"][1][0])
        assert model.root(bit) == bit
        assert model.root(bit, clock=True) == model.ports["clk_i"][1][0]
        assert native.reg_crossing_findings(model, calibrate=False) == []


@pytest.mark.parametrize(("source", "detail"), [
    (None, "No such file"),
    ("", "Expecting value"),
    ('{"modules":', "Expecting value"),
    ('{"modules":{"other":{"ports":{},"cells":{},"netnames":{}}}}', "unit"),
    ('{"modules":{"unit":{}}}', "ports"),
    ('{"modules":{"unit":{"ports":{"a":{"direction":"input","bits":[NaN]}},'
     '"cells":{},"netnames":{}}}}', "NaN"),
    ('{"modules":{"unit":{"ports":{},"cells":{"capture":{}},"cells":{},'
     '"netnames":{}}}}', "duplicate member 'cells'"),
])
def test_cdc_loader_refuses_missing_or_invalid_native_graph(tmp_path, source, detail):
    import _cdc_netlist as native

    path = tmp_path / "graph.json"
    if source is not None:
        path.write_text(source)
    with pytest.raises(native.Refusal, match=detail):
        native.load(path, "unit")


def test_cdc_loader_accepts_a_complete_combinational_graph(tmp_path):
    import _cdc_netlist as native

    path = tmp_path / "graph.json"
    path.write_text('{"modules":{"unit":{"ports":{},"cells":{},"netnames":{}}}}')
    assert native.load(path, "unit").flops == []


@pytest.mark.parametrize("l9_case", [
    "current", "current_no_async", "standalone_top_hint", "missing", "empty", "nan", "truncated",
    "duplicate_key", "duplicate_port", "duplicate_interface_field", "not_an_object", "missing_ports",
    "empty_ports", "empty_sources", "short_timing_record", "other_top", "other_interface", "absent_async_port",
])
@pytest.mark.parametrize("synchronised", [False, True])
def test_incomplete_l9_cannot_clear_an_async_capture(tmp_path, monkeypatch, l9_case, synchronised):
    from types import SimpleNamespace

    from flow_native_adapters import Commands, cdc

    if l9_case != "standalone_top_hint":
        (tmp_path / "input").mkdir()
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    data = {"name": "datum", "direction": "input"}
    if l9_case != "current_no_async":
        data.update(timing_class="asynchronous",
                    timing_class_sources=[{"file": "input/docs/interface.md", "line": 4}])
    doc = {"top_module": "unit", "top_ports": [
        {"name": "clk", "direction": "input"},
        data,
        {"name": "external_async", "direction": "input"},
        {"name": "q", "direction": "output"},
    ]}
    if l9_case == "nan":
        data["timing_class_sources"] = [float("nan")]
    elif l9_case == "duplicate_port":
        doc["top_ports"].insert(0, doc["top_ports"][0].copy())
    elif l9_case == "duplicate_interface_field":
        doc["fields"] = {"top_ports": doc["top_ports"]}
    elif l9_case == "not_an_object":
        doc = []
    elif l9_case in {"missing_ports", "standalone_top_hint"}:
        doc = {"top_module": "unit"}
    elif l9_case == "empty_ports":
        doc["top_ports"] = []
    elif l9_case == "empty_sources":
        data["timing_class_sources"] = []
    elif l9_case == "short_timing_record":
        data.pop("timing_class")
    elif l9_case == "other_top":
        doc["top_module"] = "other"
    elif l9_case == "other_interface":
        doc["top_ports"] = [{"name": "other_input", "direction": "input"}]
    elif l9_case == "absent_async_port":
        doc["top_ports"].append({**data, "name": "other_input"})
    raw_l9 = json.dumps(doc)
    if l9_case == "empty":
        raw_l9 = ""
    elif l9_case == "truncated":
        raw_l9 = raw_l9[:-1]
    elif l9_case == "duplicate_key":
        raw_l9 = raw_l9[:-1] + ', "top_ports": []}'
    if l9_case != "missing":
        l9.write_text(raw_l9)

    def dff(d, q):
        return {"type": "$_DFF_P_", "connections": {"C": [2], "D": [d], "Q": [q]},
                "port_directions": {"C": "input", "D": "input", "Q": "output"}}

    graph = {"modules": {"unit": {
        "ports": {"clk": {"direction": "input", "bits": [2]},
                  "datum": {"direction": "input", "bits": [3]},
                  "q": {"direction": "output", "bits": [5]},
                  "external_async": {"direction": "input", "bits": [6]}},
        "cells": {"first": dff(3, 4), "second": dff(4, 5)} if synchronised
                 else {"first": dff(3 if l9_case == "current" else 6, 5)},
        "netnames": {},
    }}}
    directory = tmp_path / "run"
    directory.mkdir()

    def provide_graph(self, argv):
        script = Path(argv[-1]).name
        name = "graph_raw.json" if script == "elaborate.ys" else "graph.json"
        (directory / name).write_text(json.dumps(graph))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(Commands, "run", provide_graph)
    result = cdc(tmp_path, directory, {"adapter": "cdc", "rtl": ["unit.v"], "top": "unit"},
                 Commands(directory))
    observed = result["metrics"].get("unresolved_crossings")
    invalid = l9_case not in {"current", "current_no_async", "standalone_top_hint"}
    expected = (None if invalid else 0) if synchronised else 1
    assert observed == expected, result
    assert ("L9 asynchronous-input declarations incomplete" in result["detail"]) is invalid


@pytest.mark.parametrize("damage", [
    "none", "missing", "empty", "nan", "truncated", "short", "missing_top",
    "duplicate_member", "duplicate_first", "duplicate_last", "wrong_top", "foreign",
    "stale_after_refusal", "stale_width", "short_core_l9", "missing_core_top",
    "short_normalized", "foreign_register", "opaque_pad", "opaque_pad_clock", "opaque_pad_reset",
    "opaque_pad_unknown_direction", "opaque_pad_missing_output", "opaque_pad_inout",
    "opaque_pad_changed_instance", "opaque_pad_raw_load", "opaque_pad_duplicate_output",
    "opaque_pad_empty_output", "opaque_pad_nan_output", "opaque_pad_bad_connection",
    "opaque_pad_short_raw", "opaque_pad_short_both", "opaque_pad_foreign_input",
    "opaque_pad_missing_bus_lane", "opaque_pad_missing_named_bus_lane", "opaque_pad_dead_end_bus",
    "opaque_pad_dead_end", "opaque_pad_dead_end_synchronous", "opaque_pad_dead_end_unclassified",
    "opaque_pad_missing_citation", "opaque_pad_empty_citation", "opaque_pad_nan_citation",
    "opaque_pad_short_citation", "opaque_pad_duplicate_citation",
    "stale_package_copy", "missing_handoff",
    "stale_top_ports_alias", "stale_ports_alias", "stale_top_module_pins_alias",
    "short_timing_record", "empty_timing_sources", "missing_timing_class",
    "unknown_timing_class", "short_timing_source", "async_without_source",
    "duplicate_timing_source", "missing_timing_clock", "nan_timing_clock",
    "unused_input_without_class", "unused_input_bad_record", "output_unused_record",
    "unclassified_through_logic",
])
@pytest.mark.parametrize("unsafe", [False, True])
def test_packaged_cdc_reads_the_published_routed_interface(tmp_path, monkeypatch, damage, unsafe):
    import sys
    from types import SimpleNamespace

    from flow_chip_inputs import _publish_chip_l9
    from flow_native_adapters import Commands
    from l_doc_consumer_contract import L9_INTERFACE

    core_docs = tmp_path / "phase1/generated_docs"
    core_docs.mkdir(parents=True)
    canonical = core_docs / L9_INTERFACE
    chip = tmp_path / "work/flow/chip"
    chip.mkdir(parents=True)
    publication = chip / L9_INTERFACE
    ports = [{"name": name, "direction": direction, "width": 1}
             for name, direction in (("clk", "input"), ("datum", "input"), ("q", "output"))]
    if damage == "opaque_pad_missing_bus_lane":
        ports[1]["width"] = 2
    timing = {**ports[1], "timing_class": "asynchronous",
              "timing_class_sources": [{"file": "input/interface.md", "line": 2}]}
    rows = [ports[0], timing, ports[2]]
    authored = {"top_module": "unit", "top_ports": rows, "ports": rows, "top_module_pins": rows}
    canonical.write_text(json.dumps(authored))
    active = _publish_chip_l9(tmp_path, chip, "unit", "unit_chip", ports, ports)
    assert json.loads(canonical.read_text()) == authored
    published = json.loads(publication.read_text())
    assert active == published and published["top_module"] == "unit_chip"
    assert published["top_ports"][1] == timing

    if damage == "missing":
        canonical.unlink()
    elif damage == "empty":
        canonical.write_text("")
    elif damage == "nan":
        canonical.write_text('{"top_module":NaN}')
    elif damage == "truncated":
        canonical.write_text('{"top_module":')
    elif damage == "duplicate_member":
        canonical.write_text('{"top_module":"unit",' + json.dumps(authored)[1:])
    elif damage == "foreign":
        outside = tmp_path.parent / (tmp_path.name + "-other-project-L9.json")
        outside.write_text(json.dumps(authored))
        canonical.unlink()
        canonical.symlink_to(outside)
    elif damage == "stale_after_refusal":
        canonical.write_text('{"top_module":')
    elif damage == "stale_package_copy":
        published["top_ports"][1] = {**ports[1], "timing_class": "synchronous"}
        publication.write_text(json.dumps(published))
    elif damage == "missing_handoff":
        active = None
    elif damage.endswith("_alias"):
        old = [ports[0], {**ports[1], "timing_class": "synchronous"}, ports[2]]
        authored[damage.removeprefix("stale_").removesuffix("_alias")] = old
        canonical.write_text(json.dumps(authored))
    elif damage in {"missing_core_top", "short_core_l9"}:
        if damage == "missing_core_top":
            authored.pop("top_module")
        else:
            authored["top_ports"] = authored["ports"] = authored["top_module_pins"] = rows[:-1]
        canonical.write_text(json.dumps(authored))
    elif damage in {"short_timing_record", "empty_timing_sources", "missing_timing_class",
                    "unused_input_without_class", "unused_input_bad_record", "output_unused_record",
                    "unclassified_through_logic"}:
        port = published["top_ports"][1]
        if damage == "short_timing_record":
            port.pop("timing_class")
        elif damage == "empty_timing_sources":
            port.update(timing_class="synchronous", timing_class_sources=[])
        elif damage == "unused_input_bad_record":
            port["timing_class_sources"] = []
        elif damage == "output_unused_record":
            published["top_ports"][2].update(timing_class="unused", timing_class_sources=[])
        else:
            port.pop("timing_class")
            port.pop("timing_class_sources")
        active = published
    elif damage in {"unknown_timing_class", "short_timing_source", "async_without_source",
                    "duplicate_timing_source", "missing_timing_clock", "nan_timing_clock"}:
        port = published["top_ports"][1]
        if damage == "async_without_source":
            port["timing_class_sources"] = []
        else:
            port["timing_class"] = "unknown" if damage == "unknown_timing_class" else "synchronous"
            if damage == "short_timing_source":
                port["timing_class_sources"] = [{"file": "input/interface.md"}]
            elif damage == "duplicate_timing_source":
                port["timing_class_sources"] *= 2
            elif damage == "nan_timing_clock":
                port["timing_class_clock"] = float("nan")
        active = published
    elif damage in {"short", "missing_top", "duplicate_first", "duplicate_last", "wrong_top", "stale_width"}:
        if damage == "short":
            published["top_ports"].pop()
        elif damage == "missing_top":
            published.pop("top_module")
        elif damage == "wrong_top":
            published["top_module"] = "another_chip"
        elif damage == "stale_width":
            published["top_ports"][2]["width"] = 2
        else:
            index = 1 if damage == "duplicate_first" else 2
            published["top_ports"].insert(index, {**ports[1], "timing_class": "synchronous"})
        active = published

    broken_source = {"missing", "empty", "nan", "truncated", "duplicate_member", "foreign",
                     "stale_after_refusal", "missing_core_top", "short_core_l9"}
    if damage in broken_source or damage.endswith("_alias"):
        active = _publish_chip_l9(tmp_path, chip, "unit", "unit_chip", ports, ports)
    if damage == "stale_after_refusal":
        assert json.loads(publication.read_text())["top_ports"] == []

    def flop(data, output):
        return {"type": "$_DFF_P_", "connections": {"C": [2], "D": [data], "Q": [output]},
                "port_directions": {"C": "input", "D": "input", "Q": "output"}}

    native_ports = {"clk": {"direction": "input", "bits": [2]},
                    "datum": {"direction": "input", "bits": [3]},
                    "q": {"direction": "output", "bits": [4]}}
    cells = {"capture": flop(3 if unsafe else 2, 4), "other": flop(2, 5)}
    # An independent native violation remains observable when L9 can't be read.
    if unsafe and damage in {"missing", "empty", "nan", "truncated", "duplicate_member",
                            "wrong_top", "foreign", "stale_after_refusal", "missing_handoff"}:
        native_ports["external_async"] = {"direction": "input", "bits": [6]}
        cells["capture"] = flop(6, 4)
    timing_record_cases = {
        "short_timing_record", "empty_timing_sources", "missing_timing_class",
        "unknown_timing_class", "short_timing_source", "duplicate_timing_source",
        "missing_timing_clock", "nan_timing_clock", "unused_input_without_class",
        "unused_input_bad_record", "output_unused_record", "unclassified_through_logic",
    }
    unchanged_zero = {
        "none", "stale_package_copy", "missing_timing_clock", "nan_timing_clock",
        "unused_input_without_class", "unused_input_bad_record", "output_unused_record",
    }
    if damage in timing_record_cases:
        native_ports["event"] = {"direction": "input", "bits": [6]}
        active["top_ports"].append({**timing, "name": "event"})
        cells["capture"] = flop(6 if unsafe else 2, 4)
        if damage == "unclassified_through_logic":
            cells["invert"] = {"type": "$_NOT_", "connections": {"A": [3], "Y": [7]},
                               "port_directions": {"A": "input", "Y": "output"}}
            cells["other"] = flop(7, 5)
        elif damage not in unchanged_zero or damage in {"missing_timing_clock", "nan_timing_clock"}:
            cells["other"] = flop(3, 5)
    if damage == "async_without_source" and not unsafe:
        cells["capture"] = flop(3, 5)
        cells["other"] = flop(5, 4)
    named_nets = {}
    if damage.startswith("opaque_pad"):
        named_nets["pin"] = {"bits": [7]}
        if unsafe:
            native_ports["event"] = {"direction": "input", "bits": [6]}
            active["top_ports"].append({**timing, "name": "event"})
        cells["capture"] = flop(6 if unsafe else "0", 4)
        cells["pad"] = {"type": "opaque_pad", "connections": {"PAD": [3], "Y": [7]},
                        "port_directions": {"PAD": "input", "Y": "output"}}
        pad = cells["pad"]
        if damage == "opaque_pad":
            active["top_ports"][1]["timing_class"] = "synchronous"
            cells["other"] = flop(7, 5)
        elif damage == "opaque_pad_clock":
            cells["other"]["connections"]["C"] = [7]
        elif damage == "opaque_pad_reset":
            cells["other"]["type"] = "$_DFF_PP0_"
            cells["other"]["connections"]["R"] = [7]
            cells["other"]["port_directions"]["R"] = "input"
        elif damage == "opaque_pad_unknown_direction":
            pad["port_directions"].pop("Y")
        elif damage == "opaque_pad_missing_output":
            pad["connections"].pop("Y")
            pad["port_directions"].pop("Y")
        elif damage == "opaque_pad_inout":
            pad["port_directions"]["PAD"] = "inout"
        elif damage == "opaque_pad_empty_output":
            pad["connections"]["Y"] = []
        elif damage == "opaque_pad_bad_connection":
            pad["connections"]["Y"] = ["x"]
        elif damage == "opaque_pad_dead_end_synchronous":
            active["top_ports"][1]["timing_class"] = "synchronous"
        elif damage == "opaque_pad_dead_end_unclassified":
            active["top_ports"][1].pop("timing_class")
            active["top_ports"][1].pop("timing_class_sources")
        elif damage == "opaque_pad_missing_citation":
            active["top_ports"][1].pop("timing_class_sources")
        elif damage == "opaque_pad_empty_citation":
            active["top_ports"][1]["timing_class_sources"] = []
        elif damage == "opaque_pad_nan_citation":
            active["top_ports"][1]["timing_class_sources"] = [{"file": "input/interface.md", "line": float("nan")}]
        elif damage == "opaque_pad_short_citation":
            active["top_ports"][1]["timing_class_sources"] = [{"file": "input/interface.md"}]
        elif damage == "opaque_pad_duplicate_citation":
            active["top_ports"][1]["timing_class_sources"] *= 2
        if damage.startswith("opaque_pad_dead_end"):
            unchanged_zero.add(damage)
        if damage == "opaque_pad_short_raw":
            pad["connections"]["Y2"] = [8]
            pad["port_directions"]["Y2"] = "output"
        if damage == "opaque_pad_foreign_input":
            native_ports["other_input"] = {"direction": "input", "bits": [8]}
            active["top_ports"].append({**timing, "name": "other_input"})
        if damage in {"opaque_pad_missing_bus_lane", "opaque_pad_missing_named_bus_lane", "opaque_pad_dead_end_bus"}:
            named_nets["pin"]["bits"] = [7, 8]
            active["top_ports"][1]["timing_class"] = "synchronous"
            if damage == "opaque_pad_dead_end_bus":
                pad["connections"]["Y"] = [7, 8]
            else:
                cells["other"] = flop(8, 5)
            if damage == "opaque_pad_missing_bus_lane":
                native_ports["datum"]["bits"] = [9, 3]
                named_nets["d"] = {"bits": [8]}

    commands_run = []

    def provide_graph(self, argv):
        commands_run.append(Path(argv[-1]).name)
        raw = Path(argv[-1]).name == "elaborate.ys"
        graph_cells = dict(cells)
        if raw and damage == "opaque_pad_changed_instance":
            graph_cells["foreign_pad"] = graph_cells.pop("pad")
        if raw and damage == "opaque_pad_raw_load":
            graph_cells["other"] = flop(7, 5)
        if raw and damage == "opaque_pad_duplicate_output":
            graph_cells["pad"] = {**cells["pad"], "connections": {"PAD": [3], "Y": [7, 7]}}
        if raw and damage == "opaque_pad_nan_output":
            graph_cells["pad"] = {**cells["pad"], "connections": {"PAD": [3], "Y": [float("nan")]}}
        if raw and damage == "opaque_pad_short_raw":
            graph_cells["pad"] = {**cells["pad"], "connections": {"PAD": [3], "Y": [7]},
                                  "port_directions": {"PAD": "input", "Y": "output"}}
        if raw and damage == "opaque_pad_foreign_input":
            graph_cells["pad"] = {**cells["pad"], "connections": {"PAD": [8], "Y": [7]}}
        if not raw and damage in {"short_normalized", "foreign_register"}:
            removed = graph_cells.pop("other")
            if damage == "foreign_register":
                graph_cells["other_instance"] = removed
        graph = {"modules": {"unit_chip": {"ports": native_ports, "cells": graph_cells, "netnames": named_nets}}}
        (self.directory / ("graph_raw.json" if raw else "graph.json")).write_text(json.dumps(graph))
        return SimpleNamespace(returncode=0)

    pad = SimpleNamespace(id="cell", args=["opaque_pad"], children=[])
    library = SimpleNamespace(id="library", children=[pad])
    monkeypatch.setitem(sys.modules, "libparse",
                        SimpleNamespace(LibertyParser=lambda _: SimpleNamespace(ast=library)))
    monkeypatch.setattr(Commands, "run", provide_graph)
    routed = tmp_path / "routed.v"
    pad_pins = ".PAD(datum), .Y(pin)"
    if damage in {"opaque_pad_short_raw", "opaque_pad_short_both"}:
        pad_pins += ", .Y2(pin2)"
    capture = ""
    if damage == "opaque_pad_missing_bus_lane":
        pad_pins = ".PAD(datum[1]), .Y({d, y})"
        capture = "  storage other (.C(clk), .D(d), .Q(other_q));\n"
    elif damage == "opaque_pad_missing_named_bus_lane":
        capture = "  storage other (.C(clk), .D(pin[1]), .Q(other_q));\n"
    routed.write_text(f"module unit_chip;\n  opaque_pad pad ({pad_pins});\n{capture}endmodule\n")
    liberty = tmp_path / "pads.lib"
    liberty.write_text("library(example) {}\n")
    result = execute(tmp_path, tmp_path / "reports", {"adapter": "implemented_cdc"},
                     {"delivery_target": "gds"}, state={"nl": str(routed)},
                     config={"DESIGN_NAME": "unit_chip", "PAD_LIBS": [str(liberty)]},
                     chip_l9=active)
    assert commands_run == ["elaborate.ys", "normalize.ys"], result
    verdict = result["metrics"].get("new_unexplained_crossings")
    assert verdict == (1 if unsafe else 0 if damage in unchanged_zero else None), result
    sampled = (timing_record_cases - unchanged_zero) | {"async_without_source"}
    if damage in sampled | unchanged_zero:
        report = next(Path(item) for item in result["reports"] if Path(item).name == "cdc.json")
        cdc = json.loads(report.read_text())
        assert cdc["async_input_synchronisers"]["sampled_unclassified"] == (
            ["datum"] if damage in sampled else [])
