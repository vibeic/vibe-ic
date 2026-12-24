"""Step 70 diagnostics for the next baseline. These results cannot sign off a case."""

import math
from pathlib import Path
import re

import glitch_noise as glitch


def _interval_peak(values, times, lo, hi, table):
    """Maximize the piecewise-linear interpolant on each closed interval."""
    import numpy as np

    left = np.searchsorted(times, lo, side="left")
    right = np.searchsorted(times, hi, side="right") - 1
    count = np.maximum(right - left + 1, 1)
    power = np.floor(np.log2(count)).astype(int)
    left = np.minimum(left, len(times) - 1)
    later = table[power, np.maximum(0, right - (1 << power) + 1)]
    earlier = table[power, left]
    peak = np.where(values[later] > values[earlier], later, earlier)
    ages = np.where(right >= left, times[peak], lo)
    magnitudes = np.interp(ages, times, values)
    for endpoint in (lo, hi):
        edge = np.interp(endpoint, times, values)
        better = edge > magnitudes
        ages = np.where(better, endpoint, ages)
        magnitudes = np.maximum(magnitudes, edge)
    return magnitudes, ages


def _peak_table(values):
    import numpy as np

    rows = [np.arange(len(values))]
    size = 1
    while 2 * size <= len(values):
        old = rows[-1]
        row = old.copy()
        row[:-size] = np.where(values[old[size:]] > values[old[:-size]], old[size:], old[:-size])
        rows.append(row)
        size *= 2
    return np.stack(rows)


def alignment_ratios(case, waves, horizon, windows=None):
    """Find the worst legal placement on the sampled linear model, independently for each pin.

    For fixed observation time each source independently maximizes over a closed age interval.
    The envelope is the maximum of its values at the two endpoints and the interior knots.
    Between endpoint/knots crossings the envelope is convex, so the peak of the sum is at one
    of those crossings. Unconstrained sources contribute their own peak at every instant.
    """
    import numpy as np

    if waves.get("error"):
        raise ValueError(waves["error"])
    dt, responses = waves["dt"], waves["h"]
    if not math.isfinite(dt) or dt <= 0 or not math.isfinite(horizon) or horizon <= 0:
        raise ValueError("invalid linear waveform time grid")
    lags = {a["net"]: math.log(2) * (a["ramp_s"] if a["ramp_s"] > 0 else 1e-13)
            for a in case["aggressors"]}
    if not lags or set(lags) != responses.keys():
        raise ValueError("incomplete aggressor waveforms")
    spans, period = windows if windows else ({}, None)
    count = math.ceil((horizon + max(lags.values())) / dt) + 1
    times = np.arange(count) * dt
    # All aligned responses share a 50% crossing, rather than an edge start.
    aligned_knots = np.unique(np.concatenate([times - lag for lag in lags.values()]))
    aligned_knots = aligned_knots[aligned_knots <= horizon]
    if period is not None:
        knots = np.append(times[times < period], period)
        phases = [np.array([0.0])]
        for net, span in spans.items():
            if span is not None:
                phases.extend((knots + endpoint - lags[net]) % period for endpoint in span)
        phases = np.unique(np.concatenate(phases))
    per_node = {}
    for node in dict.fromkeys(r["node"] for r in case["receivers"]):
        values = {}
        for net in lags:
            series = np.asarray(responses[net][node][:count], dtype=float)
            if series.shape != times.shape or not np.isfinite(series).all():
                raise ValueError("incomplete or nonfinite receiver waveform")
            values[net] = series
        aligned = sum(np.interp(aligned_knots + lags[net], times, series, left=0.0)
                      for net, series in values.items()).max()
        if aligned <= 0:
            raise ValueError("nonpositive all-aligned linear peak")
        offsets = {}
        if period is None:
            worst = 0.0
        else:
            total = np.zeros(len(phases))
            receiver_ages = {}
        for net, series in values.items():
            span = spans.get(net)
            if span is None:
                peak = int(np.argmax(series))
                offsets[net] = float(lags[net] - times[peak])
                if period is None:
                    worst += series[peak]
                else:
                    total += series[peak]
                continue
            age_hi = (phases - (span[0] - lags[net])) % period
            age_lo = age_hi - (span[1] - span[0])
            period_values = np.interp(knots, times, series)
            table = _peak_table(period_values)
            current, age = _interval_peak(period_values, knots, np.maximum(0, age_lo), age_hi, table)
            # When the window straddles the observation, that same phase also
            # admits a preceding occurrence. Each deck replays a single edge.
            previous, previous_age = _interval_peak(
                period_values, knots, np.minimum(period, period + age_lo), np.full(len(phases), period), table)
            earlier = (age_lo <= 0) & (previous > current)
            total += np.where(earlier, previous, current)
            receiver_ages[net] = np.where(earlier, previous_age, age)
        if period is None:
            instant = None
        else:
            index = int(np.argmax(total))
            worst, instant = total[index], float(phases[index])
            offsets.update({net: float(lags[net] - ages[index]) for net, ages in receiver_ages.items()})
        per_node[node] = {"ratio": float(worst / aligned), "aligned_linear_v": float(aligned),
                          "worst_linear_v": float(worst), "offsets_s": offsets, "instant_s": instant}
    return {f"{r['inst']}/{r['pin']}": per_node[r["node"]] for r in case["receivers"]}



