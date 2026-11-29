"""Normalize a Markdown cell before a Phase 1 typed column parses it."""

import re

_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]*")

_MARKUP = re.compile(r"`|\*|~~|<[^>]*>|!?\[[^\]]*\]\(|\\.")


def typed_cell(text: str) -> str:
    """Return bare text or one complete code span; reject remaining markup."""
    value = text.strip()
    if re.fullmatch(r"`[^`]+`", value):
        value = value[1:-1].strip()
    return "" if _MARKUP.search(value) else value


def is_identifier(value: str) -> bool:
    """Check the grammar of a normalized identifier cell."""
    return _IDENTIFIER.fullmatch(value) is not None


def fenced_lines(lines: list[str]) -> list[bool]:
    """Mark Markdown fence delimiters and lines inside their code blocks."""
    out = []
    fence = None
    for line in lines:
        match = re.match(r"\s{0,3}(`{3,}|~{3,})", line)
        if match and fence in (None, match[1][0]):
            fence = None if fence else match[1][0]
            out.append(True)
        else:
            out.append(fence is not None)
    return out


def visible_table_lines(lines: list[str]) -> list[str]:
    """Mask code blocks and HTML comments while keeping source line numbers."""
    visible = "\n".join("" if hidden or re.match(r"^(?: {4}| {0,3}\t)", line) else line
                        for line, hidden in zip(lines, fenced_lines(lines)))
    return re.sub(r"<!--.*?(?:-->|\Z)", lambda match: re.sub(r"[^\n]", " ", match[0]),
                  visible, flags=re.S).split("\n")
