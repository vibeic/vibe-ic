from sdf_gate_sim import bind_bench_output_samples as _bind
from gls_native_range_test_support import bind_with_ranges

def bind_bench_output_samples(*args, **kwargs):
    return bind_with_ranges(_bind, *args, port_ranges={"read_data": {"bits": [0, 1]}}, **kwargs)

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
    assert evidence['read_data']['bit_sample_offsets_ns'] == {'0': 20.72, '1': 20.72}
    assert '#1 unrelated = status;' in text
    assert evidence['read_data']['bench_default'] == '1'


def test_no_guess_for_undeclared_or_nonuniform_output():
    text, evidence = bind_bench_output_samples(TB, 'dut', CLOCKS, '')
    assert '#25.899 word = rd;' in text
    text, evidence = bind_bench_output_samples(TB, 'dut', CLOCKS,
        SDC.replace('5.18 -clock', '4 -clock', 1))
    assert evidence['read_data']['bit_sample_offsets_ns'] == {'0': 21.9, '1': 20.72}


def test_time_unit_conversion():
    text, _ = bind_bench_output_samples(TB.replace('1ns/1ps', '1ps/1ps'), 'dut', CLOCKS, SDC)
    assert '#20720 ' in text


def test_uniform_whole_port_keeps_simple_word_capture():
    text, evidence = bind_bench_output_samples(TB, 'dut', CLOCKS,
        'set_output_delay 5.18 -clock core [get_ports {read_data}]')
    assert '#20.72 word = rd;' in text
    assert evidence['read_data']['sample_offset'] == '20.72'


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


def test_unnamed_native_inputs_keep_a_net_for_their_sdf_interconnects():
    from sdf_gate_sim import connect_undriven_inputs
    tb = "module bench;\n chip dut (.data(data), .result(result)); endmodule"
    chip = "module chip(input data, input scan_in, input [2:0] mode, output result); endmodule"
    text, nets = connect_undriven_inputs(tb, 'chip', 'dut', chip)
    assert nets == {'scan_in': 'flow_undriven_0', 'mode': 'flow_undriven_1'}
    assert '.data(data)' in text and '.scan_in(flow_undriven_0)' in text
    assert 'wire [2:0] flow_undriven_1;' in text
    assert 'assign' not in text
    assert connect_undriven_inputs(text, 'chip', 'dut', chip) == (text, {})


def test_undriven_input_connections_leave_positional_and_complete_instances_alone():
    from sdf_gate_sim import connect_undriven_inputs
    chip = "module chip(input data, output result); endmodule"
    for tb in ("module bench;\n chip dut (data, result); endmodule",
               "module bench;\n chip dut (.data(data), .result(result)); endmodule"):
        assert connect_undriven_inputs(tb, 'chip', 'dut', chip) == (tb, {})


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


def test_multiclock_input_arrivals_keep_per_port_units_and_ambiguity():
    from sdf_gate_sim import bench_input_delays
    clocks = {'clocks_s': {'clk': 50e-9, 'aux_clk': 50e-9}, 'unit_s': 1e-9}
    sdc = '''set_input_delay 10 [get_ports {request[0] request[1]}]
set_input_delay 10 [get_ports {clk aux_clk}]
set_input_delay 8 [get_ports {ambiguous[0]}]
set_input_delay 9 [get_ports {ambiguous[1]}]
set_input_delay -1 [get_ports {early}]
'''
    assert bench_input_delays(TB, clocks, sdc) == {'request': '10'}
    assert bench_input_delays(TB.replace('1ns/1ps', '1ps/1ps'), clocks, sdc) == {'request': '10000'}


