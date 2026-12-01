#!/usr/bin/env python3
"""transition_fault_atpg_run.py — REAL open-source TRANSITION-DELAY-FAULT (TDF)
ATPG via the forked vibeic/yosys SAT engine (launch-off-capture, 2-frame).

This CLOSES the long-standing "OSS has no delay-fault ATPG" gap. The stuck-at
producer (`fault_atpg_run.py`, AUCOHL/Fault) is a single-pattern combinational
engine and honestly records `transition.engine_limited=true` — it CANNOT
generate at-speed two-pattern tests. This program does, by reducing a
transition fault under full-scan launch-off-capture (LOC) to a STUCK-AT fault
on a TWO-TIME-FRAME UNROLLING of the combinational core and solving it with
Yosys `sat -prove`.

──────────────────────────────────────────────────────────────────────────
THE REDUCTION (proven, not hand-waved — see the PROOF block at bottom):

  A transition fault at line L under LOC == a stuck-at on a 2-frame unroll:
    frame-1 INITIALISES the fault site (the "from" value of the transition),
    frame-2 LAUNCHES the v->v̄ transition and is where the stuck-at is injected.
      slow-to-rise  (STR)  ⇒  SA0 in the launch frame, frame-1 init L=0
      slow-to-fall  (STF)  ⇒  SA1 in the launch frame, frame-1 init L=1

  Under LOC the primary inputs are HELD constant across the launch→capture
  at-speed window; the transition is created only by the flop-state change
  S1→S2 (frame-1 D  →  frame-2 Q). So the 2-frame unroll is:

     frame1 (good):  core(PI, Q=S1)              -> D=S2, PO1
     frame2 (good):  core(PI, Q=S2)              -> D2g,  PO2g
     frame2 (faulty):core(PI, Q=S2)  L stuck     -> D2f,  PO2f
     trig = OR over frame-2 pseudo-POs of (good != faulty)

  `sat -prove trig 0` proves trig can never be 1; a COUNTEREXAMPLE (SAT model)
  is the launch-capture 2-pattern that DETECTS the fault; UNSAT (proof holds)
  means the transition fault is REDUNDANT / undetectable. The frame-1 init
  value is imposed with `sat -set f1.<L> <init>` so a genuine v→v̄ transition
  is launched (not a mere stuck-at test).

  NOTE (empirical): the sequential-miter `sat -seq 2` form collapses under
  `prep` optimisation. The EXPLICIT 2-frame unroll (core instantiated 3×,
  frame1.D wired to frame2.Q) is reliable and is what this program builds.

──────────────────────────────────────────────────────────────────────────
FLOW (cut → enumerate → 2-frame unroll → sat -prove → grade):

  1. CUT  — reuse the combinational full-scan core: `fault cut` turns every
     DFF into a pseudo-PI (flop Q, named `<flop>`) + pseudo-PO (flop D, named
     `<flop>.d`). If phase2/stage2/dft/cut_netlist.v already exists (Step 11
     ran `fault_atpg_run` first) it is reused; otherwise `fault cut` is run.
  2. GATE-LEVELISE — read the design liberty AS LOGIC (`read_liberty
     -ignore_miss_func`, PDK-agnostic — no proprietary Verilog sim model
     needed), flatten the cut core to generic `$_*_` gates, opt_clean, and
     write flat_core.v. The surviving internal nets are the fault sites.
  3. ENUMERATE — 2 TDF faults per internal net (STR: SA0/init0, STF:
     SA1/init1). Stuck-at fault collapsing is inherited from the gate-level
     net set (one representative net per driver output). A DISCLOSED bounded
     sample is taken for large designs (never a SILENT cap — sampled_faults
     vs total_faults are both reported).
  4. UNROLL + SOLVE — build the explicit 3-instance LOC miter once, then per
     fault: copy the core, inject the launch-frame stuck-at with
     `connect -set`, flatten the miter, and run `sat -prove trig 0
     -set f1.<net> <init>`. SAT(model) → detected (2-pattern recorded);
     UNSAT → redundant; abort/timeout → UNDETECTED (fail-safe, never counted
     as detected).
  5. GRADE — measured TDF LOGIC coverage = detected/(sampled − redundant)
     (test coverage) and detected/sampled (fault coverage); both denominators
     disclosed. Writes reports/phase2/dft/transition_coverage.json.

FALSE-CLEAN-PROOF: a redundant or aborted fault is NEVER counted as detected
(only a `model found: FAIL!` SAT verdict counts). Proven by construction and
by the unit test's soundness fixture (a known-redundant fault ⇒ UNSAT/
undetected; a known-detectable fault ⇒ SAT/detected).

HONEST DISCLOSURE (written into the JSON): this is TDF **LOGIC** coverage
(the transition is launched AND observed at a scan-observable point); it is
**NOT at-speed timing-graded**. True at-speed path-delay-fault grading needs
OpenSTA K-longest-path sensitisation to prove the launched transition is on a
path slow enough to fail the rated cycle — a deferred, harder tier.

Usage:
    python3 transition_fault_atpg_run.py <project_dir> \\
        --clock clk \\
        [--netlist phase2/stage2/synth/spm_synth.v] \\
        [--cut-netlist phase2/stage2/dft/cut_netlist.v] \\
        [--liberty input/pdk/liberty/<pdk>_typ.lib] \\
        [--top spm] [--dff-cells DFFHQD1] \\
        [--floor 90] [--max-faults 400] [--json <out>]

Exit 0 = TDF logic coverage >= floor (or NOT_APPLICABLE: no sequential logic,
         established from the design's own Liberty — see below).
Exit 1 = TDF logic coverage below floor OR the ATPG could not run OR BLOCKED.
Exit 2 = usage / IO error.

NOT_APPLICABLE IS EARNED, NOT ASSUMED. A design self-skips only when its own
Liberty declares sequential cells and the netlist instantiates none of them. If
the Liberty cannot be reached, the design's sequential content was never
checked, and the verdict is BLOCKED (exit 1) — "we could not verify" — rather
than a NOT_APPLICABLE that reads downstream as a clean skip. If the design DOES
have sequential cells and the cut exposed none, that is ERROR: a scan-insertion
result of zero flops on a sequential design is a failure, not a skip.

The floor is enforced by the sibling gate `transition_coverage_check.py`; this
producer's own exit mirrors it for convenience but the gate is authoritative.
chip-AGNOSTIC — no design-specific knowledge.
"""
from __future__ import annotations

import vibeic_temp as _vtmp
import shlex

import argparse
import json
import math
import os
import random
import re
import subprocess
import sys
import time
from itertools import islice
from pathlib import Path
from typing import NamedTuple
from collections.abc import Sequence
from uuid import uuid4

LibertyInput = str | Sequence[str]

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import _watchdog as _wd  # noqa: E402  progress-stall supervision (v1.3.47)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _docker_watchdog as _dwd  # noqa: E402 — the ephemeral-container probe + reap
import _container_exec as _CE  # noqa: E402 — the ONE in-image route predicate

try:  # sibling module; programs/ is on sys.path when run as a script
    import _docker_memory as _dmem
except ImportError:  # pragma: no cover - packaged/flattened layouts
    from . import _docker_memory as _dmem  # type: ignore

try:
    import _path_layout as _pl  # type: ignore
except Exception:  # pragma: no cover - standalone fallback
    _pl = None

# Reuse the pinned EDA image + DFF auto-detection from the stuck-at producer so
# there is a SINGLE pinned `vibeic-eda:X.Y.Z` literal (tracked by
# tools/vibeic-eda/sync_image_version.py) — this file adds none of its own.
try:
    import fault_atpg_run as _far  # type: ignore
except Exception:  # pragma: no cover - path fallback
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fault_atpg_run as _far  # type: ignore


_PROGRAM = "transition_fault_atpg_run"
_VERSION = "1.0.0"

# Chosen TDF LOGIC-coverage floor. A few points below the 95 % stuck-at
# foundry bar because at-speed escapes are harder AND because this is a
# *logic* (not timing-graded) measurement — see the disclosure. Configurable.
TDF_LOGIC_FLOOR_DEFAULT = None

# The graded population never depends on host speed (owner 2026-11-20,
# vibe-ic#2051). Default = the FULL fault list. A sample exists only when it is
# declared -- by the project (`input/transition_atpg.json`, see
# `declared_atpg`) or by an explicit `--max-faults N` -- and it is then the same
# on every host (strided, or seeded when a fraction + seed is declared) and
# disclosed in the row. Likewise there is no per-fault SAT clock by default: the
# batch is supervised by forward progress only (`_run_in_docker`). A project
# that declares `per_fault_sat_seconds` gets `sat -timeout N`; a fault the
# solver leaves undecided under it is ABORTED (standard ATPG term), counted
# undetected, and the count is shown in the row.
DEFAULT_MAX_FAULTS = 0
DECLARATION_FILE = "input/transition_atpg.json"
_SETUP_MARKER = "VIBEICTDF_SETUP_DONE"
_END_MARKER = "VIBEICTDF_BATCH_DONE"
_FAULT_MARKER = re.compile(r"^VIBEICTDF (\S+) (\S+)$", re.M)
_SAT_TERMINALS = (
    "model found: FAIL!", "no model found: SUCCESS!",
    "Interrupted SAT solver: TIMEOUT!", "Timeout reached while solving.",
)

# ── external CDCL SAT solver for the ATPG prove (fork enhancement) ───────────
# The built-in ezMiniSAT (MiniSAT-2.2, 2008-era) that yosys `sat` uses by
# default TIMES OUT on the large 2-frame launch-off-capture miter CNFs this
# producer builds (measured on a real bit-serial core: ~5.5e5 vars / ~1.4e6
# clauses per fault; MiniSAT ~25 s/fault and ABORTs the hard cones at the
# per-fault timeout). A modern CDCL solver decides the SAME CNF in seconds — and
# reaches the UNSAT proofs MiniSAT never finishes, correctly classifying some
# "aborts" as REDUNDANT instead of leaving them undetected. The vibeic/yosys
# fork registers `kissat` and `cadical` as selectable `sat` backends (see
# kernel/register.cc ExtCdclSat); this producer selects one via
# `sat -select-solver <name>` WHEN the image provides it, and otherwise falls
# back to the built-in engine with no behaviour change. Preference order + a
# hard override are exposed via VIBEIC_ATPG_SAT_SOLVER
# (auto|kissat|cadical|minisat|none). chip/PDK/vendor-AGNOSTIC — pure CNF
# solving, no design knowledge.
_ATPG_SAT_SOLVER_PREFERENCE = ("kissat", "cadical")
_SAT_SOLVER_PROBE_CACHE: dict = {}

# ── size-scaled RECORDED ATPG budget ────────────────────────────────────────
# `_scaled_wall_budget` sizes the budget the stuck-at producer RECORDS and
# announces (fault_atpg_run, vibe-ic#2082): the caller's floor plus a per-flop
# term, capped. Since vibe-ic#2051 it stops nothing and sizes nothing -- it is
# never an input to which faults are graded (see DEFAULT_MAX_FAULTS).
# Chip/PDK/vendor-AGNOSTIC -- keyed ONLY on flop count.
WALL_PER_SCAN_FLOP = 3.0              # s/flop added above the floor (recorded)
WALL_BUDGET_MAX = 7200               # s -- cap on the RECORDED number only

_DISCLOSURE = (
    "TDF LOGIC coverage (each fault's transition is LAUNCHED in frame-1 and "
    "OBSERVED at a scan-observable frame-2 pseudo-PO via a real Yosys SAT "
    "proof); NOT at-speed timing-graded. True at-speed path-delay-fault "
    "grading needs OpenSTA K-longest-path sensitisation to prove the launched "
    "transition lies on a path slow enough to fail the rated cycle (deferred "
    "harder tier)."
)


# ══════════════════════════════════════════════════════════════════════════
# PURE helpers (unit-tested; no Docker, no IO)
# ══════════════════════════════════════════════════════════════════════════

_PORT_RE = re.compile(
    r'^\s*(input|output)\s+(\[[^\]]*\]\s*)?(\\?[^\s;]+)\s*;', re.MULTILINE)
_WIRE_RE = re.compile(
    r'^\s*wire\s+(\[[^\]]*\]\s*)?(\\?[^\s;]+)\s*;', re.MULTILINE)
_MODULE_RE = re.compile(r'^\s*module\s+(\\?[^\s(]+)', re.MULTILINE)


def esc_id(name: str) -> str:
    """Return `name` as a Verilog identifier safe for an instance-port
    connection. A bare name that already needs no escaping is returned as-is;
    a name containing a dot/backslash (e.g. the cut engine's `_392_.d`
    pseudo-PO) is emitted as an escaped identifier `\\name ` (trailing space
    is REQUIRED by Verilog to terminate an escaped id). Pure."""
    raw = name.lstrip('\\').rstrip()  # trailing space is an escaped-id delimiter
    if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_$]*', raw):
        return raw
    return "\\" + raw + " "


def _base_of_d(name: str) -> str | None:
    """A pseudo-PO is named `<base>.d` (the flop's D input, made observable by
    the scan cut). Return `<base>` or None. Pure."""
    n = name.lstrip('\\')
    return n[:-2] if n.endswith('.d') else None


def parse_cut_ports(verilog_text: str):
    """Classify the cut core's ports. Returns
        (top, prim_in, prim_out, pairs)
    where prim_in/prim_out are lists of (name, range_str) and pairs is a list
    of (base, pi_name, po_name) — the pseudo-PI (flop Q, name==base) matched
    to its pseudo-PO (flop D, name==`base.d`). Primary I/O are the ports that
    are NOT part of a pseudo pair. Pure. chip-AGNOSTIC."""
    mtop = _MODULE_RE.search(verilog_text)
    top = mtop.group(1).lstrip('\\') if mtop else "top"
    ins, outs = [], []
    for m in _PORT_RE.finditer(verilog_text):
        kind, rng, name = m.group(1), (m.group(2) or "").strip(), m.group(3)
        (ins if kind == "input" else outs).append((name, rng))
    pso = {}
    for name, _ in outs:
        b = _base_of_d(name)
        if b is not None:
            pso[b] = name
    inmap = {n.lstrip('\\'): n for n, _ in ins}
    pairs = [(b, inmap[b], pso[b]) for b in pso if b in inmap]
    pair_bases = {b for b, _, _ in pairs}
    prim_in = [(n, r) for n, r in ins if n.lstrip('\\') not in pair_bases]
    prim_out = [(n, r) for n, r in outs if _base_of_d(n) is None]
    return top, prim_in, prim_out, pairs


class _FaultSiteError(ValueError):
    pass


