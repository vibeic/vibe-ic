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
   and every other victim remains at least as good. Each still-failing victim
   goes one rank further, as before. When an upsize reduced a victim's excess
   by less than 10 %, that victim first gets native buffer, spacing, then
   slower-aggressor trials (up to two per method); when those are used up it
   is upsized again. A single stalled victim thus still reaches every rank
   main reaches; with several victims the stalled one no longer rides along
   in the others' batches, so before the loop ends with a victim still failing
   it also runs main's own upsize-only search from the baseline (passes
   already measured are looked up, not run again). Every trial runs the
   original checks on newly extracted RC.
   A pass whose native edit command failed is never adopted.
4. A rejected trial is discarded by replaying only the accepted edits. The
   ledger retains every measurement and the remaining blockers.
5. A trial is judged on every case and corner. Transistor decks whose content
   (deck text, every included model file, the simulator) is byte-identical to
   one an earlier round of this run simulated are served from the deck cache
   (glitch_deck_cache, self-audited); every deck that changed is simulated.
   The row's verdict never comes from such a round: when the loop would end
   with a round or an adopted measurement that used a cached deck, the adopted
   design is checked once more with every deck simulated. If that fresh check
   differs, it is judged against the design the adopted one replaced by the
   adoption rule: still an improvement, it becomes the adopted measurement and
   the loop goes on (unless a failing victim is one the repair does not chase:
   then the loop ends on that fresh row, as the first round does); otherwise
   the loop goes back to the replaced design, re-measures it fresh and goes on
   from there.
   The fresh check is compared with exact equality. Measured on a repair
   window of a sky130 chip: trial rounds (one ngspice per deck, partly cached)
   and fresh rounds (candidate decks batched in one ngspice) printed
   bit-identical levels in 530 and 597 cases.

