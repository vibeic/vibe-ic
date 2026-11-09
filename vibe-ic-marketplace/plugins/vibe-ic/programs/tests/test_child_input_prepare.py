import json
from pathlib import Path
import re
import subprocess

import child_input_prepare as prepare
import flow_native_adapters as adapters
import flow_macro_views as macros
from test_flow_child_macro_views import project


def test_complete_bus_keeps_original_positions_and_regexes():
    original = '#BUS_SORT\n#S\nrequest.*\n#E\ndata\\[0\\]\n#WR\ndata\\[1\\]\n'
    pins = ['request', 'data[0]', 'data[1]', 'data[2]', 'data[3]']
    actual = prepare.complete_pin_order(original, pins)
    assert actual == original + '\ndata\\[2\\]\ndata\\[3\\]\n'
    assert prepare.complete_pin_order(actual, pins) == actual
    # Highest bit, not last matching line, determines the anchor edge.
    original = '#N\ndata\\[3\\]\n#S\ndata\\[0\\]\n'
    actual = prepare.complete_pin_order(original, ['data[0]', 'data[1]', 'data[2]', 'data[3]'])
    assert actual.index('data\\[1\\]') < actual.index('#S')
    assert actual.endswith('#S\ndata\\[0\\]\n')


def test_sdc_aliases_change_only_static_port_tokens():
    source = ('# wrapper_status is the output\n'
              'set_output_delay -max 0.7 -clock clk [get_ports {wrapper_status[*]}]\n'
              'set_output_delay -min 0 -clock clk [get_ports -quiet {wrapper_status[*] data}]\n'
              'set_load 0.19 [get_ports "wrapper_status"]\n'
              'set_input_delay 2 [get_ports $wrapper_status]\n'
              'set_multicycle_path -setup 2 -through [get_ports data]\n')
    actual = prepare.remap_sdc(source, {'wrapper_status': 'status'})
    assert actual == source.replace('{wrapper_status[*]}', '{status[*]}').replace(
        '{wrapper_status[*] data}', '{status[*] data}').replace('"wrapper_status"', '"status"')


def test_public_child_prepares_native_bound_ports_and_connection_aliases(tmp_path, monkeypatch):
    source = project(tmp_path)
    (source / 'tile.v').write_text('module compute_tile #(parameter WIDTH=2) '
        '(input [WIDTH-1:0] a, output [WIDTH-1:0] z); assign z=a; endmodule\n')
    (source / 'wrapper.v').write_text('module neutral_wrapper(input [3:0] data, output [3:0] status); '
        'compute_tile #(.WIDTH(4)) u_tile(.a(data), .z(status)); endmodule\n')
    pins = source / 'pins.cfg'
    original = '#S\na\\[0\\]\na\\[1\\]\n#NR\nz\\[0\\]\nz\\[1\\]\n'
    pins.write_text(original)
    sdc = source / 'child.sdc'
    constraints = 'set_output_delay -max 0.7 [get_ports {status[*]}]\n'
    sdc.write_text(constraints)
    path = source / 'child.json'
    raw = json.loads(path.read_text())
    raw.update(FP_PIN_ORDER_CFG='dir::pins.cfg', FALLBACK_SDC_FILE='dir::child.sdc')
    path.write_text(json.dumps(raw))
    native_run = adapters.Commands.run
    seen = []

    def inspect(commands, argv, **kwargs):
        if argv[0] == 'yosys':
            return native_run(commands, argv, **kwargs)
        child = Path(argv[2])
        config = json.loads((child / 'work/flow/native_overrides.json').read_text())
        assert config['SYNTH_PARAMETERS'] == ['WIDTH=4']
        order = Path(config['FP_PIN_ORDER_CFG']).read_text()
        assert order == '#S\na\\[0\\]\na\\[1\\]\n\na\\[2\\]\na\\[3\\]\n#NR\nz\\[0\\]\nz\\[1\\]\n\nz\\[2\\]\nz\\[3\\]\n'
        assert macros.paths(config['FALLBACK_SDC_FILE'])[0].read_text() == constraints.replace('status', 'z')
        assert any(p.read_text() == constraints.replace('status', 'z') for p in (child / 'input').rglob('*.sdc'))
        seen.append(child)
        return subprocess.CompletedProcess(argv, 9, '', 'native input staging inspected')

    monkeypatch.setattr(adapters.Commands, 'run', inspect)
    commands = adapters.Commands(tmp_path)
    result = macros.produce(tmp_path, tmp_path, commands, {'pdk': 'sky130A', 'top_name': 'neutral_wrapper'})
    assert seen and result['exit_code'] == 9
    assert pins.read_text() == original and sdc.read_text() == constraints


def test_ambiguous_parent_aliases_and_slices_are_not_guessed():
    source = {'kind': 'Port', 'name': 'source', 'type': 'logic[3:0]', 'internalSymbol': '10 source'}
    def child(target, expr):
        port = {'kind': 'Port', 'name': target, 'type': 'logic[3:0]'}
        return {'kind': 'Instance', 'body': {'name': 'tile', 'members': [port]},
                'connections': [{'port': port, 'expr': expr}]}
    def parent(children):
        return {'kind': 'Instance', 'body': {'name': 'wrapper', 'members': [source, *children]}}
    named = {'kind': 'NamedValue', 'symbol': '10 source'}
    assert prepare.port_bindings(parent([child('sink', named)]), 'wrapper', 'tile') == {'source': 'sink'}
    assert prepare.port_bindings(parent([child('sink', named), child('other', named)]), 'wrapper', 'tile') == {}
    assert prepare.port_bindings(parent([child('sink', {'kind': 'RangeSelect', 'value': named})]), 'wrapper', 'tile') == {}
