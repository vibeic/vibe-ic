#!/usr/bin/env python3
"""metal_fill.py — per-layer density metal-fill on KLayout's native fill engine.

A general, chip/PDK-AGNOSTIC dummy-metal-fill utility. For every metal layer it tiles
the die into density windows, finds the windows below the per-layer target density, and
inserts dummy fill (via KLayout's own C++ ``Region#fill``) to raise them — WITHOUT
creating any new spacing/width/off-grid DRC. This is the FILL emitter the flow was
missing: it had only per-layer density *checkers* (``metal_layer_density_check.py``), so
a sparse die FAILed the CMP density rule and was flagged, not fixed. This tool fixes it,
and is meant to run at STREAMOUT, before sign-off DRC.

Commercial equivalent: Calibre YieldEnhancer / ICC2 metal fill (per-layer dummy metal
insertion for CMP planarity).

DRAWN vs DUMMY DATATYPE (why fill never breaks LVS)
---------------------------------------------------
A foundry density rule measures the *result* metal = drawn signal metal UNION the
dedicated DUMMY-fill datatype (e.g. gf180 ``metal_result = metal_drawn + metal_dummy``),
while the LVS ``connect`` graph uses the DRAWN datatype ONLY. So dummy fill on the
dedicated datatype (a) counts toward the CMP density measurement and (b) is invisible to
LVS — exactly what a real tapeout does. This engine therefore separates:
  * MEASURE layer            = drawn UNION fill-datatype (== the deck's density layer),
  * KEEP-OUT (from drawn)    = ``space_to_metal`` (the deck's dummy-to-circuit rule),
  * KEEP-OUT (from own fill) = ``space`` (the deck's dummy-to-dummy rule),
  * PLACE layer              = the per-layer ``fill_datatype`` (the dummy datatype).
When ``fill_datatype`` equals the drawn datatype the union collapses to the drawn layer
and the two spacings collapse to one (back-compat with single-datatype fill).

DRC-safety (why the fill never violates spacing, width or the manufacturing grid)
---------------------------------------------------------------------------------
* fill cell = a ``width x width`` square, ``width`` snapped to the manufacturing grid
  and >= one grid step                                                  -> on-grid, wide
* keep-out from real metal: fillable = ``window - drawn.sized(space_to_metal)`` — square
  (Chebyshev) sizing, so the euclidean clearance to circuit metal is >= space_to_metal
* keep-out from prior fill: ``… - fill.sized(space)`` + ``fill_margin=(space,space)``
* row/column step = ``pitch >= width + space``, pitch snapped UP to the grid -> fill-to-
  fill euclidean spacing >= space, and every fill edge lands on the manufacturing grid
  (fills anchor at layout origin (0,0), so with an on-grid width and pitch no edge is
  off-grid).

Where the lattice comes from (vibe-ic#2135)
-------------------------------------------
The square SIZE is not a constant. Per layer the engine measures the room the
deck actually leaves for dummy metal — the measurement area MINUS circuit metal
grown by the deck's dummy-to-circuit clearance MINUS the declared keep-outs —
and reports it (``free_frac``) together with ``ceiling_any_fill`` = drawn + all
of that room, the hard upper bound for ANY dummy fill on the layout. When a
layer is under the FOUNDRY floor the config was derived from, the top of the
ladder is widened towards the width that room and the deck's dummy-to-dummy
space say the floor needs (``lattice_width_for_floor``) and the family that
MEASURES best is kept; a layer that already clears the floor is not touched.
When the floor is still not reached the run REFUSES BY NAME: ``refusals``
carries one entry per layer with the layer, what the fill achieved, the floor,
the room and the ceiling, and says which of the two shortfalls it is —
``UNREACHABLE_BY_ANY_FILL`` (drawn + every legal square micron is still under
the floor, so only the DRAWN metal can move it) or
``NOT_REACHED_BY_THIS_LATTICE``.

Density guarantee (iterative densify)
-------------------------------------
A single uniform-pitch pass can undershoot (keep-out + margin losses). The tool
DENSIFIES iteratively: each pass re-measures the worst under-target window, recomputes a
tighter pitch to close the remaining deficit, and fills only the still-deficient windows
in the space left between prior fill. It stops when every window reaches the target, when
it hits ``min pitch`` (the physical fill ceiling that the dummy-metal spacing imposes),
or after ``max_passes``. The report states the achieved worst-window density so an
infeasible target is honest, not silently "passed".

Die area == the foundry rule's area
-----------------------------------
The foundry density rule measures coverage over the WHOLE-DIE ``extent`` (the layout
bounding box). This engine measures over the same area: ``boundary_layer`` bbox if
declared + non-empty, else the FULL LAYOUT bbox (``top.bbox()`` == KLayout DRC
``extent``). ``window_um`` null/0 -> the whole die is a SINGLE density window, so the
engine's per-window check is identical to the foundry's whole-die coverage rule.

Config (chip/PDK-AGNOSTIC — every number supplied by the caller / derived from the PDK):
    {
      "boundary_layer": [0, 0],        // optional die-outline layer for the bbox
      "window_um": null,               // null/0 -> single whole-die window (== rule)
      "max_passes": 8,
      "mfg_grid_um": 0.005,            // manufacturing grid; fill snapped to it
      "fill_datatype": null,           // optional GLOBAL dummy-fill datatype override
      "layers": [
        {"name":"metal1","layer":[34,0],"target":0.34,"max":0.95,
         "space":0.98,"space_to_metal":2.0,"width":1.4,"fill_datatype":4}
      ]
    }

Invocation (KLayout has no argv for scripts — parameters come from the environment):
    FILL_GDS=<in.gds> FILL_CONFIG=<cfg.json> FILL_OUT=<out.gds> \
        FILL_REPORT=<report.json> [FILL_CELL=<top>] klayout -b -r metal_fill.py

Output report JSON: per-layer {density_before, density_after, worst_window_before,
worst_window_after, target, reached (bool), fill_shapes, pitch_um[]}.
"""
from __future__ import annotations

