"""Reserve native seal-provider geometry before creating IC rows/pad placement.

The PDK provider and KLayout own the measured footprint. This module changes
placement geometry, never the FinishingXOR masks, count or original limit.
"""
import math
import json
from pathlib import Path
import time


def declared_edge(project, settings):
    from flow_config import _load
    import _tapeout_declaration as declaration
    answers = _load(Path(project) / "input/step_0_5ic_answers.json")
    value = declaration.answer(answers, "pad_edge_spacing_um")
    if value != declaration.NOT_DETERMINED:
        return float(value)
    fields = _load(Path(project) / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json").get("fields", {})
    if fields.get("pad_edge_spacing_um") is not None:
        return float(fields["pad_edge_spacing_um"])
    return settings.get("PAD_EDGE_SPACING")


def band_from_layout(layout, frame, ring_pairs=None):
    import pya

    tops = layout.top_cells()
    if len(tops) != 1:
        raise ValueError("Native seal footprint needs one provider top")
    dbu = layout.dbu
    box = pya.Box(*[round(float(value) / dbu) for value in frame])
    region = pya.Region()
    for layer in layout.layer_indexes():
        info = layout.get_info(layer)
        if ring_pairs is None or (info.layer, info.datatype) in ring_pairs:
            region += pya.Region(tops[0].begin_shapes_rec(layer))
    region = region.merged()
    cx, cy = (box.left + box.right) // 2, (box.bottom + box.top) // 2
    if region.is_empty() or not (region & pya.Region(pya.Box(cx, cy, cx + 1, cy + 1))).is_empty():
        raise ValueError("Native seal footprint is empty or covers the die centre")
    low, high = 0, min(box.width(), box.height()) // 2
    while low < high:
        middle = (low + high) // 2
        inner = pya.Box(box.left + middle, box.bottom + middle, box.right - middle, box.top - middle)
        if (region & pya.Region(inner)).is_empty():
            high = middle
        else:
            low = middle + 1
    return low * dbu


def edge_band_from_layout(layout, frame, ring_pairs):
    """Depth of the ring on the straight part of each edge, on the given pairs.

    The ring's corner pieces and marker-only layers reach much further in than
    the drawn ring; a pad sits on a straight edge, and can only collide with
    the ring on a layer pair the placed libraries draw on themselves.
    """
    import pya

    tops = layout.top_cells()
    if len(tops) != 1:
        raise ValueError("Native seal footprint needs one provider top")
    dbu = layout.dbu
    left, bottom, right, top = [round(float(value) / dbu) for value in frame]
    cx, cy, half = (left + right) // 2, (bottom + top) // 2, max(1, round(0.5 / dbu))
    region = pya.Region()
    for layer in layout.layer_indexes():
        info = layout.get_info(layer)
        if (info.layer, info.datatype) in ring_pairs:
            region += pya.Region(tops[0].begin_shapes_rec(layer))
    region = region.merged()
    depths = []
    for window, depth in (
            (pya.Box(cx - half, bottom, cx + half, cy), lambda box: box.top - bottom),
            (pya.Box(cx - half, cy, cx + half, top), lambda box: top - box.bottom),
            (pya.Box(left, cy - half, cx, cy + half), lambda box: box.right - left),
            (pya.Box(cx, cy - half, right, cy + half), lambda box: right - box.left)):
        clipped = region & pya.Region(window)
        depths.append(0 if clipped.is_empty() else depth(clipped.bbox()))
    return max(depths) * dbu


def library_pairs(native):
    """Layer/datatype pairs the pad and cell library streams draw on."""
    import pya
    from flow_chip_inputs import _paths

    pairs = set()
    for key in ("PAD_GDS", "CELL_GDS"):
        for path in _paths(native.get(key)):
            layout = pya.Layout()
            layout.read(str(path))
            for layer in layout.layer_indexes():
                info = layout.get_info(layer)
                pairs.add((info.layer, info.datatype))
    return pairs


def footprint(project, native, die, destination, on_tool_run=None):
    """Measure the same generic provider used by native KLayout.SealRing."""
    helpers = Path(str(native["PDK_ROOT"])) / native["PDK"] / "libs.tech/magic/seal_ring_generator"
    if not native.get("KLAYOUT_SEALRING_SCRIPT") and not list(helpers.glob("*seal*ring*.py")):
        return None  # Native finishing still reports unsupported providers itself.
    import pya
    from librelane.config import Config
    from librelane.common import Path as NativePath, Toolbox
    from librelane.state import State, DesignFormat
    from librelane.steps import Step

    destination.mkdir(parents=True, exist_ok=True)
    layout = pya.Layout()
    name = native["DESIGN_NAME"] + "_seal_footprint"
    layout.create_cell(name)
    source = destination / "empty.gds"
    layout.write(str(source))
    width, height = float(die[2]) - float(die[0]), float(die[3]) - float(die[1])
    frame = [0, 0, width, height]
    config = Config(native).copy(DESIGN_DIR=str(Path(project).resolve()), DESIGN_NAME=name, DIE_AREA=frame)
    step = Step.factory.get("KLayout.SealRing")(config, State({DesignFormat.GDS: NativePath(str(source))}))
    started = time.monotonic()
    status, code, detail = "NOT_MEASURED", None, ""
    try:
        state = step.start(toolbox=Toolbox(str(destination / "tool_tmp")), step_dir=str(destination / "provider"))
        code = 0  # Preserve the native step's successful execution code even if footprint reading fails.
        if state.metrics.get("design__seal_ring__verified") != 1:
            raise ValueError("Native provider did not verify a seal ring; no pad setback invented")
        measured = pya.Layout()
        measured.read(str(state[DesignFormat.GDS]))
        verification = json.loads((destination / "provider/seal_ring_verification.json").read_text())
        pairs = {tuple(map(int, pair.split("/"))) for pair in verification.get("ring_layers", [])}
        if not pairs:
            raise ValueError("Native seal verifier reported no ring layers; no setback invented")
        shared = pairs & library_pairs(native)
        band = edge_band_from_layout(measured, frame, shared)
        status, code = "PASS", 0
        return {"band_um": band, "gds": str(state[DesignFormat.GDS]), "frame_um": frame,
                "band_basis": "straight-edge depth of the ring on pairs the pad and cell libraries draw on",
                "library_shared_ring_layers": sorted(f"{a}/{b}" for a, b in shared),
                "whole_ring_band_um": band_from_layout(measured, frame, pairs),
                "provider_step": str(destination / "provider"),
                "native_ring_layers": sorted(verification["ring_layers"])}
    except Exception as exc:
        status, detail = "NOT_MEASURED" if code == 0 else "FAIL", str(exc)
        if code is None:
            code = getattr(getattr(exc, "underlying_error", None), "returncode", None)
        raise
    finally:
        if on_tool_run is not None:
            on_tool_run({"name": "KLayout.SealRing (PDK footprint)", "ran": True,
                "exit_code": code, "status": status, "detail": detail,
                "tool_seconds": time.monotonic() - started, "reports": str(destination / "provider")})


def outside_frame(project, native):
    """The frame of a seal ring the design declares outside its die, or None for a ring inside it.

    The die is grown by the depth of the PDK's own ring, measured on an empty layout. The
    measurement stays out of the step's folder: its State is not a State of the design."""
    import _seal_ring_frame as frames
    import vibeic_temp

    if frames.placement(project) != "outside":
        return None
    die = frames.declared_die(project)
    measured = footprint(project, native, die,
                         Path(vibeic_temp.mkdtemp(prefix="footprint-", dir=vibeic_temp.current_run() / "seal")))
    return None if measured is None else frames.grow(die, measured["whole_ring_band_um"])


def pad_setback(native, chosen, ordered, library, area, placement, pdn, floorplan,
                measured, explicit=None):
    if explicit is not None:
        # The conservative provider envelope is an implementation choice, not
        # a new minimum imposed on authored geometry. Native XOR/DRC still
        # judge explicit geometry against their original limits.
        return float(explicit)
    if measured is None:
        return float(native["PAD_EDGE_SPACING"])
    from flow_chip_inputs import pads
    from flow_chip_pad_geometry import pad_edge_spacing

    sites = pads.IoLibrary(library["lefs"], pads.discover_io_library_configs(library["root"], library["pdk"], context=native), context=native)
    site = sites.resolve_site(native["PAD_SITE_NAME"])
    if not site or float(site["size"][0]) <= 0:
        raise ValueError("Native IO site is required for seal/pad placement")
    quantum = float(site["size"][0])
    # Strictly outside the measured closed footprint, on the native IO site.
    minimum = (math.floor(float(measured["band_um"]) / quantum) + 1) * quantum
    selected = {**native, "PAD_EDGE_SPACING": max(float(native["PAD_EDGE_SPACING"]), minimum)}
    return pad_edge_spacing(selected, chosen, ordered, library, area, placement, pdn, floorplan)