def _native_bits(value, context):
    if not isinstance(value, list) or any(
            type(bit) is not int and not (type(bit) is str and bit in ("0", "1", "x", "z"))
            for bit in value):
        raise _FaultSiteError(f"Invalid native bits for {context}.")
    return value


def enumerate_fault_sites(flat_verilog_text: str, native_module: dict) -> list[str]:
    """Return one scalar internal wire token per native cell-output bit."""
    if not isinstance(native_module, dict) or any(
            not isinstance(native_module.get(field), dict) for field in ("ports", "cells", "netnames")):
        raise _FaultSiteError("Native fault-site module needs ports, cells and netnames.")
    boundary, drivers = set(), set()
    for name, port in native_module["ports"].items():
        if not isinstance(port, dict):
            raise _FaultSiteError(f"Invalid native port {name}.")
        boundary.update(_native_bits(port.get("bits"), f"port {name}"))
    for name, cell in native_module["cells"].items():
        if not isinstance(cell, dict) or not isinstance(cell.get("connections"), dict):
            raise _FaultSiteError(f"Invalid native cell {name}.")
        directions = cell.get("port_directions")
        if not isinstance(directions, dict):
            raise _FaultSiteError(f"Missing native port directions for cell {name}.")
        for pin, value in cell["connections"].items():
            bits = _native_bits(value, f"cell {name} port {pin}")
            if directions.get(pin) not in ("input", "output", "inout"):
                raise _FaultSiteError(f"Missing native direction for cell {name} port {pin}.")
            if directions[pin] == "output":
                drivers.update(bit for bit in bits if type(bit) is int)
    sites = {}
    for m in _WIRE_RE.finditer(flat_verilog_text):
        rng, name = m.group(1), m.group(2)
        if rng:
            continue
        raw = name.removeprefix("\\")
        view = native_module["netnames"].get(raw)
        if not isinstance(view, dict):
            raise _FaultSiteError(f"Scalar wire {raw!r} is absent from the native fault-site module.")
        bits = _native_bits(view.get("bits"), f"wire {raw}")
        if len(bits) != 1:
            raise _FaultSiteError(f"Scalar wire {raw!r} does not identify one native bit.")
        bit = bits[0]
        if type(bit) is not int or bit not in drivers or bit in boundary:
            continue
        sites.setdefault(bit, name)
    return list(sites.values())


def enumerate_tdf_faults(nets: list[str]) -> list[tuple[str, str, str, str]]:
    """Two transition faults per net: (net, kind, stuck_value, init_value).
      STR (slow-to-rise): SA0 in launch frame, init 0  → 0→1 must be launched
      STF (slow-to-fall): SA1 in launch frame, init 1  → 1→0 must be launched
    Pure."""
    faults = []
    for n in nets:
        faults.append((n, "STR", "1'b0", "1'b0"))
        faults.append((n, "STF", "1'b1", "1'b1"))
    return faults


def sample_faults(faults: list, max_faults: int):
    """Deterministic, evenly-strided DISCLOSED sample. Returns
    (sampled_list, sampled_bool). When max_faults<=0 or >=len, returns all
    (sampled=False). The stride keeps the sample spread across the net order
    rather than truncating to a prefix. Pure."""
    total = len(faults)
    if max_faults <= 0 or total <= max_faults:
        return list(faults), False
    stride = total / float(max_faults)
    idx = sorted({int(i * stride) for i in range(max_faults)})
    return [faults[i] for i in idx], True


