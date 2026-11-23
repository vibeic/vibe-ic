"""Closed loop from the glitch check back into post-route repair.

The candidate signal-integrity row (``VibeIC.GlitchNoise``) names every core victim whose
simulated bump exceeds its receiver's noise margin. An IC engineer repairs such a victim in
implementation and checks again; so does the flow:

1. After the check row, the victims it failed are written as a repair request
   (``work/flow/glitch_repair_request.json``, ``{"victims": {net: rank}}``).
2. The engine re-runs ``post_route_timing_repair`` and every selected row up to the check.
   Inside that row ``Vibeic.GlitchVictimRepair`` gives each victim's driver its rank-th
   stronger equivalent master; the native router reroutes the nets the edit reopened and RCX
   re-extracts before STA. Routing DRC, antenna, adopted-netlist equivalence, extraction and the
   check row (setup/hold and glitch) all measure the repaired design.
3. The loop adopts an improvement only while every previous passing check
   and every other victim remains at least as good. An upsize that reduces
   the remaining excess by less than 10% ends upsizing for that victim.
   Native buffer, spacing, then slower-aggressor trials follow, up to two
   per method. Every trial runs the original checks on newly extracted RC.
4. A rejected trial is discarded by replaying only the accepted edits. The
   ledger retains every measurement and the remaining blockers.

No acceptance limit changes. Each pass is recorded in
``reports/glitch_repair/ledger.json`` with its native report beside it.
"""
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import glitch_deck_cache
import glitch_noise as glitch

PRODUCER = "post_route_timing_repair"
CHECK = "candidate_signal_integrity"
REQUEST_REL = "work/flow/glitch_repair_request.json"
LEDGER_DIR_REL = "reports/glitch_repair"
CHANGED = "vibeic__glitch_repair__changed"
GLITCH_METRIC = "glitch__margin_violation__count"
PASSING = {"PASS", "PASS_WITH_WAIVERS"}
FALLBACKS = ("buffer", "spacing", "weaken")


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def begin(project: Path, window: list[str]) -> None:
    """At the start of a run. The request names nets and their drivers on one route; only a run
    that starts AT the producer reproduces that route (the producer re-runs from its own saved
    input), so only such a run keeps it in force. Every other run drops it: one that re-derives
    the route (whether or not it reaches the producer) would otherwise apply it by name to
    different wires. The ledger belongs to one run."""
    request = project / REQUEST_REL
    if window and window[0] == PRODUCER and request.is_file():
        saved = _read(request)
        _write(request, {key: saved[key] for key in ("victims", "edits") if key in saved})
    else:
        request.unlink(missing_ok=True)
    if PRODUCER in window:
        shutil.rmtree(project / LEDGER_DIR_REL, ignore_errors=True)
    # The deck cache (glitch_deck_cache) lives only while this run's loop can use it.
    shutil.rmtree(project / glitch_deck_cache.CACHE_REL, ignore_errors=True)
    if PRODUCER in window and CHECK in window:
        (project / glitch_deck_cache.CACHE_REL).mkdir(parents=True, exist_ok=True)


def excess(report: dict) -> dict:
    """{victim net: worst simulated level minus its margin (V)} over every corner's FAIL."""
    out: dict = {}
    for corner in (report.get("corners") or {}).values():
        for case in corner.get("violation_list") or []:
            simulated, margin = case.get("simulated_v"), case.get("margin_v")
            value = simulated - margin if simulated is not None and margin is not None else math.inf
            out[case["net"]] = max(out.get(case["net"], -math.inf), value)
    return out


def unproven(report: dict) -> tuple[set, bool]:
    """Nets the check left without a verdict (unresolved, or a deck contradicting its bound), and
    whether that list is complete (the report keeps at most 50 unresolved cases per corner)."""
    nets, complete = set(), True
    for corner in (report.get("corners") or {}).values():
        listed = corner.get("unresolved_list") or []
        nets |= {case["net"] for case in listed}
        nets |= {case["net"] for case in corner.get("bound_exceeded_list") or []}
        complete &= len(listed) >= (corner.get("not_measured") or 0)
    nets |= {row["net"] for row in (report.get("spice_correlation") or {}).get("rows") or []
             if row.get("bounds") is False}
    return nets, complete


