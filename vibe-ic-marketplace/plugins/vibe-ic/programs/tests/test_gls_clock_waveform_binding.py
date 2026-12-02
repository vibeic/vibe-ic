"""Native DUT-port clock observation preserves procedural stimulus."""
import json
import gzip
from pathlib import Path
import shutil

import pytest

from flow_native_adapters import Commands
from flow_native_verification import gls


def test_native_named_failure_survives_the_simulators_successful_exit(tmp_path):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp')):
        pytest.skip('Native Icarus is required')
    from test_flow_native_verification import gls_fixture

    project, directory = tmp_path / 'project', tmp_path / 'run'
    directory.mkdir()
    state, config = gls_fixture(project)
    bench = project / 'phase2/stage1/sim/tb_unit.v'
    source = bench.read_text()
    passing_summary = '$display("ORACLE_TB_DONE pass=1/1");'
    assert passing_summary in source
    bench.write_text(source.replace(passing_summary, passing_summary + '\n$display("[TB tb_unit] FAIL");'))

    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    row, = result['native_steps']
    assert row['exit_code'] == 0
    assert row['sdf_errors'] == 0 and row['sdf_delays_applied'] > 0
    assert row['status'] == 'FAIL' and result['metrics']['gls_failures'] == 1


@pytest.mark.parametrize('probe_status', ['PASS', 'NOT_MEASURED', 'FAIL'])
@pytest.mark.parametrize('stop_on_failure', [False, True])
def test_completed_probe_activity_replaces_only_unused_later_dumps(tmp_path, probe_status, stop_on_failure):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp')):
        pytest.skip('Native Icarus is required')
    from test_flow_native_verification import gls_fixture

    project = tmp_path / 'project'
    state, config = gls_fixture(project)
    state['sdf']['max_ss'] = state['sdf']['nom_tt']
    bench = project / 'phase2/stage1/sim/tb_unit.v'
    second = bench.with_name('tb_second.v')
    second.write_text(bench.read_text())
    if probe_status == 'NOT_MEASURED':
        bench.write_text(bench.read_text().replace('ORACLE_TB_DONE pass=1/1', 'completed without a verdict'))
    elif probe_status == 'FAIL':
        bench.write_text(bench.read_text().replace('ORACLE_TB_DONE pass=1/1', 'ORACLE_TB_DONE pass=0/1'))
    outputs = []
    for name, stopped in [('all_activity', False), ('selected_activity', stop_on_failure)]:
        directory = tmp_path / name
        directory.mkdir()
        tool = {'testbenches': [str(bench), str(second)], 'corners': 'all',
                'dump_activity': True, 'stop_on_failure': stopped}
        outputs.append(gls(project, directory, tool, Commands(directory), state=state, config=config))
    baseline, result = outputs
    if probe_status != 'FAIL' or not stop_on_failure:
        assert result['metrics'] == baseline['metrics']
        assert [(row['corner'], row['status'], row['tests'], row['passed'], row['sdf_delays_applied'])
                for row in result['native_steps']] == [
            (row['corner'], row['status'], row['tests'], row['passed'], row['sdf_delays_applied'])
            for row in baseline['native_steps']]
    for index, (before, after) in enumerate(zip(baseline['native_steps'], result['native_steps']), 1):
        if stop_on_failure and probe_status == 'FAIL' and after['testbench'] == str(second):
            assert after['status'] == 'NOT_MEASURED' and not after['ran']
            assert 'activity' not in after
            continue
        required = not (stop_on_failure and probe_status == 'PASS' and after['testbench'] == str(second))
        assert ('activity' in after) == required
        if required:
            with gzip.open(before['activity']['vcd'], 'rt') as original, gzip.open(after['activity']['vcd'], 'rt') as selected:
                assert original.read().split('$enddefinitions', 1)[1] == selected.read().split('$enddefinitions', 1)[1]
        else:
            case_dir = tmp_path / 'selected_activity' / ('corner_' + str(index))
            assert not list(case_dir.glob('flow_clocks.vcd*'))


