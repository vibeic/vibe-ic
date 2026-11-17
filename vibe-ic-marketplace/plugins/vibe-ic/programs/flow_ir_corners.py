from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path

from librelane.common import GenericDictEncoder, Toolbox, TclUtils
from librelane.flows import Flow
from librelane.state import State
from librelane.steps import Step, StepException
from librelane.steps.openroad import IRDropReport

from librelane_plugins.librelane_plugin_vibeic.ir_drop import TransientIR


def chip_pad_locations(step, state_in, root):
    project = step.config.get("DESIGN_DIR")
    if project is None:
        return {}
    chip = Path(project) / "work/flow/chip"
    producer, preparation = chip / "config.json", chip / "preparation.json"
    if not producer.is_file() or not preparation.is_file():
        return {}
    if json.loads(producer.read_text()).get("DESIGN_NAME") != step.config["DESIGN_NAME"]:
        return {}
    nets = set()
    for supply in ("VDD", "GND"):
        configured = step.config.get(f"{supply}_NETS")
        nets.update(configured if configured is not None else [step.config[f"{supply}_PIN"]])
    existing = step.config.get("VSRC_LOC_FILES") or {}
    pads = [(pad["grid_net"], pad["port"])
            for pad in json.loads(preparation.read_text())["pads"].values()
            if pad.get("is_supply_pad") and pad.get("grid_net") in nets
            and pad["grid_net"] not in existing]
    if not pads:
        return {}
    script, log = root / "pad_sources.tcl", root / "pad_sources.log"
    ports = " ".join(f"{index} {TclUtils.escape(port)}" for index, (_, port) in enumerate(pads))
    script.write_text(f"read_db {TclUtils.escape(str(state_in['odb']))}\n"
                      "set block [ord::get_db_block]\n"
                      f"if {{![string equal [$block getName] {TclUtils.escape(step.config['DESIGN_NAME'])}]}} {{exit}}\n"
                      "set units [$block getDbUnitsPerMicron]\n"
                      f"foreach {{index port}} {{{ports}}} {{\n" + '''
    set terminal [$block findBTerm $port]
    foreach pin [$terminal getBPins] {
        foreach box [$pin getBoxes] {
            puts [format "PAD_SOURCE %s %.9g %.9g %.9g" $index \
                [expr {([$box xMin]+[$box xMax])/2.0/$units}] \
                [expr {([$box yMin]+[$box yMax])/2.0/$units}] \
                [expr {min([$box xMax]-[$box xMin],[$box yMax]-[$box yMin])/double($units)}]]
        }
    }
}
''')
    step.run_subprocess(["openroad", "-exit", str(script)], log_to=log)
    locations = {}
    for line in log.read_text().splitlines():
        if line.startswith("PAD_SOURCE "):
            _, index, *coordinates = line.split()
            locations.setdefault(pads[int(index)][0], []).append(tuple(map(float, coordinates)))
    return locations