The loop ends: a request is never measured twice; a rank past the strongest
master gives the adopted design again (no improvement, not adopted); each
victim has at most six edit trials; and every fresh check either ends the
loop, becomes the adopted measurement (no cached deck, so it needs no further
check), or goes back one adopted design (each roll-back removes one entry of
the adoption history).
A run whose window holds the check but not the producer (a re-entry at the check, the sharded official
merge) cannot loop. A sharded check plans from the commands the producer ran: the next
producer rebuilds from the original routed input, not the repaired output.
A victim standard B leaves inside its guard band (reason distributed_guard_band; not a FAIL, no PASS
either) is repaired the same way: upsizing a holder only adds margin, and the next measurement decides it. It is
listed at zero excess; it counts as improved when it leaves the guard-band list and every other case of it is
no worse. No margin, guard band or row verdict changes.
No acceptance limit changes. Each pass is recorded in
``reports/glitch_repair/ledger.json`` with its native report beside it.
"""
from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path

import glitch_deck_cache
import glitch_noise as glitch

ROUTING = "routing_and_cell_filler"
PRODUCER = "post_route_timing_repair"
CHECK = "candidate_signal_integrity"
REQUEST_REL = "work/flow/glitch_repair_request.json"
LEDGER_DIR_REL = "reports/glitch_repair"
CHANGED = "vibeic__glitch_repair__changed"
GLITCH_METRIC = "glitch__margin_violation__count"
PASSING = {"PASS", "PASS_WITH_WAIVERS"}
FALLBACKS = ("buffer", "spacing", "weaken")
EDIT_ERRORS = "vibeic__glitch_repair__edit_errors"


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def _consumed(project: Path, work: dict) -> dict:
    """Keep only commands the published repair executed on the route it will restore."""
    folder = project / "steps" / PRODUCER
    try:
        previous = _read(project / "reports/flow_engine.json")
        selected = previous["selected_names"]
        result = _read(folder / "result.json")
        route = _read(project / "steps" / ROUTING / "state_out.json")
        output = _read(folder / "state_out.json")
        metrics = output["metrics"]
        if (not route["odb"] or route != _read(folder / "vibeic_rcxbeforerepair/state_in.json")
                or result["name"] != PRODUCER or result["status"] not in PASSING or result["tool_ran"] is not True
                or not output["odb"] or metrics[CHANGED] != 1 or metrics[EDIT_ERRORS] != 0):
            return {}
        if not any(step["name"] == "Vibeic.GlitchVictimRepair" and step["ran"] is True and step["status"] == "PASS"
                   for step in result["native_steps"]):
            return {}
        if PRODUCER in selected:
            # The ordinary loop may already have replaced the input with its next trial.
            if not any(row["name"] == PRODUCER and row["tool_ran"] is True and row["status"] in PASSING
                       for row in previous["steps"]):
                return {}
            ledger = _read(project / LEDGER_DIR_REL / "ledger.json")
            if ledger:
                index = ledger["adopted"]
                if type(index) is not int or index < 0:
                    return {}
                adopted = ledger["passes"][index]
                victims, edits = adopted["victims_requested"], adopted["edits"]
            elif "applied_victims" in work or "applied_edits" in work:
                # begin() may have separated the commands before the check published its summary.
                victims, edits = work["applied_victims"], work["applied_edits"]
            else:
                victims, edits = work["victims"], work.get("edits", [])
        elif selected and ROUTING not in selected and previous["steps"]:
            victims, edits = work["applied_victims"], work["applied_edits"]
        else:
            return {}
        if (not isinstance(victims, dict) or not all(type(rank) is int and rank > 0 for rank in victims.values())
                or not isinstance(edits, list)
                or metrics["vibeic__glitch_repair__fallback_edits"] != len(edits)):
            return {}
        from librelane.common import TclUtils
        from librelane_plugins.librelane_plugin_vibeic.glitch_repair import tcl_inputs
        lines = (folder / "vibeic_glitchvictimrepair/_env.tcl").read_text().splitlines()
        for key, value in tcl_inputs(victims, edits).items():
            prefix = f"set ::env({key}) "
            if [line for line in lines if line.startswith(prefix)] != [prefix + TclUtils.escape(value)]:
                return {}
        return {"applied_victims": victims, "applied_edits": edits}
    except (ImportError, OSError, KeyError, TypeError, ValueError, IndexError, OverflowError):
        return {}


def begin(project: Path, window: list[str]) -> None:
    """Only the producer consumes pending commands. Rerouting drops the whole request."""
    request = project / REQUEST_REL
    work = _read(request)
    keep = {}
    if isinstance(work, dict) and work:
        if window and window[0] == PRODUCER:
            keep = {key: work[key] for key in ("victims", "edits") if key in work}
        elif (ROUTING not in window and PRODUCER not in window
              and (CHECK not in window or os.environ.get("VIBEIC_GLITCH_SHARDS"))):
            # Keep consumed inputs in the working request, where even an older
            # runner drops them on reroute. They are never executable on their own.
            keep = _consumed(project, work)
            if keep and CHECK in window:
                pending = _read(project / LEDGER_DIR_REL / "reentry_request.json")
                if isinstance(pending, dict) and work == {**keep, **pending}:
                    keep = work  # No new report yet. Leave the pending request intact.
    if not keep:
        request.unlink(missing_ok=True)
    elif keep != work:
        _write(request, keep)
    if PRODUCER in window:
        shutil.rmtree(project / LEDGER_DIR_REL, ignore_errors=True)
    # The deck cache (glitch_deck_cache) lives only while this run's loop can use it.
    shutil.rmtree(project / glitch_deck_cache.CACHE_REL, ignore_errors=True)
    if PRODUCER in window and CHECK in window:
        (project / glitch_deck_cache.CACHE_REL).mkdir(parents=True, exist_ok=True)


def guard_band(report: dict) -> dict:
    """{net: margin basis} of the cases standard B left inside its guard band: not a FAIL, but no PASS either."""
    return {case["net"]: case.get("margin_basis")
            for corner in (report.get("corners") or {}).values()
            for case in corner.get("guard_band_list") or []}


def excess(report: dict) -> dict:
    """{victim net: worst simulated level minus its margin (V)} over every corner's FAIL. A guard-band
    victim is listed at 0.0 so the loop upsizes it like a failing one; a FAIL keeps its own excess."""
    out: dict = {net: 0.0 for net in guard_band(report)}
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
            for case in [*(corner.get("violation_list") or []), *(corner.get("guard_band_list") or [])]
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
            "main_order": bool(request.get("main_order")),
            "final": bool(request.get("final")),
            "changed": (producer.get("native_metrics") or {}).get(CHANGED),
            "edit_errors": (producer.get("native_metrics") or {}).get(EDIT_ERRORS) or 0,
            "netlist_sha256": producer.get("power_netlist_sha256"),
            "corners": sorted(corners),
            "excess_v": excess(report),
            "guard_band": sorted(guard_band(report)),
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
    if now.get("edit_errors"):
        found.append(f"{now['edit_errors']} native edit command(s) failed")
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
        failing = {case["net"] for case in [*corner.get("violation_list", []), *corner.get("guard_band_list", [])]}
        if not failing or not corner.get("spef"):
            continue
        path = corner["spef"]
        if path not in parsed:
            try:
                parsed[path] = glitch.read_spef(path)["nets"]
            except Exception:  # weaken then has no aggressor to try; the loop itself goes on
                parsed[path] = {}
        nets = parsed[path]
        for net in failing:
            order = coupling.setdefault(net, {})
            for other, farads in nets.get(net, {}).get("coupling_f", {}).items():
                if (nets.get(other, {}).get("driver") or {}).get("cell"):
                    order[other] = max(order.get(other, 0), farads)
    return {net: sorted(order, key=lambda other: (-order[other], other)) for net, order in coupling.items()}


def _improved(base: dict, now: dict) -> list[str]:
    # A victim improved when its excess fell, or when it left the violation list AND the check
    # gave it a verdict (not unresolved): leaving FAIL for "unresolved" proves nothing.
    return sorted(net for net, value in base["excess_v"].items()
                  if now["excess_v"].get(net, value) < value
                  or (net not in now["excess_v"] and net not in now["unproven"]
                      and (now["unproven_complete"] or net in base.get("guard_band", ()))))


def _main_order(ledger):
    """Main's own upsize-only search, replayed from the baseline pass: every failing victim of
    main's adopted pass one rank further, adopted by the same rule. Passes this run already measured
    are looked up, not run again; the first request main would make that is not measured yet is
    returned, or None where main's search ends."""
    passes = ledger["passes"]
    measured = {}
    for item in passes:
        measured.setdefault(_request_key(item["victims_requested"], item["edits"]), item)
    base = passes[0]
    while base["excess_v"]:
        victims = dict(base["victims_requested"])
        for net in base["excess_v"]:
            victims[net] = int(victims.get(net, 0)) + 1
        key = _request_key(victims, base["edits"])
        if key not in measured:
            return {"victims": victims, **({"edits": list(base["edits"])} if base["edits"] else {}),
                    "main_order": True}
        now = measured[key]
        if not _improved(base, now) or regressions(base, now):
            return None
        base = now
    return None


