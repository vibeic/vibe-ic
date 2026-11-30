"""Scan Markdown pipe tables for Phase 1 typed document extraction."""

import re
from collections.abc import Iterator

_FENCE = re.compile(r"(`{3,}|~{3,})(.*)")
_RAW_TAG = re.compile(r"<(pre|script|style|textarea)(?=[ \t>]|$)", re.I)
_HTML_END = (
    (re.compile(r"<!--"), re.compile(r"-->")),
    (re.compile(r"<\?"), re.compile(r"\?>")),
    (re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>")),
    (re.compile(r"<![A-Z]"), re.compile(r">")),
)
# GFM block tags end at a blank line, unlike the literal tags above.
_HTML_BLOCK_TAG = re.compile(
    r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|"
    r"col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|"
    r"footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|"
    r"link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|section|"
    r"source|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)"
    r"(?=[ \t]|/?>|$)", re.I,
)
_BLANK = re.compile(r"^[ \t]*$")
_LIST_MARKER = re.compile(r"(?:[-+*]|[0-9]{1,9}[.)])[ \t]+")
_HEADING = re.compile(r"(#{1,6})[ \t]+(.+)")
_SETEXT_UNDERLINE = re.compile(r"(=+|-+)[ \t]*")
_NONCURRENT_HEADING = re.compile(
    r"\b(?:examples?|options?|alternatives?|hypothetical|historical|legacy)\b", re.I,
)
_THEMATIC_BREAK = re.compile(r"(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,}")
_OTHER_BLOCK = re.compile(r">|#{1,6}(?:[ \t]|$)")
_TAG_NAME = r"[A-Za-z][A-Za-z0-9-]*"
_ATTRIBUTE = r"""[A-Za-z_:][A-Za-z0-9_.:-]*(?:[ \t]*=[ \t]*(?:"[^"]*"|'[^']*'|[^ \t"'=<>`]+))?"""
_STANDALONE_TAG = re.compile(
    rf"(?:<{_TAG_NAME}(?:[ \t]+{_ATTRIBUTE})*[ \t]*/?>|</{_TAG_NAME}[ \t]*>)[ \t]*"
)
_SEPARATOR_CELL = re.compile(r":?-+:?")
_PIPE_OR_ESCAPE = re.compile(r"\\+|\|")


def iter_visible_lines(
    text: str, *, keep_headings: bool = False, exclude_container_continuations: bool = False,
) -> Iterator[str]:
    """Yield visible top-level text, masking other blocks without shifting lines."""
    fence = ""
    fence_indent = 0
    html_end = None
    paragraph = False
    container = False
    list_indent = 0
    for line in text.splitlines():
        content = line.lstrip(" \t")
        leading = line[:len(line) - len(content)]
        indent = len(leading.expandtabs(4))
        if fence and content and indent < fence_indent:
            fence = ""
            fence_indent = 0

        if html_end is not None:
            if html_end.search(line):
                html_end = None
        elif fence:
            marker = _FENCE.fullmatch(content) if indent <= fence_indent + 3 else None
            if marker and marker[1].startswith(fence) and not marker[2].strip(" \t"):
                fence = ""
                fence_indent = 0
        elif indent >= 4 and paragraph and content and exclude_container_continuations:
            # An indented code block cannot interrupt an open paragraph.
            yield line
            continue
        elif indent < 4:
            item = _LIST_MARKER.match(content)
            if exclude_container_continuations:
                if list_indent and content and indent >= list_indent:
                    container = True
                    paragraph = False
                    yield ""
                    continue
                if content:
                    list_indent = len((leading + item[0]).expandtabs(4)) if item else 0
                if item or content.startswith(">"):
                    container = True
                elif not content or _HEADING.fullmatch(content):
                    container = False
            body = content[item.end():] if item else content
            marker = _FENCE.fullmatch(body)
            if marker and (marker[1][0] == "~" or "`" not in marker[2]):
                fence = marker[1]
                container = False
                if item:
                    fence_indent = len((leading + item[0]).expandtabs(4))
            else:
                raw_tag = _RAW_TAG.match(content)
                if raw_tag:
                    html_end = re.compile(rf"</{raw_tag[1]}>", re.I)
                else:
                    html_end = next((end for start, end in _HTML_END if start.match(content)), None)
                    if html_end is None and (_HTML_BLOCK_TAG.match(content)
                                             or (not paragraph and _STANDALONE_TAG.fullmatch(content))):
                        html_end = _BLANK
                if html_end is not None:
                    container = False
                    if html_end.search(content):
                        html_end = None
                elif not container and not item and (not _OTHER_BLOCK.match(content)
                                                     or (keep_headings and _HEADING.fullmatch(content))):
                    paragraph = bool(content) and not _OTHER_BLOCK.match(content)
                    yield line
                    continue
        paragraph = False
        yield ""


def noncurrent_section_lines(
    text: str, *, additional_headings: re.Pattern[str] | None = None,
    exclude_container_continuations: bool = False,
) -> set[int]:
    """Return line numbers scoped by noncurrent headings."""
    visible_lines = list(iter_visible_lines(
        text, keep_headings=True, exclude_container_continuations=exclude_container_continuations,
    ))
    table_scan_lines = [
        "" if _HEADING.fullmatch(line.lstrip(" \t")) else line
        for line in visible_lines
    ]
    table_lines = {
        number
        for start, end, _, _ in _pipe_tables(
            table_scan_lines, keep_short_rows=exclude_container_continuations,
        )
        for number in range(start + 1, end + 1)
    }
    levels = []
    excluded = set()
    paragraph = []
    for number, line in enumerate(visible_lines, 1):
        if number in table_lines:
            paragraph.clear()
            if levels:
                excluded.add(number)
            continue
        content = line.lstrip(" \t")
        atx = _HEADING.fullmatch(content)
        setext = _SETEXT_UNDERLINE.fullmatch(content) if paragraph else None
        heading = None
        if atx:
            level, heading = len(atx[1]), atx[2]
        elif setext:
            level, heading = 1 if content.startswith("=") else 2, " ".join(paragraph)
        if heading:
            while levels and levels[-1] >= level:
                levels.pop()
            if (_NONCURRENT_HEADING.search(heading)
                    or (additional_headings and additional_headings.fullmatch(heading))):
                levels.append(level)
                if setext:
                    excluded.update(range(number - len(paragraph), number))
        if levels:
            excluded.add(number)
        if heading or not content.strip() or _SETEXT_UNDERLINE.fullmatch(content):
            paragraph.clear()
        else:
            paragraph.append(content.strip())

    return excluded


def _pipe_cells(line: str) -> list[str]:
    cells = []
    start = 0
    escaped_at = -1
    for token in _PIPE_OR_ESCAPE.finditer(line):
        if token[0] != "|":
            escaped_at = token.end() if len(token[0]) % 2 else -1
        elif token.start() != escaped_at:
            cells.append(line[start:token.start()].strip().replace(r"\|", "|"))
            start = token.end()
    if not cells:
        return []
    cells.append(line[start:].strip().replace(r"\|", "|"))
    if not cells[0]:
        cells.pop(0)
    if cells and not cells[-1]:
        cells.pop()
    return cells


def iter_pipe_tables(
    text: str,
) -> Iterator[tuple[list[str], list[tuple[int, str, list[str]]]]]:
    """Yield headers and exact-width rows as (1-based line, quote, cells)."""
    for _, _, headers, rows in iter_pipe_table_blocks(text):
        yield headers, rows


def iter_pipe_table_blocks(
    text: str, *, exclude_container_continuations: bool = False,
) -> Iterator[tuple[int, int, list[str], list[tuple[int, str, list[str]]]]]:
    """Yield table spans with zero-based, end-exclusive offsets."""
    yield from _pipe_tables(list(iter_visible_lines(
        text, exclude_container_continuations=exclude_container_continuations,
    )), keep_short_rows=exclude_container_continuations)


def _pipe_tables(
    lines: list[str], *, keep_short_rows: bool = False,
) -> Iterator[tuple[int, int, list[str], list[tuple[int, str, list[str]]]]]:
    """Yield recognized table spans with zero-based, end-exclusive offsets."""
    index = 0
    while index + 1 < len(lines):
        headers = _pipe_cells(lines[index])
        delimiter = _pipe_cells(lines[index + 1])
        if (not headers or lines[index].startswith(("    ", "\t"))
                or lines[index + 1].startswith(("    ", "\t")) or len(headers) != len(delimiter)
                or not all(_SEPARATOR_CELL.fullmatch(cell) for cell in delimiter)
                or all(_SEPARATOR_CELL.fullmatch(cell) for cell in headers)):
            index += 1
            continue

        start = index
        index += 2
        rows = []
        while index < len(lines):
            line = lines[index]
            content = line.lstrip(" \t")
            cells = _pipe_cells(line)
            if not content or _THEMATIC_BREAK.fullmatch(content):
                break
            if not cells and not keep_short_rows:
                break
            if cells and index + 1 < len(lines):
                next_cells = _pipe_cells(lines[index + 1])
                if len(next_cells) == len(cells) and all(
                    _SEPARATOR_CELL.fullmatch(cell) for cell in next_cells
                ):
                    break
            if len(cells) == len(headers) and not line.startswith(("    ", "\t")):
                rows.append((index + 1, lines[index], cells))
            index += 1
        yield start, index, headers, rows