def linear_waveforms(case, spef, folder, run, period):
    """Require this invocation's complete native waveform before consuming the ratios."""
    folder.mkdir(parents=True, exist_ok=False)

    def read_native(argv, cwd):
        process = run(argv, cwd)
        wave = folder / "window_linear.txt"
        if not glitch._transient_complete(process, wave):
            raise ValueError("shadow linear transient did not complete")
        deck = Path(argv[-1]).read_text()
        command, = re.findall(r"(?m)^wrdata .+$", deck)
        columns = command.split()[2:]
        counts = re.findall(r"(?m)^\s*No\. of Data Rows\s*:\s*(\d+)\s*$", process.stdout)
        previous, count = 0.0, 0
        with wave.open() as stream:
            for count, line in enumerate(stream, 1):
                row = list(map(float, line.split()))
                if (len(row) != len(columns) + 1 or not all(map(math.isfinite, row))
                        or row[0] < previous or (count == 1 and row[0] != 0)
                        or (columns[-1] == "vibeic_sample" and row[-1] != count - 1)):
                    raise ValueError("invalid shadow linear waveform sample")
                previous = row[0]
        if len(counts) != 1 or count < 2 or count != int(counts[0]):
            raise ValueError("shadow linear waveform row count mismatch")
        return process

    return glitch.linear_waveforms(case, spef, folder, read_native, period)

def alignment(case, aligned, spef, slews, waveforms, replay, trigger_band=None, reference_levels=None):
    """Record all aligned-PASS pins; re-simulate only pins whose estimate reaches margin.

    `trigger_band(margin)` lowers the replay line by the error of the numerics that measured the
    aligned levels (the candidate guard band, or base_error_v where REF-B re-decides), so an uncertain
    level is replayed, never skipped. `reference_levels` (the native REF-B levels of a case REF-B
    decided) raise a pin's level to the REF-B level where that is higher; a pin REF-B did not read is
    NOT_MEASURED, never judged on the original level alone."""
    if not case["receivers"] or aligned.get("receiver_max_v") is None:
        return {"status": "NOT_MEASURED", "reason": "no aligned receiver transient"}
    levels = dict(aligned.get("receivers_level_v") or {})
    if reference_levels is not None:
        missing = [f"{r['inst']}/{r['pin']}" for r in case["receivers"]
                   if not math.isfinite(reference_levels.get(f"{r['inst']}/{r['pin']}", math.nan))]
        if missing:
            return {"status": "NOT_MEASURED", "reason": f"REF-B did not read {missing}"}
        for key, value in reference_levels.items():
            if key in levels:
                levels[key] = max(levels[key], value)
    if any(not math.isfinite(levels.get(f"{r['inst']}/{r['pin']}", math.nan))
           or not math.isfinite(r.get("margin_v") or math.nan) for r in case["receivers"]):
        return {"status": "NOT_MEASURED", "reason": "incomplete aligned receiver levels or margins"}
    passing = {f"{r['inst']}/{r['pin']}": r["margin_v"] for r in case["receivers"]
               if levels[f"{r['inst']}/{r['pin']}"] <= r["margin_v"]}
    if (case.get("holding_basis") not in (glitch.HOLDING_LABEL, glitch.DECLARED_LABEL)
            or (case.get("holding_ohm") or 0) <= case["wire_ohm"]):
        return {"status": "NOT_MEASURED", "reason": "no linear holding resistance"}
    try:
        windows, reason = glitch._window_spans(case, spef, slews)
        _, _, stop = glitch.linear_deck([case], spef)
        horizon = max(stop, windows[1] if windows else 0)
        lag = max(math.log(2) * max(a["ramp_s"], 1e-13) for a in case["aggressors"])
        plans = alignment_ratios(case, waveforms(horizon + lag), horizon, windows)
    except Exception as exc:
        return {"status": "NOT_MEASURED", "reason": repr(exc)}
    rows = {}
    for receiver, margin in passing.items():
        plan = plans[receiver]
        level, measuring = levels[receiver], [aligned]
        estimate = level * plan["ratio"] * glitch.LINEAR_ALLOWANCE
        line = margin - (trigger_band(margin) if trigger_band else 0.0)
        row = {**plan, "original_level_v": level, "margin_v": margin, "estimate_v": estimate,
               "replay_line_v": line, "replayed": estimate >= line}
        if row["replayed"]:
            try:
                result = replay(plan["offsets_s"], aligned["shifts"])
                measured = (result.get("receivers_level_v") or {}).get(receiver)
                if measured is None or not math.isfinite(measured):
                    raise ValueError(result.get("error", "missing replay receiver"))
                level, measuring = max(level, measured), [aligned, result]
                row["replayed_level_v"] = measured
                row["replay_numerics"] = result.get("shadow_numerics")
            except Exception as exc:
                rows[receiver] = {**row, "status": "NOT_MEASURED", "reason": repr(exc)}
                continue
        rows[receiver] = {**row, "worst_level_v": level, "status": glitch.relaxed_grade(level, margin, *measuring)}
    statuses = {row["status"] for row in rows.values()}
    status = ("FAIL" if "FAIL" in statuses else "NOT_MEASURED" if "NOT_MEASURED" in statuses else
              "PASS" if statuses else "NOT_APPLICABLE")
    result = {"status": status, "window_basis": "STA" if windows else reason, "receivers": rows}
    # A case can pass the original timing-window replay after failing full alignment.
    # Its pin-specific offsets are still needed when transferring an upstream pulse.
    if nonpassing := {pin: plan["offsets_s"] for pin, plan in plans.items() if pin not in passing}:
        result["window_offsets_by_receiver"] = nonpassing
    return result


