"""Glitch-victim driver repair inside ``post_route_timing_repair``.

``Vibeic.GlitchVictimRepair`` reads the repair request the flow writes from the
glitch check's own violation list (``glitch_repair_loop.py``:
``work/flow/glitch_repair_request.json``, ``{"victims": {net: rank}}``) and
gives each victim's driver its rank-th stronger equivalent master
(``glitch_repair.tcl``). Without a request, or when nothing could be changed,
it keeps its input views and reports ``vibeic__glitch_repair__changed`` 0, so
the reroute and re-extraction after it are skipped. Otherwise the native
router reroutes the reopened nets and RCX re-extracts before the row's STA.

Global routing gives up a net's spacing rule where it has no room (GRT-0273) and
routes the net at the default spacing, but the rule stays on the net and the
detailed router would enforce it. The global-routing step reports those nets
(``vibeic__glitch_repair__spacing_dropped``) and the detailed-routing step takes
the repair's own rule off them first, so both routers route the same request.

A request with ``"keep_route": true`` starts from a route that already closed timing and
earlier repairs: the row skips ``Vibeic.PostRouteSizing``, and only the nets the new edits
touch are routed again.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from librelane.state import DesignFormat
from librelane.steps import Step, StepError
from librelane.steps.openroad import RCX, DetailedRouting, FillInsertion, GlobalRouting, ResizerStep

CHANGED = "vibeic__glitch_repair__changed"
REQUEST_REL = "work/flow/glitch_repair_request.json"
SPACING_DROPPED = "vibeic__glitch_repair__spacing_dropped"
SPACING_DROPPED_COUNT = "vibeic__glitch_repair__spacing_dropped__count"


def _request(design_dir) -> dict:
    if not design_dir:
        return {}
    path = Path(str(design_dir)) / REQUEST_REL
    return json.loads(path.read_text()) if path.is_file() else {}


def requested_victims(design_dir) -> dict:
    """{net: rank} of the flow's current request; empty without one."""
    return _victims(_request(design_dir))


def keeps_route(design_dir) -> bool:
    """Whether the request edits an already repaired route: timing sizing would then drop every wire of it."""
    return _request(design_dir).get("keep_route") is True


def avoid_windows(request: dict) -> str:
    """The request's crowded windows as one Tcl list of x1 y1 x2 y2 in um."""
    return " ".join(str(float(value)) for window in request.get("avoid") or [] for value in window)


def _victims(request):
    return {str(net): int(rank) for net, rank in (request.get("victims") or {}).items()
            if int(rank) > 0}


def tcl_pairs(victims: dict) -> str:
    """A Tcl list of net/rank pairs; each name braced so escapes reach findNet verbatim."""
    return " ".join(f"{{{net}}} {rank}" for net, rank in sorted(victims.items()))


def dropped_spacing(log: str, edits) -> list:
    """The nets this request spaced whose rule global routing says it disabled, as OpenDB names them."""
    if re.search(r"GRT-0273\] message limit", log):
        raise StepError("GRT-0273 reached its message limit: the nets without their spacing rule are not all named")
    spaced = {edit["target"].replace("\\", "") for edit in edits if edit["method"] == "spacing"}
    names = re.findall(r"GRT-0273\] Disabled NDR \(to reduce congestion\) for net: (\S+)", log)
    return sorted({name for name in names if name.replace("\\", "") in spaced})


def without_dropped_rules(stock: str, dropped) -> str:
    """The stock detailed-routing script with the repair's rule taken off the `dropped` nets."""
    clear = "read_current_odb\nforeach name {" + " ".join(f"{{{name}}}" for name in dropped) + """} {
    set net [$::block findNet $name]
    set rule [$net getNonDefaultRule]
    if {$rule ne "NULL" && [string match vic_glitch_spacing_* [$rule getName]]} {
        $net setNonDefaultRule NULL
        puts "GVR: GVR_SPACING_DROPPED net=$name: no room in global routing"
    }
}
"""
    text, count = re.subn(r"(?m)^read_current_odb$", lambda _: clear, stock)
    if count != 1:
        raise StepError(f"drt.tcl reads the database {count} times; the dropped spacing rules cannot be cleared")
    return text


