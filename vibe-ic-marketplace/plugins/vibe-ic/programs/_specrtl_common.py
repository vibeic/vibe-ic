#!/usr/bin/env python3
"""_specrtl_common.py — shared Spec↔RTL parsing primitives.

Single source of truth for the Spec↔RTL *contract conformance* family
(`spec_conformance_check.py`, `spec_rtl_port_fidelity_check.py`). A "spec
contract" is what the datasheet / L-docs / natural-language prompt *declares*
the design must be; the RTL must *conform* to it. This module extracts that
contract from prose/markdown/JSON and parses the matching facts out of RTL.

It is deliberately dependency-free (stdlib only) and chip-AGNOSTIC: every
matcher is structural (sensitivity lists, `if`-polarity, port declarations,
reset-mode keywords). No vendor / IC / SKU / signal-name literals.

Exposed:
  strip_comments(src)                      -> str
  Port(name, direction, width)             dataclass
  parse_rtl_ports(src, top)                -> (module_name, [Port])
  classify_rtl_resets(module_body)         -> {signal: {"mode":set,"polarity":set}}
  SpecContract(module, ports, reset, latency_registered)  dataclass
  extract_spec_contract(text)              -> SpecContract
  rtl_source_files(project_dir)            -> [Path]  (authored-RTL collector)
"""
from __future__ import annotations

import ast
import json
import operator
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple


# A port whose width could not be resolved to a concrete literal bit-count
# (a parameterized / symbolic bound like `[WB_AW-1:0]` that no in-module
# parameter resolves). It is UNKNOWN — NOT a literal 1 — so a width-equality
# check must SKIP it rather than assert a false mismatch. chip-AGNOSTIC.
WIDTH_UNKNOWN = 0


# ---------------------------------------------------------------------------
# Comment stripping (preserves newlines for line tracking)
# ---------------------------------------------------------------------------
def _sibling(name: str):
    """Import a neighbouring program, also when this file was loaded from a package."""
    import importlib
    import sys
    try:
        return importlib.import_module(name)
    except ImportError:
        sys.path.append(str(Path(__file__).resolve().parent))
        return importlib.import_module(name)


def strip_comments(src: str) -> str:
    out, i, n = [], 0, len(src)
    while i < n:
        if src[i:i + 2] == '/*':
            end = src.find('*/', i + 2)
            if end == -1:
                break
            out.append(''.join('\n' if c == '\n' else ' ' for c in src[i:end + 2]))
            i = end + 2
        elif src[i:i + 2] == '//':
            end = src.find('\n', i)
            if end == -1:
                break
            out.append(' ' * (end - i))
            i = end
        else:
            out.append(src[i])
            i += 1
    return ''.join(out)


# ---------------------------------------------------------------------------
# AUTHORED-RTL source collection (shared by the strict-structural gate family)
# ---------------------------------------------------------------------------
# SCALE RATIONALE (first Kimi-scale run, 2026-07): the RTL-SOURCE structural
# gates (self_rx_mask_check, host_soft_reset_unwake_path_check,
# crc_completeness_check, crc_residual_check, handshake_check,
# bitwidth_consistency_check, rx_byte_valid_requires_ibt_gate_check) each
# collected Verilog by rglobbing the WHOLE project for *.v/*.sv (they run with
# cwd=<project>, arg "."). On a 3.1M-cell design the emitted GENERIC NETLISTS
# phase2/stage2/synth/netlist_yosys.v and netlist.v are 342 MB EACH; the
# gates' char-level comment strippers and regex passes then take >30 min per
# gate, and all 7 parallel gates were killed at the #525 900 s per-gate
# budget — an INCONCLUSIVE audit purely from pathological ingestion. These
# gates audit AUTHORED RTL SOURCE; an emitted netlist / sim build / verify
# tree is NEVER a legitimate input to them, so excluding those outputs
# narrows nothing they legitimately scan (§4.05-safe: on a small project the
# canonical rtl dir is what they effectively audited anyway).
#
# chip-AGNOSTIC + dependency-free: pathlib only, flow-stage directory names
# from the canonical runner layout (_path_layout), no chip/vendor/SKU literal.

# Verilog source suffixes the gate family collects (kept in lock-step with the
# per-gate `rglob("*.v") + rglob("*.sv")` calls this helper replaces).
RTL_SOURCE_EXTS: Tuple[str, ...] = ("*.v", "*.sv")

# Generated-output directory names (any path component below the project root)
# that hold EMITTED artefacts, never authored RTL source:
#   stage2/stage3/stage4/phase3 — synth / PnR / tapeout stage outputs
#   synth                       — netlist.v / netlist_yosys.v home
#   sim / sim_full_stack / sim_professional / verify — sim builds + benches
#   reports / _logs             — reports and logs (stray .v copies)
RTL_SOURCE_EXCLUDED_DIR_PARTS = frozenset({
    "stage2", "stage3", "stage4", "phase3",
    "sim", "sim_full_stack", "sim_professional", "verify",
    "reports", "_logs", "synth",
})

# Sanity cap for the FALLBACK (no canonical rtl dir) scan: no authored RTL
# source file is 342 MB — only flat machine-emitted netlists reach that size.
# 8 MB is far above any hand/LLM-authored module yet far below the smallest
# netlist that ever hurt (the #615 precedent used a 2 MB floor for the same
# distinction inside reset_dependency_check).
RTL_SOURCE_MAX_BYTES = 8 * 1024 * 1024


def rtl_source_files(project_dir,
                     exts: Tuple[str, ...] = RTL_SOURCE_EXTS) -> List[Path]:
    """Collect a project's AUTHORED RTL source files (*.v / *.sv).

    Contract:
      1. If ``<project>/phase2/stage1/rtl/`` — the canonical authored-RTL home
         (runner layout ``_path_layout.rtl_dir``) — exists and holds at least
         one *.v/*.sv file, ONLY that tree is scanned.
      2. Otherwise (legacy layouts, or the caller passed a bare RTL dir
         directly), rglob ``project_dir`` but EXCLUDE any file that sits under
         a generated-output directory (RTL_SOURCE_EXCLUDED_DIR_PARTS matched
         against the path components below ``project_dir``, filename itself
         excluded from the match) AND any file larger than
         RTL_SOURCE_MAX_BYTES.

    ``exts`` (Kimi-scale round 2): the glob patterns collected, default
    RTL_SOURCE_EXTS. Some family gates have always ALSO scanned header files
    (*.vh / *.svh — `define / parameter timing constants live there); they
    pass a widened tuple so adopting the shared collector never narrows the
    suffix set they legitimately audit (§4.05: dropping a `.vh` declaration
    could false-SKIP a real dead-constant / undocumented-latency finding).
    The canonical-dir preference, generated-dir exclusion, and size-cap
    contract are identical for every suffix.

    ``project_dir`` must be a directory; anything else returns []. Returned
    paths are descendants of ``project_dir`` exactly as the caller passed it
    (never resolve()d — gates run with cwd=<project> and report relative
    paths), sorted and de-duplicated. Single-FILE arguments stay the calling
    gate's own business — this helper is only the directory collector.
    """
    root = Path(project_dir)
    if not root.is_dir():
        return []
    canonical = root / "phase2" / "stage1" / "rtl"
    if canonical.is_dir() and any(
            p.is_file() for ext in RTL_SOURCE_EXTS for p in canonical.rglob(ext)):
        files = [p for ext in exts for p in canonical.rglob(ext)
                 if p.is_file()]
        # Authority follows the RTL population, including an empty header-only
        # query. Otherwise an unrelated scratch header changes native binding.
        return sorted(set(files))
    out: List[Path] = []
    for ext in exts:
        for p in root.rglob(ext):
            if not p.is_file():
                continue
            try:
                rel_parts = p.relative_to(root).parts
            except ValueError:
                # e.g. root == Path('.'): rglob already yields bare relative
                # paths that do not textually start with '.', so the parts ARE
                # the relative parts.
                rel_parts = p.parts
            # Only DIRECTORY components below the root are matched ([:-1]) —
            # a design file merely NAMED `synth.v`/`verify.sv` is kept.
            if RTL_SOURCE_EXCLUDED_DIR_PARTS.intersection(rel_parts[:-1]):
                continue
            try:
                if p.stat().st_size > RTL_SOURCE_MAX_BYTES:
                    continue
            except OSError:
                continue
            out.append(p)
    return sorted(set(out))


# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------
@dataclass
class Port:
    name: str
    direction: str   # input / output / inout
    width: int       # 1 for scalar
    # A spec port the INPUT DOCUMENT marks as optional (L9 emits `optional: true`
    # for a pin the datasheet offers rather than requires). Its absence from the
    # RTL is a design CHOICE, not a conformance defect — the same flag
    # l9_rtl_pin_consistency_check already honours. Defaults False so every
    # positional Port(...) construction keeps its current meaning.
    optional: bool = False


# The width bracket tolerates ANY range expression, not only a `\d+:\d+` literal
# range. A parameterized bus (`[INPUT_ADDR_WIDTH-1:0]`, `[(IN_ROW*IN_COL*W)-1:0]`,
# `[IN_DATA_WIDTH*IN_DATA_NS-1:0]`) failed the old digits-only bracket; the regex
# then backtracked, the type-keyword run (`logic`/`reg`/…) matched ZERO reps, and
# the NAME group captured the type keyword `logic` as a phantom port WHILE DROPPING
# the real parameterized port (ORGANIC-20260618 — exposed once the balanced
# `_module_port_region` reaches these ANSI headers). The bracket now matches
# `[ ... ]` (no inner `]`); the numeric WIDTH is extracted only when the range is a
# pure `<int>:<int>` literal, else width defaults to 1 (unknown).
#
# A SystemVerilog port may also put a user/package type between the direction and
# the port name (`output pkg::word_t result_o`).  Without consuming that type,
# the name group returns `pkg` and loses `result_o`.  Accept a PACKAGE-SCOPED
# type token before the optional packed dimension.
#
# The scope qualifier is REQUIRED (`::`), and that is the whole §4.05 argument.
# v1.17.18 accepted a bare identifier as the type and reasoned that "in an
# untyped declaration (`input a, b`) the first identifier is followed by a
# comma, so it cannot be consumed as a type".  That holds for a well-formed
# port list and fails for the one this file exists to survive: a TRUNCATED
# header with prose inside it.  MEASURED on 340998c69 — `input clk the clock,`
# parses as type `clk`, name `the`, so a REAL direction-declared port is DROPPED
# and a prose noun is published in its place.  That is the false-SKIP direction
# (PR #28: an invisible missed defect, the worst one), because the downstream
# conformance gate then false-SKIPs a genuinely-missing RTL port.
#
# Requiring `::` keeps every typed-port case anything pins — #710's
# `output tlul_pkg::tl_d2h_t tl_o` and the rest are all package-qualified, and
# every bare case pinned in the suite uses a built-in keyword already listed
# above — while making it impossible for an unqualified prose word to be eaten
# as a type.  It is strictly narrower than v1.17.18, so it cannot introduce a
# new false-FIRE either.
#
# WHAT THIS GIVES UP, SAID PLAINLY.  v1.17.18 DID read a bare user-defined type
# correctly, and this narrowing hands that back.  MEASURED, the three regexes
# over the same five declarations (group 3, the name):
#
#     declaration                        pre-1.17.18   v1.17.18    here
#     output word_t result_o             word_t        result_o    word_t
#     output tlul_pkg::tl_d2h_t tl_o     tlul_pkg      tl_o        tl_o
#     input clk the clock,               clk           the         clk
#     input logic [7:0] data_i           data_i        data_i      data_i
#     input a, b                         a, b          a, b        a, b
#
# So this is pre-1.17.18 behaviour PLUS v1.17.18's package-qualified fix, and
# the bare-type row is the price.  It is the right way round: nothing in the
# suite pins a bare user type, every typed-port case that IS pinned carries
# `::`, and the row it buys back (`input clk the clock,`) is a REAL port being
# dropped in favour of a prose word — the false-SKIP direction.  Reading a bare
# type safely needs the port name anchored by a following terminator, which a
# truncated header does not have; that is a separate change and not this one.
# chip-AGNOSTIC: SystemVerilog declaration grammar only.
_PORT_DECL = re.compile(
    r'\b(input|output|inout)\b\s*'
    r'(?:(?:reg|wire|logic|signed|unsigned|var|bit|byte|shortint|int|longint|integer|time)\b\s*)*'
    r'(?:(?:[A-Za-z_]\w*::)+[A-Za-z_]\w*\s+)?'
    r'(?:(\[[^\]]*\])\s*)?'
    r'([A-Za-z_]\w*(?:\s*,\s*(?!(?:input|output|inout)\b)[A-Za-z_]\w*)*)')
_LITERAL_RANGE = re.compile(r'\[\s*(\d+)\s*:\s*(\d+)\s*\]')


# ---------------------------------------------------------------------------
# Parameter-aware width resolution
# ---------------------------------------------------------------------------
# A parameterized port bound (`[WB_AW-1:0]`, `[DATA_WIDTH*2-1:0]`,
# `[$clog2(DEPTH)-1:0]`) must NOT be parsed as width 1: that manufactures a
# false width-mismatch against a spec that states the resolved literal. Where
# the referenced parameter is declared in the SAME module we resolve it to the
# concrete bit-count; where it cannot be resolved the width is UNKNOWN
# (WIDTH_UNKNOWN), never a literal 1. chip-AGNOSTIC: pure Verilog param grammar
# + a whitelisted-operator arithmetic evaluator (no eval()).
_PARAM_ASSIGN = re.compile(
    r'\b(?:parameter|localparam)\b\s*'
    r'(?:\b(?:signed|unsigned|integer|int|time|logic|reg|bit|byte)\b\s*)*'
    r'(?:\[[^\]]*\]\s*)?'
    r'([A-Za-z_]\w*)\s*=\s*([^,;)\n]+)')

# A bounded exact subset of Verilog parameter ternaries: comparison of two
# nonnegative, unsized decimal integers or untyped parameter names; both
# alternatives also atoms. Retain UNKNOWN for sizing/sign/four-state or
# unsupported grammar, instead of treating a Python conditional as HDL.
_PARAM_HEAD = re.compile(
    r'\b(?:parameter|localparam)\b\s*'
    r'(?P<decl>(?:\b(?:signed|unsigned|integer|int|time|logic|reg|bit|byte)\b\s*)*'
    r'(?:\[[^\]]*\]\s*)?)'
    r'(?P<name>[A-Za-z_]\w*)\s*=\s*')
_PARAM_ATOM = r"(?:[0-9][0-9_]*|[A-Za-z_]\w*)"
_PARAM_TERNARY = re.compile(
    r"\s*\(?\s*(?P<left>"+_PARAM_ATOM+r")\s*(?P<op>>=|<=|==|!=|>|<)"
    r"\s*(?P<right>"+_PARAM_ATOM+r")\s*\)?\s*\?\s*"
    r"(?P<yes>"+_PARAM_ATOM+r")\s*:\s*(?P<no>"+_PARAM_ATOM+r")\s*")
_PARAM_COMPARE = {">":operator.gt,"<":operator.lt,">=":operator.ge,
                  "<=":operator.le,"==":operator.eq,"!=":operator.ne}


def _owning_parameter_segments(text: str) -> tuple:
    """Own only a balanced ANSI parameter-port list (no newline delimiter).

    The legacy arithmetic extractor scans wider regions. Never use those
    values as proof inputs for new ternary defaults: a localparam in an
    unrelated generate scope or comma continuation can shadow them.
    """
    clean=_mask_comments_len(text)
    start=re.match(r"\s*(?:module\s+[A-Za-z_]\w*\s*)?#\s*\(",clean)
    if not start:
        return [],False
    begin=start.end()
    items=[]
    piece=begin
    stack=[]
    closing={"(":")","[":"]","{":"}"}
    end=None
    for pos in range(begin,len(clean)):
        c=clean[pos]
        if c in closing:
            stack.append(closing[c])
        elif c in ")]}":
            if stack:
                if c!=stack.pop():return [],False
            elif c==")":
                items.append(clean[piece:pos].strip())
                end=pos+1
                break
            else:return [],False
        elif c=="," and not stack:
            items.append(clean[piece:pos].strip())
            piece=pos+1
    if end is None:return [],False
    # A directive or string can invalidate lexical ownership. Extra parameter
    # declarations outside this header are not safe inputs to this proof;
    # retain old arithmetic-only behavior, but refuse new ternary resolution.
    complete=not re.search(r'[`"\\]',clean) and not re.search(
        r"\b(?:parameter|localparam)\b",clean[end:])
    return items,complete


def _owned_ternary_source(text: str, expected: str, *, spec: bool=False) -> bool:
    """Admit new declared-default proof only from the entire owned source.

    A sliced header alone cannot see defparam, inactive preprocessor branches,
    or duplicate module declarations outside the slice. Markdown specs must
    supply one identifiable Verilog code fence (or raw module source); do not
    mistake prose-quoted names for preprocessor authority.
    """
    if not isinstance(text,str) or not expected:
        return False
    full=_mask_comments_len(text)
    headers=re.findall(r"\bmodule\s+([A-Za-z_]\w*)\s*(?=#\s*\(|\()",full)
    if headers != [expected]:
        return False
    if re.search(r"\bdefparam\b",full):
        return False
    if spec:
        # Any actual preprocessor directive in the source corpus prevents
        # identifying the selected module/parameter values statically.
        if re.search(r"`(?:ifdef|ifndef|elsif|else|endif|define|undef|include|"
                     r"celldefine|endcelldefine|resetall|default_nettype|timescale)\b",full):
            return False
        blocks=re.findall(r"(?ms)^[ \t]*```[^\n]*\n(.*?)(?:^[ \t]*```[ \t]*$|\Z)",full)
        matches=[b for b in blocks if re.search(r"\bmodule\s+"+re.escape(expected)+
                                             r"\s*(?=#\s*\(|\()",b)]
        if len(matches)==1:
            subject=matches[0]
        elif not blocks and re.match(r"\s*module\b",full):
            subject=full
        else:
            return False
    else:
        subject=full
    if re.search(r'[`"\\]|\bdefparam\b',subject):
        return False
    if re.findall(r"\bmodule\s+([A-Za-z_]\w*)\b",subject)!=[expected]:
        return False
    if not re.fullmatch(r"\s*module\s+"+re.escape(expected)+
                        r"\b[\s\S]*?\bendmodule(?:\s*:\s*"+
                        re.escape(expected)+r")?\s*",subject):
        return False
    # Also check complete body scope before the caller slices its port region.
    _,complete=_owning_parameter_segments(subject)
    return complete


def _bounded_decimal_atom(token: str) -> Optional[int]:
    """Reject oversized unsized decimal atoms before converting to int."""
    if not re.fullmatch(r"[0-9][0-9_]*",token):
        return None
    digits=token.replace("_","").lstrip("0") or "0"
    if len(digits)>10:
        return None
    value=int(digits)
    return value if value<=0x7fffffff else None


def _bounded_ternary_default(expr: str, safe: Dict[str,int]) -> Optional[int]:
    """Resolve only explicit, fully bound nonnegative signed-32bit atoms."""
    m=_PARAM_TERNARY.fullmatch(expr or "")
    if not m:
        return None
    predicate=expr.split("?",1)[0].strip()
    if predicate.startswith("(")!=predicate.endswith(")"):
        return None
    def atom(token):
        if re.fullmatch(r"[0-9][0-9_]*",token):
            v=_bounded_decimal_atom(token)
        else:
            v=safe.get(token)
        return v if isinstance(v,int) and 0<=v<=0x7fffffff else None
    operands=[atom(m[k]) for k in ("left","right","yes","no")]
    if any(v is None for v in operands):return None
    left,right,yes,no=operands
    return yes if _PARAM_COMPARE[m["op"]](left,right) else no


_SAFE_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.floordiv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.LShift: operator.lshift, ast.RShift: operator.rshift,
    ast.BitOr: operator.or_, ast.BitAnd: operator.and_, ast.BitXor: operator.xor,
}
_SAFE_UNARYOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg,
                  ast.Invert: operator.invert}


def _clog2(v: int) -> int:
    """Verilog $clog2 — ceil(log2(v)); $clog2(0)=$clog2(1)=0."""
    return (v - 1).bit_length() if v > 1 else 0


