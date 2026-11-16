"""Observe kpex/FasterCap capacitance against OpenRCX on routed core nets.

Input JSON names def, spef, lefs, map, pdk, out and halo_um. No accuracy
limit is assumed. The geometry clip omits cell internals and distant coupling.
"""
import csv
import json
import re
import os
import signal
import sys
import subprocess
import time
from pathlib import Path
import klayout.db as kdb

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
    opt = kdb.LoadLayoutOptions()
    c = opt.lefdef_config
    c.dbu = 1 / int(re.search(r'UNITS DISTANCE MICRONS (\d+)', Path(def_path).read_text())[1]); c.read_lef_with_def = False; c.lef_files = lefs; c.map_file = mapfile
    c.net_property_name = 'NET'; c.produce_lef_pins = False; c.produce_obstructions = False
    c.produce_cell_outlines = False; c.produce_placement_blockages = False; c.produce_routing_blockages = False
    c.produce_regions = False
    ly = kdb.Layout(); ly.read(def_path, opt)
    return ly

def core_bbox(path, dbu):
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
    with path.open() as stream:
        rows = list(csv.reader(stream, delimiter=';'))
    for index, name in enumerate(rows[0]):
        if re.fullmatch(r'g\d+_' + re.escape(net), name):
            return float(rows[index + 1][index]) * 1e15
    raise ValueError(f"FasterCap matrix has no conductor {net}")


def main():
    cfg = json.loads(Path(sys.argv[1]).read_text())
    out = Path(cfg['out']).resolve(); out.mkdir(parents=True, exist_ok=True)
    totals = spef_totals(cfg['spef'])
    clocks = def_clock_nets(cfg['def'])
    t = time.time(); ly = load(cfg['def'], cfg['lefs'], cfg['map'], cfg); print('load', time.time()-t)
    top = ly.top_cell()
    labels = layer_map(cfg['map'])
    print('labels', labels)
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
    print('nets with shapes', len(netshapes), 'signal with cap', len(caps))
    ranked = sorted(caps, key=caps.get)
    picks = {'largest': ranked[-1], 'median': ranked[len(ranked)//2]}
    clk = [n for n in ranked if n in clocks]
    if clk: picks['clock'] = clk[-1]
    print(picks, {k: caps[v] for k, v in picks.items()})
    print('clock nets', len(clocks))
    results = {'picks': picks, 'core_bbox_um': str(core.to_dtype(ly.dbu)),
               'halo_um': cfg['halo_um'], 'observations': {},
               'method': 'FasterCap Maxwell-matrix diagonal versus OpenRCX D_NET total; routing only, no cell internals; neighbor geometry clipped at halo; no accuracy limit'}
    (out/'picks.json').write_text(json.dumps(results, indent=2)+'\n')
    halo = int(round(cfg['halo_um'] / ly.dbu))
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
        li, poly = next((li, p) for li, p in netshapes[net] if p is not None)
        info = ly.get_info(li); lab = labels[(info.layer, info.datatype)]
        c = poly.bbox().center()
        safe = re.sub(r'[^A-Za-z0-9_]', '_', net)
        cc.shapes(clip.layer(*lab)).insert(kdb.Text(safe, kdb.Trans(c)))
        path = out / f'{role}.gds'; clip.write(str(path))
        record = {'net': net, 'openrcx_ff': caps[net], 'status': 'NOT_MEASURED'}
        results['observations'][role] = record
        command = ['kpex', '--pdk', cfg['pdk'], '--gds', str(path), '--cell', 'TOP',
                   '--fastercap', '--threads', '1', '--out_dir', str(out/role)]
        record['command'] = command
        try:
            with (out/f'{role}.log').open('w') as stream:
                process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                           cwd=out, start_new_session=True)
                try:
                    process.wait(timeout=cfg.get('timeout_seconds', 60))
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    raise
                run = process
            record['exit_code'] = run.returncode
            matrices = list((out/role).rglob('*FasterCap_Result_Matrix_Avg.csv'))
            if run.returncode == 0 and len(matrices) == 1:
                record['fastercap_ff'] = fastercap_total(matrices[0], safe)
                record['ratio'] = record['fastercap_ff'] / caps[net]
                record['matrix'] = str(matrices[0])
                record['status'] = 'OBSERVED'
        except subprocess.TimeoutExpired:
            record['detail'] = 'Field solver exceeded the time bound; no capacitance reported.'
        (out/'correlation.json').write_text(json.dumps(results, indent=2)+'\n')


if __name__ == '__main__':
    main()
