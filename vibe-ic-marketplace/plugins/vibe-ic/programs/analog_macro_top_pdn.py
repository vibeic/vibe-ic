"""Native macro-top PDN geometry. All nets/pins come from the declaration/ODB.

The PDK chooses routing layers, widths, pitches and via definitions. Pad-only
rails use the existing pad network and its external supply landing; a mesh is
only needed for rails with core loads. Native macro grids connect the macro pins.
No abstract blockage is erased.
"""
from pathlib import Path
import json
import subprocess

from librelane_contract import Refusal


def box(rect):
    return (rect.xMin(), rect.yMin(), rect.xMax(), rect.yMax())


def area(rect):
    a, b, c, d = box(rect)
    return (c-a)*(d-b)


def geometries(term):
    return [(layer, rect) for layer, rect in term.getGeometries() if layer.getRoutingLevel() > 0]


def bond_geometry(term, side):
    """The declared terminal's outermost metal is the external supply port."""
    def distance(item):
        layer, rect = item
        a, b, c, d = box(rect)
        edge = {"south": b, "west": a, "north": -d, "east": -c}[side]
        return edge, -layer.getRoutingLevel(), -area(rect)
    shapes = geometries(term)
    if not shapes:
        raise Refusal("A18_SUPPLY_PAD_ACCESS_ABSENT", term.getMTerm().getName())
    return min(shapes, key=distance)


def loaded_rails(block, intent):
    return {term.getNet().getName() for name in intent["core_instances"]
            for term in block.findInst(name).getITerms()
            if term.getNet() and term.getNet().getName() in intent["rails"]}



def pad_landing_pairs(terms, core, mesh_layer):
    """Plan explicit native via links, without inferring hidden pad connectivity.

    A lower landing fully covered by a higher landing of its own terminal can
    request that single layer-to-layer connection; the higher landing itself
    still requests a route towards the mesh. This avoids two independent
    stacks through the same upper cut interfaces. If any entering shape on a
    layer is not covered, keep that layer's direct mesh connection.
    """
    mesh_level = mesh_layer.getRoutingLevel()
    by_layer = {}
    levels = {}
    for term in terms:
        if term.getMTerm().getSigType() not in ("POWER", "GROUND"):
            continue
        entering = [(layer, box(rect)) for layer, rect in geometries(term)
                    if layer.getRoutingLevel() < mesh_level
                    and max(rect.xMin(), core[0]) < min(rect.xMax(), core[2])
                    and max(rect.yMin(), core[1]) < min(rect.yMax(), core[3])]
        for layer, rect in entering:
            name = layer.getName()
            levels[name] = layer.getRoutingLevel()
            covering = {upper.getName() for upper, over in entering
                        if upper.getRoutingLevel() > layer.getRoutingLevel()
                        and over[0] <= rect[0] and over[1] <= rect[1]
                        and rect[2] <= over[2] and rect[3] <= over[3]}
            # Only a higher landing on the same terminal can share the lower
            # layer's explicit native access rule. Intersect over every shape
            # on that layer, including different terminals of the same pad.
            if name in by_layer:
                by_layer[name].intersection_update(covering)
            else:
                by_layer[name] = covering
    return {(lower, min(covering, key=lambda n: (levels[n], n)) if covering
                      else mesh_layer.getName())
            for lower, covering in by_layer.items()}
 

def _stripe_offset(left, right, blocks, count, width, spacing, pitch, offset):
    """Without a ring, keep a complete group of vertical stripes clear of the blocks."""
    start = left
    candidate = None
    for lo, hi in sorted(blocks) + [(right, right)]:
        first = start + spacing + width / 2
        last = lo - count * (width + spacing) + width / 2
        if first <= last and pitch > 0:
            if first + (left + offset - first) % pitch <= last:
                return offset
            if candidate is None:
                candidate = (start + spacing - left) % pitch + width / 2
        start = max(start, hi)
    return offset if candidate is None else candidate