@pytest.mark.parametrize('dump_activity', [False, True])
@pytest.mark.parametrize('case,expected,period', [
    ('task', 'PASS', 24),
    ('asymmetric_valid', 'PASS', 24),
    ('startup_valid', 'PASS', 24),
    ('shared_payload_wrong_dut', 'FAIL', 24),
    ('asymmetric_wrong', 'NOT_MEASURED', 24),
    ('startup_wrong', 'NOT_MEASURED', 24),
    ('unused_helper', 'NOT_MEASURED', 24),
    ('other_module_parameter', 'NOT_MEASURED', 24),
    ('other_module_valid', 'PASS', 24),
    ('literal', 'PASS', 24),
    ('too_few_edges', 'NOT_MEASURED', 24),
    ('off_edge_finish', 'PASS', 24),
    ('truncated_trace', 'NOT_MEASURED', 24),
    ('truncated_trace_with_failure', 'FAIL', 24),
    ('stale_trace', 'NOT_MEASURED', 24),
    ('stale_trace_with_failure', 'FAIL', 24),
])
def test_native_procedural_clock_is_measured_at_dut_port(
        tmp_path, monkeypatch, case, expected, period, dump_activity):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp')):
        pytest.skip('Native Icarus is required')
    project, directory = tmp_path / 'project', tmp_path / 'run'
    project.mkdir()
    directory.mkdir()
    models = project / 'cells.v'
    models.write_text('''`timescale 1ns/1ps
module boundary(input A,output Y);
assign Y=A;
specify (A=>Y)=(0,0); endspecify
endmodule
''')
    netlist = project / 'unit.v'
    netlist.write_text('''module unit(input clock_port,input [3:0] payload,output reg [3:0] q);
wire native_clock;
boundary clock_input(.A(clock_port),.Y(native_clock));
always @(posedge native_clock) q <= VALUE;
endmodule
'''.replace('VALUE', "4'd12" if case == 'shared_payload_wrong_dut' else 'payload'))
    sdf = project / 'timing.sdf'
    sdf.write_text('''(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit")
(DIVIDER /) (TIMESCALE 1ns)
(CELL (CELLTYPE "unit") (INSTANCE) (DELAY (ABSOLUTE
(INTERCONNECT clock_port clock_input/A (0.1:0.1:0.1)))))
(CELL (CELLTYPE "boundary") (INSTANCE clock_input)))
''')
    sdc = project / 'clock.sdc'
    sdc.write_text(f'set_units -time ns\ncreate_clock -period {period} [get_ports clock_port]\n')
    step = 5 if case in {'shared_payload_wrong_dut', 'startup_wrong', 'other_module_parameter'} else 12
    low, high = (4, 8) if case == 'asymmetric_wrong' else (4, 20)
    declarations = f'localparam integer STEP={step};\n'
    payload = 'STEP' if case == 'shared_payload_wrong_dut' else '5'
    generator = 'task cycle; begin #STEP; pulse=1; #STEP; pulse=0; end endtask\n'
    count = 1 if case == 'too_few_edges' else 4
    driver = f'initial begin repeat({count}) cycle; $display("ORACLE_TB_DONE pass=1/1"); $finish; end\n'
    if case == 'off_edge_finish':
        driver = driver.replace('$finish;', '#1; $finish;')
    if case in {'truncated_trace_with_failure', 'stale_trace_with_failure'}:
        driver = driver.replace('pass=1/1', 'pass=0/1')
    if case.startswith('truncated_trace'):
        run = Commands.run

        def truncate_trace(commands, argv, cwd=None, **kwargs):
            result = run(commands, argv, cwd=cwd, **kwargs)
            if argv[0] == 'vvp' and '-sdf-info' in argv:
                trace = Path(cwd) / 'flow_clocks.vcd'
                prefix, separator, _ = trace.read_text().partition('#84000\n')
                assert separator
                trace.write_text(prefix)
            return result

        monkeypatch.setattr(Commands, 'run', truncate_trace)
    if case.startswith('asymmetric'):
        declarations += f'localparam integer LOW={low}, HIGH={high};\n'
        generator = 'task cycle; begin #LOW; pulse=1; #HIGH; pulse=0; end endtask\n'
    if case.startswith('startup'):
        declarations += 'localparam integer BOOT=2;\n'
        driver = 'initial begin #BOOT; pulse=0; repeat(4) cycle; $display("ORACLE_TB_DONE pass=1/1"); $finish; end\n'
    if case == 'shared_payload_wrong_dut':
        generator = '''task cycle; begin #STEP; pulse=1;
#1; if(q!==payload) $fatal(1,"payload changed or DUT is wrong");
#(STEP-1); pulse=0; end endtask
'''
    if case == 'literal':
        generator = 'always #5 pulse=~pulse;\n'
        driver = 'initial begin #100; $display("ORACLE_TB_DONE pass=1/1"); $finish; end\n'
    if case == 'unused_helper':
        generator = ''
        driver = 'initial begin #100; $display("ORACLE_TB_DONE pass=1/1"); $finish; end\n'
    helper = '''(* keep_hierarchy = "yes" *) module dormant;
localparam integer STEP=2;
reg pulse=0;
initial begin repeat(4) begin #STEP; pulse=1; #STEP; pulse=0; end end
endmodule
'''
    prefix = helper if case in {'other_module_parameter', 'other_module_valid', 'unused_helper'} else ''
    original = ('`timescale 1ns/1ps\n' + prefix + 'module bench;\n' + declarations
                + f'reg pulse=0; reg [3:0] payload={payload}; wire [3:0] q;\n'
                + 'unit dut(.clock_port(pulse),.payload(payload),.q(q));\n'
                + generator + driver + 'endmodule\n')
    bench = project / 'tb_clock.v'
    bench.write_text(original)
    state = {'nl': str(netlist), 'sdf': {'nom_tt': str(sdf)}, 'sdc': str(sdc)}
    config = {'DESIGN_NAME': 'unit', 'CELL_VERILOG_MODELS': [str(models)]}
    if case.startswith('stale_trace'):
        previous = tmp_path / 'previous'
        previous.mkdir()
        old_bench = previous / bench.name
        old_bench.write_text(original.replace('pass=0/1', 'pass=1/1'))
        old_run = gls(project, previous, {'testbenches': [str(old_bench)],
                      'dump_activity': dump_activity}, Commands(previous), state=state, config=config)
        old_row, = old_run['native_steps']
        assert old_row['status'] == 'PASS'
        stale = directory / 'corner_1/flow_clocks.vcd'
        stale.parent.mkdir()
        stale.write_bytes(gzip.decompress(Path(old_row['clock_observation']['trace']).read_bytes()))
        run = Commands.run

        def redirect_current_dump(commands, argv, cwd=None, **kwargs):
            if argv[0] == 'iverilog':
                source = Path(cwd) / 'annotated_tb.v'
                source.write_text(source.read_text().replace(
                    '$dumpfile("flow_clocks.vcd")', '$dumpfile("other.vcd")'))
            return run(commands, argv, cwd=cwd, **kwargs)

        monkeypatch.setattr(Commands, 'run', redirect_current_dump)
    result = gls(project, directory, {'testbenches': [str(bench)], 'dump_activity': dump_activity}, Commands(directory),
                 state=state, config=config)
    (tmp_path / 'native-result.json').write_text(json.dumps(result, indent=2))
    row, = result['native_steps']
    assert row['status'] == expected, row
    assert bench.read_text() == original
    assert row['ran'], row
    assert row['sdf_errors'] == 0 and row['sdf_delays_applied'] == 1, row
    if dump_activity and expected == 'PASS':
        activity = row['activity']
        assert activity['status'] == 'PASS' and activity['scope_verified']
        with gzip.open(activity['vcd'], 'rt') as stream:
            waveform = stream.read()
        assert '$scope module dut $end' in waveform
        assert ' payload ' in waveform and ' q ' in waveform
        assert (directory / 'corner_1/activity.json').is_file()
    prepared = (directory / 'corner_1/annotated_tb.v').read_text()
    if case != 'literal':
        assert declarations in prepared
        assert generator in prepared
        assert driver in prepared
        observed = row['clock_observation']
        assert observed['scope'] == 'bench/dut'
        assert observed['qualified'] == (expected == 'PASS'), observed
        if expected == 'PASS':
            assert observed['clocks']['clock_port']['rise_periods'] >= 1
            assert observed['clocks']['clock_port']['fall_periods'] >= 1
        if case in {'asymmetric_wrong', 'startup_wrong', 'other_module_parameter'}:
            assert 'observed' in observed['detail'] and 'ticks' in observed['detail'], observed
        if case.startswith('truncated_trace'):
            assert 'does not end at the simulator completion time' in observed['detail']
        if case.startswith('stale_trace'):
            assert 'trace' not in observed
            assert (stale.parent / 'other.vcd').is_file()
    else:
        assert 'always #12 pulse=~pulse;' in prepared
    if case == 'shared_payload_wrong_dut':
        assert row['failures'] > 0

