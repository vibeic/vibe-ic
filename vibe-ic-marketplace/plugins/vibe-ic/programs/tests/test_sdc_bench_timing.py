"""External receiver deadlines are the same for RTL and routed simulation."""
import json
import pytest
import arith_oracle_tb_gen as arith


def test_generated_observation_samples_at_sdc_output_deadline(tmp_path):
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'fields': {'clocks': [
        {'name': 'clk', 'period_ns': 24}]}}))
    sdc = tmp_path / 'input/constraints/interface.sdc'
    sdc.parent.mkdir(parents=True)
    sdc.write_text('''set_units -time ns
create_clock -period 24 -name core [get_ports clk]
set_output_delay -max 4.8 -clock core [get_ports result]
''')
    spec = {'top': 'unit', 'clk': 'clk', 'serial_out': 'result'}
    observation, reason = arith.arithmetic_observation(tmp_path, spec)
    assert not reason
    assert observation['sample_offset_ns'] == 19.2


def test_missing_output_delay_samples_one_tick_before_capture_edge(tmp_path):
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'fields': {'clocks': [
        {'name': 'clk', 'period_ns': 24}]}}))
    observation, reason = arith.arithmetic_observation(tmp_path,
        {'top': 'unit', 'clk': 'clk', 'serial_out': 'result'})
    assert not reason
    assert observation['sample_offset_ns'] == 23.999


@pytest.mark.parametrize('input_schedule', ['sdc', 'nonuniform', 'unconstrained'])
@pytest.mark.parametrize('simulator', ['icarus', 'verilator'])
@pytest.mark.parametrize('mode,passes', [('timely', True), ('wrong', False),
                                        ('one_cycle_late', False), ('past_budget', False)])
