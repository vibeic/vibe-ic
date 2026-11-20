"""Legacy LEC (lec_run): no clock unless a budget is declared (leader ruling 1, vibe-ic#2051).

Undeclared, every frontend attempt is launched with no container-side timeout and
no projection abort; it is stopped only by stall supervision, and the next
fallback is chosen by the attempt's outcome. A declared budget (--timeout or
VIBEIC_LEC_YOSYS_TIMEOUT_S) keeps the StepBudget behaviour. No EDA.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lec_run as LR  # noqa: E402


def test_undeclared_budget_never_refuses_or_bounds_an_attempt():
    clock = iter([0.0, 10_000_000.0, 20_000_000.0, 30_000_000.0]).__next__
    budget = LR.StepBudget(None, clock=clock)
    assert not budget.declared
    assert budget.next_attempt_budget() is None
    budget.record("verilog", "", None, 1e7, True, False)
    assert budget.next_attempt_budget() is None and not budget.exhausted()
    report = LR.annotate_step_budget({"verdict": "INCONCLUSIVE"}, budget, stopped=False)
    assert report["step_budget_sec"] is None and report["step_budget_exhausted"] is False


def test_declared_budget_keeps_todays_behaviour():
    now = [0.0]
    budget = LR.StepBudget(100, clock=lambda: now[0])
    assert budget.declared and budget.next_attempt_budget() == 100
    budget.record("verilog", "", 100, 90.0, True, True)
    now[0] = 90.0
    assert budget.next_attempt_budget() == 0 and budget.exhausted()


def test_undeclared_attempt_carries_no_container_timeout(monkeypatch):
    seen = {}

    def fake_docker(container, cmd, timeout=120, marker=None, **kw):
        seen["cmd"] = cmd
        import subprocess
        return subprocess.CompletedProcess(["x"], 0, "Yosys 0.x\n", "")

    monkeypatch.setattr(LR, "_docker", fake_docker)
    launched, _ = LR.run_yosys_equiv("c", "/work/e.ys", timeout=None)
    assert launched and "timeout" not in seen["cmd"]
    LR.run_yosys_equiv("c", "/work/e.ys", timeout=50)
    assert "timeout" in seen["cmd"]
