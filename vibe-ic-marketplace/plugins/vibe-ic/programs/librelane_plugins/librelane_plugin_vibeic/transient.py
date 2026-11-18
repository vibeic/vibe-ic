"""The transient (dynamic) IR record, per net, from the fork's PSM report.

One reader: `dynamic_ir_vectored_emit`'s own parsers, `decap_effect` and
`build_result`, so the tool step and the direct emitter cannot disagree about
the grammar, the decap's unit or the `scaled_static_bound` label.  Pure over
text.
"""
from __future__ import annotations

import re
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # vibe-ic programs/

NET_MARKER = "=== VIBEIC_TRANSIENT_NET "
REF_MARKER = "=== VIBEIC_TRANSIENT_REF "
_MARK_RE = re.compile(r"^=== VIBEIC_TRANSIENT_(NET|REF) (\S+)[ \t]*$", re.M)
_WINDOW_RE = re.compile(r"^=== VIBEIC_TRANSIENT_WINDOW (\S+) (\S+)[ \t]*$", re.M)
_DONE_RE = re.compile(r"^=== VIBEIC_TRANSIENT_WINDOW_DONE (\d+)[ \t]*$", re.M)


def transient_blocks(report: str) -> Dict[tuple, str]:
    """{("psm"|"ref", net): text}: the reported solve and its reference."""
    marks = list(_MARK_RE.finditer(report))
    out: Dict[tuple, str] = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(report)
        out[("psm" if m.group(1) == "NET" else "ref", m.group(2))] = report[m.end():end]
    return out