def _eval_ast_int(node, env: Dict[str, int]) -> Optional[int]:
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, int) and not isinstance(node.value, bool) else None
    if isinstance(node, ast.Name):
        v = env.get(node.id)
        return v if isinstance(v, int) else None
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BINOPS:
        l = _eval_ast_int(node.left, env)
        r = _eval_ast_int(node.right, env)
        if l is None or r is None:
            return None
        try:
            return int(_SAFE_BINOPS[type(node.op)](l, r))
        except (ZeroDivisionError, ValueError):
            return None
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARYOPS:
        v = _eval_ast_int(node.operand, env)
        return None if v is None else int(_SAFE_UNARYOPS[type(node.op)](v))
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == 'clog2' and len(node.args) == 1):
        a = _eval_ast_int(node.args[0], env)
        return None if a is None else _clog2(a)
    return None


def _safe_eval_int(expr: str, env: Dict[str, int]) -> Optional[int]:
    """Evaluate a simple Verilog integer expression against a param env, using a
    whitelisted-operator AST walk (never eval()). Returns None if it references
    an unresolved name, uses an unsupported construct, or is a sized literal."""
    expr = re.sub(r'\$clog2', 'clog2', expr.strip())
    if not expr:
        return None
    try:
        tree = ast.parse(expr, mode='eval')
    except SyntaxError:
        return None
    return _eval_ast_int(tree.body, env)


def declared_parametric_range(symbolic, parameters, module_owner):
    """A legal packed range over this module's own integer declarations.

    This validates syntax and ownership; it NEVER assigns parameter values or
    claims a concrete width. Deliberately excludes arbitrary calls/scopes and
    Python-only operators even though the numeric evaluator accepts some.
    """
    if not isinstance(symbolic, str) or not isinstance(parameters, list) or not parameters:
        return None
    names = set()
    for row in parameters:
        if (not isinstance(row, dict) or row.get('module_owner') != module_owner
                or not isinstance(row.get('name'), str)
                or not re.fullmatch(r'[A-Za-z_]\w*', row['name'])
                or row['name'] in names):
            return None
        default = row.get('default')
        if default is not None and (isinstance(default, bool) or not
                re.fullmatch(r'[+-]?[0-9]+', str(default))):
            return None
        names.add(row['name'])
    text = symbolic.strip()
    if text.startswith('[') and text.endswith(']'):
        text = text[1:-1]
    if text.count(':') != 1:
        return None
    used = set()
    def legal(node, source):
        if isinstance(node, ast.Constant):
            # Python's AST erases spelling: 0x10/0b10000/0o20 all become
            # integer 16, but raw insertion is not legal Verilog. Admit only
            # decimal spellings here; numeric evaluation elsewhere is distinct.
            return (isinstance(node.value, int) and not isinstance(node.value, bool)
                    and re.fullmatch(r'[0-9][0-9_]*',
                                     ast.get_source_segment(source, node) or '') is not None)
        if isinstance(node, ast.Name):
            used.add(node.id)
            return node.id in names
        if isinstance(node, ast.BinOp):
            return (type(node.op) in _SAFE_BINOPS and not isinstance(node.op, ast.FloorDiv)
                    and legal(node.left, source) and legal(node.right, source))
        if isinstance(node, ast.UnaryOp):
            return type(node.op) in _SAFE_UNARYOPS and legal(node.operand, source)
        return False
    try:
        if not all(legal(ast.parse(term.strip(), mode='eval').body, term.strip())
                   for term in text.split(':')):
            return None
    except (SyntaxError, ValueError):
        return None
    return '[' + text + ']' if used else None


class _ParameterDefaults(dict):
    """Legacy mapping plus provenance of newly proven ternary defaults."""
    def __init__(self,values,ternary_names,header_atoms):
        super().__init__(values)
        self.ternary_names=frozenset(ternary_names)
        self.header_atoms=dict(header_atoms)


def _bounded_packed_expr(expr: str, atoms: Dict[str,int]) -> Optional[int]:
    """Evaluate the narrow exact subset of packed bounds over ternary defaults.

    Only nonnegative decimal atoms and addition, subtraction, multiplication
    with every intermediate representable as signed 32-bit are admitted.
    Legacy Python division, shifts, bit operations and arbitrary calls cannot
    consume newly proven values: their Verilog sizing/rounding semantics may
    differ, even if the ternary default itself was correctly resolved.
    """
    source=expr.strip()
    try:
        node=ast.parse(source,mode="eval").body
    except (SyntaxError,ValueError,OverflowError):
        return None
    def evaluate(n):
        if isinstance(n,ast.Constant):
            v=n.value
            if (not isinstance(v,int) or isinstance(v,bool) or not re.fullmatch(
                    r"[0-9][0-9_]*",ast.get_source_segment(source,n) or "")):
                return None
        elif isinstance(n,ast.Name):
            v=atoms.get(n.id)
        elif isinstance(n,ast.BinOp) and type(n.op) in {ast.Add,ast.Sub,ast.Mult}:
            a,b=evaluate(n.left),evaluate(n.right)
            if a is None or b is None:return None
            v=_SAFE_BINOPS[type(n.op)](a,b)
        else:
            return None
        return v if isinstance(v,int) and 0<=v<=0x7fffffff else None
    return evaluate(node)


def _parse_module_params(text: str, *, allow_new_ternary: bool=False) -> Dict[str, int]:
    """Resolve declared defaults, preserving UNKNOWN for unsupported forms.

    Legacy arithmetic behavior is unchanged. A new ternary proof uses only
    complete, explicitly owned ANSI header declaration atoms, never values
    harvested from body scopes or truncated lines.
    """
    raw: Dict[str, str] = {}
    for m in _PARAM_ASSIGN.finditer(text):
        raw.setdefault(m.group(1), m.group(2).strip())
    segments,complete=_owning_parameter_segments(text)
    complete=complete and allow_new_ternary
    exact={}
    for segment in segments:
        match=_PARAM_HEAD.match(segment)
        if not match:
            # Grouped continuation or unsupported declaration, no new proof.
            complete=False
            continue
        name=match["name"]
        if name in exact:
            complete=False
        expr=segment[match.end():].strip()
        exact[name]=(expr,not match["decl"].strip())
        if "?" in expr:
            # Do not fall back to the old truncated RHS even on a refusal.
            raw.pop(name,None)
    proven: Dict[str,int] = {}
    safe: Dict[str,int] = {}
    if complete:
        for name,(expr,untyped) in exact.items():
            if not untyped:
                complete=False
                break
            if re.fullmatch(r"[0-9][0-9_]*",expr):
                v=_bounded_decimal_atom(expr)
                if v is None:
                    complete=False
                    break
                safe[name]=v
            elif "?" in expr:
                v=_bounded_ternary_default(expr,safe)
                if v is None:
                    complete=False
                    break
                safe[name]=v
                proven[name]=v
            else:
                complete=False
                break
    # A derived port width may combine a newly proven ternary with any other
    # header parameter. Do not mix the width proof with legacy arithmetic
    # values from unsupported, truncated, typed or otherwise uncertain RHSs.
    if not complete:proven.clear()
    resolved: Dict[str,int] = dict(proven)
    for _ in range(len(raw)+1):
        progressed=False
        for name,expr in raw.items():
            if name in resolved:continue
            v=_safe_eval_int(expr,resolved)
            if v is not None:
                resolved[name]=v
                progressed=True
        if not progressed:break
    return _ParameterDefaults(resolved,proven,safe if complete else {})


def _resolve_bracket_width(bracket: str, params: Dict[str, int]) -> int:
    """Width of a `[hi:lo]` packed dimension, resolving parameter names via
    ``params``. Returns WIDTH_UNKNOWN when either bound cannot be resolved to a
    concrete int (e.g. an unresolved parameter, or a ternary/complex bound)."""
    inner = bracket.strip()
    if inner.startswith('['):
        inner = inner[1:]
    if inner.endswith(']'):
        inner = inner[:-1]
    # Exactly one colon separates msb:lsb; a ternary (`?:`) or multi-colon bound
    # is too complex to resolve statically → UNKNOWN (safe).
    if inner.count(':') != 1:
        return WIDTH_UNKNOWN
    hi_s, lo_s = inner.split(':', 1)
    ternary_owned=bool(getattr(params,"ternary_names",frozenset()) &
                       set(re.findall(r"[A-Za-z_]\w*",inner)))
    if ternary_owned:
        hi=_bounded_packed_expr(hi_s,params.header_atoms)
        lo=_bounded_packed_expr(lo_s,params.header_atoms)
    else:
        hi=_safe_eval_int(hi_s,params)
        lo=_safe_eval_int(lo_s,params)
    if hi is None or lo is None:
        return WIDTH_UNKNOWN
    width=abs(hi-lo)+1
    return WIDTH_UNKNOWN if ternary_owned and width>0x7fffffff else width


# function/task argument declarations use the same input/output keywords as module
# ports but are lexically scoped to the subprogram — blank their bodies (preserving
# newlines) before port extraction so they are not mistaken for module ports.
_SUBPROGRAM = re.compile(
    r'\bfunction\b.*?\bendfunction\b|\btask\b.*?\bendtask\b', re.S | re.I)


def _strip_subprograms(text: str) -> str:
    return _SUBPROGRAM.sub(
        lambda m: ''.join('\n' if c == '\n' else ' ' for c in m.group(0)), text)


def parse_verilog_ports(text: str,
                        params: Optional[Dict[str, int]] = None, *,
                        allow_new_ternary: bool=False) -> List[Port]:
    """Parse Verilog `input/output/inout [msb:lsb] a, b` declarations.

    A NON-literal packed dimension (`[WB_AW-1:0]`) is resolved against ``params``
    (the module's own parameters) where possible; if it cannot be resolved the
    width is WIDTH_UNKNOWN, NEVER a literal 1. ``params`` defaults to the
    parameters parsed from ``text`` itself, so any caller that passes a full
    module / region gets parameter-aware widths with no signature change."""
    if params is None:
        params = _parse_module_params(text,allow_new_ternary=allow_new_ternary)
    ports: List[Port] = []
    for m in _PORT_DECL.finditer(text):
        direction = m.group(1)
        if m.group(2) is None:
            width = 1  # no packed dimension → genuine 1-bit scalar
        else:
            bracket = m.group(2).strip()
            lit = _LITERAL_RANGE.fullmatch(bracket)
            if lit:
                width = abs(int(lit.group(1)) - int(lit.group(2))) + 1
            else:
                # Parameterized / symbolic bound: resolve via params, else UNKNOWN.
                width = _resolve_bracket_width(bracket, params)
        for nm in re.split(r'\s*,\s*', m.group(3)):
            nm = nm.strip()
            if nm:
                ports.append(Port(nm, direction, width))
    return ports


_TEXT_FACTS: "OrderedDict[tuple, object]" = OrderedDict()
_TEXT_FACTS_LOCK = threading.Lock()
_TEXT_FACTS_LIMIT = 256


def text_fact(kind: str, text: str, args: tuple, compute):
    """`compute()`, evaluated once per (kind, `text`, args).

    For pure functions of a text: a gate-level step asks the same question of
    the same netlist once per case. The cached value is shared; callers return
    copies of anything mutable. An exception is not cached."""
    key = (kind, text, args)
    with _TEXT_FACTS_LOCK:
        if key in _TEXT_FACTS:
            _TEXT_FACTS.move_to_end(key)
            return _TEXT_FACTS[key]
    value = compute()
    with _TEXT_FACTS_LOCK:
        _TEXT_FACTS[key] = value
        while len(_TEXT_FACTS) > _TEXT_FACTS_LIMIT:
            _TEXT_FACTS.popitem(last=False)
    return value


def parse_rtl_ports(src: str, top: Optional[str]) -> Tuple[str, List[Port]]:
    """Return (module_name, ports) for the chosen/first module in RTL `src`."""
    if not isinstance(src, str) or not (top is None or isinstance(top, str)):
        return _parse_rtl_ports(src, top)
    name, ports = text_fact("rtl_ports", src, (top,), lambda: _parse_rtl_ports(src, top))
    return name, [replace(port) for port in ports]


def _parse_rtl_ports(src: str, top: Optional[str]) -> Tuple[str, List[Port]]:
    mods = list(re.finditer(r'\bmodule\s+(\w+)\b', src))
    if not mods:
        return '', []
    chosen = None
    if top:
        for m in mods:
            if m.group(1) == top:
                chosen = m
                break
    chosen = chosen or mods[0]
    name = chosen.group(1)
    nxt = re.search(r'\bendmodule\b', src[chosen.end():])
    region = src[chosen.end():chosen.end() + (nxt.start() if nxt else len(src))]
    # Strip Verilog comments BEFORE the port-declaration scan: an ANSI header with
    # inline port comments (`// Clock input`, `// J input of the flip-flop`) makes
    # the _PORT_DECL regex match the comment word `input`/`output` and harvest the
    # following comment token as a phantom port, while consuming the next REAL
    # `input`/`output` keyword into the name group — injecting phantom ports and
    # DROPPING real ports (e.g. a dropped reset port collapses reset coverage to a
    # fixed fallback list that never matches the TB). chip-AGNOSTIC: Verilog comment
    # grammar only. Done first so _strip_subprograms then sees comment-free text.
    region = strip_comments(region)
    # Ignore input/output declarations inside function/task bodies (not module ports).
    region = _strip_subprograms(region)
    # Keep the legacy raw selection, but a new proof may never use a
    # different span than the authoritative comment-masked source selects.
    # In particular, a commented fake module/endmodule must not donate a
    # default while the ownership check was looking at the real module.
    masked=_mask_comments_len(src)
    masked_modules=list(re.finditer(r"\bmodule\s+(\w+)\b",masked))
    masked_end=re.search(r"\bendmodule\b",masked[chosen.end():])
    same_span=(len(masked_modules)==1
               and masked_modules[0].span()==chosen.span()
               and nxt is not None and masked_end is not None
               and nxt.span()==masked_end.span())
    return name, parse_verilog_ports(region,allow_new_ternary=(
        same_span and (top is None or top==name) and _owned_ternary_source(src,name)))


# ---------------------------------------------------------------------------
# Reset classification in RTL (per sequential always block)
# ---------------------------------------------------------------------------
_OPENERS = re.compile(r'\b(begin|case[zx]?|fork)\b')
_CLOSERS = re.compile(r'\b(end|endcase|join(?:_any|_none)?)\b')
_ALWAYS = re.compile(r'\balways(?:_ff)?\b')
_SENS = re.compile(r'@\s*\(([^)]*)\)', re.S)
_RST_EDGE = re.compile(r'\b(?:pos|neg)edge\s+(\w+)')
# Generic (chip-AGNOSTIC) reset-name shapes used only to gate SYNC-reset
# classification so an enable (`if(en)`) is never mistaken for a reset.
_RESET_NAME = re.compile(r'rst|reset|clr|clear|\bpor\b', re.I)


def _extract_block(src: str, after: int) -> Tuple[str, int]:
    m = re.compile(r'\S').search(src, after)
    if not m:
        return '', len(src)
    if not re.compile(r'begin\b').match(src, m.start()):
        semi = src.find(';', m.start())
        end = semi if semi != -1 else len(src)
        return src[m.start():end + 1], end + 1
    depth, pos, tok, last = 0, m.start(), re.compile(r'\b\w+\b'), len(src)
    while pos < last:
        t = tok.search(src, pos)
        if not t:
            break
        w = t.group(0)
        if _OPENERS.fullmatch(w):
            depth += 1
        elif _CLOSERS.fullmatch(w):
            depth -= 1
            if depth == 0:
                return src[m.start():t.end()], t.end()
        pos = t.end()
    return src[m.start():], len(src)


def _classify_polarity(cond: str) -> Tuple[Optional[str], Optional[str]]:
    """Parse (reset_signal, polarity) from a reset `if` condition."""
    cond = cond.strip()
    m = re.match(r'^[!~]\s*(\w+)\s*$', cond)
    if m:
        return m.group(1), 'active-low'
    m = re.match(r'^(\w+)\s*==\s*1?\'?[bdh]?0+\s*$', cond) or \
        re.match(r"^(\w+)\s*==\s*0\s*$", cond)
    if m:
        return m.group(1), 'active-low'
    m = re.match(r'^(\w+)\s*==\s*1?\'?[bdh]?0*1\s*$', cond) or \
        re.match(r"^(\w+)\s*==\s*1\s*$", cond)
    if m:
        return m.group(1), 'active-high'
    m = re.match(r'^(\w+)\s*$', cond)
    if m:
        return m.group(1), 'active-high'
    return None, None


def _strip_outer_parens(text: str) -> str:
    """Drop ONE balanced wrapping paren pair: `(~resetn)` -> `~resetn`."""
    text = text.strip()
    while text.startswith('(') and text.endswith(')'):
        depth = 0
        for i, ch in enumerate(text):
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
                if depth == 0 and i != len(text) - 1:
                    return text
        text = text[1:-1].strip()
    return text


def _conditional_reset(block: str) -> Tuple[Optional[str], Optional[str]]:
    """(reset_signal, polarity) for a reset written as a CONDITIONAL EXPRESSION.

    Only the block's FIRST assignment is considered, and only its top-level
    condition (the text before the `?` at paren depth 0) — a `?:` used deeper in
    an expression, or in a later statement, is ordinary datapath and is ignored.
    """
    m = re.search(r'(?:<=|(?<![<>=!+\-*/%&|^~])=(?!=))', block)
    if not m:
        return None, None
    rest = block[m.end():]
    depth = 0
    for i, ch in enumerate(rest):
        if ch in '([{':
            depth += 1
        elif ch in ')]}':
            depth -= 1
        elif depth == 0 and ch == ';':
            return None, None
        elif depth == 0 and ch == '?':
            return _classify_polarity(_strip_outer_parens(rest[:i]))
    return None, None


def classify_rtl_resets(body: str) -> Dict[str, Dict[str, Set[str]]]:
    """Per reset signal, the set of modes ('synchronous'/'asynchronous') and
    polarities ('active-high'/'active-low') it is used with across the module's
    sequential blocks."""
    out: Dict[str, Dict[str, Set[str]]] = {}
    pos = 0
    while True:
        am = _ALWAYS.search(body, pos)
        if not am:
            break
        sm = _SENS.search(body, am.end())
        if not sm or sm.start() > am.end() + 8:
            pos = am.end()
            continue
        edges = _RST_EDGE.findall(sm.group(1))
        if not edges:                       # not sequential
            pos = sm.end()
            continue
        block, end_pos = _extract_block(body, sm.end())
        ifm = re.search(r'\bif\s*\(([^)]*)\)', block)
        rst_sig, pol = (None, None)
        if ifm:
            rst_sig, pol = _classify_polarity(ifm.group(1))
        # A reset expressed as a conditional expression rather than an `if`.
        # Tried ONLY when the `if` form yielded nothing, so every block that
        # already classified keeps its exact previous answer.
        cond_form = False
        if not rst_sig:
            rst_sig, pol = _conditional_reset(block)
            cond_form = rst_sig is not None
        mode = None
        if rst_sig and rst_sig in edges:
            mode = 'asynchronous'
        elif (rst_sig and rst_sig not in edges and pol is not None
              and _RESET_NAME.search(rst_sig)
              and (cond_form or (ifm and ifm.start() < 60))):
            mode = 'synchronous'
        if rst_sig and mode:
            rec = out.setdefault(rst_sig, {'mode': set(), 'polarity': set()})
            rec['mode'].add(mode)
            if pol:
                rec['polarity'].add(pol)
        pos = end_pos
    return out


# ---------------------------------------------------------------------------
# Spec contract extraction (prose / markdown / JSON  ->  declared intent)
# ---------------------------------------------------------------------------
@dataclass
class SpecContract:
    module: Optional[str] = None
    ports: List[Port] = field(default_factory=list)
    reset_mode: Optional[str] = None        # synchronous / asynchronous
    reset_polarity: Optional[str] = None    # active-high / active-low
    reset_signal: Optional[str] = None      # if the spec names it
    latency_registered: Optional[bool] = None
    fsm_output_style: Optional[str] = None  # 'moore'/'mealy' if the spec declares one
    source: str = ''                        # how ports were parsed: nl/verilog/json/md-table
    # LLM double-confirm records for the prose-inferred SEMANTIC fields above
    # (asdict of llm_semantic_confirm.Confirmation). Empty when no semantic field
    # was declared or no LLM backend was reachable to confirm.
    semantic_confirmations: List[dict] = field(default_factory=list)
    # Advisory notes the extractor surfaces to the caller (e.g. a datasheet
    # interface TABLE was detected but only partially parsed). These never fail a
    # gate on their own; spec_conformance_check re-emits them as INFO findings so a
    # silent 0-port skip on a table-only interface spec is visible.
    notes: List[str] = field(default_factory=list)
    logic_obligations: List["LogicObligation"] = field(default_factory=list)