def test_native_generated_bench_keeps_external_receiver_deadline(tmp_path, mode, passes, simulator, input_schedule):
    import shutil
    import subprocess
    if not shutil.which('iverilog' if simulator == 'icarus' else 'verilator'):
        pytest.skip('Icarus required')
    ports = [{'name': 'clk', 'dir': 'input'}, {'name': 'rst', 'dir': 'input'},
             {'name': 'operand', 'dir': 'input', 'numeric_width': 4},
             {'name': 'b', 'dir': 'input'}, {'name': 'p', 'dir': 'output'}]
    spec = {'top': 'unit', 'width': 4, 'parallel': 'operand', 'serial_in': 'b',
            'serial_out': 'p', 'clk': 'clk', 'rst': 'rst', 'reset_active_low': False,
            'ports': ports, 'operator': '*', 'signed': False}
    plan = {'spec': spec, 'framing': {'settled_latency': 0, 'transaction_rearm': 'clocked_reset',
            'rearm_reset_cycles': 2, 'bit_order': 'LSB'}, 'pairs': [[1, 15], [1, 10]],
            'scenario': 'random_transactions', 'observation': {'top': 'unit',
            'clock_period_ns': 24, 'sample_offset_ns': 23.999 if input_schedule == 'unconstrained' else 19.2,
            'input_delays_ns': {} if input_schedule == 'unconstrained' else {'rst': 4.8, 'operand': 2 if input_schedule == 'nonuniform' else 4.8, 'b': 4.8}}}
    tb = tmp_path / 'bench.sv'
    tb.write_text(arith.emit_arithmetic_scenario_module('bench', plan))
    expr = '~core_p' if mode == 'wrong' else 'prior' if mode == 'one_cycle_late' else 'core_p'
    delay = (24 if input_schedule == 'unconstrained' else 20) if mode == 'past_budget' else 6.6
    rtl = tmp_path / 'unit.sv'
    rtl.write_text(f'''`timescale 1ns/1ps
module unit(input clk,rst,input [3:0] operand,input b,output p);
reg core_p=0,prior=0; reg [4:0] acc=0; reg [4:0] sum;
always @(posedge clk or posedge rst) begin
 if(rst) begin acc<=0;core_p<=0;prior<=0;end
 else begin sum=acc+(b?operand:0); core_p<=sum[0];acc<=sum>>1;prior<=core_p;end
end
always @(operand) if({int(input_schedule != 'unconstrained')} && $realtime>24 &&
 (($realtime-12)-24*$floor(($realtime-12)/24) < {1.999 if input_schedule == 'nonuniform' else 4.799} || ($realtime-12)-24*$floor(($realtime-12)/24) > {2.001 if input_schedule == 'nonuniform' else 4.801}))
 $fatal(1,"parallel input arrival differs from SDC");
always @(b or rst) if({int(input_schedule != 'unconstrained')} && $realtime>24 &&
 (($realtime-12)-24*$floor(($realtime-12)/24) < 4.799 || ($realtime-12)-24*$floor(($realtime-12)/24) > 4.801))
 $fatal(1,"serial/reset input arrival differs from SDC");
assign #({delay}) p={expr};
endmodule
''')
    if simulator == 'icarus':
        command = ['iverilog', '-g2012', '-s', 'bench', '-o', str(tmp_path / 'sim'), str(tb), str(rtl)]
        executable = ['vvp', str(tmp_path / 'sim')]
    else:
        command = ['verilator', '--binary', '--timing', '-Wno-fatal', '--top-module', 'bench',
                   '--Mdir', str(tmp_path / 'build'), str(tb), str(rtl)]
        executable = [str(tmp_path / 'build/Vbench')]
    compiled = subprocess.run(command, capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stderr
    run = subprocess.run(executable, capture_output=True, text=True)
    assert (run.returncode == 0) == passes, run.stdout + run.stderr


def test_vector_output_uses_each_bit_deadline_and_its_own_clock():
    import sdc_constraints
    text = """set_units -time ns
create_clock -name fast -period 24 [get_ports clk]
create_clock -name slow -period 40 [get_ports other]
set_output_delay -max 4 -clock fast [get_ports {result[0]}]
set_output_delay 6 -max -clock fast [get_ports {result[1]}]
set_output_delay -min 1 -clock fast [get_ports {result[0] result[1]}]
set_output_delay -max 18 -clock slow [get_ports unrelated]
"""
    timing = sdc_constraints.bench_output_deadline(text, 'result', 'clk', 24)
    assert timing['bit_sample_offsets_ns'] == {'0': 20, '1': 18}
    assert timing['sample_offset_ns'] == min(timing['bit_sample_offsets_ns'].values())


@pytest.mark.parametrize('line,expected', [
    ('set_output_delay -clock core 4.8 [get_ports result]', 19.2),
    ('set_output_delay 4.8 -clock core [get_ports {result[0]}]', 19.2)])
def test_option_order_and_indexed_output(line, expected):
    import sdc_constraints
    sdc = 'create_clock -name core -period 24 [get_ports clk]\n' + line
    assert sdc_constraints.bench_output_deadline(sdc, 'result[0]' if 'result[0]' in line else 'result', 'clk', 24)['sample_offset_ns'] == expected


def test_explicit_receiver_edge_controls_the_sample_deadline():
    import sdc_constraints
    sdc = 'create_clock -name core -period 24 [get_ports clk]\nset_output_delay 4.8 -clock core -clock_fall [get_ports result]'
    assert sdc_constraints.bench_output_deadline(sdc, 'result', 'clk', 24)['sample_offset_ns'] == 7.2


@pytest.mark.parametrize('waveform,expected', [('2 17', 10.2), ('0 16', 11.2), ('2.2 10.1', 3.1), ('17 2', 4.2)])
def test_literal_capture_waveform_uses_its_falling_phase(waveform, expected):
    import sdc_constraints
    sdc = f'create_clock -name core -period 24 -waveform {{{waveform}}} [get_ports clk]\nset_output_delay -clock core -clock_fall 4.8 [get_ports result]'
    assert sdc_constraints.bench_output_deadline(sdc, 'result', 'clk', 24)['sample_offset_ns'] == expected


def test_mixed_receiver_edges_keep_each_bit_deadline():
    import sdc_constraints
    sdc = 'create_clock -name core -period 24 [get_ports clk]\nset_output_delay 4.8 -clock core [get_ports {result[0]}]\nset_output_delay 4.8 -clock core -clock_fall [get_ports {result[1]}]'
    assert sdc_constraints.bench_output_deadline(sdc, 'result', 'clk', 24)['bit_sample_offsets_ns'] == {'0': 19.2, '1': 7.2}


def test_unreadable_explicit_capture_waveform_is_not_a_default():
    import sdc_constraints
    sdc = 'create_clock -name core -period 24 -waveform {0 [expr 12]} [get_ports clk]\nset_output_delay 4.8 -clock core -clock_fall [get_ports result]'
    with pytest.raises(ValueError, match='literal'):
        sdc_constraints.bench_output_deadline(sdc, 'result', 'clk', 24)
