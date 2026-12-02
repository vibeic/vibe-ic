"""Native GLS from declared register transactions and an unchanged Python suite."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

import pytest

from flow_native_adapters import Commands
from gls_workload import run


def stated_bus_project(project, case):
    """Own design input: 8-bit inverter, four payload registers, one answer.

    CTRL.INIT starts one transaction; STATUS.READY/VALID report completion.
    The short declared vector is payload55 -> answeraa. The independent full
    Python suite also checks64 transactions. No external design is consumed.
    """
    project.mkdir()
    docs = project / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    ports = [('clk', 'input', 1), ('reset_n', 'input', 1), ('cs', 'input', 1),
             ('we', 'input', 1), ('address', 'input', 8), ('write_data', 'input', 8),
             ('read_data', 'output', 8), ('error', 'output', 1)]
    l9 = {'top_module': 'register_unit', 'top_ports': [
        {'name': name, 'direction': direction, 'width': width, 'msb': width - 1, 'lsb': 0}
        for name, direction, width in ports]}
    if case == 'bad_surface':
        del l9['top_ports'][4]['width']
    (docs / 'L9_INTEGRATION_SPEC.json').write_text(json.dumps(l9))
    field = lambda name, bit: {'field_name': name, 'lsb': bit, 'bits': str(bit)}
    regs = [
        {'name': 'CTRL', 'address': 0, 'access': 'R/W', 'fields': [field('INIT', 0), field('NEXT', 1)]},
        {'name': 'STATUS', 'address': 1, 'access': 'R', 'fields': [field('READY', 0), field('VALID', 1)]},
        *[{'name': f'BLOCK{i}', 'address': 16 + i, 'access': 'W'} for i in range(4)],
        {'name': 'DIGEST0', 'address': 32, 'access': 'R'}]
    if case != 'missing_map':
        (docs / 'L4_REGMAP.json').write_text(json.dumps({'registers': regs}))
    literal = {'name': 'declared_short', 'kind': 'known_answer_vector',
               'inputs': {'payload': '55'}, 'expected_outputs': {'answer': 'ab' if case == 'wrong_answer' else 'aa'},
               'citation': 'own design input: invert the declared byte'}
    if case == 'unstated_answer':
        literal.pop('expected_outputs')
        literal['expected'] = '100% PASS'
    if case == 'length_only':
        literal.pop('inputs')
        literal['stimulus'] = '8-bit message'
    repeat = {'name': 'declared_repeat', 'stimulus': '64 x 0x55 bytes', 'expected': 'aa'}
    (docs / 'L10_TEST_CASES.json').write_text(json.dumps({'test_cases': [literal, repeat]}))
    model = project / 'model.v'
    model.write_text('`timescale 1ns/1ps\nmodule input_cell(input [7:0] A, output [7:0] Y);\n'
                     'buf b[7:0](Y,A); specify (A=>Y)=(0,0); endspecify endmodule\n')
    netlist = project / 'netlist.v'
    netlist.write_text('''module register_unit(input clk,reset_n,cs,we,input [7:0] address,write_data,
output reg [7:0] read_data,output error);
wire [7:0] data;
input_cell input_boundary(.A(write_data),.Y(data));
reg [7:0] payload,answer; reg valid;
always @(posedge clk) begin
  if(!reset_n) begin payload<=0; answer<=0; valid<=0; end
  else if(cs && we) begin
    if(address==16) payload<=data;
    if(address==0 && data[0]) begin answer<=~payload; valid<=1; end
  end
end
always @* begin
  case(address) 1:read_data={6'b0,valid,1'b1}; 32:read_data=answer; default:read_data=0; endcase
end
assign error=0;
endmodule
''')
    sdc = project / 'timing.sdc'
    delayed = ' '.join(['reset_n', 'cs', 'we', *[f'address[{i}]' for i in range(8)],
                        *[f'write_data[{i}]' for i in range(8)]])
    sdc.write_text('set_units -time ns\ncreate_clock -period 25.9 [get_ports clk]\n'
                   'set_clock_uncertainty 0.1 [get_clocks clk]\n'
                   'set_input_delay 1 [get_ports {' + delayed + '}]\n'
                   'set_output_delay 2 [get_ports {read_data[0] read_data[1] read_data[2] read_data[3] '
                   'read_data[4] read_data[5] read_data[6] read_data[7]}]\n')
    sdfs = {}
    for corner, delay in [('min_fast', '0.1'), ('max_slow', '0.2'), ('nom_unselected', '0.3')]:
        sdf = project / (corner + '.sdf')
        paths = ''.join(f'(INTERCONNECT write_data[{i}] input_boundary/A[{i}] ({delay}:{delay}:{delay}))\n'
                        for i in range(8))
        sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "register_unit") '
                       '(DIVIDER /) (TIMESCALE 1ns) '
                       '(CELL (CELLTYPE "register_unit") (INSTANCE) (DELAY (ABSOLUTE ' + paths + ')))'
                       '(CELL (CELLTYPE "input_cell") (INSTANCE input_boundary)))\n')
        sdfs[corner] = str(sdf)
    bench = project / 'tb_complete.py'
    bench.write_text('''import random
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer
PERIOD_NS=25.9
async def write(dut,address,value):
    await FallingEdge(dut.clk)
    dut.cs.value=1; dut.we.value=1; dut.address.value=address; dut.write_data.value=value
    await FallingEdge(dut.clk)
    dut.cs.value=0; dut.we.value=0
async def exercise(dut,count):
    print(f'SEED_SAMPLE={random.getrandbits(32)}',flush=True)
    dut.reset_n.value=0; dut.cs.value=0; dut.we.value=0; dut.address.value=0; dut.write_data.value=0
    cocotb.start_soon(Clock(dut.clk,PERIOD_NS,unit='ns').start())
    await Timer(4*PERIOD_NS,unit='ns')
    dut.reset_n.value=1
    await Timer(2*PERIOD_NS,unit='ns')
    for _ in range(count):
        await write(dut,16,0x55)
        await write(dut,0,1)
        dut.address.value=32
        await Timer(3,unit='ns')
        assert int(dut.read_data.value)==0xaa
        assert int(dut.error.value)==0
@cocotb.test()
async def short_transaction(dut):
    await exercise(dut,1)
@cocotb.test()
async def complete_repeat_workload(dut):
    await exercise(dut,64)
''')
    state = {'nl': str(netlist), 'sdf': sdfs, 'sdc': str(sdc)}
    config = {'DESIGN_NAME': 'register_unit', 'DEFAULT_CORNER': 'min_fast', 'CELL_VERILOG_MODELS': [str(model)]}
    return bench, state, config


@pytest.mark.parametrize('case', ['literal', 'wrong_answer', 'missing_map', 'bad_surface',
                                  'unstated_answer', 'length_only'])
def test_native_python_only_suite_produces_declared_directed_transactions(tmp_path, monkeypatch, case):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp', 'verilator', 'cocotb-config', 'make')):
        pytest.skip('Native Icarus, Verilator, cocotb and make are required')
    project, directory = tmp_path / 'project', tmp_path / 'run'
    bench, state, config = stated_bus_project(project, case)
    originals = {path: path.read_bytes() for path in [bench, *project.glob('*.v'),
                 *project.glob('*.sdf'), *project.glob('phase1/generated_docs/*.json')]}
    directory.mkdir()
    monkeypatch.setenv('COCOTB_RANDOM_SEED', '314159')
    result = run(project, directory, {'testbenches': [str(bench)], 'corners': ['min_fast', 'max_slow']},
                 Commands(directory), state=state, config=config)
    (tmp_path / 'native-result.json').write_text(json.dumps(result, indent=2))
    # Capture completed compiled evidence before the intended before-arm
    # directed-selection assertion, so the paired run can compare it too.
    observations = []
    for xml in (directory / 'functional').rglob('results.xml'):
        for test in ET.parse(xml).getroot().findall('.//testcase'):
            props = {p.get('name'): p.get('value') for p in test.findall('./properties/property')}
            observations.append({'name': test.get('name'), 'timing': {name: props[name] for name in
                                 ('sim_time_unit', 'sim_time_start', 'sim_time_stop', 'sim_time_duration')}})
    logs = '\n'.join(path.read_text(errors='replace') for path in
                     (directory / 'functional').rglob('command_*.log'))
    samples = re.findall(r'SEED_SAMPLE=(\d+)', logs)
    if observations:
        (tmp_path / 'compiled-observation.json').write_text(json.dumps(
            {'case': case, 'seed': 314159, 'samples': samples, 'tests': observations,
             'bench_sha256': hashlib.sha256(originals[bench]).hexdigest()}, indent=2))
    summary = json.loads((directory / 'workload.json').read_text())
    qualified = case in {'literal', 'wrong_answer'}
    assert summary['functional_testbenches'] == [str(bench)]
    assert summary['timing_suite'] == ('whole suite and 1 produced directed case(s)' if qualified else 'whole suite'), result
    timing = [row for row in result['native_steps'] if row['name'] == 'Icarus.GLS']
    assert {row['corner'] for row in timing} == {'min_fast', 'max_slow'}, result
    assert {Path(row['testbench']).stem for row in timing} == {Path(path).stem for path in summary['timing_testbenches']}, result
    assert all(row['sdf_errors'] == 0 and row['sdf_delays_applied'] == 8 for row in timing), result
    produced = [row for row in timing if Path(row['testbench']).stem == 'declared_short']
    assert all(row['status'] == 'PASS' for row in timing if row not in produced), result
    assert all(row['status'] == ('FAIL' if case == 'wrong_answer' else 'PASS') for row in produced), result
    producer = directory / 'directed_cases/producer.json'
    refused = ({row['case']: row['reason'] for row in json.loads(producer.read_text())['stated_vector_unbound']}
               if producer.is_file() else {})
    if producer.is_file() or qualified:
        assert 'declared_repeat' in refused
    if qualified:
        assert {Path(path).stem for path in summary['timing_testbenches']} == {bench.stem, 'declared_short'}
        text = next(Path(path) for path in summary['timing_testbenches'] if Path(path).stem == 'declared_short').read_text()
        assert 'GENERATED by _emit_case_stated_vector_bus' in text
        assert "expect_w[0] = 8'h" + ('ab' if case == 'wrong_answer' else 'aa') in text
    else:
        assert summary['timing_testbenches'] == [str(bench)]
        if producer.is_file():
            assert 'declared_short' in refused
    assert {path: path.read_bytes() for path in originals} == originals
    functional = [row for row in result['native_steps'] if row['name'] == 'Verilator.GLS']
    if case == 'wrong_answer':
        assert functional and all(not row['ran'] and row['status'] == 'NOT_MEASURED' for row in functional)
        assert result['metrics']['gls_failures'] > 0
        return
    assert len(functional) == 1 and functional[0]['status'] == 'PASS' and functional[0]['tests'] == 2, result
    assert [test['name'] for test in observations] == ['short_transaction', 'complete_repeat_workload']
    assert len(samples) == 2 and '314159' in logs


def test_a_delivered_declared_case_does_not_invoke_the_case_producer(tmp_path, monkeypatch):
    import flow_native_verification
    import gls_workload

    def forbidden(*args, **kwargs):
        pytest.fail('A declared case the suite delivers must retain its producer and scope')

    monkeypatch.setattr(gls_workload, '_produce_directed_benches', forbidden, raising=False)
    bench = tmp_path / 'tb_existing.v'
    bench.write_text('module tb_existing; endmodule\n')
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L10_TEST_CASES.json').write_text(json.dumps({'test_cases': [{'name': 'tb_existing'}]}))
    launches = []

    def native(project, directory, tool, commands, **kwargs):
        launches.append(tool['testbenches'])
        return {'metrics': {'gls_failures': 0}, 'reports': [], 'tool_seconds': 0,
                'native_steps': [{'name': 'GLS', 'ran': True, 'exit_code': 0, 'status': 'PASS'}]}

    monkeypatch.setattr(flow_native_verification, 'gls', native)
    run(tmp_path, tmp_path, {'testbenches': [str(bench)]}, Commands(tmp_path),
        state={'nl': 'unused.v', 'sdf': {'nom': 'unused.sdf'}}, config={'DESIGN_NAME': 'unused'})
    assert launches == [[str(bench)], [str(bench)]]
