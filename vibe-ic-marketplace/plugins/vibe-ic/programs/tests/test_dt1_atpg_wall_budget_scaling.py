"""Size-scaled at-speed (DT1 transition) ATPG wall budget.

REGRESSION for the DFT at-speed ATPG docker-command TIMEOUT that blocked large
designs (measured: subservient×GF180MCU, 1272 scan flops) from a real DT1
verdict. The old producer used a FIXED wall (1800 s) for BOTH the calibration
probe and the real batch, which on a large design:

  (a) right-sized the graded sample down to a small strided slice (~57 of the
      400-fault disclosed sample) — a starved sample; and
  (b) under host contention let the fixed calibration ceiling kill the one-time
      miter flatten before it emitted the setup marker → yosys exit 124,
      setup_done=False → a false hard ERROR (a timeout, not a coverage number).

Since vibe-ic#2051 (owner 2026-11-20) the scaled number is a RECORDED budget
only: it stops nothing and no longer sizes the graded sample (the default
population is the full fault list). These tests pin the pure scaling helper,
which the stuck-at producer still records, and the partial-output salvage.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PROG = Path(__file__).resolve().parent.parent
SCRIPT = PROG / "transition_fault_atpg_run.py"
assert SCRIPT.exists()

sys.path.insert(0, str(PROG))
import transition_fault_atpg_run as tdf  # noqa: E402
import _container_route as _route  # noqa: E402

_SRC = SCRIPT.read_text()

# The measured reference design (kept as a bare number, NOT a chip name — the
# logic is chip-agnostic; this constant is only the scale we measured against).
_MEASURED_SCAN_FLOPS = 1272
_OLD_FIXED_WALL = 1800


# ── _scaled_wall_budget ──────────────────────────────────────────────────────

def test_wall_zero_or_negative_flops_is_floor():
    assert tdf._scaled_wall_budget(1800, 0) == 1800
    assert tdf._scaled_wall_budget(1800, -5) == 1800


def test_wall_never_below_floor():
    for flops in (0, 1, 10, 65, 500, 1272, 10_000):
        assert tdf._scaled_wall_budget(1800, flops) >= 1800


def test_wall_monotonic_non_decreasing_in_flops():
    prev = -1
    for flops in range(0, 6000, 137):
        w = tdf._scaled_wall_budget(1800, flops)
        assert w >= prev
        prev = w


def test_wall_capped_at_max():
    # a very large design cannot run away — the wall saturates at the ceiling.
    assert tdf._scaled_wall_budget(1800, 1_000_000) == tdf.WALL_BUDGET_MAX
    assert tdf._scaled_wall_budget(1800, 10_000) <= tdf.WALL_BUDGET_MAX


def test_wall_scales_with_measured_1272_flop_case():
    w = tdf._scaled_wall_budget(_OLD_FIXED_WALL, _MEASURED_SCAN_FLOPS)
    # materially larger than the old fixed wall (the starved-sample failure (a))
    assert w > _OLD_FIXED_WALL * 1.5
    # and exactly floor + per-flop term while still under the cap
    expected = min(tdf.WALL_BUDGET_MAX,
                   _OLD_FIXED_WALL + tdf.WALL_PER_SCAN_FLOP * _MEASURED_SCAN_FLOPS)
    assert w == int(expected)


def test_wall_floor_is_honoured_when_caller_raises_timeout():
    # --timeout is the FLOOR: a caller-raised floor is never lowered by scaling.
    assert tdf._scaled_wall_budget(6000, 0) == 6000
    assert tdf._scaled_wall_budget(6000, 100) >= 6000


# ── partial-output SALVAGE on docker wall (the exit-124 ERROR root cause) ─────

def test_as_text_coerces_bytes_str_none():
    assert tdf._as_text(None) == ""
    assert tdf._as_text("abc") == "abc"
    assert tdf._as_text(b"ab\xffc") == "ab�c"  # replace undecodable byte


def test_run_in_docker_salvages_partial_stdout_on_a_stall(monkeypatch, tmp_path):
    # The OLD code returned (124, "", "docker command timed out") on a fixed
    # wall, DISCARDING the completed-fault prefix yosys had already printed →
    # the false "ATPG produced no gradeable verdicts (yosys exit 124,
    # setup_done=False)" ERROR that blocked large designs. #1444-class fix:
    # the wall became a progress-STALL grace (v1.3.47 watchdog), so this now
    # drives the ACTUAL seam — `_wd.run_host_supervised` — with a synthetic
    # 'stalled' outcome, exactly as `_run_in_docker` will see one for real: no
    # forward-progress signal for the whole grace window. The partial stdout
    # must still be returned so the completed-fault PREFIX can be graded, and
    # the rc must be the watchdog's own RC_STALLED, never the old fixed 124 —
    # a reader must be able to tell "no progress for the grace" from "the
    # runtime guess was too small", which 124 alone could never say.
    partial = ("VIBEICTDF_SETUP_DONE\n"
               "VIBEICTDF _001_ STR\nsat: model found: FAIL!\n"
               "VIBEICTDF _002_ STF\n")  # 2nd fault cut mid-solve

    def fake_supervised(cmd, **kw):
        # THE SEAM THE CODE ACTUALLY LAUNCHES THROUGH. `_run_in_docker` no
        # longer calls `subprocess.run` for the launch at all — faking that
        # would intercept nothing (see `test_a_pinless_abstract_is_never_
        # staged` in test_digital_hardmacro_gen.py for the same lesson).
        assert kw.get("kill") is not None, (
            "the reap handler (identity-based `docker rm -f` on the named "
            "container) must still be wired on the stall path")
        return tdf._wd.SupervisedResult(
            rc=tdf._wd.RC_STALLED, out=partial,
            err="WATCHDOG_STALLED: configured forward-progress signals did "
                "not advance for > 1s — killed as hung, not slow.",
            outcome="stalled", elapsed_s=1.0)

    # THE SUBJECT IS THE CONTAINER ROUTE — the reap handler under test exists
    # only on it (`docker rm -f` on a named ephemeral container). Which route
    # `_run_in_docker` takes is otherwise read off the MACHINE
    # (`_CE.no_container_route()` = no docker client on PATH), so without this
    # pin the test asserted a property of the host and reported it as one of
    # the tree: green on a host with a docker client, red inside the image.
    _route.pin_container_route(monkeypatch)
    monkeypatch.setattr(tdf._wd, "run_host_supervised", fake_supervised)
    ec, out, err = tdf._run_in_docker(tmp_path, "yosys /work/x.ys", timeout=1)
    assert ec == tdf._wd.RC_STALLED
    assert "VIBEICTDF_SETUP_DONE" in out          # setup marker survives
    assert "VIBEICTDF _001_ STR" in out           # completed fault survives
    assert "WATCHDOG_STALLED" in err


def test_salvaged_partial_log_grades_completed_prefix():
    # Given a SALVAGED partial batch log (setup done, 1 fault detected, 1 cut
    # mid-solve, 2 never reached), the parser must grade the completed prefix
    # and mark the rest ABORT/UNREACHED — never crash, never lose the graded
    # faults. This is what converts the exit-124 ERROR into a real verdict.
    log = ("VIBEICTDF_SETUP_DONE\n"
           "VIBEICTDF _001_ STR\nsat: model found: FAIL!\n"
           "VIBEICTDF _002_ STF\n")  # marker printed, solve truncated
    faults = [("\\_001_", "STR", "1'b0", "1'b0"),
              ("\\_002_", "STF", "1'b1", "1'b0"),
              ("\\_003_", "STR", "1'b0", "1'b0"),
              ("\\_004_", "STF", "1'b1", "1'b0")]
    results, _example, setup_done = tdf._parse_batch_log(log, faults, [])
    assert setup_done is True
    verdicts = {n: v for n, _k, v in results}
    assert verdicts["_001_"] == "DET"        # completed + detected
    assert verdicts["_002_"] == "ABORT"      # marker present, solve truncated
    assert verdicts["_003_"] == "UNREACHED"  # never reached → excluded by caller
    assert verdicts["_004_"] == "UNREACHED"
    # the graded (non-UNREACHED) prefix is non-empty → NOT a false-ERROR
    graded = [v for v in verdicts.values() if v != "UNREACHED"]
    assert graded and "DET" in graded
