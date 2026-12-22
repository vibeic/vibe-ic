from __future__ import annotations

import math
from pathlib import Path
import re

from librelane.steps import DefaultOutputProcessor, Step, StepError, StepException
from librelane.steps.openroad import IRDropReport

from em_current_density_check import (em_temperature_derating, judge_em_corners, native_limits,
                                      pdk_em_basis_temperature_c)
from flow_ir_corners import POWER_NET_VOLTAGES_TCL, IRDropCorners
from flow_signal_em import RCX_RULESETS, measure_corners


_SUMMARY_OPEN = "########## EM current-density signoff ##########"
_SUMMARY_CLOSE = "#" * 47
_IDENTITY_FIELDS = {"Net", "Corner"}
_SUMMARY_FIELDS = _IDENTITY_FIELDS | {
    "Segments checked", "With J-limit", "No J-limit (skipped)", "No area (skipped)",
    "Worst utilization", "Violations", "Verdict",
}


def _native_summaries(body: str):
    fields, opened = {}, False
    for line in body.splitlines():
        if line == _SUMMARY_OPEN:
            if fields or opened:
                yield fields, False
            fields, opened = {}, True
        elif line == _SUMMARY_CLOSE:
            yield fields, opened
            fields, opened = {}, False
        else:
            label, separator, value = line.partition(":")
            label = label.rstrip()
            if not separator or label not in _SUMMARY_FIELDS:
                continue
            # The tool writes identity first and verdict last. Either can
            # separate records when the native banners are missing.
            if ("Verdict" in fields
                    or (label in _IDENTITY_FIELDS and fields.keys() - _IDENTITY_FIELDS)):
                yield fields, False
                fields, opened = {}, False
            fields.setdefault(label, []).append(value.strip())
    if fields or opened:
        yield fields, False


def current_density_metrics(report: str, nets: list[str], corner: str, *, complete: bool = True) -> dict:
    blocks = re.split(r"^=== EM_NET (\S+) ===[ \t]*$", report, flags=re.M)
    tags = blocks[1::2]
    complete &= bool(nets) and len(nets) == len(set(nets)) and sorted(nets) == sorted(tags)
    counts, utilization = {}, []
    native_failed = False
    for tag, body in zip([None, *tags], blocks[::2]):
        records = list(_native_summaries(body))
        complete &= len(records) == (0 if tag is None else 1)
        for fields, bounded in records:
            reported_nets = set(filter(None, fields.get("Net", [])))
            reported_corners = set(filter(None, fields.get("Corner", [])))
            net = tag
            if net is None and len(reported_nets) == 1:
                net = next(iter(reported_nets))
            identified = reported_nets == {net} and reported_corners == {corner}
            # A sole tagged record can use the invocation's identity to salvage a
            # failure. An explicitly foreign identity always excludes that record.
            fallback = (tag is not None and len(records) == 1
                        and reported_nets <= {tag} and reported_corners <= {corner})
            if net not in nets or not (identified or fallback):
                complete = False
                continue
            observed_counts = [int(value) for value in fields.get("Violations", []) if value.isdecimal()]
            if observed_counts:
                counts[net] = max(counts.get(net, 0), *observed_counts)
            native_failed |= "FAIL" in fields.get("Verdict", [])
            percentages = []
            for value in fields.get("Worst utilization", []):
                try:
                    percent = float(value[:-1]) if value.endswith("%") else math.nan
                except ValueError:
                    continue
                if math.isfinite(percent) and percent >= 0:
                    percentages.append(percent)
            utilization.extend(percentages)
            complete &= (bounded and identified and fields.keys() == _SUMMARY_FIELDS
                         and all(len(values) == 1 for values in fields.values())
                         and len(observed_counts) == len(percentages) == 1
                         and fields["No J-limit (skipped)"] == fields["No area (skipped)"] == ["0"]
                         and fields["Segments checked"][0].isdecimal()
                         and int(fields["Segments checked"][0]) > 0
                         and fields["Segments checked"] == fields["With J-limit"]
                         and fields["Verdict"] == ["FAIL" if any(observed_counts) else "PASS"])
    metrics = {}
    if complete or any(counts.values()):
        metrics["em_violations"] = sum(counts.values())
    worst = max(utilization, default=None)
    if worst is not None:
        if complete or worst > 100:
            metrics["em_worst_utilization_pct"] = worst
        else:
            metrics["em_partial_worst_utilization_pct"] = worst
    if native_failed and not any(counts.values()) and (worst is None or worst <= 100):
        raise StepError("Native current-density report verdict is FAIL without a numeric defect summary")
    return metrics


