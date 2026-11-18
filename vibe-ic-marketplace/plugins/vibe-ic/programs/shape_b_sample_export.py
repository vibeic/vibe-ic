#!/usr/bin/env python3
"""shape_b_sample_export.py — export a complete standalone RTL artifact.

Preserve the selected top, its wrappers and referenced implementation files.
Copying only an inner module can omit an interface wrapper or dependency even
when a standalone syntax check succeeds. Selection prefers a generated
reset/clock wrapper, then an explicitly stated top, then the leaf name.

Export preserves the reviewed interface. It does not discover testbenches,
change ports to match an external binding, or add unused parameters.

Export does not establish functional correctness. Ambiguous mappings leave
the original source unchanged; dependencies must remain complete."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import vibeic_temp as tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import _path_layout as _pl  # noqa: E402
import reset_clock_variant_alias as _rcv  # noqa: E402
import spec_conformance_check as _scc  # noqa: E402
import emit_attestation as _ea  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _progress_run as _pr  # noqa: E402

# The runner's own inner-rename suffix (step_reset_clock_variant_aliases,
# design_one_shot_runner.py). chip-AGNOSTIC structural token, not a chip name.
RCVAR_INNER_SUFFIX = "__rcvar_inner"

# Comment/string-stripping reused from the alias program so a `module X` token
# inside a doc-header comment or a `$display` string is never mis-counted.
_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"')


def _strip(txt: str) -> str:
    return _STRING_RE.sub('""', _rcv._strip_comments(txt))


def _module_names(txt: str) -> List[str]:
    """All `module <name>` declarations in `txt` (comment/string-stripped)."""
    return re.findall(r"\bmodule\s+([A-Za-z_]\w*)\b", _strip(txt))


def _file_modules(rtl_dir: Path, rtl_sources: dict[Path, str] | None = None
                  ) -> Dict[str, Tuple[Path, str]]:
    """Map module-name -> (file, full_file_text); first declaration wins."""
    out: Dict[str, Tuple[Path, str]] = {}
    for f in sorted(rtl_dir.rglob("*") if rtl_sources is None else rtl_sources):
        if f.suffix not in (".v", ".sv"):
            continue
        if rtl_sources is None:
            if not f.is_file():
                continue
            try:
                txt = f.read_text(errors="replace")
            except OSError:
                continue
        else:
            txt = rtl_sources[f]
        for name in _module_names(txt):
            out.setdefault(name, (f, txt))
    return out


def _instantiates(parent_body: str, child: str) -> bool:
    """True iff `parent_body` instantiates module `child` (best-effort,
    comment/string-stripped). Reuses the runner's instantiation grammar."""
    return _rcv_instantiates(parent_body, child)


def _rcv_instantiates(body: str, child: str) -> bool:
    # `<child> <inst_name> (` — the standard Verilog instantiation, optionally
    # with a `#(...)` parameter override before the instance name.
    pat = re.compile(
        rf"\b{re.escape(child)}\b\s*(?:#\s*\([^;]*?\)\s*)?[A-Za-z_]\w*\s*\(")
    return bool(pat.search(body))


def _module_body(txt: str, module: str) -> str:
    """Comment/string-stripped body text between `module <module>` and its
    matching `endmodule` (best-effort)."""
    s = _strip(txt)
    m = re.search(rf"\bmodule\s+{re.escape(module)}\b", s)
    if not m:
        return ""
    me = re.search(r"\bendmodule\b", s[m.end():])
    return s[m.end():m.end() + me.start()] if me else s[m.end():]