@Step.factory.register()
class GlitchVictimRepair(ResizerStep):
    id = "Vibeic.GlitchVictimRepair"
    name = "Strengthen the drivers of glitch-noise victims"
    inputs = [DesignFormat.ODB]

    def get_script_path(self):
        return str(Path(__file__).with_suffix(".tcl"))

    def run(self, state_in, **kwargs):
        design_dir = self.config.get("DESIGN_DIR")
        request = _request(design_dir)
        victims = _victims(request)
        edits = request.get("edits") or []
        if not victims and not edits:
            return {}, {CHANGED: 0}
        kwargs, env = self.extract_env(kwargs)
        env["VIBEIC_GVR_VICTIMS"] = tcl_pairs(victims)
        env["VIBEIC_GVR_EDITS"] = " ".join(
            f"{edit['method']} {{{edit['target']}}} {int(edit['attempt'])}" for edit in edits
        )
        # Windows [x1, y1, x2, y2] in um, already full of wires, that no new buffer may sit in.
        env["VIBEIC_GVR_AVOID"] = avoid_windows(request)
        env["VIBEIC_GVR_CHANGE_METRIC"] = CHANGED
        views, metrics = super().run(state_in, env=env, **kwargs)
        # Keep the ranks and the ordered edits actually tried, refusals included, for a rebuild
        # from the original route: it refuses the same ones again, and each counts as tried.
        previous = request.pop("applied", None)
        if metrics.get(CHANGED) in (0, 1) and metrics.get("vibeic__glitch_repair__edit_errors") == 0:
            request["applied"] = {"victims": victims, "edits": edits}
        if previous != request.get("applied"):
            from flow_engine import write_json
            write_json(Path(str(design_dir)) / REQUEST_REL, request)
        if metrics.get(CHANGED) == 0:
            return {}, {key: value for key, value in metrics.items()
                        if key.startswith("vibeic__glitch_repair__")}
        return views, metrics


class GlobalRoutingAroundWindows(GlobalRouting):
    """Global routing of reopened nets, closed to them in the request's crowded windows.

    Most of them only pass through such a window. A net that ends inside still enters, which the
    router counts as congestion; the detailed router's DRC decides.
    """

    windows = ""

    def get_script_path(self):
        return str(Path(__file__).with_name("glitch_repair_grt.tcl")) if self.windows else super().get_script_path()

    def run(self, state_in, **kwargs):
        self.windows = avoid_windows(_request(self.config.get("DESIGN_DIR")))
        if self.windows:
            kwargs, env = self.extract_env(kwargs)
            kwargs["env"] = {**env, "VIBEIC_GVR_AVOID": self.windows}
        return super().run(state_in, **kwargs)


@Step.factory.register()
class GlobalRoutingAfterGlitchRepair(GlobalRoutingAroundWindows):
    id = "Vibeic.GlobalRoutingAfterGlitchRepair"
    name = "Global routing of the nets the glitch repair reopened"

    def run(self, state_in, **kwargs):
        views, metrics = super().run(state_in, **kwargs)
        dropped = dropped_spacing(Path(self.get_log_path()).read_text(errors="replace"),
                                  _request(self.config.get("DESIGN_DIR")).get("edits") or [])
        return views, {**metrics, SPACING_DROPPED: dropped, SPACING_DROPPED_COUNT: len(dropped)}


def hotspot(drc: str) -> str:
    """Where the violations of a route crowd: its fullest 50 um tile. A note for the next request, never a verdict."""
    tiles = Counter()
    for box in re.findall(r"(?m)^\s*bbox = \(([^,]+), ([^)]+)\)", drc):
        tiles[tuple(int(float(value) // 50) * 50 for value in box)] += 1
    if not tiles:
        return ""
    (x, y), count = tiles.most_common(1)[0]
    return f"GVR: {count} of {sum(tiles.values())} violations lie in the window [{x}, {y}, {x + 50}, {y + 50}] um"


@Step.factory.register()
class DetailedRoutingAfterGlitchRepair(DetailedRouting):
    id = "Vibeic.DetailedRoutingAfterGlitchRepair"
    name = "Detailed routing of the nets the glitch repair reopened"
    dropped = ()

    def run(self, state_in, **kwargs):
        self.dropped = state_in.metrics.get(SPACING_DROPPED) or []
        try:
            return super().run(state_in, **kwargs)
        finally:
            for report in Path(self.step_dir).glob("*.drc"):
                if note := hotspot(report.read_text(errors="replace")):
                    print(note, flush=True)

    def get_script_path(self):
        stock = super().get_script_path()
        if not self.dropped:
            return stock
        script = Path(self.step_dir) / "drt_without_dropped_spacing.tcl"
        script.write_text(without_dropped_rules(Path(stock).read_text(), self.dropped))
        return str(script)


@Step.factory.register()
class FillInsertionAfterGlitchRepair(FillInsertion):
    id = "Vibeic.FillInsertionAfterGlitchRepair"
    name = "Fill insertion after glitch repair"


@Step.factory.register()
class RCXAfterGlitchRepair(RCX):
    id = "Vibeic.RCXAfterGlitchRepair"
    name = "Extract parasitics after glitch repair"
