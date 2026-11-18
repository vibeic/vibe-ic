"""Step 24's custom steps: the IR gate and the fork's transient solve.

`Vibeic.IRDropChecker` fails a LibreLane run unless every declared supply net
was analysed and the worst static IR drop over ALL of them is within the
declared budget (`ir_rules`, the same function vibe-ic's host-side judge
applies).  `Vibeic.TransientIR` runs the vibeic/OpenROAD fork's
`analyze_power_grid -transient` on `OpenROAD.IRDropReport`'s basis and reads
it with `dynamic_ir_vectored_emit`'s own parsers (`transient`).  Shipped with
the plugin: they are vibe-ic's gate and vibe-ic's fork command, not changes to
LibreLane.
"""
from __future__ import annotations

import json
import os
import sys
import zlib
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from subprocess import CalledProcessError
from typing import Dict, Optional, Tuple

from librelane.common import GenericDictEncoder
from librelane.config import Variable
from librelane.state import DesignFormat, State
from librelane.steps.openroad import OpenROADStep
from librelane.steps.step import MetricsUpdate, Step, StepError, StepException, ViewsUpdate

from .ir_rules import ir_findings
from .transient import (transient_blocks, transient_findings, vectorless_bound_basis,
                        vectorless_bound_findings)

__all__ = ["IRDropChecker", "TransientIR", "WindowedTransientIR"]


@Step.factory.register()
class IRDropChecker(Step):
    """Fails unless every declared supply net was analysed and the worst
    static IR drop over ALL of them is within the declared budget.

    Reads the per-net PSM metrics `OpenROAD.IRDropReport` leaves in the
    state; never the first-net-only `ir__drop__worst`.  An undeclared
    budget or an undetermined supply voltage fails as NOT_MEASURED rather
    than passing.
    """

    id = "Vibeic.IRDropChecker"
    name = "vibe-ic IR Drop Checker"
    long_name = "vibe-ic static IR budget and net-coverage checker"
    inputs = []
    outputs = []

    config_vars = [
        Variable(
            "VIBEIC_IR_BUDGET_PCT",
            Optional[Decimal],
            "Static IR budget as a percent of the supply voltage, from "
            "the design's declaration (vibe-ic pdk.ir_budget_pct, else "
            "ir_drop_budget_check's documented default).",
        ),
    ]

    def run(self, state_in: State, **kwargs) -> Tuple[ViewsUpdate, MetricsUpdate]:
        libs = self.toolbox.filter_views(self.config, self.config.get("LIB", self.config.get("CELL_LIBS")))
        supply = self.toolbox.get_lib_voltage(str(libs[0])) if libs else None
        budget = self.config.get("VIBEIC_IR_BUDGET_PCT")
        doc = ir_findings(dict(state_in.metrics), self.config.get("VDD_NETS") or [],
                          self.config.get("GND_NETS") or [],
                          float(supply) if supply else None,
                          float(budget) if budget is not None else None)
        if doc["verdict"] != "PASS":
            self.err(f"IR {doc['verdict']}: {doc.get('reason')}")
            raise StepError(f"vibe-ic IR {doc['verdict']}: {doc.get('reason')}")
        metrics: MetricsUpdate = {
            "vibeic__ir__analysed_net__count": len(doc["analysed_nets"]),
            "vibeic__ir__drop__worst__pct": Decimal(str(round(doc["worst_drop_pct"], 6))),
            "vibeic__ir__budget__pct": Decimal(str(doc["budget_pct"])),
        }
        return {}, metrics


