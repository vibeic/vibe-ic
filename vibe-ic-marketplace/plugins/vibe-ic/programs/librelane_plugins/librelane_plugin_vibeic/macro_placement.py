"""Opt-in Hier-RTLMP at the native manual macro-placement slot."""
from pathlib import Path

from librelane.config import Variable
from librelane.steps import Step
from librelane.steps.openroad import OpenROADStep, TapEndcapInsertion

from flow_macro_placement import SETTING


@Step.factory.register()
class RTLMacroPlacement(OpenROADStep):
    id = "Vibeic.RTLMacroPlacement"
    name = "Hier-RTLMP macro placement"
    config_vars = OpenROADStep.config_vars + [
        var for var in TapEndcapInsertion.config_vars
        if var.name in {"FP_MACRO_HORIZONTAL_HALO", "FP_MACRO_VERTICAL_HALO"}
    ] + [
        Variable(SETTING, bool,
                 "Use native Hier-RTLMP instead of supplied macro locations. Changes layout.",
                 default=False),
    ]

    def get_script_path(self):
        return str(Path(__file__).with_suffix(".tcl"))