@pytest.mark.parametrize('probe_passes', [True, False])
def test_python_suite_reuses_completed_same_corner_activity(tmp_path, probe_passes):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp', 'cocotb-config', 'make')):
        pytest.skip('Native Icarus and cocotb required')
    from test_flow_native_verification import gls_fixture
    project = tmp_path / 'project'
    state, config = gls_fixture(project)
    bench = project / 'phase2/stage1/sim/tb_unit.v'
    verdict = 'ORACLE_TB_DONE pass=1/1' if probe_passes else 'completed without a verdict'
    bench.write_text('`timescale 1ns/1ps\nmodule tb_unit;\nreg a=0; wire y;\n'
        'unit dut(a,y);\nalways #5 a=~a;\n'
        'initial begin #101; $display("' + verdict + '"); $finish; end\nendmodule\n')
    python = bench.with_name('tb_python.py')
    python.write_text('import cocotb\nfrom cocotb.clock import Clock\n'
        'from cocotb.triggers import Timer\n'
        '@cocotb.test()\nasync def complete(dut):\n'
        '    cocotb.start_soon(Clock(dut.a,10,unit="ns").start())\n'
        '    await Timer(103,unit="ns")\n    assert int(dut.y.value)==1\n')
    sdc = project / 'timing.sdc'
    sdc.write_text('create_clock -name a -period 10 [get_ports a]\n')
    state['sdc'] = str(sdc)
    directory = tmp_path / 'run'
    directory.mkdir()
    result = gls(project, directory, {'testbenches': [str(bench), str(python)],
        'corners': 'all', 'dump_activity': True, 'stop_on_failure': True},
        Commands(directory), state=state, config=config)
    first, second = result['native_steps']
    assert second['status'] == 'PASS', result
    assert second['tests'] == 1 and second['failures'] == 0
    assert ('activity' in second) == (not probe_passes)
    assert first['status'] == ('PASS' if probe_passes else 'NOT_MEASURED')
    with gzip.open(directory / 'corner_2/flow_clocks.vcd.gz', 'rt') as stream:
        signals = [line.split()[4] for line in stream if line.lstrip().startswith('$var')]
    if probe_passes:
        assert signals == ['a']
