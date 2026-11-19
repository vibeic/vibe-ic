"""Formal/CDC tools are stopped by a STALL, never by a clock we chose.

Owner ruling (2026-09-07, vibe-ic#2051; restated 2026-11-20): every host is
different, so a wall-clock limit on tool work turns host speed into a result.
MEASURED: SPM IC `spec_prove` proved everything in ~454 s at v1.46.17 and was
cut at the `timeout 900` the plugin itself wrote into the deck at v1.46.20 on a
host at 100 % CPU, so the row read NOT_MEASURED.

Each family below shows two things with fake tools (no EDA needed):
  * a slow-but-progressing tool is NOT stopped when nothing was declared;
  * a budget the project DECLARES still reads NOT_MEASURED (never PASS/FAIL).
"""
from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
F = importlib.import_module("formal_property_run")
CE = importlib.import_module("_container_exec")
PR = importlib.import_module("_progress_run")
NV = importlib.import_module("formal_nonvacuity")
CDC = importlib.import_module("cdc_signoff")
NA = importlib.import_module("flow_native_adapters")

SLOW_PROGRESSING = ("for i in $(seq 1 8); do echo tick $i; sleep 0.4; done; "
                    "echo 'DONE (PASS, rc=0)'")


def _local_supervised(seen):
    """Stand-in for the container primitive: same supervisor, run locally."""
    def run(container, cmd, ceiling_s=86_400.0, **_kw):
        seen["container"], seen["cmd"] = container, cmd
        return PR.run(["bash", "-lc", cmd], capture_output=True, text=True,
                      stall_looks=4, poll_s=0.25, hard_ceiling_s=ceiling_s)
    return run


# -- formal_property_run: the container path ---------------------------------

def test_no_budget_runs_sby_under_progress_supervision_not_a_clock(
        tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(CE, "run_in_container_supervised", _local_supervised(seen))
    sby = tmp_path / "p.sby"
    sby.write_text("[options]\nmode prove\n")
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "sby").write_text("#!/bin/bash\n" + SLOW_PROGRESSING + "\n")
    (fake / "sby").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:/usr/bin:/bin")
    out = F._run_sby(sby, tmp_path, "some-container", None, mem_limit_kb=0)
    assert "DONE (PASS, rc=0)" in out and "tick 8" in out, out
    assert "timeout" not in seen["cmd"].split("&&")[0].split(";")[-1]
    assert not seen["cmd"].lstrip().startswith("timeout")
    assert F.classify_resource_stop(out, None) is None


def test_a_declared_budget_still_reads_inconclusive_naming_the_clock(
        tmp_path, monkeypatch):
    calls = {}

    def fake_run(cmd, **_kw):
        calls["argv"] = cmd
        return subprocess.CompletedProcess(cmd, 124, "", "")
    monkeypatch.setattr(F._pr, "run", fake_run)
    sby = tmp_path / "p.sby"
    sby.write_text("")
    out = F._run_sby(sby, tmp_path, "c", 30, mem_limit_kb=0)
    assert "timeout" in calls["argv"] and "30" in calls["argv"]
    stop = F.classify_resource_stop(out, 30)
    assert stop and stop["resource"] == "wall_clock" and stop["limit"] == 30
    res = F.apply_resource_stop({"verdict": "PASS", "all_proved": True,
                                 "properties": []}, stop)
    assert res["verdict"] == "INCONCLUSIVE" and res["all_proved"] is False


def test_the_run_entry_points_declare_no_budget_by_default():
    import inspect
    assert inspect.signature(F.run).parameters["timeout"].default is None
    assert inspect.signature(F.run_reachability).parameters["timeout"].default is None


# -- the deck the plugin writes ----------------------------------------------

def test_a_task_pragma_timeout_is_not_written_into_the_deck(tmp_path):
    pragmas = F.parse_harness_pragmas(
        "// @task spec_prove prove depth=40 timeout=900 engine=smtbmc:bitwuzla\n")
    assert pragmas["tasks"][0]["timeout"] == 900   # still read
    deck = F.emit_invariant_sby(["a.v"], str(tmp_path / "h.sv"), "h", [], [],
                                tasks=pragmas["tasks"])
    assert "timeout" not in deck


def test_a_project_declared_deck_budget_reads_not_measured():
    detail = NA.sby_budget_detail("TIMEOUT", "[options]\nmode prove\ntimeout 900\n")
    assert detail == "run budget exhausted (900 s): not a verdict"


def test_nonvacuity_control_inherits_a_declared_budget_and_invents_none(tmp_path):
    il = tmp_path / "design.il"
    plain = NV.control_deck(il, "x", ["mutate a"], "[options]\nmode prove\ndepth 9\n")
    assert "timeout" not in plain
    declared = NV.control_deck(il, "x", ["mutate a"],
                               "[options]\nmode prove\ndepth 9\ntimeout 77\n")
    assert "timeout 77" in declared


# -- CDC ---------------------------------------------------------------------

def test_cdc_protocol_deck_carries_no_clock():
    import inspect
    src = inspect.getsource(CDC.protocol_deck)
    assert "timeout 900" not in src and "timeout=1800" not in src


def test_cdc_characterization_sim_is_not_cut_by_its_budget(tmp_path, monkeypatch):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "ngspice").write_text(
        "#!/bin/bash\nfor i in 1 2 3 4 5 6; do echo step $i; sleep 0.4; done\n"
        "echo 'tq = 1.25e-10'\n")
    (fake / "ngspice").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:/usr/bin:/bin")
    # A 1 s budget against ~2.4 s of progressing work: recorded, not a kill.
    assert CDC._simulate("* deck\n.end\n", tmp_path, "d", 1) == 1.25e-10