#: Margins the repair may chase: every basis judge() decides a core case on -- the design's
#: stated margin, the receiver pin's own Liberty input_voltage level (VIL, or VDD - VIH, judged on
#: the receiver's absolute level from the held rail), or the receiving PDK cell's DC transfer
#: curve. A failing victim on any other basis is not one the repair may chase.
REPAIRABLE_MARGINS = (glitch.DESIGN_LABEL, "liberty", glitch.CONVENTION_LABEL)


def unrepairable(report: dict) -> dict:
    """{net: margin basis} of failing victims whose margin is not one the repair may chase."""
    return {case["net"]: case.get("margin_basis")
            for corner in (report.get("corners") or {}).values()
            for case in corner.get("violation_list") or []
            if case.get("margin_basis") not in REPAIRABLE_MARGINS}


def _checks(result: dict) -> dict:
    return {item["metric"]: item.get("status") for item in result.get("metrics") or []
            if isinstance(item, dict) and item.get("metric") and item["metric"] != GLITCH_METRIC}


def measure(project: Path, results: dict, rows: list[str], request: dict) -> dict | None:
    """One pass of the loop as the flow measured it; None without the check's report."""
    # The row's own report list: during a run its native folder is the execution's temporary
    # one (relocated under reports/native only when the run ends), never steps/<row>.
    reports = [Path(path) for path in (results.get(CHECK) or {}).get("reports") or []
               if Path(path).name == "glitch_noise.json" and Path(path).is_file()]
    if not reports:
        return None
    report = _read(reports[-1])
    corners = report.get("corners")
    if not isinstance(corners, dict) or not corners:
        return None
    producer = results.get(PRODUCER) or {}
    return {"victims_requested": dict(request.get("victims") or {}),
            "edits": list(request.get("edits") or []),
            "trial": request.get("trial"),
            "final": bool(request.get("final")),
            "changed": (producer.get("native_metrics") or {}).get(CHANGED),
            "netlist_sha256": producer.get("power_netlist_sha256"),
            "corners": sorted(corners),
            "excess_v": excess(report),
            "unproven": sorted(unproven(report)[0]),
            "unproven_complete": unproven(report)[1],
            "unrepairable": unrepairable(report),
            "unresolved": sum(((report.get("verdict") or {}).get("unresolved_by_reason") or {}).values()),
            "cache_hits": (report.get("deck_cache") or {}).get("hits", 0),
            # The cache was switched off during this pass (a self-audit found a stored waveform that
            # differs from a fresh ngspice run) after it had already served hits.
            "cache_disabled": bool((report.get("deck_cache") or {}).get("disabled")
                                   or ((report.get("deck_cache") or {}).get("self_audit") or {}).get("different")),
            "status": {name: (results.get(name) or {}).get("status") for name in rows},
            "checks": {name: _checks(results.get(name) or {}) for name in rows},
            "report": str(reports[-1])}


def regressions(base: dict, now: dict) -> list[str]:
    """What got worse from the adopted pass to this one, by the flow's own verdicts."""
    found = []
    if now["corners"] != base["corners"]:
        found.append("noise corner coverage changed")
    for name, status in base["status"].items():
        if name != CHECK and status in PASSING and now["status"].get(name) not in PASSING:
            found.append(f"{name}: {status} -> {now['status'].get(name)}")
        for metric, check in base["checks"].get(name, {}).items():
            if check in PASSING and now["checks"].get(name, {}).get(metric) not in PASSING:
                found.append(f"{name} {metric}: {check} -> {now['checks'].get(name, {}).get(metric)}")
    for net, value in now["excess_v"].items():
        if value > base["excess_v"].get(net, -math.inf):
            found.append(f"victim {net}: excess {base['excess_v'].get(net)} -> {value} V")
    if now["unresolved"] > base["unresolved"]:
        found.append(f"unresolved glitch cases: {base['unresolved']} -> {now['unresolved']}")
    return found