import json
import math
import os
import sys


def _load_pya():
    try:
        import pya  # noqa: F401
        return pya
    except Exception:
        sys.stderr.write(
            "metal_fill: KLayout Python module 'pya' not available "
            "(run inside the KLayout fork via `klayout -b -r` or `strmrun`). "
            "DISCLOSED, not faked.\n")
        sys.exit(3)


def _li(ly, spec):
    n, d = int(spec[0]), int(spec[1])
    x = ly.find_layer(n, d)
    return x if x is not None else ly.layer(n, d)


def _windows(bbox, wd):
    """Yield window boxes tiling bbox with edge wd (dbu). wd None -> one whole-die
    window (== the foundry's whole-die coverage rule)."""
    import pya
    if wd is None:
        yield pya.Box(bbox.left, bbox.bottom, bbox.right, bbox.top)
        return
    x = bbox.left
    while x < bbox.right:
        y = bbox.bottom
        while y < bbox.top:
            yield pya.Box(x, y, min(x + wd, bbox.right), min(y + wd, bbox.top))
            y += wd
        x += wd


def _worst_window_density(metal, bbox, wd):
    import pya
    worst = 1.0
    for wb in _windows(bbox, wd):
        a = wb.area()
        if a <= 0:
            continue
        d = (metal & pya.Region(wb)).area() / float(a)
        worst = min(worst, d)
    return worst


def lattice_width_for_floor(space, drawn_frac, free_frac, floor):
    """Square side whose OPEN-FIELD lattice ceiling reaches `floor`, given the
    MEASURED room on this layer, or None when no width can.

    A square lattice of side w at the deck's dummy-to-dummy space s covers
    (w/(w+s))**2 of the region it is laid in, and that fraction RISES with w
    because s is fixed by the deck. The layer needs
    `(floor - drawn) / free` of its free region covered, so the width the deck
    permits and the layer needs is s*sqrt(need)/(1-sqrt(need)).

    WHY THIS IS NOT A CONSTANT (vibe-ic#2135). The top of the fill ladder used
    to come from `metal_fill_config_gen._fill_width_for_target`, which aims at
    a packing capped at 0.62 REGARDLESS of the layer: on a sparse layer whose
    drawn metal is 9.5% of the die and whose legal dummy room is 22.3% of it,
    0.62 packing tops out at 22.9% against a 30% deck floor, so the fill could
    not close the rule on ANY design however much room it had. The width is a
    function of the DECK's space, the DECK's floor and the MEASURED room —
    never of a hard-coded aim.

    Returns 0.0 when the layer is already at or above the floor, and None when
    even a solid fill of the whole free region cannot reach it (`need >= 1`),
    which is the case the caller must REFUSE BY NAME rather than fill harder.
    """
    if floor is None or free_frac is None or free_frac <= 0.0 or space <= 0.0:
        return None
    need = (float(floor) - float(drawn_frac)) / float(free_frac)
    if need <= 0.0:
        return 0.0
    if need >= 1.0:
        return None
    r = math.sqrt(need)
    return float(space) * r / (1.0 - r)


def snap_up(v, grid_dbu):
    """`v` raised to the next manufacturing-grid multiple (pure, dbu)."""
    return v if grid_dbu <= 1 else int(math.ceil(v / grid_dbu)) * grid_dbu


def conformal_tile(width_fwd, top_fwd, grid_dbu, factor=16):
    """Side of the conformal tile: the widest square this engine already
    places (`factor` x the configured width), never narrower than the winning
    lattice square. Pure, dbu."""
    cand = int(round(width_fwd * factor))
    cand = cand if grid_dbu <= 1 else int(round(cand / grid_dbu)) * grid_dbu
    return max(cand, top_fwd)