def declared_atpg(project: Path) -> dict:
    """What the PROJECT declares for transition ATPG, from `DECLARATION_FILE`.

    ``{"fault_sample": {"count": N} | {"fraction": f, "seed": s},
       "per_fault_sat_seconds": S}`` -- every key optional. A file no producer
    writes, so a user's declaration survives re-emits. Anything malformed is
    ignored (never guessed); the result names its source. Pure apart from the
    read."""
    try:
        doc = json.loads((project / DECLARATION_FILE).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    out = {}
    sample = doc.get("fault_sample")
    if isinstance(sample, dict):
        count, fraction, seed = sample.get("count"), sample.get("fraction"), sample.get("seed")
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            out["fault_sample"] = {"count": count}
        elif (isinstance(fraction, (int, float)) and not isinstance(fraction, bool)
              and 0 < fraction <= 1 and isinstance(seed, int) and not isinstance(seed, bool)):
            out["fault_sample"] = {"fraction": float(fraction), "seed": seed}
    budget = doc.get("per_fault_sat_seconds")
    if isinstance(budget, (int, float)) and not isinstance(budget, bool) and budget > 0:
        out["per_fault_sat_seconds"] = int(math.ceil(budget))
    if out:
        out["source"] = DECLARATION_FILE
    return out


def declared_sample(faults: list, declared: dict):
    """The declared sample: identical on every host. A count is the strided
    `sample_faults`; a fraction is a seeded draw kept in fault order. Pure."""
    if "count" in declared:
        return sample_faults(faults, declared["count"])
    size = max(1, round(len(faults) * declared["fraction"]))
    if size >= len(faults):
        return list(faults), False
    idx = sorted(random.Random(declared["seed"]).sample(range(len(faults)), size))
    return [faults[i] for i in idx], True


# A fatal yosys diagnostic. Yosys prints `ERROR: ...` and exits; nothing after
# it in the batch runs. Anchored at line-start so the word "error" inside a
# signal name, a path, or a cell name can never be mistaken for one.
_YOSYS_FATAL_RE = re.compile(r"^ERROR:[^\n]*", re.M)


def parse_sat_verdict(body: str) -> str:
    """Classify ONE Yosys `sat -prove` output block.
      'DET'        — `model found: FAIL!`  (proof of trig==0 failed → detecting
                     2-pattern found)
      'RED'        — `no model found: SUCCESS!` (proof holds → redundant)
      'TOOL_ERROR' — the block carries a fatal yosys `ERROR:`. The TOOL failed;
                     this is NOT a statement about the fault or the design.
      'ABORT'      — anything else (per-fault timeout / no verdict) → the fault
                     was attempted and left undecided → NOT detected.
    Pure. FALSE-CLEAN-PROOF: only an explicit `model found: FAIL!` is a
    detection; every ambiguous outcome is conservatively NOT a detection.

    Why TOOL_ERROR is not ABORT (measured, spm x gf180mcuD, v1.12.51): the
    per-fault marker is emitted BEFORE the `sat` command, so when yosys died on
    the FIRST fault with "No SAT model available for cell ..." the log held a
    marker with no verdict after it — scored ABORT, i.e. "attempted but left
    undecided". ABORT sits in the coverage DENOMINATOR, so ONE phantom abort
    made det+red+abort = 1, cleared the `no gradeable verdicts → ERROR` guard,
    and rendered a hard tool crash as "TDF test-coverage 0.0 %" — a graded
    DESIGN failure. A fault ATPG could not crack and a tool that could not run
    are different facts; only the first is about the design."""
    if "model found: FAIL" in body:
        return "DET"
    if "no model found: SUCCESS" in body:
        return "RED"
    if _YOSYS_FATAL_RE.search(body or ""):
        return "TOOL_ERROR"
    return "ABORT"


def _fatal_tool_message(log: str) -> str:
    """The fatal yosys `ERROR:` line(s) from a batch log, verbatim, for the
    operator. Empty string when the log carries none. Pure — quotes the tool,
    never paraphrases it into a design claim."""
    hits = _YOSYS_FATAL_RE.findall(log or "")
    return " | ".join(dict.fromkeys(h.strip() for h in hits))[:600]


def _extract_pattern(body: str, prim_in_names: list[str]) -> dict | None:
    """Pull the primary-input values of the detecting 2-pattern out of a
    `sat -show` block. Returns {name: binvalue} or None. Pure."""
    pat = {}
    for m in re.finditer(r'\\?([A-Za-z_][\w.$]*)\s+\d+\s+[0-9a-fA-Fx]+\s+([01xz]+)\s*$',
                         body, re.MULTILINE):
        name, binv = m.group(1), m.group(2)
        if name in prim_in_names:
            pat[name] = binv
    return pat or None


def coverage_math(detected: int, redundant: int, aborted: int) -> dict:
    """TDF coverage from raw verdict counts. Independently recomputable by the
    gate. Pure.

      sampled            = detected + redundant + aborted
      test_coverage_pct  = detected / (sampled - redundant)   [redundant
                            excluded from the denominator; aborted stays as
                            NOT-detected → conservative]
      fault_coverage_pct = detected / sampled
    Aborted faults are counted as undetected in BOTH ratios (never detected)."""
    sampled = detected + redundant + aborted
    testable = sampled - redundant
    test_cov = (100.0 * detected / testable) if testable > 0 else None
    fault_cov = (100.0 * detected / sampled) if sampled > 0 else None
    return {
        "sampled_faults": sampled,
        "detected": detected,
        "redundant": redundant,
        "aborted": aborted,
        "testable_faults": testable,
        "tdf_test_coverage_pct": test_cov,
        "tdf_fault_coverage_pct": (round(fault_cov, 4)
                                   if fault_cov is not None else None),
    }


def build_loc_miter(top: str, prim_in, prim_out, pairs,
                    faulty_suffix: str = "_f", *, targets=(), minimum_hits=1) -> str:
    """Emit the explicit LOC 2-frame unroll miter (pure — the whole point of
    the reliable-form note above). Instantiates the core three times:
      f1  (good)   : frame-1, free flop-init state on the pseudo-PI
      g2  (good)   : frame-2, pseudo-PI driven by f1's pseudo-PO  (LAUNCH)
      fb  (`<top>_f`): frame-2 FAULTY copy, same launched state
    Primary inputs are SHARED across the three (LOC holds PI constant). trig
    ORs every frame-2 pseudo-PO good-vs-faulty difference (flop D scanned out
    + primary POs both observable). Free miter inputs: primary inputs + one
    `<base>_q` per flop (the scanned-in init state S1). Multi-target queries
    count activated and observed copies using observers bound after flatten."""
    def cid(b):  # clean signal id per flop base
        return "s" + re.sub(r'\W', '_', b)

    copies = [(f"fb{i}", f"fbd{i}", f"_fb{i}") for i in range(len(targets))]
    if not targets:
        copies = [("fb", "fbd", "_fb")]
    L = []
    hdr = [n for n, _ in prim_in] + [cid(b) + "_q" for b, _, _ in pairs] + ["trig"]
    L.append("module miter(" + ", ".join(hdr) + ");")
    for n, r in prim_in:
        L.append(f"  input {r + ' ' if r else ''}{n};")
    for b, _, _ in pairs:
        L.append(f"  input {cid(b)}_q;")
    L.append("  output trig;")
    for b, _, _ in pairs:
        faulty = ", ".join(f"{cid(b)}_{dsuf}" for _, dsuf, _ in copies)
        signals = f"{cid(b)}_f1d, {cid(b)}_g2d"
        if targets:
            L.append(f"  (* keep *) wire {signals};")
            L.append(f"  wire {faulty};")
        else:
            L.append(f"  wire {signals}, {faulty};")
    for n, r in prim_out:
        faulty = ", ".join(n + posuf for _, _, posuf in copies)
        width = r + " " if r else ""
        if targets:
            L.append(f"  (* keep *) wire {width}{n}_g2, {n}_f1;")
            L.append(f"  wire {width}{faulty};")
        else:
            L.append(f"  wire {width}{n}_g2, {faulty}, {n}_f1;")

    def instance(mod, iname, q_of, dsuf, posuf):
        c = [f".{n}({n})" for n, _ in prim_in]
        for b, pi, po in pairs:
            c.append(f".{esc_id(pi)}({q_of(b)})")
            c.append(f".{esc_id(po)}({cid(b)}_{dsuf})")
        for n, _ in prim_out:
            c.append(f".{n}({n}{posuf})")
        L.append(f"  {mod} {iname} (" + ", ".join(c) + ");")

    instance(top, "f1", lambda b: cid(b) + "_q", "f1d", "_f1")       # frame1 good
    instance(top, "g2", lambda b: cid(b) + "_f1d", "g2d", "_g2")     # frame2 good (launched)
    hits = []
    for index, (name, dsuf, posuf) in enumerate(copies):
        instance(top + faulty_suffix, name, lambda b: cid(b) + "_f1d", dsuf, posuf)
        terms = [f"({cid(b)}_g2d ^ {cid(b)}_{dsuf})" for b, _, _ in pairs]
        terms += [f"(|({n}_g2 ^ {n}{posuf}))" for n, _ in prim_out]
        difference = " | ".join(terms) if terms else "1'b0"
        if targets:
            # Yosys connects this observer to the named frame-1 net after flatten.
            initial = targets[index][3]
            L.append(f"  wire __tdf_init_{index};")
            L.append(f"  wire __tdf_hit_{index} = (__tdf_init_{index} == {initial}) & ({difference});")
            hits.append(f"__tdf_hit_{index}")
        else:
            L.append(f"  assign trig = {difference};")
    if targets:
        if minimum_hits == 2:
            # Saturate each subtree at two rather than building a full popcount.
            def count_two(first, end):
                if end - first == 1:
                    return hits[first], "1'b0"
                middle = (first + end) // 2
                left, left_pair = count_two(first, middle)
                right, right_pair = count_two(middle, end)
                any_hit, pair = f"__tdf_any_{first}_{end}", f"__tdf_pair_{first}_{end}"
                L.append(f"  wire {any_hit} = {left} | {right};")
                L.append(f"  wire {pair} = {left_pair} | {right_pair} | ({left} & {right});")
                return any_hit, pair

            _, pair = count_two(0, len(hits))
            L.append(f"  assign trig = {pair};")
        else:
            width = len(hits).bit_length()
            terms = [f"{{{width - 1}'b0, {hit}}}" if width > 1 else hit for hit in hits]
            L.append(f"  assign trig = ({' + '.join(terms)}) >= {width}'d{minimum_hits};")
    L.append("endmodule")
    return "\n".join(L) + "\n"


# ══════════════════════════════════════════════════════════════════════════
# Docker / Yosys execution (impure)
# ══════════════════════════════════════════════════════════════════════════

def _as_text(v) -> str:
    """Coerce a subprocess output (str, bytes, or None) to str. Pure."""
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return str(v)


#: Announced ONCE per process, so a transcript records which route the
#: at-speed engine took without one line per tool call.
_LOCAL_TDF_ROUTE_ANNOUNCED = False


def _announce_local_tdf_route(project: Path) -> None:
    """Say, once, that the at-speed engine is running on this filesystem.

    Deliberately does NOT name `_far.DOCKER_IMAGE`: in-image that constant is
    whatever `_resolve_docker_image` fell back to when the registry was
    unreachable, so printing it would put an image that was never started —
    and the WRONG one — into the transcript. The same reasoning as
    `fault_atpg_run._announce_local_atpg_route`, which is why the wording
    matches it."""
    global _LOCAL_TDF_ROUTE_ANNOUNCED
    if _LOCAL_TDF_ROUTE_ANNOUNCED:
        return
    _LOCAL_TDF_ROUTE_ANNOUNCED = True
    import shutil as _sh
    print("[dft] EXEC ROUTE = LOCAL: no docker client on PATH, so the "
          "at-speed ATPG engine runs on THIS filesystem (yosys=%s) instead of "
          "in a sibling container. The project is read at %s, not at %s."
          % (_sh.which("yosys") or "NOT ON PATH", project, _far._WORK_MOUNT),
          file=sys.stderr)


def _run_in_docker(project: Path, shell_cmd: str, timeout: int,
                   pdk_dir: Path | None = None,
                   extra_mounts: list[tuple[str, str]] | None = None,
                   stall_grace_s: float | None = None,
                   ) -> tuple[int, str, str]:
    """Run a shell command inside vibeic-eda with project mounted at /work and
    yosys/fault on PATH. Reuses the pinned image from fault_atpg_run.

    extra_mounts: additional (host, container) bind mounts — used when a
    liberty/PDK file resolves (via symlink) to a path OUTSIDE the project, so
    a fresh `docker run -v project:/work` container can still read it.

    `timeout` is the caller's declared BUDGET and it terminates nothing
    (vibe-ic#2051): it is passed to the supervisor as `hard_ceiling_s`, which
    announces the crossing once and keeps supervising.

    `stall_grace_s` is a DIFFERENT quantity — the stillness window, how long
    every readable forward-progress signal may sit flat before the job is
    called hung. Unset it is `_watchdog`'s calibrated default. The two used to
    be the same number (vibe-ic#2113 O2); see the launch below for what that
    cost in each direction."""
    # A unique --name so that if the watchdog's stall kill fires we can REAP
    # the container: killing the `docker run` CLIENT leaves the yosys process
    # inside the container orphaned and burning a full CPU indefinitely
    # (observed). Naming it lets the kill handler `docker rm -f` the orphan by
    # IDENTITY, never by matching a command line.
    cname = _dwd.ephemeral_container_name("vibeic_tdf")
    # THE MOUNT TABLE, built ONCE and used by BOTH routes: `-v` on the
    # container route, and the local rewrite below. Held as
    # (container_mount, host_path) — the direction `localise_mounted_paths`
    # reads — so the two can never disagree about which host file a given
    # container-absolute argument means.
    mounts: list[tuple[str, str]] = [(_far._WORK_MOUNT, str(project))]
    for host, ctr in (extra_mounts or []):
        mounts.append((str(ctr), str(host)))
    if pdk_dir is not None and pdk_dir.exists():
        mounts.append((_far._PDK_MOUNT, str(pdk_dir)))
    preamble = (
        "export FAULT_IVERILOG=/foss/tools/iverilog/bin/iverilog && "
        "export FAULT_YOSYS=/foss/tools/bin/yosys && "
        "export PATH=/foss/tools/yosys/bin:/foss/tools/iverilog/bin:"
        "/foss/tools/bin:$PATH && "
        "export LD_LIBRARY_PATH=/foss/tools/iverilog/lib:${LD_LIBRARY_PATH:-} && "
    )

    # ── LOCAL ROUTE (vibe-ic#2063 RB2-07) ────────────────────────────────
    # THIS FUNCTION IS THE THIRD `docker run` SURFACE IN THIS REPO, and it is
    # the ONLY route the at-speed producers have: DT1 calls it six times and
    # `path_delay_fault_atpg_run` (DT2) calls it twice, so when it cannot
    # start a container NOTHING at-speed is graded.
    #
    # `_container_exec.no_container_route()` is the one definition of "can
    # this process reach any container at all", and it is False in exactly one
    # situation that matters here: the flow is running INSIDE the EDA image,
    # where there is no docker client on PATH — and where yosys, iverilog and
    # fault are all sitting on this very filesystem at the absolute paths the
    # preamble above already exports. MEASURED 2026-09-06 (lane rbsub2,
    # subservient through the front door, in-image): every call through here
    # returned `127 docker binary not found in PATH` while the stuck-at
    # producer beside it — taught the same route on the same day — routed
    # locally and graded. Two producers of the same family disagreeing about
    # whether a step can run is the defect; the coverage numbers that follow
    # are downstream of it.
    #
    # THE IMAGE IT WOULD START IS THE IMAGE IT IS ALREADY IN, so this is the
    # same build, not a substitution — the identical argument
    # `fault_atpg_run._run_docker` records for its own local branch.
    #
    # Nothing about the container route changes: with a docker client present
    # the argv below is byte-identical to what it has always been.
    _ceiling_crossed: list = []

    def _ceiling_notice(elapsed_s: float) -> None:
        """Called ONCE, at the crossing, by the supervisor. The job continues."""
        _ceiling_crossed.append(round(float(elapsed_s), 1))
        print(f"[transition_fault_atpg_run] RECORDED CEILING CROSSED at "
              f"{_ceiling_crossed[0]}s (declared budget {float(timeout):g}s). "
              f"The job is still making forward progress and is NOT stopped: "
              f"the budget is a record, not a terminator (vibe-ic#2051, "
              f"vibe-ic#2113).", flush=True)

    if _CE.no_container_route():
        _announce_local_tdf_route(project)
        local_cmd = ["bash", "-c",
                     _CE.localise_mounted_paths(preamble + shell_cmd, mounts)]
        # The engine IS a descendant on this route, so the watchdog's DEFAULT
        # host CPU probe reads it directly and the default kill reaches the
        # whole process group. The ephemeral-container probe and reap below
        # would both be addressing a container that was never created.
        # THE SAME BUDGET/GRACE SEPARATION AS THE CONTAINER ROUTE BELOW
        # (vibe-ic#2113 O2). This surface arrived with vibe-ic#2063 after that
        # fix was written, carrying `stall_grace_s=float(timeout)` — the very
        # shape O2 removes — so the producer would have shipped the fix on the
        # route that needs a docker client and NOT on the route that runs
        # in-image, which is the only one #2063 exists to serve. One contract,
        # both surfaces; `_far._atpg_supervision_kw` is the single spelling.
        # A throwaway cwd, as the container route has (F35): the engine
        # writes relative to `.`, and the caller's cwd is not its scratch.
        with _CE.local_engine_cwd() as scratch:
            res = _wd.run_host_supervised(
                local_cmd, cwd=scratch,
                **_far._atpg_supervision_kw(float(timeout), _ceiling_notice,
                                            stall_grace_s))
        if res.outcome == "launch_error":
            return 127, "", "bash not found in PATH"
        return res.rc, res.out, _CE.annotate_local_exec(res.rc, res.err,
                                                        tag="tdf")

    docker_cmd = [
        "docker", "run", *_vtmp.docker_mounts(), "--rm", "--name", cname,
        *_dmem.docker_memory_flags(),
        "--entrypoint", "bash",
        "-v", f"{project}:/work",
    ]
    for host, ctr in (extra_mounts or []):
        docker_cmd += ["-v", f"{host}:{ctr}"]
    if pdk_dir is not None and pdk_dir.exists():
        docker_cmd += ["-v", f"{pdk_dir}:/pdk"]
    docker_cmd += [_far.docker_image(), "-c", preamble + shell_cmd]

    # THE PROBE AND THE REAP AN EPHEMERAL `docker run` NEEDS, both taken from
    # `_docker_watchdog` rather than written here (vibe-ic#2082). They were
    # authored in this file, for this defect; the stuck-at producer needed the
    # identical pair, and two copies of a supervision probe is how the two
    # engines drift apart -- the same reasoning that already made
    # `_scaled_wall_budget` and `parse_cut_ports` imports rather than copies.
    #
    # MOVING IT ALSO FIXED IT, and the defect was in the copy this file
    # shipped: the probe returned None whenever `cat /proc/[0-9]*/stat` exited
    # non-zero, which it does whenever ANY pid in the container vanishes
    # mid-read -- measured at 7 of 12 looks against a real engine, each of those
    # looks carrying 27-38 kB of good stat lines that were discarded. So this
    # producer's CPU signal has been unavailable most of the time, leaving the
    # supervision resting on captured OUTPUT alone during exactly the long
    # silent solve this probe was written to see. See the helper for the
    # measurement.

    # PROGRESS supervision, not a runtime guess (v1.3.47 / owner directive).
    #
    # A BUDGET IS NOT A GRACE (vibe-ic#2113 O2). `timeout` used to be spent as
    # `stall_grace_s`, and the two are different quantities that happened to
    # share one number:
    #
    #   * the BUDGET is how long the caller expected the job to need. Its
    #     caller is `_run_batch`, which passes `max(30, int(wall))` where
    #     `wall = _scaled_wall_budget(timeout, scan_flops)` — a size-scaled
    #     number that starts at 1800 s. Since vibe-ic#2051 it stops nothing;
    #     it is RECORDED, announced once at the crossing, and the job runs on.
    #   * the GRACE is the STILLNESS WINDOW: how long every readable
    #     forward-progress signal may sit flat before the job is called hung.
    #     It is not a runtime bound — a job that is progressing resets it at
    #     every look and can never reach it, at any value.
    #
    # Spending one as the other cost BOTH. The declared budget was recorded
    # NOWHERE, so a reader could not tell a run that crossed it from one that
    # never came near; and the stillness window silently became whatever the
    # budget happened to be — 1800 s and up for the SAT batch, 120 s for the
    # solver probe — so the number that decides "is this job hung" was never
    # anybody's answer to that question. They are threaded separately now.
    #
    # `stall_grace_s` left unset is `_watchdog`'s calibrated default. DIRECTION
    # OF THE CHANGE, stated rather than left to be discovered: for the short
    # probes that passed a small `timeout` the stillness window gets LONGER,
    # which can only delay the reap of a genuinely hung probe — never cut a
    # working one, which is the failure this whole class exists to remove.
    #
    # The kwargs are built by `fault_atpg_run._atpg_supervision_kw` rather than
    # spelled here, for the reason the probe and the reap above are imported
    # and not copied: two spellings of one supervision contract is how the two
    # producers drift apart.
    res = _wd.run_host_supervised(
        docker_cmd,
        kill=_dwd.ephemeral_container_reap(cname),
        cpu_probe=_dwd.ephemeral_container_cpu_probe(cname),
        **_far._atpg_supervision_kw(float(timeout), _ceiling_notice,
                                    stall_grace_s))
    if res.outcome == "launch_error":
        return 127, "", "docker binary not found in PATH"
    # On a stall the partial stdout yosys emitted before the kill is still
    # SALVAGED (it is captured to a file, not lost with the exception), so the
    # COMPLETED-fault PREFIX can still be graded. `res.rc` is then the
    # watchdog's own distinct RC_STALLED, never the old wall-clock 124, so a
    # reader can tell "no forward progress for the whole grace window" from
    # "the runtime guess was too small".
    return res.rc, res.out, res.err


def _ensure_cut(project: Path, netlist_rel: str, cut_rel: str, clock: str,
                dff_cells: str | None, pdk_dir: Path | None,
                timeout: int,
                liberty_sequential: "set | None" = None) -> tuple[bool, str]:
    """Reuse phase2/stage2/dft/cut_netlist.v if present, else run `fault cut`.
    Returns (ok, message).

    `liberty_sequential` — the set of cells the design's OWN Liberty declares to
    have an `ff` group. Supplying it makes both the cut-validity check and the
    `--dff` list name-independent: whichever cells the netlist instantiates that
    the library calls sequential ARE the flops, however they happen to be
    spelled. Without it the caller falls back to name matching, which is a
    guess about the library's spelling conventions."""
    cut_abs = project / cut_rel
    if cut_abs.exists() and cut_abs.stat().st_size > 0:
        # Only reuse a REAL full-scan cut. TWO ways an existing file fails to be
        # one, and BOTH must force a regenerate — else a SEQUENTIAL design
        # silently scores 0 pseudo-PI/PO pairs, which the producer can only read
        # as a NOT_APPLICABLE / ENGINE_LIMITED self-skip the coverage gate cannot
        # distinguish from a real one (gaming):
        #   (a) it still instantiates flop cells — a prior run cut with the wrong
        #       --dff seed, so `fault cut` cut NOTHING (residual flops present);
        #   (b) it instantiates NO flops AND exposes 0 pseudo-PI/PO pairs while
        #       the SOURCE netlist DOES have flops — a DEGENERATE/empty cut (e.g.
        #       taken from the GENERIC pre-map netlist whose `$_DFF_*` primitives
        #       `fault cut` cannot detect, leaving the flops neither cut NOR
        #       present, or a cut written before the tech-mapped netlist existed).
        #       A real full-scan cut of a sequential design ALWAYS carries one
        #       `.d/.q` pair per flop.
        # A genuinely combinational source legitimately yields 0 pairs — reused.
        # chip/PDK-AGNOSTIC: the flop set comes from the design's own Liberty.
        _cut_text = cut_abs.read_text(errors="replace")
        _cut_has_flops = bool(_far.detect_dff_cells(_cut_text, liberty_sequential))
        try:
            _, _, _, _cut_pairs = parse_cut_ports(_cut_text)
        except Exception:
            _cut_pairs = []
        _src_seq = False
        if not _cut_has_flops and not _cut_pairs:
            try:
                _src_seq = bool(_far.detect_dff_cells(
                    (project / netlist_rel).read_text(errors="replace"),
                    liberty_sequential))
            except OSError:
                _src_seq = False
        if not _cut_has_flops and (_cut_pairs or not _src_seq):
            return True, (f"reused existing cut netlist: {cut_rel} "
                          f"({len(_cut_pairs)} scan pair(s))")
        if _cut_has_flops:
            print(f"{_PROGRAM}: existing {cut_rel} still has flop cells → not a "
                  f"real cut, regenerating", file=sys.stderr)
        else:
            print(f"{_PROGRAM}: existing {cut_rel} exposes 0 scan pairs on a "
                  f"sequential design → degenerate cut, regenerating from "
                  f"{netlist_rel}", file=sys.stderr)
    # Auto-detect the flop cells from the mapped netlist (union with any seed).
    try:
        ntext = (project / netlist_rel).read_text(errors="replace")
    except OSError as exc:
        return False, f"cannot read netlist {netlist_rel}: {exc}"
    detected = _far.detect_dff_cells(ntext, liberty_sequential)
    cells = _far.merge_dff_cells(dff_cells, detected) or (dff_cells or "DFFHQD1")
    cut_abs.parent.mkdir(parents=True, exist_ok=True)
    cmd = (f"fault cut --output /work/{cut_rel} --dff {cells} "
           f"--clock {clock} /work/{netlist_rel}")
    ec, out, err = _run_in_docker(project, cmd, timeout=timeout, pdk_dir=pdk_dir)
    if ec != 0 or not cut_abs.exists():
        return False, f"fault cut failed (exit {ec}): {(out + err)[-400:]}"
    return True, f"ran fault cut (--dff {cells})"


def _tdf_pre_flatten_script(liberty_ctr: "str | list[str]", cut_rel: str,
                            top: str, flat_rel: str) -> str:
    """Build the yosys pre-flatten script for the TDF miter core (pure/testable).

    v1.4.39 (ic2-sha256 sha256 DT1 floor): `proc; memory_collect; memory_map` run
    BEFORE `flatten`. A cut netlist bearing a K-ROM `$mem_v2` (e.g. sha256's
    round-constant ROM) still carries a `$proc`/`$mem_v2` cell, so a bare
    `flatten` aborts with "Found processes in selected module" and the TDF run
    ERRORs. `proc` lowers processes; `memory_collect; memory_map` map the memory
    to logic, so the miter core flattens to generic `$_*_` gates. Same recipe as
    the #155 LEC memory_map fix; a no-op on memory-less designs (the passes just
    find nothing to legalize). `flatten -separator _` keeps inlined pin nets as
    CLEAN ids so `sat -set`/`connect` can reference every fault site.

    `liberty_ctr` may be a list: a padded top needs its IO library as well as
    the standard cells, and every library is read the same way."""
    libraries = [liberty_ctr] if isinstance(liberty_ctr, str) else liberty_ctr
    return (
        "".join(f"read_liberty -ignore_miss_func {lib}\n" for lib in libraries)
        + f"read_verilog /work/{cut_rel}\n"
        f"hierarchy -top {top}\n"
        "proc\n"
        "memory_collect\n"
        "memory_map\n"
        "flatten -separator _\n"
        "opt_clean\n"
        f"write_verilog -noattr /work/{flat_rel}\n"
    )


# ══════════════════════════════════════════════════════════════════════════
# Gate-levelisation post-condition
# ══════════════════════════════════════════════════════════════════════════
# A `read_liberty` of a library that contains NONE of the netlist's cells is
# NOT an error to yosys: read_liberty succeeds, flatten succeeds, exit code is
# 0, and the file is written — and the "gate-levelised" core is still the
# ORIGINAL blackbox instantiations, with no functional model behind any of
# them. The step then reports success, and the ATPG dies much later inside
# `sat` with "No SAT model available for cell <inst> (<type>)".
#
# Measured (spm x gf180mcuD, v1.12.51): the flow resolved a sky130 Liberty for
# a gf180mcu design, `_gate_levelise` returned ok, and the written core held
# 197 unresolved gf180 blackboxes and 0 resolved gates. With the design's OWN
# Liberty the same cut netlist levelises to 1431 pure `assign`s and 0
# instantiations. Both yosys runs exit 0. Exit code and file existence — the
# only two things the step checked — cannot tell those two outcomes apart, so
# the step must verify its OWN output.
#
# chip/PDK/vendor-AGNOSTIC: keyed on yosys's own generic-cell vocabulary (a
# RESOLVED cell is inlined to `assign`s and/or `$_*_` primitives, both of which
# are `$`-prefixed or gone entirely), never on a library or cell name — the
# same vocabulary `_GENERIC_SEQ_PRIM_RE` below already keys on.
_INSTANCE_RE = re.compile(
    r"^[ \t]*(\\?[A-Za-z_$][\w$]*)[ \t]+(\\?[\w$\[\]:.]+)[ \t]*\(", re.M)

# Verilog keywords that can lead a `<word> <word> (` line without being a cell
# instantiation. Excluded by NAME so a library cell can never be mistaken for
# one of them (no library literal is involved either way).
_VERILOG_NON_INSTANCE_LEAD = frozenset({
    "module", "endmodule", "input", "output", "inout", "wire", "reg",
    "assign", "always", "initial", "parameter", "localparam", "defparam",
    "function", "task", "generate", "endgenerate", "if", "else", "case",
    "casex", "casez", "for", "while", "repeat", "integer", "genvar",
})


# YOSYS WRITES ITS OWN COMMENTS INTO THE NETLIST IT GENERATES, and one of the
# two forms lands in the middle of a cell-instance line. `synth_netlist_check`
# recorded that at v0.1.32 while fixing the same blind spot one gate over:
# DFF-heavy designs emit `$_DFF_PN0_ /* _04_ */ s4_reg (`, which its
# `CELL_INST_RE` never matched -> false TOO_FEW_CELLS / total_cells=0.
#
# `_INSTANCE_RE` below wants `<type> <name> (` and has exactly the same blind
# spot: a comment between the type and the name breaks the match, so an
# UNRESOLVED cell on such a line reads as ABSENT. MEASURED on this function
# before this was written:
#
#     and3_1 _392_ (                -> {'and3_1': 1}   refused, correctly
#     and3_1 /* _04_ */ _392_ (     -> {}              accepted as levelised
#
# The second is the DT1 defect coming back through its own post-condition: the
# step reports levelisation succeeded, and the ATPG then dies inside `sat` with
# "No SAT model available for cell", which is the crash this whole guard exists
# to stop being rendered as a coverage number.
#
# BLANKED, NOT DELETED, AND NEWLINES ARE KEPT. `_INSTANCE_RE` is `re.M` and
# anchors on `^`, so removing characters would move line starts, and deleting a
# multi-line comment would splice two unrelated lines into one that can match.
# Length-preserving for the same reason `_prose_polarity.blank_bracketed` is.
_HDL_COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)


