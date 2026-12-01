#!/usr/bin/env python3
"""analog_a1_spec_emit.py — the A1 spec PRODUCER that was missing.

WHAT WAS BROKEN
===============
Flow step A1 ("Analog Spec Extraction") declares
`phase{1,3}/analog/<block>/spec.json` as its `required_output`, and
`analog_a1_spec_extract_check` is the gate of record for it. There is no
deterministic PRODUCER: A1 is a skill-only step, so
`analog_one_shot_runner.step_for_block` runs the gate, gets rc=2, and reports
WAIVED. Across a whole run `find -name spec.json` returns 0 files while the
downstream consumers that read spec.json — `ams_analysis_select`,
`analog_meas_from_spec_gen`, `analog_adc_enob_corner_check`,
`analog_hardmacro_pinname_consistency_check`,
`analog_digital_interface_check`, `analog_block_coverage_check`,
`analog_per_block_pv_completeness_check` — validate a file nothing writes.

WHAT THIS PROGRAM DOES
======================
For every declared analog block it binds the STRUCTURED Phase-1 spec that
Phase 1 already attributed to that block, and only that:

    phase1/generated_docs/L5_ADI_SPEC.json # analog_blocks[].spec.specs[]
        -> phase3/analog/<block>/spec.json      (layout (a): `specs: [...]`)

Source-declared spec.input_conditions[] is retained separately as
input_conditions[], including in a spec-gap record. It is an operating
condition, never an output-performance target.

The binding runs through the consumer's OWN vocabulary —
`analog_real_corner_sweep.l5_block_specs()` / `normalize_spec_label()`, whose
docstring says it is "Exported so the Phase-1 PRODUCER can emit spec names in
the vocabulary the consumer actually reads, instead of maintaining a second
copy of it that drifts". This program is that producer.

WHAT IT DELIBERATELY DOES **NOT** DO — the whole point
======================================================
It never invents a number, and it never writes an artefact that LOOKS like an
extraction when no extraction happened.

  * The un-attributed electrical tables (`L5.electrical_specs`,
    `L1_DATASHEET.electrical_specs`) carry NO block key. Deciding which row of
    a prose datasheet is *this* block's typ Vout is judgment, and
    `analog-spec-extract/SKILL.md` marks it KEEP-JUDGMENT. This program does
    not guess: an optional approved, source-bound amendment at
    `requirements/base_A1/electrical_row_attribution.json` can supply that
    judgment. Its block rows join the block spec, while chip rows remain in
    `phase3/analog/chip_specs.json`. An absent amendment keeps the old handoff;
    an unapproved or unbound amendment blocks emission and consumption.
  * A block whose structured spec yields nothing gets **NO spec.json at all**.
    It gets `spec_gap.json` — an artefact whose `status` is
    `NO_SPEC_IN_DOCS`, which names the evidence, says in `ai_handoff` which
    skill must take over, and states `spec_json_written: false` — and the
    program returns rc 2, so the runner keeps reporting WAIVED.

    This is forced by measurement, not taste. `analog_a1_spec_extract_check`
    has no encoding for an honest absence: a body carrying `"specs": []` plus
    `"extraction_status": "NO_SPEC_IN_DOCS"` is rc=1 A1_SPEC_NO_FIELDS, which
    the runner reports as **FAIL**. Writing spec.json for a block with no spec
    would therefore convert an honest WAIVE into a fabricated FAIL — and, far
    worse, a spec.json filled with per-type defaults would convert it into a
    fabricated PASS. `analog_real_corner_sweep`'s static `TARGETS` table is
    exactly that failure mode one step later: it is why a bandgap whose target
    the documents never stated is graded against 1.205 V.

PROGRAM FIRST, AI CANDIDATES SECOND, PROGRAM VALIDATES
======================================================
`ai_handoff` (in `spec_gap.json`, and in `spec.json:_provenance` after a
partial bind) lists per block what the program recognised and could not
determine (`ambiguous`) and what the next steps read and the block does not
state (`missing`). The skill answers with CANDIDATES in
`requirements/base_A1/spec_candidates.json`, next to the approved amendment:

    {"candidates": [{"block": "<block>", "name": "<quantity>",
                     "comparator": "<as written, or empty>", "number": <n>,
                     "unit": "<as written>",
                     "citation": {"document": "<input document>",
                                  "line": <n>, "quote": "<exact text>"}}]}

A candidate is used only after THIS program has found the quote on the cited
line, read number, unit and comparator from the quote with the Phase-1 clause
grammar, bound the name in the consumer's vocabulary and found no
contradiction with a row already bound. The values written are the ones the
program read, never the ones proposed. An accepted row carries
`origin: "ai_candidate"` and its citation; a rejected candidate is listed with
the reason under `_provenance.ai_candidates` (or in `spec_gap.json`). Nothing
this program did not verify is written into a spec.json.

PROVENANCE IS STAMPED INTO THE ARTEFACT
=======================================
Every emitted spec.json carries `_provenance`: the producer, the input file
and the digest it was read at, how the block was matched (by name or by
type), the vocabulary used to bind each field, the list of fields bound,
`fields_defaulted` (**always empty** — this producer has no defaults; the key
is present so a reader never has to infer its absence), and `ai_handoff`.
`corner_results.json`'s `_provenance: "real_ngspice"` is true of the
simulator and silent about the subject; that silence is what let the analog
section read stronger than it was. A reader of this artefact can always tell
what produced it, from which input, and whether anything was assumed.

RC CONTRACT — a deferral is never a success and never a failure
===============================================================
    rc 0  at least one selected block bound a real spec and got a spec.json
          (or already carried a spec.json this producer must not overwrite).
    rc 1  the inputs themselves are unusable (no project dir / no block list).
          NOT used for "nothing bound" — that is not an error, it is a
          measurement.
    rc 2  no selected block bound anything. `spec_gap.json` written per block;
          hand off to skill `analog-spec-extract`.

chip-AGNOSTIC: block names, types and evidence all come from the Phase-1
artefacts. No chip, PDK SKU, vendor or part number appears below.

Usage:
    python3 analog_a1_spec_emit.py <project> [--block NAME] [--json OUT]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _analog_producer_common as _pc  # noqa: E402

PRODUCER = "analog_a1_spec_emit"


PROVENANCE_SCHEMA = 1
SKILL = "analog-spec-extract"

# The canonical analog root the runner writes and every A-gate probes first.
_CANONICAL_ANALOG = "phase3/analog"
_DECLARED_ANALOG = "phase1/analog"
_L5_REL = "phase1/generated_docs/L5_ADI_SPEC.json"
ATTRIBUTION_REL = "requirements/base_A1/electrical_row_attribution.json"
# Where the skill named in `ai_handoff` proposes cited candidates.
CANDIDATES_REL = "requirements/base_A1/spec_candidates.json"
CANDIDATE_NEEDS = ("block, name, comparator, number, unit, "
                   "citation{document, line, quote}")
_INPUT_DOCS_REL = "input/docs"
CHIP_SPECS_REL = "phase3/analog/chip_specs.json"


class AttributionRefusal(ValueError):
    """An amendment is optional; a present unapproved/unbound one blocks A1."""
    def __init__(self, code, detail):
        self.code = code
        super().__init__(f"{code}: {detail}")


def _cited_line(source: Path, line: Any) -> Optional[str]:
    """The text of one cited source line, or None when the line does not
    exist. The approved amendment and a cited candidate bind to their source
    through this one reading. Lines are counted on "\n", as an editor and
    the Phase-1 table reader count them: a form feed or another exotic line
    separator inside the file does not shift the count."""
    try:
        lines = source.read_text(encoding="utf-8").split("\n")
    except (OSError, ValueError):
        return None
    return lines[line - 1] if type(line) is int and 1 <= line <= len(lines) else None


def approved_electrical_attribution(project: Path) -> Optional[dict]:
    """Read owner judgment, never infer it from an unattributed electrical row.

    Approval, the original L5 row population and each cited source line must
    remain bound. A partial amendment leaves the remaining rows unresolved.
    """
    project = Path(project).resolve()
    path = project / ATTRIBUTION_REL
    if not path.exists() and not path.is_symlink():
        return None
    readset = {}

    def require(ok, detail, code="A1_ATTRIBUTION_UNBOUND"):
        if not ok:
            raise AttributionRefusal(code, detail)

    def reference(ref):
        require(isinstance(ref, dict) and isinstance(ref.get("path"), str)
                and not Path(ref["path"]).is_absolute()
                and re.fullmatch(r"[0-9a-f]{64}", str(ref.get("sha256", ""))), "invalid source reference")
        source = project / ref["path"]
        require(not source.is_symlink() and source.resolve().is_relative_to(project)
                and source.is_file() and _sha256(source) == ref["sha256"], ref["path"])
        readset[ref["path"]] = ref["sha256"]
        return source

    require(not path.is_symlink() and path.resolve().is_relative_to(project), ATTRIBUTION_REL)
    body = _read_json(path)
    require(isinstance(body, dict), "invalid amendment JSON")
    approval = body.get("approval")
    require(body.get("schema") == "vibeic.flow109.requirement-authority-amendment.v1"
            and isinstance(approval, dict) and approval.get("status") == "APPROVED"
            and approval.get("authority") == "requirements_owner"
            and isinstance(approval.get("approver"), str) and approval["approver"].strip(),
            ATTRIBUTION_REL, "A1_ATTRIBUTION_UNAPPROVED")
    reference(approval.get("source_reference"))
    original = _read_json(reference(body.get("source_l5")))
    current_path = project / _L5_REL
    require(not current_path.is_symlink() and current_path.resolve().is_relative_to(project), _L5_REL)
    current = _read_json(current_path)
    source_rows = original.get("electrical_specs") if isinstance(original, dict) else None
    require(isinstance(source_rows, list) and isinstance(current, dict)
            and isinstance(current.get("electrical_specs"), list)
            and len(current["electrical_specs"]) == len(source_rows),
            "current L5 electrical population differs from the approved source")
    readset[_L5_REL] = _sha256(project / _L5_REL)
    readset[ATTRIBUTION_REL] = _sha256(path)
    entries, _ = block_entries(project)
    names = {e.get("name") or e.get("block") or e.get("type") for e in entries}
    rows = body.get("attributions")
    require(isinstance(rows, list), "attributions must be a list")
    seen, bound, assignments = set(), [], {}
    for row in rows:
        require(isinstance(row, dict), "invalid attribution row")
        index = row.get("index")
        require(type(index) is int and 0 <= index < len(source_rows) and index not in seen,
                "invalid or duplicate electrical row index")
        seen.add(index)
        assignments[index] = row
        original_row = row.get("original_row")
        require(row.get("source_pointer") == f"/electrical_specs/{index}"
                and isinstance(original_row, dict) and original_row == source_rows[index],
                f"electrical row {index} changed or pointer differs")
        scope, name, metric = row.get("scope"), row.get("block"), row.get("metric")
        require((scope == "chip" and name is None) or
                (scope == "block" and isinstance(name, str) and name in names),
                f"row {index} has no declared scope/block")
        require(isinstance(metric, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", metric),
                f"row {index} has no metric")
        citation = row.get("citation")
        text = _cited_line(reference(citation), citation.get("line"))
        literal = citation.get("literal")
        require(text is not None and isinstance(literal, str) and literal and literal in text,
                f"row {index} citation does not bind its source line")
        value, unit = original_row.get("value"), original_row.get("unit")
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = math.nan
        require(not isinstance(value, bool) and math.isfinite(number)
                and isinstance(unit, str) and unit.strip(), f"row {index} value/unit unavailable")
        binding = {"path": ATTRIBUTION_REL, "sha256": readset[ATTRIBUTION_REL],
                   "index": index, "source_pointer": row["source_pointer"],
                   "original_row": original_row, "citation": citation}
        bound.append({"scope": scope, "block": name, "spec": {
            "name": metric, "value": number, "unit": unit, "source": "L5",
            "source_field": row["source_pointer"], "electrical_row_attribution": [binding]}})
    for index, (original_row, current_row) in enumerate(zip(source_rows, current["electrical_specs"])):
        if current_row == original_row:
            continue
        row = assignments.get(index)
        require(row is not None and isinstance(current_row, dict),
                f"current electrical row {index} differs without approved attribution")
        # The owner may record the approved judgment in L5 without rewriting
        # its generator's original values. Accept only this exact projection;
        # never discard arbitrary metadata or changed source/numeric fields.
        annotation = {key: row[key] for key in ("scope", "block", "metric")}
        annotation["source_reference"] = {"path": ATTRIBUTION_REL, "sha256": readset[ATTRIBUTION_REL]}
        projected = {**original_row, "attribution": annotation}
        if "block" in current_row and "block" not in original_row:
            require(row["scope"] == "block", f"chip row {index} acquired a block")
            projected["block"] = row["block"]
        require(current_row == projected, f"current electrical row {index} differs from its approved projection")
    return {"path": ATTRIBUTION_REL, "sha256": readset[ATTRIBUTION_REL],
            "readset": readset, "rows": bound}


def _attribution_provenance(amendment):
    return {"path": amendment["path"], "sha256": amendment["sha256"],
            "inputs": [{"path": p, "sha256": h} for p, h in sorted(amendment["readset"].items())]}


def _attributed_specs(project, name, btype, amendment):
    structured = _bind_l5(project, name, btype) if name is not None else {}
    specs = {key: _spec_entry(key, value, {}) for key, value in structured.items()}
    for row in amendment["rows"]:
        if row["block"] != name:
            continue
        addition = row["spec"]
        key = addition["name"]
        if key not in specs:
            specs[key] = dict(addition)
            continue
        previous = dict(specs[key])
        primary = next((k for k in ("target", "typ", "value") if k in previous), None)
        values = [previous[primary]] if primary else [previous[k] for k in ("min", "max") if k in previous]
        if previous.get("unit") != addition["unit"] or addition["value"] not in values:
            raise AttributionRefusal("A1_ATTRIBUTION_CONFLICT", f"{name}/{key} differs from its attributed row")
        previous["electrical_row_attribution"] = [
            *previous.get("electrical_row_attribution", []), *addition["electrical_row_attribution"]]
        specs[key] = previous
    return [specs[key] for key in sorted(specs)]


def _numbers(row, keys=("target", "min", "max")):
    return {k: float(row[k]) for k in keys
            if isinstance(row.get(k), (int, float)) and not isinstance(row.get(k), bool)}


def _stated(bounds, unit, comparator=None):
    text = ", ".join(f"{k} {v:g}" for k, v in bounds.items()) or "no value"
    return (text + (f" {unit}" if unit else "")
            + (f" (written `{comparator}`)" if comparator else ""))


def _l5_block_spec(project, name, btype):
    """(the structured spec the consumer's binder reads for this block — by
    name, then by type — or {}, {other block: its structured spec})."""
    l5 = _read_json(Path(project) / _L5_REL)
    blocks = [b for b in (l5.get("analog_blocks") or []) if isinstance(b, dict)] \
        if isinstance(l5, dict) else []
    block = (next((b for b in blocks if b.get("name") == name), None)
             or next((b for b in blocks if b.get("type") == btype), None) or {})
    return (block["spec"] if isinstance(block.get("spec"), dict) else {},
            {str(b.get("name")): b["spec"] for b in blocks
             if b is not block and isinstance(b.get("spec"), dict)})


def _ambiguous_rows(rows, btype, source):
    """The block's own L5 rows that were recognised and did NOT end as a
    bound value, each with the reason. These are the clauses a cited
    candidate may settle; the program does not guess them. Which row binds
    is the consumer's decision (`bind_spec_rows`), not a second rule here."""
    import analog_real_corner_sweep as _arcs
    bound, lost = _arcs.bind_spec_rows(rows, btype)
    lost = {id(row): why for row, why in lost}
    used = {id(entry["raw"]) for entry in bound.values()}
    out = []
    for row in rows:
        if not row.get("name"):
            continue
        valued = bool(_numbers(row))
        if id(row) in lost:
            why = lost[id(row)]
        elif valued and id(row) not in used:
            why = "a value was read, but the row name binds no consumer quantity"
        elif not valued and re.search(r"\d", str(row.get("target_raw") or "")):
            why = "a number is written, but no single value could be read from it"
        elif re.search(r"\d", str(row.get("qualifier") or "")):
            why = "the remark after the value carries a number that was not read"
        else:
            why = None
        if why:
            out.append({"document": source, **{
                k: row[k] for k in ("source_line", "name", "parent", "target_raw",
                                    "comparator", "unit", "qualifier")
                if row.get(k) is not None}, **_numbers(row), "reason": why})
    return out


