"""Native SPICE capacitance input for PSM, using its routed database."""
from decimal import Decimal
from collections.abc import Mapping
from pathlib import Path

from librelane.common import TclUtils
from librelane.state import DesignFormat
from librelane.steps.openroad import OpenROADStep
from librelane.steps import StepException


class NativeCapacitance(OpenROADStep):
    id = "Vibeic.NativeOnDieCapacitance"
    inputs = [DesignFormat.ODB]
    outputs = []

    def get_script_path(self):
        return str(Path(__file__).with_name("native_capacitance.tcl"))

    def run(self, state_in, *, activity, period_ns, pg_instances=(), prepare_only=False, **kwargs):
        from psm_native_capacitance import measure

        kwargs, env = self.extract_env(kwargs)
        sources = [str(path) for key in ("CELL_SPICE_MODELS", "PAD_SPICE_MODELS", "EXTRA_SPICE_MODELS")
                   for path in self.config.get(key) or []]
        env["_VIBEIC_CAP_DIR"] = str(self.step_dir)
        env["_VIBEIC_CAP_SOURCES"] = " ".join(TclUtils.escape(path) for path in sources)
        if pg_instances:
            spefs = self.toolbox.filter_views(self.config, state_in[DesignFormat.SPEF])
            if len(spefs) != 1:
                raise StepException("NOT_MEASURED: native supply-current inputs need one selected SPEF")
            env["CURRENT_SPEF_DEFAULT_CORNER"] = str(spefs[0])
            env["_VIBEIC_PG_INSTANCES"] = " ".join(TclUtils.escape(name) for name in pg_instances)
        views, metrics = super().run(state_in, env=env, **kwargs)
        libraries = []
        for key in ("LIB", "PAD_LIBS", "EXTRA_LIBS"):
            value = self.config.get(key)
            if value:
                libraries.extend(str(path) for path in (
                    self.toolbox.filter_views(self.config, value) if isinstance(value, Mapping) else value))
        result = measure(Path(self.step_dir), self.config, activity, period_ns,
                         sources, libraries, self.run_subprocess, prepare_only=prepare_only)
        if result is not None:
            metrics["vibeic__on_die_capacitance__total"] = Decimal(str(result["total_capacitance_f"]))
        return views, metrics
