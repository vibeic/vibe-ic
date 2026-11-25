"""Carry the production fault-coverage declarations into L24.

Program first: a sentence of the design documents that plainly states a model's
floor ("at least 98 %") or plainly states that the model has no target is read
here, cited by document and line. Anything the program cannot read with
certainty (hedged, scoped, fenced, contradicted) is left to the Phase 1 expert
review (AI backup), and otherwise stays a question.
"""

import json
import re
from pathlib import Path

from _path_layout import phase1_ai_deep_review_patches_file

FIELD = "fault_coverage_targets"
MODELS = ("stuck_at", "transition", "path_delay", "small_delay")
_MODEL_NAMES = {
    "stuck_at": r"\bstuck[-_\s]*at\b",
    "transition": r"\btransition(?:[-_\s]+delay)?[-_\s]+faults?\b",
    "path_delay": r"\bpath[-_\s]+delay\b",
    "small_delay": r"\bsmall[-_\s]+delay\b",
}
_PERCENT = r"(\d+(?:\.\d+)?)\s*(?:%|percent\b)"
_FLOOR = (r"(?:\bat\s+least|\bno\s+(?:less|lower)\s+than|\bnot\s+(?:less|lower)\s+than|\bminimum(?:\s+of)?"
          r"|\btarget(?:\s+of)?|≥|>=)\s*:?\s*" + _PERCENT)
_NO_TARGET = r"\bno\s+(?:[\w-]+\s+){0,2}target\b"
# Words that scope, hedge, negate or redirect a statement: the program does not read those.
_HEDGED = (r"\b(?:if|unless|when|whether|may|might|could|optional(?:ly)?|future|planned|previous|historical|"
           r"example|illustrative|obsolete|supersed\w*|preceding|following|companion|not\s+part|"
           r"not\s+required|do(?:es)?\s+not\s+apply|except|tbd|to\s+be\s+(?:decided|determined|confirmed))\b|n't\b")
# A sentence that redirects other statements of its document: the program reads none of them.
_REDIRECT = (r"\b(?:preceding|following|above|previous|supersed\w*|obsolete|illustrative|example|"
             r"do(?:es)?\s+not\s+apply|apply\s+only)\b")
_REDIRECTED = r"\b(?:requirements?|figures?|floors?|targets?|obligations?|coverage|values?|statements?)\b|\d\s*%"
_OTHER_COVERAGE = (r"\b(?:code|functional|statement|line|branch|toggle|requirements?|fsm|condition|expression|"
                   r"assertion)\s+coverage\b")
#: The question the program records for a model nothing answered (an authored
#: expert question replaces it).
DEFAULT_QUESTION = "What production-test coverage floor, if any, applies to {model} for this delivery?"
_HEADING = re.compile(r"^\s{0,3}(?:#{1,6}\s+(.*)|(=+|-+)\s*$)")
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")


def _unreadable_lines(lines):
    """1-based line numbers inside a fenced block or under a heading that scopes or hedges."""
    unreadable, fence, hedged_heading = set(), None, False
    for number, line in enumerate(lines, 1):
        opened = _FENCE.match(line)
        if fence is not None or opened:
            unreadable.add(number)
            if opened and fence is None:
                fence = opened[1]
            elif (opened and opened[1][0] == fence[0] and len(opened[1]) >= len(fence)
                  and not opened[2].strip()):
                fence = None
            continue
        heading = _HEADING.match(line)
        if heading:
            title = heading[1] if heading[1] is not None else (lines[number - 2] if number > 1 else "")
            hedged_heading = bool(re.search(_HEDGED, title, re.I))
        if hedged_heading:
            unreadable.add(number)
    return unreadable


