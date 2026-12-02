import re
import shutil
import subprocess

import pytest

from reset_invariant_oracle_tb_gen import emit_case_oracle_from_ports
from sdf_gate_sim import bench_input_delays, bind_bench_output_samples, bridge_bench_inputs

CLOCKS = {'clocks_s': {'clk': 14e-9}, 'unit_s': 1e-9}
SDC = '''set_output_delay 2.8 -clock core [get_ports {cyc}]
set_clock_uncertainty 0.25 core
'''


def bench():
    return emit_case_oracle_from_ports(
        {'name': 'reset_glitch', 'stimulus': 'reset glitch must not cause a fetch race'},
        'chip', [('clk', ''), ('rst', '')], [('cyc', '')], [])


def bind(text, sdc=SDC, producer=None):
    return bind_bench_output_samples(text, 'u_dut', CLOCKS, sdc,
                                    producer_text=text if producer is None else producer)


def test_owned_reset_observation_uses_sdc_deadline_and_preserves_checks():
    original = bench()
    text, evidence = bind(original)
    assert text != original
    assert '#11.2;' in text
    assert "if ((cyc) === 1'b1) begin" in text
    assert "if (^(cyc) === 1'bx) begin" in text
    assert 'for (_i = 0; _i < 8; _i = _i + 1)' in text
    assert "@(negedge clk);\n    rst = 1'b0;" in text
    assert evidence['cyc']['reset_release'] == 'unchanged negedge'
    assert bind(text, producer=original) == (text, {})


@pytest.mark.parametrize('edge', ['', '-clock_fall '])
def test_reset_glitch_release_uses_its_declared_input_launch_edge(edge):
    original = bench()
    sdc = ('create_clock -name core -period 14 [get_ports {clk}]\n'
           f'set_input_delay 2.8 -clock core {edge}[get_ports {{rst}}]\n'
           'set_input_delay 2.8 -clock core [get_ports {data[0]}]\n' + SDC)
    text, evidence = bind(original, sdc)
    assert "if ((cyc) === 1'b1) begin" in text
    assert "if (^(cyc) === 1'bx) begin" in text
    if edge:
        assert "rst = 1'b1;\n    repeat (4) @(posedge clk);" in text
        assert "@(negedge clk);\n    rst = 1'b0;" in text
        assert evidence['cyc']['reset_release'] == 'unchanged negedge'
    else:
        assert "@(posedge clk);\n    rst <= 1'b0;\n    #11.2;" in text
        assert evidence['cyc']['reset_release'] == 'SDC posedge'


@pytest.mark.parametrize(('reset', 'active', 'inactive'), [
    ('rst', '1', '0'), ('rst_n', '0', '1'),
])
def test_reset_glitch_startup_launches_then_keeps_all_reset_captures(reset, active, inactive):
    original = emit_case_oracle_from_ports(
        {'name': 'reset_glitch', 'stimulus': 'reset glitch must not cause a fetch race'},
        'chip', [('clk', ''), (reset, '')], [('cyc', '')], [])
    clocks = {'clocks_s': {'clk': 1e-8}, 'unit_s': 1e-9}
    sdc = ('create_clock -name core -period 10 [get_ports {clk}]\n'
           f'set_input_delay 2 -clock core [get_ports {{{reset}}}]\n'
           'set_output_delay 2 -clock core [get_ports {cyc}]\n')
    text, _ = bind_bench_output_samples(original, 'u_dut', clocks, sdc, producer_text=original)
    chip = f"module chip(input clk, input {reset}, output cyc); endmodule"
    bridged, bridges = bridge_bench_inputs(
        text, 'chip', 'u_dut', {reset: 1}, chip, bench_input_delays(text, clocks, sdc))
    startup = re.search(
        rf"@\(posedge clk\);\n    {reset} <= 1'b{active};\n"
        rf"    repeat \((\d+)\) @\(posedge clk\);\n    {reset} <= 1'b{inactive};",
        bridged)
    captures = int(startup[1])
    initial = re.search(rf"\breg {reset} = ([01]);", bridged)[1]
    half_period = int(re.search(r'always #(\d+) clk = ~clk;', bridged)[1])
    delay = int(re.search(rf'assign #\((\d+)\) {bridges[reset]} = {reset};', bridged)[1])
    assert 0 < delay < half_period
    first_clock = half_period
    period = 2 * half_period
    asserted_at = first_clock + delay
    released_at = first_clock + captures * period + delay
    asserted_edges = [
        edge for edge in range(first_clock, released_at, period)
        if asserted_at <= edge or initial == active
    ]
    assert asserted_edges == [15, 25, 35, 45]
    assert text.count("=== 1'b1") == original.count("=== 1'b1")
    assert text.count("=== 1'bx") == original.count("=== 1'bx")
    assert '#8;' in text
    assert bind_bench_output_samples(text, 'u_dut', clocks, sdc, producer_text=original) == (text, {})