DECLARED_LOGIC_OBLIGATION_UNSUPPORTED = "DECLARED_LOGIC_OBLIGATION_UNSUPPORTED"


@dataclass(frozen=True)
class LogicObligation:
    kind: str
    family: Tuple[str, ...]
    source_span: Tuple[int, int]
    source_sentence: str
    module: Optional[str] = None
    count: Optional[int] = None

    @property
    def clause(self) -> str:
        return " ".join(self.source_sentence.split())


_LOGIC_FAMILIES = frozenset({"nand", "nor", "xor", "xnor", "and", "or", "not", "mux"})
_COST_FAMILIES = frozenset({"gates", "literals", "cells", "transistors", "area", "expression"})
_EXCLUSIVE = re.compile(r"\bonly\b|\b(?:exclusively|solely|purely)\b|\bnothing\s+but\b|\brestricted\s+to\b", re.I)
_MINIMIZE = re.compile(r"\bminimi[sz](?:e[sd]?|ing|ation)\b|\bfewest\b|\b(?:minimum|least|smallest)(?:\s+number)?\b|\bsimplif(?:y|ied)\b", re.I)
_COST_TERM = re.compile(r"\b(gates?|literals?|cells?|transistors?|area|expressions?)\b", re.I)
_GATE_TERM = re.compile(r"\b(nand|nor|xor|xnor|multiplexers?|mux(?:es)?|inverters?|and|or|not)\b", re.I)


# An exact source-process count is an implementation obligation, not a cell
# count or an observable I/O behavior. Emitters do not yet claim this contract.
_PROCESS_FAMILIES = frozenset({"always_family", "always_comb", "always_ff",
                               "always_latch", "initial", "final"})
_COUNT_WORDS = {word: i for i, word in enumerate(
    ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
     "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
     "sixteen", "seventeen", "eighteen", "nineteen", "twenty"))}
_COUNT = r"(?:[0-9]+|" + "|".join(_COUNT_WORDS) + r"|no|(?:a\s+)?single)"
_PROCESS_COUNT = (r"(?P<count>" + _COUNT + r")\s+"
                  r"(?:(?:combinational|clocked|sequential|procedural)\s+)?"
                  r"`?(?P<family>always(?:_comb|_ff|_latch)?|initial|final)`?"
                  r"\s+(?:procedural\s+)?blocks?\b")
_PROCESS_REQUEST = re.compile(
    r"^(?:(?:#{1,6}\s+(?:implementation|architecture)(?:\s+requirements)?\s+)"
    r"|(?:(?:implementation|architecture)(?:\s*:\s*|\s+)))?(?:[-*]\s+)?"
    r"(?:(?:for\s+module\s+`?(?P<scope>[A-Za-z_]\w*)`?\s*,\s*)?"
    r"(?:use|implement(?:\s+(?:it|the\s+(?:module|design|circuit)))?\s+using)"
    r"|(?:the\s+)?(?:module(?:\s+`?(?P<module>[A-Za-z_]\w*)`?)?|design|circuit|implementation|rtl)"
    r"\s+(?:(?:must|shall|has\s+to)\s+(?:use|contain|consist\s+of)|"
    r"(?:uses|contains|consists\s+of)|(?:is|must\s+be|shall\s+be)\s+implemented\s+using)"
    r")\s+(?:exactly\s+|only\s+)?" + _PROCESS_COUNT, re.I)
_PROCESS_REQUIRED = re.compile(r"^(?:[-*]\s+)?(?:exactly\s+)?" + _PROCESS_COUNT
                               + r"\s+(?:is|are)\s+required\b", re.I)


# Closed tail grammar. A count may end here, coordinate another exact
# count, or have a simple purpose for the target operation/output. Never
# interpret an unknown qualifier, alternative, bound, or external scope
# as an unqualified exact-count assertion.
_PROCESS_END = re.compile(
    r"\s*(?:to\s+(?:compute|produce|generate|update|drive|calculate)\s+"
    r"(?:the\s+)?[A-Za-z_]\w*|to\s+perform\s+the\s+[A-Za-z_]\w*\s+operation)?"
    r"\s*[.!]?$", re.I)
_PROCESS_CONTINUATION = re.compile(
    r"\s*(?:,\s*(?:and\s+)?|and\s+)(?:exactly\s+|only\s+)?" + _PROCESS_COUNT,
    re.I)


_PROCESS_WITHDRAWN = re.compile(
    r"^(?:the\s+)?" + _PROCESS_COUNT
    + r"\s+(?:is|are)\s+(?:no\s+longer\s+required|not\s+required|withdrawn)\s*[.!]?$",
    re.I)


def _process_count_fields(match):
    raw = match.group("count").lower()
    count = int(raw) if raw.isdigit() else 0 if raw == "no" else _COUNT_WORDS.get(raw, 1)
    family = match.group("family").lower()
    return ("always_family" if family == "always" else family, count)


def _source_process_counts(sentence: str):
    """Recognize affirmative exact counts, including a coordinated list.

    Scope applies to the entire list; an alternative, bound or qualification
    is not an exact count. No inference from recommendations or examples.
    """
    match = _PROCESS_REQUEST.match(sentence) or _PROCESS_REQUIRED.match(sentence)
    if not match:
        return []
    named = match.groupdict().get("scope") or match.groupdict().get("module")
    result = []
    while match:
        family, count = _process_count_fields(match)
        result.append((family, count, named))
        end = match.end()
        match = _PROCESS_CONTINUATION.match(sentence, end)
        if match is None and not _PROCESS_END.fullmatch(sentence[end:]):
            return []

    return result


def logic_obligations_from_records(rows, source_text: Optional[str] = None) -> List[LogicObligation]:
    """Read the shared structured field, preserving its exact source sentence."""
    if not isinstance(rows, (list, tuple)):
        raise ValueError("logic_obligations must be a list")
    result = []
    for row in rows:
        if isinstance(row, LogicObligation):
            row = {"kind": row.kind, "family": row.family, "source_span": row.source_span,
                   "source_sentence": row.source_sentence, "module": row.module, "count": row.count}
        if not isinstance(row, dict):
            raise ValueError("logic obligation must be an object")
        kind = row.get("kind")
        allowed = (_LOGIC_FAMILIES if kind == "logic_basis" else
                   _COST_FAMILIES if kind == "logic_minimization" else
                   _PROCESS_FAMILIES if kind == "source_process_count" else None)
        family = row.get("family")
        span, sentence = row.get("source_span"), row.get("source_sentence")
        module, count = row.get("module"), row.get("count")
        if (allowed is None or not isinstance(family, (list, tuple)) or not family
                or any(not isinstance(v, str) or v not in allowed for v in family)
                or (kind == "source_process_count" and (len(family) != 1 or type(count) is not int or count < 0))
                or (kind != "source_process_count" and count is not None)
                or not isinstance(span, (list, tuple)) or len(span) != 2
                or any(type(v) is not int for v in span)
                or not 0 <= span[0] < span[1]
                or not isinstance(sentence, str) or not sentence.strip()
                or span[1] - span[0] != len(sentence)
                or (module is not None and (not isinstance(module, str)
                    or re.fullmatch(r"[A-Za-z_]\w*", module) is None))):
            raise ValueError("invalid structured logic obligation")
        if source_text is not None and (span[1] > len(source_text)
                                       or source_text[span[0]:span[1]] != sentence):
            raise ValueError("logic obligation source span does not match the spec")
        if kind == "source_process_count":
            # A typed record is not authority to turn optional or historical
            # prose into a mandatory count. Re-read its exact source clause.
            stated = _source_process_counts(" ".join(sentence.split()))
            if not any(f == family[0] and n == count and
                       (named is None or named == module) for f, n, named in stated):
                continue
        obligation = LogicObligation(kind, tuple(sorted(set(family))), tuple(span), sentence, module, count)
        if obligation not in result:
            result.append(obligation)
    return result


def structured_logic_contract(data: dict) -> SpecContract:
    """Project only the shared typed obligations, without a producer's schema."""
    return SpecContract(
        module=data.get('module') or data.get('top_module'), source='json',
        logic_obligations=logic_obligations_from_records(data.get('logic_obligations', [])))


def unsupported_logic_obligations(contract: SpecContract) -> Tuple[LogicObligation, ...]:
    return tuple(row for row in contract.logic_obligations
                 if (contract.source != 'json' or row.module is None
                     or contract.module is None or row.module == contract.module)
                 and (row.kind in {"logic_minimization", "source_process_count"} or not {"and", "or", "not"}.issubset(row.family)))


def _gate_families(sentence: str) -> Tuple[str, ...]:
    families = set()
    for match in _GATE_TERM.finditer(sentence):
        raw, term = match.group(0), match.group(0).lower()
        if term == "nand" and re.match(r"\s+flash\b", sentence[match.end():], re.I):
            continue
        if term == "nor" and not raw.isupper() and (
                re.search(r"\bneither\b", re.split(r"[;,:]", sentence[:match.start()])[-1], re.I)
                or re.match(r"\s+(?:(?:is|are|was|were|do|does|did|have|has|had|can|could|will|would)\s+)?"
                            r"(?:there|any|the|a|an|these|those|such|they|it|we)\b",
                            sentence[match.end():], re.I)):
            continue
        named_operator = raw.isupper() and re.match(
            r"\s*(?:$|[.!?;:)]|(?:is|are)\s+(?:allowed|permitted|required)\b)",
            sentence[match.end():], re.I)
        gate_list = (
            re.match(r"\s*[,/\-]\s*" + _GATE_TERM.pattern,
                     sentence[match.end():], re.I)
            or re.search(_GATE_TERM.pattern + r"\s*[,/\-]\s*$",
                         sentence[:match.start()], re.I))
        if term in {"and", "or", "not"} and not (named_operator
                or re.match(r"\s+(?:logic\s+)?gates?\b", sentence[match.end():], re.I)
                or gate_list):
            continue
        families.add("mux" if term.startswith(("mux", "multiplexer")) else
                     "not" if term.startswith("inverter") else term)
    return tuple(sorted(families))


def _detect_logic_obligations(text: str, top: Optional[str] = None, *,
                              source_module: Optional[str] = None) -> List[LogicObligation]:
    try:
        from _hdl_code_text import strip_hdl_comments_and_strings
    except ImportError:
        from ._hdl_code_text import strip_hdl_comments_and_strings
    clean = strip_hdl_comments_and_strings(text)
    declarations = list(re.finditer(
        r"(?im)^\s*module\s+name\s*:\s*`?([A-Za-z_]\w*)`?"
        r"|\bmodule\s+(?:is\s+)?named\s+`?([A-Za-z_]\w*)`?"
        r"|^\s*module\s+([A-Za-z_]\w*)\s*(?:#\s*\(|\()", clean))
    names = {next(g for g in m.groups() if g) for m in declarations}
    owner = source_module or (top if top in names else next(iter(names)) if len(names) == 1 else top)
    sections = list(re.finditer(r"(?im)^\s*module\s+name\s*:\s*`?([A-Za-z_]\w*)`?", clean))
    prose = re.sub(r"(?m)^[ \t]*(?:[01]+\s*\|[^\n]*|[-*]\s*(?:input|output|inout)\b[^\n]*)$",
                   lambda m: '.' + ' ' * (len(m.group(0)) - 1), clean)
    for section in reversed(sections):
        prose = prose[:section.start()] + '.' + ' ' * (section.end() - section.start() - 1) + prose[section.end():]
    obligations: List[LogicObligation] = []
    process_obligations: List[LogicObligation] = []
    process_prose = re.sub(
        r"(?ms)^[ \t]*(?:`{3,}|~{3,})[^\n]*\n.*?^[ \t]*(?:`{3,}|~{3,})[^\n]*(?:\n|$)"
        r"|(?m:^[ \t]*>[^\n]*)",
        lambda m: "".join("\n" if c == "\n" else " " for c in m.group(0)), prose)
    example_context = False
    for match in re.finditer(r"[^.!?]+", prose):
        raw = match.group(0)
        lo, hi = match.start() + len(raw) - len(raw.lstrip()), match.end() - len(raw) + len(raw.rstrip())
        if lo >= hi:
            continue
        if match.end() < len(prose) and prose[match.end()] in ".!?":
            hi = match.end() + 1
        sentence = " ".join(prose[lo:hi].split())
        scoped_owner = owner
        for section in sections:
            if section.start() <= lo:
                scoped_owner = section.group(1)
        explicit = re.search(r"\bfor\s+module\s+`?([A-Za-z_]\w*)`?"
                             r"|^module\s+`?([A-Za-z_]\w*)`?\s+(?:must|shall|should|may|can)\b", sentence, re.I)
        if explicit:
            scoped_owner = explicit.group(1) or explicit.group(2)
        if scoped_owner != owner:
            continue
        process_sentence = " ".join(process_prose[lo:hi].split())
        # A labeled example is not target authority until an implementation
        # heading explicitly returns to the target requirements.
        if re.match(r"^(?:#{1,6}\s+)?examples?\s*[.:]?(?:$|\s+)", process_sentence, re.I):
            example_context = True
        elif re.match(r"^(?:#{1,6}\s+)?(?:implementation|architecture)(?:\s+requirements)?(?:\s*:\s*|\s+)", process_sentence, re.I):
            example_context = False
        withdrawal = None if example_context else _PROCESS_WITHDRAWN.fullmatch(process_sentence)
        if withdrawal:
            removed_family, removed_count = _process_count_fields(withdrawal)
            process_obligations = [row for row in process_obligations
                if (row.family, row.count, row.module) != ((removed_family,), removed_count, scoped_owner)]
        for family, count, named in ([] if example_context else _source_process_counts(process_sentence)):
            if named is None or named == scoped_owner:
                process_obligations.append(LogicObligation(
                    "source_process_count", (family,), (lo, hi),
                    text[lo:hi], scoped_owner, count))
        family = _gate_families(sentence)
        costs = tuple(sorted({"expression" if m.group(1).lower().startswith("expression")
                              else "area" if m.group(1).lower() == "area"
                              else m.group(1).lower().rstrip('s') + 's' for m in _COST_TERM.finditer(sentence)}))
        minimized = _MINIMIZE.search(sentence) is not None and bool(costs)
        retired = re.search(r"\b(?:withdrawn|removed|obsolete|superseded|no\s+longer\s+required)\b"
                            r"|\b(?:is|are)\s+not\s+(?:required|a\s+requirement|applicable)\b", sentence, re.I)
        if re.search(r"\bnot\s+(?:withdrawn|removed|obsolete|superseded)\b", sentence, re.I):
            retired = None
        if retired:
            if minimized:
                obligations = [o for o in obligations if o.kind != "logic_minimization"]
            elif family:
                obligations = [o for o in obligations if o.kind != "logic_basis" or o.family != family]
            elif re.search(r"\b(?:this|that|previous)\s+(?:requirement|restriction|request)\b", sentence, re.I):
                # A deictic withdrawal refers to the latest requirement,
                # including every count expressly coordinated in that clause.
                if process_obligations and (not obligations or
                        process_obligations[-1].source_span >= obligations[-1].source_span):
                    # The generic gate reader sees raw sentence text. The
                    # exact process lane must not retire an obligation based
                    # on an example, quotation or fenced excerpt it masked.
                    if not example_context and re.fullmatch(
                            r"(?:this|that|(?:the\s+)?previous)\s+"
                            r"(?:requirement|restriction|request)\s+"
                            r"(?:is|has\s+been)\s+"
                            r"(?:withdrawn|removed|obsolete|superseded|no\s+longer\s+required|not\s+required)"
                            r"\s*[.!]?", process_sentence, re.I):
                        span = process_obligations[-1].source_span
                        process_obligations = [o for o in process_obligations if o.source_span != span]
                    else:
                        obligations = obligations[:-1]
                else:
                    obligations = obligations[:-1]
            continue
        exclusive = _EXCLUSIVE.search(sentence)
        if exclusive:
            prefix = sentence[max(sentence.rfind(';', 0, exclusive.start()), 0):exclusive.start()]
            polarity = re.sub(r"\bnot(?=\s+(?:logic\s+)?gates?\b)", 'gate', prefix, flags=re.I)
            if re.search(r"\b(?:not|never)\b", polarity, re.I):
                exclusive = None
            elif re.match(r"\s+(?:the\s+)?(?:data\s+)?(?:inputs?|outputs?|ports?|pins?|selectors?|bits?|signals?)\b",
                          sentence[exclusive.end():], re.I):
                exclusive = None
        request = re.search(r"\b(?:must|shall|should|required|requirement)\b", sentence, re.I)
        directive = re.search(r"(?:^|[,;])\s*(?:use|implement|build|realize|construct|compose|design|make|limit|restrict|minimi[sz]e|simplify)\b", sentence, re.I)
        fact = re.search(r"\b(?:library|libraries|characteri[sz]ed|catalog|examples?)\b", sentence, re.I)
        if fact and not (request or directive):
            continue
        if minimized and not re.search(r"\b(?:do|does|must|shall|should)\s+not\b", sentence, re.I):
            obligations.append(LogicObligation("logic_minimization", costs, (lo, hi), text[lo:hi], owner))
        if exclusive and family:
            allowed_clause = re.split(r"\b(?:do|must|shall|should)\s+not\b", sentence, maxsplit=1, flags=re.I)[0]
            allowed = _gate_families(allowed_clause)
            if allowed:
                obligations.append(LogicObligation("logic_basis", allowed, (lo, hi), text[lo:hi], owner))
    return obligations + process_obligations


def declared_logic_obligations(text: str, top: Optional[str] = None, *,
                               source_module: Optional[str] = None) -> Tuple[LogicObligation, ...]:
    contract = emission_spec_contract(text, top=top)
    if source_module is not None and contract.source != "json":
        contract.logic_obligations = _detect_logic_obligations(text, top, source_module=source_module)
    return unsupported_logic_obligations(contract)


def _apply_interface_logic_obligations(contract: SpecContract, interface_text: str) -> None:
    if interface_text:
        try:
            interface = json.loads(interface_text)
        except (ValueError, TypeError):
            interface = None
        if isinstance(interface, dict) and "logic_obligations" in interface:
            declared = logic_obligations_from_records(interface['logic_obligations'])
            module = interface.get('module') or interface.get('top_module')
            # A generated interface cannot erase an explicit original source
            # process count simply by omitting it from its derived rows.
            process_rows = [row for row in contract.logic_obligations
                            if row.kind == "source_process_count"]
            contract.logic_obligations = [row for row in declared
                                          if (row.module is None or module is None or row.module == module)
                                          and (row.kind != "source_process_count" or row in process_rows)]
            contract.logic_obligations.extend(row for row in process_rows
                                              if row not in contract.logic_obligations)


def prose_emission_spec_contract(text: str, interface_text: str = "",
                                 top: Optional[str] = None) -> SpecContract:
    """Account a source consumed raw, including text inside JSON or YAML syntax."""
    contract = extract_spec_contract(text, is_json=False, confirm=False, top=top)
    _apply_interface_logic_obligations(contract, interface_text)
    return contract


def emission_spec_contract(text: str, interface_text: str = "", top: Optional[str] = None) -> SpecContract:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
        try:
            import yaml
        except ImportError:
            pass
        else:
            try:
                decoded = yaml.safe_load(text)
            except yaml.YAMLError:
                pass
            else:
                if (isinstance(decoded, list) and all(
                        isinstance(port, dict) and isinstance(port.get('name'), str)
                        for port in decoded)
                        or isinstance(decoded, dict) and set(decoded) & {
                            'module', 'top_module', 'ports', 'inputs', 'outputs',
                            'rows', 'function', 'logic_obligations', 'description',
                            'reset', 'latency_registered', 'fsm_output_style'}):
                    data = decoded
    structured = isinstance(data, (dict, list))
    if structured:
        ports = data if isinstance(data, list) else data.get('ports', [])
        if (not isinstance(ports, list) or any(
                not isinstance(port, dict) or not isinstance(port.get('name'), str)
                for port in ports)):
            raise ValueError('invalid structured ports: expected a list of named port objects')
        if isinstance(data, dict) and data.get('reset') is not None and not isinstance(data['reset'], dict):
            raise ValueError('invalid structured reset: expected an object')
    contract = extract_spec_contract(json.dumps(data, default=str) if structured else text,
                                     is_json=structured, confirm=False, top=top)
    _apply_interface_logic_obligations(contract, interface_text)
    return contract


