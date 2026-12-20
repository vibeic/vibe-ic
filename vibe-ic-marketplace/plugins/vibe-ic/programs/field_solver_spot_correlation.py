"""Observe kpex/FasterCap capacitance against OpenRCX on routed core nets.

Step 93 reads this after OpenROAD.RCX (``observe``); the CLI takes a JSON
naming def, spef (one path or {corner: path}), lefs, map, pdk, out and halo_um.
Every shape of the sampled net carries its name, so pieces joined only through
a cell pin are still one conductor. No accuracy limit is assumed. The clip
omits cell internals and coupling beyond the halo.
"""
import csv
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

#: Execution budget per solved net (all nets run concurrently); not a limit.

#: Label shared by every clipped conductor that is not the sampled net.
ENVIRONMENT = 'VIBEIC_FIELD_ENVIRONMENT'


def spef_totals(path):
    names, totals, scale = {}, {}, 1.0
    with open(path) as f:
        section = None
        for line in f:
            if line.startswith('*C_UNIT'):
                v, u = line.split()[1:3]; scale = float(v) * {'PF': 1e3, 'FF': 1.0}[u.upper()]
            elif line.startswith('*NAME_MAP'): section = 'map'
            elif line.startswith('*D_NET'):
                _, idx, cap = line.split()[:3]
                totals[names.get(idx, idx)] = float(cap) * scale
            elif section == 'map' and line.startswith('*') and not line.startswith('*D_NET'):
                parts = line.split()
                if len(parts) == 2 and parts[0][1:].isdigit(): names[parts[0]] = parts[1]
    return totals

def def_clock_nets(path):
    text = Path(path).read_text()
    nets = text[text.index('\nNETS '):text.index('END NETS')]
    clocks = set()
    for block in nets.split(';'):
        m = re.match(r'\s*-\s+(\S+)', block)
        if m and re.search(r'\+\s*USE\s+CLOCK', block): clocks.add(m.group(1))
    return clocks

def layer_map(path):
    nets, labels = {}, {}
    for line in Path(path).read_text().splitlines():
        p = line.split()
        if len(p) >= 4 and p[0] == 'NAME' and '/LABEL' in p[1]:
            for item in p[1].split(','):
                if item.endswith('/LABEL'): labels[item.split('/')[0]] = (int(p[2]), int(p[3]))
        elif len(p) >= 4 and 'NET' in p[1].split(','):
            nets[p[0]] = (int(p[2]), int(p[3]))
    return {(nets[k]): labels[k] for k in nets if k in labels}

def load(def_path, lefs, mapfile, cfg):
    import klayout.db as kdb
    opt = kdb.LoadLayoutOptions()
    c = opt.lefdef_config
    c.dbu = 1 / int(re.search(r'UNITS DISTANCE MICRONS (\d+)', Path(def_path).read_text())[1]); c.read_lef_with_def = False; c.lef_files = lefs; c.map_file = mapfile
    c.net_property_name = 'NET'; c.produce_lef_pins = False; c.produce_obstructions = False
    c.produce_cell_outlines = False; c.produce_placement_blockages = False; c.produce_routing_blockages = False
    c.produce_regions = False
    ly = kdb.Layout(); ly.read(def_path, opt)
    return ly

def core_bbox(path, dbu):
    import klayout.db as kdb
    text = Path(path).read_text()
    units = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", text)[1])
    rows = re.findall(r"^ROW\s+\S+\s+\S+\s+(-?\d+)\s+(-?\d+)\s+\S+\s+DO\s+(\d+)\s+BY\s+(\d+)\s+STEP\s+([\d.]+)\s+([\d.]+)", text, re.M)
    ys = sorted({float(r[1]) for r in rows})
    if len(ys) < 2:
        raise ValueError("Core row bounds require at least two distinct row origins")
    height = min(b-a for a,b in zip(ys, ys[1:]))
    scale = 1 / (units * dbu)
    return kdb.Box(round(min(float(r[0]) for r in rows)*scale), round(ys[0]*scale),
                   round(max(float(r[0])+int(r[2])*float(r[4]) for r in rows)*scale),
                   round((ys[-1]+height)*scale))


