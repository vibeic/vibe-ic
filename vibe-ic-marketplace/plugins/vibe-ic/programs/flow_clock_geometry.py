from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR
import fnmatch
import gzip
import math
import re

from flow_pdn_current import matching, paths
from spice_correlation_check import correlation_conditions, _signal_pins


def _buffer_input_caps(library, excluded):
    unit = next((child for child in library.children if child.id == "capacitive_load_unit"), None)
    if (unit is None or len(unit.args) != 2
            or unit.args[1].strip().strip('"').lower() not in ("ff", "pf", "nf")):
        return None
    scale = correlation_conditions(library)["cap_unit_pf"]
    values = []
    for cell in library.children:
        if cell.id != "cell":
            continue
        name = cell.args[0].strip().strip('"')
        attributes = {child.id: child.value.strip().strip('"')
                      for child in cell.children if child.value}
        if (any(fnmatch.fnmatchcase(name, pattern) for pattern in excluded)
                or any(attributes.get(name) == "true"
                       for name in ("dont_use", "is_level_shifter", "is_pad"))):
            continue
        pins = {name: {child.id: child.value.strip().strip('"')
                       for child in pin.children if child.value}
                for name, pin in _signal_pins(cell)}
        if any(pin.get("direction") not in {"input", "output"} for pin in pins.values()):
            continue
        inputs = [name for name, pin in pins.items() if pin.get("direction") == "input"]
        outputs = [pin for pin in pins.values() if pin.get("direction") == "output"]
        if len(inputs) != 1 or len(outputs) != 1:
            continue
        function = (outputs[0].get("function") or "").strip("() ")
        if function != inputs[0] or outputs[0].get("three_state") is not None:
            continue
        caps = [pins[inputs[0]].get(name)
                for name in ("capacitance", "rise_capacitance", "fall_capacitance")]
        caps = [float(value) * scale for value in caps if value is not None]
        if not caps or any(not math.isfinite(value) or value < 0 for value in caps):
            return None
        values.append(max(caps))
    return values


def clock_settings(config):
    if (config.get("PNR_SDC_FILE") or config.get("SIGNOFF_SDC_FILE")
            or float(config.get("CTS_CLK_MAX_WIRE_LENGTH") or 0) != 0):
        return {}
    limit = config.get("MAX_CAPACITANCE_CONSTRAINT")
    corners = config.get("STA_CORNERS") or []
    layers = config.get("CLOCK_WIRE_RC_LAYERS") or []
    if limit is None or not corners or not layers:
        return {}
    wire_caps = []
    for corner in corners:
        views = [view for pattern, view in (config.get("LAYERS_RC") or {}).items()
                 if fnmatch.fnmatchcase(corner, pattern)]
        for layer in layers:
            caps = [view[layer].get("cap") for view in views if layer in view]
            if not caps or any(value is None for value in caps):
                return {}
            wire_caps.extend(float(value) for value in caps)
    excluded = list(config.get("EXTRA_EXCLUDED_CELLS") or [])
    try:
        for path in paths(config.get("PNR_EXCLUDED_CELL_FILE")):
            excluded.extend(word for line in path.read_text().splitlines()
                            for word in line.split("#", 1)[0].split())
        libraries = {path for corner in corners for path in matching(config.get("LIB") or {}, corner)}
        if not libraries or any(not matching(config.get("LIB") or {}, corner) for corner in corners):
            return {}
        input_caps = []
        for path in libraries:
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rt") as stream:
                from libparse import LibertyParser
                if path.suffix == ".gz":
                    import vibeic_temp
                    with vibeic_temp.TemporaryFile(mode="w+") as native_stream:
                        native_stream.write(stream.read())
                        native_stream.seek(0)
                        library = LibertyParser(native_stream).ast
                else:
                    library = LibertyParser(stream).ast
                values = _buffer_input_caps(library, excluded)
            if values is None:
                return {}
            input_caps.extend(values)
        grids = []
        for path in set(paths(config.get("TECH_LEFS"))):
            grid = re.search(r"\bMANUFACTURINGGRID\s+([0-9.eE+-]+)\s*;", path.read_text(), re.I)
            if grid is None:
                return {}
            grids.append(Decimal(grid[1]))
    except OSError:
        return {}
    if (not input_caps or not grids or any(not value.is_finite() or value <= 0 for value in grids)
            or any(not math.isfinite(value) or value <= 0 for value in wire_caps)
            or not math.isfinite(float(limit))):
        return {}
    remaining = Decimal(str(limit)) - Decimal(str(max(input_caps)))
    if remaining <= 0:
        return {}
    quantum = max(grids)
    length = remaining / Decimal(str(max(wire_caps)))
    length = (length / quantum).to_integral_value(rounding=ROUND_FLOOR) * quantum
    return {"CTS_CLK_MAX_WIRE_LENGTH": float(length)} if length > 0 else {}
