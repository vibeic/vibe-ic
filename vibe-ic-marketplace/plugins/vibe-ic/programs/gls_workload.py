from __future__ import annotations

import ast
import json
import os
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


def _unsupported_only_compile(result):
    """Verilator's own "not implemented" verdict, read from its compile logs.

    `%Error-UNSUPPORTED` is Verilator's name for an error that "a construct
    might be legal according to IEEE but is not currently supported by
    Verilator" (Verilator docs/guide/warnings.rst, option UNSUPPORTED; code
    E_UNSUPPORTED in src/V3Error.h): a tool limit, not a finding about the
    design. Verilator ends every failed compile with `Exiting due to N
    error(s)` (src/V3Error.cpp) or, at --error-limit (default 50,
    docs/guide/exe_verilator.rst), `Exiting due to too many errors`. A compile that
    fails with nothing but that class measured nothing, so the arm is
    NOT_MEASURED (no credit); the Icarus SDF replay still simulates every
    construct and decides the row. Anything else (another %Error class, the
    `too many errors` stop, a crash, an error count that is not exactly the
    UNSUPPORTED lines, a fatal warning) returns None: the compile failed as on main.
    """
    rows = result.get('native_steps') or []
    if not rows or any(row['status'] != 'FAIL' or row.get('tests')
                       or not row.get('compile_exit_code') for row in rows):
        return None
    errors = []
    for report in result.get('reports', []):
        path = Path(report)
        if path.suffix != '.log' or not path.is_file():
            continue
        found, summary = [], []
        for line in path.read_text(errors='replace').splitlines():
            if not re.match(r'%Error\b', line):
                continue
            exiting = re.fullmatch(r'%Error: Exiting due to (\d+) error\(s\)', line)
            if exiting:
                summary.append(int(exiting[1]))
            elif re.match(r'%Error-UNSUPPORTED:\s+.+?:\d+(?::\d+)?:\s', line):
                found.append(line)
            else:
                return None
        if found and summary != [len(found)]:
            return None
        if summary and not found:
            return None
        errors.extend(found)
    return '\n'.join(dict.fromkeys(errors)) or None


def left_out_detail(left_out):
    """The row's statement of what automatic discovery left out (pure)."""
    if not left_out:
        return ''
    return (f' Testbench discovery left out {len(left_out)} file(s) the full-stack producer wrote '
            '(design_release, a later row: case benches, logs and trace dumper): '
            + ', '.join(map(str, left_out)) + '.')


