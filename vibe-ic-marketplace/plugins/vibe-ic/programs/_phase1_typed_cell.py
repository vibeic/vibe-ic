"""Normalize a Markdown cell before a Phase 1 typed column parses it."""

import re

_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]*")

_MARKUP = re.compile(r"`|\*|~~|<[^>]*>|!?\[[^\]]*\]\(|\\.")


def typed_cell(text: str) -> str:
    """Return bare text or one complete code span; reject remaining markup."""
    value = text.strip()
    span = re.fullmatch(r"(`+)([^`]+)\1", value)
    if span:
        value = span[2].strip()
    return "" if _MARKUP.search(value) else value


def is_identifier(value: str) -> bool:
    """Check the grammar of a normalized identifier cell."""
    return _IDENTIFIER.fullmatch(value) is not None