def conformal_lanes(bbox4, tile, sp, pitch):
    """The `sp`-wide lanes that cut the room into tiles, as (l, b, r, t) boxes.

    Vertical lanes first, then horizontal, starting half a tile inside the
    measurement box so the first tile is a whole one. Pure, dbu.
    """
    left, bottom, right, top = bbox4
    out = []
    x = left + (tile // 2)
    while x < right:
        out.append((x, bottom, x + sp, top))
        x += pitch
    y = bottom + (tile // 2)
    while y < top:
        out.append((left, y, right, y + sp))
        y += pitch
    return out


def conformal_repair_cut(bbox4, sp, grid_dbu):
    """A spacing violation's bounding box grown by `sp` and snapped OUTWARD to
    the grid.

    MEASURED: cutting with the edge pair's own polygon — a skewed quadrilateral
    — left 40 ACUTE and 77 OFFGRID violations where it had removed 15 spacing
    ones. A grid-snapped box trades no rule for another. Pure, dbu.
    """
    left, bottom, right, top = bbox4
    return ((left - sp) // grid_dbu * grid_dbu,
            (bottom - sp) // grid_dbu * grid_dbu,
            -((-(right + sp)) // grid_dbu) * grid_dbu,
            -((-(top + sp)) // grid_dbu) * grid_dbu)


def fill_layer(ly, top, spec, wd, max_passes, fill_dt, grid_dbu):
    import pya
    dbu = ly.dbu
    lidx = _li(ly, spec["layer"])                      # drawn / signal metal
    target = float(spec["target"])
    maxd = float(spec.get("max", 1.0))
    space = float(spec["space"])                       # fill-to-fill (dummy-to-dummy)
    space_m = float(spec.get("space_to_metal", space))  # fill-to-circuit (dummy-to-drawn)
    width = float(spec["width"])

    def _snap_near(v):
        return v if grid_dbu <= 1 else int(round(v / grid_dbu)) * grid_dbu

    def _snap_up(v):
        return v if grid_dbu <= 1 else int(math.ceil(v / grid_dbu)) * grid_dbu

    sp = int(round(space / dbu))                       # fill-to-fill sizing (dbu)
    spm = int(round(space_m / dbu))                    # fill-to-drawn sizing (dbu)
    top_fwd = max(_snap_near(int(round(width / dbu))), grid_dbu)   # on-grid top width

    # Fill-size LADDER (large -> small). Large squares fill open regions at a high open-
    # area ceiling (w^2/(w+space)^2, which RISES with w since `space` is fixed by the
    # dummy-metal rule); progressively smaller squares then pack the channels the big
    # squares cannot enter. The floor is the smallest square that still clears the
    # target in an open area, so a small square never lowers a window below target.
    _r = math.sqrt(min(target, 0.999))
    floor_um = space * _r / (1.0 - _r) if _r < 1.0 else width
    floor_fwd = max(_snap_up(int(round(floor_um / dbu))), grid_dbu)
    ladder = []
    cw = max(top_fwd, floor_fwd)
    while cw > floor_fwd:
        ladder.append(cw)
        cw = _snap_near(int(cw * 0.5))
    ladder.append(floor_fwd)

    drawn_dt = int(spec["layer"][1])
    if spec.get("fill_datatype") is not None:
        fdt = int(spec["fill_datatype"])
    elif fill_dt is not None:
        fdt = int(fill_dt)
    else:
        fdt = drawn_dt
    fill_lidx = _li(ly, [spec["layer"][0], fdt])       # dummy / fill placement layer
    separate = (fdt != drawn_dt)

    drawn = pya.Region(top.begin_shapes_rec(lidx)).merged()  # circuit metal (constant)
    drawn_block = drawn.sized(spm)                     # keep-out from real metal
    # Declared keep-out (seal ring / scribe band). Unioned into the SAME
    # blocked region the circuit metal uses, so every fill pass on every ladder
    # rung honours it — there is no path into `fillable` that bypasses this.
    _ko = spec.get("_keepout")
    if _ko is not None and not _ko.is_empty():
        drawn_block = (drawn_block + _ko).merged()

    #: Shapes already on the drawn layer before any fill. In the SHARED-datatype
    #: case the fill is indistinguishable from circuit metal afterwards, so the
    #: fill count is only recoverable as a difference against this.
    n_drawn0 = sum(1 for _ in top.begin_shapes_rec(lidx))

    def _fill_now():
        """Current contents of the fill layer, RE-READ from the layout.

        When `fill_datatype` equals the drawn datatype, `fill_lidx is lidx` and
        this returns drawn+fill — which is exactly what the density target is
        stated against.

        This used to return the `drawn` SNAPSHOT in that case. `drawn` is
        captured once and never changes, so the engine could not observe its own
        fill: `_measure()` returned the same object before and after, the
        in-loop `worst` never rose, `reached_target` never became True, and
        every layer reported `density_after == density_before`. The gate then
        FAILed a fill that had worked — measured on the 50x50um fixture, where
        the emitted GDS reaches 0.675 against a 0.3 target while the report said
        0.0368. A check that cannot pass is the same defect as one that cannot
        fail, and it hid here because the fill and the verdict disagreed only in
        a file nobody re-opened.
        """
        return pya.Region(top.begin_shapes_rec(fill_lidx)).merged()

    def _measure():
        return (drawn + _fill_now()).merged() if separate else _fill_now()

    boundary = spec.get("_bbox")
    metal0 = _measure()
    bbox = boundary if boundary is not None else metal0.bbox()
    if bbox.area() <= 0:
        return {"name": spec["name"], "skipped": "empty bbox"}

    d_before = metal0.area() / float(bbox.area())
    worst_before = _worst_window_density(metal0, bbox, wd)

    def _ladder_for(top_w_fwd):
        """The fill-size ladder (large -> small) for a given TOP square."""
        out = []
        cw = max(top_w_fwd, floor_fwd)
        while cw > floor_fwd:
            out.append(cw)
            nxt = _snap_near(int(cw * 0.5))
            if nxt >= cw:
                break
            cw = nxt
        out.append(floor_fwd)
        return out

    owned_cells = []

    def _new_fill_cell(name):
        # A name prefix is not ownership: incoming streams may already carry
        # fill from earlier runs or reserved cells with similar names.
        candidate, suffix = name, 0
        while ly.cell(candidate) is not None:
            suffix += 1
            candidate = f"{name}_{suffix}"
        cell = ly.create_cell(candidate)
        owned_cells.append(cell.cell_index())
        return cell

    def _run_ladder(rungs, tag, phase=(0, 0), phase_divisions=2):
        """Lay `rungs` (dbu square sides, large -> small) into whatever room is
        left. Returns the pitches used. DRC-safety is by CONSTRUCTION and does
        not depend on the fill engine's own margin handling: `blocked` is
        recomputed from the geometry ACTUALLY on the layer before every call,
        so a placed square is >= `space` from prior fill and >= `space_to_metal`
        from circuit metal whatever origin the lattice lands on."""
        used = []
        reached = False
        for si, cur_fwd in enumerate(rungs):
            if reached:
                break
            cur_w_um = cur_fwd * dbu
            min_pitch = _snap_up(cur_fwd + sp)
            # a SEPARATE cell per size: mutating one cell would retroactively resize the
            # fills already placed from it.
            fcell = _new_fill_cell(f"FILL_{spec['name']}_{tag}{si}")
            fcell.shapes(fill_lidx).insert(pya.Box(0, 0, cur_fwd, cur_fwd))
            fcbox = pya.Box(0, 0, cur_fwd, cur_fwd)
            for _pass in range(max_passes):
                fill_r = _fill_now()
                # Non-separate: `fill_r` IS the re-read layer, so it already
                # carries the fill this loop placed. Reading `drawn` here made
                # the convergence test blind to its own progress.
                metal = (drawn + fill_r).merged() if separate else fill_r
                fill_zone = pya.Region()
                worst = 1.0
                for wb in _windows(bbox, wd):
                    a = wb.area()
                    if a <= 0:
                        continue
                    d = (metal & pya.Region(wb)).area() / float(a)
                    worst = min(worst, d)
                    if d < target:
                        fill_zone.insert(wb)
                if fill_zone.is_empty() or worst >= target:
                    reached = True
                    break
                fill_zone.merge()
                # Keep out of ALREADY-PLACED fill too, not just circuit metal:
                # in the shared-datatype case `fill_r` now includes it.
                blocked = drawn_block + fill_r.sized(sp)
                fillable = fill_zone - blocked
                if fillable.is_empty():
                    break                               # this size cannot fit -> smaller
                zone_area = float(fill_zone.area())
                frac_fillable = fillable.area() / zone_area if zone_area > 0 else 0.0
                deficit = max(target - worst, 0.0)
                headroom = 1.35
                if deficit > 0 and frac_fillable > 0:
                    p_um = cur_w_um * math.sqrt(frac_fillable / (deficit * headroom))
                else:
                    p_um = cur_w_um + space
                p = max(_snap_up(int(round(p_um / dbu))), min_pitch)
                used.append(round(p * dbu, 4))
                n_before = sum(1 for _ in top.begin_shapes_rec(fill_lidx))
                fillable.fill(top, fcell.cell_index(), fcbox,
                              pya.Vector(p, 0), pya.Vector(0, p),
                              pya.Point(_snap_near(p * phase[0] // phase_divisions),
                                        _snap_near(p * phase[1] // phase_divisions)),
                              None, pya.Vector(sp, sp))
                if sum(1 for _ in top.begin_shapes_rec(fill_lidx)) == n_before:
                    break                               # size saturated -> go smaller
        return used

    def _run_conformal(tag):
        """Fill the legal ROOM itself, not squares inside it.

        Every lattice pass lays SQUARES on a grid, so room is only used where a
        whole square fits and each square pays a `space` halo on all four
        sides. MEASURED on a gf180mcuD 413x413um die (subservient r33): metal2
        had 0.2438 of the die legally free for dummy metal (ceiling 0.3388
        against a 0.30 floor), yet six lattice families plus three half-pitch
        and twelve quarter-pitch phases all stopped at 0.2366 (0.58 of the
        room); tiling only the rim the lattice left added 0.004. So the room is
        tiled directly: (die - circuit metal grown by `space_to_metal` -
        keep-outs - existing fill grown by `space`), cut by `space`-wide lanes
        at a pitch of the widest square this engine already places, then
        OPENED by the ladder's own smallest square so no piece is narrower than
        a square the lattice would have used. Spacing holds by construction:
        to circuit metal and keep-outs through `drawn_block`, to prior fill
        through `fill.sized(space)`, between tiles through the lanes. All
        coordinates are integer dbu on the manufacturing grid.
        """
        before_c = _measure().area() / float(bbox.area())
        tile = conformal_tile(int(round(float(width) / dbu)), top_fwd, grid_dbu)
        pitch_c = snap_up(tile + sp, grid_dbu)
        half = max(snap_up(int(math.ceil(floor_fwd / 2.0)), grid_dbu), grid_dbu)
        room = (pya.Region(bbox) - drawn_block - _fill_now().sized(sp)).merged()
        lanes = pya.Region()
        for _l, _b, _r, _t in conformal_lanes(
                (bbox.left, bbox.bottom, bbox.right, bbox.top),
                tile, sp, pitch_c):
            lanes.insert(pya.Box(_l, _b, _r, _t))
        pieces = (room - lanes.merged()).merged().sized(-half).sized(half)
        pieces.merge()
        # OPENING IS NOT SPACING. Removing a neck narrower than the smallest
        # square splits one piece into two separated by the neck's LENGTH, and
        # a concave inlet of the room survives as a notch. MEASURED on the r33
        # layout with the PDK's own sign-off deck: the density rules closed and
        # 15 dummy-to-dummy space violations (11 on metal2, 4 on metal3) at
        # 0.46um against 0.98um appeared. So spacing is checked with the same
        # euclidean space check the deck uses, the offending geometry is cut
        # back by `space` and re-opened, and whatever still violates after a
        # bounded number of rounds is dropped whole — a piece is never kept on
        # the hope that it is legal.
        repair_rounds = 0
        for repair_rounds in range(1, 5):
            viol = pieces.space_check(sp) + pieces.width_check(2 * half)
            if viol.is_empty():
                repair_rounds -= 1
                break
            # The cut is the violation's BOUNDING BOX grown by `space` and
            # snapped outward to the grid: an edge pair's own polygon is a
            # skewed quadrilateral, and subtracting it was MEASURED to leave
            # acute and off-grid vertices (40 ACUTE, 77 OFFGRID on the same
            # layout) — trading one rule for two.
            cut = pya.Region()
            for ep in viol.each():
                b = ep.bbox()
                cut.insert(pya.Box(*conformal_repair_cut(
                    (b.left, b.bottom, b.right, b.top), sp, grid_dbu)))
            pieces = (pieces - cut).merged().sized(-half).sized(half)
            pieces.merge()
        viol = pieces.space_check(sp) + pieces.width_check(2 * half)
        dropped_pieces = 0
        if not viol.is_empty():
            bad = pieces.interacting(viol.polygons(1))
            dropped_pieces = bad.count()
            pieces = (pieces - bad).merged()
        n_pieces = pieces.count()
        if n_pieces:
            ccell = _new_fill_cell(f"FILL_{spec['name']}_conformal_{tag}")
            ccell.shapes(fill_lidx).insert(pieces)
            top.insert(pya.CellInstArray(ccell.cell_index(), pya.Trans()))
        return {"tile_um": round(tile * dbu, 4), "lane_um": round(sp * dbu, 4),
                "min_width_um": round(2 * half * dbu, 4), "pieces": n_pieces,
                "spacing_repair_rounds": repair_rounds,
                "pieces_dropped_for_spacing": dropped_pieces,
                "density_before": round(before_c, 4),
                "density_after": round(_measure().area() / float(bbox.area()), 4)}

    def _drop_own_fill():
        """Delete only cells allocated by this invocation on this layer."""
        for index in owned_cells:
            ly.delete_cell(index)
        owned_cells.clear()

    # === WHAT ROOM DOES THIS LAYER ACTUALLY HAVE? (vibe-ic#2135) ==============
    # Measured BEFORE any fill decision, on the same basis the density rule
    # uses: the die MINUS circuit metal grown by the deck's dummy-to-circuit
    # clearance MINUS the declared keep-outs. `ceiling_any_fill` is a hard
    # UPPER bound — every legal square micron turned solid — so a floor above
    # it cannot be reached by any dummy fill whatsoever, only by the drawn
    # metal. Reported either way, so a reader never has to infer it.
    free = pya.Region(bbox) - drawn_block
    free.merge()
    free_frac = free.area() / float(bbox.area())
    drawn_frac0 = drawn.area() / float(bbox.area())
    ceiling_any = drawn_frac0 + free_frac
    floor = spec.get("_floor")

    initial_fill = _fill_now()
    pitches = _run_ladder(ladder, "")
    initial_density = _measure().area() / float(bbox.area())
    families = [{"top_width_um": round(top_fwd * dbu, 4),
                 "density": round(initial_density, 4)}]

    # === THE LATTICE IS DERIVED FROM THE DECK AND THE ROOM, NOT FROM AN AIM ===
    # The config's `width` targets a fixed open-area packing. When that is not
    # enough for THIS layer's floor, widen the top of the ladder towards the
    # width the deck's own dummy-to-dummy space and the measured room say the
    # layer needs (see `lattice_width_for_floor`), and keep whichever family
    # measures best. Only layers still under the FOUNDRY floor pay for this,
    # and only when the fill is on its own datatype (on a shared datatype this
    # program cannot tell its fill from the design's metal, so it must not
    # delete anything).
    _need_um = lattice_width_for_floor(space, drawn_frac0, free_frac, floor)
    if (floor is not None and separate and _need_um
            and initial_density < float(floor)):
        best_d, best_top, best_pitches = initial_density, top_fwd, pitches
        best_added = _fill_now() - initial_fill
        # `_need_um` is what an OPEN field would need; a fragmented free region
        # needs more, and how much more is not predictable from the deck — so
        # the candidates are a geometric widening of the configured square, and
        # the one that MEASURES best is kept. Widening can only be tried, never
        # assumed: on the layer this was measured on the widest candidate
        # scored BELOW a middle one, because squares that no longer fit the
        # free blobs place nothing.
        cands = [float(width) * k for k in (2.0, 4.0, 8.0, 16.0)]
        if _need_um > float(width):
            cands.append(_need_um)
        cands = sorted({round(c, 4) for c in cands})[:6]
        for cw_um in cands:
            _drop_own_fill()
            _tf = max(_snap_near(int(round(cw_um / dbu))), grid_dbu)
            _pi = _run_ladder(_ladder_for(_tf), "")
            _d = _measure().area() / float(bbox.area())
            families.append({"top_width_um": round(_tf * dbu, 4),
                             "density": round(_d, 4)})
            if _d > best_d:
                best_d, best_top, best_pitches = _d, _tf, _pi
                best_added = _fill_now() - initial_fill
        # The ROOM tiled directly competes as one more family: it pays one
        # `space` lane per tile instead of a halo around every square.
        _drop_own_fill()
        _ci = _run_conformal("family")
        _d = _measure().area() / float(bbox.area())
        families.append({"conformal_tile_um": _ci["tile_um"],
                         "density": round(_d, 4), "conformal": _ci})
        if _d > best_d:
            best_d, best_top, best_pitches = _d, top_fwd, []
            best_added = _fill_now() - initial_fill
        # Restore the actual winning geometry, not a recipe identified only
        # by width. The first winner can include inherited fill that no width
        # can reconstruct; rounded report densities must not rank candidates.
        _drop_own_fill()
        if not best_added.is_empty():
            winner = _new_fill_cell(f"FILL_{spec['name']}_winner")
            winner.shapes(fill_lidx).insert(best_added)
            top.insert(pya.CellInstArray(winner.cell_index(), pya.Trans()))
        top_fwd, pitches = best_top, best_pitches

    # A zero-insertion pass only proves that ONE lattice phase is saturated,
    # not that a square of this size cannot fit. All families above anchor at
    # (0, 0), so widening the squares cannot discover legal residual channels
    # between those anchors. Try the other half-pitch phases only for a layer
    # still below its declared floor. Geometry is additive: every pass re-reads
    # the actual fill and subtracts the same spacing/keep-out regions. Offsets
    # are manufacturing-grid snapped, never arbitrary continuous translations.
    phase_trials = []
    if (floor is not None and ceiling_any > float(floor)
            and min(_measure().area() / float(bbox.area()),
                    _worst_window_density(_measure(), bbox, wd)) < float(floor)):
        for index, phase in enumerate(((1, 0), (0, 1), (1, 1))):
            pitches.extend(_run_ladder(_ladder_for(top_fwd),
                                       f"phase{index}_", phase))
            measured = _measure()
            achieved = min(measured.area() / float(bbox.area()),
                           _worst_window_density(measured, bbox, wd))
            phase_trials.append({"half_pitch_offset": list(phase),
                                 "density": round(achieved, 4)})
            if achieved >= float(floor):
                break

    # Half-pitch samples can still miss channels that fit the smallest legal
    # ladder square. Refine that SAME square's origin grid once, not its size
    # or spacing. Cell-centre phases precede edge phases, and every trial uses
    # the residual left by earlier trials. This is bounded to the twelve new
    # quarter-grid phases; origins already tried at half pitch are excluded.
    quarter_trials = []
    if (floor is not None and ceiling_any > float(floor)
            and min(_measure().area() / float(bbox.area()),
                    _worst_window_density(_measure(), bbox, wd)) < float(floor)):
        quarter_phases = [(x, y) for x in (1, 3) for y in (1, 3)]
        quarter_phases += [(x, y) for x in range(4) for y in range(4)
                           if (x % 2) != (y % 2)]
        for index, phase in enumerate(quarter_phases):
            pitches.extend(_run_ladder([floor_fwd], f"quarter{index}_",
                                       phase, phase_divisions=4))
            measured = _measure()
            achieved = min(measured.area() / float(bbox.area()),
                           _worst_window_density(measured, bbox, wd))
            quarter_trials.append({"quarter_pitch_offset": list(phase),
                                   "density": round(achieved, 4)})
            if achieved >= float(floor):
                break

    # === CONFORMAL RESIDUAL ================================================
    # Whatever legal room the winning family and the phase trials left is
    # tiled once more (see `_run_conformal`); cheap, and additive only.
    conformal = None
    if (floor is not None and separate and ceiling_any > float(floor)
            and min(_measure().area() / float(bbox.area()),
                    _worst_window_density(_measure(), bbox, wd)) < float(floor)):
        conformal = _run_conformal("residual")

    metal_after = _measure()
    d_after = metal_after.area() / float(bbox.area())
    worst_after = _worst_window_density(metal_after, bbox, wd)
    # Shared-datatype fill is not separable by layer, but it IS countable as a
    # difference against the pre-fill census — so this reports a number rather
    # than `null`, which read as "not measured" for the case that needs it most.
    fill_shapes = (sum(1 for _ in top.begin_shapes_rec(fill_lidx)) if separate
                   else sum(1 for _ in top.begin_shapes_rec(lidx)) - n_drawn0)
    return {
        "name": spec["name"],
        "target": target, "max": maxd,
        "density_before": round(d_before, 4), "density_after": d_after,
        "worst_window_before": round(worst_before, 4),
        "worst_window_after": worst_after,
        "reached": bool(worst_after >= target - 1e-9),
        "over_max": bool(d_after > maxd + 1e-9),
        "passes": len(pitches), "pitch_um": pitches,
        "fill_datatype": fdt, "fill_shapes": fill_shapes,
        "space_um": space, "space_to_metal_um": space_m,
        "top_width_um": round(top_fwd * dbu, 4),
        "min_width_um": round(floor_fwd * dbu, 4),
        "fill_sizes": len(_ladder_for(top_fwd)),
        # === CAPACITY, MEASURED, ALWAYS REPORTED (vibe-ic#2135) ==============
        # `free_frac` is the share of the measurement area where dummy metal
        # may legally exist under the deck's own dummy-to-circuit clearance and
        # the declared keep-outs; `ceiling_any_fill` is drawn + all of it, i.e.
        # the hard upper bound for ANY dummy fill on this layout. A reader who
        # sees `reached: false` can now tell "the fill under-packed" from "no
        # legal fill could have reached it" without a second tool.
        "free_frac": round(free_frac, 6),
        "space_to_metal_um_applied": round(spm * dbu, 4),
        "ceiling_any_fill": round(ceiling_any, 6),
        "floor": floor,
        "lattice_width_needed_um": (round(_need_um, 4)
                                    if _need_um not in (None, 0.0) else _need_um),
        "families_tried": families,
        "residual_phase_trials": phase_trials,
        "residual_quarter_phase_trials": quarter_trials,
        "conformal_residual": conformal,
        "below_floor": (None if floor is None
                        else bool(min(d_after, worst_after) < float(floor) - 1e-9)),
        "floor_unreachable_by_any_fill": (None if floor is None
                                          else bool(ceiling_any < float(floor))),
    }


def run(gds, cfg, out_gds, cell_name=None):
    pya = _load_pya()
    ly = pya.Layout()
    ly.read(gds)
    input_cell_ids = {cell.cell_index() for cell in ly.each_cell()}
    top = ly.cell(cell_name) if cell_name else ly.top_cell()
    if top is None:
        return {"verdict": "ERROR", "error": f"top cell not found: {cell_name}"}

    max_passes = int(cfg.get("max_passes", 8))
    fill_dt = cfg.get("fill_datatype")
    mfg_grid_um = cfg.get("mfg_grid_um")
    grid_dbu = max(int(round(float(mfg_grid_um) / ly.dbu)), 1) if mfg_grid_um else 1

    bbox = None
    bl = cfg.get("boundary_layer")
    if bl is not None:
        br = pya.Region(top.begin_shapes_rec(_li(ly, bl)))
        if not br.is_empty():
            bbox = br.bbox()
    if bbox is None:
        bbox = top.bbox()

    wu = cfg.get("window_um", None)
    wd = None if wu in (None, 0, 0.0) else int(round(float(wu) / ly.dbu))

    # === KEEP-OUT — the region the fill may not enter =======================
    # This engine had none. It tiled every window of the measurement bbox that
    # was under target, keeping out only of CIRCUIT metal on the same layer. On
    # a bare die that is right. On a FINISHED die it is not: the seal ring is
    # drawn at the die edge, it is not circuit metal, and its rules are about
    # the ring's own structure — a dummy square dropped beside it violates them
    # even though it clears every ordinary spacing rule. MEASURED on this
    # design's sealed die: sign-off DRC 1177 -> 18686 with the fill on.
    #
    # The PDK's own `fill_all.rb` solves the same problem by subtracting a
    # fixed scribe ring. Two declared forms are supported here, and BOTH are
    # data — the engine still contains no geometry of its own:
    #
    #   keepout_layers: [[layer, datatype, margin_um], ...]
    #       Subtract the geometry ON a declared layer, grown by margin_um. The
    #       exact form when the PDK ships a marker for the band (the guard-ring
    #       marker the operator's size check already requires to be non-empty),
    #       because it follows the ring the generator actually drew instead of
    #       assuming where it went.
    #
    #   keepout_edge_um: <float>
    #       Subtract a band of this width inside the measurement bbox — the
    #       `fill_all.rb` form, for a PDK that ships no marker.
    #
    #   keepout_boxes_um: [[x1, y1, x2, y2], ...]
    #       Placed pad/macro instance footprints, already grown by the PDK's
    #       dummy-to-circuit spacing.  OpenDB supplies these boxes; they are
    #       not reconstructed from DEF text or inferred from a die-edge band.
    #
    # The measurement bbox is NOT changed by either. The foundry's density rule
    # measures over the whole die, so shrinking the denominator to make the
    # numbers look better would be exactly the kind of dishonesty this file's
    # docstring already refuses elsewhere. A keep-out therefore makes the
    # reported density HARDER to reach, and an unreachable target stays
    # visible as `reached: false`.
    keepout = pya.Region()
    keepout_note = []
    for ko in (cfg.get("keepout_layers") or []):
        try:
            kl, kdt = int(ko[0]), int(ko[1])
            kmargin = float(ko[2]) if len(ko) > 2 else 0.0
        except Exception:
            continue
        kr = pya.Region(top.begin_shapes_rec(_li(ly, [kl, kdt]))).merged()
        if kr.is_empty():
            keepout_note.append(f"{kl}/{kdt}:EMPTY")
            continue
        if kmargin > 0:
            kr = kr.sized(int(round(kmargin / ly.dbu)))
        keepout += kr
        keepout_note.append(f"{kl}/{kdt}+{kmargin}um")
    edge = cfg.get("keepout_edge_um")
    if edge:
        e = int(round(float(edge) / ly.dbu))
        inner = pya.Box(bbox.left + e, bbox.bottom + e,
                        bbox.right - e, bbox.top - e)
        if inner.width() > 0 and inner.height() > 0:
            keepout += (pya.Region(bbox) - pya.Region(inner))
            keepout_note.append(f"edge:{edge}um")
        else:
            keepout_note.append(f"edge:{edge}um:DEGENERATE")
    boxes = cfg.get("keepout_boxes_um") or []
    if not isinstance(boxes, list):
        raise ValueError("keepout_boxes_um must be a list")
    for box in boxes:
        if (not isinstance(box, list) or len(box) != 4 or
                any(not isinstance(v, (int, float)) or isinstance(v, bool) or
                    not math.isfinite(v) for v in box) or
                box[0] >= box[2] or box[1] >= box[3]):
            raise ValueError(f"invalid protected-instance keepout box: {box!r}")
        # Round OUTWARD so the GDS grid cannot shave off the declared spacing.
        x1, y1 = (math.floor(box[i] / ly.dbu) for i in (0, 1))
        x2, y2 = (math.ceil(box[i] / ly.dbu) for i in (2, 3))
        keepout += pya.Region(pya.Box(x1, y1, x2, y2))
    if boxes:
        keepout_note.append(f"placed-instance-boxes:{len(boxes)}")
    keepout = keepout.merged()

    # The FOUNDRY floor the config was derived from (`metal_fill_config_gen`
    # records the deck's own coverage threshold). It is what a REFUSAL is
    # stated against — this program's own `target` is floor + headroom and is
    # not a rule. Absent -> no floor is known and nothing is refused.
    _der = cfg.get("_derivation")
    _pct = _der.get("density_floor_pct") if isinstance(_der, dict) else None
    floor = (float(_pct) / 100.0
             if isinstance(_pct, (int, float)) and not isinstance(_pct, bool)
             and 0.0 < float(_pct) < 100.0 else None)

    layers = []
    for spec in cfg["layers"]:
        spec = dict(spec)
        spec["_bbox"] = bbox
        spec["_keepout"] = keepout
        spec["_floor"] = floor
        layers.append(fill_layer(ly, top, spec, wd, max_passes, fill_dt, grid_dbu))

    # A FILL CELL THAT WAS NEVER PLACED IS A SECOND TOP CELL, AND A SECOND TOP
    # CELL STOPS SIGN-OFF DRC FROM RUNNING AT ALL.
    #
    # `fill_layer` creates one `FILL_<layer>_<size>` cell per ladder rung BEFORE
    # it knows whether that rung fits anywhere. When a rung places nothing - the
    # square is larger than any fillable channel on that layer - the cell stays
    # in the layout with zero instances, and GDS has no notion of an "unused"
    # cell: it is simply another root. gf180mcu's own sign-off deck then refuses
    # the file outright, before a single rule executes:
    #
    #   ERROR: In .../gf180mcu.drc: 'source': The layout has multiple top cells
    #          in Layout::top_cell
    #
    # MEASURED (r8, KLayout 0.30.10): a fill whose top rung did not fit on
    # metal4 left `FILL_metal4_4` and `FILL_metal4_3` in the stream with
    # `instances: 0`, and `klayout -b -r gf180mcu.drc` aborted with the error
    # above and wrote NO report. A DRC that cannot start is indistinguishable
    # from one that found nothing, so the failure mode is an ABSENT verdict,
    # not a red one.
    #
    # Prune only cells this program created, and only when they were never
    # instanced; a fill that placed something is byte-identical.
    pruned = []
    for _c in list(ly.each_cell()):
        _n = _c.name
        if _c.cell_index() in input_cell_ids or not _n.startswith("FILL_"):
            continue
        if _c.parent_cells() == 0:
            pruned.append(_n)
            ly.delete_cell(_c.cell_index())
    ly.write(out_gds)
    reached_all = all(l.get("reached", False) for l in layers if "skipped" not in l)
    # === REFUSE BY NAME (vibe-ic#2135) =======================================
    # A shortfall against the FOUNDRY floor is never left as a bare "target not
    # reached": every such layer is named here with the numbers a reader needs
    # to place the blame — what the fill achieved, how much of the die dummy
    # metal may legally occupy at all, and the deck clearance that decides it.
    # `verdict` says WHICH of the two shortfalls it is:
    #   UNREACHABLE_BY_ANY_FILL — drawn + every legal square micron is still
    #       under the floor, so no dummy fill of any shape can close it and
    #       only the DRAWN metal (a denser die, or a smaller one) can;
    #   NOT_REACHED_BY_THIS_LATTICE — legal room exists in principle and this
    #       square lattice at the deck's dummy-to-dummy space did not reach it.
    refusals = []
    for l in layers:
        if l.get("skipped") or not l.get("below_floor"):
            continue
        refusals.append({
            "layer": l.get("name"),
            "verdict": ("UNREACHABLE_BY_ANY_FILL"
                        if l.get("floor_unreachable_by_any_fill")
                        else "NOT_REACHED_BY_THIS_LATTICE"),
            "floor": l.get("floor"),
            "achieved": min(l.get("density_after"), l.get("worst_window_after")),
            "ceiling_any_fill": l.get("ceiling_any_fill"),
            "free_frac": l.get("free_frac"),
            "drawn_frac": round(float(l.get("density_before") or 0.0), 6),
            "space_to_metal_um": l.get("space_to_metal_um"),
            "space_um": l.get("space_um"),
            "top_width_um": l.get("top_width_um"),
            "lattice_width_needed_um": l.get("lattice_width_needed_um"),
            "reason": (
                f"{l.get('name')}: fill reached "
                f"{min(l.get('density_after'), l.get('worst_window_after')):.4f} "
                f"against a deck floor of {l.get('floor')}. Dummy metal may "
                f"legally occupy {float(l.get('free_frac') or 0.0):.4f} of the "
                f"measured area (the die minus circuit metal grown by the "
                f"deck's {l.get('space_to_metal_um')}um dummy-to-circuit "
                f"clearance, minus the declared keep-outs), so even a solid "
                f"legal fill tops out at {l.get('ceiling_any_fill')}"),
        })
    return {"verdict": "PASS" if reached_all else "PARTIAL",
            "floor": floor,
            "refusals": refusals,
            "gds_in": gds, "gds_out": out_gds,
            "window_um": cfg.get("window_um"), "mfg_grid_um": mfg_grid_um,
            # The keep-out is REPORTED, not just applied. A reader has to be
            # able to tell a fill that respected the seal ring from one that
            # was simply never asked to, and "the config had the key" is not
            # the same claim as "the geometry was there and was subtracted" —
            # so an EMPTY declared keep-out layer says so by name.
            "keepout": {"declared": bool(cfg.get("keepout_layers")
                                         or cfg.get("keepout_edge_um") or boxes),
                        "sources": keepout_note,
                        "area_um2": round(keepout.area() * ly.dbu * ly.dbu, 3),
                        "measurement_bbox_um": [
                            round(bbox.left * ly.dbu, 3),
                            round(bbox.bottom * ly.dbu, 3),
                            round(bbox.right * ly.dbu, 3),
                            round(bbox.top * ly.dbu, 3)]},
            "unplaced_fill_cells_pruned": pruned,
            "layers": layers}


def main():
    gds = os.environ.get("FILL_GDS")
    cfg_path = os.environ.get("FILL_CONFIG")
    out = os.environ.get("FILL_OUT")
    report = os.environ.get("FILL_REPORT")
    cell = os.environ.get("FILL_CELL") or None
    if not gds or not cfg_path or not out:
        sys.stderr.write("metal_fill: set FILL_GDS, FILL_CONFIG, FILL_OUT "
                         "(and FILL_REPORT).\n")
        return 2
    with open(cfg_path) as f:
        cfg = json.load(f)
    res = run(gds, cfg, out, cell)
    text = json.dumps(res, indent=2)
    if report:
        with open(report, "w") as f:
            f.write(text)
    print(text)
    return 0 if res["verdict"] == "PASS" else (1 if res["verdict"] == "PARTIAL" else 2)


if __name__ == "__main__":
    sys.exit(main())
