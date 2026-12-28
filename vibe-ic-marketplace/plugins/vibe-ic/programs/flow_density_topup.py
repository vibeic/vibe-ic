from __future__ import annotations

import json
import math
import os
from fnmatch import fnmatch
from pathlib import Path
import gzip
import re
import struct
import subprocess
import vibeic_temp as tempfile

from librelane.common import Path as NativePath, get_script_dir
from librelane.state import DesignFormat, State
from librelane.steps import Step, StepError, StepException
from librelane.steps.klayout import Density, Filler
from librelane.steps.magic import MagicStep

from metal_fill_config_gen import (_lef_routing_blocks, _lef_statements, build_metal_fill_config,
                                   derive_metal_prefix, parse_manufacturing_grid_um)


METRIC = "klayout__density_error__count"
MAGIC_METRIC = "magic__density_error__count"


def magic_helpers(config, *names):
    root, pdk = config.get("PDK_ROOT"), config.get("PDK")
    helpers = Path(str(root)) / str(pdk) / "libs.tech/magic"
    if not root or not pdk or not all((helpers / name).is_file() for name in names):
        raise StepException("NOT_MEASURED: no configured native density runset or Magic helpers")
    return helpers


# Section and row names from the installed PDK check_density.py reports. The
# helper decides which rows violate its unrounded limits; never re-grade here.
_MAGIC_DENSITY_METALS = ("MET1", "MET2", "MET3", "MET4", "MET5")
_MAGIC_DENSITY_SKY130 = ("FOM", "POLY", "LI", *_MAGIC_DENSITY_METALS)
_MAGIC_DENSITY_IHP_STEPPED = ("Active (Diffusion)", *_MAGIC_DENSITY_METALS)
_MAGIC_DENSITY_IHP_GLOBAL = ("Active (Diffusion)", "POLY", *_MAGIC_DENSITY_METALS, "TOP1", "TOP2")
_MAGIC_DENSITY_NUMBER = r"[-+]?\d+(?:\.\d+)?"
_MAGIC_DENSITY_TOTAL = re.compile(r"Done! Density violations: (0|[1-9]\d*)")
_MAGIC_DENSITY_INPUT = "Running density checks on file "
_MAGIC_DENSITY_BANNER = re.compile(r"^\s*Running[ \t]+density[ \t]+checks[ \t]+on[ \t]+file\b")


class _IncompleteNativeDensity(ValueError):
    def __init__(self, message, observed):
        super().__init__(message)
        self.observed = observed


def _sky130_density_section(lines):
    banners = [i for i, line in enumerate(lines) if _MAGIC_DENSITY_BANNER.match(line)]
    return (lines[:banners[1]], True) if len(banners) > 1 else (lines, False)


def _magic_density_terminal_total(lines):
    total = 0
    for record in reversed(lines):
        if not record.strip():
            continue
        match = _MAGIC_DENSITY_TOTAL.fullmatch(record)
        if match is None:
            break
        total = max(total, int(match[1]))
    return total


def _magic_density_count(text, pdk, *, source=None):
    try:
        return len(_magic_density_findings(text, pdk, source=source))
    except ValueError as error:
        observed = error.observed if isinstance(error, _IncompleteNativeDensity) else 0
        if pdk == "sky130A" and source is not None:
            lines, _ = _sky130_density_section(text.splitlines())
            banners = [line for line in lines if _MAGIC_DENSITY_BANNER.match(line)]
            if banners == [f"{_MAGIC_DENSITY_INPUT}{source.absolute()}"]:
                observed = max(observed, _magic_density_terminal_total(lines))
        if observed:
            return observed
        raise


