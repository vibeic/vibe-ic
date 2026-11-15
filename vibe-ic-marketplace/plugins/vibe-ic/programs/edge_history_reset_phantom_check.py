#!/usr/bin/env python3
"""Describe constant-reset history structure without choosing event semantics.

An input reset/rearming/valid-window contract is needed to decide whether a
pre-existing level counts as an event or an interval may be discarded. This
source-only observer has no such contract and emits information, not a behavior
verdict or repair. Native input-derived verification owns any demonstrated error.
"""
from __future__ import annotations

# --- sibling-import path (vibe-ic#2104) ------------------------------------
# `programs/` is a flat directory whose modules import each other by BARE
# name. Python puts a file's own directory on `sys.path` only when that file
# is run as `__main__`; under `importlib.util.spec_from_file_location` — how
# the gates, the wiring audit and much of the suite load a program — it does
# not, so every bare sibling import below raises ModuleNotFoundError. Measured
# on the base tree: 454 of the 1385 top-level programs died that way. Restore
# the condition the file is written for. Idempotent, and the same shape the
# sibling programs that already carry it use.
import os as _os                                                    # noqa: E402
import sys as _sys                                                  # noqa: E402

if _os.path.dirname(_os.path.abspath(__file__)) not in _sys.path:
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
# ---------------------------------------------------------------------------


import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

try:
    from _specrtl_common import rtl_source_files
except ImportError:                      # packaged relative import
    from ._specrtl_common import rtl_source_files

_LINE_COMMENT = re.compile(r"//.*?$", re.M)
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)

# `prev <= sig;` — a plain register-the-signal assignment, nothing else.
_HISTORY_ASSIGN = re.compile(
    r"(?<![\w$])([A-Za-z_]\w*)\s*<=\s*([A-Za-z_]\w*)\s*;")

# Any edge term over the pair, in the spellings RTL actually uses.
def _edge_terms(sig: str, prev: str) -> List[re.Pattern]:
    s, p = re.escape(sig), re.escape(prev)
    return [re.compile(pat) for pat in (
        rf"{s}\s*&&?\s*[!~]\s*{p}\b",       # sig && !prev   /  sig & ~prev
        rf"[!~]\s*{p}\s*&&?\s*{s}\b",       # !prev && sig
        rf"{s}\s*\^\s*{p}\b",               # sig ^ prev
        rf"{p}\s*\^\s*{s}\b",
        rf"[!~]\s*{s}\s*&&?\s*{p}\b",       # falling edge: !sig && prev
        rf"{p}\s*&&?\s*[!~]\s*{s}\b",
    )]


def strip_comments(text: str) -> str:
    return _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub(" ", text))


@dataclass
class Finding:
    rule: str
    severity: str
    message: str
    file: str = ""
    line: Optional[int] = None
    symbol: str = ""


@dataclass
class AuditResult:
    program: str
    passed: Optional[bool]
    findings: List[Finding] = field(default_factory=list)
    summary: dict = field(default_factory=dict)


def _reset_blocks(text: str) -> List[str]:
    """The bodies of reset arms — `if (!rst) ... ` / `if (rst) ...`.

    Deliberately textual and generous: a reset arm this misses simply produces
    no finding, which is the safe direction for a check that must not cry wolf.
    """
    out = []
    for m in re.finditer(r"\bif\s*\(\s*([!~]?\s*[A-Za-z_]\w*)\s*\)", text):
        cond = m.group(1).replace(" ", "")
        bare = cond.lstrip("!~").lower()
        if not re.search(r"rst|reset|clr|clear", bare):
            continue
        body = text[m.end():m.end() + 900]
        cut = re.search(r"\belse\b", body)
        out.append(body[:cut.start()] if cut else body)
    return out


def check_text(code: str):
    """(findings, status) — the interface cvdp_gate's structural gates consume."""
    text = strip_comments(code or "")
    findings: List[Finding] = []
    if not text.strip():
        return findings, "SKIP"

    resets = _reset_blocks(text)
    if not resets:
        return findings, "NOT_MEASURED"

    seen = set()
    for m in _HISTORY_ASSIGN.finditer(text):
        prev, sig = m.group(1), m.group(2)
        if prev == sig or prev in seen:
            continue
        # It is only a HISTORY register if an edge term over the pair exists.
        if not any(p.search(text) for p in _edge_terms(sig, prev)):
            continue
        # Record the structural constant-reset relationship without inferring a defect.
        const = re.compile(
            rf"(?<![\w$]){re.escape(prev)}\s*<=\s*("
            rf"\d*'\s*[bhdoBHDO]?[0-9a-fA-FxXzZ_]+|\d+)\s*;")
        for rb in resets:
            hit = const.search(rb)
            if not hit:
                continue
            seen.add(prev)
            findings.append(Finding(
                rule="EDGE_HISTORY_RESET_TO_CONSTANT",
                severity="INFO",
                symbol=prev,
                line=text.count("\n", 0, m.start()) + 1,
                message=(
                    f"'{prev}' tracks '{sig}' and resets to {hit.group(1)}. "
                    "Whether reset release creates a valid event depends on the "
                    "input's reset, rearming and valid-window contract; no "
                    "history initialization or interval discard is inferred."),
            ))
            break
    return findings, "NOT_MEASURED"


def audit(path: str) -> AuditResult:
    root = Path(path).resolve()
    res = AuditResult(program="edge_history_reset_phantom_check", passed=None)
    if not root.exists():
        res.passed = False
        res.summary = {"files_scanned": 0, "status": "CANNOT_CHECK"}
        res.findings.append(Finding("PATH_MISSING", "ERROR", f"not found: {path}"))
        return res
    files = [root] if root.is_file() else list(rtl_source_files(root))
    if not files:
        res.summary = {"files_scanned": 0, "status": "CANNOT_CHECK"}
        return res
    base = root if root.is_dir() else root.parent
    for f in files:
        fs, _ = check_text(f.read_text(errors="replace"))
        for x in fs:
            x.file = str(f.relative_to(base)) if str(f).startswith(str(base)) else str(f)
        res.findings.extend(fs)
    res.summary = {"files_scanned": len(files),
                   "violations": None, "status": "NOT_MEASURED"}
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("path", nargs="?", default=".")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true",
                    help="legacy option; structural observations do not establish violations")
    a = ap.parse_args()
    r = audit(a.path)
    if a.json:
        print(json.dumps(asdict(r), indent=2))
    else:
        for f in r.findings:
            loc = f"{f.file}:{f.line}" if f.line else f.file
            print(f"[{f.severity}] {f.rule} ({loc}): {f.message}")
        print(f"\nINFO — {r.summary}")
    if r.summary.get("status") == "CANNOT_CHECK":
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
