from __future__ import annotations

import argparse
import json
import math
import os
from decimal import Decimal
from pathlib import Path

from librelane.common import GenericDictEncoder, Toolbox, TclUtils
from librelane.flows import Flow
from librelane.state import State
from librelane.steps import Step, StepException
from librelane.steps.openroad import IRDropReport

from librelane_plugins.librelane_plugin_vibeic.ir_drop import WindowedTransientIR as TransientIR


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


def declared_supply_minimum(project):
    """The declared minimum supply at the pads, with how it was declared, or (None, reason)."""
    from signoff_inputs import resolve

    if project is None:
        return None, "no design directory"
    record = resolve(Path(project), "ic")["inputs"].get("operating_supply_voltage_range") or {}
    if record.get("status") not in ("STATED", "ANSWERED"):
        return None, ("operating_supply_voltage_range is not declared"
                      + (f": {record['question']}" if record.get("question") else ""))
    values = record.get("value")
    values = values if isinstance(values, list) else [values]
    lows = []
    for value in values:
        if isinstance(value, dict):
            # A stated range sentence lists its values (minimum, typical, maximum); an answer names lo.
            low = next((value[key] for key in ("lo", "min", "minimum", "value") if value.get(key) is not None), None)
            unit = str(value.get("unit") or "V")
            if low is not None and unit in ("V", "v"):
                lows.append(float(low))
            elif low is not None and unit.lower() == "mv":
                lows.append(float(low) / 1000.0)
    if not lows:
        return None, f"the declared supply range {values} names no minimum in volts"
    return min(lows), record["status"]


def liberty_voltage_scaling(path):
    """Whether a Liberty file scales delay with voltage (any non-zero k_volt delay factor)."""
    import gzip
    import re
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", errors="ignore") as stream:
        text = stream.read()
    return any(float(value) != 0 for value in re.findall(
        r"^\s*k_volt_(?:cell_rise|cell_fall|rise_transition|fall_transition)\s*:\s*([-0-9.eE+]+)", text, re.M))


def droop_timing_coverage(rows, lowest_characterized, slow_corners, pad, scaling):
    """Whether the slow corner's timing covers every instance at its own dynamic supply.

    Per corner the worst instance supply is the pad supply less the worst supply droop and
    the worst ground bounce of that corner's dynamic solve (each net's worst, so never
    optimistic). A timing view exists only at characterized voltages; an instance below the
    slowest one is outside every characterized library."""
    findings = {}
    for corner in slow_corners:
        metrics = rows[corner]["metrics"]
        if 'vibeic__ir_selected__coverage_complete' in metrics:
            findings[corner] = {'state': 'NOT_MEASURED', 'reason': 'unselected windows not solved'
                if not metrics['vibeic__ir_selected__coverage_complete'] else
                'selected-window scope metadata does not establish full-trace timing coverage'}
            continue
        drops = {key.split("net:", 1)[1]: float(value) for key, value in metrics.items()
                 if key.startswith("vibeic__ir_dynamic__drop__worst__net:")}
        basis = "vector run"
        if not drops and not metrics.get("vibeic__ir_dynamic__scaled_static_bound"):
            drops = {key.split("net:", 1)[1]: float(value) for key, value in metrics.items()
                     if key.startswith("vibeic__ir_dynamic_bound__drop__worst__net:")}
            basis = "vectorless bound"
        if metrics.get("vibeic__ir_dynamic__scaled_static_bound") or not drops:
            supply = float(metrics.get("vibeic__ir_dynamic__pad_supply_v", rows[corner]["voltage"]))
            below = supply <= lowest_characterized
            findings[corner] = {"state": "NOT_MEASURED", "pad_supply_v": supply, "reason": (
                (f"the pads are held at {supply} V, not above the slowest characterized {lowest_characterized} V, "
                 "so any drop puts instances outside every characterized library; needs re-characterized "
                 "corners (P2.1). " if below else "")
                + "No dynamic drop or vectorless bound at this corner, so the pad floor "
                  "at which the slow corner would cover it is not measured")}
            continue
        droop = sum(drops.values())
        supply = float(metrics.get("vibeic__ir_dynamic__pad_supply_v", rows[corner]["voltage"]))
        instance = supply - droop
        row = {"pad_supply_v": supply, "pad_supply_from": pad.get(corner, "Liberty corner voltage"),
               "droop_v": droop, "droop_from": basis, "per_net_drop_v": drops,
               "worst_instance_supply_v": instance,
               "slowest_characterized_v": lowest_characterized,
               "pad_floor_for_slow_corner_v": lowest_characterized + droop}
        if instance >= lowest_characterized:
            row.update(state="COVERED", reason=(
                f"every instance stays at or above {lowest_characterized} V, the slowest characterized "
                "voltage, so the slow-corner timing already bounds it"))
        else:
            row.update(state="NOT_MEASURED", reason=(
                f"instances reach {instance:.4f} V, below {lowest_characterized} V, the slowest "
                "characterized voltage; "
                + ("the Liberty files carry voltage factors but per-instance timing is not run"
                   if scaling else "the Liberty files carry no voltage scaling factors")
                + f"; needs re-characterized corners (P2.1). The existing slow corner covers it with "
                  f"the pads held at or above {lowest_characterized + droop:.4f} V"))
        findings[corner] = row
    return findings


