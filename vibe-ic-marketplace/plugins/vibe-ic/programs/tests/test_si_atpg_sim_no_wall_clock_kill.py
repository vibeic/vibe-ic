"""Signal-integrity, ATPG and simulator launches: no clock we chose stops tool work.

vibe-ic#2051 (owner 2026-09-07, restated 2026-11-20): a progressing tool runs
until it answers; only a stall (CPU, I/O and output all still) stops it. A
budget exists only when it is declared, and a declared budget that fires is a
NOT_MEASURED, never a verdict. Fake tools, no EDA.
"""
from __future__ import annotations

import importlib
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
GN = importlib.import_module("glitch_noise")
TBG = importlib.import_module("testbench_gen")
LCC = importlib.import_module("latency_conformance_check")
CST = importlib.import_module("clause_smoke_tb")
FOA = importlib.import_module("fault_output_activation")
FAR = importlib.import_module("fault_atpg_run")

SLOW = ["bash", "-c", "for i in 1 2 3 4 5 6; do echo tick $i; sleep 0.4; done; echo done"]


# -- glitch (VibeIC.GlitchNoise tier-2 decks) --------------------------------

def test_glitch_decks_get_no_clock_by_default():
    assert GN.SIMULATION_SECONDS is None
    seen = []

    def run(argv, cwd):
        seen.append(list(argv))
        return "ran"
    assert GN.bounded(run, None) is run
    GN.bounded(run, None)(["ngspice", "-b", "d.sp"], ".")
    assert seen == [["ngspice", "-b", "d.sp"]]


def test_a_declared_glitch_budget_still_reads_as_stopped_not_a_verdict():
    import time
    from types import SimpleNamespace
    call = GN.bounded(lambda argv, cwd: SimpleNamespace(returncode=0), time.monotonic() - 1)
    stopped = call(["ngspice"], ".")
    assert stopped.returncode == 124 and GN._stopped(stopped)


# -- ATPG --------------------------------------------------------------------

def test_activation_sat_queries_carry_no_per_query_clock():
    assert "sat -timeout" not in inspect.getsource(FOA)


def test_the_async_observe_pass_runs_supervised():
    src = inspect.getsource(FAR)
    i = src.index("fault_cut_async_observe.py")
    window = src[i:i + 1200]
    assert "supervised=True" in window and "timeout=180" not in window


# -- simulator launches (testbench_gen dispatch, legacy _run helpers) --------

def test_testbench_host_dispatch_is_not_cut_by_its_budget(tmp_path):
    rc, log = TBG.default_dispatch(SLOW, tmp_path, None, "bash", 1)
    assert rc == 0 and "done" in log, (rc, log)


def test_iverilog_run_helpers_are_not_cut_by_their_budget():
    for module in (LCC, CST):
        rc, out, _err = module._run(SLOW, timeout=1)
        assert rc == 0 and "tick 6" in out, (module.__name__, rc, out)