def every_corner(step, report_class, state_in, kwargs):
    """Run one native step at every supply-analysis corner (see supply_analysis_corners) on the same State."""
    from timing_corner_coverage import supply_analysis_corners
    corners = supply_analysis_corners(step.config)
    if not corners:
        raise StepException("NOT_MEASURED: STA_CORNERS names no corner")
    from flow_macro_views import validate_native_macro_power_input

    validate_native_macro_power_input(step.config, corners)
    root = Path(step.step_dir).resolve()
    locations = chip_pad_locations(step, state_in, root)
    grounds = step.config.get("GND_NETS")
    if grounds is None:
        grounds = [step.config.get("GND_PIN")]
    rows = {}
    for corner in corners:
        config = step.config.copy(DEFAULT_CORNER=corner)
        libraries = step.toolbox.filter_views(config, config["LIB"])
        voltage = step.toolbox.get_lib_voltage(str(libraries[0])) if libraries else None
        if voltage is None or not math.isfinite(float(voltage)) or voltage <= 0:
            raise StepException(f"NOT_MEASURED: supply voltage is missing for {corner}")
        destination = root / corner
        destination.mkdir(parents=True, exist_ok=True)
        if locations:
            sources = dict(config.get("VSRC_LOC_FILES") or {})
            for index, (net, boxes) in enumerate(locations.items()):
                source = destination / f"pad_source_{index}.csv"
                potential = 0 if net in grounds else voltage
                source.write_text("".join(f"{x},{y},{size},{potential}\n" for x, y, size in boxes))
                sources[net] = str(source)
            config = config.copy(VSRC_LOC_FILES=sources)
        emitted = {}

        class Observed(report_class):
            def run(self, *args, **kwargs):
                views, updates = super().run(*args, **kwargs)
                emitted.update(updates)
                return views, updates

        native = Observed(config, state_in)
        working_directory = Path.cwd()
        try:
            os.chdir(destination)
            native.start(toolbox=step.toolbox, step_dir=str(destination), **kwargs)
        finally:
            os.chdir(working_directory)
        rows[corner] = {"voltage": voltage, "metrics": emitted, "directory": destination}
    return rows


@Step.factory.register()
class IRDropCorners(IRDropReport):
    id = "VibeIC.IRDropCorners"
    name = "IR drop at every STA corner"
    long_name = name
    report_class = IRDropReport

    def run(self, state_in, **kwargs):
        summaries, metrics = {}, {}
        for corner, row in every_corner(self, self.report_class, state_in, kwargs).items():
            emitted = row["metrics"]
            if "ir__drop__worst" not in emitted:
                raise StepException(f"NOT_MEASURED: native IR report has no worst drop for {corner}")
            emitted["ir__drop__worst__pct"] = float(emitted["ir__drop__worst"]) / float(row["voltage"]) * 100
            metrics.update({f"{key}__corner:{corner}": value for key, value in emitted.items()})
            summaries[corner] = {"voltage": row["voltage"], "metrics": emitted,
                                 "report": str(row["directory"] / "irdrop.rpt")}
        metrics["ir__drop__worst"] = max(row["metrics"]["ir__drop__worst"] for row in summaries.values())
        metrics["ir__drop__worst__pct"] = max(row["metrics"]["ir__drop__worst__pct"] for row in summaries.values())
        (Path(self.step_dir).resolve() / "ir_corners.json").write_text(
            json.dumps(summaries, cls=GenericDictEncoder, indent=2) + "\n")
        return {}, metrics


@Step.factory.register()
class TransientIRCorners(TransientIR):
    id = "VibeIC.TransientIRCorners"
    name = "Transient IR at every STA corner"
    long_name = name
    report_class = TransientIR

    def run(self, state_in, **kwargs):
        metrics, percentages, bounds, scaled = {}, [], [], False
        for corner, row in every_corner(self, self.report_class, state_in, kwargs).items():
            emitted = row["metrics"]
            if "vibeic__ir_dynamic__drop__worst" not in emitted:
                raise StepException(f"NOT_MEASURED: native transient IR has no worst drop for {corner}")
            percentages.append(float(emitted["vibeic__ir_dynamic__drop__worst"]) / float(row["voltage"]) * 100)
            if "vibeic__ir_dynamic_bound__drop__worst" in emitted:
                bounds.append(float(emitted["vibeic__ir_dynamic_bound__drop__worst"]) / float(row["voltage"]) * 100)
            scaled |= bool(emitted.get("vibeic__ir_dynamic__scaled_static_bound"))
            metrics.update({f"{key}__corner:{corner}": value for key, value in emitted.items()})
        metrics["vibeic__ir_dynamic__drop__worst__pct"] = max(percentages)
        if bounds:
            # Solved only at corners with an on-die capacitance (see the per-corner metrics).
            metrics["vibeic__ir_dynamic_bound__drop__worst__pct"] = max(bounds)
            metrics["vibeic__ir_dynamic_bound__corner__count"] = len(bounds)
        metrics["vibeic__ir_dynamic__scaled_static_bound"] = int(scaled)
        return {}, metrics


