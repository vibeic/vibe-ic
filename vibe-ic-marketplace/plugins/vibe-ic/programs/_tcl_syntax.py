"""Non-evaluating command and word boundaries for Tcl source readers."""

from typing import List, Tuple


def tcl_commands(script: str, base: int = 0) -> List[Tuple[int, str]]:
    """Split commands at Tcl separators outside braced/quoted/script words."""
    commands = []
    start = 0
    braces = brackets = 0
    quoted = escaped = comment = False
    at_start = True
    for i, ch in enumerate(script):
        if comment:
            if ch == "\n":
                start = i + 1
                comment = False
            continue
        if at_start and ch == "#":
            comment = True
            continue
        if not ch.isspace() and ch != ";":
            at_start = False
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
        elif ch == '"' and braces == 0:
            quoted = not quoted
        elif not quoted:
            if ch == "{":
                braces += 1
            elif ch == "}" and braces:
                braces -= 1
            elif ch == "[" and braces == 0:
                brackets += 1
            elif ch == "]" and braces == 0 and brackets:
                brackets -= 1
            elif ch in ";\n" and braces == brackets == 0:
                if script[start:i].strip():
                    commands.append((base + start, script[start:i]))
                start = i + 1
                at_start = True
    if not comment and script[start:].strip():
        commands.append((base + start, script[start:]))
    return commands


def tcl_words(command: str, base: int) -> List[Tuple[str, str, int]]:
    """Return word kind, content and source offset; braces are data by default."""
    words = []
    i = 0
    while i < len(command):
        while i < len(command) and command[i].isspace():
            i += 1
        if i == len(command):
            break
        start = i
        if command[i] in '{"':
            opening = command[i]
            closing = "}" if opening == "{" else '"'
            depth = 1
            i += 1
            content_start = i
            while i < len(command) and depth:
                if command[i] == "\\":
                    i += 2
                    continue
                if command[i] == opening and opening == "{":
                    depth += 1
                elif command[i] == closing:
                    depth -= 1
                i += 1
            words.append(("braced" if opening == "{" else "quoted",
                          command[content_start:i - 1], base + content_start))
            continue
        braces = brackets = 0
        while i < len(command):
            ch = command[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "{" and brackets:
                braces += 1
            elif ch == "}" and braces:
                braces -= 1
            elif ch == "[" and not braces:
                brackets += 1
            elif ch == "]" and not braces and brackets:
                brackets -= 1
            elif ch.isspace() and braces == brackets == 0:
                break
            i += 1
        words.append(("bare", command[start:i], base + start))
    return words
