"""Post-route redundant vias on the routed database (tapeout plan P1.9).

``Vibeic.RedundantVias`` offers every single-cut via of a signal net the PDK's
own two-cut tech vias between the same layers and keeps a swap only when the
detailed router's checker reports nothing new (``redundant_vias.tcl``).
Before that, each candidate is put, on wires of each layer's default width in
the exact directions the routed wires take at its sites (and whether a wire
ends there), through the flow's own signoff DRC steps (``Magic.DRC`` and
``KLayout.DRC``, same decks and options); a candidate is offered at a site only
when its configuration is clean in both. The table is written to
``redundant_vias_characterization.txt``. It is
OFF unless ``VIBEIC_REDUNDANT_VIAS`` is set: it changes the layout, and the
flow keeps its input state untouched when it is off or keeps no swap.
``Vibeic.RCXAfterRedundantVias`` re-extracts only when a swap was kept, so
STA, antenna, the DEF via screen and the streamed GDS all see the same data.

Method reference: laurentc2/SKY130_for_KLayout ``redundant_vias_insertion``
(BSD-2), a KLayout second-cut insertion kept only where clean.
"""
from __future__ import annotations

import os
import re

from librelane.common import Path
from librelane.config import Variable
from librelane.state import DesignFormat, State
from librelane.steps import Step
from librelane.steps.klayout import DRC as KLayoutDRC
from librelane.steps.magic import DRC as MagicDRC
from librelane.steps.openroad import RCX, OpenROADStep

__all__ = ["RedundantVias", "RCXAfterRedundantVias", "read_report", "read_survey",
           "def_routing", "signature", "cell_shapes", "report_boxes"]

CHANGED = "vibeic__redundant_vias__changed"
#: Wire length on each side of a characterized via, in microns.
CELL_WIRE_UM = 2.0
CELL_PITCH_UM = 10.0
DIRECTIONS = "ENSW"


def read_survey(path: str) -> dict:
    """The survey the pass writes in ``survey`` mode (see redundant_vias.tcl)."""
    out = {"vialayers": {}, "width": {}, "viabox": {}, "sites": []}
    with open(path, encoding="utf8") as stream:
        for line in stream:
            words = line.split()
            if not words:
                continue
            if words[0] == "dbu":
                out["dbu"] = int(words[1])
            elif words[0] == "def":
                out["def"] = line.split(None, 1)[1].strip()
            elif words[0] == "vialayers" and len(words) == 5:
                out["vialayers"][words[1]] = tuple(words[2:5])
            elif words[0] == "width":
                out["width"][words[1]] = int(words[2])
            elif words[0] == "viabox":
                out["viabox"].setdefault(words[1], []).append(
                    (words[2], *(int(v) for v in words[3:7])))
            elif words[0] == "site":
                out["sites"].append((int(words[1]), int(words[2]), int(words[3]),
                                     words[4], words[5], words[6:]))
    return out


def def_routing(text: str, vialayers: dict):
    """Routed segments and via placements per net of the NETS section of a DEF:
    ``({net: [(layer, x1, y1, x2, y2)]}, {net: [(via, x, y)]})``. Net names lose
    their DEF escapes, as in the pass."""
    start = text.find("\nNETS ")
    if start < 0:
        return {}, {}
    body = text[start:text.find("\nEND NETS", start)]
    segments, placements = {}, {}
    for entry in body.split(";")[:-1]:
        tokens = entry.replace("(", " ( ").replace(")", " ) ").split()
        if "-" not in tokens:
            continue
        at = tokens.index("-")
        net = tokens[at + 1].replace("\\", "")
        segs, vias = segments.setdefault(net, []), placements.setdefault(net, [])
        layer, last, i = None, None, at + 2
        while i < len(tokens):
            word = tokens[i]
            if word in ("ROUTED", "FIXED", "COVER", "NOSHIELD", "NEW"):
                layer, last, i = tokens[i + 1], None, i + 2
            elif word == "+":
                layer, i = None, i + 1
            elif layer is None:
                i += 1
            elif word in ("TAPERRULE", "STYLE", "MASK"):
                i += 2
            elif word == "RECT":
                i += 7
            elif word in ("VIRTUAL", "("):
                close = tokens.index(")", i)
                values = tokens[i + 2 if word == "VIRTUAL" else i + 1:close]
                x = last[0] if values[0] == "*" else int(values[0])
                y = last[1] if values[1] == "*" else int(values[1])
                if word == "(" and last is not None and (x, y) != last:
                    segs.append((layer, *last, x, y))
                last, i = (x, y), close + 1
            elif word in vialayers and last is not None:
                bottom, _, top = vialayers[word]
                vias.append((word, *last))
                layer, i = (top if layer == bottom else bottom), i + 1
            else:
                i += 1
    return segments, placements


