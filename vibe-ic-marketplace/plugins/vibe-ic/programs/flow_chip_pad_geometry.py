"""Pure pre-floorplan pad access planning from PDK LEF/track geometry.

No EDA State is executed, rewound or modified. The routing grid and capacity
are unchanged. Native routing/DRC/LVS remain the acceptance measurements.
"""
import math
from pathlib import Path
import statistics


def routing_grid(native):
    """The pinned OpenROAD 15-track grid rule, using the actual PDK tracks.

    The 0.4.76 binary counts frontside routing layers in LEF order (including
    layers below RT_MIN_LAYER); this is not the rejected GCell pitch change.
    """
    from flow_chip_inputs import _paths
    import openroad

    reader = openroad.Tech()
    for path in _paths(native.get("TECH_LEFS")):
        with Path(path).open("rb"):
            pass
        reader.readLef(str(path))
    tech = reader.getDB().getTech()
    tracks = native.get("FP_TRACKS_INFO")
    if tech is None or not tracks or not Path(tracks).is_file():
        return None
    units = tech.getDbUnitsPerMicron()
    pitches = {}
    for line in Path(tracks).read_text().splitlines():
        words = line.split()
        if len(words) == 4 and not line.lstrip().startswith("#"):
            pitches[words[0], words[1]] = float(words[3])
    layers, enabled = [], []
    for layer in tech.getLayers():
        if layer.getType() != "ROUTING":
            continue
        direction = layer.getDirection()
        if direction not in ("HORIZONTAL", "VERTICAL") or layer.isBackside():
            return None
        name = layer.getName()
        axis = "Y" if direction == "HORIZONTAL" else "X"
        if (name, axis) not in pitches:
            return None
        pitch = round(pitches[name, axis] * units)
        layers.append(name)
        enabled.append(pitch - pitch % 2)
        if name == native.get("RT_MAX_LAYER"):
            break
    if not enabled or layers[-1] != native.get("RT_MAX_LAYER"):
        return None
    tile = 15 * (enabled[-1] if len(enabled) < 4 else int(statistics.median(enabled[1:4])))
    return units, tile, layers


def accessible(native, chosen, ordered, library, die, grid):
    units, tile, layers = grid
    level = {name: i for i, name in enumerate(layers)}
    if native.get("RT_MIN_LAYER") not in level:
        return None
    minimum = level[native["RT_MIN_LAYER"]]
    edge = round(float(native["PAD_EDGE_SPACING"]) * units)
    found = False
    for side, names in ordered.items():
        axis = 1 if side in ("S", "N") else 0
        sign = 1 if side in ("S", "W") else -1
        origin = round(die[axis] * units)
        for name in names:
            entry = chosen[name]
            master = entry["master"]
            height = round(library["sizes"][master][1] * units)
            boundary = (round(die[axis] * units) + edge + height if sign > 0
                        else round(die[axis + 2] * units) - edge - height)
            connected = {*entry.get("ties", {}), *entry.get("local_tie_sources", {}).values(),
                         *entry.get("enable_net", {}), *entry.get("receiver_output", {}),
                         entry.get("core_pin"), entry.get("terminal")}
            for pin, shapes in library.get("pin_ports", {}).get(master, {}).items():
                if pin not in connected or library["roles"].get(master, {}).get(pin, (None, None))[1] in ("POWER", "GROUND"):
                    continue
                boxes = [(level[layer], box) for layer, box in shapes
                         if layer in level and level[layer] >= minimum]
                if not boxes:
                    continue
                connection = max(layer for layer, _ in boxes)
                for layer, box in boxes:
                    x0, y0, x1, y1 = [round(v * units) for v in box]
                    if layer != connection or max(x1 - x0, y1 - y0) >= tile or y1 > 0 or y0 >= 0:
                        continue
                    found = True
                    lo, hi = ((boundary - y1, boundary - y0) if sign > 0
                              else (boundary + y0, boundary + y1))
                    centre = (lo + hi) // 2 - origin
                    projected = (centre // tile) * tile + tile // 2 + origin
                    if sign * (projected - boundary) < 0:
                        return False
    return True if found else None


def pad_edge_spacing(native, chosen, ordered, library, area, placement, pdn, floorplan):
    edge = float(native["PAD_EDGE_SPACING"])
    # These native row rotations expose the local -Y escape band toward the
    # core. Other/custom pad arrangements retain their declared configuration.
    if any(native.get("PAD_ROTATION_" + axis) != "R180" for axis in ("HORIZONTAL", "VERTICAL")):
        return edge
    grid = routing_grid(native)
    if grid is None:
        return edge
    from flow_chip_inputs import pads
    sites = pads.IoLibrary(library["lefs"], pads.discover_io_library_configs(library["root"], library["pdk"], context=native), context=native)
    site = sites.resolve_site(native["PAD_SITE_NAME"])
    if site is None:
        return edge
    quantum = float(site["size"][0])
    for index in range(math.ceil(grid[1] / grid[0] / quantum) + 1):
        value = edge + index * quantum
        candidate = {**native, "PAD_EDGE_SPACING": value}
        try:
            die, _, _ = floorplan(candidate, chosen, ordered, library, area, placement, pdn)
        except ValueError:
            continue
        good = accessible(candidate, chosen, ordered, library, die, grid)
        if good is None or good:
            return value
    return edge