def strip_comments(verilog_text: str) -> str:
    """`verilog_text` with every Verilog comment blanked to spaces.

    Line structure and every offset are preserved; only the comment BYTES go.
    Pure — no I/O, no library name, no chip literal."""
    return _HDL_COMMENT_RE.sub(
        lambda m: "".join(c if c == "\n" else " " for c in m.group(0)),
        verilog_text or "")


def unresolved_cell_types(flat_verilog_text: str) -> dict:
    """Cell TYPES still instantiated as BLACKBOXES in a gate-levelised core.

    After `read_liberty` + `flatten` + `opt_clean`, a cell the Liberty MODELLED
    is gone: it has been inlined to `assign`s / `$_*_` generic primitives. A
    cell the Liberty did NOT model survives verbatim as an instantiation of its
    library type — it has no function behind it, and `sat` cannot import it.

    Returns {cell_type: instance_count} for every surviving non-generic type;
    an empty dict means levelisation actually levelised. Pure — no I/O, no
    library name, no chip literal.

    COMMENTS ARE BLANKED FIRST. Yosys puts its own `/* <name> */` between the
    cell type and the instance name, and a cell hidden behind one used to read
    as absent — see `strip_comments` above for the measured pair.
    """
    out: dict = {}
    for m in _INSTANCE_RE.finditer(strip_comments(flat_verilog_text)):
        ctype = m.group(1)
        if ctype in _VERILOG_NON_INSTANCE_LEAD:
            continue
        # yosys generic/internal cells (`$_AND_`, `$paramod...`, `\$_DFF_P_`)
        # ARE resolved logic the SAT solver models natively.
        if ctype.lstrip("\\").startswith("$"):
            continue
        out[ctype] = out.get(ctype, 0) + 1
    return out


def levelisation_failure_reason(flat_verilog_text: str, liberty: str) -> str:
    """"" if the core is fully levelised, else an operator-actionable message
    naming the Liberty that was read and the cell types it did not model.

    This is the message that must reach the operator INSTEAD of a coverage
    number: "the library could not model these cells" is a statement about the
    TOOL SETUP; "this design has 0 % at-speed coverage" is a statement about the
    DESIGN. Only one of them was true. Pure."""
    unresolved = unresolved_cell_types(flat_verilog_text)
    if not unresolved:
        return ""
    types = sorted(unresolved, key=lambda k: (-unresolved[k], k))
    shown = ", ".join(f"{t} x{unresolved[t]}" for t in types[:6])
    more = f" (+{len(types) - 6} more types)" if len(types) > 6 else ""
    return (
        f"gate-levelisation did not levelise: the flattened core still "
        f"instantiates {sum(unresolved.values())} cell(s) of {len(types)} "
        f"type(s) that the Liberty did not model -- {shown}{more}. The Liberty "
        f"read was {liberty}; it models none of this netlist's cells, so no "
        f"functional model exists behind them and the SAT engine cannot import "
        f"them. This is a LIBRARY/PDK SELECTION failure of the tool setup, NOT "
        f"a measurement of the design: pass --liberty for the library these "
        f"cells come from. NO at-speed coverage can be computed from this core "
        f"and none is reported.")


def _local_script(project: Path, text: str, pdk_dir=None, extra_mounts=None) -> str:
    if not _CE.no_container_route():
        return text
    mounts = [("/work", str(project))]
    mounts.extend((str(container), str(host)) for host, container in extra_mounts or [])
    if pdk_dir is not None:
        mounts.append(("/pdk", str(pdk_dir)))
    return _CE.localise_mounted_paths(text, mounts)


def _native_fault_module(project: Path, flat_rel: str, top: str,
                         timeout: int, pdk_dir: Path | None = None, *, scalarize=False) -> dict:
    directory = (project / flat_rel).parent / ("sites-" + uuid4().hex)
    json_path = directory / "core.json"
    script_path = directory / "core.ys"
    log_path = directory / "native.log"
    try:
        directory.mkdir()
        script = (f"read_verilog /work/{flat_rel}\n"
                  f"hierarchy -top {top}\n"
                  + ("techmap\nopt_clean\n" if scalarize else "")
                  + f"write_json /work/{json_path.relative_to(project).as_posix()}\n")
        script_path.write_text(_local_script(project, script, pdk_dir))
    except OSError as exc:
        raise _FaultSiteError(f"Cannot prepare native fault-site inventory: {exc}") from exc
    command = "yosys " + shlex.quote("/work/" + script_path.relative_to(project).as_posix())
    code, out, err = _run_in_docker(project, command, timeout=timeout, pdk_dir=pdk_dir)
    try:
        log_path.write_text(out + "\n" + err)
    except OSError as exc:
        raise _FaultSiteError(f"Cannot retain native fault-site inventory log: {exc}") from exc
    if code:
        raise _FaultSiteError(
            f"Native fault-site inventory failed (yosys exit {code}); see {log_path}: "
            + (out + "\n" + err)[-600:])
    try:
        return json.loads(json_path.read_text())["modules"][top]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise _FaultSiteError(f"Cannot read native fault-site inventory for {top}: {exc}") from exc


def _gate_levelise(project: Path, cut_rel: str, liberty_ctr: "str | list[str]",
                   top: str, flat_rel: str, pdk_dir: Path | None,
                   timeout: int,
                   extra_mounts: list[tuple[str, str]] | None = None
                   ) -> tuple[bool, str]:
    """Read the liberty AS LOGIC + the cut netlist, flatten to generic `$_*_`
    gates, opt_clean, write flat_core.v. PDK-agnostic (no proprietary Verilog
    sim model). Returns (ok, message)."""
    (project / flat_rel).parent.mkdir(parents=True, exist_ok=True)
    # `flatten -separator _` : concatenate hierarchy levels with '_' instead of
    # the default '.', so inlined cell-pin nets are CLEAN ids (`_196__Y`, not
    # `_196_.Y`). Dotted names cannot be referenced by yosys `sat -set` /
    # `connect` / `rename` (the '.' is the hierarchy separator), which would
    # abort the whole batch mid-run. This keeps every fault site referenceable
    # across yosys builds that name flattened cell nets `<inst>.<pin>`.
    script = _tdf_pre_flatten_script(liberty_ctr, cut_rel, top, flat_rel)
    script = _local_script(project, script, pdk_dir, extra_mounts)
    script_rel = str(Path(flat_rel).parent / "_tdf_pre.ys")
    (project / script_rel).write_text(script)
    ec, out, err = _run_in_docker(
        project, f"yosys /work/{script_rel}", timeout=timeout, pdk_dir=pdk_dir,
        extra_mounts=extra_mounts)
    if ec != 0 or not (project / flat_rel).exists():
        return False, f"gate-levelise failed (exit {ec}): {(out + err)[-400:]}"
    # POST-CONDITION: exit 0 + file exists does NOT mean levelisation happened.
    # A Liberty holding none of this netlist's cells produces exit 0 and a file
    # of untouched blackboxes. Ask the only question that matters.
    why = levelisation_failure_reason(
        (project / flat_rel).read_text(errors="replace"),
        liberty_ctr if isinstance(liberty_ctr, str) else ", ".join(liberty_ctr))
    if why:
        return False, why
    return True, "gate-levelised via read_liberty -ignore_miss_func + flatten"


def _resolve_liberty_mount(project: Path, liberty: str):
    """Resolve --liberty to (container_path, extra_mount). A container-absolute
    path (/pdk, /foss, …) is used as-is with no extra mount (relies on
    pdk_dir). A project-relative path is realpath'd: if it stays inside the
    project it maps under /work; if it resolves (via a symlink) OUTSIDE the
    project — common when input/pdk is a symlink to a shared PDK — its real
    directory is bind-mounted at /libmnt so a fresh container can read it."""
    if liberty.startswith("/"):
        return liberty, None
    host = (project / liberty)
    try:
        real = host.resolve()
    except Exception:
        real = host
    try:
        rel = real.relative_to(project.resolve())
        return "/work/" + str(rel), None
    except ValueError:
        # resolves outside the project (symlinked PDK) — bind-mount its dir
        return "/libmnt/" + real.name, (str(real.parent), "/libmnt")


def _liberty_paths(libraries: LibertyInput) -> tuple[str, ...]:
    values = [libraries] if isinstance(libraries, str) else libraries
    return tuple(dict.fromkeys(map(str, values)))