def signature(segments, placements, layer: str, x: int, y: int, vialayers: dict) -> str:
    """The directions (from E, N, S, W) in which the net's wires on ``layer``
    leave the point; ``none`` when no wire does, ``stack`` when another via of
    the net sits on the same point and layer (not characterized, not offered)."""
    if sum(1 for via, vx, vy in placements if (vx, vy) == (x, y)
           and layer in (vialayers[via][0], vialayers[via][2])) > 1:
        return "stack"
    found = set()
    for name, x1, y1, x2, y2 in segments:
        if name != layer:
            continue
        if y1 == y2 == y and min(x1, x2) <= x <= max(x1, x2):
            found |= ({"E"} if max(x1, x2) > x else set()) | ({"W"} if min(x1, x2) < x else set())
        elif x1 == x2 == x and min(y1, y2) <= y <= max(y1, y2):
            found |= ({"N"} if max(y1, y2) > y else set()) | ({"S"} if min(y1, y2) < y else set())
    return "".join(d for d in DIRECTIONS if d in found) or "none"


def cell_shapes(boxes, bottom: str, top: str, bottom_sig: str, top_sig: str,
                width: dict, dbu: int):
    """The via's own shapes and default-width wires leaving it in the given
    directions; a wire's end extends half its width past the via centre, as a
    routed wire end does."""
    shapes = list(boxes)
    length = int(CELL_WIRE_UM * dbu)
    for layer, sig in ((bottom, bottom_sig), (top, top_sig)):
        half = width[layer] // 2
        for direction in sig if sig != "none" else "":
            shapes.append((layer, *{"E": (-half, -half, length, half),
                                    "W": (-length, -half, half, half),
                                    "N": (-half, -half, half, length),
                                    "S": (-half, -length, half, half)}[direction]))
    return shapes


def report_boxes(path: str):
    """Marker bounding boxes (microns) of a KLayout report database, Magic's
    converted one included: one box per item."""
    text = open(path, encoding="utf8", errors="replace").read()
    boxes = []
    for item in re.findall(r"<item>(.*?)</item>", text, re.S):
        numbers = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?(?:e-?\d+)?",
                   " ".join(re.findall(r"<value>(.*?)</value>", item, re.S)))]
        xs, ys = numbers[0::2], numbers[1::2]
        if xs and ys:
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
    return boxes


def layer_map(path: str) -> dict:
    """Layer name -> drawn (layer, datatype) from the PDK's LEF/DEF layer map:
    the NET purpose for routing layers, VIA for cut layers."""
    entries = {}
    for line in open(path, encoding="utf8"):
        words = line.split("#", 1)[0].split()
        if len(words) != 4 or words[0] == "NAME" or not words[2].isdigit() or not words[3].isdigit():
            continue
        for purpose in words[1].split(","):
            entries.setdefault((words[0], purpose), (int(words[2]), int(words[3])))
    out = {}
    for (name, purpose), pair in entries.items():
        if purpose in ("NET", "VIA") and name not in out:
            out[name] = pair
    return out


def read_report(path: str) -> dict:
    """The pass's own record: counts, and per cut layer the single-cut via
    uses before and after."""
    out = {"single_cut": {}, "swaps": 0}
    with open(path, encoding="utf8") as stream:
        for line in stream:
            words = line.split()
            if not words:
                continue
            if words[0] == "single_cut" and len(words) == 4:
                out["single_cut"][words[1]] = (int(words[2]), int(words[3]))
            elif words[0] == "swap":
                out["swaps"] += 1
            elif len(words) == 2 and re.fullmatch(r"-?\d+", words[1]):
                out[words[0]] = int(words[1])
    return out


