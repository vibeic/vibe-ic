"""Normalize a Markdown cell before a Phase 1 typed column parses it."""

import re

_MARKUP = re.compile(r"`|\*|__.+__|~~|<[^>]*>|!?\[[^\]]*\]\(|\\.")


def typed_cell(text: str) -> str:
    """Return bare text or one complete code span; reject remaining markup."""
    value = text.strip()
    if re.fullmatch(r"`[^`]+`", value):
        value = value[1:-1].strip()
    return "" if _MARKUP.search(value) else value