def stated_targets(project: Path):
    """Declarations the design documents state plainly, per model, with citations.

    A model is read only when every sentence that names it with a coverage
    test/fault-coverage floor or with "no target" agrees, and no such sentence
    is hedged, scoped, negated or fenced; a sentence of the same document that
    redirects requirements (``preceding``/``following``/``superseded``/...)
    makes the program read nothing there. Otherwise the model is absent.
    """
    from signoff_inputs import _documents, sentences

    project = Path(project)
    unreadable = {path.relative_to(project).as_posix(): _unreadable_lines(
        path.read_text(encoding="utf-8", errors="replace").splitlines()) for path in _documents(project)}
    found, refused, redirected = {}, set(), set()
    for document, line, text, _ in sentences(project):
        if re.search(_REDIRECT, text, re.I) and re.search(_REDIRECTED, text, re.I):
            redirected.add(document)
        if not re.search(r"\b(?:test|fault)\s+coverage\b", text, re.I) or re.search(_OTHER_COVERAGE, text, re.I):
            continue
        models = [model for model, pattern in _MODEL_NAMES.items() if re.search(pattern, text, re.I)]
        if not models:
            continue
        if line in unreadable.get(document, ()) or re.search(_HEDGED, text, re.I):
            refused.update(models)
            continue
        floors = re.findall(_FLOOR, text, re.I)
        none = re.search(_NO_TARGET, text, re.I)
        if not (floors or none):
            continue
        if len(set(floors)) > 1 or (floors and none):
            refused.update(models)
            continue
        value = float(floors[0]) if floors else None
        if value is not None and value.is_integer():
            value = int(value)
        declaration = ("STATED", value) if floors and 0 <= value <= 100 else ("EXPLICIT_NONE", None)
        if floors and declaration[0] != "STATED":
            refused.update(models)
            continue
        citation = {"document": document, "line": line, "text": text[:400]}
        if not citation_is_current(project, citation):
            refused.update(models)
            continue
        for model in models:
            found.setdefault(model, {}).setdefault(declaration, []).append(citation)
    for model, readings in found.items():
        if any(cite["document"] in redirected for cites in readings.values() for cite in cites):
            refused.add(model)
    result = {}
    for model, readings in found.items():
        if model in refused or len(readings) != 1:
            continue
        (status, value), citations = next(iter(readings.items()))
        result[model] = {"declaration": status, "citations": citations,
                         **({"value": value} if status == "STATED" else {})}
    return result


def mentioned_models(project: Path) -> set:
    """Fault models the design documents say anything about: a sentence that
    names the model, or one that speaks of coverage (other than code / functional
    / ... coverage), faults, grading, SAF, TDF or ATPG (that speaks to every model). A model outside this set is silent and
    may take a listed convention; anything else the reader could not read stays
    a question."""
    from signoff_inputs import sentences

    found = set()
    for _document, _line, text, _ in sentences(Path(project)):
        named = {model for model, pattern in _MODEL_NAMES.items() if re.search(pattern, text, re.I)}
        # Any other coverage, fault or grading statement (once code / functional / ... coverage
        # phrases are taken out) may state a fault-coverage figure in other words, even next to a
        # named model: it speaks to every model.
        if re.search(r"\b(?:coverage|faults?|grad(?:e|ing)|SAF|TDF|ATPG)\b",
                     re.sub(_OTHER_COVERAGE, " ", text, flags=re.I), re.I):
            named = set(MODELS)
        found |= named
    return found


def citation_is_current(project, citation):
    if not isinstance(citation, dict):
        return False
    document, line, quote = (citation.get(k) for k in ("document", "line", "text"))
    if not isinstance(document, str) or type(line) is not int or line < 1:
        return False
    if not isinstance(quote, str) or not quote.strip():
        return False
    if Path(document).is_absolute() or ".." in Path(document).parts:
        return False
    try:
        source = (project / document).resolve()
        if not source.is_relative_to(project.resolve()) or not (
            source.is_relative_to((project / "input/docs").resolve())
            or source == project.resolve() / "input/phase1_prompt.md"
        ):
            return False
        lines = source.read_text().splitlines()
    except (OSError, ValueError, RuntimeError):
        # Older pathlib versions raise RuntimeError for symlink loops.
        return False
    words = quote.split()
    # Verify the quote at its cited line, including sentences wrapped across lines.
    first_line = " ".join(lines[line - 1].split()) if line <= len(lines) else ""
    excerpt = " ".join(" ".join(lines[line - 1:line + len(words)]).split())
    start = excerpt.find(" ".join(words))
    return 0 <= start < len(first_line)


def _valid_declaration(record):
    declaration = record.get("declaration")
    value = record.get("value")
    if declaration == "STATED":
        return type(value) in (int, float) and 0 <= value <= 100
    return declaration in ("EXPLICIT_NONE", "NOT_THIS_DELIVERY") and value is None


def reviewed_targets(project: Path):
    """Materialize the declarations: the program's plain reading of the documents
    first, then current expert declarations; unanswered models stay questions."""
    stated = stated_targets(project)
    try:
        review = json.loads(phase1_ai_deep_review_patches_file(project).read_text())
    except (OSError, ValueError):
        review = {}
    authored = review.get(FIELD) if isinstance(review, dict) else None
    authored = authored if isinstance(authored, dict) else {}
    result = {}
    for model in MODELS:
        if model in stated:
            result[model] = stated[model]
            continue
        record = authored.get(model)
        citations = record.get("citations") if isinstance(record, dict) else None
        valid = isinstance(citations, list) and all(
            citation_is_current(project, c) for c in citations)
        if valid and citations and _valid_declaration(record):
            result[model] = {key: record[key] for key in ("declaration", "citations", "value")
                             if key in record}
            continue
        question = record.get("question") if isinstance(record, dict) else None
        result[model] = {
            "declaration": "QUESTION",
            "question": question if isinstance(question, str) and question.strip() else
            DEFAULT_QUESTION.format(model=model),
            "citations": citations if valid else [],
        }
    return result
