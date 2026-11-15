"""Zero external arrival is an NBA at launch, not a later time offset."""
import json
import shutil
import subprocess

import pytest
import arith_oracle_tb_gen as arith


@pytest.mark.parametrize('shape', ['zero', 'mixed'])
@pytest.mark.parametrize('simulator', ['icarus', 'verilator'])
@pytest.mark.parametrize('mode', ['good', 'wrong', 'one_cycle_late', 'past_budget'])
def test_zero_arrival_generated_rtl_uses_same_timestep_nba(tmp_path, simulator, mode, shape, module_name="bench"):
    if not shutil.which('iverilog' if simulator == 'icarus' else 'verilator'):
        pytest.skip('native simulator required')
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L9_INTEGRATION_SPEC.json').write_text(json.dumps({
        'fields': {'clocks': [{'name': 'clk', 'period_ns': 24}]}}))
    folder = tmp_path / 'input/constraints'
    folder.mkdir(parents=True)
    (folder / 'interface.sdc').write_text('''set_units -time ns
create_clock -name core -period 24 [get_ports clk]
set_input_delay 0 -clock core [get_ports {operand[0] operand[1] operand[2] b rst}]
set_output_delay 23 -max -clock core [get_ports p]
''')
    if shape == 'mixed':
        sdc = folder / 'interface.sdc'
        sdc.write_text(sdc.read_text().replace(' b rst}', ' rst}')
            + 'set_input_delay 2 -clock core [get_ports {b}]\n')
    spec = {'top': 'unit', 'width': 3, 'parallel': 'operand', 'serial_in': 'b',
            'serial_out': 'p', 'clk': 'clk', 'rst': 'rst', 'reset_active_low': False,
            'operator': '*', 'signed': False, 'ports': [
                {'name': n, 'dir': 'output' if n == 'p' else 'input',
                 'numeric_width': 3 if n == 'operand' else 1}
                for n in ['clk', 'rst', 'operand', 'b', 'p']]}
    observation, reason = arith.arithmetic_observation(tmp_path, spec)
    assert observation is not None, reason
    assert observation['sample_offset_ns'] == 1
    assert set(observation['input_delays_ns'].values()) == ({0, 2} if shape == 'mixed' else {0})
    plan = {'spec': spec, 'framing': {'settled_latency': 0,
            'transaction_rearm': 'clocked_reset', 'rearm_reset_cycles': 2,
            'bit_order': 'LSB'}, 'pairs': [[1, 7], [3, 5], [6, 2]],
            'scenario': 'random_transactions', 'observation': observation}
    plan['case'] = module_name
    if mode == 'good':
        plan['populations'] = [
            {'scenario': 'operand_boundaries', 'first_vector': 0, 'vectors': 1},
            {'scenario': 'consecutive_transactions', 'first_vector': 1, 'vectors': 2}]
    bench = tmp_path / 'bench.sv'
    bench.write_text(arith.emit_arithmetic_scenario_module(module_name, plan))
    value = '~core_p' if mode == 'wrong' else 'previous' if mode == 'one_cycle_late' else 'core_p'
    delay = 1.1 if mode == 'past_budget' else 0.25
    rtl = tmp_path / 'unit.sv'
    rtl.write_text(f'''`timescale 1ns/1ps
module unit(input clk,rst,input [2:0] operand,input b,output p);
reg core_p=0,previous=0; reg [3:0] acc=0,sum;
realtime launch_edge=0; reg captured_b=0,last_b=0;
always @(posedge clk) begin launch_edge=$realtime; captured_b=b; end
always @(b) begin
 if($realtime>24) begin
  if($realtime != launch_edge+{2 if shape == "mixed" else 0}) $fatal(1,"input arrival differs from exact SDC time");
  if(captured_b !== last_b) $fatal(1,"input changed before active-edge capture");
 end
 last_b=b;
end
always @(operand or rst) if($realtime>24 && $realtime != launch_edge)
 $fatal(1,"zero input arrived after launch timestep");
always @(posedge clk or posedge rst) begin
 if(rst)begin acc<=0;core_p<=0;previous<=0;end
 else begin sum=acc+(b?operand:0);core_p<=sum[0];previous<=core_p;acc<=sum>>1;end
end
assign #({delay}) p={value};
endmodule
''')
    if simulator == 'icarus':
        command = ['iverilog', '-g2012', '-s', module_name, '-o', str(tmp_path / 'sim'), str(bench), str(rtl)]
        execute = ['vvp', str(tmp_path / 'sim')]
    else:
        command = ['verilator', '--binary', '--timing', '-Wno-fatal', '--top-module', module_name,
                   '--Mdir', str(tmp_path / 'build'), str(bench), str(rtl)]
        execute = [str(tmp_path / ('build/V' + module_name))]
    built = subprocess.run(command, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    run = subprocess.run(execute, capture_output=True, text=True)
    (tmp_path / 'native.log').write_text(run.stdout + run.stderr)
    assert (run.returncode == 0) == (mode == 'good'), run.stdout + run.stderr
    if mode != 'good':
        assert f'FAIL: {module_name} scenario comparator' in run.stdout
    assert 'zero input arrived after launch timestep' not in run.stdout
    assert 'input arrival differs from exact SDC time' not in run.stdout
    assert 'input changed before active-edge capture' not in run.stdout
    if mode == 'good':
        assert 'family=operand_boundaries transactions=1 comparisons=3 errors=0' in run.stdout
        assert 'family=consecutive_transactions transactions=2 comparisons=6 errors=0' in run.stdout


@pytest.mark.parametrize('simulator', ['icarus', 'verilator'])
def test_zero_arrival_preserves_legal_identifier_text(tmp_path, simulator):
    test_zero_arrival_generated_rtl_uses_same_timestep_nba(
        tmp_path, simulator, 'good', 'zero', module_name='bench_join_none_label')


@pytest.mark.parametrize('simulator', ['icarus', 'verilator'])
def test_packed_one_bit_output_keeps_ordinary_generator_scalar_deadline(tmp_path, simulator):
    from test_serial_parallel_declared_function_oracle import _declared_scenario_project
    import testbench_gen
    import sdf_gate_sim

    project = tmp_path / 'project'
    cases = _declared_scenario_project(project)
    rtl = project / 'phase2/stage1/rtl/neutral_serial.v'
    rtl.write_text(rtl.read_text().replace('output reg p', 'output reg [0:0] p'))
    sdc = project / 'input/constraints/interface.sdc'
    sdc.parent.mkdir(parents=True)
    sdc.write_text('''set_units -time ns
create_clock -name core -period 24 [get_ports clk]
set_input_delay 4.8 -clock core [get_ports {rst x[0] x[1] x[2] x[3] x[4] x[5] x[6] x[7] y}]
set_output_delay 4.8 -clock core [get_ports {p[0]}]
''')
    case = cases[0]['name']
    assert testbench_gen.emit_unit_tbs(project, top='neutral_serial', scaffold=False,
        case_stated=True, case_ids=[case], sdc=sdc) == 1
    bench = project / 'phase2/stage1/sim/tb' / (case + '.v')
    plan = arith._scenario_header(bench)
    assert plan['observation']['sample_offset_ns'] == 19.2
    deadline = sdf_gate_sim._postlayout_output_deadline(
        project, plan, {}, rtl, sdc, [])
    assert deadline['sample_offset_ns'] == 19.2
    if simulator == 'icarus':
        command = ['iverilog', '-g2012', '-s', case, '-o', str(tmp_path / 'sim'), str(bench), str(rtl)]
        execute = ['vvp', str(tmp_path / 'sim')]
    else:
        command = ['verilator', '--binary', '--timing', '-Wno-fatal', '--top-module', case,
                   '--Mdir', str(tmp_path / 'build'), str(bench), str(rtl)]
        execute = [str(tmp_path / ('build/V' + case))]
    built = subprocess.run(command, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    run = subprocess.run(execute, capture_output=True, text=True)
    (tmp_path / 'native.log').write_text(run.stdout + run.stderr)
    assert run.returncode == 0, run.stdout + run.stderr
