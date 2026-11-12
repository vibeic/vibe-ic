from __future__ import annotations

import ast
import json
from pathlib import Path
import re


def interface_only(bench, ports):
    tree = ast.parse(Path(bench).read_text())
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    definitions = {node.name: node for node in tree.body
                   if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))}

    def dut(node):
        return (isinstance(node, ast.Name) and node.id == 'dut'
                or isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == 'self' and node.attr == 'dut')

    def local_argument(call, argument):
        definition = definitions.get(call.func.id) if isinstance(call.func, ast.Name) else None
        if isinstance(definition, ast.ClassDef):
            definition = next((node for node in definition.body
                               if isinstance(node, ast.FunctionDef) and node.name == '__init__'), None)
            arguments = definition.args.args[1:] if definition else []
        else:
            arguments = definition.args.args if definition else []
        if argument in call.args:
            index = call.args.index(argument)
            return index < len(arguments) and arguments[index].arg == 'dut'
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and dut(node.value) and node.attr in ports:
            parent = parents.get(node)
            if not (isinstance(parent, ast.Attribute) and parent.attr == 'value'):
                return False
        if dut(node) and isinstance(node.ctx, ast.Load):
            parent = parents.get(node)
            if isinstance(parent, ast.Attribute) and parent.attr in {*ports, '_log'}:
                continue
            if (isinstance(parent, ast.Assign) and len(parent.targets) == 1
                    and dut(parent.targets[0])):
                continue
            if isinstance(parent, ast.Call) and local_argument(parent, node):
                continue
            return False
        if isinstance(node, ast.Attribute) and node.attr == 'value':
            if not (isinstance(node.value, ast.Attribute) and dut(node.value.value)
                    and node.value.attr in ports):
                return False
    return True