def _missing_quantities(btype, specs):
    """Quantities the plugin's own next steps read for this block type that
    the bound spec does not carry. The expectation is theirs, not a list kept
    here: what the A2 library entry requires bound. (A4 grades no block
    against a plugin default: without a document target it reports its
    measurement as an observation and names the missing target itself.)"""
    out = []
    try:
        import analog_a2_topology_emit as _a2
        values = _a2.spec_row_values(specs)
        required = (_a2.LIBRARY.get(btype) or {}).get(_a2.REQUIRES_BOUND_KEY) or {}
        out += [{"quantity": key, "unit": (req or {}).get("unit"),
                 "needed_by": "analog_a2_topology_emit (requires_bound)"}
                for key, req in sorted(required.items()) if key not in values]
    except ImportError:
        pass
    return out


def _spec_candidates(project):
    """(candidates, {path}) from the hand-off's candidate file;
    ([], None) when the skill has proposed nothing."""
    path = Path(project) / CANDIDATES_REL
    if path.is_symlink() or not path.is_file():
        return [], None
    body = _read_json(path)
    rows = body.get("candidates") if isinstance(body, dict) else None
    file = {"path": CANDIDATES_REL}
    if not isinstance(rows, list):
        return [], {**file, "unreadable": "not a JSON object with a `candidates` list"}
    return rows, file


