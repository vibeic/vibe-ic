#!/usr/bin/env python3
"""spec_electrical_extract.py — PROGRAM-FIRST structural extractor for stated
CLOCK-FREQUENCY + ELECTRICAL specs (chip-AGNOSTIC, §4.05 no-leak).

WHY THIS EXISTS
---------------
A design doc / datasheet / L-doc / CVDP prompt frequently pins the chip's
ELECTRICAL operating point EXPLICITLY: a clock rate ("the core runs at
100 MHz"), a supply rail ("from a 1.8 V supply"), a current budget ("drawing
5 mA"), an operating temperature range ("-40 to 125 °C"), an output slew rate
("2 V/ns"). These are testable, parameter-bearing requirements: the downstream
constraint / conformance / corner machinery must honor exactly those numbers
(an SDC clock period, a PVT corner, an IO drive setting). A FAILURE on one of
these is — per the spec-coverage doctrine — almost always one of OUR OWN
extraction gaps (a stated number we never read out), not an unfixable floor.

This program does the DETERMINISTIC, chip-AGNOSTIC, PROGRAM-FIRST half of that
job: given a prompt, it extracts the STRUCTURAL electrical skeleton — one
ChecklistItem per EXPLICITLY-stated number+unit electrical fact:

    kind="clock_frequency"  — a stated clock rate (N Hz/kHz/MHz/GHz + clock ctx)
    kind="supply_voltage"   — a stated supply/IO/core rail (N V/mV + supply ctx)
    kind="current_spec"     — a stated current draw  (N A/mA/uA/µA + current ctx)
    kind="temperature_range"— a stated operating temp range (LO to HI °C/C)
    kind="slew_rate"        — a stated slew rate ("slew rate" + N V/ns or V/us)

WHAT COUNTS (the §4.05 no-leak boundary)
  Each kind fires ONLY on a REAL number+unit PLUS its SPECIFIC qualifier:

  * clock_frequency: a number+freq-unit (N Hz / N kHz / N MHz / N GHz, decimals +
    underscores/commas allowed) AND a clock context word ("clock"/"clk"/
    "frequency"/"operating frequency"/"f_clk"/"runs at"). A BARE number with no
    clock/frequency context yields NOTHING. A baud rate is still emitted (it IS a
    stated rate) but the requirement notes "baud".
  * supply_voltage: a number+volt-unit (N V / N mV) AND a supply context
    ("supply"/"VDD"/"VDDIO"/"operating voltage"/"core voltage"/"rail"). A bare
    "1.2 V" with no supply context yields NOTHING (e.g. a Vref / threshold handled
    elsewhere) — supply context is mandatory.
  * current_spec: a number+current-unit (N mA / N uA / N A / N µA) AND a current
    context ("current"/"draw"/"consumption"/"Idd").
  * temperature_range: a stated RANGE ("-40 to 125 °C" / "-40°C to +85°C" /
    "0 to 70 C") AND a temperature/operating context. A lone temperature with no
    range yields NOTHING.
  * slew_rate: the phrase "slew rate" AND a number with V/ns or V/us.

  A vague "design a multiplier" — no number, no unit — yields `[]` (no
  fabrication). chip-AGNOSTIC: every matcher is generic electrical grammar
  (number + SI unit + qualifier word); NO chip / vendor / SKU / problem-id
  literal (enforced by `programs/source_chip_agnostic_check.py .`).

CONTRACT
  Each emitted dict is shaped to seed a checklist item:
    {
      "kind":        one of the five kinds above,
      "requirement": human-readable testable requirement,
      "evidence":    the EXACT phrase it came from,
      "coverage_tokens": [the value+unit tokens a check must touch],
      "provenance":  "STRUCTURAL",
      # kind-specific structured fields (value/unit/lo/hi) are also included.
    }

CLI
    python3 spec_electrical_extract.py <prompt.txt> [--json]
    cat prompt.txt | python3 spec_electrical_extract.py -
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Dict, List, Optional


# ---------------------------------------------------------------------------
# Shared number grammar (chip-AGNOSTIC, pure structural shape)
# ---------------------------------------------------------------------------
# A decimal number, allowing an optional leading sign, thousands separators
# (commas / underscores: 12,000 / 12_000) and a decimal fraction (1.8, 0.05).
# The separators are stripped before float() by _to_float().
_NUM = r"[+-]?\d[\d_,]*(?:\.\d+)?"


def _to_float(tok: str) -> Optional[float]:
    """Parse a captured number token (commas / underscores allowed) to float."""
    try:
        return float(tok.replace(",", "").replace("_", ""))
    except (ValueError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# (1) CLOCK FREQUENCY
# ---------------------------------------------------------------------------
# A number + a frequency unit. The unit group preserves the SI prefix so the
# requirement can report "100 MHz" verbatim. Anchored on a real unit token so a
# bare integer never qualifies. chip-AGNOSTIC.
_FREQ_RE = re.compile(
    r"\b(" + _NUM + r")\s*(GHz|MHz|kHz|KHz|Hz)\b")
# Clock CONTEXT that must be present (anywhere in the prompt) for a freq number
# to be read as a CLOCK frequency rather than some unrelated rate. chip-AGNOSTIC.
_CLOCK_CTX_RE = re.compile(
    r"\b(clocks?|clks?|frequenc(?:y|ies)|operating\s+frequency|f_?clk|runs?\s+at|"
    r"clocked\s+at|sample\s+rate|baud|"
    r"[A-Za-z_]\w*_(?:clk|clock)(?:_\w+)?|(?:clk|clock)_\w+)\b", re.IGNORECASE)


def _clock_reference_only(context: str) -> bool:
    """An alternative/reference/example clause cannot select a clock target."""
    if re.search(r"\b(?:must|shall|required)\b|\bselected\s+target\b", context, re.I):
        return False
    return bool(re.search(
        r"\balternat(?:e|ive)(?:[- ]technology)?\b[^\n.;]{0,60}"
        r"\b(?:librar(?:y|ies)|technology|target|reference|Fmax)\b"
        r"|\breference\s+Fmax\b"
        r"|\b(?:clock|target|frequency)\b[^\n.;]{0,40}\bexample\b"
        r"|\bexample\b[^\n.;]{0,40}\b(?:clock|target|frequency|ns)\b",
        context, re.I))



_CLOCK_TEST_HEADING = re.compile(
    r"\s*(?:#{1,6}\s*)?(?:test|verification|measurement)\s+"
    r"(?:setup|conditions|case\s+details)\s*:\s*", re.I)


_SOURCE_CLOCK_LABEL = re.compile(
    r"(?P<indent> {0,3})[-+] (?:\*\*Source Clock Frequency:\*\*|Source Clock Frequency:)\s*$",
    re.I)
_SOURCE_CLOCK_CHILD = re.compile(
    r"(?P<indent> *)[-+] Clock\s*\((?P<tick>`?)(?P<port>[A-Za-z_]\w*)(?P=tick)\)\s*:\s*"
    r"(?P<rate>" + _NUM + r"\s*(?:GHz|MHz|kHz|KHz|Hz))\s*$", re.I)


def _closed_result_table(lines):
    """A complete standalone Markdown table, not arbitrary enclosing prose."""
    if any(not re.match(r" {0,3}\|", line) for line in lines):
        return False
    rows = [line.strip() for line in lines]
    if len(rows) < 3 or not all(row.startswith("|") and row.endswith("|") for row in rows):
        return False
    cells = [[c.strip() for c in row[1:-1].split("|")] for row in rows]
    width = len(cells[0])
    return (width >= 2 and all(len(row) == width and all(row) for row in cells)
            and all(re.fullmatch(r":?-{3,}:?", c) for c in cells[1])
            and not any(_FREQ_RE.search(row) for row in rows))


def _source_clock_field_scope(text, offset):
    """Recognize an explicit single named input clock field within test conditions.

    A direct child supplies the exact HDL port and rate; unrelated clock rows,
    conditional headings, multiple nested children and incomplete tables never
    inherit this ownership. The existing measured-period gate still owns proof.
    """
    start = text.rfind("\n", 0, offset) + 1
    end = text.find("\n", offset)
    if end < 0:
        end = len(text)
    child = _SOURCE_CLOCK_CHILD.fullmatch(text[start:end])
    if not child or start + child.start("rate") != offset:
        return None
    lines = list(re.finditer(r"[^\n]*\n", text[:start]))
    if not lines:
        return None
    row = lambda line: line.group().rstrip("\n")
    parent = _SOURCE_CLOCK_LABEL.fullmatch(row(lines[-1]))
    if not parent or len(child["indent"]) != len(parent["indent"]) + 2:
        return None
    # Only a syntactically explicit sibling list item or top-level heading
    # ends the field. Dedented comments, fences, prose or other ambiguous
    # continuation cannot detach a later nested condition from this child.
    following = text[end + 1:].splitlines()
    for line in following:
        if not line.strip():
            continue
        indentation = len(line) - len(line.lstrip(" "))
        if indentation <= len(parent["indent"]) and re.match(r" *[-+] +[^ ]", line):
            break
        if re.fullmatch(r" {0,3}#{1,6} +[^ #].*", line):
            break
        return None
    heading_index = len(lines) - 2
    # Allow an empty Markdown heading marker as layout, never named context.
    if heading_index >= 0 and re.fullmatch(r" {0,3}#{1,6} *", row(lines[heading_index])):
        heading_index -= 1
    if heading_index < 0:
        return None
    heading = row(lines[heading_index])
    if (not re.fullmatch(r" {0,3}(?:#{1,6} +)?[^ #].*", heading)
            or not _CLOCK_TEST_HEADING.fullmatch(heading)):
        return None
    preceding = [row(line) for line in lines[:heading_index]]
    if any(line.strip() for line in preceding):
        # A standalone, complete results table ends before the test heading.
        # Do not treat ordinary narrative or conditional headings as boundaries.
        if not preceding or preceding[-1].strip():
            return None
        while preceding and not preceding[-1].strip():
            preceding.pop()
        table = []
        while preceding and preceding[-1].lstrip().startswith("|"):
            table.insert(0, preceding.pop())
        if not _closed_result_table(table):
            return None
        # Blank-separated table is only a source boundary when the preceding
        # block is empty or an exact unconditional result-table introduction.
        # Any other prose, even apparently innocuous design narrative, remains
        # unresolved: syntax alone does not establish its semantic scope.
        intro = [line for line in preceding if line.strip()]
        introductory = re.compile(
            r" {0,3}(?:Results are listed below[.:]|"
            r"(?:The following table|The table below) (?:lists|shows) (?:the )?"
            r"(?:results|measurements|observations)[.:])", re.I)
        if intro and (len(intro) != 1 or not introductory.fullmatch(intro[0])):
            return None
    return {"role": "test_condition", "heading": row(lines[heading_index]).strip(),
            "source_start": lines[heading_index].start(),
            "source_clock_field": {
                "label": row(lines[-1]), "source_start": lines[-1].start(),
                "child": text[start:end], "child_start": start, "port": child["port"]}}


def _clock_test_scope(text: str, offset: int):
    """Recognize only bounded, explicit test/measurement source sections.

    A plain test heading is not an authority reset: an unresolved enclosing
    narrative/heading can qualify its conditions, including across a blank
    line. The supported prefix consists only of preceding test headings and
    complete rate rows; other enclosing text remains explicit unresolved
    source context, never discarded by inference.
    """
    line_start = text.rfind("\n", 0, offset) + 1
    cursor = line_start
    preceding = []
    unresolved_inner = None
    while cursor > 0:
        previous_end = cursor - 1
        previous_start = text.rfind("\n", 0, previous_end) + 1
        line = text[previous_start:previous_end]
        if _CLOCK_TEST_HEADING.fullmatch(line):
            owner = {"role": "test_condition", "heading": line.strip(),
                     "source_start": previous_start}
            # Only a known source boundary can detach earlier conditions.
            # Preserve any unsupported enclosing text and its exact location.
            if unresolved_inner is not None:
                owner["unresolved_enclosing_source"] = unresolved_inner
            outer_rows = []
            for outer in reversed(list(re.finditer(r"[^\n]+", text[:previous_start]))):
                value = outer.group()
                if not value.strip() or _CLOCK_TEST_HEADING.fullmatch(value):
                    continue
                if _FREQ_RE.search(value):
                    outer_rows.append(value)
                    continue
                owner.setdefault("unresolved_enclosing_source", {
                    "evidence": value, "source_start": outer.start()})
                break
            return owner, list(reversed(outer_rows)) + list(reversed(preceding))
        if not line.strip() or not _FREQ_RE.search(line):
            # An unsupported intervening clause or blank boundary is not
            # evidence that a following rate escaped its enclosing scope.
            if unresolved_inner is None:
                unresolved_inner = {"evidence": line, "source_start": previous_start}
        else:
            preceding.append(line)
        cursor = previous_start
    return None, []


def _clock_clause(text: str, match) -> tuple:
    """A JSON clock field owns its clause, independently of neighboring fields."""
    start, end = match.start(), match.end()
    for field in re.finditer(
            r'(?P<key>"(?:\\.|[^"\\])*")\s*:\s*'
            r'(?P<value>"(?:\\.|[^"\\])*")', text):
        if field.start("value") <= start < field.end("value"):
            try:
                value = field.group("value")
                prefix = json.loads(value[:start - field.start("value")] + '"')
                key = re.sub(r"[_-]+", " ", json.loads(field.group("key"))) + ": "
                text = key + json.loads(value)
                start = len(key) + len(prefix)
                end = start + len(match.group())
            except ValueError:
                pass  # malformed quoted prose keeps the original clause scope
            break
    lo = max(text.rfind("\n", 0, start), text.rfind(";", 0, start),
             text.rfind(". ", 0, start)) + 1
    hi = min((pos for pos in (text.find("\n", end), text.find(";", end),
                             text.find(". ", end)) if pos >= 0), default=len(text))
    raw = text[lo:hi]
    context = raw.strip()
    offset = start - lo - (len(raw) - len(raw.lstrip()))
    same = [m for m in _FREQ_RE.finditer(context)
            if (m.group(1).strip(), m.group(2).lower()) ==
               (match.group(1).strip(), match.group(2).lower())]
    occurrence = None
    if len(same) > 1:
        hits = [i for i, m in enumerate(same) if m.start() == offset]
        occurrence = hits[0] if len(hits) == 1 else -1
    return context, occurrence
# A baud-rate hint — when present, the requirement notes the rate is a baud rate.
_BAUD_RE = re.compile(r"\bbaud\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# (2) SUPPLY VOLTAGE
# ---------------------------------------------------------------------------
# A number + a volt unit (V / mV). Anchored on the unit; supply CONTEXT is
# enforced separately so a bare "1.2 V" (e.g. a Vref / threshold owned elsewhere)
# does NOT mint a supply item. The trailing negative lookahead `(?!\s*/)` rejects
# a "V/" rate unit ("2 V/ns" is a SLEW rate, not a supply voltage). chip-AGNOSTIC.
_VOLT_RE = re.compile(
    r"\b(" + _NUM + r")\s*(mV|V)\b(?!\s*/)")
# Supply CONTEXT that must be present for a voltage number to be read as a supply
# rail. Covers prose ("supply"/"rail"/"operating voltage"/"core voltage") and the
# canonical rail identifiers (VDD / VDDIO / VCC). chip-AGNOSTIC.
_SUPPLY_CTX_RE = re.compile(
    r"\b(?:supply(?:[_\s]+voltage)?|[AD]?VDD\w*|IOVDD\w*|VCC\w*|VEE\w*|VSS\w*|"
    r"operating\s+voltage|core(?:\s+voltage)?|io\s+voltage|power\s+rail|rail)\b"
    r"|供電|供电|電源|电源", re.IGNORECASE)
# A quantity's role is local, not inherited from the rest of a document.
_NON_SUPPLY_RE = re.compile(
    r"\b(?:headroom|dropout|differential|diff|full[\s-]?scale|fs|input(?:\s+(?:target|range|voltage))?|"
    r"reference(?:[_\s]+voltage)?|V[_ ]?REF\w*|band[\s-]?gap|amplitude|swing|threshold)\b"
    r"|壓差|压差|裕量|振幅|差動|差分|參考|参考|輸入|输入", re.I)


def _local_supply_role(text: str, start: int, end: int):
    """Nearest explicit quantity owner; False means an explicit non-rail."""
    # A conjunction introducing a new named quantity cannot transfer its owner
    # backwards (nor let the previous quantity own the next value). A bare
    # numeric list still shares its explicit rail owner.
    lo, hi = 0, len(text)
    boundaries = list(re.finditer(r",|\b(?:and|but|whereas)\b|而|但", text, re.I))
    for index, boundary in enumerate(boundaries):
        stop = boundaries[index + 1].start() if index + 1 < len(boundaries) else len(text)
        label = text[boundary.end():stop]
        if not _VOLT_RE.search(label):
            continue
        if not (_SUPPLY_CTX_RE.search(label) or _NON_SUPPLY_RE.search(label)):
            continue
        if boundary.end() <= start:
            lo = boundary.end()
        elif boundary.start() >= end:
            hi = boundary.start()
            break
    owners = []
    for supply, pattern in ((True, _SUPPLY_CTX_RE), (False, _NON_SUPPLY_RE)):
        for owner in pattern.finditer(text, lo, hi):
            if owner.end() <= start:
                distance = start - owner.end()
            elif owner.start() >= end:
                following = _VOLT_RE.search(text, end)
                if following and owner.start() >= following.start():
                    continue
                distance = owner.start() - end
            else:
                continue
            owners.append((distance, supply, owner.group()))
    if not owners:
        return None
    _, supply, role = min(owners)  # an equally close non-rail wins
    return role if supply else False


def _table_supply_role(cells: list, field: int):
    label = cells[0].strip()
    if _NON_SUPPLY_RE.search(label):
        return None
    owner = _SUPPLY_CTX_RE.search(label)
    if owner:
        return label
    # A regulator Vin/Vout field can name its supply role in the Note column.
    # A generic input/amplitude/reference field cannot borrow that note.
    if re.fullmatch(r"V(?:in|out|reg)", label, re.I):
        note = " ".join(cells[field + 1:])
        owner = _SUPPLY_CTX_RE.search(note)
        if owner:
            return label + " (" + owner.group() + ")"
    return None


def _supply_context(text: str, match):
    start, end = match.span()
    lo = max((pos + len(sep) if (pos := text.rfind(sep, 0, start)) >= 0 else 0)
             for sep in ('\n', ';', '. ', '。', '；'))
    hi = min((pos for sep in ('\n', ';', '. ', '。', '；')
              if (pos := text.find(sep, end)) >= 0), default=len(text))
    scope = text[lo:hi]
    if '|' in scope:
        fields = list(re.finditer(r'[^|]+', scope))
        cells = [f.group().strip() for f in fields]
        field = next((i for i, f in enumerate(fields)
                      if f.start() <= start - lo < f.end()), None)
        if field is None or not cells or _NON_SUPPLY_RE.search(cells[0]):
            return None
        f = fields[field]
        role = _local_supply_role(f.group(), start - lo - f.start(), end - lo - f.start())
        if role is False:
            return None
        role = role or _table_supply_role(cells, field)
    else:
        role = _local_supply_role(scope, start - lo, end - lo)
    return (role, scope.strip()) if role else None


# ---------------------------------------------------------------------------
# (3) CURRENT
# ---------------------------------------------------------------------------
# A number + a current unit (A / mA / uA / µA). The micro sign appears as both
# the ASCII "u" and the Unicode "µ" (U+00B5) / "μ" (U+03BC). chip-AGNOSTIC.
_CURRENT_RE = re.compile(
    r"\b(" + _NUM + r")\s*(mA|[uµμ]A|nA|A)\b")
# Current CONTEXT that must be present for a current number to be read as a
# current spec ("current"/"draw"/"consumption"/"Idd"). chip-AGNOSTIC.
_CURRENT_CTX_RE = re.compile(
    r"\b(current|draw(?:s|ing|n)?|consumption|consume[sd]?|Idd|Iddq|"
    r"quiescent)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# (4) TEMPERATURE RANGE
# ---------------------------------------------------------------------------
# A stated LO-to-HI temperature range. Both endpoints carry an optional sign; the
# degree unit (°C / C / degC) may appear on the high endpoint only ("-40 to 125
# °C") or on both ("-40°C to +85°C"). The connective is "to" or a dash. The
# trailing unit is mandatory so a bare numeric range ("0 to 70") never qualifies.
# chip-AGNOSTIC.
_TEMP_RANGE_RE = re.compile(
    r"([+-]?\d{1,3}(?:\.\d+)?)\s*(?:°\s*C|degC|deg\s*C|C\b)?\s*"
    r"(?:to|–|—|-|\.\.\.?|through)\s*"
    r"([+-]?\d{1,3}(?:\.\d+)?)\s*(?:°\s*C|degC|deg\s*C|C\b)",
    re.IGNORECASE)
# Temperature / operating CONTEXT that must be present for a numeric range to be
# read as an operating-temperature range (vs an unrelated numeric span). The
# degree-unit alternatives (°C / degC) are kept OUTSIDE word boundaries — `°` is
# not a word char, so a `\b` before it would never match.
_TEMP_CTX_RE = re.compile(
    r"\b(?:temperature|temp\b|operating|junction|ambient|celsius)\b"
    r"|°\s*C|\bdegC\b|\bdeg\s*C\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# (5) SLEW RATE
# ---------------------------------------------------------------------------
# A slew rate: the phrase "slew rate" AND a number with V/ns or V/us (µs). The
# phrase is the anchor; the number+unit is the value. chip-AGNOSTIC.
_SLEW_PHRASE_RE = re.compile(r"\bslew[ \-]?rate\b", re.IGNORECASE)
_SLEW_VALUE_RE = re.compile(
    r"\b(" + _NUM + r")\s*V\s*/\s*([nµμu]s)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# (6) MARKDOWN SPEC-TABLE ROWS — `| param | value | range | unit | note |`
# ---------------------------------------------------------------------------
# Real datasheets state most electricals in a TABLE where the parameter name, the
# numeric value, and the SI unit live in SEPARATE cells, so the prose number+unit
# passes (which need adjacency) miss them. This pass reads a markdown table row,
# binds the first non-empty cell as the PARAMETER NAME, finds a numeric cell and a
# unit cell, and maps the unit -> facet. §4.05: a row mints an item ONLY when a
# real number cell AND a real unit cell AND a name cell are all present.
_CELL_NUM_RE = re.compile(r"^[≤≥~<>]?\s*([+-]?\d+(?:\.\d+)?)$")
_CELL_FREQ_U = re.compile(r"^(GHz|MHz|kHz|KHz|Hz)$")
_CELL_VOLT_U = re.compile(r"^(mV|V)$")
_CELL_CURR_U = re.compile(r"^(mA|[uµμ]A|nA|A)$")

def _table_cells(line: str):
    """Cells of a markdown table row (outer pipes stripped), or None if the line
    is not a `|`-delimited data row (header separators `|---|` are skipped)."""
    if line.count("|") < 2:
        return None
    if re.fullmatch(r"\s*\|?[\s:|+-]+\|?\s*", line):   # |---|---| separator
        return None
    inner = line.strip()
    inner = inner[1:] if inner.startswith("|") else inner
    inner = inner[:-1] if inner.endswith("|") else inner
    return [c.strip().strip("`* ") for c in inner.split("|")]


def _table_items(text: str) -> List[dict]:
    """Electrical items recovered from markdown spec-table rows (clock / supply /
    current). Temperature ranges are handled by the slash-list pass. The doc-wide
    context gates still apply (enforced by the caller)."""
    out: List[dict] = []
    for line in text.splitlines():
        cells = _table_cells(line)
        if not cells or len(cells) < 2:
            continue
        name = next((c for c in cells if c), "")
        if not name:
            continue
        num = next((m.group(1) for c in cells
                    for m in [_CELL_NUM_RE.match(c)] if m), None)
        if num is None:
            continue
        for c in cells:
            if _CELL_FREQ_U.match(c):
                out.append({"kind": "clock_frequency", "value": _to_float(num),
                            "unit": c, "disp": num + " " + c, "evidence": line.strip()[:120],
                            "name": name})
                break
            if _CELL_VOLT_U.match(c):
                target = next(i for i, cell in enumerate(cells)
                              if _CELL_NUM_RE.match(cell))
                role = _table_supply_role(cells, target)
                if role:
                    extra = ({"range": cells[target + 1]}
                             if target + 1 < cells.index(c) else {})
                    out.append({"kind": "supply_voltage", "value": _to_float(num),
                                "unit": c, "disp": num + " " + c,
                                "evidence": line.strip(), "name": name,
                                "supply_role": role, **extra})
                break
            if _CELL_CURR_U.match(c):
                out.append({"kind": "current_spec", "value": _to_float(num),
                            "unit": c, "disp": num + " " + c, "evidence": line.strip()[:120],
                            "name": name})
                break
    return out


# A slash / comma LIST of corner temperatures with a single trailing unit:
# "−40/27/125 °C", "-40, 27, 125 degC". The operating range is min..max of the
# list. chip-AGNOSTIC (the value list + a degree unit).
_TEMP_LIST_RE = re.compile(
    r"([+-]?\d{1,3}(?:\s*[/,]\s*[+-]?\d{1,3}){1,5})\s*(?:°\s*C|degC|deg\s*C)",
    re.IGNORECASE)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def extract(prompt_text: str) -> List[dict]:
    """Extract stated clock-frequency + electrical checklist items from a prompt.

    Returns a list of dicts (one per EXPLICIT number+unit electrical fact):
    clock_frequency | supply_voltage | current_spec | temperature_range |
    slew_rate. Each fires ONLY on a real number+unit + its specific qualifier
    context.

    §4.05 no-leak: a number with no unit, or a unit with no qualifying context,
    emits NOTHING; `extract("design a multiplier")` returns []. chip-AGNOSTIC:
    keys on number + SI unit + qualifier word, never a problem id."""
    if not prompt_text or not isinstance(prompt_text, str):
        return []
    # Normalize the Unicode MINUS SIGN (U+2212, common in datasheets: "−40 °C")
    # to ASCII '-' so a signed value parses. The EN-DASH (U+2013 '–') is LEFT
    # intact — it is the numeric RANGE separator ("0.1–10") and must not become a
    # sign. chip-AGNOSTIC.
    text = prompt_text.replace("−", "-")
    items: List[dict] = []

    # --- (1) Clock frequency: a freq number, gated on clock context -----------
    if _CLOCK_CTX_RE.search(text):
        is_baud = bool(_BAUD_RE.search(text))
        seen_freq = {}
        for m in _FREQ_RE.finditer(text):
            # Keep the source clause/row: the document's selected clock must
            # not make numbers in an unrelated technology reference mandatory.
            context, occurrence = _clock_clause(text, m)
            source_scope, scope_preceding = _clock_test_scope(text, m.start())
            field_scope = _source_clock_field_scope(text, m.start())
            if field_scope is not None:
                source_scope, scope_preceding = field_scope, []
            if _clock_reference_only(context):
                continue
            val = _to_float(m.group(1))
            if val is None or val <= 0:
                continue
            unit = m.group(2)
            disp = m.group(1).strip() + " " + unit
            # Equal rates in current, historical and physical clauses retain
            # their own scope; the checklist merges equal-role obligations.
            key = (disp, context, occurrence,
                   source_scope["source_start"] if source_scope else None,
                   tuple(scope_preceding) if source_scope else ())
            if key in seen_freq:
                seen_freq[key]["clock_rate_spans"].append([m.start(), m.end()])
                continue
            baud_note = " (stated as a baud rate)" if is_baud else ""
            items.append({
                "kind": "clock_frequency",
                "requirement": ("clock frequency: " + disp + baud_note
                                + "; constraints / TB must honor this rate."),
                "evidence": context,
                **({"clock_rate_occurrence": occurrence}
                   if occurrence is not None else {}),
                **({"clock_source_scope": source_scope,
                    "clock_scope_preceding": scope_preceding} if source_scope else {}),
                "clock_rate_spans": [[m.start(), m.end()]],
                "value": val,
                "unit": unit,
                "is_baud": is_baud,
                "coverage_tokens": [m.group(1).strip(), unit],
                "provenance": "STRUCTURAL",
            })
            seen_freq[key] = items[-1]

    # --- (2) Supply voltage: explicit local clause/table-field owner ---------
    voltages = []
    for m in _VOLT_RE.finditer(text):
        owner = _supply_context(text, m)
        value = _to_float(m.group(1))
        if owner and value is not None:
            role, evidence = owner
            voltages.append((value, m.group(2), m.group(1), role, evidence))
    seen_v = set()
    for val, unit, token, role, evidence in voltages:
        disp = token.strip() + " " + unit
        key = (disp, role)
        if key in seen_v:
            continue
        seen_v.add(key)
        items.append({
            "kind": "supply_voltage",
            "requirement": ("supply voltage: " + disp
                            + "; the design must operate at this rail."),
            "evidence": evidence,
            "supply_role": role,
            "value": val,
            "unit": unit,
            "coverage_tokens": [token.strip(), unit],
            "provenance": "STRUCTURAL",
        })

    # --- (3) Current: a current number, gated on current context --------------
    if _CURRENT_CTX_RE.search(text):
        seen_i = set()
        for m in _CURRENT_RE.finditer(text):
            val = _to_float(m.group(1))
            if val is None or val < 0:
                continue
            unit = m.group(2)
            disp = m.group(1).strip() + " " + unit
            if disp in seen_i:
                continue
            seen_i.add(disp)
            items.append({
                "kind": "current_spec",
                "requirement": ("current spec: " + disp
                                + "; the design must meet this current budget."),
                "evidence": m.group(0).strip(),
                "value": val,
                "unit": unit,
                "coverage_tokens": [m.group(1).strip(), unit],
                "provenance": "STRUCTURAL",
            })

    # --- (4) Temperature range: LO-to-HI °C, gated on temp/operating context --
    if _TEMP_CTX_RE.search(text):
        seen_t = set()
        for m in _TEMP_RANGE_RE.finditer(text):
            lo = _to_float(m.group(1))
            hi = _to_float(m.group(2))
            if lo is None or hi is None:
                continue
            if lo > hi:
                lo, hi = hi, lo
            key = (lo, hi)
            if key in seen_t:
                continue
            seen_t.add(key)
            lo_s = m.group(1).strip()
            hi_s = m.group(2).strip()
            items.append({
                "kind": "temperature_range",
                "requirement": ("operating temperature range: " + lo_s
                                + " to " + hi_s + " °C; corners must cover it."),
                "evidence": m.group(0).strip(),
                "lo": lo,
                "hi": hi,
                "unit": "C",
                "coverage_tokens": [lo_s, hi_s],
                "provenance": "STRUCTURAL",
            })

    # --- (5) Slew rate: the phrase + a V/ns or V/us value ---------------------
    if _SLEW_PHRASE_RE.search(text):
        seen_s = set()
        for m in _SLEW_VALUE_RE.finditer(text):
            val = _to_float(m.group(1))
            if val is None or val <= 0:
                continue
            unit = "V/" + m.group(2).replace("µ", "u").replace("μ", "u")
            disp = m.group(1).strip() + " " + unit
            if disp in seen_s:
                continue
            seen_s.add(disp)
            items.append({
                "kind": "slew_rate",
                "requirement": ("output slew rate: " + disp
                                + "; the IO drive must meet this slew."),
                "evidence": m.group(0).strip(),
                "value": val,
                "unit": unit,
                "coverage_tokens": [m.group(1).strip(), unit],
                "provenance": "STRUCTURAL",
            })

    # --- (6) markdown spec-TABLE rows (param | value | … | unit) --------------
    # value and unit live in separate cells, so the prose passes above miss them.
    # Supply values use the row's quantity owner; other facets keep their gates.
    _present = {(it["kind"], it.get("value"), it.get("unit"),
                 it.get("supply_role")) for it in items}
    for ti in _table_items(text):
        if ti["kind"] == "clock_frequency" and not _CLOCK_CTX_RE.search(text):
            continue
        if ti["kind"] == "clock_frequency" and _clock_reference_only(ti["evidence"]):
            continue
        if ti["kind"] == "current_spec" and not _CURRENT_CTX_RE.search(text):
            continue
        key = (ti["kind"], ti["value"], ti["unit"], ti.get("supply_role"))
        if key in _present:
            continue
        _present.add(key)
        label = {"clock_frequency": "clock frequency", "supply_voltage": "supply voltage",
                 "current_spec": "current spec"}[ti["kind"]]
        items.append({
            "kind": ti["kind"],
            "requirement": (label + " (" + ti["name"] + "): " + ti["disp"]
                            + "; from the spec table — constraints/TB must honor it."),
            "evidence": ti["evidence"], "value": ti["value"], "unit": ti["unit"],
            "coverage_tokens": [ti["name"], ti["disp"]], "provenance": "STRUCTURAL",
            **{k: ti[k] for k in ("supply_role", "range") if k in ti},
        })

    # --- (7) slash/comma corner-temperature LIST ("−40/27/125 °C") ------------
    if _TEMP_CTX_RE.search(text):
        seen_tl = {(it.get("lo"), it.get("hi")) for it in items
                   if it["kind"] == "temperature_range"}
        for m in _TEMP_LIST_RE.finditer(text):
            nums = [_to_float(x) for x in re.split(r"[/,]", m.group(1))]
            nums = [n for n in nums if n is not None]
            if len(nums) < 2:
                continue
            lo, hi = min(nums), max(nums)
            if (lo, hi) in seen_tl:
                continue
            seen_tl.add((lo, hi))
            items.append({
                "kind": "temperature_range",
                "requirement": ("operating temperature range: " + str(lo) + " to "
                                + str(hi) + " °C (corner list); corners must cover it."),
                "evidence": m.group(0).strip(), "lo": lo, "hi": hi, "unit": "C",
                "coverage_tokens": [str(lo), str(hi)], "provenance": "STRUCTURAL",
            })

    return items


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="PROGRAM-FIRST structural extractor for stated clock-"
                    "frequency + electrical specs. chip-AGNOSTIC, §4.05 no-leak.")
    ap.add_argument("prompt", help="prompt file ('-' for stdin)")
    ap.add_argument("--json", action="store_true",
                    help="emit the raw checklist-item list as JSON")
    args = ap.parse_args(argv)

    try:
        if args.prompt == "-":
            text = sys.stdin.read()
        else:
            with open(args.prompt, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
    except OSError as e:
        print("error: cannot read prompt: " + str(e), file=sys.stderr)
        return 2

    items = extract(text)
    if args.json:
        print(json.dumps(items, indent=2))
        return 0

    if not items:
        print("NO STATED ELECTRICAL SPEC (no number+unit+qualifier) "
              "-> [] (no fabrication)")
        return 0

    for it in items:
        print("- " + it["kind"] + ": " + it["requirement"])
        print("    evidence: " + it["evidence"][:90])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