def execute(project, directory, tool, route, *, state=None, config=None):
    from types import SimpleNamespace
    from librelane.config import Config
    from flow_engine import NativeChain, ToolResult

    if state is None:
        from flow_native_analog_die import _earlier_state
        try:
            state, config = _earlier_state(Path(project), "candidate_ir_drop")
        except (OSError, ValueError) as exc:
            return ToolResult(detail=str(exc)).__dict__
    if state is None or not config:
        return ToolResult(detail="IR analysis needs captured native State and configuration.").__dict__
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    kind = "Chip" if route["delivery_target"] in {"gds", "shippable_gds", "foundry_handoff"} else "Classic"
    chain = NativeChain(Path(project), route)
    chain.owner = SimpleNamespace(config=Config(config),
        gating_config_vars=Flow.factory.get(kind).gating_config_vars)
    chain.state, chain.config = state, dict(config)
    chain.toolbox = Toolbox(str(directory / "tool_tmp"))
    result = chain.execute(directory, tool)
    static = result.metrics.get("ir__drop__worst__pct")
    if static is not None:
        result.metrics["ir__drop__static__worst__pct"] = static
    # The verdict stands on the static drop at every corner. Dynamic IR is its
    # own figure: it is compared only when the documents declare a bound for
    # ir__drop__dynamic__worst__pct, and then its absence is NOT_MEASURED.
    percentage = result.metrics.get("vibeic__ir_dynamic__drop__worst__pct")
    dynamic = next((row for row in result.native_steps if row["name"] == "VibeIC.TransientIRCorners"), None)
    if percentage is not None and not result.metrics.get("vibeic__ir_dynamic__scaled_static_bound"):
        result.metrics["dynamic_model"] = "transient"
        result.metrics["ir__drop__dynamic__worst__pct"] = percentage
        result.detail += " dynamic_model=transient."
    elif percentage is not None:
        # No on-die decoupling capacitance is declared, so the solve is the
        # static drop times a constant: a bound, not a dynamic measurement.
        result.metrics["dynamic_model"] = "scaled_static_bound"
        result.metrics["ir__drop__scaled_static_bound__worst__pct"] = percentage
        result.detail += (" Dynamic IR not measured (no on-die decoupling capacitance is declared);"
                          " dynamic_model=scaled_static_bound is reported, not compared.")
    elif dynamic is None or dynamic.get("status") != "FAIL":
        if dynamic is not None:
            result.native_steps.remove(dynamic)
        result.detail += (" Dynamic IR not measured: "
                          + ((dynamic or {}).get("detail") or "native transient IR produced no dynamic drop."))
    bound = result.metrics.get("vibeic__ir_dynamic_bound__drop__worst__pct")
    if bound is not None:
        result.metrics["ir__drop__dynamic_vectorless_bound__worst__pct"] = bound
        result.detail += f" Vectorless dynamic IR bound {bound:.4g} % of the supply (no vectors)."
    return result.__dict__


def main():
    parser = argparse.ArgumentParser(description="Run native IR drop at every STA corner")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    project, output = args.project.resolve(), args.output.resolve()
    config = json.loads(args.config.read_text())
    state = State.load(json.loads(args.state.read_text()))
    owner = Flow.factory.get("Chip")(config, design_dir=str(project), pdk_root=os.environ.get("PDK_ROOT"))
    output.mkdir(parents=True, exist_ok=True)
    toolbox = Toolbox(str(output / "tool_tmp"))
    step = IRDropCorners(owner.config, state)
    working_directory = Path.cwd()
    try:
        os.chdir(output)
        step.start(toolbox=toolbox, step_dir=str(output))
    finally:
        os.chdir(working_directory)


if __name__ == "__main__":
    main()