# Natural-language interface bullet:  " - input  d   (8 bits)"  /  " - output q"
# Line-anchored with [ \t] (never \s) so a greedy match cannot swallow the next
# bullet's newline and skip ports.
#
# END-anchored (ORGANIC-20260614 C1, #751): a TRUE interface bullet is
# `- input <name>` optionally followed by an `(N bits)` width annotation and then
# the END of the line — nothing else. Without the trailing `[ \t]*$` anchor this
# regex harvested ordinary PROSE bullets as phantom ports: `- Input ports:` ->
# 'ports', `- Output all zeros (...)` -> 'all', `- Output latency is 1 clock
# cycle.` -> 'latency', `- Input coefficients [..]` -> 'coefficients'. Each
# carries trailing prose after the captured word, so the end-anchor rejects them
# while every legitimate `- input clk` / `- input d (8 bits)` bullet still matches.
# Natural-language interface bullet:  " - input  d   (8 bits)  data bus"
# Line-anchored with [ \t] (never \s). The NAME + optional `(N bits)` width is
# captured; a TRAILING DESCRIPTION (the common datasheet shape `- input clk
# system clock`) is allowed (group 4) — an earlier end-anchored version dropped
# every described bullet, collapsing the whole port set (#751 adversarial-review
# HIGH). To still reject ordinary PROSE bullets ("- Input ports:", "- Output
# latency is 1 clock cycle.", "- Output all zeros"), the captured name is
# post-filtered by `_nl_port_is_prose` below — a heading (`name:`), a copular
# sentence (`name is/are/…`), or a closed set of non-port plural/abstract nouns.
_NL_PORT = re.compile(
    r'^[ \t]*[-*][ \t]*(input|output|inout)\b[ \t]+'
    r'([A-Za-z_]\w*)[ \t]*(?:\([ \t]*(\d+)[ \t]*bits?[ \t]*\))?'
    r'(?P<tail>[ \t]*[:]?[^\n]*)?$',
    re.I | re.M)

# ORGANIC #772 — DIRECTION-LABEL-COLON bullet form. Many datasheets declare a
# port as `- **Input**: \`binary_in\` (\`BINARY_WIDTH\` bits) ...` / `- Output:
# valid (1 bit)` — the direction word is a LABEL (optionally markdown-emphasised
# **/__/*/_), followed by a colon, then the (optionally-backticked) name, then a
# width annotation. The canonical `_NL_PORT` requires the direction word to be
# immediately followed by the bare name (no colon, no emphasis), so this common
# style returned ZERO ports → a vacuous `spec-coverage ok` on a spec that clearly
# declares ports. To avoid re-introducing a phantom-port leak from ordinary prose
# bullets (`- **Note**: the output is ...`), the label-colon form REQUIRES a
# structural WIDTH ANCHOR — `(N bits)` or `(\`WIDTH\` bits)` — right after the
# name. A genuine port declaration in this style always carries that width
# annotation; a prose sentence does not. chip-AGNOSTIC: pure markdown/English
# grammar, no chip / vendor / SKU literal.
_NL_PORT_LABEL = re.compile(
    r'^[ \t]*[-*][ \t]*'
    r'(?:\*\*|__|\*|_)?(input|output|inout)(?:\*\*|__|\*|_)?'  # (1) emphasised dir
    r'[ \t]*:[ \t]*'                                            # (2) colon label
    r'`?([A-Za-z_]\w*)`?[ \t]*'                                 # (3) (backtick) name
    r'\([ \t]*(?:`?\w+`?[ \t]+)?(\d+|`\w+`)[ \t]*bits?[ \t]*\)',  # (4) width anchor
    re.I | re.M)

# Non-port English words that recur as the "name" of a PROSE bullet (`- Input
# ports:`, `- Input coefficients [...]`, `- Output all zeros`). chip-AGNOSTIC:
# generic English, never a chip/SKU literal. 'data'/'addr'/'valid' are NOT here
# (they are common real port names).
_NL_PORT_PROSE_NAMES = frozenset({
    "ports", "port", "signals", "signal", "coefficients", "latency",
    "all", "none", "both", "zeros", "ones", "value", "values", "list",
    "bits", "bit", "width", "widths", "behavior", "behaviour", "outputs",
    "inputs", "interface", "interfaces", "description", "note", "notes",
})
# ORGANIC #770 — coordinating conjunctions / articles that, when captured as the
# "name" by `_NL_PORT`, mark the bullet as a prose SENTENCE rather than a port
# declaration ("- Input and output AXI Stream signals adhere to ..." → phantom
# name "and"). These are NOT in `_NL_PORT_PROSE_NAMES` because a single-letter or
# short token CAN be a real port name (`- input a (8 bits)`); they are rejected
# ONLY when NOT immediately followed by a structural width anchor `(N bits)`
# (#770 Step-2.7 blast-radius finding: a blanket prose-name set dropped the
# legitimate ports `a` / `an`). chip-AGNOSTIC: pure English function-word grammar.
_NL_PORT_FUNCTION_WORDS = frozenset({
    "and", "or", "nor", "but", "plus", "with", "the", "a", "an",
})
# a width annotation `(N bits)` / `(`WIDTH` bits)` immediately after the name is
# the structural anchor that proves a function-word token is actually a port name.
_NL_PORT_WIDTH_ANCHOR_RE = re.compile(
    r"^[ \t]*\([ \t]*(?:`?\w+`?[ \t]+)?(?:\d+|`\w+`)[ \t]*bits?[ \t]*\)",
    re.IGNORECASE)
# Copular / auxiliary verbs that mark the bullet as a SENTENCE, not a port decl.
_NL_PORT_COPULA_RE = re.compile(
    r'^[ \t]*(?:is|are|was|were|will|shall|should|must|can|may|has|have|'
    r'represents?|denotes?|indicates?|holds?|carries|specif\w+)\b', re.I)
# The same copula/auxiliary set, but matched ANYWHERE in the tail (not anchored).
# Used by the descriptive-noun-tail guard below to catch the "name-before-copula
# with an intervening noun" prose shape ("- Input data elements ARE divided into
# pairs …" → `_NL_PORT_COPULA_RE` misses it because the NOUN `elements` sits
# between the captured name `data` and the copula `are`). chip-AGNOSTIC: pure
# English grammar, no chip/SKU literal.
_NL_PORT_COPULA_ANYWHERE_RE = re.compile(
    r'\b(?:is|are|was|were|will|shall|should|must|can|may|has|have|'
    r'represents?|denotes?|indicates?|holds?|carries|specif\w+)\b', re.I)
# A leading optional packed-dimension `[range]` (literal or parameterized) that a
# genuine described-port tail may carry before the real port name
# (`- input logic [N-1:0] o_count : Output count`). Stripped before inspecting the
# first descriptive token so a ranged-but-genuine port tail is not misread.
_NL_PORT_TAIL_LEADING_RANGE_RE = re.compile(r'^[ \t]*\[[^\]]*\][ \t]*')
# ORGANIC #785 r2 (Step-2.7 §4.05) — CANONICAL control/clock/reset/handshake
# signal names. A bullet whose port NAME is one of these is a genuine port even
# when it carries only a short descriptive tail (`- input load enable.`,
# `- input reset active high.`), so the descriptive-noun-tail guard must NOT drop
# it. Deliberately EXCLUDES generic datapath nouns (data/average/sum/result/…),
# which remain phantom-prone so the #785 positive (drop `- Input data stream.`)
# still holds. chip-AGNOSTIC: a general digital-hardware signal vocabulary, no
# chip/vendor/SKU literal.
_NL_PORT_CANONICAL_NAMES = frozenset({
    'clk', 'clock', 'rst', 'reset', 'resetn', 'rstn', 'nreset', 'clr', 'clear',
    'load', 'en', 'enable', 'start', 'stop', 'go', 'run', 'valid', 'ready',
    'done', 'ack', 'req', 'busy', 'cs', 'we', 're', 'oe', 'ce', 'wr', 'rd',
    'sel', 'flush', 'stall', 'hold', 'pause', 'irq', 'int', 'err', 'error',
    'fault', 'overflow', 'underflow', 'carry', 'borrow', 'zero', 'sign'})


def _nl_port_is_prose(name: str, tail: str, has_width: bool = False) -> bool:
    """True when an `- input <name> <tail>` bullet is ordinary PROSE rather than
    a port declaration: the name is a known non-port word, a function word with
    NO width anchor (a conjunction/article scraped from a sentence), the bullet
    is a heading (`name:`), or the tail is a copular sentence (`name is …`).

    `has_width` is True when the caller's port regex already consumed a `(N bits)`
    width group for this bullet (the structural anchor the function-word check
    looks for, but eaten before the tail)."""
    if name.lower() in _NL_PORT_PROSE_NAMES:
        return True
    t = tail or ""
    #
    # 2026-06-20 (PR #31 Step-2.7 §4.05) — the original bare `t.strip()` test
    # was line-anchored and admitted a line-WRAPPED prose sentence whose first
    # physical line ends ON a function word (`- Input and⏎  output ports adhere …`
    # → phantom `and`; `- Input a⏎  stream of 8-bit samples …` → phantom `a`),
    # emitting a false `ERROR port-missing` against conformant RTL. The
    # STRUCTURAL discriminator is `len(name) > 1`: of the function-word set, only
    # the single-CHARACTER article `a` is a plausible 1-bit port name; the
    # multi-letter conjunctions/articles (and/or/nor/but/plus/with/the/an) are
    # never genuine ports (and/or/nor are reserved keywords), so they are dropped
    # whether bare (`- input or`) or as a wrapped sentence (`- Input and⏎ …`).
    #
    # The single-char `a` is IRREDUCIBLE: `- Input a⏎  stream of samples` (prose)
    # and `- input a⏎  the primary data input` (a genuine port `a` with a wrapped
    # description) are STRUCTURALLY IDENTICAL — same name, empty same-line tail,
    # bare indented continuation — so any rule that drops one drops the other. A
    # first attempt (a `followed_by_prose` next-line probe) dropped BOTH, which a
    # Step-2.7 re-review proved is a §4.05 FALSE-SKIP: a genuine lone `- input a`
    # followed by its own description / a sibling `Outputs:` heading vanished from
    # the spec contract, so RTL that truly OMITS port `a` would pass unflagged.
    # §4.05 ranks a false-SKIP (mask a real defect) STRICTLY WORSE than a
    # false-FIRE (spurious port-missing a human dismisses), so this suppressor
    # resolves the single-char `a` ambiguity toward RESCUE: `a` is kept whenever
    # its same-line tail is empty, closing the original lone-port false-SKIP the
    # PR targets; the residual `- Input a⏎ …`-sentence phantom is an accepted SAFE
    # false-fire. chip-AGNOSTIC: pure English function-word grammar + identifier
    # plausibility (no chip / vendor / SKU literal, no next-line heuristic).
    if (name.lower() in _NL_PORT_FUNCTION_WORDS
            and not has_width
            and not _NL_PORT_WIDTH_ANCHOR_RE.match(t)
            and (t.strip() or len(name) > 1)):
        return True
    if t.lstrip().startswith(":"):
        return True                       # "- Input ports:" heading
    if _NL_PORT_COPULA_RE.match(t):
        return True                       # "- Output latency is 1 cycle"
    # ORGANIC-20260617 R9C1 (#785) — DESCRIPTIVE-NOUN-TAIL / NOUN-BEFORE-COPULA
    # prose. A datasheet prose bullet under a port HEADING ("- Input data
    # stream.", "- Output average over the window.", "- Input data elements are
    # divided into pairs …") is mis-harvested as a phantom port whose NAME is a
    # common noun (`data`/`average`) that is deliberately NOT in
    # `_NL_PORT_PROSE_NAMES` (they are legitimate real port names elsewhere). The
    # two prior guards miss it: there is no leading colon (not a heading) and the
    # copula either is absent ("stream.") or is preceded by an intervening noun
    # ("data ELEMENTS are …") so the anchored `_NL_PORT_COPULA_RE` does not fire.
    # Distinguish prose from a genuine described port by the structural anchors a
    # real port carries and prose does not:
    #   • a width anchor `(N bits)`  (then `has_width` / `_NL_PORT_WIDTH_ANCHOR_RE`)
    #   • a `name : description` colon mid-tail (kept by the existing flow)
    #   • a bare/identifier tail with NO terminal sentence period
    #     ("- input clk system clock", "- input clk_in : Clock input").
    # Reject ONLY when the bullet carries NO width anchor AND the tail, after an
    # optional leading packed range, begins with a lowercase descriptive English
    # word (not an `_`/digit identifier, not a kept function word) AND EITHER it
    # ends in a sentence period `.` OR a copula appears later (noun-before-copula).
    # chip-AGNOSTIC: pure English grammar, no chip/vendor/SKU literal.
    if not has_width and not _NL_PORT_WIDTH_ANCHOR_RE.match(t):
        # ORGANIC #785 r2 (Step-2.7 §4.05): NEVER drop a bullet whose NAME is a
        # genuine port. The descriptive-tail heuristic keys on the TAIL only, so
        # `- input load enable.` / `- input reset active high.` (real control
        # ports `load`/`reset` + a short description) were wrongly dropped — a
        # missing such port then leaks past spec_conformance. A name is a real
        # port (not a phantom) when it is a CANONICAL control/clock/reset/
        # handshake signal name OR is IDENTIFIER-shaped (carries `_` or a digit:
        # rst_n, data_valid, clk_in). Only a BARE GENERIC datapath noun
        # (data/average/stream/…) — never a canonical signal — stays
        # phantom-prone, so the #785 positive (drop `- Input data stream.`) holds.
        nlow = name.lower()
        name_is_real_port = (
            nlow in _NL_PORT_CANONICAL_NAMES
            or "_" in name
            or any(c.isdigit() for c in name))
        core = _NL_PORT_TAIL_LEADING_RANGE_RE.sub("", t).strip()
        if not name_is_real_port and core and ":" not in core:
            mtok = re.match(r"([A-Za-z_]\w*)", core)
            first = mtok.group(1) if mtok else ""
            descriptive = (
                bool(first)
                and first.islower()
                and "_" not in first
                and not any(c.isdigit() for c in first)
                and first not in _NL_PORT_FUNCTION_WORDS)
            if descriptive and (
                    core.rstrip().endswith(".")
                    or _NL_PORT_COPULA_ANYWHERE_RE.search(core)):
                return True
    return False


def _parse_nl_ports(text: str) -> List[Port]:
    ports: List[Port] = []
    canonical_lines: set = set()   # source lines the canonical pass already used
    for m in _NL_PORT.finditer(text):
        direction = m.group(1).lower()
        name = m.group(2)
        if _nl_port_is_prose(name, m.group("tail") or "",
                             has_width=bool(m.group(3))):
            continue
        # NOTE: NO name-dedup here — `spec_self_consistency_check` relies on
        # `_parse_nl_ports` returning EVERY bullet (including a duplicate port
        # name) so it can detect the duplicate-port error. (#770 Step-2.7
        # blast-radius finding: a `seen`-set dedup here silently hid duplicates.)
        canonical_lines.add(text[:m.start()].count("\n"))
        width = int(m.group(3)) if m.group(3) else 1
        ports.append(Port(name, direction, width))
    # ORGANIC #772 — the direction-label-colon datasheet form (`- **Input**:
    # `name` (N bits)`). The width anchor in the regex already gates out prose
    # bullets, so no `_nl_port_is_prose` post-filter is needed here. A symbolic
    # width (`(`WIDTH` bits)`) is not a concrete bit-count, so default to 1 (the
    # port's PRESENCE + direction is the structural fact spec-coverage needs; the
    # exact width is corroborated against the RTL elsewhere). Only skip a label
    # match on a line the CANONICAL pass already consumed (some bullets match
    # both regexes) — never a same-NAME dedup (duplicates on distinct lines are
    # preserved for the duplicate-port detector).
    for m in _NL_PORT_LABEL.finditer(text):
        if text[:m.start()].count("\n") in canonical_lines:
            continue
        direction = m.group(1).lower()
        name = m.group(2)
        w = m.group(3) or ""
        width = int(w) if w.isdigit() else 1
        ports.append(Port(name, direction, width))
    return ports


# ---------------------------------------------------------------------------
# Markdown PIN-CONFIGURATION / interface TABLE port parser
# ---------------------------------------------------------------------------
# Most *datasheets* declare the interface only as a markdown table:
#     | Signal | Dir   | Width | Description |
#     |--------|-------|-------|-------------|
#     | clk    | input | 1     | clock       |
#     | d      | in    | [7:0] | data        |
# extract_spec_contract previously returned 0 ports for that shape (port
# conformance silently skipped). This parser detects such a table and emits
# Port(name, direction, width) rows.
#
# chip-AGNOSTIC + corpus-clean by construction: a table is accepted ONLY when
# it has BOTH a name-shaped header column (Signal/Pin/Port/Name) AND a direction
# header column, AND that direction column's DATA cells actually hold direction
# tokens (input/output/inout or in/out/io). Generic report tables in the corpus
# (e.g. "| Protocol | Authored RTL | ... |", "| L1_DATASHEET | 102407 | ... |")
# have no direction column with direction-valued cells, so they never match.
# Only table CELLS — never sentence words — drive ports (the "no raw prose scan"
# rule is preserved).

# A normalised direction value -> canonical direction.
_DIR_TOKEN = {
    'input': 'input', 'in': 'input', 'i': 'input',
    'output': 'output', 'out': 'output', 'o': 'output',
    'inout': 'inout', 'io': 'inout', 'bidir': 'inout',
    'bidirectional': 'inout', 'in/out': 'inout',
}

# Header-cell predicates (column-role detection by header text).
_NAME_HDR = re.compile(r'^\s*(signal|pin|port|name|signal\s*name|port\s*name)\s*$', re.I)
# Direction-column header vocabulary. `in\s*/\s*out` matches the common
# `In/Out` interface-table header (the dominant CVDP form); the existing `i/o`
# only matched the abbreviated `I/O`. `direction` covers `Direction`.
_DIR_HDR = re.compile(
    r'^\s*(dir|direction|in\s*/\s*out|in\s*-\s*out|i\s*/\s*o|i/o|io|mode|type)\s*$',
    re.I)
# Width-column header vocabulary. `length`/`len` matches the common `Length`
# interface-table column (CVDP form); the existing set had width/bits/size/range.
_WIDTH_HDR = re.compile(
    r'^\s*(width|bits?|size|len(?:gth)?|\[?\s*msb\s*:\s*lsb\s*\]?|range)\s*$',
    re.I)


def _split_md_row(line: str) -> List[str]:
    """Split a markdown table row `| a | b | c |` into trimmed cells."""
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|'):
        s = s[:-1]
    return [c.strip() for c in s.split('|')]


def _is_md_delim_row(cells: List[str]) -> bool:
    """A markdown header/body delimiter row: every cell is dashes (with optional
    leading/trailing colons for alignment): `---`, `:--`, `--:`, `:-:`."""
    if not cells:
        return False
    return all(re.fullmatch(r':?-{2,}:?', c.replace(' ', '')) for c in cells if c != '')


def _strip_md_emphasis(cell: str) -> str:
    """Remove markdown decoration WITHOUT corrupting identifiers.

    Backticks are code-span markers (never inside an identifier) so strip them
    anywhere; `*`/`_` are emphasis markers only when they WRAP the token, so
    strip them only at the cell's leading/trailing edge. This preserves an
    internal underscore (`data_in`, `rst_n`) that a naive `[`*_]→''` would eat."""
    c = cell.replace('`', '').strip()
    c = re.sub(r'^[*_]+', '', c)
    c = re.sub(r'[*_]+$', '', c)
    return c.strip()


def _norm_dir(cell: str) -> Optional[str]:
    """Map a direction data-cell to canonical direction, else None.

    Strips markdown emphasis/backticks so `` `input` `` / `**in**` still match.
    Rejects anything that is not a pure direction token (so a Description cell
    that merely *contains* the word 'input' does not count as a direction)."""
    c = _strip_md_emphasis(cell).lower()
    return _DIR_TOKEN.get(c)


