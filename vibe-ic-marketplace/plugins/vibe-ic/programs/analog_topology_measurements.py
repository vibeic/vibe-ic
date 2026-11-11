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


def run_points(project, points, destination, run):
    """Use the delivered circuit, explicit corner/temperature and native OP."""
    from analog_real_corner_sweep import build_design_deck
    from analog_native_front import _op_deck

    rows = []
    for index, point in enumerate(points):
        bdir = project / 'phase3/analog' / point['block']
        directory = destination / str(index)
        directory.mkdir(parents=True, exist_ok=True)
        text, context = build_design_deck(project, point['block'],
            str(_path(project, point['model_library'])), point['mos_corner'],
            temp_c=point['temperature_c'])
        if text is None:
            raise ValueError(context.get('reason', 'native OP input is missing'))
        text = _op_deck(text, topology=json.loads((bdir / 'topology.json').read_text()),
                        subckt=point['block'], measurements=point['measurements'])
        if 'supply_v' in point:
            source = point['supply_source']
            text, count = re.subn(r'(?im)^' + re.escape(source) + r'\s+(\S+)\s+(\S+)\s+[^\n]+$',
                lambda m: f'{source} {m[1]} {m[2]} dc {point["supply_v"]}', text)
            if count != 1:
                raise ValueError('explicit OP supply source is not unique')
        deck, log = directory / 'op.sp', directory / 'ngspice.log'
        deck.write_text(text)
        execution = run('@ngspice', ['-b', '-o', log, deck], cwd=bdir, outputs=[deck, log])
        rows.append({'point': point, 'context': context, 'execution': execution})
    return {'rows': rows}


def measure(project, topology, destination, run):
    """Run declared points, or read explicitly retained native results (C7)."""
    from analog_real_corner_sweep import _MEAS_LINE_RE, _KV_RE, native_meas_rows
    from analog_native_front import _op_values

    values, outputs, reused = [], [], False
    for index, study in enumerate(topology.get('budget_studies') or []):
        if study.get('result'):
            report = _path(project, study['result'])
            record = json.loads(report.read_text())
            reused = True
        elif study.get('points'):
            record = run_points(project, study['points'], destination / str(index), run)
            report = destination / f'budget-{index}.json'
            report.write_text(json.dumps(record, indent=2, default=str) + '\n')
        else:
            record, report = {}, None
        if report:
            outputs.append(str(report))
        rows = record.get('rows') or [{}]
        for row in rows:
            execution = row.get('execution') or {}
            logs = [p for p in execution.get('outputs', []) if str(p).endswith('.log')]
            log = _path(project, logs[0] if logs else execution.get('log') or '__missing_log__')
            text = log.read_text(errors='replace') if log.is_file() else ''
            native = native_meas_rows(text)
            native.update({kv[1]: float(kv[2]) for match in _MEAS_LINE_RE.finditer(text)
                           for kv in _KV_RE.finditer(match[1])})
            if log.is_file():
                outputs.append(str(log))
            executed = execution.get('returncode') == 0 and bool(text)
            if study['kind'] == 'supply_current':
                executed = executed and bool(_op_values(text))
            values.append({**study, 'value': native.get(study.get('measurement')),
                'native_executed': executed, 'report': str(log), 'condition': row.get('point')})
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
                    reason = reason or 'native analysis number is missing'
            except ValueError as exc:
                status, value, unit, reason = 'NOT_MEASURED', None, None, str(exc)
            checks.append({'metric': f'{ref["block"]}.{ref["spec"]}.{kind}', 'block': owner,
                'value': value, 'limit': {'max': limit} if limit is not None else None,
                'unit': unit, 'status': status, 'source': str(source), 'document': ref,
                'report': native.get('report'), 'condition': native.get('condition'), 'reason': reason})
    # A documented ENOB cannot disappear when no noise method was declared.
    for block in blocks:
        name = block.get('name') or block.get('block')
        for spec in _spec_rows(block):
            if normalize_spec_label(spec.get('name', '')) == 'enob' and (name, spec['name']) not in noise_sources:
                checks.append({'metric': f'{name}.ENOB.enob_noise', 'block': name, 'value': None,
                    'limit': None, 'status': 'NOT_MEASURED', 'source': str(source),
                    'reason': 'missing documented full-scale input/amplitude convention, sampling rate/OSR bindings and native noise analysis'})
    return checks