def _differs(adopted: dict, fresh: dict) -> bool:
    """Whether a fresh measurement of the adopted design disagrees with the one it was adopted on."""
    return (fresh["excess_v"] != adopted["excess_v"] or fresh["unresolved"] != adopted["unresolved"]
            or bool(regressions({**adopted, "edit_errors": 0}, {**fresh, "edit_errors": 0}))
            or fresh["status"] != adopted["status"])


def _request_key(victims, edits) -> str:
    return json.dumps({"victims": {net: int(rank) for net, rank in (victims or {}).items() if int(rank) > 0},
                       "edits": list(edits or [])}, sort_keys=True)


def _fallback(ledger, adopted, net, record):
    """The next native edit for a victim whose upsizing stalled, or None when its methods are used up."""
    attempts = ledger.setdefault("fallback_attempts", {}).setdefault(net, [])
    timing_passes = all(adopted["checks"].get(CHECK, {}).get(metric) == "PASS" for metric in (
        "vyges__timing__setup__ws", "vyges__timing__hold__ws"))
    for method in FALLBACKS:
        matching = [trial for trial in attempts if trial["method"] == method]
        if len(matching) == 2:
            continue
        target = net
        if method == "weaken":
            if not timing_passes:
                continue
            used = {trial["target"] for trial in matching}
            target = next((other for other in adopted.get("aggressors", {}).get(net, []) if other not in used), None)
            if target is None:
                continue
        trial = {"victim": net, "method": method, "target": target, "attempt": len(matching) + 1}
        if record:
            attempts.append(trial)
        return trial
    return None