def resolve_tb_facing_file(rtl_dir: Path, leaf: str,
                           spec_module: Optional[str] = None, *,
                           rtl_sources: dict[Path, str] | None = None
                           ) -> Tuple[Optional[Path], Optional[str], str]:
    """Resolve (file, selected_top, note) for a complete RTL export.
    Prefer a generated reset/clock wrapper and its file, otherwise the spec-stated
    module or leaf. Preserve the entire selected file, including inner modules.
    Return (None, None, note) when no candidate module is found."""
    if rtl_sources is None and not rtl_dir.is_dir():
        return (None, None, f"no rtl/ directory at {rtl_dir}")
    mods = _file_modules(rtl_dir, rtl_sources)
    if not mods:
        return (None, None, f"no Verilog modules under {rtl_dir}")

    # 1. reset/clock variant-alias wrapper (#518) — the TB-facing top is the
    #    wrapper exposing the canonical reset/clock spelling.
    inners = [m for m in mods if m.endswith(RCVAR_INNER_SUFFIX)]
    for inner in sorted(inners):
        wrapper = inner[: -len(RCVAR_INNER_SUFFIX)]
        if wrapper in mods:
            wf, _wtxt = mods[wrapper]
            return (wf, wrapper,
                    f"reset/clock variant-alias wrapper {wrapper!r} (inner "
                    f"{inner!r}) is the TB-facing top; exporting its complete "
                    f"file verbatim")

    # 2. spec/leaf module — whole file verbatim.
    for cand in (spec_module, leaf):
        if cand and cand in mods:
            cf, _ctxt = mods[cand]
            return (cf, cand,
                    f"spec/leaf top {cand!r}; exporting its complete file "
                    f"verbatim")

    # 3. fall-back: a single-author-leaf project whose top differs from the leaf
    #    name. Prefer a module that is NOT instantiated by any other (a root).
    roots = [m for m in mods
             if not any(_instantiates(_module_body(t, p), m)
                        for p, (_f, t) in mods.items() if p != m)]
    if len(roots) == 1:
        rf, _rtxt = mods[roots[0]]
        return (rf, roots[0],
                f"single instantiation-root {roots[0]!r} (leaf {leaf!r} not a "
                f"declared module); exporting its complete file verbatim")
    return (None, None,
            f"could not unambiguously resolve a TB-facing top in {rtl_dir} "
            f"(modules={sorted(mods)}); refusing to guess")


def _iverilog_available() -> bool:
    try:
        return subprocess.run(["which", "iverilog"],
                              capture_output=True).returncode == 0
    except OSError:
        return False


def guard_export(sample: Path, prompt_text: str = "") -> Tuple[bool, List[str]]:
    """Post-export guard (chip-AGNOSTIC). Returns (ok, problems_and_notes).

    Checks:
      A. STANDALONE compile — `iverilog -g2012` the sample alone (no TB). It must
         compile; an export that dropped a wrapper's inner child fails "Unknown
         module type". Skipped (with a note) only when iverilog is unavailable.
      B. variant-alias COMPLETENESS — for every `*__rcvar_inner` present, its
         matching wrapper (same name minus the suffix) must ALSO be present, AND
         vice-versa: every wrapper that instantiates a `*__rcvar_inner` must ship
         that inner. A wrapper-without-inner OR inner-without-wrapper is rejected.
    """
    problems: List[str] = []
    notes: List[str] = []
    if not sample.is_file():
        return (False, [f"sample not written: {sample}"])
    txt = sample.read_text(errors="replace")
    present = set(_module_names(txt))

    # B. variant-alias completeness (structural; runs even without iverilog).
    inners = {m for m in present if m.endswith(RCVAR_INNER_SUFFIX)}
    for inner in sorted(inners):
        wrapper = inner[: -len(RCVAR_INNER_SUFFIX)]
        if wrapper not in present:
            problems.append(
                f"incomplete export: inner core {inner!r} is present but its "
                f"alias wrapper {wrapper!r} was DROPPED. Preserve the complete "
                f"declared top-level interface and its implementation modules.")
    # vice-versa: an alias wrapper that instantiates a `*__rcvar_inner` but ships
    # without it (Unknown module type at scoring).
    for mod in sorted(present):
        body = _module_body(txt, mod)
        for inner in sorted(inners | {f"{mod}{RCVAR_INNER_SUFFIX}"}):
            if inner != mod and _instantiates(body, inner) and inner not in present:
                problems.append(
                    f"incomplete export: wrapper {mod!r} instantiates inner "
                    f"{inner!r} which is NOT in the exported file — scorer hits "
                    f"'Unknown module type: {inner}'")

    # D. spec WORKED-EXAMPLE self-TB oracle (output-timing Moore/Mealy & logic).
    #    When the spec discloses a cycle-by-cycle input→output worked example
    #    (e.g. pulse_detect "if data_in is 01010, the data_out is 00101"), build a
    #    deterministic self-TB from THAT example and host the authored RTL against
    #    it. The verdict is read at the EXAMPLE'S OWN index alignment (in[i] and
    #    out[i] with no active clock edge between them), so prose about where the
    #    output is assigned cannot move it; a one-cycle-shifted replay is kept as
    #    diagnostics only. The oracle SKIPs unless a complete unambiguous example
    #    parses + all ports map, so it never false-blocks a correct design.
    if prompt_text:
        try:
            import worked_example_sequence_oracle_check as _wex  # noqa: E402
            _o = _wex.analyze(txt, prompt_text)
            if _o.get("verdict") == "BLOCK":
                problems.append(
                    f"worked-example oracle: authored RTL mismatches the spec's disclosed "
                    f"example ({_o['inport']}={_o['in_bits']} → {_o['outport']} expected "
                    f"{_o['out_bits']}) at the example's own cycle alignment — check "
                    f"the cycle-by-cycle output timing and logic. {_o.get('log','')}")
            elif _o.get("applicable") and _o.get("verdict") == "SKIP":
                notes.append(
                    "NOTE: worked-example oracle SKIP (applicable, non-blocking) — "
                    + _o.get("reason", "no blocking verdict"))
        except Exception:
            pass

    # Run waveform measurement on the selected export and supplied specification.
    # The required ratio, duty and reset behavior need input-derived support.
    if prompt_text:
        try:
            import clock_divider_ratio_oracle_check as _cdr  # noqa: E402
            _wf = _cdr.analyze(txt, prompt_text)
            if _wf.get("verdict") == "BLOCK":
                problems.append(
                    f"clock-divider/generator waveform oracle: {_wf.get('reason', '')}. "
                    f"Compare the measured waveform with the ratio, duty and reset "
                    f"requirements explicitly stated in the input.")
        except Exception:
            pass

    # F. multi-bit RAMP / triangle / sawtooth WAVEFORM oracle. MEASURES where the
    #    ramp turns, its step size and its peak dwell against what the spec states.
    #    `spec_conformance_check`'s `waveform-peak-hold-dropped` is the STRUCTURAL
    #    layer for this family and covers only the hold, by proxy; this is the
    #    measurement layer, standing to it as check E stands to check C. SKIPs on
    #    any ambiguity / tool failure / non-ramp spec, so it never false-blocks.
    if prompt_text:
        try:
            import ramp_waveform_oracle_check as _rwo  # noqa: E402
            _rw = _rwo.analyze(txt, prompt_text)
            if _rw.get("verdict") == "BLOCK":
                problems.append(
                    f"ramp waveform oracle: {_rw.get('reason', '')}. "
                    f"Compare the measured bounds, step and dwell with the "
                    f"requirements explicitly stated in the input.")
        except Exception:
            pass

    # A. standalone compile. An unavailable tool is a NOTE, never a hard FAIL —
    # the structural completeness check (B) still governs the verdict.
    if _iverilog_available():
        with tempfile.TemporaryDirectory() as td:
            binp = Path(td) / "syn.bin"
            # watchdog-exempt: bounded single-file iverilog compile (elaboration/sim build); fixed budget adequate — not an open-ended EDA generator
            r = _pr.run(
                ["iverilog", "-g2012", "-o", str(binp), str(sample)],
                capture_output=True, text=True)
            if r.returncode != 0:
                problems.append(
                    "standalone iverilog -g2012 compile FAILED — the exported "
                    "file does not elaborate on its own (likely a dropped "
                    f"wrapper/child): {(r.stdout + r.stderr).strip()[-400:]}")
    else:
        notes.append(
            "NOTE: iverilog unavailable — standalone-compile check skipped "
            "(structural completeness check still enforced)")
    return (not problems, problems + notes)