def routed_core(project, directory, state, config, commands):
    import sdf_gate_sim as native
    from _pad_ring import parse_lef_macro_classes
    from flow_chip_inputs import _paths
    from flow_native_adapters import _word
    from flow_native_verification import gls_signal_netlist

    project, directory = Path(project), Path(directory)
    raw = Path(state['nl']).read_text()
    used = native.netlist_used_cells(raw)
    declared = [Path(path) for key in ('CELL_VERILOG_MODELS', 'PAD_VERILOG_MODELS')
                for path in config.get(key) or []]
    closure = native.verilog_model_closure(declared, used)
    signal, _, _ = gls_signal_netlist(directory, state['nl'], raw, used, closure, config, commands)
    binding = native.declared_dut_binding(project, None, raw)
    prepared = json.loads((project / 'work/flow/chip/preparation.json').read_text())
    pad_types = {name for path in _paths(config.get('PAD_LEFS')) if path.is_file()
                 for name in parse_lef_macro_classes(path.read_text())}
    if not pad_types or any(pad['master'] not in pad_types for pad in prepared['pads'].values()):
        raise ValueError('Routed-core extraction needs every declared pad master in native PAD_LEFS.')
    script, graph = directory / 'routed_core.ys', directory / 'routed_chip.json'
    script.write_text(f"read_verilog -sv -icells {_word(signal)}\n"
                      f"hierarchy -top {config['DESIGN_NAME']}\nflatten\nwrite_json {_word(graph)}\n")
    completed = commands.run(['yosys', '-s', script])
    if completed is None or completed.returncode or not graph.is_file():
        raise ValueError('Native routed chip elaboration did not complete.')
    design = json.loads(graph.read_text())
    module = design['modules'][config['DESIGN_NAME']]
    cells, ports = module['cells'], {}
    paths = []
    for port in prepared['ports']:
        name, width, direction = port['name'], port['width'], port['direction']
        if direction not in {'input', 'output'}:
            raise ValueError(f'Routed core has an unsupported bidirectional boundary: {name}.')
        package = binding['port_map'][name]
        outer = module['ports'][package]
        bits = [None] * width
        for instance, pad in prepared['pads'].items():
            if not pad.get('core_pin'):
                continue
            match = re.fullmatch(re.escape(package) + r'(?:\[([0-9]+)\])?', pad['port'])
            if match is None:
                continue
            offset = int(match[1]) - outer.get('offset', 0) if match[1] is not None else 0
            if outer.get('upto'):
                offset = width - 1 - offset
            cell = cells.get(instance)
            if cell is None or cell['type'] != pad['master'] or pad['direction'] != direction:
                raise ValueError(f'Declared pad differs from routed instance {instance}.')
            inner = cell['connections'].get(pad['core_pin'], [])
            terminal = cell['connections'].get(pad['terminal'], [])
            if (not 0 <= offset < width or len(inner) != 1 or terminal != [outer['bits'][offset]]
                    or bits[offset] is not None):
                raise ValueError(f'Pad boundary is not a unique routed bit: {instance}.')
            bits[offset] = inner[0]
            paths.append({'instance': instance, 'port': pad['port'], 'direction': direction,
                          'core_pin': pad['core_pin'], 'terminal': pad['terminal'], 'bit': inner[0]})
        if any(bit is None for bit in bits) or direction == 'input' and any(type(bit) is not int for bit in bits):
            raise ValueError(f'Routed core port has an incomplete or constant input boundary: {name}.')
        ports[name] = {'direction': direction, 'bits': bits}
        for key in ('offset', 'upto'):
            if key in outer:
                ports[name][key] = outer[key]
        module['netnames'][name] = {'hide_name': 0, 'bits': bits, 'attributes': {}}
    removed = {name: cell['type'] for name, cell in cells.items() if cell['type'] in pad_types}
    module['cells'] = {name: cell for name, cell in cells.items() if name not in removed}
    module['ports'] = ports
    design['modules'] = {binding['from']: module}
    core_json, core_verilog = directory / 'routed_core.json', directory / 'routed_core.v'
    core_json.write_text(json.dumps(design) + '\n')
    script = directory / 'write_core.ys'
    script.write_text(f'read_json {_word(core_json)}\nwrite_verilog -noattr {_word(core_verilog)}\n')
    completed = commands.run(['yosys', '-s', script])
    if completed is None or completed.returncode or not core_verilog.is_file():
        raise ValueError('Native routed core export did not complete.')
    report = directory / 'core_boundary.json'
    report.write_text(json.dumps({'binding': binding, 'paths': paths, 'removed_pad_instances': removed,
                                  'retained_cells': len(module['cells'])}, indent=2) + '\n')
    return core_verilog, binding['from'], paths, report


def pad_path_test(directory, top, paths, period_ns, chip_ports):
    import sdf_gate_sim as native

    def hierarchy(instance, pin):
        return 'dut.\\' + instance + ' .' + pin

    inputs = {native._net_bit(path['port'])[0] for path in paths if path['direction'] == 'input'}
    signals, drivers, declarations, connections = {}, {}, [], []
    for index, (name, port) in enumerate(chip_ports.items()):
        width, offset = len(port['bits']), port.get('offset', 0)
        bounds = (offset, offset + width - 1) if port.get('upto') else (offset + width - 1, offset)
        size = f'[{bounds[0]}:{bounds[1]}] ' if width > 1 else ''
        signal = signals[name] = f'flow_port_{index}'
        declarations.append(f'wire {size}{signal};')
        connections.append(f'.\\{name} ({signal})')
        if name in inputs:
            driver = drivers[name] = f'flow_drive_{index}'
            declarations.extend([f'reg {size}{driver};', f'assign {signal}={driver};'])

    def port_bit(path, driving=False):
        name, index = native._net_bit(path['port'])
        base = drivers[name] if driving else signals[name]
        return base + (f'[{index}]' if len(chip_ports[name]['bits']) > 1 else '')

    body = ['`timescale 1ns/1ps', 'module flow_pad_paths;', *declarations,
            f'{top} dut(' + ','.join(connections) + ');', 'integer checked=0;', 'initial begin']
    body.extend(f"{driver}='0;" for driver in drivers.values())
    body.append(f'#{period_ns};')
    for path in paths:
        source = (port_bit(path, driving=True) if path['direction'] == 'input'
                  else hierarchy(path['instance'], path['core_pin']))
        target = (hierarchy(path['instance'], path['core_pin']) if path['direction'] == 'input'
                  else port_bit(path))
        for value in (0, 1):
            drive = '' if path['direction'] == 'input' else 'force '
            message = json.dumps(f"Pad path mismatch: {path['port']}")
            body.extend([f"{drive}{source}=1'b{value};", f'#{period_ns};',
                         f"if ({target} !== 1'b{value}) begin",
                         '$display("ORACLE_TB_DONE pass=0/1");', f'$fatal(1,{message}); end'])
        body.append('checked=checked+1;')
        if path['direction'] == 'output':
            body.append(f'release {source};')
    body.extend([f'$display("PAD_PATHS_CHECKED %0d/{len(paths)}",checked);',
                 '$display("ORACLE_TB_DONE pass=1/1"); $finish;', 'end', 'endmodule'])
    path = Path(directory) / 'flow_pad_paths.v'
    path.write_text('\n'.join(body) + '\n')
    return path


