"""Step-75 GLS fills absent declared controls and preserves authored scan loading."""
import json
import shutil

import pytest

from flow_native_adapters import Commands
from flow_native_verification import gls


@pytest.mark.parametrize("inactive", [0, 1])
@pytest.mark.parametrize("mode", ["missing", "preload", "escaped_preload", "wrong", "non_scan"])
def test_native_missing_functional_scan_connection(tmp_path, inactive, mode):
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus required")
    project = tmp_path / "project"
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    scan = mode != "non_scan"
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "test_mode": {"functional_values": {"scan_enable": inactive}} if scan else {}}}))
    model = project / "cells.v"
    model.write_text("`timescale 1ns/1ps\nmodule scan_flop(input C,A,SI,SE,output reg Q=0);\n"
        + (f"always @(posedge C) Q <= (SE == {1-inactive}) ? SI : "
           + ("~A;" if mode == "wrong" else "A;") if scan else
           "always @(posedge C) Q <= A;")
        + "\nspecify (posedge C => (Q +: A))=(0.1,0.1); endspecify endmodule\n")
    netlist = project / "mapped.v"
    netlist.write_text("module unit(input clk,scan_enable,serial_data,a,output q);\n"
        "scan_flop ff(.C(clk),.A(a),.SI(serial_data),.SE(scan_enable),.Q(q)); endmodule\n")
    sdf = project / "timing.sdf"
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (DIVIDER /) (TIMESCALE 1ns)\n'
        '(CELL (CELLTYPE "unit") (INSTANCE) (DELAY (ABSOLUTE\n'
        + ''.join(f'(INTERCONNECT {a} {b} (0.1:0.1:0.1) (0.1:0.1:0.1))\n'
                  for a, b in [('clk','ff/C'),('a','ff/A'),('scan_enable','ff/SE'),
                               ('serial_data','ff/SI'),('ff/Q','q')])
        + ')))\n(CELL (CELLTYPE "scan_flop") (INSTANCE ff) (DELAY (ABSOLUTE\n'
          '(IOPATH (posedge C) Q (0.1:0.1:0.1) (0.1:0.1:0.1))))))\n')
    benches = project / "phase2/stage1/sim"
    benches.mkdir(parents=True)
    bench = benches / "tb_unit.v"
    preload = mode in {"preload", "escaped_preload"}
    connection = ",.scan_enable(scan_enable)" if preload or not scan else ""
    if mode == "escaped_preload":
        connection = ",.\\scan_enable (scan_enable)"
    bench.write_text("`timescale 1ns/1ps\nmodule bench;\n"
        f"reg clk=0, scan_enable={1-inactive}, serial_data=1, a=0; wire q;\n"
        "unit dut(.clk(clk),.serial_data(serial_data),.a(a),.q(q)" + connection + ");\n"
        "initial begin\n"
        + (f'#2; clk=1; #2; clk=0; scan_enable={inactive}; #2;\n'
           'if(q!==1) $fatal(1,"authored scan preload lost");\n' if preload else "")
        + '#2; clk=1; #2; clk=0; #2;\n'
          'if(q!==0) $fatal(1,"functional data was not loaded");\n'
        + f'$display("ORACLE_TB_DONE pass={2 if preload else 1}/{2 if preload else 1}"); $finish; end endmodule\n')
    originals = {p: p.read_bytes() for p in (model, netlist, sdf, bench)}
    directory = tmp_path / "native"
    directory.mkdir()
    result = gls(project, directory, {}, Commands(directory),
        state={"nl": str(netlist), "sdf": {"nom_tt": str(sdf)}},
        config={"DESIGN_NAME": "unit", "CELL_VERILOG_MODELS": [str(model)]})
    (directory / "result.json").write_text(json.dumps(result, indent=2))
    assert result["native_steps"][0]["status"] == ("FAIL" if mode == "wrong" else "PASS"), result
    assert result["metrics"]["sdf_delays_applied"] == 10
    assert result["metrics"]["sdf_annotation_errors"] == 0
    assert all(p.read_bytes() == before for p, before in originals.items())
    if preload:
        injected = (directory / "corner_1/annotated_tb.v").read_text()
        assert connection.lstrip(",") in injected


def test_native_unnamed_scan_in_keeps_its_sdf_interconnect(tmp_path):
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus required")
    project = tmp_path / "project"
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "test_mode": {"functional_values": {"scan_enable": 0}}}}))
    model = project / "cells.v"
    model.write_text("`timescale 1ns/1ps\nmodule scan_flop(input C,A,SI,SE,output reg Q=0);\n"
        "always @(posedge C) Q <= SE ? SI : A;\n"
        "specify (posedge C => (Q +: A))=(0.1,0.1); endspecify endmodule\n")
    netlist = project / "mapped.v"
    netlist.write_text("module unit(input clk,scan_enable,serial_data,a,output q);\n"
        "scan_flop ff(.C(clk),.A(a),.SI(serial_data),.SE(scan_enable),.Q(q)); endmodule\n")
    sdf = project / "timing.sdf"
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (DIVIDER /) (TIMESCALE 1ns)\n'
        '(CELL (CELLTYPE "unit") (INSTANCE) (DELAY (ABSOLUTE\n'
        + ''.join(f'(INTERCONNECT {a} {b} (0.1:0.1:0.1) (0.1:0.1:0.1))\n'
                  for a, b in [('clk','ff/C'),('a','ff/A'),('scan_enable','ff/SE'),
                               ('serial_data','ff/SI'),('ff/Q','q')])
        + ')))\n(CELL (CELLTYPE "scan_flop") (INSTANCE ff) (DELAY (ABSOLUTE\n'
          '(IOPATH (posedge C) Q (0.1:0.1:0.1) (0.1:0.1:0.1))))))\n')
    benches = project / "phase2/stage1/sim"
    benches.mkdir(parents=True)
    (benches / "tb_unit.v").write_text("`timescale 1ns/1ps\nmodule bench;\n"
        "reg clk=0, a=0; wire q;\n"
        "unit dut(.clk(clk),.a(a),.q(q));\n"
        "initial begin #2; clk=1; #2; clk=0; #2;\n"
        'if(q!==0) $fatal(1,"functional data was not loaded");\n'
        '$display("ORACLE_TB_DONE pass=1/1"); $finish; end endmodule\n')
    directory = tmp_path / "native"
    directory.mkdir()
    result = gls(project, directory, {}, Commands(directory),
        state={"nl": str(netlist), "sdf": {"nom_tt": str(sdf)}},
        config={"DESIGN_NAME": "unit", "CELL_VERILOG_MODELS": [str(model)]})
    assert result["native_steps"][0]["status"] == "PASS", result
    assert result["metrics"]["sdf_delays_applied"] == 10
    assert result["metrics"]["sdf_annotation_errors"] == 0
    assert ".serial_data(flow_undriven_0)" in (directory / "corner_1/annotated_tb.v").read_text()