def transient_findings(report: str, nets: List[str], voltage: float,
                       period_ns: float, period_source: str,
                       decap_f: Optional[float] = None, *, selection=None) -> Dict[str, Any]:
    import dynamic_ir_vectored_emit as dyn
    windows = list(_WINDOW_RE.finditer(report))
    if windows or selection is not None or period_source.startswith('selected'):
        from decimal import Decimal, InvalidOperation
        refusal = {"verdict": "NOT_MEASURED", "per_net": {},
                   "reason": "Selected windows have no complete matching native solves."}
        try:
            expected = selection['windows']
            match = re.fullmatch(r'(\d+)\s*(s|ms|us|ns|ps|fs)', selection['timescale'])
            unit = Decimal(match[1]) * Decimal({'s':'1e9','ms':'1e6','us':'1e3','ns':'1','ps':'1e-3','fs':'1e-6'}[match[2]])
            ids = [row['index'] for row in expected]
            if (not expected or ids != list(range(len(expected))) or
                    [int(window[1]) for window in windows] != ids or
                    [int(done[1]) for done in _DONE_RE.finditer(report)] != ids):
                return refusal
            for row, window in zip(expected, windows):
                duration = Decimal(window[2])
                if (not row.get('transitions') or not duration.is_finite() or
                        not 0 <= row['begin_tick'] < row['end_tick'] <= selection['end_tick'] or
                        duration != (row['end_tick']-row['begin_tick'])*unit):
                    return refusal
        except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError, IndexError):
            return refusal
        measured = []
        for index, window in enumerate(windows):
            end = windows[index + 1].start() if index + 1 < len(windows) else len(report)
            body = report[window.end():end]
            done = list(_DONE_RE.finditer(body))
            if len(done) != 1 or re.search(r'Worst\s+dynamic\s+IR\s+drop|=== VIBEIC_TRANSIENT_', body[done[0].end():], re.I):
                return refusal
            body = body[:done[0].start()]
            marks = [(m[1],m[2]) for m in _MARK_RE.finditer(body)]
            required = [(kind,net) for net in nets for kind in (('REF','NET') if decap_f is not None else ('NET',))]
            if marks != required:
                return refusal
            blocks = transient_blocks(body)
            try:
                for block in blocks.values():
                    readings = list(dyn._DYN_TEXT_RE.finditer(block))
                    if len(readings) != 1 or not math.isfinite(float(readings[0][1])):
                        return refusal
                    # Refuse non-finite native fields before the existing numerical readers.
                    tokens = re.findall(r'(?<!\S)[+-]?(?:\d[\d.eE+-]*|nan|inf(?:inity)?)(?!\S)', block, re.I)
                    if any(not math.isfinite(float(token)) for token in tokens):
                        return refusal
                row = transient_findings(body, nets, voltage,
                                         float(window[2]), 'native selected-window solve', decap_f)
            except (ValueError, ArithmeticError):
                return refusal
            measured.append(dict(row, window_index=int(window[1])))
        missing = [row for row in measured if row["verdict"] != "MEASURED"]
        if missing:
            return {"verdict": "NOT_MEASURED", "per_net": {},
                    "reason": "A selected window has no complete native dynamic IR result."}
        result = dict(max(measured, key=lambda row: row["worst_dynamic_drop_v"]))
        result["per_net"] = {}
        for net in nets:
            winner = max(measured, key=lambda row: row["per_net"][net]["dynamic_drop_v"])
            result["per_net"][net] = dict(winner["per_net"][net], window_index=winner["window_index"])
        if result.get("decap_evidence"):
            decap = dict(result["decap_evidence"], genuine=all(
                row["decap"].get("genuine") is True for row in result["per_net"].values()))
            peak = result["per_net"][result["power_net"]]
            result.update(dyn.build_result(peak["dynamic_drop_v"] * 1000, voltage,
                peak["static_drop_v"] * 1000 if peak["static_drop_v"] is not None else None,
                peak["ratio"], None, result["power_net"], result["period_ns"], period_source,
                result["steps"], result["timestep_s"], result["current_model"],
                result["capacitance_model"], decap=decap))
        result["windows"] = measured
        genuine = [net['dynamic_drop_v'] for window in measured for net in window['per_net'].values()
                   if (net.get('decap') or {}).get('genuine')]
        if genuine:
            result['genuine_selected_drop_v'] = max(genuine)
        return result
    blocks = transient_blocks(report)
    per_net: Dict[str, Dict[str, Any]] = {}
    missing: List[str] = []
    for net in nets:
        body = blocks.get(("psm", net), "")
        drop = dyn.parse_worst_dynamic_ir_v(body)
        if drop is None:
            missing.append(net)
            continue
        per_net[net] = {"dynamic_drop_v": drop,
                        "static_drop_v": dyn.parse_worst_static_tr_v(body),
                        "ratio": dyn.parse_dynamic_static_ratio(body),
                        "capacitance_model": dyn.parse_cap_model(body)}
        if decap_f is not None:
            per_net[net]["decap"] = dyn.decap_effect(blocks.get(("ref", net), ""),
                                                     body, decap_f)
    if not nets or missing:
        return {"verdict": "NOT_MEASURED", "per_net": per_net,
                "reason": ("no supply net declared" if not nets else
                           f"no dynamic IR line for net(s) {missing} (a solver outcome, "
                           "never a skip)")}
    unmodelled = [n for n, r in per_net.items()
                  if (r.get("decap") or {}).get("state") == "DECAP_READBACK_MISMATCH"]
    if unmodelled:
        return {"verdict": "NOT_MEASURED", "per_net": per_net,
                "reason": "; ".join(f"{n}: {per_net[n]['decap'].get('reason')}"
                                    for n in unmodelled)}
    worst = max(per_net, key=lambda n: per_net[n]["dynamic_drop_v"])
    row = per_net[worst]
    body = blocks[("psm", worst)]
    # One label covers every net only when every net earned it.
    decap = None
    if decap_f is not None:
        decap = dict(row["decap"], genuine=all(
            r["decap"].get("genuine") is True for r in per_net.values()))
    result: Dict[str, Any] = dyn.build_result(
        row["dynamic_drop_v"] * 1000.0, voltage,
        row["static_drop_v"] * 1000.0 if row["static_drop_v"] is not None else None,
        row["ratio"], None, worst, period_ns, period_source,
        dyn.parse_steps(body), dyn.parse_timestep_s(body), dyn.parse_current_model(body),
        row["capacitance_model"], decap=decap)
    result.update(verdict="MEASURED", per_net=per_net, nets_analysed=sorted(per_net),
                  worst_dynamic_drop_v=row["dynamic_drop_v"])
    return result