def run(project, directory, tool, commands, *, state, config):
    from flow_native_adapters import testbenches, testbenches_left_out
    from flow_native_verification import gls

    project, directory = Path(project), Path(directory)
    benches = testbenches(project, tool)
    left_out = testbenches_left_out(project, tool)
    if not benches or not state or not state.get('nl') or not state.get('sdf'):
        return commands.result(detail='Split GLS needs the native State and existing complete testbench suite.'
                               + left_out_detail(left_out))
    reports = []
    try:
        # The documents decide which cases run with SDF. When they declare
        # none that the suite delivers, the whole suite does, with any case
        # the stated-vector producer can build from the documents.
        chip_config = project / 'work/flow/chip/config.json'
        chip_record = project / 'reports/phase3/io_pad_chip_top.json'
        chip = ((chip_config.is_file() and json.loads(chip_config.read_text()).get('DESIGN_NAME')
                 == config['DESIGN_NAME']) or
                (chip_record.is_file() and json.loads(chip_record.read_text()).get('chip_top_module')
                 == config['DESIGN_NAME']))
        declared, produced = declared_benches(project, benches), []
        if declared:
            timing = [bench for bench, _ in declared]
        else:
            produced, producer = _produce_directed_benches(project, directory)
            reports.extend([*produced, *([producer] if producer else [])])
            timing = [*benches, *produced]
        if chip:
            timing = list(dict.fromkeys([*benches, *timing]))
    except (OSError, ValueError, KeyError) as exc:
        return commands.result(reports=reports, detail=str(exc))
    # A bounded run of named cases (VIBEIC_GLS_CASES, bench file names): the
    # same formal path on fewer cases. Every case left out is NOT_MEASURED.
    named = os.environ.get('VIBEIC_GLS_CASES')
    subset_left_out = []
    if named is not None:
        names = {name.strip() for name in named.split(',') if name.strip()}
        suite = list(dict.fromkeys([*benches, *timing]))
        unknown = sorted(names - {bench.name for bench in suite})
        timing = [bench for bench in timing if bench.name in names]
        if unknown or not timing:
            return commands.result(reports=reports, detail=(
                f'VIBEIC_GLS_CASES={named!r} must name SDF-replayed cases of this suite'
                + (f'; unknown: {", ".join(unknown)}' if unknown else '') + '. Suite: '
                + ', '.join(bench.name for bench in suite) + '.'))
        benches = [bench for bench in benches if bench.name in names]
        subset_left_out = [bench for bench in suite if bench.name not in names]
    replayed = list(timing)
    base = {key: value for key, value in tool.items() if key != 'functional_simulator'}
    timing_dir = directory / 'timing'
    timing_dir.mkdir(exist_ok=True)
    from gls_synchronizer_convention import qualified_first_stages

    timing_result = gls(project, timing_dir,
                        {**base, 'testbenches': list(map(str, timing))},
                        type(commands)(timing_dir), state=state, config=config,
                        first_stage_selection=qualified_first_stages(project))
    results = [timing_result]
    if any(row['status'] == 'FAIL' for row in timing_result.get('native_steps', [])):
        results.append({'metrics': {}, 'reports': [], 'tool_seconds': 0,
            'native_steps': [{'name': 'Verilator.GLS', 'testbench': str(bench),
                'ran': False, 'exit_code': None, 'status': 'NOT_MEASURED',
                'detail': 'Not launched after the native timing arm failed; full functional coverage is unmeasured.'}
                for bench in benches]})
    elif benches:
        functional_dir = directory / 'functional'
        functional_dir.mkdir(exist_ok=True)
        functional = gls(project, functional_dir,
            {**base, 'simulator': 'verilator', 'corners': None, 'stop_on_failure': False,
             'dump_activity': False,
             'testbenches': list(map(str, benches))}, type(commands)(functional_dir),
            state=state, config=config)
        reason = _unsupported_only_compile(functional) if chip else None
        if reason:
            # The compiler ran; the compiled simulation did not. Its rejected
            # models and error remain in the native reports, with no PASS credit.
            functional = {**functional, 'metrics': {}, 'exit_code': None,
                'unsupported_compile': reason,
                'native_steps': [{**row, 'native_compile_status': row['status'],
                    'native_compile_exit_code': row.get('compile_exit_code'), 'compile_ran': row['ran'],
                    'status': 'NOT_MEASURED', 'ran': False, 'exit_code': None,
                    'detail': reason} for row in functional['native_steps']]}
        results.append(functional)
    measured = [result for result in results if not result.get('unsupported_compile')]
    rows, not_run = [], []
    for result in results:
        selected = not_run if result.get('unsupported_compile') else rows
        selected.extend(result.get('native_steps') or [{'name': 'GLS', 'ran': False, 'exit_code': None,
                                                   'status': 'NOT_MEASURED', 'detail': result.get('detail', '')}])
        reports.extend(result['reports'])
        commands.seconds += result['tool_seconds']
    rows.extend({'name': 'GLS case subset', 'testbench': str(bench), 'ran': False, 'exit_code': None,
                 'status': 'NOT_MEASURED',
                 'detail': 'Left out by the named case subset VIBEIC_GLS_CASES; not simulated.'}
                for bench in subset_left_out)
    missing_corners = []
    if tool.get('corners') == 'all':
        from timing_corner_coverage import timeable_corners
        sdf = state['sdf']
        exported = sdf if isinstance(sdf, dict) else {'default': sdf}
        missing_corners = [corner for corner in timeable_corners(config, state['nl'], state.get('json_h'))
                           if not exported.get(corner)]
    rows.extend({'name': 'Icarus.GLS', 'corner': corner, 'ran': False, 'exit_code': None,
                 'status': 'NOT_MEASURED', 'detail': 'No native SDF export for this STA corner.'}
                for corner in missing_corners)
    summary = directory / 'workload.json'
    summary.write_text(json.dumps({'functional_testbenches': list(map(str, benches)),
        'discovery_left_out': list(map(str, left_out)),
        'named_case_subset_left_out': list(map(str, subset_left_out)),
        'timing_testbenches': list(map(str, timing)),
        'timing_suite': ('whole routed chip suite' if chip else 'document-declared cases' if declared else
                         'whole suite' + (f' and {len(produced)} produced directed case(s)' if produced else '')),
        'timing_selection_sources': {bench.name: source for bench, source in declared},
        'zero_delay_only': [str(bench) for bench in benches if bench not in replayed],
        'functional_scope': 'native netlist with cell and pad models',
        'timing_scope': 'native netlist with cell and pad models',
        'metric_engines': {'gls_failures': list(dict.fromkeys(
            row['name'] for result in measured for row in result.get('native_steps', []) if row['ran'])),
            'sdf_delays_applied': ['Icarus.GLS'], 'sdf_annotation_errors': ['Icarus.GLS']},
        'self_check_population': [{'engine': row['name'], 'testbench': row.get('testbench'),
            'corner': row.get('corner'), 'tests': row['tests'], 'passed': row.get('passed'),
            'failures': row.get('failures')} for result in measured
            for row in result.get('native_steps', []) if row['ran'] and 'tests' in row],
        'case_reuse': {'simulated': sum(1 for row in rows if row['ran']),
                       'reused': sum(1 for row in rows if row.get('reused_from'))},
        'reused_population': [{'engine': row['name'], 'testbench': row.get('testbench'), 'corner': row.get('corner'),
            'tests': row.get('tests'), 'passed': row.get('passed'), 'failures': row.get('failures'),
            'reused_from': row['reused_from']} for row in rows if row.get('reused_from')],
        'comparison_population': {'status': 'NOT_MEASURED',
            'reason': 'Native case verdicts do not measure executed comparison population.'},
        'native_steps': rows, 'not_run_arms': not_run}, indent=2) + '\n')
    metrics = {key: value for key, value in timing_result['metrics'].items()
               if key in {'sdf_delays_applied', 'sdf_annotation_errors', 'power_up_supply_tied_enable_pads',
                           'power_up_supply_only_instances_not_simulated'}}
    counts = [result['metrics'].get('gls_failures') for result in measured]
    if ((not missing_corners and all(count is not None for count in counts))
            or any(count for count in counts if count is not None)):
        metrics.update(dict.fromkeys({'gls_failures', 'final_gls_function_timing_errors',
                                     tool.get('metric', 'gls_failures')}, sum(count or 0 for count in counts)))
    corners = list(dict.fromkeys(row['corner'] for row in timing_result.get('native_steps', []) if row.get('corner')))
    zero_only = [bench.name for bench in benches if bench not in replayed]
    if chip:
        scope = 'Every routed chip bench case is replayed with SDF on Icarus: ' + ', '.join(bench.name for bench in replayed) + '.'
    elif declared:
        scope = ('SDF replay (Icarus) of the test cases the documents declare: '
                 + ', '.join(f'{bench.name} ({source})' for bench, source in declared) + '. '
                 + ('Zero delay only (Verilator), NOT replayed with SDF: ' + ', '.join(zero_only) + '.'
                    if zero_only else 'No bench runs at zero delay only.'))
    else:
        scope = ('The documents declare no test case that the suite delivers, so SDF replay (Icarus) runs the '
                 'whole suite: ' + ', '.join(bench.name for bench in replayed) + '. No bench runs at zero delay only.')
    combined = commands.result(metrics, [*reports, summary],
        scope + ' Corners replayed with SDF: ' + (', '.join(corners) or 'none')
        + ('. Verilator simulation not run: ' + results[-1]['unsupported_compile']
           + '. Failures and native case population come from the complete Icarus replay.'
           if results[-1].get('unsupported_compile') else
           '. The whole suite also runs in compiled zero-delay simulation. Both arms must pass; '
           'unexecuted or undecided checks remain NOT_MEASURED.')
        + ' Failure counts cover completed runs only.' + left_out_detail(left_out)
        + (' Native SDF exports missing for: ' + ', '.join(missing_corners) + '.' if missing_corners else '')
        + (f' Named case subset (VIBEIC_GLS_CASES): {len(subset_left_out)} case(s) left out and NOT_MEASURED: '
           + ', '.join(bench.name for bench in subset_left_out) + '.' if subset_left_out else ''))
    import gls_synchronizer_convention as first_stage
    relieved, disclosed = first_stage.row_disclosure(rows)
    combined['metrics'].update(relieved)
    # The timing arm's power-up phase (pad_ring_power_up) stays named in the row detail.
    combined['detail'] = timing_result.get('power_up_detail', '') + disclosed + combined['detail']
    from sdf_gate_sim import clamped_limit_disclosure
    clamped, clamped_detail = clamped_limit_disclosure(rows)
    combined['metrics'].update(clamped)
    combined['detail'] += clamped_detail
    if any(row.get('reason') == 'gls_timing_checks_skipped' for row in rows):
        combined['detail'] += ' Dynamic timing is NOT_MEASURED: gls_timing_checks_skipped.'
    reused = [row for row in rows if row.get('reused_from')]
    if reused:
        combined['detail'] += (f' {len(reused)} SDF case(s) were not simulated here: each takes the native result '
                               f'of {reused[0]["reused_from"]["step"]} because every case input is identical '
                               f'(row field reused_from); {sum(1 for row in rows if row["ran"])} case(s) simulated.')
    # A taken case ran in the step it came from (row reused_from), not here; the step has a native result.
    combined.update(ran=any(row['ran'] or row.get('reused_from') for row in rows),
                    exit_code=next((result.get('exit_code') for result in results if result.get('exit_code')), 0),
                    native_steps=rows)
    return combined