def _parse_width_cell(cell: str) -> Optional[int]:
    """Parse a width data-cell to an int bit count, else None.

    Accepts `8`, `[7:0]`, `7:0`, `8 bits`, `1` (scalar). Backtick/emphasis
    tolerant. Returns None for unparseable / empty cells (caller defaults to 1)."""
    c = _strip_md_emphasis(cell).lower()
    if not c or c in ('-', '--', 'n/a', 'na'):
        return None
    m = re.fullmatch(r'\[?\s*(\d+)\s*:\s*(\d+)\s*\]?', c)
    if m:
        return abs(int(m.group(1)) - int(m.group(2))) + 1
    m = re.fullmatch(r'(\d+)\s*(?:bits?)?', c)
    if m:
        v = int(m.group(1))
        return v if v >= 1 else None
    return None


def _parse_md_table_ports(text: str, union: bool = False) -> Tuple[List[Port], List[str]]:
    """Parse a markdown PIN/interface table into ports.

    Returns (ports, notes). `notes` carries an advisory string when a qualifying
    table header was found but some body rows could not be parsed into ports, so
    the caller can surface it (a partial parse must never be a silent 0-port skip).

    `union` (default False — preserves the single-best contract the conformance
    gates rely on): when True, UNION the ports of EVERY qualifying interface table
    (deduped by name, first-seen wins) instead of returning only the largest one.
    A spec often splits its interface across separate clock/reset, input, and
    output tables; the Phase-1 ingester needs all of them.
    """
    lines = text.splitlines()
    best_ports: List[Port] = []
    union_ports: List[Port] = []
    _seen_union = set()
    notes: List[str] = []
    i = 0
    n = len(lines)
    while i < n - 1:
        line = lines[i]
        if line.count('|') < 2:
            i += 1
            continue
        header = _split_md_row(line)
        # need a header followed by a markdown delimiter row to be a real table
        delim = _split_md_row(lines[i + 1]) if i + 1 < n else []
        if not _is_md_delim_row(delim) or len(delim) != len(header):
            i += 1
            continue
        name_col = next((k for k, h in enumerate(header) if _NAME_HDR.match(h)), None)
        dir_col = next((k for k, h in enumerate(header) if _DIR_HDR.match(h)), None)
        width_col = next((k for k, h in enumerate(header) if _WIDTH_HDR.match(h)), None)
        if name_col is None or dir_col is None:
            i += 1
            continue
        # walk body rows
        j = i + 2
        ports: List[Port] = []
        body_rows = 0
        dir_valued_rows = 0
        unparsed = 0
        while j < n:
            row = lines[j]
            if row.count('|') < 2 and not row.strip().startswith('|'):
                break
            if row.count('|') < 1:
                break
            cells = _split_md_row(row)
            if _is_md_delim_row(cells):     # closing/interior delimiter — skip
                j += 1
                continue
            if all(c == '' for c in cells):
                break
            body_rows += 1
            if len(cells) <= max(name_col, dir_col):
                unparsed += 1
                j += 1
                continue
            direction = _norm_dir(cells[dir_col])
            if direction is None:
                unparsed += 1
                j += 1
                continue
            dir_valued_rows += 1
            name = _strip_md_emphasis(cells[name_col])
            # a bare identifier name only (no spaces / link markup / prose)
            m = re.fullmatch(r'[A-Za-z_]\w*', name)
            if not m:
                unparsed += 1
                j += 1
                continue
            width = 1
            if width_col is not None and len(cells) > width_col:
                w = _parse_width_cell(cells[width_col])
                if w is not None:
                    width = w
            ports.append(Port(name, direction, width))
            j += 1
        # Accept this table ONLY if its direction column truly holds direction
        # tokens (≥2 direction-valued body rows, and the majority of body rows are
        # direction-valued) — this is what distinguishes an interface table from a
        # generic report/regmap table that happens to share a header word.
        if (ports and dir_valued_rows >= 2
                and dir_valued_rows * 2 >= body_rows):
            for p in ports:                       # accumulate for the union mode
                if p.name not in _seen_union:
                    _seen_union.add(p.name)
                    union_ports.append(p)
            if len(ports) >= len(best_ports):
                best_ports = ports
                notes = []
                if len(ports) < dir_valued_rows or unparsed:
                    notes = [
                        f"spec interface present as a table but only {len(ports)} "
                        f"port(s) parsed from {body_rows} row(s) — verify the "
                        f"interface table is fully captured."]
        i = j if j > i else i + 1
    return (union_ports if union else best_ports), notes


def _skip_balanced_parens(text: str, i: int) -> Optional[int]:
    """`text[i]` must be `(`. Return the index JUST PAST the matching `)`, or
    None if unbalanced. Balances nested parens so a `#( ... )` parameter block
    containing inner parens (`$clog2(BUFFER_DEPTH)`, `(IN_ROW > IN_COL) ? ..`,
    `{N{1'b1}}`) is consumed whole."""
    if i >= len(text) or text[i] != '(':
        return None
    depth, n = 0, len(text)
    while i < n:
        if text[i] == '(':
            depth += 1
        elif text[i] == ')':
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


# One ANSI port-list segment: an OPTIONAL direction (a continuation segment
# inherits the previous one), optional net/sign kinds, an optional packed
# dimension, the port name, an optional unpacked dimension. The TRAILING run is
# same-line whitespace ONLY (`[ \t]*`, not `\s*`) so the char right after a port
# name reveals whether the port ended its line (`,`/`)`/newline) or is trailed by
# a same-line prose word. Used ONLY to bound a TRUNCATED (unbalanced-`(`) header —
# see the S4-OVM1 fallback in `_module_port_region`.
_PORTLIST_SEG = re.compile(
    r'\s*(?P<dir>input|output|inout)?\s*'
    r'(?:(?:wire|reg|logic|signed|unsigned)\b\s*)*'
    r'(?:\[[^\]]*\]\s*)?'
    r'(?P<name>[A-Za-z_]\w*)'
    r'(?:[ \t]*\[[^\]]*\])?[ \t]*')
# A direction keyword at a genuine PORT POSITION — immediately preceded (modulo
# same-line whitespace) by a port-list separator `,` / newline. `_portlist_prefix_len`
# RESYNCS to it past a prose interruption, so a described / prose-named segment never
# cascade-drops the real ports after it. Keying on a SEPARATOR-anchored keyword (not a
# bare `\binput\b`) is what distinguishes a real later port (`…, output valid`) from a
# keyword merely MENTIONED inside a description (`… the input stream is latched`), so
# the resync cannot scrape a prose word as a phantom.
_RESYNC_KW_RE = re.compile(r'[,\r\n][ \t]*(input|output|inout)\b')


def _mask_comments_len(s: str) -> str:
    """Length-PRESERVING comment blanking — the non-truncating sibling of
    `strip_comments()`. `strip_comments` returns early on an UNTERMINATED `//`/`/*`
    (changing the string length); `_portlist_prefix_len` walks a TRUNCATED header
    where an unterminated comment is plausible AND maps masked-string indices back
    onto the RAW region, so length MUST be preserved. Mirrors `strip_comments`'
    token rules (`//` to end-of-line, `/* … */` block) but always emits spaces
    (newlines kept) and runs an unterminated comment to EOF. Aligning the bound's
    tokenization with the consumer's (`parse_verilog_ports` strip_comments BEFORE
    its port scan) stops an inline `// …` / `/* … */` in a truncated port list from
    cutting the region mid-list and dropping a real port. chip-AGNOSTIC."""
    out, i, n = [], 0, len(s)
    while i < n:
        two = s[i:i + 2]
        if two == '/*':
            end = s.find('*/', i + 2)
            stop = end + 2 if end != -1 else n
            out.append(''.join('\n' if c == '\n' else ' ' for c in s[i:stop]))
            i = stop
        elif two == '//':
            end = s.find('\n', i)
            stop = end if end != -1 else n
            out.append(' ' * (stop - i))
            i = stop
        else:
            out.append(s[i]); i += 1
    return ''.join(out)


def _portlist_prefix_len(region: str) -> int:
    """Length, measured from the opening `(`, of the well-formed ANSI port-list
    PREFIX of `region` (which must start with `(`).

    Bounds a TRUNCATED module header whose port list has no closing `);` AND is
    not followed by a body-boundary keyword. Without this bound the region runs to
    EOF and `parse_verilog_ports` harvests any PROSE word that merely follows the
    literal token `input`/`output`/`inout` as a phantom port. This walk recognises
    ports off the SAME structural anchor the consumer uses — the DIRECTION keyword
    `input`/`output`/`inout` — and keeps EVERY direction-anchored port, so it never
    DROPS a real declared port (a drop would §4.05-LEAK: the downstream conformance
    gate would false-SKIP a genuinely-missing RTL port). Rules:
      * a segment carrying a DIRECTION keyword is a real port (the keyword anchors
        it exactly as `parse_verilog_ports` keys on it), recorded EVEN when a
        same-line description trails its name (`input clk the system clock`,
        `output reg dout the input stream …`). The prose-NOUN blacklist does NOT
        gate a direction-anchored name (`input value` / `input signals` are
        legitimate ports — consistent with how the BALANCED header is parsed).
      * a bare identifier continues a list ONLY across a COMMA with an inherited
        direction (`input a, b, c`).
      * a PROSE segment — a copula sentence (`input is computed …`), a comma-
        continuation prose noun (`…, signals …`), or any name trailed by a same-
        line prose word — does NOT terminate the walk. It RESYNCS to the next
        DIRECTION keyword and continues, so a real later port (`… input rst the
        reset, output valid`, `input clk active, gated by enable, output done`) is
        NEVER cascade-dropped. The resync keys ONLY on the direction keyword — an
        intervening comma/newline INSIDE a description is prose punctuation, not a
        port-list separator (round-2 §4.05 review: a min(keyword, separator) resync
        landed on an in-prose comma and re-introduced the cascade-drop, and the
        per-port separator search was O(n²) on a long single-line prose tail).
    The walk ends at a STRUCTURAL boundary — `)`/`;`/fence/comment/EOF, a bare word
    that is neither a port nor a comma-continuation, or no further PORT-POSITION
    direction keyword. This bounds the trailing-prose run after a clean port list
    (#28's intent) WITHOUT the false-SKIP of dropping a real direction-declared
    port. The IRREDUCIBLE residual is a token lexically identical to a real port
    declaration (`input stream` inside the prose `… the input stream`); that is
    indistinguishable from a genuine header, the prior fallback harvested it too,
    and keeping it is the §4.05-SAFE direction (a bounded false-FIRE over-flag, not
    a false-SKIP defect-mask). chip-AGNOSTIC."""
    masked = _mask_comments_len(region)   # align tokenization with parse_verilog_ports
    n = len(masked)

    def _resync(p: int) -> int:
        """Index of the next PORT-POSITION direction keyword (>= p) on which real
        ports resume — a keyword anchored to a `,`/newline separator, so a keyword
        merely MENTIONED in the skipped prose (`… the input stream …`) is not a
        resync target. Returns -1 if none. Crosses a blank line: a blank line is a
        legitimate visual grouping of a newline-separated port list, so a real port
        after it (`input clk …`<blank>`input rst_n …`) must NOT be abandoned (round-3
        §4.05 review: a paragraph-break bound here false-SKIPped grouped reset/output
        ports). The residual — a PROSE line that starts, after a separator, with a
        lowercase `input`/`output` token — yields one bounded false-FIRE phantom, the
        §4.05-SAFE direction. O(distance): the scanned span is then consumed (i jumps
        to it), so the whole walk stays linear (no per-port scan-to-EOF)."""
        m2 = _RESYNC_KW_RE.search(masked, p)
        return m2.start(1) if m2 is not None else -1

    i = 1 if masked[:1] == '(' else 0
    last = i
    have_dir = False
    prev_comma = False
    while i < n:
        # Skip inter-token whitespace MANUALLY before matching, so `_PORTLIST_SEG`
        # is never applied to a long whitespace run that then fails the required
        # name (its two `\s*` groups would backtrack O(n²) on, e.g., a truncated
        # `(` followed by thousands of blank lines).
        while i < n and masked[i] in ' \t\r\n':
            i += 1
        if i >= n:
            break
        m = _PORTLIST_SEG.match(masked, i)
        if not m or m.end() == i:
            break                       # STRUCTURAL end: `)`, fence, `;`, a non-port char
        seg_dir = bool(m.group('dir'))
        is_cont = (not seg_dir) and have_dir and prev_comma
        if not (seg_dir or is_cont):
            break                       # STRUCTURAL: a bare word, not a port/continuation
        nm = m.group('name').lower()
        # --- PROSE segments: skip (resync), do NOT terminate the walk ----------- #
        # A copula/auxiliary verb as the "name" marks a SENTENCE (`input is computed
        # …`) — never a legal port name. (Gate copula verbs ONLY, NOT coordinating
        # function words like `a`/`an`: a single-letter `a` is a common real port.)
        if seg_dir and _NL_PORT_COPULA_RE.match(nm):
            r = _resync(m.end())
            if r < 0:
                break
            i = r; prev_comma = False; continue
        # A bare comma-continuation whose name is a known prose noun (`…, signals …`)
        # is a sentence continuation, not a port.
        if is_cont and nm in _NL_PORT_PROSE_NAMES:
            r = _resync(m.end())
            if r < 0:
                break
            i = r; prev_comma = False; continue
        # --- a real port (direction-anchored, or a clean comma-continuation) ----- #
        if seg_dir:
            have_dir = True
        j = m.end()
        ch = masked[j] if j < n else ''
        if ch == ',':
            last = j; i = j + 1; prev_comma = True; continue
        if ch in '\r\n':
            last = j; i = j; prev_comma = False; continue   # last port on its line
        if ch == '' or not (ch.isalpha() or ch == '_'):
            last = j; break             # `)`, EOR, code-fence, `;`, comment-now-space …
        # A same-line bare word trails the name.
        if not seg_dir:
            # a comma-continuation trailed by prose (`…, computed by …`) is prose
            r = _resync(j)
            if r < 0:
                break
            i = r; prev_comma = False; continue
        # A direction-anchored REAL port with a trailing same-line description:
        # RECORD it (never drop a direction-declared port), then resync to the next
        # real port so a clean later port is not cascade-dropped.
        last = j
        r = _resync(j)
        if r < 0:
            break
        i = r; prev_comma = False
    return last


def _module_port_region(text: str, prefer: str = "TopModule") -> Optional[str]:
    """Return the ANSI port-list inside `module name ( ... )`, or None.

    Lets a markdown spec carry a fenced ```verilog module(...)``` header without
    prose ("...provides valid outputs...") leaking false ports.

    When the spec embeds MULTIPLE module declarations (e.g. a reference or buggy
    module shown before the real target header — common in code-completion and
    bug-fix prompts), prefer the one named `prefer` (default TopModule, the target)
    so the contract is taken from the target header, not the embedded example.

    ORGANIC-20260618 (cascaded adder / image-rotation datapath /
    write buffer merge): the optional parameter block `#( ... )` is BALANCE-
    matched, not regex-`[^)]*`-matched. A real ANSI header whose param list
    embeds nested parens (`#( parameter X = $clog2(N) )`, `( (A>B)?A:B )`,
    `{N{1'b1}}`) was MISSED by the old `#\\s*\\([^)]*\\)` regex (it cannot span an
    inner `)`), so the contract extractor fell through to the prose-scan fallback
    and harvested English words as phantom ports. Balancing the param block reaches
    the real port-list `( ... )` and the phantom-port class disappears at source."""
    n = len(text)
    headers: List[Tuple[str, int, int]] = []   # (name, header_start, portlist_open)
    for m in re.finditer(r'\bmodule\s+(\w+)\s*', text):
        j = m.end()
        # optional `#( ... )` parameter block, balance-matched
        if j < n and text[j] == '#':
            k = j + 1
            while k < n and text[k] in ' \t\r\n':
                k += 1
            if k < n and text[k] == '(':
                end = _skip_balanced_parens(text, k)
                if end is None:
                    continue
                j = end
                while j < n and text[j] in ' \t\r\n':
                    j += 1
        if j < n and text[j] == '(':
            headers.append((m.group(1), m.start(), j))
    if not headers:
        return None
    name, start, open_i = next((h for h in headers if h[0] == prefer), headers[0])
    end = _skip_balanced_parens(text, open_i)
    if end is not None:
        return text[start:end - 1]      # exclude the closing ')'
    # ORGANIC-20260618 (Gray-to-binary converter) — a PARTIAL / truncated code template
    # may show the ANSI port list with NO closing `);` (the body decls start right
    # after the last port). The unbalanced `(` made this header un-matchable, so
    # the contract extractor fell through to the prose-scan fallback and scraped
    # English words ('Gray Input'->'Gray', '... is ...'->'is', 'by inverting'->'by',
    # 'upon changes'->'upon') as phantom ports. Bound the port-list region at the
    # first BODY boundary instead — the first line that begins a non-port body
    # declaration (`logic`/`wire`/`reg` WITHOUT input/output, `always`/`assign`/
    # `genvar`/`generate`/`localparam`/`function`/`task`) or `endmodule`. Within
    # this bounded region, parse_verilog_ports only harvests `input/output/inout`
    # declarations, so NO prose word can leak as a port. chip-AGNOSTIC.
    region = text[open_i:]
    boundary = re.search(
        r'(?m)^[ \t]*(?:'
        r'(?:logic|wire|reg|integer|genvar)\b'   # body net/var decl …
        r'|always\b|assign\b|generate\b|localparam\b|parameter\b'
        r'|function\b|task\b|initial\b|endmodule\b)',
        region)
    if boundary is not None:
        region = region[:boundary.start()]
    else:
        # S4-OVM1 — no body-boundary keyword follows the unbalanced `(`, so the
        # region above runs to EOF and parse_verilog_ports could harvest any PROSE
        # word that merely follows the literal token `input`/`output`/`inout`
        # (e.g. a single-line template `... output reg dout the input stream
        # carries result data` -> phantom ports `result`/`data`/…). Bound the
        # region to the well-formed comma-separated ANSI port-list PREFIX instead.
        # §4.05-safe: in this degraded truncated-header path this can only DROP a
        # real port, never ADD a phantom. chip-AGNOSTIC.
        region = region[:_portlist_prefix_len(region)]
    return text[start:open_i] + region


# An active-low-shaped reset name: trailing `_n`/`n`, or a leading `n` on a
# reset root (nrst / nreset). Used to INFER active-low polarity from the signal
# name when the prose gives no explicit "active-low" word. Conservative — only
# names that are unambiguously a reset.
_ACTIVE_LOW_RST_NAME = re.compile(
    r'^(?:'
    r'rst_?n|reset_?n|resetn'        # rst_n / rstn / reset_n / resetn
    r'|n_?rst|n_?reset|nrst|nreset'  # nrst / n_rst / nreset
    r'|[a-z]+_rst_n|[a-z]+_reset_n'  # <prefix>_rst_n / <prefix>_reset_n
    r')$', re.I)


def _soft_unwrap_sentences(text: str) -> List[str]:
    """Lower-cased REAL sentences: single newlines (hard wraps) become spaces,
    blank lines stay paragraph boundaries, then split on ./!/?"""
    low = text.lower()
    unwrapped = re.sub(r'[ \t]*\n(?![ \t]*\n)[ \t]*', ' ', low)
    return [s for s in re.split(r'(?<=[.!?\n])', unwrapped) if s.strip()]


_CONTROL_NAME = (r"\b(?:enabled?|status|valid|ready|button|indicator|interrupt|load|"
                 r"start|flag|clock|clk|data|[a-z]\w*_\w+)\b")


_RESET_MODE = r"a?sync(?:hronous(?:ly)?)?"
_RESET_LEVEL = r"(?:active[\s_-]*|asserted\s+)(?:low|high)"
_RESET_TRAIT = rf"\b(?:{_RESET_MODE}|{_RESET_LEVEL})\b"


def _reset_subject(name):
    port = (re.escape(name.lower()) if name else
            r"(?:\w+_)?[asn]?(?:rst|reset)(?:_?[nb]|_ni|_i|_in)?|por")
    return rf"\b(?:reset|{port})\b#?"


