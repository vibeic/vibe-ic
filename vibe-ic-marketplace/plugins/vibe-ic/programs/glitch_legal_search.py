"""The highest receiver level over the alignments OpenSTA's arrival windows allow, found by simulation.

glitch_noise.standard_b_decision samples four alignments of a victim's aggressors. Two of them ignore the arrival
windows, so they can sit above a margin at an alignment that never happens while every legal sample is clear. For
such a case decide() searches the legal alignments with the plugin's own transistor decks:

  box      each aggressor's arrival window, joined with its windows from the measured-capacitance OpenSTA runs that the
           decision also counts as legal, widened on both sides by the constraints' clock uncertainty. It contains every
           alignment the decision calls legal, so a PASS over it holds over those;
  starts   every receiver's highest peak of the linear screen's legal alignments and every other one that the screen's
           own limit does not clear (every peak where an IO pad cell on a screened net keeps the screen from clearing
           anything), the legal alignment with the most edges together, and what a search under the candidate numerics
           found highest;
  ascent   from each start whose deck is not more than the alignment guard below the highest level climbed to (what is
           left out is recorded): a sweep moves one aggressor at a time by a step both ways; then the best legal deck
           is taken among the single moves, all improving moves together, and every aggressor at the peak of the
           parabola through its three levels (whole and half way). A step past an aggressor's window's edge is made by
           all the others the other way (_relative()): only the distances between crossings count. It ends when a whole
           sweep of the finest step raises nothing; the residual is then the largest change of a receiver's level within
           that last sweep. It also ends after a sweep of the coarse step whose own decks leave no room for a peak that
           matters (allowance(), which is then the residual): highest level + alignment guard + numerics band +
           allowance is within every margin.

A deck stands for the alignment it aims at only when its own crossings land there within the finest step; otherwise it
runs again with its measured crossing errors removed. An incomplete deck ends the search without a verdict.

PASS: every climb ended in one of these ways, and highest legal level + declared alignment guard + residual is within
every margin. FAIL: a deck the decision's own legality test accepts is above a margin. Otherwise NOT_MEASURED.
A search, like the four samples, is a calibrated method and not a proof. No margin or guard is set here.

Every finished deck is appended to a journal, and a deck whose plain inputs (case, holding vectors, numerics, aggressor
offsets) equal a journal entry's is read from it instead of simulated, so an interrupted search resumes. After the
climbs, every other journal deck of the same inputs counts like one of the search: one inside the box that is higher
than every climb's end is climbed from. The deck that decides is always simulated by the run that reports it, and must
reproduce its journal entry."""
import json
import math
import re
import threading

import glitch_noise as glitch

#: Search steps: a coarse ascent, then the fine one whose last sweep gives the residual.
STEPS_S = (16e-12, 4e-12)
#: Aggressors moved: linear contribution within the window at the start's instant at least this share of the total (for
#: the edges-together start, which has no linear instant: highest linear response at any time at least this share).
ACTIVE_SHARE = 0.01
#: A parabola's peak is trusted this many steps away; a side without one is moved this far (allowance()).
REACH_STEPS = 4
#: Two linear peaks of one receiver closer in time than this are one start, the higher one.
START_SEPARATION_S = 0.5e-9
#: A move counts only when it raises a level by more than this (deck-to-deck numerical noise).
NOISE_V = 1e-5
#: Planned crossings stay this far inside their windows.
INSIDE_S = 1e-12
#: A deck off its aim runs again with the measured crossing errors removed, at most this often, and not when it misses
#: the box by more than CORRECT_S. A start's own deck, whose edges no nearby deck has corrected yet, may miss it by up
#: to START_SEPARATION_S, and runs again beyond CORRECTIONS for as long as every try more than halves its largest miss
#: (a clock neighbour that keeps 40 % of its error lands on the fifth try): a start that never lands leaves the whole
#: search without a verdict.
CORRECT_S, CORRECTIONS = 50e-12, 3
#: In a coarse sweep that may end the climb, aggressors whose linear droops together fill at most this part of the room
#: under the margins are charged the droop instead of two decks each (droops()).
CHARGED_ROOM = 0.5
#: The charged aggressors as one mover of the sweep.
TOGETHER = "the charged aggressors together"


def box(case, spef, slews):
    """({aggressor: (earliest s, latest s)}, period) searched, or (None, why)."""
    found, why = glitch._window_spans(case, spef, slews)
    if found is None:
        return None, why
    spans, period = found
    windows = [spans]
    for key in ("_measured", "_io_measured"):
        if slews.get(key):
            union = glitch.union_windows(slews[key], slews)
            result, why = glitch._window_spans(case, spef, union)
            if result is None:
                return None, why
            windows.append(result[0])
    for other in windows:
        for net, span in other.items():
            if span is None or spans[net] is None:
                return None, f"aggressor {net} has no bounded arrival window"
            low, high = min(spans[net][0], span[0]), max(spans[net][1], span[1])
            if not high - low < period:
                return None, f"aggressor {net} has no bounded arrival window"
            spans[net] = (low, high)
    widen = slews.get("_clock_uncertainty_s")
    if widen is None:
        return None, "the constraints' clock uncertainty is not recorded"
    wide = [net for net, (low, high) in spans.items() if not high - low + 2 * widen < period]
    if wide:
        return None, f"aggressor {wide[0]} has no bounded arrival window with the clock uncertainty"
    return ({net: (low - widen, high + widen) for net, (low, high) in spans.items()}, period), None


def _miss(crossings, spans, period):
    """The smallest over one common shift of the largest distance of a crossing outside its window."""
    lows = {a: (low - crossings[a]) % period for a, (low, _) in spans.items()}
    width = {a: high - low for a, (low, high) in spans.items()}

    def outside(t, a):
        x = (t - lows[a]) % period
        return 0.0 if x <= width[a] else min(x - width[a], period - x)
    return min(max(outside(t, a) for a in spans)
               for t in [*lows.values(), *((lows[a] + width[a]) % period for a in spans)])


