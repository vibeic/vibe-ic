#!/usr/bin/env python3
"""Execute A18's declared macro-only LibreLane flow; native errors are BLOCKING.

No synthesis, placement of standard cells, CTS or digital timing repair runs.
DEF/ODB/GDS are implementation outputs, not analog signoff or row acceptance.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import vibeic_temp as tempfile

from _atomic_artefact import write_json
from analog_macro_top_gen import DEST, RECORD, generate, sensitive_route_nets
from librelane_contract import Refusal

_PLACEMENT = (
    "Odb.ManualMacroPlacement", "OpenROAD.CutRows",
    "Odb.AddPDNObstructions", "OpenROAD.AnalogMacroPDN", "Odb.RemovePDNObstructions",
)
_ROUTING = (
    "OpenROAD.GlobalRouting", "OpenROAD.DetailedRouting", "Odb.ReportDisconnectedPins", "KLayout.StreamOut",
)
STEPS = ("OpenROAD.Floorplan", "OpenROAD.PadRing", *_PLACEMENT, *_ROUTING)
# The supply grid must create its pins before IP signal pin placement.
MACRO_STEPS = ("OpenROAD.Floorplan", *_PLACEMENT, "OpenROAD.IOPlacement", *_ROUTING)
RUN_RECORD = "reports/phase3/analog_macro_top_run.json"
CONNECTIVITY_METRICS = (
    "design__power_grid_violation__count", "route__drc_errors", "design__disconnected_pin__count",
)


def _antenna_config_vars(base, step_factory):
    """Retain downstream antenna consumers' own config on the routed State.

    The macro-top flow does not execute those checks itself. LibreLane resolves
    only declared variables, so retain the same native declarations here, not
    replacement values; a PDK without a runset still has no runset.
    """
    names = {"KLAYOUT_ANTENNA_RUNSET", "KLAYOUT_ANTENNA_DEFINES",
             "KLAYOUT_ANTENNA_REPORT_COUNT_REQUIRED", "ERROR_ON_KLAYOUT_ANTENNA"}
    config_vars = list(base)
    seen = {var.name for var in config_vars}
    for step_name in ("KLayout.Antenna", "Checker.KLayoutAntenna"):
        step = step_factory.get(step_name)
        if step is None:
            continue
        for var in step.get_all_config_variables():
            if var.name in names and var.name not in seen:
                config_vars.append(var)
                seen.add(var.name)
    return config_vars


def _connectivity_verdict(metrics, required=CONNECTIVITY_METRICS):
    counts = [metrics.get(key) for key in required]
    if any(type(count) is int and count > 0 for count in counts):
        return "FAIL", "A18_NATIVE_CONNECTIVITY_OR_ROUTE_FAILED"
    if any(type(count) is not int or count < 0 for count in counts):
        return "NOT_MEASURED", "A18_NATIVE_CONNECTIVITY_METRIC_ABSENT"
    return "PASS", "A18_MACRO_ONLY_IMPLEMENTATION_COMPLETE"


def _routed_net(block, name, hardmacro):
    """Use an actual net first. A wrapper name can also refer to a tied IP pin."""
    net = block.findNet(name)
    if net is not None or not hardmacro:
        return net
    pin = block.findBTerm(name)
    if pin is None and name.startswith("core__"):
        pin = block.findBTerm(name.removeprefix("core__"))
    return pin.getNet() if pin is not None else None


def _route_measurements(project, odb_path, directory, hardmacro=False):
    path = project / "requirements/analog_top_route/analog_sensitive_route_constraints.json"
    declaration = json.loads(path.read_text()) if path.is_file() else {}
    nets = sensitive_route_nets(declaration) if isinstance(declaration, dict) else set()
    if not nets or not Path(odb_path).is_file():
        return []
    import odb
    db = odb.dbDatabase.create()
    odb.read_db(db, str(odb_path))
    block = db.getChip().getBlock()
    rows = []
    for name in sorted(nets):
        net = _routed_net(block, name, hardmacro)
        if net is None or net.isSpecial() or net.getSigType() in ("POWER", "GROUND"):
            continue
        wire = net.getWire()
        if wire is not None:
            row = {"net": name, "length_um": block.dbuToMicrons(wire.getLength())}
            if net.getName() != name:
                row["routed_net"] = net.getName()
            rows.append(row)
    write_json(directory / "native-route-lengths.json", rows)
    return rows


def execute(project, state_dir=None):
    # Imports stay inside the native runtime; generation has no EDA dependency.
    from librelane.flows import SequentialFlow
    from librelane.steps import Step
    from librelane.state import State, DesignFormat
    from librelane.common import Path as LanePath

    project = Path(project).resolve()
    generated = json.loads((project / RECORD).read_text())
    selection = generated["execution"]
    import _tapeout_declaration as td
    hardmacro = not td.die_outputs_owed(project)
    if hardmacro != (generated.get("deliverable") == td.DELIVERABLE_HARDMACRO):
        raise Refusal("A18_DIE_DECLARATION_REQUIRED", "delivery changed since top generation")
    for key in (("pdk", "scl") if hardmacro else ("pdk", "scl", "pad")):
        if not isinstance(selection.get(key), str) or not selection[key]:
            raise Refusal("A18_TOOL_SELECTION_ABSENT", key)

    from librelane.steps.openroad import GeneratePDN
    import analog_macro_top_pdn as pdn
    intent = json.loads((project / DEST / "pdn_intent.json").read_text())

    @Step.factory.register()
    class AnalogMacroPDN(GeneratePDN):
        id = "OpenROAD.AnalogMacroPDN"
        name = "Generate analog macro PDN"

        def run(self, state_in, **kwargs):
            recipe = Path(self.step_dir) / "analog-pdn.tcl"
            pdn.prepare_recipe(state_in[DesignFormat.ODB], self.config, intent,
                               Path(self.config["PDN_CFG"]).read_text(), recipe)
            self.config = self.config.copy(PDN_CFG=LanePath(str(recipe)))
            views, metrics = super().run(state_in, **kwargs)
            detail = pdn.finish(views[DesignFormat.ODB], intent, self.config, self.step_dir)
            pdn.check(views[DesignFormat.ODB], intent["rails"], self.step_dir, self.get_openroad_path())
            # The native checker measures the completed geometry. Preserve the
            # initial measurement separately so no repair is mistaken for a waiver.
            write_json(Path(self.step_dir) / "analog-pdn.json", {
                **detail, "initial_metrics": json.loads(json.dumps(metrics, default=str)), "final_check": "PASS",
                "rails_checked": list(intent["rails"])})
            for key in list(metrics):
                if key.startswith("design__power_grid_violation__count"):
                    del metrics[key]
            metrics["design__power_grid_violation__count"] = 0
            metrics.update({"design__power_grid_violation__count__net:" + rail: 0 for rail in intent["rails"]})
            return views, metrics

    steps = MACRO_STEPS if hardmacro else STEPS

    class AnalogMacroTop(SequentialFlow):
        Steps = [Step.factory.get(name) for name in steps]
        config_vars = _antenna_config_vars(SequentialFlow.config_vars, Step.factory)

    if any(step is None for step in AnalogMacroTop.Steps):
        raise Refusal("A18_LIBRELANE_STEP_ABSENT", repr(steps))
    tools = {}
    for name, executable in (("python3", sys.executable), ("openroad", AnalogMacroPDN.get_openroad_path())):
        path = Path(shutil.which(executable)).resolve()
        tools[name] = {"path": str(path)}
    flow = AnalogMacroTop(generated["config"], design_dir=str(project), **selection)
    run_dir = tempfile.mkdtemp(prefix="run-", dir=tempfile.current_run() / "macro_top")
    state = flow.start(with_initial_state=State({DesignFormat.NETLIST: LanePath(generated["netlist"])}),
                       _force_run_dir=run_dir)
    # Routing can alter contacts; verify the actual final database as well.
    final_pdn = pdn.check(state[DesignFormat.ODB], intent["rails"], run_dir, AnalogMacroPDN.get_openroad_path()) or {}
    routes = (_route_measurements(project, state[DesignFormat.ODB], Path(run_dir), hardmacro)
              if generated.get("stand_in", False) is False else [])
    electrical = {}
    declaration = project / "requirements/analog_top_route/analog_sensitive_route_constraints.json"
    if routes and declaration.is_file():
        derived = json.loads(declaration.read_text()).get("per_net_derivation", {})
        if isinstance(derived, dict) and derived:
            from analog_macro_top_rc import extract
            from librelane.config import InvalidConfig

            try:
                # Extract each physical wire once, retaining every declared constraint.
                names = {r["net"]: r.get("routed_net", r["net"]) for r in routes if r["net"] in derived}
                electrical = extract(state[DesignFormat.ODB], Path(run_dir),
                                     AnalogMacroPDN.get_openroad_path(), flow.config, selection,
                                     set(names.values()))
                if hardmacro:
                    for key in ("nets", "net_refusals"):
                        if key in electrical:
                            values = electrical[key]
                            electrical[key] = {n: values[w] for n, w in names.items() if w in values}
            except (InvalidConfig, KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
                electrical = {"reason": str(exc)}
    pnr = project / "phase3/stage3/pnr"
    pnr.mkdir(parents=True, exist_ok=True)
    outputs = []
    for view, names in ((DesignFormat.ODB, ("routed.odb", "chip_top.odb")),
                        (DesignFormat.DEF, ("routed.def", "chip_top.def")),
                        (DesignFormat.NETLIST, (generated["core_module"] + "_pnr.v",)),
                        (DesignFormat.POWERED_NETLIST, ("chip_top.powered.v",)),
                        (DesignFormat.SDC, ("constraint.sdc",)),
                        (DesignFormat.KLAYOUT_GDS, ("chip_top.gds",))):
        source = state[view]
        if source is None or not Path(source).is_file():
            raise Refusal("A18_NATIVE_VIEW_ABSENT", view.id)
        for name in names:
            dest = pnr / name
            shutil.copy2(source, dest)
            outputs.append(str(dest))
    for path in [Path(run_dir) / "check-final-pdn.log", Path(run_dir) / "check-final-pdn.tcl",
                 *Path(run_dir).glob("*/analog-pdn.json"),
                 *Path(run_dir).glob("native-route-lengths.*"),
                 *[p for p in Path(run_dir).glob("route-electrical.*") if p.suffix != ".odb"]]:
        outputs.append(str(path))
    final = project / DEST / "final_state.json"
    final.write_text(state.dumps())
    outputs.append(str(final))
    if state_dir is not None:
        # Later physical rows read the calling row's completed native State.
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        (Path(state_dir) / "state_out.json").write_text(state.dumps())
        (Path(state_dir) / "config.json").write_text(flow.config.dumps())
    measured = {k: state.metrics[k] for k in CONNECTIVITY_METRICS if k in state.metrics}
    status, reason = _connectivity_verdict(measured)
    counts = [measured.get(key) for key in (
        "design__power_grid_violation__count", "design__disconnected_pin__count")]
    checks = {}
    if (generated.get("stand_in", False) is False
            and all(type(value) is int and value >= 0 for value in counts)):
        checks["analog_top_pad_core_connectivity_errors"] = sum(counts)
    return {"producer": "analog_macro_top_run", "component_status": status,
            "reason": reason, "outputs": outputs, "native_metrics": measured, "checks": checks,
            "supply_pin_ties": final_pdn.get("supply_pin_ties", []),
            "route_measurements": routes, "route_electrical": electrical,
            "steps": list(steps),
            "native_tools": tools,
            "core_inputs": [path for path in generated["inputs"] if Path(path).suffix == ".gds"],
            "run_dir": run_dir,
            "stand_in": generated.get("stand_in", False),
            "flow109_acceptance": "NOT_MEASURED", "delivery_accepted": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    args = parser.parse_args()
    try:
        if args.generate:
            generate(args.project)
        result = execute(args.project, args.state_dir)
    except Exception as exc:
        # LibreLane exceptions vary by native release. Preserve the native
        # failure in the receipt and nonzero CLI status, never a PASS fallback.
        result = {"producer": "analog_macro_top_run", "component_status": "FAIL",
                  "reason": getattr(exc, "code", "A18_NATIVE_IMPLEMENTATION_FAILED"),
                  "detail": str(exc), "outputs": {},
                  "flow109_acceptance": "NOT_MEASURED", "delivery_accepted": False}
    write_json(args.project / RUN_RECORD, result)
    print(json.dumps(result, indent=2))
    return 0 if result["component_status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