def declared_benches(project, benches):
    """The benches the documents declare as test cases, each with where it is declared.

    A bench is a declared case when its file name is the name of a case in the
    documents' verification plan (L10). Nothing else selects it: not its
    language, not its length.
    """
    from testbench_gen import load_l10_cases

    cases = {str(case.get('name', '')): case for case in load_l10_cases(Path(project)) or []}
    selected = []
    for bench in benches:
        case = cases.get(bench.stem)
        if not case:
            continue
        source = str(case.get('evidence') or 'L10_TEST_CASES.json')
        document = Path(project) / source.split(' ', 1)[0]
        if document.is_file():
            line = next((number for number, text in enumerate(document.read_text(errors='replace').splitlines(), 1)
                         if bench.stem in text), None)
            if line:
                source = f"{source.split(' ', 1)[0]}:{line}"
        selected.append((bench, source))
    return selected


def _produce_directed_benches(project, directory):
    import _path_layout as layout
    from stated_vector_bus_oracle_gen import stated_answer, stated_message
    from testbench_gen import _emit_case_stated_vector_bus, load_l10_cases, producer_scope

    cases = load_l10_cases(project) or []
    if not cases:
        return [], None
    report = {'scope': producer_scope(cases, kind=None), 'stated_vector_unbound': []}
    top, surface, refusal = None, [], ''
    try:
        l9 = json.loads((layout.generated_docs_dir(project) / 'L9_INTEGRATION_SPEC.json').read_text())
        top = l9['top_module']
        ports = l9.get('top_ports') or l9.get('ports')
        if not isinstance(top, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', top):
            raise ValueError('L9 does not declare a legal logical top module')
        if not isinstance(ports, list) or not ports:
            raise ValueError('L9 does not declare the logical port surface')
        names = set()
        for port in ports:
            name, direction, width = port['name'], port['direction'], port['width']
            if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name)
                    or name in names or direction not in {'input', 'output', 'inout'}
                    or type(width) is not int or width < 1):
                raise ValueError('L9 logical ports need unique names, directions and positive integer widths')
            names.add(name)
            if width > 1:
                msb, lsb = port['msb'], port['lsb']
                if type(msb) is not int or type(lsb) is not int or abs(msb - lsb) + 1 != width:
                    raise ValueError('L9 logical vector bounds disagree with its width')
                bounds = f'[{msb}:{lsb}]'
            else:
                bounds = ''
            surface.append((direction, bounds, name))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        refusal = 'Declared L9 logical surface unavailable: ' + str(exc)
    output = directory / 'directed_cases'
    output.mkdir(exist_ok=True)
    report.update(dut_module=top, dut_resolution=refusal or 'declared L9 logical surface')
    selected = []
    names = [case.get('name') for case in cases]
    for case in cases:
        name = case.get('name')
        try:
            answer, why = stated_answer(case)
            message, message_why = stated_message(case)
        except (AttributeError, TypeError, ValueError) as exc:
            report['stated_vector_unbound'].append({'case': name, 'reason': 'Declared literal unavailable: ' + str(exc)})
            continue
        if answer is not None:
            why = message_why if message is None else ''
        if message and message['kind'] == 'repeat':
            why = 'Repeat payload remains in the complete functional suite'
        why = why or refusal
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) or names.count(name) != 1:
            why = 'Declared case needs an exact unique legal name'
        if why:
            report['stated_vector_unbound'].append({'case': name, 'reason': why})
            continue
        bench = _emit_case_stated_vector_bus(project, case, top, surface, output, report)
        if bench is not None:
            selected.append(bench)
    path = output / 'producer.json'
    path.write_text(json.dumps(report, indent=2) + '\n')
    return selected, path