def fastercap_total(path, net):
    """Total capacitance of every conductor carrying the net's name: the sum of
    its block of the Maxwell matrix (pieces joined only through a cell pin are
    one electrical node, so their mutual terms cancel), with the conductor count."""
    with path.open() as stream:
        rows = list(csv.reader(stream, delimiter=';'))
    mine = [i for i, name in enumerate(rows[0]) if re.fullmatch(r'g\d+_' + re.escape(net), name)]
    if not mine:
        raise ValueError(f"FasterCap matrix has no conductor {net}")
    return sum(float(rows[i + 1][j]) for i in mine for j in mine) * 1e15, len(mine)


def solver_not_converged(directory, *, since=None):
    """FasterCap's own non-convergence message, if any: it keeps going after
    GMRES stalls, so an exit code of 0 alone does not mean a converged solve."""
    for path in Path(directory).rglob('*FasterCap_Output.txt'):
        if since is not None and path.stat().st_mtime < since:
            continue
        found = re.search(r'Error: not converging[^\n]*', path.read_text(errors='replace'))
        if found:
            return re.sub(r'\s+', ' ', found[0]).strip()
    return None


def _solver_finished(process, directory, input_mtime):
    if process.poll() is not None:
        return True
    # The terminal reader already rejects any matrix from this solve.
    if not solver_not_converged(directory, since=input_mtime):
        return False
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    return True


def _inside_point(poly):
    import klayout.db as kdb
    centre = poly.bbox().center()
    if poly.inside(centre):
        return centre
    return next(kdb.Region(poly).decompose_trapezoids_to_region().each()).bbox().center()


def via_pairs(ly, labels):
    """(cut, metal) layer pairs joined by the design's own via cells: a cell with
    one layer that carries no net label (the cut) and labelled metal layers."""
    pairs = set()
    for cell in ly.each_cell():
        found = [ly.get_info(li) for li in ly.layer_indexes() if not cell.shapes(li).is_empty()]
        keys = [(info.layer, info.datatype) for info in found]
        cuts = [key for key in keys if key not in labels]
        if len(cuts) == 1 and len(keys) > 1:
            pairs.update((cuts[0], key) for key in keys if key in labels)
    return pairs


def label_environment(clip, cell, labels, pairs, own):
    """Label every clipped conductor that is not connected to the sampled net
    (own: {(layer, datatype): Region}) with ENVIRONMENT. The net's total is its
    Maxwell self term, solved with every other conductor at 0 V; the deck's
    implicit connection of like-named labels makes those one grounded conductor,
    so FasterCap solves a few excitations instead of one per neighbor."""
    import klayout.db as kdb
    shapes = {}
    for li in clip.layer_indexes():
        info = clip.get_info(li)
        shapes[(info.layer, info.datatype)] = kdb.Region(cell.shapes(li)).merged()
    net = {key: region.interacting(own[key]) if key in own else kdb.Region()
           for key, region in shapes.items()}
    size = -1
    while size != sum(region.count() for region in net.values()):
        size = sum(region.count() for region in net.values())
        for cut, metal in pairs:
            if cut in shapes and metal in shapes:
                net[cut] = shapes[cut].interacting(net[metal]) + net[cut]
                net[metal] = shapes[metal].interacting(net[cut]) + net[metal]
        net = {key: region.merged() for key, region in net.items()}
    for key, region in shapes.items():
        if key not in labels:
            continue
        for poly in region.not_interacting(net[key]).each():
            cell.shapes(clip.layer(*labels[key])).insert(kdb.Text(ENVIRONMENT, kdb.Trans(_inside_point(poly))))