BOUND_MARKER = "=== VIBEIC_TRANSIENT_BOUND "
_BOUND_RE = re.compile(r"^=== VIBEIC_TRANSIENT_BOUND (\S+)[ \t]*$", re.M)
_DROOP_TIME_RE = re.compile(r"Worst\s+droop\s+time\s*:\s*([0-9.eE+-]+)\s*s", re.I)
# Clock periods solved for the vectorless bound: enough for the on-die
# capacitance to settle into the periodic pulse train the bound describes.
BOUND_PERIODS = 10


def vectorless_bound_basis(period_ns, period_source, steps, pg_cells, decap_f) -> Dict[str, Any]:
    """Whether the vectorless bound can be solved, and on what basis."""
    if period_source != "sdc_create_clock":
        return {"state": "NOT_MEASURED", "reason": "no SDC clock period: the bound is per clock cycle"}
    if decap_f is None:
        return {"state": "NOT_MEASURED",
                "reason": "no on-die capacitance at this corner: with a whole cycle's charge in one "
                          "time step, a quasi-static solve is not a voltage the grid can reach"}
    if pg_cells:
        return {"state": "NOT_MEASURED",
                "reason": "multi-supply cells have whole-cell Liberty power with no per-supply "
                          f"allocation ({sorted(pg_cells)[:3]}); only their native trace replay splits it"}
    return {"state": "SOLVED", "clock_period_ns": float(period_ns), "steps_per_period": int(steps),
            "periods": BOUND_PERIODS, "on_die_capacitance_f": float(decap_f),
            "activity": "OpenSTA set_power_activity -global -activity 1 (clock pins: two edges per period)",
            "profile": "PSM vectorless triangle, duty 2/steps, every instance in the same time step"}


def vectorless_bound_findings(basis: Dict[str, Any], report: str, nets: List[str],
                              vector: Dict[str, Any], vector_run: bool) -> Dict[str, Any]:
    """The bound per net, and per net whether it is >= the vector run's drop."""
    import dynamic_ir_vectored_emit as dyn
    if basis.get("state") != "SOLVED":
        return dict(basis)
    marks = list(_BOUND_RE.finditer(report))
    blocks = {m.group(1): report[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(report))]
              for i, m in enumerate(marks)}
    per_net: Dict[str, Dict[str, Any]] = {}
    for net in nets:
        body = blocks.get(net, "")
        drop = dyn.parse_worst_dynamic_ir_v(body)
        if drop is None:
            return dict(basis, state="NOT_MEASURED", reason=f"no vectorless bound line for net {net}")
        time = _DROOP_TIME_RE.search(body)
        row: Dict[str, Any] = {"drop_v": drop, "capacitance_model": dyn.parse_cap_model(body),
                               "total_power_w": dyn.parse_total_power_w(body),
                               "worst_droop_time_s": float(time.group(1)) if time else None}
        measured = (vector.get("per_net") or {}).get(net) if vector.get("verdict") == "MEASURED" else None
        if vector_run and measured:
            row["vector_drop_v"] = measured["dynamic_drop_v"]
            row["covers_vector_run"] = drop >= measured["dynamic_drop_v"]
        per_net[net] = row
    if not per_net:
        return dict(basis, state="NOT_MEASURED", reason="no supply net declared")
    worst = max(per_net, key=lambda n: per_net[n]["drop_v"])
    covers = [row["covers_vector_run"] for row in per_net.values() if "covers_vector_run" in row]
    return dict(basis, per_net=per_net, worst_net=worst, worst_drop_v=per_net[worst]["drop_v"],
                covers_every_vector_run=(all(covers) if covers else None))
