"""Repair clock fanout with OpenROAD's native per-net Resizer entry."""
from decimal import Decimal
from pathlib import Path

from librelane.config import Variable
from librelane.state import DesignFormat
from librelane.steps import Step
from librelane.steps.openroad import ResizerStep


@Step.factory.register()
class ClockNetRepair(ResizerStep):
    id = "Vibeic.ClockNetRepair"
    name = "Repair clock net electrical limits"
    inputs = [DesignFormat.ODB]
    config_vars = ResizerStep.config_vars + [
        Variable(
            "GRT_DESIGN_REPAIR_MAX_SLEW_PCT",
            Decimal,
            "Share of the slew limit kept in reserve on a clock net. The clock "
            "net is repaired on placement parasitics and later routed; the stock "
            "post-global-route repair keeps the same share on every other net.",
            default=10,
            units="%",
        ),
        Variable(
            "GRT_DESIGN_REPAIR_MAX_CAP_PCT",
            Decimal,
            "Share of the capacitance limit kept in reserve on a clock net, for "
            "the same reason as the slew share.",
            default=10,
            units="%",
        ),
    ]

    def get_script_path(self):
        return str(Path(__file__).with_suffix(".tcl"))
