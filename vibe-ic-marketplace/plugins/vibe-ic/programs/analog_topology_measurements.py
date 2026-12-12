"""Native topology measurements and the bounds named by their design documents.

ngspice owns OP/noise numbers. This glue selects explicitly declared probes,
reads the native reports and applies source bounds; design allocations never
become acceptance limits. The SINAD conversion is a necessary noise condition,
not an ENOB measurement.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re


def _path(project, value):
    path = Path(value)
    return path if path.is_absolute() else project / path


def _clock_port(topology):
    """The declared clock role, independently of pin/source naming."""
    port = (topology.get('testbench') or {}).get('clock_port')
    if port is None:
        port = (topology.get('loop_probe') or {}).get('clock_port')
    if port is None:
        return None
    ports = [p.casefold() for p in topology.get('ports') or []]
    rails = {p.casefold() for p in (topology.get('rails') or {}).values()}
    if not isinstance(port, str) or port.casefold() not in ports or port.casefold() in rails:
        raise ValueError('declared clock role must name a non-rail block port')
    return ports.index(port.casefold())


def _clock_periods(text, block, topology):
    """Periods of native sources wired to the explicitly declared clock role."""
    from analog_a7_post_layout_emit import _joined_lines
    from analog_poweron_sequence import _PULSE, deck_code_only, si_seconds

    clock_port = _clock_port(topology)
    if clock_port is None:
        return []
    nodes, depth, top_lines = set(), 0, []
    code = '\n'.join(_joined_lines(deck_code_only(text)))
    for line in code.splitlines():
        fields = line.split()
        token = fields[0].casefold() if fields else ''
        if token == '.subckt':
            depth += 1
        elif token == '.ends':
            depth -= 1
        elif not depth:
            top_lines.append(line)
            if token.startswith('x'):
                positional = [f for f in fields[1:] if '=' not in f]
                if positional and positional[-1].casefold() == block.casefold() and clock_port < len(positional)-1:
                    nodes.add(positional[clock_port].casefold())
    nodes.discard('0')
    periods = set()
    for pulse in _PULSE.finditer('\n'.join(top_lines)):
        arguments = [a for a in re.split(r'[\s,]+', pulse.group(8).strip()) if a]
        if nodes.intersection((pulse.group(4).casefold(), pulse.group(6).casefold())) and len(arguments) >= 7:
            period = si_seconds(arguments[6])
            if period is None or period <= 0:
                raise ValueError('declared clock port has no readable periodic native stimulus')
            periods.add(period)
    return sorted(periods)


def _transient_deck(text, block, measurements, options=(), *, topology):
    """Clocked operation of the delivered deck over the declared windows."""
    from analog_meas_from_spec_gen import measurement_commands
    from analog_native_front import _circuit_cards
    from analog_poweron_sequence import _TRAN, deck_code_only

    declared = _TRAN.search(deck_code_only(text))
    if not declared:
        raise ValueError('delivered deck declares no transient step')
    periods = _clock_periods(text, block, topology)
    if _clock_port(topology) is not None and not periods:
        raise ValueError('declared clock port has no readable periodic native stimulus')
    stop = max(binding['to_s'] for binding in measurements.values())
    saves, controls = set(), []
    for key, binding in measurements.items():
        commands, _ = measurement_commands(key, binding, stop_s=stop)
        for period in periods:
            cycles = (binding['to_s'] - binding['from_s']) / period
            if abs(cycles - round(cycles)) > 1e-6 or round(cycles) < 1:
                raise ValueError('transient window must span whole clock periods')
        saves.update(v.casefold() for v in re.findall(r'(?i)\b[iv]\([^()\s]+\)', binding['expression']))
        controls.extend(commands)
    if not saves:
        raise ValueError('transient measurement names no native vector')
    for option in options:
        if not re.fullmatch(r'[A-Za-z_]\w*(=[-+.\w]+)?', option):
            raise ValueError('simulator option must be one native name or name=value')
    return '\n'.join(_circuit_cards(text) + [f'.options {option}' for option in options]
        + ['.save ' + ' '.join(sorted(saves)), '.control',
        'set numdgt=15', f'tran {declared.group(2)} {stop:.17g}', *controls, 'quit', '.endc', '.end', ''])


def run_points(project, points, destination, run):
    """Use the delivered circuit, explicit corner/temperature and native analysis."""
    from analog_real_corner_sweep import build_design_deck
    from analog_native_front import _op_deck

    rows = []
    for index, point in enumerate(points):
        bdir = project / 'phase3/analog' / point['block']
        directory = destination / str(point.get('id', index))
        directory.mkdir(parents=True, exist_ok=True)
        text, context = build_design_deck(project, point['block'],
            str(_path(project, point['model_library'])), point['mos_corner'],
            temp_c=point['temperature_c'])
        if text is None:
            raise ValueError(context.get('reason', 'native analysis input is missing'))
        block_topology = json.loads((bdir / 'topology.json').read_text())
        for source, value in (point.get('stimulus') or {}).items():
            text, count = re.subn(r'(?im)^(' + re.escape(source) + r'\s+\S+\s+\S+)\s+[^\n]+$',
                lambda m: f'{m[1]} {value}', text)
            if count != 1:
                raise ValueError('explicit stimulus source is not unique: ' + source)
        analyses = {str(b.get('analysis', '')).upper() for b in point['measurements'].values()}
        if analyses == {'TRAN'}:
            if 'supply_v' in point:
                raise ValueError('a transient point states its stimulus explicitly')
            text = _transient_deck(text, point['block'], point['measurements'],
                                   point.get('simulator_options') or (), topology=block_topology)
        else:
            text = _op_deck(text, topology=block_topology,
                            subckt=point['block'], measurements=point['measurements'])
        if 'supply_v' in point:
            source = point['supply_source']
            text, count = re.subn(r'(?im)^' + re.escape(source) + r'\s+(\S+)\s+(\S+)\s+[^\n]+$',
                lambda m: f'{source} {m[1]} {m[2]} dc {point["supply_v"]}', text)
            if count != 1:
                raise ValueError('explicit OP supply source is not unique')
        deck, log = directory / 'deck.sp', directory / 'ngspice.log'
        deck.write_text(text)
        execution = run('@ngspice', ['-b', '-o', log, deck], cwd=bdir, outputs=[deck, log])
        rows.append({'point': point, 'context': context, 'execution': execution})
    return {'rows': rows}


def measure(project, topology, destination, run):
    """Run declared points, or read explicitly retained native results (C7)."""
    from analog_real_corner_sweep import (_MEAS_LINE_RE, _KV_RE, native_meas_rows,
                                          _scan_analysis_failures)
    from analog_native_front import _op_values
    from analog_a3_netlist_emit import dc_op_rail_excursions

    values, outputs, reused, clocked_blocks = [], [], False, {}

    def clocked(block):
        if block not in clocked_blocks:
            path = project / 'phase3/analog' / block / 'topology.json'
            clocked_blocks[block] = _clock_port(json.loads(path.read_text())) is not None if path.is_file() else False
        return clocked_blocks[block]

    for index, study in enumerate(topology.get('budget_studies') or []):
        record = {}
        if study.get('result'):
            results = study['result'] if isinstance(study['result'], list) else [study['result']]
            for report in results:
                report = _path(project, report)
                record.setdefault('rows', []).extend(json.loads(report.read_text()).get('rows') or [])
                outputs.append(str(report))
            reused = True
        elif study.get('points'):
            record = run_points(project, study['points'], destination / str(index), run)
            report = destination / f'budget-{index}.json'
            report.write_text(json.dumps(record, indent=2, default=str) + '\n')
            outputs.append(str(report))
        rows = record.get('rows') or [{}]
        if study.get('result') and study.get('points'):
            retained = rows
            rows = []
            for point in study['points']:
                matches = [row for row in retained if row.get('point') == point]
                rows.extend(matches or [{'point': point}])
        for row in rows:
            execution = row.get('execution') or {}
            point = row.get('point') or {}
            logs = [p for p in execution.get('outputs', []) if str(p).endswith('.log')]
            log = _path(project, logs[0] if logs else execution.get('log') or '__missing_log__')
            text = log.read_text(errors='replace') if log.is_file() else ''
            native = native_meas_rows(text)
            native.update({kv[1]: float(kv[2]) for match in _MEAS_LINE_RE.finditer(text)
                           for kv in _KV_RE.finditer(match[1])})
            if log.is_file():
                outputs.append(str(log))
            executed = execution.get('returncode') == 0 and bool(text)
            value, reason = native.get(study.get('measurement')), ''
            if study['kind'] == 'supply_current':
                binding = (point.get('measurements') or {}).get(study.get('measurement')) or {}
                if str(binding.get('analysis', '')).upper() == 'TRAN':
                    failed, failed_keys, _ = _scan_analysis_failures(text)
                    window = re.search(r'(?im)^\s*' + re.escape(str(study.get('measurement')))
                                       + r'\s*=\s*\S+\s+from=\s*(\S+)\s+to=\s*(\S+)\s*$', text)
                    # ngspice exits 0 and prints a row for a transient it aborted;
                    # the row's own window says how far the simulation got.
                    complete = window and math.isclose(float(window[2]), binding.get('to_s', math.nan), rel_tol=1e-6)
                    if failed.intersection({'tran', '*'}) or study.get('measurement') in failed_keys or not complete:
                        value, reason = None, 'native transient did not complete its measurement window'
                else:
                    operating_point = _op_values(text)
                    executed = executed and bool(operating_point)
                    if point.get('block') and clocked(point['block']):
                        value = None
                        reason = ('supply current of a clocked block is taken from its clocked '
                                  'operation; a static operating point is not graded')
                    elif dc_op_rail_excursions(text, point.get('supply_v'), values=operating_point):
                        value, reason = None, 'operating point is not rail-valid; not graded'
            values.append({**study, 'value': value, 'native_executed': executed,
                'report': str(log), 'condition': point or None, 'not_graded': reason})
    return values, outputs, reused


def compare(project, metrics):
    """Compare source supply bounds and the standard ENOB-derived noise bound."""
    from flow_native_analog import _block_declaration, _spec_rows, _source_unit_value, _number
    from analog_real_corner_sweep import normalize_spec_label
    from analog_a9_cosim_emit import _UNIT_HZ

    source, blocks = _block_declaration(project)
    declarations = {b.get('name') or b.get('block'): b for b in blocks}

    def referenced(ref):
        block = declarations.get(ref.get('block'), {})
        return next((r for r in _spec_rows(block) if r.get('name') == ref.get('spec')), {})

    def number(ref, key):
        spec = referenced(ref)
        value = spec.get(ref.get('field', 'target'))
        if not _number(value):
            raise ValueError('missing documented ' + key)
        return value, spec

    checks, noise_sources = [], set()
    for owner, current in metrics.items():
        if not isinstance(current, dict):
            continue
        for native in current.get('topology_measurements') or []:
            ref = native['document']
            spec = referenced(ref)
            value, limit, reason = native.get('value'), None, ''
            kind = native['kind']
            try:
                if kind == 'supply_current':
                    limit, _ = number({**ref, 'field': 'max'}, 'maximum supply current')
                    if _number(value):
                        value, reason = _source_unit_value(value, 'iout', spec, native.get('unit'))
                    unit = spec.get('unit')
                elif kind == 'enob_noise' and 'min' not in spec and spec:
                    noise_sources.add((ref['block'], ref['spec']))
                    checks.append({'metric': f'{ref["block"]}.{ref["spec"]}.{kind}', 'block': owner,
                        'value': value if _number(value) and native.get('native_executed') is True else None,
                        'limit': None, 'unit': native.get('unit'), 'status': 'OBSERVED',
                        'source': str(source), 'document': ref, 'report': native.get('report'),
                        'condition': native.get('condition'),
                        'reason': 'source ENOB is an observation without a minimum; no ENOB-derived noise limit'})
                    continue
                elif kind == 'enob_noise':
                    noise_sources.add((ref['block'], ref['spec']))
                    enob, _ = number({**ref, 'field': 'min'}, 'minimum ENOB')
                    fields = native.get('document_fields') or {}
                    if not fields.get('full_scale'):
                        raise ValueError('missing documented full-scale input and amplitude convention')
                    full_scale, fs_spec = number(fields['full_scale'], 'full-scale input')
                    full_scale, error = _source_unit_value(full_scale, 'vindiff', {'unit': 'V'}, fs_spec.get('unit'))
                    if error or full_scale is None:
                        raise ValueError('full-scale input unit is not convertible to volts')
                    convention = fields['full_scale'].get('convention')
                    divisors = {'rms': 1.0, 'peak': math.sqrt(2), 'peak_to_peak': 2 * math.sqrt(2)}
                    if convention not in divisors:
                        raise ValueError('missing documented full-scale amplitude convention')
                    sample_rate, rate_spec = number(fields.get('sample_rate', {}), 'sampling rate')
                    scale = _UNIT_HZ.get(str(rate_spec.get('unit', '')).casefold())
                    if scale is None:
                        raise ValueError('sampling-rate unit is not convertible to Hz')
                    osr, _ = number(fields.get('osr', {}), 'oversampling ratio')
                    if min(full_scale, sample_rate, osr) <= 0:
                        raise ValueError('full scale, sampling rate and OSR must be positive')
                    band = [0.0, sample_rate * scale / (2 * osr)]
                    sinad = 6.02 * enob + 1.76
                    limit = full_scale / divisors[convention] * 10 ** (-sinad / 20)
                    unit = 'V rms'
                    if native.get('analysis') != 'NOISE' or native.get('band_hz') != band:
                        value = None
                        reason = 'native total input-referred NOISE over documented band is missing'
                    elif native.get('unit') != 'V rms':
                        value = None
                        reason = 'native noise unit is not V rms'
                    elif _number(value) and value < 0:
                        value = None
                        reason = 'native RMS noise is negative'
                else:
                    continue  # Allocations without a document bound are design data.
                status = 'NOT_MEASURED'
                if _number(value) and native.get('native_executed') is True:
                    status = 'FAIL' if value > limit else 'PASS'
                    reason = 'native number compared with the original document bound'
                else:
                    value = None
                    reason = reason or native.get('not_graded') or 'native analysis number is missing'
            except ValueError as exc:
                status, value, unit, reason = 'NOT_MEASURED', None, None, str(exc)
            checks.append({'metric': f'{ref["block"]}.{ref["spec"]}.{kind}', 'block': owner,
                'value': value, 'limit': {'max': limit} if limit is not None else None,
                'unit': unit, 'status': status, 'source': str(source), 'document': ref,
                'report': native.get('report'), 'condition': native.get('condition'), 'reason': reason})
    # A documented ENOB minimum cannot disappear when no noise method was
    # declared. An ENOB the source reports only as an observation states no
    # minimum, so it implies no noise limit.
    for block in blocks:
        name = block.get('name') or block.get('block')
        for spec in _spec_rows(block):
            if (normalize_spec_label(spec.get('name', '')) == 'enob' and 'min' in spec
                    and (name, spec['name']) not in noise_sources):
                checks.append({'metric': f'{name}.ENOB.enob_noise', 'block': name, 'value': None,
                    'limit': None, 'status': 'NOT_MEASURED', 'source': str(source),
                    'reason': 'missing documented full-scale input range, sampling rate/OSR bindings and native noise analysis'})
    return checks


def main(argv=None):
    """Run one study's declared points (optionally selected) as their own native job."""
    import argparse
    from flow_native_adapters import Commands
    from flow_native_analog import command_bridge

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--block', required=True)
    parser.add_argument('--study', type=int, default=0)
    parser.add_argument('--point', action='append', help='point id; default every declared point')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    project = args.project.resolve()
    topology = json.loads((project / 'phase3/analog' / args.block / 'topology.json').read_text())
    points = [p for p in topology['budget_studies'][args.study].get('points') or []
              if not args.point or p.get('id') in args.point]
    if not points:
        parser.error('no declared point selected')
    args.out.mkdir(parents=True, exist_ok=True)
    record = run_points(project, points, args.out, command_bridge(Commands(args.out), project))
    import resource
    record['peak_child_rss_kib'] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    (args.out / 'result.json').write_text(json.dumps(record, indent=2, default=str) + '\n')
    return 0 if all(row['execution'].get('returncode') == 0 for row in record['rows']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