def near_step_numerics(case, settled, stepped, base_error_fraction=None, ref_b=None):
    """Apply D4 condition 3 in shadow; the error bound belongs to the measured PDK."""
    if not stepped:
        return {"status": "NOT_APPLICABLE"}
    levels = settled.get("receivers_level_v") or {}
    if base_error_fraction is None:
        return {"status": "NOT_MEASURED", "reason": "near-step BASE/REF-B error not measured for this PDK"}
    if not math.isfinite(base_error_fraction) or base_error_fraction < 0:
        return {"status": "NOT_MEASURED", "reason": "invalid BASE/REF-B error"}
    if not case["receivers"] or any(
        not math.isfinite(levels.get(f"{r['inst']}/{r['pin']}", math.nan))
        or not math.isfinite(r.get("margin_v") or math.nan) for r in case["receivers"]
    ):
        return {"status": "NOT_MEASURED", "reason": "incomplete BASE receiver levels or margins"}
    needed = {}
    for r in case["receivers"]:
        key, margin = f"{r['inst']}/{r['pin']}", r["margin_v"]
        level = levels[key]
        if base_error_fraction > 0.01 and 0 <= margin - level < margin * base_error_fraction:
            needed[key] = margin
    if not needed:
        return {"status": "NOT_APPLICABLE", "base_error_fraction": base_error_fraction}
    if ref_b is None:
        return {"status": "NOT_MEASURED", "reason": "REF-B replay missing", "receivers": list(needed)}
    try:
        native = ref_b()
        reference = native.get("receivers_level_v") or {}
    except Exception as exc:
        return {"status": "NOT_MEASURED", "reason": repr(exc), "receivers": list(needed)}
    failures = [key for key, margin in needed.items() if reference.get(key, -math.inf) > margin]
    missing = [key for key in needed if not math.isfinite(reference.get(key, math.nan))]
    return {"status": "FAIL" if failures else "NOT_MEASURED" if missing else "PASS",
            "failing_receivers": failures, "missing_receivers": missing}



def ref_b_runner(run):
    """Use the registered WP5 REF-B controls for the diagnostic deck only."""
    def simulate(argv, cwd):
        deck = Path(argv[-1])
        text = deck.read_text()
        text, options = re.subn(r"(?m)^\.option method=gear$",
                               ".option method=gear reltol=1e-5 trtol=1 chgtol=1e-17", text)
        text, transient = re.subn(r"(?m)^(tran 2p \S+)$", r"\1 0 2p", text)
        if options != 1 or transient != 1:
            raise ValueError("unexpected BASE transient settings for REF-B")
        deck.write_text(text)
        return run(argv, cwd)
    return simulate