def prepare_recipe(odb_path, config, intent, prefix, destination):
    import odb
    db = odb.dbDatabase.create()
    odb.read_db(db, str(odb_path))
    block = db.getChip().getBlock()
    units = block.getDbUnitsPerMicron()
    core = box(block.getCoreArea())
    vertical, horizontal = config["PDN_VERTICAL_LAYER"], config["PDN_HORIZONTAL_LAYER"]
    powers = [n for n, kind in intent["rails"].items() if kind == "POWER"]
    grounds = [n for n, kind in intent["rails"].items() if kind == "GROUND"]
    # Only supply ports in the declared pad order have external pad bands.
    external = [n for n in intent["rails"] if any(p["port"] == n for p in intent["pads"])]
    unbanded = [n for n in external if not any(
        p["port"] == n and block.findInst(p["name"]).findITerm(p["terminal"]).getMTerm().getSigType()
        in ("POWER", "GROUND") for p in intent["pads"])]
    secondary = [n for n in intent["rails"] if n not in (powers[0], grounds[0])]
    tech = db.getTech()
    v_layer, h_layer = tech.findLayer(vertical), tech.findLayer(horizontal)
    lower_layers = [layer for layer in tech.getLayers()
                    if 0 < layer.getRoutingLevel() < v_layer.getRoutingLevel()
                    and layer.getDirection() == v_layer.getDirection()]
    lower = max(lower_layers, key=lambda layer: layer.getRoutingLevel(), default=None)
    ring_vertical = lower.getName() if unbanded and lower is not None else vertical
    lines = [prefix, f"set_voltage_domain -name Core -power {{{powers[0]}}} -ground {{{grounds[0]}}} "
             + "-secondary_power {" + " ".join(secondary) + "}",
             f"define_pdn_grid -name a18_grid -starts_with POWER -pins {{{vertical} {horizontal}}}"]
    for axis, layer in (("V", vertical), ("H", horizontal)):
        stripe = {key: config["PDN_"+axis+key] for key in ("WIDTH", "PITCH", "OFFSET", "SPACING")}
        if axis == "V" and not intent["pads"]:
            boxes = [block.findInst(name).getBBox() for name in intent["core_instances"]]
            stripe["OFFSET"] = _stripe_offset(
                core[0], core[2], [(b.xMin(), b.xMax()) for b in boxes], len(intent["rails"]),
                *(round(float(stripe[key])*units) for key in ("WIDTH", "SPACING", "PITCH", "OFFSET"))) / units
        args = " ".join(f"-{key.lower()} {value}" for key, value in stripe.items())
        lines.append(f"add_pdn_stripe -grid a18_grid -layer {{{layer}}} {args} -starts_with POWER "
                     + "-nets {" + " ".join(intent["rails"]) + "}" + (" -extend_to_core_ring" if external else ""))
    width_v, width_h = float(config["PDN_CORE_RING_VWIDTH"]), float(config["PDN_CORE_RING_HWIDTH"])
    if external:
        lines.append(f"add_pdn_ring -grid a18_grid -layers {{{ring_vertical} {horizontal}}} "
                     f"-widths {{{width_v} {width_h}}} "
                     f"-spacings {{{config['PDN_CORE_RING_VSPACING']} {config['PDN_CORE_RING_HSPACING']}}} "
                     f"-{'pad_offsets' if unbanded else 'core_offsets'} "
                     f"{{{config['PDN_CORE_RING_VOFFSET']} {config['PDN_CORE_RING_HOFFSET']}}} "
                     + "-nets {" + " ".join(unbanded or external) + "} -connect_to_pads")
    # Ring positions follow actual placed pad PG bands, rather than a uniform
    # distance from the core. Corners are opaque; their internal PG connection
    # remains part of the verified pad cells.
    for net in external:
        supply_pads = [p for p in intent["pads"] if p["port"] == net
                       and block.findInst(p["name"]).findITerm(p["terminal"]).getMTerm().getSigType()
                       in ("POWER", "GROUND")]
        if not supply_pads:
            continue
        centers = {}
        for pad in intent["pads"]:
            inst = block.findInst(pad["name"])
            axis = 1 if pad["side"] in ("south", "north") else 0
            candidates = [r for t in inst.getITerms() if t.getNet() and t.getNet().getName() == net
                          for l, r in geometries(t) if l.getName() == vertical]
            if candidates:
                reverse = pad["side"] in ("south", "west")
                chosen = sorted(candidates, key=lambda r: box(r)[axis]+box(r)[axis+2], reverse=reverse)[0]
                centers.setdefault(pad["side"], []).append((box(chosen)[axis]+box(chosen)[axis+2])/2/units)
        if set(centers) != {"south", "east", "north", "west"}:
            raise Refusal("A18_PAD_PG_BAND_ABSENT", net)
        c = {side: sum(values)/len(values) for side, values in centers.items()}
        # OpenROAD expects left, bottom, right, top offsets from the core.
        offsets = [core[0]/units-c["west"]-width_v/2, core[1]/units-c["south"]-width_h/2,
                   c["east"]-core[2]/units-width_v/2, c["north"]-core[3]/units-width_h/2]
        if min(offsets) < 0:
            raise Refusal("A18_PAD_PG_BAND_INSIDE_CORE", net)
        lines.append(f"add_pdn_ring -grid a18_grid -layers {{{vertical} {horizontal}}} "
                     f"-widths {{{width_v} {width_h}}} "
                     f"-spacings {{{config['PDN_CORE_RING_VSPACING']} {config['PDN_CORE_RING_HSPACING']}}} "
                     + "-core_offsets {" + " ".join(map(str, offsets)) + "} -nets {" + net + "}")
    # Pad PG layers keep explicit native access. Chain fully covered
    # landings on one terminal; keep distinct/uncovered landings direct.
    # Different pads must not inherit each other's connection recipe.
    pad_access, pad_groups = [], {}
    mesh = min((v_layer, h_layer), key=lambda layer: layer.getRoutingLevel())
    mesh_level = mesh.getRoutingLevel()
    for inst in block.getInsts():
        if not inst.getMaster().isPad() or inst.getName() in intent["core_instances"]:
            continue
        connections = pad_landing_pairs(inst.getITerms(), core, mesh)
        if connections:
            pad_access.append(inst.getName())
            pad_groups.setdefault(tuple(sorted(connections)), []).append(inst.getName())
    pin_layers = {l.getName() for inst in block.getInsts() for t in inst.getITerms()
                  if t.getNet() and t.getNet().getName() in intent["rails"] for l, _ in geometries(t)}
    pin_layers.update(layer.getName() for name in pad_access
                      for term in block.findInst(name).getITerms()
                      if term.getMTerm().getSigType() in ("POWER", "GROUND")
                      for layer, _ in geometries(term))
    pairs = {tuple(sorted((a, b), key=lambda n: db.getTech().findLayer(n).getRoutingLevel()))
             for a in pin_layers | {vertical, horizontal, ring_vertical}
             for b in {vertical, horizontal, ring_vertical} if a != b}
    lower_horizontal = max((layer for layer in tech.getLayers()
                            if 0 < layer.getRoutingLevel() < mesh_level
                            and layer.getDirection() == h_layer.getDirection()),
                           key=lambda layer: layer.getRoutingLevel(), default=None)
    normal, access = [], []
    for name in intent["core_instances"]:
        inst = block.findInst(name)
        parallel = any(layer.getName() == vertical and rect.dx() > rect.dy()
                       for term in inst.getITerms()
                       if term.getNet() and term.getNet().getName() in intent["rails"]
                       for layer, rect in geometries(term))
        lower_nets = ({term.getNet().getName() for term in inst.getITerms()
                       if term.getNet() and term.getNet().getName() in intent["rails"]
                       and any(layer.getRoutingLevel() < mesh_level
                               for layer, _ in geometries(term))}
                      if lower_horizontal is not None and not parallel else set())
        if lower is not None and (parallel or lower_nets):
            access.append((name, lower_nets))
        else:
            normal.append(name)
    grids = ["a18_grid"]
    if access:
        length = max(block.getCoreArea().dx(), block.getCoreArea().dy())
        for index, (name, lower_nets) in enumerate(access):
            ring_h = lower_horizontal if lower_nets else h_layer
            widths = [float(config["PDN_VWIDTH"]),
                      float(config["PDN_HWIDTH"]) if lower_nets else h_layer.getWidth()/units]
            spacings = []
            for layer, width in zip((lower, ring_h), widths):
                w = round(width*units)
                spacing = max([layer.getSpacing(w, length), layer.findTwSpacing(w, w, length)]
                              + [rule.getSpacing(w, length) for rule in layer.getTechLayerSpacingTablePrlRules()
                                 if not rule.isWrongDirection()])
                spacings.append(spacing/units)
            access_pairs = pairs | {tuple(sorted((lower.getName(), name),
                                    key=lambda n: tech.findLayer(n).getRoutingLevel()))
                                    for name in pin_layers | {vertical, horizontal, ring_h.getName()}
                                    if name != lower.getName()}
            access_pairs.update(tuple(sorted((ring_h.getName(), name),
                                key=lambda n: tech.findLayer(n).getRoutingLevel()))
                                for name in (vertical, horizontal) if name != ring_h.getName())
            grid = f"a18_access_{index}"
            inst = block.findInst(name)
            nets = lower_nets or {term.getNet().getName() for term in inst.getITerms() if term.getNet()}
            ordered = [net for kind in ("POWER", "GROUND") for net, role in intent["rails"].items()
                       if role == kind and net in nets]
            lines.append(f"define_pdn_grid -macro -name {grid} -instances {{{name}}} -grid_over_boundary -halo {{0}} -starts_with POWER")
            lines.append(f"add_pdn_ring -grid {grid} -layers {{{lower.getName()} {ring_h.getName()}}} "
                         + "-widths {" + " ".join(map(str, widths)) + "} -spacings {"
                         + " ".join(map(str, spacings)) + "} -core_offsets {"
                         + str(config["PDN_CORE_RING_VSPACING"]) + " " + str(config["PDN_CORE_RING_VSPACING"])
                         + "} -nets {" + " ".join(ordered) + "}")
            for a, b in sorted(access_pairs):
                lines.append(f"add_pdn_connect -grid {grid} -layers {{{a} {b}}}")
    if normal:
        lines.append("define_pdn_grid -macro -name a18_macros -instances {"
                     + " ".join(normal) + "} -grid_over_boundary -halo {0}")
        grids.append("a18_macros")
    pad_connections = {}
    for index, (connections, pads) in enumerate(sorted(pad_groups.items())):
        grid = "a18_pad_access" if len(pad_groups) == 1 else f"a18_pad_access_{index}"
        lines.append(f"define_pdn_grid -macro -name {grid} -instances {{"
                     + " ".join(sorted(pads)) + "} -grid_over_pg_pins -halo {0}")
        grids.append(grid)
        pad_connections[grid] = connections
    for grid in grids:
        for a, b in sorted(pad_connections.get(grid, pairs)):
            lines.append(f"add_pdn_connect -grid {grid} -layers {{{a} {b}}}")
    Path(destination).write_text("\n".join(lines)+"\n")