def _next_request(ledger, now):
    """The next request from the adopted pass, never one already measured.

    Upsizing is main's search: every failing victim one rank above its adopted rank. A victim
    whose last upsize gained under 10 % is first given its native edits (buffer, spacing, weaken,
    at most two each); once those are used up it is upsized again. Before the loop would end with
    a victim still failing, main's own search order is tried from the baseline (_main_order)."""
    adopted = ledger["passes"][ledger["adopted"]]
    if not adopted["excess_v"]:
        return None
    tried = {_request_key(item["victims_requested"], item["edits"]): item for item in ledger["passes"]}
    victims = dict(adopted["victims_requested"])
    edits = list(adopted["edits"])
    stopped = ledger.get("upsizing_stopped", {})
    failing = sorted(adopted["excess_v"])
    upsize = {net: int(victims.get(net, 0)) + 1 for net in failing
              if net not in stopped or _fallback(ledger, adopted, net, record=False) is None}
    request = {**victims, **upsize}
    measured = tried.get(_request_key(request, edits))
    if upsize and measured is None:
        return {"victims": request, **({"edits": edits} if edits else {})}

    def next_edit(nets):
        for net in nets:
            while (trial := _fallback(ledger, adopted, net, record=True)) is not None:
                if _request_key(victims, [*edits, trial]) not in tried:
                    return {"victims": victims, "edits": [*edits, trial], "trial": trial}

    ordinary = next_edit(net for net in failing if net in stopped) or _main_order(ledger)
    if ordinary:
        return ordinary
    # Zero excess cannot trigger the percentage stop. Only try a guard victim
    # that stayed at zero on this exact upsize, after all ordinary requests.
    return next_edit(net for net in adopted["guard_band"]
                     if net in upsize and net in measured["guard_band"]
                     and adopted["excess_v"][net] == measured["excess_v"][net] == 0.0)


def _explain(project: Path, results: dict, text: str) -> None:
    """Say on the check row itself why the flow did not repair its FAIL (the verdict is unchanged)."""
    path = project / "steps" / CHECK / "result.json"
    row = results.get(CHECK)
    if row is None or not path.is_file():
        return
    from flow_engine import write_json  # the engine's own result writer
    row["detail"] = (row.get("detail") or "") + f" Glitch repair: {text}."
    write_json(path, row)