def _start_at(targets, spans, period, moved):
    """The start at a deck's own alignment: the common shift that leaves every crossing the most room in its window."""
    lows = {a: (low - targets[a]) % period for a, (low, _) in spans.items()}
    room, shift = max((min(high - low - (t - lows[a]) % period for a, (low, high) in spans.items()), t)
                      for t in lows.values())
    shift, ranges = shift + room / 2, {}
    for a in moved:
        low, high = spans[a]
        k = round((targets[a] + shift - (low + high) / 2) / period)
        pad = min(INSIDE_S, (high - low) / 2)
        ranges[a] = (low + k * period - shift + pad, high + k * period - shift - pad)
    return {"targets": {**targets, **{a: min(max(targets[a], low), high) for a, (low, high) in ranges.items()}},
            "range": ranges, "always": True}


def _parabola(points):
    """(bend, peak move or None) of the parabola through three (move, level); bend < 0 has a peak."""
    (a, x), (b, y), (c, z) = points
    bend = ((z - y) / (c - b) - (y - x) / (b - a)) / (c - a)
    slope = (y - x) / (b - a) - bend * (a + b)
    return bend, -slope / (2 * bend) if bend < 0 else None


def allowance(at, sweep, edges, highest):
    """What a climb could still gain on one receiver after a complete sweep of the coarse step: {"volts", "moves":
    {aggressor: where its gain is expected}, "open": {(aggressor, side) without a peak in sight}}, or None where the
    sweep does not point to a near peak. Moves are in steps from the climb's alignment, whose level is `at`; sweep:
    {aggressor: {move: level}}; edges: {aggressor: (move to its window's start, to its end)}; highest: this is the
    receiver whose level the climb raises.

    Each aggressor gains at most what its own levels show: the peak of the parabola through its highest level and the
    levels on both sides, or beyond its last level a peak within REACH_STEPS. A side without such a peak is open: it is
    taken to rise on to the window's edge, along its parabola where that bends down, else straight.
    Together they gain, to first order and whatever their cross terms, at most the sum of slope x distance where the
    level is concave: every aggressor with a peak counts at least its slope over the farthest such peak, one step or
    more. The sum is never less than the largest change a single step made. All aggressors together must bend down to a
    peak within REACH_STEPS."""
    slopes = bends = straight = 0.0
    distance, peaked, moves, open_sides = 1.0, [], {}, set()
    for a, levels in sweep.items():
        points = sorted({0.0: at, **levels}.items())
        k = [move for move, _ in points].index(0.0)
        if 0 < k < len(points) - 1:
            bend, _ = _parabola(points[k - 1:k + 2])
            slope = abs((points[k + 1][1] - at) / points[k + 1][0] - bend * points[k + 1][0])
            bends -= 2 * bend
        else:
            slope = max([0.0, *((level - at) / abs(move) for move, level in points if move and abs(move) <= 1.001)])
        slopes += slope
        top = max(range(len(points)), key=lambda i: points[i][1])
        moves[a], gain, unseen = points[top][0], points[top][1] - at, 0.0
        if 0 < top < len(points) - 1:
            bend, peak = _parabola(points[top - 1:top + 2])
            if peak is not None:
                moves[a] = peak
                gain -= bend * (peak - points[top][0]) ** 2
        for side, (end, inner) in ((-1, points[:2]), (1, points[:-3:-1])):
            edge = edges[a][side > 0]
            if end[1] <= inner[1] or abs(edge - end[0]) < 1e-3:
                continue  # it falls towards this side, or ends at the window's edge
            rise = (end[1] - inner[1]) / abs(end[0] - inner[0])
            bend, peak = _parabola(points[:3] if side < 0 else points[-3:]) if len(points) > 2 else (0.0, None)
            stop = edge if peak is None or abs(peak) > abs(edge) else peak
            if peak is None:
                beyond = end[1] - at + rise * abs(edge - end[0])
            else:
                beyond = end[1] - at + bend * ((stop - peak) ** 2 - (end[0] - peak) ** 2)
            if abs(stop) <= REACH_STEPS:
                if beyond > gain:
                    moves[a], gain = stop, beyond
            else:
                open_sides.add((a, side))
                if beyond > unseen:
                    unseen, moves[a] = beyond, side * float(REACH_STEPS)
        if unseen:
            straight += max(unseen, gain)
        else:
            peaked.append((slope, gain))
            distance = max(distance, abs(moves[a]))
    if highest and slopes > bends * REACH_STEPS:
        return None
    largest = max(abs(level - at) for levels in sweep.values() for move, level in levels.items() if abs(move) <= 1.001)
    return {"volts": max(largest, straight + sum(max(slope * distance, gain) for slope, gain in peaked)),
            "moves": moves, "open": open_sides}


def _reaches(start, targets, step):
    """{aggressor: (lowest, highest move)} in steps: to its window's edges, and _relative() to the others, which adds
    what the one with the most room can move the other way."""
    edges = {a: ((low - targets[a]) / step, (high - targets[a]) / step) for a, (low, high) in
             start["range"].items()}
    return edges, {a: (low - max([0.0, *(e[1] for b, e in edges.items() if b != a)]),
                       high + max([0.0, *(-e[0] for b, e in edges.items() if b != a)]))
                   for a, (low, high) in edges.items()}


def _relative(start, targets, aims):
    """`targets` with the aggressors of `aims` there. What an aim lies beyond its window's edge, all the others move
    the other way, each up to its own edge: only the distances between crossings count, so a peak an aggressor
    cannot reach may be reached by the others together, which no single move of theirs shows."""
    ranges, asked = start["range"], {a: v for a, v in aims.items() if a in start["range"]}
    back = (max([0.0, *(v - ranges[a][1] for a, v in asked.items())])
            + min([0.0, *(v - ranges[a][0] for a, v in asked.items())]))
    aims = {**targets, **aims}
    return {**aims, **{a: min(max(aims[a] - back, low), high) for a, (low, high) in ranges.items()
                       if back or a in asked}}