def _validate_candidate(project, cand, btype, spec, others, specs):
    """(spec row, "") for a cited candidate the program could verify, or
    (None, reason). `spec` is the block's own L5 spec, `others` the specs of
    the other blocks, `specs` the rows already bound for this block. Every
    value in the returned row is the program's reading of the quote."""
    import analog_real_corner_sweep as _arcs
    project = Path(project).resolve()
    cite = cand.get("citation") if isinstance(cand.get("citation"), dict) else {}
    # `path` / `literal` are the approved amendment's words for the same two
    # fields; one citation vocabulary serves both.
    key = cite.get("document", cite.get("path"))
    line, quote = cite.get("line"), cite.get("quote", cite.get("literal"))
    if not (isinstance(key, str) and key and isinstance(quote, str) and quote.strip()):
        return None, "the citation needs `document`, `line` and `quote`"
    if not (isinstance(cand.get("name"), str) and cand["name"].strip()):
        return None, "`name` is not a quantity name (a non-empty string)"
    # A citation binds design input only: a regular file under input/docs/
    # (`document` is named relative to it, the amendment's `path` relative to
    # the project). Any other project file may have been written during the
    # run, by the same hand that proposes the candidate.
    docs = project / _INPUT_DOCS_REL
    named = (docs if "document" in cite else project) / key
    source = None if Path(key).is_absolute() or named.is_symlink() \
        or not named.is_file() or not named.resolve().is_relative_to(docs.resolve()) \
        else named
    if source is None:
        return None, (f"`{key}` is not an input document of this project "
                      f"(a regular file under {_INPUT_DOCS_REL}/)")
    text = _cited_line(source, line)
    if text is None or quote not in text:
        return None, f"the quote is not on line {line} of `{key}`"
    # Which block a table belongs to is the program's attribution (or the
    # owner's approved amendment), never a candidate's: a value on a line of a
    # block-specification table is usable only from the table attached to
    # THIS block. The document is re-read by the producer's own table reader.
    from phase1_doc_one_shot_runner import (
        _v455_block_spec_candidates, _v455_cited_quantity)

    def same_document(of):
        return isinstance(of.get("source"), str) and (
            project / _INPUT_DOCS_REL / of["source"]).resolve() == source.resolve()

    def is_table(of, table):
        payload = table["payload"]
        return same_document(of) and (
            of.get("line") == payload["line"] if "line" in payload
            else of.get("specs") == payload["specs"])
    try:
        tables = _v455_block_spec_candidates(
            {source.name: source.read_text(encoding="utf-8")})
    except (OSError, ValueError):
        tables = []
    for table in tables:
        first, last = table["lines"]
        if type(line) is not int or not first <= line <= last:
            continue
        if not is_table(spec, table):
            other = next((name for name, theirs in others.items()
                          if is_table(theirs, table)), None)
            return None, (
                f"line {line} of `{key}` is a row the program extracted for "
                f"block `{other}`" if other else
                f"line {line} of `{key}` is in a specification table "
                f"(`{table['heading']}`) that the program did not attribute to "
                f"block `{cand.get('block')}`; moving a value across blocks "
                f"needs the owner-approved attribution ({ATTRIBUTION_REL})")
        # A recognised verification column says how a target is checked; a
        # number in it is never a target, whoever proposes it.
        for row in table["payload"]["specs"]:
            if (row.get("source_line") == line
                    and quote in str(row.get("verification") or "")
                    and quote not in str(row.get("cell_raw")
                                         or row.get("target_raw") or "")):
                return None, ("the quote is in the verification column of the "
                              "block's specification table, which states how a "
                              "target is checked")
    read, reason = _v455_cited_quantity(text, quote)
    if not read:
        return None, reason
    bounds, unit = _numbers(read), read.get("unit")
    comparator = read.get("comparator") or ""
    number = cand.get("number")
    proposed = number if isinstance(number, list) else [number]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in proposed):
        return None, "`number` is not a number (or a [low, high] pair)"
    values = sorted(bounds.values())
    same_number = sorted(map(float, proposed)) == values or (
        len(values) == 2 and values[0] == -values[1]
        and [float(v) for v in proposed] == [values[1]])
    if not (same_number and (cand.get("unit") or None) == unit
            and str(cand.get("comparator") or "").strip() == comparator):
        return None, (
            f"the quote reads as {_stated(bounds, unit, comparator)}; the candidate "
            f"proposes number {number!r}, unit {cand.get('unit')!r}, "
            f"comparator {cand.get('comparator')!r}")
    canon = _arcs.normalize_spec_label(cand.get("name"), btype)
    if not canon:
        return None, f"name {cand.get('name')!r} binds no quantity in the consumer vocabulary"
    quoted = _arcs.normalize_spec_label(read.get("label"), btype)
    if quoted and quoted != canon:
        return None, f"the quote itself names `{read['label']}` ({quoted}), not `{canon}`"
    previous = next((s for s in specs if s.get("name") == canon), None)
    if previous is not None:
        held = _numbers(previous, ("target", "typ", "value", "min", "max"))
        whose = ("an earlier accepted candidate" if previous.get("origin") == "ai_candidate"
                 else "the program-extracted row")
        if previous.get("unit") == unit and all(held.get(k) == v for k, v in bounds.items()):
            return None, f"{whose} already binds `{canon}` to this value; nothing to add"
        return None, (f"contradicts {whose} `{canon}`: {_stated(held, previous.get('unit'))} "
                      f"against {_stated(bounds, unit, comparator)}")
    row = {"name": canon, **bounds, "unit": unit}
    if comparator:
        row["comparator"] = comparator
    if read.get("approx"):
        row["approx"] = True
    row.update({
        "source": "input_document", "origin": "ai_candidate",
        "proposed_name": cand.get("name"),
        "bound_via": "analog_real_corner_sweep.normalize_spec_label",
        "validated_by": PRODUCER,
        "citation": {"document": key, "path": str(source.relative_to(project)), "line": line,
                     "quote": quote}})
    return row, ""