#: PSM takes the supply voltage of a ground net from the power nets of its domain, and a
#: multi-net process has already set those by analysing them first. A ground net solved
#: alone gets the same voltages here, from the library voltage the native script uses,
#: before its own `analyze_power_grid` runs (otherwise PSM-0079).
POWER_NET_VOLTAGES_TCL = """\
if {[info exists ::env(VIBEIC_PSM_POWER_NETS)] && $::env(VIBEIC_PSM_POWER_NETS) ne ""} {
    rename analyze_power_grid vibeic_native_analyze_power_grid
    proc analyze_power_grid {args} {
        foreach net $::env(VIBEIC_PSM_POWER_NETS) {
            set_pdnsim_net_voltage -net $net -voltage $::env(LIB_VOLTAGE)
        }
        uplevel 1 [list vibeic_native_analyze_power_grid {*}$args]
    }
}
"""


class NetIRDropReport(IRDropReport):
    """The native IR script, with the power-net voltages set before a ground net is solved alone."""

    def get_script_path(self):
        wrapper = Path(self.step_dir) / "irdrop_net.tcl"
        wrapper.write_text("source $::env(_TCL_ENV_IN)\n" + POWER_NET_VOLTAGES_TCL
                           + f"source {IRDropReport.get_script_path(self)}\n")
        return str(wrapper)


def analysis_nets(config):
    """The power and ground nets a native PSM step analyses, in the order its script runs them."""
    nets = []
    for supply in ("VDD", "GND"):
        configured = config.get(f"{supply}_NETS")
        configured = [config.get(f"{supply}_PIN")] if configured is None else configured
        nets.append([net for net in configured if net])
    return nets


def merge_net_metrics(parts):
    """One corner's metrics from its per-net native runs, as one multi-net run reports them.

    Per-net OpenROAD metrics never collide. A net-less ``design_powergrid__*``
    aggregate is whatever the last analysed net wrote, as in one process. The
    LibreLane ``ir__*`` summary follows ``IRDropReport.metrics_from_report``:
    the first net's worst voltage, the worst drop over the nets, the net count.
    Warning and error counts add up."""
    merged = {}
    for metrics in parts:
        for key, value in metrics.items():
            if key not in merged or key.startswith("design_powergrid__"):
                merged[key] = value
            elif key in ("ir__drop__avg", "ir__drop__worst"):
                merged[key] = max(merged[key], value)
            elif key == "ir__analysed_net__count" or key.startswith(("flow__warnings__", "flow__errors__")):
                merged[key] = merged[key] + value
            elif key != "ir__voltage__worst":
                merged[key] = value
    return merged