def _aggressors(report):
    """Rank cell-driven neighbours by coupling at the corners where the victim failed."""
    coupling = {}
    parsed = {}
    for corner in _read(report)["corners"].values():
        failing = {case["net"] for case in corner.get("violation_list", [])}
        if not failing or not corner.get("spef"):
            continue
        path = corner["spef"]
        if path not in parsed:
            try:
                parsed[path] = glitch.read_spef(path)["nets"]
            except (OSError, ValueError):
                parsed[path] = {}
        nets = parsed[path]
        for net in failing:
            order = coupling.setdefault(net, {})
            for other, farads in nets.get(net, {}).get("coupling_f", {}).items():
                if (nets.get(other, {}).get("driver") or {}).get("cell"):
                    order[other] = max(order.get(other, 0), farads)
    return {net: sorted(order, key=lambda other: (-order[other], other)) for net, order in coupling.items()}


def _next_request(ledger, now):
    adopted = ledger["passes"][ledger["adopted"]]
    victims = dict(adopted["victims_requested"])
    edits = list(adopted["edits"])
    stopped = ledger.setdefault("upsizing_stopped", {})
    attempts = ledger.setdefault("fallback_attempts", {})
    for net in sorted(adopted["excess_v"]):
        if net not in stopped and not now["trial"]:
            victims[net] = int(victims.get(net, 0)) + 1
    if victims != adopted["victims_requested"]:
        if victims != now["victims_requested"]:
            return {"victims": victims, **({"edits": edits} if edits else {})}
        # This batch was rejected. Try a stopped victim on the adopted route
        # without the rejected ranks.
        victims = dict(adopted["victims_requested"])

    timing_passes = all(adopted["checks"].get(CHECK, {}).get(metric) == "PASS" for metric in (
        "vyges__timing__setup__ws", "vyges__timing__hold__ws"))
    for net in sorted(adopted["excess_v"]):
        if net not in stopped:
            continue
        tried = attempts.setdefault(net, [])
        for method in FALLBACKS:
            matching = [trial for trial in tried if trial["method"] == method]
            if len(matching) == 2:
                continue
            target = net
            if method == "weaken":
                if not timing_passes:
                    break
                used = {trial["target"] for trial in matching}
                target = next((other for other in adopted.get("aggressors", {}).get(net, []) if other not in used), None)
                if target is None:
                    break
            trial = {"victim": net, "method": method, "target": target, "attempt": len(matching) + 1}
            tried.append(trial)
            return {"victims": victims, "edits": [*edits, trial], "trial": trial}
    return None


def _explain(project: Path, results: dict, text: str) -> None:
    """Say on the check row itself why the flow did not repair its FAIL (the verdict is unchanged)."""
    path = project / "steps" / CHECK / "result.json"
    row = results.get(CHECK)
    if row is None or not path.is_file():
        return
    from flow_engine import write_json  # the engine's own result writer
    row["detail"] = (row.get("detail") or "") + f" Glitch repair: {text}."
    write_json(path, row)


