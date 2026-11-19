"""KLayout/Magic launches, native LVS and legacy tool runners: no clock we chose.

vibe-ic#2051 (owner 2026-11-20): a finishing, fill, seal-ring or LVS run on a
large GDS takes longer on a slower host; a progressing tool is never stopped
by a number the plugin picked. A DECLARED budget (klayout_pdk_lvs --timeout)
still stops it and reads NOT_MEASURED. Fake tools, no EDA.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
KL = importlib.import_module("_klayout_launch")
LVS = importlib.import_module("klayout_pdk_lvs")
STF = importlib.import_module("submission_template_fetch")

SLOW = ["bash", "-c", "for i in 1 2 3 4 5 6; do echo tick $i; sleep 0.4; done; echo done"]


def test_host_klayout_runner_is_not_cut_by_its_budget():
    runner = KL.HostRunner("bash", [])
    rc, out, _err = runner.run_argv(SLOW, {}, timeout=1)
    assert rc == 0 and "done" in out, (rc, out)


def test_native_lvs_runs_without_a_clock_when_none_is_declared(tmp_path):
    log = tmp_path / "native.log"
    rc = LVS._run_native_klayout(SLOW, tmp_path, log, None)
    assert rc == 0 and "tick 6" in log.read_text()


def test_a_declared_native_lvs_budget_still_stops_and_is_not_measured(tmp_path):
    log = tmp_path / "native.log"
    rc = LVS._run_native_klayout(["bash", "-c", "sleep 30"], tmp_path, log, 1)
    assert rc == 124
    assert LVS._native_status({"compare_performed": False, "circuits": []}, rc) == "NOT_MEASURED"


def test_submission_tool_runs_are_not_cut_by_their_budget():
    rc, out, _err = STF._run(SLOW, timeout=1)
    assert rc == 0 and "done" in out