def _resolve_liberties(project: Path, libraries: LibertyInput, pdk_dir: Path | None = None
                       ) -> tuple[tuple[str, ...], list[tuple[str, str]]]:
    paths = _liberty_paths(libraries)
    original = [_resolve_liberty_mount(project, library) for library in paths]
    reserved = [str(project.resolve()), str(pdk_dir or ""), *paths,
                *(path for path, _ in original),
                *(mount[0] for _, mount in original if mount)]
    prefix = "/libmnt_"
    while any(prefix in path for path in reserved):
        prefix += "_"
    width = len(str(max(0, len(paths) - 1)))
    resolved, mounts, destinations = [], [], {}
    for path, mount in original:
        if mount and len(paths) > 1:
            source, previous = mount
            target = destinations.setdefault(source, prefix + str(len(destinations)).zfill(width))
            path = target + path[len(previous):]
            mount = source, target
        resolved.append(path)
        if mount and mount not in mounts:
            mounts.append(mount)
    return tuple(resolved), mounts


def _selected_sequential_cells(project: Path, liberty: LibertyInput,
                               pdk_dir: Path | None,
                               timeout: int = 120) -> tuple[set | None, str]:
    """Ask the native reader which selected library cells hold state."""
    paths = _liberty_paths(liberty)
    if len(paths) != 1:
        records = [_selected_sequential_cells(project, path, pdk_dir, timeout) for path in paths]
        if not records or any(cells is None for cells, _ in records):
            return None, "incomplete selected Liberty set: " + "; ".join(source for _, source in records)
        return set.union(*(cells for cells, _ in records)), "; ".join(source for _, source in records)
    liberty_ctr, mount = _resolve_liberty_mount(project, paths[0])
    query = """import json,sys
from libparse import LibertyParser
with open(sys.argv[1], encoding='utf8') as stream:
 library = LibertyParser(stream).ast
result = []
for cell in library.children:
 if cell.id != 'cell':continue
 stack = list(cell.children)
 while stack:
  node = stack.pop()
  if node.id in ('ff', 'ff_bank'):
   result.append(str(cell.args[0]).strip('"'))
   break
  stack.extend(node.children)
print(json.dumps(sorted(set(result))))
"""
    try:
        ec, out, err = _run_in_docker(
            project, "python3 -c " + shlex.quote(query) + " " + shlex.quote(liberty_ctr),
            timeout=timeout, pdk_dir=pdk_dir,
            extra_mounts=([mount] if mount else None))
    except Exception as exc:
        return None, f"native Liberty query failed: {exc}"
    if ec == 0:
        try:
            return set(json.loads(out)), f"native Liberty read {liberty_ctr}"
        except (TypeError, ValueError):
            pass
    return None, f"unreachable (native reader exit {ec}): {(err or '')[-160:]}"


_SYNTH_STATS_REL = "phase2/stage2/synth/stats.json"


def synth_recorded_liberty(stats_obj) -> str:
    """The std-cell Liberty SYNTHESIS actually loaded, out of a parsed
    synth stats record, or "" when it records none.

    Why this source: the mapped netlist the ATPG grades is made OF this
    library's cells, so it is the one library guaranteed to model every cell
    the gate-levelise step must resolve. `synth_area_stats_emit` documents the
    field it writes as "the library the synthesis actually loaded".

    Read by KEY NAME anywhere in the record rather than by a pinned nested
    path, so a schema move of the surrounding block cannot silently turn this
    source off (which would drop resolution back to the hard-coded fallback —
    the exact failure this source exists to close). Takes the first `.lib`
    value found in document order. Pure — chip/PDK/vendor-agnostic, no library
    name appears here."""
    found: list = []

    def _walk(o):
        if found:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                if (k == "liberty" and isinstance(v, str)
                        and v.strip().endswith(".lib")):
                    found.append(v.strip())
                    return
                _walk(v)
        elif isinstance(o, list):
            for v in o:
                _walk(v)

    _walk(stats_obj)
    return found[0] if found else ""


def _synth_recorded_liberty(project: Path) -> str:
    """`synth_recorded_liberty` over the project's synth stats file, or "" when
    the file is absent/unreadable/records no Liberty. Never raises."""
    stats = project / _SYNTH_STATS_REL
    if not stats.is_file():
        return ""
    try:
        return synth_recorded_liberty(json.loads(stats.read_text(errors="ignore")))
    except (ValueError, OSError):
        return ""


_SYNTH_LOG_LIBERTY_RE = re.compile(
    r"-liberty\s+(?P<path>[^\s;'\"]+\.lib)")

# The yosys commands that MAP a netlist onto a library. A `-liberty` carried by
# one of these is the library the netlist's cells LITERALLY CAME FROM, which is
# exactly what gate-levelise must read back.
_MAPPING_CMDS = ("abc", "dfflibmap", "stat")


def synth_log_recorded_liberty(text: str) -> str:
    """The std-cell Liberty a SYNTHESIS LOG records itself having mapped with,
    or "" when it records none.  PURE — no filesystem, no chip/PDK/vendor
    literal appears here.

    Why this source exists: `_synth_recorded_liberty` reads the per-project
    `stats.json`, and in the Phase-2 flow that artefact accounts for the
    technology-GENERIC `netlist.v` (`$_NAND_`/`$_DFF_`), which by construction
    loaded NO library — so it can never carry a `liberty` key, and the source
    is unconditionally empty.  The netlist the at-speed ATPG actually grades is
    the MAPPED one, and its own synthesis log records the library verbatim on
    the `dfflibmap -liberty` / `abc -liberty` / `stat -liberty` it ran.

    Takes the LAST distinct mapping `-liberty` in the log: a log that re-maps
    ends with the library its final `write_verilog` describes.  A `-liberty` on
    any NON-mapping command is ignored, so a probe or a report pass cannot
    outvote the mapping that produced the cells."""
    best = ""
    for line in (text or "").splitlines():
        for cmd in _MAPPING_CMDS:
            for m in re.finditer(
                    re.escape(cmd) + r"\s+[^;]*?-liberty\s+([^\s;'\"]+\.lib)",
                    line):
                best = m.group(1)
    return best


def _synth_log_recorded_liberty(project: Path) -> str:
    """`synth_log_recorded_liberty` over the project's synthesis logs, or "".
    Never raises.  Logs are read newest-LAST so the most recent mapping wins,
    matching the netlist that is on disk now."""
    synth = project / "phase2" / "stage2" / "synth"
    if not synth.is_dir():
        return ""
    try:
        logs = sorted((p for p in synth.glob("*.log") if p.is_file()),
                      key=lambda p: (p.stat().st_mtime, p.name))
    except OSError:
        return ""
    found = ""
    for p in logs:
        try:
            hit = synth_log_recorded_liberty(p.read_text(errors="ignore"))
        except OSError:
            continue
        if hit:
            found = hit
    return found


def _resolve_design_liberty(project: Path, explicit: "str | None") -> str:
    """Chip/PDK-AGNOSTIC std-cell Liberty resolution for the at-speed ATPG
    producers (TDF/PDF). The gate-levelise step needs ANY std-cell Liberty read
    AS LOGIC; the prior code globbed ONLY `input/pdk/liberty/*typ*.lib` and, when
    that project-relative tree was absent (the mainstream sky130 flow, whose
    Liberty is container-baked and recorded per-project, not shipped in-tree),
    fell through to a NON-EXISTENT `input/pdk/liberty/typ.lib` — so gate-levelise
    read a missing file and the producer errored (a false FAIL, not a real
    coverage miss). Resolution order:
      1. explicit --liberty (caller override, e.g. commercial PDK);
      2. the project's OWN PDK glob input/pdk/liberty/*typ*.lib (kept FIRST so a
         shipped Liberty always wins);
      3. the Liberty SYNTHESIS ITSELF LOADED, recorded per-project in
         phase2/stage2/synth/stats.json — see `_synth_recorded_liberty`. This
         is the library the netlist's cells LITERALLY CAME FROM, and synth
         necessarily precedes DFT/ATPG in the flow, so unlike (4) it is always
         already on disk when this producer runs;
      4. the Liberty the FLOW ITSELF used, recorded per-project in
         phase2/stage2/constraints/pvt_matrix.json (its primary corner) — a
         gf180 project records its gf180 path there, sky130 records sky130, so
         this stays PDK-agnostic;
      5. the shared OSS container default (lec_run.DEFAULT_LIBERTY) that
         synth/PnR/STA/LEC already use flow-wide — a single source of truth.
    Returns a path string (container-absolute /foss… used as-is, or a project-
    relative path); `_resolve_liberty_mount` handles either. No chip literal.

    ORDERING (v1.12.55, measured on spm x gf180mcuD): source (4) is written by
    a PHASE-3 step, but this producer runs in PHASE 2. On the measured run
    pvt_matrix.json was written 4.2 s AFTER this producer had already resolved
    its Liberty, so (4) could not be consulted and resolution fell through to
    the sky130 literal in (5) — for a gf180mcu design. Source (3) is written by
    synth 21.1 s BEFORE this producer runs, so it closes that window with the
    one library that is correct BY CONSTRUCTION rather than by clock reading.
    Every pre-existing source keeps its precedence; (3) only fills a gap where
    resolution previously fell through to a hard-coded library."""
    if explicit:
        return explicit
    hits = sorted(project.glob("input/pdk/liberty/*typ*.lib"))
    if hits:
        return str(hits[0].relative_to(project))
    synth_lib = _synth_recorded_liberty(project)
    if synth_lib:
        return synth_lib
    # (3b) the library the SYNTHESIS LOG of the graded netlist records having
    # mapped with. Same authority as (3) — correct BY CONSTRUCTION — and it is
    # reachable on the Phase-2 flow, where (3)'s stats.json accounts for the
    # technology-generic netlist and therefore never carries a library at all.
    synth_log_lib = _synth_log_recorded_liberty(project)
    if synth_log_lib:
        return synth_log_lib
    pvt = project / "phase2" / "stage2" / "constraints" / "pvt_matrix.json"
    if pvt.is_file():
        try:
            d = json.loads(pvt.read_text(errors="ignore"))
            corners = d.get("corners") or []
            primary = str(d.get("primary_corner") or "").strip().lower()

            def _lib_of(c):
                return c.get("liberty") if isinstance(c, dict) else None
            # primary corner by label (e.g. "TT"), else a tt/typ corner, else any
            pick = next((c for c in corners if _lib_of(c)
                         and str(c.get("label", "")).strip().lower() == primary),
                        None)
            if pick is None:
                pick = next((c for c in corners if _lib_of(c)
                             and ("tt" in Path(_lib_of(c)).name.lower()
                                  or "typ" in Path(_lib_of(c)).name.lower())),
                            None)
            if pick is None:
                pick = next((c for c in corners if _lib_of(c)), None)
            if pick and _lib_of(pick):
                return str(_lib_of(pick))
        except (ValueError, OSError):
            pass
    try:
        import lec_run  # type: ignore
    except Exception:  # pragma: no cover - path fallback
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import lec_run  # type: ignore
    return lec_run.DEFAULT_LIBERTY


def _detect_sat_solver(project: Path, pdk_dir: Path | None,
                       timeout: int = 90) -> str:
    """Probe the EDA image ONCE for a modern external CDCL `sat` backend
    (kissat/cadical) and return the name to pass to `sat -select-solver`, or ""
    to use the built-in ezMiniSAT.

    SELF-VALIDATING: for each candidate it runs a trivial KNOWN-SAT prove through
    the WHOLE chain — `assign y = a; sat -prove y 0 -select-solver <name> -set a
    1` must find a model (y=1≠0). It selects a solver ONLY when that prove
    returns `model found: FAIL!`, which is true iff (a) the fork registers the
    solver, (b) its binary is on PATH, and (c) the backend returns the correct
    verdict end-to-end. A stale image (solver unknown → `Unknown SAT solver`), a
    missing binary, or a backend regression therefore ALL fall back to the
    built-in engine with NO change in grading — so wiring the external solver can
    never itself turn a real detection into an abort. Result is cached per image.
    chip/PDK/vendor-AGNOSTIC — no design/library knowledge. Env override
    VIBEIC_ATPG_SAT_SOLVER: auto (default) | kissat | cadical | minisat | none."""
    pref = (os.environ.get("VIBEIC_ATPG_SAT_SOLVER") or "auto").strip().lower()
    if pref in ("none", "minisat", "builtin", "off"):
        return ""
    if pref in ("auto", ""):
        candidates = list(_ATPG_SAT_SOLVER_PREFERENCE)
    else:
        candidates = [pref]
    # The cache is keyed by WHAT RUNS the probe: on the local route no image is
    # started, so none is resolved (with no docker client none can be).
    engine = None if _CE.no_container_route() else _far.docker_image()
    key = (engine, tuple(candidates))
    if key in _SAT_SOLVER_PROBE_CACHE:
        return _SAT_SOLVER_PROBE_CACHE[key]
    chosen = ""
    for name in candidates:
        source = str(Path(_vtmp.mkdtemp(prefix="sat-probe-")) / "probe.v")
        recipe = f'read_verilog "{source}"; prep -top p; sat -prove y 0 -select-solver {name} -set a 1'
        probe = (
            "printf %s " + shlex.quote("module p(input a, output y); assign y = a; endmodule\n")
            + " > " + shlex.quote(source) + " 2>/dev/null; "
            + "yosys -p " + shlex.quote(recipe) + " 2>&1"
        )
        try:
            _ec, out, err = _run_in_docker(project, probe,
                                           timeout=min(int(timeout), 120),
                                           pdk_dir=pdk_dir)
        except Exception:
            continue
        blob = (out or "") + "\n" + (err or "")
        if "Unknown SAT solver" in blob:
            continue                       # stale image: backend not registered
        if "model found: FAIL" in blob:    # known-SAT prove detected end-to-end
            chosen = name
            break
    _SAT_SOLVER_PROBE_CACHE[key] = chosen
    return chosen


def _loc_model_ports(prim_in, prim_out, pairs):
    def raw(name):
        return name.lstrip('\\').rstrip()

    return {
        "format": "yosys_wavejson",
        "primary_inputs": [{"name": raw(n), "range": r} for n, r in prim_in],
        "primary_outputs": [{"name": raw(n), "range": r} for n, r in prim_out],
        "scan_state": [{"instance": b, "input": raw(pi), "output": raw(po),
                        "initial": "s" + re.sub(r'\W', '_', b) + "_q",
                        "launch": "s" + re.sub(r'\W', '_', b) + "_f1d",
                        "capture": "s" + re.sub(r'\W', '_', b) + "_g2d"}
                       for b, pi, po in pairs],
        "primary_output_signals": [{"port": raw(n), "range": r,
                                    "launch": raw(n) + "_f1", "capture": raw(n) + "_g2"}
                                   for n, r in prim_out],
    }


def _loc_model_signals(ports):
    names = [item["name"] for item in ports["primary_inputs"]]
    names += [item[key] for item in ports["scan_state"] for key in ("initial", "launch", "capture")]
    names += [item[key] for item in ports["primary_output_signals"] for key in ("launch", "capture")]
    return list(dict.fromkeys(names))


