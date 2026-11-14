"""Read-only provider assembly measurement, consumed by its existing precheck.

The selected PDK supplies its registry-declared opening purpose through its own
authoritative .lyp. The provider_target.json bond_pad_edge_distance section may
override opening_layer {name, layer_properties} and optionally io_lefs (PDK CLASS PAD
masters; otherwise use the selected PDK's existing discovery). max_distance_um
is a provider/packaging declaration, never a tool default. technical_target
supplies dimensions_um and optional origin_um (the operator slot starts at 0,0).
Missing authority/geometry is NOT_MEASURED; measured distances without a limit
are MANUAL_REVIEW. Bare-die targets without a declared packaging limit retain
these as advisory measurements. Selected packaging requirements remain blocking.
No layout is changed.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET


def required_for_target(profile, *, cob=False):
    """Keep the explicit bare-die exception separate from packaging review.

    Upstream gf180mcu-precheck selects its pad-mask check only with --cob.
    An explicit limit key, even invalid, cannot opt out of its declared rule.
    """
    target = profile.get('technical_target') or {}
    rule = profile.get('bond_pad_edge_distance', {})
    return (bool(cob) or not isinstance(rule, dict)
            or target.get('packaging') not in ('bare_die', 'non-CoB bare-die technical profile')
            or 'max_distance_um' in rule)


def _ordinary_opening_layer(project, profile, report):
    """Connect existing selected-technology authority to this measurement."""
    import _pdk_layer_authority as authority
    from tapeout_precheck import resolve_pdk
    from die_finishing_gen import _release_file

    selected, selected_from = resolve_pdk(project)
    if not selected:
        selected = profile.get('pdk') or os.environ.get('PDK')
        selected_from = 'provider profile pdk' if profile.get('pdk') else '$PDK'
    environ = dict(os.environ)
    if profile.get('pdk_root'):
        environ['PDK_ROOT'] = str(profile['pdk_root'])
    volume, why, tried = authority.resolve_volume(selected, environ=environ)
    selection = {'pdk': selected, 'selected_from': selected_from,
                 'volume_resolution': why, 'tried': tried}
    report['opening_layer_selection'] = selection
    if volume is None:
        raise ValueError('selected PDK opening authority unavailable: ' + why)
    selection['volume'] = str(volume)
    if profile.get('pdk'):
        declared, _, _ = authority.resolve_volume(profile['pdk'], environ=environ)
        if declared is None or declared.resolve() != volume.resolve():
            raise ValueError('provider PDK and selected technology disagree')
    entries = [entry for entry in authority._registry()
               if entry.get('container_path')
               and Path(entry['container_path']).resolve() == volume.resolve()]
    if len(entries) != 1:
        raise ValueError('selected PDK registry purpose is missing or ambiguous')
    purpose = entries[0].get('bond_pad_opening') or {}
    pair = purpose.get('gds')
    if (not purpose.get('name') or not purpose.get('source')
            or not isinstance(pair, list) or len(pair) != 2
            or any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in pair)):
        raise ValueError('selected PDK has no declared bond-pad-opening purpose')
    selection.update(purpose=purpose, registry=_release_file(
        Path(authority.__file__).with_name('pdk_registry.json')))
    allowed, properties, table_tried = authority.layer_table(volume)
    selection['layer_table_tried'] = table_tried
    tables = {path.resolve() for pattern in authority._LYP_GLOBS
              for path in volume.glob(pattern) if path.is_file()}
    if allowed is None or properties is None:
        raise ValueError('selected PDK layer table is missing or empty')
    if len(tables) != 1:
        raise ValueError('selected PDK layer table is ambiguous')
    Path(properties).resolve().relative_to(volume.resolve())
    if tuple(pair) not in allowed:
        raise ValueError('declared opening purpose disagrees with selected PDK layer table')
    return {'name': purpose['name'], 'layer_properties': properties}, volume

def _native_measure(project, gds, top, profile_path):
    import shutil
    import subprocess
    import sys
    import _container_exec as cex
    import librelane_contract as native
    import vibeic_temp
    from die_finishing_gen import PROVIDER_TARGET_REL

    project, gds = Path(project).resolve(), Path(gds).resolve()
    plugin = Path(__file__).resolve().parent.parent
    container = os.environ.get('EDA_CONTAINER') or os.environ.get('VIBEIC_EDA_CONTAINER')
    with vibeic_temp.TemporaryDirectory(prefix='bond_edge_native_') as folder:
        folder = Path(folder)
        staged = folder / 'vibe-ic'
        shutil.copytree(plugin, staged, symlinks=True)
        output = folder / 'result.json'
        code = ("import json,sys; from pathlib import Path; "
                "sys.path.insert(0,sys.argv[1]); from provider_bond_pad_edge import measure; "
                "result=measure(sys.argv[2],sys.argv[3],top=sys.argv[4],"
                "profile_path=sys.argv[5] or None); "
                "Path(sys.argv[6]).write_text(json.dumps(result))")
        command = ['python3', '-c', code, str(staged / 'programs'), str(project),
                   str(gds), str(top or ''), str(profile_path or ''), str(output)]
        if container:
            result = subprocess.run(cex.docker_exec_argv(container, *command),
                                    capture_output=True, text=True)
        else:
            image = native.resolve_image(project, record=False)
            network, command = native.native_tool_command(image, command)
            mounts = {project, gds}
            profile = Path(profile_path) if profile_path else project / PROVIDER_TARGET_REL
            if not profile.is_absolute():
                profile = project / profile
            if profile.exists():
                mounts.add(profile.resolve())
                try:
                    data = json.loads(profile.read_text())
                    rule = data.get('bond_pad_edge_distance') or {}
                    paths = [data.get('pdk_root'), (rule.get('opening_layer') or {}).get('layer_properties'),
                             *(rule.get('io_lefs') or [])]
                    for path in paths:
                        if path:
                            path = Path(path)
                            path = path if path.is_absolute() else project / path
                            if path.exists():
                                mounts.add(path.resolve())
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
            root = os.environ.get('PDK_ROOT')
            if root and Path(root).exists():
                mounts.add(Path(root).resolve())
            argv = ['docker', 'run', *vibeic_temp.docker_mounts(), '--rm', '--network', network]
            for path in sorted(mounts):
                argv += ['-v', f'{path}:{path}:ro']
            result = native.run_container([*argv, '--entrypoint', command[0], image, *command[1:]],
                                          supervised=True)
        if result.stdout:
            sys.stderr.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)
        if result.returncode or not output.is_file():
            raise OSError(f'native bond measurement failed: {result.stderr or result.stdout}')
        return json.loads(output.read_text())


def measure(project, gds, *, top='', profile_path=None):
    from die_finishing_gen import PROVIDER_TARGET_REL, _release_file
    import _pad_ring as pads

    project, gds = Path(project), Path(gds)
    report = {'check': 'bond_pad_edge_distance', 'verdict': 'NOT_MEASURED',
              'distances_um': None, 'required_for_readiness': True, 'assembly': {
                  'strategy': 'preserve_source_placement', 'applied_offset_um': [0, 0],
                  'basis': 'assembly keeps the source placement; no pad/core transform applied'},
              'scope': 'actual final-GDS opening to declared provider die frame; not packaging acceptance'}

    def local(path):
        path = Path(path)
        return path if path.is_absolute() else project / path

    def numbers(values, length):
        return (isinstance(values, list) and len(values) == length
                and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                        and math.isfinite(v) for v in values))

    try:
        import _container_exec as cex
        selected = os.environ.get('EDA_CONTAINER') or os.environ.get('VIBEIC_EDA_CONTAINER')
        try:
            import odb  # noqa: F401
        except ImportError:
            missing_odb = True
        else:
            missing_odb = False
        if missing_odb or (selected and not cex.no_container_route()):
            return _native_measure(project, gds, top, profile_path)
        report['input'] = _release_file(gds)
        authority = local(profile_path or PROVIDER_TARGET_REL)
        report['profile'] = _release_file(authority)
        profile = json.loads(authority.read_text())
        report['required_for_readiness'] = required_for_target(profile)
        if not profile.get('provider'):
            raise ValueError('no declared provider profile')
        target = profile['technical_target']
        dims, origin = target['dimensions_um'], target.get('origin_um', [0, 0])
        if not numbers(dims, 2) or min(dims) <= 0 or not numbers(origin, 2):
            raise ValueError('provider frame dimensions/origin are not finite spans')
        frame = [*origin, origin[0] + dims[0], origin[1] + dims[1]]
        report['die_frame_um'] = frame
        report['die_frame_source'] = PROVIDER_TARGET_REL + '.technical_target (operator slot frame)'
        rule = profile.get('bond_pad_edge_distance') or {}
        selected_volume = None
        if 'opening_layer' in rule:
            layer_decl = rule.get('opening_layer') or {}
        else:
            layer_decl, selected_volume = _ordinary_opening_layer(project, profile, report)
        if not layer_decl.get('name') or not layer_decl.get('layer_properties'):
            raise ValueError('no PDK pad-opening layer declaration in the provider profile')
        properties = local(layer_decl['layer_properties'])
        layers = set()
        for node in ET.parse(properties).getroot().iter('properties'):
            source = (node.findtext('source') or '').strip()
            match = re.fullmatch(r'(?:' + re.escape(layer_decl['name']) + r'\s+)?(\d+)/(\d+)(?:@\d+)?', source)
            if match and (source.startswith(layer_decl['name'] + ' ')
                          or (node.findtext('name') or '').strip() == layer_decl['name']):
                layers.add(tuple(map(int, match.groups())))
        if len(layers) != 1:
            raise ValueError('PDK pad-opening layer is missing or ambiguous')
        layer, = layers
        if selected_volume is not None and list(layer) != report['opening_layer_selection']['purpose']['gds']:
            raise ValueError('named opening layer disagrees with selected PDK purpose')
        report['opening_layer'] = {'name': layer_decl['name'], 'gds': list(layer),
                                   'source': _release_file(properties)}
        lefs = rule.get('io_lefs')
        if lefs is not None:
            if not isinstance(lefs, list) or not lefs:
                raise ValueError('no declared PDK IO LEFs')
            lefs = [local(p) for p in lefs]
        elif selected_volume is not None:
            lefs = pads.discover_io_lefs(str(selected_volume.parent), selected_volume.name)
        else:
            lefs = pads.discover_io_lefs(profile.get('pdk_root'), profile.get('pdk'))
        masters, sources = set(), []
        for lef in lefs:
            import ctypes
            import sys
            sources.append(_release_file(lef))
            sys.stdout.flush()
            saved_stdout = os.dup(1)
            try:
                os.dup2(2, 1)
                with pads.lef_database([lef]) as database:
                    masters.update(master.getName() for library in database.getLibs()
                                   for master in library.getMasters() if master.isPad())
            finally:
                try:
                    sys.stdout.flush()
                    ctypes.CDLL(None).fflush(None)
                finally:
                    os.dup2(saved_stdout, 1)
                    os.close(saved_stdout)
        if not masters:
            raise ValueError('no PDK CLASS PAD masters resolved')
        report['master_sources'] = sources
        import klayout.db as k
        layout = k.Layout(); layout.read(str(gds))
        cell = layout.cell(top) if top else (layout.top_cells()[0] if len(layout.top_cells()) == 1 else None)
        if cell is None or cell not in layout.top_cells():
            raise ValueError('final GDS top cell is missing or ambiguous')
        report['top'] = cell.name
        index = layout.find_layer(*layer)
        if index is None:
            raise ValueError('declared pad-opening layer has no final-GDS geometry')
        iterator = cell.begin_shapes_rec(index)
        box, count, used = k.Box(), 0, set()
        while not iterator.at_end():
            shape = iterator.shape()
            ancestry = {iterator.cell().name}
            ancestry.update(layout.cell(part.inst().cell_index).name for part in iterator.path())
            owner = ancestry & masters
            if owner and (shape.is_box() or shape.is_polygon() or shape.is_path()):
                polygon = shape.path.polygon() if shape.is_path() else shape.polygon
                if polygon.area() > 0:
                    box += polygon.transformed(iterator.trans()).bbox()
                    count += 1
                    used.update(owner)
            iterator.next()
        if not count:
            raise ValueError('no actual opening polygons under PDK PAD masters; flattened/unresolved pads are unmeasured')
        extent = [v * layout.dbu for v in [box.left, box.bottom, box.right, box.top]]
        distances = dict(zip(('left', 'bottom', 'right', 'top'),
                             (extent[0] - frame[0], extent[1] - frame[1],
                              frame[2] - extent[2], frame[3] - extent[3])))
        report.update(distances_um=distances, opening_bbox_um=extent, opening_count=count,
                      pad_masters=sorted(used), dbu_um=layout.dbu, tool_version=k.__version__)
        limit = rule.get('max_distance_um')
        report['declared_max_distance_um'] = limit
        report['limit_source'] = PROVIDER_TARGET_REL + '.bond_pad_edge_distance.max_distance_um'
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, (int, float))
                                  or not math.isfinite(limit) or limit < 0):
            raise ValueError('declared packaging/provider maximum is not a finite nonnegative distance')
        report['outside_frame_sides'] = [side for side, value in distances.items() if value < 0]
        report['exceeded_sides'] = ([side for side, value in distances.items() if value > limit]
                                    if limit is not None else [])
        if report['outside_frame_sides'] or report['exceeded_sides']:
            report.update(verdict='FAIL', reason='opening outside declared die frame or beyond declared packaging/provider maximum')
        elif limit is None:
            report.update(verdict='MANUAL_REVIEW', reason='distances measured; no packaging/provider maximum declared')
        else:
            report.update(verdict='PASS', reason='all four measured distances satisfy the declared packaging/provider maximum')
        if _release_file(gds) != report['input']:
            report.update(verdict='NOT_MEASURED', reason='final GDS changed during measurement')
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError, RuntimeError, ET.ParseError) as exc:
        report.update(verdict='NOT_MEASURED', reason=str(exc))
    return report