def test_unsupported_output_constraints_and_unowned_benches_are_unchanged():
    original = bench()
    fallback, evidence = bind(original, '')
    assert '#13.999;' in fallback and evidence['cyc']['sample_offset'] == '13.999'
    text, evidence = bind(original, SDC + 'set_output_delay 3 -clock core [get_ports {cyc}]\n')
    assert '#11;' in text and evidence['cyc']['sample_offset'] == '11'
    assert bind(original, producer='// Authored reset check') == (original, {})


@pytest.mark.parametrize('broken', [False, True])
def test_native_sampling_preserves_reset_events_and_detects_actual_response_error(tmp_path, broken):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp')):
        pytest.skip('Native Icarus is required')
    original = bench().replace('always #5 clk', 'always #7 clk')
    observed, _ = bind(original)
    cell = '''`timescale 1ns/1ps
module chip(input clk,rst,output reg cyc=0);
always @(posedge clk) cyc <= #9 RESPONSE;
endmodule
'''.replace('RESPONSE', "1'b1" if broken else "!rst")
    def run(label, body):
        path = tmp_path / (label + '.v')
        body = body.replace('endmodule', '''always @(rst) $display("RESET_EDGE %0t %b",$time,rst);
endmodule''', 1)
        path.write_text(body + '\n' + cell)
        binary = tmp_path / label
        compiled = subprocess.run(['iverilog', '-g2012', '-s', 'reset_glitch', '-o', binary, path],
                                  capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stderr
        return subprocess.run(['vvp', binary], capture_output=True, text=True)
    before, after = run('before', original), run('after', observed)
    assert before.returncode == 1, before.stdout
    assert after.returncode == (1 if broken else 0), after.stdout
    edges = lambda result: [line for line in result.stdout.splitlines() if line.startswith('RESET_EDGE')]
    assert edges(before) == edges(after)
    assert 'RESET_EDGE 182000 0' in after.stdout
    if broken:
        assert "'cyc' asserted inside the reset glitch" in after.stdout


def test_every_reset_checked_output_needs_the_same_declared_observation_deadline():
    original = emit_case_oracle_from_ports(
        {'name': 'reset_glitch', 'stimulus': 'reset glitch must not cause a fetch race'},
        'chip', [('clk', ''), ('rst', '')], [('cyc', ''), ('data', '[3:0]')], [])
    assert bind(original) == (original, {})
    assert bind(original, SDC + 'set_output_delay 3 -clock core [get_ports {data}]\n') == (original, {})
    text, evidence = bind(original, SDC + 'set_output_delay 2.8 -clock core [get_ports {data}]\n')
    assert text != original
    assert set(evidence) == {'cyc', 'data'}


def retention_bench():
    from reset_invariant_oracle_tb_gen import (
        COMPLETE_WRITE_POLICY, _emit_retention_oracle, bind_gls_retention_startup,
    )
    text = _emit_retention_oracle(
        {'name': 'reset_retention'}, 'chip', [('clk', ''), ('rst', ''), ('rdata', '[7:0]')],
        [('we', ''), ('waddr', '[3:0]'), ('wdata', '[7:0]'), ('raddr', '[3:0]')], [],
        {'depth': 16, 'we': 'we', 'waddr': 'waddr', 'wdata': 'wdata',
         'raddr': 'raddr', 'rdata': 'rdata', 'reset_write_policy': COMPLETE_WRITE_POLICY,
         'read_latency_cycles': 1, 'read_enable': None})
    text, _ = bind_gls_retention_startup(text, text, {'clocks': [{'signal': 'clk'}]}, {'rst': '2.8'})
    return text


RETENTION_SDC = '''set_input_delay 2.8 -clock core [get_ports {rst}]
set_output_delay 2.8 -clock core [get_ports {we waddr wdata}]
set_clock_uncertainty 0.25 core
'''


def test_retention_binding_keeps_all_byte_checks_and_observation_slots():
    original = retention_bench()
    text, evidence = bind(original, RETENTION_SDC)
    assert 'active_cycles < 64 && !pending_found' in text
    assert 'edge_number < 6' in text
    assert '@(negedge clk); #4.2;' in text
    assert '@(posedge clk); #11.2;' in text
    assert 'retention_mem[_i] !== retention_before[_i]' in text
    assert 'always @(posedge clk) if (we' in text
    assert "we !== 1'b0" in text
    assert evidence['we']['pending_offset_after_negedge'] == '4.2'
    assert bind(text, RETENTION_SDC, producer=original) == (text, {})


@pytest.mark.parametrize('mode', ['correct', 'broken', 'no_pending', 'prior_error_no_pending'])
def test_native_retention_uses_the_valid_reset_edge_and_preserves_byte_checks(tmp_path, mode):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp')):
        pytest.skip('Native Icarus is required')
    from reset_invariant_oracle_tb_gen import RETENTION_HEADER, retention_measurement
    from sdf_gate_sim import bridge_bench_inputs
    import json
    import re

    original = retention_bench().replace('always #5 clk', 'always #7 clk')
    pending = '      @(negedge clk);\n      if (we'
    assert pending in original
    original = original.replace(pending,
        '      @(negedge clk);\n      $display("OBSERVATION %t", $realtime);\n      if (we', 1)
    observed, _ = bind(original, RETENTION_SDC)
    cell = """`timescale 1ns/1ps
module chip(input clk,rst,input [7:0] rdata,output we,
output [3:0] waddr,output [7:0] wdata,output [3:0] raddr);
wire core_clk,pad_rst;
assign #3 core_clk=clk;
assign #4 pad_rst=rst;
reg core_we=0,issued=0;
reg [3:0] index=8,core_addr=8;
reg [7:0] core_data=0;
assign #5 we=core_we;
assign #5 waddr=core_addr;
assign #5 wdata=core_data;
assign raddr=0;
always @(posedge core_clk) begin
 if(pad_rst) begin
  core_we<=#0.7 ((BROKEN && issued) || (PRIOR_ERROR && !issued));
  if(PRIOR_ERROR && !issued) core_addr<=#0.7 4'bx;
  if(BROKEN && issued) begin core_addr<=#0.7 2; core_data<=#0.7 8'hff; end
 end else if(index<LIMIT) begin
  issued<=1; core_we<=#0.7 1; core_addr<=#0.7 index; core_data<=#0.7 0; index<=index+1;
 end else core_we<=#0.7 0;
end
endmodule
""".replace('BROKEN', "1'b1" if mode == 'broken' else "1'b0").replace(
        'LIMIT', '9' if 'no_pending' in mode else '12').replace(
        'PRIOR_ERROR', "1'b1" if mode == 'prior_error_no_pending' else "1'b0")
    def run(label, body):
        body, _ = bridge_bench_inputs(body, 'chip', 'u_dut', {'rst': 1}, cell, {'rst': '2.8'})
        body = body.replace('endmodule', '''initial $timeformat(-9,2," ns",10);
always @(rst) $display("RESET_EVENT %t %b",$realtime,rst);
endmodule''', 1)
        path, binary = tmp_path / (label + '.v'), tmp_path / label
        path.write_text(body + '\n' + cell)
        compiled = subprocess.run(['iverilog', '-g2012', '-s', 'reset_retention', '-o', binary, path],
                                  capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stderr
        return subprocess.run(['vvp', binary], capture_output=True, text=True)
    before, after = run('before', original), run('after', observed)
    assert before.returncode == (1 if mode == 'prior_error_no_pending' else 0), before.stdout
    if mode != 'prior_error_no_pending':
        assert 'NOT_MEASURED: no actual non-idempotent pending write within 64 cycles' in before.stdout
    assert after.returncode == (1 if mode in {'broken', 'prior_error_no_pending'} else 0), after.stdout
    assert 'OBSERVATION  154.00 ns' in before.stdout
    assert 'OBSERVATION  158.20 ns' in after.stdout
    assert 'RESET_EVENT  147.00 ns 0' in before.stdout
    assert 'RESET_EVENT  147.00 ns 0' in after.stdout
    if mode == 'broken':
        assert 'reset did not block writes after the sampled edge' in after.stdout
    elif mode == 'prior_error_no_pending':
        assert 'invalid write transaction' in after.stdout
        assert 'NOT_MEASURED' not in after.stdout and 'PASS' not in after.stdout
    elif mode == 'no_pending':
        assert 'NOT_MEASURED: no non-idempotent pending write at the SDC reset capture' in after.stdout
        assert 'PASS' not in after.stdout
    else:
        assert 'PASS' in after.stdout and 'actual byte retention' in after.stdout
        assert re.search(r'LEGAL_LAUNCH time=\s*175.00 ns', after.stdout)
        assert re.search(r'VALID_CAPTURE time=\s*189.00 ns', after.stdout)
        assert 'RESET_RETENTION SAMPLE arm=1 edge=5' in after.stdout
        memory = json.loads(next(line[len(RETENTION_HEADER):] for line in
            original.splitlines() if line.startswith(RETENTION_HEADER)))
        result = retention_measurement(after.stdout, memory)
        assert result['pending'] == {'address': 9, 'before': '3e', 'data': '00'}
        assert result['complete'] and not result['changed']
