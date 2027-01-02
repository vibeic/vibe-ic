"""Routed-parasitic sizing followed by the flow's ordinary native routing steps."""
from decimal import Decimal
from pathlib import Path
from typing import Optional

from librelane.config import Variable
from librelane.state import DesignFormat
from librelane.steps import Step, StepException
from librelane.steps.openroad import (
    RCX, DetailedRouting, FillInsertion, ResizerStep,
)

from .glitch_repair import GlobalRoutingAroundWindows, keeps_route
from .postroute_repair import PostRouteRepair


@Step.factory.register()
class RCXBeforeRepair(RCX):
    id = "Vibeic.RCXBeforeRepair"
    name = "Extract parasitics before routed sizing"


_SIZING_VARS = {
    "VIBEIC_PRR_SETUP_MARGIN", "VIBEIC_PRR_HOLD_MARGIN",
    "VIBEIC_PRR_SETUP_MAX_BUFFER_PCT", "VIBEIC_PRR_HOLD_MAX_BUFFER_PCT",
    "VIBEIC_PRR_SETUP_REPAIR_TNS_PCT", "VIBEIC_PRR_SETUP_SEQUENCE",
    "VIBEIC_PRR_MAX_WIRE_LENGTH", "VIBEIC_PRR_SLEW_MARGIN_PCT",
    "VIBEIC_PRR_CAP_MARGIN_PCT",
}


@Step.factory.register()
class PostRouteSizing(ResizerStep):
    id = "Vibeic.PostRouteSizing"
    name = "Repair timing on routed parasitics"
    inputs = [DesignFormat.ODB, DesignFormat.SPEF]
    config_vars = ResizerStep.config_vars + [
        var for var in PostRouteRepair.config_vars if var.name in _SIZING_VARS
    ] + [
        Variable(
            "GRT_DESIGN_REPAIR_MAX_CAP_PCT",
            Decimal,
            "Share of the capacitance limit the closing design-rule pass keeps "
            "in reserve. It measures the final route before the dummy metal "
            "fill, which adds capacitance after it; the stock post-global-route "
            "repair keeps the same share on every net.",
            default=10,
            units="%",
        ),
        Variable(
            "VIBEIC_PRR_BOUNDED_DRIVE_STRENGTH", bool,
            "When the routed SPEF still shows max slew after repair_design, try "
            "the smallest legal functionally-equivalent linked-Liberty master "
            "that measurably improves the violating net. OpenROAD does not "
            "resize drivers on detailed-routing parasitics.",
            default=True,
        ),
        Variable(
            "VIBEIC_PRR_RECOVER_POWER_PCT", Optional[Decimal],
            "Native repair_timing -recover_power percentage, called separately "
            "before ordinary setup/hold repair. Unset disables recovery; native "
            "zero still attempts at least one endpoint.",
            units="%",
        ),
        Variable(
            "VIBEIC_PRR_MAX_UTIL_PCT", Optional[Decimal],
            "Native repair_timing -max_utilization for each recovery/setup/hold call.",
            units="%",
        ),
        Variable(
            "VIBEIC_PRR_LIMIT_SIZING_AREA", Optional[Decimal],
            "Native set_opt_config candidate/current cell-area ratio. "
            "Unset inherits the native setting.",
        ),
        Variable(
            "VIBEIC_PRR_LIMIT_SIZING_LEAKAGE", Optional[Decimal],
            "Native set_opt_config candidate/current cell-leakage ratio. "
            "Unset inherits the native setting.",
        ),
    ]

    def get_script_path(self):
        return str(Path(__file__).with_suffix(".tcl"))

    change_metric = "vibeic__postroute__changed"
    design_rules_only = False

    def run(self, state_in, **kwargs):
        keep = keeps_route(self.config.get("DESIGN_DIR"))
        if not self.design_rules_only and keep:
            return {}, {self.change_metric: 0}
        kwargs, env = self.extract_env(kwargs)
        env["VIBEIC_PRR_KEEP_ROUTE"] = str(int(keep))
        env["VIBEIC_ROUTED_SPEFS"] = self.value_to_tcl(state_in[DesignFormat.SPEF])
        env["VIBEIC_PRR_CHANGE_METRIC"] = self.change_metric
        env["VIBEIC_PRR_DESIGN_RULES_ONLY"] = str(int(self.design_rules_only))
        views, metrics = super().run(state_in, env=env, **kwargs)
        changed = metrics.get(self.change_metric)
        if self.design_rules_only and (type(changed) is not int or changed not in (0, 1)):
            raise StepException(f"NOT_MEASURED: {self.id} did not report a valid {self.change_metric}")
        if changed == 0:
            # Keep the input's fillers, wires and extracted parasitics together.
            return {}, {self.change_metric: 0}
        return views, metrics


@Step.factory.register()
class RoutedDesignRuleRepair(PostRouteSizing):
    """Repairs what the last routing itself left over a design-rule limit.

    Antenna repair inside detailed routing adds diode loads after the last
    fanout repair, and a buffer inserted on routed parasitics gets its real
    wire only from the reroute. This pass measures that final route, repairs
    slew, capacitance, fanout and negative setup or hold slack, reopening only
    the nets it edits.
    """

    id = "Vibeic.RoutedDesignRuleRepair"
    name = "Repair design rules on the final route"
    change_metric = "vibeic__postroute__design_rules_changed"
    design_rules_only = True


@Step.factory.register()
class GlobalRoutingAfterRuleRepair(GlobalRoutingAroundWindows):
    id = "Vibeic.GlobalRoutingAfterRuleRepair"
    name = "Global routing of the reopened nets"


@Step.factory.register()
class DetailedRoutingAfterRuleRepair(DetailedRouting):
    id = "Vibeic.DetailedRoutingAfterRuleRepair"
    name = "Detailed routing of the reopened nets"


@Step.factory.register()
class FillInsertionAfterRuleRepair(FillInsertion):
    id = "Vibeic.FillInsertionAfterRuleRepair"
    name = "Fill insertion after design-rule repair"


@Step.factory.register()
class RCXAfterRuleRepair(RCX):
    id = "Vibeic.RCXAfterRuleRepair"
    name = "Extract parasitics after design-rule repair"
