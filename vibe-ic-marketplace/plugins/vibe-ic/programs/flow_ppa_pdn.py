"""Native PPA grid proposals from measured EM overload and PDK geometry.

This only proposes ordinary PDN settings. Existing native flow results and
all-PASS PPA eligibility decide adoption; no EM limit or verdict is changed.
"""
from decimal import Decimal, ROUND_CEILING
import math
import re

from flow_pdn_current import matching

CONTEXT = {"DEFAULT_CORNER", "TECH_LEFS", "PDN_CFG", "PDN_CORE_RING_CONNECT_TO_PADS",
           "VDD_NETS", "GND_NETS", "VDD_PIN", "GND_PIN"}
SETTINGS = {"PDN_VWIDTH", "PDN_HWIDTH", "PDN_VPITCH", "PDN_HPITCH",
            "PDN_VSPACING", "PDN_HSPACING"}


def capacity_options(resolved, activity):
    if "OpenROAD.GeneratePDN" not in activity.get("steps", []):
        return [], "Reference has no executed native GeneratePDN"
    if resolved.get("PDN_CFG") is not None or resolved.get("PDN_CORE_RING_CONNECT_TO_PADS"):
        return [], "Reference owns a custom or pad-connected grid"
    try:
        worst = float(activity["em_worst_utilization_pct"])
        values = {key: Decimal(str(resolved[key])) for key in SETTINGS}
        if (not math.isfinite(worst) or worst <= 100
                or any(not value.is_finite() or value <= 0 for value in values.values())):
            return [], "Reference has no measured EM overload or complete positive grid geometry"
        lefs = matching(resolved.get("TECH_LEFS") or {}, resolved.get("DEFAULT_CORNER") or "")
        if len(lefs) != 1:
            return [], "Reference has no unique native technology LEF"
        text = lefs[0].read_text()
        match = re.search(r"\bMANUFACTURINGGRID\s+([0-9.eE+-]+)\s*;", text)
        grid = Decimal(match[1]) if match else Decimal(0)
        if not grid.is_finite() or grid <= 0:
            return [], "Native technology LEF has no manufacturing grid"
        power = resolved.get("VDD_NETS") or ([resolved["VDD_PIN"]] if resolved.get("VDD_PIN") else [])
        ground = resolved.get("GND_NETS") or ([resolved["GND_PIN"]] if resolved.get("GND_PIN") else [])
        if not power or not ground:
            return [], "Reference has no native supply population"
        count = len(power) + len(ground)
        factor = 2 ** math.ceil(math.log2(worst / 100))
        snap = lambda value: (value / grid).to_integral_value(rounding=ROUND_CEILING) * grid
        options = [None]
        for density, widening in ((factor, 1), (factor, 2), (factor * 2, 1)):
            width = snap(values["PDN_VWIDTH"] * widening)
            proposal = {"PDN_VWIDTH": float(width),
                "PDN_VPITCH": float(snap(max(values["PDN_VPITCH"] / density,
                    count * (width + values["PDN_VSPACING"])))),
                "PDN_HPITCH": float(snap(max(values["PDN_HPITCH"] / density,
                    count * (values["PDN_HWIDTH"] + values["PDN_HSPACING"]))))}
            if proposal not in options:
                options.append(proposal)
        return options, "Native EM overload determines grid-density scale; native checks retain authority"
    except (KeyError, OSError, ValueError, ArithmeticError):
        return [], "Native EM/grid context is unavailable or invalid"