def _native_model_files(project, entries):
    models, missing = [], []
    for entry in entries:
        (models if (project / entry["path"]).is_file() else missing).append(entry)
    return {"models": models, "missing_models": missing}


def _native_model_directory(project, directory):
    path = directory / ("models-" + uuid4().hex)
    path.mkdir()
    return path.relative_to(project).as_posix()


def _capture_control(value):
    name, separator, level = value.rpartition("=")
    if (not separator or level not in ("0", "1")
            or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*|\\[^\s;\"#]+", name) is None):
        raise argparse.ArgumentTypeError("capture control must be NAME=0 or NAME=1")
    return name, int(level)


class _NativeBatch(NamedTuple):
    script: str
    selection_files: dict[str, str]


def _build_batch_script(flat_rel: str, miter_rel: str, top: str,
                        faults: list, prim_in_names: list[str],
                        select_solver: str = "", *, model_directory: str | None = None,
                        show_signals: list[str] | None = None,
                        capture_controls: dict[str, int] | None = None,
                        per_fault_sat_seconds: int | None = None,
                        first_fault: int = 0) -> _NativeBatch:
    """Solve each requested fault in one native SAT batch.

    No per-fault clock unless the project declared `per_fault_sat_seconds`."""
    show = " ".join(f"-show {n}" for n in (show_signals or prim_in_names))
    controls = " ".join(f"-set {name} {value}" for name, value in (capture_controls or {}).items())
    # #ATPG-SAT: route the per-fault prove at a modern external CDCL solver
    # (kissat/cadical) wired into the fork's `sat` command when the image
    # supports it. The built-in ezMiniSAT (MiniSAT-2.2) times out (ABORT) on the
    # ~5.5e5-var 2-frame LOC miter that kissat decides in seconds; those aborts
    # were counted UNDETECTED and collapsed coverage. `-select-solver` is EMPTY
    # → built-in engine (unchanged behaviour) when the probe found no external
    # backend, so this is a no-op fallback on an image without the backend.
    sel = f"-select-solver {select_solver} " if select_solver else ""
    if per_fault_sat_seconds:
        sel += f"-timeout {int(per_fault_sat_seconds)} "
    L = [
        f"read_verilog /work/{flat_rel} /work/{miter_rel}",
        # Build + flatten the faulty miter ONCE, then snapshot.
        f"copy {top} {top}_f",
        "hierarchy -top miter",
        "flatten",
        "design -save baseflat",
        f"log {_SETUP_MARKER}",
    ]
    selection_directory = Path(model_directory) / "sites" if model_directory else Path(miter_rel).with_suffix(".sites")
    selection_files, selections = {}, {}
    for index, (net, kind, stuck, init) in enumerate(faults, start=first_fault):
        raw = net.removeprefix("\\")
        if raw not in selections:
            relative = (selection_directory / f"{index:06d}.sel").as_posix()
            selections[raw] = relative
            selection_files[relative] = f"miter/fb.{raw}\n"
        export = f" -dump_json /work/{model_directory}/{index:06d}.json" if model_directory else ""
        L += [
            "design -load baseflat",
            f"select -set __vibeic_tdf_site -read /work/{selections[raw]}",
            "select -assert-count 1 @__vibeic_tdf_site",
            "cutpoint @__vibeic_tdf_site",
            "select -clear",
            f"log VIBEICTDF {raw} {kind}",
            "sat -prove trig 0 "
            f"{sel}-set fb.{raw} {stuck} -set f1.{raw} {init} {controls} {show}{export}".rstrip(),
        ]
    return _NativeBatch("\n".join([*L, f"log {_END_MARKER}"]) + "\n", selection_files)


_TIME_SAT_RE = re.compile(r"(\d+)x\s+sat\s+\((\d+)\s+sec\)")
_TIME_FLATTEN_RE = re.compile(r"(\d+)x\s+flatten\s+\((\d+)\s+sec\)")


def _parse_time_spent(log: str) -> "tuple[int, int, int]":
    """Parse Yosys' final `Time spent: … Nx sat (S sec), … Mx flatten (F sec)`
    line. Returns (sat_calls, sat_sec, flatten_sec); any field absent → 0. An
    observation only: it never sizes which faults are graded. Pure."""
    sat_calls = sat_sec = flatten_sec = 0
    m = _TIME_SAT_RE.search(log or "")
    if m:
        sat_calls, sat_sec = int(m.group(1)), int(m.group(2))
    m = _TIME_FLATTEN_RE.search(log or "")
    if m:
        flatten_sec = int(m.group(2))
    return sat_calls, sat_sec, flatten_sec


# Fraction of its wall share a batch must have spent before "not reached within
# the wall budget" is an honest description of why faults are missing (and
# "raise --timeout" is honest advice). Below it, the batch stopped early for
# some other reason and saying otherwise sends the operator to burn the wall.
_WALL_SPENT_FRACTION = 0.5


def _scaled_wall_budget(floor_wall: int, scan_flops: int) -> int:
    """The RECORDED ATPG budget for THIS design (it stops and sizes nothing,
    vibe-ic#2051): the caller's floor plus a per-scan-flop term, capped at
    WALL_BUDGET_MAX. Chip-AGNOSTIC — keyed ONLY on the flop count the cut
    exposed. Monotonic non-decreasing in scan_flops. Pure."""
    if scan_flops <= 0:
        return int(floor_wall)
    want = floor_wall + WALL_PER_SCAN_FLOP * scan_flops
    return int(min(WALL_BUDGET_MAX, max(floor_wall, want)))


def _spread_order(items: list) -> list:
    """Reorder a list so ANY prefix samples the whole list quasi-uniformly
    (bit-reversal permutation). #154: if the wall budget still truncates the
    batch, the graded prefix then covers the WHOLE design rather than a
    low-net-id cluster — keeping a budget-truncated partial representative.
    Deterministic + pure; a list of <3 is returned unchanged."""
    n = len(items)
    if n < 3:
        return list(items)
    bits = max(1, (n - 1).bit_length())
    order, seen = [], set()
    for i in range(1 << bits):
        r = int(f"{i:0{bits}b}"[::-1], 2)
        if r < n and r not in seen:
            seen.add(r)
            order.append(items[r])
    return order


def _parse_batch_log(log: str, faults: list, prim_in_names: list[str]):
    """Map each `VIBEICTDF <net> <kind>` marker to the sat verdict block that
    follows it. Returns (results, example_pattern, setup_done) where each result
    verdict is one of:
      * 'DET'       marker + `model found: FAIL!`      (detecting 2-pattern)
      * 'RED'       marker + `no model found: SUCCESS!` (redundant/undetectable)
      * 'TOOL_ERROR' marker present and the block carries a fatal yosys
                    `ERROR:` — the TOOL failed (bad/absent cell model, unusable
                    script). NOT a per-fault outcome, NOT a design property; it
                    must never enter the coverage denominator and must never be
                    described as "attempted but left undecided".
      * 'ABORT'     marker present, no verdict and no fatal error. The solver
                    left the attempted fault undecided; it is not detected.
      * 'UNREACHED' no marker. The caller reports incomplete measurement
                    instead of scoring a shortened fault population.
    `setup_done` is True iff the one-time flatten/setup marker was emitted (the
    miter flattened and at least the first fault block began). Pure."""
    setup_done = _SETUP_MARKER in (log or "")
    hits = list(_FAULT_MARKER.finditer(log))
    results = {}
    example = None
    for i, m in enumerate(hits):
        net, kind = m.group(1), m.group(2)
        start = m.end()
        end = hits[i + 1].start() if i + 1 < len(hits) else len(log)
        body = log[start:end]
        v = parse_sat_verdict(body)
        results[(net, kind)] = v
        if v == "DET" and example is None:
            pat = _extract_pattern(body, prim_in_names)
            if pat:
                example = {"fault_net": net, "fault_kind": kind,
                           "primary_input_pattern": pat}
    out = []
    for net, kind, stuck, init in faults:
        raw = net.removeprefix("\\")
        out.append((raw, kind, results.get((raw, kind), "UNREACHED")))
    return out, example, setup_done


def _read_sat_batch(log, faults, prim_in_names):
    expected = [(net.removeprefix("\\"), kind) for net, kind, _, _ in faults]
    body, end, tail = log.partition(f"\n{_END_MARKER}\n")
    results, example, _ = _parse_batch_log(body, faults, prim_in_names)
    blocks = _FAULT_MARKER.split(body)
    boundaries = re.findall(rf"^(?:{_SETUP_MARKER}|{_END_MARKER})$", log, re.M)
    complete = (boundaries == [_SETUP_MARKER, _END_MARKER]
                and bool(re.search(rf"^{_SETUP_MARKER}$", blocks[0], re.M))
                and bool(end) and not _FAULT_MARKER.search(tail)
                and not any(terminal in tail for terminal in _SAT_TERMINALS)
                and list(zip(blocks[1::3], blocks[2::3])) == expected
                and all(sum(block.count(terminal) for terminal in _SAT_TERMINALS) == 1
                        for block in blocks[3::3]))
    return results, example, complete


# ══════════════════════════════════════════════════════════════════════════
# Orchestration
# ══════════════════════════════════════════════════════════════════════════

def _to_container_path(project: Path, p: str) -> str:
    """A container-absolute path (/pdk, /foss, /work) is used as-is; a
    project-relative path is mapped under the /work mount."""
    if p.startswith("/"):
        return p
    return "/work/" + p.lstrip("./")


def _single_target_batches(project, flat_rel, miter_rel, top, faults, inputs, model_ports,
                           model_directory, capture_controls, sat_seconds, timeout, pdk_dir, tdf_dir):
    from flow_native_adapters import container_cpus

    workers = max(1, min(len(faults), container_cpus(thread_budget=False)))
    ranges = [(i * len(faults) // workers, (i + 1) * len(faults) // workers)
              for i in range(workers)]
    scripts = ["{", "pids=''"]
    for start, stop in ranges:
        batch = _build_batch_script(
            flat_rel, miter_rel, top, faults[start:stop], inputs,
            model_directory=model_directory, show_signals=_loc_model_signals(model_ports),
            capture_controls=capture_controls, per_fault_sat_seconds=sat_seconds,
            first_fault=start)
        for relative, contents in batch.selection_files.items():
            path = project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents)
        stem = f"{model_directory}/batch-{start:06d}"
        (project / f"{stem}.ys").write_text(_local_script(project, batch.script, pdk_dir))
        script = shlex.quote(f"/work/{stem}.ys")
        log_path = shlex.quote(f"/work/{stem}.log")
        scripts.extend((f"yosys {script} > {log_path} 2>&1 &", 'pids="$pids $!"'))
    # Supervise one process group (or container) with the existing CPU and
    # memory scope. Waiting for every PID also propagates a failed worker.
    scripts.extend(("rc=0", 'for pid in $pids; do wait "$pid" || rc=$?; done', 'exit "$rc"', "}"))
    print(f"[dft] Yosys transition ATPG: {len(faults)} faults in {workers} batches", flush=True)
    started = time.monotonic()
    real_ec, out, err = _run_in_docker(project, "\n".join(scripts), timeout=timeout, pdk_dir=pdk_dir)
    elapsed = time.monotonic() - started
    results, example, diagnostics = [], None, [out, err]
    complete = True
    with (tdf_dir / "sat_run.log").open("w") as combined_log:
        for start, stop in ranges:
            shard = project / model_directory / f"batch-{start:06d}.log"
            log = shard.read_text() if shard.is_file() else ""
            combined_log.write(log)
            graded, pattern, finished = _read_sat_batch(log, faults[start:stop], inputs)
            complete &= finished
            results.extend(graded)
            example = example or pattern
            diagnostics.append(_fatal_tool_message(log))
        combined_log.write(out + "\n" + err)
    models = [{"net": n, "kind": k, "path": f"{model_directory}/{index:06d}.json"}
              for index, (n, k, verdict) in enumerate(results) if verdict == "DET"]
    return results, example, complete, real_ec, diagnostics, models, elapsed


def _build_multi_target_script(flat_rel, miter_rel, top, faults, minimum_hits,
                               model_path, show_signals, capture_controls, sat_seconds):
    selections = {}
    fault_values = []
    commands = [f"read_verilog /work/{flat_rel} /work/{miter_rel}", f"copy {top} {top}_f",
                "hierarchy -top miter", "flatten"]
    for index, (net, _, stuck, _) in enumerate(faults):
        raw = net.removeprefix("\\")
        site = f"fb{index}.{raw}"
        selection = f"{model_path}.{index}.sel"
        selections[selection] = f"miter/{site}\n"
        commands.extend((
            f"select -set __vibeic_tdf_site -read /work/{selection}",
            "select -assert-count 1 @__vibeic_tdf_site",
            "cutpoint @__vibeic_tdf_site",
            "select -clear",
            f"connect -nounset -set __tdf_init_{index} f1.{raw} miter",
        ))
        # Bind the cutpoint in SAT, as in a singleton query. Reconnecting it
        # in RTLIL can unset separate assignments to aliases of the site.
        fault_values.append(f"-set {site} {stuck}")
    net, kind, _, _ = faults[0]
    raw = net.removeprefix("\\")
    show = " ".join(f"-show {name}" for name in show_signals)
    controls = " ".join(f"-set {name} {value}" for name, value in (capture_controls or {}).items())
    sat_timeout = f"-timeout {sat_seconds} " if sat_seconds else ""
    commands.extend((
        "opt -fast -keepdc",
        f"log LOC query for {minimum_hits} of {len(faults)} targets",
        f"log {_SETUP_MARKER}",
        f"log VIBEICTDF {raw} {kind}",
        f"sat -prove trig 0 {sat_timeout}{controls} "
        f"{' '.join(fault_values)} {show} -dump_json /work/{model_path}",
        f"log {_END_MARKER}",
    ))
    return _NativeBatch("\n".join(commands) + "\n", selections)


