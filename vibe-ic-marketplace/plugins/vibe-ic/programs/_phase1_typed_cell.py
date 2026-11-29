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


_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_HTML_BLOCK = re.compile(r"<!--|^ {0,3}<(pre|script|style|textarea)(?=[\s>])", re.I)


def visible_table_lines(lines: list[str]) -> list[str]:
    """Keep possible Markdown table lines and blanks at hidden source lines."""
    visible = []
    fence = ""
    html_end = None
    for line in lines:
        marker = _FENCE.fullmatch(line)
        if fence:
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not marker[2].strip()):
                fence = ""
            line = ""
        elif html_end:
            if html_end.search(line):
                html_end = None
            line = ""
        elif re.match(r"^(?: {4}| {0,3}\t)", line):
            line = ""
        elif marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            line = ""
        else:
            html = _HTML_BLOCK.search(line)
            if html:
                ending = f"</{html[1]}\\s*>" if html[1] else "-->"
                matcher = re.compile(ending, re.I)
                if not matcher.search(line, html.end()):
                    html_end = matcher
                line = line[:html.start()]
        visible.append(line)
    return visible
