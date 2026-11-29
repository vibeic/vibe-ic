"""Analog simulations: no clock we chose stops ngspice (vibe-ic#2051, 2026-11-20).

A deck's run time depends on the host. With no declared budget the simulator
runs under the identity-bound progress supervisor (`_docker(timeout=0)` ->
`run_in_container_supervised`); a budget the project declares
(`deadline_s`, phase3/analog/simulation_budgets.json) is still a deadline and
reads as a STOPPED run (NOT_MEASURED), never as a measurement. Fakes, no EDA.
"""
from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
ARS = importlib.import_module("analog_real_corner_sweep")
CE = importlib.import_module("_container_exec")
PAC = importlib.import_module("pdk_analog_characterize")
PR = importlib.import_module("_progress_run")

LONG_DECK = "* deck\n.tran 1n 1000000n\n.end\n"   # would have been 120 s + 500 s


def _capture(monkeypatch, rc=0):
    seen = []

    def fake(container, cmd, timeout=120):
        seen.append(timeout)
        return subprocess.CompletedProcess([cmd], rc, "", "")
    monkeypatch.setattr(ARS, "_docker", fake)
    monkeypatch.setattr(ARS, "_resolve_ngspice", lambda c: "ngspice")
    monkeypatch.setattr(ARS, "_supports_json_measure", lambda *a, **k: False)
    return seen


def test_an_undeclared_deck_runs_with_no_clock(monkeypatch):
    seen = _capture(monkeypatch)
    ARS._run_ngspice("c", "/w/d.sp", deck_text=LONG_DECK)
    assert seen[0] == 0


def test_a_declared_budget_is_still_the_deadline_and_reads_stopped(monkeypatch):
    seen = _capture(monkeypatch, rc=124)
    ok, _meas, txt, _status = ARS._run_ngspice("c", "/w/d.sp", deck_text=LONG_DECK,
                                               deadline_s=50)
    assert seen[0] == 50
    assert not ok and "SIMULATION_DEADLINE_EXCEEDED" in txt


def test_zero_routes_to_the_progress_supervisor(monkeypatch):
    called = {}

    def sup(container, cmd, **kw):
        called["cmd"] = cmd
        return subprocess.CompletedProcess([cmd], 0, "ok", "")
    monkeypatch.setattr(CE, "run_in_container_supervised", sup)
    monkeypatch.setattr(CE, "run_in_container",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("clock path")))
    assert ARS._docker("c", "ngspice -b d.sp", timeout=0).stdout == "ok"
    assert called["cmd"] == "ngspice -b d.sp"


def test_characterization_stages_and_simulates_without_a_clock(monkeypatch):
    seen = _capture(monkeypatch)
    PAC.run_deck("c", "ngspice", "/w", "d", LONG_DECK)
    assert seen == [None, None]


def test_stopped_characterization_drops_partial_measures(monkeypatch):
    def run(container, command, **options):
        if "ngspice" in command:
            return subprocess.CompletedProcess([command], 124, "delay = 1.2e-9", "")
        return subprocess.CompletedProcess([command], 0, "", "")

    monkeypatch.setattr(ARS, "_docker", run)
    result = PAC.run_deck("c", "ngspice", "/w", "d", LONG_DECK)
    assert not result["ok"]
    assert result["meas"] == {}


def test_incomplete_model_scan_keeps_corners_unmeasured(monkeypatch, tmp_path):
    monkeypatch.setattr(ARS, "_PDK_SECTION_CACHE", {})
    monkeypatch.setattr(
        ARS, "_docker",
        lambda *args, **kw: subprocess.CompletedProcess(
            ["grep"], 124, ".LIB ss\n", "scan stopped"))
    corners = [("ss", -0.03), ("ff", 0.03)]
    real, missing = ARS._run_pvt_corners(
        tmp_path, "c", tmp_path, tmp_path, "adc", "test", "pdk",
        "/w/model.lib", None, None, None, None, None, process_corners=corners)
    rows, executed = ARS.build_pvt_grid(
        1.0, None, real, 0.05, process_corners=corners, not_completed=missing)
    assert executed == 0
    assert len(rows) == len(corners) * len(ARS.PVT_TEMPS)
    assert all(row["not_completed"]["verdict"] == "NOT_MEASURED"
               and row["vout_v"] is None for row in rows)
    assert not ARS._PDK_SECTION_CACHE
