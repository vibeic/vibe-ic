"""Step 70 diagnostics for the next baseline. These results cannot sign off a case."""

import math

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


def alignment(case, aligned, spef, slews, waveforms, replay):
    """Record all aligned-PASS pins; re-simulate only pins whose estimate reaches margin."""
    if not case["receivers"] or aligned.get("receiver_max_v") is None:
        return {"status": "NOT_MEASURED", "reason": "no aligned receiver transient"}
    levels = aligned.get("receivers_level_v") or {}
    if any(not math.isfinite(levels.get(f"{r['inst']}/{r['pin']}", math.nan))
           or not math.isfinite(r.get("margin_v") or math.nan) for r in case["receivers"]):
        return {"status": "NOT_MEASURED", "reason": "incomplete aligned receiver levels or margins"}
    passing = {f"{r['inst']}/{r['pin']}": r["margin_v"] for r in case["receivers"]
               if levels[f"{r['inst']}/{r['pin']}"] <= r["margin_v"]}
    if not passing:
        return {"status": "NOT_APPLICABLE", "reason": "no aligned-PASS receivers"}
    if (case.get("holding_basis") not in (glitch.HOLDING_LABEL, glitch.DECLARED_LABEL)
            or (case.get("holding_ohm") or 0) <= case["wire_ohm"]):
        return {"status": "NOT_MEASURED", "reason": "no linear holding resistance"}
    try:
        windows, reason = glitch._window_spans(case, spef, slews)
        _, _, stop = glitch.linear_deck([case], spef)
        horizon = max(stop, windows[1] if windows else 0)
        lag = max(math.log(2) * max(a["ramp_s"], 1e-13) for a in case["aggressors"])
        plans = alignment_ratios(case, waveforms(horizon + lag), horizon, windows)
    except (AttributeError, ImportError, KeyError, OSError, RuntimeError, ValueError) as exc:
        return {"status": "NOT_MEASURED", "reason": str(exc)}
    rows = {}
    for receiver, margin in passing.items():
        plan = plans[receiver]
        level = levels[receiver]
        estimate = level * plan["ratio"] * glitch.LINEAR_ALLOWANCE
        row = {**plan, "original_level_v": level, "margin_v": margin, "estimate_v": estimate,
               "replayed": estimate >= margin}
        if row["replayed"]:
            try:
                result = replay(plan["offsets_s"], aligned["shifts"])
                measured = (result.get("receivers_level_v") or {}).get(receiver)
                if measured is None or not math.isfinite(measured):
                    raise ValueError(result.get("error", "missing replay receiver"))
                level = max(level, measured)
                row["replayed_level_v"] = measured
            except (KeyError, OSError, RuntimeError, ValueError) as exc:
                rows[receiver] = {**row, "status": "NOT_MEASURED", "reason": str(exc)}
                continue
        rows[receiver] = {**row, "worst_level_v": level, "status": "FAIL" if level > margin else "PASS"}
    statuses = {row["status"] for row in rows.values()}
    return {"status": "FAIL" if "FAIL" in statuses else "NOT_MEASURED" if "NOT_MEASURED" in statuses else "PASS",
            "window_basis": "STA" if windows else reason, "receivers": rows}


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
    reference = ref_b().get("receivers_level_v") or {}
    failures = [key for key, margin in needed.items() if reference.get(key, -math.inf) > margin]
    missing = [key for key in needed if not math.isfinite(reference.get(key, math.nan))]
    return {"status": "FAIL" if failures else "NOT_MEASURED" if missing else "PASS",
            "failing_receivers": failures, "missing_receivers": missing}


def upstream_candidates(cases, spef, libs):
    """Find simulated glitches on the same pin and rail the victim driver holds."""
    voltage = max(lib["voltage"] for lib in libs)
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
            if receiver is None or not math.isfinite(bump if bump is not None else math.nan):
                missing.append(key)
                continue
            checked.append(key)
            if bump > receiver["margin_v"] / 2:
                matches.append({"receiver": key, "net": net, "state": upstream["state"], "pin": pin,
                                "bump_v": bump, "margin_v": receiver["margin_v"]})
        yield case, checked, matches, missing


def report_cases(cases, spef, libs):
    alignment_rows = [{"net": c["net"], "state": c["state"], **c["alignment_shadow"]}
                      for c in cases if "alignment_shadow" in c]
    numerics = [{"net": c["net"], "state": c["state"], **c["near_step_numerics_shadow"]}
                for c in cases if "near_step_numerics_shadow" in c]
    upstream = [{"net": c["net"], "state": c["state"], "checked_inputs": checked,
                 "exceeding_inputs": matches, "missing_inputs": missing,
                 "status": "NOT_MEASURED" if matches or missing else "MONITOR"}
                for c, checked, matches, missing in upstream_candidates(cases, spef, libs)]
    return {"evidence_class": "diagnostic", "alignment": alignment_rows, "near_step_numerics": numerics,
            "upstream_margin": {"cases": len(upstream), "qualifying_cases": sum(bool(r["exceeding_inputs"])
                                                                              for r in upstream), "rows": upstream}}