def _magic_density_findings(text, pdk, *, source=None):
    """Every native finding as (section, comparison, percent, tile or None).

    The tile is the stepped window the helper reported the finding after;
    None marks a whole-chip finding."""
    if pdk == "sky130A":
        stepped = global_layers = _MAGIC_DENSITY_SKY130
        rule_names, rule_suffix = {}, ""
    elif pdk in {"ihp-sg13g2", "ihp-sg13cmos5l"}:
        stepped, global_layers = _MAGIC_DENSITY_IHP_STEPPED, _MAGIC_DENSITY_IHP_GLOBAL
        rule_names = {"Active (Diffusion)": "Active", "POLY": "Poly"}
        rule_suffix = r" \([A-Za-z0-9.]+\)"
    else:
        raise ValueError("unknown native Magic density report format")
    lines = text.splitlines()
    mixed = False
    if pdk == "sky130A":
        # A recognizable input banner ends the current helper's output even
        # if the next banner has malformed spacing or either body is incomplete.
        lines, mixed = _sky130_density_section(lines)
    header_pattern = r"Stepped area density results \(total tiles = ([1-9]\d*)\):"
    headers = [i for i, line in enumerate(lines) if re.fullmatch(header_pattern, " ".join(line.split()))]
    if mixed and not headers:
        raise ValueError("native density report does not name the current layout unambiguously")
    if len(headers) != 1:
        raise ValueError("missing or repeated stepped density header")
    header_index = headers[0]
    header = re.fullmatch(header_pattern, lines[header_index])
    if header is None:
        raise ValueError("malformed stepped density header")
    if any(line.lstrip().startswith("***Error:") for line in lines[:header_index]):
        raise ValueError("native finding before stepped density header")
    expected_grid = None
    with_total = False
    if pdk == "sky130A":
        prefix = _MAGIC_DENSITY_INPUT
        inputs = [line[len(prefix):] for line in lines[:header_index] if line.startswith(prefix)]
        if source is not None and inputs not in ([source.name], [str(source.absolute())]):
            raise ValueError("native density report does not name the current layout")
        # The upgraded helper records the absolute input when asked for a total.
        # The installed legacy helper ignores the option and echoes the basename.
        with_total = len(inputs) == 1 and Path(inputs[0]).is_absolute()
        dimensions = []
        for axis in ("XTILES", "YTILES"):
            records = [line.strip().partition(":")[2].strip() for line in lines[:header_index]
                       if line.lstrip().startswith(f"{axis}:")]
            if len(records) != 1 or not re.fullmatch(r"[1-9]\d+", records[0]) or int(records[0]) < 10:
                raise ValueError("invalid native density tile dimensions")
            # The PDK helper aggregates ten Magic samples along each axis
            # into one stepped window, starting at every complete offset.
            dimensions.append(int(records[0]) - 9)
        expected_grid = tuple(dimensions)
    rows = iter(line for line in lines[header_index + 1:] if line.strip())
    line = next(rows, "")
    findings = []

    terminal_total = (_magic_density_terminal_total(lines[header_index + 1:])
                      if with_total and source is not None else 0)

    def reject(message):
        # Only the current absolute input can contribute partial findings or
        # a terminal total when the full report cannot be reconciled.
        if with_total and source is not None:
            observed = max(len(findings), terminal_total)
            if observed:
                raise _IncompleteNativeDensity(message, observed)
        raise ValueError(message)

    def read(pattern):
        nonlocal line
        match = re.fullmatch(pattern, line)
        if not match:
            reject("unexpected native density record")
        line = next(rows, "")
        return match

    def finding(layer, tile):
        if not line.startswith("***Error:"):
            return
        label = re.escape(rule_names.get(layer, layer))
        match = read(rf"\*\*\*Error: +{label} Density ([<>]) (\d+)%{rule_suffix}")
        findings.append((layer, match[1], int(match[2]), tile))

    read(rf"Side adjustment = {_MAGIC_DENSITY_NUMBER}")
    read(rf"Top adjustment = {_MAGIC_DENSITY_NUMBER}")
    tiles = None
    for layer in stepped:
        read(rf"{re.escape(layer)} Density:")
        observed = []
        for _ in range(int(header[1])):
            x, y = read(rf"Tile \((\d+), (\d+)\): +{_MAGIC_DENSITY_NUMBER}").groups()
            tile = (int(x), int(y))
            observed.append(tile)
            finding(layer, tile)
        if tiles is None:
            if len(set(observed)) != len(observed):
                reject("duplicate native density tiles")
            width = max(x for x, _ in observed) + 1
            height = max(y for _, y in observed) + 1
            if len(observed) != width * height or (
                    expected_grid is not None and (width, height) != expected_grid):
                reject("incomplete native density tile grid")
            tiles = observed
        elif observed != tiles:
            reject("inconsistent native density tiles")
    read(r"Whole-chip \(global\) density results:")
    for layer in global_layers:
        read(rf"{re.escape(layer)} Density: {_MAGIC_DENSITY_NUMBER}")
        finding(layer, None)
    if with_total:
        total = _MAGIC_DENSITY_TOTAL.fullmatch(line)
        if mixed or total is None or int(total[1]) != len(findings) or next(rows, ""):
            if findings or terminal_total:
                reject("native density violation total disagrees with the detailed findings")
            reject("missing or invalid native density total")
    else:
        read(r"Done!")
        if mixed or line:
            raise ValueError("records after native density completion")
    return findings


def check_magic_density(step, source, report, environment, **kwargs):
    helper = magic_helpers(step.config, "check_density.py") / "check_density.py"
    pdk = step.config.get("PDK")
    command = ["python3", str(helper.resolve()), source.name]
    if pdk == "sky130A":
        command.append("-report-total")
    report.unlink(missing_ok=True)
    result = step.run_subprocess(
        command,
        log_to=report, env=environment, **{**kwargs, "cwd": str(source.parent), "check": False})
    try:
        if result["returncode"]:
            raise ValueError("PDK density helper failed")
        count = _magic_density_count(report.read_text(), pdk, source=source)
    except (OSError, ValueError) as exc:
        raise StepException("NOT_MEASURED: native Magic density report is incomplete or unmeasured") from exc
    return {MAGIC_METRIC: count}


