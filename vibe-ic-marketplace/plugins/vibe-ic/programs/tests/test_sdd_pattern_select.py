from itertools import combinations
from random import Random

import pytest

from sdd_pattern_select import Replay, converge, select_patterns


def test_lexicographic_optimum_and_ordered_witness():
    costs = {1: 50, 2: 4, 3: 5, 4: 1, 5: 2}
    logic = {"a": [1, 2], "b": [1, 3, 5], "c": [2, 4]}
    timing = {91: [(2, 3), (4, 5)], (92, "chain"): [()]}
    result = select_patterns(costs, logic, timing)
    assert result.patterns == (2, 3)
    assert result.optimal
    result = select_patterns(costs, logic, timing, max_nodes=0)
    assert not result.optimal
    assert result.greedy and result.reverse_order


def test_exact_solver_matches_small_exhaustive_search():
    rng = Random(73)
    patterns = tuple(range(1, 7))
    for _ in range(100):
        costs = {pattern: rng.randrange(10) for pattern in patterns}
        logic = {fault: rng.sample(patterns, rng.randint(1, len(patterns))) for fault in range(4)}
        spans = [patterns[begin:end] for begin in range(len(patterns))
                 for end in range(begin + 1, len(patterns) + 1)]
        timing = {fault: rng.sample(spans, rng.randint(1, 4)) for fault in range(4)}
        locked = set(rng.sample(patterns, rng.randrange(3)))
        result = select_patterns(costs, logic, timing, locked=locked)

        def feasible(choice):
            selected = set(choice)
            return (locked <= selected
                    and all(selected.intersection(options) for options in logic.values())
                    and all(any(set(span) <= selected for span in group) for group in timing.values()))

        def score(choice):
            return len(choice), sum(costs[p] for p in choice)

        candidates = (choice for length in range(len(patterns) + 1)
                      for choice in combinations(patterns, length) if feasible(choice))
        assert result.optimal
        assert feasible(result.patterns) and feasible(result.greedy) and feasible(result.reverse_order)
        assert score(result.patterns) == min(map(score, candidates))


def test_cheaper_singleton_cannot_displace_a_member_of_an_ordered_witness():
    costs = {1: 10, 2: 10, 3: 1, 4: 1, 5: 1}
    logic = {"a": [1, 3], "b": [2, 4]}
    timing = {1: [(1, 2), (3, 4, 5)]}
    assert select_patterns(costs, logic, timing).patterns == (1, 2)


def test_convergence_restores_shift_predecessor_and_keeps_logic():
    costs = {1: 4, 2: 4, 3: 1}
    logic = {"logic-id": [3]}
    shift_hit = (73, "shift")
    timing = {shift_hit: [(1, 2), (3,)]}
    calls = []

    def replay(patterns):
        calls.append(patterns)
        return Replay(0, 0, frozenset({shift_hit} if len(calls) == 1 else ()))

    result = converge(costs, logic, timing, {shift_hit: (1, 2)}, replay)
    assert calls == [(3,), (1, 2, 3)]
    assert result.patterns == calls[-1]


@pytest.mark.parametrize("bad", [Replay(1, 0, frozenset()), Replay(0, 1, frozenset())])
def test_convergence_rejects_bad_serial_program(bad):
    with pytest.raises(ValueError, match="round trip or good-machine"):
        converge({1: 1}, {"a": [1]}, {}, {}, lambda _: bad)


def test_convergence_stops_if_original_span_cannot_restore_a_hit():
    with pytest.raises(ValueError, match="original witnesses present"):
        converge({1: 1}, {}, {3: [(1,)]}, {3: (1,)}, lambda _: Replay(0, 0, frozenset({3})))


def test_selector_rejects_a_missing_or_disordered_witness():
    with pytest.raises(ValueError, match="no witness"):
        select_patterns({1: 1}, {"a": []}, {})
    with pytest.raises(ValueError, match="ordered contiguous span"):
        select_patterns({1: 1, 2: 2, 3: 3}, {}, {11: [(1, 3)]})


def test_default_compaction_restores_lost_native_witness_and_keeps_the_screen():
    from sdd_pattern_select import compact

    scope = {"stil": "original"}
    source = {
        "scope": scope, "costs": {"1": 1, "2": 1, "3": 1},
        "logical_witnesses": {"logical": [1, 2]},
        "timed_witnesses": {"node str": [[1], [2]]},
        "original_witnesses": {"node str": [2]},
        "detected": ["node str"], "possibly_detected": [], "faults": 2, "screened": [1],
    }
    attempts = []

    def replay(patterns):
        attempts.append(patterns)
        return {"status": "PASS", "ungraded_faults": 0, "sdf_errors": 0,
                "faults": 2, "sta_screened_fault_ids": [1],
                "fault_simulation": {"mode": "parallel_scan_load"}, "fault_free": {"mismatches": 0},
                "classes": {"detected": ["node str"] if 2 in patterns else [], "possibly_detected": []}}

    assert compact(source, {"stil": "different"}, replay, pattern_count=3) is None
    assert not attempts
    assert compact(source, scope, replay, pattern_count=3).patterns == (2,)
    assert attempts == [(1,), (2,)]
    with pytest.raises(ValueError, match="STA screen changed"):
        compact({**source, "screened": []}, scope, replay, pattern_count=3)
