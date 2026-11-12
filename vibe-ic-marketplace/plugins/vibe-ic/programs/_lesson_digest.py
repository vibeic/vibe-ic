#!/usr/bin/env python3
"""Render captured IC craft for the normal authoring handoff.

Both benchmark setup and runner-issued AI authoring use the same active Skill
sections and the same separate IC Expert DB digest. Rendering is deterministic;
it does not establish that a lesson's claims are valid or free of prior answers.
The owning knowledge sources must contain general craft, while current supplied
input determines design behavior. Identifier normalization cannot remove hidden
oracle authority from a sentence that still tells an author which answer to use.
"""

from __future__ import annotations
import re
from pathlib import Path

EXPERT_AGENT_MD = Path(__file__).resolve().parent.parent / "agents" / "ic-expert-agent.md"

# Legacy identifier normalization is retained for compatibility. It does not
# certify source purity: anonymous prior answers and checker-derived behavior
# still leak intent. Generalize such content at its owning knowledge source.
_DESIGN_ID_RE = re.compile(
    r"\b(?:"
    r"cvdp_[A-Za-z0-9_]+"               # CVDP cid (cvdp_copilot_<x>_0007)
    r"|Prob\d+(?:_[A-Za-z0-9]+)*"       # VerilogEval ProbNNN[_name]
    r"|circuit\d+"                       # VerilogEval circuitN family
    r"|freq_div[a-z]+"                   # RTLLM frequency dividers
    r"|verified_[A-Za-z0-9_]+"           # RTLLM golden filenames
    r"|kmap\d+"                          # K-map problem leafs
    r")\b",
    re.IGNORECASE,
)


def _scrub_design_identifiers(text: str) -> str:
    """Normalize structured identifiers without certifying the lesson content."""
    return _DESIGN_ID_RE.sub("a benchmark design", text)

# The provenance line names a PLUGIN SOURCE file, and this head is written into
# a RUN TREE. No spelling of that path can resolve from a run tree: the citation
# resolver's ladder walks the citing document's directory up to the scan root
# (`benchmark-data/ic` by default) and stops there, so it never reaches
# `vibe-ic-marketplace/plugins/...`. Writing it as a bare backticked path
# therefore made every rendered digest carry a citation that could not resolve
# from where it was cited — 10 of the 38 pre-existing unresolved citations
# counted in #1168, one per run that shipped a `lessons.md`. The path stays
# fully readable; it is no longer spelled as a citation of a shipped artefact,
# and the head now says outright that it is not in this tree.
_DIGEST_HEAD = (
    "# Captured-lesson digest (READ BEFORE AUTHORING)\n\n"
    "Rendered deterministically from active Skill sections in plugin source:\n"
    "vibe-ic-marketplace/plugins/vibe-ic/agents/ic-expert-agent.md\n"
    "These are advisory IC design techniques. Derive behavior from the complete\n"
    "current supplied input. A prior case, checker result or remembered answer\n"
    "cannot supply missing intent. Record implementation choices left free by\n"
    "the source; do not reject other compatible choices.\n\n"
    "MANDATORY (#733): BEFORE authoring EACH design you MUST\n"
    "(1) open this digest, (2) keyword-match the design GENRE against each\n"
    "section's '**When to apply**' line, and (3) APPLY every matched\n"
    "technique only where consistent with the current input. A documented default\n"
    "applies unless the spec states otherwise; other source-compatible choices\n"
    "remain valid.\n\n")


def render_lesson_digest(run_p: Path,
                         expert_md: Path = EXPERT_AGENT_MD) -> int:
    """Render every ACTIVE `### Skill:` section (retired `### ~~Skill:`
    strikethrough sections excluded) of ``expert_md`` into ``run_p/lessons.md``.

    Deterministic extraction — no LLM. Returns the number of lessons written
    (0 if the corpus file is missing or has no active lessons; the file is NOT
    written in that case).

    NOTE (2026-07-02): the IC Expert DB is DELIBERATELY *not* appended into this
    same digest. A/B measurement on 94 hard CVDP designs showed that folding the
    DB knowledge into the ONE author's already-267KB digest LOWERED single-shot
    recovery (38 → 31) — the extra text diluted attention. The DB's value is
    COMPLEMENTARY (a DUAL-TRACK second author), not additive to one digest:
    general-blind ∪ DB-informed = 51 (+13). So the DB is surfaced separately via
    `render_ic_expert_db_digest` to an INDEPENDENT second-track author whose
    result cross-checks the first — see design_one_shot_runner's dual-track WAIVE.
    """
    if not expert_md.is_file():
        return 0
    lessons: list[str] = []
    cur: list[str] | None = None
    for line in expert_md.read_text(errors="replace").splitlines():
        if line.startswith("### "):
            if cur:
                lessons.append("\n".join(cur).rstrip())
            cur = [line] if line.startswith("### Skill:") else None
            continue
        if line.startswith("## ") or line.startswith("# "):
            if cur:
                lessons.append("\n".join(cur).rstrip())
            cur = None
            continue
        if cur is not None:
            cur.append(line)
    if cur:
        lessons.append("\n".join(cur).rstrip())
    if not lessons:
        return 0
    body = _scrub_design_identifiers("\n\n".join(lessons))
    run_p.mkdir(parents=True, exist_ok=True)
    (run_p / "lessons.md").write_text(_DIGEST_HEAD + body + "\n")
    return len(lessons)


def render_ic_expert_db_digest(run_p: Path, prompt_text: str, k: int = 5,
                               ic_class=None) -> int:
    """Render the RELEVANT IC Expert DB design-class knowledge for this design's
    prompt into ``run_p/ic_expert_db.md`` — a SEPARATE artifact for an
    INDEPENDENT dual-track (second) author, NOT folded into the main lessons
    digest (measured to dilute a single author; see render_lesson_digest note).
    Best-effort: returns 0 (no file written) if the DB / query module is absent
    or nothing matches. Deterministic — the LLM only consumes the result.

    `ic_class` is the design's REGISTERED class and it is CLASS-FIRST
    (vibe-ic#2094). This is the file the agent actually READS; the hand-off
    descriptor's `db_classes` is only a note about it. Retrieving the digest
    unconfined while the descriptor listed the confined classes would leave the
    pack DESCRIBING one selection and DELIVERING another — the colliding lesson
    still in front of the author, and a reader of the descriptor unable to see
    it. Default None → byte-identical to the pre-#2094 render."""
    if not prompt_text or not prompt_text.strip():
        return 0
    try:
        import ic_expert_db_query as _db  # sibling program (general-core)
        hits = _db.query(prompt_text, k=k, ic_class=ic_class)
    except KeyError:
        raise
    except Exception:  # noqa: BLE001
        return 0
    if not hits:
        return 0
    run_p.mkdir(parents=True, exist_ok=True)
    (run_p / "ic_expert_db.md").write_text(_db.render(hits))
    return len(hits)
