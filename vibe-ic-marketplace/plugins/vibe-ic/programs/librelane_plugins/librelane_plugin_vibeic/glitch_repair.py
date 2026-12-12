"""Glitch-victim driver repair inside ``post_route_timing_repair``.

``Vibeic.GlitchVictimRepair`` reads the repair request the flow writes from the
glitch check's own violation list (``glitch_repair_loop.py``:
``work/flow/glitch_repair_request.json``, ``{"victims": {net: rank}}``) and
gives each victim's driver its rank-th stronger equivalent master
(``glitch_repair.tcl``). Without a request, or when nothing could be changed,
it keeps its input views and reports ``vibeic__glitch_repair__changed`` 0, so
the reroute and re-extraction after it are skipped. Otherwise the native
router reroutes the reopened nets and RCX re-extracts before the row's STA.
"""
from __future__ import annotations

import json
from pathlib import Path

from librelane.state import DesignFormat
from librelane.steps import Step
from librelane.steps.openroad import RCX, DetailedRouting, FillInsertion, GlobalRouting, ResizerStep

CHANGED = "vibeic__glitch_repair__changed"
REQUEST_REL = "work/flow/glitch_repair_request.json"


def _request(design_dir) -> dict:
    if not design_dir:
        return {}
    path = Path(str(design_dir)) / REQUEST_REL
    return json.loads(path.read_text()) if path.is_file() else {}


def requested_victims(design_dir) -> dict:
    """{net: rank} of the flow's current request; empty without one."""
    return {str(net): int(rank) for net, rank in (_request(design_dir).get("victims") or {}).items()
            if int(rank) > 0}


def tcl_pairs(victims: dict) -> str:
    """A Tcl list of net/rank pairs; each name braced so escapes reach findNet verbatim."""
    return " ".join(f"{{{net}}} {rank}" for net, rank in sorted(victims.items()))


def tcl_inputs(victims: dict, edits: list) -> dict:
    """The two ordered lists passed to the native repair."""
    return {"VIBEIC_GVR_VICTIMS": tcl_pairs(victims),
            "VIBEIC_GVR_EDITS": " ".join(
                f"{edit['method']} {{{edit['target']}}} {int(edit['attempt'])}" for edit in edits)}


@Step.factory.register()
class GlitchVictimRepair(ResizerStep):
    id = "Vibeic.GlitchVictimRepair"
    name = "Strengthen the drivers of glitch-noise victims"
    inputs = [DesignFormat.ODB]

    def get_script_path(self):
        return str(Path(__file__).with_suffix(".tcl"))

    def run(self, state_in, **kwargs):
        design_dir = self.config.get("DESIGN_DIR")
        victims = requested_victims(design_dir)
        edits = _request(design_dir).get("edits") or []
        if not victims and not edits:
            return {}, {CHANGED: 0}
        kwargs, env = self.extract_env(kwargs)
        env.update(tcl_inputs(victims, edits))
        env["VIBEIC_GVR_CHANGE_METRIC"] = CHANGED
        views, metrics = super().run(state_in, env=env, **kwargs)
        if metrics.get(CHANGED) == 0:
            return {}, {key: value for key, value in metrics.items()
                        if key.startswith("vibeic__glitch_repair__")}
        return views, metrics


@Step.factory.register()
class GlobalRoutingAfterGlitchRepair(GlobalRouting):
    id = "Vibeic.GlobalRoutingAfterGlitchRepair"
    name = "Global routing of the nets the glitch repair reopened"


@Step.factory.register()
class DetailedRoutingAfterGlitchRepair(DetailedRouting):
    id = "Vibeic.DetailedRoutingAfterGlitchRepair"
    name = "Detailed routing of the nets the glitch repair reopened"


@Step.factory.register()
class FillInsertionAfterGlitchRepair(FillInsertion):
    id = "Vibeic.FillInsertionAfterGlitchRepair"
    name = "Fill insertion after glitch repair"


@Step.factory.register()
class RCXAfterGlitchRepair(RCX):
    id = "Vibeic.RCXAfterGlitchRepair"
    name = "Extract parasitics after glitch repair"
