"""Carry Phase 1 expert declarations into L24 without interpreting source prose."""

import json
from pathlib import Path

from _path_layout import phase1_ai_deep_review_patches_file

FIELD = "fault_coverage_targets"
MODELS = ("stuck_at", "transition", "path_delay", "small_delay")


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
    """Materialize current expert declarations, leaving unanswered models as questions."""
    try:
        review = json.loads(phase1_ai_deep_review_patches_file(project).read_text())
    except (OSError, ValueError):
        review = {}
    authored = review.get(FIELD) if isinstance(review, dict) else None
    authored = authored if isinstance(authored, dict) else {}
    result = {}
    for model in MODELS:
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
            f"What production-test coverage floor, if any, applies to {model} for this delivery?",
            "citations": citations if valid else [],
        }
    return result