# A bare voltage may describe normal operation or release instead of assertion.
_ASSERTION_END = re.compile(
    r"(?:[ \t]+(?:when\s+asserted|during\s+reset|to\s+reset))?[ \t]*(?:[.;!?\n]|$)")


def expand_reset_references(text: str, name=None, *, reset_only=False) -> str:
    """Expand only a direct continuation of the last named signal.

    Keep separators intact for the ordinary declaration reader. An
    intervening subject ends the reference, including after a soft wrap.
    """
    is_denied = _sibling("_prose_polarity").is_denied

    reference = re.compile(
        r"^(\s*)(?:(?:its|the)\s+)?(polarity|(?:active\s+)?level|timing|mode|signal|it)\b"
        r"\s*(?:is\b|(?:must|shall|should)\s+be\b|:|=)\s*")
    subject = re.compile(_reset_subject(name))
    tail = re.compile(
        rf"(?:\s|[,():-]|{_RESET_TRAIT}|\b(?:signal|input|is|a|an|must|shall|should|be|"
        rf"normally|the|polarity|mode|timing|level)\b)*$")
    parts = re.split(r"([.;!?\n]+)", text)
    owner = None
    for i in range(0, len(parts), 2):
        sentence = parts[i]
        follow = reference.match(sentence)
        if follow and owner and is_denied(parts[i - 2]):
            # An excluded port is not a proven antecedent.
            owner = None
        if follow and (not reset_only or owner == "reset"):
            value = sentence[follow.end():]
            bare = re.match(r"(high|low)\b(?![ -]active)", value)
            if bare and _ASSERTION_END.match(value, bare.end()):
                value = "active-" + value
            if owner:
                label = {"level": "polarity", "active level": "polarity",
                         "timing": "mode"}.get(follow[2], follow[2])
                if owner == "reset" and label in ("polarity", "mode"):
                    owner += " " + label
                sentence = parts[i] = follow[1] + owner + ": " + value
            elif value != sentence[follow.end():]:
                sentence = parts[i] = follow[0] + value
        if not sentence.strip():
            continue
        # A structured list of named fields is already scoped by its key.
        owner = None
        if re.search(r"\bresets?:\s*name:", sentence):
            continue
        for match in subject.finditer(sentence):
            if tail.fullmatch(sentence, match.end()):
                owner = "reset"
        if not owner:
            named = re.search(rf"({_CONTROL_NAME})(?:\s+signal)?\s+(?:is|must|shall)\b", sentence)
            if named and not subject.fullmatch(named[1]):
                owner = named[1]
    return "".join(parts)


# What precedes a bare level: nothing, or a plain statement that the design is
# reset by it. Anything else can describe release, so it stays unproven.
_RESET_ACTION = (r"(?:(?:is|are|gets?|must\s+be|shall\s+be|should\s+be)\s+)?"
                 r"(?:resets?|clears?|cleared|initiali[sz]e[sd]?|(?:set|forced|driven|loaded)\s+to\s+(?:0|zero))")
_RESET_OBJECT = (r"(?:outputs?|registers?|flops?|flip-flops?|state|counters?|count|module|design|circuit|"
                 r"logic|block|device|fsm|machine|core|everything)")
_ASSERTION_LEAD = re.compile(
    r"\s*(?:(?:[-*+]|\d+\.)\s+)?(?:the\s+)?"
    rf"(?:(?:(?:all\s+)?{_RESET_OBJECT}\s+)?{_RESET_ACTION}(?:\s+(?:all\s+|the\s+)?{_RESET_OBJECT})?"
    r"(?:\s+to\s+(?:0|zero))?,?\s+(?:when|whenever|while|if)\s+(?:the\s+)?)?")
_RELEASE_LEVEL = re.compile(
    r"\b(?:de-?assert\w*|inactive|idle|releas\w*|normal\w*|exit\w*|leav\w*|out\s+of)\b[^.;!?]*\b(?:high|low)\b")


def _sentence_start(text: str, at: int) -> int:
    """A line break ends a sentence only after punctuation, a blank line or before a bullet."""
    ends = [m.end() for m in re.finditer(r"[.;!?]|:[ \t]*\n|\n[ \t]*\n|\n(?=[ \t]*(?:[-*+]|\d+\.)[ \t])", text[:at])]
    return ends[-1] if ends else 0


def reset_traits(text: str, name: Optional[str] = None, *,
                 default_async=None, default_high=None, edge_level=False
                 ) -> Tuple[Optional[bool], Optional[bool]]:
    """Return (asynchronous, active_high) for one reset. Missing facts keep
    the caller's convention. Unresolved or conflicting claims never do.
    """
    # A table cell or an emphasized level is still a declaration.
    text = text.lower().translate(str.maketrans("（），；：", "(),;:", "`*\""))
    text = re.sub(r"\b(high|low)[ -]active\b", r"active-\1", text)
    text = re.sub(r"\basserted\s+at\s+(?:a\s+)?(high|low)\s+level\b", r"asserted \1", text)
    signal = _reset_subject(name)
    word = _RESET_TRAIT
    edge = r"(?:positive|negative)[-\s]edge[-\s]?triggered"
    # A reset row may put direction, width or a check mark between the
    # subject and its description. Keep the description and its boundaries.
    row = (rf"(?m)^[ \t]*\|[ \t]*(?:{signal}|reset_(?:polarity|synchronicity|mode))"
           r"[ \t]*\|(?:[ \t]*(?:input|output|in|out|\d+(?:[- ]?bits?)?|[^\w\s|]+)[ \t]*\|)*")
    text = re.sub(row + r"(?:[ \t]*[^\x00-\x7f]+\()?", "reset: ", text)
    # Structured reset entries carry named fields, unlike unrelated columns.
    fields = (rf"\bresets?:\s*name:\s*{signal}"
              rf"((?:\s*;\s*(?:polarity|sync|mode):\s*{word}){{1,2}})")
    text = expand_reset_references(text, name)
    # Match adjectives on the reset itself, never an entire line or sentence.
    before = (rf"({word}(?:\s+(?:or\s+)?{word})?)\s+(?:{edge}\s+)?"
              rf"(?:(?:global|external|functional|device|hardware|system)\s+)*{signal}(?!\s+all\s+outputs\b)")
    listed = rf"(?:^|[.;:!?]\s*|\ban?\s+)({word}(?:,\s*|\s+and\s+){word})\s+{signal}"
    join = (r"(?:\s*[(|]\s*|(?:\s*,\s*|\s+)(?:(?:and|or|with)\s+)?"
            r"(?:(?:is|(?:must|shall|should)\s+be)\s+)?)")
    # Do not consume the next signal in "reset, active-low enable".
    end = (r"(?=\s*(?:$|[.,;:)|(]|\n(?!\s*signals?\b)|"
           r"\b(?:and|at|with|by|during|for|on|in|when|while|before|after|until|if|"
           r"signal\s+that|input(?=[.,;]|$)|polarity|\w+\s+reset|"
           r"resettable|initializes?|resets?|clears?|to)\b))")
    after = (rf"{signal}(?:\s+(?:signal|input|resets?\s+into\s+state\s+\w+\s+and|"
             rf"is\s+registered\s+to\s+the\s+clock\s+and))?"
             rf"\s*(?:(?:is|with|,\s*which\s+is|(?:shall|must|should|can)\s+be)\s+|[:,(]\s*)?"
             rf"(?:(?:the|an?|normally|asserted)\s+)?"
             rf"(?:(?:polarity|timing|mode)(?:\s*(?:is|[:=]|[^\x00-\x7f]+))?\s*)?"
             rf"({word}(?:{join}{word}){{0,2}}){end}")
    inverted = rf"({word})\s+is\s+the\s+(?:polarity|mode|timing)\s+of\s+{signal}"
    modes, levels = set(), set()
    qualifier = re.compile(word + r"(?!\s*:)")  # omit the key in "sync: asynchronous"

    def trait(token):
        if token.endswith(("high", "low")):
            return levels, token.endswith("high")
        return modes, token.startswith("a")

    denied = {m.end() for m in re.finditer(
        rf"\b(?:not|no|without|never)\s+(?:an?\s+)?(?={word})", text)}
    verb = rf"\b({_RESET_MODE})\s+resets\s+to\b"
    for pattern in (before, listed, after, fields, inverted, verb):
        for match in re.finditer(pattern, text):
            for token in qualifier.findall(match[1]):
                values, value = trait(token)
                values.add(None if match.start(1) in denied else value)

    # A missing trait can use the caller's convention. A qualifier in
    # the reset clause that we could not bind must instead go to the author.
    # Keep dependent phrases, but split off a new subject or control.
    other = (rf"(?:(?:the\s+)?\w+\s+(?:is|are|shall|must)\b|(?:an?\s+)?{word}"
             rf"(?:\s+{word})?\s+(?!(?:at|with|on|when|during|for|input|polarity)\b)\w+)")
    boundary = (rf"[.;!?\n]|,(?!\s*(?:an?\b|which\b|and\b|{word}))|"
                rf"(?:,|\b(?:and|but|with|whereas|when|while)\b)(?=\s*{other})")
    # Unassigned modifiers outside a reset clause also preclude a
    # convention. Only a positive link to another control exempts them.
    modifiers = rf"{word}(?:\s+(?:and\s+)?{word})?"
    unrelated = re.compile(
        rf"{_CONTROL_NAME}(?:\s+signal)?\s*(?:(?:is|(?:shall|must)\s+be)\s+|[:(]\s*){modifiers}|"
        rf"{modifiers}\s+(?:{_CONTROL_NAME}|process\b)")
    for clause in re.split(boundary, text):
        subject = re.search(signal, clause)
        if not subject:
            for m in qualifier.finditer(unrelated.sub(" ", clause)):
                values, _ = trait(m[0])
                if values is levels:
                    default_high = None
                else:
                    default_async = None
            continue
        if not levels and re.search(rf"{signal}\s+polarity\b", clause):
            default_high = None
        if not modes and re.search(rf"{signal}\s+(?:timing|mode)\b", clause):
            default_async = None
        # Do not attach "active-low enable controls reset" to reset.
        prefix = clause[:subject.start()]
        other_predicate = re.search(r"\b(?:is|are|controls|clears|drives|gates)\b", prefix)
        for m in qualifier.finditer(clause):
            values, value = trait(m[0])
            if value in values or (m.start() < subject.start() and other_predicate):
                continue
            values.add(None)

    # A release condition can mention the opposite voltage. Use bare
    # levels only if there is no explicit active-level declaration.
    if not levels:
        predicate = (rf"{signal}(?:\s+signal)?(?:\s+(?:polarity|level))?"
                     rf"(?:\s+(?:is|if|(?:must|shall|should)\s+be)\s+|\s*[:=]\s*)(high|low)\b")
        for m in re.finditer(predicate, text):
            start = _sentence_start(text, m.start())
            levels.add(m[1] == "high" if _ASSERTION_END.match(text, m.end())
                       and _ASSERTION_LEAD.fullmatch(text, start, m.start())
                       and not _RELEASE_LEVEL.search(text, start, m.end()) else None)
        if not levels and _RELEASE_LEVEL.search(text):
            default_high = None
    if edge_level:
        for m in re.finditer(rf"\b(?:asynchronous\s+)?({edge})\s+(?:asynchronous\s+)?{signal}", text):
            levels.add(m[1].startswith("positive"))

    def resolve(values, default):
        if not values:
            return default
        return next(iter(values)) if len(values) == 1 else None

    return resolve(modes, default_async), resolve(levels, default_high)


# Only complete, explicit same-scope named signal declarations qualify here.
# The legacy inference remains useful for ordinary prose, but it cannot choose
# between two incompatible authoritative statements. Conditional, historical,
# illustrative, negated, quoted or unscoped claims are not a proven conflict.
_SIGNAL_DECL_RE = re.compile(
    r"(?:the\s+)?(?P<role>reset|output)(?:\s+signal)?\s+"
    r"(?P<tick>`?)(?P<name>[A-Za-z_][A-Za-z0-9_$]*)(?P=tick)"
    r"(?:\s+(?:is|shall\s+be|must\s+be)\s+|\s*:\s*)"
    r"(?P<values>[^.]+)\.?", re.I)
_SIGNAL_NAME_FIRST_RE = re.compile(
    r"(?:the\s+)?(?P<tick>`?)(?P<name>[A-Za-z_][A-Za-z0-9_$]*)(?P=tick)\s+"
    r"(?P<role>reset|output)(?:\s+signal)?"
    r"(?:\s+(?:is|shall\s+be|must\s+be)\s+|\s*:\s*)"
    r"(?P<values>[^.]+)\.?", re.I)
_SIGNAL_VALUES = {
    'reset': {'synchronous': ('reset_mode', 'synchronous'),
              'asynchronous': ('reset_mode', 'asynchronous'),
              'active-high': ('reset_polarity', 'active-high'),
              'active-low': ('reset_polarity', 'active-low')},
    'output': {'registered': ('latency_registered', True),
               'combinational': ('latency_registered', False),
               'unregistered': ('latency_registered', False),
               'non-registered': ('latency_registered', False)},
}
# Framing, not mere domain vocabulary (e.g. reference clock, reset mode,
# optional interface). Only explicit section/context instructions suppress
# a later run of named declarations.
_NON_GOVERNING_SECTION = re.compile(
    r"^(?:examples?|illustrations?|alternatives?|options?|variants?|modes?|"
    r"conditional|legacy|historical|history|discussion|comparison|scenario|"
    r"tests?|reference|proposal|draft|obsolete|superseded|deprecated|prior|"
    r"previous|formerly|earlier|optional|quoted|quotation|if|when)\b", re.I)
_NON_GOVERNING_PROSE = re.compile(
    r"^(?:for|in|during|under|while|if|when|obsolete|superseded|deprecated|"
    r"historical|legacy|formerly|previous|earlier)\b|"
    r"\b(?:do not use|not applicable|ignore the following|only if|"
    r"quoted for comparison|for illustration only|for reference only|"
    r"(?:requirements?|statements?)\s+(?:are|is)\s+optional|"
    r"(?:following|these)\s+(?:obsolete|superseded|deprecated|historical|"
    r"alternative|optional)\b)", re.I)
_GOVERNING_SECTION = re.compile(
    r"^(?:current|applicable|normative|actual|governing)\s+"
    r"(?:requirements?|specifications?|behavior|behaviour)\s*[.:]?$", re.I)
_MODULE_SCOPE_RE = re.compile(
    r'(?:module\s+name:\s*|module(?:\s+named)?\s+)`?([A-Za-z_]\w*)`?(?:\b|\s|\.|$)', re.I)


_ENUM_NAME = r"(?:field\s+)?`?([A-Za-z_]\w*)`?"
_ENUM_NUMBER = r"[0-9]{1,32}"
_ENUM_RANGE = rf"({_ENUM_NUMBER})\s*(?:\.\.|-|through|to)\s*({_ENUM_NUMBER})"


def _enum_statement(sentence):
    """Only complete decimal domains and explicit individual memberships."""
    line = sentence.removesuffix(".")
    member = re.fullmatch(rf"{_ENUM_NAME}\s*=\s*({_ENUM_NUMBER})\s+is\s+(valid|invalid|reserved)", line, re.I)
    if member:
        name, number, state = member.groups()
    else:
        member = re.fullmatch(rf"(?:value\s+)?({_ENUM_NUMBER})\s+is\s+(valid|invalid|reserved)\s+for\s+{_ENUM_NAME}", line, re.I)
        if member:
            number, state, name = member.groups()
    if member:
        return "field", name, f"validity of {int(number)}", state.lower() == "valid", sentence

    domain = re.fullmatch(rf"(?:the\s+)?(?:valid|legal|allowed)\s+values\s+(?:for|of)\s+{_ENUM_NAME}\s*(?:are\s+|:\s*)(.+)", line, re.I)
    if not domain:
        domain = re.fullmatch(rf"{_ENUM_NAME}\s+(?:valid|legal|allowed)\s+values\s*(?:are\s+|:\s*)(.+)", line, re.I)
    if not domain:
        domain = re.fullmatch(rf"{_ENUM_NAME}\s+(?:accepts|allows)\s+(?:exactly|only)\s+(.+)", line, re.I)
    if domain:
        name, body = domain.groups()
    else:
        all_values = re.fullmatch(rf"all\s+values\s+from\s+{_ENUM_RANGE}\s+are\s+valid\s+for\s+{_ENUM_NAME}", line, re.I)
        if not all_values:
            return None
        low, high, name = all_values.groups()
        if int(low) <= int(high):
            return "field", name, "valid range", (int(low), int(high)), sentence
        return None

    # Merge consecutive list entries without expanding a potentially huge range.
    span = re.fullmatch(rf"{_ENUM_RANGE}(?:,?\s+(?:except|excluding)\s+({_ENUM_NUMBER}))?", body, re.I)
    if span:
        lo, hi = int(span[1]), int(span[2])
        intervals = [(lo, hi)]
        if span[3]:
            skip = int(span[3])
            if not lo <= skip <= hi:
                return None
            intervals = [(lo, skip - 1), (skip + 1, hi)]
        intervals = [(a, b) for a, b in intervals if a <= b]
    else:
        if body.startswith("{") and body.endswith("}"):
            body = body[1:-1].strip()
        parts = [part.strip() for part in body.split(",")]
        if not all(re.fullmatch(_ENUM_NUMBER, part) for part in parts):
            return None
        intervals = []
        for value in sorted(set(map(int, parts))):
            if intervals and intervals[-1][1] + 1 == value:
                intervals[-1] = intervals[-1][0], value
            else:
                intervals.append((value, value))
    if intervals:
        return "field", name, "valid values", tuple(intervals), sentence