def _block_specs(project, name, btype, amendment):
    """(specs, review) of one block: the rows Phase 1 attributed to it, the
    approved electrical-row attribution, then the cited candidates this
    program could verify. `review` is what the hand-off publishes: the
    `ambiguous` and `missing` lists and, when candidates were proposed, which
    were accepted and which rejected and why. Under an approved attribution
    the gate (`validate_attribution_output`) re-derives this whole list,
    candidates validated again, and refuses any difference."""
    specs = (_attributed_specs(project, name, btype, amendment) if amendment else
             [_spec_entry(canon, value, {})
              for canon, value in sorted(_bind_l5(project, name, btype).items())])
    spec, others = _l5_block_spec(project, name, btype)
    candidates, file = _spec_candidates(project)
    rejected = []
    for cand in candidates:
        if not isinstance(cand, dict) or not isinstance(cand.get("block"), str) \
                or cand["block"] != name:
            continue
        row, reason = _validate_candidate(project, cand, btype, spec, others, specs)
        if row:
            specs.append(row)
        else:
            rejected.append({"candidate": cand, "reason": reason})
    specs.sort(key=lambda s: str(s.get("name")))
    accepted = [s for s in specs if s.get("origin") == "ai_candidate"]
    settled = {(s["citation"]["line"], s["citation"]["quote"]) for s in accepted}
    review = {
        "unattached_tables": _unattached_tables(project),
        "ambiguous": [
            row for row in _ambiguous_rows(
                [r for r in spec.get("specs") or [] if isinstance(r, dict)],
                btype, spec.get("source"))
            if not any(line == row.get("source_line")
                       and quote in str(row.get("target_raw") or "")
                       for line, quote in settled)],
        "missing": _missing_quantities(btype, specs)}
    if file:
        review["candidates"] = {**file, "accepted": [s["name"] for s in accepted],
                                "rejected": rejected}
    return specs, review


def _chip_spec_body(project, amendment):
    return {"scope": "chip", "specs": _attributed_specs(project, None, None, amendment),
            "_provenance": {"producer": PRODUCER, "defaults_used": False, "fields_defaulted": [],
                            "electrical_row_attribution": _attribution_provenance(amendment)}}