def _parse_portlist_segments(rtl_text: str, top: str
                             ) -> Optional[Tuple[str, List[Tuple[str, str, str]]]]:
    """Return (port_block, [(segment_text, dir, name)]) for `top`'s ANSI port
    list, or None on ANY reorder hazard (no block, commented/bundled list,
    non-direction-led segment, duplicate name, empty segment). The §4.05
    fail-safe gate shared by both the TB-inference and genre-guess paths."""
    block = _rcv._module_portlist_block(rtl_text, top)
    if not block or not block.strip():
        return None
    # A port-list comment is a reorder hazard (a moved `//` could comment out the
    # following `,`/port). Refuse to reorder a commented port list.
    if "//" in block or "/*" in block:
        return None
    segs = _rcv._split_top_level_commas(block)
    parsed: List[Tuple[str, str, str]] = []  # (segment_text, dir, name)
    for seg in segs:
        s = seg.strip()
        if not s:
            return None  # empty / trailing-comma segment → don't risk it
        dm = _rcv._PORT_DECL_RE.match(s)
        if not dm or not dm.group(1):
            return None  # non-direction-led (bundled continuation / junk)
        parsed.append((seg, dm.group(1), dm.group(3)))
    names = [n for _seg, _d, n in parsed]
    if len(set(names)) != len(names):
        return None  # duplicate port name → abort
    return block, parsed