def _explicit_signal_claims(text: str) -> dict:
    """Retain only consecutive explicit source statements in one known scope.

    A blank line (also the source gatherer's document separator), nondeclaration,
    heading, quote or code block starts a new assertion run. Unknown intervening
    context may describe another domain, module, or historical condition: it is
    never evidence that two separated statements govern the same signal.
    """
    claims = {}
    headings = []
    module_scope = None
    run = 0
    fence = None
    comment = False
    blocked_level = None
    group_scope = None
    group_direction = None
    for line_number, raw in enumerate(text.splitlines()):
        # Normalize a top-level bullet before interpreting its context; an
        # indented bullet remains untrusted as possible nested/quoted content.
        line = re.sub(r'^(?:[-*+]\s+|\d+\.\s+)', '', raw.strip())
        if comment:
            group_scope = group_direction = None
            if '-->' in line or '*/' in line:
                comment = False
            run += 1
            continue
        if '<!--' in line or '/*' in line:
            group_scope = group_direction = None
            comment = ('<!--' in line and '-->' not in line or
                       '/*' in line and '*/' not in line)
            run += 1
            continue
        marker = re.match(r'^\s*(`{3,}|~{3,})', raw)
        if marker:
            group_scope = group_direction = None
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            run += 1
            continue
        if fence is not None or line.startswith(('>', '//', '"', "'")):
            group_scope = group_direction = None
            run += 1
            continue
        heading = re.fullmatch(r'(#{1,6})\s+(.+)', line)
        if heading:
            level, title = len(heading[1]), heading[2]
            headings = [(n, h, i) for n, h, i in headings if n < level]
            # Two conventional sibling port headings may share the explicit
            # owning module/interface scope; arbitrary headings never do.
            group = re.fullmatch(r"(input|output|inout)\s+ports?\s*:?", title, re.I)
            if (group and module_scope is not None and blocked_level is None
                    and not any(_NON_GOVERNING_SECTION.search(h) for _, h, _ in headings)):
                parent_scope = (module_scope, tuple(headings))
                if group_scope is None or group_scope[:2] != parent_scope:
                    group_scope = (*parent_scope, run)
                group_direction = group[1].lower()
                headings.append((level, title, line_number))
                run += 1
                continue
            group_scope = group_direction = None
            headings.append((level, title, line_number))
            module = _MODULE_SCOPE_RE.match(title)
            if module:
                module_scope = module[1]
            elif level == 1:
                module_scope = None
            # An introductory non-governing paragraph owns its nested
            # headings; a heading inside it is not a fresh source authority.
            if (blocked_level is not None and level <= blocked_level
                    and (_GOVERNING_SECTION.fullmatch(title) or module)):
                blocked_level = None
            if _NON_GOVERNING_SECTION.search(title):
                blocked_level = level if blocked_level is None else min(level, blocked_level)
            run += 1
            continue
        if not line:
            # This also preserves the boundary of text joined from distinct
            # source files. Never bind opposing statements across that join.
            run += 1
            continue
        # A positively identified current governing section can end an
        # earlier introductory paragraph, but not a deeper nested context.
        context_level = headings[-1][0] if headings else 0
        if (_GOVERNING_SECTION.fullmatch(line) and blocked_level is not None
                and context_level <= blocked_level
                and not any(_NON_GOVERNING_SECTION.search(h) for _, h, _ in headings)):
            blocked_level = None
            group_scope = group_direction = None
            run += 1
            continue
        module = _MODULE_SCOPE_RE.match(line)
        if module and not _NON_GOVERNING_SECTION.search(line):
            group_scope = group_direction = None
            # A module mentioned inside an alternative/conditional context
            # cannot itself revoke that context.
            if blocked_level is None:
                module_scope = module[1]
            run += 1
            continue
        if (blocked_level is not None or any(_NON_GOVERNING_SECTION.search(h) for _, h, _ in headings)
                or raw.startswith((' ', '\t'))):
            group_scope = group_direction = None
            run += 1
            continue
        group = re.fullmatch(r"(input|output|inout)\s+ports?\s*:", line, re.I)
        if group and module_scope is not None:
            parent_scope = (module_scope, tuple(headings))
            if group_scope is None or group_scope[:2] != parent_scope:
                group_scope = (*parent_scope, run)
            group_direction = group[1].lower()
            run += 1
            continue
        # A port-list label starts a fresh declaration run, but must not
        # reactivate declarations in a conditional or quoted scope.
        if re.fullmatch(r"(?:interface|ports?|port list)\s*:", line, re.I):
            group_scope = group_direction = None
            run += 1
            continue
        # Only whole declaration bullets. A trailing condition, a symbolic
        # width or an omitted width cannot establish a numeric disagreement.
        bullet = raw.strip()
        decl = bullet.removesuffix(".").rstrip()
        port = _NL_PORT_LABEL.fullmatch(decl) or _NL_PORT.fullmatch(decl)
        implicit = (re.fullmatch(r"[-*]\s+`?([A-Za-z_]\w*)`?\s*(?:\(\s*(\d+)\s*bits?\s*\))?", decl, re.I)
                    if group_direction and port is None else None)
        if (port and not port.groupdict().get("tail")) or implicit:
            direction, name, width = (port.group(1, 2, 3) if port
                                      else (group_direction, implicit[1], implicit[2]))
            if not _nl_port_is_prose(name, "", bool(width)):
                owner = (group_scope or (module_scope, tuple(headings), run), "port", name)
                claims.setdefault((*owner, "direction"), {}).setdefault(direction.lower(), bullet)
                if width and width.isdecimal():
                    claims.setdefault((*owner, "width"), {}).setdefault(width.lstrip("0") or "0", bullet)
                continue
        group_scope = group_direction = None
        sentences = re.split(r'(?<=\.)[ \t]+', line)
        parsed = []
        for sentence in sentences:
            enum = _enum_statement(sentence)
            if enum:
                parsed.append(enum)
                continue
            match = _SIGNAL_DECL_RE.fullmatch(sentence) or _SIGNAL_NAME_FIRST_RE.fullmatch(sentence)
            if match is None:
                break
            role, name = match['role'].lower(), match['name']
            literals = re.split(r'\s*(?:,\s*(?:and\s+)?|\s+and\s+)\s*', match['values'].lower())
            literals = [re.sub(r'[\s_]+', '-', value.strip()) for value in literals]
            if not literals or any(value not in _SIGNAL_VALUES[role] for value in literals):
                break
            parsed.extend((role, name, *_SIGNAL_VALUES[role][value], sentence) for value in literals)
        else:
            for role, name, field, value, quote in parsed:
                key = ((module_scope, tuple(headings), run), role, name, field)
                claims.setdefault(key, {}).setdefault(value, quote)
            continue
        # Inspect the whole nondeclaration, not just its first word. An
        # explicit signal named 'mode' is parsed above and is not mistaken
        # for contextual prose. Unknown text still separates assertion runs.
        if line.endswith(':') or _NON_GOVERNING_PROSE.search(line):
            blocked_level = headings[-1][0] if headings else 0
        run += 1
    return claims


def _signal_conflicts(claims: dict) -> List[dict]:
    # Clarification consumes two readings per question. More than two
    # explicit widths must not make the conflict disappear.
    rows = []
    for (scope, role, name, field), alternatives in claims.items():
        if role == "field" and field != "valid values":
            # A positive range says nothing about values outside it. Compare
            # only membership it actually requires against a complete domain.
            domains = claims.get((scope, role, name, "valid values"), {})
            ranges = claims.get((scope, role, name, "valid range"), {})
            if field == "valid range":
                if domains:
                    domain, quote = next(iter(domains.items()))
                    for (lo, hi), assertion in ranges.items():
                        if not any(a <= lo <= hi <= b for a, b in domain):
                            rows.append({"module": scope[0], "role": role, "signal": name,
                                         "field": "valid values", "readings": [
                                             {"value": domain, "excerpt": quote},
                                             {"value": f"includes {lo}..{hi}", "excerpt": assertion}]})
                            break
                continue
            number = int(field.split()[-1])
            alternatives = alternatives.copy()
            if domains:
                from bisect import bisect_right
                domain, quote = next(iter(domains.items()))
                index = bisect_right(domain, (number, float("inf"))) - 1
                allowed = index >= 0 and number <= domain[index][1]
                # A reserved code can qualify a plain range. An exhaustive
                # list or an explicit "all"/"exactly" leaves no such latitude.
                reserved = re.search(r"\breserved\b", alternatives.get(False, ""), re.I)
                if not (allowed and reserved and re.search(_ENUM_RANGE, quote, re.I)
                        and not re.search(r"\b(?:exactly|only)\b", quote, re.I)):
                    alternatives.setdefault(allowed, quote)
            for (lo, hi), quote in ranges.items():
                if lo <= number <= hi:
                    alternatives.setdefault(True, quote)
                    break
        if len(alternatives) < 2:
            continue
        first, *rest = alternatives.items()
        for other in rest:
            rows.append({'module': scope[0], 'role': role, 'signal': name, 'field': field,
                         'readings': [{'value': value, 'excerpt': quote}
                                      for value, quote in (first, other)]})
    return rows


def explicit_signal_conflicts(text: str) -> List[dict]:
    """Find opposing explicit named declarations without inferring scope.

    It neither resolves a contract nor interprets conditions. Per-document
    callers retain the original source boundaries and exact excerpts.
    """
    return _signal_conflicts(_explicit_signal_claims(text)) + supplied_rtl_reset_conflicts([text])


# The document has to say that the supplied RTL itself may not change. Without
# that statement a differing implementation is the work, not a second authority.
_RTL_OBJECT = (r"(?:(?:the|this|that|any|all|your)\s+)*(?:(?:supplied|provided|given|existing|original|"
               r"authoritative|current|attached|above|below|following)\s+)*"
               r"(?:(?:module\s+)?`(?P<named>[A-Za-z_][\w$]*)(?:\.s?vh?)?`(?:\s+(?:module|rtl|file|source|code))?|"
               r"module\s+(?P<plain>[A-Za-z_][\w$]*)|"
               r"(?:(?:systemverilog|verilog|rtl|hdl|source|module)\s+)*"
               r"(?:rtl|modules?|code|source|files?|implementation|event\s+controls?))"
               r"(?:\s+(?:above|below))?")
_RTL_EDIT = r"(?:modif(?:y|ied)|chang(?:e|ed)|edit(?:ed)?|alter(?:ed)?|rewrit(?:e|ten))"
_RTL_FROZEN = [re.compile(pattern + r"(?:\s+(?:in\s+any\s+way|at\s+all))?\s*(?=[.,;]|$)", re.I) for pattern in (
    rf"\b(?:do\s+not|(?:must|may|shall)\s+not|cannot|never)\s+{_RTL_EDIT}\s+{_RTL_OBJECT}",
    rf"^(?:[-*+]\s+)?{_RTL_OBJECT}\s+(?:is|are)\s+(?:authoritative\s*(?:,|and|,\s*and)\s*)?(?:(?:must|may|shall)\s+not\s+be|cannot\s+be)\s+{_RTL_EDIT}",
    rf"^(?:[-*+]\s+)?{_RTL_OBJECT}\s+(?:is\s+authoritative\s+and\s+)?(?:(?:must|may|shall)\s+not|cannot)\s+be\s+{_RTL_EDIT}",
    rf"^(?:[-*+]\s+)?{_RTL_OBJECT}\s+(?:is|are|(?:must|shall)\s+(?:be|remain|stay))\s+(?:authoritative\s+and\s+)?"
    r"(?:(?:left|kept|preserved)\s+)?(?:immutable|read-only|frozen|unchanged|unmodified|as[\s-]is|(?:not\s+(?:to\s+be\s+)?(?:modifiable|modified|changed)))",
    rf"\b(?:do\s+not|(?:must|may|shall)\s+not|cannot|never)\s+make\s+(?:any\s+)?(?:changes?|modifications?|edits?)\s+to\s+{_RTL_OBJECT}",
    rf"(?<!not )(?<!not to )(?<!not required to )(?<!not need to )(?<!not have to )(?<!n't need to )(?<!n't have to )\b(?:keep|preserve|leave)\s+{_RTL_OBJECT}\s+(?:unchanged|unmodified|verbatim|as[\s-]is|exactly\s+as\s+(?:is|given|supplied|provided))",
)]
# Any permission to change the logic leaves the authority of the RTL unclear.
_RTL_LOGIC = r"\b(?:rtl|resets?|logic|modules?|code|source|implementation|event\s+controls?|always)\b"
_RTL_PERMISSION = re.compile(
    r"^(?:.*"
    r"\b(?:may|can|should|must|shall|(?<!not )(?:allowed|free|permitted|need|required|have)\s+to)\s+(?:\w+ly\s+|also\s+)?"
    rf"(?:{_RTL_EDIT}|update|revise|fix|correct|repair|replace|convert)\b.*{_RTL_LOGIC}|"
    rf".*\b(?:changes?|modifications?|edits?|updates?)\s+to\b.*{_RTL_LOGIC}.*\b(?:is|are)\s+(?:allowed|permitted|acceptable|expected|required)\b|"
    rf".*{_RTL_LOGIC}.*\b(?:may|can|should|must|shall)\s+(?:\w+ly\s+|also\s+)?be\s+(?:{_RTL_EDIT}|fixed|corrected|repaired|updated|revised|replaced|converted)\b|"
    rf"(?:[-*+]\s+)?(?:please\s+)?(?:{_RTL_EDIT}|update|revise|fix|correct|repair|replace|convert)\b.*{_RTL_LOGIC})", re.I)
_RTL_UNRELATED = re.compile(r"\b(?:test\s*bench(?:es)?|documentation)(?:\s+(?:code|modules?|source|logic|rtl))?\b", re.I)
_RTL_EXCEPTION = re.compile(r"\b(?:unless|except|(?<!-)only|other\s+than|besides|if|when|until|optional(?:ly)?|"
                            r"may\s+be|example|obsolete|superseded|deprecated|legacy|previous)\b", re.I)
_SUPPLIED_MODULE_RE = re.compile(r"^[ \t]*module[ \t]+(?:(?:automatic|static)[ \t]+)?([A-Za-z_][\w$]*)"
                                 r"(?=(?:\s|/\*.*?\*/|//[^\n]*\n)*[#(;]).*?\bendmodule\b", re.M | re.S)


def _governing_offsets(text: str):
    """A test of whether the enclosing headings and introduction at an offset govern."""
    from bisect import bisect_right
    comments = [m.span() for m in re.finditer(r"/\*.*?(?:\*/|\Z)|<!--.*?(?:-->|\Z)", text, re.S)]
    opened = [start for start, _ in comments]

    def commented(at: int) -> bool:
        index = bisect_right(opened, at) - 1
        return index >= 0 and at < comments[index][1]
    starts, states, offset = [], [], 0
    headings, fence, last = [], None, ""
    for raw in text.splitlines(keepends=True):
        starts.append(offset)
        states.append(not (any(_NON_GOVERNING_SECTION.search(title) for _, title in headings) or last.endswith(":")
                           and (_NON_GOVERNING_SECTION.search(last) or _NON_GOVERNING_PROSE.search(last))))
        offset += len(raw)
        if commented(starts[-1]):
            continue
        marker = re.match(r"^\s*(`{3,}|~{3,})", raw)
        heading = re.fullmatch(r"(#{1,6})\s+(.+)", raw.strip()) if fence is None else None
        if marker:
            fence = marker[1] if fence is None else None if raw.strip().startswith(fence) else fence
        elif heading:
            headings = [(n, title) for n, title in headings if n < len(heading[1])]
            headings.append((len(heading[1]), heading[2]))
            last = ""
        elif fence is None and raw.strip():
            last = raw.strip()

    def governs(at: int) -> bool:
        line = bisect_right(starts, at) - 1
        return (line < 0 or states[line]) and not commented(at)
    return governs


def _frozen_rtl_names(text: str) -> Set[Optional[str]]:
    """Modules a complete prose sentence makes immutable; None means the supplied RTL."""
    # Blank RTL and fenced text at equal length, so offsets still name the source.
    blank = lambda match: re.sub(r"[^\n]", " ", match[0])
    prose = _SUPPLIED_MODULE_RE.sub(blank, text)
    prose = re.sub(r"(?ms)^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[`~]*[ \t]*$|\Z)", blank, prose)
    names: Set[Optional[str]] = set()
    governs = None
    for match in re.finditer(r"(?:[^\n.;]|\.(?=\w)|\n(?![ \t]*(?:\n|[-*+#>]\s|\d+\.\s)))+", prose):
        sentence = " ".join(match[0].split())
        if not sentence or sentence.startswith((">", '"', "'", "//", "#")):
            continue
        if _RTL_PERMISSION.search(_RTL_UNRELATED.sub("", sentence)):
            return set()
        found = next(filter(None, (pattern.search(sentence) for pattern in _RTL_FROZEN)), None)
        if found is None or _RTL_EXCEPTION.search(sentence) or _NON_GOVERNING_PROSE.search(sentence):
            continue
        governs = governs or _governing_offsets(text)
        if governs(match.start()):
            names.add(found["named"] or found["plain"])
    return names


def _rtl_reset_semantics(region: str, signal: str) -> Optional[dict]:
    """{'reset_mode', 'reset_polarity', 'excerpt'} proven by one module, else None.

    Every procedural use has to be the plain leading reset test. Conditional
    compilation or generation, a derived or gated reset, and blocks that differ
    from each other leave the meaning unproven.
    """
    _module_scan_text = _sibling("_design_module_set")._module_scan_text
    _procedural_statement_end = _sibling("rtl_hygiene_lint")._procedural_statement_end
    code = _module_scan_text(region)
    name = rf"(?<![\w$.`]){re.escape(signal)}(?![\w$])"
    if (re.search(r"`(?:if|ifn|els|elsi|en)def?\b|`elsif\b|`else\b", code)
            or not re.search(rf"\binput\b(?:(?!\b(?:input|output|inout)\b)[^;)])*{name}", code)):
        return None
    test = re.compile(rf"\s*(?:begin\b(?:\s*:\s*\w+)?\s*)?if\s*\(\s*(?:(?P<not>[!~])\s*\(?\s*{name}\s*\)?|"
                      rf"{name}(?:\s*={{2,3}}\s*(?:1\s*'\s*[bdh]\s*)?(?P<level>[01]))?)\s*\)")
    evidence, rest, cursor = [], [], 0
    for block in re.finditer(r"\b(?:always(?:_ff|_comb|_latch)?|initial)\b", code):
        if block.start() < cursor:
            continue
        rest.append(code[cursor:block.start()])
        event = re.compile(r"\s*@\s*\(([^()]*)\)").match(code, block.end())
        body = event.end() if event else block.end()
        cursor = max(_procedural_statement_end(code, body), body)
        if block[0] == "initial":
            continue
        terms = [" ".join(term.split()) for term in re.split(r",|\bor\b", event[1])] if event else []
        own = [term for term in terms if re.search(name, term)]
        if not own and not re.search(name, code[body:cursor]):
            continue
        lead = test.match(code, body)
        if lead is None or not all(re.match(r"(?:pos|neg)edge\b", term) for term in terms):
            return None
        active = "active-low" if lead["not"] or lead["level"] == "0" else "active-high"
        if own:
            if own != [("negedge " if active == "active-low" else "posedge ") + signal] or len(terms) < 2:
                return None
        elif len(re.findall(name, code[body:cursor])) != 1:
            return None
        if not own:
            # Without a reset edge, only constant loading in the tested arm shows
            # which level resets; `if (r) q <= d; else q <= 0;` is the opposite one.
            split = _procedural_statement_end(code, lead.end())
            constant = re.compile(r"\(?\s*(?:\d*\s*'\s*(?:[sS]?[bodhBODH]\s*[\da-fA-F_]+|[01])|\d[\d_]*|(?P<name>[A-Za-z_]\w*))\s*\)?")
            fixed = set(re.findall(r"\b([A-Za-z_]\w*)\s*=(?!=)", " ".join(
                re.findall(r"\b(?:localparam|parameter)\b[^;]*", code))))
            signals = set(re.findall(r"[A-Za-z_]\w*", " ".join(
                re.findall(r"\b(?:input|output|inout|reg|logic|wire)\b[^;)]*", code)))) - fixed
            loads = []
            for part in (code[lead.end():split], code[split:cursor]):
                values = [value.strip() for value in re.findall(r"<=\s*([^;]+);", part)]
                plain = [constant.fullmatch(value) for value in values]
                loads.append("constant" if values and all(m and (not m["name"] or m["name"] in fixed) for m in plain)
                             else "data" if any(signals & set(re.findall(r"[A-Za-z_]\w*", value)) for value in values)
                             else "unknown")
            if loads == ["data", "constant"]:
                active = "active-low" if active == "active-high" else "active-high"
            elif loads != ["constant", "data"]:
                active = None
        evidence.append(("asynchronous" if own else "synchronous", active, region[block.start():lead.end()]))
    rest.append(code[cursor:])
    outside = re.sub(r"\b(function|task)\b.*?\bend\1\b", " ", " ".join(rest), flags=re.S)
    if len({row[:2] for row in evidence}) != 1 or re.search(r"\b(?:if|case[xz]?)\b", outside):
        return None
    mode, polarity, excerpt = evidence[0]
    # Another use outside the blocks (an instance or a derived net) can still
    # reset state asynchronously, so clocked blocks alone do not prove the mode.
    declared = re.sub(r"\b(?:input|output|inout|wire|reg|logic)\b[^;)=]*", " ", outside)
    declared = re.sub(r"^\s*module\s+\w+\s*\([^)]*\)\s*;", " ", declared)
    if mode == "synchronous" and re.search(name, declared):
        return None
    return {"reset_mode": mode, "reset_polarity": polarity, "excerpt": excerpt}


def supplied_rtl_reset_conflicts(texts) -> List[dict]:
    """Oppose an explicit named reset declaration to immutable supplied RTL.

    Neither side is preferred. A row exists only when a source document freezes
    the supplied RTL, both name the same module and reset, and the RTL's own
    event control and reset test prove the opposite value.
    """
    texts = list(dict.fromkeys(texts))
    # Nearly every document lacks one of these, so test them in order of cost.
    if not any(_SUPPLIED_MODULE_RE.search(text) for text in texts):
        return []
    claims: Dict[tuple, dict] = {}
    for text in texts:
        prose = _SUPPLIED_MODULE_RE.sub(lambda match: re.sub(r"[^\n]", " ", match[0]), text)
        for (scope, role, name, field), alternatives in _explicit_signal_claims(prose).items():
            if role == "reset":
                for value, quote in alternatives.items():
                    claims.setdefault((scope[0], name, field), {}).setdefault(value, (quote, text))
    frozen = set().union(*map(_frozen_rtl_names, texts)) if claims else set()
    if not frozen:
        return []
    supplied: Dict[str, Set[str]] = {}
    origin = {}
    for text in texts:
        governs = _governing_offsets(text)
        for match in _SUPPLIED_MODULE_RE.finditer(text):
            if governs(match.start()):
                supplied.setdefault(match[1], set()).add(match[0])
                origin[match[1]] = text
    rows = []
    for (module, name, field), alternatives in claims.items():
        owners = [module] if module else [owner for owner, bodies in supplied.items()
                                          if any(re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", body)
                                                 for body in bodies)]
        # Opposing prose is already its own question, or belongs to separate scopes.
        if len(alternatives) != 1 or len(owners) != 1 or len(supplied.get(owners[0], ())) != 1:
            continue
        if module is None and any(other and key == name for other, key, _ in claims):
            continue
        if not frozen & {None, owners[0]}:
            continue
        proven = _rtl_reset_semantics(next(iter(supplied[owners[0]])), name)
        (value, (quote, text)), = alternatives.items()
        if proven and proven[field] not in (None, value):
            rows.append({"module": owners[0], "role": "reset", "signal": name, "field": field,
                         "readings": [{"value": value, "excerpt": quote, "text": text},
                                      {"value": proven[field], "excerpt": proven["excerpt"],
                                       "text": origin[owners[0]]}]})
    return rows