def sky130_density_extent(step, source, work, environment, **kwargs):
    """Ask Magic for the same extent check_density.py uses before stepping."""
    helpers = magic_helpers(step.config, "sky130A.magicrc")
    script = work / "extent.tcl"
    script.write_text("""crashbackups stop
drc off
snap internal
gds readonly true
gds rescale false
gds read $::env(VIBEIC_DENSITY_GDS)
load [file rootname [file tail $::env(VIBEIC_DENSITY_GDS)]]
select top cell
expand
set extent [property FIXED_BBOX]
if {$extent eq ""} {set extent [box values]}
puts "Density extent: [cif scale out] $extent"
quit -noprompt
""")
    log = work / "extent.log"
    result = step.run_subprocess(
        ["magic", "-dnull", "-noconsole", "-rcfile", str(helpers / "sky130A.magicrc"), str(script)],
        log_to=log, env={**environment, "MAGTYPE": "mag", "VIBEIC_DENSITY_GDS": str(source)},
        **{**kwargs, "cwd": str(source.parent), "check": False})
    match = re.search(r"^Density extent: (.+)$", log.read_text(), re.M)
    if result["returncode"] or match is None:
        raise ValueError("Magic density extent is unavailable")
    scale, left, bottom, right, top = map(float, match[1].split())
    if not (all(map(math.isfinite, (scale, left, bottom, right, top)))
            and scale > 0 and left < right and bottom < top):
        raise ValueError("Magic density extent is invalid")
    return [coordinate * scale for coordinate in (left, bottom, right, top)]


def gds_layer_datatypes(path):
    """(layer, datatype) pairs carrying geometry in a GDS stream (plain or gzip)."""
    opener = gzip.open if Path(path).read_bytes()[:2] == b"\x1f\x8b" else open
    with opener(path, "rb") as stream:
        data = stream.read()
    pairs, layer, position = set(), None, 0
    while position + 4 <= len(data):
        size, kind = struct.unpack(">HB", data[position:position + 3])
        if size < 4:
            break
        body = data[position + 4:position + size]
        if kind == 0x0D:
            layer = struct.unpack(">h", body[:2])[0]
        elif kind in (0x0E, 0x16) and layer is not None:
            pairs.add((layer, struct.unpack(">h", body[:2])[0]))
        elif kind == 0x11:
            layer = None
        position += size
    return pairs


def drawn_layers(layer_map_text):
    """Layer name (lower) -> (number, datatype) of the routed-net shapes."""
    drawn = {}
    for raw in layer_map_text.splitlines():
        words = raw.split()
        if len(words) != 4 or raw.lstrip().startswith("#"):
            continue
        if "NET" in words[1].upper().split(",") and words[2].isdigit() and words[3].isdigit():
            drawn.setdefault(words[0].lower(), (int(words[2]), int(words[3])))
    return drawn


def techlef_fill_rules(text):
    """Per routing layer: the width, area, spacing and density-window rules.

    A layer missing any of them is left out: nothing is assumed for it."""
    rules = {}
    for name, body in _lef_routing_blocks(text).items():
        found, base, wide = {}, [], []
        for tokens, ended in _lef_statements(body):
            field = tokens[0].upper()
            numbers = []
            for token in tokens[1:]:
                try:
                    numbers.append(float(token))
                except ValueError:
                    pass
            if not ended:
                continue
            if field in ("WIDTH", "AREA", "DENSITYCHECKSTEP") and len(tokens) == 2 and numbers:
                found[field] = numbers[0]
            elif field == "DENSITYCHECKWINDOW" and len(tokens) == 3 and len(numbers) == 2:
                found[field] = numbers
            elif field == "SPACING" and numbers:
                base.append(numbers[0])
            elif field == "SPACINGTABLE" and len(tokens) > 1 and tokens[1].upper() == "PARALLELRUNLENGTH":
                words = [token.upper() for token in tokens]
                rows = [index for index, word in enumerate(words) if word == "WIDTH"]
                for start, end in zip(rows, rows[1:] + [len(tokens)]):
                    values = [float(token) for token in tokens[start + 1:end]]
                    if len(values) < 2:
                        continue
                    if values[0] > 0:
                        wide.append([values[0], max(values[1:])])
                    else:
                        base.append(max(values[1:]))
        if base and {"WIDTH", "AREA", "DENSITYCHECKSTEP", "DENSITYCHECKWINDOW"} <= set(found):
            rules[name.lower()] = {
                "width_um": found["WIDTH"], "area_um2": found["AREA"], "space_um": max(base),
                "wide_spacing_um": sorted(wide), "window_um": found["DENSITYCHECKWINDOW"],
                "step_um": found["DENSITYCHECKSTEP"]}
    return rules