def upstream_candidates(cases, spef, libs):
    """Find simulated glitches on the same pin and rail the victim driver holds."""
    voltage = glitch.core_supply(libs)
    by_net = {(case["net"], case["state"]): case for case in cases}
    inputs = {}
    for net, entry in spef["nets"].items():
        for sink in entry["sinks"]:
            inputs.setdefault(sink["inst"], {})[sink["pin"]] = net
    for case in cases:
        simulation = case.get("simulation") or {}
        levels = simulation.get("receivers_level_v") or {}
        if case["verdict"] != "PASS" or not any(
            0 <= r["margin_v"] - levels.get(f"{r['inst']}/{r['pin']}", -math.inf) < 0.1 * voltage
            for r in case["receivers"]
        ):
            continue
        driver = spef["nets"][case["net"]]["driver"]
        _, cell = glitch._cell(libs, driver.get("cell"))
        plan = glitch.drive_plan(cell, driver["pin"], int(case["state"] == "high"), toggle=False) if cell else None
        if plan is None:
            yield case, [], [], ["no transistor driver input state"]
            continue
        static = plan.get("static") or plan.get("after") or {}
        checked, matches, missing = [], [], []
        for pin, rail in static.items():
            key = f"{driver['inst']}/{pin}"
            net = inputs.get(driver["inst"], {}).get(pin)
            upstream = by_net.get((net, "high" if rail else "low"))
            if upstream and upstream.get("reason") == "uncoupled":
                checked.append(key)
                continue
            receiver = next((r for r in (upstream or {}).get("receivers", ())
                             if f"{r['inst']}/{r['pin']}" == key), None)
            measured = ((upstream or {}).get("simulation") or {}).get("receivers_v", {})
            bump = measured.get(key)
            if (receiver is None or not math.isfinite(receiver.get("margin_v") or math.nan)
                    or not math.isfinite(bump if bump is not None else math.nan)):
                missing.append(key)
                continue
            checked.append(key)
            if bump > receiver["margin_v"] / 2:
                matches.append({"receiver": key, "net": net, "state": upstream["state"], "pin": pin,
                                "bump_v": bump, "margin_v": receiver["margin_v"]})
        yield case, checked, matches, missing



def _receiver_pulse(receiver, capture):
    """Read a receiver column from the same successful, indexed transient simulate_case read."""
    deck = Path(capture[-1])
    name = glitch._node(receiver["node"])
    line, = re.findall(r"(?m)^wrdata (.+ vibeic_sample)$", deck.read_text())
    filename, *columns = line.split()
    index = columns.index(f"v({name})") + 1
    # Match simulate_case: the earliest switching edge stays at 6 ns.
    switch = 6e-9
    trace = {}
    with Path(filename).open() as stream:
        for line in stream:
            values = line.split()
            trace[float(values[0])] = float(values[index])
    quiet = next(v for t, v in reversed(trace.items()) if t <= switch - 0.5e-9)
    response = [(t, v - quiet) for t, v in trace.items() if t >= switch - 1e-9]
    if not response:
        raise ValueError("upstream receiver pulse is empty")
    # Qualification uses the original transient. Preserve the sign of the native
    # excursion at the legal offsets, where its amplitude can be lower.
    when, _ = max(response, key=lambda row: abs(row[1]))
    return [(time - when, delta) for time, delta in response]


def _input_pulse(pin, switch, pulse, run):
    """Put the transferred transient on the held driver input, peaking at the target instant."""

    def inject(argv, cwd):
        deck = Path(argv[-1])
        text = deck.read_text()
        source = re.compile(rf"(?m)^(VS[0-9]+ vdrv_{re.escape(pin)} 0) ([-+.0-9eE]+)$")
        matches = list(source.finditer(text))
        if len(matches) != 1:
            raise ValueError(f"cannot inject the upstream waveform: {len(matches)} DC sources drive input {pin}")
        if switch + pulse[0][0] <= 0:
            raise ValueError("cannot inject the upstream waveform: the pulse would start before t=0")
        match = matches[0]
        rail = float(match[2])
        points = "".join(f"\n+ {switch + t:.16g} {rail + delta:.16g}" for t, delta in pulse)
        text = (text[:match.start()] + f"{match[1]} PWL(0 {rail:.16g} 5e-9 {rail:.16g}{points} )"
                + text[match.end():])
        # Preserve the upstream tail when this waveform is longer than the original deck.
        text = re.sub(r"(?m)^(tran \S+ )(\S+)([^\n]*)$",
                      lambda m: f"{m[1]}{max(float(m[2]), switch + pulse[-1][0]):.16g}{m[3]}", text, count=1)
        deck.write_text(text)
        return run(argv, cwd)

    return inject


