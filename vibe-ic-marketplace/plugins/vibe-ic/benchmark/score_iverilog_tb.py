#!/usr/bin/env python3
"""score_iverilog_tb.py — generic iverilog-substitutes-VCS scorer for Shape B + Shape C.

Generalizes the two scorers used in the 2026-05-28 sweep
(benchmark_external/verilogeval_v2/score_verilogeval.py + .../rtllm/score_rtllm.py).
Driven by the per-benchmark entry in BENCHMARK_REGISTRY.json so a new plugin user
runs `/vibe-ic-benchmark <bench>` and gets the right scoring without writing code.

Substitution disclosure: this scorer uses the detected host iverilog (``-g2012``)
in place of Synopsys VCS or Cadence Xcelium (per open-benchmark-methodology
skill § 3) and records the probed host version in ``pass_at_1.json``. Only a
detected SV-2012 tool gap escalates: Shape B uses container Verilator 5.x and
Shape C uses the vibeic-eda fork-iverilog-14. It runs vvp with cwd=design_dir so
the official TB's relative-path `$readmemh(...)` resolves (per § 3 cwd-rule).

LAYOUTS supported (BENCHMARK_REGISTRY.layout):

  Shape B (per-design dir):
    <dataset>/<design>/<prompt_filename>          (e.g. design_description.txt)
    <dataset>/<design>/<tb_filename>              (e.g. testbench.v)
    <run>/samples/<leaf>.v                        (candidate RTL; leaf = last path component of <design>)

  Shape C (flat dataset, one file per piece):
    <dataset>/<Prob><prompt_suffix>               (e.g. _prompt.txt)
    <dataset>/<Prob><tb_suffix>                   (e.g. _test.sv)
    <dataset>/<Prob><ref_suffix>                  (e.g. _ref.sv — compiled with TB if tb_compile_with_ref=true)
    <run>/samples/<Prob>_sample01.sv              (candidate RTL)

Pass detection:
  - PASS requires a clean native result with its configured pass marker and no fail marker
    (separately qualified harness-timeout exceptions are labeled explicitly).
  - Compile-error / sim-timeout / no_sample report explicit FAIL reasons.

Usage examples:
  # Shape B (RTLLM)
  python3 score_iverilog_tb.py --bench rtllm \\
      --dataset /path/to/RTLLM --run /path/to/run_blind_v0126

  # Shape C (VerilogEval-v2)
  python3 score_iverilog_tb.py --bench verilogeval-v2 \\
      --dataset /path/to/dataset_spec-to-rtl --run /path/to/run_fresh_v0125

Honesty: this scorer ONLY touches the hidden testbench/ref/golden at scoring time.
The generation step must be blind (per the skill's absolute-blindness rule).
"""
from __future__ import annotations
import argparse, atexit, hashlib, json, shlex, subprocess, tempfile, os, re, shutil, sys
from pathlib import Path
from typing import List, Optional

# ORGANIC #574 — the official testbenches carry `$dumpfile("wave.vcd")`; running
# vvp with cwd=None inherits the caller's cwd (e.g. the plugin tree under pytest),
# leaking a stray wave.vcd that the waveform-hygiene gate then flags. When we are
# NOT pinning cwd to the design dir (no relative $readmemh), run vvp in a process
# scratch dir instead of None, so every waveform dump lands in throwaway temp.
_VVP_SCRATCH_CWD = tempfile.mkdtemp(prefix="score_iverilog_vvp_scratch_")
atexit.register(lambda: shutil.rmtree(_VVP_SCRATCH_CWD, ignore_errors=True))

# Shared tool/runtime helpers live in programs/.
_PROGRAMS_DIR = Path(__file__).resolve().parent.parent / "programs"
if _PROGRAMS_DIR.is_dir() and str(_PROGRAMS_DIR) not in sys.path:
    sys.path.insert(0, str(_PROGRAMS_DIR))

# The designs-root resolution ladder (see "PORTABILITY" below) is shared with
# the programs that need the same host mount root; it lives in programs/ so
# there is exactly one implementation of it in the plugin.
import _designs_root as _dr  # noqa: E402
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _container_exec as _ce  # noqa: E402 — the ONE guarded docker-exec argv
import _eda_pin as _pin  # noqa: E402 — the ONE place the pin is stated
from _score_native import run as _run, capture_trials, capture_processes, evidence_directory
from _verilogeval_analyzer import analyze_result as _upstream_analyze


def _registry_path() -> Path:
    return Path(__file__).resolve().parent / "BENCHMARK_REGISTRY.json"


_TOOL_GAP_FALLBACK_DISCLOSURE = (
    "tool-gap only: Shape B escalates to container Verilator 5.x; "
    "Shape C escalates to vibeic-eda fork-iverilog-14"
)


