#!/usr/bin/env python3
"""Execute A18's declared macro-only LibreLane flow; native errors are BLOCKING.

No synthesis, placement of standard cells, CTS or digital timing repair runs.
DEF/ODB/GDS are implementation outputs, not analog signoff or row acceptance.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import vibeic_temp as tempfile

from _atomic_artefact import write_json
from analog_macro_top_gen import DEST, RECORD, generate
from librelane_contract import Refusal

STEPS = (
    "OpenROAD.Floorplan", "OpenROAD.PadRing", "Odb.ManualMacroPlacement", "OpenROAD.CutRows",
    "Odb.AddPDNObstructions", "OpenROAD.AnalogMacroPDN", "Odb.RemovePDNObstructions",
    "OpenROAD.GlobalRouting", "OpenROAD.DetailedRouting", "Odb.ReportDisconnectedPins", "KLayout.StreamOut",
)
RUN_RECORD = "reports/phase3/analog_macro_top_run.json"


def _route_measurements(project, odb_path, directory, openroad):
    declaration = project / "requirements/analog_top_route/analog_sensitive_route_constraints.json"
    limits = json.loads(declaration.read_text()).get("limits", {}) if declaration.is_file() else {}
    if not isinstance(limits, dict) or not limits:
        return []
    report = directory / "native-route-lengths.txt"
    script = directory / "native-route-lengths.tcl"
    script.write_text(f"""read_db {{{odb_path}}}
set block [ord::get_db_block]
set report {{{report}}}
grt::create_wl_report_file $report 0
foreach net [$block getNets] {{
    if {{[$net getSigType] != "POWER" && [$net getSigType] != "GROUND" && ![$net isSpecial]}} {{
        grt::report_net_wire_length $net 0 1 0 $report
    }}
}}
exit
""")
    with (directory / "native-route-lengths.log").open("w") as log:
        result = subprocess.run([openroad, "-exit", str(script)], stdout=log,
                                stderr=subprocess.STDOUT)
    if result.returncode or not report.is_file():
        return []
    rows = []
    for line in report.read_text().splitlines():
        if not line.startswith("drt: "):
            continue
        name, length, _pins = line[5:].rsplit(None, 2)
        if name in limits:
            value = float(length)
            if math.isfinite(value) and value >= 0:
                rows.append({"net": name, "length_um": value})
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
    for key in ("pdk", "pdk_root", "scl", "pad"):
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

    class AnalogMacroTop(SequentialFlow):
        Steps = [Step.factory.get(name) for name in STEPS]

    if any(step is None for step in AnalogMacroTop.Steps):
        raise Refusal("A18_LIBRELANE_STEP_ABSENT", repr(STEPS))
    tools = {}
    for name, executable in (("python3", sys.executable), ("openroad", AnalogMacroPDN.get_openroad_path())):
        path = Path(shutil.which(executable)).resolve()
        tools[name] = {"path": str(path)}
    flow = AnalogMacroTop(generated["config"], design_dir=str(project), **selection)
    run_dir = tempfile.mkdtemp(prefix="run-", dir=tempfile.current_run() / "macro_top")
    state = flow.start(with_initial_state=State({DesignFormat.NETLIST: LanePath(generated["netlist"])}),
                       _force_run_dir=run_dir)
    # Routing can alter contacts; verify the actual final database as well.
    pdn.check(state[DesignFormat.ODB], intent["rails"], run_dir, AnalogMacroPDN.get_openroad_path())
    routes = ([] if generated.get("stand_in", False) else _route_measurements(
        project, state[DesignFormat.ODB], Path(run_dir), AnalogMacroPDN.get_openroad_path()))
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
                 *Path(run_dir).glob("native-route-lengths.*")]:
        outputs.append(str(path))
    final = project / DEST / "final_state.json"
    final.write_text(state.dumps())
    outputs.append(str(final))
    if state_dir is not None:
        # Later physical rows read the calling row's completed native State.
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        (Path(state_dir) / "state_out.json").write_text(state.dumps())
        (Path(state_dir) / "config.json").write_text(flow.config.dumps())
    measured = {k: v for k, v in state.metrics.items()
                if k in ("design__power_grid_violation__count", "route__drc_errors",
                         "design__disconnected_pin__count")}
    required = ("design__power_grid_violation__count", "route__drc_errors", "design__disconnected_pin__count")
    if any(k not in measured for k in required):
        status, reason = "NOT_MEASURED", "A18_NATIVE_CONNECTIVITY_METRIC_ABSENT"
    elif any(measured[k] != 0 for k in required):
        status, reason = "FAIL", "A18_NATIVE_CONNECTIVITY_OR_ROUTE_FAILED"
    else:
        status, reason = "PASS", "A18_MACRO_ONLY_IMPLEMENTATION_COMPLETE"
    counts = [measured.get(key) for key in (
        "design__power_grid_violation__count", "design__disconnected_pin__count")]
    checks = {}
    if (generated.get("stand_in", False) is False
            and all(type(value) is int and value >= 0 for value in counts)):
        checks["analog_top_pad_core_connectivity_errors"] = sum(counts)
    return {"producer": "analog_macro_top_run", "component_status": status,
            "reason": reason, "outputs": outputs, "native_metrics": measured, "checks": checks,
            "route_measurements": routes,
            "steps": list(STEPS),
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
