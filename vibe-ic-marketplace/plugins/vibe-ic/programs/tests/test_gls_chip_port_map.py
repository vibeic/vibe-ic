"""CHIP GLS uses the producer's port map and simulates its actual pads."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sdf_gate_sim as sim


def test_declared_map_needs_no_preparation_pad_trace(tmp_path):
    chip = tmp_path / 'work/flow/chip'
    chip.mkdir(parents=True)
    rtl = tmp_path / 'core.v'
    rtl.write_text('module core(input a_i,output y_o);assign y_o=a_i;endmodule\n')
    (chip / 'config.json').write_text(json.dumps({'DESIGN_NAME':'chip', 'VERILOG_FILES':[str(rtl)]}))
    (chip / 'wrapper.v').write_text('module chip(a,y); input a; output y;\n core u_core(.a_i(inner_a),.y_o(inner_y)); endmodule\n')
    (chip / 'preparation.json').write_text(json.dumps({'ports':[
        {'name':'a_i','width':1,'direction':'input'}, {'name':'y_o','width':1,'direction':'output'}],
        'port_map':{'a_i':'a','y_o':'y'}, 'pads':{'broken_old_record':{'port':None}}}))
    routed = 'module chip(a,y); input a;output y; assign y=a; endmodule\n'
    binding = sim.declared_dut_binding(tmp_path, 'core', routed)
    assert binding['port_map'] == {'a_i':'a','y_o':'y'}
    assert binding['input_ports'] == {'a':1}


def test_unmapped_chip_inputs_use_only_documented_levels():
    netlist = 'module chip(a,y,scan_enable,scan_in); input a,scan_enable,scan_in;output y;assign y=a;endmodule\n'
    text = 'module bench; reg a;wire y;\ncore dut (.a(a), .y(y));\nendmodule\n'
    binding = {'dut_module':'chip','port_map':{'a':'a','y':'y'},
               'input_ports':{'a':1,'scan_enable':1,'scan_in':1},
               'functional_values':{'scan_enable':0}}
    bound, info = sim.bind_dut_module(text, 'core', 'dut', netlist, binding)
    assert ".scan_enable(1'b0)" in bound
    assert '.scan_in(flow_unmapped_0)' in bound
    assert 'wire flow_unmapped_0;' in bound
    assert 'assign flow_unmapped_0' not in bound
    assert info['undriven_inputs'] == ['scan_in']


def test_retained_legacy_identity_map_does_not_require_pad_metadata(tmp_path):
    wrapper = tmp_path / 'wrapper.v'
    wrapper.write_text('module chip(a,y);\n core u_core(.a(inner_a),.y(inner_y));\nendmodule\n')
    record = tmp_path / sim.CHIP_TOP_RECORD_REL
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'verdict':'WROTE', 'chip_top_module':'chip',
        'core_module':'core', 'chip_top_verilog':'wrapper.v'}))
    binding = sim.declared_dut_binding(tmp_path, 'core', 'module chip(a,y);input a;output y;endmodule\n')
    assert binding['port_map'] == {'a':'a', 'y':'y'}


def test_retained_alias_without_producer_map_refuses_without_guessing(tmp_path):
    import pytest
    wrapper = tmp_path / 'wrapper.v'
    wrapper.write_text('module chip(a,y);\n core u_core(.a_i(inner_a),.y_o(inner_y));\nendmodule\n')
    record = tmp_path / sim.CHIP_TOP_RECORD_REL
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'verdict':'WROTE', 'chip_top_module':'chip',
        'core_module':'core', 'chip_top_verilog':'wrapper.v'}))
    with pytest.raises(ValueError, match='^state predates port_map; re-run chip preparation$'):
        sim.declared_dut_binding(tmp_path, 'core', 'module chip(a,y);input a;output y;endmodule\n')


def test_owner_requires_repreparation_for_legacy_alias_without_map(tmp_path):
    (tmp_path / 'wrapper.v').write_text(
        'module chip(a,y); input a; output y;\n'
        ' core u_core(.a_i(a),.y_o(y));\nendmodule\n')
    record = tmp_path / sim.CHIP_TOP_RECORD_REL
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'verdict':'WROTE', 'chip_top_module':'chip',
        'core_module':'core', 'chip_top_verilog':'wrapper.v'}))
    import pytest
    with pytest.raises(ValueError, match='^state predates port_map; re-run chip preparation$'):
        sim.declared_dut_binding(tmp_path, 'core',
            'module chip(a,y);input a;output y;endmodule\n')


def test_unmapped_chip_inputs_never_alias_existing_bench_signals(tmp_path):
    import subprocess
    netlist = '''module chip(a,y,scan_in,test_in);
 input a,scan_in,test_in;output y;assign y=a;
 initial begin #1;
   if (scan_in !== 1'bz || test_in !== 1'bz) $fatal(1,"undocumented pin was driven");
   $finish;
 end
endmodule
'''
    text = '''module bench;
 reg a=0;wire y;reg flow_unmapped_0=1;
 core dut (.a(a), .y(y));
endmodule
'''
    binding = {'dut_module':'chip', 'port_map':{'a':'a','y':'y'},
               'input_ports':{'a':1,'scan_in':1,'test_in':1}}
    bound, _ = sim.bind_dut_module(text, 'core', 'dut', netlist, binding)
    source = tmp_path / 'bound.v'
    source.write_text(bound + '\n' + netlist)
    compiled = subprocess.run(['iverilog', '-g2012', '-s','bench','-o',str(tmp_path/'sim'),str(source)],
                              capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    ran = subprocess.run(['vvp',str(tmp_path/'sim')], capture_output=True,text=True)
    assert ran.returncode == 0, ran.stdout + ran.stderr


def test_multiple_scan_chains_do_not_refuse_a_bench_driven_interface(tmp_path):
    (tmp_path / 'wrapper.v').write_text('module chip(a,y,shift_a,shift_b);\n'
        ' core u_core(.a(a),.y(y),.shift_a(shift_a),.shift_b(shift_b));\nendmodule\n')
    record = tmp_path / sim.CHIP_TOP_RECORD_REL
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'verdict':'WROTE', 'chip_top_module':'chip',
        'core_module':'core', 'chip_top_verilog':'wrapper.v'}))
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L20_DFT_SCAN_TOPOLOGY.json').write_text(json.dumps({'fields':{
        'scan_chains':[{'scan_enable':'shift_a','scan_in':'serial_a','scan_out':'out_a'},
                       {'scan_enable':'shift_b','scan_in':'serial_b','scan_out':'out_b'}],
        'test_mode':{'functional_values':{'shift_a':0,'shift_b':1}}}}))
    routed = ('module chip(a,y,shift_a,shift_b); input a,shift_a,shift_b;output y;endmodule\n')
    binding = sim.declared_dut_binding(tmp_path, 'core', routed)
    text = 'module bench; reg a,first,second;wire y;\ncore dut (.a(a),.y(y),.shift_a(first),.shift_b(second));\nendmodule\n'
    bound, _ = sim.bind_dut_module(text, 'core', 'dut', routed, binding)
    assert '.shift_a(first)' in bound and '.shift_b(second)' in bound
    assert binding['functional_values'] == {'shift_a':0,'shift_b':1}


def test_inout_chip_inputs_are_driven_from_nets_without_a_delay():
    """The zero-delay replay bridges inout pads the way the timing arm does: net plus assign, no delay."""
    import shutil, subprocess
    netlist = ('module chip(i_clk,rd,o); inout i_clk; inout [7:0] rd; output o;\n'
               ' tran t0(i_clk, rd[0]); assign o = rd[1]; endmodule\n')
    text = ('`timescale 1ns/1ps\nmodule bench; reg clk = 0; reg [7:0] rdata = 8\'h02; wire o;\n'
            'chip u_dut (.i_clk(clk), .rd(rdata), .o(o));\n'
            'initial begin #1 $display("O=%b", o); $finish; end endmodule\n')
    bridged, wires = sim.bridge_bench_inputs(text, 'chip', 'u_dut', {'i_clk': 1, 'rd': 8}, netlist)
    assert wires == {'i_clk': 'flow_input_0', 'rd': 'flow_input_1'}
    assert 'assign flow_input_0 = clk;' in bridged and 'assign flow_input_1 = rdata;' in bridged
    assert '.i_clk(flow_input_0)' in bridged and '.rd(flow_input_1)' in bridged
    assert '#(' not in bridged.split('chip u_dut')[0]
    if shutil.which('iverilog') and shutil.which('vvp'):
        import tempfile, pathlib
        with tempfile.TemporaryDirectory() as tmp:
            src = pathlib.Path(tmp) / 'a.v'
            src.write_text(bridged + netlist)
            built = subprocess.run(['iverilog', '-g2012', '-s', 'bench', '-o', str(pathlib.Path(tmp) / 'a.vvp'), str(src)],
                                   capture_output=True, text=True)
            assert built.returncode == 0, built.stderr
            ran = subprocess.run(['vvp', str(pathlib.Path(tmp) / 'a.vvp')], capture_output=True, text=True)
            assert 'O=1' in ran.stdout