def request_for_reentry(project: Path, results: dict, rows: list[str]) -> bool:
    """Plan the next repair for a run starting at the producer. The verdict is unchanged."""
    project = Path(project)
    if CHECK not in rows or PRODUCER in rows:
        return False
    path = project / REQUEST_REL
    work = _read(path) if os.environ.get("VIBEIC_GLITCH_SHARDS") else {}
    applied = {key: work[key] for key in ("applied_victims", "applied_edits") if key in work}
    now = measure(project, results, [CHECK], {})
    if now is None:
        return False
    if not now["excess_v"] or now["unrepairable"]:
        if applied:
            _write(path, applied)
        return False
    victims = dict(applied.get("applied_victims", {}))
    for net in sorted(now["excess_v"]):
        victims[net] = int(victims.get(net, 0)) + 1
    request = {"victims": victims}
    if applied.get("applied_edits"):
        request["edits"] = applied["applied_edits"]
    _write(path, {**applied, **request})
    _write(project / LEDGER_DIR_REL / "reentry_request.json", request)
    _explain(project, results, f"request for {len(now['excess_v'])} failing victim(s) written to {REQUEST_REL}; "
                               f"re-enter from {PRODUCER} to repair them")
    return True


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
        if ledger["adopted"] is not None and not request.get("final"):
            # The trial left no measurement (a row failed): regenerate the adopted design.
            adopted = ledger["passes"][ledger["adopted"]]
            ledger.setdefault("discarded", []).append({
                "victims_requested": dict(request.get("victims") or {}), "edits": list(request.get("edits") or []),
                "trial": request.get("trial"), "decision": "no measurement: regenerate the adopted design"})
            _write(project / REQUEST_REL, {"victims": adopted["victims_requested"], "final": True,
                                           **({"edits": adopted["edits"]} if adopted["edits"] else {})})
            _write(folder / "ledger.json", ledger)
            return True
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
    number = len(ledger["passes"])
    native_report = Path(now["report"])
    copy = folder / f"pass_{number}_glitch_noise.json"
    copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(now["report"], copy)
    now["report"] = str(copy.relative_to(project))
    ledger["passes"].append(now)
    rewind = False
    history = ledger.setdefault("adopted_history", [] if ledger["adopted"] is None else [ledger["adopted"]])
    # Rule 3: a pass whose native edit command failed is never adopted, a regeneration included; such a
    # final round ends the loop as main's does (its edit_errors stay in the ledger).
    if now["final"] and not now["edit_errors"] and _differs(ledger["passes"][ledger["adopted"]], now):
        # The fresh check of the adopted design (every deck simulated, no cache) disagrees with the
        # measurement the loop adopted it on. Judged by the adoption rule against the design it
        # replaced: still an improvement, it is adopted on this fresh measurement and the loop goes on;
        # otherwise the loop goes back to the replaced design, re-measured fresh, and goes on from there.
        ledger.pop("continue_after_fresh", None)
        replaced = ledger["passes"][history[-2]] if len(history) > 1 else None
        if replaced is None or (_improved(replaced, now) and not regressions(replaced, now)):
            ledger["adopted"] = number
            history[-1] = number
            now["aggressors"] = _aggressors(native_report)
            now["decision"] = "fresh check of the adopted design differs from its earlier measurement; continue from it"
            rewind = True
            if now["unrepairable"]:
                # As on the baseline branch: a failing victim judged against a margin judge() does not decide
                # on is not chased; the loop ends on this fresh row.
                now["decision"] += (f"; not repaired: failing victims judged against a margin that is not one "
                                    f"judge() decides on {now['unrepairable']}")
                _explain(project, results, now["decision"])
                rewind = False
        else:
            history.pop()
            ledger["adopted"] = history[-1]
            back = ledger["passes"][history[-1]]
            ledger["continue_after_fresh"] = True
            now["decision"] = (f"fresh check of the adopted design is worse than pass {history[-1]} it replaced: "
                               f"{'; '.join(regressions(replaced, now)) or 'no victim improved'}; back to pass "
                               f"{history[-1]}, re-measured fresh")
            _write(project / REQUEST_REL, {"victims": back["victims_requested"], "final": True,
                                           **({"edits": back["edits"]} if back["edits"] else {})})
            _write(folder / "ledger.json", ledger)
            return True
    elif now["final"] and not now["edit_errors"] and ledger.pop("continue_after_fresh", False):
        # The design gone back to, re-measured fresh and unchanged: the search goes on from it.
        ledger["adopted"] = number
        history[-1] = number
        now["aggressors"] = _aggressors(native_report)
        now["decision"] = "fresh re-measure of the design gone back to agrees; continue from it"
        rewind = True
    elif now["final"]:
        now["decision"] = "regenerated the adopted design; the loop ends"
        if now["excess_v"]:
            for net in now["excess_v"]:
                ledger.setdefault("blockers", {}).setdefault(net, []).append(
                    {"pass": number, "excess_v": now["excess_v"][net], "trial": None})
            _explain(project, results, f"residual blockers {sorted(now['excess_v'])}; see the per-pass ledger")
    elif ledger["adopted"] is None:
        ledger["adopted"] = number
        history.append(number)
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
        improved = _improved(base, now)
        worse = regressions(base, now)
        if not now["trial"]:
            for net, previous in base["excess_v"].items():
                if now["victims_requested"].get(net, 0) <= base["victims_requested"].get(net, 0):
                    continue
                current = now["excess_v"].get(net)
                if current is not None and math.isfinite(previous) and current > 0.9 * previous:
                    ledger.setdefault("upsizing_stopped", {}).setdefault(net, {
                        "pass": number, "previous_v": previous, "current_v": current})
        if improved and not worse:
            ledger["adopted"] = number
            history.append(number)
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
    if not rewind and not now["final"] and (now["cache_hits"]
                                            or ledger["passes"][ledger["adopted"]]["cache_hits"]):
        # The round about to stay published, or the adopted design's measurement, used cached decks:
        # the loop ends only on one fresh check of the adopted design (every deck simulated).
        adopted = ledger["passes"][ledger["adopted"]]
        _write(project / REQUEST_REL, {
            "victims": adopted["victims_requested"], "final": True,
            **({"edits": adopted["edits"]} if adopted["edits"] else {}),
        })
        now["decision"] += "; judge the adopted design once more with every deck simulated"
        rewind = True
    if not rewind:
        shutil.rmtree(project / glitch_deck_cache.CACHE_REL, ignore_errors=True)
    _write(folder / "ledger.json", ledger)
    return rewind