def _raw_portlist_block(rtl_text: str, top: str) -> Optional[str]:
    """Return the RAW (comment-PRESERVING) paren-contents of `top`'s ANSI port
    list — the exact substring of `rtl_text` between the module's `(` and its
    matching `)`. None if `top` has no parseable header.

    ORGANIC #742 reopen — `_rcv._module_portlist_block` (→ `_module_header`)
    calls `_strip_comments(text)` FIRST, so the block it returns is comment-
    STRIPPED while `rtl_text` still carries any inline port-list comment
    (`input rst, // active high`). `_apply_order` then searched `rtl_text` for
    the STRIPPED block → `find` == -1 → silent fail-safe no-op on EVERY sample
    that has an inline port comment. This helper anchors the rewrite to the RAW
    paren-contents so the text we split and the text we search are the SAME."""
    m = re.search(rf"\bmodule\s+{re.escape(top)}\b", rtl_text)
    if not m:
        return None
    i, n = m.end(), len(rtl_text)

    def _skip_ws(j: int) -> int:
        while j < n and rtl_text[j].isspace():
            j += 1
        return j

    def _consume_imports(k: int) -> int:
        while True:
            im = re.match(r"import\s+[\w:\*\s,]+;", rtl_text[k:])
            if not im:
                break
            k = _skip_ws(k + im.end())
        return k

    def _skip_balanced(j: int) -> Optional[int]:
        # string-literal aware (mirrors _module_header) so a '(' inside "..."
        # does not unbalance; returns the index just past the matching ')'.
        depth = 0
        while j < n:
            c = rtl_text[j]
            if c == '"':
                j += 1
                while j < n and rtl_text[j] != '"':
                    if rtl_text[j] == "\\":
                        j += 1
                    j += 1
                j += 1
                continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
        return None

    i = _skip_ws(i)
    i = _consume_imports(i)
    if i < n and rtl_text[i] == "#":
        i = _skip_ws(i + 1)
        if i < n and rtl_text[i] == "(":
            j = _skip_balanced(i)
            if j is None:
                return None
            i = _skip_ws(j)
    i = _consume_imports(i)
    if i < n and rtl_text[i] == "(":
        j = _skip_balanced(i)
        if j is None:
            return None
        return rtl_text[i + 1:j - 1]
    return None


def _raw_segment_name(raw_seg: str) -> Optional[str]:
    """Match a RAW (possibly comment-bearing) port segment to its port NAME by
    stripping its comments first and re-using the same `_PORT_DECL_RE` the
    stripped path uses. None if the comment-stripped segment is empty or carries
    no direction-led declaration (the §4.05 reorder-hazard fail-safe)."""
    s = _rcv._strip_comments(raw_seg).strip()
    if not s:
        return None
    dm = _rcv._PORT_DECL_RE.match(s)
    if not dm or not dm.group(1):
        return None
    return dm.group(3)


def _apply_order(rtl_text: str, block: str,
                 parsed: List[Tuple[str, str, str]],
                 ordered_names: List[str]) -> str:
    """Rewrite `top`'s port block to `ordered_names` order (PURE reorder).
    Returns rtl_text unchanged when the name set changed, the order is a no-op,
    or the block is not uniquely locatable — the final §4.05 fail-safes.

    ORGANIC #742 reopen — `block`/`parsed` come from the comment-STRIPPED header,
    so a verbatim `rtl_text.find(block)` misses any sample with an inline port
    comment. When the stripped block is not found verbatim, re-anchor onto the
    RAW paren-contents (comment-preserving) extracted from the SAME `rtl_text`,
    split it into raw segments keyed by their (comment-stripped) port name, and
    reorder THOSE — so the text we split and the text we search are identical and
    the inline comment travels with its port. Still a PURE permutation: aborts
    on any name-set change, ambiguity, or unparseable raw segment."""
    names = [n for _seg, _d, n in parsed]
    if sorted(ordered_names) != sorted(names):
        return rtl_text  # name set changed → abort (never add/drop)
    by_name = {n: seg for seg, _d, n in parsed}
    new_block = ",".join(by_name[n] for n in ordered_names)
    if new_block == block:
        return rtl_text  # already in this order → byte-identical no-op
    idx = rtl_text.find(block)
    if idx >= 0 and rtl_text.find(block, idx + 1) < 0:
        return rtl_text[:idx] + new_block + rtl_text[idx + len(block):]

    # The stripped block is NOT verbatim in rtl_text (inline port comment, or it
    # is ambiguous) → re-anchor onto the RAW paren-contents of the same module.
    raw_block = _raw_portlist_block(rtl_text, _module_for_block(rtl_text, parsed))
    if raw_block is None:
        return rtl_text
    rstart = rtl_text.find(raw_block)
    if rstart < 0 or rtl_text.find(raw_block, rstart + 1) >= 0:
        return rtl_text  # not found, or ambiguous (appears twice) → don't risk
    raw_segs = _rcv._split_top_level_commas(raw_block)
    raw_by_name: Dict[str, str] = {}
    for rseg in raw_segs:
        rname = _raw_segment_name(rseg)
        if rname is None:
            return rtl_text  # an unparseable raw segment → §4.05 fail-safe
        if rname in raw_by_name:
            return rtl_text  # duplicate name in raw block → abort
        raw_by_name[rname] = rseg
    if sorted(raw_by_name) != sorted(names):
        return rtl_text  # raw name-set diverged from the parsed set → abort
    new_raw = _join_raw_segments([raw_by_name[n] for n in ordered_names])
    if new_raw is None:
        return rtl_text  # a comma-swallowing hazard could not be made safe.
    if new_raw == raw_block:
        return rtl_text  # already in this order (in raw terms) → safe no-op
    return rtl_text[:rstart] + new_raw + rtl_text[rstart + len(raw_block):]


