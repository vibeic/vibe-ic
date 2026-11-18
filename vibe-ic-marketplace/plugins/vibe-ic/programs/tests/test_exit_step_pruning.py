#!/usr/bin/env python3
"""`--exit-step` prunes execution past the declared exit; before it, nothing was.

    "怎麼可能為了回答一個 benchmark 的問題,都去跑 Phase 2、Phase 3 的整個流程呢?"
                                                — owner directive 2026-08-25

`task_nature_route` declares the full exit contract (EVIDENCE_EXIT maps ten
evidence classes to exit steps), but execution consumed exactly ONE bit of it:
`benchmark_dispatch` collapsed the exit into `--skip-phase3`. A lint-evidence
run (exit step 2) therefore still dispatched the sim TB producers, synthesis,
and the DFT/LEC chain — whose SAT LEC carries a 3x7200s+300s timeout budget —
13 canonical steps past its own deliverable, producing artefacts no scorer
reads.

The fix mirrors the existing `--entry-step` machinery rather than inventing a
new shape: `design_one_shot_runner` gains `--exit-step`, a pure
`_exit_pruned_sites` decision over the SAME `step_preflight.RUNNER_PLANS`
site table `_before_entry` uses, a `SKIPPED-BY-EXIT` sentinel disclosed in the
run report and classified as a designed skip (never a FAIL, never
UNCLASSIFIED noise) by `_aggregate_verdict` and `flow_phase_attribution`; the
orchestrator forwards the flag like `--entry-step`; the dispatcher forwards
the exit it already computes. Span-atomicity is preserved in BOTH directions:
a span is one tool session, so the site whose span holds the exit runs IN
FULL and only sites whose whole span starts after the exit are pruned.

Also locked here: the dispatcher's runner subprocess gains an env-tunable
wall-clock ceiling (`VIBEIC_SOLVE_RUNNER_TIMEOUT_S`) so one problem cannot
eat an entire run's budget; unset keeps the historical unbounded behaviour,
and an unparseable value REFUSES rather than silently running unbounded.

chip-AGNOSTIC: fixtures use synthetic generic names only.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
if str(PROGRAMS) not in sys.path:
    sys.path.insert(0, str(PROGRAMS))
sys.path.insert(0, str(PROGRAMS.parent / "benchmark"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import benchmark_dispatch as bd                        # noqa: E402
import benchmark_entry_surface_check as bes            # noqa: E402
import benchmark_io_adapter as bio                     # noqa: E402
import flow_phase_attribution as fpa                   # noqa: E402
import task_nature_route as tnr                        # noqa: E402

import sys as _rt_sys
from pathlib import Path as _rt_path
_rt_sys.path.insert(0, str(_rt_path(__file__).resolve().parent))
import _runtime_pair_fixture as _rt_pair  # noqa: E402
import _ai_route_fixture as _ai_route  # noqa: E402
from test_benchmark_program_first_ai_review import _emit_d1_fixture_report


def _solve_after_ai_route(bench, dataset, run, *, jobs=1):
    assert bd.cmd_solve(bench, str(dataset), str(run), jobs=jobs) == 2
    return _ai_route.complete_ai_routes(bd, bench, dataset, run, jobs=jobs)


@pytest.fixture(autouse=True)
def _matching_runtime_pair(monkeypatch):
    """This module measures the coordinator AFTER fan-out; #2120 gates fan-out
    on a live runtime-pair check (the pinned image is here, the container a run
    selects exists, its digest IS the pin). Stating that precondition here keeps
    these assertions about the code rather than about which containers this host
    happens to be holding, and keeps `_eda_pin` out of the `subprocess.run`
    fakes below. See `_runtime_pair_fixture` for why this is a precondition and
    not a weakening; the mismatch direction is measured against the pin and the
    PREVIOUS pin in `test_issue2120_runtime_pair_preflight.py`."""
    _rt_pair.assume_matching_runtime_pair(monkeypatch)


RUNNER = PROGRAMS / "design_one_shot_runner.py"


# ── the pruning decision, lifted from the shipped runner ─────────────────────
















def test_the_runner_cli_refuses_an_unmappable_exit(tmp_path):
    proc = subprocess.run([sys.executable, str(RUNNER), str(tmp_path),
                           "--entry-step", "2", "--exit-step", "no_such_site"],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 2, (proc.returncode, proc.stderr)
    assert "Router boundary has no unique table address: no_such_site" in proc.stderr
    assert not (tmp_path / "reports/flow_engine.json").exists()


def _scoped_exit_ledger(tmp_path, status):
    import flow_engine
    from test_issue2216_required_gate_eligibility import _native_solve

    table = json.loads(flow_engine.TABLE.read_text())
    rows = flow_engine.select_steps(table, {"entry_step": "2", "verify_through": "2",
                                           "delivery_target": "rtl"},
                                   {"has_digital": True}, None, None)
    names = [row["name"] for row in rows]
    assert names == ["rtl_validation_and_lint"]
    late = "dft_architecture_and_insertion"
    row = _native_solve(tmp_path, names, {names[0]: status, late: "FAIL"})
    assert json.loads((tmp_path / "steps" / late / "result.json").read_text())["status"] == "FAIL"
    return bd._required_gate_ledger(row)


def test_skipped_by_exit_is_a_designed_skip_not_noise(tmp_path):
    ledger = _scoped_exit_ledger(tmp_path, "PASS")
    assert ledger["in_scope"] == {"rtl_validation_and_lint": "PASS"}
    assert ledger["eligibility"] == "ELIGIBLE"


def test_skipped_by_exit_cannot_excuse_a_real_failure(tmp_path):
    ledger = _scoped_exit_ledger(tmp_path, "FAIL")
    assert ledger["failed_required"] == ["rtl_validation_and_lint"]
    assert ledger["eligibility"] == "INELIGIBLE"


def test_attribution_reads_the_sentinel_as_not_attempted(tmp_path):
    """`flow_phase_attribution` partitions the same vocabulary for a different
    question; a run report carrying the sentinel must land in not_attempted,
    never in unclassified_status."""
    p = tmp_path / "design"
    (p / "input").mkdir(parents=True)
    (p / "input" / "phase1_prompt.md").write_text(
        "Design a purely combinational 4-to-1 multiplexer.\n")
    rep = p / "reports" / "orchestrator"
    rep.mkdir(parents=True)
    (rep / "phase2_one_shot.json").write_text(json.dumps({
        "verdict": "PASS",
        "steps": [
            {"name": "rtl_gen", "status": "PASS", "detail": "",
             "extras": {"deterministic_generator": "multiplexer"}},
            {"name": "yosys_synth", "status": "NOT_APPLICABLE",
             "declared_by": "--exit-step 2",
             "detail": "run declared --exit-step 2"},
        ]}))
    r = fpa.attribute(p)["phase3_verifying"]
    # R-0915-85 — the bucket is the same; the word recorded in it is the one
    # the runner now writes. WHICH kind of not-attempted this is — declared
    # out of scope by `--exit-step`, rather than unmeasurable — is in
    # `declared_by`, published beside the word, so nothing goes silent.
    assert r["not_attempted"] == {"yosys_synth": "NOT_APPLICABLE"}
    assert not r.get("unclassified_status"), r


# ── the orchestrator forwards the flag like --entry-step ─────────────────────






# ── the dispatcher hands the exit it already computes to the runner ──────────
def _install_solve_fakes(monkeypatch, argv_seen: dict, exit_step: str):
    monkeypatch.setattr(bes, "audit", lambda _root: {
        "verdict": "PASS", "findings": []})
    monkeypatch.setattr(bd, "_completeness_adapters", lambda: {})
    monkeypatch.setattr(fpa, "rtl_present_at_input", lambda _project: False)
    monkeypatch.setattr(fpa, "attribute", lambda *_a, **_k: {
        "phase1_routing": {}, "phase2_solving": {},
        "phase3_verifying": {}, "phase4_debugging": {}})
    monkeypatch.setattr(fpa, "summarize", lambda _results: {})
    monkeypatch.setattr(
        tnr, "classify_task_nature",
        lambda *_a, **_k: {"nature": "fixture", "entry_nature": "fixture",
                           "route": "plugin_loop", "plugin_entry": {}})
    monkeypatch.setattr(tnr, "NATURE_ENTRY", {
        "fixture": {"entry_step": "D1", "default_evidence": "FIXTURE_EV",
                    "then": ["2"],
                    "route": "plugin_loop", "plugin_entry": {}}})
    monkeypatch.setattr(tnr, "EVIDENCE_EXIT", {
        "FIXTURE_EV": {"exit_step": exit_step}})
    monkeypatch.setattr(tnr, "flow_step_ids", lambda: ["D1", "2", "8", "15"])

    def prepare(_bench, _dataset, run, _fmt, _limit):
        for child in ("projects", "responses", "reports", "transcripts"):
            (run / child).mkdir(parents=True, exist_ok=True)
        bd._atomic_write_json(run / ".bench_config.json", {
            "bench": _bench, "dataset": str(Path(_dataset).resolve()),
            "format": _fmt, "diagnostic_limit": int(_limit or 0),
        })

    monkeypatch.setattr(bd, "_prepare_general_solve_run", prepare)
    monkeypatch.setattr(bio, "problems",
                        lambda _fmt, _dataset: [{"id": "p1"}])

    def stage(_fmt, problem, project):
        prompt = project / "input" / "phase1_prompt.md"
        prompt.parent.mkdir(parents=True, exist_ok=True)
        text = f"Design {problem['id']} with an input and an output.\n"
        prompt.write_text(text)
        return {"prompt_chars": len(text),
                "public_original_input": bio._stage_public_original(
                    problem["id"], text, {}, project)}

    monkeypatch.setattr(bio, "stage", stage)
    monkeypatch.setattr(
        bio, "collect",
        lambda *_a, **_k: {"ok": False, "reason": "fixture-no-candidate"})

    def fake_run(argv, *args, **kwargs):
        argv_seen["argv"] = list(argv)
        if argv[argv.index("--exit-step") + 1] == "D1":
            _emit_d1_fixture_report(
                Path(argv[2]), json.loads(kwargs["env"][bd._RUNNER_CONTEXT_ENV]))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bd.subprocess, "run", fake_run)
    # Keep the real budget producer so argv/freshness receipts are genuine.
    # The fake replaces only the child execution boundary.


def test_solve_passes_exit_step_alongside_skip_phase3(tmp_path, monkeypatch):
    argv_seen: dict = {}
    _install_solve_fakes(monkeypatch, argv_seen, exit_step="8")
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    _solve_after_ai_route("rtllm", dataset, tmp_path / "run", jobs=1)
    argv = argv_seen["argv"]
    assert "--skip-phase3" in argv, argv
    assert argv[argv.index("--exit-step") + 1] == "8", argv


def test_solve_never_passes_an_exit_outside_the_flow(tmp_path, monkeypatch, capsys):
    """An invalid route exit must refuse before launching any runner span."""
    argv_seen: dict = {}
    _install_solve_fakes(monkeypatch, argv_seen, exit_step="99")
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    run = tmp_path / "run"
    assert _solve_after_ai_route("rtllm", dataset, run, jobs=1) == 2
    assert argv_seen == {}, "invalid exit launched the runner"
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    assert result["candidate_ready"] is False
    assert result["accepted"] is False
    assert result.get("d1_activation") is None
    assert result["worker_status"] == "ROUTE_PENDING"
    assert "AI_ROUTE_INVALID: unknown lower-bound step(s): ['99']" in capsys.readouterr().out
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == []


def test_solve_midflow_entry_runs_phase1_frontdoor_before_owning_loop(
        tmp_path, monkeypatch):
    argv_seen: list[list[str]] = []
    latest: dict = {}
    _install_solve_fakes(monkeypatch, latest, exit_step="4")
    monkeypatch.setattr(tnr, "NATURE_ENTRY", {
        "fixture": {"entry_step": "4", "default_evidence": "FIXTURE_EV",
                    "route": "plugin_loop", "plugin_entry": {}}})
    monkeypatch.setattr(tnr, "flow_step_ids",
                        lambda: ["D1", "2", "4", "8", "15"])

    def fake_budget_run(argv, *_args, **_kwargs):
        argv_seen.append(list(argv))
        if argv[argv.index("--exit-step") + 1] == "D1":
            _emit_d1_fixture_report(
                Path(argv[2]), json.loads(_kwargs["env"][bd._RUNNER_CONTEXT_ENV]))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bd.subprocess, "run", fake_budget_run)
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    _solve_after_ai_route("rtllm", dataset, tmp_path / "run", jobs=1)

    assert len(argv_seen) == 2
    assert argv_seen[0][argv_seen[0].index("--exit-step") + 1] == "D1"
    assert "--entry-step" not in argv_seen[0]
    assert argv_seen[1][argv_seen[1].index("--entry-step") + 1] == "4"
    assert argv_seen[1][argv_seen[1].index("--exit-step") + 1] == "4"


def test_solve_midflow_frontdoor_failure_blocks_owning_loop(
        tmp_path, monkeypatch):
    argv_seen: list[list[str]] = []
    latest: dict = {}
    _install_solve_fakes(monkeypatch, latest, exit_step="4")
    monkeypatch.setattr(tnr, "NATURE_ENTRY", {
        "fixture": {"entry_step": "4", "default_evidence": "FIXTURE_EV",
                    "route": "plugin_loop", "plugin_entry": {}}})
    monkeypatch.setattr(tnr, "flow_step_ids",
                        lambda: ["D1", "2", "4", "8", "15"])

    def fake_budget_run(argv, *_args, **_kwargs):
        argv_seen.append(list(argv))
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(bd.subprocess, "run", fake_budget_run)
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    run = tmp_path / "run"

    assert _solve_after_ai_route("rtllm", dataset, run, jobs=1) == 2
    assert len(argv_seen) == 1
    assert argv_seen[0][argv_seen[0].index("--exit-step") + 1] == "D1"
    assert "--entry-step" not in argv_seen[0]
    report = json.loads((run / "solve_report.json").read_text())
    result = report["results"][0]
    assert result["worker_status"] == "ERROR"
    assert "emitted no hash-bound L-doc provenance" in result["worker_error"]


@pytest.mark.parametrize(
    ("supplied_rtl", "entry", "exit_step", "expected_entry"),
    [
        (True, "D1", "2", "2"),
        (True, "D1", "4", "2"),
        (False, "4", "4", "4"),
    ],
)
def test_resume_preserves_routed_exit_step(
        tmp_path, supplied_rtl, entry, exit_step, expected_entry):
    """AI re-entry changes the entry, never the router's stopping point.

    This is the resume-only regression: solve already forwarded --exit-step,
    but backup/repair rebuilt argv by hand and silently ran through LEC.
    """
    argv = bd._resume_solver_argv(
        Path("runner.py"), tmp_path / "generic_proj", supplied_rtl,
        entry, exit_step)
    assert argv[argv.index("--entry-step") + 1] == expected_entry, argv
    assert argv[argv.index("--exit-step") + 1] == exit_step, argv
    assert "--skip-phase3" in argv, argv


def test_midflow_route_gets_d1_only_frontdoor_without_changing_rtl(tmp_path, monkeypatch):
    project = tmp_path / "generic_proj"
    prompt = project / "input" / "phase1_prompt.md"
    rtl = project / "phase2" / "stage1" / "rtl" / "dut.sv"
    prompt.parent.mkdir(parents=True)
    rtl.parent.mkdir(parents=True)
    prompt.write_text("Repair the supplied generic RTL.\n")
    rtl_text = "module dut(input logic a, output logic y); assign y=a; endmodule\n"
    rtl.write_text(rtl_text)

    def fake_run(argv, **kwargs):
        assert argv[argv.index("--exit-step") + 1] == "D1"
        assert "--entry-step" not in argv
        assert "--skip-phase3" in argv
        assert "--no-dashboard" in argv
        docs = project / "phase1" / "generated_docs"
        docs.mkdir(parents=True)
        (docs / "L1_DATASHEET.json").write_text('{"schema": 1}\n')
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(bd.subprocess, "run", fake_run)

    result = bd._ensure_phase1_frontdoor(
        PROGRAMS / "vibe_ic_one_shot_runner.py", project, bd._RunnerBudget(1, None, 0))
    assert result["status"] == "GENERATED"
    assert result["runner_rc"] == 1
    assert result["provenance"]["ran"] is True
    assert rtl.read_text() == rtl_text


def test_midflow_reentry_cannot_call_the_upstream_rtl_generator_for_repair():
    import flow_engine

    table = json.loads(flow_engine.TABLE.read_text())
    route = {"entry_step": "functional_simulation_and_coverage",
             "verify_through": "functional_simulation_and_coverage", "delivery_target": "rtl"}
    selected = flow_engine.select_steps(table, route, {"has_digital": True}, None, None)
    assert [r["name"] for r in selected] == ["functional_simulation_and_coverage"]
    with pytest.raises(ValueError, match="outside the Router-selected window"):
        flow_engine.select_steps(table, route, {"has_digital": True}, "rtl_authoring", None)


# ── the runner subprocess ceiling ────────────────────────────────────────────
def test_unset_timeout_env_keeps_the_unbounded_historical_shape(monkeypatch):
    monkeypatch.delenv("VIBEIC_SOLVE_RUNNER_TIMEOUT_S", raising=False)
    seen: dict = {}

    def fake_run(argv, *args, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bd.subprocess, "run", fake_run)
    out = bd._RunnerBudget(1, None, 0).run(["true"])
    assert out.rc == 0 and out.error is None
    assert "timeout" not in seen, seen


def test_timeout_env_reaches_the_subprocess_call(monkeypatch):
    monkeypatch.setenv("VIBEIC_SOLVE_RUNNER_TIMEOUT_S", "5")
    seen: dict = {}

    def fake_run(argv, *args, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bd.subprocess, "run", fake_run)
    out = bd._RunnerBudget(1, None, 0).run(["true"])
    assert out.rc == 0
    assert seen.get("timeout") == 5.0, seen


def test_a_timed_out_runner_is_one_loud_row_not_a_hung_run(monkeypatch):
    monkeypatch.setenv("VIBEIC_SOLVE_RUNNER_TIMEOUT_S", "5")

    def fake_run(argv, *args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=kwargs["timeout"])

    monkeypatch.setattr(bd.subprocess, "run", fake_run)
    out = bd._RunnerBudget(1, None, 0).run(["true"])
    assert out.rc is None
    assert "VIBEIC_SOLVE_RUNNER_TIMEOUT_S" in (out.error or ""), out.error


def test_an_unparseable_timeout_refuses_instead_of_running_unbounded(
        monkeypatch):
    """A guard that degrades to 'off' reports a safety it does not provide."""
    for bad in ("not_a_number", "0", "-3"):
        monkeypatch.setenv("VIBEIC_SOLVE_RUNNER_TIMEOUT_S", bad)
        with pytest.raises(ValueError):
            bd._RunnerBudget(1, None, 0)
