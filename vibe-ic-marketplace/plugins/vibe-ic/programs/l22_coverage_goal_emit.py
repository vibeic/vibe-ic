#!/usr/bin/env python3
"""l22_coverage_goal_emit.py — lift measurable coverage targets out of the
design's own input docs and into L22, the layer that CONSUMES them.

VERDICT SEMANTICS: **REPAIRS** (exit 0 unless L22 is unreadable).
This is not a gate. It is the emitter whose absence
`l22_verification_plan_measurable_check` reports as
TARGET_OUTSIDE_CONSUMING_LAYER.

The measured defect
------------------------------------------------------------------
Measured on a real run (spm, plugin v1.6.1, phase1 doc mode):

    L22_VERIFICATION_PLAN.json : coverage_goals = []   (0 of 0 measurable)
                                 prose_item_count = 6
                                 verification_plan_present = "implicit"

    input doc L7, line 45      : "Toggle / branch coverage(資訊性) | ≥ 95%"

The target IS stated by the design, and the gate's own F2 check FINDS
it — it reports `coverage_target_hits_input_docs: 1`. What is missing is
purely the write-back: nothing lifts the found target into L22, so
`coverage_goals[]` stays empty and no downstream coverage gate has a
number to compare a measurement against.

That the gate already locates the line is exactly what makes this
Bucket A: the detection is a solved, deterministic problem, and this
module reuses THE GATE'S OWN regex and framing helper rather than
reimplementing them. A separate predicate here could drift out of
agreement with the gate and produce goals the gate still rejects.

What is emitted, and what is NOT
------------------------------------------------------------------
For every framed hit (a percentage adjacent to coverage vocabulary,
with requirement framing within the same +/-160-char window the gate
uses) one goal is emitted carrying:

    name        the coverage vocabulary term that matched
    target_pct  the percentage, as a float a gate can compare against
    signoff_gate  whether the design says this target BLOCKS sign-off
    source      the input document, PROJECT-RELATIVE
    line        the line in that document

`source` must be relative, and was not. `framed_hits` returns
`str(path)` off a glob of the resolved project dir, so the emitted goal
carried an absolute path — `/…/<checkout>/phase1/input_doc/<file>` — into
an L document. That is right for a gate REPORT, which is a run record
whose job is to say where the run happened, and wrong for an L document,
which is a design artefact the flow reads back, diffs across runs and
compares between designs: the same design emitted from two checkouts
produced two different L22s and neither was comparable to the other.
Measured across the tracked corpus, 2550 of 2554 L documents already use
a project-relative provenance path; this emitter added one absolute path
per design the moment it ran. Relativisation (and the policy for an
input that lives OUTSIDE the project, which is recorded as an explicit
`<outside-project>/<basename>` marker rather than dropped or emitted
absolute) lives in `l_doc_consumer_contract.project_relative_source`,
next to the code that produced the absolute path. `line` is untouched: a
line number is a property of the file, not of the machine.

`signoff_gate` is load-bearing and defaults to True. A design may state
a measurable target and explicitly mark it informational ("資訊性",
"非 sign-off gate"). Emitting such a target as a blocking one would
invent a sign-off condition the design never asked for; dropping it
would lose a stated requirement. So it is emitted WITH the qualifier
recorded, and the qualifier phrase is kept in `signoff_qualifier` so a
human can audit the call.

How that contract was violated, and by what
------------------------------------------------------------------
This module borrows the consumer gate's detection, and the gate's own
policy is to DISCARD a hit whose line the document disclaims — right
for a gate ("is my layer missing a requirement?"), wrong for an emitter
("what did the design declare?"). Inheriting it silently dropped the
informational goal instead of emitting it non-blocking. MEASURED:
16 of 21 probed qualifier values emitted NOTHING at all, and the 5 that
survived were the WEAKEST disclaimers — the ones this module's private
list knew and the shared one did not. The strongest, most explicit
disclaimers ("informational", "not a sign-off gate", "資訊性") were the
ones that vanished. A consumer reading `coverage_goals[]` saw a design
with no coverage goal whatsoever.

Two corrections, both keeping the predicate shared:
  * detection opts in via `framed_hits(..., include_non_normative=True)`,
    so the disclaimed hit is RETAINED and carries the line-scoped verdict;
  * the qualifier vocabulary moved OUT of this file into
    `l_doc_consumer_contract.signoff_qualifier()`. The private copy had
    drifted from the shared one in both directions.

The qualifier is scoped to the hit's OWN LINE, never to the ±160-char
context. MEASURED with the context scope: a table row explicitly marked
`sign-off` was emitted `signoff_gate: False` because its NEIGHBOUR said
`advisory` — silently downgrading a real sign-off condition. A document
disclaims the row it is written on; proximity is not membership.

Refusals (never invent a target)
------------------------------------------------------------------
  * No framed hit  => nothing is emitted. The gate keeps FAILing if the
    design really did state a target somewhere this predicate cannot
    see; a fabricated goal would convert that into a false PASS.
  * A hit with no parseable percentage => skipped and reported.
  * An EXISTING coverage_goals[] entry is never modified or removed.
    Re-running is idempotent: a goal already present for the same
    (name, target_pct) is not duplicated.

chip-AGNOSTIC: no design name, PDK name or vendor literal. Keyed on
document vocabulary and structure only.

Usage:
    python3 l22_coverage_goal_emit.py <project_dir> [--json OUT] [--dry-run]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

from l_doc_consumer_contract import (  # noqa: E402
    framed_hits,
    input_doc_texts,
    project_relative_source,
    signoff_qualifier,
)
# THE L-document write chokepoint — records the producing release on the L22
# this emitter rewrites.
import l_doc_generator_stamp as _stamp  # noqa: E402

TOOL = "l22_coverage_goal_emit"


def _gate_module():
    """Import the consumer gate so we can borrow ITS regex verbatim.

    Reusing the gate's own pattern is the point: an emitter with a
    private predicate can emit goals the gate does not accept, or miss
    targets the gate does find, and the disagreement surfaces as a
    FAIL nobody can act on."""
    path = _HERE / "l22_verification_plan_measurable_check.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(
        "l22_verification_plan_measurable_check", path)
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
    except Exception:
        return None
    return m


# The coverage vocabulary terms, longest-first, so `branch coverage`
# wins over the bare `coverage` when naming the emitted goal.
_VOCAB = (
    "code coverage", "functional coverage", "branch coverage",
    "toggle coverage", "statement coverage", "assertion coverage",
    "fault coverage", "coverage", "covered",
)
# Keep this deliberately narrower than the general vocabulary above: these
# are the dimensions the existing coverage consumer measures independently.
# A source may put one percentage over more than one of them (for example,
# ``toggle / branch coverage``); reducing that clause to the first matching
# phrase silently drops part of the requirement.
_MEASURED_DIMENSION_WORDS = (
    ("line", ("line", "lines", "statement", "statements", "code")),
    ("toggle", ("toggle", "toggles")),
    ("branch", ("branch", "branches", "decision", "decisions",
                "condition", "conditions")),
)
_RE_PCT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")

# The phrases by which a design marks a stated target as NOT a sign-off
# gate live in `l_doc_consumer_contract.signoff_qualifier()`, NOT here.
# A private copy lived in this file and drifted from the shared one in
# both directions — see the module docstring.

_L22_NAME = "L22_VERIFICATION_PLAN.json"
_GOAL_KEY = "coverage_goals"


def _metric_name(match_text: str) -> Optional[str]:
    low = match_text.lower()
    if re.search(r"(?<![a-z0-9])coverage(?![a-z0-9])", low):
        dimensions = [
            dimension
            for dimension, words in _MEASURED_DIMENSION_WORDS
            if any(re.search(r"(?<![a-z0-9])" + re.escape(word)
                             + r"(?![a-z0-9])", low)
                   for word in words)
        ]
        if len(dimensions) > 1:
            return " / ".join(dimensions) + " coverage"
    for term in _VOCAB:
        if term in low:
            return term
    return None


def _pct(match_text: str) -> Optional[float]:
    m = _RE_PCT.search(match_text)
    if not m:
        return None
    try:
        v = float(m.group(1))
    except ValueError:
        return None
    return v if 0.0 <= v <= 100.0 else None


def _hit_targets(hit: Dict[str, Any]) -> tuple[List[tuple[str, float, str]], str]:
    """Return clause-bound ``(name, percentage, evidence)`` targets.

    ``framed_hits`` correctly establishes that a requirement exists, but its
    diagnostic context is a whole sentence.  One sentence may contain two
    independently thresholded clauses; collecting every dimension from that
    sentence and the first percentage would fabricate a shared predicate.
    Semicolon-separated clauses are representable and stay separate.  Any
    other multi-percentage shape refuses rather than guessing the binding.
    """
    line = str(hit.get("line_text") or "").strip()
    percentages = list(_RE_PCT.finditer(line))
    if len(percentages) > 1:
        clauses = [part.strip() for part in re.split(r"[;；]", line)
                   if part.strip()]
        targets: List[tuple[str, float, str]] = []
        for clause in clauses:
            clause_percentages = list(_RE_PCT.finditer(clause))
            if not clause_percentages:
                continue
            if len(clause_percentages) != 1:
                return [], "multiple percentages cannot be bound to clauses"
            name = _metric_name(clause)
            pct = _pct(clause)
            if name is None or pct is None:
                return [], "a percentage clause has no unambiguous coverage metric"
            targets.append((name, pct, clause))
        if len(targets) != len(percentages):
            return [], "distinct percentages are not independently representable"
        return targets, ""

    text = str(hit.get("match") or "")
    ctx = str(hit.get("context") or "")
    name = (_metric_name(line) or _metric_name(text) or _metric_name(ctx))
    pct = _pct(text)
    if pct is None:
        pct = _pct(line)
    if pct is None:
        pct = _pct(ctx)
    if name is None or pct is None:
        return [], "no parseable metric/percentage"
    return [(name, pct, line or text[:200])], ""


def _generated_docs(project: Path) -> Path:
    return project / "phase1" / "generated_docs"


def _acceptance_table_goals(project: Path) -> List[Dict[str, Any]]:
    """Lift stated percentage-PASS requirements, never measured results.

    Header roles establish acceptance intent. Keep all original cells: a
    population/scope is part of the requirement and must not be deduplicated
    merely because another row has the same name and percentage.
    """
    result: List[Dict[str, Any]] = []
    criteria = {"判定", "必過判定", "必过判定", "接受區間", "acceptance criterion", "acceptance criteria",
                "pass criterion", "pass criteria", "acceptance range"}
    names = {"測試類別", "测试类别", "指標", "指标", "metric", "test category", "test class"}
    gate_headers = {"是否 sign-off gate", "sign-off gate", "signoff gate"}
    for path, text in input_doc_texts(project):
        lines = text.splitlines()
        for i in range(len(lines) - 1):
            if not lines[i].strip().startswith("|"):
                continue
            header = [c.strip() for c in lines[i].strip().strip("|").split("|")]
            norm = [c.strip("`*").lower() for c in header]
            sep = [c.strip() for c in lines[i+1].strip().strip("|").split("|")]
            if len(sep) != len(header) or not all(re.fullmatch(r":?-{3,}:?", c) for c in sep):
                continue
            ni = [j for j, c in enumerate(norm) if c in names]
            ci = [j for j, c in enumerate(norm) if c in criteria]
            if len(ni) != 1 or len(ci) != 1:
                continue
            gi = next((j for j, c in enumerate(norm) if c in gate_headers), None)
            for k in range(i + 2, len(lines)):
                if not lines[k].strip().startswith("|"):
                    break
                cells = [c.strip() for c in lines[k].strip().strip("|").split("|")]
                if len(cells) != len(header) or not cells[ni[0]]:
                    continue
                criterion = cells[ci[0]]
                parsed_criterion = re.sub(r"^(\*\*|__|`)(.*?)\1$", r"\2", criterion)
                # Method-selection notes do not change a PASS target. Keep
                # the original criterion below; unknown/conditional trailing
                # clauses still refuse instead of becoming unconditional goals.
                match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%\s*PASS"
                                     r"(?:\s*\((?:binary|(?:may|can)\s+use\s+[^()\n]+"
                                     r"|可(?:用|使用)[^()\n]+)\))?",
                                     parsed_criterion, re.I)
                if not match or not 0 <= float(match.group(1)) <= 100:
                    continue
                qualifier = signoff_qualifier(lines[k])
                signoff = qualifier is None
                if gi is not None:
                    declared = cells[gi].lower()
                    if declared in {"yes", "true", "✅", "是"}:
                        signoff = True
                    elif declared in {"no", "false", "❌", "❌ 否", "否"}:
                        signoff = False
                        qualifier = cells[gi]
                    else:
                        # Preserve an undecided gate flag rather than select it.
                        signoff = None
                src, outside = project_relative_source(path, project)
                goal = {"name": cells[ni[0]], "target_pct": float(match.group(1)),
                        "kind": "coverage_goal", "metric_kind": "pass_rate",
                        "criterion": criterion, "source_columns": dict(zip(header, cells)),
                        "signoff_gate": signoff, "signoff_qualifier": qualifier,
                        "source": src, "line": k + 1, "evidence": lines[k].strip(),
                        "extraction_strategy": TOOL + ".acceptance_table"}
                if outside:
                    goal["source_outside_project"] = True
                result.append(goal)
    return result


_PROOF_LEAD_RE = re.compile(
    r"^(?:證明|证明|prove\b|formally\s+(?:prove|verify)\b)", re.I)
_PROOF_MODAL_RE = re.compile(
    r"(?:\b(?:must|shall)\s+be\s+(?:formally\s+)?prov(?:en|ed)\b"
    r"|(?:必須|必须|須|须|應|应)\s*(?:以形式驗證)?\s*證明)", re.I)
_OPTIONAL_RE = re.compile(r"optional|recommended|\bmay\b|建議|建议|可選|可选|選擇性", re.I)


def proof_obligations(project: Path) -> List[Dict[str, Any]]:
    """Statements in which the design requires a proof, one row per line.

    Only a line that opens with a proof verb, or binds one with a modal
    ("must be proven", "必須證明"), is lifted; a line the design marks
    optional or non-sign-off is not.  The statement is kept verbatim with its
    document and line so a property can trace to it.
    """
    rows: List[Dict[str, Any]] = []
    seen: set = set()
    for path, text in input_doc_texts(project):
        for number, raw in enumerate(text.splitlines(), 1):
            line = re.sub(r"^\s*(?:[-*+]|\d+[.)]|#+|>)\s*", "", raw).strip().strip("*_").strip()
            if not (_PROOF_LEAD_RE.search(line) or _PROOF_MODAL_RE.search(line)):
                continue
            if _OPTIONAL_RE.search(raw) or signoff_qualifier(raw):
                continue
            key = (path.stem.lower(), line)
            if key in seen:
                continue
            seen.add(key)
            src, outside = project_relative_source(path, project)
            row = {"name": f"proof_obligation_{path.stem}_{number}", "statement": line,
                   "must_prove": True, "source": src, "line": number,
                   "extraction_strategy": TOOL + ".proof_obligation"}
            if outside:
                row["source_outside_project"] = True
            rows.append(row)
    return rows


def reconstruct_canonical_goals(project: Path) -> Dict[str, Any]:
    """Rebuild producer-owned goals from design inputs, without reading L22.

    Consumers use this result to distinguish an emitter row from a row that
    merely copies the emitter's label.  Keeping reconstruction here ensures
    admission and emission use the same parser, qualifier, and provenance
    rules; the stored claimant row is never an input to this decision.
    """
    gate = _gate_module()
    if gate is None or not hasattr(gate, "_COVERAGE_TARGET_RE"):
        return {"tool": TOOL, "status": "SKIPPED",
                "reason": "consumer gate absent — refusing to emit against "
                          "a predicate it cannot check",
                "framed_hits": 0, "goals": [], "skipped": []}

    # include_non_normative=True — an EMITTER must not inherit a GATE's
    # discard policy. A target the design declares and marks informational
    # is still declared and must be reconstructed with its advisory role.
    hits = framed_hits(input_doc_texts(project), gate._COVERAGE_TARGET_RE,
                       include_non_normative=True)
    goals: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for h in hits:
        targets, refusal = _hit_targets(h)
        if not targets:
            skipped.append({"reason": refusal,
                            "match": str(h.get("match") or "")[:160]})
            continue
        src, src_outside = project_relative_source(h.get("source"), project)
        for name, pct, evidence in targets:
            qualifier_text = (evidence if len(targets) > 1
                              else h.get("line_text") or evidence)
            qualifier = signoff_qualifier(qualifier_text)
            goal = {
                "name": name,
                "target_pct": pct,
                "signoff_gate": qualifier is None,
                "signoff_qualifier": qualifier,
                "source": src,
                "line": h.get("line"),
                "evidence": evidence[:200],
                "extraction_strategy": TOOL,
            }
            if src_outside:
                goal["source_outside_project"] = True
            goals.append(goal)
    goals.extend(_acceptance_table_goals(project))
    return {"tool": TOOL, "status": "OK", "framed_hits": len(hits),
            "goals": goals, "skipped": skipped}


def run(project: Path, dry_run: bool = False) -> Dict[str, Any]:
    reconstructed = reconstruct_canonical_goals(project)
    if reconstructed.get("status") != "OK":
        return dict(reconstructed, emitted_count=0, emitted=[])

    l22_path = _generated_docs(project) / _L22_NAME
    if not l22_path.is_file():
        return {"tool": TOOL, "status": "SKIPPED",
                "reason": f"{_L22_NAME} absent (phase1 has not run?)",
                "emitted_count": 0, "emitted": [], "skipped": []}
    try:
        doc = json.loads(l22_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"tool": TOOL, "status": "ERROR",
                "reason": f"cannot parse {_L22_NAME}: {exc}",
                "emitted_count": 0, "emitted": [], "skipped": []}
    if not isinstance(doc, dict):
        return {"tool": TOOL, "status": "ERROR",
                "reason": f"{_L22_NAME} is not an object",
                "emitted_count": 0, "emitted": [], "skipped": []}

    # WHERE the goals must land. `l_doc_consumer_contract.l_doc_fields()`
    # merges the nested `fields` payload OVER the top level
    # (`merged.update(inner)`), so when a `fields` object exists it WINS.
    # Writing `coverage_goals` at the top level while `fields` carries its
    # own empty list is a silent no-op: the emitter reports success and the
    # gate still reads []. Measured exactly that way before this branch
    # existed. Write into the payload the consumer actually reads.
    payload = doc["fields"] if isinstance(doc.get("fields"), dict) else doc

    existing = payload.get(_GOAL_KEY)
    goals: List[Any] = list(existing) if isinstance(existing, list) else []
    have = {
        (str(g.get("name", "")).lower(), g.get("target_pct"))
        for g in goals if isinstance(g, dict)
    }

    emitted: List[Dict[str, Any]] = []
    skipped = reconstructed["skipped"]
    for goal in reconstructed["goals"]:
        if goal.get("extraction_strategy") != TOOL:
            continue
        key = (str(goal.get("name") or "").lower(), goal.get("target_pct"))
        if key in have:
            continue
        have.add(key)
        goals.append(goal)
        emitted.append(goal)

    # Source-row identity retains separate populations and makes replay stable.
    table_have = {(g.get("source"), g.get("line"), g.get("extraction_strategy"))
                  for g in goals if isinstance(g, dict)}
    for goal in reconstructed["goals"]:
        if goal.get("extraction_strategy") != f"{TOOL}.acceptance_table":
            continue
        key = (goal["source"], goal["line"], goal["extraction_strategy"])
        if key not in table_have:
            goals.append(goal)
            emitted.append(goal)
            table_have.add(key)

    existing_properties = payload.get("formal_properties")
    properties: List[Any] = list(existing_properties) if isinstance(existing_properties, list) else []
    property_have = {(g.get("source"), g.get("line")) for g in properties if isinstance(g, dict)}
    lifted = [row for row in proof_obligations(project)
              if (row["source"], row["line"]) not in property_have]
    properties.extend(lifted)

    wrote = False
    if lifted and not dry_run:
        payload["formal_properties"] = properties
    if (emitted or lifted) and not dry_run:
        payload[_GOAL_KEY] = goals
        # The layer no longer merely ASSERTS a plan — it now carries
        # comparable targets, so the honest status is no longer
        # "NOT_YET_EXTRACTED".
        if doc.get("extraction_status") == "NOT_YET_EXTRACTED":
            doc["extraction_status"] = "EXTRACTED"
        _stamp.dump(l22_path, doc)
        wrote = True

    return {
        "tool": TOOL,
        "status": "OK",
        "dry_run": dry_run,
        "framed_hits": reconstructed["framed_hits"],
        "pre_existing_goals": len(existing) if isinstance(existing, list) else 0,
        "emitted_count": len(emitted),
        "emitted": emitted,
        "proof_obligations_lifted": lifted,
        "skipped": skipped,
        "doc_written": str(l22_path) if wrote else None,
    }


def _describe(goal: Dict[str, Any]) -> str:
    """One reviewable line per emitted goal.

    A non-blocking goal NAMES the phrase the design used, so a reader can
    see WHY it is non-blocking rather than trusting the flag.
    """
    head = f"{goal['name']}>={goal['target_pct']}%"
    if goal.get("signoff_gate"):
        return head
    qual = goal.get("signoff_qualifier")
    return f"{head} (NOT a sign-off gate — the design says {qual!r})"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog=TOOL, description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project_dir", type=Path)
    ap.add_argument("--json", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    project = args.project_dir.resolve()
    if not project.is_dir():
        print(f"ERROR: not a directory: {project}", file=sys.stderr)
        return 2

    rep = run(project, dry_run=args.dry_run)
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n",
                       encoding="utf-8")

    n = rep.get("emitted_count", 0)
    if rep.get("status") != "OK":
        print(f"{TOOL}: {rep.get('status')} — {rep.get('reason')}")
    elif n:
        detail = ", ".join(_describe(g) for g in rep["emitted"])
        print(f"{TOOL}: lifted {n} measurable coverage target(s) from the "
              f"design's own inputs into L22 — {detail}")
    else:
        print(f"{TOOL}: no measurable coverage target to lift "
              f"({rep.get('framed_hits', 0)} framed hit(s), "
              f"{rep.get('pre_existing_goals', 0)} goal(s) already present)")
    for s in rep.get("skipped", [])[:5]:
        print(f"  SKIPPED: {s['reason']}: {s['match']!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