def merge_ir_nets(parts, destination, corner, nets):
    reports = [directory / "irdrop.rpt" for _, directory, _ in parts]
    if all(report.is_file() for report in reports):
        (destination / "irdrop.rpt").write_text("".join(report.read_text() for report in reports))
    return merge_net_metrics([metrics for metrics, _, _ in parts])


_solve_corner = None  # the corner solver a forked worker inherits


def _corner_worker(solve, threads):
    global _solve_corner
    _solve_corner = solve
    os.environ["_OPENLANE_MAX_CORES"] = str(threads)


def _measured_corner(corner):
    import resource

    row = _solve_corner(corner)
    # The worker and its native tool can hold their memory at the same time.
    return row, 1024 * sum(resource.getrusage(kind).ru_maxrss
                           for kind in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))


def _corners_side_by_side(solve, corners):
    """Every corner's row, in order. Each corner is solved in a forked process of its own, because the native
    steps use the working directory. The first corner runs alone and its peak memory sizes the others: as many
    run at once as the CPU grant and the container's free memory hold. Without a memory limit to admit by, the
    corners run one after another."""
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool
    from multiprocessing import get_context
    from flow_atpg import _capture_memory_headroom
    from flow_native_adapters import container_cpus

    cpus = container_cpus(thread_budget=False)
    if min(cpus, len(corners)) < 2 or _capture_memory_headroom() is None:
        return [solve(corner) for corner in corners]

    def solved(batch, workers):
        threads = max(1, min(container_cpus(), cpus // workers))
        with ProcessPoolExecutor(workers, mp_context=get_context("fork"), initializer=_corner_worker,
                                 initargs=(solve, threads)) as pool:
            try:
                futures = [pool.submit(_measured_corner, corner) for corner in batch]
                return [future.result() for future in futures]
            except BrokenProcessPool as exc:
                raise StepException(f"NOT_MEASURED: a corner's process ended without a result: {exc}") from exc
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

    (first, peak), = solved(corners[:1], 1)
    fit = (_capture_memory_headroom() or 0) // peak
    return [first, *(row for row, _ in solved(corners[1:], max(1, min(cpus, len(corners) - 1, fit))))]


def every_corner(step, report_class, state_in, kwargs, pad_supply=None, merge_nets=None, side_by_side=False):
    """Run one native step at every supply-analysis corner (see supply_analysis_corners) on the same State.

    With ``merge_nets``, each power and ground net is solved in its own native
    process (``<corner>/net_<net>``) and ``merge_nets`` combines them. PSM keeps
    every solved grid until the process ends, so one process per net bounds the
    peak memory to the largest single net instead of the sum. ``side_by_side``
    solves the corners at the same time where CPUs and memory allow."""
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

    def solve(corner):
        config = step.config.copy(DEFAULT_CORNER=corner)
        views = [step.toolbox.filter_views(config, config[key])
                 for key in ("CELL_LIBS", "LIB") if config.get(key)]
        libraries = views[0] if views else []
        voltage = step.toolbox.get_lib_voltage(str(libraries[0])) if libraries else None
        if len(views) == 2 and (set(libraries) != set(views[1]) or (
                libraries and libraries[0] != views[1][0]
                and voltage != step.toolbox.get_lib_voltage(str(views[1][0])))):
            raise StepException(f"NOT_MEASURED: native CELL_LIBS and LIB disagree for {corner}")
        if voltage is None or not math.isfinite(float(voltage)) or voltage <= 0:
            raise StepException(f"NOT_MEASURED: supply voltage is missing for {corner}")
        destination = root / corner
        destination.mkdir(parents=True, exist_ok=True)
        if (pad_supply or {}).get(corner) is not None:
            voltage = pad_supply[corner]
            config = config.copy(VIBEIC_PAD_SUPPLY_V=Decimal(str(voltage)))
        if locations:
            sources = dict(config.get("VSRC_LOC_FILES") or {})
            for index, (net, boxes) in enumerate(locations.items()):
                source = destination / f"pad_source_{index}.csv"
                potential = 0 if net in grounds else voltage
                source.write_text("".join(f"{x},{y},{size},{potential}\n" for x, y, size in boxes))
                sources[net] = str(source)
            config = config.copy(VSRC_LOC_FILES=sources)
        powers, grounds_analysed = analysis_nets(config)
        nets = powers + grounds_analysed
        if merge_nets is not None and len(nets) > 1:
            parts = []
            for net in nets:
                directory = destination / f"net_{net}"
                directory.mkdir(parents=True, exist_ok=True)
                sources = config.get("VSRC_LOC_FILES") or {}
                single = config.copy(VDD_NETS=[net] if net in powers else [],
                                     GND_NETS=[net] if net in grounds_analysed else [],
                                     VSRC_LOC_FILES={net: sources[net]} if net in sources else None)
                alone = kwargs
                if net in grounds_analysed and powers:
                    alone = {**kwargs, "env": {**kwargs.get("env", {}), "VIBEIC_PSM_POWER_NETS": " ".join(powers)}}
                parts.append(_run_native(step, report_class, single, state_in, alone, directory))
            emitted = merge_nets(parts, destination, corner, nets)
        else:
            emitted = _run_native(step, report_class, config, state_in, kwargs, destination)[0]
        return {"voltage": voltage, "metrics": emitted, "directory": destination}

    rows = _corners_side_by_side(solve, corners) if side_by_side else map(solve, corners)
    return dict(zip(corners, rows))


def _run_native(step, report_class, config, state_in, kwargs, destination):
    emitted, extras = {}, {}

    class Observed(report_class):
        def run(self, *args, **kwargs):
            views, updates = super().run(*args, **kwargs)
            emitted.update(updates)
            extras.update(getattr(self, "net_merge_inputs", {}))
            return views, updates

    native = Observed(config, state_in)
    working_directory = Path.cwd()
    try:
        os.chdir(destination)
        native.start(toolbox=step.toolbox, step_dir=str(destination), **kwargs)
    finally:
        os.chdir(working_directory)
    return emitted, destination, extras


@Step.factory.register()
class IRDropCorners(IRDropReport):
    id = "VibeIC.IRDropCorners"
    name = "IR drop at every STA corner"
    long_name = name
    report_class = NetIRDropReport
    merge_nets = staticmethod(merge_ir_nets)

    def run(self, state_in, **kwargs):
        summaries, metrics = {}, {}
        for corner, row in every_corner(self, self.report_class, state_in, kwargs,
                                        merge_nets=self.merge_nets).items():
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
        from timing_corner_coverage import supply_analysis_corners
        from flow_power_basis import corner_libraries
        metrics, percentages, bounds, scaled = {}, [], [], False
        selected, selected_scaled = [], []
        liberty = {}
        for corner in supply_analysis_corners(self.config):
            files = corner_libraries(self.config, corner)[:1]
            liberty[corner] = (float(self.toolbox.get_lib_voltage(str(files[0]))), files[0]) if files else None
        known = {corner: item for corner, item in liberty.items() if item}
        lowest = min(volts for volts, _ in known.values()) if known else None
        slow = [corner for corner, item in known.items() if item[0] == lowest]
        minimum, declared = declared_supply_minimum(self.config.get("DESIGN_DIR"))
        pads = {corner: minimum for corner in slow} if minimum is not None else {}
        rows = every_corner(self, self.report_class, state_in, kwargs, pad_supply=pads, side_by_side=True)
        sampled = any('vibeic__ir_selected__coverage_complete' in row['metrics'] for row in rows.values())
        complete = all(row['metrics'].get('vibeic__ir_selected__coverage_complete') == 1
                       for row in rows.values()) if sampled else True
        for corner, row in rows.items():
            emitted = row["metrics"]
            if 'vibeic__ir_selected__genuine_drop__worst' in emitted:
                selected.append(float(emitted['vibeic__ir_selected__genuine_drop__worst']) / float(row['voltage']) * 100)
            if emitted.get('vibeic__ir_selected__scaled_static_bound') and 'vibeic__ir_selected__drop__worst' in emitted:
                selected_scaled.append(float(emitted['vibeic__ir_selected__drop__worst']) / float(row['voltage']) * 100)
            if "vibeic__ir_dynamic__drop__worst" in emitted:
                percentages.append(float(emitted["vibeic__ir_dynamic__drop__worst"]) / float(row["voltage"]) * 100)
            if "vibeic__ir_dynamic_bound__drop__worst" in emitted:
                bounds.append(float(emitted["vibeic__ir_dynamic_bound__drop__worst"]) / float(row["voltage"]) * 100)
            scaled |= bool(emitted.get("vibeic__ir_dynamic__scaled_static_bound"))
            metrics.update({f"{key}__corner:{corner}": value for key, value in emitted.items()})
        if percentages and not sampled:
            key = ("vibeic__ir_dynamic__drop__worst__pct" if len(percentages) == len(rows)
                   else "vibeic__ir_dynamic__partial_corner__worst__pct")
            metrics[key] = max(percentages)
        metrics["vibeic__ir_dynamic__corner__count"] = len(percentages)
        if sampled:
            metrics['vibeic__ir_selected__coverage_complete'] = int(complete)
            metrics['vibeic__ir_selected__full_trace_mean'] = int(any(
                row['metrics'].get('vibeic__ir_selected__full_trace_mean') for row in rows.values()))
            metrics['vibeic__ir_selected__per_supply_overrides'] = int(any(
                row['metrics'].get('vibeic__ir_selected__per_supply_overrides') for row in rows.values()))
        if selected:
            metrics['vibeic__ir_selected__drop__worst__pct'] = max(selected)
        if selected_scaled:
            metrics['vibeic__ir_selected__scaled_static_bound__worst__pct'] = max(selected_scaled)
        if bounds:
            # Solved only at corners with an on-die capacitance (see the per-corner metrics).
            metrics["vibeic__ir_dynamic_bound__drop__worst__pct"] = max(bounds)
            metrics["vibeic__ir_dynamic_bound__corner__count"] = len(bounds)
        metrics["vibeic__ir_dynamic__scaled_static_bound"] = int(scaled)
        if minimum is None:
            coverage = {"state": "NOT_MEASURED", "reason": f"no declared pad supply minimum: {declared}"}
        else:
            findings = droop_timing_coverage(
                rows, lowest, slow, {corner: f"declared minimum ({declared})" for corner in slow},
                any(liberty_voltage_scaling(path) for _, path in known.values()))
            states = {row["state"] for row in findings.values()}
            coverage = {"state": "COVERED" if states == {"COVERED"} else "NOT_MEASURED",
                        "declared_pad_minimum_v": minimum, "slow_corners": findings}
            if sampled:
                coverage.update(state='NOT_MEASURED', reason='selected-window observation only')
            worst = [row for row in findings.values() if "worst_instance_supply_v" in row]
            if worst and not sampled:
                metrics["vibeic__droop_timing__instance_supply__min_v"] = min(
                    row["worst_instance_supply_v"] for row in worst)
                metrics["vibeic__droop_timing__pad_floor_v"] = max(
                    row["pad_floor_for_slow_corner_v"] for row in worst)
        metrics["vibeic__droop_timing__covered"] = int(coverage["state"] == "COVERED")
        (Path(self.step_dir).resolve() / "droop_timing.json").write_text(
            json.dumps(coverage, cls=GenericDictEncoder, indent=2) + "\n")
        return {}, metrics


def selected_limit_checks(project, *, config=None, metrics=None):
    """A sample can disprove an original upper limit; it cannot prove acceptance."""
    from flow_engine import document_value, measure
    limit = document_value(project, {'kind': 'design_or_pdk', 'metric': 'ir__drop__dynamic__worst__pct'})
    if not isinstance(limit, dict) or limit.get('max') is None:
        return []
    checks = [
        {'metric': key, 'operator': 'within_declared_bounds',
         'limit': {'max': limit['max'], 'max_exclusive': limit.get('max_exclusive', False)},
         'reason': reason}
        for key, reason in (
            ('ir__drop__dynamic_selected__worst__pct',
             'A solved selected window violates the original full-trace upper limit.'),
            ('vibeic__ir_dynamic__partial_corner__worst__pct',
             'A measured transient corner violates the original dynamic upper limit.'))
        if key != 'vibeic__ir_dynamic__partial_corner__worst__pct'
        or not (metrics or {}).get('vibeic__ir_dynamic__scaled_static_bound')
    ]
    return [item for item in measure(checks, metrics or {}, config or {}, {'always': True})
            if item['status'] == 'FAIL']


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
    sampled = 'vibeic__ir_selected__coverage_complete' in result.metrics
    if sampled:
        percentage = None
        result.metrics.pop('vibeic__ir_dynamic__drop__worst__pct', None)
        result.metrics.pop('ir__drop__dynamic__worst__pct', None)
    selected = result.metrics.get('vibeic__ir_selected__drop__worst__pct')
    if selected is not None:
        result.metrics['ir__drop__dynamic_selected__worst__pct'] = selected
    selected_bound = result.metrics.get('vibeic__ir_selected__scaled_static_bound__worst__pct')
    if selected_bound is not None:
        result.metrics['ir__drop__selected_scaled_static_bound__worst__pct'] = selected_bound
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
    elif sampled:
        result.metrics['dynamic_model'] = 'selected_window_observation'
    elif dynamic is None or dynamic.get("status") != "FAIL":
        if dynamic is not None:
            result.native_steps.remove(dynamic)
        result.detail += (" Dynamic IR not measured: "
                          + ((dynamic or {}).get("detail") or "native transient IR produced no dynamic drop."))
    if sampled:
        result.detail += (" Selected-window observation; full-trace acceptance and timing coverage are"
                          " NOT_MEASURED; coverage_complete is scope metadata only."
                          + (" Unselected windows not solved." if not result.metrics['vibeic__ir_selected__coverage_complete'] else ""))
        result.detail += (" Mean basis: native OpenSTA full-trace instance_power. Per-supply native SPICE"
                          " interval mean overrides: " +
                          ('applied.' if result.metrics.get('vibeic__ir_selected__per_supply_overrides') else 'none.') +
                          " Source intervals and per-window results are in transient_ir.json.")
    bound = result.metrics.get("vibeic__ir_dynamic_bound__drop__worst__pct")
    if bound is not None:
        result.metrics["ir__drop__dynamic_vectorless_bound__worst__pct"] = bound
        result.detail += f" Vectorless dynamic IR bound {bound:.4g} % of the supply (no vectors)."
    if "vibeic__droop_timing__covered" in result.metrics:
        incomplete = sampled
        covered = bool(result.metrics["vibeic__droop_timing__covered"]) and not incomplete
        if incomplete:
            result.metrics.pop('droop_aware_timing_covered', None)
            result.metrics.pop('vibeic__droop_timing__pad_floor_v', None)
            result.metrics.pop('vibeic__droop_timing__instance_supply__min_v', None)
        else:
            result.metrics["droop_aware_timing_covered"] = int(covered)
        floor = result.metrics.get("vibeic__droop_timing__pad_floor_v")
        result.detail += (" Droop-aware timing: the slow-corner timing covers every instance at its own supply."
                          if covered else
                          " Droop-aware timing NOT_MEASURED (see droop_timing.json)"
                          + (f"; the slow corner would cover it with the pads at or above {floor:.4f} V." if floor
                             else "."))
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