def _module_matches(module: Optional[str], top: Optional[str], modules: Set[str]) -> bool:
    if top is None:
        return len(modules) <= 1
    if module is None:
        return not modules or modules == {top}
    return module == top


def _scoped_scalar_declarations(claims: dict, conflicts: List[dict], top: Optional[str],
                               ports: List[Port], reset_signal: Optional[str]) -> Tuple[dict, List[dict]]:
    """Return only explicit declarations associated with the selected owner.

    A global legacy scalar cannot represent arbitrary independent outputs or
    reset domains. Retain legacy behavior where no unique named association
    is proven; never clear an unrelated module's or signal's requirement.
    """
    modules = {scope[0] for scope, _, _, _ in claims if scope[0] is not None}
    applicable = {key: values for key, values in claims.items()
                  if _module_matches(key[0][0], top, modules)}
    scoped_conflicts = [row for row in conflicts if _module_matches(row['module'], top, modules)]
    names = {role: {name for _, kind, name, _ in applicable if kind == role}
             for role in ('reset', 'output')}
    outputs = {p.name for p in ports if p.direction in ('output', 'inout')}
    inputs = {p.name for p in ports if p.direction in ('input', 'inout')}
    selected = {}
    owned_outputs = outputs if outputs else names['output']
    if len(owned_outputs) == 1 and names['output'] == owned_outputs:
        selected['output'] = next(iter(owned_outputs))
    if reset_signal in names['reset'] and (not inputs or reset_signal in inputs):
        selected['reset'] = reset_signal
    elif len(names['reset']) == 1:
        name = next(iter(names['reset']))
        if not inputs or (name in inputs and reset_signal not in inputs):
            selected['reset'] = name
    declarations = {}
    for role, name in selected.items():
        by_field = {}
        for (_, kind, signal, field), alternatives in applicable.items():
            if kind == role and signal == name:
                by_field.setdefault(field, set()).update(alternatives)
        values_for_owner = {}
        uncertain = False
        for field, values in by_field.items():
            if any(row['role'] == role and row['signal'] == name and row['field'] == field
                   for row in scoped_conflicts):
                values_for_owner[field] = None
            elif len(values) == 1:
                values_for_owner[field] = next(iter(values))
            else:
                # Opposing values in *different* runs are not a proven
                # conflict. Do not establish a new scalar owner from them.
                uncertain = True
        if uncertain and role == 'reset':
            continue
        if role == 'reset' and values_for_owner:
            # The legacy extractor selected its signal by a corpus-wide name
            # heuristic. Bind the explicitly selected owner and its fields
            # atomically rather than combining another signal's semantics.
            values_for_owner['reset_signal'] = name
            if reset_signal != name or len(modules) > 1 or len(names['reset']) > 1:
                values_for_owner.setdefault('reset_mode', None)
                values_for_owner.setdefault('reset_polarity', None)
        declarations.update(values_for_owner)
    return declarations, scoped_conflicts


def _detect_reset(text: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Return (mode, polarity, signal) the spec declares for reset, if any."""
    low = text.lower()
    mode = None
    # Look only in sentences that mention reset, to avoid false matches.  POR
    # (power-on reset) is a reset even when the literal word "reset" is absent
    # from its sentence, so admit POR-bearing sentences too.
    reset_ctx = ' '.join(
        s for s in re.split(r'(?<=[.\n])', low)
        if 'reset' in s or re.search(r'\bpor\b|power[\s-]*on[\s-]*reset', s)) or low
    asynchronous, high = reset_traits(text)
    if asynchronous is not None:
        mode = 'asynchronous' if asynchronous else 'synchronous'
    # A reset edge or power-on reset also supplies explicit timing.
    if mode is None:
        if (re.search(r'power[\s-]*on[\s-]*reset', reset_ctx)
                or re.search(r'\bpor\b\s+holds?\b', reset_ctx)
                or re.search(r'(?:rising|falling)\s+edge\s+of\s+'
                             r'`?\b\w*(?:rst|reset|nrst|por)\w*\b`?', reset_ctx)
                or re.search(r'(?:positive|negative|rising|falling)[\s-]+edge[\s-]*'
                             r'triggered\s+`?\b\w*(?:rst|reset)\w*\b`?', reset_ctx)):
            mode = 'asynchronous'
    if mode is None and re.search(
            r'\b(?:reset|rst)(?:\s+signal)?\s+(?:is\s+)?'
            r'(?:registered\b|sampled\s+(?:on|by|at)\s+the\s+clock|'
            r'synchronized\s+to\s+the\s+clock)', reset_ctx):
        mode = 'synchronous'
    polarity = None if high is None else ('active-high' if high else 'active-low')
    # named reset signal (best-effort): a reset-shaped token near "reset"
    signal = None
    m = re.search(r'`?\b(\w*rst_n|resetn|reset_n|nrst|nreset|arst|areset|srst|rst_n|rst|reset|por)\b`?',
                  reset_ctx)
    if m:
        signal = m.group(1)
    # Polarity inference from an active-low-shaped reset NAME, only when no
    # explicit polarity word was found. `nrst`/`rst_n`/`reset_n` are asserted low
    # by convention. Kept conservative: never overrides an explicit word.
    if polarity is None and signal and _ACTIVE_LOW_RST_NAME.match(signal):
        polarity = 'active-low'
    return mode, polarity, signal


def _detect_fsm_output_style(text: str) -> Optional[str]:
    """Return 'moore'/'mealy' iff the spec clearly DECLARES that FSM output style
    as a requirement, else None.

    This is a declared spec property — the sibling of reset-mode — NOT a bare
    keyword grep. To avoid the false triggers that make a naive substring match
    invalid (e.g. "Moore's law", "not a Moore machine"), it requires the term to
    be used as an FSM descriptor (machine/FSM/state-machine in the local window),
    is possessive-aware ("Moore's"), is negation-aware ("not a Moore ..."), and
    bails to None when both styles appear (ambiguous). Mealy-vs-Moore is a valid
    design choice, so this only fires when the spec itself picks one."""
    low = text.lower()

    def declares(word: str) -> bool:
        for m in re.finditer(r'\b' + word + r'\b', low):
            pre = low[max(0, m.start() - 18):m.start()]
            post = low[m.end():m.end() + 3]
            if word == 'moore' and post.startswith("'s"):            # "Moore's law"
                continue
            if re.search(r"\b(not|non|isn'?t|aren'?t|rather than|instead of)\s*(a|an)?\s*$", pre):
                continue
            window = low[max(0, m.start() - 24):m.end() + 32]
            if re.search(r'\b(machine|fsm|finite[\s-]*state|automat|state[\s-]*machine)\b', window):
                return True
        return False

    moore, mealy = declares('moore'), declares('mealy')
    if moore and not mealy:
        return 'moore'
    if mealy and not moore:
        return 'mealy'
    return None


# A spec that DECLARES combinational / zero-latency / unregistered behaviour
# overrides any positive single-cycle latency phrasing: for a combinational
# block "completes in one clock cycle" means the result is available WITHIN one
# cycle (zero registered latency), NOT a registered 1-cycle pipeline delay. This
# suppressor is checked BEFORE the ambiguous single-cycle branch so it can
# override it, and it is broadened well past the literal "combinational output"
# substring (which alone misses the far more common "combinational logic" /
# "changes immediately" / "unregistered" / "no clock" wordings).
# chip-AGNOSTIC: matches design-intent phrasing, never a benchmark-specific
# literal.
_COMBINATIONAL_DECL_RE = re.compile(
    r'\bpurely\s+combinational\b'
    r'|\bfully\s+combinational\b'
    r'|\bcombinational\s+(?:logic|output|circuit|block|design|module|'
    r'function|path|implementation)\b'
    r'|\bis\s+combinational\b'
    r'|\b(?:un|non[- ]?)registered\s+output'
    r'|\boutput\s+(?:is\s+)?(?:un|non[- ]?)registered'
    r'|\boutput\s+changes?\s+immediately'
    r'|\bchanges?\s+immediately\s+(?:based\s+on|with|when|on)'
    r'|\bzero[- ]?(?:cycle\s+)?latency'
    r'|\bno\s+(?:clock|register|registers|sequential|state\s+element)',
    re.I)


def _detect_latency(text: str) -> Optional[bool]:
    """Tri-state output-latency detector.

    True  = the output is registered (a real N>=1-cycle output latency);
    False = the spec EXPLICITLY declares combinational / zero-latency /
            unregistered behaviour (no registered output latency);
    None  = unknown (the spec says nothing about output timing).

    The False verdict is AUTHORITATIVE — the caller must honor it instead of
    falling through to a keyword-grep that would re-derive a phantom latency
    item from incidental wording (#758)."""
    low = text.lower()
    # An EXPLICIT registered-OUTPUT declaration is an unambiguous output-timing
    # statement ("registered output" / "output is registered"); it wins even if
    # a combinational note about INTERNAL logic is also present, so a real
    # registered design can never be silently relaxed (no leak). The leading
    # `\b` word-boundary keeps the glued NEGATED form ("unregistered output")
    # out of this branch (in "unregistered" the `r` is preceded by a word char,
    # so `\bregistered` does not match), and the negative lookbehind `(?<!non-)`
    # / `(?<!non )` keeps the hyphen/space-separated negated form
    # ("non-registered output") out too. Both fall through to the combinational
    # suppressor below (#758).
    if re.search(r'(?<!non-)(?<!non )\bregistered\s+output', low) or \
       re.search(r'output\s+is\s+(?<!non-)(?<!non )\bregistered', low):
        return True
    # Otherwise a combinational / zero-latency / unregistered DECLARATION
    # suppresses (and overrides) the AMBIGUOUS single-cycle phrasing below: for
    # a clockless block "completes in one clock cycle" means WITHIN one cycle
    # (zero registered latency), not a 1-cycle pipeline delay.
    if _COMBINATIONAL_DECL_RE.search(low):
        return False
    if re.search(r'one\s+clock\s+cycle', low) or \
       re.search(r'\b1\s*[- ]?clock[- ]?cycle', low) or \
       re.search(r'single[- ]cycle', low):
        return True
    if re.search(r'combinational\s+output', low):
        return False
    return None


def _json_port_direction(d: dict) -> str:
    """Read a port dict's direction, accepting BOTH the `dir` key (the shape the
    canonical Phase-1 extractor `phase1_port_extract` and the L9/L17 L-docs emit)
    AND the `direction` key. Normalises `in`/`out`/`io` abbreviations to
    canonical `input`/`output`/`inout` via _DIR_TOKEN so a spec written either
    way matches the RTL-parsed direction. Defaults to `input` only when neither
    key is present. chip-AGNOSTIC."""
    raw = d.get('dir', d.get('direction'))
    if raw is None:
        return 'input'
    return _DIR_TOKEN.get(str(raw).strip().lower(), str(raw).strip().lower())


def _json_port_width(d: dict) -> int:
    """Read a port dict's width as an int bit-count. A symbolic/parameterized
    width (a non-integer string like `WB_AW` / `DATA_WIDTH-1:0`) is UNKNOWN, not
    a literal 1 — return 0 (the width-UNKNOWN sentinel) so the width-mismatch
    check skips it rather than asserting a false literal width."""
    if 'width' not in d and d.get('width_symbolic'):
        return WIDTH_UNKNOWN
    w = d.get('width', 1)
    try:
        return int(w)
    except (TypeError, ValueError):
        return 0  # symbolic/parameterized width — unknown, do not assert


def extract_spec_contract(text: str, is_json: bool = False,
                          confirm: bool = True, client_factory=None,
                          project: Optional[Path] = None,
                          top: Optional[str] = None) -> SpecContract:
    """Extract a declared contract from spec text.

    SEMANTIC double-confirm: prose-inferred fields (reset mode/polarity, output latency,
    FSM output style) are only deterministic CANDIDATES. When `confirm` is set (default)
    each is re-judged by an LLM via llm_semantic_confirm before it is trusted — the
    program's parse of meaning is inferior to the model's. On a host with no LLM backend
    this is a no-op that records the candidate as `unconfirmed-no-backend` (for agent-layer
    confirmation). JSON contracts are authoritative and skip confirmation.

    JSON form: {"module":..,"ports":[{"name","direction","width"}],
                "reset":{"mode","polarity","signal"},"latency_registered":bool}
    Else: natural-language bullets first; if none, Verilog port declarations
    (covers a markdown ```verilog module(...)``` block). Reset mode/polarity and
    output-latency are read from the prose either way.
    """
    if is_json:
        data = json.loads(text)
        if isinstance(data, list):          # bare port list [{...}, ...]
            port_dicts, rst, mod, lat = data, {}, None, None
        else:                               # {"ports":[...],"reset":{...},...}
            port_dicts = data.get('ports', [])
            if "selected_interface_binding" in data and project is not None:
                from _staged_top_module import selected_interface_ports
                port_dicts = selected_interface_ports(project, data)
            rst = data.get('reset', {}) or {}
            # A JSON spec contract names its top under `module` OR `top_module`
            # — L9_INTEGRATION_SPEC.json emits the latter. Reading only `module`
            # left mod=None, and the caller's `args.top or spec.module` then fell
            # back to "the first module found" in the RTL directory: on any
            # multi-module design that is a SUBMODULE, and the whole port
            # conformance verdict was rendered against the wrong module.
            mod = data.get('module') or data.get('top_module')
            lat = data.get('latency_registered')
        # The canonical Phase1/L9 row is a logical bundle, not a physical
        # Port with a missing width. Only explicit selected physical payload
        # ports may replace it before this boundary.
        for d in port_dicts:
            if (d.get('interface_type') == 'req_rsp'
                    and (d.get('mode') or d.get('direction')) == 'interface'):
                raise ValueError('UNRESOLVED_STRUCTURED_INTERFACE: ' + str(d.get('name'))
                                 + ' type=' + str(d.get('package_struct'))
                                 + '; bind directed payload ports before physical conformance')
        ports = [Port(d['name'], _json_port_direction(d), _json_port_width(d),
                      bool(d.get('optional')) if isinstance(d, dict) else False)
                 for d in port_dicts]
        contract = SpecContract(module=mod, ports=ports,
                            reset_mode=rst.get('mode'),
                            reset_polarity=rst.get('polarity'),
                            reset_signal=rst.get('signal'),
                            latency_registered=lat,
                            fsm_output_style=(data.get('fsm_output_style')
                                              if isinstance(data, dict) else None),
                            source='json',
                            logic_obligations=logic_obligations_from_records(
                                data.get('logic_obligations', []) if isinstance(data, dict) else []))
        return contract

    clean = strip_comments(text)
    ports = _parse_nl_ports(clean)
    source = 'nl'
    table_notes: List[str] = []
    if not ports:
        region = _module_port_region(clean)
        if region is not None:                      # ANSI markdown module header
            header_name=re.search(r"\bmodule\s+([A-Za-z_]\w*)",region)
            masked_region=_module_port_region(_mask_comments_len(text))
            # Compare tokens, not concatenated whitespace: an intervening
            # comment may separate distinct identifiers/operators.
            tokens=lambda x: re.findall(r"[A-Za-z_]\w*|[0-9][0-9_]*|\S",x or "")
            same_region=bool(masked_region and tokens(region)==tokens(masked_region))
            ports = parse_verilog_ports(region,allow_new_ternary=bool(
                same_region and header_name and _owned_ternary_source(text,header_name[1],spec=True)))
            source = 'verilog'
        else:
            # Datasheet PIN-CONFIGURATION / interface TABLE (parsed from the raw
            # text — markdown cells are not Verilog, so they pre-empt comment
            # stripping). Tried after NL bullets + the ANSI header, before a
            # non-ANSI module decl / prose, per the contract-extractor coverage plan.
            tbl_ports, table_notes = _parse_md_table_ports(text)
            if tbl_ports:
                ports = tbl_ports
                source = 'md-table'
            elif re.search(r'\bmodule\s+\w+[\s\S]*?\bendmodule\b', clean):
                # A genuine non-ANSI Verilog module FENCE (`module <name> ... ;
                # input/output decls ... endmodule`). ORGANIC-20260614 C1 (#751):
                # the old guard fired on the bare WORD 'module' anywhere in prose
                # ("Design a GP module", "Modify the existing module"), so the
                # ENTIRE natural-language spec was scanned as Verilog and the
                # _PORT_DECL regex harvested English phrases as phantom ports
                # ('1-bit input signal'->'signal', 'output of that'->'of',
                # 'output every clock'->'every'). Requiring a real
                # `module ... endmodule` fence — which prose never has — keeps
                # the legitimate non-ANSI module path while restoring the
                # documented invariant: never scan raw prose for input/output
                # words. (Real ANSI/non-ANSI headers in the corpus are already
                # caught by _module_port_region above; this branch only covers a
                # truly fenced non-ANSI declaration.)
                # Prefer the TopModule target if the spec embeds several module decls.
                _, ports = parse_rtl_ports(clean, "TopModule")
                source = 'verilog'
            else:                                   # pure prose: no interface
                ports = []                           # declared — never scan raw
                source = 'none'                      # prose for "input/output" words
    # Module name: prefer the target `TopModule` when a spec embeds several module
    # headers (a reference/buggy example before the real target), else the first.
    try:
        from _hdl_code_text import strip_hdl_comments_and_strings
    except ImportError:
        from ._hdl_code_text import strip_hdl_comments_and_strings
    name_text = strip_hdl_comments_and_strings(text)
    mod = None
    # `named` is a prose modifier only when followed by an identifier. HDL
    # `module named(...)` / `module named;` still declares the literal name.
    names = re.findall(r'\bmodule\s+(?:(?i:named)\s+)?`?(\w+)`?', name_text)
    if "TopModule" in names:
        mod = "TopModule"
    elif names:
        mod = names[0]
    else:
        mm = re.search(r'module\s+named\s+`?(\w+)`?', name_text, re.I)
        if mm:
            mod = mm.group(1)
    mode, polarity, signal = _detect_reset(text)
    latency = _detect_latency(text)
    claims = _explicit_signal_claims(text)
    conflicts = _signal_conflicts(claims) + supplied_rtl_reset_conflicts([text])
    declarations, scoped_conflicts = _scoped_scalar_declarations(claims, conflicts, top or mod, ports, signal)
    # A conflicting associated scalar is unresolved, not an LLM-confirmable
    # candidate; an unambiguous declaration of the selected owner is explicit.
    mode = declarations.get('reset_mode', mode)
    polarity = declarations.get('reset_polarity', polarity)
    signal = declarations.get('reset_signal', signal)
    latency = declarations.get('latency_registered', latency)
    table_notes.extend(f"Conflicting explicit {row['field']} for {row['role']} {row['signal']}; requires source clarification."
                       for row in scoped_conflicts)
    contract = SpecContract(module=mod, ports=ports, reset_mode=mode,
                            reset_polarity=polarity, reset_signal=signal,
                            latency_registered=latency,
                            fsm_output_style=_detect_fsm_output_style(text), source=source,
                            notes=table_notes,
                            logic_obligations=_detect_logic_obligations(text, top or mod))
    if confirm:
        # program PROPOSES (above) -> LLM CONFIRMS/CORRECTS the semantic candidates.
        try:
            from llm_semantic_confirm import confirm_contract, manifest
        except ImportError:
            from .llm_semantic_confirm import confirm_contract, manifest  # packaged
        contract.semantic_confirmations = manifest(
            confirm_contract(contract, text, client_factory=client_factory,
                             preserve_fields=tuple(declarations)))
    return contract