def _receiver_offsets(case, pin):
    alignment = case.get("alignment_shadow", {})
    if pin in alignment.get("receivers", {}):
        return alignment["receivers"][pin]["offsets_s"]
    if pin in alignment.get("window_offsets_by_receiver", {}):
        return alignment["window_offsets_by_receiver"][pin]
    raise ValueError(f"no permitted offsets for {pin}: {alignment.get('reason', 'missing receiver')}")


def _replay_upstream(case, matches, missing, by_net, replays):
    levels = (case.get("simulation") or {}).get("receivers_level_v") or {}
    results, errors = [], []
    for match in matches:
        upstream = by_net[(match["net"], match["state"])]
        pin = match["receiver"]
        try:
            receiver = next(r for r in upstream["receivers"] if f"{r['inst']}/{r['pin']}" == pin)
            offsets = _receiver_offsets(upstream, pin)
            capture = []

            def record(run):
                def invoke(argv, cwd):
                    capture.append(argv[-1])
                    return run(argv, cwd)
                return invoke

            if case.get("settling_s") or upstream.get("settling_s"):
                raise ValueError("the case's edges were moved to let its deck settle; this replay assumes the original instant")
            actual = replays[id(upstream)](offsets, record)
            if actual.get("receiver_max_v") is None:
                raise ValueError(actual.get("error", "upstream deck did not complete"))
            pulse = _receiver_pulse(receiver, capture)
            for r in case["receivers"]:
                target = f"{r['inst']}/{r['pin']}"
                offsets = _receiver_offsets(case, target)
                switch = 6e-9 - min([0.0, *offsets.values()])
                # Keep the complete pulse after the quiet window without changing
                # its timing relative to the local aggressors.
                delay = max(0.0, 6e-9 - (switch + pulse[0][0]))
                result = replays[id(case)](
                    offsets, lambda run: _input_pulse(match["pin"], switch + delay, pulse, run),
                    start_delay=delay)
                level = (result.get("receivers_level_v") or {}).get(target)
                if level is None or not math.isfinite(level):
                    raise ValueError(result.get("error", f"no injected measurement at {target}"))
                worst = max(levels[target], level)
                results.append({"upstream_receiver": pin, "receiver": target, "injected_level_v": level,
                                "worst_level_v": worst, "margin_v": r["margin_v"],
                                "replay_numerics": result.get("shadow_numerics"),
                                "status": glitch.relaxed_grade(worst, r["margin_v"], case["simulation"], actual, result)})
        except Exception as exc:
            errors.append({"receiver": pin, "reason": repr(exc)})
    status = ("FAIL" if any(r["status"] == "FAIL" for r in results) else
              "NOT_MEASURED" if missing or errors or any(r["status"] == "NOT_MEASURED" for r in results) else
              "PASS" if results else "MONITOR")
    return {"replays": results, "replay_errors": errors, "status": status}


def report_cases(cases, spef, libs, replays):
    alignment_rows = [{"net": c["net"], "state": c["state"], "original_status": c["verdict"],
                       **c["alignment_shadow"]} for c in cases if "alignment_shadow" in c]
    numerics = [{"net": c["net"], "state": c["state"], **c["near_step_numerics_shadow"]}
                for c in cases if "near_step_numerics_shadow" in c]
    by_net = {(case["net"], case["state"]): case for case in cases}
    upstream = [{"net": c["net"], "state": c["state"], "checked_inputs": checked,
                 "exceeding_inputs": matches, "missing_inputs": missing,
                 **_replay_upstream(c, matches, missing, by_net, replays)}
                for c, checked, matches, missing in upstream_candidates(cases, spef, libs)]
    return {"evidence_class": "diagnostic", "alignment": alignment_rows, "near_step_numerics": numerics,
            "upstream_margin": {"cases": len(upstream), "qualifying_cases": sum(bool(r["exceeding_inputs"])
                                                                              for r in upstream), "rows": upstream}}


def guarded_report(cases, spef, libs, replays):
    """The shadow boundary for the report: a failure is the shadow's NOT_MEASURED, never the row's."""
    try:
        return report_cases(cases, spef, libs, replays)
    except Exception as exc:
        return {"evidence_class": "diagnostic", "status": "NOT_MEASURED", "reason": f"shadow error: {exc!r}"}