@Step.factory.register()
class RedundantVias(OpenROADStep):
    id = "Vibeic.RedundantVias"
    name = "Redundant vias (signoff-deck characterized, router-checked swaps to the PDK's two-cut vias)"

    config_vars = OpenROADStep.config_vars + [
        var for var in MagicDRC.config_vars + KLayoutDRC.config_vars
        if var.name not in {v.name for v in OpenROADStep.config_vars}] + [
        Variable(
            "VIBEIC_REDUNDANT_VIAS", bool,
            "Swap single-cut signal vias to the PDK's two-cut tech vias where "
            "the detailed router's checker stays clean.",
            default=False,
        ),
        Variable(
            "VIBEIC_REDUNDANT_VIAS_ROUNDS", int,
            "Checker rounds: a via a new marker touches tries its next candidate.",
            default=4,
        ),
    ]

    def get_script_path(self) -> str:
        return os.path.join(os.path.dirname(__file__), "redundant_vias_step.tcl")

    def run(self, state_in, **kwargs):
        if not self.config["VIBEIC_REDUNDANT_VIAS"]:
            return {}, {CHANGED: 0}
        kwargs, env = self.extract_env(kwargs)
        survey = os.path.join(self.step_dir, "redundant_vias_survey.txt")
        super().run(state_in, env=dict(env, VIBEIC_RV_REPORT=survey, VIBEIC_RV_MODE="survey"), **kwargs)
        allowed = self.characterize(read_survey(survey))
        report = os.path.join(self.step_dir, "redundant_vias.txt")
        env["VIBEIC_RV_REPORT"] = report
        env["VIBEIC_RV_MODE"] = "insert"
        env["VIBEIC_RV_ALLOWED"] = allowed
        env["VIBEIC_RV_ROUNDS"] = str(self.config["VIBEIC_REDUNDANT_VIAS_ROUNDS"])
        views, metrics = super().run(state_in, env=env, **kwargs)
        record = read_report(report)
        metrics = dict(metrics)
        metrics[CHANGED] = int(record.get("kept", 0) > 0)
        if not metrics[CHANGED]:
            return {}, metrics
        return views, metrics


    def characterize(self, survey: dict) -> str:
        """Every (candidate, bottom-wire directions, top-wire directions) that
        occurs at a site, drawn as its own cell and run through the flow's
        ``Magic.DRC`` and ``KLayout.DRC``. Writes the per-site allowed
        candidates and returns that file's path."""
        import klayout.db as kdb

        dbu, vialayers = survey["dbu"], survey["vialayers"]
        with open(survey["def"], encoding="utf8") as stream:
            segments, placements = def_routing(stream.read(), vialayers)
        configs, per_site = {}, []
        for index, x, y, name, net, cands in survey["sites"]:
            bottom, _, top = vialayers[name]
            sigs = tuple(signature(segments.get(net, []), placements.get(net, []), layer, x, y, vialayers)
                         for layer in (bottom, top))
            per_site.append((index, x, y, name, [(cand, sigs) for cand in cands]))
            for cand in cands:
                configs.setdefault((cand, *sigs), 0)
                configs[(cand, *sigs)] += 1
        gds_layers = layer_map(str(self.config["KLAYOUT_DEF_LAYER_MAP"]))
        layout = kdb.Layout()
        # The stream unit Magic reads (1 nm), as in the flow's own GDS.
        layout.dbu = 0.001
        cell = layout.create_cell(self.config["DESIGN_NAME"])
        pitch = int(CELL_PITCH_UM * dbu)
        keys = sorted(k for k in configs if "stack" not in k[1:])
        origins = {}
        for n, key in enumerate(keys):
            cand, bottom_sig, top_sig = key
            bottom, _, top = vialayers[cand]
            origins[key] = ((n % 32) * pitch, (n // 32) * pitch)
            for layer, x1, y1, x2, y2 in cell_shapes(survey["viabox"][cand], bottom, top,
                                                      bottom_sig, top_sig, survey["width"], dbu):
                ox, oy = origins[key]
                cell.shapes(layout.layer(*gds_layers[layer])).insert(
                    kdb.DBox((ox + x1) / dbu, (oy + y1) / dbu, (ox + x2) / dbu, (oy + y2) / dbu))
        gds = os.path.join(self.step_dir, "redundant_vias_cells.gds")
        layout.write(gds)
        clean = {}
        counts = {key: {} for key in keys}
        if keys:
            for deck, step_type in (("magic", MagicDRC), ("klayout", KLayoutDRC)):
                folder = os.path.join(self.step_dir, f"characterization_{deck}")
                step_type(self.config, State({DesignFormat.GDS: Path(gds)})).start(
                    toolbox=self.toolbox, step_dir=folder)
                reach = CELL_PITCH_UM / 2
                for x1, y1, x2, y2 in report_boxes(os.path.join(folder, "reports", f"drc.{deck}.lyrdb")):
                    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
                    for key, (ox, oy) in origins.items():
                        if abs(cx - ox / dbu) < reach and abs(cy - oy / dbu) < reach:
                            counts[key][deck] = counts[key].get(deck, 0) + 1
            clean = {key: not counts[key] for key in keys}
        table = os.path.join(self.step_dir, "redundant_vias_characterization.txt")
        with open(table, "w", encoding="utf8") as out:
            out.write("# candidate bottom_wire top_wire sites magic_markers klayout_markers offered\n")
            for key in sorted(configs):
                tally = counts.get(key, {})
                offered = int(clean.get(key, False))
                out.write(f"char {key[0]} {key[1]} {key[2]} {configs[key]} "
                          f"{tally.get('magic', '-' if key not in clean else 0)} "
                          f"{tally.get('klayout', '-' if key not in clean else 0)} {offered}\n")
        allowed = os.path.join(self.step_dir, "redundant_vias_allowed.txt")
        with open(allowed, "w", encoding="utf8") as out:
            for index, x, y, name, options in per_site:
                keep = [cand for cand, sigs in options if clean.get((cand, *sigs))]
                if keep:
                    out.write(f"allow {index} {x} {y} {name} {' '.join(keep)}\n")
        return allowed


@Step.factory.register()
class RCXAfterRedundantVias(RCX):
    id = "Vibeic.RCXAfterRedundantVias"
    name = "Extract parasitics after redundant vias"