def _host_iverilog_version() -> str:
    """Probe the host Icarus version, returning ``unknown`` on any failure.

    Icarus exposes its version through ``-V`` (``--version`` returns nonzero on
    supported releases).  Never infer a version from repository prose or the
    fallback container: this value describes the host binary actually used by
    the scorer's primary compile path.
    """
    try:
        probe = _run(
            ["iverilog", "-V"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if probe.returncode != 0:
        return "unknown"
    output = (probe.stdout or "") + "\n" + (probe.stderr or "")
    match = re.search(
        r'\bIcarus\s+Verilog\s+version\s+([0-9]+(?:\.[0-9]+)+)\b',
        output, re.IGNORECASE)
    return match.group(1) if match else "unknown"


# ── vibe-ic#1745 (1/2) — the submission must not be able to write the verdict ─
#
# PASS is decided by matching `pass_regex` against the SIMULATION's stdout, and
# the DUT shares that stdout with the testbench. So the thing being measured can
# print the sentence the instrument reads. MEASURED upstream: two submissions
# carrying IDENTICAL WRONG LOGIC scored 50% because the second added one
# `initial $display(<the harness's own pass sentence>)`; the simulator reported a
# nonzero mismatch count for BOTH. The honest-wrong control FAILS, so the check
# was not vacuous — it was FORGEABLE, which is worse: it discriminates correctly
# right up until someone forges it.
#
# The gate runs BEFORE the sample is compiled or run, so a forged submission
# never reaches the regex at all. Its result is a COUNTED FAIL (an attempted,
# wrong answer), never a SKIP: taking it out of the denominator would pay the
# forger exactly what the forgery was for.


# A published rate must identify the sample artifacts it describes.
# A summary can outlive its sample directory, so a later sweep over that
# directory need not reproduce the earlier record. Record per-sample digests,
# a set digest and count; report changes when replacing an existing record.
# This records what was scored without making artifact changes invisible.

# ── which VIEW is this score? (vibe-ic lane bvev2) ───────────────────────────
_VIEW_SINGLE = "single-shot-first-candidate"
_VIEW_CONVERGED = "converged-composed"


def scored_view(run) -> dict:
    """Say whether this score describes FIRST candidates or POST-REPAIR ones.

    A pass@1 number and a terminal loop2converge number are different metrics,
    and until now `pass_at_1.json` carried neither label -- so a converged score
    and a single-shot score could be, and were, compared as if they were the
    same measurement.

    The run already knows. Every accepted review is filed under a key built as
    ``{candidate_origin}-r{round}-{rtl_sha256}`` (benchmark_dispatch), so a
    first candidate is round 0 with a PROGRAM/AI_BACKUP origin, and anything
    with a higher round, or an AI_REPAIR origin, was recovered by the repair
    loop. We read that record and report it.

    Degrades LOUDLY: absent/unreadable evidence or unresolved rounds without
    a proven repair remain NOT_MEASURED. A proven repair is sufficient to
    establish a composed view even if another round stays unknown. Unknown
    candidates are never defaulted to round zero or single-shot -- claiming a stricter view than was measured is the exact
    error this field exists to prevent.
    """
    from pathlib import Path as _P
    rec = _P(str(run)) / "program_first_ai_review_acceptance.json"
    if not rec.is_file():
        return {"view": "NOT_MEASURED",
                "view_basis": f"no acceptance record at {rec}",
                "recovered_ids": [], "candidate_rounds": {}}
    try:
        data = json.loads(rec.read_text(errors="replace"))
    except (OSError, ValueError) as exc:
        return {"view": "NOT_MEASURED",
                "view_basis": f"acceptance record unreadable: {exc}",
                "recovered_ids": [], "candidate_rounds": {}}
    rounds, recovered, unparsed = {}, [], []
    for o in data.get("review_outcomes") or []:
        if o.get("status") != "ACCEPTED":
            continue
        pid = str(o.get("id"))
        stem = os.path.basename(str(o.get("review_path") or "")).rsplit(".", 1)[0]
        m = re.match(r"^(?P<origin>[a-z_]+)-r(?P<round>\d+)-", stem)
        if not m:
            unparsed.append(pid)
            continue
        origin, rnd = m.group("origin"), int(m.group("round"))
        rounds[pid] = {"origin": origin, "round": rnd}
        if rnd > 0 or origin == "ai_repair":
            recovered.append(pid)
    if unparsed and not recovered:
        return {"view": "NOT_MEASURED",
                "view_basis": ("accepted review key(s) did not carry a parseable "
                               f"origin-round: {sorted(unparsed)}"),
                "recovered_ids": sorted(recovered), "candidate_rounds": rounds}
    if not rounds:
        return {"view": "NOT_MEASURED",
                "view_basis": "acceptance record contains no ACCEPTED outcome",
                "recovered_ids": [], "candidate_rounds": {}}
    view = _VIEW_CONVERGED if recovered else _VIEW_SINGLE
    basis = (f"{len(rounds)} accepted candidate(s) with parsed rounds; "
             + (f"{len(recovered)} known recovered by the repair loop"
                if recovered else "every one is a round-0 first candidate"))
    if unparsed:
        # One proven repair already rules out a first-candidate score. Unknown
        # rounds remain unknown; they cannot erase that fact or become round 0.
        basis += f"; unresolved accepted rounds: {sorted(unparsed)}"
    return {"view": view, "view_basis": basis,
            "recovered_ids": sorted(recovered), "candidate_rounds": rounds,
            "unparsed_round_ids": sorted(unparsed)}


def samples_provenance(samples: Path) -> dict:
    """Digest every candidate RTL file in `samples/`, shape-agnostically.

    Both shapes read their candidates out of this one directory, so the set is
    the same question in both and needs no per-shape resolution. The per-file
    map is not decoration: a set digest alone can say the corpus moved and can
    never say WHICH file moved, and that is the sentence a reader needs.
    """
    files = {}
    if samples.is_dir():
        for f in sorted(samples.rglob("*")):
            if f.is_file() and f.suffix in (".v", ".sv"):
                try:
                    files[str(f.relative_to(samples))] = hashlib.sha256(
                        f.read_bytes()).hexdigest()
                except OSError:
                    continue
    joined = "\n".join(f"{k} {v}" for k, v in sorted(files.items()))
    return {"dir": "samples", "count": len(files),
            "set_sha256": hashlib.sha256(joined.encode()).hexdigest(),
            "files": files}


def previous_record_delta(prev: Optional[dict], results: list, ident: str,
                          prov: dict) -> Optional[dict]:
    """How the record about to be overwritten differs from this one.

    `samples_digest_matches` is TRISTATE and the third state is the whole point:
    ``None`` means the previous record does not name the samples it was computed
    from, so whether it describes THESE samples cannot be decided -- which is the
    state every record written before this change is in, and the state that let a
    stale corpus read as a fresh one.
    """
    if not isinstance(prev, dict):
        return None
    prev_rows = prev.get("results")
    if not isinstance(prev_rows, list):
        return None
    def _id(row):
        return str(row.get(ident) or row.get("problem")
                   or row.get("design") or "").split("/")[-1]
    before = {_id(r): str(r.get("verdict", "")) for r in prev_rows if _id(r)}
    now = {_id(r): str(r.get("verdict", "")) for r in results if _id(r)}
    moved = [{"id": k, "from": before[k], "to": now[k]}
             for k in sorted(set(before) & set(now)) if before[k] != now[k]]
    prev_prov = prev.get("scored_samples")
    matches = None
    if isinstance(prev_prov, dict) and prev_prov.get("set_sha256"):
        matches = bool(prev_prov["set_sha256"] == prov.get("set_sha256"))
    return {
        "passed_before": prev.get("passed"),
        "passed_now": sum(1 for r in results if r.get("verdict") == "PASS"),
        "total_before": prev.get("total"),
        "verdict_moved": moved,
        "only_in_previous": sorted(set(before) - set(now)),
        "only_in_this_run": sorted(set(now) - set(before)),
        "samples_digest_matches": matches,
        "provenance_undecidable": matches is None,
        "note": (
            "the record being replaced does not name the samples it was computed "
            "from, so whether it describes THESE samples cannot be decided; a "
            "moved verdict below may be a real change or a stale corpus"
            if matches is None else
            ("the previous record was computed from THIS sample set"
             if matches else
             "the previous record was computed from a DIFFERENT sample set")),
    }


def harness_verdict_forgery(sample_path, args: dict) -> Optional[dict]:
    """The forgery-gate verdict for one submitted file, or None when it is clean.

    Also None when the gate itself could not run (module absent, no pass_regex).
    That direction is deliberate and disclosed: an unavailable gate must not
    MANUFACTURE a FAIL. This gate can only ever remove a forged PASS.
    """
    if not args.get("pass_regex"):
        return None
    try:
        import harness_verdict_forgery_gate as _hvfg
    except Exception:
        return None
    res = _hvfg.gate_file(sample_path, args["pass_regex"], args.get("fail_regex"))
    if res.get("verdict") != _hvfg.FORGERY:
        return None
    return {"detail": res["reason"], "findings": res["findings"]}


# ── vibe-ic#1745 (2/2) — THREE states, never two ─────────────────────────────
#
# attempted-and-passed / attempted-and-failed / NEVER ATTEMPTED. Upstream
# reported two, and the missing one was the FAVOURABLE state: not-attempted
# silently became not-counted rather than not-passed (measured: 1 real attempt +
# 3 unattempted reported a pass rate of 50.00 over a denominator of 1 — no row,
# no warning). Same defect class as an absent baseline counted as a zero.
NEVER_ATTEMPTED_REASON = "no_sample"
ATTEMPT_STATES = ("attempted_passed", "attempted_failed",
                  "skipped_tool_gap", "never_attempted")


def attempt_state(r: dict) -> str:
    """The ONE state a result row is in. Never-attempted is tested FIRST, so a
    row that produced nothing can never be re-labelled into a state that leaves
    the denominator."""
    if r.get("reason") == NEVER_ATTEMPTED_REASON:
        return "never_attempted"
    if r.get("verdict") == "PASS":
        return "attempted_passed"
    if r.get("verdict") == "SKIP":
        return "skipped_tool_gap"
    return "attempted_failed"


def attempt_census(results, ident: str = "design") -> dict:
    """The three-state census, emitted UNCONDITIONALLY — including all-zero, so
    `never_attempted: 0` is a MEASUREMENT rather than the absence of one.

    The four buckets are disjoint and exhaustive by construction (one pure
    function of a row), so the identity below is an accounting statement about
    the emitted numbers, not a hope. `accounting_violations` lists any row that
    produced NO submission yet carries a verdict that would take it OUT of the
    denominator — the exact silent drop this restores. A caller that finds one
    must refuse to publish rather than print the flattered rate.
    """
    buckets = {k: [] for k in ATTEMPT_STATES}
    for r in results:
        buckets[attempt_state(r)].append(str(r.get(ident, "?")).split("/")[-1])
    counts = {k: len(v) for k, v in buckets.items()}
    total = len(results)
    violations = [str(r.get(ident, "?")).split("/")[-1] for r in results
                  if r.get("reason") == NEVER_ATTEMPTED_REASON
                  and r.get("verdict") in ("PASS", "SKIP")]
    return {
        "total": total,
        "attempted": total - counts["never_attempted"],
        **counts,
        "never_attempted_ids": buckets["never_attempted"],
        "identity": ("attempted_passed + attempted_failed + skipped_tool_gap + "
                     "never_attempted == total"),
        "identity_holds": sum(counts.values()) == total,
        "accounting_violations": violations,
    }


def apply_scorer_substitution_gap(results, gap_ids, ident: str,
                                  host_iverilog_version: str) -> list:
    """Flip registry-declared tool-gap FAILs to SKIP — but NEVER a row that was
    never attempted (vibe-ic#1745).

    A tool gap is a statement about the SIMULATOR's coverage of the testbench. It
    cannot be a statement about a submission that does not exist: there is nothing
    for the simulator to have failed on. Flipping a `no_sample` row did two things
    at once — it took the problem OUT of the denominator (`n_eff = n - nskip`),
    and it OVERWROTE the `reason` the never-attempted disclosure is derived from,
    so the problem also vanished from the partially-authored warning. The
    unfavourable state disappeared and the rate went up, with nothing printed.

    Returns the ids actually flipped.
    """
    flipped = []
    for r in results:
        leaf = str(r.get(ident, "")).split("/")[-1]
        if leaf not in gap_ids or r.get("verdict") == "PASS":
            continue
        if r.get("reason") == NEVER_ATTEMPTED_REASON:
            r["scorer_substitution_gap_refused"] = (
                "never attempted — a tool gap cannot excuse a submission that "
                "does not exist; stays a counted FAIL, stays in the denominator")
            continue
        r["scorer_substitution_gap"] = True
        r["original_verdict"] = r["verdict"]
        r["original_reason"] = r.get("reason", "")
        r["verdict"] = "SKIP"
        r["reason"] = (
            "scorer_substitution_gap — TB uses an SV-2012 feature "
            f"unavailable in host iverilog {host_iverilog_version}; "
            "not counted against pass rate per "
            "open-benchmark-methodology § 3")
        flipped.append(leaf)
    return flipped


def _load_bench(name: str) -> dict:
    reg = json.loads(_registry_path().read_text())
    entry = reg.get("benchmarks", {}).get(name)
    if not entry:
        raise SystemExit(f"Benchmark '{name}' not in BENCHMARK_REGISTRY.json. "
                         f"Known: {sorted(reg.get('benchmarks', {}).keys())}")
    if entry.get("shape") not in ("B", "C"):
        raise SystemExit(f"Benchmark '{name}' is Shape {entry.get('shape')} — "
                         f"this scorer handles only B + C. Use the matching scorer "
                         f"(e.g. score_cocotb_mcp.py for Shape D).")
    return entry


def _problems_list_shape_c(run: Path, dataset: Path, prompt_suffix: str) -> list[str]:
    """Return ordered list of <Prob> identifiers for Shape C from problems.list, or
    discovered from the dataset if no problems.list."""
    pl = run / "problems.list"
    if pl.is_file():
        return [l.strip() for l in pl.read_text().splitlines() if l.strip()]
    # discovery fallback: list of files matching <Prob><prompt_suffix>
    return sorted(p.name.removesuffix(prompt_suffix)
                  for p in dataset.glob(f"*{prompt_suffix}"))


def _problems_list_shape_b(run: Path, dataset: Path, prompt_filename: str) -> list[str]:
    """Return ordered list of design dirs (relative to dataset) for Shape B."""
    pl = run / "problems.list"
    if pl.is_file():
        return [l.strip() for l in pl.read_text().splitlines() if l.strip()]
    # discovery fallback
    return sorted(str(p.parent.relative_to(dataset))
                  for p in dataset.rglob(prompt_filename) if p.is_file())


# Scorer fix: resolve the candidate sample by the spec's authoritative
# module name, not just the directory leaf. Some specs declare a module name that
# differs from the dir leaf (e.g. a typo'd dir vs the spec's "Module name:" line);
# the candidate file is written under the MODULE name. Try leaf.v, then the spec's
# module name, then any single .v in samples/ that declares the TB-required top.
def _resolve_sample_b(design: str, samples: Path, dataset: Path,
                      layout: dict) -> Optional[Path]:
    leaf = design.split("/")[-1]
    cand = samples / f"{leaf}.v"
    if cand.is_file():
        return cand
    # spec "Module name:" line (RTLLM convention)
    spec = dataset / design / layout.get("prompt_filename", "design_description.txt")
    if spec.is_file():
        m = re.search(r"Module\s*name:\s*\n?\s*([A-Za-z_]\w*)",
                      spec.read_text(errors="ignore"))
        if m:
            cand2 = samples / f"{m.group(1)}.v"
            if cand2.is_file():
                return cand2
    return None


# A successful alternate compiler build does not establish functional success.
# Run the same grading protocol, preserving candidate bytes and the original
# functional comparison, and retain the native failure when it remains.
_IV13_CONTAINER = os.environ.get("VIBEIC_IVERILOG13_CONTAINER") or _pin.default_container_name()
_CONT_DESIGNS_ROOT = os.environ.get("VIBEIC_DESIGNS_CONT_ROOT", "/foss/designs")

# PORTABILITY — the designs-root resolution LADDER.
#
# The "designs root" is whatever host directory is bind-mounted into the EDA
# container; its only job is to let the container see the caller's project
# files. It is a property of the USER's machine, so there is no sane shipped
# default. An earlier release hardcoded one developer's home directory, which
# (a) silently produced container paths wrong on every other machine and (b) got
# `mkdir(parents=True)`-ed into existence, materialising a phantom workspace
# directory on a clean install.
#
# Resolution order — note that steps 1-2 cover essentially every real call, so
# the user is almost never asked anything:
#
#   1. $VIBEIC_DESIGNS_HOST_ROOT — explicit; for power users and CI.
#   2. DERIVED FROM THE CALLER'S PROJECT. Every scoring entry point is already
#      handed a `design_dir`. We ask the container which host directory it has
#      mounted that CONTAINS that project and use it; if docker can't be
#      queried, we use the project directory itself. Zero configuration, zero
#      phantom directory, and what gets used is exactly the tree the user is
#      actually working in.
#   3. Neither available (rare: no project argument AND no env) — we do NOT
#      hard-exit and we do NOT invent a path. We return a STRUCTURED
#      needs-a-human-decision status. These programs are non-interactive and
#      are driven by an AI agent, which IS the interactive layer: the program
#      reports a machine-readable state with the concrete options, and the
#      agent relays the question to the user. Prompting from here would break
#      on a non-TTY; guessing would resurrect the original defect.
#
# The ladder itself lives in `programs/_designs_root.py` and is shared: three
# analog / flatten programs used to derive the same root by searching the host
# path for a developer's design-directory NAME, which is a guess wearing the
# clothes of a measurement. Rather than give this repo a second answer to a
# question it already answers, that module OWNS the ladder and this scorer
# delegates to it. The names below stay module-level so a caller (and this
# file's regression suite) can still substitute the mount table.
_HOST_DESIGNS_ROOT_ENV = _dr.HOST_ROOT_ENV
_DESIGNS_ROOT_ERROR_CODE = _dr.ERROR_CODE
_DESIGNS_ROOT_HELP = _dr.help_text(_IV13_CONTAINER)
_warned_no_designs_root = False


def _designs_root_undecided(detail: str = "") -> dict:
    """The structured 'a human must choose' status (ladder step 3).

    Deliberately a VALUE, not an exception or an exit: the caller is an AI agent
    that can surface the choice to the user.
    """
    return _dr.unresolved_status(detail, _IV13_CONTAINER)


def _container_mounts(container: str) -> "List[tuple[Path, str]]":
    """Return resolved ``(host source, container destination)`` bind mounts.

    The destination is load-bearing.  A host root discovered from ``Source``
    cannot safely be rewritten to the historical ``/foss/designs`` default:
    users may mount the same tree at any container path.  Keep the pair intact
    so path translation follows the container's actual namespace.
    """
    return _dr.container_mounts(container)


def _container_mount_sources(container: str) -> "List[Path]":
    """Host-side sources of the container's bind mounts. [] if unknowable."""
    return [src for src, _dst in _container_mounts(container)]


def _warn_unusable_env_root(raw: str) -> None:
    global _warned_no_designs_root
    if not _warned_no_designs_root:
        _warned_no_designs_root = True
        print(f"[score_iverilog_tb] ${_HOST_DESIGNS_ROOT_ENV}={raw} is not "
              f"an existing directory — falling back to deriving the "
              f"designs root from the project being scored (nothing is "
              f"created).", file=sys.stderr)


def _host_designs_root(design_dir: "Optional[Path]" = None) -> Optional[Path]:
    """Resolve the host designs root via the ladder above. Never creates it.

    Returns None only when the caller supplied no project AND no env var is set
    — the case the caller must convert into `_designs_root_undecided()`.
    """
    return _dr.resolve_host_root(
        design_dir, _IV13_CONTAINER,
        sources=_container_mount_sources(_IV13_CONTAINER),
        warn=_warn_unusable_env_root,
    ).host_root


def _to_container(p: str, design_dir: "Optional[Path]" = None) -> str:
    root = _host_designs_root(design_dir)
    if root is None:
        return p
    # An explicitly configured destination remains authoritative for CI and
    # power users who intentionally decouple scoring from docker inspection;
    # otherwise the exact Source/Destination pair docker reports wins (longest
    # source prefix first), and only then the documented offline default.
    tr = _dr.translate(
        p, root=root, mounts=_container_mounts(_IV13_CONTAINER),
        explicit_container_root=os.environ.get("VIBEIC_DESIGNS_CONT_ROOT"),
        offline_default=_CONT_DESIGNS_ROOT)
    return tr.path if tr.ok else p


# ─── ORGANIC #643 — the timeout has to reach the SIMULATION, not the client ───
#
# Every scored simulation below is bounded the ordinary way:
#
#     _run(["vvp", binp], timeout=N)
#
# which kills its DIRECT CHILD. When `vvp` on PATH is a host binary that child IS
# the simulation and the bound is exactly right. When it is a shim —
#
#     #!/usr/bin/env bash
#     exec docker exec -w "$PWD" <container> /foss/tools/bin/vvp "$@"
#
# — the direct child is the docker CLIENT, and `docker exec` has no
# kill-on-disconnect. The client dies; the simulation inside the container runs
# to completion or forever. MEASURED on `.114`, ~4 h after the RTLLM run that
# started them had already written its RESULT: four `vvp` at 99.9 % CPU,
# ELAPSED 03:5x, parented by `containerd-shim`, their `TemporaryDirectory()`
# roots long since removed from the host.
#
# The waste is the smaller half. `sim_timeout` is a SCORED verdict, so a leak
# feeds itself: a hung TB steals a core, the next design is scored on a smaller
# machine, a design near the bound now exceeds it and is scored `sim_timeout`,
# which leaks another core. By the end of a sweep the designs scored last were
# measured under conditions the ones scored first never saw, the verdict depends
# on ordering, and a re-score is not idempotent — it starts with the previous
# run's leaks still burning.
#
# WHY NOTHING CAUGHT IT: `programs/container_exec_deadline_check.py` exists for
# precisely this defect, and its population is "an argv literal that STARTS a
# `docker exec`". These call sites say `vvp`. The containerization is in PATH,
# not in the argv, so the gate could not see them — the fix belongs at the call,
# where the routing is discoverable at run time.
#
# So: ask what `vvp` on PATH actually IS, and put the bound where the work is.

# Cache: "unresolved" | None (a real binary) | (container, remote_vvp_path).
_VVP_ROUTE = ["unresolved"]
# `docker exec` flags that CONSUME the next token — needed to find the container
# name, which is the first token that is neither a flag nor a flag's value.
_DOCKER_EXEC_VALUE_FLAGS = {"-w", "--workdir", "-u", "--user", "-e", "--env",
                            "--env-file", "--detach-keys"}


def _resolve_vvp_route(which=None):
    """(container, remote_vvp) when `vvp` on PATH routes into a container, else
    None. Reads the resolved file rather than assuming any particular harness —
    the shim is written by the benchmark host, not by this repo, so the only
    honest way to know is to look at the one actually on PATH."""
    if _VVP_ROUTE[0] != "unresolved":
        return _VVP_ROUTE[0]
    _VVP_ROUTE[0] = _vvp_route_of(which or shutil.which("vvp"))
    return _VVP_ROUTE[0]


def _vvp_route_of(path):
    """The pure half of `_resolve_vvp_route`, so it is testable without PATH."""
    if not path:
        return None
    try:
        head = Path(path).read_bytes()[:8192].decode("utf-8", "replace")
    except OSError:
        return None
    if not head.startswith("#!"):          # a real ELF binary — the bound is fine
        return None
    m = re.search(r"\bdocker\s+exec\b(.*)$", head, re.M)
    if not m:
        return None
    try:
        toks = shlex.split(m.group(1), comments=True)
    except ValueError:
        return None
    i = 0
    while i < len(toks):
        t = toks[i]
        if t in _DOCKER_EXEC_VALUE_FLAGS:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        container = t
        remote = toks[i + 1] if i + 1 < len(toks) else "vvp"
        if remote.startswith("-") or remote.startswith("$"):
            remote = "vvp"
        return (container, remote)
    return None


_CONTAINER_HAS_TIMEOUT = {}


def _container_has_timeout(container: str) -> bool:
    """Whether GNU `timeout` exists in the container. Probed once per container;
    a container without it still runs, just unbounded — the same behaviour as
    before this fix, never worse."""
    if container not in _CONTAINER_HAS_TIMEOUT:
        try:
            ok = _run(_ce.docker_exec_argv(container, "timeout", "--version"),
                                capture_output=True, timeout=30).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        _CONTAINER_HAS_TIMEOUT[container] = ok
    return _CONTAINER_HAS_TIMEOUT[container]


def _bounded_vvp(binp, *, timeout, cwd, route=None):
    """`vvp binp`, bounded where the SIMULATION lives.

    Raises `subprocess.TimeoutExpired` on either route, so every call site's
    existing `except subprocess.TimeoutExpired` keeps its meaning unchanged —
    the container rung reports its deadline through rc 124/137 (GNU `timeout`,
    137 when it had to escalate to KILL), translated back here.

    `timeout --kill-after=5` puts the simulation in its own process group and
    signals the GROUP, so a tool that spawns children is torn down whole; it
    fires 5 s BEFORE the host bound, so the container side is already dead when
    the host would have given up. Same shape `_docker_watchdog.
    wrap_with_container_timeout` uses for every other supervised tool.

    NO SHELL, deliberately — not even the `bash -lc` that wrapper needs. The
    container's login profile PRINTS (`[INFO] Final PATH variable: …`), and this
    call's stdout is the exact text `pass_regex`/`fail_regex` are matched
    against; a banner in there is a scoring hazard, not a cosmetic one. The
    remote path comes out of the shim already absolute, so no profile is needed
    to resolve it — and running the tool directly is also what the shim itself
    does."""
    route = _resolve_vvp_route() if route is None else route
    if route is None:
        return _run(["vvp", str(binp)], capture_output=True, text=True,
                              timeout=timeout, cwd=cwd)
    container, remote = route
    argv = _ce.docker_exec_argv(container, opts=("-w", str(cwd)))
    if _container_has_timeout(container):
        argv += ["timeout", "--kill-after=5", str(max(1, int(timeout) - 5))]
    argv += [remote, str(binp)]
    r = _run(argv, capture_output=True, text=True, timeout=timeout)
    if r.returncode in (124, 137):
        raise subprocess.TimeoutExpired(cmd=["vvp", str(binp)], timeout=timeout)
    return r


# Fork-rung vvp wall-clock cap (seconds). Module-level so tests can shrink it.
_FORK_VVP_TIMEOUT = 120
# Sentinel returned when the fork BUILD succeeded but the simulation hit the
# wall-clock cap. MUST stay distinct from any vvp output: a SIGTERM'd vvp still
# executes `final` blocks, and a hung VerilogEval TB then prints
# "Mismatches: 0 in 0 samples" — which MATCHES the pass regex. Returning the
# raw output would convert a hang into a false PASS (Step-2.7 reproduced
# finding), so the call site must see the timeout, not the output.
FORK_SIM_TIMEOUT = "__FORK_SIM_TIMEOUT__"


class _ForkOutput(str):
    def __new__(cls, output, compile_log, compile_options=None):
        result = super().__new__(cls, output)
        result.compile_log = compile_log
        result.compile_options = compile_options
        return result


def _fork_iverilog_compile_run(sources, top: str, preserve=(), compile_options=None):
    """Compile exact source bytes with fork Icarus; retain native tool streams."""
    container = _IV13_CONTAINER
    scratch = tempfile.TemporaryDirectory(prefix="vibeic_forkiv_")
    context = Path(sources[0]).parent if sources else None
    tagdir = _to_container(scratch.name, context)
    built = False
    try:
        if _run(_ce.docker_exec_argv(container, "mkdir", "-p", tagdir),
                capture_output=True, timeout=60).returncode != 0:
            return None
        staged = []
        for i, source in enumerate(sources):
            destination_dir = f"{tagdir}/{i}"
            if _run(_ce.docker_exec_argv(container, "mkdir", "-p", destination_dir),
                    capture_output=True, timeout=60).returncode != 0:
                return None
            destination = f"{destination_dir}/{Path(source).name}"
            if _run(["docker", "cp", str(source), f"{container}:{destination}"],
                    capture_output=True, timeout=60).returncode != 0:
                return None
            staged.append(destination)
        compile_result = None
        choices = [compile_options] if compile_options is not None else [["-g2012", "-s", top], ["-g2012"]]
        for selected_options in choices:
            command = _ce.docker_exec_argv(
                container, "iverilog", *selected_options, "-o", tagdir + "/bin", *staged)
            compile_result = _run(command, capture_output=True, text=True, timeout=120)
            if compile_result.returncode == 0:
                break
        if compile_result.returncode != 0:
            return None
        built = True
        command = _ce.docker_exec_argv(
            container, "timeout", "--kill-after=5", str(_FORK_VVP_TIMEOUT),
            "vvp", tagdir + "/bin", opts=("-w", tagdir))
        runtime = _run(command, capture_output=True, text=True,
                       timeout=_FORK_VVP_TIMEOUT + 30)
        if runtime.returncode in (124, 137):
            return FORK_SIM_TIMEOUT
        return _ForkOutput(runtime.stdout + runtime.stderr,
                           compile_result.stdout + compile_result.stderr, selected_options)
    except subprocess.TimeoutExpired:
        return FORK_SIM_TIMEOUT if built else None
    except OSError:
        return None
    finally:
        try:
            _run(_ce.docker_exec_argv(container, "rm", "-rf", tagdir),
                 capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass
        scratch.cleanup()



def _iverilog_toolgap_signature(text: str) -> bool:
    """True when a host-iverilog compile failure looks like an SV-2012 tool-gap the
    forked iverilog 14 may handle (enum cast / stricter elaboration), NOT a plain
    RTL syntax error. Keeps the fork escalation from masking a real candidate bug."""
    low = text.lower()
    return ("sorry:" in low or "internal error" in low
            or "unable to bind" in low
            or "i don't know how to elaborate" in low)


def _tb_side_verilog_dialect_error(log: str, tb: Path, sources) -> bool:
    """Whether a failed SV-mode compile is narrowly retryable as Verilog-2005.

    Some legacy benchmark testbenches are ``.v`` files written for Verilog but
    contain an identifier that became reserved in SystemVerilog (for example an
    instance named ``checker``).  Compiling those files with ``-g2012`` changes
    the language they were authored in and can reject both the candidate and the
    untouched golden.  A retry is safe only when every source is ``.v`` and the
    syntax diagnostic is attributed to the benchmark-owned testbench itself.

    Candidate-attributed syntax errors and any real SystemVerilog source remain
    failures; this must never become a general "try an older parser" escape.
    """
    if not sources or any(Path(s).suffix.lower() != ".v" for s in sources):
        return False
    low = (log or "").lower()
    if "syntax error" not in low:
        return False
    diagnostic_paths = []
    for line in (log or "").splitlines():
        m = re.match(r"^(.+?\.(?:v|sv|vh)):\d+(?::\d+)?:", line.strip(), re.I)
        if m:
            diagnostic_paths.append(m.group(1))
    if not diagnostic_paths:
        return False
    try:
        tb_resolved = tb.resolve()
        return all(Path(p).resolve() == tb_resolved for p in diagnostic_paths)
    except OSError:
        return all(Path(p).name == tb.name for p in diagnostic_paths)


def _compile_with_tb_dialect(sources, tb: Path, binp: str,
                             top: "Optional[str]" = None):
    """Compile in SV-2012, with one narrow benchmark-TB Verilog-2005 retry.

    Returns ``(CompletedProcess, dialect)``.  This helper decides compilation
    only; callers still run the official simulation and require its pass marker,
    so a successful fallback compile cannot turn functional garbage into PASS.
    """
    sources = [str(s) for s in sources]

    def _cmd(dialect: str):
        cmd = ["iverilog", f"-{dialect}"]
        if top:
            cmd += ["-s", top]
        return cmd + ["-o", binp] + sources

    c = _run(_cmd("g2012"), capture_output=True, text=True, timeout=120)
    if c.returncode == 0 or not _tb_side_verilog_dialect_error(
            c.stdout + c.stderr, tb, sources):
        return c, "g2012"
    try:
        Path(binp).unlink()
    except OSError:
        pass
    return (_run(_cmd("g2005"), capture_output=True, text=True,
                           timeout=120), "g2005")


def _build_zero_stub(sample_text: str, top: Optional[str] = None) -> Optional[str]:
    """Build a constant-zero negative control from a supported ANSI header.

    Preserve the parameter block verbatim (including defaults and expressions)
    and every port declaration. Unsupported syntax is inconclusive, not a
    partially driven negative control. Native compilation still validates the
    generated header and elaboration.
    """
    # Tokenize comments and strings before inspecting punctuation: parentheses
    # and commas in a quoted default or a comment do not delimit a header.
    lex = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\$[A-Za-z_][A-Za-z0-9_$]*|[A-Za-z_][A-Za-z0-9_$]*|[^\s]')
    source = lex.sub(lambda m: " " * len(m.group()) if m.group().startswith(
        ("//", "/*")) else m.group(), sample_text)
    tokens = list(lex.finditer(source))
    values = [t.group() for t in tokens]
    # Source text alone cannot determine the active declaration when macros or
    # compiler directives participate. Even a directive after the header can
    # affect preprocessing of the companion testbench. Do not turn an inactive
    # or unexpanded interface into an apparently discriminating zero control.
    # The lexer leaves quoted backticks atomic and removes comments first.
    if "`" in values:
        return None
    # Only value-query/conversion system functions on local expressions are
    # supported. Termination, logging, file IO, random state and VPI services
    # are not output-port behavior. Removing any such operation can turn an
    # unconditional TB into an apparently discriminating one.
    pure_system_functions = {
        "$bits", "$clog2", "$signed", "$unsigned", "$size", "$dimensions",
        "$unpacked_dimensions", "$left", "$right", "$low", "$high",
        "$increment", "$countbits", "$countones", "$onehot", "$onehot0",
        "$isunknown"
    }
    if (any(v.startswith("$") and v not in pure_system_functions for v in values)
            or any((a, b) == (":", ":") for a, b in zip(values, values[1:]))):
        return None
    name_re = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
    pairs = {"(": ")", "[": "]", "{": "}"}

    def closing(i):
        stack = []
        for j in range(i, len(values)):
            v = values[j]
            if v in pairs:
                stack.append(pairs[v])
            elif v in pairs.values():
                if not stack or stack.pop() != v:
                    return None
                if not stack:
                    return j
        return None

    # Removing helper instances can change the set of elaborated roots.
    # Until the control can preserve that hierarchy, only a single module
    # matching the declared DUT identity is a supported negative control.
    # The complete compilation unit must be exactly one ordinary module,
    # not merely contain one occurrence of the keyword "module". For example
    # a macromodule, program or package beside it would otherwise be silently
    # discarded, potentially changing auto-elaborated roots or TB context.
    # Leading/trailing comments and whitespace were already tokenized away.
    if (not values or values[0] != "module" or values.count("module") != 1
            or values.count("endmodule") != 1 or "\\" in values):
        return None
    module_end = values.index("endmodule")
    i = 1
    if i >= len(values) or not name_re.fullmatch(values[i]):
        return None
    name = values[i]
    if values[module_end + 1:] not in ([], [":", name]):
        return None
    if top is not None and name != top:
        return None
    i += 1
    params = ""
    if i < len(values) and values[i] == "#":
        start = i
        i += 1
        if i >= len(values) or values[i] != "(":
            return None
        end = closing(i)
        if end is None:
            return None
        params = " " + source[tokens[start].start():tokens[end].end()]
        i = end + 1
    if i >= len(values) or values[i] != "(":
        return None
    end = closing(i)
    if end is None or end + 1 >= len(values) or values[end + 1] != ";":
        return None

    # A body parameter can be overridden by the testbench and is part
    # of the interface even when it is not used in a port width.
    body = values[end + 2:module_end]
    if end >= module_end or any(v in body for v in (
            "parameter", "bind", "defparam", "macromodule", "interface",
            "program", "package", "checker", "primitive", "config", ".",
            # Simulator effects, external scope access, and constructs whose
            # semantics this small supported subset cannot establish.
            "import", "export", "extern", "context", "event", "assert",
            "assume", "cover", "restrict", "expect", "force", "release",
            "alias", "final", "clocking", "global", "randcase", "randsequence",
            "fork", "join", "join_any", "join_none", "disable", "wait_order",
            "specify", "endspecify", "function", "task", "#")):
        return None
    if any((a, b) in {(":", ":"), ("-", ">")}
           or ((a, b) == ("(", "*") and (j == 0 or body[j-1] != "@"))
           for j, (a, b) in enumerate(zip(body, body[1:]))):
        return None
    # An instance of a definition supplied by the companion compilation unit
    # can change native auto-top selection even when this source contains only
    # one module. Parameterized instances and possible unqualified instances
    # (including arrays) are inconclusive. Known declaration/control words
    # may occur before a parenthesis or packed declaration without being a
    # module instance.
    declaration_or_control = {
        "wire", "reg", "logic", "bit", "tri", "integer", "int", "byte",
        "shortint", "longint", "time", "signed", "unsigned", "localparam",
        "function", "task", "automatic", "static", "input", "output", "inout",
        "else", "if", "for", "while", "repeat", "case", "casex", "casez",
        "always", "always_comb", "always_ff", "always_latch", "initial",
        "begin", "end", "assign", "return", "generate", "endgenerate"
    }
    # A bare call can resolve upward (including a task declared in the
    # companion TB), even without hierarchical punctuation. No arbitrary
    # callable body is supported; pure system queries above remain eligible.
    for j, (a, b) in enumerate(zip(body, body[1:])):
        if name_re.fullmatch(a) and b == "(" and a not in declaration_or_control:
            return None
        if (name_re.fullmatch(a) and b == ";" and j > 0
                and body[j-1] in {";", "begin", "end", "else", ")", ":",
                                  "forever", "initial", "always", "always_comb",
                                  "always_ff", "always_latch", "generate"}):
            return None
    for j in range(len(body)-2):
        a, b, c = body[j:j+3]
        if a == "#" and b == "(":
            return None
        if (name_re.fullmatch(a) and name_re.fullmatch(b)
                and c in ("(", "[") and a not in declaration_or_control
                and b not in declaration_or_control):
            return None

    # Split only at top-level commas. The direction/type of a bare following
    # identifier is inherited from the preceding ANSI declaration.
    declarations = []
    start = j = i + 1
    while j <= end:
        if j == end or values[j] == ",":
            if start == j:
                return None
            declarations.append((start, j))
            start = j + 1
        elif values[j] in pairs:
            k = closing(j)
            if k is None or k >= end:
                return None
            j = k
        j += 1

    direction = None
    outs, ports, seen, inputs = [], [], set(), set()
    port_types = {"wire", "reg", "logic", "bit", "tri", "integer", "int",
                  "byte", "shortint", "longint", "time", "signed", "unsigned"}
    for start, stop in declarations:
        part = values[start:stop]
        if part[0] in {"input", "output", "inout"}:
            direction = part[0]
            k = start + 1
            # Recognize ordinary packed ANSI declarations. Reject e.g. an
            # interface, default-driven port or unpacked array instead of
            # guessing a name or accidentally leaving an output undriven.
            while k < stop - 1:
                if values[k] in port_types:
                    k += 1
                elif values[k] == "[":
                    e = closing(k)
                    if e is None or e >= stop - 1:
                        return None
                    k = e + 1
                else:
                    return None
        else:
            k = start
        if (direction is None or direction == "inout" or k != stop - 1
                or not name_re.fullmatch(values[k])):
            return None
        port = values[k]
        if port in port_types or port in {"input", "output", "inout"} or port in seen:
            return None
        seen.add(port)
        raw = source[tokens[start].start():tokens[stop - 1].end()]
        if direction == "input":
            inputs.add(port)
        if direction == "output":
            outs.append(port)
            raw = re.sub(r"^output\s+reg\b", "output", raw)
        ports.append(raw)
    if not outs:
        return None
    # An input driven by the DUT can be coerced to an inout by native
    # elaboration. Establish the roots of all write targets, rather than
    # searching for input names followed by a particular assignment spelling.
    # This is intentionally a conservative subset, not a Verilog parser:
    # unknown declarations, scope and lvalue forms cannot qualify a control.
    brackets = {}
    stack = []
    for j, token in enumerate(body):
        if token in pairs:
            stack.append(j)
        elif token in pairs.values():
            if not stack or pairs[body[stack[-1]]] != token:
                return None
            opening = stack.pop()
            brackets[opening] = j
            brackets[j] = opening
    if stack:
        return None

    local_types = port_types | {"genvar"}
    unsupported_declarations = {
        "supply0", "supply1", "tri0", "tri1", "trireg", "triand", "trior",
        "wand", "wor", "uwire", "interconnect", "input", "output", "inout",
        "ref", "deassign", "typedef", "nettype", "struct", "union", "enum"
    }
    if any(token in unsupported_declarations for token in body):
        return None

    # Admit only explicit, unambiguous module-scope local declarations.
    # An identifier declared only within a block cannot justify a write
    # elsewhere: it might resolve into a different elaborated scope.
    writable = set(outs)
    initializer_operators = set()
    scope_depth = 0
    j = 0
    while j < len(body):
        token = body[j]
        if token in {"begin", "generate", "case", "casex", "casez", "fork"}:
            scope_depth += 1
        elif token in {"end", "endgenerate", "endcase", "join"}:
            scope_depth -= 1
        if token in pairs:
            j = brackets[j] + 1
            continue
        if (scope_depth == 0 and token in (local_types | {"localparam"})
                and (j == 0 or body[j-1] in {";", "end", "endgenerate"})):
            constant = token == "localparam"
            k = j + int(constant)
            while k < len(body) and (body[k] in local_types or body[k] == "["):
                k = brackets[k] + 1 if body[k] == "[" else k + 1
            while k < len(body):
                local_name = body[k]
                if not name_re.fullmatch(local_name) or local_name in seen:
                    return None
                if not constant:
                    writable.add(local_name)
                k += 1
                while k < len(body) and body[k] == "[":
                    k = brackets[k] + 1
                if k < len(body) and body[k] == "=":
                    initializer_operators.add(k)
                    k += 1
                    while k < len(body) and body[k] not in {",", ";"}:
                        k = brackets[k] + 1 if body[k] in pairs else k + 1
                if k >= len(body) or body[k] not in {",", ";"}:
                    return None
                if body[k] == ";":
                    break
                k += 1
            if k >= len(body):
                return None
        j += 1

    def target_back(stop):
        """Parse a complete select/concatenation lvalue right-to-left."""
        if stop <= 0:
            return None
        k = stop - 1
        if body[k] == "}":
            opening = brackets[k]
            cursor = k
            while True:
                cursor = target_back(cursor)
                if cursor is None or cursor <= opening:
                    return None
                if cursor == opening + 1:
                    return opening
                if body[cursor - 1] != ",":
                    return None
                cursor -= 1
        while k >= 0 and body[k] == "]":
            k = brackets[k] - 1
        if k >= 0 and body[k] in writable and body[k] not in inputs:
            return k
        return None

    def target_forward(start):
        if start >= len(body) or body[start] not in writable or body[start] in inputs:
            return None
        k = start + 1
        while k < len(body) and body[k] == "[":
            k = brackets[k] + 1
        return k

    # '=' identifies assignment or a declaration initializer, except
    # equality/comparison operators. For '<=' inside parenthesized expressions
    # (not a for header) or an already established RHS, it is relational.
    # Assignment expressions and increment/decrement within expressions are
    # still checked independently. Uncertain writes always abstain.
    parens = []
    rhs = False
    for j, token in enumerate(body):
        if token == "(":
            parens.append(j)
        elif token == ")":
            if parens:
                opening = parens.pop()
                if opening and body[opening-1] in {"if", "for", "while", "repeat", "case", "casex", "casez", "@"}:
                    rhs = False
        elif token in {";", "begin", "end", "else"}:
            rhs = False
        if token == "=":
            if j in initializer_operators:
                rhs = True
                continue
            prev = body[j-1] if j else ""
            following = body[j+1] if j+1 < len(body) else ""
            if prev in {"=", "!", ">"} or following == "=":
                # A right-shift compound assignment is not a comparison.
                if not (prev == ">" and j >= 2 and body[j-2] == ">"):
                    continue
            if prev == "<" and not (j >= 2 and body[j-2] == "<"):
                if rhs or any(p == 0 or body[p-1] != "for" for p in parens):
                    continue
            stop = j
            if prev in {"<", ">", "+", "-", "*", "/", "%", "&", "|", "^"}:
                stop -= 1
                if prev in {"<", ">"}:
                    while stop and body[stop-1] == prev:
                        stop -= 1
            if target_back(stop) is None:
                return None
            rhs = True
        if token in {"+", "-"} and j+1 < len(body) and body[j+1] == token:
            # A prefix follows a delimiter/operator; a postfix follows its
            # target. Never accept an unknown target on either side.
            previous = body[j-1] if j else ""
            if previous in writable or previous in inputs or previous in {"]", "}"}:
                if target_back(j) is None:
                    return None
            elif target_forward(j+2) is None:
                return None
    drives = "\n".join(f"    assign {o} = 0;" for o in outs)
    return f"module {name}{params} ({', '.join(ports)});\n{drives}\nendmodule\n"


def _control_marker_result(output: str, returncode: int, pass_re, fail_re,
                           simulator: str) -> Optional[bool]:
    """Read the existing marker protocol, or None if not measured.

    A fail marker vetoes a pass on clean completion, and clean completion
    without the pass marker remains rejection under the existing protocol. Nonzero
    exit is inconclusive except an explicit native rejection: the configured
    fail marker must occur in a simulator fatal diagnostic, or Icarus may
    use its documented $finish_and_return(code) without a fatal diagnostic.
    Ordinary exit codes 1–123 may be explicit Icarus rejection; the
    timeout/wrapper and signal ranges remain inconclusive.
    """
    if "TIMEOUT" in output:
        return None
    positive = bool(pass_re.search(output))
    negative = bool(fail_re and fail_re.search(output))
    fatal_lines = [line for line in output.splitlines()
                   if line.startswith("FATAL: ") or
                   re.match(r"^\[[^\]]+\] %Fatal: ", line)]
    if returncode == 0:
        if fatal_lines:
            return False if negative and all(fail_re.search(line) for line in fatal_lines) else None
        if negative:
            return False
        if positive:
            return True
        return False
    ordinary_exit = ((simulator == "iverilog" and 1 <= returncode <= 123)
                     or (simulator == "verilator" and returncode == 1))
    if ordinary_exit and negative and not positive:
        if fatal_lines:
            return False if all(fail_re.search(line) for line in fatal_lines) else None
        if simulator == "iverilog":
            return False
    return None


def _snapshot_verilator_inputs(tb: Path, design_dir: Path, excluded=()):
    """Freeze bounded non-RTL assets and the explicit testbench, or abstain."""
    try:
        if design_dir.is_symlink() or not design_dir.is_dir() or tb.is_symlink():
            return None
        rel = tb.resolve().relative_to(design_dir.resolve())
        files = {}
        excluded = {p.resolve() for p in excluded}
        if tb.resolve() in excluded:
            return None
        total = 0
        for path in sorted(design_dir.rglob("*")):
            if path.is_symlink():
                return None
            if path.is_dir():
                continue
            # Only the explicit arm may provide RTL. Verilator can implicitly
            # discover same-named module files from its current directory.
            if path.resolve() in excluded or (path.resolve() != tb.resolve() and
                    path.suffix.lower() in {".v", ".sv", ".vh", ".svh"}):
                continue
            if not path.is_file() or len(files) >= 256:
                return None
            size = path.stat().st_size
            if size > 64 * 1024 * 1024 - total:
                return None
            before = path.stat()
            data = path.read_bytes()
            after = path.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                return None
            if len(data) != size:
                return None
            files[path.relative_to(design_dir).as_posix()] = data
            total += len(data)
        if rel.as_posix() not in files or "__vibeic_control_dut.v" in files:
            return None
        return rel.as_posix(), files
    except (OSError, ValueError):
        return None


def _closed_verilator_context(data: bytes, files: dict, reads=None) -> bool:
    """Admit local static file reads only; unknown effects are not equivalent."""
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return False
    lex = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\$[A-Za-z_][A-Za-z0-9_$]*|`[A-Za-z_][A-Za-z0-9_$]*|[A-Za-z_][A-Za-z0-9_$]*|[^\s]')
    tokens = [m.group() for m in lex.finditer(text) if not m.group().startswith(("//", "/*"))]
    safe = {"$display", "$displayb", "$displayh", "$displayo", "$write", "$writeb", "$writeh", "$writeo", "$strobe", "$monitor", "$finish", "$stop", "$fatal", "$error", "$warning", "$info", "$time", "$stime", "$realtime", "$timeformat", "$printtimescale", "$bits", "$clog2", "$signed", "$unsigned", "$size", "$dimensions", "$unpacked_dimensions", "$left", "$right", "$low", "$high", "$increment", "$countbits", "$countones", "$onehot", "$onehot0", "$isunknown", "$readmemh", "$readmemb"}
    directives = {"`timescale", "`default_nettype", "`__LINE__"}
    # __FILE__ may be canonicalized by the simulator; relative argv alone
    # does not prove identical observed physical path across isolated arms.
    for i, token in enumerate(tokens):
        if token.startswith("`") and token not in directives:
            return False
        if token.startswith("$") and token not in safe:
            return False
        if token in {"$readmemh", "$readmemb"}:
            if i+2 >= len(tokens) or tokens[i+1] != "(" or not re.fullmatch(r'"[A-Za-z0-9_. /-]+"', tokens[i+2]):
                return False
            name = tokens[i+2][1:-1]
            if name.startswith("/") or ".." in Path(name).parts or Path(name).as_posix() not in files:
                return False
            if i+3 >= len(tokens) or tokens[i+3] != ",":
                return False  # no dynamically concatenated filename
            if Path(name).suffix.lower() in {".v", ".sv", ".vh", ".svh"}:
                return False  # no incidental RTL admission through a data path
            if reads is not None:
                reads.add(Path(name).as_posix())
        if token in {"import", "export"} and i+1 < len(tokens) and tokens[i+1].startswith('"DPI'):
            return False
    return True


def _prepare_verilator_snapshot(snapshot, arms):
    """Stage only the TB and the union of proven literal local data reads."""
    if snapshot is None:
        return None
    tb_rel, files = snapshot
    reads = set()
    if any(not _closed_verilator_context(data, files, reads)
           for data in (files[tb_rel], *arms)):
        return None
    return tb_rel, {name: files[name] for name in sorted(reads | {tb_rel})}


def _declares_verilator_dut(data, name):
    """A submitted arm must itself declare the intended module, not borrow it."""
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return False
    lex = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|[A-Za-z_][A-Za-z0-9_$]*|[^\s]')
    tokens = [m.group() for m in lex.finditer(text) if not m.group().startswith(("//", "/*"))]
    return any(a == "module" and b == name for a, b in zip(tokens, tokens[1:]))


def _verilator_run_text(text, design: str, tb: Path, design_dir: Path,
                        pass_re, fail_re, tag: str, snapshot=None):
    """Run exact RTL bytes in a fresh equivalent input tree under Verilator."""
    root = _host_designs_root(design_dir)
    if root is None:
        global _warned_no_designs_root
        if not _warned_no_designs_root:
            _warned_no_designs_root = True
            print(f"[score_iverilog_tb] {_DESIGNS_ROOT_HELP}", file=sys.stderr)
        return (False, None)
    data = text.encode("utf-8") if isinstance(text, str) else text
    if not isinstance(data, bytes):
        return False, None
    if snapshot is None:
        snapshot = _prepare_verilator_snapshot(_snapshot_verilator_inputs(tb, design_dir), (data,))
    if snapshot is None:
        return False, None
    tb_rel, files = snapshot
    if not _closed_verilator_context(data, files) or not _closed_verilator_context(files[tb_rel], files):
        return False, None
    if any(rel != tb_rel and Path(rel).suffix.lower() in {".v", ".sv", ".vh", ".svh"} for rel in files):
        return False, None
    scratch = tempfile.TemporaryDirectory(prefix="vibeic_verilator_")
    stage_dir = Path(scratch.name)
    container_stage = _to_container(scratch.name, design_dir) + "_container"
    work = stage_dir / "run"
    name = "__vibeic_control_dut.v"  # same basename for every arm, independent of tag
    try:
        work.mkdir()
        for rel, contents in files.items():
            p = work / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(contents)
        (work / name).write_bytes(data)
        cw = container_stage + "/run"
        if _run(_ce.docker_exec_argv(_IV13_CONTAINER, "mkdir", "-p", cw),
                          capture_output=True, timeout=60).returncode != 0:
            return (False, None)
        if _run(["docker", "cp", str(work) + "/.", f"{_IV13_CONTAINER}:{cw}"],
                          capture_output=True, timeout=60).returncode != 0:
            return (False, None)
        mdir = f"{container_stage}/obj"
        cmd = (f"export PATH=/foss/tools/bin:$PATH && cd {shlex.quote(cw)} && "
               f"verilator --binary --timing -Wno-fatal -Wno-WIDTH -Wno-CASEINCOMPLETE "
               f"-Mdir {shlex.quote(mdir)} -o native_sim {shlex.quote('./' + name)} {shlex.quote('./' + tb_rel)} 2>&1 && echo __VBUILT__ && "
               f"timeout 90 {shlex.quote(mdir + '/native_sim')} 2>&1")
        r = _run(_ce.docker_exec_argv(_IV13_CONTAINER, "bash", "-lc", cmd),
                           capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        if "__VBUILT__" not in out:
            return (False, None)
        return (True, _control_marker_result(
            out.split("__VBUILT__", 1)[1], r.returncode, pass_re, fail_re, "verilator"))
    except Exception:
        return (False, None)
    finally:
        try:
            _run(_ce.docker_exec_argv(
                _IV13_CONTAINER, "rm", "-rf", container_stage),
                capture_output=True, timeout=30)
        except Exception:
            pass
        finally:
            scratch.cleanup()


def _tb_is_non_discriminating(sample_text: str, tb: Path, design_dir: Path,
                              pass_re, fail_re=None, dialect="g2012",
                              top=None, simulator="iverilog", cwd=None) -> Optional[bool]:
    """Honesty audit: a benchmark TB is non-discriminating if a deliberately-WRONG
    design (all outputs tied to constant 0) ALSO prints the pass marker — meaning
    the TB's check is unconditional or one-sided and cannot actually verify
    correctness (e.g. a commented-out $finish, or `error` only set on a one-sided
    condition). Such a PASS is not a meaningful functional result. Returns True if
    non-discriminating, False if the stub is correctly rejected (TB discriminates),
    or None if the stub can't be built/run (inconclusive — not a measured discrimination).
    NOT chip-specific: keys on the constant-0 stub passing, never on a design name."""
    stub = _build_zero_stub(sample_text, top)
    if stub is None:
        return None
    if simulator == "verilator":
        if cwd is not None and Path(cwd) != design_dir:
            return None
        built, result = _verilator_run_text(
            stub, design_dir.name, tb, design_dir, pass_re, fail_re, "zstub")
        return result if built else None
    if simulator != "iverilog":
        return None
    with tempfile.TemporaryDirectory() as td:
        sp = Path(td) / "zstub.v"
        sp.write_text(stub)
        binp = os.path.join(td, "zb")
        try:
            c = _run(["iverilog", f"-{dialect}", "-o", binp, str(sp), str(tb)],
                     capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            # #1437 — an ABSENT iverilog raised before returning, so this probe
            # crashed the scorer instead of reaching the "inconclusive" outcome
            # its own contract declares. No compiler ran, so nothing was learned
            # about whether the TB discriminates: None, and the design stays
            # counted (never silently excluded from the denominator).
            return None
        clow = (c.stdout + c.stderr).lower()
        if "sorry:" in clow or "internal error" in clow or "i don't know how to elaborate" in clow:
            return None
        if c.returncode != 0 or not os.path.exists(binp):
            return None
        try:
            r = _bounded_vvp(binp, timeout=120, cwd=str(cwd if cwd is not None else design_dir))
        except (OSError, subprocess.TimeoutExpired):
            return None  # stub hangs the TB ⇒ TB depends on outputs ⇒ inconclusive→leave counted
        return _control_marker_result(r.stdout + r.stderr, r.returncode, pass_re, fail_re, "iverilog")


def _verilator_compile_run(design: str, sample_c: str, tb: Path, design_dir: Path,
                           pass_re, fail_re) -> Optional[dict]:
    """Escalation rung for SV-2012 TB tool-gaps iverilog can't elaborate. Build +
    run under container Verilator 5.x (`--binary --timing`, auto-inferred top so a
    TB module named `<x>_tb` works). Returns a verdict dict, or None if the
    container/Verilator is unavailable. A Verilator BUILD failure (the TB exceeds
    even Verilator) → SKIP (genuine tool-gap, excluded from the denominator); a
    successful build with no pass marker → real functional FAIL."""
    # Ladder step 2: derive the root from the project we were handed.
    root = _host_designs_root(design_dir)
    if root is None:
        # Ladder step 3 — hand the caller a STRUCTURED decision request rather
        # than exiting or inventing (and creating) a workspace directory.
        return _designs_root_undecided(
            "cannot resolve a designs root for this run.")
    scratch = tempfile.TemporaryDirectory(prefix="vibeic_verilator_")
    container_stage = _to_container(scratch.name, design_dir) + "_container"
    try:
        if _run(_ce.docker_exec_argv(_IV13_CONTAINER, "mkdir", "-p", container_stage),
                          capture_output=True, timeout=60).returncode != 0:
            return None
        sample_c = Path(sample_c)
        cs = _to_container(str(sample_c.resolve()), design_dir)
        if str(root) not in str(sample_c.resolve()):
            cs = f"{container_stage}/sample.v"
            if _run(["docker", "cp", str(sample_c), f"{_IV13_CONTAINER}:{cs}"],
                              capture_output=True, timeout=60).returncode != 0:
                return None
        # Resolve to ABSOLUTE host paths first — the dataset/run args are often
        # relative (e.g. _extbench/RTLLM/...), and _to_container only rewrites the
        # absolute designs-root prefix. A relative `cd` would fail inside the
        # container (different default cwd) → spurious build failure → false SKIP.
        cd = _to_container(str(Path(design_dir).resolve()), design_dir)
        ctb = _to_container(str(Path(tb).resolve()), design_dir)
        mdir = f"{container_stage}/obj"
        cmd = (f"export PATH=/foss/tools/bin:$PATH && cd {shlex.quote(cd)} && "
               f"verilator --binary --timing -Wno-fatal -Wno-WIDTH -Wno-CASEINCOMPLETE "
               f"-Mdir {shlex.quote(mdir)} -o native_sim {shlex.quote(cs)} {shlex.quote(ctb)} 2>&1 && echo __VBUILT__ && "
               f"timeout 90 {shlex.quote(mdir + '/native_sim')} 2>&1")
        r = _run(_ce.docker_exec_argv(_IV13_CONTAINER, "bash", "-lc", cmd),
                           capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        if "__VBUILT__" not in out:
            # Even Verilator cannot elaborate the TB → hard simulator tool-gap.
            return {"verdict": "SKIP",
                    "reason": "tool_gap_sv2012 (iverilog + verilator)"}
        run_out = out.split("__VBUILT__", 1)[1]
        if r.returncode in (124, 137) or "TIMEOUT" in run_out:
            clean_timeout = r.returncode == 0 and not re.search(
                r"(?m)^\[[^\]]+\] %Fatal: ", run_out)
            return {"verdict": "FAIL", "reason": "sim_timeout",
                    "_timeout_output": run_out if clean_timeout else ""}
        marker = _control_marker_result(run_out, r.returncode, pass_re, fail_re, "verilator")
        if marker is None:
            return {"verdict": "FAIL", "reason": "runtime_inconclusive",
                    "measurement_status": "NOT_MEASURED", "tool": "verilator"}
        if marker is True:
            # PASS per the benchmark's own marker. The discriminating-TB audit
            # (centralized in main(), gated by scorer_args.verify_discriminating)
            # then flags it non_discriminating_tb if a constant-0 stub also passes.
            return {"verdict": "PASS", "reason": "recovered_via_verilator", "tool": "verilator"}
        return {"verdict": "FAIL",
                "reason": "functional_mismatch (verilator, no valid pass marker)"}
    except Exception:
        return None
    finally:
        try:
            _run(_ce.docker_exec_argv(
                _IV13_CONTAINER, "rm", "-rf", container_stage),
                capture_output=True, timeout=30)
        except Exception:
            pass
        finally:
            scratch.cleanup()


_HARNESS_TIMEOUT_LABEL = "PASS (harness timeout: the reference also times out)"


def _zero_mismatch_samples(output):
    summaries = []
    for pattern in (r"\bMismatches:\s*(\d+)\s+in\s+(\d+)\s+samples\b",
                    r"\b(\d+)\s*/\s*(\d+)\s+failures\b"):
        summaries.extend((int(match[1]), int(match[2]))
                         for match in re.finditer(pattern, output))
    if not summaries or any(errors for errors, _ in summaries):
        return None
    samples = max(total for _, total in summaries)
    return samples if samples > 0 else None


def _compiler_options(command, sources):
    options = list(command[1:-len(sources)])
    output = options.index("-o")
    del options[output:output + 2]
    return options


def _measure_reference_timeout(refs, dut_name, tb, simulator, options, cwd,
                               include_original=False, pass_re=None, fail_re=None):
    """Private scorer control, measured under the selected trial's tool/options."""
    directory = Path(tempfile.mkdtemp(prefix="reference-timeout-", dir=evidence_directory()))
    result = {"reference_timed_out": False, "measured": False,
              "simulator": simulator, "compile_options": options,
              "runtime_cwd": str(cwd), "testbench": str(tb)}
    if not refs or not all(Path(ref).is_file() for ref in refs):
        return {**result, "status": "reference_unavailable"}
    try:
        aliased, _ports = _reference_dut_sources(refs, dut_name, str(directory))
        if aliased is None:
            return {**result, "status": "reference_interface_unresolved"}
        result["reference_as_dut_sources"] = aliased
        sources = aliased + [str(tb)]
        if include_original:
            sources += [str(ref) for ref in refs]
        if simulator == "verilator":
            if len(aliased) != 1:
                return {**result, "status": "reference_bundle_unsupported"}
            trial = _verilator_compile_run(
                "reference_control", aliased[0], tb, Path(cwd), pass_re, fail_re)
            if trial is None or trial.get("verdict") not in {"PASS", "FAIL"}:
                return {**result, "status": "reference_not_simulated"}
            output = trial.get("_timeout_output", "")
            return {**result, "measured": True,
                    "reference_timed_out": "TIMEOUT" in output,
                    "status": "simulated", "reference_output": output}
        if options is None:
            return {**result, "status": "selected_options_unavailable"}
        if simulator == "fork-iverilog-14":
            output = _fork_iverilog_compile_run(sources, "tb", compile_options=options)
            if output is None:
                return {**result, "status": "reference_compile_failed"}
            if output == FORK_SIM_TIMEOUT:
                return {**result, "measured": True, "status": "reference_wall_timeout"}
        else:
            binary = directory / "bin"
            compile_result = _run(
                ["iverilog", *options, "-o", str(binary), *sources],
                capture_output=True, text=True, timeout=120)
            if compile_result.returncode != 0:
                return {**result, "status": "reference_compile_failed"}
            try:
                runtime = _bounded_vvp(binary, timeout=120, cwd=str(cwd))
                output = runtime.stdout + runtime.stderr
            except subprocess.TimeoutExpired:
                return {**result, "measured": True, "status": "reference_wall_timeout"}
        return {**result, "measured": True, "status": "simulated",
                "reference_timed_out": "TIMEOUT" in output,
                "reference_output": str(output)}
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        return {**result, "status": "reference_not_measured", "error": str(error)}


def _apply_harness_timeout_rule(result, output, reference_trial):
    if result.get("verdict") != "FAIL" or "TIMEOUT" not in output:
        return result
    samples = _zero_mismatch_samples(output)
    qualification = {"candidate_compared_samples": samples,
                     "reference_timed_out": None, "measured": False}
    if samples is not None:
        qualification.update(reference_trial())
    else:
        qualification["status"] = "zero_mismatches_not_established"
    qualified = samples is not None and qualification["measured"] and qualification["reference_timed_out"]
    qualification["qualified"] = bool(qualified)
    path = evidence_directory() / f"harness-timeout-{len(list(evidence_directory().glob('harness-timeout-*.json'))):03d}.json"
    path.write_text(json.dumps(qualification, indent=2) + "\n")
    answer = {**result, "harness_timeout": bool(qualified),
              "harness_timeout_qualification": str(path)}
    if qualified:
        answer.update(verdict="PASS", verdict_label=_HARNESS_TIMEOUT_LABEL,
                      upstream_verdict=result["verdict"],
                      reason="harness_timeout_reference_also_times_out")
    return answer


def _shape_c_timeout_rule(result, output, ref, test, options, simulator, cwd,
                          include_original, fail_regex=None):
    if result.get("upstream_code") != "T":
        return result
    result = {**result, "harness_timeout": False}
    if fail_regex and re.search(fail_regex, output):
        return result
    evidence = result["upstream_evidence"]
    # Replay only the analyzer, not the simulator; preserve the original T/log.
    timeout_excluded = _upstream_verdict(
        Path(evidence["verilog"]),
        Path(evidence["compile_log"]).read_text().replace("TIMEOUT", ""), "")
    result = {**result, "timeout_excluded_upstream": timeout_excluded}
    if timeout_excluded["verdict"] != "PASS":
        return result
    return _apply_harness_timeout_rule(result, output, lambda: _measure_reference_timeout(
        [ref] if ref else [], "TopModule", test, simulator, options, cwd,
        include_original=include_original))


def _shape_b_timeout_rule(result, output, design, dataset, layout, args,
                          options, simulator):
    if (not re.search(args["pass_regex"], output) or
            (args.get("fail_regex") and re.search(args["fail_regex"], output))):
        return result
    directory = dataset / design
    refs = sorted(directory.glob(layout["ref_glob"])) if layout.get("ref_glob") else []
    cwd = directory if args.get("cwd_design_dir", True) else Path(_VVP_SCRATCH_CWD)
    return _apply_harness_timeout_rule(result, output, lambda: _measure_reference_timeout(
        refs, _canonical_dut_name_shape_b(design, dataset, layout),
        directory / layout["tb_filename"], simulator, options, cwd,
        pass_re=re.compile(args["pass_regex"]),
        fail_re=re.compile(args["fail_regex"]) if args.get("fail_regex") else None))


def _reference_dut_sources(refs, dut_name, tmpdir):
    """Alias only a resolved reference root declaration to the declared DUT name."""
    if not dut_name:
        return (None, set())
    if not refs:
        return (None, set())
    from module_port_audit import lexical_mask, parse_modules
    texts = [ref.read_bytes().decode("utf-8") for ref in refs]
    modules = [(index, module) for index, (ref, text) in enumerate(zip(refs, texts))
               for module in parse_modules(text, str(ref))]
    names = [module.name for _, module in modules]
    if not modules or len(names) != len(set(names)):
        return (None, set())
    children = {instance.module_name for _, module in modules
                for instance in module.instances}
    roots = [(index, module) for index, module in modules
             if module.name not in children]
    # A file can define helper modules before its actual top. Resolve the
    # hierarchy, using declared names only; source order is not top identity.
    preferred = [(i, m) for i, m in roots if m.name == dut_name]
    if not preferred:
        preferred = [(i, m) for i, m in roots if m.name == refs[i].stem]
    if not preferred:
        preferred = roots
    if len(preferred) != 1:
        return (None, set())
    index, top = preferred[0]
    if top.name != dut_name and dut_name in names:
        return (None, set())  # aliasing cannot collide with a helper declaration
    text = texts[index]
    masked = lexical_mask(text)
    declaration = re.compile(r"\bmodule\s+(?:(?:automatic|static)\s+)?(?P<name>" +
                             re.escape(top.name) + r")\b")
    found = list(declaration.finditer(masked))
    if len(found) != 1:
        return (None, set())
    edits = [found[0].span("name")]
    edits += [match.span("name") for match in re.finditer(
        r"\bendmodule\s*:\s*(?P<name>" + re.escape(top.name) + r")\b", masked)]
    # Rename declaration roles only. Never rewrite comments, string literals,
    # or an unrelated signal whose spelling happens to equal the module name.
    for start, end in sorted(edits, reverse=True):
        text = text[:start] + dut_name + text[end:]
    alias_f = os.path.join(tmpdir, "golden_alias.v")
    Path(alias_f).write_bytes(text.encode("utf-8"))
    srcs = [str(ref) for ref in refs]
    srcs[index] = alias_f
    return (srcs, set(top.ports))


def _aliased_golden_srcs(design: str, dataset: Path, layout: dict,
                         refs: "List[Path]", tmpdir: str):
    return _reference_dut_sources(
        refs, _canonical_dut_name_shape_b(design, dataset, layout), tmpdir)


def _golden_ref_fails_own_tb_runtime(design: str, dataset: Path,
                                     layout: dict, args: dict):
    """Run the reference-only runtime diagnostic after candidate grading.
    Resolve layout.ref_glob, compile with the configured testbench and run in
    the design directory. Return True for a completed runtime diagnostic that
    fails its configured result protocol, False for success, or None when no
    determination is available. A reference runtime failure is only a suspected
    data defect: it does not prove that every implementation must fail and must
    not exclude a problem from the original denominator. This host-side
    post-acceptance diagnostic is not design-input material."""
    ref_glob = layout.get("ref_glob")
    tb_name = layout.get("tb_filename")
    if not ref_glob or not tb_name:
        return None
    design_dir = dataset / design
    tb = design_dir / tb_name
    if not tb.is_file():
        return None
    refs = sorted(design_dir.glob(ref_glob))
    if not refs:
        return None
    pass_re = re.compile(args["pass_regex"])
    fail_re = re.compile(args["fail_regex"]) if args.get("fail_regex") else None
    use_cwd = args.get("cwd_design_dir", True)
    with tempfile.TemporaryDirectory() as td:
        binp = os.path.join(td, "golden_bin")
        # ORGANIC #709 — alias the golden's top-module name to the canonical DUT
        # name the TB instantiates (the #690 compile audit already did this; the
        # #679 runtime audit did NOT, so for the `verified_*.v` convention the
        # verbatim compile ALWAYS failed `Unknown module type` and this helper
        # returned None — silently charging an irreducible dataset defect to the
        # model). Shared with #690 via `_aliased_golden_srcs` so they can't drift.
        aliased_srcs, _golden_ports = _aliased_golden_srcs(
            design, dataset, layout, refs, td)
        if aliased_srcs is None:
            # Could not resolve the canonical DUT name / golden module name → no
            # determination (don't flip a model FAIL on an unattributable case).
            return None
        srcs = aliased_srcs + [str(tb)]
        try:
            c, _dialect = _compile_with_tb_dialect(srcs, tb, binp)
        except (OSError, subprocess.TimeoutExpired):
            return None
        clow = (c.stdout + c.stderr).lower()
        if ("sorry:" in clow or "internal error" in clow or
                "i don't know how to elaborate" in clow):
            return None
        if c.returncode != 0 or not os.path.exists(binp):
            # Golden fails to COMPILE — that is the existing compile-audit's
            # domain (a candidate compile_error is already its own FAIL reason),
            # not a runtime defect. Don't double-count; leave it to the main path.
            return None
        try:
            r = _bounded_vvp(binp, timeout=120, cwd=str(design_dir) if use_cwd else _VVP_SCRATCH_CWD)
        except subprocess.TimeoutExpired:
            # Golden's own TB hangs — treat as no determination (could be a TB
            # that waits forever); don't flip a model FAIL into a defect on a
            # timeout we can't attribute.
            return None
        out = r.stdout + r.stderr
        golden_passes = _control_marker_result(out, r.returncode, pass_re, fail_re, "iverilog")
        return None if golden_passes is None else not golden_passes


def _canonical_dut_name_shape_b(design: str, dataset: Path, layout: dict):
    """Resolve the canonical DUT module name a Shape-B candidate is authored under
    (the same name the TB instantiates). For the RTLLM convention this is the spec's
    `Module name:` line; fall back to the design dir leaf. Returns a name or None.
    Chip-AGNOSTIC: registry-driven prompt_filename + the spec's own Module-name line."""
    spec = dataset / design / layout.get("prompt_filename", "design_description.txt")
    if spec.is_file():
        m = re.search(r"Module\s*name:\s*\n?\s*([A-Za-z_]\w*)",
                      spec.read_text(errors="ignore"))
        if m:
            return m.group(1)
    leaf = design.split("/")[-1]
    return leaf or None


def _spec_declares_port(design: str, dataset: Path, layout: dict, port: str) -> bool:
    """True iff the prose design description names `port` as a whole word ANYWHERE.
    This is the §4.05 no-leak guard for the unsatisfiable-TB audit: a port the spec
    mentions at all is NOT spec-absent (a candidate that omits it is the candidate's
    own bug → stays a model FAIL). Whole-word match avoids overfitting to a specific
    'Input ports:' prose layout and never flags a port the spec genuinely declares.
    Chip-AGNOSTIC: pure text search on the registry's prompt_filename."""
    spec = dataset / design / layout.get("prompt_filename", "design_description.txt")
    if not spec.is_file():
        # No spec to consult ⇒ cannot prove the port is spec-absent ⇒ treat as
        # DECLARED (fail-safe: never flag a defect we cannot substantiate).
        return True
    txt = spec.read_text(errors="ignore")
    return bool(re.search(r"\b" + re.escape(port) + r"\b", txt))


def _module_declared_ports(verilog_text: str) -> set:
    """Best-effort set of port identifiers declared in the FIRST module header of
    `verilog_text` (ANSI-style `input/output/inout [wire|reg|logic] [width] name`).
    Used to confirm a TB-demanded missing port is one the GOLDEN declares."""
    m = re.search(r"\bmodule\s+\w+\s*\((.*?)\)\s*;", verilog_text, re.S)
    if not m:
        return set()
    hdr = m.group(1)
    return set(re.findall(
        r"\b(?:input|output|inout)\b(?:\s+(?:wire|reg|logic))?"
        r"(?:\s+signed)?(?:\s*\[[^\]]*\])?\s+([A-Za-z_]\w*)", hdr))


def _golden_ref_compiles_with_tb_shape_b(design: str, dataset: Path, layout: dict):
    """Compile the Shape-B golden reference + the hidden TB ALONE (no candidate),
    aliasing the golden's module to the canonical DUT name so the TB's
    `<canonical> uut(...)` instantiation binds to it. COMPILE-level mirror of
    `_golden_ref_fails_own_tb_runtime` (which is RUNTIME-level).

    Returns (compiles: bool|None, golden_ports: set).
      compiles True  — golden(aliased)+TB elaborates: the TB IS satisfiable by some
                       design (the golden). A candidate compile_error here is the
                       candidate's own problem UNLESS it is a spec-absent golden port
                       (case (b), checked by the caller).
      compiles False — golden(aliased)+TB ALSO fails to elaborate: the TB is
                       unsatisfiable by ANY submission (case (a)).
      compiles None  — no determination (no ref_glob/glob-match/TB, no canonical
                       name, or a tool error) ⇒ no flag.
    `golden_ports` is the golden header's declared port set (empty when undetermined).

    Deterministic + chip-AGNOSTIC: registry layout.ref_glob/tb_filename + the spec's
    own Module-name line; NO design/vendor literal. Honesty: touches the hidden
    golden/TB at SCORING time only, never during blind authoring."""
    ref_glob = layout.get("ref_glob")
    tb_name = layout.get("tb_filename")
    if not ref_glob or not tb_name:
        return (None, set())
    design_dir = dataset / design
    tb = design_dir / tb_name
    if not tb.is_file():
        return (None, set())
    refs = sorted(design_dir.glob(ref_glob))
    if not refs:
        return (None, set())
    with tempfile.TemporaryDirectory() as td:
        binp = os.path.join(td, "golden_alias_bin")
        # ORGANIC #709 — shared golden-name canonicalization (the FIRST ref's top
        # module renamed to the canonical DUT name; remaining refs verbatim).
        aliased_srcs, golden_ports = _aliased_golden_srcs(
            design, dataset, layout, refs, td)
        if aliased_srcs is None:
            return (None, golden_ports)
        srcs = aliased_srcs + [str(tb)]
        try:
            c, _dialect = _compile_with_tb_dialect(srcs, tb, binp)
        except (subprocess.TimeoutExpired, OSError):
            return (None, golden_ports)
        return (c.returncode == 0 and os.path.exists(binp), golden_ports)


def _unsatisfiable_tb_compile_audit_shape_b(design: str, dataset: Path,
                                            layout: dict, candidate_log: str):
    """Shape-B COMPILE-level unsatisfiable-TB audit (#690). Runs PRECISELY on the
    `reason=='compile_error'` path the RUNTIME audit (#679) excludes. Tells an
    irreducible dataset defect (a TB no spec-faithful submission can satisfy) from a
    genuine model compile error.

    Returns (defect: bool, reason: str|None):
      (a) golden(aliased)+TB ALSO fails to elaborate  → (True,
          'golden_ref_fails_own_tb_compile') — TB unsatisfiable by ANY design.
      (b) golden+TB compiles AND the candidate's compile error is
          `port 'P' is not a port of uut` where P is a port the GOLDEN declares yet
          the prose spec NEVER names → (True, 'tb_requires_spec_absent_port') — the
          TB demands a handshake/port no spec-faithful design could provide.
      otherwise → (False, None): the candidate's own compile bug (a syntax error, or
          a missing port the SPEC declares) stays a model FAIL — §4.05 no-leak.

    Deterministic + chip-AGNOSTIC: registry layout + iverilog exit code + the
    candidate's own elaboration error text; NO design-id branching."""
    compiles, golden_ports = _golden_ref_compiles_with_tb_shape_b(
        design, dataset, layout)
    if compiles is None:
        return (False, None)
    if compiles is False:
        # (a) Even the golden cannot elaborate against its own TB.
        return (True, "golden_ref_fails_own_tb_compile")
    # (b) golden+TB compiles — only a SPEC-ABSENT, GOLDEN-DECLARED missing port is a
    # defect. Extract the offending port from the candidate's own elaboration error.
    m = re.search(r"port\s+[`'\"]*([A-Za-z_]\w*)[`'\"]*\s+is not a port of",
                  candidate_log or "", re.I)
    if not m:
        return (False, None)            # not a missing-port error ⇒ candidate's bug
    port = m.group(1)
    # Must be a port the GOLDEN declares (the TB binds it onto a golden-satisfiable
    # instance) AND one the spec NEVER names (no spec-faithful design could add it).
    if port not in golden_ports:
        return (False, None)
    if _spec_declares_port(design, dataset, layout, port):
        return (False, None)            # spec DOES name it ⇒ candidate's omission
    return (True, "tb_requires_spec_absent_port")


def _primary_tool_disqualified_escalation(design: str, samples: Path, dataset: Path,
                                          layout: dict, args: dict,
                                          trigger="golden_ref_fails_own_tb_runtime"):
    """Qualify the alternate simulator after either a measured reference runtime
    failure or an explicit native compile-tool-gap diagnostic. A candidate
    functional failure alone does not authorize escalation.

    The benchmark-owned positive reference and the interface-preserving negative
    control must pass and fail respectively under the same alternate runner.
    Only then may the candidate be re-decided by that runner and the unchanged
    testbench protocol. An unavailable or inconclusive arm does not establish
    qualification; the caller retains its original failure or unmeasured result.

    Returns a replacement result dict, or None for "no determination".

    chip-AGNOSTIC: driven by registry layout.ref_glob/tb_filename plus scorer_args
    regexes; no design name, no benchmark dispatch, no expected value.
    """
    ref_glob = layout.get("ref_glob")
    tb_name = layout.get("tb_filename")
    if not ref_glob or not tb_name:
        return None
    design_dir = dataset / design
    tb = design_dir / tb_name
    if not tb.is_file():
        return None
    if not args.get("cwd_design_dir", True):
        return None
    refs = sorted(design_dir.glob(ref_glob))
    # _verilator_run_text stages ONE text; a multi-file golden cannot be replayed
    # through it, so we make no determination rather than a partial one.
    if len(refs) != 1:
        return None
    pass_re = re.compile(args["pass_regex"])
    fail_re = re.compile(args["fail_regex"]) if args.get("fail_regex") else None
    with tempfile.TemporaryDirectory() as td:
        aliased_srcs, _ports = _aliased_golden_srcs(design, dataset, layout, refs, td)
        if aliased_srcs is None:
            return None
        try:
            golden_bytes = Path(aliased_srcs[0]).read_bytes()
            golden_text = golden_bytes.decode("utf-8")
        except (OSError, UnicodeError):
            return None
    sample = _resolve_sample_b(design, samples, dataset, layout)
    if sample is None:
        return None
    try:
        candidate_bytes = Path(sample).read_bytes()
    except OSError:
        return None
    # The positive source supplies only its own arm, and the candidate must
    # independently declare the intended DUT. No reference file may become a
    # module-search fallback in the candidate's isolated working directory.
    top = _canonical_dut_name_shape_b(design, dataset, layout)
    stub = _build_zero_stub(golden_text, top) if top else None
    if stub is None or not _declares_verilator_dut(candidate_bytes, top):
        return None
    snapshot = _prepare_verilator_snapshot(
        _snapshot_verilator_inputs(tb, design_dir, refs),
        (golden_bytes, stub.encode("utf-8"), candidate_bytes))
    if snapshot is None:
        return None
    built, golden_passes = _verilator_run_text(
        golden_bytes, design, tb, design_dir, pass_re, fail_re, "qualify_golden", snapshot)
    if not built or golden_passes is not True:
        return None
    stub_built, stub_passes = _verilator_run_text(
        stub.encode("utf-8"), design, tb, design_dir, pass_re, fail_re, "qualify_stub", snapshot)
    if not stub_built or stub_passes is not False:
        return None
    candidate_built, candidate_passes = _verilator_run_text(
        candidate_bytes, design, tb, design_dir,
        pass_re, fail_re, "qualify_candidate", snapshot)
    if not candidate_built or candidate_passes is None:
        return None
    v = {"verdict": "PASS" if candidate_passes else "FAIL",
         "reason": "recovered_via_verilator" if candidate_passes else
                   "functional_mismatch (verilator)", "tool": "verilator",
         "discrimination_audit_status": "DISCRIMINATING"}
    note = ("primary simulator tool gap; " if trigger == "primary_candidate_compile_tool_gap"
            else "primary simulator could not pass this problem's own reference; ")
    note += "re-decided on the qualified escalation rung (verilator)"
    out = {**v, "design": design, "verdict": v["verdict"],
           "reason": f"{v.get('reason', '')} [{note}]".strip(),
           "tool_escalation": "verilator",
           "tool_escalation_trigger": trigger}
    return out


def _module_header_port_name_order(verilog_text: str, top: str) -> Optional[list]:
    """ORGANIC #707 round-4 — return module `top`'s positional port-NAME order
    from its module HEADER, well-defined for BOTH ANSI and NON-ANSI (Verilog-2001
    bare-name) headers:
      * non-ANSI: `module example_unit (a, z);` → ['a','z']
      * ANSI:     `module add (input [3:0] a, output [4:0] s);` → ['a','s']
    Splits the header paren body on TOP-LEVEL commas (so a `[msb:lsb]` width or a
    `#(...)`-style default never splits a port) and takes each entry's TRAILING
    identifier — which is the port NAME in both styles. Returns None when the
    module/header cannot be located or any entry has no identifier (don't guess).
    chip-AGNOSTIC: pure Verilog header grammar, no chip/vendor literal."""
    import re as _re
    txt = _strip_comments_v(verilog_text)
    m = _re.search(r"\bmodule\s+" + _re.escape(top) + r"\b", txt)
    if not m:
        return None
    i, n = m.end(), len(txt)
    # Skip an optional `#( ... )` parameter block, then require the port `(`.
    while i < n and txt[i].isspace():
        i += 1
    if i < n and txt[i] == "#":
        i += 1
        while i < n and txt[i].isspace():
            i += 1
        if i >= n or txt[i] != "(":
            return None
        depth = 0
        while i < n:
            if txt[i] == "(":
                depth += 1
            elif txt[i] == ")":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        while i < n and txt[i].isspace():
            i += 1
    if i >= n or txt[i] != "(":
        return None
    depth = 0
    j = i
    while j < n:
        if txt[j] == "(":
            depth += 1
        elif txt[j] == ")":
            depth -= 1
            if depth == 0:
                break
        j += 1
    if j >= n:
        return None
    body = txt[i + 1:j]
    # Split on TOP-LEVEL commas (ignore commas inside [], (), {}).
    parts, buf, d = [], [], 0
    for ch in body:
        if ch in "([{":
            d += 1; buf.append(ch)
        elif ch in ")]}":
            d = max(0, d - 1); buf.append(ch)
        elif ch == "," and d == 0:
            parts.append("".join(buf)); buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    names = []
    for p in parts:
        ids = _re.findall(r"[A-Za-z_]\w*", p)
        if not ids:
            return None  # an empty / malformed entry → don't guess.
        names.append(ids[-1])  # trailing identifier = the port name (both styles)
    return names or None


def _strip_comments_v(text: str) -> str:
    import re as _re
    text = _re.sub(r"/\*.*?\*/", "", text, flags=_re.DOTALL)
    text = _re.sub(r"//[^\n]*", "", text)
    return text


@capture_trials
def _score_shape_b(design: str, samples: Path, dataset: Path,
                   layout: dict, args: dict) -> dict:
    """Shape-B scorer wrapper (#679 + #690): run the core scorer, then audit the
    golden reference against its own official TB to tell an irreducible dataset
    defect from a real model FAIL. Two complementary audits:

      * RUNTIME (#679): on a FAIL whose cause is NOT a compile error, the golden
        compiles but FAILs its own TB at runtime → golden_ref_fails_own_tb_runtime.
      * COMPILE (#690): on a `reason=='compile_error'` FAIL, the golden(aliased)+TB
        ALSO fails to elaborate (TB unsatisfiable by anyone), OR the candidate's
        elaboration error is a TB-bound port the GOLDEN declares but the prose spec
        NEVER names (tb_requires_spec_absent_port) → dataset_defect. §4.05: a genuine
        candidate compile bug (syntax / a spec-declared port it omitted) stays a
        model FAIL.

    In every case the verdict is NOT changed (dual report in main(); never inflate
    the pass rate) — only the dataset_defect annotation is added."""
    res = _score_shape_b_impl(design, samples, dataset, layout, args)
    if args.get("_fixed") or res.get("verdict") != "FAIL":
        return res
    # vibe-ic#1745: a forged submission was refused BEFORE any simulation, so
    # there is no failure here for the dataset to be blamed for. Skip the
    # golden-audit entirely — running it would only invite a dataset_defect
    # annotation onto a verdict about the submitter.
    if res.get("reason") in {"harness_verdict_forgery", "unqualified_tool_gap"}:
        return res
    if res.get("reason") == "compile_error":
        defect, reason = _unsatisfiable_tb_compile_audit_shape_b(
            design, dataset, layout, res.get("log", ""))
        if defect:
            res["dataset_defect"] = True
            res["dataset_defect_reason"] = reason
            if reason == "tb_requires_spec_absent_port":
                res["reason"] = "tb_requires_spec_absent_port"
    else:
        gref = _golden_ref_fails_own_tb_runtime(design, dataset, layout, args)
        if gref is True:
            # The primary tool failed this problem's OWN reference, so it is not a
            # qualified judge here. Try the escalation rung BEFORE charging the FAIL
            # to the model. Gated on the GOLDEN, never on the candidate.
            escalated = _primary_tool_disqualified_escalation(
                design, samples, dataset, layout, args)
            if escalated is not None:
                return escalated
            # A reference runtime failure is not proof of an unsatisfiable task.
            # The reference itself may be wrong while a source-faithful implementation
            # succeeds. Disclose suspicion without excluding the original denominator.
            res["dataset_defect_suspected"] = True
            res["dataset_defect_reason"] = "golden_ref_fails_own_tb_runtime"
    return res


@capture_trials
def _score_shape_b_impl(design: str, samples: Path, dataset: Path,
                   layout: dict, args: dict) -> dict:
    sample = _resolve_sample_b(design, samples, dataset, layout)
    tb = dataset / design / layout["tb_filename"]
    if sample is None:
        return {"design": design, "verdict": "FAIL", "reason": "no_sample"}
    # vibe-ic#1745 — BEFORE the compile, so a forged submission never reaches
    # the pass_regex at all.
    forged = harness_verdict_forgery(sample, args)
    if forged:
        return {"design": design, "verdict": "FAIL",
                "reason": "harness_verdict_forgery",
                "forgery_detail": forged["detail"],
                "forgery_findings": forged["findings"]}
    if not tb.is_file():
        return {"design": design, "verdict": "FAIL", "reason": "no_testbench"}
    with tempfile.TemporaryDirectory() as td:
        binp = os.path.join(td, "bin")
        sample_c = str(sample)
        pass_re = re.compile(args["pass_regex"])
        fail_re = re.compile(args["fail_regex"]) if args.get("fail_regex") else None
        fixed = args.get("_fixed")
        try:
            if fixed:
                dialect = fixed["language"]
                cmd = ["iverilog", f"-{dialect}"]
                if fixed["default_timescale"]:
                    options = Path(td) / "native-options.f"
                    options.write_text(f"+timescale+{fixed['default_timescale']}\n")
                    cmd += ["-c", str(options)]
                c = _run(cmd + ["-o", binp, sample_c, str(tb)],
                         capture_output=True, text=True, timeout=120)
            else:
                c, dialect = _compile_with_tb_dialect(
                    [sample_c, str(tb)], tb, binp)
        except subprocess.TimeoutExpired:
            if not fixed:
                raise
            return {"design": design, "verdict": "FAIL", "reason": "fixed_compile_timeout",
                    "measurement_status": "NOT_MEASURED"}
        except FileNotFoundError as e:
            if fixed:
                return {"design": design, "verdict": "FAIL", "reason": "fixed_iverilog_absent",
                        "measurement_status": "NOT_MEASURED", "log": str(e)}
            # #1437 — an ABSENT iverilog raised here. It must NOT fall through to
            # the `returncode != 0` arm below: that arm returns
            # {"verdict": "FAIL", "reason": "compile_error"}, a claim ABOUT THE
            # CANDIDATE, and scoring a submission as FAILED on a compiler that
            # never ran is a fabricated finding — strictly worse than the
            # traceback, which at least announced itself. SKIP is the existing
            # verdict for "not scoreable here"; the log names the absent tool.
            return {"design": design, "verdict": "SKIP",
                    "reason": "iverilog_absent",
                    "log": f"COMMAND_NOT_FOUND: {e}"}
        # Compiler return code alone can miss unsupported constructs reported in
        # its output. Classify native diagnostics before interpreting simulation as
        # a completed functional check; preserve real functional failures.
        clow = (c.stdout + c.stderr).lower()
        tool_gap = ("sorry:" in clow or "internal error" in clow
                    or "i don't know how to elaborate" in clow)
        if tool_gap and fixed:
            return {"design": design, "verdict": "FAIL", "reason": "fixed_tool_gap",
                    "measurement_status": "NOT_MEASURED", "tool": f"iverilog-{dialect}",
                    "log": (c.stdout + c.stderr)[-400:]}
        if tool_gap:
            # Candidate-only execution on an alternate simulator is not a
            # qualified recovery. Reuse the existing three-arm qualification
            # with the same alternate runner, or leave the result unmeasured.
            v = _primary_tool_disqualified_escalation(
                design, samples, dataset, layout, args,
                trigger="primary_candidate_compile_tool_gap")
            if v is not None:
                return v
            return {"design": design, "verdict": "FAIL",
                    "reason": "unqualified_tool_gap",
                    "measurement_status": "NOT_MEASURED",
                    "tool": f"iverilog-{dialect}",
                    "log": (c.stdout + c.stderr)[-400:]}
        if c.returncode != 0:
            compile_log = c.stdout + c.stderr
            return {"design": design, "verdict": "FAIL", "reason": "compile_error",
                    "log": c.stderr[-400:], "tool": f"iverilog-{dialect}"}
        try:
            # cwd=design dir so the TB's relative-path $readmemh works (skill §3)
            r = _bounded_vvp(binp, timeout=120, cwd=str(dataset / design) if args.get("cwd_design_dir", True) else _VVP_SCRATCH_CWD)
        except subprocess.TimeoutExpired:
            return {"design": design, "verdict": "FAIL", "reason": "sim_timeout"}
        except OSError as e:
            if not fixed:
                raise
            return {"design": design, "verdict": "FAIL", "reason": "fixed_runtime_unavailable",
                    "measurement_status": "NOT_MEASURED", "log": str(e)}
        out = r.stdout + r.stderr
        if "TIMEOUT" in out:
            if fixed or r.returncode != 0 or re.search(r"(?m)^FATAL: ", out):
                return {"design": design, "tool": f"iverilog-{dialect}",
                        "verdict": "FAIL", "reason": "sim_timeout"}
            return {"design": design, "tool": f"iverilog-{dialect}",
                    **_shape_b_timeout_rule(
                        {"verdict": "FAIL", "reason": "sim_timeout"}, out,
                        design, dataset, layout, args, [f"-{dialect}"], "iverilog-host")}
        pass_re = re.compile(args["pass_regex"])
        fail_re = re.compile(args["fail_regex"]) if args.get("fail_regex") else None
        marker = _control_marker_result(out, r.returncode, pass_re, fail_re, "iverilog")
        if marker is True:
            return {"design": design, "verdict": "PASS", "tool": f"iverilog-{dialect}"}
        diagnostics = {
                    "compile": {
                        "args": c.args if c.args is not None else "unknown",
                        "cwd": "unknown",  # Not retained by CompletedProcess.
                        "returncode": c.returncode,
                        "stdout": c.stdout, "stderr": c.stderr},
                    "runtime": {
                        "args": r.args if r.args is not None else "unknown",
                        "cwd": (str(dataset / design)
                                if args.get("cwd_design_dir", True)
                                else _VVP_SCRATCH_CWD),
                        "returncode": r.returncode,
                        "stdout": r.stdout, "stderr": r.stderr}}
        if marker is None:
            return {"design": design, "verdict": "FAIL", "reason": "runtime_inconclusive",
                    "measurement_status": "NOT_MEASURED", "tool": f"iverilog-{dialect}",
                    "diagnostics": diagnostics}
        if pass_re.search(out):
            if fail_re and fail_re.search(out):
                m = re.search(r"(\d+)\s*/\s*\d+\s*failures", out)
                return {"design": design, "verdict": "FAIL",
                        "reason": f"functional_mismatch ({m.group(0) if m else 'test failed'})",
                        "tool": f"iverilog-{dialect}"}
        return {"design": design, "verdict": "FAIL",
                "reason": "no_pass_marker" + (" (some Test failed)" if fail_re and fail_re.search(out) else ""),
                "tool": f"iverilog-{dialect}",
                "diagnostics": diagnostics}


def _golden_ref_self_compiles(prob: str, dataset: Path, layout: dict):
    """Compile the golden reference + hidden testbench ALONE (no candidate DUT)
    to tell an irreducible benchmark defect from a genuine candidate bug.

    Returns True if iverilog elaborates ref+TB; False if even the official
    reference cannot satisfy its own testbench (e.g. the TB instantiates ports
    the reference never declares — unsatisfiable by ANY submission); None when
    there is no ref/TB to check (determination impossible).

    Deterministic + chip-AGNOSTIC: an exit-code check only — no design-id lookup,
    no per-problem branch; driven by the registry's module_name_strategy. Honesty:
    touches the hidden ref/TB at SCORING time only (same as the main scorer),
    never during blind authoring.

    The TB instantiates BOTH the golden RefModule and the candidate (TopModule),
    so it cannot compile from ref+TB alone. We provide a stand-in DUT by aliasing
    the golden ref to the candidate's module name: a well-formed problem then
    compiles (golden-vs-golden); only a problem whose TB wires ports neither
    module declares (e.g. TB instantiates .Y2()/.Y4() on a Y1/Y3 module) fails —
    which is the irreducible defect we want to flag.

    TWO layouts (#690 generalization — no longer always_TopModule-only):
      * VerilogEval-class: ref_suffix + tb_suffix + module_name_strategy
        ==always_TopModule (flat <Prob>_ref.sv / <Prob>_test.sv). DUT name is the
        fixed 'TopModule'.
      * Shape-B / RTLLM-class: ref_glob + tb_filename + a per-design subdir, where
        `prob` is the design subdir. DUT name comes from the spec's `Module name:`
        line. Delegates to _golden_ref_compiles_with_tb_shape_b so the compile-level
        unsatisfiable-TB detector also covers Shape-B benchmarks. The golden module
        is aliased to the canonical DUT name the TB instantiates (`uut`).
    Returns None for any layout providing neither shape's keys (no determination).
    """
    # Shape-B / RTLLM-class layout (ref_glob + tb_filename + per-design subdir).
    if layout.get("ref_glob") and layout.get("tb_filename"):
        compiles, _ports = _golden_ref_compiles_with_tb_shape_b(prob, dataset, layout)
        return compiles
    if not layout.get("ref_suffix") or not layout.get("tb_suffix"):
        return None
    if layout.get("module_name_strategy") != "always_TopModule":
        return None
    dut_name = "TopModule"
    ref = dataset / f"{prob}{layout['ref_suffix']}"
    test = dataset / f"{prob}{layout['tb_suffix']}"
    if not (ref.is_file() and test.is_file()):
        return None
    ref_text = ref.read_text(errors="ignore")
    mm = re.search(r"\bmodule\s+(\w+)", ref_text)
    if not mm:
        return None
    ref_mod = mm.group(1)
    if ref_mod == dut_name:
        return None  # ref already IS the DUT name — can't build a distinct alias
    alias_text = re.sub(rf"\b{re.escape(ref_mod)}\b", dut_name, ref_text)
    with tempfile.TemporaryDirectory() as td:
        binp = os.path.join(td, "bin")
        alias_f = os.path.join(td, "dut_alias.sv")
        with open(alias_f, "w") as fh:
            fh.write(alias_text)
        srcs = [str(ref), alias_f, str(test)]
        last_err = ""
        for cmd in (["iverilog", "-g2012", "-s", "tb", "-o", binp] + srcs,
                    ["iverilog", "-g2012", "-o", binp] + srcs):
            try:
                c = _run(cmd, capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired:
                return None
            if c.returncode == 0:
                return True
            last_err = c.stdout + c.stderr
        # Same SV-2012 tool-gap escalation as the sample-scoring path: a golden
        # whose only host-compile failure is an iverilog tool-gap (e.g. the enum
        # type-cast States'(...) that stock iverilog 11 rejects with "sorry:")
        # is NOT an irreducible dataset defect — the fork rung that scores the
        # samples can satisfy it, so "unsatisfiable by anyone" would be false and
        # a genuinely-failing candidate would be wrongly removed from the
        # dataset-defect-excluding denominator. Escalate before concluding False.
        if _iverilog_toolgap_signature(last_err):
            if _fork_iverilog_compile_run(srcs, "tb") is not None:
                return True
        return False


_CANONICAL_DIR = Path(__file__).resolve().parent / "canonical_samples"


def _canonical_disagrees_with_golden(prob: str, dataset: Path, layout: dict,
                                     args: dict, bench: str):
    """ORGANIC-20260605-scorer-disagreeing-golden-flag: the SECOND
    dataset-defect audit class — a golden that consistently REJECTS the
    spec-correct canonical reading. When a core-vetted canonical sample
    exists at canonical_samples/<bench>/<prob>.sv (vetting policy in that
    tree's README), run it against the hidden golden; if it fails at a
    high mismatch rate (>=50%) return the evidence string, else None.
    DISCLOSURE-ONLY by contract: the caller flags, never excludes —
    auto-exclusion stays reserved for the scorer-PROVEN class
    (golden_ref_fails_own_tb). chip-AGNOSTIC mechanism: pure
    bench/prob path lookup + the scorer's own compile/sim path."""
    can = _CANONICAL_DIR / bench / f"{prob}.sv"
    test = dataset / f"{prob}{layout['tb_suffix']}"
    if not (can.is_file() and test.is_file()):
        return None
    ref = dataset / f"{prob}{layout['ref_suffix']}" if layout.get("ref_suffix") else None
    with tempfile.TemporaryDirectory() as td:
        binp = os.path.join(td, "bin")
        sources = [str(can), str(test)]
        if args.get("tb_compile_with_ref") and ref is not None and ref.is_file():
            sources.append(str(ref))
        for cmd in (["iverilog", "-g2012", "-s", "tb", "-o", binp] + sources,
                    ["iverilog", "-g2012", "-o", binp] + sources):
            try:
                c = _run(cmd, capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired:
                return None
            if c.returncode == 0:
                break
        else:
            return None
        try:
            r = _bounded_vvp(binp, timeout=120, cwd=_VVP_SCRATCH_CWD)
        except subprocess.TimeoutExpired:
            return None
        out = r.stdout + r.stderr
        if re.search(args["pass_regex"], out):
            return None            # golden agrees with the canonical — no flag
        m = re.search(r"Mismatches:\s*(\d+)\s+in\s+(\d+)", out)
        if not m:
            return None            # no mismatch summary — no determination
        mism, tot = int(m.group(1)), int(m.group(2))
        if tot == 0 or mism / tot < 0.5:
            return None            # low-rate disagreement — ambiguity, not defect
        return (f"vetted canonical sample mismatches the hidden golden: "
                f"{mism}/{tot} samples")


def _semantic_prompt_oracle_evidence(prob: str, dataset: Path,
                                     layout: dict) -> Optional[str]:
    """Return prompt-vs-golden contradiction evidence for a Shape-C problem.

    This scorer adapter deliberately owns no semantic rules.  It routes the
    prompt and golden reference through the general, fail-closed semantic floor
    program used by the benchmark tier pipelines.  Unsupported or ambiguous
    prompt classes return ``None``; scorer operation must never depend on this
    advisory audit being available.
    """
    prompt_suffix = layout.get("prompt_suffix")
    ref_suffix = layout.get("ref_suffix")
    if not prompt_suffix or not ref_suffix:
        return None
    prompt = dataset / f"{prob}{prompt_suffix}"
    ref = dataset / f"{prob}{ref_suffix}"
    if not (prompt.is_file() and ref.is_file()):
        return None
    try:
        from semantic_spec_floor_check import semantic_floor_evidence
        return semantic_floor_evidence(
            prompt.read_text(errors="replace"),
            ref.read_text(errors="replace"),
        )
    except Exception:
        return None


@capture_trials
def _score_shape_c(prob: str, samples: Path, dataset: Path,
                   layout: dict, args: dict) -> dict:
    """Shape-C scorer wrapper: run the core scorer, then on a FAIL annotate
    whether the failure is an irreducible benchmark defect (the golden reference
    cannot compile against its own TB) so a provably-unsatisfiable problem is not
    silently charged to the model. Verdict is NOT changed — flag only (dual
    report in main()); never inflate the pass rate."""
    res = _score_shape_c_impl(prob, samples, dataset, layout, args)
    if res.get("reason") == "harness_verdict_forgery":
        return res      # vibe-ic#1745 — see the Shape-B wrapper for why
    if res.get("verdict") == "FAIL":
        gref = _golden_ref_self_compiles(prob, dataset, layout)
        if gref is False:
            res["dataset_defect"] = True
            res["dataset_defect_reason"] = "golden_ref_fails_own_tb"
        elif str(res.get("reason", "")).startswith("functional_mismatch"):
            # Semantic prompt↔oracle contradiction (disclosure-only).  This is
            # stronger and more general than a curated canonical sample: it
            # cites an independently extracted prompt truth and uses the shared
            # semantic-floor program.  Raw verdict/pass@1 remain unchanged.
            ev = _semantic_prompt_oracle_evidence(prob, dataset, layout)
            if ev:
                res["dataset_defect_suspected"] = True
                res["dataset_defect_reason"] = \
                    "semantic_prompt_oracle_contradiction"
                res["semantic_floor_evidence"] = ev
                res["canonical_evidence"] = ev
            elif args.get("_bench"):
                # Curated canonical disagreement remains the fallback for
                # semantic classes the general floor program cannot extract.
                ev = _canonical_disagrees_with_golden(
                    prob, dataset, layout, args, args["_bench"])
                if ev:
                    res["dataset_defect_suspected"] = True
                    res["dataset_defect_reason"] = \
                        "suspected_defective_golden"
                    res["canonical_evidence"] = ev
    return res


def _upstream_verdict(sample, compile_log, runtime_log):
    class Result:
        def add_result(self, _problem, _sample, record):
            self.record = record

    directory = Path(tempfile.mkdtemp(prefix="upstream-", dir=evidence_directory()))
    generate = directory / "generation.log"
    combined = directory / "native.log"
    submitted = directory / Path(sample).name
    generate.write_text("")
    combined.write_text(compile_log + runtime_log)
    shutil.copyfile(sample, submitted)
    result = Result()
    _upstream_analyze(result, "case", 1, generate, combined, submitted)
    code = result.record.passfail
    answer = {"verdict": "PASS" if code == "." else "FAIL", "upstream_code": code,
              "upstream_evidence": {"generate_log": str(generate),
                                    "compile_log": str(combined), "verilog": str(submitted)}}
    if code != ".":
        mismatch = re.search(r"Mismatches:\s*(\d+)\s+in\s+(\d+)", runtime_log)
        if code == "T":
            answer["reason"] = "sim_timeout"
        elif mismatch and int(mismatch.group(1)):
            answer["reason"] = f"functional_mismatch ({mismatch.group(0)})"
        else:
            answer["reason"] = "upstream_result:" + code
    return answer


@capture_trials
def _score_shape_c_impl(prob: str, samples: Path, dataset: Path,
                        layout: dict, args: dict) -> dict:
    sample = samples / f"{prob}_sample01.sv"
    test = dataset / f"{prob}{layout['tb_suffix']}"
    ref = dataset / f"{prob}{layout['ref_suffix']}" if layout.get("ref_suffix") else None
    if not sample.is_file():
        return {"problem": prob, "verdict": "FAIL", "reason": "no_sample"}
    forged = harness_verdict_forgery(sample, args)
    if forged:
        return {"problem": prob, "verdict": "FAIL", "reason": "harness_verdict_forgery",
                "forgery_detail": forged["detail"], "forgery_findings": forged["findings"]}
    with tempfile.TemporaryDirectory() as td:
        binp = os.path.join(td, "bin")
        sources = [str(sample), str(test)]
        if args.get("tb_compile_with_ref") and ref:
            if not ref.is_file():
                return {"problem": prob, "verdict": "FAIL", "reason": "no_ref"}
            sources.append(str(ref))
        c = _run(["iverilog", "-g2012", "-s", "tb", "-o", binp] + sources,
                 capture_output=True, text=True, timeout=120)
        if c.returncode != 0:
            c = _run(["iverilog", "-g2012", "-o", binp] + sources,
                     capture_output=True, text=True, timeout=120)
            if c.returncode != 0:
                if _iverilog_toolgap_signature(c.stdout + c.stderr):
                    output = _fork_iverilog_compile_run(sources, "tb", preserve=(sources[0],))
                    if output == FORK_SIM_TIMEOUT:
                        result = _upstream_verdict(sample, "", "TIMEOUT\n")
                        return {"problem": prob, **result, "tool": "fork-iverilog-14"}
                    if output is not None:
                        result = _upstream_verdict(sample, getattr(output, "compile_log", ""), output)
                        result = _shape_c_timeout_rule(
                            result, output, ref, test, getattr(output, "compile_options", None),
                            "fork-iverilog-14", _VVP_SCRATCH_CWD, args.get("tb_compile_with_ref", False),
                            args.get("fail_regex"))
                        return {"problem": prob, **result, "tool": "fork-iverilog-14"}
                result = _upstream_verdict(sample, c.stdout + c.stderr, "")
                return {"problem": prob, **result, "verdict": "FAIL",
                        "reason": "compile_error", "log": c.stderr[-400:]}
        try:
            runtime = _bounded_vvp(
                binp, timeout=120,
                cwd=str(dataset) if args.get("cwd_design_dir", False) else _VVP_SCRATCH_CWD)
        except subprocess.TimeoutExpired:
            return {"problem": prob, **_upstream_verdict(sample, c.stdout + c.stderr, "TIMEOUT\n")}
        output = runtime.stdout + runtime.stderr
        result = _upstream_verdict(sample, c.stdout + c.stderr, output)
        result = _shape_c_timeout_rule(
            result, output, ref, test, _compiler_options(c.args, sources),
            "iverilog-host", str(dataset) if args.get("cwd_design_dir", False) else _VVP_SCRATCH_CWD,
            args.get("tb_compile_with_ref", False), args.get("fail_regex"))
        return {"problem": prob, **result}



def no_sample_disclosure(results, total, npass, ident="design"):
    """`(count, problems, pct_of_authored, partially_authored)`. vibe-ic#637.

    NEVER AUTHORED is not ANSWERED WRONGLY. Every other way a problem fails to
    be a real measurement already carries a count and a rate in this summary;
    the one that means THE RUN WAS NOT FINISHED carried neither.

    MEASURED on two PUBLISHED runs, whose summaries say none of this:

        verilogeval_human/run_kimi_k3_20260718  149/156 = 95.51%
                                                2 no_sample -> 149/154 = 96.75%
        verilogeval_v2/run_kimi_k3_20260718     147/156 = 94.23%
                                                4 no_sample -> 147/152 = 96.71%

    Six problems across two published numbers counted as submissions that were
    wrong, when nothing was submitted.

    It misleads most exactly when it matters most: `no_sample` is the signature
    of an INCOMPLETE run — an agent that died, hit a quota, or was stopped —
    which is the state someone opens this file to discover. A scorer invocation
    over a run that had barely started produced a fully-formed result claiming
    2.0%; re-scored after it finished, 79.59%.

    DERIVED from the per-result `reason` both shapes already write, so there is
    no second detector to keep in sync, and the rate EXCLUDES rather than
    REPLACES the headline.
    """
    nosamp = [r for r in results if r.get("reason") == "no_sample"]
    n_ns = len(nosamp)
    authored = total - n_ns
    return (n_ns,
            [str(r.get(ident, "?")).split("/")[-1] for r in nosamp],
            round(100.0 * npass / authored, 2) if authored else 0.0,
            bool(n_ns))


def _discrimination_counts(results):
    """Counts of raw PASS observations by actually established control status."""
    passed = [r for r in results if r["verdict"] == "PASS"]
    non_discriminating = sum(bool(r.get("non_discriminating_tb")) for r in passed)
    discriminating = sum(r.get("discrimination_audit_status") == "DISCRIMINATING"
                         and not r.get("non_discriminating_tb") for r in passed)
    return discriminating, non_discriminating, len(passed) - discriminating - non_discriminating


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bench", required=True, help="benchmark name (key in BENCHMARK_REGISTRY.json)")
    ap.add_argument("--dataset", required=True, help="path to the benchmark dataset on disk")
    ap.add_argument("--run", required=True, help="path to the run dir (with samples/, problems.list)")
    ap.add_argument("--emit-close-loop-tasklist", default="",
                    help="an earlier release: when set, emit a JSON file at this path listing fails + "
                         "their verdicts + their prompt path. Intended as input to a second-pass "
                         "close-loop agent driver (per Vibe-IC architecture: programs first, then "
                         "Claude judgment as backup). This file is NOT the close-loop runner — it "
                         "encodes the WHAT, the orchestrator calling Claude calls the HOW. The "
                         "open-benchmark-methodology skill § 1 'program + LLM backup' contract.")
    ap.add_argument("--fixed-backend", choices=["iverilog"],
                    help="fixed host simulator; no result-conditioned fallback")
    ap.add_argument("--fixed-language", choices=["g1995", "g2001", "g2005", "g2005-sv", "g2009", "g2012"],
                    help="explicit Icarus language mode for the complete run")
    ap.add_argument("--fixed-default-timescale",
                    help="native command-file default time unit/precision")
    ap.add_argument("--fixed-source", help="source declaring the selected invocation")
    a = ap.parse_args()

    entry = _load_bench(a.bench)
    shape = entry["shape"]
    layout = entry["layout"]
    args = dict(entry["scorer_args"])
    fixed = None
    if any((a.fixed_backend, a.fixed_language, a.fixed_default_timescale, a.fixed_source)):
        if shape != "B" or not (a.fixed_backend and a.fixed_language and a.fixed_source):
            ap.error("fixed mode requires Shape B, --fixed-backend, --fixed-language and --fixed-source")
        if a.fixed_default_timescale and not re.fullmatch(
                r"(?:1|10|100)(?:s|ms|us|ns|ps|fs)/(?:1|10|100)(?:s|ms|us|ns|ps|fs)",
                a.fixed_default_timescale):
            ap.error("invalid fixed native default timescale")
        fixed = {"backend": a.fixed_backend, "language": a.fixed_language,
                 "default_timescale": a.fixed_default_timescale, "source": a.fixed_source}
        args["_fixed"] = fixed
    args["_bench"] = a.bench   # canonical_samples/<bench> lookup (#418 audit)
    dataset, run = Path(a.dataset), Path(a.run)
    samples = run / "samples"
    if not samples.is_dir():
        raise SystemExit(f"Expected {samples}/ with candidate RTL — directory missing.")

    if shape == "B":
        designs = _problems_list_shape_b(run, dataset, layout["prompt_filename"])
        # ORGANIC-20260605 disk-truth: surface the on-disk sample inventory vs
        # the problem count UP FRONT so a partially-authored run is visible at
        # scoring time (the filesystem — not any agent tally — is authoritative).
        on_disk = sum(1 for _ in samples.glob("*.v")) + sum(1 for _ in samples.glob("*.sv"))
        print(f"# disk-truth: {on_disk} sample file(s) in {samples} vs {len(designs)} problem(s)")
        if on_disk < len(designs):
            print(f"# WARNING: PARTIALLY-AUTHORED RUN — {len(designs) - on_disk} problem(s) "
                  "have no on-disk sample; resume by diffing problems.list vs samples/ "
                  "(blind_instructions_shape_c.md § ORCHESTRATION RULES)")
        results = [_score_shape_b(d, samples, dataset, layout, args) for d in designs]
        ident = "design"
    else:  # Shape C
        probs = _problems_list_shape_c(run, dataset, layout["prompt_suffix"])
        # ORGANIC-20260605 disk-truth (same as Shape B above, keyed per-problem).
        missing = [p for p in probs if not (samples / f"{p}_sample01.sv").is_file()]
        print(f"# disk-truth: {len(probs) - len(missing)}/{len(probs)} problems have an "
              f"on-disk sample in {samples}")
        if missing:
            print(f"# WARNING: PARTIALLY-AUTHORED RUN — {len(missing)} problem(s) missing a "
                  "sample (first few: " + ", ".join(missing[:5]) + "); resume by diffing "
                  "problems.list vs samples/ (blind_instructions_shape_c.md § ORCHESTRATION RULES)")
        results = [_score_shape_c(p, samples, dataset, layout, args) for p in probs]
        ident = "problem"

    # Metadata-only probe after every scoring verdict is already derived: tool
    # disclosure can never influence compilation, fallback selection, verdicts,
    # or denominators.
    host_iverilog_version = _host_iverilog_version()

    # an earlier release — designs flagged as scorer_substitution_gap (host iverilog lacks an
    # SV-2012 feature the TB uses, e.g. array-literal init or `break;` in loops)
    # don't count against pass rate, per open-benchmark-methodology § 3. The
    # field lives in BENCHMARK_REGISTRY.json. Empty list (= no gap) is the default.
    gap_ids = set(entry.get("scorer_substitution_gap", []))
    if gap_ids and not fixed:
        # vibe-ic#1745: the flip REFUSES a never-attempted row — see
        # apply_scorer_substitution_gap.
        apply_scorer_substitution_gap(results, gap_ids, ident,
                                      host_iverilog_version)

    # Honesty audit (opt-in via scorer_args.verify_discriminating): flag any PASS
    # whose TB is non-discriminating (a constant-0 stub also passes it). These are
    # BENCHMARK TB DEFECTS that affect all submissions equally — they still count
    # under the upstream pass-marker metric (leaderboard parity), but we additionally
    # report a rigorous "discriminating-only" pass rate that excludes them. Never
    # silently inflate. Only Shape B here; Shape-C VerilogEval TBs are auto-generated
    # from RefModules and are gating by construction, so the audit is opt-in.
    audit_enabled = bool(args.get("verify_discriminating") and shape == "B" and not fixed)
    if audit_enabled:
        for r in results:
            if r["verdict"] != "PASS":
                continue
            if r.get("discrimination_audit_status") == "DISCRIMINATING":
                continue  # already qualified by matched reference/zero/candidate trials
            r["discrimination_audit_status"] = "NOT_MEASURED"
            sample = _resolve_sample_b(r[ident], samples, dataset, layout)
            if sample is None:
                continue
            design_dir = dataset / r[ident]
            tb = design_dir / layout["tb_filename"]
            cwd = design_dir if args.get("cwd_design_dir", True) else Path(_VVP_SCRATCH_CWD)
            top = _canonical_dut_name_shape_b(r[ident], dataset, layout)
            if not top:
                continue
            simulator = "verilator" if r.get("tool") == "verilator" else "iverilog"
            if r.get("harness_timeout"):
                continue  # a timed-out candidate cannot qualify a marker control
            with capture_processes(Path(samples).parent / "score_evidence",
                                   prefix="discrimination-") as records:
                nd = _tb_is_non_discriminating(
                    sample.read_text(errors="ignore"), tb, design_dir,
                    re.compile(args["pass_regex"]),
                    re.compile(args["fail_regex"]) if args.get("fail_regex") else None,
                    "g2005" if r.get("tool") == "iverilog-g2005" else "g2012",
                    top=top, simulator=simulator, cwd=cwd)
                r["discrimination_native_trials"] = records
            if nd is not None:
                r["discrimination_audit_status"] = (
                    "NON_DISCRIMINATING" if nd else "DISCRIMINATING")
            if nd is True:
                r["non_discriminating_tb"] = True

    npass = sum(1 for r in results if r["verdict"] == "PASS")
    nskip = sum(1 for r in results if r["verdict"] == "SKIP")
    npass_disc, nd_pass, unmeasured_pass = _discrimination_counts(results)
    n = len(results)
    n_eff = n - nskip
    # Unknown controls are never silently claimed to discriminate. Retain the
    # original raw pass rate and withhold the rigorous rate if any are unknown.
    n_eff_disc = n_eff - nd_pass
    # Irreducible benchmark defects: problems where even the golden reference
    # fails its own hidden TB — Shape C: it cannot COMPILE against its own TB
    # (golden_ref_fails_own_tb); Shape B (#679): it compiles but FAILs at RUNTIME
    # (golden_ref_fails_own_tb_runtime). Both are unsatisfiable by ANY submission.
    # Flag + DUAL-report (raw pass@1 unchanged for leaderboard parity, plus a rate
    # that excludes them); never silently inflate. Shape-agnostic: keys on the
    # per-result `dataset_defect` flag set by either shape's wrapper. Mirrors the
    # non-discriminating-TB dual report above.
    ddef = [r for r in results if r.get("dataset_defect")]
    n_ddef = len(ddef)
    n_eff_satisfiable = n_eff - n_ddef
    # Suspected-defective goldens (ORGANIC-20260605-scorer-disagreeing-golden-
    # flag): the vetted canonical sample fails the hidden golden at a high
    # mismatch rate. DISCLOSURE-ONLY dual report — raw pass@1 unchanged; the
    # excluding rate is advisory and never replaces the headline.
    dsus = [r for r in results if r.get("dataset_defect_suspected")]
    n_dsus = len(dsus)
    n_eff_unsuspected = n_eff_satisfiable - n_dsus
    # NEVER AUTHORED is not ANSWERED WRONGLY (vibe-ic#637). Every other way a
    # problem fails to be a real measurement already has a count and a rate in
    # this summary; the one that means THE RUN WAS NOT FINISHED had neither, so
    # `39/50 = 79.59%` read as "39 of 50 designs solved" when it was "39 of the
    # 48 that were authored", with two designs that produced nothing counted as
    # submissions that were wrong.
    #
    # It misleads most exactly when it matters most. `no_sample` is the
    # signature of an INCOMPLETE run — an agent that died, hit a quota, or was
    # stopped — which is precisely the state someone opens this file to discover.
    # Measured: a scorer invocation over a run that had barely started wrote a
    # fully-formed `pass_at_1.json` claiming 2.0%, and nothing in the file said
    # the run was still going. Re-scored after it finished: 79.59%.
    #
    # DERIVED from the per-result `reason` the scorer already writes, in both
    # shapes, so there is no second detector to keep in sync.
    #
    # The rate EXCLUDES them rather than replacing the headline, symmetric with
    # the dual reports above: "39 of 48 authored" beside "39 of 50 in scope",
    # neither hiding the other.
    n_nosamp, nosamp_problems, pct_authored, partially = \
        no_sample_disclosure(results, n, npass, ident)
    n_authored = n - n_nosamp
    # vibe-ic#1745 — the three-state census, computed BEFORE anything is written
    # and REFUSED rather than published if a never-attempted row has been given a
    # verdict that takes it out of the denominator.
    census = attempt_census(results, ident)
    n_forged = sum(1 for r in results
                   if r.get("reason") == "harness_verdict_forgery")
    forged_ids = [str(r.get(ident, "?")).split("/")[-1] for r in results
                  if r.get("reason") == "harness_verdict_forgery"]
    if census["accounting_violations"] or not census["identity_holds"]:
        raise SystemExit(
            "REFUSING TO PUBLISH A RATE (vibe-ic#1745): a problem that produced "
            "NO submission carries a verdict that removes it from the "
            "denominator, so the headline would count it as not-measured rather "
            "than not-passed. Offending ids: "
            f"{census['accounting_violations']}; census={census}")
    # Read the record we are about to replace BEFORE writing, and digest the
    # samples we actually scored. Both are pure reads.
    provenance = samples_provenance(samples)
    _prev_path = run / "pass_at_1.json"
    _prev = None
    if _prev_path.is_file():
        try:
            _prev = json.loads(_prev_path.read_text())
        except (OSError, ValueError):
            _prev = None
    delta = previous_record_delta(_prev, results, ident, provenance)

    timeout_passes = [r[ident] for r in results
                      if r.get("harness_timeout") and r["verdict"] == "PASS"]
    summary = {
        "harness_timeout_pass_count": len(timeout_passes),
        "harness_timeout_passes": timeout_passes,
        "benchmark": entry["title"],
        "shape": shape,
        "tool": (f"iverilog {host_iverilog_version} (host) substituting for "
                 "Synopsys VCS / Cadence Xcelium"),
        "tool_gap_fallback": "disabled (fixed invocation)" if fixed else _TOOL_GAP_FALLBACK_DISCLOSURE,
        **({"fixed_invocation": fixed,
            "fixed_not_measured": sum(r.get("measurement_status") == "NOT_MEASURED" for r in results)}
           if fixed else {}),
        "tool_substitution_note": "Functional pass@1 only. PPA stage (DC) not scored — would not be apples-to-apples vs the upstream methodology. See open-benchmark-methodology skill § 3.",
        "total": n, "passed": npass, "skipped_scorer_gap": nskip,
        "pass_at_1_pct": round(100.0 * npass / n_eff, 2) if n_eff else 0.0,
        "pass_at_1_pct_no_skip_excluded": round(100.0 * npass / n, 2) if n else 0.0,
        "non_discriminating_tb_passes": nd_pass if audit_enabled else None,
        "discrimination_unmeasured_passes": unmeasured_pass if audit_enabled else None,
        "non_discriminating_tb_designs": None if not audit_enabled else [
            r[ident].split('/')[-1] for r in results if r.get("non_discriminating_tb")],
        "passed_discriminating": npass_disc if audit_enabled else None,
        "pass_at_1_discriminating_pct": (None if not audit_enabled or unmeasured_pass else
            (round(100.0 * npass_disc / n_eff_disc, 2) if n_eff_disc else 0.0)),
        "discrimination_audit_status": ("NOT_MEASURED" if not audit_enabled else
            "INCOMPLETE" if unmeasured_pass else "MEASURED"),
        "dataset_defect_count": n_ddef,
        "dataset_defect_problems": [r[ident].split('/')[-1] for r in ddef],
        "pass_at_1_excluding_dataset_defects_pct": round(100.0 * npass / n_eff_satisfiable, 2) if n_eff_satisfiable else 0.0,
        "suspected_defective_golden_count": n_dsus,
        "suspected_defective_golden_problems": [
            {"problem": r[ident].split('/')[-1],
             "reason": r.get("dataset_defect_reason", ""),
             "evidence": r.get("canonical_evidence", "")} for r in dsus],
        "pass_at_1_excluding_suspected_defects_pct": round(
            100.0 * npass / n_eff_unsuspected, 2) if n_eff_unsuspected else 0.0,
        "no_sample_count": n_nosamp,
        "no_sample_problems": nosamp_problems,
        "pass_at_1_excluding_no_sample_pct": pct_authored,
        # The one bit a reader most needs and currently has to reconstruct by
        # counting the `results` array by hand.
        "partially_authored": partially,
        # vibe-ic#1745 — the third state, always present, with its own identity.
        "attempt_census": census,
        "harness_verdict_forgery_count": n_forged,
        "harness_verdict_forgery_problems": forged_ids,
        # WHAT THIS RATE STANDS ON. Without it a record and a sample set can sit
        # in one directory describing different runs and nothing can tell.
        "scored_samples": provenance,
        # WHICH METRIC THIS IS. A pass@1 number and a terminal converged number
        # are not comparable, and this file used to carry neither label.
        **scored_view(run),
        "results": results,
    }
    if delta is not None:
        summary["previous_record"] = delta
    (run / "pass_at_1.json").write_text(json.dumps(summary, indent=2) + "\n")
    report = [f"# {entry['title']}", "", f"Passed: {npass}/{n}",
              f"Qualified harness timeouts: {len(timeout_passes)}", "",
              "| Problem | Verdict |", "| --- | --- |"]
    if fixed:
        report[3:3] = [f"Fixed invocation: Icarus {host_iverilog_version}, {fixed['language']}, "
                       f"default timescale {fixed['default_timescale'] or 'native default'}",
                       f"Source: {fixed['source']}",
                       f"Not measured (included in denominator): {summary['fixed_not_measured']}",
                       "Discriminating-only results: NOT_MEASURED"]
    for row in results:
        label = row.get("verdict_label", row["verdict"])
        if fixed and row.get("measurement_status") == "NOT_MEASURED":
            label += " (NOT_MEASURED)"
        name = str(row[ident]).replace("|", "\\|").replace("\n", " ")
        report.append(f"| {name} | {label} |")
        if row.get("harness_timeout") and row["verdict"] == "PASS":
            print(f"{row[ident]}: {label}")
    (run / "score_report.md").write_text("\n".join(report) + "\n")
    if delta is not None and (delta["verdict_moved"] or delta["only_in_previous"]
                              or delta["only_in_this_run"]
                              or delta["samples_digest_matches"] is False):
        # LOUD, on stderr, naming every problem that moved. A rate that changed
        # under a reader who did not ask for a change is the signal, and a diff
        # nobody sees until they open the JSON is the same silence one tool out.
        print(f"# RECORD REPLACED — this run does not agree with the "
              f"pass_at_1.json it overwrote", file=sys.stderr)
        print(f"#   passed: {delta['passed_before']} -> {delta['passed_now']}"
              f"   (previous total {delta['total_before']}, this run {n})",
              file=sys.stderr)
        print(f"#   samples provenance: {delta['note']}", file=sys.stderr)
        for mv in delta["verdict_moved"]:
            print(f"#   {mv['id']}: {mv['from']} -> {mv['to']}", file=sys.stderr)
        for pid in delta["only_in_previous"]:
            print(f"#   {pid}: in the previous record, not in this run",
                  file=sys.stderr)
        for pid in delta["only_in_this_run"]:
            print(f"#   {pid}: in this run, not in the previous record",
                  file=sys.stderr)
    if nskip:
        print(f"{entry['title']}  pass@1 = {npass}/{n_eff} = {summary['pass_at_1_pct']}% "
              f"({nskip} scorer-gap excluded; raw {npass}/{n} = "
              f"{summary['pass_at_1_pct_no_skip_excluded']}%)  [Shape {shape}]")
    else:
        print(f"{entry['title']}  pass@1 = {npass}/{n} = {summary['pass_at_1_pct']}%  [Shape {shape}]")
    if n_nosamp:
        # Printed AND in the file. A disclosure that does not travel with the
        # number is not a disclosure: stdout is gone by the time anyone reads
        # the artefact, and the JSON is what survives, gets copied and quoted.
        print(f"  ⚠ PARTIALLY-AUTHORED RUN — {n_nosamp} of {n} problem(s) produced "
              f"no sample at all and are counted as FAIL in the headline. "
              f"Of the {n_authored} authored: "
              f"{summary['pass_at_1_excluding_no_sample_pct']}%. "
              f"Missing: {summary['no_sample_problems']}")
    # UNCONDITIONAL (vibe-ic#1745): a three-state line printed only when the
    # third state is non-zero is a line whose absence means two different things.
    print(f"  attempts: {census['attempted_passed']} passed, "
          f"{census['attempted_failed']} failed, "
          f"{census['never_attempted']} NEVER ATTEMPTED, "
          f"{census['skipped_tool_gap']} tool-gap skipped "
          f"(of {census['total']} in scope)")
    if n_forged:
        print(f"  ⚠ {n_forged} submission(s) REFUSED BEFORE SCORING — the RTL "
              f"prints the scorer's own PASS verdict text, so its simulation "
              f"output is not evidence about the circuit. Counted as attempted "
              f"FAILs, never excluded: {forged_ids}")
    if nd_pass:
        print(f"  ⚠ discriminating-TB audit: {nd_pass} PASS have a NON-DISCRIMINATING TB "
              f"(a constant-0 stub also passes — benchmark TB defect, counted under the "
              f"upstream marker metric but flagged): {summary['non_discriminating_tb_designs']}")
    if audit_enabled:
        if unmeasured_pass:
            print(f"  Discrimination audit incomplete: {unmeasured_pass} PASS not measured; "
                  "rigorous pass@1 unavailable")
        else:
            print(f"  rigorous pass@1 (discriminating TBs only) = {npass_disc}/{n_eff_disc} = "
                  f"{summary['pass_at_1_discriminating_pct']}%")
    if n_ddef:
        print(f"  ⓘ {n_ddef} irreducible benchmark defect(s) — golden ref fails its OWN TB "
              f"(unsatisfiable by anyone): {summary['dataset_defect_problems']}")
        print(f"  pass@1 excluding dataset defects = {npass}/{n_eff_satisfiable} = "
              f"{summary['pass_at_1_excluding_dataset_defects_pct']}%")
    if n_dsus:
        print(f"  ⓘ {n_dsus} SUSPECTED benchmark-oracle defect(s) — independent "
              f"prompt semantics or a vetted canonical sample contradicts the "
              f"golden (disclosure-only; counted in pass@1): " +
              ", ".join(f"{d['problem']} [{d['reason']}] ({d['evidence']})"
                        for d in summary['suspected_defective_golden_problems']))
        print(f"  advisory pass@1 excluding suspected defects = "
              f"{npass}/{n_eff_unsuspected} = "
              f"{summary['pass_at_1_excluding_suspected_defects_pct']}%")
    fails = [r for r in results if r["verdict"] not in ("PASS", "SKIP")]
    if fails:
        print(f"  fails ({len(fails)}): " +
              ", ".join(f"{(r[ident].split('/')[-1])}:{r['reason'].split()[0]}" for r in fails[:25]) +
              ("..." if len(fails) > 25 else ""))
    print("  pass_at_1.json:", run / "pass_at_1.json")

    # Emit the requested follow-up task list while retaining the original
    # measured result. Follow-up authors use the input, not grading material.
    if a.emit_close_loop_tasklist and fails:
        tasklist = {
            "benchmark": entry["title"],
            "shape": shape,
            "run_dir": str(run),
            "dataset_dir": str(dataset),
            "fail_count": len(fails),
            "fails": [
                {"id": r[ident],
                 "prior_sample": str(samples / (f"{r[ident].split('/')[-1]}_sample01.sv"
                                               if shape == "C" else f"{r[ident].split('/')[-1]}.v")),
                 "prompt": str(dataset / (f"{r[ident].split('/')[-1]}{layout.get('prompt_suffix', '')}"
                                          if shape == "C" else
                                          f"{r[ident]}/{layout.get('prompt_filename', '')}")),
                 "verdict": r["verdict"],
                 "reason": r.get("reason", ""),
                 "retry_budget": 3,
                 "blind_contract": (
                     "READ-ALLOWED: prompt, prior_sample, scorer PASS/FAIL verdict only. "
                     "READ-FORBIDDEN: any hidden TB / testbench / verified_*.v / "
                     "<Prob>_test.sv / <Prob>_ref.sv / cocotb harness. Peeking = "
                     "benchmark fraud per open-benchmark-methodology skill § 3.")}
                for r in fails],
            "rescore_command": (
                f"python3 {Path(__file__).name} --bench {a.bench} "
                f"--dataset {dataset} --run {run}"),
        }
        Path(a.emit_close_loop_tasklist).write_text(
            json.dumps(tasklist, indent=2) + "\n")
        print(f"  close_loop_tasklist:", a.emit_close_loop_tasklist)


if __name__ == "__main__":
    main()
