"""Select existing LOC patterns from logical and native timing witnesses.

The solver minimizes (pattern count, tester cycles). A timing witness can
require a contiguous span of the original order, including its predecessors.
Only a fresh serial program and native replay can validate the selected order.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Selection:
    patterns: tuple[int, ...]
    greedy: tuple[int, ...]
    reverse_order: tuple[int, ...]
    optimal: bool


@dataclass(frozen=True)
class Replay:
    readback_errors: int
    good_machine_mismatches: int
    missing: frozenset


def _minimal(masks):
    """Discard supersets of another witness for the same obligation."""
    unique = set(masks)
    if 0 in unique:
        return (0,)
    if all(mask.bit_count() == 1 for mask in unique):
        return tuple(sorted(unique))
    result = []
    for mask in sorted(unique, key=lambda mask: (mask.bit_count(), mask)):
        if not any(mask & other == other for other in result):
            result.append(mask)
    return tuple(result)


def _indices(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def _reverse_order(witnesses, pool, locked):
    """Try dropping each pattern, from last to first, using live witness counts."""
    by_pattern = {}
    counts = [len(group) for group in witnesses]
    live = set()
    for fault, group in enumerate(witnesses):
        for span in group:
            witness = (fault, span)
            live.add(witness)
            for index in _indices(span):
                by_pattern.setdefault(index, []).append(witness)
    for index in reversed(list(_indices(pool & ~locked))):
        lost = live.intersection(by_pattern.get(index, ()))
        for fault, _ in lost:
            counts[fault] -= 1
        if any(counts[fault] == 0 for fault, _ in lost):
            for fault, _ in lost:
                counts[fault] += 1
        else:
            live.difference_update(lost)
            pool ^= 1 << index
    return pool


def _remove_dominated_singletons(groups, costs):
    """Replace a singleton only when it never participates in a larger span."""
    singles = []
    coverage = {}
    in_span = 0
    for fault, group in enumerate(groups):
        choices = 0
        for span in group:
            if span.bit_count() == 1:
                choices |= span
                coverage[span] = coverage.get(span, 0) | (1 << fault)
            else:
                in_span |= span
        singles.append(choices)
    dominated = set()
    for bit, obligations in coverage.items():
        if bit & in_span:
            continue
        anchor = min(_indices(obligations), key=lambda fault: singles[fault].bit_count())
        rank = costs[bit.bit_length() - 1], bit
        for index in _indices(singles[anchor] ^ bit):
            other = 1 << index
            if (costs[index], other) < rank and coverage[other] & obligations == obligations:
                dominated.add(bit)
                break
    return [tuple(span for span in group if span not in dominated) for group in groups]


def select_patterns(costs, logical_witnesses, timed_witnesses, *, locked=(), max_nodes=None):
    """Select from original 1-based pattern IDs and nonnegative integer costs.

    Logical witnesses map each required logical fault to IDs of patterns
    that detect it. Timing witnesses map each required native fault (or
    fault/phase) to alternative contiguous spans. Use an empty span only
    for an independently verified hit in the mandatory chain-test prefix.
    """
    patterns = tuple(sorted(costs))
    prices = tuple(costs[pattern] for pattern in patterns)
    if not patterns or any(not isinstance(cost, int) or cost < 0 for cost in prices):
        raise ValueError("pattern costs must be present and nonnegative")
    if max_nodes is not None and max_nodes < 0:
        raise ValueError("negative search node limit")
    positions = {pattern: index for index, pattern in enumerate(patterns)}
    bits = {pattern: 1 << index for pattern, index in positions.items()}

    def mask(span, *, contiguous=False):
        indices = tuple(positions[pattern] for pattern in span)
        if contiguous and indices and indices != tuple(range(indices[0], indices[-1] + 1)):
            raise ValueError("a timing witness must be an ordered contiguous span")
        return sum(1 << index for index in set(indices))

    witnesses = [_minimal(bits[pattern] for pattern in options)
                 for options in logical_witnesses.values()]
    witnesses.extend(_minimal(mask(span, contiguous=True) for span in options)
                     for options in timed_witnesses.values())
    required = mask(locked)
    for group in witnesses:
        if not group:
            raise ValueError("required fault has no witness")
        common = group[0]
        for span in group[1:]:
            common &= span
        required |= common

    def score(selected):
        return selected.bit_count(), sum(prices[i] for i in _indices(selected))

    def as_patterns(selected):
        return tuple(patterns[i] for i in _indices(selected))

    def residual(selected, obligations):
        return [tuple(span & ~selected for span in group) for group in obligations
                if not any(span & selected == span for span in group)]

    pool = required
    for group in witnesses:
        for span in group:
            pool |= span
    reverse = _reverse_order(witnesses, pool, required)

    # Prefer a span that immediately covers many still-uncovered obligations.
    greedy = required
    while groups := residual(greedy, witnesses):
        gains = {}
        for group in groups:
            for span in set(group):
                gains[span] = gains.get(span, 0) + 1
        pick = min(gains, key=lambda span: (span.bit_count() / gains[span], *score(span), span))
        greedy |= pick

    best = min((greedy, reverse), key=score)
    best_score = score(best)
    core = _remove_dominated_singletons(
        list(dict.fromkeys(_minimal(group) for group in residual(required, witnesses))), prices)
    seen = set()
    stack = [required]
    nodes = 0
    while stack and (max_nodes is None or nodes < max_nodes):
        selected = stack.pop()
        if selected in seen:
            continue
        seen.add(selected)
        nodes += 1
        current = score(selected)
        if current >= best_score:
            continue
        groups = [_minimal(group) for group in residual(selected, core)]
        if not groups:
            best, best_score = selected, current
            continue
        # At least one residual span must be added for the chosen obligation.
        # The strongest of those individual lower bounds applies globally.
        bound = max(min(score(span) for span in group) for group in groups)
        if (current[0] + bound[0], current[1] + bound[1]) >= best_score:
            continue
        branch = min(groups, key=lambda group: (len(group), -min(map(int.bit_count, group))))
        stack.extend(selected | span for span in sorted(branch, key=score, reverse=True))
    return Selection(as_patterns(best), as_patterns(greedy), as_patterns(reverse), not stack)


def converge(costs, logical_witnesses, timed_witnesses, original_witnesses, replay, *,
             max_nodes=None):
    """Reselect after restoring the original spans for native replay losses.

    The replay callback exports and reads back the full serial STIL, runs the
    good machine, and returns known faults or fault/phase pairs it lost.
    Include the threshold mode in that replay when it is parallel.
    """
    locked = set()
    while True:
        selection = select_patterns(costs, logical_witnesses, timed_witnesses,
                                    locked=locked, max_nodes=max_nodes)
        result = replay(selection.patterns)
        if result.readback_errors != 0 or result.good_machine_mismatches != 0:
            raise ValueError("serial STIL round trip or good-machine replay failed")
        if not result.missing:
            return selection
        restore = set()
        for fault in result.missing:
            restore.update(original_witnesses[fault])
        if restore.issubset(selection.patterns):
            raise ValueError("native replay still loses known hits with their original witnesses present")
        locked.update(restore)


def witness_scope(stil, netlist, sdf, libraries, models, *, delay_ps, mtm, sta_screen):
    """Bind LOC numbers and measured obligations to the native grading inputs."""
    from _l10_execution import file_sha256 as digest

    return {"stil": digest(stil), "netlist": digest(netlist), "sdf": digest(sdf),
            "liberty": [digest(path) for path in libraries],
            "models": [digest(path) for path in models],
            "delay_ps": delay_ps, "mtm": mtm, "sta_screen": sta_screen}


def compact(source, scope, replay, *, pattern_count):
    """Use measured witnesses only for the original program and timing conditions.

    The existing full-set path remains available if evidence is missing or
    selection fails. Native replay supplies classifications for each attempt.
    """
    if source.get("scope") != scope:
        return None
    costs = {int(pattern): cost for pattern, cost in source["costs"].items()}
    if any(not 1 <= pattern <= pattern_count for pattern in costs):
        raise ValueError("witness pool contains an unknown LOC pattern")
    timed = source["timed_witnesses"]
    originals = source["original_witnesses"]
    hard = set(source["detected"])
    possible = set(source["possibly_detected"])
    if not hard or set(timed) != set(originals) or not set(timed) <= hard:
        raise ValueError("timing witnesses must refer to previously detected faults")

    def check(patterns):
        if len(patterns) == pattern_count:
            raise ValueError("selection requires the original program")
        grade = replay(patterns)
        if grade.get("status") != "PASS" or grade.get("ungraded_faults") != 0 or grade.get("sdf_errors") != 0:
            raise ValueError("selected LOC native grade did not complete")
        if grade["fault_simulation"]["mode"] != "parallel_scan_load":
            raise ValueError("timing witnesses require parallel scan load")
        if grade["faults"] != source["faults"] or grade.get("sta_screened_fault_ids", []) != source["screened"]:
            raise ValueError("selected LOC population or STA screen changed")
        classes = grade["classes"]
        detected = set(classes["detected"])
        missing = (hard - detected) | (possible - detected - set(classes["possibly_detected"]))
        # Restore known timing spans. Any loss without a recorded original
        # span causes the caller to grade the original program.
        return Replay(0, grade["fault_free"]["mismatches"], frozenset(missing))

    return converge(costs, source["logical_witnesses"], timed, originals, check)