def validate_attribution_output(project, body, name):
    """Recheck current approval and emitted values at the gate/metric boundary."""
    amendment = approved_electrical_attribution(project)
    if not isinstance(body, dict):
        if amendment:
            raise AttributionRefusal("A1_ATTRIBUTION_UNBOUND", "spec is not an object")
        return None
    provenance = body.get("_provenance", {})
    retained = provenance.get("electrical_row_attribution") if isinstance(provenance, dict) else None
    if amendment is None:
        if retained is not None:
            raise AttributionRefusal("A1_ATTRIBUTION_STALE", "retained amendment is now absent")
        return None
    if retained != _attribution_provenance(amendment):
        raise AttributionRefusal("A1_ATTRIBUTION_UNBOUND", "spec does not bind the current approved amendment")
    entries, _ = block_entries(project)
    btype = next((_canonical_type(e.get("type") or e.get("block_type")) for e in entries
                  if (e.get("name") or e.get("block") or e.get("type")) == name), None)
    # The whole emitted list against the whole re-derived one: the attributed
    # rows plus the cited candidates this program validates again now, so a
    # forged or stale `ai_candidate` row refuses like any other changed row.
    if body.get("specs") != _block_specs(project, name, btype, amendment)[0]:
        raise AttributionRefusal("A1_ATTRIBUTION_OUTPUT_CHANGED", "attributed specification values differ")
    if any(row["scope"] == "chip" for row in amendment["rows"]):
        if _read_json(Path(project) / CHIP_SPECS_REL) != _chip_spec_body(project, amendment):
            raise AttributionRefusal("A1_ATTRIBUTION_OUTPUT_CHANGED", "chip spec set missing/changed")
    return amendment