@Step.factory.register()
class TransientIR(OpenROADStep):
    """The vibeic/OpenROAD fork's `analyze_power_grid -transient` on every
    VDD and GND net, on IRDropReport's basis (ODB, SDC, SPEF, resistance,
    sources). Native GLS activity supplies sampled instance currents and
    the simulation duration; otherwise the solver uses the SDC clock and
    its vectorless profile. With no on-die capacitance the solve is
    quasi-static. With a decap it is genuine only when every net's droop is
    measurably below its quasi-static reference (`decap_effect`). Missing dynamic data or a decap
    the solve did not model as declared stays NOT_MEASURED.
    """

    windowed = False

    @staticmethod
    def _aborted(exc):
        import signal
        code = getattr(getattr(exc, 'underlying_error', None) or exc, 'returncode', None)
        return ((isinstance(code, int) and (code < 0 or code in {128 + int(s) for s in signal.valid_signals()}))
                or 'killed by signal' in str(exc) or 'Interrupted (SIG' in str(exc))

    id = "Vibeic.TransientIR"
    name = "vibe-ic Transient IR"
    long_name = "vibe-ic transient (dynamic) IR drop, OpenROAD PSM fork"
    inputs = [DesignFormat.ODB, DesignFormat.SPEF]
    outputs = []

    config_vars = OpenROADStep.config_vars + [
        Variable("VIBEIC_ACTIVITY_MANIFEST", Optional[Path],
                 "Native gate-level activity.json with a passing VCD and DUT scope. "
                 "When supplied, solve native instance currents; Step79 selects power windows."),
        Variable("VSRC_LOC_FILES", Optional[Dict[str, Path]],
                 "Map of power and ground nets to PSM location files."),
        Variable("VIBEIC_PAD_SUPPLY_V", Optional[Decimal],
                 "Supply held at the pads for this solve, from the declared operating range; "
                 "None holds the pads at the corner's Liberty voltage."),
        Variable("VIBEIC_TRANSIENT_STEPS", Optional[int],
                 "Time steps per period for the transient solve."),
        Variable("VIBEIC_DECAP_CAP", Optional[Decimal],
                 "On-die decoupling capacitance in farads, passed to the tool "
                 "in the session's capacitance unit and read back; each net "
                 "is also solved quasi-static as the reference its effect is "
                 "measured against. None prepares native cell/model capacitance "
                 "when gate-level activity is available; otherwise quasi-static."),
    ]

    def run_subprocess(self, cmd, *args, **kwargs):
        from psm_activity_current import run_psm_subprocess
        return run_psm_subprocess(self, super().run_subprocess, cmd, *args, **kwargs)

    def get_script_path(self):
        return os.path.join(os.path.dirname(__file__), "transient_ir.tcl")

    def run(self, state_in: State, **kwargs) -> Tuple[ViewsUpdate, MetricsUpdate]:
        import dynamic_ir_vectored_emit as dyn  # the emitter's own readers
        kwargs, env = self.extract_env(kwargs)
        spefs = self.toolbox.filter_views(self.config, state_in[DesignFormat.SPEF])
        if len(spefs) != 1:
            raise StepException(f"NOT_MEASURED: expected one SPEF for the default corner, got {len(spefs)}")
        libs = self.toolbox.filter_views(self.config, self.config.get("LIB", self.config.get("CELL_LIBS")))
        voltage = self.toolbox.get_lib_voltage(str(libs[0])) if libs else None
        if not voltage:
            raise StepException("NOT_MEASURED: no supply voltage from the library")
        liberty_voltage = voltage
        if self.config.get("VIBEIC_PAD_SUPPLY_V") is not None:
            voltage = self.config["VIBEIC_PAD_SUPPLY_V"]
        sdc = state_in.get(DesignFormat.SDC) or self.config.get("PNR_SDC_FILE")
        period, period_source = dyn.derive_period_ns(Path(str(sdc)) if sdc else None)
        clock_period, clock_source = period, period_source
        pg_cells = {}
        env["LIB_VOLTAGE"] = str(voltage)
        env["CURRENT_SPEF_DEFAULT_CORNER"] = str(spefs[0])
        env["_VIBEIC_PERIOD"] = str(period)
        from psm_activity_current import previous_gls_activity
        activity_file = self.config.get("VIBEIC_ACTIVITY_MANIFEST") or previous_gls_activity(
            self.config.get("DESIGN_DIR"), self.config.get("DEFAULT_CORNER"))
        activity, selection, vector_problem = {}, None, None
        if activity_file:
            try:
                import gzip
                import shutil
                from psm_activity_current import window_power_tcl

                record = json.loads(Path(str(activity_file)).read_text())
                if not isinstance(record, dict):
                    raise StepException('NOT_MEASURED: activity manifest is not an object')
                activity = record
                if activity.get("status") != "PASS" or not activity.get("scope_verified"):
                    raise StepException("NOT_MEASURED: gate-level activity has no passing DUT-scoped VCD")
                from psm_activity_current import pg_current_cells
                current_libraries = list(libs)
                for key in ("PAD_LIBS", "EXTRA_LIBS"):
                    value = self.config.get(key)
                    if value:
                        current_libraries.extend(self.toolbox.filter_views(self.config, value)
                                                 if isinstance(value, Mapping) else value)
                pg_cells = pg_current_cells(state_in.get("pnl"), current_libraries)
                if activity.get("sdc"):
                    period, period_source = dyn.derive_period_ns(Path(activity["sdc"]))
                    clock_period, clock_source = period, period_source
                if period_source == "default_fallback":
                    raise StepException("NOT_MEASURED: native GLS activity has no resolved SDC clock period")
                waveform = Path(activity["vcd"])
                if not waveform.is_absolute():
                    waveform = Path(str(activity_file)).parent / waveform
                if waveform.suffix == ".gz":
                    uncompressed = Path(self.step_dir) / "activity.vcd"
                    partial = uncompressed.with_suffix(".vcd.tmp")
                    try:
                        with gzip.open(waveform, "rb") as source, partial.open("wb") as output:
                            shutil.copyfileobj(source, output)
                        partial.replace(uncompressed)
                    finally:
                        partial.unlink(missing_ok=True)
                    waveform = uncompressed
                if self.windowed:
                    from psm_window_select import trace_details
                    trace_details(waveform, activity["scope"], activity)
                need_capacitance = self.config.get("VIBEIC_DECAP_CAP") is None
                native_directory = Path(self.step_dir) / "native_capacitance"
                if need_capacitance or pg_cells:
                    from .native_capacitance import NativeCapacitance
                    from librelane_contract import Refusal

                    native = NativeCapacitance(self.config, state_in)
                    options = {"pg_instances": list(pg_cells), "prepare_only": True} if pg_cells else {}
                    try:
                        measured = native.start(toolbox=self.toolbox,
                            step_dir=str(native_directory),
                            activity=dict(activity, vcd=str(waveform)), period_ns=period, **options)
                    except Refusal as exc:
                        if pg_cells and exc.code == "LL_SPICE_DEVICE_UNMODELLED":
                            raise StepException(f"NOT_MEASURED: {exc}") from exc
                        raise
                    if pg_cells:
                        from psm_pg_current import replay_inputs, UnknownActivityInput
                        try:
                            for instance, cell in pg_cells.items():
                                replay_inputs(native_directory, cell["library"], dict(activity, vcd=str(waveform)), instance)
                        except UnknownActivityInput:
                            from psm_activity_interval import after_initial_reset
                            activity = after_initial_reset(self.config["DESIGN_DIR"], dict(activity, vcd=str(waveform)),
                                Path(self.step_dir) / "operating-activity.vcd")
                            waveform = Path(activity["vcd"])
                            (Path(self.step_dir) / "analysis-interval.json").write_text(json.dumps(activity["analysis_interval"], indent=2) + "\n")
                            for instance, cell in pg_cells.items():
                                replay_inputs(native_directory, cell["library"], activity, instance)
                    if need_capacitance:
                        if pg_cells:
                            from psm_native_capacitance import measure
                            sources = [str(path) for key in ("CELL_SPICE_MODELS", "PAD_SPICE_MODELS", "EXTRA_SPICE_MODELS")
                                       for path in self.config.get(key) or []]
                            capacitance = Decimal(str(measure(native_directory, self.config,
                                dict(activity, vcd=str(waveform)), period, sources, current_libraries,
                                self.run_subprocess)["total_capacitance_f"]))
                        else:
                            capacitance = measured.metrics["vibeic__on_die_capacitance__total"]
                        self.config = self.config.copy(VIBEIC_DECAP_CAP=capacitance)
                        env["VIBEIC_DECAP_CAP"] = str(capacitance)
                if self.windowed:
                    from psm_window_select import rank_inputs, selected_activity
                    from .transient import BOUND_PERIODS
                    ranking_dir = Path(self.step_dir) / "window-ranking"
                    try:
                        rank_env, rank_info = rank_inputs(waveform, activity["scope"], period, ranking_dir, context_periods=BOUND_PERIODS, activity=activity)
                        WindowPowerRank(self.config, state_in).start(toolbox=self.toolbox,
                            step_dir=str(ranking_dir), env={**env, **rank_env})
                        selection = selected_activity(rank_info, ranking_dir)
                    except ValueError as exc:
                        raise StepException(f"NOT_MEASURED: native power window selection: {exc}") from exc
                else:
                    selection = {"windows": [{"index": None, "vcd": str(waveform)}]}
                steps = self.config.get("VIBEIC_TRANSIENT_STEPS")
                options = {"exclude_instances": pg_cells} if pg_cells else {}
                settings = []
                from librelane.common import TclUtils
                for window in selection["windows"]:
                    window_dir = (Path(self.step_dir) if window["index"] is None
                                  else Path(self.step_dir) / f"window-{window['index']}")
                    window_dir.mkdir(exist_ok=True)
                    profile_script, profile = window_power_tcl(
                        window["vcd"], activity["scope"], float(voltage), period,
                        100 if steps is None else steps, window_dir, **options)
                    if not self.windowed and activity.get('analysis_interval'):
                        profile['analysis_interval'] = activity['analysis_interval']
                    window_env = {
                        "_VIBEIC_ACTIVITY_CURRENT_TCL": str(window_dir / "activity-current.tcl"),
                        "_VIBEIC_ACTIVITY_CURRENT_FILE": str(window_dir / "instance-current.txt"),
                        "_VIBEIC_ACTIVITY_MEAN_POWER": str(window_dir / "mean-power.tcl"),
                        "_VIBEIC_ACTIVITY_STEPS": str(profile["windows"]),
                        "_VIBEIC_PERIOD": str(Decimal(profile["duration_s"]) * Decimal("1e9"))}
                    if pg_cells:
                        from psm_pg_current import characterize_currents, merge_current_tcl
                        nets = [*(self.config.get("VDD_NETS") or []), *(self.config.get("GND_NETS") or [])]
                        files = characterize_currents(native_directory, pg_cells,
                            dict(activity, vcd=window["vcd"]), profile, nets,
                            window_dir / "per_supply", float(voltage), self.run_subprocess)
                        merge_script, mapping = merge_current_tcl(files, window_dir / "instance-current.txt", window_dir)
                        profile_script += merge_script
                        window_env["_VIBEIC_NET_CURRENT_FILES"] = " ".join(TclUtils.escape(item) for pair in mapping.items() for item in pair)
                        window_env["_VIBEIC_NET_MEAN_POWER"] = " ".join(
                            TclUtils.escape(item) for net, paths in files.items() for item in (net, paths["mean"]))
                        profile["per_supply"] = files
                        profile["model"] = "OpenSTA Liberty window power with native per-supply SPICE charge for multi-supply cells"
                    (window_dir / "activity-current.tcl").write_text(profile_script)
                    (window_dir / "activity-current.json").write_text(json.dumps(profile, cls=GenericDictEncoder, indent=2) + "\n")
                    setting = window_dir / "settings.tcl"
                    setting.write_text("\n".join(f"set ::env({key}) {TclUtils.escape(value)}" for key, value in window_env.items()) + "\n")
                    settings.append(str(setting))
                if self.windowed:
                    env["_VIBEIC_FULL_TRACE_MEAN_POWER"] = str(ranking_dir / "full-mean-power.tcl")
                    selection["mean_power_basis"] = "native OpenSTA full-trace mean; native per-supply SPICE interval overrides when present"
                    env["_VIBEIC_ACTIVITY_WINDOW_SETTINGS"] = " ".join(TclUtils.escape(path) for path in settings)
                    period_source = "selected native-power windows of the gate-level VCD"
                else:
                    env.update(window_env)
                    period = Decimal(profile["duration_s"]) * Decimal("1e9")
                    period_source = ("input-declared operating VCD interval" if activity.get('analysis_interval')
                                     else "full gate-level VCD duration")

            # BadGzipFile is an OSError; a cut stream can also raise EOFError.
            except (EOFError, OSError, zlib.error, ValueError, KeyError, TypeError, StepError, CalledProcessError) as exc:
                if self._aborted(exc):
                    raise StepException(f'NOT_MEASURED: native process aborted: {exc}') from exc
                if not self.windowed or (isinstance(exc, (StepError, CalledProcessError)) and
                        (not isinstance(exc, StepException) or not str(exc).startswith('NOT_MEASURED:'))):
                    raise
                vector_problem = str(exc)
                env = {key:value for key,value in env.items() if not key.startswith('_VIBEIC_ACTIVITY_')
                       and key != '_VIBEIC_FULL_TRACE_MEAN_POWER'}
                env['_VIBEIC_BOUND_ONLY'] = '1'

        else:
            # No trace at this corner: no dynamic measurement. Only the vectorless bound is
            # solved, on this corner's on-die capacitance, measured with another corner's
            # trace input states when the design has one.
            env["_VIBEIC_BOUND_ONLY"] = "1"
            from psm_activity_current import any_gls_activity, pg_current_cells
            current_libraries = list(libs)
            for key in ("PAD_LIBS", "EXTRA_LIBS"):
                value = self.config.get(key)
                if value:
                    current_libraries.extend(self.toolbox.filter_views(self.config, value)
                                             if isinstance(value, Mapping) else value)
            pg_cells = pg_current_cells(state_in.get("pnl"), current_libraries)
            trace = any_gls_activity(self.config.get("DESIGN_DIR"))
            if self.config.get("VIBEIC_DECAP_CAP") is None and trace and not pg_cells \
                    and clock_source == "sdc_create_clock":
                import gzip
                import shutil
                from .native_capacitance import NativeCapacitance
                other = json.loads(Path(str(trace)).read_text())
                waveform = Path(other["vcd"])
                if not waveform.is_absolute():
                    waveform = Path(str(trace)).parent / waveform
                if waveform.suffix == ".gz":
                    uncompressed = Path(self.step_dir) / "bias-activity.vcd"
                    with gzip.open(waveform, "rb") as source, uncompressed.open("wb") as output:
                        shutil.copyfileobj(source, output)
                    waveform = uncompressed
                measured = NativeCapacitance(self.config, state_in).start(
                    toolbox=self.toolbox, step_dir=str(Path(self.step_dir) / "native_capacitance"),
                    activity=dict(other, vcd=str(waveform)), period_ns=clock_period)
                capacitance = measured.metrics["vibeic__on_die_capacitance__total"]
                self.config = self.config.copy(VIBEIC_DECAP_CAP=capacitance)
                env["VIBEIC_DECAP_CAP"] = str(capacitance)
        steps = self.config.get("VIBEIC_TRANSIENT_STEPS") or 100
        decap = self.config.get("VIBEIC_DECAP_CAP")
        bound = vectorless_bound_basis(clock_period, clock_source, steps, pg_cells, decap)
        if bound.get("state") == "SOLVED":
            env["_VIBEIC_BOUND_PERIOD"] = str(clock_period)
            env["_VIBEIC_BOUND_STEPS"] = str(steps)
            env["_VIBEIC_BOUND_PERIODS"] = str(bound["periods"])
        try:
            views, metrics = super().run(state_in, env=env, **kwargs)
        except (StepError, CalledProcessError) as exc:
            if self._aborted(exc) or "analyze_power_grid -instance_current_file is not a known keyword or flag." in str(exc):
                raise StepException(f"NOT_MEASURED: {exc}") from exc
            raise
        report = open(os.path.join(self.step_dir, "transient_ir.rpt")).read()
        nets = [*(self.config.get("VDD_NETS") or []), *(self.config.get("GND_NETS") or [])]
        nets = list(dict.fromkeys([*nets, *(net for kind, net in transient_blocks(report) if kind == "psm")]))
        if activity_file and not vector_problem:
            doc = transient_findings(report, nets, float(voltage), period, period_source,
                                     decap_f=float(decap) if decap is not None else None,
                                     selection=selection if self.windowed else None)
        else:
            doc = {"verdict": "NOT_MEASURED", "per_net": {}, "scaled_static_bound": False,
                   "reason": vector_problem or "no gate-level trace at this corner: a vectorless current profile is "
                             "not a dynamic measurement (the vectorless bound is reported instead)"}
        if activity_file and self.windowed:
            doc["window_selection"] = selection
            doc["measurement_scope"] = "worst of solved windows; unselected intervals are not solved"
        bound_report = Path(self.step_dir) / "transient_ir_bound.rpt"
        doc["vectorless_bound"] = vectorless_bound_findings(
            bound, bound_report.read_text() if bound_report.is_file() else "", nets, doc,
            vector_run=bool(activity_file and not vector_problem))
        if activity_file and activity.get("analysis_interval"):
            doc["analysis_interval"] = activity["analysis_interval"]
        selected = bool(activity_file and self.windowed)
        published = doc
        if selected:
            published = {'verdict': 'OBSERVED' if doc['verdict'] == 'MEASURED' else 'NOT_MEASURED',
                'selected_observation': {key:value for key,value in doc.items()
                                         if key not in ('window_selection','vectorless_bound')},
                'window_selection': selection, 'vectorless_bound': doc['vectorless_bound'],
                'coverage_complete': bool(selection and selection.get('coverage_complete')),
                'reason': vector_problem or 'selected-window observation only; full-trace dynamic IR not measured'}
        with open(os.path.join(self.step_dir, "transient_ir.json"), "w") as stream:
            json.dump(published, stream, indent=2, cls=GenericDictEncoder)
        if selected:
            # Native PSM metrics from individual solves are never global maxima.
            metrics = {key:value for key,value in metrics.items()
                       if 'design_powergrid__' not in key or
                       ('__window:' in key and doc['verdict'] == 'MEASURED')}
            metrics['vibeic__ir_selected__coverage_complete'] = int(bool(selection and selection.get('coverage_complete')))
            metrics['vibeic__ir_selected__full_trace_mean'] = int(bool(selection))
            metrics['vibeic__ir_selected__per_supply_overrides'] = int(bool(pg_cells) and
                not vector_problem and doc['verdict'] == 'MEASURED')
        if doc['verdict'] != 'MEASURED' and activity_file and not self.windowed:
            raise StepException(f"NOT_MEASURED: vibe-ic transient IR: {doc['reason']}")
        prefix = 'vibeic__ir_selected' if selected else 'vibeic__ir_dynamic'
        for net, row in doc['per_net'].items():
            metrics[f'{prefix}__drop__worst__net:{net}'] = Decimal(str(row['dynamic_drop_v']))
        if doc['verdict'] == 'MEASURED':
            metrics[f'{prefix}__drop__worst'] = Decimal(str(doc['worst_dynamic_drop_v']))
            if selected and 'genuine_selected_drop_v' in doc:
                metrics['vibeic__ir_selected__genuine_drop__worst'] = Decimal(str(doc['genuine_selected_drop_v']))
        metrics[f'{prefix}__scaled_static_bound'] = int(doc.get('scaled_static_bound', False))
        if doc["vectorless_bound"]["state"] == "SOLVED":
            for net, row in doc["vectorless_bound"]["per_net"].items():
                metrics[f"vibeic__ir_dynamic_bound__drop__worst__net:{net}"] = Decimal(str(row["drop_v"]))
            metrics["vibeic__ir_dynamic_bound__drop__worst"] = Decimal(
                str(doc["vectorless_bound"]["worst_drop_v"]))
        metrics["vibeic__ir_dynamic__scaled_static_bound"] = int(doc.get("scaled_static_bound", False))
        metrics["vibeic__ir_dynamic__pad_supply_v"] = Decimal(str(voltage))
        metrics["vibeic__ir_dynamic__liberty_v"] = Decimal(str(liberty_voltage))
        return views, metrics


@Step.factory.register()
class WindowedTransientIR(TransientIR):
    """Step79's bounded measurement; full-profile consumers retain TransientIR."""
    id = "Vibeic.WindowedTransientIR"
    windowed = True


class WindowPowerRank(OpenROADStep):
    id = "Vibeic.IRWindowPowerRank"
    name = "Native power window ranking"
    long_name = name
    inputs = TransientIR.inputs
    outputs = []
    config_vars = TransientIR.config_vars

    def get_script_path(self):
        return os.path.join(os.path.dirname(__file__), "ir_window_rank.tcl")