def drop_vias_inside_pads(block, rails):
    """Remove supply vias only where one pad pin repeats a landing on every via metal.

    The pad joins those metals with its own cuts, which its LEF does not show to
    pdngen; a second set of cuts over them breaks the via size and space rules."""
    pins = {}
    for inst in block.getInsts():
        if not inst.getMaster().isPad():
            continue
        for term in inst.getITerms():
            if term.getNet() and term.getNet().getName() in rails:
                layers_by_rect = {}
                for layer, rect in geometries(term):
                    layers_by_rect.setdefault(box(rect), set()).add(layer.getName())
                pins.setdefault(term.getNet().getName(), []).append((box(inst.getBBox()), layers_by_rect))

    def shared_landing(layers_by_rect, metals, cut):
        # Different rectangles can cross at the cut and still need the via.
        return any(metals <= layers and r[0] <= cut[0] and r[1] <= cut[1]
                   and cut[2] <= r[2] and cut[3] <= r[3] for r, layers in layers_by_rect.items())

    dropped = 0
    for rail, terms in pins.items():
        for wire in block.findNet(rail).getSWires():
            for shape in list(wire.getWires()):
                if not shape.isVia():
                    continue
                x, y = shape.getViaXY()
                boxes = (shape.getBlockVia() or shape.getTechVia()).getBoxes()
                cuts = [q for q in boxes if q.getTechLayer().getRoutingLevel() == 0]
                metals = {q.getTechLayer().getName() for q in boxes} - {q.getTechLayer().getName() for q in cuts}
                cut = (x + min(q.xMin() for q in cuts), y + min(q.yMin() for q in cuts),
                       x + max(q.xMax() for q in cuts), y + max(q.yMax() for q in cuts))
                if any(b[0] < cut[2] and cut[0] < b[2] and b[1] < cut[3] and cut[1] < b[3]
                       and shared_landing(layers_by_rect, metals, cut) for b, layers_by_rect in terms):
                    type(shape).destroy(shape)
                    dropped += 1
    return dropped


