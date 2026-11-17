"""Post-route redundant vias on the routed database (tapeout plan P1.9).

``Vibeic.RedundantVias`` offers every single-cut via of a signal net the PDK's
own two-cut tech vias between the same layers and keeps a swap only when the
detailed router's checker reports nothing new (``redundant_vias.tcl``). It is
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

from librelane.config import Variable
from librelane.steps import Step
from librelane.steps.openroad import RCX, OpenROADStep

__all__ = ["RedundantVias", "RCXAfterRedundantVias", "read_report"]

CHANGED = "vibeic__redundant_vias__changed"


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
    name = "Redundant vias (router-checked swaps to the PDK's two-cut vias)"

    config_vars = OpenROADStep.config_vars + [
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
        report = os.path.join(self.step_dir, "redundant_vias.txt")
        env["VIBEIC_RV_REPORT"] = report
        env["VIBEIC_RV_MODE"] = "insert"
        env["VIBEIC_RV_ROUNDS"] = str(self.config["VIBEIC_REDUNDANT_VIAS_ROUNDS"])
        views, metrics = super().run(state_in, env=env, **kwargs)
        record = read_report(report)
        metrics = dict(metrics)
        metrics[CHANGED] = int(record.get("kept", 0) > 0)
        if not metrics[CHANGED]:
            return {}, metrics
        return views, metrics


@Step.factory.register()
class RCXAfterRedundantVias(RCX):
    id = "Vibeic.RCXAfterRedundantVias"
    name = "Extract parasitics after redundant vias"