def metal_topup_layers(findings, layer_map_text, techlef_text, fill_types):
    """Fill specs for every metal the native helper reports below its floor.

    Section MET<n> is routing layer <stem><n> of the technology LEF. The fill
    goes on the datatype the PDK fill generator already used on that layer
    number, and only into the windows the helper reported (the whole die for a
    whole-chip finding). A layer without a drawn mapping, a single fill
    datatype or complete LEF rules is not topped up."""
    stem = derive_metal_prefix(techlef_text)
    rules = techlef_fill_rules(techlef_text)
    drawn = drawn_layers(layer_map_text)
    wanted = {}
    for section, comparison, _percent, tile in findings:
        match = re.fullmatch(r"MET(\d+)", section)
        if comparison != "<" or not match or not stem:
            continue
        wanted.setdefault(f"{stem}{match[1]}".lower(), set()).add(tile)
    layers = []
    for name, tiles in sorted(wanted.items()):
        if name not in rules or name not in drawn:
            continue
        number, datatype = drawn[name]
        fill = {kind for layer, kind in fill_types if layer == number and kind != datatype}
        if len(fill) != 1:
            continue
        spec = {"name": name, "layer": [number, datatype], "fill_datatype": fill.pop(), **rules[name]}
        if None in tiles:
            spec["whole_die"] = True
        else:
            spec["tiles"] = sorted(list(tile) for tile in tiles)
        layers.append(spec)
    return layers


def _magic_density_values(text, pdk, *, source=None):
    """The native density each window and the whole chip measured, per section.

    Keys are (section, tile) with tile None for the whole chip. The report is
    first validated exactly as for its findings; an incomplete one raises."""
    _magic_density_findings(text, pdk, source=source)
    lines = text.splitlines()
    if pdk == "sky130A":
        lines, _ = _sky130_density_section(lines)
    values, section, whole = {}, None, False
    for line in lines:
        if line.startswith("Whole-chip (global) density results:"):
            whole, section = True, None
            continue
        header = re.fullmatch(r"(\S.*?) Density:\s*", line)
        if header and not whole:
            section = header[1]
            continue
        record = re.fullmatch(rf"Tile \((\d+), (\d+)\): +({_MAGIC_DENSITY_NUMBER})", line)
        if record and section and not whole:
            values[(section, (int(record[1]), int(record[2])))] = float(record[3])
            continue
        record = re.fullmatch(rf"(\S.*?) Density: ({_MAGIC_DENSITY_NUMBER})", line)
        if record and whole:
            values[(record[1], None)] = float(record[2])
    return values


def metal_trim_layers(findings, values, layer_map_text, techlef_text, fill_types):
    """Windows where the native helper reports a metal above its maximum.

    Section MET<n> is routing layer <stem><n> of the technology LEF; the fill
    there is the datatype the PDK fill generator used on that layer number.
    Each window carries the density the helper measured and the maximum it
    printed, so the trim can give back only the fill above that maximum. A
    layer without a drawn mapping, a single fill datatype, a density window
    or a measured value is not trimmed."""
    stem = derive_metal_prefix(techlef_text)
    rules = techlef_fill_rules(techlef_text)
    drawn = drawn_layers(layer_map_text)
    wanted = {}
    for section, comparison, percent, tile in findings:
        match = re.fullmatch(r"MET(\d+)", section)
        if comparison != ">" or not match or not stem or (section, tile) not in values:
            continue
        wanted.setdefault(f"{stem}{match[1]}".lower(), []).append(
            {"tile": None if tile is None else list(tile), "density": values[(section, tile)],
             "max_pct": percent})
    layers = []
    for name, windows in sorted(wanted.items()):
        if name not in rules or name not in drawn:
            continue
        number, datatype = drawn[name]
        fill = {kind for layer, kind in fill_types if layer == number and kind != datatype}
        if len(fill) != 1:
            continue
        layers.append({"name": name, "layer": [number, datatype], "fill_datatype": fill.pop(),
                       "window_um": rules[name]["window_um"], "step_um": rules[name]["step_um"],
                       "windows": sorted(windows, key=lambda item: (item["tile"] is None, item["tile"] or []))})
    return layers


def protected_placements(config, block):
    pad_masters = set()
    for path in config.get("PAD_LEFS") or []:
        pad_masters.update(re.findall(r"^\s*MACRO\s+(\S+)", Path(str(path)).read_text(), re.M))
    placements = {}
    dbu = block.getDbUnitsPerMicron()
    for instance in block.getInsts():
        master = instance.getMaster()
        is_pad = master.isPad() or master.getName() in pad_masters
        if not (is_pad or master.isBlock()):
            continue
        if not instance.isPlaced():
            raise StepException("NOT_MEASURED: a protected pad or macro has no placement")
        box = instance.getBBox()
        placements[instance.getName()] = (
            master.getName(), is_pad,
            (box.xMin() / dbu, box.yMin() / dbu, box.xMax() / dbu, box.yMax() / dbu),
        )
    return placements


