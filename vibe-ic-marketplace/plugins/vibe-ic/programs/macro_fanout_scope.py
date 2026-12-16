"""A hard macro's internal nets are judged against the macro's own declared fanout limit.

When the parent's static timing reads a child macro's gate-level netlist and SPEF, the parent's
``set_max_fanout`` (the design limit) reaches every net inside the macro. The child's own design
input may declare a different ``MAX_FANOUT_CONSTRAINT`` (the limit its own signoff used), and those
nets belong to it. OpenSTA takes the tightest of the design limit and any pin limit, so a looser
child limit can only be honoured when the design limit is raised and the parent's own nets are
given the parent limit explicitly. The hook below does exactly that and leaves the judgement to
OpenSTA: nothing is filtered from a report. A child that declares nothing, a parent that declares
no design limit, or a child limit not above the parent's change nothing for the parent's nets.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

#: The STA steps whose corner script sources STA_EXTRA_CORNER_TCL_FILE and checks the limits.
STEPS = ("OpenROAD.STAPostPNR", "OpenROAD.STAMidPNR")

HOOK = """# Vibe-IC: hard macro internal nets keep the fanout limit the macro declares (macro_fanout_scope.py).
@PRIOR@
set vic_children {@CHILDREN@}
set vic_sdc [file join [pwd] vic_design_constraints.sdc]
set vic_parent ""
if { ![catch { write_sdc -no_timestamp $vic_sdc }] } {
    set vic_fh [open $vic_sdc r]
    if { [regexp {set_max_fanout\\s+([0-9.eE+-]+)\\s+\\[current_design\\]} [read $vic_fh] -> vic_found] } {
        set vic_parent $vic_found
    }
    close $vic_fh
}
if { $vic_parent ne "" } {
    set vic_high $vic_parent
    foreach {vic_inst vic_limit} $vic_children {
        if { $vic_limit > $vic_high } { set vic_high $vic_limit }
    }
    if { $vic_high > $vic_parent } {
        set_max_fanout $vic_high [current_design]
        set_max_fanout $vic_parent [all_inputs]
        set_max_fanout $vic_parent [get_pins -quiet */*]
    }
    foreach {vic_inst vic_limit} $vic_children {
        set vic_pins [get_pins -quiet -hierarchical ${vic_inst}/*]
        puts "\\[INFO\\] Fanout limit $vic_limit on [llength $vic_pins] pin(s) inside macro instance $vic_inst (parent limit $vic_parent)."
        if { [llength $vic_pins] } { set_max_fanout $vic_limit $vic_pins }
    }
}
"""


def child_limits(project, config) -> dict[str, float]:
    """{instance path: the limit its macro's own design input declares}, for the macros in `config`."""
    macros = config.get("MACROS") or {}
    if not macros:
        return {}
    import flow_macro_views as views

    supplied = views.supplied_configs(Path(project))
    limits: dict[str, float] = {}
    for name, macro in macros.items():
        raw = supplied.get(name)
        if raw is None:
            continue
        path, document = raw
        try:
            resolved = views.resolve_config(path, document, config["PDK"], config.get("STD_CELL_LIBRARY"))
        except Exception:  # noqa: BLE001 - an unreadable child input declares nothing
            continue
        value = resolved.get("MAX_FANOUT_CONSTRAINT")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            continue
        instances = getattr(macro, "instances", None)
        if instances is None and isinstance(macro, dict):
            instances = macro.get("instances")
        for instance in instances or {}:
            limits[str(instance)] = float(value)
    return limits


def hook_text(limits: dict[str, float], prior: str | None = None) -> str:
    children = " ".join(f"{{{instance}}} {limit:g}" for instance, limit in sorted(limits.items()))
    return HOOK.replace("@PRIOR@", f"source {{{prior}}}" if prior else "").replace("@CHILDREN@", children)


def scoped_config(project, config, name: str):
    """`config` for an STA step with the hook sourced, or `config` itself when nothing applies."""
    if name not in STEPS:
        return config
    limits = child_limits(project, config)
    if not limits:
        return config
    prior = config.get("STA_EXTRA_CORNER_TCL_FILE")
    folder = Path(project) / "work" / "flow"
    folder.mkdir(parents=True, exist_ok=True)
    hook = folder / "macro_fanout_scope.tcl"
    text = hook_text(limits, str(prior) if prior else None)
    if not hook.is_file() or hook.read_text() != text:
        tmp = hook.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(text)
        tmp.replace(hook)
    return config.copy(STA_EXTRA_CORNER_TCL_FILE=str(hook))
