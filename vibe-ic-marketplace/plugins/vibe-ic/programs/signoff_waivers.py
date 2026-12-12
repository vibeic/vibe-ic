"""Match owner-approved DRC waivers while preserving native tool verdicts.

KLayout supplies the report and geometry operations. The project register and
release record are owner-requested documents, not a new acceptance check.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re


HERE = Path(__file__).resolve().parent
COUNTS = ("unwaived_findings", "waived_findings", "stale_waivers", "invalid_waivers")


def read_json(path):
    return json.loads(Path(path).read_text()) if Path(path).is_file() else {}


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, default=str) + "\n")


def project_path(project, value):
    path = Path(value)
    if path.is_relative_to('/work/project'):
        return Path(project) / path.relative_to('/work/project')
    return path if path.is_absolute() else Path(project) / path


def deck_version(runset, extra_sources=()):
    """Digest the native runset, rule sources, and declared technology files."""
    runset = Path(runset)
    suffixes = ({'.tech', '.magicrc'} if runset.suffix == '.magicrc' else
                {'.rb', '.drc', '.lydrc', '.json', '.tech', '.tcl'})
    files = {str(path.relative_to(runset.parent)): path for path in runset.parent.rglob('*')
             if path.is_file() and path.suffix in suffixes}
    files[runset.name] = runset
    for source in extra_sources:
        source = Path(source)
        files['technology/' + source.name] = source
    digest = hashlib.sha256()
    for name, path in sorted(files.items()):
        digest.update(name.encode() + b'\0')
        digest.update(path.read_bytes() + b'\0')
    return digest.hexdigest()


def _cycle(points):
    points = tuple((p.x, p.y) for p in points)
    if not points:
        return ()
    return min(sequence[i:] + sequence[:i] for sequence in (points, points[::-1])
               for i in range(len(sequence)))


def _polygon(polygon):
    return (_cycle(polygon.each_point_hull()),
            tuple(sorted(_cycle(polygon.each_point_hole(i)) for i in range(polygon.holes()))))


def location_hash(layout, cell, rule, markers, context_um=2.0):
    """Hash flattened local geometry and report markers under all eight D4 maps."""
    import klayout.db as k
    if not markers:
        raise ValueError('Finding has no geometric marker')
    box = k.Box()
    for marker in markers:
        box += marker.bbox()
    radius = int(math.ceil(context_um / layout.dbu))
    window = box.enlarged(radius)
    # Twice the coordinates retain half-dbu marker centres exactly.
    centre_x, centre_y = box.left + box.right, box.bottom + box.top
    layers = []
    for index in layout.layer_indexes():
        region = k.Region(cell.begin_shapes_rec_touching(index, window)) & k.Region(window)
        if not region.is_empty():
            info = layout.get_info(index)
            layers.append(((info.layer, info.datatype), region.merged()))
    candidates = []
    for mirror in (False, True):
        for angle in (0, 90, 180, 270):
            centre = k.ICplxTrans(2, 0, False, -centre_x, -centre_y)
            orientation = k.ICplxTrans(1, angle, mirror, 0, 0)
            transform = orientation * centre
            geometry = [(layer, sorted(_polygon(p.transformed(transform)) for p in region.each()))
                        for layer, region in sorted(layers)]
            marker_geometry = []
            for marker in markers:
                moved = marker.transformed(transform)
                if isinstance(moved, k.Polygon):
                    marker_geometry.append(('polygon', _polygon(moved)))
                elif isinstance(moved, k.Edge):
                    marker_geometry.append(('edge', tuple(sorted(((moved.p1.x, moved.p1.y),
                                                                  (moved.p2.x, moved.p2.y))))))
                else:
                    raise ValueError('Unsupported marker geometry')
            payload = (rule, layout.dbu, context_um, geometry, sorted(marker_geometry))
            candidates.append(hashlib.sha256(json.dumps(payload, separators=(',', ':')).encode()).hexdigest())
    return min(candidates)


def _markers(item, dbu):
    import klayout.db as k
    markers = []
    for value in item.each_value():
        if value.is_polygon():
            markers.append(value.polygon().to_itype(dbu))
        elif value.is_box():
            markers.append(k.Polygon(value.box().to_itype(dbu)))
        elif value.is_edge():
            markers.append(value.edge().to_itype(dbu))
        elif value.is_edge_pair():
            pair = value.edge_pair()
            markers.extend((pair.first.to_itype(dbu), pair.second.to_itype(dbu)))
        elif value.is_path():
            markers.append(value.path().polygon().to_itype(dbu))
    return markers


def findings(gds, report, context_um=2.0, layout=None):
    import klayout.db as k
    import klayout.rdb as r
    if layout is None:
        layout = k.Layout()
        layout.read(str(gds))
    database = r.ReportDatabase()
    data = Path(report).read_bytes()
    header = re.compile(br"encoding=(['\"])utf8\1", re.IGNORECASE)
    if header.search(data[:100]):
        import vibeic_temp
        with vibeic_temp.NamedTemporaryFile(suffix='.lyrdb') as normalized:
            normalized.write(header.sub(b'encoding="utf-8"', data, count=1))
            normalized.flush()
            database.load(normalized.name)
    else:
        database.load(str(report))
    result = []
    for item in database.each_item():
        category = database.category_by_id(item.category_id())
        names = []
        while category is not None:
            names.insert(0, category.name())
            category = category.parent()
        rule = '/'.join(names) or None
        report_cell = database.cell_by_id(item.cell_id())
        name = report_cell.name() if report_cell is not None else None
        finding = {'rule': rule, 'report': str(report), 'cell': name,
                   'context_um': context_um, 'location_hash': None}
        try:
            if not rule or not name:
                raise ValueError('Report item lacks a category or cell')
            cell = layout.cell(name)
            if cell is None:
                raise ValueError('Report cell is absent from checked GDS')
            finding['location_hash'] = location_hash(layout, cell, rule, _markers(item, layout.dbu), context_um)
        except ValueError as exc:
            finding['reason'] = str(exc)
        result.append(finding)
    return result


def human_name(value):
    if not isinstance(value, str) or not value.strip():
        return False
    if value.strip().lower() in {'n/a', 'n.a.', 'not applicable', 'not approved', 'unassigned'}:
        return False
    tokens = set(re.findall(r'[a-z0-9]+', value.lower()))
    return bool(tokens) and not tokens.intersection({
        'agent', 'ai', 'claude', 'codex', 'chatgpt', 'bot', 'automated', 'auto',
        'self', 'todo', 'tbd', 'placeholder', 'pending', 'unknown', 'none', 'null', 'na',
        'unapproved', 'example'})


def match(findings_, register, versions):
    invalid, stale, valid = [], [], []
    entries = register.get('waivers') if isinstance(register, dict) else None
    if not isinstance(entries, list):
        invalid.append({'reason': 'Register must contain a waivers list'})
        entries = []
    required = ('rule', 'location_hash', 'manual_clause', 'reason', 'approver', 'deck_version', 'context_um')
    for entry in entries:
        if (not isinstance(entry, dict) or any(not entry.get(key) for key in required)
                or not human_name(entry.get('approver'))
                or entry.get('approver_role') != 'owner' or entry.get('approved') is not True
                or not isinstance(entry.get('context_um'), (int, float))
                or isinstance(entry.get('context_um'), bool)
                or not math.isfinite(entry['context_um']) or entry['context_um'] <= 0
                or any(not isinstance(entry.get(key), str) for key in required[:-1])):
            invalid.append({'entry': entry, 'reason': 'Missing field, invalid context or missing owner approval'})
        elif entry['deck_version'] not in versions.values():
            stale.append({'entry': entry, 'reason': 'Deck version differs or is unavailable'})
        else:
            valid.append(entry)
    output, used = [], set()
    for finding in findings_:
        matches = [entry for entry in valid if finding.get('location_hash')
                   and all(entry[key] == finding[key] for key in ('rule', 'location_hash', 'context_um'))
                   and entry['deck_version'] == versions.get(finding.get('tool'))
                   and json.dumps(entry, sort_keys=True) not in used]
        if matches:
            used.add(json.dumps(matches[0], sort_keys=True))
        output.append({**finding, 'waiver': matches[0] if matches else None})
    return {'findings': output, 'invalid_entries': invalid, 'stale_entries': stale,
            'unwaived_findings': sum(item['waiver'] is None for item in output),
            'waived_findings': sum(item['waiver'] is not None for item in output),
            'stale_waivers': len(stale), 'invalid_waivers': len(invalid),
            'affects_native_verdict': False}


def _native_sources(project, config):
    directory = Path(project) / 'steps/final_physical_verification'
    reports, versions, unavailable = {}, {}, []
    checked_gds = {}
    for tool, folder, filename, key in (
            ('klayout', 'klayout_drc', 'drc.klayout.lyrdb', 'KLAYOUT_DRC_RUNSET'),
            ('magic', 'magic_drc', 'drc.magic.lyrdb', 'MAGICRC')):
        step = directory / folder
        report = step / 'reports' / filename
        if report.is_file():
            reports[tool] = report
        else:
            unavailable.append(f'{tool}: native DRC report absent')
        native_config = read_json(step / 'config.json') or config
        runset = native_config.get(key)
        if runset:
            path = project_path(project, runset)
            try:
                extra = [project_path(project, native_config[key]) for key in ('MAGIC_TECH', 'MAGIC_PDK_SETUP')
                         if tool == 'magic' and native_config.get(key)]
                versions[tool] = deck_version(path, extra)
            except OSError:
                unavailable.append(f'{tool}: deck files unavailable at {path}')
        else:
            unavailable.append(f'{tool}: runset absent from native config')
        state = read_json(step / 'state_in.json')
        if state.get('gds'):
            candidate = project_path(project, state['gds'])
            if candidate.is_file():
                checked_gds[tool] = candidate
        if tool in reports and tool not in checked_gds:
            unavailable.append(f'{tool}: checked GDS absent from its native state_in.json')
    if any(tool not in checked_gds for tool in reports):
        return {}, versions, None, unavailable
    if len(set(checked_gds.values())) > 1:
        unavailable.append('DRC reports used different GDS paths; no cross-report waiver matches')
        return {}, versions, None, unavailable
    return reports, versions, next(iter(checked_gds.values()), None), unavailable


def aggregate(project, config, *, destination=None):
    project = Path(project)
    register_path = project / 'input/waiver_register.json'
    try:
        register = read_json(register_path) if register_path.exists() else {'waivers': []}
    except (OSError, ValueError) as exc:
        register = {'error': str(exc)}
    entries = register.get('waivers', []) if isinstance(register, dict) else []
    entries = entries if isinstance(entries, list) else []
    reports, versions, gds, unavailable = _native_sources(project, config)
    collected = []
    contexts = {2.0}
    if entries:
        contexts.update(entry['context_um'] for entry in entries if isinstance(entry, dict)
                        and isinstance(entry.get('context_um'), (int, float))
                        and not isinstance(entry.get('context_um'), bool)
                        and math.isfinite(entry['context_um']) and entry['context_um'] > 0)
    if gds:
        import klayout.db as k
        layout = k.Layout()
        layout.read(str(gds))
        for tool, report in reports.items():
            try:
                by_context = {context: findings(gds, report, context, layout=layout) for context in sorted(contexts)}
                for i, default in enumerate(by_context[2.0]):
                    candidate = next((rows[i] for context, rows in by_context.items()
                                      if any(entry.get('location_hash') == rows[i]['location_hash']
                                             and entry.get('context_um') == context
                                             for entry in entries if isinstance(entry, dict))), default)
                    collected.append({**candidate, 'tool': tool})
            except (ImportError, OSError, RuntimeError, ValueError) as exc:
                unavailable.append(f'{tool}: {exc}')
    else:
        unavailable.append('Checked GDS absent from native state_in.json')
    result = match(collected, register, versions)
    result.update(deck_versions=versions, gds=str(gds) if gds else None,
                  unavailable=unavailable, status='NOT_MEASURED' if unavailable else 'OBSERVED')
    path = Path(destination) if destination else project / 'steps/signoff_aggregation/waiver_match.json'
    write_json(path, result)
    return path, result


def accepted_drc_waivers(result, waiver):
    """Only complete DRC findings can explain a DRC-only native failure."""
    drc = {'magic__drc_error__count': 'magic', 'klayout__drc_error__count': 'klayout'}
    calls = {'Checker.MagicDRC', 'Checker.KLayoutDRC'}
    failures = [item for item in result.get('metrics', []) if item.get('status') == 'FAIL']
    native = result.get('native_steps', [])
    if (result.get('status') != 'FAIL' or waiver.get('status') != 'OBSERVED'
            or not failures or waiver.get('unwaived_findings') or not waiver.get('waived_findings')
            or any(item.get('metric') not in drc for item in failures)
            or any(item.get('status') == 'NOT_MEASURED' for item in result.get('metrics', []))
            or any((item.get('status') == 'FAIL' or item.get('exit_code')) and item.get('name') not in calls
                   for item in native)
            or any(item.get('status') == 'NOT_MEASURED' for item in native)
            or any(not item.get('ran') and not (item.get('native_config_disabled') or item.get('native_no_change'))
                   for item in native)):
        return []
    findings_ = waiver.get('findings', [])
    for measurement in failures:
        count = measurement.get('value')
        if count is None:
            count = measurement.get('actual')
        if count is None:
            return []
        if count != sum(item.get('tool') == drc[measurement['metric']] for item in findings_):
            return []
    return list({json.dumps(item['waiver'], sort_keys=True): item['waiver']
                 for item in findings_ if item.get('waiver')}.values())


def written_acknowledged(entry):
    acknowledgement = entry.get('written_acknowledgement')
    return (isinstance(acknowledgement, dict)
            and acknowledgement.get('source') in {'foundry', 'ip_vendor'}
            and acknowledgement.get('written') is True
            and isinstance(acknowledgement.get('reference'), str)
            and acknowledgement['reference'].strip().lower() not in
            {'', 'todo', 'tbd', 'pending', 'n/a', 'none', 'null', 'unknown'})


def release_record(project, destination, config, gds, current=None):
    project, destination = Path(project), Path(destination)
    matrix_path = HERE.parent / 'flow/pdk_manual_coverage' / (str(config.get('PDK')) + '.json')
    matrix = read_json(matrix_path)
    reviewers = read_json(project / 'input/manual_rule_review.json').get('reviews', [])
    reviews = []
    for rule in matrix.get('rules', []):
        if rule.get('coverage') != 'review' and not rule.get('review'):
            continue
        review = next((entry for entry in reviewers if isinstance(entry, dict)
                       and (entry.get('id'), entry.get('section')) == (rule['id'], rule.get('section'))
                       and human_name(entry.get('reviewer'))
                       and entry.get('reason') and entry.get('status') == 'REVIEWED'), None)
        reviews.append({**rule, 'reviewer': review['reviewer'] if review else None,
                        'status': 'REVIEWED' if review else 'UNREVIEWED', 'review_record': review})
    manual = {'pdk': config.get('PDK'), 'matrix_status': matrix.get('status'),
              'unavailable_reason': None if matrix else 'Manual coverage matrix unavailable', 'rules': reviews}
    write_json(destination / 'manual_rule_review.json', manual)
    waiver = read_json(project / 'steps/signoff_aggregation/waiver_match.json')
    step_results = {path.parent.name: read_json(path) for path in sorted((project / 'steps').glob('*/result.json'))}
    if current:
        step_results[current['name']] = current
    record = {'top': config.get('DESIGN_NAME'), 'pdk': config.get('PDK'),
              'plugin_version': read_json(HERE.parent / '.claude-plugin/plugin.json').get('version'),
              'image_identity': None, 'image_identity_reason': 'Native project does not record queue image identity',
              'deck_versions': waiver.get('deck_versions', {}),
              'gds_sha256': hashlib.sha256(Path(gds).read_bytes()).hexdigest() if Path(gds).is_file() else None,
              'per_step_status': {name: result.get('status') for name, result in step_results.items()},
              'per_step_native_result': {name: result['native_result'] for name, result in step_results.items()
                                         if result.get('native_result')},
              'waiver_match': waiver or None,
              'manual_rule_review': manual, 'signatures': []}
    write_json(destination / 'signoff_record.json', record)
    return record