class CurrentDensityOutputProcessor(DefaultOutputProcessor):
    """Capture this invocation's native summary from stdout."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.em_lines = []
        self.report_name = None
        self.em_started = self.em_finished = 0
        self.unpaired_close = False

    def process_line(self, line):
        if line.startswith("%OL_CREATE_REPORT "):
            self.report_name = line.removeprefix("%OL_CREATE_REPORT ").strip()
            self.em_started += self.report_name == "em.rpt"
        elif line.startswith("%OL_END_REPORT"):
            if self.report_name == "em.rpt":
                self.em_finished += line.strip() == "%OL_END_REPORT"
            elif self.report_name is None:
                self.unpaired_close = True
            self.report_name = None
        elif self.report_name == "em.rpt":
            self.em_lines.append(line)
        return super().process_line(line)

    def result(self):
        # LibreLane collects output before checking the child exit and alerts.
        self.step._em_output = ("".join(self.em_lines),
                                self.em_started == self.em_finished == 1 and not self.unpaired_close)
        return super().result()


class CurrentDensityReport(IRDropReport):
    output_processors = [*IRDropReport.output_processors[:-1], CurrentDensityOutputProcessor]

    def get_script_path(self):
        return str(Path(self.step_dir) / "current_density.tcl")

    def run(self, state_in, **kwargs):
        root = Path(self.step_dir).resolve()
        lefs = self.toolbox.filter_views(self.config, self.config["TECH_LEFS"], timing_corner="nom_")
        if len(lefs) != 1:
            raise StepException("NOT_MEASURED: native EM needs the nominal PDK technology LEF")
        limits = native_limits(Path(lefs[0]).read_text(), 0.0, self.config["PDK"])
        if not limits.strip():
            raise StepException("NOT_MEASURED: PDK technology has no native current-density limits")
        limits_path = root / "em_limits_pdk.txt"
        limits_path.write_text(limits)
        kwargs, env = self.extract_env(kwargs)
        env["VIBEIC_IR_SCRIPT"] = IRDropReport.get_script_path(self)
        env["VIBEIC_EM_LIMITS_FILE"] = str(limits_path)
        Path(self.get_script_path()).write_text('''source $::env(_TCL_ENV_IN)
''' + POWER_NET_VOLTAGES_TCL + '''source $::env(VIBEIC_IR_SCRIPT)
puts "%OL_CREATE_REPORT em.rpt"
set index 0
foreach net [concat $::env(VDD_NETS) $::env(GND_NETS)] {
    puts "=== EM_NET $net ==="
    set args [list -net $net -em_limits_file $::env(VIBEIC_EM_LIMITS_FILE) \\
        -em_report [file join $::env(STEP_DIR) em-$index.csv] -allow_reuse]
    if {[dict exists $vsrc_files $net]} {
        lappend args -vsrc [dict get $vsrc_files $net]
    }
    check_current_density {*}$args
    incr index
}
puts "%OL_END_REPORT"
''')
        (root / "em.rpt").unlink(missing_ok=True)
        self._em_output = ("", False)
        try:
            views, metrics = super().run(state_in, env=env, **kwargs)
            report, complete = self._em_output
        finally:
            del self._em_output
        nets = []
        for supply in ("VDD", "GND"):
            configured = self.config[f"{supply}_NETS"]
            nets.extend(configured if configured is not None else [self.config[f"{supply}_PIN"]])
        for name in ("em_violations", "em_worst_utilization_pct", "em_partial_worst_utilization_pct"):
            metrics.pop(name, None)
        self.net_merge_inputs = {"em_report": report, "em_complete": complete}
        metrics.update(current_density_metrics(report, nets, self.config["DEFAULT_CORNER"], complete=complete))
        return views, metrics


def merge_em_nets(parts, destination, corner, nets):
    """Judge one corner's per-net native EM reports together, as one multi-net report."""
    from flow_ir_corners import merge_ir_nets
    metrics = merge_ir_nets(parts, destination, corner, nets)
    for name in ("em_violations", "em_worst_utilization_pct", "em_partial_worst_utilization_pct"):
        metrics.pop(name, None)
    reports = [extras.get("em_report") for _, _, extras in parts]
    complete = all(report is not None and extras.get("em_complete") for report, (_, _, extras)
                   in zip(reports, parts))
    report = "".join(report or "" for report in reports)
    (destination / "em.rpt").write_text(report)
    metrics.update(current_density_metrics(report, nets, corner, complete=complete))
    return metrics


@Step.factory.register()
class EMCorners(IRDropCorners):
    id = "VibeIC.EMCorners"
    name = "Current density at every STA corner"
    long_name = name
    report_class = CurrentDensityReport
    merge_nets = staticmethod(merge_em_nets)
    config_vars = IRDropCorners.config_vars + RCX_RULESETS

    def run(self, state_in, **kwargs):
        views, metrics = super().run(state_in, **kwargs)
        from timing_corner_coverage import supply_analysis_corners
        from timing_corner_coverage import liberty_pvt
        from flow_power_basis import corner_libraries
        corners = supply_analysis_corners(self.config)
        lefs = self.toolbox.filter_views(self.config, self.config["TECH_LEFS"], timing_corner="nom_")
        basis = pdk_em_basis_temperature_c(Path(lefs[0]).read_text(), self.config["PDK"]) if len(lefs) == 1 else None
        temperatures = {}
        for corner in corners:
            libraries = [Path(path) for path in corner_libraries(self.config, corner)[:1]]
            pvt = liberty_pvt(libraries[0]) if libraries and libraries[0].is_file() else None
            temperatures[corner] = pvt[1] if pvt else None
        design = design_em_statements(self.config.get("DESIGN_DIR"))
        stated = design.get("em_temperature_c")
        design_temperature = None
        if stated is not None:
            try:
                design_temperature = float(stated)
            except (TypeError, ValueError):
                design_temperature = None
            if design_temperature is None or not math.isfinite(design_temperature) or isinstance(stated, bool):
                # An unusable statement places no corner: every corner is left unjudged.
                temperatures, design_temperature = {corner: None for corner in corners}, None
        derating = em_temperature_derating(self.config["PDK"], design)
        metrics.update(judge_em_corners(metrics, corners, temperatures, basis, derating, design_temperature))
        metrics.update(measure_corners(self, state_in, corners, temperatures, basis, derating, design_temperature))
        return views, metrics


def design_em_statements(design_dir) -> dict:
    """The design documents' own EM temperature (`em_temperature_c`) and derating law
    (`em_activation_energy_ev`, `em_current_exponent`); each wins over the PDK and the convention."""
    if not design_dir:
        return {}
    from flow_engine import document_value
    found = {}
    for name in ("em_temperature_c", "em_activation_energy_ev", "em_current_exponent"):
        value = document_value(Path(str(design_dir)), {"metric": name})
        if value is not None:
            found[name] = value
    return found
