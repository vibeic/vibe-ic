"""Normalize a Markdown cell before a Phase 1 typed column parses it."""

import re

_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\[[0-9]+(?::[0-9]+)?\])?")

_MARKUP = re.compile(r"`|\*|__.+__|~~|<[^>]*>|!?\[[^\]]*\]\(|\\.")


def typed_cell(text: str) -> str:
    """Return bare text or one complete code span; reject remaining markup."""
    value = text.strip()
    if re.fullmatch(r"`[^`]+`", value):
        value = value[1:-1].strip()
    if is_identifier(value):
        return value
    return "" if _MARKUP.search(value) else value


def is_identifier(value: str) -> bool:
    """Check the grammar of a normalized identifier cell."""
    return _IDENTIFIER.fullmatch(value) is not None