def correlate(cfg):
    """Pick the largest, median and largest clock net wholly inside the core rows,
    solve each clip with kpex/FasterCap concurrently and compare with every
    OpenRCX corner SPEF."""
    import klayout.db as kdb
    out = Path(cfg['out']).resolve(); out.mkdir(parents=True, exist_ok=True)
    spefs = cfg['spef'] if isinstance(cfg['spef'], dict) else {'nom': cfg['spef']}
    corners = {corner: spef_totals(path) for corner, path in sorted(spefs.items())}
    reference = next((c for c in corners if c.startswith('nom')), next(iter(corners)))
    totals = corners[reference]
    clocks = def_clock_nets(cfg['def'])
    ly = load(cfg['def'], cfg['lefs'], cfg['map'], cfg)
    top = ly.top_cell()
    labels = layer_map(cfg['map'])
    netshapes = {}
    for li in ly.layer_indexes():
        info = ly.get_info(li)
        if (info.layer, info.datatype) not in labels: continue
        for s in top.shapes(li).each():
            n = s.property('NET')
            if n is not None: netshapes.setdefault(str(n), []).append((li, s.polygon if s.is_polygon() or s.is_box() or s.is_path() else None))
    core = core_bbox(cfg['def'], ly.dbu)
    caps = {n: c for n, c in totals.items() if n in netshapes and c > 0
              and all(poly is not None and (core & poly.bbox()) == poly.bbox() for _, poly in netshapes[n])}
    if not caps:
        raise ValueError('No positive-capacitance routed net lies wholly inside the core rows')
    ranked = sorted(caps, key=caps.get)
    picks = {'largest': ranked[-1], 'median': ranked[len(ranked)//2]}
    clk = [n for n in ranked if n in clocks]
    if clk: picks['clock'] = clk[-1]
    results = {'picks': picks, 'core_bbox_um': str(core.to_dtype(ly.dbu)), 'halo_um': cfg['halo_um'],
               'reference_corner': reference, 'spef': {k: str(v) for k, v in spefs.items()},
               'observations': {},
               'method': 'FasterCap Maxwell-matrix block of the net versus OpenRCX D_NET total per RC corner; '
                         'routing only, no cell internals; neighbor geometry clipped at the halo and solved as '
                         'one grounded conductor; no accuracy limit'}
    halo = int(round(cfg['halo_um'] / ly.dbu))
    pairs = via_pairs(ly, labels)
    budget = cfg.get('timeout_seconds')
    running = {}
    for role, net in picks.items():
        if role not in cfg.get("roles", picks):
            continue
        foot = kdb.Region()
        for li, poly in netshapes[net]:
            if poly is not None: foot.insert(poly)
        foot = foot.sized(halo).merged()
        clip = kdb.Layout(); clip.dbu = ly.dbu; cc = clip.create_cell('TOP')
        for li in ly.layer_indexes():
            info = ly.get_info(li)
            r = kdb.Region(top.begin_shapes_rec(li)) & foot
            if r.is_empty(): continue
            cc.shapes(clip.layer(info.layer, info.datatype)).insert(r)
        safe = re.sub(r'[^A-Za-z0-9_]', '_', net)
        own = {}
        for li, poly in netshapes[net]:
            info = ly.get_info(li)
            own.setdefault((info.layer, info.datatype), kdb.Region()).insert(poly)
            cc.shapes(clip.layer(*labels[(info.layer, info.datatype)])).insert(
                kdb.Text(safe, kdb.Trans(_inside_point(poly))))
        label_environment(clip, cc, labels, pairs, own)
        path = out / f'{role}.gds'; clip.write(str(path))
        record = {'net': net, 'openrcx_ff': {c: corners[c].get(net) for c in corners},
                  'labelled_shapes': len(netshapes[net]), 'status': 'NOT_MEASURED'}
        results['observations'][role] = record
        command = ['kpex', '--pdk', cfg['pdk'], '--gds', str(path), '--cell', 'TOP',
                   '--fastercap', '--threads', str(cfg.get('threads', 1)), '--out_dir', str(out/role)]
        record['command'] = command
        stream = (out/f'{role}.log').open('w')
        started = time.time()
        running[role] = (subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                          cwd=out, start_new_session=True), stream, safe, started,
                         path.stat().st_mtime)
    deadline = time.monotonic() + budget if budget is not None else None
    ended = {}
    while len(ended) < len(running) and (deadline is None or time.monotonic() < deadline):
        for role, (process, _, _, _, input_mtime) in running.items():
            if role not in ended and _solver_finished(process, out / role, input_mtime):
                ended[role] = time.time()
        time.sleep(1)
    for role, (process, stream, safe, started, _) in running.items():
        record = results['observations'][role]
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            record['detail'] = f'Field solver exceeded the {budget} s execution budget; no capacitance reported.'
        stream.close()
        record['exit_code'] = process.returncode
        record['solver_seconds'] = round(ended.get(role, time.time()) - started, 1)
        matrices = list((out/role).rglob('*FasterCap_Result_Matrix_Avg.csv'))
        stalled = solver_not_converged(out/role)
        if stalled:
            record['detail'] = f'FasterCap did not converge ({stalled}); no capacitance reported.'
        elif process.returncode == 0 and len(matrices) == 1:
            value, count = fastercap_total(matrices[0], safe)
            record.update(fastercap_ff=value, solver_conductors=count, matrix=str(matrices[0]), status='OBSERVED',
                          ratio={c: value / v for c, v in record['openrcx_ff'].items() if v})
        elif 'detail' not in record:
            record['detail'] = f'kpex exited {process.returncode} with {len(matrices)} result matrices.'
    measured = [r for r in results['observations'].values() if r['status'] == 'OBSERVED']
    results['ratio_spread'] = {c: [min(r['ratio'][c] for r in measured if c in r['ratio']),
                                   max(r['ratio'][c] for r in measured if c in r['ratio'])]
                               for c in corners if any(c in r['ratio'] for r in measured)}
    (out/'correlation.json').write_text(json.dumps(results, indent=2)+'\n')
    return results


def observe(directory, config, *, project=None):
    """Step-93 report reader: field-solver spot correlation of the final OpenRCX
    SPEFs as an observation. It never changes the step verdict."""
    directory = Path(directory)
    reason, results, started = None, None, time.perf_counter()
    from flow_explore import SEARCH_TRIAL
    if os.environ.get(SEARCH_TRIAL):
        return {'observations': [{'metric': 'field_solver_spot_correlation', 'limit': None, 'operator': None,
                                  'status': 'NOT_MEASURED', 'reason': 'Not run in a search trial.', 'values': {}}],
                'detail': 'Field-solver correlation not run in a search trial.'}
    try:
        state = json.loads((directory / 'state_out.json').read_text())
        pdk = config.get('PDK')
        root = Path(str(config.get('PDK_ROOT') or '')) / str(pdk)
        maps = ([config['KLAYOUT_DEF_LAYER_MAP']] if config.get('KLAYOUT_DEF_LAYER_MAP')
                else sorted(glob.glob(str(root / 'libs.tech/klayout/tech/*.map'))))
        tech = config.get('TECH_LEFS') or {}
        lefs = [next((v for k, v in tech.items() if k.startswith('nom')), next(iter(tech.values()), None)),
                *(config.get('CELL_LEFS') or []), *(config.get('PAD_LEFS') or []),
                *(config.get('EXTRA_LEFS') or []), *(config.get('MACRO_LEFS') or [])]
        if not state.get('def') or not isinstance(state.get('spef'), dict) or not state['spef']:
            reason = 'OpenROAD.RCX left no DEF or corner SPEF.'
        elif shutil.which('kpex') is None:
            reason = 'kpex is not installed in this image.'
        elif len(maps) != 1 or not lefs[0]:
            reason = f'No single KLayout DEF layer map or technology LEF for {pdk}.'
        else:
            results = correlate({'def': state['def'], 'spef': state['spef'], 'lefs': [l for l in lefs if l],
                                 'map': maps[0], 'pdk': pdk, 'halo_um': 2,
                                 # The thread count the step gives its other native tools.
                                 'threads': int(os.environ.get('_OPENLANE_MAX_CORES') or 1),
                                 'out': str(directory.parent / 'field_solver_correlation')})
    except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as exc:
        reason = f'Field-solver correlation could not run: {exc}'
    measured = results and any(r['status'] == 'OBSERVED' for r in results['observations'].values())
    observation = {'metric': 'field_solver_spot_correlation', 'limit': None, 'operator': None,
                   'status': 'OBSERVED' if measured else 'NOT_MEASURED',
                   'reason': reason or 'kpex/FasterCap on a routing-only clip of representative core nets '
                                       'versus the final OpenRCX SPEF at each RC corner; observation, no limit.',
                   'values': results or {}}
    report = directory.parent / 'field_solver_correlation' / 'correlation.json'
    return {'observations': [observation], 'reports': [str(report)] if report.is_file() else [],
            'detail': '' if measured else f'Field-solver correlation NOT_MEASURED: {observation["reason"]}',
            'tool_seconds': time.perf_counter() - started}


def main():
    correlate(json.loads(Path(sys.argv[1]).read_text()))


if __name__ == '__main__':
    main()
