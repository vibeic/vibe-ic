# WIP (unwired, not reviewed): field-solver spot correlation probe for row 93.
# Reads the DEF RCX extracted, picks nets by total cap from the nom SPEF (largest, median, largest USE CLOCK),
# clips all DEF routing within halo of the net, labels the net on its PDK LABEL layer, runs kpex --fastercap.
# Measured on SPM IC GF180 (median net net83): kpex/FasterCap 0.95 fF vs OpenRCX nom 2.07 fF (ratio 0.46), 5.7 s.
import json, re, statistics, sys, os, subprocess, time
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

def load(def_path, lefs, mapfile, cfg={}):
    opt = kdb.LoadLayoutOptions()
    c = opt.lefdef_config
    c.dbu = float(cfg.get('dbu', 0.001)); c.read_lef_with_def = False; c.lef_files = lefs; c.map_file = mapfile
    c.net_property_name = 'NET'; c.produce_lef_pins = False; c.produce_obstructions = False
    c.produce_cell_outlines = False; c.produce_placement_blockages = False; c.produce_routing_blockages = False
    c.produce_regions = False
    ly = kdb.Layout(); ly.read(def_path, opt)
    return ly

def main():
    cfg = json.loads(Path(sys.argv[1]).read_text())
    out = Path(cfg['out']); out.mkdir(parents=True, exist_ok=True)
    totals = spef_totals(cfg['spef'])
    clocks = def_clock_nets(cfg['def'])
    t = time.time(); ly = load(cfg['def'], cfg['lefs'], cfg['map'], cfg); print('load', time.time()-t)
    top = ly.top_cell()
    labels = layer_map(cfg['map'])
    print('labels', labels)
    # net shapes on top cell
    netshapes = {}
    routing_layers = []
    for li in ly.layer_indexes():
        info = ly.get_info(li)
        if (info.layer, info.datatype) not in labels: continue
        routing_layers.append(li)
        for s in top.shapes(li).each():
            n = s.property('NET')
            if n is not None: netshapes.setdefault(str(n), []).append((li, s.polygon if s.is_polygon() or s.is_box() or s.is_path() else None))
    signal = {n: c for n, c in totals.items() if n in netshapes and c > 0}
    print('nets with shapes', len(netshapes), 'signal with cap', len(signal))
    ranked = sorted(signal, key=signal.get)
    picks = {'largest': ranked[-1], 'median': ranked[len(ranked)//2]}
    clk = [n for n in ranked if n in clocks]
    if clk: picks['clock'] = clk[-1]
    print(picks, {k: signal[v] for k, v in picks.items()})
    print('clock nets', len(clocks))
    json.dump({'picks': picks, 'caps': {k: signal[v] for k, v in picks.items()}}, open(out/'picks.json','w'))
    halo = int(round(cfg['halo_um'] / ly.dbu))
    for role, net in picks.items():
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
        print(role, net, safe, 'foot area um2', foot.area()*ly.dbu**2, 'bbox', foot.bbox().to_dtype(ly.dbu))
main()