def allowed(level, sweep, edges, wide, charged, lead, reach=math.inf):
    """{receiver: allowance() of a complete coarse sweep around `level` {receiver: V}}, or None where it does not point to a
    near peak. sweep: [(aggressor, move in steps, {receiver: V})]; edges, wide: _reaches(); `charged`: droops() of the
    aggressors without own decks, added; `lead`: the receiver the climb raises. The sweep is read with and without the
    moves past a window's edge, and the larger allowance counts."""
    # A deck can report extra probes with no droop estimate. Fall back to individual sweeps.
    if any(not level.keys() <= volts.keys() for volts in charged.values()):
        return None
    views = []
    # A peak just beyond REACH_STEPS must not allow less than one just inside, which bounds the others' moves too.
    for limits, reach in ((edges, reach), (wide, reach), (edges, REACH_STEPS), (wide, REACH_STEPS)):
        found = {}
        for a, move, levels in sweep:
            if limits[a][0] - 1e-3 <= move <= limits[a][1] + 1e-3:
                found.setdefault(a, {})[move] = levels
        limits = {a: (max(low, -reach), min(high, reach)) for a, (low, high) in limits.items()}
        views.append({k: allowance(level[k], {a: {move: levels[k] for move, levels in sides.items()}
                                              for a, sides in found.items()}, limits, k == lead)
                      for k in level})
    if not all(all(view.values()) for view in views):
        return None
    return {k: {"volts": max(view[k]["volts"] for view in views) + sum(volts[k] for volts in charged.values()),
                "moves": views[1][k]["moves"], "open": views[0][k]["open"] | views[1][k]["open"]}
            for k in level}


def holds_again(record, old, margins, guards, band):
    """(residual_v, "") where a finished PASS of decide() also holds under other receiver margins, guard bands or
    another allowance(), from its record alone; else (None, why it does not tell). `old`, `margins`: {receiver: V}."""
    def lead(level, m):
        return max(m, key=lambda k: level[k] / m[k])
    level, ends, residual = record["level_v"], record.get("climb_ends") or (), dict.fromkeys(margins, 0.0)
    left = [s.get("level_v") for s in record["skipped_starts"]] + [p.get("linear_v") for p in record["peaks_left_out"]]
    if not ends or None in left or any("level_v" not in e or "allowance_v" in e and "edges" not in e for e in ends):
        return None, "the legal search's record does not hold its climbs"
    # A climb raises the receiver nearest its margin: for another receiver its end says nothing.
    if any(lead(v, old) != lead(v, margins) for v in (level, *(e["level_v"] for e in ends))):
        return None, "another receiver is nearest its margin than in the search"
    for e in ends:
        change = e.get("residual_v")
        if change is None:
            found = allowed(e["level_v"], [(d["aggressor"], d["move_s"] / STEPS_S[0], d["level_v"]) for d in e["sweep"]],
                            e["edges"], e["wide"], e["charged_v"], lead(e["level_v"], margins))
            change = found and {k: v["volts"] for k, v in found.items()}
            if not change or any(e["joint"]["level_v"][k] > e["level_v"][k] + change[k]
                                 or level[k] + glitch._align_guard(guards, m) + band(m) + change[k] > m
                                 for k, m in margins.items()):
                return None, "a climb's early end leaves room above the margin"
        residual = {k: max(residual[k], change[k]) for k in margins}
    if any(level[k] + glitch._align_guard(guards, m) + residual[k] > m for k, m in margins.items()):
        return None, "highest legal level + alignment guard + search residual is above a margin"
    top = max(level[k] / m for k, m in margins.items())
    guard = max(glitch._align_guard(guards, m) / m for m in margins.values())
    if any("guard" in s["why"] and max(s["level_v"][k] / m for k, m in margins.items()) >= top - guard
           for s in record["skipped_starts"]):
        return None, "a start left out as too low is no longer"
    for peak in record["peaks_left_out"]:
        m = margins[peak["receiver"]]
        if "own limit" in peak["why"] and (peak["linear_v"] * (1 + guards["g_screen"])
                                           + glitch._screen_offset(guards, m) > m):
            return None, "a linear peak left out is no longer cleared by the screen's limit"
    return residual, ""


def droops(start, targets, responses, receivers, unbounded=()):
    """{moved aggressor: {receiver: volts}}: the most of its linear response that a native peak displaced from the
    linear one by up to REACH_STEPS can cost it, thus the most moving it can win back. The linear peak is that of the
    responses summed at `targets`. The highest value counts over the aggressor's whole window, widened by the reach
    because the others can move the other way. The aggressors of `unbounded` are left out: their linear response is no
    upper bound (they drive an IO pad cell), so they keep their own decks.

    It holds in sum, not for each aggressor. On 112 saved coarse sweeps of 18 cases the native gains in sight of the
    aggressors with the smallest droops never summed to more than their droops or REACH_STEPS times their common
    change of one step, whichever is larger; a single one often gained more than its own droop."""
    import numpy as np
    h, dt, lag = responses
    reach, found = REACH_STEPS * STEPS_S[0], {a: {} for a in start["range"] if a not in unbounded}

    def at(a, node, ages):
        series = np.asarray(h[a][node], dtype=float)
        return np.interp(ages, np.arange(len(series)) * dt, series, left=0.0)
    first, last = min(targets.values()), max(targets.values())
    times = np.arange(first - max(lag.values()), last + max(len(next(iter(h[a].values()))) for a in targets) * dt,
                      min(dt, 2e-12))
    for r in receivers:
        node = r["node"]
        peak = times[int(np.argmax(sum(at(a, node, times - v + lag[a]) for a, v in targets.items())))]
        for a in found:
            low, high = start["range"][a]
            age = peak - targets[a] + lag[a]
            near = at(a, node, np.linspace(age - reach, age + reach, 65))
            span = np.arange(peak - high + lag[a] - 2 * reach, peak - low + lag[a] + 2 * reach + dt, dt)
            found[a][f"{r['inst']}/{r['pin']}"] = float(max(at(a, node, span).max(), near.max()) - near.min())
    return found