def after_check(project: Path, results: dict, rows: list[str]) -> bool:
    """Called once the check row is published, with the selected rows from the producer
    through the check. True: the request was (re)written and the engine must re-run those
    rows from the producer. False: the loop ends here."""
    project = Path(project)
    if not rows or rows[0] != PRODUCER or rows[-1] != CHECK:
        return False
    folder = project / LEDGER_DIR_REL
    ledger = _read(folder / "ledger.json") or {"passes": [], "adopted": None}
    request = _read(project / REQUEST_REL)
    now = measure(project, results, rows, request)
    if now is None:
        shutil.rmtree(project / glitch_deck_cache.CACHE_REL, ignore_errors=True)
        return False
    if now["cache_hits"] and now["cache_disabled"]:
        # WP4.2 "有不同就整輪停用": a round that served cached decks before its self-audit found a
        # difference is not judged at all; the same request runs the round again, the cache now off
        # (DISABLED.json), so every deck of that round is simulated afresh.
        ledger.setdefault("discarded", []).append({**now, "decision": "not judged: the deck cache was "
                                                   "disabled by a self-audit difference during this pass; "
                                                   "the same request runs again without the cache"})
        _write(project / REQUEST_REL, request or {})
        _write(folder / "ledger.json", ledger)
        return True
    if now["cache_hits"]:
        ledger.setdefault("discarded", []).append({
            **now, "decision": "not judged: repeat the same ECO without the cache"})
        _write(project / REQUEST_REL, {**request, "judge_fresh": True})
        _write(folder / "ledger.json", ledger)
        return True
    number = len(ledger["passes"])
    native_report = Path(now["report"])
    copy = folder / f"pass_{number}_glitch_noise.json"
    copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(now["report"], copy)
    now["report"] = str(copy.relative_to(project))
    ledger["passes"].append(now)
    rewind = False
    if now["final"]:
        now["decision"] = "regenerated the adopted design; the loop ends"
        if now["excess_v"]:
            for net in now["excess_v"]:
                ledger.setdefault("blockers", {}).setdefault(net, []).append(
                    {"pass": number, "excess_v": now["excess_v"][net], "trial": None})
            _explain(project, results, f"residual blockers {sorted(now['excess_v'])}; see the per-pass ledger")
    elif ledger["adopted"] is None:
        ledger["adopted"] = number
        now["aggressors"] = _aggressors(native_report)
        if now["unrepairable"]:
            now["decision"] = ("baseline; not repaired: failing victims judged against a margin that "
                               f"is not one judge() decides on {now['unrepairable']}")
            _explain(project, results, now["decision"])
        elif now["excess_v"]:
            rewind = True
            now["decision"] = "baseline; repair the failing victims"
        else:
            now["decision"] = "baseline; no glitch violation"
    else:
        base = ledger["passes"][ledger["adopted"]]
        # A victim improved when its excess fell, or when it left the violation list AND the check
        # gave it a verdict (not unresolved): leaving FAIL for "unresolved" proves nothing.
        improved = sorted(net for net, value in base["excess_v"].items()
                          if now["excess_v"].get(net, value) < value
                          or (net not in now["excess_v"] and now["unproven_complete"]
                              and net not in now["unproven"]))
        worse = regressions(base, now)
        if not now["trial"]:
            for net, previous in base["excess_v"].items():
                if now["victims_requested"].get(net, 0) <= base["victims_requested"].get(net, 0):
                    continue
                current = now["excess_v"].get(net)
                if current is not None and math.isfinite(previous) and current > 0.9 * previous:
                    ledger.setdefault("upsizing_stopped", {})[net] = {
                        "pass": number, "previous_v": previous, "current_v": current}
        if improved and not worse:
            ledger["adopted"] = number
            now["aggressors"] = _aggressors(native_report)
            now["decision"] = f"adopted: improved {improved}"
        else:
            now["decision"] = "not adopted: " + ("; ".join(worse) if worse else "no victim improved")
        rewind = True

    if rewind:
        adopted = ledger["passes"][ledger["adopted"]]
        if (next_request := _next_request(ledger, now)) is not None:
            _write(project / REQUEST_REL, next_request)
        elif number and adopted is not now:
            earlier_edit = (now["victims_requested"], now["edits"]) != (adopted["victims_requested"], adopted["edits"])
            if earlier_edit and (base["netlist_sha256"] is None
                                 or now["netlist_sha256"] != base["netlist_sha256"]
                                 or now["edits"] != base["edits"]):
                _write(project / REQUEST_REL, {
                    "victims": adopted["victims_requested"], "final": True,
                    **({"edits": adopted["edits"]} if adopted["edits"] else {}),
                })
                now["decision"] += "; regenerate the adopted design"
            else:
                rewind = False
        else:
            rewind = False
        if (not rewind or _read(project / REQUEST_REL).get("final")) and adopted["excess_v"]:
            blockers = sorted(adopted["excess_v"])
            ledger["blockers"] = {net: [
                {"pass": i, "excess_v": item["excess_v"].get(net), "trial": item["trial"]}
                for i, item in enumerate(ledger["passes"])] for net in blockers}
            _explain(project, results, f"residual blockers {blockers}; see the per-pass ledger")
    if not rewind:
        shutil.rmtree(project / glitch_deck_cache.CACHE_REL, ignore_errors=True)
    _write(folder / "ledger.json", ledger)
    return rewind