def placed_keepout_boxes(config, odb_path, spacing, *, streamed_def=None):
    """Placed pad and macro boxes grown by `spacing` (um); fill stays out."""
    import odb

    if not Path(str(odb_path)).stat().st_size:
        raise StepException("Density top-up ODB is empty.")
    database = odb.dbDatabase.create()
    try:
        odb.read_db(database, str(odb_path))
        block = database.getChip().getBlock()
    except (AttributeError, RuntimeError) as exc:
        raise StepException("Density top-up could not read the routed ODB.") from exc
    placements = protected_placements(config, block)
    if streamed_def is not None:
        from _pad_ring import def_block
        from flow_chip_inputs import _paths

        tech = [path for pattern, path in config["TECH_LEFS"].items()
                if fnmatch(config.get("DEFAULT_CORNER", ""), pattern)]
        lefs = [path for key in ("CELL_LEFS", "PAD_LEFS", "EXTRA_LEFS", "MACRO_LEFS")
                for path in _paths(config.get(key))]
        for macro in (config.get("MACROS") or {}).values():
            lefs.extend(_paths(macro.get("lef") if isinstance(macro, dict) else macro.lef))
        try:
            with def_block(streamed_def, tech_lefs=tech, lefs=lefs) as streamed:
                matches = (streamed.getName() == block.getName()
                           and protected_placements(config, streamed) == placements)
        except (AttributeError, RuntimeError) as exc:
            raise StepException("Density top-up could not read the stream-out DEF.") from exc
        if not matches:
            raise StepException("Density top-up pad and macro placements disagree with the stream-out DEF.")
    boxes = [[x1 - spacing, y1 - spacing, x2 + spacing, y2 + spacing]
             for _, _, (x1, y1, x2, y2) in placements.values()]
    pads = any(is_pad for _, is_pad, _ in placements.values())
    return sorted(boxes), pads, block


@Step.factory.register()
class MagicDensity(Density):
    id = "VibeIC.MagicDensity"
    name = "PDK Magic density check"

    def run(self, state_in, **kwargs):
        if self.config.get("KLAYOUT_DENSITY_RUNSET"):
            return {}, {}
        magic_helpers(self.config, "check_density.py")
        work = Path(tempfile.mkdtemp(prefix="magic-", dir=tempfile.current_run() / "density"))
        source = work / f"{self.config['DESIGN_NAME']}.gds"
        source.symlink_to(Path(str(state_in[DesignFormat.GDS])).resolve())
        kwargs, environment = self.extract_env(kwargs)
        environment.update(PDK=str(self.config["PDK"]), PDK_ROOT=str(self.config["PDK_ROOT"]))
        return {}, check_magic_density(self, source, Path(self.step_dir) / "density.log", environment, **kwargs)


def fill_config(config, odb_path):
    """Keep the published recipe's PDK rules and placed pad/macro exclusions."""
    layer_map = config.get("KLAYOUT_DEF_LAYER_MAP")
    tech = config.get("TECH_LEFS") or {}
    deck = config.get("KLAYOUT_DENSITY_RUNSET")
    if not layer_map or not tech or not deck:
        raise StepException("NOT_MEASURED: PDK density deck, layer map and technology LEF are required")
    deck = Path(str(deck))
    deck_files = list(dict.fromkeys([deck, *sorted(deck.parent.rglob("*.rb"))]))
    result = build_metal_fill_config(
        Path(str(layer_map)).read_text(),
        "\n".join(Path(str(path)).read_text() for path in tech.values()),
        "\n".join(path.read_text() for path in deck_files))
    if not result or result["_derivation"]["density_floor_pct"] is None:
        raise StepException("NOT_MEASURED: no PDK density floor could be derived")
    spacing = max(layer["space_to_metal"] for layer in result["layers"])
    boxes, pads, block = placed_keepout_boxes(config, odb_path, spacing)
    dbu = block.getDbUnitsPerMicron()
    result["keepout_boxes_um"] = sorted(boxes)
    if pads:
        die, core = block.getDieArea(), block.getCoreArea()
        edge = max(core.xMin() - die.xMin(), core.yMin() - die.yMin(),
                   die.xMax() - core.xMax(), die.yMax() - core.yMax()) / dbu
        result["keepout_edge_um"] = max(result.get("keepout_edge_um", 0), edge)
    return result


#: Switches a PDK's own fill script documents for a denser device-layer pitch.
DENSER_FILL_SWITCHES = ("act_gatpoly_dense",)


