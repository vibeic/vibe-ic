from __future__ import annotations

from decimal import Decimal, ROUND_CEILING
import fnmatch
import gzip
import json
import math
import shutil
from pathlib import Path
import re

from em_current_density_check import parse_lef_jmax


def paths(value):
    if isinstance(value, dict):
        return [path for item in value.values() for path in paths(item)]
    if isinstance(value, (list, tuple)):
        return [path for item in value for path in paths(item)]
    return [Path(str(value))] if value else []


def matching(views, corner):
    return [path for pattern, value in views.items() if fnmatch.fnmatchcase(corner, pattern)
            for path in paths(value)]


def _core_libraries(config, corner):
    """Select the current native corner's core Liberty authority.

    CELL_LIBS is LibreLane's current name, LIB its legacy spelling. A
    populated second spelling must identify the same files for this corner;
    neither substitutes a guessed voltage for unavailable/conflicting input.
    """
    selected = []
    for key in ("CELL_LIBS", "LIB"):
        mapping = config.get(key)
        if mapping is None or mapping == {}:
            continue
        if not isinstance(mapping, dict) or any(not isinstance(k, str) for k in mapping):
            return [], f"Invalid native {key} corner mapping."
        libraries = list(dict.fromkeys(matching(mapping, corner)))
        if not libraries:
            return [], f"No native {key} library matched this corner."
        if selected and set(selected) != set(libraries):
            return [], "Native CELL_LIBS and LIB disagree for this corner."
        if not selected:
            selected = libraries
    if not selected or any(not library.is_file() for library in selected):
        return [], "The native core cell libraries for this corner are unavailable."
    return selected, None


def estimated_current(config, metrics):
    samples = []
    if len(config.get("VDD_NETS") or []) != 1 or len(config.get("GND_NETS") or []) != 1:
        return None, samples
    for key, power in metrics.items():
        if not key.startswith("power__total__corner:"):
            continue
        corner = key.split("__corner:", 1)[1]
        voltages = set()
        # The one core supply net's voltage is the core cells' own. Pads, extra libraries and
        # macros may add other rails to the aggregate power; that power is nonnegative, so the
        # aggregate over the core voltage bounds the core-rail current from above.
        libraries, unavailable = _core_libraries(config, corner)
        if unavailable:
            samples.append({"corner": corner, "power_w": power, "voltage_v": None,
                            "current_a": None, "supply_voltages_v": [],
                            "reason": unavailable})
            return None, samples
        for library in libraries:
            from libparse import LibertyParser
            if library.suffix == ".gz":
                from vibeic_temp import TemporaryFile
                with gzip.open(library, "rt") as source, TemporaryFile(mode="w+") as stream:
                    shutil.copyfileobj(source, stream)
                    stream.seek(0)
                    native = LibertyParser(stream).ast
            else:
                with library.open() as stream:
                    native = LibertyParser(stream).ast
            for node in native.children:
                if node.id == "nom_voltage":
                    voltages.add(float(node.value.strip('"')))
                elif node.id == "voltage_map":
                    value = float(node.args[1].strip('"'))
                    if value != 0:
                        voltages.add(value)
        if len(voltages) != 1:
            samples.append({"corner": corner, "power_w": power, "voltage_v": None,
                            "current_a": None, "supply_voltages_v": sorted(voltages),
                            "reason": "The core cell libraries have no unique characterized supply voltage."})
            return None, samples
        voltage = voltages.pop()
        if voltage <= 0 or not math.isfinite(voltage) or not math.isfinite(float(power)) or power < 0:
            return None, samples
        samples.append({"corner": corner, "power_w": power, "voltage_v": voltage,
                        "current_a": power / voltage,
                        "bound": "aggregate power over the core supply voltage (upper bound of the core-rail current)"})
    return max((row["current_a"] for row in samples), default=None), samples