def _multi_target_batches(project, flat_rel, miter_rel, top, prim_in, prim_out, pairs, faults,
                          simulator, model_ports, model_directory, capture_controls, sat_seconds,
                          timeout, pdk_dir, tdf_dir):
    # Keep the owner's ordered target population. A group proof only tells us
    # that its requested number of simultaneous hits is impossible.
    pending = dict.fromkeys(range(len(faults)))
    unhit = set(pending)
    verdicts = ["UNREACHED"] * len(faults)
    models, diagnostics = [], ["", ""]
    example = None
    show = _loc_model_signals(model_ports)
    inputs = [name.lstrip("\\") for name, _ in prim_in]
    attempt = 0
    unsat_prefix_end = -1
    real_ec = 0
    complete = True

    with (tdf_dir / "sat_run.log").open("w") as combined_log:
        while pending and complete and not real_ec:
            batch_size = min(50, len(pending))
            while True:
                target_indices = list(islice(pending, batch_size))
                # Pending targets only disappear. A completed UNSAT prefix proof
                # also rules out every remaining subset of that prefix.
                if batch_size > 1 and target_indices[-1] <= unsat_prefix_end:
                    batch_size //= 2
                    continue
                targets = [faults[index] for index in target_indices]
                attempt += 1
                query = f"{model_directory}/query-{attempt:06d}"
                stem = f"{model_directory}/{len(models):06d}"
                model_path = stem + ".json"
                if batch_size == 1:
                    batch = _build_batch_script(
                        flat_rel, miter_rel, top, targets, inputs, first_fault=len(models),
                        model_directory=model_directory, show_signals=show,
                        capture_controls=capture_controls, per_fault_sat_seconds=sat_seconds)
                else:
                    miter = query + ".v"
                    (project / miter).write_text(build_loc_miter(
                        top, prim_in, prim_out, pairs, targets=targets, minimum_hits=2))
                    batch = _build_multi_target_script(
                        flat_rel, miter, top, targets, 2, model_path, show, capture_controls, sat_seconds)
                for relative, contents in batch.selection_files.items():
                    path = project / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(contents)
                script = query + ".ys"
                (project / script).write_text(_local_script(project, batch.script, pdk_dir))
                real_ec, out, err = _run_in_docker(project, "yosys " + shlex.quote("/work/" + script),
                                                    timeout=timeout, pdk_dir=pdk_dir)
                combined_log.write(out + "\n" + err)
                combined_log.flush()
                diagnostics = [out[-1000:], err, _fatal_tool_message(out)]
                graded, pattern, complete = _read_sat_batch(out, targets[:1], inputs)
                verdict = graded[0][2]
                if real_ec or not complete or verdict == "TOOL_ERROR":
                    break
                if verdict == "DET":
                    hits = simulator.hits(project / model_path, sorted(unhit))
                    target_hits = set(hits).intersection(target_indices)
                    if len(target_hits) < min(batch_size, 2):
                        raise ValueError(
                            f"SAT query {attempt} has {len(target_hits)} simulated LOC hits for "
                            f"{batch_size} targets; see {model_path}")
                    for index in hits:
                        verdicts[index] = "DET"
                        pending.pop(index, None)
                        unhit.remove(index)
                    net, kind, _, _ = faults[hits[0]]
                    models.append({"net": net.removeprefix("\\"), "kind": kind, "path": model_path})
                    example = example or pattern
                    break
                if batch_size == 1:
                    index = target_indices[0]
                    verdicts[index] = verdict
                    pending.pop(index)
                    if verdict == "RED":
                        unhit.remove(index)
                    break
                if verdict == "RED":
                    unsat_prefix_end = max(unsat_prefix_end, target_indices[-1])
                batch_size //= 2
    results = [(net.removeprefix("\\"), kind, verdict)
               for (net, kind, _, _), verdict in zip(faults, verdicts)]
    return results, example, complete, real_ec, diagnostics, models


def run_tdf_atpg(project: Path, netlist_rel: str, cut_rel: str, liberty: LibertyInput,
                 top: str, clock: str, dff_cells: str | None,
                 floor: float | None, max_faults: int, pdk_dir: Path | None,
                 timeout: int = 1800,
                 capture_controls: dict[str, int] | None = None,
                 *, multi_target: bool = False, target_order_seed: int | None = None,
                 ) -> tuple[int, dict]:
    """Full producer. Returns (exit_code, report_dict)."""
    dft_dir = (_pl.dft_dir(project) if _pl is not None
               else project / "phase2/stage2/dft")
    tdf_dir = dft_dir / "tdf"
    tdf_dir.mkdir(parents=True, exist_ok=True)
    flat_rel = "phase2/stage2/dft/tdf/flat_core.v"
    miter_rel = "phase2/stage2/dft/tdf/loc_miter.v"

    base = {
        "program": _PROGRAM, "version": _VERSION, "tool": "vibeic/yosys sat",
        "fault_model": "transition (LOC 2-frame stuck-at reduction)",
        "clock": clock, "top": top, "netlist": netlist_rel,
        "floor_pct": floor, "disclosure": _DISCLOSURE,
    }

    # 0. AUTHORITATIVE FLOP IDENTIFICATION. Ask the design's own Liberty which
    # cells declare an `ff` group, BEFORE cutting — so `fault cut --dff` is
    # given the flops the library says exist rather than the ones a name pattern
    # guesses at, and so the self-skip decision below has real evidence behind
    # it. An unreachable Liberty is recorded as such, never silently treated as
    # "this library declares no flops".
    lib_seq, lib_source = _selected_sequential_cells(project, liberty, pdk_dir,
                                                     timeout=min(timeout, 120))
    lib_seq = lib_seq or set()
    base["liberty_source"] = lib_source
    base["liberty_sequential_cells_declared"] = len(lib_seq)

    # 1. CUT
    ok, msg = _ensure_cut(project, netlist_rel, cut_rel, clock, dff_cells,
                          pdk_dir, timeout=min(timeout, 300),
                          liberty_sequential=lib_seq)
    base["cut"] = msg
    if not ok:
        base.update({"verdict": "ERROR", "status": "ERROR", "reasons": [msg]})
        return 1, base

    # 2. GATE-LEVELISE
    resolved, mounts = _resolve_liberties(project, liberty, pdk_dir)
    liberty_ctr = resolved[0] if len(resolved) == 1 else list(resolved)
    extra_mounts = mounts or None
    base["liberty_container_path"] = liberty_ctr
    ok, msg = _gate_levelise(project, cut_rel, liberty_ctr, top, flat_rel,
                             pdk_dir, timeout=min(timeout, 300),
                             extra_mounts=extra_mounts)
    base["gate_levelise"] = msg
    if not ok:
        base.update({"verdict": "ERROR", "status": "ERROR", "reasons": [msg]})
        return 1, base

    flat_text = (project / flat_rel).read_text(errors="replace")
    _top, prim_in, prim_out, pairs = parse_cut_ports(flat_text)
    prim_in_names = [n.lstrip('\\') for n, _ in prim_in]

    # ZERO SCAN FLOPS — the three-way decision. `scan_flops: 0` is only ONE of
    # these three things, and which one it is decides whether the step may
    # self-skip. Collapsing them (as a single boolean "does the name pattern
    # match anything?" did) is what let a scan-insertion result of zero flops on
    # a design with 65 of them be reported as a clean NOT_APPLICABLE.
    #
    #   HAS_SEQUENTIAL → the cut did NOT run (wrong --dff list / stale bogus
    #     cut). A scan-insertion step that inserted nothing into a sequential
    #     design is a FAILURE, never a skip. ERROR.
    #   NO_SEQUENTIAL  → genuinely combinational, established from the design's
    #     own Liberty. There are no launch-off-capture transition faults to
    #     find. Honest NOT_APPLICABLE.
    #   UNKNOWN        → the Liberty could not be reached, so "this design has
    #     no flops" was never actually checked. BLOCKED: we could not verify,
    #     and that is now sayable instead of being rounded down to a self-skip.
    try:
        src_text = (project / netlist_rel).read_text(errors="replace")
    except OSError:
        src_text = ""
    evidence = _far.sequential_evidence(src_text, lib_seq)
    base["sequential_evidence"] = evidence

    if not pairs:
        # ENGINE-LIMITED (generic/unmapped netlist) — distinguished from a real
        # scan-insertion ERROR. The OSS `fault` engine parses the netlist with
        # pyverilog, which cannot recognise a GENERIC yosys netlist's flops
        # (`$_DFF_*` primitives have no module body) — `fault cut` then emits
        # "Failed to detect any flip-flop cells" and cuts nothing → 0 pairs, even
        # with the correct --dff/--clock. This is the SAME OSS capability gap the
        # sibling stuck-at ATPG already discloses (design_one_shot_runner Step 11:
        # "a library-MAPPED netlist with real stdcell DFFs is required ... Fault
        # is not turnkey on the sky130 generic/UDP DFF forms" → cap:atpg_signoff_
        # coverage). At-speed TDF has the identical limit. On a MAPPED netlist
        # (real sky130/gf180/commercial stdcell DFFs) 0 pairs stays a hard ERROR.
        # Detection is structural + chip-AGNOSTIC: generic yosys seq cell present
        # AND no library sequential cell present.
        _nl = src_text or ""
        _has_generic_seq = ("$_DFF_" in _nl or "$_SDFF_" in _nl
                            or "$_DFFE_" in _nl or "$_DLATCH_" in _nl)
        _has_lib_seq = bool(re.search(
            r"sky130_fd_sc_\w+__[se]?d[fr]|gf180mcu_\w+__dff|\b[A-Z]{1,6}S?DFF[A-Z0-9]*\b",
            _nl))
        if _has_generic_seq and not _has_lib_seq:
            base.update({
                "verdict": "ENGINE_LIMITED", "status": "ENGINE_LIMITED",
                "scan_flops": 0,
                "engine_limited": True,
                "capability_flag": "cap:at_speed_timing_graded_atpg",
                "pdk_detected": "generic_unmapped",
                "reasons": ["at-speed TDF ATPG is ENGINE-LIMITED on this netlist: "
                            "it is a GENERIC (unmapped) yosys netlist whose flops "
                            "are `$_DFF_*` primitives, which the OSS `fault` engine "
                            "cannot detect (fault cut: 'Failed to detect any "
                            "flip-flop cells') → 0 pseudo-PI/PO pairs. A library-"
                            "MAPPED netlist (real stdcell DFFs) is required; the "
                            "SAME disclosed OSS capability gap the stuck-at ATPG "
                            "records (cap:atpg_signoff_coverage). The design HAS "
                            "sequential cells ("
                            + "; ".join(evidence["reasons"])
                            + ") — coverage is UNMEASURED (never claimed); a "
                            "mapped-netlist or commercial ATPG path closes it"],
            })
            return 0, base
        if evidence["verdict"] == _far.SEQ_PRESENT:
            base.update({
                "verdict": "ERROR", "status": "ERROR", "scan_flops": 0,
                "reasons": ["scan cut exposed 0 pseudo-PI/PO pairs on a design "
                            "that HAS sequential cells ("
                            + "; ".join(evidence["reasons"]) + ") — the cut did "
                            "not run correctly (NOT a combinational design); "
                            "refusing a false NOT_APPLICABLE"],
            })
            return 1, base
        if evidence["verdict"] == _far.SEQ_ABSENT:
            base.update({
                "verdict": "NOT_APPLICABLE", "status": "NOT_APPLICABLE",
                "scan_flops": 0,
                "reasons": ["no sequential (scan-cut) flops found in the core — a "
                            "combinational design has no launch-off-capture "
                            "transition faults; TDF ATPG not applicable ("
                            + "; ".join(evidence["reasons"]) + ")"],
            })
            return 0, base
        base.update({
            "verdict": "BLOCKED", "status": "BLOCKED", "scan_flops": 0,
            "reasons": ["scan cut exposed 0 pseudo-PI/PO pairs and it could NOT "
                        "be established whether the design has sequential "
                        "elements ("
                        + "; ".join(evidence["reasons"])
                        + f"; liberty: {lib_source}) — refusing both a coverage "
                        "number and a NOT_APPLICABLE self-skip on unverified "
                        "grounds"],
        })
        return 1, base

    # 3. ENUMERATE
    try:
        native_module = _native_fault_module(project, flat_rel, _top, timeout, pdk_dir)
        nets = enumerate_fault_sites(flat_text, native_module)
    except _FaultSiteError as exc:
        base.update({"verdict": "ERROR", "status": "ERROR", "reasons": [str(exc)]})
        return 1, base
    all_faults = enumerate_tdf_faults(nets)
    scan_flops = len(pairs)
    base.update({"scan_flops": scan_flops, "fault_sites_total": len(nets),
                 "tdf_faults_total": len(all_faults)})

    miter_text = build_loc_miter(_top, prim_in, prim_out, pairs)
    (project / miter_rel).write_text(miter_text)
    model_directory = _native_model_directory(project, tdf_dir)
    model_ports = _loc_model_ports(prim_in, prim_out, pairs)
    model_ports["capture_controls"] = dict(capture_controls or {})
    # The cut these models' ports come from travels with them: the row's own cut can sit
    # outside the project (native work directory), and a replay must read the same one.
    if (project / cut_rel).is_file():
        model_ports["cut_netlist"] = f"{model_directory}/cut_netlist.v"
        (project / model_ports["cut_netlist"]).write_bytes((project / cut_rel).read_bytes())

    base["sat_solver"] = "native default"

    declared = declared_atpg(project)
    sat_budget = declared.get("per_fault_sat_seconds")

    if "fault_sample" in declared:
        faults, applied = declared_sample(all_faults, declared["fault_sample"])
        base["fault_sample"] = {**declared["fault_sample"], "source": declared["source"],
                                "applied": applied}
    else:
        faults, applied = sample_faults(all_faults, max_faults)
        base["fault_sample"] = ({"count": max_faults, "source": "--max-faults", "applied": True}
                                if applied else {"source": "full fault list", "applied": False})
    if target_order_seed is not None:
        random.Random(target_order_seed).shuffle(faults)
        base["target_order_seed"] = target_order_seed
    if sat_budget:
        base["per_fault_sat_budget"] = {"seconds": sat_budget, "source": declared["source"]}
    started = time.monotonic()
    if multi_target:
        from librelane.steps import StepException
        from tdf_logic_sim import LocFaultSimulation

        base["pattern_generation"] = "multi_target_with_logic_fault_dropping"
        try:
            scalar_core = _native_fault_module(project, flat_rel, _top, timeout, pdk_dir,
                                               scalarize=True)
            simulator = LocFaultSimulation(scalar_core, model_ports, faults)
            results, example, complete, real_ec, diagnostics, models = _multi_target_batches(
                project, flat_rel, miter_rel, _top, prim_in, prim_out, pairs, faults,
                simulator, model_ports, model_directory, capture_controls, sat_budget,
                timeout, pdk_dir, tdf_dir)
        except (OSError, ValueError, KeyError, TypeError, StepException) as exc:
            base.update({"verdict": "ERROR", "status": "ERROR",
                         "reasons": [f"Multi-target LOC generation: {exc}"]})
            return 1, base
        real_elapsed = time.monotonic() - started
    else:
        results, example, complete, real_ec, diagnostics, models, real_elapsed = _single_target_batches(
            project, flat_rel, miter_rel, _top, faults, prim_in_names, model_ports,
            model_directory, capture_controls, sat_budget, timeout, pdk_dir, tdf_dir)
    err = diagnostics[1]
    model_ports.update(_native_model_files(project, models))
    base["native_two_pattern_models"] = model_ports

    tool_err = [(n, k) for n, k, v in results if v == "TOOL_ERROR"]
    fatal_message = _fatal_tool_message("\n".join(diagnostics))
    if tool_err or real_ec or fatal_message:
        nets = ", ".join(f"{n}/{k}" for n, k in tool_err[:4])
        more = f" (+{len(tool_err) - 4} more)" if len(tool_err) > 4 else ""
        base.update({
            "verdict": "ERROR", "status": "ERROR",
            "tool_error": True,
            "tool_error_faults": len(tool_err),
            "sat_log": "phase2/stage2/dft/tdf/sat_run.log",
            "reasons": [
                f"ATPG TOOL FAILURE (yosys exit {real_ec}): the at-speed "
                f"engine aborted at {nets}{more} after "
                f"{real_elapsed:.0f}s. The "
                f"engine did not run, so NO at-speed coverage was measured and "
                f"none is reported. This is a statement about the TOOL, not "
                f"about the design's testability -- do NOT read it as a "
                f"coverage result and do NOT raise --timeout (the batch did not "
                f"run out of time; it died).",
                fatal_message or err.strip()]})
        return 1, base

    graded = [(n, k, v) for n, k, v in results if v != "UNREACHED"]
    unreached = len(results) - len(graded)
    det = sum(1 for _, _, v in graded if v == "DET")
    red = sum(1 for _, _, v in graded if v == "RED")
    abort = sum(1 for _, _, v in graded if v == "ABORT")

    if unreached or not complete:
        base.update({"verdict": "NOT_MEASURED", "status": "NOT_MEASURED",
                     "tdf_faults_sampled": len(faults), "tdf_faults_graded": len(graded),
                     "ungraded_faults": unreached,
                     "reasons": [f"Incomplete native SAT batch output; {unreached} of "
                                 f"{len(faults)} requested faults had no verdict block."]})
        return 2, base

    if det + red + abort == 0:
        base.update({"verdict": "ERROR", "status": "ERROR",
                     "reasons": ["ATPG produced no gradeable verdicts."]})
        return 1, base

    cov = coverage_math(det, red, abort)
    base.update(cov)
    base["tdf_faults_sampled"] = cov["sampled_faults"]     # = graded count
    base["tdf_faults_graded"] = cov["sampled_faults"]
    base["ungraded_faults"] = unreached
    base["fault_sample_applied"] = (cov["sampled_faults"] < len(all_faults))
    test_cov = cov["tdf_test_coverage_pct"]
    ge_floor = None if floor is None else (test_cov is not None and test_cov >= floor)
    measured = test_cov is not None
    status = "NOT_MEASURED" if floor is None and not measured else "FAIL" if ge_floor is False else "PASS"
    reasons = []
    if sat_budget and abort:
        reasons.append(
            f"{abort} fault(s) ABORTED under the declared per-fault SAT budget of "
            f"{sat_budget} s ({declared['source']}); counted undetected")
    if ge_floor is False:
        reasons.append(
            f"TDF logic test-coverage {test_cov}% < floor {floor}% "
            f"(detected {det}/(graded {cov['sampled_faults']} - redundant "
            f"{red}) = {cov['testable_faults']} testable; aborted {abort} "
            "counted as undetected)")
    base.update({
        "ge_floor": ge_floor,
        "launch_capture_pattern_count": len(models),
        "example_two_pattern": example,
        "fault_list": [{"net": n, "kind": k, "verdict": v} for n, k, v in graded],
        "sat_log": "phase2/stage2/dft/tdf/sat_run.log",
        "verdict": status,
        "status": status,
        "reasons": reasons,
    })
    return (2 if status == "NOT_MEASURED" else 1 if status == "FAIL" else 0), base