@Step.factory.register()
class DenserFill(Density):
    """Fill once more with the PDK script's denser pitch when its default is short.

    The denser layout is adopted only when the PDK density deck counts fewer
    errors on it; otherwise the default fill and its finding stand."""
    id = "VibeIC.DenserFill"
    name = "PDK fill at its denser device pitch"
    inputs = [DesignFormat.GDS]
    outputs = [DesignFormat.GDS]
    config_vars = [*Density.config_vars, *(item for item in Filler.config_vars
                   if item.name not in {var.name for var in Density.config_vars})]

    def run(self, state_in, **kwargs):
        count, script = state_in.metrics.get(METRIC), self.config.get("KLAYOUT_FILLER_SCRIPT")
        # The fill step keeps the State it filled beside the layout it wrote.
        before = Path(str(state_in[DesignFormat.GDS])).with_name("state_in.json")
        if not count or not script or not before.is_file():
            return {}, {}
        defines = dict(self.config.get("KLAYOUT_FILLER_DEFINES") or {})
        text = Path(str(script)).read_text()
        added = {key: "true" for key in DENSER_FILL_SWITCHES if key in text and key not in defines}
        if not added:
            return {}, {}
        root = Path(self.step_dir)
        filler = Filler(self.config.copy(KLAYOUT_FILLER_DEFINES={**defines, **added}),
                        State.load(json.loads(before.read_text())))
        filled = filler.start(toolbox=self.toolbox, step_dir=str(root / "filler"))
        layout = {DesignFormat.GDS: filled[DesignFormat.GDS]}
        measured = Density(self.config, State(state_in, overrides=layout)).start(
            toolbox=self.toolbox, step_dir=str(root / "density")).metrics.get(METRIC)
        if measured is None:
            raise StepException("NOT_MEASURED: density rerun left no native count")
        return (layout, {METRIC: measured}) if measured < count else ({}, {})