def connect_pad_ties(db, intent, config):
    import odb
    block, tech = db.getChip().getBlock(), db.getTech()
    routing = sorted([l for l in tech.getLayers() if l.getRoutingLevel()>0], key=lambda l:l.getRoutingLevel())
    target_layer = tech.findLayer(config["PDN_VERTICAL_LAYER"])
    half = round(float(config["PDN_VWIDTH"])*block.getDbUnitsPerMicron()/2)
    for pad in intent["pads"]:
        inst = block.findInst(pad["name"])
        for term in inst.getITerms():
            net = term.getNet()
            if not net or net.getName() not in intent["rails"] or term.getMTerm().getSigType() in ("POWER", "GROUND"):
                continue
            # External bond terminals are already connected inside the pad.
            if term.getMTerm().getName() == pad["terminal"]:
                continue
            source_layer, rect = max(geometries(term), key=lambda t:t[0].getRoutingLevel())
            pg = [(l,r) for t in inst.getITerms() if t != term and t.getNet() == net
                  and t.getMTerm().getSigType() in ("POWER","GROUND")
                  for l,r in geometries(t) if l == target_layer]
            if not pg:
                continue
            if source_layer.getRoutingLevel()>target_layer.getRoutingLevel():
                raise Refusal("A18_PAD_TIE_ACCESS_ABSENT", f"{pad['name']}/{term.getMTerm().getName()}")
            x, y = (rect.xMin()+rect.xMax())//2, (rect.yMin()+rect.yMax())//2
            _, target = min(pg, key=lambda t:abs((t[1].xMin()+t[1].xMax())//2-x)+abs((t[1].yMin()+t[1].yMax())//2-y))
            sw = net.getSWires()[0]
            levels = [l for l in routing if source_layer.getRoutingLevel() <= l.getRoutingLevel() <= target_layer.getRoutingLevel()]
            for lo, hi in zip(levels, levels[1:]):
                vias = [v for v in tech.getVias() if {q.getTechLayer().getName() for q in v.getBoxes()
                        if q.getTechLayer().getRoutingLevel()>0} == {lo.getName(),hi.getName()}]
                if lo == source_layer:
                    vias = [v for v in vias if all(rect.xMin() <= x+q.xMin() and x+q.xMax() <= rect.xMax()
                            and rect.yMin() <= y+q.yMin() and y+q.yMax() <= rect.yMax()
                            for q in v.getBoxes() if q.getTechLayer() == lo)]
                if not vias:
                    raise Refusal("A18_PAD_TIE_VIA_ABSENT", f"{pad['name']}/{term.getMTerm().getName()}: {lo.getName()}")
                via = min(vias, key=lambda v:sum(area(q) for q in v.getBoxes()))
                odb.dbSBox.create(sw, via, x, y, "STRIPE")
            tx = max(target.xMin()+half, min(x,target.xMax()-half))
            ty = max(target.yMin()+half, min(y,target.yMax()-half))
            odb.dbSBox.create(sw,target_layer,min(x,tx)-half,y-half,max(x,tx)+half,y+half,"STRIPE")
            if ty != y:
                odb.dbSBox.create(sw,target_layer,tx-half,min(y,ty)-half,tx+half,max(y,ty)+half,"STRIPE")


def finish(odb_path, intent, config, directory):
    import odb
    db = odb.dbDatabase.create(); odb.read_db(db,str(odb_path))
    block = db.getChip().getBlock()
    loaded = loaded_rails(block, intent)
    for net_name in set(intent["rails"])-loaded:
        pads = [p for p in intent["pads"] if p["port"] == net_name]
        if not pads:
            raise Refusal("A18_SUPPLY_PAD_ABSENT", net_name)
        net = block.findNet(net_name)
        for sw in list(net.getSWires()):
            odb.dbSWire.destroy(sw)
        sw = odb.dbSWire.create(net,"ROUTED")
        bt = block.findBTerm(net_name)
        for bp in list(bt.getBPins()):
            odb.dbBPin.destroy(bp)
        for pad in pads:
            layer, rect = bond_geometry(block.findInst(pad["name"]).findITerm(pad["terminal"]),pad["side"])
            bp = odb.dbBPin.create(bt); bp.setPlacementStatus("FIRM")
            odb.dbBox.create(bp,layer,*box(rect))
            odb.dbSBox.create(sw,layer,*box(rect),"STRIPE")
    drop_vias_inside_pads(block, intent["rails"])
    connect_pad_ties(db,intent,config)
    odb.write_db(db,str(odb_path))
    odb.write_def(block,str(Path(odb_path).with_suffix(".def")))
    return {"core_load_rails": sorted(loaded), "pad_only_rails": sorted(set(intent["rails"])-loaded)}


def unlisted_supply_nets(block, rails):
    """Supply nets the layout actually carries that the rail intent omits:
    nets typed POWER/GROUND, and nets on a POWER/GROUND pin of a placed cell."""
    found = {net.getName() for net in block.getNets() if net.getSigType() in ("POWER", "GROUND")}
    for inst in block.getInsts():
        for term in inst.getITerms():
            if term.getNet() is not None and term.getMTerm().getSigType() in ("POWER", "GROUND"):
                found.add(term.getNet().getName())
    return sorted(found - set(rails))


def supply_pin_ties(block, rails):
    """PG pins of placed cells that sit on a checked rail of another name
    (for example a pad ring's iovss pins on vss): a design fact reported with
    the rails, not a verdict."""
    ties = {}
    for inst in block.getInsts():
        for term in inst.getITerms():
            net = term.getNet()
            mterm = term.getMTerm()
            if net is not None and net.getName() in rails and mterm.getSigType() in ("POWER", "GROUND") \
                    and mterm.getName() != net.getName():
                key = (mterm.getName(), net.getName())
                ties[key] = ties.get(key, 0) + 1
    return [{"pin": pin, "rail": rail, "count": count} for (pin, rail), count in sorted(ties.items())]


def check(odb_path, rails, directory, openroad):
    """Recheck every final rail with the unchanged native connectivity checker.

    The checked rails are the declared intent; a supply net the layout carries
    that the intent omits would never be checked, so it is refused by name."""
    import odb
    db = odb.dbDatabase.create()
    odb.read_db(db, str(odb_path))
    block = db.getChip().getBlock()
    missing = unlisted_supply_nets(block, rails)
    ties = supply_pin_ties(block, rails)
    if missing:
        raise Refusal("A18_SUPPLY_NET_NOT_CHECKED",
                      "supply net(s) carried by the layout but absent from the rail intent, so never checked: "
                      + ", ".join(missing))
    directory = Path(directory)
    script = directory / "check-final-pdn.tcl"
    lines = [f"read_db {{{odb_path}}}", "set failed 0"]
    for rail in rails:
        lines += [f"if {{[catch {{check_power_grid -net {{{rail}}} -error_file {{{directory / (rail+'-final-grid-errors.rpt')}}}}} result] || !$result}} {{",
                  f"  puts stderr {{A18_FINAL_PDN_FAILED: {rail}}}", "  set failed 1", "}"]
    lines.append("exit $failed")
    script.write_text("\n".join(lines)+"\n")
    with (directory / "check-final-pdn.log").open("w") as log:
        subprocess.run([openroad,"-exit",str(script)],stdout=log,stderr=subprocess.STDOUT,check=True)
    return {"rails_checked": list(rails), "supply_pin_ties": ties}