# The mapped-netlist emit name is NOT uniform across the flow: the DFT/synth
# chain writes `<top>_synth.v` in some paths, but the canonical Phase-2 synth
# step (design_one_shot_runner) emits `phase2/stage2/synth/netlist.v` (+
# `netlist_yosys.v`) — the SAME file the LEC gold read and the SHA-attestation
# reference. Discovering ONLY `*_synth.v`/`synth.v` MISSES that canonical
# netlist, so on a run whose synth produced `netlist.v` the producer cannot
# find an existing mapped netlist, writes a not-run sentinel ("cannot derive
# --top"), and the DT1 gate books it BLOCKED → FAIL — a false FAIL on a netlist
# that is right there (measured on opentitan_aes × sky130A). Ordered so the
# DFT-chain `<top>_synth.v` still wins when present. chip/tool-AGNOSTIC.
_MAPPED_NETLIST_GLOBS = (
    "phase2/stage2/synth/*_synth.v",        # phase2/phase3 tech-mapped synth
    "phase3/stage3/pnr/*_pnr_repaired.v",   # post-route, real stdcells
    "phase3/stage3/pnr/*_pnr.v",            # post-place, real stdcells
    "phase2/stage2/synth/netlist.v",        # MAY be generic — last-resort only
    "phase2/stage2/synth/netlist_yosys.v",
)
_MAPPED_NETLIST_FALLBACK = "phase2/stage2/synth/synth.v"

# A yosys GENERIC (un-tech-mapped) netlist keeps its flops as `$_DFF_*`
# primitives, which the OSS `fault` engine (pyverilog) cannot detect — `fault
# cut` then cuts NOTHING → 0 pseudo-PI/PO pairs, and the at-speed engine cannot
# grade. Such a netlist is NOT a valid ATPG input; a tech-mapped netlist (real
# stdcell DFFs) is. chip/PDK-AGNOSTIC — keyed on yosys's own generic cell
# vocabulary, never a library name.
_GENERIC_SEQ_PRIM_RE = re.compile(r"\$_(?:S?DFFE?|DFFSR|DLATCH|SDFFCE)_")


def _is_generic_seq_netlist(text: str) -> bool:
    """True iff `text` is a generic yosys netlist whose flops are `$_DFF_*`
    primitives (un-tech-mapped) — not gradable by the OSS at-speed engine. A
    design with no flops at all is NOT generic (nothing to map). PURE."""
    return bool(_GENERIC_SEQ_PRIM_RE.search(text or ""))


def discover_mapped_netlist(project: Path) -> str:
    """Project-relative path to a genuinely TECH-MAPPED netlist (real stdcell
    flops that `fault cut` can detect), trying each canonical emit in order and
    SKIPPING any candidate that is still a generic `$_DFF_*` netlist. The phase2
    DFT step and the phase3 re-run share this: in phase2 only the generic
    `netlist.v` may exist (→ returned as a last resort, and the producer records
    an honest engine-limited note); by phase3 the tech-mapped `<top>_synth.v` /
    routed netlist exists and IS selected here. Returns the first generic
    candidate only when NO mapped one is present. PURE."""
    first_any = None
    for pat in _MAPPED_NETLIST_GLOBS:
        for hit in sorted(project.glob(pat)):
            rel = str(hit.relative_to(project))
            if first_any is None:
                first_any = rel
            try:
                if not _is_generic_seq_netlist(hit.read_text(errors="replace")):
                    return rel   # genuinely tech-mapped → usable by `fault cut`
            except OSError:
                continue
    return first_any or _MAPPED_NETLIST_FALLBACK


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else "")
    p.add_argument("project_dir")
    p.add_argument("--clock", required=True, help="Functional clock name (e.g. clk)")
    p.add_argument("--netlist", default=None,
                   help="Mapped netlist (used only if a cut netlist is absent; "
                        "auto-discovered: phase2/stage2/synth/*_synth.v)")
    p.add_argument("--cut-netlist", default="phase2/stage2/dft/cut_netlist.v",
                   help="Combinational full-scan cut netlist (reused if present;"
                        " else produced by `fault cut`)")
    p.add_argument("--liberty", action="append", default=None,
                   help="Corner Liberty, repeatable for the complete cell set "
                        "(read AS LOGIC to gate-levelise; "
                        "container-absolute /pdk|/foss or project-relative; "
                        "auto-discovered: input/pdk/liberty/*typ*.lib)")
    p.add_argument("--top", default=None,
                   help="Top module name (auto-derived from the mapped "
                        "netlist's name/first module when omitted)")
    p.add_argument("--dff-cells", default=None,
                   help="Flop cell names for `fault cut` (auto-detected + "
                        "unioned when omitted)")
    p.add_argument("--capture-control", action="append", type=_capture_control, default=[],
                   help="Fix a documented capture-mode input as NAME=0 or NAME=1; may be repeated.")
    p.add_argument("--multi-target", action="store_true",
                   help="Use shared LOC SAT queries and drop targets hit by each generated pattern.")
    p.add_argument("--target-order-seed", type=int,
                   help="Shuffle the selected target list reproducibly without changing its population.")
    coverage = p.add_mutually_exclusive_group()
    coverage.add_argument("--floor", type=float, default=TDF_LOGIC_FLOOR_DEFAULT,
                   help=f"TDF logic-coverage floor %% (chosen; default "
                        f"{TDF_LOGIC_FLOOR_DEFAULT}; at-speed grading "
                        "deferred). The sibling gate is authoritative.")
    coverage.add_argument("--observe-only", action="store_true",
                          help="Report measured coverage without an acceptance target.")
    p.add_argument("--max-faults", type=int, default=DEFAULT_MAX_FAULTS,
                   help="DECLARED fault-sample size (default 0 = the full "
                        "fault list; a project declaration in "
                        f"{DECLARATION_FILE} takes precedence). Never sized "
                        "from host speed; total vs sampled are reported.")
    p.add_argument("--pdk-dir", default=None,
                   help="PDK dir mounted at /pdk (default ../shared_pdk for the "
                        "commercial model, if present)")
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--json", default=None,
                   help="Report path (default reports/phase2/dft/"
                        "transition_coverage.json)")
    args = p.parse_args(argv)

    project = Path(args.project_dir).resolve()
    if not project.is_dir():
        print(f"{_PROGRAM}: not a directory: {project}", file=sys.stderr)
        return 2

    # Chip-AGNOSTIC auto-discovery for omitted inputs (never a chip-named
    # default): first glob hit under the flow's canonical emit locations.
    def _first_rel(pat: str, fallback: str) -> str:
        hits = sorted(project.glob(pat))
        return str(hits[0].relative_to(project)) if hits else fallback

    if args.netlist is None:
        args.netlist = discover_mapped_netlist(project)
    if args.liberty is None:
        # Chip/PDK-AGNOSTIC: project PDK glob → the flow's recorded corner
        # Liberty (pvt_matrix.json) → shared OSS default. NEVER a dead relative
        # fallback (which made gate-levelise read a missing file → false FAIL).
        args.liberty = _resolve_design_liberty(project, None)
    elif len(args.liberty) == 1:
        args.liberty = args.liberty[0]
    if args.top is None:
        # The top must name a module of the netlist this run will ACTUALLY
        # gate-levelise. When a cut netlist is already present it is REUSED
        # verbatim (see load_or_build_cut_netlist) and the mapped netlist is
        # never read — so deriving the top from the mapped netlist asks yosys
        # `hierarchy -top <A>` about a file that only contains <B>. A project
        # that emits more than one *_synth.v (e.g. a chip-top wrapper beside
        # the core) picks the wrong one by glob order and the whole TDF run
        # dies with "ERROR: Module `<A>' not found!" — recorded as "ATPG could
        # not run", i.e. no transition-coverage statement at all.
        # So: when the cut netlist exists, IT is the subject; derive from it.
        _cut = project / args.cut_netlist
        _subject = _cut if _cut.is_file() else None
        if _subject is not None:
            _m = re.search(r"(?m)^\s*module\s+\\?([A-Za-z_]\w*)",
                           _subject.read_text(errors="replace"))
            if not _m:
                print(f"{_PROGRAM}: cannot derive --top (no module in cut "
                      f"netlist {args.cut_netlist})", file=sys.stderr)
                return 2
            args.top = _m.group(1)
        else:
            # No cut netlist yet — `fault cut` will build one FROM the mapped
            # netlist, so the mapped netlist is the subject. Unchanged.
            stem = Path(args.netlist).stem
            if stem.endswith("_synth"):
                args.top = stem[: -len("_synth")]
            else:
                _nl = project / args.netlist
                _m = re.search(r"(?m)^\s*module\s+([A-Za-z_]\w*)",
                               _nl.read_text(errors="replace")) \
                    if _nl.is_file() else None
                if not _m:
                    print(f"{_PROGRAM}: cannot derive --top (no mapped netlist "
                          f"at {args.netlist})", file=sys.stderr)
                    return 2
                args.top = _m.group(1)

    pdk_dir = None
    if args.pdk_dir:
        pdk_dir = Path(args.pdk_dir).resolve()
    else:
        cand = project.parent / "shared_pdk"
        if cand.exists():
            pdk_dir = cand

    exit_code, report = run_tdf_atpg(
        project, netlist_rel=args.netlist, cut_rel=args.cut_netlist,
        liberty=args.liberty, top=args.top, clock=args.clock,
        dff_cells=args.dff_cells, floor=None if args.observe_only else args.floor, max_faults=args.max_faults,
        pdk_dir=pdk_dir, timeout=args.timeout,
        capture_controls=dict(args.capture_control),
        **({"multi_target": True} if args.multi_target else {}),
        **({"target_order_seed": args.target_order_seed} if args.target_order_seed is not None else {}))

    if args.json:
        json_path = Path(args.json)
    elif _pl is not None:
        json_path = _pl.report_path(project, "dft/transition_coverage.json")
    else:
        json_path = project / "reports/phase2/dft/transition_coverage.json"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2))

    v = report.get("verdict")
    trunc = report.get("ungraded_faults") or 0
    print(f"{_PROGRAM}: verdict={v} "
          f"test_cov={report.get('tdf_test_coverage_pct')}% "
          f"detected={report.get('detected')} redundant={report.get('redundant')} "
          f"aborted={report.get('aborted')} "
          f"graded={report.get('tdf_faults_sampled')}/"
          f"{report.get('tdf_faults_total')} "
          + (f"ungraded={trunc} " if trunc else "")
          + f"patterns={report.get('launch_capture_pattern_count')}")
    if exit_code != 0 and v != "NOT_APPLICABLE":
        print(f"  (see {json_path})", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
