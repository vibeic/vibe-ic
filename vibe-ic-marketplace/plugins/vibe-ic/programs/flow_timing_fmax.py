"""Per-corner performance figures from LibreLane's own post-route STA reports.

LibreLane's STAPostPNR runs OpenSTA ``report_clock_min_period -clocks <clk>`` for every
corner and writes the line ``<clk> period_min = <ns> fmax = <MHz>`` into ``<corner>/clock.rpt``.
LibreLane passes no ``-include_port_paths``, so that number covers register-to-register paths
only. It is published under OpenROAD's own metric name ``timing__fmax__clock:<clk>`` (Hz, as
OpenROAD's ``report_fmax_metric`` writes it), per corner.

A second, separate figure is the effective period, clock period minus the corner's worst
setup slack: every path including the I/O paths at the SDC's I/O budget. It is not an fmax:
when the SDC sets I/O delays as a share of the period, the I/O budget moves with the period.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

MIN_PERIOD = re.compile(r"^(\S+) period_min = (\S+) fmax = (\S+)\s*$", re.M)
CLOCK = re.compile(r"^Clock: (\S+)\s*$", re.M)


def _number(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def io_budget(config: dict) -> str:
    """Where the I/O delays of the timed SDC come from."""
    sdc = config.get("SIGNOFF_SDC_FILE") or config.get("PNR_SDC_FILE")
    if sdc:
        return f"design SDC {Path(str(sdc)).name}: I/O delays as that file states them"
    return (f"LibreLane base.sdc: input and output delays are IO_DELAY_CONSTRAINT "
            f"({config.get('IO_DELAY_CONSTRAINT')} %) of CLOCK_PERIOD, so they scale with the clock")


def corner_report(directory: Path, config: dict, *, project: Path | None = None) -> dict:
    """OpenSTA's register-to-register minimum period per corner and clock, and the
    effective period (period minus worst setup slack) per corner for a single-clock SDC."""
    directory = Path(directory)
    metrics, reports, notes = {}, [], []
    state = {}
    try:
        state = json.loads((directory / "state_out.json").read_text()).get("metrics", {})
    except (OSError, ValueError, AttributeError):
        pass
    period = _number(config.get("CLOCK_PERIOD"))
    for report in sorted(directory.glob("*/clock.rpt")):
        corner = report.parent.name
        text = report.read_text(errors="replace")
        clocks = CLOCK.findall(text)
        for clock, raw_period, raw_fmax in MIN_PERIOD.findall(text):
            period_min, fmax = _number(raw_period), _number(raw_fmax)
            if period_min in (None, 0) or fmax is None:
                continue
            metrics[f"timing__fmax__clock:{clock}__corner:{corner}"] = float(fmax * 10**6)
            metrics[f"timing__period_min__clock:{clock}__corner:{corner}"] = float(period_min)
            reports.append(str(report))
        slack = _number(state.get(f"timing__setup__ws__corner:{corner}"))
        if len(clocks) == 1 and period is not None and slack is not None:
            metrics[f"timing__effective_period__corner:{corner}"] = float(period - slack)
        elif len(clocks) > 1:
            notes.append(f"{corner}: {len(clocks)} clocks, no single effective period")
    if metrics:
        notes.insert(0, "fmax: OpenSTA report_clock_min_period, register-to-register; effective period: "
                        "clock period minus worst setup slack, all paths incl. I/O at " + io_budget(config))
    detail = "; ".join(notes)
    return {"metrics": metrics, "reports": sorted(set(reports)), "detail": detail}