def em_derating(config, tech_lef):
    """Factor on the PDK's Jmax at the hottest corner candidate_electromigration judges.

    Same inputs and law as that row (flow_em_corners.EMCorners): the PDK's Jmax temperature,
    the design's stated EM temperature or else each supply-analysis corner's Liberty
    temperature, and the design's or the convention's Black's-equation law. 1.0 when the PDK
    states no Jmax temperature, no corner is hotter, or no law or temperature is known."""
    from em_current_density_check import (em_derating_factor, em_temperature_derating,
                                          pdk_em_basis_temperature_c)
    basis = pdk_em_basis_temperature_c(tech_lef, config.get("PDK"))
    if basis is None:
        return 1.0
    design = {}
    if config.get("DESIGN_DIR"):
        from flow_em_corners import design_em_statements
        design = design_em_statements(config["DESIGN_DIR"])
    law = em_temperature_derating(config.get("PDK"), design)
    try:
        temperatures = [float(design["em_temperature_c"])] if "em_temperature_c" in design else []
    except (TypeError, ValueError):
        return 1.0
    if not temperatures:
        from flow_power_basis import corner_libraries
        from timing_corner_coverage import liberty_pvt, supply_analysis_corners
        for corner in supply_analysis_corners(config):
            libraries = [Path(path) for path in corner_libraries(config, corner)[:1]]
            pvt = liberty_pvt(libraries[0]) if libraries and libraries[0].is_file() else None
            if pvt is not None:
                temperatures.append(pvt[1])
    hottest = max(temperatures, default=None)
    if law is None or hottest is None or not math.isfinite(hottest) or hottest <= basis:
        return 1.0
    return em_derating_factor(basis, hottest, law)


def _generated_via_rules(tech_lef):
    from metal_fill_config_gen import _lef_statements, _lef_tokens, strip_line_comments

    tokens = _lef_tokens(strip_line_comments(tech_lef))
    for index in range(len(tokens) - 2):
        if tokens[index].upper() != "VIARULE" or tokens[index + 2].upper() != "GENERATE":
            continue
        name = tokens[index + 1].casefold()
        start = index + 3
        if start < len(tokens) and tokens[start].upper() == "DEFAULT":
            start += 1
        for end in range(start, len(tokens) - 1):
            if tokens[end].upper() == "END" and tokens[end + 1].casefold() == name:
                yield _lef_statements(" ".join(tokens[start:end]))
                break
            if tokens[end].upper() == "VIARULE":
                break


def generated_via_arrays(tech_lef, pdk, lower, upper, current_a):
    """Yield rated cut layer, square count per side, size, pitch and metal span in um."""
    from em_current_density_check import native_jmax_table
    table = native_jmax_table(tech_lef, pdk)[0]
    for statements in _generated_via_rules(tech_lef):
        layers, name = {}, None
        for tokens, terminated in statements:
            if not terminated or len(tokens) < 2:
                continue
            keyword, *values = tokens
            keyword = keyword.upper()
            if keyword == "LAYER":
                name = values[0].lower()
                layers[name] = {"layer_name": values[0]}
            elif name is not None:
                layers[name][keyword] = values
        cuts = [layer for layer, row in layers.items() if "RECT" in row and "SPACING" in row]
        if len(cuts) != 1 or set(layers) - set(cuts) != {str(lower).lower(), str(upper).lower()}:
            continue
        cut = layers[cuts[0]]
        x0, y0, x1, y1 = map(float, cut["RECT"])
        size = (abs(x1 - x0), abs(y1 - y0))
        pitch = (float(cut["SPACING"][0]), float(cut["SPACING"][2]))
        enclosure = max(float(value) for layer, row in layers.items() if layer != cuts[0]
                        for value in row.get("ENCLOSURE", ["0"]))
        limit = table.get(cuts[0], {})
        per_cut = limit.get("jmax_per_cut_A")
        if per_cut is None and limit.get("jmax_areal_A_per_um2"):
            per_cut = limit["jmax_areal_A_per_um2"] * size[0] * size[1]
        if not per_cut or per_cut <= 0:
            continue
        side = max(1, math.ceil(math.sqrt(math.ceil(current_a / per_cut))))
        need = tuple((side - 1) * pitch[i] + size[i] + 2 * enclosure for i in range(2))
        yield cut["layer_name"], side, size, pitch, need


def via_widths(tech_lef, pdk, lower, upper, current_a):
    """Overlap (x, y) in um that a generated via array between two PDN layers needs for every
    cut to carry at most its Jmax when the whole `current_a` crosses it (None: not derivable)."""
    wanted = None
    for _, _, _, _, need in generated_via_arrays(tech_lef, pdk, lower, upper, current_a):
        wanted = need if wanted is None else tuple(map(max, wanted, need))
    return wanted