# ── inputs ────────────────────────────────────────────────────────────────
def _sha256(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _read_json(path: Path) -> Optional[Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def block_entries(project: Path) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Full per-block ENTRIES (not just names) plus the relative path they came
    from. `_analog_a_check_common.load_block_list` flattens to names; A1 needs
    the `type` / `evidence` / `low_confidence` fields the list carries."""
    for rel in (f"{_CANONICAL_ANALOG}/analog_block_list.json",
                f"{_DECLARED_ANALOG}/analog_block_list.json"):
        data = _read_json(project / rel)
        if data is None:
            continue
        blocks = data.get("blocks") if isinstance(data, dict) else data
        if isinstance(blocks, list):
            return ([b for b in blocks if isinstance(b, dict)], rel)
    data = _read_json(project / _L5_REL)
    if isinstance(data, dict):
        blocks = data.get("analog_blocks")
        if isinstance(blocks, list):
            return ([b for b in blocks if isinstance(b, dict)], _L5_REL)
    return ([], None)


def _canonical_type(btype: Optional[str]) -> str:
    """Block-type spelling the downstream consumers deck. Falls back to the
    raw lowercased token when `analog_real_corner_sweep` is unavailable."""
    try:
        import analog_real_corner_sweep as _arcs
        return _arcs.canonical_block_type(btype)
    except Exception:
        return str(btype or "").strip().lower()


def _bind_l5(project: Path, name: str, btype: str) -> Dict[str, Any]:
    """The consumer's own binder. Returns {} when nothing binds — never a
    default. Any import failure is reported as an unusable input rather than
    silently degrading to a second, drifting copy of the vocabulary."""
    import analog_real_corner_sweep as _arcs
    return _arcs.l5_block_specs(project, name, btype) or {}


# ── artefact bodies ───────────────────────────────────────────────────────
def _spec_entry(canon: str, bound: Dict[str, Any],
                entry: Dict[str, Any]) -> Dict[str, Any]:
    """One `specs[]` element in the layout `analog_a1_spec_extract_check`
    accepts: a `name` plus one of min/typ/max/value/target."""
    raw = bound.get("raw") if isinstance(bound.get("raw"), dict) else {}
    out: Dict[str, Any] = {
        "name": canon,
        bound.get("bound") or "target": bound.get("value"),
        "unit": bound.get("unit"),
        "source": "L5",
        "source_field": f"analog_blocks[].spec.specs[].{bound.get('bound')}",
        "l5_name": raw.get("name"),
        "bound_via": "analog_real_corner_sweep.normalize_spec_label",
    }
    # Carry the sentence Phase 1 attributed the number to, when it has one.
    # `comparator` is the bound exactly as the document wrote it;
    # `verification` is how the document says the row is checked. Both text.
    for k in ("evidence_text", "label", "attribution", "measurement",
              "comparator", "verification"):
        if raw.get(k) is not None:
            out[k] = raw.get(k)
    # A row the document declares an applied condition keeps that role (and
    # the note that declares it), so no consumer grades it as a measurement.
    from ams_analysis_select import declared_applied_condition, APPLIED_CONDITION_ROLE
    if declared_applied_condition(raw):
        out["role"] = APPLIED_CONDITION_ROLE
        out["note"] = raw.get("note")
    # Where the row came from, for a row read out of a document table: the
    # name the document used, the table row a clause was lifted from, the
    # line, the cell as written and the remark after the value. Nested, so
    # every number directly in a spec row stays a spec value (downstream
    # readers scan a row's numbers by unit).
    if raw.get("source_line") is not None:
        out["l5_trace"] = {k: raw[k] for k in (
            "name_raw", "parent", "source_line", "target_raw", "cell_raw",
            "qualifier") if raw.get(k) is not None}
    # A range, when Phase 1 recorded one, is spec content — not a default.
    for k in ("min", "max"):
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) \
                and k not in out:
            out[k] = float(v)
    return out


def _staged_interface_ports(project: Path, name: str,
                            btype: str) -> Optional[List[Any]]:
    """Port list for this block from a DESIGN-STAGED interface declaration.

    MEASURED, and it is why this exists: `spec.json:interface.pins[]` is the
    "golden source" `analog_hardmacro_pinname_consistency_check` names in its
    own docstring — and NOTHING emitted it. The L5 block record carries the
    block's PERFORMANCE and no pins, so `_interface` below correctly declined
    to invent one, the gate self-skipped, and two producers derived the
    interface independently: the Phase-2 RTL blackbox from the doc prose, the
    A2 topology emitter from its topology library. They disagreed about every
    block, and the disagreement first surfaced at PnR as OpenROAD `STA-0201
    port not found` — after A8 had cleared ORD-2013 and not before.

    So the missing link is not a guess, it is a DECLARATION: when the design
    stages one (any SPICE `.subckt <block> …` under `input/`, which Phase 1
    already ingests into `L9.submodules`), its ports are this block's declared
    interface. Read, never derived — a design that stages nothing still gets
    no `interface` key and the gate still self-skips, exactly as before.
    """
    l9 = _read_json(project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json")
    subs = (l9 or {}).get("submodules")
    if not isinstance(subs, list):
        return None
    # A block can appear in `submodules` more than once — an entry
    # contributed by the multiplicity pass carries the NAME and no ports, and
    # the staged declaration carries the ports. Take the first entry that
    # actually declares a port list, never the first entry by name (measured:
    # one block resolved to a port-less multiplicity record and lost its
    # declaration while its sibling, which had no such record, resolved fine).
    for sc in subs:
        if not isinstance(sc, dict):
            continue
        nm = str(sc.get("name") or "")
        if nm.lower() not in (str(name).lower(), str(btype).lower()):
            continue
        ports = sc.get("ports_normalized") or sc.get("ports")
        if isinstance(ports, list) and ports:
            out = []
            for p in ports:
                if isinstance(p, str) and p:
                    out.append(p)
                elif isinstance(p, dict) and p.get("name"):
                    pin = _interface({'pins': [p]})['pins'][0]
                    out.append(pin if len(pin) > 1 else str(p["name"]))
            if out:
                return out
    return None


def _interface(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """`interface.pins[]` ONLY when the block list actually names pins.
    `analog_hardmacro_pinname_consistency_check` self-skips when the key is
    absent and hard-compares when it is present, so inventing a pin list would
    manufacture a mismatch out of nothing."""
    pins = entry.get("pins") or entry.get("ports")
    if not isinstance(pins, list) or not pins:
        return None
    out = []
    for p in pins:
        if isinstance(p, dict) and p.get("name"):
            out.append({k: v for k, v in p.items() if k in
                        ("name", "direction", "type", "voltage_domain", "description")})
        elif isinstance(p, str) and p:
            out.append({"name": p})
    return {"pins": out} if out else None


def _unattributed_row_count(project: Path) -> int:
    """How many electrical rows exist that carry NO block key. These are the
    rows the deterministic track refuses to bind — and their COUNT is what
    tells a reader whether the emitted spec is the whole story for this block
    or only the attributed part of it."""
    n = 0
    for rel, key in ((_L5_REL, "electrical_specs"),
                     ("phase1/generated_docs/L1_DATASHEET.json",
                      "electrical_specs")):
        d = _read_json(project / rel)
        if isinstance(d, dict) and isinstance(d.get(key), list):
            n += len(d[key])
    amendment = approved_electrical_attribution(project)
    return n - len(amendment["rows"]) if amendment else n


def _unattached_tables(project: Path) -> List[Dict[str, Any]]:
    """The block-specification tables Phase 1 recognised and attached to no
    block, with its reason (L5 `unattached_block_spec_tables`)."""
    l5 = _read_json(Path(project) / _L5_REL)
    rows = l5.get("unattached_block_spec_tables") if isinstance(l5, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _candidate_handoff(review: Dict[str, Any]) -> Dict[str, Any]:
    """What the skill is handed, and how it answers: the clauses the program
    could not determine, the quantities it expected and did not find, the
    tables it recognised and attached to no block, and the file cited
    candidates go to."""
    return {"ambiguous": review.get("ambiguous", []),
            "missing": review.get("missing", []),
            "unattached_tables": review.get("unattached_tables", []),
            "unattached_tables_note": (
                "specification tables Phase 1 recognised and attributed to no "
                "block, with its reason; a value on one of their lines is not "
                f"accepted as a candidate — it needs {ATTRIBUTION_REL} or a "
                "heading in the document that names the block"),
            "missing_basis": ("what analog_a2_topology_emit requires bound for this "
                              "block type; an empty list means that step expects "
                              "nothing more, not that the spec is complete"),
            "candidate_file": CANDIDATES_REL,
            "candidate_needs": CANDIDATE_NEEDS,
            "candidates_validated_by": PRODUCER}


def _provenance(project: Path, entry: Dict[str, Any], btype: str,
                bound_fields: List[str], match: str,
                review: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    l5 = project / _L5_REL
    unattributed = _unattributed_row_count(project)
    review = review or {}
    handoff = None
    if not unattributed and (review.get("ambiguous") or review.get("missing")
                             or review.get("unattached_tables")):
        handoff = {
            "track": "skill",
            "skill": SKILL,
            "reason": (
                f"{len(review.get('ambiguous', []))} clause(s) of this block's "
                f"specification were recognised without a bound value and "
                f"{len(review.get('missing', []))} quantity(ies) the next steps "
                f"read are not stated, and "
                f"{len(review.get('unattached_tables', []))} specification "
                f"table(s) of the documents are attributed to no block; a cited "
                f"candidate can settle a clause or a missing quantity, and this "
                f"producer validates each one before using it."),
            "scope": "additional_specs_for_this_block",
        }
    if unattributed:
        # A PARTIAL bind is still a handoff. The emitted artefact has to say
        # so, or a consumer reads a spec.json carrying one field as this
        # block's complete spec.
        handoff = {
            "track": "skill",
            "skill": SKILL,
            "reason": (
                f"{unattributed} electrical row(s) exist in the Phase-1 "
                f"documents with NO block attribution. Deciding which of "
                f"them belongs to this block is judgment (the skill's "
                f"KEEP-JUDGMENT boundary); the deterministic track bound "
                f"only the rows Phase 1 had already attributed."),
            "scope": "additional_specs_for_this_block",
        }
    if handoff:
        handoff.update(_candidate_handoff(review))
    provenance = {
        "schema": PROVENANCE_SCHEMA,
        "producer": PRODUCER,
        "produced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "input": {
            "path": _L5_REL,
            "sha256": _sha256(l5),
            "block_matched_by": match,
            "block_list_declares_low_confidence":
                bool(entry.get("low_confidence")),
            "evidence": entry.get("evidence"),
        },
        "binding_vocabulary":
            "analog_real_corner_sweep.normalize_spec_label",
        "fields_bound": sorted(bound_fields),
        # Present and empty BY CONSTRUCTION. This producer has no per-type
        # default table; a reader must never have to infer that from silence.
        "fields_defaulted": [],
        "defaults_used": False,
        "unattributed_electrical_rows_not_bound": unattributed,
        "ai_handoff": handoff,
        "limits": (
            "binds ONLY the structured per-block spec Phase 1 already "
            "attributed to this block. The un-attributed electrical tables "
            "(L5.electrical_specs / L1_DATASHEET.electrical_specs) carry no "
            "block key; binding a row of those to a block is judgment and is "
            "left to skill `analog-spec-extract`."),
    }
    amendment = approved_electrical_attribution(project)
    if amendment:
        provenance["electrical_row_attribution"] = _attribution_provenance(amendment)
        provenance["limits"] += " Approved source-bound electrical-row attribution is also consumed."
    if review.get("candidates"):
        provenance["ai_candidates"] = review["candidates"]
        provenance["limits"] += (" Cited candidates are used only after this producer "
                                 "verified quote, number, unit and name.")
    return provenance


def _gap_body(project: Path, entry: Dict[str, Any], name: str, btype: str,
              seen: List[str],
              review: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    review = review or {}
    return {
        "block": name,
        "block_type": btype,
        "_provenance": {

            "schema": PROVENANCE_SCHEMA,
            "producer": PRODUCER,
            "produced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "input": {"path": _L5_REL, "sha256": _sha256(project / _L5_REL)},
            "fields_bound": [],
            "fields_defaulted": [],
            "defaults_used": False,
        },
        "status": "NO_SPEC_IN_DOCS",
        "spec_json_written": False,
        "reason": (
            "no numerically-bounded spec is attributed to this block in the "
            "Phase-1 structured extraction, so this producer emitted NOTHING "
            "for it. An empty or default-filled spec.json would be read by "
            "every downstream consumer as an extraction that happened."),
        "evidence": entry.get("evidence"),
        "evidence_paragraph": entry.get("evidence_paragraph"),
        "low_confidence": bool(entry.get("low_confidence")),
        "l5_spec_field_present": entry.get("spec") is not None,
        "spec_names_seen_but_unbindable": seen,
        "ai_handoff": {
            "track": "skill",
            "skill": SKILL,
            "required_output": f"{_CANONICAL_ANALOG}/{name}/spec.json",
            "reason": (
                "binding an un-attributed electrical row to this block is "
                "judgment (see the skill's KEEP-JUDGMENT section); the "
                "deterministic track cannot decide it and must not guess."),
            **_candidate_handoff(review),
        },
        **({"ai_candidates": review["candidates"]}
           if review.get("candidates") else {}),
    }


def _current_input_conditions(project: Path, entry: Dict[str, Any]) -> list:
    """Conditions belong to the current named L5 block, never a type match.

    A sparse block list is a selector. A list carrying conditions is also a
    consistency assertion and must agree before any output is written.
    """
    name = entry.get("name") or entry.get("block") or entry.get("type")
    l5 = _read_json(project / _L5_REL) or {}
    matches = [b for b in l5.get("analog_blocks", [])
               if isinstance(b, dict) and b.get("name") == name]
    if len(matches) > 1:
        raise AttributionRefusal("A1_INPUT_CONDITIONS_AMBIGUOUS_BLOCK", str(name))
    current_spec = (matches[0].get("spec") or {}) if matches else {}
    current = current_spec.get("input_conditions", []) if isinstance(current_spec, dict) else []
    selected_spec = entry.get("spec")
    if (isinstance(selected_spec, dict) and "input_conditions" in selected_spec
            and selected_spec["input_conditions"] != current):
        raise AttributionRefusal("A1_INPUT_CONDITIONS_BLOCK_LIST_MISMATCH",
                                 f"{name}: block list disagrees with current named L5 block")
    return current


# ── per-block driver ──────────────────────────────────────────────────────
def emit_for_block(project: Path, entry: Dict[str, Any]) -> Dict[str, Any]:
    """Emit spec.json OR spec_gap.json for one block. Returns a record."""
    name = entry.get("name") or entry.get("block") or entry.get("type")
    btype = _canonical_type(entry.get("type") or entry.get("block_type"))
    bdir = project / _CANONICAL_ANALOG / str(name)
    spec_path = bdir / "spec.json"
    rec: Dict[str, Any] = {"block": name, "block_type": btype}
    amendment = approved_electrical_attribution(project)
    input_conditions = _current_input_conditions(project, entry)

    existing = _read_json(spec_path) if spec_path.is_file() else None
    if isinstance(existing, dict):
        prod = (existing.get("_provenance") or {}).get("producer") \
            if isinstance(existing.get("_provenance"), dict) else None
        if prod != PRODUCER:
            # Someone else's artefact — the AI track's, or a human's. A
            # producer that silently overwrote it would destroy the very
            # judgment it is supposed to defer to.
            rec.update(action="kept_preexisting", emitted=False,
                       spec_path=str(spec_path.relative_to(project)))
            return rec

    specs, review = _block_specs(project, str(name), btype, amendment)
    if review.get("candidates"):
        rec["candidates"] = review["candidates"]
    if not specs:
        seen = []
        raw_spec = entry.get("spec")
        if isinstance(raw_spec, dict) and isinstance(raw_spec.get("specs"),
                                                     list):
            seen = [str(s.get("name")) for s in raw_spec["specs"]
                    if isinstance(s, dict) and s.get("name")]
        bdir.mkdir(parents=True, exist_ok=True)
        gap = _gap_body(project, entry, str(name), btype, seen, review)
        if input_conditions:
            gap["input_conditions"] = input_conditions
        (bdir / "spec_gap.json").write_text(
            json.dumps(gap, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        # An earlier run of THIS producer may have written a spec.json that
        # the inputs no longer support. Leaving it would make a stale artefact
        # outlive its evidence.
        if spec_path.is_file() and isinstance(existing, dict) and \
                (existing.get("_provenance") or {}).get("producer") == PRODUCER:
            spec_path.unlink()
            rec["stale_spec_removed"] = True
        rec.update(action="gap", emitted=False,
                   gap_path=str((bdir / "spec_gap.json").relative_to(project)),
                   status="NO_SPEC_IN_DOCS")
        return rec

    # Which way the block was matched inside l5_block_specs (name first,
    # then type) — reported so a type-matched bind is never mistaken for a
    # per-block attribution.
    l5 = _read_json(project / _L5_REL) or {}
    names = {b.get("name") for b in (l5.get("analog_blocks") or [])
             if isinstance(b, dict)}
    match = "name" if name in names else "type"

    body: Dict[str, Any] = {
        "block": name,
        "block_type": btype,
        "specs": specs,
        "extraction_strategy": (
            ("l5_structured_bind_with_approved_attribution" if amendment
             else "l5_structured_bind")
            + ("_and_validated_candidates"
               if (review.get("candidates") or {}).get("accepted") else "")),
        "low_confidence": bool(entry.get("low_confidence")),
        "_provenance": _provenance(project, entry, btype,
                                   [s["name"] for s in specs], match, review),
    }
    # Boundary conditions retain their source identity and are not output targets.
    if input_conditions:
        body["input_conditions"] = input_conditions
    iface = _interface(entry)
    if not iface:
        staged = _staged_interface_ports(project, name, btype)
        if staged:
            iface = _interface({'pins': staged})
            iface['source'] = "design-staged interface declaration (L9.submodules)"
    if iface:
        body["interface"] = iface
    bdir.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n",
                         encoding="utf-8")
    gap_path = bdir / "spec_gap.json"
    if gap_path.is_file():
        gap_path.unlink()          # the gap is resolved; do not leave both
    rec.update(action="emitted", emitted=True,
               spec_path=str(spec_path.relative_to(project)),
               fields=[s["name"] for s in specs],
               ai_handoff=body["_provenance"]["ai_handoff"] is not None)
    return rec


def run(project: Path, only: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    entries, src = block_entries(project)
    if not entries:
        return 1, {
            "producer": PRODUCER, "verdict": "NO_INPUT",
            "reason": ("no analog_block_list.json under "
                       f"{_CANONICAL_ANALOG}/ or {_DECLARED_ANALOG}/ and no "
                       f"analog_blocks[] in {_L5_REL}"),
            "records": [],
        }
    declared = {e.get("name") or e.get("block") or e.get("type") for e in entries}
    if only:
        entries = [e for e in entries
                   if (e.get("name") or e.get("block") or e.get("type"))
                   == only]
        if not entries:
            return 1, {"producer": PRODUCER, "verdict": "NO_SUCH_BLOCK",
                       "reason": f"block `{only}` is not declared in {src}",
                       "records": []}
    try:
        for entry in entries:
            _current_input_conditions(project, entry)
        amendment = approved_electrical_attribution(project)
        if amendment:
            # Validate all selected merges before writing any block/chip output.
            for e in entries:
                _attributed_specs(project, str(e.get("name") or e.get("block") or e.get("type")),
                                  _canonical_type(e.get("type") or e.get("block_type")), amendment)
        # Deterministic, atomic bytes: native A01 may run one producer per block.
        chip = project / CHIP_SPECS_REL
        old_chip = _read_json(chip) if chip.is_file() else None
        owned_chip = (isinstance(old_chip, dict) and isinstance(old_chip.get("_provenance"), dict)
                      and old_chip["_provenance"].get("producer") == PRODUCER)
        if amendment and any(row["scope"] == "chip" for row in amendment["rows"]):
            if chip.exists() and not owned_chip:
                raise AttributionRefusal("A1_ATTRIBUTION_OUTPUT_OWNERSHIP", "retaining author-owned chip spec set")
            from _atomic_artefact import write_json
            write_json(chip, _chip_spec_body(project, amendment))
        elif owned_chip:
            chip.unlink()
        records = [emit_for_block(project, e) for e in entries]
    except AttributionRefusal as exc:
        return 1, {"producer": PRODUCER, "verdict": "ATTRIBUTION_REFUSED",
                   "reason": str(exc), "records": []}
    except ImportError as exc:
        return 1, {"producer": PRODUCER, "verdict": "NO_BINDER",
                   "reason": (f"the consumer's spec vocabulary is "
                              f"unavailable ({exc}); refusing to bind with a "
                              f"second, drifting copy of it"),
                   "records": []}
    emitted = [r for r in records if r.get("emitted")]
    kept = [r for r in records if r.get("action") == "kept_preexisting"]
    gaps = [r for r in records if r.get("action") == "gap"]
    report = {
        "producer": PRODUCER,
        "block_list_source": src,
        "verdict": "EMITTED" if (emitted or kept) else "ALL_GAP",
        "blocks_total": len(records),
        "blocks_emitted": len(emitted),
        "blocks_kept_preexisting": len(kept),
        "blocks_gap": len(gaps),
        # every block whose artefact carries a hand-off: the gaps, and the
        # emitted specs that still list something for the skill
        "ai_handoff_blocks": [r["block"] for r in records
                              if r.get("action") == "gap" or r.get("ai_handoff")],
        "records": records,
    }
    report["suggested_skill"] = SKILL if report["ai_handoff_blocks"] else None
    candidates, file = _spec_candidates(project)
    if file:
        # Every candidate ends in exactly one list, so none can vanish: used
        # or rejected in its block's record, not evaluated because the block's
        # spec.json is another producer's, or naming no declared block.
        kept_names = {r["block"] for r in kept}

        def block_of(c):
            return c.get("block") if isinstance(c, dict) \
                and isinstance(c.get("block"), str) else None
        report["ai_candidates"] = {
            **file,
            "accepted": sum(len(r.get("candidates", {}).get("accepted", []))
                            for r in records),
            "rejected": sum(len(r.get("candidates", {}).get("rejected", []))
                            for r in records),
            "not_evaluated": [
                {"candidate": c, "reason": (
                    f"spec.json of block `{block_of(c)}` was written by another "
                    "producer; this producer keeps it untouched and adds "
                    "nothing to it")}
                for c in candidates if block_of(c) in kept_names],
            "for_no_declared_block": [
                c for c in candidates if block_of(c) not in declared]}
    return (0 if (emitted or kept) else 2), report


def main(argv: Optional[List[str]] = None) -> int:
    # A usage error exits `_pc.EX_USAGE`, never the honest-gap tier — see
    # `_analog_producer_common` for the measurement that forced the split.
    ap = _pc.ProducerArgumentParser(prog=PRODUCER, description=__doc__,
                                    formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", type=Path)
    ap.add_argument("--block", default=None)
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)
    project = args.project.resolve()
    if not project.is_dir():
        print(f"error: not a directory: {project}", file=sys.stderr)
        return 1
    rc, report = run(project, args.block)
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                       encoding="utf-8")
    if rc == 0:
        print(f"{PRODUCER}: {report['blocks_emitted']} spec.json emitted, "
              f"{report['blocks_gap']} honest gap(s) "
              f"(hand off to `{SKILL}`)")
        if report.get("ai_candidates"):
            cand = report["ai_candidates"]
            print(f"{PRODUCER}: cited candidates in {cand['path']}: "
                  f"{cand['accepted']} accepted, {cand['rejected']} rejected, "
                  f"{len(cand['not_evaluated'])} not evaluated, "
                  f"{len(cand['for_no_declared_block'])} for no declared block"
                  + (f" — FILE NOT READ: {cand['unreadable']}"
                     if cand.get("unreadable") else ""))
    elif rc == _pc.RC_HONEST_GAP:
        print(_pc.honest_gap_line(
            PRODUCER,
            f"NO block bound a spec — {report['blocks_gap']} spec_gap.json "
            f"written, no spec.json; invoke skill `{SKILL}`"),
            file=sys.stderr)
    else:
        print(f"{PRODUCER}: {report.get('verdict')} — "
              f"{report.get('reason')}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