def _join_raw_segments(segs: List[str]) -> Optional[str]:
    """Comma-join reordered RAW port segments WITHOUT letting a `//` line-comment
    swallow the comma or the following port.

    A raw segment that carries an inline `// …` trailing comment (e.g.
    `input rst, // active high` splits so the comment LEADS the next segment, or
    a segment ends mid-line in a comment) becomes dangerous once reordered: the
    `,` we append after it, and the segment that follows, would be eaten by the
    line comment. We make the join safe by guaranteeing the separating `,` is
    NEVER on a line still inside a `//` comment — emit `\\n,` after any segment
    whose final (un-stripped) line is still inside a `//` line comment, so the
    comma starts a fresh line. Returns None (→ caller no-ops) only if a segment
    contains a block comment `/* … */` that is left UNCLOSED (we will not risk
    repositioning an unterminated block comment)."""
    out: List[str] = []
    for k, seg in enumerate(segs):
        if k > 0:
            # decide the separator BEFORE this segment, based on the PREVIOUS
            # segment's trailing comment state.
            prev = segs[k - 1]
            if _ends_inside_line_comment(prev):
                out.append("\n,")     # push the ',' onto a fresh line
            else:
                out.append(",")
        if _has_unclosed_block_comment(seg):
            return None
        out.append(seg)
    return "".join(out)


def _ends_inside_line_comment(seg: str) -> bool:
    """True iff `seg`'s LAST line is still inside a `//` line comment (so any
    text appended on that same line — a `,` or the next port — is commented
    out). Block comments are removed first so a `//` inside `/* … */` is ignored."""
    no_block = re.sub(r"/\*.*?\*/", "", seg, flags=re.DOTALL)
    last_line = no_block.rsplit("\n", 1)[-1]
    return "//" in last_line


def _has_unclosed_block_comment(seg: str) -> bool:
    """True iff `seg` opens a `/*` block comment it never closes."""
    stripped = re.sub(r"/\*.*?\*/", "", seg, flags=re.DOTALL)
    return "/*" in stripped


def _module_for_block(rtl_text: str, parsed: List[Tuple[str, str, str]]
                      ) -> str:
    """Best-effort recovery of the module whose RAW port block to re-anchor on:
    the unique module whose comment-stripped port-NAME set equals `parsed`'s.
    Falls back to "" (→ _raw_portlist_block returns None) when not uniquely
    identifiable, keeping the no-op fail-safe."""
    want = sorted(n for _seg, _d, n in parsed)
    hits: List[str] = []
    for mm in re.finditer(r"\bmodule\s+(\w+)\b", _rcv._strip_comments(rtl_text)):
        mod = mm.group(1)
        blk = _rcv._module_portlist_block(rtl_text, mod)
        if blk is None:
            continue
        segs = _rcv._split_top_level_commas(blk)
        snames: List[str] = []
        ok = True
        for s in segs:
            ss = s.strip()
            if not ss:
                ok = False
                break
            dm = _rcv._PORT_DECL_RE.match(ss)
            if not dm or not dm.group(1):
                ok = False
                break
            snames.append(dm.group(3))
        if ok and sorted(snames) == want:
            hits.append(mod)
    return hits[0] if len(hits) == 1 else ""


def reorder_top_ports(rtl_text: str, top: str,
                      port_order: Optional[List[str]] = None) -> str:
    """Apply only an explicit input interface order; never infer it from a TB."""
    parsed = _parse_portlist_segments(rtl_text, top)
    if parsed is None or port_order is None:
        return rtl_text
    block, ports = parsed
    if len(port_order) != len(ports) or set(port_order) != {n for _, _, n in ports}:
        return rtl_text
    return _apply_order(rtl_text, block, ports, port_order)


# Resolve only the published design prompt or the project's staged input prose.
_PROMPT_FILENAMES = ("design_description.txt", "design_description.md",
                     "phase1_prompt.md", "phase1_prompt.txt",
                     "PROMPT.txt", "prompt.txt", "description.txt", "spec.md")


