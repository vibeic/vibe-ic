#!/usr/bin/env python3
"""Emit only an explicitly requested interface alias from the design input.

The source module's declared ports and parameters are forwarded unchanged.
Module names are not inferred from spelling, records, or external consumers.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

# Curated canonical hardware-term roots. Every entry is ≥ 6 chars so a short
# abbreviation (addr/alu/mux/ram) can never land within edit-distance 2 of one.
# These are GENERIC datapath / control primitives, not chip identities.
_PORT_DECL_RE = re.compile(
    r"\b(input|output|inout)\b\s*"
    r"(?:(?:wire|reg|logic|signed|unsigned)\b\s*)*"
    r"(\[[^\]]+\])?\s*(\w+)")


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def _module_header(text: str, module: str) -> Optional[Tuple[Optional[str], str]]:
    """Return (param_block, port_block) for `module <module> [#(param_block)]
    (port_block)`, correctly SKIPPING / capturing an optional `#(...)` block via
    balanced-paren scanning. None when the module is not found.

    ORGANIC #517 reopen: the prior regex `module\\s+<name>\\s*\\(` did not skip
    the `#(...)` block, so a PARAMETERIZED ANSI module (e.g. the fixed_point
    target `module foo #(parameter N=16) (...)`) parsed as having no ports and
    the alias emit silently failed."""
    text = _strip_comments(text)
    m = re.search(rf"\bmodule\s+{re.escape(module)}\b", text)
    if not m:
        return None
    i, n = m.end(), len(text)

    def _skip_ws(j: int) -> int:
        while j < n and text[j].isspace():
            j += 1
        return j

    def _balanced(j: int) -> Optional[int]:
        """Given text[j] == '(', return index just past the matching ')'. Skips
        string literals so a `(`/`)` inside a string parameter default (e.g.
        `parameter string TAG = "error(code"`) does not unbalance the scan
        (#517 reopen round-3)."""
        depth = 0
        while j < n:
            c = text[j]
            if c == '"':
                j += 1
                while j < n and text[j] != '"':
                    if text[j] == "\\":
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
    param_block: Optional[str] = None
    if i < n and text[i] == "#":
        i = _skip_ws(i + 1)
        if i < n and text[i] == "(":
            j = _balanced(i)
            if j is None:
                return None
            param_block = text[i + 1:j - 1].strip()
            i = _skip_ws(j)
    if i < n and text[i] == "(":
        j = _balanced(i)
        if j is None:
            return None
        return (param_block, text[i + 1:j - 1])
    return None


def parse_module_ports(rtl_text: str, module: str) -> List[Tuple[str, str, str]]:
    """Return [(direction, width, name)] for the ANSI port list of
    `module <module> [#(...)] (...)`. Empty list when the module has no ANSI
    ports. Tolerates an optional parameter block (#517 reopen)."""
    hdr = _module_header(rtl_text, module)
    if hdr is None:
        return []
    return [(pm.group(1), (pm.group(2) or "").strip(), pm.group(3))
            for pm in _PORT_DECL_RE.finditer(hdr[1])]


def parse_module_params(rtl_text: str, module: str
                        ) -> Tuple[Optional[str], List[str]]:
    """Return (raw_param_block, [param_names]) for `module <module> #(...)`.
    (None, []) when the module is not parameterized. Param names are the LHS
    identifiers of each `<NAME> =` in the block."""
    hdr = _module_header(rtl_text, module)
    if hdr is None or hdr[0] is None:
        return (None, [])
    block = hdr[0]
    names = re.findall(r"(\w+)\s*=", block)
    return (block, names)


def emit_alias_wrapper(leaf_name: str, canonical_name: str,
                       ports: List[Tuple[str, str, str]],
                       param_block: Optional[str] = None,
                       param_names: Optional[List[str]] = None) -> str:
    """Render a thin alias wrapper module named `canonical_name` that
    instantiates `leaf_name` and passes every port straight through (1:1).

    When the leaf is PARAMETERIZED (#517 reopen — the fixed_point target), the
    wrapper inherits the same `#(param_block)` and forwards every parameter to
    the instance, so the wrapper elaborates standalone (its port widths that
    reference a parameter — e.g. `[N-1:0]` — resolve)."""
    param_hdr = ""
    inst_params = ""
    if param_block:
        param_hdr = f" #(\n    {param_block}\n)"
        if param_names:
            joined = ", ".join(f".{p}({p})" for p in param_names)
            inst_params = f" #({joined})"
    decls = []
    for direction, width, name in ports:
        w = f" {width}" if width else ""
        decls.append(f"    {direction}{w} {name}")
    conns = [f"        .{name}({name})" for _d, _w, name in ports]
    lines = [
        f"// Explicit interface adapter: {canonical_name} -> {leaf_name}.",
        f"module {canonical_name}{param_hdr} (",
        ",\n".join(decls),
        ");",
        f"    {leaf_name}{inst_params} u_{leaf_name} (",
        ",\n".join(conns),
        "    );",
        "endmodule",
        "",
    ]
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Emit an explicitly input-requested interface alias.")
    ap.add_argument("--rtl", required=True, help="RTL file containing the leaf module")
    ap.add_argument("--leaf", required=True, help="source module name")
    ap.add_argument("--alias", help="alias module explicitly required by the design input")
    ap.add_argument("--out", default=None,
                    help="alias wrapper output path (default: alongside --rtl "
                         "as <alias>.v); requires --alias")
    args = ap.parse_args(argv)

    rtl = Path(args.rtl)
    if not rtl.is_file():
        print(f"error: rtl not found: {rtl}", file=sys.stderr)
        return 2

    canonical = args.alias
    if canonical is None:
        print("No input alias requested; preserving the declared module names.")
        return 0

    # Emit-collision safety: if the design ALREADY defines a module named
    # `canonical`, emitting an alias under that name would create a duplicate
    # module → compile error. Skip the emit in that case. This makes even a
    # residual false-fire (a real word the name-only detector mistook for a
    # typo) HARMLESS — we never clobber or duplicate a real module. Scans every
    # .v/.sv beside the input RTL, not just the input file.
    _mod_re = re.compile(rf"\bmodule\s+{re.escape(canonical)}\s*[(#;]")
    for cand in sorted(rtl.parent.glob("*.v")) + sorted(rtl.parent.glob("*.sv")):
        try:
            if _mod_re.search(_strip_comments(cand.read_text(errors="replace"))):
                print(f"ok: leaf {args.leaf!r} looks like a typo of {canonical!r} "
                      f"but module {canonical!r} already exists in {cand.name} — "
                      f"skipping alias emit to avoid a duplicate-module collision.")
                return 0
        except OSError:
            continue

    _rtl_text = rtl.read_text(errors="replace")
    ports = parse_module_ports(_rtl_text, args.leaf)
    if not ports:
        print(f"error: leaf module {args.leaf!r} not found / no ANSI ports in "
              f"{rtl} — cannot emit a passthrough alias.", file=sys.stderr)
        return 1

    param_block, param_names = parse_module_params(_rtl_text, args.leaf)
    wrapper = emit_alias_wrapper(args.leaf, canonical, ports,
                                 param_block=param_block,
                                 param_names=param_names)
    out = Path(args.out) if args.out else rtl.with_name(f"{canonical}.v")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(wrapper)
    print(f"ok: leaf {args.leaf!r} is a typo of {canonical!r}; wrote alias "
          f"wrapper {out} (ports={len(ports)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
