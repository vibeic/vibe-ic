#!/usr/bin/env python3
"""
pnr_timing_repair_completeness_check.py — chip-AGNOSTIC static audit of an
OpenROAD P&R Tcl script for the MANDATORY setup-timing-repair sequence.

Background (sta-review SKILL.md captured note, 2026-05-28; v0.1.26)
------------------------------------------------------------------
A PnR script that runs ONLY ``repair_timing -hold`` (and never
``set_wire_rc`` + ``repair_design`` + ``repair_timing -setup``) ships a
silicon-DOA design:

  * Without ``set_wire_rc``, OpenROAD has no per-layer R/C, so STA ignores
    interconnect delay (optimistic) and ``repair_timing -setup`` aborts with
    RSZ-0089. High-fanout control nets (reset_n, FSM state-decode, enable
    nets driving hundreds of flops) stay on zero-strength gates with no
    buffer tree.
  * Worked example (benchmark_clean/sha256, v0.1.25 → v0.1.26): post-route
    WNS = -102.76 ns VIOLATED, mis-attributed to a single-cycle SHA round.
    Real root cause: no ``set_wire_rc`` / ``repair_design`` /
    ``repair_timing -setup``. After adding the chain, WNS = +10.95 ns MET on
    the SAME RTL.

This is GENERAL: universal across OpenROAD-driven PnR (sky130 / gf180 / any
PDK without commercial DC sign-off). Every IC class suffers from unbuffered
high-fanout nets when only hold-repair runs.

What this program checks (inverse of openroad_tcl_deprecation_check.py — that
flags PRESENCE of bad tokens; this flags ABSENCE of required ones)
-----------------------------------------------------------------------------
Given a PnR Tcl script (or a file with an embedded Tcl heredoc), confirm that
ALL of the following appear in the placement/optimisation flow:

  REQUIRED (FAIL if any missing):
    1. set_wire_rc            — per-layer parasitic R/C (else STA optimistic)
    2. repair_design          — fix max-cap / max-slew on high-fanout nets
    3. repair_timing -setup   — close setup paths (needs wire RC + buffer trees)

  EXPECTED-WITH-SETUP (WARN if missing while setup-repair present):
    4. estimate_parasitics    — populate RC before repair (placement or GR)
    5. repair_timing -hold    — hold-fix is still needed (post-CTS / post-GR)

  HOLD-ONLY ANTI-PATTERN (FAIL): a script that has ``repair_timing -hold`` but
    NONE of {set_wire_rc, repair_design, repair_timing -setup} — the exact
    sha256 silicon-DOA shape.

A token counts as "present" if it appears uncommented OR inside a Tcl
``catch {...}`` NONFATAL guard (the runner template wraps every repair command
in ``catch`` — those still execute). A line whose FIRST non-space char is
``#`` is treated as commented-out and does NOT count.

Honest-FAIL contract
--------------------
  * Missing file / unreadable        -> exit 2 (error), never vacuous PASS.
  * Empty / no-Tcl-content file       -> exit 2 (no flow to audit).
  * A real PnR script missing a req   -> exit 1 (FAIL) with the missing list.
  * Only PASS when all 3 required commands are genuinely present.

DIRECTORY MODE (added when this gate was wired into Step 17)
-----------------------------------------------------------
A positional argument that is a DIRECTORY is expanded to every ``pnr*.tcl``
inside it, and the worst verdict across them is returned. Two measured reasons,
both about the same failure — a gate wired onto a path that the corpus does not
use is a gate that never runs:

  * the published run whose silicon-DOA this gate was WRITTEN for names its
    script ``pnr_fixed.tcl``, not ``pnr.tcl``. Wired on the literal
    ``phase3/stage3/pnr/pnr.tcl`` the gate would have returned the
    input-missing tier on exactly that run.
  * the flow's gate commands are evaluated with bash-nullglob semantics, so a
    ``pnr*.tcl`` pattern that matches nothing is DROPPED from argv entirely and
    argparse's own "missing argument" exit happens to be 2. Relying on that
    coincidence to produce the disclosed-skip tier is not a contract.

A directory holding no ``pnr*.tcl`` (a run that never reached P&R) is the
DISCLOSED-SKIP tier, exit 2 — not a pass and not a failure. That is what lets
the gate be wired UNCONDITIONALLY: a `condition_files_exist` on the very script
whose absence would be interesting is the self-disabling shape
`flow_condition_reachability_check` exists to refuse.

In directory mode a deck that restores a checkpoint (`read_db` / `read_def`)
and runs no build, placement or resizer command is NOT a timing session: it is
recorded under `not_timing_sessions` with its sha256 and skipped, never
passed. Measured on spm run23 and the LibreLane chain: the scoped antenna ECO
(`pnr_antenna_isolated_retry.tcl`, v1.24.64) and the pre-CTS head of a split
session (`pnr_cts_head.tcl`, T98) matched `pnr*.tcl` and turned step 17 red
while every deck that placed or optimised carried the chain. The rule reads
what the deck does, not its name; see `_checkpoint_session_without_timing_work`.
Every audited deck also carries its sha256, so the verdict names the bytes.

KNOWN HARDENING GAP
-------------------
The blocking setup-chain audit below remains a token audit, not a Tcl
interpreter. A chain inside a disabled ``if {0} { ... }`` block or quoted in a
``puts`` string can still satisfy that separate audit. The advisory DRV
ordering check parses command words and executable catch/script bodies, so
braced ``puts``/``set`` data cannot masquerade as a DRV census. Neither static
check proves that a conditional command ran; the tool report is the authority.

CLI::

    python3 pnr_timing_repair_completeness_check.py pnr.tcl
    python3 pnr_timing_repair_completeness_check.py phase3/stage3/pnr
    python3 pnr_timing_repair_completeness_check.py pnr.tcl --json out.json

Exit codes::

    0 — PASS: all required setup-repair commands present.
    1 — FAIL: at least one required command missing (or hold-only anti-pattern).
    2 — error / disclosed skip: file missing / unreadable / empty / no Tcl
        content / a directory that holds no P&R script at all.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from _tcl_syntax import tcl_commands as _tcl_commands, tcl_words as _tcl_words


# Each requirement: (key, human_label, regex, severity)
#   severity "required"  -> missing => FAIL
#   severity "expected"  -> missing => WARN (only when setup-repair is present)
REQUIRED = (
    ("set_wire_rc",
     "set_wire_rc (per-layer parasitic R/C)",
     re.compile(r"\bset_wire_rc\b")),
    ("repair_design",
     "repair_design (max-cap / max-slew on high-fanout nets)",
     re.compile(r"\brepair_design\b")),
    ("repair_timing_setup",
     "repair_timing -setup (close setup paths)",
     re.compile(r"\brepair_timing\b[^\n#]*\-setup\b")),
)
EXPECTED = (
    ("estimate_parasitics",
     "estimate_parasitics (populate RC before repair)",
     re.compile(r"\bestimate_parasitics\b")),
    ("repair_timing_hold",
     "repair_timing -hold (hold-fix post-CTS / post-GR)",
     re.compile(r"\brepair_timing\b[^\n#]*\-hold\b")),
)


def _strip_commented(text: str) -> str:
    """Drop lines whose first non-space char is '#' (Tcl comment).

    Lines inside ``catch {...}`` still execute, so they are kept. Only a
    fully-commented-out line is removed. This is deliberately conservative —
    we do not attempt to parse inline trailing comments because a command
    before a trailing ``;# note`` still runs.
    """
    kept: List[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        kept.append(line)
    return "\n".join(kept)


def _looks_like_tcl_pnr(text: str) -> bool:
    """Heuristic: does this contain an OpenROAD P&R Tcl flow at all?

    We require at least one recognisable OpenROAD command so we never audit
    (and FAIL) a file that simply has no P&R flow — that is exit-2 territory,
    not a FAIL.
    """
    anchors = (
        r"\bread_verilog\b", r"\bread_liberty\b", r"\blink_design\b",
        r"\bglobal_placement\b", r"\bdetailed_placement\b",
        r"\bglobal_route\b", r"\bdetailed_route\b",
        r"\bclock_tree_synthesis\b", r"\bplace_pins\b",
        r"\brepair_timing\b", r"\brepair_design\b", r"\bset_wire_rc\b",
        r"\bplace_pins\b", r"\binitialize_floorplan\b",
    )
    return any(re.search(a, text) for a in anchors)


#: Commands through which a deck BUILDS, PLACES or OPTIMISES the design. Only a
#: deck that runs at least one of them carries the timing-repair obligation this
#: gate audits: the silicon-DOA shape is an optimising session that never ran
#: the setup chain. `set_wire_rc` / `estimate_parasitics` are deliberately not
#: here: they set up parasitics and change no cell, wire or placement.
_TIMING_BEARING = re.compile(
    r"\b(?:read_verilog|link_design|initialize_floorplan|global_placement"
    r"|detailed_placement|place_design|clock_tree_synthesis|repair_design"
    r"|repair_timing|repair_clock_nets|repair_tie_fanout|buffer_ports"
    r"|remove_buffers)\b")

#: A deck that resumes from a checkpoint the run already wrote.
_CHECKPOINT_RESTORE = re.compile(r"^\s*(?:read_db|read_def)\b", re.M)


def _checkpoint_session_without_timing_work(text: str) -> bool:
    """True for a deck that restores an existing checkpoint and neither
    builds, places nor optimises anything in it.

    Two such decks share the step-17 directory with the P&R flow and match
    `pnr*.tcl`, so directory mode used to FAIL them for a chain they have no
    business running:

      * the scoped antenna ECO (`pnr_antenna_isolated_retry*.tcl`,
        v1.24.64): `read_db` of the routed pre-repair checkpoint, then
        `repair_antennas` + `detailed_route -nets <targets>`, and it REFUSES
        itself if any existing cell moved. A setup chain there would break
        the very contract the session proves;
      * the pre-CTS head of a split session (`pnr_cts_head.tcl`, T98) when
        placement was ingested: `read_def placed.def`, parasitics set,
        checkpoint written. The chain runs in the tail it hands off to, and
        that tail is audited.

    The decision reads what the deck DOES, never its name. A checkpoint deck
    that runs any placement or resizer command (a hold-only
    `read_db` + `repair_timing -hold`, a `read_def` + `detailed_placement`) is
    still audited and still FAILs without the chain.
    """
    active = _strip_commented(text)
    return (bool(_CHECKPOINT_RESTORE.search(active))
            and not _TIMING_BEARING.search(active))


def _tcl_script_events(script: str, base: int = 0) -> List[Tuple[int, str, set[str]]]:
    """Find commands, including executed catch bodies and substitutions.

    A braced word is literal data unless its command treats it as a script.
    This keeps `puts {report_check_types ...}` from becoming a DRV census.
    """
    events = []

    def substitutions(word: Tuple[str, str, int]) -> None:
        _, content, offset = word
        for match in re.finditer(r"\[([^\[\]]+)\]", content, re.S):
            events.extend(_tcl_script_events(match.group(1), offset + match.start(1)))

    for offset, command in _tcl_commands(script, base):
        words = _tcl_words(command, offset)
        if not words or words[0][0] != "bare" or words[0][1].startswith("#"):
            continue
        name = words[0][1]
        # Native log_cmd dispatches its literal command word and arguments.
        # Recognize only the existing DRV events; keep script/data traversal
        # tied to the original command below, not an arbitrary wrapper target.
        dispatched = (words[1:] if name == "log_cmd" and len(words) > 1
                      and words[1][0] == "bare" else words)
        if dispatched[0][1] in ("repair_timing", "repair_antennas", "repair_design",
                                 "report_check_types"):
            flags = {word[1][1:] for word in dispatched[1:]
                     if word[0] == "bare" and word[1].startswith("-")}
            events.append((dispatched[0][2], dispatched[0][1], flags))
        if name in ("catch", "eval", "uplevel"):
            body = next((word for word in words[1:] if word[0] == "braced"), None)
            if body:
                events.extend(_tcl_script_events(body[1], body[2]))
        elif name == "if":
            index = 1
            while index < len(words):
                if words[index][1] == "elseif":
                    index += 1
                    continue
                if words[index][1] == "else":
                    index += 1
                    if index < len(words) and words[index][0] == "braced":
                        events.extend(_tcl_script_events(words[index][1], words[index][2]))
                    break
                condition = words[index]
                substitutions(condition)
                index += 1
                if index < len(words):
                    body = words[index]
                    if body[0] == "braced" and condition[1].strip() != "0":
                        events.extend(_tcl_script_events(body[1], body[2]))
                    index += 1
        elif name in ("while", "foreach", "for"):
            for word in words[1:-1]:
                if word[0] != "braced":
                    substitutions(word)
            if len(words) > 1 and words[-1][0] == "braced":
                events.extend(_tcl_script_events(words[-1][1], words[-1][2]))
        else:
            for word in words[1:]:
                if word[0] != "braced":
                    substitutions(word)
    return events


def drv_sequence(text: str) -> Dict[str, Any]:
    """Advisory ordering proof for the last cell-changing repair.

    ``repair_design`` is the DRV repair operation.  A later timing or antenna
    edit requires another repair or a tool DRV census.  A census proves that
    the limits were *checked*, not that the reported count is zero; the
    sign-off report remains the authority for that verdict.
    """
    active = _strip_commented(text)
    events = sorted(_tcl_script_events(active), key=lambda event: event[0])
    pending = None
    axes = set()
    for _, kind, flags in events:
        if kind in ("repair_timing", "repair_antennas"):
            pending = kind
            axes.clear()
        elif kind == "repair_design":
            pending = None
            axes.clear()
        elif kind == "report_check_types" and pending:
            axes.update(flags & {"max_slew", "max_capacitance", "max_fanout"})
            if len(axes) == 3:
                pending = None
    return {"verdict": "FAIL" if pending else "PASS",
            "severity": "ADVISORY", "last_unchecked_edit": pending,
            "event_count": len(events),
            "missing_axes": sorted({"max_slew", "max_capacitance", "max_fanout"} - axes)
            if pending else []}


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class TokenFinding:
    key: str
    label: str
    present: bool
    severity: str  # "required" | "expected"


def audit(script_path: Path) -> Tuple[str, List[TokenFinding], Dict[str, Any]]:
    raw = script_path.read_text(errors="replace")
    active = _strip_commented(raw)

    findings: List[TokenFinding] = []
    for key, label, rx in REQUIRED:
        findings.append(TokenFinding(key, label, bool(rx.search(active)), "required"))
    for key, label, rx in EXPECTED:
        findings.append(TokenFinding(key, label, bool(rx.search(active)), "expected"))

    by_key = {f.key: f for f in findings}
    missing_required = [f.label for f in findings
                        if f.severity == "required" and not f.present]
    missing_expected = [f.label for f in findings
                        if f.severity == "expected" and not f.present]

    setup_present = (by_key["set_wire_rc"].present
                     and by_key["repair_design"].present
                     and by_key["repair_timing_setup"].present)
    hold_present = by_key["repair_timing_hold"].present

    # Hold-only anti-pattern: hold-repair runs but NONE of the setup chain.
    hold_only_antipattern = (
        hold_present
        and not by_key["set_wire_rc"].present
        and not by_key["repair_design"].present
        and not by_key["repair_timing_setup"].present
    )

    if missing_required:
        verdict = "FAIL"
    elif missing_expected:
        verdict = "WARN"
    else:
        verdict = "PASS"

    summary = {
        "setup_repair_chain_present": setup_present,
        "hold_repair_present": hold_present,
        "hold_only_antipattern": hold_only_antipattern,
        "missing_required": missing_required,
        "missing_expected": missing_expected,
        "drv_sequence": drv_sequence(raw),
    }
    return verdict, findings, summary


#: What a DIRECTORY positional expands to. `pnr_fixed.tcl` is a real published
#: name; `sta_one.tcl` / `magic_stream_out.tcl` / `metal_fill_*.tcl` sit in the
#: same directory and are NOT P&R flows, so the glob is deliberately narrow.
_PNR_SCRIPT_GLOB = "pnr*.tcl"

_WORST = {"PASS": 0, "WARN": 1, "FAIL": 2}


def _expand(paths: List[str]) -> Tuple[List[Path], List[str]]:
    """Resolve positionals to concrete scripts. Returns (scripts, skips)."""
    scripts: List[Path] = []
    skips: List[str] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            hits = sorted(p.glob(_PNR_SCRIPT_GLOB))
            if not hits:
                skips.append(f"{p}: no {_PNR_SCRIPT_GLOB} in this directory")
            scripts.extend(hits)
        elif p.is_file():
            scripts.append(p)
        else:
            skips.append(f"{p}: not found")
    # de-dup, order-stable
    seen, out = set(), []
    for s in scripts:
        r = s.resolve()
        if r not in seen:
            seen.add(r)
            out.append(s)
    return out, skips


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Audit an OpenROAD P&R Tcl script for the mandatory "
                    "setup-timing-repair sequence (set_wire_rc + "
                    "repair_design + repair_timing -setup). Catches the "
                    "hold-only silicon-DOA anti-pattern. A DIRECTORY "
                    "positional expands to every pnr*.tcl inside it.")
    ap.add_argument("script", nargs="+",
                    help="PnR Tcl script(s), or a directory holding pnr*.tcl")
    ap.add_argument("--json", help="write JSON report to this path")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    scripts, skips = _expand(args.script)
    single = len(args.script) == 1 and Path(args.script[0]).is_file()

    audited: List[Dict[str, Any]] = []
    not_timing: List[Dict[str, Any]] = []
    for path in scripts:
        try:
            raw = path.read_text(errors="replace")
        except OSError as exc:
            skips.append(f"{path}: cannot read ({exc})")
            continue
        if not raw.strip():
            skips.append(f"{path}: empty file, no PnR flow to audit")
            continue
        if not _looks_like_tcl_pnr(raw):
            skips.append(f"{path}: no OpenROAD P&R Tcl flow detected "
                         f"(no read_verilog/global_placement/repair_* anchors)")
            continue
        if not single and _checkpoint_session_without_timing_work(raw):
            # Directory mode only: a script named on the command line is the
            # caller's explicit subject and is always audited.
            not_timing.append({"script": str(path), "sha256": _sha256(path),
                               "reason": "NOT_A_TIMING_SESSION: restores a "
                                         "checkpoint and runs no build, "
                                         "placement or resizer command"})
            skips.append(f"{path}: NOT_A_TIMING_SESSION ({not_timing[-1]['sha256']})")
            continue
        verdict, findings, summary = audit(path)
        audited.append({"script": str(path), "sha256": _sha256(path),
                        "verdict": verdict,
                        "summary": summary,
                        "findings": [asdict(f) for f in findings]})

    if not audited:
        # DISCLOSED SKIP (exit 2), never a vacuous PASS: nothing auditable was
        # found, and "no P&R script here" is a different fact from "the P&R
        # script is complete".
        for s in skips:
            print(f"error: {s}", file=sys.stderr)
        if not skips:
            print("error: no P&R Tcl script to audit", file=sys.stderr)
        print("VACUOUS_PASS: pnr_timing_repair_completeness_check — "
              "no OpenROAD P&R Tcl flow to audit (NOT CHECKED)")
        return 2

    worst = max(audited, key=lambda a: _WORST[a["verdict"]])
    verdict = worst["verdict"]
    summary = worst["summary"]
    report = {
        "gate": "pnr_timing_repair_completeness_check",
        "verdict": verdict,
        "script": worst["script"],
        "summary": summary,
        "findings": worst["findings"],
        "audited": audited,
        "not_timing_sessions": not_timing,
        "skipped": skips,
    }
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n")

    for a in audited:
        s = a["summary"]
        scope = "" if single else f" [{a['script']}]"
        print(f"{a['verdict']}: pnr_timing_repair_completeness_check{scope} — "
              f"setup_chain={'yes' if s['setup_repair_chain_present'] else 'NO'}; "
              f"hold={'yes' if s['hold_repair_present'] else 'no'}; "
              f"missing_required={s['missing_required'] or 'none'}")
        if s["hold_only_antipattern"]:
            print("  [hold_only_antipattern] script runs `repair_timing -hold` "
                  "but NONE of {set_wire_rc, repair_design, "
                  "repair_timing -setup} — this is the silicon-DOA shape "
                  "(optimistic STA, unbuffered high-fanout nets).")
        if args.verbose or a["verdict"] != "PASS":
            for f in a["findings"]:
                mark = "ok" if f["present"] else "MISSING"
                print(f"  [{f['severity']}] {f['label']}: {mark}")
    for s in skips:
        print(f"  skipped: {s}")

    return 0 if verdict in ("PASS", "WARN") else 1


if __name__ == "__main__":
    sys.exit(main())