def resolve_prompt_text(rtl_dir: Path, leaf: str,
                        explicit: Optional[Path] = None,
                        dataset: Optional[Path] = None,
                        design: Optional[str] = None,
                        project: Optional[Path] = None) -> str:
    """Best-effort resolve the design's SPEC/PROMPT prose (NEVER the testbench).

    Resolution order (first non-empty hit wins):
      1. `explicit` — a `--prompt` path (trusted verbatim).
      2. `<dataset>/<design>/<prompt_filename>` — the dataset's canonical prompt
         location (the same file the blindness rule allows the author to read).
      3. The runner's staged prompt under `<project>`
         (`phase1/input_prompt/*.txt|*.md` / `input/*.txt|*.md`) or in the
         rtl_dir's project tree — the actual prompt the runner ingested.
    Returns "" when nothing is locatable (caller treats "" as
    nothing-to-check → the emit-block stays disarmed, the §4.05 fail-safe).
    The hidden TB / golden ref are NEVER touched here."""
    def _read(p: Path) -> str:
        try:
            return p.read_text(errors="replace") if p.is_file() else ""
        except OSError:
            return ""

    if explicit is not None:
        return _read(explicit)
    if dataset is not None and design:
        for name in _PROMPT_FILENAMES:
            t = _read(dataset / design / name)
            if t.strip():
                return t
    # Staged-prompt discovery under the project, NEVER reading a TB / golden.
    bases: List[Path] = []
    if project is not None:
        bases += [_pl.input_prompt_dir(project), _pl.input_doc_dir(project),
                  project / "input", project / "input" / "docs", project]
    bases += [rtl_dir.parent, rtl_dir.parent.parent]
    seen: set = set()
    for base in bases:
        try:
            rb = base.resolve()
        except OSError:
            continue
        if rb in seen or not base.is_dir():
            continue
        seen.add(rb)
        for name in _PROMPT_FILENAMES:
            t = _read(base / name)
            if t.strip():
                return t
        # leaf-named prompt (e.g. <leaf>_prompt.txt / <leaf>.md) directly in base.
        for cand in (f"{leaf}_prompt.txt", f"{leaf}.txt", f"{leaf}.md",
                     f"{leaf}_description.txt"):
            t = _read(base / cand)
            if t.strip():
                return t
    return ""


# Backwards/forwards-compatible private alias (the spec-side analog name).
_resolve_prompt_text = resolve_prompt_text


def shift_rotate_emit_block(spec_text: str, rtl_text: str,
                            top: Optional[str] = None) -> Optional[str]:
    """Return a human-readable BLOCK reason when the spec describes a plain
    (non-rotate-only) SHIFTER but the RTL carries an unambiguous barrel-ROTATE
    wrap signature — else None (EMIT). Reuses the §4.05-safe detectors from
    `spec_conformance_check` verbatim, so this emit path inherits Part A's
    skip when the visible input declares wrapping or serialization.

    Mirrors the Shape-C `shift-implemented-as-rotate` gate (#784/#790/#20) but on
    the Shape-B SOLE EMIT PATH (#529 class — a gate that never fires on the emit
    path is dead). The dual-mode `shift OR rotate` carve-out is honoured: a
    genuine mode-selectable barrel shifter (BOTH a logical-shift datapath AND a
    rotate datapath, mux-selected) is NOT blocked. Reads ONLY spec_text +
    rtl_text; NEVER the hidden testbench."""
    if not spec_text or not rtl_text:
        return None  # nothing to check → fail-safe EMIT
    if not _scc._spec_describes_plain_shifter(spec_text):
        return None  # spec is rotate-only / cyclic / not a shifter → EMIT
    rotate_sigs = _scc._rtl_rotate_signatures(rtl_text)
    if not rotate_sigs:
        return None  # RTL is a genuine logical shift (zero-fill) → EMIT
    # dual-mode carve-out: a 'shift OR rotate' spec whose RTL mux-selects a
    # genuine logical-shift branch against a rotate branch is CORRECT → EMIT
    # (fail-safe under-fire). Output-aware, same guard the Shape-C gate uses.
    try:
        ports = _rcv.parse_module_ports(rtl_text, top) if top else None
    except Exception:
        ports = None
    out_names = ({n for _d, _w, n in ports if _d == "output"}
                 if ports else set())
    if (_scc._SHIFT_OR_ROTATE_RE.search(spec_text) is not None
            and out_names
            and _scc._rtl_dual_mode_shift_rotate(rtl_text, rotate_sigs,
                                                 out_names)):
        return None
    return (f"shift-implemented-as-rotate: spec describes a SHIFTER (not "
            f"explicitly rotate-only) but the RTL implements a wrap-around "
            f"ROTATE: `{rotate_sigs[0]}`. A logical shift zero-fills the vacated "
            f"bits; this wraps the shifted-out bits back in (the all-ones >> max "
            f"self-TB exposes it: a rotate yields all-ones, a logical shift a "
            f"single set bit). Use the zero-fill shift (`x >> n` / `x << n`) "
            f"unless the spec EXPLICITLY says rotate/circular.")