def sized_widths(config, current_a, tech_lef):
    grid = re.search(r"\bMANUFACTURINGGRID\s+([0-9.eE+-]+)\s*;", tech_lef, re.I)
    if grid is None or Decimal(grid[1]) <= 0:
        return {}
    quantum = Decimal(grid[1]) * 2
    rules = parse_lef_jmax(tech_lef)
    # Conductors and cuts are sized for the limit at the hottest judged corner, not the PDK's
    # Jmax temperature: the same current is judged against that derated limit.
    if current_a is not None:
        current_a = current_a / em_derating(config, tech_lef)
    layers = {axis: {config[f"PDN_{direction}_LAYER"],
                     config.get(f"PDN_CORE_{direction}_LAYER") or config[f"PDN_{direction}_LAYER"]}
              for axis, direction in (("V", "VERTICAL"), ("H", "HORIZONTAL"))}

    def width(layer, baseline, axis):
        rule = rules.get(str(layer).lower(), {})
        capacity = rule.get("jmax_per_width_A_per_um")
        if capacity is None and rule.get("jmax_areal_A_per_um2") and rule.get("thickness_um"):
            capacity = rule["jmax_areal_A_per_um2"] * rule["thickness_um"]
        wanted = Decimal(str(baseline))
        if rule.get("width_um") is not None:
            wanted = max(wanted, Decimal(str(rule["width_um"])))
        if current_a is not None and capacity is not None and capacity > 0:
            wanted = max(wanted, Decimal(str(current_a)) / Decimal(str(capacity)))
        if current_a is not None:
            # A vertical conductor sets the x extent of its via arrays, a horizontal one the y.
            for other in layers["H" if axis == "V" else "V"]:
                pair = (layer, other) if axis == "V" else (other, layer)
                need = via_widths(tech_lef, config.get("PDK"), *pair, current_a)
                if need is not None:
                    wanted = max(wanted, Decimal(str(need[0 if axis == "V" else 1])))
        return float((wanted / quantum).to_integral_value(rounding=ROUND_CEILING) * quantum)

    result = {}
    for axis, direction in (("V", "VERTICAL"), ("H", "HORIZONTAL")):
        layer = config[f"PDN_{direction}_LAYER"]
        strap_key, ring_key = f"PDN_{axis}WIDTH", f"PDN_CORE_RING_{axis}WIDTH"
        strap = width(layer, config[strap_key], axis)
        ring_layer = config.get(f"PDN_CORE_{direction}_LAYER") or layer
        ring = width(ring_layer, max(float(config[ring_key]), strap), axis)
        result.update({strap_key: strap, ring_key: ring})
    return result


