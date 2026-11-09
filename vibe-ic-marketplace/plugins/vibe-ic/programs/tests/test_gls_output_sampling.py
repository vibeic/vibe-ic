from sdf_gate_sim import bind_bench_output_samples

TB = '''`timescale 1ns/1ps
module bench;
 chip dut (.clk(clk), .read_data(rd), .status(status));
 task read;
 begin @(posedge clk); #1 word = rd; end
 endtask
 initial begin #1 unrelated = status; end
endmodule
'''
SDC = '''set_output_delay 5.18 -clock [get_clocks core] -add_delay [get_ports {read_data[0]}]
set_output_delay 5.18 -clock [get_clocks core] -add_delay [get_ports {read_data[1]}]
set_clock_uncertainty 0.25 core
'''
CLOCKS = {'clocks_s': {'clk': 25.9e-9}, 'unit_s': 1e-9}


def test_sample_uses_original_output_constraint_not_rtl_hash_delay():
    text, evidence = bind_bench_output_samples(TB, 'dut', CLOCKS, SDC)
    assert '#20.47 word = rd;' in text
    assert '#1 unrelated = status;' in text
    assert evidence['read_data']['bench_default'] == '1'
    assert evidence['read_data']['sample_offset'] == '20.47'


def test_no_guess_for_undeclared_or_nonuniform_output():
    text, evidence = bind_bench_output_samples(TB, 'dut', CLOCKS, '')
    assert text == TB and not evidence
    text, evidence = bind_bench_output_samples(TB, 'dut', CLOCKS,
        SDC.replace('5.18 -clock', '4 -clock', 1))
    assert text == TB and not evidence


def test_time_unit_conversion():
    text, _ = bind_bench_output_samples(TB.replace('1ns/1ps', '1ps/1ps'), 'dut', CLOCKS, SDC)
    assert '#20470 word = rd;' in text


def test_input_arrivals_use_sdc_and_exclude_clock():
    from sdf_gate_sim import bench_input_delays
    sdc = """set_input_delay 5.18 -clock [get_clocks core] -add_delay [get_ports {data[0]}]
set_input_delay 5.18 -clock [get_clocks core] -add_delay [get_ports {data[1]}]
set_input_delay 5.18 -clock [get_clocks core] -add_delay [get_ports {clk}]
"""
    assert bench_input_delays(TB, CLOCKS, sdc) == {'data': '5.18'}
    assert bench_input_delays(TB.replace('1ns/1ps', '1ps/1ps'), CLOCKS, sdc) == {'data': '5180'}
    assert bench_input_delays(TB, CLOCKS, sdc.replace('5.18', '4', 1)) == {}


def test_boundary_delay_is_on_driver_not_native_model():
    from sdf_gate_sim import bridge_bench_inputs
    tb = "module bench;\n chip dut (.data(data), .clk(clk));\n endmodule"
    chip = "module chip(inout wire [1:0] data, inout wire clk); endmodule"
    text, _ = bridge_bench_inputs(tb, 'chip', 'dut', {'data': 2, 'clk': 1}, chip,
                                 {'data': '5.18'})
    assert 'assign #(5.18) flow_input_0 = data;' in text
    assert 'assign flow_input_1 = clk;' in text


def test_sdc_arrivals_are_applied_to_regular_macro_inputs_not_only_pad_inouts():
    from sdf_gate_sim import bridge_bench_inputs
    tb = "module bench;\n chip dut (.data(data), .clk(clk), .result(result)); endmodule"
    chip = "module chip(input wire [1:0] data, input wire clk, output wire result); endmodule"
    text, bridges = bridge_bench_inputs(tb, 'chip', 'dut', {'data': 2}, chip, {'data': '2'})
    assert bridges == {'data': 'flow_input_0'}
    assert 'assign #(2) flow_input_0 = data;' in text
    assert '.clk(clk)' in text
    assert '.result(result)' in text


def test_unused_output_connections_preserve_all_native_sdf_endpoints():
    from sdf_gate_sim import connect_unobserved_outputs
    tb = "module bench;\n chip dut (.data(data), .result(result), .unused()); endmodule"
    chip = "module chip(input data, output result, output unused, output [2:0] absent); endmodule"
    text, sinks = connect_unobserved_outputs(tb, 'chip', 'dut', chip)
    assert sinks == {'unused': 'flow_unobserved_0', 'absent': 'flow_unobserved_1'}
    assert '.result(result)' in text
    assert '.unused(flow_unobserved_0)' in text
    assert '.absent(flow_unobserved_1)' in text
    assert 'wire [2:0] flow_unobserved_1;' in text
    assert connect_unobserved_outputs(text, 'chip', 'dut', chip) == (text, {})


def test_unused_output_connections_do_not_mix_named_and_positional_syntax():
    from sdf_gate_sim import connect_unobserved_outputs
    tb = "module bench;\n chip dut (data, result); endmodule"
    chip = "module chip(input data, output result); endmodule"
    assert connect_unobserved_outputs(tb, 'chip', 'dut', chip) == (tb, {})


def test_boundary_adapters_preserve_escaped_native_port_connections():
    from sdf_gate_sim import bridge_bench_inputs, connect_unobserved_outputs
    tb = r"module bench;" + "\n" + r" chip dut (.\data (data), .\result (result)); endmodule"
    chip = "module chip(input data, output result); endmodule"
    text, sinks = connect_unobserved_outputs(tb, 'chip', 'dut', chip)
    assert text == tb and sinks == {}
    text, inputs = bridge_bench_inputs(tb, 'chip', 'dut', {'data': 1}, chip, {'data': '2'})
    assert inputs == {'data': 'flow_input_0'}
    assert r'.\data (flow_input_0)' in text
    assert r'.\result (result)' in text
