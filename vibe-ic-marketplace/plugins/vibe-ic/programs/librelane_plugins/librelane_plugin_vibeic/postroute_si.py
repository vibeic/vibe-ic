"""Bounded SI repair using fresh native routed measurements after every move."""
import json
import math
from pathlib import Path

from librelane.common import Path as NativePath
from librelane.state import DesignFormat
from librelane.steps import Step, StepException

from flow_ic_checks import SignalIntegrity, timing_folder
from path_spice_tool import worst_setup_corner
from .postroute_repair import _unique_config_vars
from .postroute_sizing import PostRouteSizing


_ROUTE = tuple(Step.factory.get(name) for name in (
    "OpenROAD.DetailedPlacement", "OpenROAD.GlobalRouting",
    "OpenROAD.DetailedRouting", "OpenROAD.FillInsertion", "OpenROAD.RCX",
    "OpenROAD.STAPostPNR", "OpenROAD.CheckAntennas"))


@Step.factory.register()
class PostRouteSIClosure(Step):
    id = "Vibeic.PostRouteSIClosure"
    name = "Converge routed SI timing"
    inputs = [*SignalIntegrity.inputs, DesignFormat.ODB]
    outputs = list(dict.fromkeys(fmt for child in (PostRouteSizing, *_ROUTE)
                                 for fmt in child.outputs))
    config_vars = _unique_config_vars(PostRouteSizing, *_ROUTE, SignalIntegrity)
    max_iterations = 3

    def _start_child(self, child, state, folder, config=None):
        step = child(self.config if config is None else config, state)
        return step.start(toolbox=self.toolbox, step_dir=str(Path(self.step_dir) / folder))

    def _measure(self, state, folder):
        measured = self._start_child(SignalIntegrity, state, folder)
        report = json.loads((Path(self.step_dir) / folder / "si_mcf_sta.json").read_text())
        slacks = [report["corners"][kind]["worst_slack_after_ns"]
                  for kind in ("setup", "hold")]
        if any(not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in slacks):
            raise StepException("NOT_MEASURED: native SI slack is missing")
        corner = worst_setup_corner(timing_folder(measured))
        spefs = {corner: NativePath(report["corners"]["setup"]["bounded_spef"])}
        return measured, spefs, min(slacks)

    def _repair(self, state, spefs, iteration):
        config = self.config.copy(VIBEIC_PRR_SETUP_SPEFS=spefs)
        prefix = f"{iteration:02d}"
        candidate = self._start_child(PostRouteSizing, state, prefix + "-sizing", config)
        if candidate.metrics["vibeic__postroute__changed"] == 0:
            return None
        for child in _ROUTE:
            candidate = self._start_child(
                child, candidate, prefix + "-" + child.id.lower().replace(".", "_"), config)
        return candidate

    @staticmethod
    def _original_limits_hold(state):
        metrics = state.metrics
        return (all(float(metrics[key]) >= 0 for key in
                    ("timing__setup__ws", "timing__hold__ws"))
                and all(float(metrics[key]) == 0 for key in
                        ("route__drc_errors", "route__antenna_violation__count")))

    def run(self, state_in, **kwargs):
        best, spefs, score = self._measure(state_in, "00-si")
        for iteration in range(1, self.max_iterations + 1):
            if score >= 0:
                break
            candidate = self._repair(best, spefs, iteration)
            if candidate is None:
                break
            measured, next_spefs, next_score = self._measure(candidate, f"{iteration:02d}-si")
            print(f"SI iteration {iteration}: {score} -> {next_score} ns", flush=True)
            if not self._original_limits_hold(measured) or next_score <= score:
                break
            best, spefs, score = measured, next_spefs, next_score
        views = {fmt: best.get_by_df(fmt) for fmt in self.outputs
                 if best.get_by_df(fmt) is not None}
        return views, dict(best.metrics)