def starts(case, spef, spans, period, responses, guards, *, may_clear=True):
    """(start alignments, linear peaks left out). A start: {"targets": {aggressor: crossing relative to the instant},
    "range": {moved aggressor: (lowest, highest)}, "always": climb it whatever its own deck says, "unmoved_share": of
    the linear total}. responses = the screen's (h {aggressor: {node: linear response}}, dt, lag). Without `may_clear` (a
    screened net drives an IO pad cell, where the screen may not clear a receiver) its limit leaves no peak out."""
    import numpy as np
    h, dt, lag = responses
    aggs = [a["net"] for a in case["aggressors"]]
    receivers = [r for r in case["receivers"] if r.get("margin_v")]
    n = int(round(period / dt))
    first = {a: int(math.floor(((spans[a][0] - lag[a]) % period) / dt)) for a in aggs}
    width = {a: int(math.ceil((spans[a][1] - spans[a][0]) / dt)) + 1 for a in aggs}
    cut, length, totals, tails, highest = {}, {}, {}, {}, {}
    for node in dict.fromkeys(r["node"] for r in receivers):
        total, older = np.zeros(n), 0.0
        for a in aggs:
            series = np.asarray(h[a][node], dtype=float)
            length[a, node] = min(len(series), n)
            older += abs(float(series[length[a, node] - 1]))
            c = np.maximum(series, 0.0)
            cut[a, node] = c[:n] if len(c) >= n else np.concatenate([c, np.full(n - len(c), c[-1])])
            total = total + np.roll(glitch._sliding_window_max(cut[a, node], min(width[a], n - 1)), first[a])
        totals[node], tails[node], highest[node] = total, older, float(total.max()) + older

    def allowed_range(a, instant, x):
        low, high = spans[a]
        k = round((instant + x - (low + high) / 2) / period)
        return low + k * period - instant, high + k * period - instant

    def into_window(a, instant, x):
        low, high = allowed_range(a, instant, x)
        pad = min(INSIDE_S, (high - low) / 2)
        return min(max(x, low + pad), high - pad)

    def start(instant, targets, moved, **facts):
        ranges = {}
        for a in moved:
            low, high = allowed_range(a, instant, targets[a])
            pad = min(INSIDE_S, (spans[a][1] - spans[a][0]) / 2)
            ranges[a] = (low + pad, high - pad)
        return {"targets": {a: min(max(v, ranges[a][0]), ranges[a][1]) if a in ranges else v
                            for a, v in targets.items()}, "range": ranges, **facts}

    peaks, left_out = [], []
    apart = max(1, int(START_SEPARATION_S / dt))
    for r in receivers:
        total = totals[r["node"]]
        around = glitch._sliding_window_max(np.roll(total, -apart), 2 * apart)
        level = total + tails[r["node"]]
        linear = level / r["margin_v"]
        clear = linear * (1 + guards["g_screen"]) + glitch._screen_offset(guards, r["margin_v"]) / r["margin_v"] <= 1.0
        turns = np.nonzero(total != np.roll(total, 1))[0]  # one index per run of equal values
        tops = turns[(total[turns] > total[np.roll(turns, 1)]) & (total[turns] > total[np.roll(turns, -1)])]
        kept = (total >= around) & ~clear
        if not may_clear:
            kept[[i for i in tops if total[i] >= max(around[i], ACTIVE_SHARE * total.max())]] = True
        # Never one start alone: a climb from the edges-together start may end early without a far peak in sight.
        if total.max() > 0:
            kept[int(np.argmax(total))] = True
        peaks += [(float(linear[i]), r["node"], int(i)) for i in np.nonzero(kept)[0]]
        name = f"{r['inst']}/{r['pin']}"
        left_out += [{"receiver": name, "instant_s": int(i) * dt, "linear_v": float(level[i]),
                      "why": "within 0.5 ns of a higher peak"} for i in tops if not clear[i] and total[i] < around[i]]
        low = [i for i in tops if clear[i] and not kept[i]]
        if low:
            left_out.append({"receiver": name, "peaks": len(low), "linear_v": float(max(level[i] for i in low)),
                             "why": "cleared by the screen's own limit" if may_clear else
                             "within 0.5 ns of a higher peak, or under 1 % of the highest"})
    out, seen = [], []
    for _, node, i in sorted(peaks, key=lambda p: -p[0]):
        targets, within, contribution = {}, {}, {}
        for a in aggs:
            ages = (i - first[a] - np.arange(width[a] + 1)) % n
            c = cut[a, node]
            inside = ages[ages < length[a, node]]
            if len(inside):
                age = int(inside[int(np.argmax(c[inside]))])
                contribution[a] = within[a] = float(c[age])
            else:  # every allowed age is past the response: the one nearest the instant, before or after it
                near = int(min(ages, key=lambda u: min(u, n - u)))
                age = near if near <= n - near else near - n
                contribution[a] = within[a] = 0.0
            targets[a] = into_window(a, i * dt, lag[a] - age * dt)
        share = ACTIVE_SHARE * sum(contribution.values())
        moved = sorted((a for a in aggs if within[a] >= share), key=lambda a: -within[a])
        near = {a: round(targets[a] / STEPS_S[-1]) for a in moved}
        if near not in seen:
            seen.append(near)
            still = sum(contribution.values()) - sum(contribution[a] for a in moved)
            out.append(start(i * dt, targets, moved, always=False,
                             unmoved_share=still / (sum(contribution.values()) or 1.0)))
    # The linear model cannot propose this one: the most edges within one edge time of each other.
    ramps = sorted(a["ramp_s"] for a in case["aggressors"] if a.get("ramp_s"))
    edge = (ramps[len(ramps) // 2] if ramps else 100e-12) * math.log(9)
    coupled = {a: set((spef["nets"].get(a) or {}).get("coupling_f") or ()) for a in aggs}
    chosen = None
    for t in sorted({spans[a][0] % period for a in aggs} | {(spans[a][1] - edge) % period for a in aggs}):
        members = [a for a in aggs if (spans[a][0] - t) % period <= edge
                   or (t - spans[a][0]) % period <= spans[a][1] - spans[a][0]]
        pairs = sum(1 for i, a in enumerate(members) for b in members[i + 1:] if b in coupled[a] or a in coupled[b])
        if chosen is None or (len(members), pairs) > (len(chosen[1]), chosen[2]):
            chosen = t, members, pairs
    instant = chosen[0] + edge / 2
    strong = {a for a in aggs for node in totals if cut[a, node].max() >= ACTIVE_SHARE * highest[node]}
    moved = list(dict.fromkeys([*(a for a in chosen[1] if a in strong), *(out[0]["range"] if out else ())]))
    out.append(start(instant, {a: into_window(a, instant, 0.0) for a in aggs}, moved, always=True))
    return out, left_out


#: The case fields a deck is built from, besides the prepared parasitics its capacitances and resistances come from.
_CASE_INPUTS = ("net", "state", "driver", "driver_inst", "driver_pin", "holding_ohm", "wire_ohm", "ground_f", "total_f",
                "holding_vectors", "hold_scenario", "aggressors", "receivers")


class Journal:
    """Finished decks of one case under one numerics, in `directory`/*.jsonl. A line {"inputs": ...} states what the
    deck lines after it belong to; only decks under inputs equal to this case's are read. `pads`: the model of the
    switching IO pads in these decks, for a case that has any (journals from before that line do not match it)."""

    def __init__(self, directory, case, libs, numerics, name, pads=None):
        self.inputs = json.loads(json.dumps(
            {"case": {**{key: case.get(key) for key in _CASE_INPUTS},
                      **({"settling_s": case["settling_s"]} if case.get("settling_s") else {})},
             "corner": [[lib.get("voltage"), lib.get("temperature")] for lib in libs],
             "numerics": {key: (numerics or {}).get(key) for key in ("tmax", "options", "no_retry")},
             **({"pads": pads} if pads else {})},
            default=float))
        self.decks, self.lock = {}, threading.Lock()
        self.path = directory / (re.sub(r"[^A-Za-z0-9]+", "_", f"{case['net']}_{case['state']}") + f"_{name}.jsonl")
        directory.mkdir(parents=True, exist_ok=True)
        groups, exact, ambiguous = {}, set(), set()
        for path in sorted(directory.glob("*.jsonl")):
            ours = False
            for line in path.read_text().splitlines():
                try:
                    entry = json.loads(line)
                except ValueError:  # the line an interrupted run was writing
                    continue
                if "inputs" in entry:
                    ours = self._circuit(entry["inputs"]) == self._circuit(self.inputs)
                    same = ours and entry["inputs"]["case"]["receivers"] == self.inputs["case"]["receivers"]
                elif ours:
                    key = self.key(entry["offsets_s"])
                    rounded = self._rounded(key)
                    group = groups.setdefault(rounded, {})
                    if key in group and group[key].get("shifts") != entry.get("shifts"):
                        ambiguous.add(key)
                    first = next(iter(group.values()), entry)
                    if same or {**first, "offsets_s": entry["offsets_s"]} != entry:
                        exact.add(rounded)
                    group[key] = entry
        # Only retain rounded reuse for roundoff between different margins when every saved result agrees.
        self.rounded = {}
        for rounded, group in groups.items():
            if rounded in exact:
                self.decks.update((key, entry) for key, entry in group.items() if key not in ambiguous)
            else:
                key = self.rounded[rounded] = min(group)
                self.decks[key] = group[key]
        self._append({"inputs": self.inputs})

    @staticmethod
    def _circuit(inputs):
        """The inputs without the receiver margins: a deck's levels are compared with them, no deck contains them."""
        receivers = [{k: v for k, v in r.items() if k not in glitch.JUDGED_AGAINST} for r in inputs["case"]["receivers"]]
        return {**inputs, "case": {**inputs["case"], "receivers": receivers}}

    @staticmethod
    def key(offsets):
        return tuple(sorted(offsets.items()))

    def _append(self, entry):
        with self.lock, self.path.open("a") as stream:
            stream.write("\n" + json.dumps(entry, default=float) if stream.tell() else json.dumps(entry, default=float))

    @staticmethod
    def _rounded(key):
        return tuple((net, round(value, 15)) for net, value in key)

    def lookup_key(self, offsets):
        key = self.key(offsets)
        return self.rounded.get(self._rounded(key), key)

    def find(self, offsets, shifts):
        entry = self.decks.get(self.lookup_key(offsets))
        if entry is None or (entry.get("shifts") is not None and self.key(entry["shifts"]) != self.key(shifts or {})):
            return None
        pads = entry.get("pad_models")  # the mark of glitch_noise.simulate_case, kept for a deck that is not run again
        return {"receivers_level_v": entry["levels_v"], "aggressor_crossings_s": entry["crossings_s"],
                "passes": [{"attempt": "journal", "retry": False, "reused_probe": True, "ngspice_seconds": None,
                            "parse_seconds": None, "rows": None, "columns": None, "waveform_bytes": None,
                            "pad_models": pads}] if pads else []}

    def add(self, offsets, shifts, result):
        self._append({"offsets_s": offsets, "shifts": shifts, "levels_v": result["receivers_level_v"],
                      "crossings_s": result["aggressor_crossings_s"],
                      **({"pad_models": pads} if (pads := glitch.modelled_pads(result)) else {})})


def decide(case, spans, period, begin, simulate, shifts, legal, guards, samples=(), journal=None, each=None,
           band=None, droop=None):
    """Search from `begin` (starts()): {"verdict", "why", "level_v", "residual_v", "result": the deciding deck's full
    native result, "best": its highest alignments as starts, "decks", "journal_decks", ...}.
    simulate(offsets, shifts) runs one deck; legal(result) is the decision's own legality test; `samples` are the
    decision's own (offsets, result), which count like any deck of the search where they lie inside the box; `each`
    runs a list of independent calls and returns their results in order; `band`(margin) is the error band of the
    numerics (V), without which no climb ends before its finest step; `droop`(start, targets) is droops() of the case,
    without which every aggressor gets its own decks."""
    margins = {f"{r['inst']}/{r['pin']}": r["margin_v"] for r in case["receivers"]}
    guard = max(glitch._align_guard(guards, m) / m for m in margins.values())
    side_by_side = each or (lambda calls: [call() for call in calls])
    decks, passes, retried = [], [], []
    own = threading.local()  # what the call running in this thread has found so far

    def each(calls):
        """`calls` side by side. Their decks and passes are kept in the order of `calls`, whichever ends first: the
        first violation of the search decides, and it must not depend on how many workers were idle."""
        found = [([], [], []) for _ in calls]

        def one(call, lists):
            own.lists = lists
            try:
                return call()
            finally:
                del own.lists
        results = side_by_side([lambda call=call, lists=lists: one(call, lists) for call, lists in zip(calls, found)])
        for lists in found:
            for kept, new in zip((decks, passes, retried), lists):
                kept.extend(new)
        return results

    def lists():
        return getattr(own, "lists", (decks, passes, retried))

    def run(offsets):
        result = simulate(offsets, shifts)
        lists()[1].extend(result.get("passes", ()))
        lists()[2].extend(p for p in result.get("passes", ()) if p.get("retry"))
        return result

    def deck(start, targets, error, tries=CORRECTIONS, near=CORRECT_S, last=0.0):
        """One deck whose crossings aim at `targets`: the edges are moved by the crossing errors of a nearby deck
        (switching neighbours move a crossing by picoseconds). The deck's own crossings decide whether it is legal and
        whether it landed: inside the box, every crossing within the finest step of its aim."""
        offsets = {a: v - error.get(a, 0.0) for a, v in targets.items()}
        result = journal.find(offsets, shifts) if journal else None
        read = result is not None
        if read:
            lists()[1].extend(result["passes"])
        else:
            result = run(offsets)
        entry = graded(offsets, result, read, error)
        if journal and not read and entry["ratio"] is not None:
            journal.add(offsets, shifts, result)
        if entry["ratio"] is None:
            return entry
        off_aim = max(abs(entry["error"][a] - error.get(a, 0.0)) for a in spans)
        entry["landed"] = entry["inside"] and off_aim <= STEPS_S[-1]
        entry["start"] = {"targets": {a: offsets[a] + entry["error"][a] for a in offsets}, "range": start["range"],
                          "always": True}
        if ((tries > 0 or near > CORRECT_S and off_aim < last / 2) and not entry["landed"]
                and _miss(result["aggressor_crossings_s"], spans, period) < near):
            return deck(start, targets, entry["error"], tries - 1, near, off_aim)
        return entry

    def graded(offsets, result, read=False, error=None):
        levels, crossings = result.get("receivers_level_v"), result.get("aggressor_crossings_s") or {}
        if (not levels or not all(math.isfinite(levels.get(key, math.nan)) for key in margins)
                or not spans.keys() <= crossings.keys()):
            entry = {"offsets": offsets, "ratio": None, "error": error, "inside": False, "legal": False,
                     "landed": False}
            lists()[0].append(entry)
            return entry
        moved = {a: crossings[a] - offsets.get(a, 0.0) for a in spans}
        middle = sorted(moved.values())[len(moved) // 2]
        entry = {"offsets": offsets, "levels": levels, "read": read, "result": result,
                 "ratio": max(levels[key] / margin for key, margin in margins.items()),
                 "error": {a: v - middle for a, v in moved.items()},
                 "inside": glitch._windows_admit(spans, period, crossings), "legal": legal(result) is True}
        lists()[0].append(entry)
        return entry

    def violates(entry):
        return entry["legal"] and any(entry["levels"][k] > m for k, m in margins.items())

    def violation():
        # Prefer an already observed fresh legal violation over a saved witness requiring replay.
        return min(filter(violates, decks), key=lambda d: d["read"], default=None)

    def room(change):
        """The least any receiver keeps to its margin above highest level + guard + band + `change`."""
        inside = [d for d in decks if d["inside"] or d["legal"]]
        return min(m - max(d["levels"][k] for d in inside) - glitch._align_guard(guards, m) - band(m) - change[k]
                   for k, m in margins.items())

    def cheap(start, targets, step):
        """{aggressor: droops()} of those charged instead of moved one by one: the smallest droops, of aggressors
        free to move a step both ways, up to CHARGED_ROOM of every receiver's room."""
        volts = droop(start, targets) if droop else {}
        limit = {k: CHARGED_ROOM * (m - max(d["levels"][k] for d in decks if d["inside"] or d["legal"])
                                    - glitch._align_guard(guards, m) - band(m)) for k, m in margins.items()}
        chosen, spent = {}, dict.fromkeys(margins, 0.0)
        for a in sorted(volts, key=lambda a: max(volts[a][k] / m for k, m in margins.items())):
            low, high = start["range"][a]
            if low > targets[a] - step or high < targets[a] + step:
                continue
            spent = {k: v + volts[a][k] for k, v in spent.items()}
            if any(spent[k] > limit[k] for k in margins):
                break
            chosen[a] = volts[a]
        return chosen if len(chosen) > 2 else {}  # two need as many decks alone

    def common(start, targets, charged, move):
        """Every charged aggressor `move` s from its target, each up to its window's edge."""
        return {a: min(max(targets[a] + move, start["range"][a][0]), start["range"][a][1]) for a in charged}

    def within_the_margin(start, at, targets, step, moves, tried, base, charged={}):
        """After a complete coarse sweep: the facts that end the climb when nothing it could still reach matters, else
        None. The sweep's decks are compared with `base`, the alignment itself under the sweep's own crossing errors.
        Where only sides without a peak in sight keep the allowance too large, each is moved REACH_STEPS to show it.
        One more deck moves every aggressor at once to where its gain is expected (an open side: REACH_STEPS); it must
        stay within the allowance. Where a window's edge cuts an aggressor's move, _relative() makes it; the
        allowance is taken with and without such decks, and the larger one counts.
        `charged` {aggressor: droops()}: these have no decks of their own. `moves` holds them once, moved TOGETHER,
        which counts like any aggressor, and their droops are added to the allowance. TOGETHER is moved a step and
        REACH_STEPS both ways: where that raises nothing, one that gained there gained no more than the others' falls,
        and their droops are charged."""
        lead = max(margins, key=lambda k: base["levels"][k] / margins[k])
        edges, wide = _reaches(start, targets, step)
        if charged:
            edges[TOGETHER] = wide[TOGETHER] = (
                min(-REACH_STEPS, *(edges[a][0] for a in charged)), max(REACH_STEPS, *(edges[a][1] for a in charged)))
        origin = {**targets, TOGETHER: 0.0}

        def aims(moved):
            own = {a: v for a, v in moved.items() if a != TOGETHER}
            return {**own, **(common(start, targets, charged, moved[TOGETHER]) if TOGETHER in moved else {})}

        def around(reach=math.inf):
            return allowed(base["levels"], [(a, (v - origin[a]) / step, d["levels"]) for (a, v), d in zip(moves, tried)],
                           edges, wide, charged, lead, reach)

        def fits(found):
            return found and room({k: v["volts"] for k, v in found.items()}) >= 0
        if not all(d["landed"] for d in [base, *tried]):
            return None
        found = around()
        if found and not fits(found) and fits(around(REACH_STEPS)):
            more = [(a, origin[a] + min(max(side * REACH_STEPS, wide[a][0]), wide[a][1]) * step) for a, side in sorted(
                set().union(*(v["open"] for v in found.values())))]
            moves = moves + more
            tried = tried + each([lambda a=a, v=v: deck(start, _relative(start, targets, aims({a: v})), at["error"])
                                  for a, v in more])
            if ended() or not all(d["landed"] for d in tried):
                return None
            found = around()
        if not fits(found):
            return None
        change = {k: v["volts"] for k, v in found.items()}
        joint = _relative(start, targets,
                          aims({a: origin[a] + move * step for a, move in found[lead]["moves"].items()}))
        check = deck(start, joint, at["error"])
        if ended() or not check["landed"] or room(change) < 0 or any(
                check["levels"][k] > base["levels"][k] + change[k] for k in margins):
            return None
        return {"allowance_v": change, "end": max(d["ratio"] for d in [at, base, check, *tried]),
                "top": max([base, check, *tried], key=lambda d: d["ratio"]), "level_v": base["levels"],
                "joint": {"moves_s": {a: v - targets[a] for a, v in joint.items()
                                      if a in start["range"]}, "level_v": check["levels"]},
                # past_window_s: the part of the move that the others made, the other way (_relative()).
                "sweep": [{"aggressor": a, "move_s": v - origin[a], "level_v": d["levels"], "past_window_s":
                           0.0 if a == TOGETHER else v - min(max(v, start["range"][a][0]), start["range"][a][1])}
                          for (a, v), d in zip(moves, tried)],
                # _reaches() of the sweep: with them holds_again() can take the allowance again.
                "edges": edges, "wide": wide,
                # No decks of their own: the linear droop each was charged, part of allowance_v.
                "charged_v": dict(charged)}

    def climb(start, at, early=True):
        """{"why": why it did not converge or "", "change": {receiver: largest level change in the last sweep, or the
        allowance}, "sweeps", "end": end ratio, "early": within_the_margin()'s facts or None}."""
        targets, sweeps, early = start["targets"], 0, early and band is not None

        def finish(why, change=(), end=None, facts=None):
            return {"why": why, "level_v": at.get("levels"), "change": dict(change), "sweeps": sweeps, "end": end or at["ratio"], "early": facts}
        for step in STEPS_S:
            while True:
                moves = []
                for sign in (1, -1):
                    for a, (low, high) in start["range"].items():
                        value = min(max(targets[a] + sign * step, low), high)
                        if abs(value - targets[a]) > 1e-15:
                            moves.append((a, value))
                error = at["error"]
                stops = early and step == STEPS_S[0] and room(dict.fromkeys(margins, 0.0)) >= 0
                edges, wide = _reaches(start, targets, step)
                aims = [(a, min(max(sign, wide[a][0]), wide[a][1])) for a in edges for sign in (1, -1)]
                moves += [(a, targets[a] + move * step) for a, move in aims
                          if not edges[a][0] - 1e-3 <= move <= edges[a][1] + 1e-3]
                single = [lambda a=a, v=v: deck(start, _relative(start, targets, {a: v}), error) for a, v in moves]
                charged = cheap(start, targets, step) if stops else {}
                own = [k for k, (a, _) in enumerate(moves) if a not in charged]
                both = [(TOGETHER, move * step) for move in (1, -1, REACH_STEPS, -REACH_STEPS)] if charged else []
                tried = each([*(single[k] for k in own),
                              *(lambda v=v: deck(start, {**targets, **common(start, targets, charged, v)}, error)
                                for _, v in both),
                              *([lambda: deck(start, targets, error)] if stops else [])])
                sweeps += 1
                if ended():
                    return finish(ended())
                if stops:
                    base, facts = tried.pop(), None
                    if charged:
                        facts = within_the_margin(start, at, targets, step, [*(moves[k] for k in own), *both], tried,
                                                  base, charged)
                        if not facts and not ended():  # not enough: the charged ones get their own decks after all
                            rest = [k for k in range(len(moves)) if k not in own]
                            done = dict(zip(own + rest, tried[:len(own)] + each([single[k] for k in rest])))
                            tried = [done[k] for k in range(len(moves))]
                    if not facts and not ended():
                        facts = within_the_margin(start, at, targets, step, moves, tried, base)
                    if ended():
                        return finish(ended())
                    if facts:
                        return finish("", facts["allowance_v"], facts["end"], facts)
                    if base["landed"] and base["ratio"] > at["ratio"]:
                        at = base  # the same alignment, nearer its aim
                better = [(a, v, d) for (a, v), d in zip(moves, tried) if d["landed"]
                          and d["ratio"] - at["ratio"] > NOISE_V / max(margins.values())]
                if not better:
                    break
                level = {}
                for (a, v), d in zip(moves, tried):
                    if d["landed"]:
                        level.setdefault(a, {})[v > targets[a]] = v, d["ratio"]
                joint, peak = {}, {}
                for a, sides in level.items():
                    v, ratio = max(sides.values(), key=lambda side: side[1])
                    if ratio - at["ratio"] > NOISE_V / max(margins.values()):
                        joint[a] = peak[a] = v
                    if len(sides) == 2:
                        (up, high), (down, low) = sides[True], sides[False]
                        bend = 2 * at["ratio"] - high - low
                        if bend > 0 and abs(up + down - 2 * targets[a]) < 1e-15:
                            shift = max(-REACH_STEPS, min(REACH_STEPS, (high - low) / (2 * bend)))
                            peak[a] = targets[a] + step * min(max(shift, wide[a][0]), wide[a][1])
                together = [joint, peak, {a: (targets[a] + v) / 2 for a, v in peak.items()}]
                steps = [move for k, move in enumerate(together) if len(move) > 1 and move not in together[:k]]
                options = [({a: v}, d) for a, v, d in better]
                options += [(move, d) for move, d in zip(steps, each(
                    [lambda move=move: deck(start, _relative(start, targets, move), error) for move in steps]))
                    if d["landed"]]
                if ended():
                    return finish(ended())
                move, best = max(options, key=lambda option: option[1]["ratio"])
                targets, at = _relative(start, targets, move), best
        lost = "" if all(d["landed"] for d in tried) else "a neighbour in a search's last sweep did not land on its aim"
        change = {k: max([abs(d["levels"][k] - at["levels"][k]) for d in tried], default=0.0) for k in margins}
        return finish(lost, change)

    def ended():
        """Why the search stops at once: a violation decides, an incomplete deck leaves it undecided."""
        if violation():
            return "a legal deck is above a margin"
        return "a deck did not complete" if any(d["ratio"] is None for d in decks) else ""

    skipped = []

    def search():
        firsts = each([lambda s=s: deck(s, s["targets"], {}, near=START_SEPARATION_S) for s in begin])
        if ended():
            return None, ended(), {}
        climbed, ends, sweeps = [], [], 0  # (start, end ratio) and climb()'s record of every climb

        def again(start, at, **options):
            nonlocal sweeps
            ended_by = climb(start, at, **options)
            sweeps += ended_by["sweeps"]
            climbed.append((start, ended_by["end"]))
            ends.append(ended_by)
            return ended_by["why"]
        for start, at in sorted(zip(begin, firsts), key=lambda pair: -pair[1]["ratio"]):
            # The same linear peak seen from several receivers gives starts a few picoseconds apart, and every deck
            # judges every receiver: the one whose deck is highest is climbed.
            twin = any(all(abs(start["targets"][a] - other["targets"][a]) <= STEPS_S[0]
                           for a in {**start["range"], **other["range"]}) for other, _ in climbed)
            # A deck off its aim says nothing about this start, so only one that landed can be too low to climb.
            low = (at["landed"] and not start["always"] and climbed
                   and at["ratio"] < max(end for _, end in climbed) - guard)
            if twin or low:
                skipped.append({"start": begin.index(start), "level_v": at["levels"], "why":
                                "one step from a climbed start" if twin else
                                "more than the alignment guard below a climbed level"})
                continue
            if not at["landed"]:
                return None, "a start alignment's own crossings stayed off their aim", {}
            if why := again(start, at):
                return None, why, {}
        # Decks an earlier search of this case saved and this one did not ask for count too.
        met = {journal.lookup_key(d["offsets"]) for d in decks} if journal else ()
        # Append order follows worker completion. Break ties among extra decks by offset instead.
        for key in sorted(journal.decks.keys() - met) if journal else ():
            offsets = journal.decks[key]["offsets_s"]
            saved = journal.find(offsets, shifts)
            if saved:
                passes.extend(saved["passes"])
                entry = graded(offsets, saved, True)
                if entry["ratio"] is None:  # not a finished deck of this case
                    decks.pop()
                    continue
                entry["start"] = _start_at({a: offsets[a] + entry["error"][a] for a in spans}, spans, period,
                                           dict.fromkeys(a for s in begin for a in s["range"]))
        if ended():
            return None, ended(), {}
        # The highest level must be where a climb ended, not a deck met on the way (one off its aim) nor a decision
        # sample. Each further climb ends no lower than the deck it starts from.
        while True:
            top = max((d for d in decks if d["inside"] or d["legal"]), key=lambda d: d["ratio"])
            if top["ratio"] > max(end for _, end in climbed) + NOISE_V / max(margins.values()):
                if "start" not in top:
                    return None, "a decision sample inside the box is higher than every climb's end", {}
                why = again(top["start"], top)
            else:
                # A climb that ended early did so against the highest level of that moment: where a later climb went
                # higher and its allowance no longer fits, it goes on to the finest step.
                late = next((e for e in ends if e["early"] and room(e["change"]) < 0), None)
                if late is None:
                    break
                ends.remove(late)
                why = again(late["early"]["top"]["start"], late["early"]["top"], early=False)
            if why:
                return None, why, {}
        residual = {k: max(e["change"][k] for e in ends) for k in margins}
        return residual, "", {"sweeps": sweeps, "climbs": len(climbed), "climb_ends": [
            {"rule": "within the margin after a coarse sweep",
             **{k: v for k, v in e["early"].items() if k not in ("top", "end")}} if e["early"] else
            {"rule": "a sweep of the finest step raised nothing", "residual_v": e["change"],
             "level_v": e["level_v"]} for e in ends]}

    for offsets, result in samples:
        graded(offsets, result)
    residual, why, facts = search()
    inside = [d for d in decks if d["inside"] or d["legal"]]
    record = {"decks": len(decks) - len(samples), "journal_decks": sum(bool(d.get("read")) for d in decks),
              "starts": len(begin), "inside_box": len(inside), "legal": sum(d["legal"] for d in decks),
              "skipped_starts": skipped,
              "unmoved_share": max((s.get("unmoved_share", 0.0) for s in begin), default=0.0), **facts}
    level = {k: max((d["levels"][k] for d in inside), default=None) for k in margins} if inside else {}
    found = violation()
    if found:
        verdict, chosen = "FAIL", found
    elif residual is not None and all(level[k] + glitch._align_guard(guards, m) + residual[k] <= m
                                      for k, m in margins.items()):
        verdict, chosen = "PASS", max(inside, key=lambda d: d["ratio"])
    else:
        verdict, chosen = "NOT_MEASURED", None
        why = why or "highest legal level + alignment guard + search residual is above a margin"
    result = chosen["result"] if chosen else None
    if chosen and chosen["read"]:
        result = run(chosen["offsets"])
        current = graded(chosen["offsets"], result)
        decks.pop()
        matches = current["ratio"] is not None and all(
            abs(current["levels"][k] - chosen["levels"][k]) <= NOISE_V for k in margins)
        # The fresh deck is judged against the unchanged declared margin and legality,
        # not the journal reproduction tolerance. A journal cannot prove a new PASS.
        if violates(current) or (matches and (current["inside"] or current["legal"])):
            record["legal"] += int(current["legal"]) - int(chosen["legal"])
            chosen.update(current)
            inside = [d for d in decks if d["inside"] or d["legal"]]
            record["inside_box"] = len(inside)
            level = {k: max(d["levels"][k] for d in inside) for k in margins}
            if violates(current):
                verdict, why, found = "FAIL", "a legal deck is above a margin", chosen
            elif verdict == "FAIL":
                verdict, why = "NOT_MEASURED", "the violating deck simulated again is not a legal violation"
            elif verdict == "PASS" and any(level[k] + glitch._align_guard(guards, m) + residual[k] > m
                                            for k, m in margins.items()):
                verdict, why = "NOT_MEASURED", "the replayed level no longer clears the alignment guard and residual"
        else:
            verdict, result = "NOT_MEASURED", None
            why = ("the replayed deck is no longer in the search box or legal" if matches else
                   "the deciding deck simulated again does not reproduce its journal entry")
    # A search under other numerics must start here too: the highest alignment in the box and the highest legal one.
    aimed = [d for d in decks if d.get("start") and d["inside"]]
    best = [max(group, key=lambda d: d["ratio"])["start"]
            for group in (aimed, [d for d in aimed if d["legal"]]) if group]
    return {**record, "verdict": verdict, "violation": found is not None, "best": best, "why": why,
            "level_v": level, "residual_v": residual, "offsets_s": chosen["offsets"] if chosen else None,
            "retried": len(retried), "result": result, "passes": passes}