def coherent_geometry(config, widths, tech, parallel_length_um=0, explicit=()):
    units = tech.getDbUnitsPerMicron()
    grid = Decimal(tech.getManufacturingGrid()) / Decimal(units)
    if grid <= 0:
        raise ValueError("PDK technology has no manufacturing grid")
    snap = lambda value: float((Decimal(str(value)) / grid).to_integral_value(rounding=ROUND_CEILING) * grid)
    count = len(config["VDD_NETS"]) + len(config["GND_NETS"])
    result = dict(widths)

    def spacing(layer_name, width):
        layer = tech.findLayer(str(layer_name))
        if layer is None:
            raise ValueError(f"PDN routing layer is absent from technology: {layer_name}")
        size = round(width * units)
        # Before a Classic floorplan exists, bound PRL by OpenDB's signed coordinate range.
        length = math.ceil(parallel_length_um * units) if parallel_length_um is not None else 2**31 - 1
        return max(layer.getSpacing(size, length), layer.findTwSpacing(size, size, length)) / units

    def at_least(key, value):
        if key in explicit and Decimal(str(config[key])) < Decimal(str(value)):
            raise ValueError(f"Declared {key}={config[key]} cannot fit native PDN geometry minimum {value}")
        if key in explicit:
            return declared_value(key)
        return snap(max(Decimal(str(config[key])), Decimal(str(value))))

    def declared_value(key):
        value = Decimal(str(config[key]))
        if value % grid:
            raise ValueError(f"Declared {key}={value} is not on the PDK manufacturing grid {grid}")
        return float(value)

    for axis, direction in (("V", "VERTICAL"), ("H", "HORIZONTAL")):
        width = widths[f"PDN_{axis}WIDTH"]
        gap = at_least(f"PDN_{axis}SPACING", spacing(config[f"PDN_{direction}_LAYER"], width))
        result[f"PDN_{axis}SPACING"] = gap
        result[f"PDN_{axis}PITCH"] = at_least(f"PDN_{axis}PITCH",
            count * (Decimal(str(width)) + Decimal(str(gap))))
        result[f"PDN_{axis}OFFSET"] = (declared_value(f"PDN_{axis}OFFSET") if f"PDN_{axis}OFFSET" in explicit
            else snap(Decimal(str(config[f"PDN_{axis}OFFSET"]))
                + (Decimal(str(width)) - Decimal(str(config[f"PDN_{axis}WIDTH"]))) / 2))
        if config.get("PDN_CORE_RING"):
            layer = config.get(f"PDN_CORE_{direction}_LAYER") or config[f"PDN_{direction}_LAYER"]
            result[f"PDN_CORE_RING_{axis}SPACING"] = at_least(f"PDN_CORE_RING_{axis}SPACING",
                spacing(layer, widths[f"PDN_CORE_RING_{axis}WIDTH"]))
    return result


def current_settings(project, config, parallel_length_um=0, *, metrics=None):
    from flow_config import _load, _settings
    declared = {**_load(project / "plugin_output/declaration.json"),
                **_load(project / "work/flow/native_overrides.json")}
    if declared.get("PDN_CFG") is not None:
        return {}
    pre_layout = metrics is None
    if pre_layout:
        power = project / "steps/pre_layout_timing/result.json"
        if not power.is_file():
            return {}
        metrics = json.loads(power.read_text()).get("native_metrics", {})
    config = dict(config)
    for supply in ("VDD", "GND"):
        if config.get(f"{supply}_NETS") is None:
            config[f"{supply}_NETS"] = [config[f"{supply}_PIN"]]
    current, samples = estimated_current(config, metrics)
    if not pre_layout and current is None:
        output = project / "work/flow/chip/pdn_sizing.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({"estimated_current_a": None, "corners": samples,
            "requested_widths_um": {}, "settings": {}, "parallel_length_um": parallel_length_um,
            "model": "Aggregate native power does not establish a single-rail current. "
                     "The existing native grid is retained; native connectivity, DRC and final EM determine adequacy."
            }, indent=2) + "\n")
        return {}
    lefs = matching(config["TECH_LEFS"], config["DEFAULT_CORNER"])
    if len(lefs) != 1:
        raise ValueError("PDN sizing needs one native technology LEF for the default corner")
    widths = sized_widths(config, current, lefs[0].read_text())
    if not widths:
        return {}
    import odb
    docs = _load(project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json")
    explicit = set(_settings(docs.get("fields", {}), config["PDK"]))
    explicit.update(declared)
    database = odb.dbDatabase.create()
    try:
        odb.read_lef(database, str(lefs[0]))
        settings = coherent_geometry(config, widths, database.getTech(), parallel_length_um, explicit)
    finally:
        odb.dbDatabase.destroy(database)
    output = project / "work/flow/chip/pdn_sizing.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"estimated_current_a": current, "corners": samples,
        "requested_widths_um": widths, "settings": settings, "parallel_length_um": parallel_length_um,
        "model": ("Aggregate native power does not establish a single-rail current. "
                  "Widths follow native or declared settings; " if current is None else
                  "Every conductor is sized for the full pre-layout estimated supply current. "
                  "This estimate omits routed loading and physical clock-tree changes. "
                  "Widths and native spacing/pitch/offset geometry are resolved before floorplan; "
                  if pre_layout else
                  "Every conductor is sized for the full estimated supply current from the supplied native power. "
                  "Widths and native spacing/pitch/offset geometry are resolved before ordinary routing; ") +
                 "native connectivity, DRC and final EM determine adequacy."}, indent=2) + "\n")
    return settings
