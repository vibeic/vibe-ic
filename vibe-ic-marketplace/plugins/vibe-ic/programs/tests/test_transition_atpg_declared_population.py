"""Transition ATPG: the graded population and the per-fault SAT budget are declared, never host-sized.

Leader rulings 2 and 3 (2026-11-20, vibe-ic#2051): default = the full fault list
with no per-fault SAT clock. A sample exists only when the project declares it
(count, or fraction + seed) and is then identical on every host and disclosed.
A declared per-fault budget becomes `sat -timeout N`; an undecided fault is
ABORTED, counted undetected. Pure; no EDA.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import transition_fault_atpg_run as tdf  # noqa: E402

FAULTS = [(f"n{i}", "STR", "1'b0", "1'b0") for i in range(500)]


def _declare(tmp_path, doc):
    path = tmp_path / tdf.DECLARATION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def test_nothing_declared_means_full_list_and_no_sat_clock(tmp_path):
    assert tdf.declared_atpg(tmp_path) == {}
    assert tdf.sample_faults(FAULTS, tdf.DEFAULT_MAX_FAULTS) == (FAULTS, False)
    script = tdf._build_batch_script("f.v", "m.v", "top", [("n1", "STR", "1'b0", "1'b0")], []).script
    assert "-timeout" not in script


def test_declared_count_is_strided_and_host_independent(tmp_path):
    _declare(tmp_path, {"fault_sample": {"count": 50}})
    declared = tdf.declared_atpg(tmp_path)
    assert declared == {"fault_sample": {"count": 50}, "source": tdf.DECLARATION_FILE}
    first = tdf.declared_sample(FAULTS, declared["fault_sample"])
    assert first == tdf.declared_sample(FAULTS, declared["fault_sample"])
    assert len(first[0]) == 50 and first[1] is True


def test_declared_fraction_needs_a_seed_and_repeats_exactly(tmp_path):
    _declare(tmp_path, {"fault_sample": {"fraction": 0.1}})
    assert "fault_sample" not in tdf.declared_atpg(tmp_path)
    _declare(tmp_path, {"fault_sample": {"fraction": 0.1, "seed": 7}})
    spec = tdf.declared_atpg(tmp_path)["fault_sample"]
    a, applied = tdf.declared_sample(FAULTS, spec)
    assert applied and len(a) == 50 and a == tdf.declared_sample(FAULTS, spec)[0]
    assert a == sorted(a, key=FAULTS.index)


def test_declared_per_fault_budget_reaches_sat_and_abort_is_undetected(tmp_path):
    _declare(tmp_path, {"per_fault_sat_seconds": 30})
    budget = tdf.declared_atpg(tmp_path)["per_fault_sat_seconds"]
    script = tdf._build_batch_script("f.v", "m.v", "top", [("n1", "STR", "1'b0", "1'b0")], [],
                                     per_fault_sat_seconds=budget).script
    assert "sat -prove trig 0 -timeout 30 " in script
    assert tdf.parse_sat_verdict("Interrupted SAT solver: TIMEOUT!") == "ABORT"
    cov = tdf.coverage_math(detected=8, redundant=0, aborted=2)
    assert cov["aborted"] == 2 and cov["tdf_test_coverage_pct"] == 80.0


def test_malformed_declarations_are_ignored(tmp_path):
    _declare(tmp_path, {"fault_sample": {"count": 0}, "per_fault_sat_seconds": True})
    assert tdf.declared_atpg(tmp_path) == {}