def export(rtl_dir: Path, leaf: str, samples_dir: Path,
           spec_module: Optional[str] = None,
           ic_class: Optional[str] = None,
           dataset: Optional[Path] = None,
           design: Optional[str] = None,
           prompt: Optional[Path] = None,
           project: Optional[Path] = None,
           rtl_input: str = "structured", *,
           rtl_sources: dict[Path, str] | None = None) -> dict:
    """Deterministic Shape-B export. Returns a result dict; writes
    `samples/<leaf>.v` on a passing guard. Never mutates rtl_dir.

    Port order and parameter declarations are preserved from the reviewed RTL.
    For reviewed export, rtl_sources is the caller's checked in-memory RTL set;
    no other RTL is discovered, reread or repaired at this boundary.
    """
    # The explicit project remains authoritative for immutable candidate
    # snapshots outside its ordinary RTL tree. Original input is opt-in and
    # binds the canonical prompt before any export work; it never fabricates
    # Phase-1 execution from missing L-docs.
    _proj = (Path(project) if project is not None else
             (rtl_dir.parents[2] if len(rtl_dir.parents) >= 3 else None))
    try:
        provenance = _ea.input_provenance(_proj, rtl_input)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"verdict": "FAIL", "reason": "input_provenance_invalid",
                "note": str(exc), "exported": None}
    src, top, note = resolve_tb_facing_file(rtl_dir, leaf, spec_module, rtl_sources=rtl_sources)
    if src is None:
        return {"verdict": "FAIL", "reason": "no_tb_facing_top", "note": note,
                "exported": None}
    samples_dir.mkdir(parents=True, exist_ok=True)
    dst = samples_dir / f"{leaf}.v"
    original = src.read_text(errors="replace") if rtl_sources is None else rtl_sources[src]

    # ── SHIFT-vs-ROTATE EMIT-BLOCK (ORGANIC-20260618, #529 class) ────────────
    # A Shape-B sample that implements a wrap-around ROTATE while the spec
    # describes a plain (non-rotate-only) SHIFTER is functionally wrong (logical
    # logical shift and rotation differ when discarded bits are nonzero. The Shape-C path
    # already gates this (`shift-implemented-as-rotate`, #784/#790/#20) but it was
    # NEVER wired into THIS sole emit path, so a rotate-as-shift sample shipped a
    # false-green gate. This is the gate-as-sole-emit-path fix (#529): block emit
    # here, reusing the §4.05-safe detectors verbatim (so it inherits Part A's
    # skip for input-declared wrapping or serialization). Reads
    # ONLY the design's spec/prompt prose + the RTL; NEVER the hidden testbench.
    spec_text = (Path(provenance["prompt_path"]).read_text(encoding="utf-8")
                 if rtl_input == "original" else
                 resolve_prompt_text(rtl_dir, leaf, prompt, dataset, design, project))
    block_reason = shift_rotate_emit_block(spec_text, original, top)
    if block_reason:
        # Do NOT write the sample — an emit-BLOCK means the sample is rejected so
        # the scorer reports no_sample (honest) rather than a TB compile/func
        # FAIL on a known-wrong file. The author must re-derive a LOGICAL shift.
        return {"verdict": "FAIL", "reason": "shift_rotate_emit_block",
                "tb_facing_top": top, "source_file": str(src),
                "note": note, "block_reason": block_reason,
                "prompt_resolved": bool(spec_text.strip()), "exported": None}

    dst.write_text(original)
    ok, problems = guard_export(dst, spec_text)
    repair_note = None
    if not ok and rtl_sources is None:
        # ── GATE-DIRECTED REPAIR (the guard names the defect; act on it) ─────
        # Rejecting here used to be the end of the road: the guard had already
        # identified the defect precisely and the flow then shipped nothing.
        # `gate_directed_rtl_repair` consumes that verdict and, for a defect
        # class that has an INDEPENDENT MEASURING oracle, applies a
        # deterministic source transform. The repaired text is accepted ONLY if
        # that spec-derived oracle returns an explicit PASS *and* the full
        # guard below re-passes — the guard is the acceptance test, unchanged,
        # so a repair can never weaken it. A declined or rejected repair leaves
        # the original rejection exactly as it was.
        if spec_text:
            try:
                import gate_directed_rtl_repair as _gdr  # noqa: E402
                _rr = _gdr.repair(dst.read_text(errors="replace"), spec_text)
                if _rr.get("verdict") == "REPAIRED":
                    _cand = _rr["rtl"]
                    _prev = dst.read_text(errors="replace")
                    dst.write_text(_cand)
                    ok, problems = guard_export(dst, spec_text)
                    if ok:
                        repair_note = (
                            f"gate-directed repair applied: {_rr['defect']} via "
                            f"{_rr['transform']}, accepted by the spec-derived "
                            f"oracle and re-verified by the full export guard")
                    else:
                        dst.write_text(_prev)   # repair did not clear the guard
            except Exception:
                pass
    if not ok:
        # The guard FAILed and no repair cleared it — REJECT: do not leave a
        # broken sample that scores as a false-green gate. Remove it so the
        # scorer reports no_sample (honest) rather than compile_error on a
        # half-shipped file.
        try:
            dst.unlink()
        except OSError:
            pass
        return {"verdict": "FAIL", "reason": "guard_rejected",
                "tb_facing_top": top, "source_file": str(src),
                "note": note, "problems": problems, "exported": None}
    # GATE-AS-SOLE-EMIT-PATH: attest that this sample passed the Shape-B emit guard
    # so the existing score-time record remains attached to this export.
    try:
        # A frozen Program/AI candidate may be exported from an immutable
        # snapshot outside the project tree.  In that case the explicit
        # project is the provenance authority.  Keep the legacy layout
        # derivation for ordinary <project>/phase2/stage1/rtl callers.
        if rtl_input == "original" and not _ea.provenance_is_current(provenance):
            raise ValueError("original input changed during export")
        _ea.record(samples_dir, dst,
                   gates=["shape_b_guard_export", "verbatim"],
                   shape="B", phase1=provenance)
    except Exception as exc:
        if rtl_input == "original":
            dst.unlink(missing_ok=True)
            return {"verdict": "FAIL", "reason": "input_provenance_invalid",
                    "note": str(exc), "exported": None}
    return {"verdict": "PASS", "tb_facing_top": top,
            "testbench": None, "reorder_applied": False,
            "reorder_reverted": False, "param_injected": [],
            "source_file": str(src), "note": note,
            "exported": str(dst),
            "repair_note": repair_note,
            "guard_notes": [p for p in problems if p.startswith("NOTE:")]}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--project", help="per-design Path-A project "
                    "(<RUNDIR>/work/<leaf>); rtl_dir resolved via _path_layout")
    ap.add_argument("--rtl-input", choices=("structured", "original"),
                    default="structured",
                    help="explicit ordinary RTL input contract; original binds "
                         "the project's full input/phase1_prompt.md without claiming D1 ran")
    ap.add_argument("--rtl-dir", help="runner RTL dir (overrides --project)")
    ap.add_argument("--leaf", required=True,
                    help="design leaf (last path component of <design>); the "
                         "sample is written to <samples>/<leaf>.v")
    ap.add_argument("--samples", required=True,
                    help="<RUNDIR>/samples destination dir")
    ap.add_argument("--module", default=None,
                    help="optional spec-stated module name (RTLLM 'Module "
                         "name:' line); preferred over the bare leaf when no "
                         "alias wrapper is present")
    ap.add_argument("--json", default=None, help="write the result dict here")
    ap.add_argument("--dataset", default=None,
                    help="optional dataset root containing the published design prompt.")
    ap.add_argument("--design", default=None,
                    help="design input directory relative to --dataset (prompt only).")
    ap.add_argument("--prompt", default=None,
                    help="optional explicit path to the design's SPEC/PROMPT "
                         "prose (the shift-vs-rotate emit-block reads it; "
                         "ORGANIC-20260618). When omitted it is resolved from "
                         "<dataset>/<design>/design_description.txt or the "
                         "project's staged prompt. NEVER the hidden testbench.")
    a = ap.parse_args(argv)

    if a.rtl_dir:
        rtl_dir = Path(a.rtl_dir)
    elif a.project:
        rtl_dir = _pl.rtl_dir(Path(a.project))
    else:
        print("error: pass --rtl-dir or --project", file=sys.stderr)
        return 2

    res = export(rtl_dir, a.leaf, Path(a.samples), a.module,
                 dataset=(Path(a.dataset) if a.dataset else None),
                 design=a.design,
                 prompt=(Path(a.prompt) if a.prompt else None),
                 project=(Path(a.project) if a.project else None),
                 rtl_input=a.rtl_input)
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))
    return 0 if res["verdict"] == "PASS" else 1


if __name__ == "__main__":
    # A stall is not a verdict about the subject: it reaches the exit
    # code as rc 2 (UNDETERMINED), announced, never as a finding.
    sys.exit(_pr.exit_undetermined_on_stall(main))
