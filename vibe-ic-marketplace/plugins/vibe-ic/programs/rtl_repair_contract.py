#!/usr/bin/env python3
"""Source-bound contracts for bounded RTL repair.

The contracts in this module are deliberately narrow.  The preservation
contract proves that a declared executable fragment from the supplied source is
still present, or that its complete source span is inside an AI-authorized edit
region.  The elaboration contract runs each *declared* public configuration
through the native standalone compiler and records the exact invocation.  The
structural contract replays a declared, source-bound Yosys RTLIL observation;
it never treats functional equivalence or an author's assertion as structure.

None of these contracts infers an author's intent, treats a filename as evidence, or
claims semantic equivalence.  A malformed/incomplete declaration is a refusal;
an executable candidate that the native compiler rejects is a measured FAIL.
"""
from __future__ import annotations

import vibeic_temp as _vtmp

import hashlib
import json
import math
import re
import shutil
import shlex
import secrets
import subprocess
import _progress_run as _pr  # no clock on tool work (vibe-ic#2051)
import vibeic_temp as tempfile
import os
import stat
from collections import deque
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


SCHEMA_PRESERVATION = "vibeic.rtl_preservation_declaration.v1"
SCHEMA_MATRIX = "vibeic.public_elaboration_matrix.v1"
SCHEMA_STRUCTURAL = "vibeic.native_structural_contract.v1"
SCHEMA_PROMPT_STRUCTURAL = "vibeic.prompt_structural_contract.v1"
SCHEMA_PROMPT_COMPLETION = "vibeic.prompt_structural_completion.v1"
SCHEMA_HEADER_COMPLETION = "vibeic.prompt_header_completion.v1"
STRUCTURAL_ABSTRACTION = "RTLIL_AFTER_PROC_OPT"
SOURCE_PROCESS_ABSTRACTION = "HDL_SOURCE_CST"
_PROCESS_KINDS = {
    "AlwaysBlock": "always", "AlwaysCombBlock": "always_comb",
    "AlwaysFFBlock": "always_ff", "AlwaysLatchBlock": "always_latch",
    "InitialBlock": "initial", "FinalBlock": "final",
}

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_.$'()+*/%\-\s]+$")
_LINE_COMMENT = re.compile(r"//[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"')


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _safe_path(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value or value.startswith("/"):
        return None
    p = Path(value)
    if ".." in p.parts or "\\" in value or p.as_posix() != value:
        return None
    return value


def _strip_comments(text: str) -> str:
    return _BLOCK_COMMENT.sub(" ", _LINE_COMMENT.sub(" ", text or ""))


def _normalise_fragment(text: str) -> str:
    """Whitespace/comment-insensitive executable text; strings stay atomic."""
    clean = _strip_comments(text)
    return re.sub(r"\s+", " ", clean).strip()


# Verilog and SystemVerilog use double quotes for strings. Apostrophes
# introduce based/unbased numbers, casts and assignment patterns; they never
# delimit a single-quoted string. Scan comments and strings together so a
# comment marker in an actual string cannot swallow executable text.
_RTL_TOKEN = re.compile(
    r'(?P<comment>//[^\n]*|/\*.*?\*/)|'
    r'(?P<string>"(?:[^"\\\n]|\\.)*")|'
    r"(?P<based>(?:[0-9][0-9_]*[ \t]*)?'[sS]?[bBoOdDhH][ \t]*[0-9a-fA-F_xXzZ?]+)|"
    r"(?P<unbased>'[01xXzZ])|"
    r"(?P<escaped>\\[^\s]+)|"
    r"(?P<token>[A-Za-z_][A-Za-z0-9_$]*|\d+(?:\.\d+)?|[^\s])",
    re.S,
)


def _normalised_tokens(text: str) -> List[str]:
    tokens = []
    for match in _RTL_TOKEN.finditer(text or ""):
        if match.lastgroup == "comment":
            continue
        token = match.group()
        if match.lastgroup == "based":
            # Spaces permitted between size/base/value do not change the
            # literal; never normalize the contents of a string.
            token = re.sub(r"[ \t]+", "", token)
        tokens.append(token)
    return tokens


def _looks_incomplete(text: str) -> bool:
    clean = _strip_comments(text)
    modules = len(re.findall(r"\bmodule\b", clean))
    endmodules = len(re.findall(r"\bendmodule\b", clean))
    return modules > 0 and modules != endmodules


def _source_rows(declaration: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw = declaration.get("sources")
    if raw is None:
        raw = declaration.get("source_files")
    rows: List[Dict[str, Any]] = []
    if isinstance(raw, Mapping):
        for path, row in raw.items():
            if isinstance(row, Mapping):
                rows.append({"path": path, **dict(row)})
            elif isinstance(row, str):
                rows.append({"path": path, "source_sha256": row})
    elif isinstance(raw, list):
        rows = [dict(row) for row in raw if isinstance(row, Mapping)]
    return rows


def _hash_field(row: Mapping[str, Any]) -> Optional[str]:
    for key in ("source_sha256", "sha256", "original_sha256"):
        value = row.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value):
            return value
    return None


def _regions(row: Mapping[str, Any], text: str) -> Tuple[List[Tuple[int, int]], List[str]]:
    raw = row.get("authorized_edit_regions")
    if raw is None:
        raw = row.get("authorized_regions")
    errors: List[str] = []
    if raw is None:
        return [], ["authorized_edit_regions is missing"]
    if not isinstance(raw, list):
        return [], ["authorized_edit_regions must be a list"]
    lines = text.splitlines(keepends=True)
    starts = []
    cursor = 0
    for line in lines:
        starts.append(cursor)
        cursor += len(line)
    starts.append(cursor)
    out: List[Tuple[int, int]] = []
    for index, region in enumerate(raw):
        if not isinstance(region, Mapping):
            errors.append(f"authorized region {index} is not an object")
            continue
        if isinstance(region.get("start"), int) and isinstance(region.get("end"), int):
            start, end = int(region["start"]), int(region["end"])
        elif isinstance(region.get("start_line"), int) and isinstance(region.get("end_line"), int):
            start_line, end_line = int(region["start_line"]), int(region["end_line"])
            if start_line < 1 or end_line < start_line or end_line >= len(starts):
                errors.append(f"authorized region {index} has invalid line bounds")
                continue
            start, end = starts[start_line - 1], starts[end_line]
        else:
            errors.append(f"authorized region {index} needs start/end or start_line/end_line")
            continue
        if start < 0 or end < start or end > len(text):
            errors.append(f"authorized region {index} is outside the original source")
            continue
        out.append((start, end))
    return out, errors


def _raw_fragment_span(text: str, quote: str, hint: Optional[Mapping[str, Any]] = None) -> Optional[Tuple[int, int]]:
    exact = [m.span() for m in re.finditer(re.escape(quote), text)]
    if len(exact) == 1:
        return exact[0]
    return None


def _fragment_match(candidate: str, quote: str, renames: Mapping[str, Any]) -> bool:
    wanted = _normalised_tokens(quote)
    if not wanted:
        return False
    mapping = {str(k): str(v) for k, v in renames.items()}
    wanted = [mapping.get(token, token) for token in wanted]
    got = _normalised_tokens(candidate)
    if len(wanted) > len(got):
        return False
    for i in range(len(got) - len(wanted) + 1):
        if got[i:i + len(wanted)] == wanted:
            return True
    return False


def _inside_any(span: Tuple[int, int], regions: Iterable[Tuple[int, int]]) -> bool:
    return any(start <= span[0] and span[1] <= end for start, end in regions)


def _preserved_after_authorized_edits(
    source: str, candidate: str, span: Tuple[int, int],
    regions: Sequence[Tuple[int, int]],
) -> bool:
    """Prove a shifted fragment using all unchanged source intervals as anchors.

    This is deliberately stricter than a text search. Every token outside the
    declared edit regions must be retained in order, with anchored prefix and
    suffix. Reject ambiguous placements and new duplicate fragments. Token
    boundaries must survive splitting the source at the authorized bounds.
    """
    if not regions:
        return False
    merged: List[Tuple[int, int]] = []
    for a, b in sorted(regions):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    pieces = []
    cursor = 0
    for a, b in merged:
        pieces.append((cursor, a, False))
        pieces.append((a, b, True))
        cursor = b
    pieces.append((cursor, len(source), False))
    tokenized = [(a, b, edit, _normalised_tokens(source[a:b]))
                 for a, b, edit in pieces]
    if [t for _, _, _, chunk in tokenized for t in chunk] != _normalised_tokens(source):
        return False
    anchors = [(a, b, chunk) for a, b, edit, chunk in tokenized if not edit and chunk]
    selected = next((i for i, (a, b, _) in enumerate(anchors)
                     if a <= span[0] and span[1] <= b), None)
    if selected is None:
        return False
    a, b, chunk = anchors[selected]
    prefix = _normalised_tokens(source[a:span[0]])
    wanted = _normalised_tokens(source[span[0]:span[1]])
    suffix = _normalised_tokens(source[span[1]:b])
    if not wanted or prefix + wanted + suffix != chunk:
        return False
    got = _normalised_tokens(candidate)
    # Find earliest and latest legal ordered placements. Their agreement
    # proves the selected anchor's position without guessing across repeats.
    def positions(reverse: bool) -> Optional[List[int]]:
        out = [0] * len(anchors)
        bound = len(got) if reverse else 0
        order = range(len(anchors)-1, -1, -1) if reverse else range(len(anchors))
        for i in order:
            start, end, tokens = anchors[i]
            n = len(tokens)
            lo, hi = (0, bound-n) if reverse else (bound, len(got)-n)
            if start == 0:
                lo, hi = max(lo, 0), min(hi, 0)
            if end == len(source):
                lo, hi = max(lo, len(got)-n), min(hi, len(got)-n)
            indices = range(hi, lo-1, -1) if reverse else range(lo, hi+1)
            match = next((j for j in indices if got[j:j+n] == tokens), None)
            if match is None:
                return None
            out[i] = match
            bound = match if reverse else match+n
        return out
    early, late = positions(False), positions(True)
    if early is None or late is None or early[selected] != late[selected]:
        return False
    # A region cannot be used to relocate a fragment or introduce a clone.
    original_tokens = _normalised_tokens(source)
    def count(tokens: List[str]) -> int:
        return sum(tokens[i:i+len(wanted)] == wanted
                   for i in range(len(tokens)-len(wanted)+1))
    return count(original_tokens) == count(got) == 1


def validate_preservation_declaration(
    original: Mapping[str, str],
    emitted: Mapping[str, str],
    declaration: Any,
    *,
    require: bool = True,
) -> Dict[str, Any]:
    """Validate a source-bound preserved-fragment declaration.

    ``original`` and ``emitted`` are the fresh bytes used by the consumer.  The
    old ``check_sets`` presence detector remains independent and is not widened
    by this function.
    """
    report: Dict[str, Any] = {"schema": SCHEMA_PRESERVATION, "verdict": "PASS",
                              "findings": [], "sources": []}
    def refuse(message: str, code: str = "DECLARATION_REFUSED") -> None:
        report["verdict"] = "REFUSED"
        report["findings"].append({"code": code, "message": message})

    if declaration is None:
        if require:
            refuse("validate_preservation_declaration.declaration argument is missing while require=True; no declaration fields read", "DECLARATION_MISSING")
        else:
            report["verdict"] = "NOT_MEASURED"
        return report
    if not isinstance(declaration, Mapping):
        refuse("preservation declaration must be a JSON object")
        return report
    if declaration.get("schema") != SCHEMA_PRESERVATION:
        refuse("unsupported or missing preservation declaration schema", "SCHEMA_UNSUPPORTED")
        return report
    rows = _source_rows(declaration)
    if not rows:
        refuse("preservation declaration has no source rows", "DECLARATION_INCOMPLETE")
        return report
    for index, row in enumerate(rows):
        path = _safe_path(row.get("path"))
        if path is None:
            refuse(f"source row {index} has an unsafe or missing path", "SOURCE_PATH_INVALID")
            continue
        source = original.get(path)
        if source is None:
            # A basename match is useful for a normal one-file repair while
            # still refusing an ambiguous source set.
            source = None
        if source is None:
            refuse(f"declared original source {path!r} is absent", "SOURCE_MISSING")
            continue
        expected = _hash_field(row)
        if expected is None:
            refuse(f"source {path!r} has no valid original source hash", "SOURCE_HASH_MISSING")
            continue
        actual = sha256_text(source)
        source_report: Dict[str, Any] = {"path": path, "source_sha256": actual,
                                         "fragments": []}
        report["sources"].append(source_report)
        if actual != expected:
            refuse(f"source {path!r} hash mismatch: declaration={expected}, fresh={actual}",
                   "SOURCE_HASH_MISMATCH")
            continue
        if _looks_incomplete(source):
            refuse(f"source {path!r} is incomplete; executable preservation is unsupported",
                   "SOURCE_INCOMPLETE")
            continue
        regions, region_errors = _regions(row, source)
        for error in region_errors:
            refuse(f"source {path!r}: {error}", "DECLARATION_INCOMPLETE")
        candidate = emitted.get(path)
        if candidate is None:
            candidate = None
        if candidate is None:
            refuse(f"candidate source {path!r} is absent", "CANDIDATE_MISSING")
            continue
        candidate_expected = row.get("candidate_sha256", declaration.get("candidate_sha256"))
        if not isinstance(candidate_expected, str) or not re.fullmatch(r"[0-9a-f]{64}", candidate_expected):
            refuse(f"source {path!r} lacks an immutable candidate hash", "CANDIDATE_HASH_MISSING")
        elif sha256_text(candidate) != candidate_expected:
            refuse(f"candidate source {path!r} is stale", "CANDIDATE_HASH_MISMATCH")
        fragments = row.get("preserved_executable_fragments")
        if fragments is None:
            fragments = row.get("preserved_fragments")
        if not isinstance(fragments, list) or not fragments:
            refuse(f"source {path!r} has no preserved executable fragments",
                   "DECLARATION_INCOMPLETE")
            continue
        spans_seen = set()
        for fidx, fragment in enumerate(fragments):
            if not isinstance(fragment, Mapping):
                refuse(f"source {path!r} fragment {fidx} is not an object", "FRAGMENT_UNSUPPORTED")
                continue
            kind = fragment.get("kind", "text")
            if kind not in ("text", "executable"):
                refuse(f"source {path!r} fragment {fidx} uses unsupported kind {kind!r}",
                       "FRAGMENT_UNSUPPORTED")
                continue
            quote = fragment.get("quote", fragment.get("text"))
            if not isinstance(quote, str) or not _normalise_fragment(quote):
                refuse(f"source {path!r} fragment {fidx} has no executable quote",
                       "FRAGMENT_UNSUPPORTED")
                continue
            if fragment.get("sha256") is not None and fragment.get("sha256") != sha256_text(quote):
                refuse(f"source {path!r} fragment {fidx} quote hash mismatch", "FRAGMENT_HASH_MISMATCH")
                continue
            span = _raw_fragment_span(source, quote, fragment)
            if span is None:
                refuse(f"source {path!r} fragment {fidx} is ambiguous or not present in the original",
                       "FRAGMENT_UNSUPPORTED")
                continue
            # An explicit line/character span must actually contain the quote;
            # this prevents a declaration from authorizing an unrelated region.
            bounded = source[span[0]:span[1]]
            if _normalise_fragment(quote) not in _normalise_fragment(bounded):
                refuse(f"source {path!r} fragment {fidx} span does not contain its quote",
                       "FRAGMENT_UNSUPPORTED")
                continue
            renames = fragment.get("rename_bindings", fragment.get("renames", {}))
            if renames is None:
                renames = {}
            if not isinstance(renames, Mapping):
                refuse(f"source {path!r} fragment {fidx} renames are not an object",
                       "FRAGMENT_UNSUPPORTED")
                continue
            if any(not _IDENT.fullmatch(str(k)) or not _IDENT.fullmatch(str(v))
                   for k, v in renames.items()):
                refuse(f"source {path!r} fragment {fidx} has non-identifier rename bindings", "RENAME_UNSAFE")
                continue
            if span in spans_seen:
                refuse(f"source {path!r} reuses a preserved source span", "FRAGMENT_DUPLICATE")
                continue
            spans_seen.add(span)
            # A preserved executable fragment must remain at its bound source
            # span.  Searching the whole candidate would accept moved or
            # duplicated logic and is not source-preservation evidence.
            candidate_span = candidate[span[0]:span[1]] if span[1] <= len(candidate) else ""
            found = _fragment_match(candidate_span, quote, renames)
            if not found:
                # Permit whitespace-only formatting and identifier renames,
                # while retaining the source token position.  This rejects a
                # moved fragment even when its text still occurs once.
                source_tokens = _normalised_tokens(source)
                candidate_tokens = _normalised_tokens(candidate)
                q_tokens = _normalised_tokens(quote)
                mapped = [str(renames.get(t, t)) for t in q_tokens]
                try:
                    source_at = next(i for i in range(len(source_tokens) - len(q_tokens) + 1)
                                     if source_tokens[i:i + len(q_tokens)] == q_tokens)
                    candidate_at = next(i for i in range(len(candidate_tokens) - len(mapped) + 1)
                                       if candidate_tokens[i:i + len(mapped)] == mapped)
                    found = source_at == candidate_at
                except StopIteration:
                    found = False
            if not found and not renames:
                found = _preserved_after_authorized_edits(source, candidate, span, regions)
            if found and candidate_span.count(quote) > 1:
                refuse(f"source {path!r} fragment {fidx} is duplicated", "FRAGMENT_DUPLICATE")
            if renames:
                vals = [str(v) for v in renames.values()]
                if len(vals) != len(set(vals)):
                    refuse(f"source {path!r} fragment {fidx} rename map is non-injective", "RENAME_NONINJECTIVE")
            status = "PRESERVED" if found else "REMOVED"
            row_out = {"id": fragment.get("id", fragment.get("name", str(fidx))),
                       "status": status, "source_span": [span[0], span[1]]}
            source_report["fragments"].append(row_out)
            if not found and not _inside_any(span, regions):
                report["verdict"] = "FAIL"
                report["findings"].append({
                    "code": "UNAUTHORIZED_FRAGMENT_REMOVAL",
                    "message": (f"candidate removed executable fragment {row_out['id']!r} "
                                f"from {path!r} outside an authorized edit region"),
                    "path": path,
                })
    if report["verdict"] == "PASS" and any(
            item.get("code", "").startswith("DECLARATION") or
            item.get("code", "").endswith("MISSING") or
            item.get("code", "").endswith("INVALID") or
            item.get("code", "").endswith("UNSUPPORTED") or
            item.get("code", "").endswith("MISMATCH")
            for item in report["findings"]):
        report["verdict"] = "REFUSED"
    return report


def _matrix_rows(declaration: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw = declaration.get("configurations", declaration.get("matrix"))
    if isinstance(raw, Mapping):
        return [{"name": key, **(dict(value) if isinstance(value, Mapping) else {})}
                for key, value in raw.items()]
    return [dict(row) for row in raw] if isinstance(raw, list) and all(isinstance(row, Mapping) for row in raw) else []


def _names(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: List[str] = []
        for item in value:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, Mapping) and isinstance(item.get("name"), str):
                out.append(item["name"])
        return out
    if isinstance(value, Mapping):
        return [str(k) for k in value]
    return []


def _macro_names(config: Mapping[str, Any]) -> List[str]:
    value = config.get("defines", config.get("macros", []))
    if isinstance(value, Mapping):
        return [str(k) for k in value]
    return _names(value)


def _macro_flags(config: Mapping[str, Any], bindings: Mapping[str, Any]) -> List[str]:
    value = config.get("defines", config.get("macros", []))
    if not isinstance(value, Mapping):
        return [f"-D{bindings.get(name, name)}" for name in _names(value)]
    flags = []
    for name, setting in value.items():
        bound = bindings.get(str(name), name)
        flags.append(f"-D{bound}" if setting in (None, True, "") else f"-D{bound}={setting}")
    return flags


def _parameter_values(config: Mapping[str, Any]) -> Dict[str, Any]:
    value = config.get("parameters", config.get("params", {}))
    if not isinstance(value, Mapping):
        return {}
    return {str(k): v for k, v in value.items()}


def _quote_rows(declaration: Mapping[str, Any]) -> List[Tuple[str, Mapping[str, Any]]]:
    raw = declaration.get("source_quotes", declaration.get("quotes", []))
    if isinstance(raw, str):
        return [(raw, {})]
    if not isinstance(raw, list):
        return []
    out: List[Tuple[str, Mapping[str, Any]]] = []
    for item in raw:
        if isinstance(item, str):
            out.append((item, {}))
        elif isinstance(item, Mapping) and isinstance(item.get("quote", item.get("text")), str):
            out.append((item.get("quote", item.get("text")), item))
    return out


def _quote_texts(declaration: Mapping[str, Any]) -> List[str]:
    return [text for text, _metadata in _quote_rows(declaration)]


def validate_matrix_declaration(
    declaration: Any,
    *,
    original_source: Optional[Any],
    candidate_source: str,
    candidate_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    report: Dict[str, Any] = {"schema": SCHEMA_MATRIX, "verdict": "PASS",
                              "configurations": [], "findings": []}
    def refuse(message: str, code: str = "MATRIX_REFUSED") -> None:
        report["verdict"] = "REFUSED"
        report["findings"].append({"code": code, "message": message})

    if not isinstance(declaration, Mapping) or declaration.get("schema") != SCHEMA_MATRIX:
        refuse("unsupported or missing public elaboration matrix schema", "SCHEMA_UNSUPPORTED")
        return report
    if original_source is None:
        refuse("source-bound matrix has no fresh original source bytes", "SOURCE_NOT_MEASURED")
        return report
    source_text = ("\n".join(original_source[key] for key in sorted(original_source))
                   if isinstance(original_source, Mapping) else original_source)
    if isinstance(declaration.get("source_path"), str) and isinstance(original_source, Mapping):
        if declaration["source_path"] not in original_source:
            refuse("declared source_path is absent from the bound source map", "SOURCE_PATH_INVALID")
    if isinstance(declaration.get("source_path"), str) and not _safe_path(declaration["source_path"]):
        refuse("declared source_path is unsafe", "SOURCE_PATH_INVALID")
    expected_source = declaration.get("source_sha256", declaration.get("original_sha256"))
    expected_hashes = ([expected_source] if isinstance(expected_source, str)
                       else expected_source if isinstance(expected_source, list) else [])
    if not expected_hashes or any(not isinstance(item, str) or
                                  not re.fullmatch(r"[0-9a-f]{64}", item)
                                  for item in expected_hashes):
        refuse("matrix lacks a valid original source hash", "SOURCE_HASH_MISSING")
    elif isinstance(original_source, Mapping):
        actual_hashes = sorted(sha256_text(original_source[key]) for key in sorted(original_source))
        if sorted(expected_hashes) != actual_hashes:
            refuse("matrix original source hashes do not match fresh source bytes", "SOURCE_HASH_MISMATCH")
    elif source_text is None or len(expected_hashes) != 1 or sha256_text(source_text) != expected_hashes[0]:
        refuse("matrix original source hash does not match fresh source bytes", "SOURCE_HASH_MISMATCH")
    actual_candidate = candidate_sha256 or sha256_text(candidate_source)
    expected_candidate = declaration.get("candidate_sha256")
    if not isinstance(expected_candidate, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_candidate):
        refuse("matrix declaration.candidate_sha256 must be a 64-character lowercase hex SHA256", "CANDIDATE_HASH_MISSING")
    elif actual_candidate != expected_candidate:
        refuse("matrix candidate hash is stale", "CANDIDATE_HASH_MISMATCH")
    top = declaration.get("top", declaration.get("top_module"))
    if not isinstance(top, str) or not _IDENT.fullmatch(top):
        refuse("matrix declaration.top or declaration.top_module must name a legal top module", "TOP_MISSING")
    supported_macros = set(_names(declaration.get("supported_macros", declaration.get("macros", []))))
    supported_params = set(_names(declaration.get("supported_parameters", declaration.get("parameters", []))))
    macro_bindings = declaration.get("macro_bindings", {})
    parameter_bindings = declaration.get("parameter_bindings", {})
    if not isinstance(macro_bindings, Mapping):
        refuse("macro_bindings must be an object", "MAPPING_UNSUPPORTED")
        macro_bindings = {}
    if not isinstance(parameter_bindings, Mapping):
        refuse("parameter_bindings must be an object", "MAPPING_UNSUPPORTED")
        parameter_bindings = {}
    if len({str(v) for v in macro_bindings.values()}) != len(macro_bindings):
        refuse("macro bindings must be injective", "MAPPING_NONINJECTIVE")
    for source_name, candidate_name in list(macro_bindings.items()) + list(parameter_bindings.items()):
        if not _IDENT.fullmatch(str(source_name)) or not _IDENT.fullmatch(str(candidate_name)):
            refuse("a source-to-candidate public binding is not a legal identifier",
                   "MAPPING_UNSUPPORTED")
    if any(not _IDENT.fullmatch(name) for name in supported_macros | supported_params):
        refuse("matrix contains an unsupported macro or parameter name", "MAPPING_UNSUPPORTED")
    for quote, quote_meta in _quote_rows(declaration):
        if not _normalise_fragment(quote):
            refuse("matrix contains an empty source quote", "QUOTE_UNSUPPORTED")
            continue
        quote_hash = quote_meta.get("source_sha256")
        if quote_hash is not None and quote_hash not in expected_hashes:
            refuse("a source quote is bound to a different source hash", "QUOTE_HASH_MISMATCH")
        if _normalise_fragment(quote) not in _normalise_fragment(source_text or ""):
            refuse("a declared source quote is absent from the original source", "QUOTE_UNSUPPORTED")
        rename_map = {str(k): str(v) for k, v in macro_bindings.items()}
        rename_map.update({str(k): str(v) for k, v in parameter_bindings.items()})
        if not _fragment_match(candidate_source, quote, rename_map):
            report["verdict"] = "FAIL"
            report["findings"].append({"code": "SUPPORTED_BRANCH_REMOVED",
                                       "message": "candidate removed a source-declared public branch or parameter quote"})
    for source_name in supported_macros:
        candidate_name = str(macro_bindings.get(source_name, source_name))
        if not re.search(rf"`(?:ifdef|ifndef|if\s+defined)\s*\(?\s*{re.escape(source_name)}\b",
                         source_text or ""):
            refuse(f"public macro {source_name!r} is not declared by the original source",
                   "MAPPING_UNSUPPORTED")
        if not re.search(rf"`(?:ifdef|ifndef|if\s+defined)\s*\(?\s*{re.escape(candidate_name)}\b",
                         candidate_source):
            report["verdict"] = "FAIL"
            report["findings"].append({"code": "SUPPORTED_BRANCH_REMOVED",
                                       "message": f"candidate has no public macro branch for {candidate_name!r}"})
    for source_name in supported_params:
        candidate_name = str(parameter_bindings.get(source_name, source_name))
        if not re.search(rf"\b{re.escape(source_name)}\b", source_text or ""):
            refuse(f"public parameter {source_name!r} is not declared by the original source",
                   "MAPPING_UNSUPPORTED")
        if not re.search(rf"\b{re.escape(candidate_name)}\b", candidate_source):
            report["verdict"] = "FAIL"
            report["findings"].append({"code": "SUPPORTED_PARAMETER_REMOVED",
                                       "message": f"candidate has no public parameter {candidate_name!r}"})
    rows = _matrix_rows(declaration)
    if not rows:
        refuse("public elaboration matrix has no configurations", "MATRIX_INCOMPLETE")
        return report
    if not any(not _macro_names(row) and not _parameter_values(row) for row in rows):
        refuse("public elaboration matrix must include a default configuration", "MATRIX_INCOMPLETE")
    seen_names: set[str] = set()
    macro_presence: Dict[str, set[bool]] = {name: set() for name in supported_macros}
    param_seen: set[str] = set()
    for index, row in enumerate(rows):
        name = row.get("name", row.get("id"))
        if not isinstance(name, str) or not name or name in seen_names:
            refuse(f"configuration {index} has a missing or duplicate name", "MATRIX_INCOMPLETE")
            continue
        seen_names.add(name)
        macros = _macro_names(row)
        if any(not _IDENT.fullmatch(m) for m in macros) or any(m not in supported_macros for m in macros):
            refuse(f"configuration {name!r} uses an unsupported macro mapping", "MAPPING_UNSUPPORTED")
        raw_macros = row.get("defines", row.get("macros", []))
        if isinstance(raw_macros, Mapping):
            for value in raw_macros.values():
                if value not in (None, True, "") and (isinstance(value, bool) or
                        not isinstance(value, (str, int, float)) or
                        (isinstance(value, float) and not math.isfinite(value)) or
                        not _SAFE_VALUE.fullmatch(str(value))):
                    refuse(f"configuration {name!r} has an unsupported macro value", "MAPPING_UNSUPPORTED")
        for macro in supported_macros:
            macro_presence[macro].add(macro in macros)
        params = _parameter_values(row)
        if any(not _IDENT.fullmatch(p) or p not in supported_params for p in params):
            refuse(f"configuration {name!r} uses an unsupported parameter mapping", "MAPPING_UNSUPPORTED")
        for param, value in params.items():
            param_seen.add(param)
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                refuse(f"configuration {name!r} has an invalid value for {param!r}", "MAPPING_UNSUPPORTED")
            elif isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
                refuse(f"configuration {name!r} has a non-finite value for {param!r}", "MAPPING_UNSUPPORTED")
            elif isinstance(value, str) and (not value.strip() or not _SAFE_VALUE.fullmatch(value.strip())):
                refuse(f"configuration {name!r} has an unsafe parameter expression", "MAPPING_UNSUPPORTED")
    for macro, modes in macro_presence.items():
        if modes != {False, True}:
            refuse(f"public macro {macro!r} lacks an explicit defined and undefined configuration",
                   "MATRIX_INCOMPLETE")
    required_params = set()
    for item in declaration.get("supported_parameters", []) if isinstance(declaration.get("supported_parameters"), list) else []:
        if isinstance(item, Mapping) and item.get("required") is True and isinstance(item.get("name"), str):
            required_params.add(item["name"])
    for param in supported_params - param_seen:
        refuse(f"required public parameter {param!r} has no configuration mapping", "MATRIX_INCOMPLETE")
    if report["verdict"] == "REFUSED":
        return report
    return report


def _protected_compiler(launcher: Path, excluded: tuple[Path, ...]) -> Path:
    """Validate the lookup chain before returning its canonical executable."""
    current = Path('/')
    parts = deque(launcher.parts[1:])
    links = 0
    while True:
        info = current.lstat()
        is_link = stat.S_ISLNK(info.st_mode)
        # Linux symlink mode bits are synthesized as 0777, not permissions.
        # A link's owner and the checked parent directory protect its entry.
        if (info.st_uid != 0 or any(current.is_relative_to(p) for p in excluded)
                or (not is_link and info.st_mode & (stat.S_IWGRP | stat.S_IWOTH))):
            raise ValueError(current)
        if is_link:
            links += 1
            if links > 40:  # Linux's maximum symlink traversal count.
                raise ValueError(current)
            target = current.readlink()
            current = Path('/') if target.is_absolute() else current.parent
            parts.extendleft(reversed(target.parts[1:] if target.is_absolute() else target.parts))
        elif not parts:
            if not stat.S_ISREG(info.st_mode) or not os.access(current, os.X_OK, effective_ids=True):
                raise ValueError(current)
            # The walk's Path components discard syntax such as a link
            # target's trailing slash. Require the original lookup to work
            # in the kernel and to name exactly the protected file we walked.
            if (not os.path.samestat(launcher.stat(), info)
                    or Path(os.path.realpath(launcher, strict=True)) != current):
                raise ValueError(launcher)
            return current
        else:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError(current)
            part = parts.popleft()
            current = current.parent if part == '..' else current / part


def _matrix_compiler(*roots: Optional[Path]) -> Optional[str]:
    cwd = Path.cwd()
    for directory in os.get_exec_path():
        path = Path(directory)
        if not path.is_absolute():
            raise ValueError(f"compiler PATH entry is not absolute: {directory!r}")
        launcher = path / 'iverilog'
        try:
            launcher.lstat()
        except FileNotFoundError:
            continue
        denied = [Path.home(), _vtmp.root(), Path('/tmp'), Path('/var/tmp'), Path('/dev/shm')]
        denied.extend(Path(v) for key in ('TMPDIR', 'VIBEIC_RUN_DIR', 'VIBEIC_EXEC_TMP')
                      if (v := os.environ.get(key)))
        denied.extend(p for p in roots if p is not None)
        excluded = tuple(path for p in denied for path in (cwd / p, p.resolve()))
        return str(_protected_compiler(launcher, excluded))
    return None


def _container_compiler(candidate_path: Path, location: Path, timeout: int
                        ) -> Tuple[Optional[List[str]], str, str]:
    """(argv prefix, image, reason) for iverilog in the selected EDA image."""
    import librelane_contract as launch
    image, reason = _structural_image(location, timeout)
    if image is None:
        return None, "", reason or "no EDA image is selected"
    argv = [str(Path(shutil.which("docker") or "docker").resolve()), "run",
            *_vtmp.docker_mounts(), "--rm", "--pull=never", "--cpus=2", "--memory=2g",
            "--pids-limit=128", "--network=none", "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "-v", f"{candidate_path}:{candidate_path}:ro",
            image, "--skip", "iverilog"]
    try:
        return launch._image_tool_argv(argv, image=image), image, ""
    except (OSError, launch.Refusal) as exc:
        return None, image, str(exc)



def _selected_container(location: Path) -> Optional[str]:
    """Resolve the operator's container selection without guessing a default."""
    container = os.environ.get("VIBEIC_EDA_CONTAINER", "").strip()
    if container:
        return container
    location = Path(location).resolve()
    for parent in (location, *location.parents):
        config_path = parent / ".bench_config.json"
        if config_path.is_file():
            config = json.loads(config_path.read_text())
            if not isinstance(config, Mapping):
                raise ValueError("native runtime configuration is not an object")
            return str(config.get("tool_container") or "").strip() or None
    return None


def _existing_matrix_runtime(container: str, candidate: Path, output_dir: Path,
                             timeout: int) -> Tuple[str, str]:
    """Bind one running container ID, its pinned image, and invariant host paths.

    Refuse an ambiguous/overlaid path, rather than assuming that the matching
    name inside a container refers to the candidate/output seen by the host.
    The most-specific destination mount is Docker's effective mount.
    """
    import _eda_pin as pin
    if os.environ.get("VIBEIC_A4_FRESH_PROBES") == "1":
        raise ValueError("selected existing runtime cannot use fresh-probe mode")
    docker = shutil.which("docker")
    if not docker or container.startswith("-"):
        raise ValueError("selected native runtime is unavailable")
    def inspect(kind: Sequence[str], target: str) -> Mapping:
        cp = subprocess.run([docker, *kind, target], capture_output=True, text=True,
                            timeout=min(max(timeout, 1), 30), check=True)
        rows = json.loads(cp.stdout)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
            raise ValueError("native runtime identity inspection is ambiguous")
        return rows[0]
    item = inspect(["container", "inspect"], container)
    cid = item.get("Id", "")
    if not isinstance(cid, str) or re.fullmatch(r"[0-9a-f]{64}", cid) is None:
        raise ValueError("selected container identity is unavailable")
    state = item.get("State", {})
    if not state.get("Running") or state.get("Paused") or state.get("Restarting"):
        raise ValueError("selected native runtime is not running")
    image = pin.image_reference()
    expected = inspect(["image", "inspect"], image).get("Id")
    if not expected or item.get("Image") != expected:
        raise ValueError("selected native runtime does not match the pinned image")
    mounts = item.get("Mounts", [])
    for path, writable in ((candidate, False), (output_dir, True)):
        path = path.resolve()
        matching = []
        for mount in mounts:
            dest = Path(mount["Destination"])
            if path.is_relative_to(dest):
                matching.append((len(dest.parts), dest, mount))
        if not matching:
            raise ValueError(f"selected native runtime does not expose {path}")
        matching.sort(key=lambda row: row[0], reverse=True)
        _, dest, mount = matching[0]
        if len(matching) > 1 and matching[1][0] == matching[0][0]:
            raise ValueError(f"ambiguous native runtime mount for {path}")
        if (mount.get("Type") != "bind"
                or (writable and not mount.get("RW"))
                or (Path(mount["Source"]) / path.relative_to(dest)).resolve() != path):
            raise ValueError(f"selected native runtime mount is not invariant for {path}")
    return cid, image


def _existing_matrix_command(container_id: str, native: Sequence[str],
                             candidate: Path, candidate_hash: str,
                             output_dir: Path, timeout: int) -> Tuple[List[str], str]:
    """Guarded exec of the exact compiler argv; distinguish transport from exit.

    Docker exec can return 1 without starting the tool. A per-invocation
    acknowledgement emitted *after* the native command returns distinguishes
    that from a measured native failure. The deadline lives inside the
    container, so killing the client cannot leave a compiler running forever.
    """
    import _container_exec as ce
    receipt = "VIBEIC_ELABORATION_END_" + secrets.token_hex(16) + "="
    q = shlex.quote
    script = (
        "ulimit -v 2097152 || exit 125; "
        "command -v iverilog >/dev/null || exit 127; "
        f"actual=$(sha256sum -- {q(str(candidate))}) || exit 125; "
        f'[ "${{actual%% *}}" = {q(candidate_hash)} ] || exit 125; '
        f"test -w {q(str(output_dir))} || exit 125; "
        + shlex.join(native) + '; rc=$?; '
        f'printf "\n%s%s\n" {q(receipt)} "$rc"; exit "$rc"')
    if os.environ.get("VIBEIC_A4_FRESH_PROBES") == "1":
        raise ValueError("selected existing runtime cannot use fresh-probe mode")
    command = ce.docker_exec_argv(
        container_id, "timeout", "-k", str(ce.DEFAULT_KILL_GRACE_S),
        str(max(1, int(timeout))), "bash", "-lc", script,
        opts=("--workdir", str(output_dir), "--user", f"{os.getuid()}:{os.getgid()}"))
    return command, receipt

def run_elaboration_matrix(
    candidate_path: Path,
    top: str,
    declaration: Any,
    *,
    original_source: Optional[Any],
    timeout: int = 30,
    runtime_root: Optional[Path] = None,
    run_root: Optional[Path] = None,
) -> Dict[str, Any]:
    candidate_path = Path(candidate_path).resolve()
    candidate_source = candidate_path.read_text(errors="replace")
    report = validate_matrix_declaration(
        declaration, original_source=original_source,
        candidate_source=candidate_source, candidate_sha256=sha256_text(candidate_source))
    declared_top = declaration.get("top", declaration.get("top_module")) \
        if isinstance(declaration, Mapping) else None
    if (report["verdict"] == "PASS" and isinstance(declared_top, str)
            and declared_top != top):
        report["verdict"] = "REFUSED"
        report["findings"].append({
            "code": "TOP_MISMATCH",
            "message": f"matrix top {declared_top!r} does not match consumer top {top!r}",
        })
    if report["verdict"] == "REFUSED":
        return report
    if report["verdict"] == "FAIL":
        # A deleted supported branch is a candidate finding. Keep the declared
        # matrix rows visible, but do not pretend to have run invalid evidence.
        return report
    def refuse_compiler(exc: Exception) -> Dict[str, Any]:
        report["verdict"] = "REFUSED"
        report["findings"].append({"code": "COMPILER_IDENTITY_UNTRUSTED", "message": str(exc)})
        return report

    def unavailable(reason: str) -> Dict[str, Any]:
        report["verdict"] = "NOT_MEASURED"
        report["findings"].append({"code": "TOOL_UNAVAILABLE", "message": reason})
        return report

    location = run_root or runtime_root or candidate_path
    try:
        selected = _selected_container(location)
    except (OSError, ValueError, AttributeError) as exc:
        return unavailable(str(exc))
    compiler_sha256 = None
    try:
        compiler = None if selected else _matrix_compiler(candidate_path.parent, runtime_root, run_root)
        if compiler is not None:
            compiler_sha256 = hashlib.sha256(Path(compiler).read_bytes()).hexdigest()
    except (OSError, RuntimeError, ValueError) as exc:
        return refuse_compiler(exc)
    rows = _matrix_rows(declaration)
    macro_bindings = declaration.get("macro_bindings", {})
    parameter_bindings = declaration.get("parameter_bindings", {})
    aggregate = "PASS"
    with tempfile.TemporaryDirectory(prefix="rtl_matrix_") as td:
        launcher, image, container_id = [compiler], None, None
        if selected:
            try:
                container_id, image = _existing_matrix_runtime(
                    selected, candidate_path, Path(td).resolve(), timeout)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError,
                    subprocess.SubprocessError) as exc:
                return unavailable(str(exc))
            compiler = "iverilog"
            launcher = [compiler]
        elif compiler is None:  # no compiler on this host: use the EDA image
            launcher, image, reason = _container_compiler(
                candidate_path, run_root or runtime_root or candidate_path, timeout)
            if launcher is None:
                report["verdict"] = "NOT_MEASURED"
                report["findings"].append({"code": "TOOL_UNAVAILABLE",
                                           "message": f"iverilog is unavailable: {reason}"})
                return report
            compiler = "iverilog"
        for row in rows:
            name = str(row.get("name", row.get("id")))
            params = _parameter_values(row)
            command = [*launcher, "-g2012"]
            command.extend(_macro_flags(row, macro_bindings))
            for param, value in params.items():
                command.extend([f"-P{top}.{parameter_bindings.get(param, param)}={value}"])
            output_dir = Path(td).resolve() if container_id else Path(td)
            output = output_dir / f"{len(report['configurations'])}.vvp"
            command.extend(["-s", top, "-o", str(output), str(candidate_path)])
            receipt = None
            native_command = command
            try:
                if container_id:
                    command, receipt = _existing_matrix_command(
                        container_id, native_command, candidate_path,
                        sha256_text(candidate_source), Path(td).resolve(), timeout)
                    import _container_exec as ce
                    completed = subprocess.run(
                        command, capture_output=True, text=True,
                        timeout=max(1, timeout) + ce.DEFAULT_KILL_GRACE_S + ce.CLIENT_GRACE_S)
                else:
                    completed = _pr.run(command, capture_output=True, text=True,
                                        hard_ceiling_s=float(timeout))
                rc = completed.returncode
                stdout, stderr = completed.stdout or "", completed.stderr or ""
            except (subprocess.TimeoutExpired, _pr.Stalled) as exc:
                if aggregate == "PASS":
                    aggregate = "NOT_MEASURED"
                report["findings"].append({"code": "TIMEOUT", "message": f"configuration {name!r} timed out"})
                # TimeoutExpired carries bytes even with text=True. Preserve
                # partial diagnostics without making the report non-JSON.
                def timeout_text(value):
                    if value is None:
                        return ""
                    if isinstance(value, bytes):
                        return value.decode("utf-8", errors="replace")
                    return str(value)
                timeout_row = {"name": name, "command": command, "returncode": 124,
                               "stdout": timeout_text(exc.stdout),
                               "stderr": timeout_text(exc.stderr),
                               "verdict": "NOT_MEASURED",
                               "candidate_sha256": sha256_text(candidate_source)}
                if image:
                    timeout_row["image"] = image
                if container_id:
                    timeout_row.update(container_id=container_id, native_command=native_command)
                report["configurations"].append(timeout_row)
                continue
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                if container_id:
                    return unavailable(str(exc))
                return refuse_compiler(exc)
            if hashlib.sha256(candidate_path.read_bytes()).hexdigest() != sha256_text(candidate_source):
                report["verdict"] = "REFUSED"
                report["findings"].append({"code": "CANDIDATE_CHANGED_DURING_EXECUTION", "configuration": name})
                continue
            # In the selected runtime only a matching end acknowledgement
            # proves the compiler returned. A successful output must be visible
            # to the host through the validated output bind.
            acknowledged = (receipt is not None
                            and stdout.splitlines().count(receipt + str(rc)) == 1)
            if receipt and acknowledged:
                stdout = "\n".join(line for line in stdout.splitlines()
                                   if line != receipt + str(rc))
            if image and (rc in (124, 125, 126, 127, 137) or
                          (container_id and (not acknowledged or
                                             (rc == 0 and not output.is_file())))):
                if aggregate == "PASS":
                    aggregate = "NOT_MEASURED"
                detail = (stderr or stdout).strip()[-800:]
                if container_id:
                    if not acknowledged:
                        detail = "native compiler completion not acknowledged: " + detail
                    elif rc == 0 and not output.is_file():
                        detail = "native compiler output is not visible on the host"
                report["findings"].append({"code": "TIMEOUT" if rc == 124 else "TOOL_UNAVAILABLE",
                                           "configuration": name, "message": detail})
                unmeasured = {"name": name, "command": command, "image": image,
                              "returncode": rc, "stdout": stdout, "stderr": stderr,
                              "verdict": "NOT_MEASURED"}
                if container_id:
                    unmeasured.update(container_id=container_id, native_command=native_command)
                report["configurations"].append(unmeasured)
                continue
            row_report = {"name": name, "command": command, "compiler": compiler,
                          "compiler_sha256": compiler_sha256, "name": name, "returncode": rc,
                          "stdout": stdout, "stderr": stderr,
                          "candidate_sha256": sha256_text(candidate_source),
                          "verdict": "PASS" if rc == 0 else "FAIL"}
            if image:
                row_report["image"] = image
            if container_id:
                row_report["container_id"] = container_id
                row_report["native_command"] = native_command
            report["configurations"].append(row_report)
            if rc != 0:
                aggregate = "FAIL"
                report["findings"].append({"code": "CANDIDATE_ELABORATION_FAILED",
                                           "configuration": name,
                                           "message": (stderr or stdout or "iverilog failed").strip()[-800:]})
    if report["verdict"] != "REFUSED" and (
            aggregate == "FAIL" or (aggregate == "NOT_MEASURED" and report["verdict"] != "FAIL")):
        report["verdict"] = aggregate
    return report


def _structural_image(location: Path, timeout: int) -> Tuple[Optional[str], Optional[str]]:
    """Select tool configuration from the operator, outside the AI declaration."""
    docker = shutil.which("docker")
    if docker is None:
        return None, "docker is unavailable"
    try:
        container = _selected_container(location)
    except (OSError, ValueError, AttributeError) as exc:
        return None, f"native runtime configuration is unreadable: {exc}"
    if container:
        try:
            completed = subprocess.run(
                [docker, "inspect", "--format", "{{.Config.Image}}", container],
                capture_output=True, text=True, timeout=min(max(timeout, 1), 30))
        except (OSError, subprocess.SubprocessError) as exc:
            return None, str(exc)
        if completed.returncode != 0 or not completed.stdout.strip():
            return None, (completed.stderr or completed.stdout or
                          "selected native container is unavailable").strip()
        return completed.stdout.strip(), None
    for name in ("VIBEIC_EDA_IMAGE", "IIC_EDA_IMAGE"):
        if os.environ.get(name, "").strip():
            return os.environ[name].strip(), None
    try:
        import _eda_pin
        return _eda_pin.image_reference(), None
    except (OSError, ValueError, RuntimeError) as exc:
        return None, str(exc)


# One enum type and variables of that type: declarations only, no behaviour.
_ENUM_VALUE = r"(?:\d+'[sS]?[bBoOdDhH][0-9a-fA-F_xXzZ]+|\d+)"
_ENUM_MEMBER = rf"[A-Za-z_]\w*(?:\s*=\s*{_ENUM_VALUE})?"
_ENUM_DECLARATIONS = re.compile(
    r"\s*(typedef\s+enum\s+(?:logic|bit|reg)\s*(?:\[\s*\d+\s*:\s*\d+\s*\]\s*)?"
    rf"\{{\s*{_ENUM_MEMBER}(?:\s*,\s*{_ENUM_MEMBER})*\s*\}}\s*(?P<type>[A-Za-z_]\w*)\s*;"
    r"\s*(?P=type)\s+[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*\s*;)\s*(?:endmodule\s*)?")


def prompt_rtl_source_facts(prompt: str, *, allow_declarations: bool = False) -> Dict[str, Any]:
    """Classify visible source conservatively, without manufacturing an RTL file.

    A header is a distinct supplied-source fragment, never a complete module.
    The existing module lexer parses only its framing; the temporary endmodule
    is not included in the source quote or hash. Bodies/ambiguous scopes remain
    unsupported instead of being discarded as prose. With `allow_declarations`
    enum declarations after a fenced header are returned as supplied source.
    """
    import module_port_audit as audit
    import task_nature_route as routing
    unsupported = lambda reason: {"kind": "UNSUPPORTED", "reason": reason}
    try:
        plain_mask = audit.lexical_mask(prompt)
        mask = audit.lexical_mask(plain_mask, attributes=True)
        if plain_mask != mask:
            return unsupported("supplied HDL attributes need a wider source contract")
        if re.search(r"(?m)^[ \t]*`[A-Za-z_]\w*(?![\w`])", mask):
            return unsupported("supplied preprocessor source needs a wider source contract")
    except ValueError as exc:
        return unsupported(str(exc))
    def unscoped_source(text):
        for found in routing._PARTIAL_BODY_SYNTAX.finditer(text):
            fragment = found.group()
            # The router normally applies this broad parameter arm INSIDE a
            # module. Outside one, a prose mention is not a declaration.
            if (re.match(r"(?:parameter|localparam)\b", fragment)
                    and "=" not in fragment
                    and not re.fullmatch(r"(?:parameter|localparam)\s+[A-Za-z_]\w*\s*;", fragment)):
                continue
            return True
        return re.search(
            r"(?m)^[ \t]*(?:package|interface|class|program|primitive|checker|config|import|typedef)\b[^;\n]*;", text) is not None

    starts = list(re.finditer(r"(?m)^[ \t]*module\b", mask))
    if not starts:
        if re.search(r"\bmodule\s+(?:(?:automatic|static)\s+)?[A-Za-z_]\w*\s*[#(;]", mask):
            return unsupported("inline or unbounded supplied module")
        if unscoped_source(mask):
            return unsupported("unscoped supplied HDL fragment")
        code_blocks = re.finditer(
            r"(?ims)^\s*```(?:verilog|systemverilog|sv)\b[^\n]*\n(.*?)(?:^\s*```|\Z)", mask)
        if any(block.group(1).strip() for block in code_blocks):
            return unsupported("HDL fence without a complete module header")
        return {"kind": "NONE"}
    if len(starts) != 1:
        return unsupported("multiple supplied module headers")
    start = starts[0].start()
    # The module lexer, not this boundary search, judges balanced header syntax.
    end = mask.find(";", start)
    if end < 0:
        return unsupported("incomplete supplied module header")
    quote = prompt[start:end + 1]
    if re.search(r"`[A-Za-z_]", mask[start:end + 1]):
        return unsupported("macro-dependent header needs its complete source context")
    issues: List[str] = []
    regions = list(audit.module_regions(quote + "\nendmodule", issues))
    if issues or len(regions) != 1 or regions[0][2] != len(quote):
        return unsupported("unsupported supplied header: " + "; ".join(issues))
    before = mask[:start]
    fences = list(re.finditer(r"```", mask))
    preceding = [m for m in fences if m.start() < start]
    tail_end = len(mask)
    if len(preceding) % 2:
        opening_line_end = mask.find("\n", preceding[-1].end())
        if opening_line_end < 0 or mask[opening_line_end + 1:start].strip():
            return unsupported("additional supplied code before header")
        closing = next((m.start() for m in fences if m.start() > end), len(mask))
        tail_end = closing
        # Other code blocks might carry source not represented by this header.
        if len(fences) > 2:
            return unsupported("multiple code blocks around supplied source")
    declared = (_ENUM_DECLARATIONS.fullmatch(mask, end + 1, tail_end)
                if allow_declarations and len(preceding) % 2 else None)
    if mask[end + 1:tail_end].strip() and declared is None:
        return unsupported("supplied module body or unbounded trailing source")
    outside = before + mask[tail_end:]
    if unscoped_source(outside):
        return unsupported("additional supplied HDL outside header")
    return {"kind": "HEADER_ONLY", "module": regions[0][0], "header": quote,
            "header_sha256": sha256_text(quote), "prompt_sha256": sha256_text(prompt),
            **({"declarations": prompt[declared.start(1):declared.end(1)]} if declared else {})}


def _header_tokens(source: str) -> List[str]:
    # Lexical comparison only. Quoted values remain atomic, including spaces
    # and comment-looking characters inside parameter string defaults.
    clean = re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/',
                   lambda m: m.group() if m.group().startswith('"') else ' ',
                   source, flags=re.S)
    return re.findall(r'"(?:\\.|[^"\\])*"|[A-Za-z_$][\w$]*|'
                      r"\d+'[sS]?[bBoOdDhH][0-9a-fA-F_xzXZ]+|\d+|"
                      r"<<<|>>>|===|!==|<<|>>|<=|>=|==|!=|&&|\|\||::|\*\*|~\^|\^~|\S", clean)


def prompt_header_preservation(facts: Mapping[str, Any]) -> Dict[str, Any]:
    """The exact immutable header declaration a reviewer must carry forward."""
    return {"schema": "vibeic.prompt_header_preservation.v1",
            **{key: facts[key] for key in ("prompt_sha256", "module", "header", "header_sha256")}}


def validate_prompt_header(candidate_source: str, prompt: str, binding: Any,
                           *, top: Optional[str] = None, require_header: bool = False) -> Dict[str, Any]:
    """Reuse the same exact-header proof for functional and structural repair."""
    report: Dict[str, Any] = {"verdict": "PASS", "findings": []}
    def stop(verdict, code, message):
        report.update(verdict=verdict, findings=[{"code": code, "message": message}])
        return report
    facts = prompt_rtl_source_facts(prompt, allow_declarations=require_header)
    if facts["kind"] == "UNSUPPORTED":
        return stop("NOT_MEASURED", "STRUCTURAL_PROMPT_SOURCE_UNSUPPORTED", facts["reason"])
    if facts["kind"] != "HEADER_ONLY":
        if require_header or binding is not None:
            return stop("REFUSED", "STRUCTURAL_PROMPT_HEADER_UNSUPPORTED",
                        "header completion requires one supplied header, not source absence")
        return report
    if binding != prompt_header_preservation(facts):
        return stop("REFUSED", "STRUCTURAL_PROMPT_HEADER_UNBOUND",
                    "the unique supplied header must be bound exactly, including prompt and header hashes")
    import module_port_audit as audit
    issues: List[str] = []
    regions = list(audit.module_regions(candidate_source, issues))
    parts = [(candidate_source[start:body], candidate_source[body:end])
             for name, start, body, end in regions if name == facts["module"]]
    declared = _header_tokens(facts.get("declarations", ""))
    if (issues or top is not None and top != facts["module"] or len(parts) != 1
            or _header_tokens(parts[0][0]) != _header_tokens(facts["header"])
            or _header_tokens(parts[0][1])[:len(declared)] != declared):
        return stop("REFUSED", "STRUCTURAL_PROMPT_HEADER_CHANGED",
                    "candidate changed or removed the supplied header's significant tokens"
                    + (" or the declarations that follow it: " + facts["declarations"] if declared else ""))
    return {**report, **prompt_header_preservation(facts)}


def validate_header_completion(candidate_path: Path, contract: Mapping[str, Any],
                               prompt: str) -> Dict[str, Any]:
    """BLOCKING header fidelity only; immutable functional proof stays required.

    This wrapper cannot carry or replace a structural contract. Its caller owns
    whole-bundle identity, parent/challenge/author lineage and ordinary gates.
    """
    report: Dict[str, Any] = {"schema": SCHEMA_HEADER_COMPLETION, "verdict": "REFUSED", "findings": []}
    def refuse(code, message):
        report["findings"].append({"code": code, "message": message})
        return report
    if contract.get("schema") != SCHEMA_HEADER_COMPLETION:
        return refuse("HEADER_COMPLETION_SCHEMA_INVALID", "expected explicit header completion schema")
    if any(key in contract for key in ("structural", "native_structural_contract", "structural_verification", "preservation", "preservation_declaration", "elaboration_matrix", "public_elaboration_matrix", "source_sha256", "script", "command", "passes")):
        return refuse("HEADER_COMPLETION_PROOF_CONFLICT", "header completion cannot replace other proof obligations")
    if _safe_path(contract.get("candidate_path")) is None:
        return refuse("HEADER_COMPLETION_PATH_INVALID", "exact relative candidate_path is required")
    if contract.get("prompt_sha256") != sha256_text(prompt):
        return refuse("HEADER_COMPLETION_PROMPT_STALE", "header completion prompt hash is stale")
    try:
        data = Path(candidate_path).read_bytes()
    except OSError as exc:
        return refuse("HEADER_COMPLETION_CANDIDATE_MISSING", str(exc))
    if contract.get("candidate_file_sha256") != hashlib.sha256(data).hexdigest():
        return refuse("HEADER_COMPLETION_CANDIDATE_STALE", "selected candidate file hash is stale")
    header = validate_prompt_header(data.decode("utf-8", errors="replace"), prompt,
        contract.get("prompt_header_preservation"), require_header=True)
    return {**report, "verdict": header["verdict"], "header_preservation": header,
            "findings": header["findings"]}


def _native_port_observation(module: Mapping[str, Any]) -> Dict[str, Any]:
    """Read declaration indices from native wire metadata, never signal ids.

    Yosys JSON omits zero offset, descending ``upto=0`` and unsigned
    ``signed=0``. Ports and their same-name netnames must agree. JSON port
    order is the native port-id order; netnames are sorted independently.
    """
    ports, wires = module["ports"], module["netnames"]
    if not isinstance(ports, Mapping) or not ports or not isinstance(wires, Mapping):
        raise ValueError("native top lacks a nonempty port map or wire metadata")
    result = {}
    for name, port in ports.items():
        wire = wires.get(name)
        if not isinstance(port, Mapping) or not isinstance(wire, Mapping):
            raise ValueError(f"native port {name!r} lacks its corresponding wire")
        bits = port.get("bits")
        if (not isinstance(bits, list) or not bits or wire.get("bits") != bits
                or port.get("direction") not in ("input", "output", "inout")):
            raise ValueError(f"native port {name!r} has invalid direction or connectivity")
        metadata = {}
        for key in ("offset", "upto", "signed"):
            value = wire.get(key, 0)
            other = port.get(key, 0)
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value != other or key != "offset" and value not in (0, 1)):
                raise ValueError(f"native port {name!r} has inconsistent {key} metadata")
            metadata[key] = value
        width = len(bits)
        low, high = metadata["offset"], metadata["offset"] + width - 1
        result[name] = {"direction": port["direction"], "width": width,
            **metadata, "left": low if metadata["upto"] else high,
            "right": high if metadata["upto"] else low,
            "single_bit_vector": wire.get("attributes", {}).get("single_bit_vector") == "0" * 31 + "1"}
    return {"ordered_ports": list(ports), "ports": result}


def _native_source_process_counts(document: Any, top: str) -> Dict[str, int]:
    """Count direct top-module source procedure declarations in Slang's CST.

    This deliberately does not count elaborated instances, processes in
    child modules, or generated processes. A generated process makes the
    bounded direct-source observation ambiguous. The native syntax tree is
    also the owner of directive detection: comments and strings are not
    process or directive nodes.
    """
    def nodes(value, *, trivia=False):
        if isinstance(value, dict):
            yield value
            for key, child in value.items():
                if trivia or key != "trivia":
                    yield from nodes(child, trivia=trivia)
        elif isinstance(value, list):
            for child in value:
                yield from nodes(child, trivia=trivia)
    trees = document["syntaxTrees"]
    if not isinstance(trees, list) or len(trees) != 1:
        raise ValueError("source process scope requires one native syntax tree")
    root = trees[0]["root"]
    if root.get("kind") != "CompilationUnit" or not isinstance(root.get("members"), list):
        raise ValueError("native syntax tree has no compilation unit")
    for node in nodes(root, trivia=True):
        if node.get("kind") == "Directive" and "syntax" in node:
            kind = node["syntax"].get("kind")
            if kind not in ("TimeScaleDirective", "DefaultNetTypeDirective"):
                raise ValueError(f"source process scope does not support directive {kind}")
    modules = [node for node in root["members"]
               if node.get("kind") == "ModuleDeclaration"
               and node["header"]["name"]["text"] == top]
    if len(modules) != 1 or not isinstance(modules[0].get("members"), list):
        raise ValueError("source process scope requires one named top module")
    counts = dict.fromkeys(_PROCESS_KINDS.values(), 0)
    for member in modules[0]["members"]:
        kind = member.get("kind")
        if kind in _PROCESS_KINDS:
            counts[_PROCESS_KINDS[kind]] += 1
        elif any(node.get("kind") in _PROCESS_KINDS for node in nodes(member)):
            raise ValueError("nested/generated source processes need a different scope")
    counts["always_family"] = sum(count for name, count in counts.items()
                                  if name.startswith("always"))
    return counts


# This is a source-form observation, not a new semantic authority. The
# independent reviewer must bind mandatory, explicitly ordered HDL fragments
# in the original public requirement. Slang parses both sides; no handwritten
# HDL grammar or behavioral equivalence is substituted for its CST.
_ASSIGNMENT_REFERENCE_TOP = "__vibeic_assignment_reference"
_ASSIGNMENT_KINDS = {"AssignmentExpression", "NonblockingAssignmentExpression"}


def _assignment_reference_source(expectations, requirement_text, requirement_quote):
    """Generate a bounded parse-only wrapper from exact ordered public fragments."""
    fragments = expectations.get("exact_ordered_assignment_quotes")
    if (set(expectations) not in ({"exact_ordered_assignment_quotes"},
                                 {"exact_ordered_assignment_quotes","exact_event_control_quote"})
            or not isinstance(fragments, list) or not 1 <= len(fragments) <= 16):
        raise ValueError("explicit source assignment expectations require ordered exact quotes")
    statements = []
    last_end = -1
    for fragment in fragments:
        if not isinstance(fragment, Mapping) or set(fragment) != {"quote", "quote_sha256"}:
            raise ValueError("assignment fragment lacks exact source quote")
        text = fragment["quote"]
        if (not isinstance(text, str) or not text or len(text) > 512
                or text != text.strip() or any(v in text for v in (";", "\n", "\r", "`", "\\", "//", "/*", "*/", '"'))
                or sha256_text(text) != fragment["quote_sha256"]
                or requirement_text.count(text) != 1
                or requirement_quote.count(text) != 1):
            raise ValueError("assignment fragment is unbound, ambiguous, or outside bounded source syntax")
        position = requirement_quote.index(text)
        start = requirement_text.index(text)
        end = start + len(text)
        # Require an explicitly delimited complete HDL statement fragment,
        # never a substring of another expression or adjacent identifier.
        before = requirement_text[:start].rstrip(" \t")
        after = requirement_text[end:].lstrip(" \t")
        paired = bool(before and after and before[-1] in ('`', '"')
                      and after[0] == before[-1])
        left_ok = paired or not before or before[-1] in ":;\n\r"
        right_ok = paired or not after or after[0] == ";"
        # A prose colon may introduce an entire HDL statement ending in a
        # sentence period. Do not treat whitespace alone as a delimiter:
        # SV permits whitespace (including newlines) around a member dot.
        # Only a line-end dot followed by adjacent ordinary identifiers
        # that cannot continue an expression is bounded here.
        # The reviewer still owns the explicit source requirement and the
        # existing native parser still validates the complete quoted statement.
        if not right_ok and before.endswith(":") and after.startswith("."):
            nonnumeric_end = (text.endswith((")", "]")) or
                              re.search(r"(?<![\w$'])[_A-Za-z][_A-Za-z0-9$]*$", text))
            following = after[1:]
            prose = re.match(r"[ \t]*\r?\n(?:[ \t]*\r?\n)*[ \t]*"
                             r"([A-Za-z]+)[ \t]+([A-Za-z]+)(?=[ \t])",
                             following)
            # These keyword operators can follow a hierarchical identifier;
            # two adjacent tokens alone are not evidence in those cases.
            continued = {"inside", "matches", "dist", "with", "iff", "and", "or",
                         "intersect", "throughout", "within", "implies", "until",
                         "until_with", "s_until", "s_until_with"}
            right_ok = bool(nonnumeric_end and prose and
                            prose[2].lower() not in continued)
        if not left_ok or not right_ok or position < last_end:
            raise ValueError("public assignment fragment is partial, overlapping or not explicitly delimited")
        last_end = position + len(text)
        statements.append(text + ";")
    event = "@(posedge __vibeic_parse_clock)"
    if "exact_event_control_quote" in expectations:
        binding=expectations["exact_event_control_quote"]
        if not isinstance(binding,Mapping) or set(binding)!={"quote","quote_sha256"}:
            raise ValueError("exact event control quote is unbound")
        event=binding["quote"]
        if (not isinstance(event,str) or len(event)>256 or event!=event.strip()
                or not event.startswith("@") or not event.endswith(")")
                or any(v in event for v in (";", "\n", "\r", "`", "\\", "//", "/*", "*/", '"'))
                or sha256_text(event)!=binding["quote_sha256"]
                or requirement_text.count(event)!=1 or requirement_quote.count(event)!=1):
            raise ValueError("exact public event control quote is ambiguous or unsupported")
        start=requirement_text.index(event)
        if any(start < requirement_text.index(f["quote"])+len(f["quote"])
               and start+len(event) > requirement_text.index(f["quote"]) for f in fragments):
            raise ValueError("event quote overlaps assignment fragment")
        before=requirement_text[:start].rstrip(" \t")
        after=requirement_text[start+len(event):].lstrip(" \t")
        paired=bool(before and after and before[-1] in ('`', '"') and after[0]==before[-1])
        if not paired and (before and before[-1] not in ":;\n\r"
                           or after and after[0] not in ";"):
            raise ValueError("public event control fragment is partial or not explicitly delimited")
    return ("module " + _ASSIGNMENT_REFERENCE_TOP + ";\n"
            "always " + event + " begin\n"
            + "\n".join(statements) + "\nend\nendmodule\n")


def _assignment_cst_normalise(value):
    """Retain native kinds, typed leaf text, and operand/list order; ignore trivia."""
    if isinstance(value, list):
        return [_assignment_cst_normalise(v) for v in value]
    if not isinstance(value, Mapping):
        return value
    if value.get("kind") == "ParenthesizedExpression":
        return _assignment_cst_normalise(value["expression"])
    return {k: _assignment_cst_normalise(v) for k, v in value.items()
            if k != "trivia"}


def _assignment_lhs_root(value):
    # Single named register or a native identifier selection with literal bit
    # index. Other lvalues are outside this first, direct-source observation.
    if not isinstance(value, Mapping) or value.get("kind") not in ("IdentifierName", "IdentifierSelectName"):
        raise ValueError("unsupported assignment LHS source scope")
    name = value["identifier"]["text"]
    if not _IDENT.fullmatch(name):
        raise ValueError("unsupported assignment identifier")
    if value["kind"] == "IdentifierSelectName":
        selections = value.get("selectors")
        if not isinstance(selections, list) or len(selections) != 1:
            raise ValueError("source assignment only supports a single literal bit selection")
        select = selections[0]
        index = select.get("selector", {}).get("expr", {})
        if (select.get("kind") != "ElementSelect"
                or select.get("selector", {}).get("kind") != "BitSelect"
                or index.get("kind") != "IntegerLiteralExpression"):
            raise ValueError("source assignment LHS needs native literal bit selection")
    return name


def _assignment_nodes(value):
    if isinstance(value, Mapping):
        yield value
        for k, v in value.items():
            if k != "trivia":
                yield from _assignment_nodes(v)
    elif isinstance(value, list):
        for v in value:
            yield from _assignment_nodes(v)


# Bounded native syntax kinds only. Unknown declarations/expressions are
# outside this measurement; never use their absence to infer no side effect.
_PURE_BINARY_KINDS = {
    "BinaryXorExpression": "^",
    "LogicalShiftRightExpression": ">>",
    "BinaryLogicalShiftRightExpression": ">>",
}
_SIMPLE_DECL_TYPES = {"ImplicitType", "LogicType", "RegType", "BitType",
                      "IntType", "IntegerType"}


def _native_literal(value):
    return isinstance(value, Mapping) and value.get("kind") in (
        "IntegerLiteralExpression", "IntegerVectorExpression")


def _pure_assignment_rhs(value):
    """Allow only bounded native expression nodes, never an unknown effect."""
    if not isinstance(value, Mapping):
        raise ValueError("unknown assignment RHS")
    kind = value.get("kind")
    plain = _assignment_cst_normalise(value)
    if kind == "ParenthesizedExpression":
        return _pure_assignment_rhs(value["expression"])
    if kind == "IdentifierName":
        if set(plain) != {"kind", "identifier"} or not _IDENT.fullmatch(value["identifier"]["text"]):
            raise ValueError("unsupported reference RHS")
    elif kind == "IdentifierSelectName":
        if not _IDENT.fullmatch(value["identifier"]["text"]):
            raise ValueError("unsupported select RHS")
        sels = value.get("selectors")
        if not isinstance(sels,list) or len(sels)!=1 or sels[0].get("kind")!="ElementSelect":
            raise ValueError("unsupported RHS selection")
        x=sels[0]["selector"]
        if x.get("kind")=="BitSelect":
            if not _native_literal(x.get("expr")):
                raise ValueError("nonliteral bit selection unsupported")
        elif x.get("kind")=="SimpleRangeSelect":
            if not _native_literal(x.get("left")) or not _native_literal(x.get("right")):
                raise ValueError("nonliteral range unsupported")
        else:
            raise ValueError("unknown RHS selection")
    elif _native_literal(value):
        pass
    elif kind in _PURE_BINARY_KINDS:
        if set(plain)!={"kind","left","operatorToken","right"} or value["operatorToken"]["text"]!=_PURE_BINARY_KINDS[kind]:
            raise ValueError("unknown or compound native operator")
        _pure_assignment_rhs(value["left"]);_pure_assignment_rhs(value["right"])
    elif kind=="ConcatenationExpression":
        seq=value.get("expressions")
        if not isinstance(seq,list) or not seq or len(seq)%2!=1:
            raise ValueError("unsupported concat RHS")
        for i,node in enumerate(seq):
            if i%2:
                if node.get("kind")!="Comma":raise ValueError("unsupported concat separator")
            else:_pure_assignment_rhs(node)
    else:
        raise ValueError("unknown or side-effecting native RHS: "+str(kind))


def _ordinary_declaration_type(value):
    if (not isinstance(value,Mapping) or value.get("kind") not in _SIMPLE_DECL_TYPES
            or set(_assignment_cst_normalise(value))-{"kind","keyword","signing","dimensions"}):
        raise ValueError("unsupported declaration type/qualifiers")
    for dim in value.get("dimensions",[]):
        sel=dim.get("specifier",{}).get("selector",{})
        if (dim.get("kind")!="VariableDimension" or sel.get("kind")!="SimpleRangeSelect"
                or not _native_literal(sel.get("left")) or not _native_literal(sel.get("right"))):
            raise ValueError("nonliteral or unknown declaration dimension")


def _ordinary_declarator(value):
    if (value.get("kind")!="Declarator" or set(_assignment_cst_normalise(value))!={"kind","name"}
            or not _IDENT.fullmatch(value["name"]["text"])):
        raise ValueError("initializer, alias, unpacked dimension, or nonordinary declaration")


def _ordinary_module_header(header, *, reference=False):
    if set(_assignment_cst_normalise(header))-{"kind","moduleKeyword","name","ports","semi"}:
        raise ValueError("unsupported module header authority")
    ports=header.get("ports")
    if reference and ports is None:
        return
    if not isinstance(ports,Mapping) or ports.get("kind")!="AnsiPortList":
        raise ValueError("only ordinary ANSI ports are supported")
    direction=None
    for port in ports.get("ports",[]):
        if port.get("kind")=="Comma":continue
        if port.get("kind")!="ImplicitAnsiPort" or set(_assignment_cst_normalise(port))!={"kind","header","declarator"}:
            raise ValueError("unknown port/alias/interface authority")
        hdr=port["header"]
        if hdr.get("kind") not in ("VariablePortHeader","NetPortHeader"):
            raise ValueError("nonordinary port header")
        if set(_assignment_cst_normalise(hdr))-{"kind","direction","dataType","netType"}:
            raise ValueError("unsupported port qualifiers")
        if "direction" in hdr:direction=hdr["direction"].get("kind")
        if direction not in ("InputKeyword","OutputKeyword"):
            raise ValueError("ref/inout/unknown port direction")
        if "netType" in hdr and hdr["netType"].get("kind")!="WireKeyword":
            raise ValueError("nonordinary net port")
        _ordinary_declaration_type(hdr["dataType"]);_ordinary_declarator(port["declarator"])


def _ordinary_module_member(member):
    if member.get("kind") not in ("DataDeclaration","NetDeclaration"):
        raise ValueError("additional module member/driver or unknown authority")
    allowed={"kind","type","declarators","semi","netType"}
    if set(_assignment_cst_normalise(member))-allowed:
        raise ValueError("nonordinary declaration qualifiers")
    if "netType" in member and member["netType"].get("kind")!="WireKeyword":
        raise ValueError("unsupported net declaration")
    _ordinary_declaration_type(member["type"])
    ds=member.get("declarators")
    if not isinstance(ds,list) or not ds:
        raise ValueError("unknown declaration list")
    for decl in ds:
        if decl.get("kind")!="Comma":_ordinary_declarator(decl)


def _direct_source_assignments(document, top, *, reference=False, roots=None):
    """One direct edge-triggered top procedure; nested/override scope is unmeasured."""
    # Reuse the existing native single-tree, unique top and directive checks.
    _native_source_process_counts(document, top)
    root = document["syntaxTrees"][0]["root"]
    module = next(m for m in root["members"] if m.get("kind") == "ModuleDeclaration"
                  and m["header"]["name"]["text"] == top)
    if len(root["members"]) != 1 or (reference and len(module["members"]) != 1):
        raise ValueError("one direct module scope is required; other modules or global authorities unsupported")
    def reject_attributes(value):
        if isinstance(value, Mapping):
            if ("attribute" in str(value.get("kind", "")).lower()
                    or any("attribute" in key.lower() for key in value)):
                raise ValueError("native source attributes are unsupported")
            for child in value.values(): reject_attributes(child)
        elif isinstance(value, list):
            for child in value: reject_attributes(child)
    reject_attributes(module)
    _ordinary_module_header(module["header"], reference=reference)
    observations = []
    initial_roots = set()
    for member in module["members"]:
        kind = member.get("kind")
        if kind == "InitialBlock" and not reference:
            # Permit only simple literal startup assignments, not a timed,
            # conditional or repeating initial override of the clocked process.
            body = member.get("statement", {})
            items = body.get("items") if body.get("kind") == "SequentialBlockStatement" else [body]
            if not isinstance(items, list):
                raise ValueError("unsupported initialization scope")
            for item in items:
                expr = item.get("expr", {}) if item.get("kind") == "ExpressionStatement" else {}
                if (expr.get("kind") not in _ASSIGNMENT_KINDS
                        or expr.get("right", {}).get("kind") not in (
                            "IntegerLiteralExpression", "IntegerVectorExpression")):
                    raise ValueError("only direct literal startup initialization is supported")
                lhs = _assignment_lhs_root(expr["left"])
                if (set(_assignment_cst_normalise(expr)) != {"kind","left","operatorToken","right"}
                        or expr["operatorToken"]["text"] != ("<=" if expr["kind"]=="NonblockingAssignmentExpression" else "=")):
                    raise ValueError("compound/unknown startup assignment")
                if lhs in initial_roots:
                    raise ValueError("multiple initial assignments to one register are unsupported")
                initial_roots.add(lhs)
            continue
        if kind not in ("AlwaysBlock", "AlwaysFFBlock"):
            _ordinary_module_member(member)
            continue
        direct = member.get("statement", {})
        if direct.get("kind") != "TimingControlStatement":
            raise ValueError("source assignment observation requires direct clocked procedure")
        timing = direct.get("timingControl", {})
        if (timing.get("kind") != "EventControlWithExpression"
                or timing.get("expr", {}).get("kind") != "ParenthesizedEventExpression"
                or timing["expr"].get("expr", {}).get("kind") != "SignalEventExpression"
                or set(timing["expr"]["expr"]) != {"kind", "edge", "expr"}
                or timing["expr"]["expr"].get("expr", {}).get("kind") != "IdentifierName"
                or timing["expr"]["expr"].get("edge", {}).get("kind") not in ("PosEdgeKeyword", "NegEdgeKeyword")):
            raise ValueError("source assignment observation needs one explicit edge event")
        body = direct.get("statement", {})
        items = body.get("items") if body.get("kind") == "SequentialBlockStatement" else [body]
        if not isinstance(items, list):
            raise ValueError("unsupported procedure body")
        seq = []
        relevant_indices = []
        for item_index,item in enumerate(items):
            expr = item.get("expr", {}) if item.get("kind") == "ExpressionStatement" else {}
            if expr.get("kind") not in _ASSIGNMENT_KINDS:
                raise ValueError("nested, conditional, or non-assignment direct scope is unsupported")
            _pure_assignment_rhs(expr["right"])
            if set(_assignment_cst_normalise(expr)) != {"kind","left","operatorToken","right"}:
                raise ValueError("unknown assignment form")
            expected_operator = "<=" if expr["kind"]=="NonblockingAssignmentExpression" else "="
            if expr["operatorToken"]["text"] != expected_operator:
                raise ValueError("compound/unknown assignment operator")
            lhs = _assignment_lhs_root(expr["left"])
            if roots is not None and lhs not in roots and expr["kind"]!="NonblockingAssignmentExpression":
                raise ValueError("unrelated blocking assignment may alter required sequence operands")
            if roots is None or lhs in roots:
                seq.append(_assignment_cst_normalise(expr))
                relevant_indices.append(item_index)
        if seq and relevant_indices != list(range(relevant_indices[0],relevant_indices[0]+len(relevant_indices))):
            raise ValueError("required ordered source assignments are not contiguous")
        if seq:
            observations.append({"timing": _assignment_cst_normalise(timing), "assignments": seq})
    if len(observations) != 1:
        raise ValueError("source assignment roots do not identify one direct top-level procedure")
    return observations[0]


def run_structural_contract(
    candidate_path: Path,
    declaration: Any,
    *,
    original_source: Optional[str],
    requirement_sources: Optional[Mapping[str, str]] = None,
    timeout: int = 300,
    require_header_preservation: bool = False,
    runtime_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Replay a source-bound structural observation with a fixed Yosys recipe.

    The author declares cell-type expectations or selects the exact public
    header's native port metadata, but cannot provide a Yosys script, mapping,
    or invented port ranges. Absent structure is handled as not applicable
    by the outer consumer; ambiguous declared scope is blocking NOT_MEASURED.
    """
    report: Dict[str, Any] = {
        "schema": SCHEMA_STRUCTURAL, "verdict": "PASS",
        "abstraction": STRUCTURAL_ABSTRACTION, "findings": [],
    }

    def finish(verdict: str, code: str, message: str) -> Dict[str, Any]:
        report["verdict"] = verdict
        report["findings"].append({"code": code, "message": message})
        return report

    if not isinstance(declaration, Mapping) or declaration.get("schema") not in (
            SCHEMA_STRUCTURAL, SCHEMA_PROMPT_STRUCTURAL):
        return finish("REFUSED", "STRUCTURAL_SCHEMA_UNSUPPORTED",
                      "unsupported or missing native structural contract schema")
    report["schema"] = declaration["schema"]
    if any(key in declaration for key in ("script", "command", "passes")):
        return finish("REFUSED", "STRUCTURAL_COMMAND_INJECTION_REFUSED",
                      "structural authors cannot provide a Yosys script, command, or pass list")
    port_scope = declaration.get("scope") == "top_module_ports"
    process_scope = declaration.get("scope") == "top_module_source_processes"
    abstraction = SOURCE_PROCESS_ABSTRACTION if process_scope else STRUCTURAL_ABSTRACTION
    if declaration.get("abstraction") != abstraction or declaration.get("scope") not in (
            "top_module_cells", "top_module_ports", "top_module_source_processes"):
        return finish("NOT_MEASURED", "STRUCTURAL_SCOPE_AMBIGUOUS",
                      "structural scope and native abstraction must match")
    report["abstraction"] = abstraction
    prompt_only = declaration.get("schema") == SCHEMA_PROMPT_STRUCTURAL
    if process_scope and not prompt_only:
        return finish("NOT_MEASURED", "STRUCTURAL_SCOPE_AMBIGUOUS",
                      "source process observation requires a bound public prompt")
    if port_scope and not prompt_only:
        return finish("NOT_MEASURED", "STRUCTURAL_SCOPE_AMBIGUOUS",
                      "port observation requires a unique source-bound public prompt header")
    if prompt_only:
        report["schema"] = SCHEMA_PROMPT_STRUCTURAL
        if (original_source is not None or "source_path" in declaration
                or "source_sha256" in declaration):
            return finish("REFUSED", "STRUCTURAL_BINDING_CONFLICT",
                          "prompt-only structure cannot claim supplied RTL preservation")
        if _safe_path(declaration.get("candidate_path")) is None:
            return finish("REFUSED", "STRUCTURAL_CANDIDATE_PATH_INVALID",
                          "prompt-only structure requires an exact relative candidate_path")
    else:
        source_path = _safe_path(declaration.get("source_path"))
        if source_path is None or original_source is None:
            return finish("REFUSED", "STRUCTURAL_SOURCE_MISSING",
                          "structural proof lacks its exact original source")
        if declaration.get("source_sha256") != sha256_text(original_source):
            return finish("REFUSED", "STRUCTURAL_SOURCE_HASH_MISMATCH",
                          "structural contract original source hash is stale or wrong")

    candidate_path = Path(candidate_path).resolve()
    try:
        candidate_source = candidate_path.read_text(errors="replace")
    except OSError as exc:
        return finish("REFUSED", "STRUCTURAL_CANDIDATE_MISSING", str(exc))
    candidate_hash = sha256_text(candidate_source)
    if declaration.get("candidate_sha256") != candidate_hash:
        return finish("REFUSED", "STRUCTURAL_CANDIDATE_HASH_MISMATCH",
                      "structural contract candidate hash is stale or wrong")

    requirement = declaration.get("requirement_source")
    if not isinstance(requirement, Mapping):
        return finish("NOT_MEASURED", "STRUCTURAL_REQUIREMENT_AMBIGUOUS",
                      "structural scope lacks a source-bound requirement")
    requirement_path = _safe_path(requirement.get("path"))
    if prompt_only and requirement_path != "input/phase1_prompt.md":
        return finish("REFUSED", "STRUCTURAL_REQUIREMENT_PATH_INVALID",
                      "prompt-only structure must bind the canonical public prompt")
    requirement_text = (requirement_sources or {}).get(requirement_path or "")
    quote = requirement.get("quote")
    if (requirement_path is None or requirement_text is None
            or not isinstance(quote, str) or not quote.strip()):
        return finish("NOT_MEASURED", "STRUCTURAL_REQUIREMENT_AMBIGUOUS",
                      "structural requirement path and exact nonempty quote are required")
    if requirement.get("sha256") != sha256_text(requirement_text):
        return finish("REFUSED", "STRUCTURAL_REQUIREMENT_HASH_MISMATCH",
                      "structural requirement source hash is stale or wrong")
    if requirement.get("quote_sha256") != sha256_text(quote) or requirement_text.count(quote) != 1:
        return finish("NOT_MEASURED", "STRUCTURAL_REQUIREMENT_AMBIGUOUS",
                      "structural requirement quote is stale, absent, or ambiguous")

    header_source = None
    if port_scope:
        # This lexer does not consume escaped identifiers. Inspect raw source
        # before masking: an escaped name can contain comment/string tokens
        # that would otherwise hide a later author-written metadata attribute.
        if "\\" in candidate_source or "\\" in requirement_text:
            return finish("NOT_MEASURED", "STRUCTURAL_PORT_METADATA_UNTRUSTED",
                          "port metadata proof does not support raw backslashes in candidate or requirement source")
        facts = prompt_rtl_source_facts(requirement_text)
        if facts["kind"] != "HEADER_ONLY":
            return finish("NOT_MEASURED", "STRUCTURAL_PROMPT_SOURCE_UNSUPPORTED",
                          "port observation requires one unique header-only public prompt")
        if (declaration.get("prompt_header_preservation") != prompt_header_preservation(facts)
                or quote != facts["header"] or declaration.get("top") != facts["module"]):
            return finish("REFUSED", "STRUCTURAL_PROMPT_HEADER_UNBOUND",
                          "port observation must bind the exact original header, quote, hashes and module")
        # Default-parameter elaboration cannot stand for an unspecified public
        # configuration space. Keep this first interface ABI unparameterized.
        if "#" in _header_tokens(facts["header"]):
            return finish("NOT_MEASURED", "STRUCTURAL_PROMPT_SOURCE_UNSUPPORTED",
                          "parameterized header ports require a public configuration contract")
        # Native declaration attributes (notably single_bit_vector) are also
        # writable source attributes. Do not credit them when explicit or
        # preprocessed attributes could override the frontend's own facts.
        import module_port_audit as audit
        try:
            candidate_mask = audit.lexical_mask(candidate_source)
            attributes_masked = audit.lexical_mask(candidate_mask, attributes=True)
        except ValueError as exc:
            return finish("NOT_MEASURED", "STRUCTURAL_PORT_METADATA_UNTRUSTED", str(exc))
        if candidate_mask != attributes_masked or "`" in candidate_mask:
            return finish("NOT_MEASURED", "STRUCTURAL_PORT_METADATA_UNTRUSTED",
                          "port metadata proof does not support candidate attributes or preprocessing")
        header_source = facts["header"] + "\nendmodule\n"
        report["prompt_header_preservation"] = prompt_header_preservation(facts)
        report["requirement_source"] = dict(requirement)
        report["candidate_sha256"] = candidate_hash
        report["scope"] = "top_module_ports"
        if require_header_preservation:
            header = validate_prompt_header(candidate_source, requirement_text,
                declaration.get("prompt_header_preservation"), top=declaration.get("top"),
                require_header=True)
            if header["verdict"] != "PASS":
                report.update(verdict=header["verdict"], findings=header["findings"])
                return report
    elif prompt_only:
        header = validate_prompt_header(candidate_source, requirement_text,
            declaration.get("prompt_header_preservation"), top=declaration.get("top"))
        if header["verdict"] != "PASS":
            report.update(verdict=header["verdict"], findings=header["findings"])
            return report
        if header.get("schema"):
            report["prompt_header_preservation"] = header

    top = declaration.get("top")
    if not isinstance(top, str) or not _IDENT.fullmatch(top):
        return finish("NOT_MEASURED", "STRUCTURAL_SCOPE_AMBIGUOUS",
                      "structural contract lacks one legal top module")
    if process_scope:
        from design_one_shot_runner import _phase1_declared_module_name
        if _phase1_declared_module_name(requirement_text) != top:
            return finish("NOT_MEASURED", "STRUCTURAL_SCOPE_AMBIGUOUS",
                          "source process observation requires the uniquely declared original-input top")
    expectations = declaration.get("expectations")
    if not isinstance(expectations, Mapping):
        return finish("NOT_MEASURED", "STRUCTURAL_EXPECTATION_AMBIGUOUS",
                      "structural contract lacks typed expectations")
    if port_scope and (set(expectations) != {"ports_from_prompt_header"}
                       or expectations["ports_from_prompt_header"] is not True):
        return finish("REFUSED", "STRUCTURAL_EXPECTATION_AMBIGUOUS",
                      "port expectations must derive exclusively from the bound original header")
    assignment_source = None
    if process_scope and "exact_ordered_assignment_quotes" in expectations:
        try:
            assignment_source = _assignment_reference_source(expectations, requirement_text, quote)
        except (ValueError, KeyError, TypeError) as exc:
            return finish("NOT_MEASURED", "STRUCTURAL_EXPECTATION_AMBIGUOUS", str(exc))
    if process_scope and assignment_source is None:
        process_counts = expectations.get("exact_process_counts")
        if (set(expectations) != {"exact_process_counts"}
                or not isinstance(process_counts, Mapping) or not process_counts
                or any(name not in (*_PROCESS_KINDS.values(), "always_family")
                       or type(count) is not int or count < 0
                       for name, count in process_counts.items())):
            return finish("NOT_MEASURED", "STRUCTURAL_EXPECTATION_AMBIGUOUS",
                          "source process expectations require typed exact nonnegative counts")
        family_kinds = {name for name in _PROCESS_KINDS.values() if name.startswith("always")}
        stated_kinds = family_kinds & set(process_counts)
        stated_total = sum(process_counts[kind] for kind in stated_kinds)
        if "always_family" in process_counts and (
                stated_total > process_counts["always_family"] or
                (stated_kinds == family_kinds and stated_total != process_counts["always_family"])):
            return finish("REFUSED", "STRUCTURAL_EXPECTATION_CONTRADICTORY",
                          "always_family count conflicts with its declared constituent counts")
    required = expectations.get("required_cell_types")
    forbidden = expectations.get("forbidden_cell_types")
    allow_other = expectations.get("allow_other_cell_types")
    if not port_scope and not process_scope and (not isinstance(required, Mapping) or not required
            or any(not isinstance(name, str) or not name.startswith("$")
                   or not isinstance(count, int) or isinstance(count, bool) or count < 1
                   for name, count in required.items())
            or not isinstance(forbidden, list)
            or any(not isinstance(name, str) or not name.startswith("$") for name in forbidden)
            or not isinstance(allow_other, bool)):
        return finish("NOT_MEASURED", "STRUCTURAL_EXPECTATION_AMBIGUOUS",
                      "cell expectations require positive minima, a forbidden list, and allow_other_cell_types")
    if not port_scope and not process_scope and set(required) & set(forbidden):
        return finish("REFUSED", "STRUCTURAL_EXPECTATION_CONTRADICTORY",
                      "a cell type cannot be both required and forbidden")

    image, unavailable = _structural_image(runtime_root or candidate_path, timeout)
    if image is None:
        return finish("NOT_MEASURED", "STRUCTURAL_TOOL_UNAVAILABLE",
                      unavailable or "native structural runtime is unavailable")

    docker = str(Path(shutil.which("docker") or "docker").resolve())
    script = (f"read_verilog -sv /work/candidate.sv; "
              f"hierarchy -check -top {top}; proc; opt; "
              "write_json /out/rtlil.json")
    if process_scope:
        # Native parser only; included sources cannot enter this single-file proof.
        tool_args = ["slang", "--parse-only", "--max-include-depth", "0",
                     "--cst-json-mode", "full", "--cst-json",
                     "/out/source_cst.json", "/work/candidate.sv"]
        script = " ".join(tool_args)
    else:
        if port_scope:
            script += ("; design -reset; read_verilog -sv /work/prompt_header.sv; "
                       f"hierarchy -check -top {top}; proc; opt; "
                       "write_json /out/prompt_header.json")
        tool_args = ["yosys", "-Q", "-p", script]
    with tempfile.TemporaryDirectory(prefix="rtl_structural_") as temp_dir:
        root = Path(temp_dir)
        frozen = root / "candidate.sv"
        output = root / "out"
        output.mkdir()
        frozen.write_text(candidate_source)
        header_mount = []
        if header_source is not None:
            frozen_header = root / "prompt_header.sv"
            frozen_header.write_text(header_source)
            header_mount = ["-v", f"{frozen_header}:/work/prompt_header.sv:ro"]
        memory = "2g" if port_scope or process_scope else "4g"
        command = [
            docker, "run", *_vtmp.docker_mounts(), "--rm", "--pull=never", "--user", f"{os.getuid()}:{os.getgid()}",
            "--cpus=2", f"--memory={memory}",
            "--pids-limit=128", "--network=none", "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "-v", f"{frozen}:/work/candidate.sv:ro",
            *header_mount, "-v", f"{output}:/out:rw", image,
            "--skip", *tool_args,
        ]
        try:
            # Keep the selected image's tool environment and this job's limits.
            import librelane_contract as launch
            command = launch._image_tool_argv(command, image=image)
            completed = _pr.run(
                command, capture_output=True, text=True,
                hard_ceiling_s=float(max(timeout, 1)))
        except (subprocess.TimeoutExpired, _pr.Stalled) as exc:
            report["execution"] = {"command": command, "returncode": 124,
                                   "stdout": exc.stdout or "", "stderr": exc.stderr or ""}
            return finish("NOT_MEASURED", "STRUCTURAL_PROOF_TIMEOUT",
                          "native structural proof timed out")
        except (OSError, subprocess.SubprocessError, launch.Refusal) as exc:
            return finish("NOT_MEASURED", "STRUCTURAL_TOOL_UNAVAILABLE", str(exc))
        report["execution"] = {
            "command": command, "returncode": completed.returncode,
            "stdout": completed.stdout, "stderr": completed.stderr,
            "script": script, "script_sha256": sha256_text(script),
            "candidate_sha256": candidate_hash, "image": image,
            "limits": {"cpus": 2, "memory": memory,
                       "timeout_seconds": min(max(timeout, 1), 300),
                       "network": "none"},
        }
        if completed.returncode != 0:
            return finish(
                "NOT_MEASURED", "STRUCTURAL_PROOF_EXECUTION_UNMEASURED",
                (completed.stderr or completed.stdout or "yosys failed").strip()[-1200:])
        if sha256_text(frozen.read_text(errors="replace")) != candidate_hash:
            return finish("REFUSED", "STRUCTURAL_CANDIDATE_CHANGED_DURING_EXECUTION",
                          "frozen structural input changed during native proof")
        if header_source is not None and frozen_header.read_text() != header_source:
            return finish("REFUSED", "STRUCTURAL_PROMPT_HEADER_UNBOUND",
                          "frozen original header changed during native proof")
        try:
            if process_scope:
                native_json = (output / "source_cst.json").read_text()
                report["execution"]["source_cst_json_sha256"] = sha256_text(native_json)
                if assignment_source is not None:
                    prompt_frozen = root / "prompt_assignments.sv"
                    prompt_out = root / "prompt_assignment_out"
                    prompt_out.mkdir()
                    prompt_frozen.write_text(assignment_source)
                    prompt_command = [
                        (f"{prompt_frozen}:/work/candidate.sv:ro" if arg == f"{frozen}:/work/candidate.sv:ro"
                         else f"{prompt_out}:/out:rw" if arg == f"{output}:/out:rw" else arg)
                        for arg in command]
                    try:
                        prompt_completed = _pr.run(prompt_command, capture_output=True, text=True,
                                                   hard_ceiling_s=float(max(timeout, 1)))
                    except (subprocess.TimeoutExpired, _pr.Stalled) as exc:
                        report["execution"]["prompt_assignment_parse"] = {
                            "command": prompt_command, "returncode": 124,
                            "stdout": exc.stdout or "", "stderr": exc.stderr or "",
                            "source_sha256": sha256_text(assignment_source)}
                        return finish("NOT_MEASURED", "STRUCTURAL_PROOF_TIMEOUT",
                                      "native public assignment parser timed out")
                    except (OSError, subprocess.SubprocessError) as exc:
                        return finish("NOT_MEASURED", "STRUCTURAL_TOOL_UNAVAILABLE", str(exc))
                    report["execution"]["prompt_assignment_parse"] = {
                        "command": prompt_command, "returncode": prompt_completed.returncode,
                        "stdout": prompt_completed.stdout, "stderr": prompt_completed.stderr,
                        "source_sha256": sha256_text(assignment_source)}
                    if prompt_completed.returncode != 0:
                        return finish("NOT_MEASURED", "STRUCTURAL_PROOF_EXECUTION_UNMEASURED",
                                      "native parser could not parse explicit public assignment fragments")
                    if prompt_frozen.read_text() != assignment_source or frozen.read_text(errors="replace") != candidate_source:
                        return finish("REFUSED", "STRUCTURAL_CANDIDATE_CHANGED_DURING_EXECUTION",
                                      "frozen structural inputs changed during native proof")
                    prompt_json = (prompt_out / "source_cst.json").read_text()
                    report["execution"]["prompt_assignment_parse"]["source_cst_json_sha256"] = sha256_text(prompt_json)
                    expected = _direct_source_assignments(json.loads(prompt_json), _ASSIGNMENT_REFERENCE_TOP, reference=True)
                    if len(expected["assignments"]) != len(expectations["exact_ordered_assignment_quotes"]):
                        return finish("NOT_MEASURED", "STRUCTURAL_EXPECTATION_AMBIGUOUS",
                                      "public fragments did not parse as one direct assignment each")
                    roots = {_assignment_lhs_root(expr["left"]) for expr in expected["assignments"]}
                    observed = _direct_source_assignments(json.loads(native_json), top, roots=roots)
                    report["observation"] = {"top": top, **observed}
                    report["expected_observation"] = {"assignments": expected["assignments"]}
                    if "exact_event_control_quote" in expectations:
                        report["expected_observation"]["timing"] = expected["timing"]
                        report["observation"]["timing_scope"] = "explicit_public_event_control"
                        if observed["timing"] != expected["timing"]:
                            return finish("FAIL", "STRUCTURAL_CONTRACT_VIOLATION",
                                          "native event control differs from the exact public event control")
                    else:
                        # Synthetic reference clock is parser scaffolding; the
                        # independent executable challenge owns source timing.
                        report["observation"]["timing_scope"] = "source_syntax_only"
                    if observed["assignments"] != expected["assignments"]:
                        return finish("FAIL", "STRUCTURAL_CONTRACT_VIOLATION",
                                      "native direct ordered source assignments differ from the exact public fragments")
                    return report
                observed = _native_source_process_counts(json.loads(native_json), top)
                report["observation"] = {"top": top, "source_process_counts": observed}
                for kind, expected in process_counts.items():
                    if observed[kind] != expected:
                        report["verdict"] = "FAIL"
                        report["findings"].append({"code": "STRUCTURAL_CONTRACT_VIOLATION",
                            "message": f"{kind} source process count {observed[kind]} differs from {expected}"})
                return report
            native_json = (output / "rtlil.json").read_text()
            netlist = json.loads(native_json)
            if port_scope:
                header_json = (output / "prompt_header.json").read_text()
                expected_module = json.loads(header_json)["modules"][top]
                candidate_module = netlist["modules"][top]
                observed = _native_port_observation(candidate_module)
                expected = _native_port_observation(expected_module)
                report["execution"].update(rtlil_json_sha256=sha256_text(native_json),
                    prompt_header_json_sha256=sha256_text(header_json),
                    prompt_header_source_sha256=sha256_text(header_source))
                report["observation"] = {"top": top, **observed}
                report["expected_observation"] = {"top": top, **expected}
                report["native_port_metadata"] = {
                    label: {"ports": module["ports"], "netnames": {
                        name: module["netnames"][name] for name in module["ports"]}}
                    for label, module in (("candidate", candidate_module), ("prompt_header", expected_module))}
                if observed != expected:
                    return finish("FAIL", "STRUCTURAL_CONTRACT_VIOLATION",
                                  "native port declarations differ from the bound original header")
                return report
            cells = netlist["modules"][top].get("cells", {})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            return finish("NOT_MEASURED", "STRUCTURAL_OUTPUT_INVALID", str(exc))

    counts: Dict[str, int] = {}
    for cell in cells.values():
        cell_type = cell.get("type") if isinstance(cell, Mapping) else None
        if isinstance(cell_type, str):
            counts[cell_type] = counts.get(cell_type, 0) + 1
    report["observation"] = {"top": top, "cell_type_counts": dict(sorted(counts.items()))}
    violations = []
    for cell_type, minimum in required.items():
        if counts.get(cell_type, 0) < minimum:
            violations.append(f"{cell_type} count {counts.get(cell_type, 0)} is below {minimum}")
    for cell_type in forbidden:
        if counts.get(cell_type, 0):
            violations.append(f"forbidden {cell_type} count is {counts[cell_type]}")
    if not allow_other:
        extras = sorted(set(counts) - set(required))
        if extras:
            violations.append("undeclared cell types present: " + ", ".join(extras))
    if violations:
        report["verdict"] = "FAIL"
        report["findings"].extend(
            {"code": "STRUCTURAL_CONTRACT_VIOLATION", "message": item}
            for item in violations)
    return report


def load_json(value: Any) -> Any:
    if isinstance(value, (str, Path)):
        def reject_duplicates(pairs):
            out = {}
            for key, item in pairs:
                if key in out:
                    raise ValueError(f"duplicate JSON key: {key}")
                out[key] = item
            return out
        return json.loads(
            Path(value).read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicates,
            parse_constant=lambda token: (_ for _ in ()).throw(
                ValueError(f"non-finite JSON constant: {token}")))
    return value


def validate_normal_repair_contract(
    original: Mapping[str, str],
    emitted: Mapping[str, str],
    contract: Any,
    *,
    candidate_path: Optional[Path] = None,
    original_source: Optional[str] = None,
    top: Optional[str] = None,
    requirement_sources: Optional[Mapping[str, str]] = None,
    require: bool = True,
    runtime_root: Optional[Path] = None,
    run_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Single blocking consumer binding declared proofs before an emit is accepted.

    Any REFUSED, FAIL, or NOT_MEASURED result is returned to the caller as a
    non-accepted completion; legacy projects may omit the contract only when
    ``require`` is false.
    """
    if contract is None:
        return {"verdict": "REFUSED" if require else "NOT_MEASURED",
                "findings": [{"code": "DECLARATION_MISSING",
                              "message": "normal repair consumer has no contract"}]}
    if not isinstance(contract, Mapping):
        return {"verdict": "REFUSED", "findings": [{"code": "DECLARATION_REFUSED",
                                                      "message": "normal repair contract is not an object"}]}
    if contract.get("schema") == SCHEMA_HEADER_COMPLETION:
        if original or candidate_path is None:
            return {"verdict": "REFUSED", "findings": [{
                "code": "HEADER_COMPLETION_SOURCE_CONFLICT",
                "message": "header completion needs source-verified prompt-only input and one exact candidate"}]}
        return validate_header_completion(candidate_path, contract,
            (requirement_sources or {}).get("input/phase1_prompt.md", ""))
    preservation = contract.get("preservation", contract.get("preservation_declaration"))
    matrix = contract.get("elaboration_matrix", contract.get("public_elaboration_matrix"))
    structural = contract.get("structural", contract.get("native_structural_contract"))
    if preservation is None and matrix is None and structural is None:
        return {"verdict": "REFUSED", "findings": [{"code": "DECLARATION_INCOMPLETE",
                                                      "message": "normal repair contract declares no preservation, elaboration, or structural proof"}]}
    result: Dict[str, Any] = {"verdict": "PASS", "preservation": None, "elaboration_matrix": None,
                              "structural": None, "findings": []}
    preservation_required = bool(contract.get("require_preservation", preservation is not None))
    if preservation is not None or preservation_required:
        result["preservation"] = validate_preservation_declaration(
            original, emitted, preservation, require=preservation_required)
        if result["preservation"]["verdict"] != "PASS":
            result["verdict"] = result["preservation"]["verdict"]
            result["findings"].extend(result["preservation"].get("findings", []))
    if matrix is not None:
        if candidate_path is None or not top:
            result["elaboration_matrix"] = {"verdict": "REFUSED", "findings": [
                {"code": "MATRIX_INPUT_MISSING", "message": "matrix consumer lacks candidate path or top"}]}
        else:
            result["elaboration_matrix"] = run_elaboration_matrix(
                candidate_path, top, matrix, original_source=original_source,
                runtime_root=runtime_root, run_root=run_root)
        if result["elaboration_matrix"]["verdict"] != "PASS" and result["verdict"] == "PASS":
            result["verdict"] = result["elaboration_matrix"]["verdict"]
        result["findings"].extend(result["elaboration_matrix"].get("findings", []))
    elif require and contract.get("require_elaboration_matrix"):
        result["verdict"] = "REFUSED"
        result["findings"].append({"code": "MATRIX_MISSING", "message": "public elaboration matrix is required"})
    if structural is not None:
        if candidate_path is None:
            result["structural"] = {"verdict": "REFUSED", "findings": [{
                "code": "STRUCTURAL_INPUT_MISSING",
                "message": "structural consumer lacks an exact candidate path"}]}
        else:
            result["structural"] = run_structural_contract(
                candidate_path, structural, original_source=original_source,
                requirement_sources=requirement_sources, require_header_preservation=True,
                runtime_root=runtime_root)
        if result["structural"]["verdict"] != "PASS" and result["verdict"] == "PASS":
            result["verdict"] = result["structural"]["verdict"]
        result["findings"].extend(result["structural"].get("findings", []))
    return result