def test_native_shared_clock_request_uses_declared_input_arrival(tmp_path):
    import json
    import shutil
    import pytest
    from flow_native_adapters import Commands
    from flow_native_verification import gls

    if not all(shutil.which(name) for name in ('iverilog', 'vvp')):
        pytest.skip('Native Icarus is required')
    project, directory = tmp_path / 'project', tmp_path / 'run'
    project.mkdir()
    directory.mkdir()
    model = project / 'model.v'
    model.write_text('''`timescale 1ns/1ps
module clock_cell(input a, output y);
assign y=a;
specify (a=>y)=(0,0); endspecify
endmodule
module bus_cell(input clk,reset_n,a_valid,d_ready,output a_ready,output reg d_valid);
assign a_ready=~d_valid;
always @(posedge clk or negedge reset_n)
  if(!reset_n) d_valid<=0;
  else if(d_valid && d_ready) d_valid<=0;
  else if(a_valid && a_ready) d_valid<=1;
endmodule
''')
    netlist = project / 'netlist.v'
    netlist.write_text('''module unit(input clk,aux_clk,reset_n,a_valid,d_ready,output a_ready,d_valid);
wire core_clk;
clock_cell clock_path(.a(clk),.y(core_clk));
bus_cell adapter(.clk(core_clk),.reset_n(reset_n),.a_valid(a_valid),.d_ready(d_ready),
                 .a_ready(a_ready),.d_valid(d_valid));
endmodule
''')
    sdf = project / 'timing.sdf'
    sdf.write_text('''(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (DIVIDER /) (TIMESCALE 1ns)
(CELL (CELLTYPE "unit") (INSTANCE)
(DELAY (ABSOLUTE (INTERCONNECT clk clock_path/a (4:4:4)))))
(CELL (CELLTYPE "clock_cell") (INSTANCE clock_path)
(DELAY (ABSOLUTE (IOPATH a y (0:0:0) (0:0:0))))))
''')
    sdc = project / 'timing.sdc'
    sdc.write_text('''set_units -time ns
create_clock -period 50 [get_ports clk]
create_clock -period 50 [get_ports aux_clk]
set_input_delay 10 -clock clk [get_ports {reset_n a_valid d_ready}]
''')
    bench = project / 'phase2/stage1/sim/tb_unit.v'
    bench.parent.mkdir(parents=True)
    bench.write_text('''`timescale 1ns/1ps
module tb_unit;
reg clk=0; always #5 clk=~clk;
reg reset_n=0,a_valid=0,d_ready=0; wire a_ready,d_valid; integer stall;
realtime clock_launch;
unit dut(.clk(clk),.aux_clk(clk),.reset_n(reset_n),.a_valid(a_valid),.d_ready(d_ready),
         .a_ready(a_ready),.d_valid(d_valid));
always @(posedge clk) clock_launch=$realtime;
always @(posedge dut.core_clk) begin
  $display("NATIVE_CLOCK_LATENCY_NS %.3f",$realtime-clock_launch);
  if($realtime-clock_launch != 4) $fatal(1,"native clock path delay differs from SDF");
end
initial begin
  #20 reset_n=1; repeat(4) @(posedge clk);
  @(posedge clk); a_valid<=1; d_ready<=1;
  @(posedge clk); stall=0;
  while(!a_ready) begin
    @(posedge clk); stall=stall+1;
    if(stall>5) begin $display("ORACLE_TB_DONE pass=0/1"); $fatal(1,"request not accepted"); end
  end
  a_valid<=0; stall=0;
  while(!d_valid) begin
    @(posedge clk); stall=stall+1;
    if(stall>5) begin $display("ORACLE_TB_DONE pass=0/1"); $fatal(1,"response missed"); end
  end
  $display("ORACLE_TB_DONE pass=1/1"); $finish;
end
endmodule
''')
    originals = {path: path.read_bytes() for path in (model, netlist, sdf, sdc, bench)}
    result = gls(project, directory, {}, Commands(directory),
                 state={'nl': str(netlist), 'sdf': {'nom_tt': str(sdf)}, 'sdc': str(sdc)},
                 config={'DESIGN_NAME': 'unit', 'DEFAULT_CORNER': 'nom_tt',
                         'CELL_VERILOG_MODELS': [str(model)]})
    diagnostic = json.dumps({'result': result, 'native_logs': {
        str(path): path.read_text() for path in directory.rglob('command_*.log')}}, indent=2)
    assert [row['status'] for row in result['native_steps']] == ['PASS'], diagnostic
    assert result['native_steps'][0]['tests'] == 1, diagnostic
    assert result['native_steps'][0]['passed'] == 1, diagnostic
    assert result['native_steps'][0]['input_arrivals'] == {
        'reset_n': '10', 'a_valid': '10', 'd_ready': '10'}, diagnostic
    assert result['metrics']['gls_failures'] == 0, diagnostic
    assert result['metrics']['sdf_delays_applied'] > 0, diagnostic
    assert result['metrics']['sdf_annotation_errors'] == 0, diagnostic
    assert all(path.read_bytes() == body for path, body in originals.items())


def test_an_input_changed_after_an_output_deadline_is_launched_at_the_next_edge(tmp_path):
    """The bench reads at the deadline and only then lowers its request: 20.72 + 1 + 5.18 ns is 1 ns past the next edge."""
    import shutil
    import subprocess

    import pytest
    from sdf_gate_sim import bridge_bench_inputs
    if not shutil.which("iverilog"):
        pytest.skip("iverilog is not installed")
    tb = """`timescale 1ns/1ps
module bench;
 reg clk = 0, cs = 0;
 always #12.95 clk = ~clk;
 chip dut (.clk(clk), .cs(cs));
 initial begin
  @(posedge clk); cs <= #1 1;
  @(posedge clk); #20.72 cs <= #1 0;
  repeat (2) @(posedge clk);
  $finish;
 end
endmodule
"""
    chip = """`timescale 1ns/1ps
module chip(input wire clk, input wire cs);
 realtime edge_at = 0;
 always @(posedge clk) edge_at = $realtime;
 always @(cs) if (edge_at > 0) $display("%b %.2f", cs, $realtime - edge_at);
endmodule
"""
    seen = {}
    for name, clock in (("plain", None), ("sampled", ("clk", "25.9"))):
        text, _ = bridge_bench_inputs(tb, "chip", "dut", {"cs": 1}, chip, {"cs": "5.18"}, sampled_clock=clock)
        (tmp_path / f"{name}.v").write_text(text + chip)
        subprocess.run(["iverilog", "-g2012", "-o", tmp_path / name, tmp_path / f"{name}.v"], check=True)
        out = subprocess.run(["vvp", tmp_path / name], capture_output=True, text=True, check=True).stdout
        seen[name] = [line.split() for line in out.splitlines() if line[:2] in ("0 ", "1 ")]
    assert seen["plain"] == [["1", "6.18"], ["0", "1.00"]]
    assert seen["sampled"] == [["1", "6.18"], ["0", "5.18"]]