def run(project, directory, tool, commands, *, state, config):
    from decimal import Decimal
    import sdf_gate_sim as native
    from flow_native_adapters import testbenches
    from flow_native_verification import gls

    project, directory = Path(project), Path(directory)
    benches = testbenches(project, tool)
    if not benches or not state or not state.get('nl') or not state.get('sdf'):
        return commands.result(detail='Split GLS needs the native State and existing complete testbench suite.')
    functional_state, functional_config = dict(state), dict(config)
    reports, paths, pad_test = [], [], None
    try:
        # The documents decide which cases run with SDF. When they declare
        # none that the suite delivers, the whole suite does, with any case
        # the stated-vector producer can build from the documents.
        declared, produced = declared_benches(project, benches), []
        if declared:
            timing = [bench for bench, _ in declared]
        else:
            produced, producer = _produce_directed_benches(project, directory)
            reports.extend([*produced, *([producer] if producer else [])])
            timing = [*benches, *produced]
        replayed = list(timing)
        chip = project / 'work/flow/chip'
        # Retained chip inputs do not make a Classic hard macro a pad wrapper.
        # The selected native config owns the simulation subject.
        if ((chip / 'preparation.json').is_file()
                and json.loads((chip / 'config.json').read_text())['DESIGN_NAME']
                == config['DESIGN_NAME']):
            core, top, paths, report = routed_core(project, directory, state, config, commands)
            reports.extend([core, report])
            functional_state['nl'] = str(core)
            functional_config.update(DESIGN_NAME=top, PAD_VERILOG_MODELS=[])
            sdfs = state['sdf'] if isinstance(state['sdf'], dict) else {'default': state['sdf']}
            sdc = state.get('sdc') or config.get('SIGNOFF_SDC_FILE') or config.get('PNR_SDC_FILE')
            if not sdc:
                raise ValueError('The native chip pad-path test needs its SDC clock period.')
            clocks = native.declared_sdc_clocks(Path(sdc), [Path(next(iter(sdfs.values()))).read_text()])
            if not clocks['clocks_s']:
                raise ValueError('The native chip pad-path test has no declared SDC clock.')
            period = format(max(Decimal(str(value)) for value in clocks['clocks_s'].values()) / Decimal('1e-9'), 'f')
            chip_ports = json.loads((directory / 'routed_chip.json').read_text())['modules'][config['DESIGN_NAME']]['ports']
            pad_test = pad_path_test(directory, config['DESIGN_NAME'], paths, period, chip_ports)
            timing = [pad_test, *timing]
    except (OSError, ValueError, KeyError) as exc:
        return commands.result(reports=reports, detail=str(exc))
    base = {key: value for key, value in tool.items() if key != 'functional_simulator'}
    timing_dir = directory / 'timing'
    timing_dir.mkdir(exist_ok=True)
    timing_result = gls(project, timing_dir,
                        {**base, 'pad_path_testbench': str(pad_test), 'testbenches': list(map(str, timing))},
                        type(commands)(timing_dir), state=state, config=config)
    results = [timing_result]
    if any(row['status'] == 'FAIL' for row in timing_result.get('native_steps', [])):
        results.append({'metrics': {}, 'reports': [], 'tool_seconds': 0,
            'native_steps': [{'name': 'Verilator.GLS', 'testbench': str(bench),
                'ran': False, 'exit_code': None, 'status': 'NOT_MEASURED',
                'detail': 'Not launched after the native timing arm failed; full functional coverage is unmeasured.'}
                for bench in benches]})
    else:
        functional_dir = directory / 'functional'
        functional_dir.mkdir(exist_ok=True)
        results.append(gls(project, functional_dir,
            {**base, 'simulator': 'verilator', 'corners': None, 'stop_on_failure': False,
             'testbenches': list(map(str, benches))}, type(commands)(functional_dir),
            state=functional_state, config=functional_config))
    rows = []
    for result in results:
        rows.extend(result.get('native_steps') or [{'name': 'GLS', 'ran': False, 'exit_code': None,
                                                   'status': 'NOT_MEASURED', 'detail': result.get('detail', '')}])
        reports.extend(result['reports'])
        commands.seconds += result['tool_seconds']
    summary = directory / 'workload.json'
    summary.write_text(json.dumps({'functional_testbenches': list(map(str, benches)),
        'timing_testbenches': list(map(str, timing)),
        'timing_suite': ('document-declared cases' if declared else
                         'whole suite' + (f' and {len(produced)} produced directed case(s)' if produced else '')),
        'timing_selection_sources': {bench.name: source for bench, source in declared},
        'zero_delay_only': [str(bench) for bench in benches if bench not in replayed],
        'signal_pad_paths': len(paths),
        'functional_scope': 'routed core' if paths else 'native netlist',
        'timing_scope': 'native chip and pad models' if paths else 'native netlist',
        'native_steps': rows}, indent=2) + '\n')
    metrics = {key: value for key, value in timing_result['metrics'].items()
               if key in {'sdf_delays_applied', 'sdf_annotation_errors'}}
    counts = [result['metrics'].get('gls_failures') for result in results]
    if all(count is not None for count in counts) or any(count for count in counts if count is not None):
        metrics.update(dict.fromkeys({'gls_failures', 'final_gls_function_timing_errors',
                                     tool.get('metric', 'gls_failures')}, sum(count or 0 for count in counts)))
    corners = list(dict.fromkeys(row['corner'] for row in timing_result.get('native_steps', []) if row.get('corner')))
    zero_only = [bench.name for bench in benches if bench not in replayed]
    if declared:
        scope = ('SDF replay (Icarus) of the test cases the documents declare: '
                 + ', '.join(f'{bench.name} ({source})' for bench, source in declared) + '. '
                 + ('Zero delay only (Verilator), NOT replayed with SDF: ' + ', '.join(zero_only) + '.'
                    if zero_only else 'No bench runs at zero delay only.'))
    else:
        scope = ('The documents declare no test case that the suite delivers, so SDF replay (Icarus) runs the '
                 'whole suite: ' + ', '.join(bench.name for bench in replayed) + '. No bench runs at zero delay only.')
    combined = commands.result(metrics, [*reports, summary],
        scope + ' Corners replayed with SDF: ' + (', '.join(corners) or 'none') + '. Every declared signal pad '
        'path is replayed too. The whole suite also runs in compiled zero-delay simulation. Both arms must '
        'pass; unexecuted or undecided checks remain NOT_MEASURED. Failure counts cover completed runs only.')
    combined.update(ran=any(row['ran'] for row in rows),
                    exit_code=next((result.get('exit_code') for result in results if result.get('exit_code')), 0),
                    native_steps=rows)
    return combined
