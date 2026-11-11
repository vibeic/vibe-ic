"""Repair clock fanout with OpenROAD's native per-net Resizer entry."""
from pathlib import Path

from librelane.state import DesignFormat
from librelane.steps import Step
from librelane.steps.openroad import ResizerStep


@Step.factory.register()
class ClockNetRepair(ResizerStep):
    id = "Vibeic.ClockNetRepair"
    name = "Repair clock net electrical limits"
    inputs = [DesignFormat.ODB]

    def get_script_path(self):
        return str(Path(__file__).with_suffix(".tcl"))