@Step.factory.register()
class DensityTopUp(Density):
    id = "VibeIC.DensityTopUp"
    name = "PDK density top-up"
    inputs = [DesignFormat.GDS, DesignFormat.ODB]
    outputs = [DesignFormat.GDS]
    config_vars = [*Density.config_vars,
                   next(item for item in MagicStep.config_vars if item.name == "MAGICRC")]

    def run(self, state_in, **kwargs):
        count = state_in.metrics.get(METRIC)
        if not self.config.get("KLAYOUT_DENSITY_RUNSET"):
            count = state_in.metrics.get(MAGIC_METRIC, count)
        if count is None:
            if not self.config.get("KLAYOUT_DENSITY_RUNSET"):
                return {}, {}
            raise StepException("NOT_MEASURED: KLayout density has not produced its native count")
        if count <= 0:
            return {}, {}
        if not self.config.get("KLAYOUT_DENSITY_RUNSET"):
            return self.run_magic(state_in, **kwargs)
        root = Path(self.step_dir)
        engine = Path(os.environ.get("VIBEIC_KLAYOUT_TOOLS", "")) / "metal-fill/metal_fill.py"
        if not engine.is_file():
            return {}, {}
        try:
            config = fill_config(self.config, state_in[DesignFormat.ODB])
        except (OSError, ValueError) as exc:
            raise StepException(f"NOT_MEASURED: PDK fill inputs could not be read: {exc}") from exc
        config_path, output, report = root / "fill_config.json", root / "topped.gds", root / "fill_report.json"
        config_path.write_text(json.dumps(config, indent=2) + "\n")
        output.unlink(missing_ok=True)
        report.unlink(missing_ok=True)
        kwargs, environment = self.extract_env(kwargs)
        environment.update(FILL_GDS=str(state_in[DesignFormat.GDS]), FILL_CONFIG=str(config_path),
                           FILL_OUT=str(output), FILL_REPORT=str(report), FILL_CELL=self.config["DESIGN_NAME"])
        command = ["python3", str(engine)]
        result = self.run_pya_script(command, env=environment, check=False, **kwargs)
        if result["returncode"]:
            raise subprocess.CalledProcessError(result["returncode"], command)
        if not output.is_file() or not report.is_file():
            raise StepException("NOT_MEASURED: native fill left no layout or report")
        measured = json.loads(report.read_text())
        if measured.get("verdict") not in {"PASS", "PARTIAL"}:
            raise StepException("NOT_MEASURED: native fill did not produce a measured layout")
        filled = State(state_in, overrides={DesignFormat.GDS: NativePath(str(output))}, metrics=state_in.metrics)
        density = Density(self.config, filled)
        checked = density.start(toolbox=self.toolbox, step_dir=str(root / "density"))
        if METRIC not in checked.metrics:
            raise StepException("NOT_MEASURED: density rerun left no native count")
        return {DesignFormat.GDS: NativePath(str(output))}, {METRIC: checked.metrics[METRIC]}

    def run_magic(self, state_in, **kwargs):
        helpers = magic_helpers(self.config, "generate_fill.py", "check_density.py")
        # Tile intermediates stay in run scratch; the adopted GDS and every
        # native log live in the step directory, which outlasts this process.
        fill_dir = Path(tempfile.mkdtemp(prefix="magic-", dir=tempfile.current_run() / "density"))
        work = Path(self.step_dir)
        checked_dir = work / "checked"
        checked_dir.mkdir(exist_ok=True)
        name = self.config["DESIGN_NAME"]
        input_gds = fill_dir / f"{name}.gds"
        input_gds.symlink_to(Path(str(state_in[DesignFormat.GDS])).resolve())
        kwargs, environment = self.extract_env(kwargs)
        environment.update(PDK=str(self.config["PDK"]), PDK_ROOT=str(self.config["PDK_ROOT"]))
        # The helper's -dist mode uses a default multiprocessing pool. Its
        # host CPU count can exceed both the container quota and our grant.
        from flow_native_adapters import container_cpus

        budget = container_cpus()
        if threads := environment.get("VIBEIC_EDA_THREADS") or os.environ.get("VIBEIC_EDA_THREADS"):
            budget = min(budget, int(threads))
        visible = os.cpu_count()
        command = ["python3", str((helpers / "generate_fill.py").resolve()), input_gds.name]
        if visible is not None and visible <= budget:
            command.append("-dist")
        self.run_subprocess(
            command,
            log_to=work / "fill.log", env=environment, **{**kwargs, "cwd": str(fill_dir)})
        pattern = fill_dir / f"{name}_fill_pattern.gds.gz"
        if not pattern.is_file() or not pattern.stat().st_size:
            raise StepException("NOT_MEASURED: native Magic fill left no pattern GDS")
        output = checked_dir / input_gds.name
        output.unlink(missing_ok=True)
        self.run_subprocess(
            ["klayout", "-b", "-zz", "-r", str(Path(get_script_dir()) / "klayout/insert_cell.py"),
             "-rd", f"input={input_gds}", "-rd", f"insert={pattern}", "-rd", f"output={output}"],
            log_to=work / "merge.log", env=environment, **kwargs)
        if not output.is_file() or not output.stat().st_size:
            raise StepException("NOT_MEASURED: native fill merge left no combined GDS")
        report = work / "density.log"
        metrics = check_magic_density(self, output, report, environment, **kwargs)
        result = {DesignFormat.GDS: NativePath(str(output))}, metrics
        if metrics[MAGIC_METRIC]:
            try:
                topped = self.top_up_metals(state_in, output, pattern, report, environment, **kwargs)
            except (OSError, ValueError, StepError, StepException, subprocess.CalledProcessError) as exc:
                self.warn(f"Metal top-up could not be measured; keeping the original density findings: {exc}")
            else:
                if topped is not None:
                    result = topped
                    report = Path(self.step_dir) / "topup" / "density.log"
        # Fill this step added must not leave a window above the PDK maximum.
        round_number = 0
        while result[1][MAGIC_METRIC]:
            round_number += 1
            try:
                trimmed = self.trim_overfull(Path(str(result[0][DesignFormat.GDS])), pattern, report,
                                             environment, round_number, **kwargs)
            except (OSError, ValueError, StepError, StepException, subprocess.CalledProcessError) as exc:
                self.warn(f"Fill above the density maximum could not be trimmed and measured; "
                          f"keeping the measured density findings: {exc}")
                break
            if trimmed is None or trimmed[1][MAGIC_METRIC] >= result[1][MAGIC_METRIC]:
                break
            result = trimmed
            report = Path(self.step_dir) / f"trim{round_number}" / "density.log"
        return result

    def top_up_metals(self, state_in, filled, pattern, report, environment, **kwargs):
        """Fill the metal windows the PDK generator left below the native floor.

        The PDK generator keeps its slots well clear of routing; the room it
        leaves between routes is still legal at the technology's own minimum
        width, area and spacing. Returns None when no metal finding can be
        topped up from the PDK's declared rules, so the generator's result
        stands as measured."""
        layer_map, tech = self.config.get("KLAYOUT_DEF_LAYER_MAP"), self.config.get("TECH_LEFS") or {}
        findings = _magic_density_findings(report.read_text(), self.config.get("PDK"), source=filled)
        if not layer_map or not tech or state_in.get(DesignFormat.ODB) is None:
            return None
        techlef = "\n".join(Path(str(path)).read_text() for path in tech.values())
        layers = metal_topup_layers(findings, Path(str(layer_map)).read_text(), techlef,
                                    gds_layer_datatypes(pattern))
        grid = parse_manufacturing_grid_um(techlef)
        if not layers or not grid:
            return None
        spacing = max(max([layer["space_um"], *(s for _, s in layer["wide_spacing_um"])])
                      for layer in layers)
        streamed_def = state_in.get(DesignFormat.DEF)
        if streamed_def is None:
            raise StepException("Density top-up needs the stream-out DEF for pad and macro placements.")
        boxes, _, block = placed_keepout_boxes(
            self.config, state_in[DesignFormat.ODB], spacing, streamed_def=streamed_def)
        if block.getName() != self.config["DESIGN_NAME"]:
            raise StepException("The density top-up ODB does not name the current design.")
        from librelane_contract import _def_die_points
        original = _def_die_points(Path(str(streamed_def)))
        if original is None or original[1] <= 0:
            raise StepException("Density top-up needs the stream-out DEF die area.")
        points, units = original
        xs, ys = [x for x, _ in points], [y for _, y in points]
        die = [min(xs) / units, min(ys) / units, max(xs) / units, max(ys) / units]
        die_polygon = {"points": points, "units_per_um": units}
        work = Path(self.step_dir) / "topup"
        work.mkdir(exist_ok=True)
        extent = None
        if self.config.get("PDK") == "sky130A" and any("tiles" in layer for layer in layers):
            extent = sky130_density_extent(self, filled, work, environment, **kwargs)
        for layer in layers:
            layer["extent_um"] = extent
            layer["die_um"] = die
            layer["die_polygon"] = die_polygon
            layer["keepout_boxes_um"] = boxes
        name = self.config["DESIGN_NAME"]
        config_path, output, fill_report = work / "config.json", work / f"{name}.gds", work / "fill_report.json"
        config_path.write_text(json.dumps({"mfg_grid_um": grid, "layers": layers}, indent=2) + "\n")
        output.unlink(missing_ok=True)
        fill_report.unlink(missing_ok=True)
        environment = {**environment, "TOPUP_GDS": str(filled), "TOPUP_CONFIG": str(config_path),
                       "TOPUP_OUT": str(output), "TOPUP_REPORT": str(fill_report), "TOPUP_CELL": name}
        script = Path(__file__).resolve().parent / "klayout_metal_topup.py"
        self.run_pya_script(["python3", str(script)], log_to=work / "topup.log", env=environment, **kwargs)
        if not output.is_file() or not output.stat().st_size or not fill_report.is_file():
            return None
        metrics = check_magic_density(self, output, work / "density.log", environment, **kwargs)
        return {DesignFormat.GDS: NativePath(str(output))}, metrics

    def trim_overfull(self, filled, pattern, report, environment, round_number, **kwargs):
        """Give back fill in the metal windows the native check found above its maximum.

        Only the fill cells this step placed are trimmed, never circuit metal.
        Returns None when no window above a metal maximum can be traced to
        fill on a mapped layer, so the measured result stands as it is."""
        pdk = self.config.get("PDK")
        text = report.read_text()
        findings = _magic_density_findings(text, pdk, source=filled)
        if not any(comparison == ">" for _, comparison, _, _ in findings):
            return None
        layer_map, tech = self.config.get("KLAYOUT_DEF_LAYER_MAP"), self.config.get("TECH_LEFS") or {}
        if not layer_map or not tech:
            return None
        techlef = "\n".join(Path(str(path)).read_text() for path in tech.values())
        layers = metal_trim_layers(findings, _magic_density_values(text, pdk, source=filled),
                                   Path(str(layer_map)).read_text(), techlef, gds_layer_datatypes(pattern))
        if not layers:
            return None
        work = Path(self.step_dir) / f"trim{round_number}"
        work.mkdir(exist_ok=True)
        name = self.config["DESIGN_NAME"]
        config_path, output, trim_report = work / "config.json", work / f"{name}.gds", work / "trim_report.json"
        trim_config = {"layers": layers}
        if pdk == "sky130A":
            trim_config["extent_um"] = sky130_density_extent(self, filled, work, environment, **kwargs)
            # Native findings compare unrounded values and print three decimal places.
            trim_config["density_rounding"] = 0.0005
        config_path.write_text(json.dumps(trim_config, indent=2) + "\n")
        output.unlink(missing_ok=True)
        trim_report.unlink(missing_ok=True)
        environment = {**environment, "TRIM_GDS": str(filled), "TRIM_CONFIG": str(config_path),
                       "TRIM_OUT": str(output), "TRIM_REPORT": str(trim_report), "TRIM_CELL": name}
        script = Path(__file__).resolve().parent / "klayout_fill_trim.py"
        self.run_pya_script(["python3", str(script)], log_to=work / "trim.log", env=environment, **kwargs)
        if not trim_report.is_file():
            return None
        measured = json.loads(trim_report.read_text())
        if measured.get("refused"):
            self.warn(f"Fill above the density maximum was not trimmed: {measured['refused']}")
            return None
        if not output.is_file() or not output.stat().st_size:
            return None
        metrics = check_magic_density(self, output, work / "density.log", environment, **kwargs)
        return {DesignFormat.GDS: NativePath(str(output))}, metrics
