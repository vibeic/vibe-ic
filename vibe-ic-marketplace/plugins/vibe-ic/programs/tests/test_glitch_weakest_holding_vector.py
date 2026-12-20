"""The transistor deck holds the victim driver with its WEAKEST holding input vector (largest holding chord) among
those the netlist ties allow, the same basis as the screen's holding chord. No EDA tool runs."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch  # noqa: E402

# OAI21-like: ZN = !((A1 | A2) & B). Held high by three or more vectors; held low only by B=1 with A1 or A2.
OAI = {"state": {}, "pins": {"A1": {"direction": "input"}, "A2": {"direction": "input"}, "B": {"direction": "input"},
                             "ZN": {"direction": "output", "function": "!((A1|A2)&B)"}}}
INV = {"state": {}, "pins": {"A": {"direction": "input"}, "ZN": {"direction": "output", "function": "!A"}}}
DRV = {"pin": "ZN", "inst": "u_drv"}


def _vectors(cell, target, chords):
    plans = glitch.hold_plans(cell, "ZN", target)
    return [[p["static"], chords[tuple(sorted(p["static"].items()))]] for p in plans]


def _key(**levels):
    return tuple(sorted(levels.items()))


HIGH = {_key(A1=0, A2=0, B=0): 2000.0, _key(A1=0, A2=0, B=1): 9000.0, _key(A1=0, A2=1, B=0): 4000.0,
        _key(A1=1, A2=0, B=0): 4100.0, _key(A1=1, A2=1, B=0): 3900.0}


def test_a_multi_input_held_high_driver_is_held_by_its_weakest_vector():
    vectors = _vectors(OAI, 1, HIGH)
    first, _ = glitch._victim_plan(OAI, DRV, False, {})  # the old plan: the first holding vector, all inputs 0
    assert first["static"] == {"A1": 0, "A2": 0, "B": 0}
    plan, conflict = glitch._victim_plan(OAI, DRV, False, {}, vectors)
    assert not conflict and plan == {"static": {"A1": 0, "A2": 0, "B": 1}, "clock": None}  # the 3-device stack


def test_netlist_ties_are_still_honoured():
    vectors = _vectors(OAI, 1, HIGH)
    plan, conflict = glitch._victim_plan(OAI, DRV, False, {"B": 0}, vectors)
    assert not conflict and plan["static"] == {"A1": 1, "A2": 0, "B": 0}  # weakest with B tied low
    plan, conflict = glitch._victim_plan(OAI, DRV, False, {"A1": 1, "A2": 1}, vectors)
    assert not conflict and plan["static"] == {"A1": 1, "A2": 1, "B": 0}  # the only vector the ties allow


def test_a_single_vector_cell_and_unmeasured_vectors_keep_the_old_plan():
    vectors = _vectors(INV, 1, {_key(A=0): 3000.0})
    assert glitch._victim_plan(INV, DRV, False, {}, vectors) == glitch._victim_plan(INV, DRV, False, {})
    low = [[v, None if v == {"A1": 1, "A2": 0, "B": 1} else 5000.0] for v, _ in _vectors(OAI, 0, {
        _key(A1=1, A2=0, B=1): 0.0, _key(A1=0, A2=1, B=1): 0.0, _key(A1=1, A2=1, B=1): 0.0})]
    assert glitch.weakest_holding_vector(low, {}) is None  # one vector unmeasured: the weakest is unknown
    assert glitch._victim_plan(OAI, DRV, True, {}, low) == glitch._victim_plan(OAI, DRV, True, {})
    assert glitch._victim_plan(OAI, DRV, True, {}, None) == glitch._victim_plan(OAI, DRV, True, {})


def test_only_cases_on_the_pdk_chord_get_vectors():
    drivers = {"OAI/ZN/high": {"vectors": _vectors(OAI, 1, HIGH)}}
    cases = [{"driver": "OAI", "driver_pin": "ZN", "state": "high", "holding_basis": glitch.HOLDING_LABEL},
             {"driver": "OAI", "driver_pin": "ZN", "state": "high", "holding_basis": "liberty"},
             {"driver": "OAI", "driver_pin": "ZN", "state": "low", "holding_basis": glitch.HOLDING_LABEL}]
    glitch.attach_holding_vectors(cases, drivers)
    assert [("holding_vectors" in c) for c in cases] == [True, False, False]
