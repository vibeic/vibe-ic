"""Mutation control for the assertions that prove a document requirement.

A proof of an assertion that no change of the design can falsify (for
example an always-true assertion) says nothing about the design. Before a
must-prove requirement is credited, its bound assertion must FAIL on at least
one mutant of the design logic. This is a mutation (fault-detection) control,
not a vacuity check: an antecedent the design drives but never raises is not
detected here and needs its own reachability cover.

1. Yosys `mutate -list` picks mutations of the design's own cells (cells whose
   `src` is one of the design RTL files; harness, fragment and formal cells are
   never mutated) in the proof's own native model (`model/design.il`). Logic
   that exists only to compute formal properties is not design logic either,
   wherever it is written: a cell whose every output feeds only formal cells
   or other such cells (helper wires, sampled copies, an assertion's own
   expression) is never a mutant, decided from the model's connectivity
   (`formal_only_cells`); nor is a cell from a source line that wrote such
   logic (the optimiser may share it with the design). Cells in
   the bound assertion's input cone are listed first, nearest first (growing
   `%ci` cones), then the rest of the design: a cell outside that cone cannot
   change the assertion, and a whole-design sample of a large design can miss
   the few cells a protocol assertion reads (AES CDC handshake, 2026-11-22). A
   mutation of a flip-flop or memory clock pin is dropped: it changes the
   stimulus, not the design logic, and the single-clock model rejects the
   derived clock it makes (`formalff`), so it would error the whole control.
2. One SymbiYosys BMC task reads that model with every mutation behind a free
   selector input (`mutate -ctrl`; selector 0 is the unmutated design), keeps
   only the bound assertion (`chformal -remove` on every other assertion and
   on the covers) and searches to the proof task's own depth, with the proof
   task's own `timeout` when the proof task declares one (none otherwise:
   no clock is chosen here, vibe-ic#2051).

3. Antecedent reachability (vacuity): the bound assertion's checked expression
   is split into its disjuncts in the same model (`a || b` is `!a -> b`). For
   every disjunct, one cover asks for a reachable enabled state in which every
   other disjunct is false, so that disjunct alone decides the assertion. The
   implication shapes are disjunctions too and are split the same way: a negated
   conjunction (`!(a && b)` is `!a || !b`) and a mux with a constant-true arm
   (`s ? b : 1` is `!s || b`). Any other conditional shape (a mux of two checks,
   a one-bit ordered comparison, an OR-reduction of a concatenation) is not
   split, so it is not credited (NOT_MEASURED naming the shape); an assertion
   with no condition (an invariant) gets one cover of its enable. The covers
   run in the proof's own model with the proof task's depth and SMT engine. An
   unreached cover leaves the requirement NOT_MEASURED: a proof whose
   antecedent is never reached says nothing about the design.

The control is a measurement, not a verdict: a native FAIL of the bound
assertion means it constrains the design; PASS, TIMEOUT, UNKNOWN, an error, no
mutable design cell or a lost assertion leave the requirement NOT_MEASURED.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from formal_accounting import native_properties, sby_options

MUTATIONS = 64          # mutations listed per control (one selector value each)
SEED = 1                # `mutate -list` seed: the same design gives the same mutants
SELECTOR = "vibeic_mutsel"
# `%ci` expansion steps of the listing tiers (one cell level is two steps). Our own ordering
# choice: they decide only the ORDER in which candidates are tried, never the MUTATIONS budget,
# the deck, its depth or the credit; "*" is the whole cone, then the whole design follows.
CONE_TIERS = (2, 4, 8, 16, 32, 64, "*")
FORMAL_CELLS = {"$check", "$assert", "$assume", "$cover", "$live", "$fair"}


def design_selection(rtl_files) -> str:
    """Yosys selection of the cells that come from the design RTL files (pure)."""
    names = sorted({Path(path).name for path in rtl_files})
    # The file first, after a directory, or after another source (`a|b`).
    patterns = [p for name in names for p in (f"a:src={name}:*", f"a:src=*/{name}:*", f"a:src=*|{name}:*")]
    if not patterns:
        return ""
    expression = " ".join(patterns[:1] + [f"{p} %u" for p in patterns[1:]])
    return expression + " t:$check %d t:$assert %d t:$assume %d t:$cover %d"


_CLOCK_PORTS = {"CLK", "C", "RD_CLK", "WR_CLK"}


def clock_pins(design_il: str) -> set[tuple[str, str]]:
    """(cell, port) of every flip-flop or memory clock pin in an RTLIL model, named as
    `mutate -list` writes them (pure)."""
    pins, cell = set(), None
    for line in design_il.splitlines():
        words = line.split()
        if words[:1] == ["cell"] and len(words) >= 3:
            # A compacted dump names the cell by a local alias (`$priv@12`) and
            # gives its name after `#`; `mutate -list` writes that name.
            name = words[words.index("#") + 1] if "#" in words[3:-1] else words[2]
            kind = words[1].lower()
            cell = name.removeprefix("\\") if ("dff" in kind or kind.startswith("$mem")) else None
        elif words[:1] == ["end"]:
            cell = None
        elif cell and words[:1] == ["connect"] and len(words) >= 2 and words[1].removeprefix("\\") in _CLOCK_PORTS:
            pins.add((cell, words[1].removeprefix("\\")))
    return pins


def drop_clock_mutations(mutations: list[str], pins: set[tuple[str, str]]) -> list[str]:
    """The listed mutations without those on a clock pin (pure)."""
    def pin(line):
        words = line.split()
        value = {flag: words[i + 1] for i, flag in enumerate(words[:-1]) if flag in ("-cell", "-port")}
        return value.get("-cell"), value.get("-port")
    return [line for line in mutations if pin(line) not in pins]


def formal_only_cells(model: dict) -> set[tuple[str, str]]:
    """(module, cell) of every cell whose outputs all feed only formal cells or other such cells (pure).

    Reads a Yosys `write_json` model. A bit that leaves the module (an output port) or feeds any
    other cell makes its driver design logic."""
    found = set()
    for module, body in (model.get("modules") or {}).items():
        cells = body.get("cells") or {}
        exported = {bit for port in (body.get("ports") or {}).values() if port.get("direction") != "input"
                    for bit in port.get("bits", [])}
        readers, outputs = {}, {}
        for name, cell in cells.items():
            directions = cell.get("port_directions") or {}
            for port, bits in (cell.get("connections") or {}).items():
                for bit in bits:
                    if not isinstance(bit, int):
                        continue
                    if directions.get(port) == "input":
                        readers.setdefault(bit, set()).add(name)
                    elif directions.get(port) == "output":
                        outputs.setdefault(name, set()).add(bit)
        only = {name for name, cell in cells.items() if cell.get("type") in FORMAL_CELLS}
        changed = True
        while changed:
            changed = False
            for name, bits in outputs.items():
                if name in only or not bits:
                    continue
                if all(bit not in exported and readers.get(bit) and readers[bit] <= only for bit in bits):
                    only.add(name)
                    changed = True
        # A cell the optimiser shared between property and design logic (opt_merge keeps one src)
        # still comes from a property's source line: no cell from a line that wrote property logic.
        lines = {span for name in only for span in _lines(cells[name])}
        shared = {name for name, cell in cells.items() if name not in only and lines & set(_lines(cell))}
        found |= {(module, name.lstrip("\\")) for name in only | shared if cells[name].get("type") not in FORMAL_CELLS}
    return found


def _lines(cell: dict) -> list[tuple[str, int]]:
    """(file, line) of every source line a cell's `src` attribute spans (pure)."""
    lines = []
    for part in str((cell.get("attributes") or {}).get("src", "")).split("|"):
        match = re.fullmatch(r"(.+):(\d+)(?:\.\d+)?(?:-(\d+)(?:\.\d+)?)?", part.strip())
        if match:
            first, last = int(match[2]), int(match[3] or match[2])
            lines += [(match[1], line) for line in range(first, last + 1)]
    return lines


def mutation_cell(line: str) -> tuple[str, str]:
    """(module, cell) a `mutate` line names (pure)."""
    words = line.split()
    value = {flag: words[i + 1] for i, flag in enumerate(words[:-1]) if flag in ("-module", "-cell")}
    return value.get("-module", "").lstrip("\\"), value.get("-cell", "").lstrip("\\")


def listing_script(design_il: Path, selection: str, src: str, listings: list[Path], model: Path) -> str:
    """Yosys script: the model's connectivity (`model`), then one `mutate -list` per growing input
    cone of the bound assertion (design cells only), then one over every design cell (pure).
    `listings` has one path per cone tier plus one for the whole design."""
    cone = f"a:src={src}"
    steps = [f"read_rtlil {design_il}", f"write_json {model}"]
    steps += [f"mutate -list {MUTATIONS} -seed {SEED} -o {path} {selection} {cone} %ci{tier} %i"
              for tier, path in zip(CONE_TIERS, listings)]
    steps.append(f"mutate -list {MUTATIONS} -seed {SEED} -o {listings[len(CONE_TIERS)]} {selection}")
    return "; ".join(steps)


def merge_listings(listings: list[Path]) -> tuple[list[str], set[str]]:
    """Mutations of every listing in order, each once; and the set of those
    listed by a cone tier (every listing but the last, the whole design)."""
    merged, cone = [], set()
    for index, path in enumerate(listings):
        lines = path.read_text().splitlines() if path.is_file() else []
        for line in (line.strip() for line in lines):
            if line.startswith("mutate ") and line not in merged:
                merged.append(line)
                if index < len(listings) - 1:
                    cone.add(line)
    return merged, cone


def top_module(design_il_text: str) -> str | None:
    """The module the model marks `top` (pure)."""
    marked = False
    for line in design_il_text.splitlines():
        words = line.split()
        if words[:2] == ["attribute", "\\top"]:
            marked = True
        elif words[:1] == ["module"]:
            if marked:
                return words[1]
            marked = False
    return None


def mutation_args(line: str) -> dict[str, str]:
    words = line.split()
    return {flag: words[i + 1].removeprefix("\\") for i, flag in enumerate(words[:-1])
            if flag in ("-module", "-cell", "-port", "-portbit", "-mode", "-ctrlbit")}


def mutation_key(line: str) -> tuple:
    args = mutation_args(line)
    address = tuple(args.get(flag) for flag in ("-module", "-cell", "-port", "-portbit"))
    mode = args.get("-mode")
    return (*address, mode, args.get("-ctrlbit") if mode in ("cnot0", "cnot1") else None)


def mutation_commands(mutations: list[str], top: str | None) -> list[str]:
    width = max(1, len(mutations).bit_length())
    lines = [f"{mutation} -ctrl {SELECTOR} {width} {index}"
             for index, mutation in enumerate(mutations, 1)]
    # One mutant per trace: the selector is chosen once and held (an $anyconst), so a
    # counterexample cannot switch between mutants from one step to the next.
    if top and mutations:
        # `mutate -ctrl` carries the selector up to the top as an input port; there it becomes one
        # value held for the whole trace.
        wire = f"{top.lstrip(chr(92))}/{SELECTOR}"
        lines += [f"delete -port {wire}", f"setundef -undriven -anyconst {wire}"]
    return lines


def cycle_counts(commands, work: Path, design: Path, config: str, top: str,
                 groups: list[list[str]], label: str) -> list[int] | None:
    """Count native SCCs after SBY clock preparation and bit-level lowering."""
    lowering = "clk2fflogic" if re.search(r"(?m)^multiclock[ \t]+on", config) else "async2sync"
    script = work / f"{label}.ys"
    reports = [work / f"{label}_{index}.log" for index in range(len(groups))]
    if any(report.exists() for report in reports):
        return None
    lines = [f"read_rtlil {design}", "design -save original"]
    for mutations, report in zip(groups, reports):
        lines += ["design -load original", *mutation_commands(mutations, top),
                  "scc -select; simplemap; select -clear", "memory_nordff", lowering,
                  "techmap", "flatten", f"tee -o {report.name} scc"]
    script.write_text("\n".join(lines) + "\n")
    ran = commands.run(["yosys", "-Q", "-T", "-s", script], cwd=work)
    if ran is None or ran.returncode:
        return None
    counts = []
    for report in reports:
        try:
            totals = re.findall(r"(?m)^Found ([0-9]+) SCCs\.$", report.read_text())
        except (OSError, UnicodeError):
            return None
        if len(totals) != 1:
            return None
        counts.append(int(totals[0]))
    return counts


def control_deck(design_il: Path, src: str, mutations: list[str], config: str, top: str | None = None) -> str:
    """The SymbiYosys BMC deck of one control (pure)."""
    options = sby_options(config)
    depth = options["depth"] or 20
    timeout = re.search(r"(?m)^timeout[ \t]+(\d+)", config)
    engine = next((line.strip() for line in config.partition("[engines]")[2].splitlines()
                   if line.strip().startswith("smtbmc")), "smtbmc yices")
    lines = ["[options]", "mode bmc", f"depth {depth}",
             *([f"timeout {timeout[1]}"] if timeout else [])]
    if re.search(r"(?m)^multiclock[ \t]+on", config):
        lines.append("multiclock on")
    lines += ["", "[engines]", engine, "", "[script]", f"read_rtlil {design_il.name}"]
    lines += mutation_commands(mutations, top)
    lines += [f"chformal -assert -remove a:src={src} %n", "chformal -cover -remove",
              "", "[files]", str(design_il), ""]
    return "\n".join(lines)


def repair_cycles(commands, work, design, config, top, candidates, result):
    """Replace conditional inversions that create cycles and refill duplicates."""
    selected = candidates[:MUTATIONS]
    requested = len(selected)
    conditional = [(index, line) for index, line in enumerate(selected)
                   if mutation_key(line)[4] in ("cnot0", "cnot1")]
    if not top or not conditional:
        return []
    counts = cycle_counts(commands, work, design, config, top,
                          [[], *([line] for line in selected)], "original_scc")
    if counts is None or counts[0]:
        return []
    looping = {index for index, count in enumerate(counts[1:]) if count}
    conditional_indexes = {index for index, _ in conditional}
    defects = [selected[index] for index in sorted(looping - conditional_indexes)]
    rewrites = []
    result.update(requested_mutations=requested, legal_unique_mutations=0,
                  unique_mutation_addresses=0,
                  mutation_invalid_reasons={"conditional_inversion_cycle": len(looping & conditional_indexes),
                                            "nonconditional_tool_defect": len(defects)},
                  mutation_rewrites=rewrites)
    if defects:
        result["mutation_tool_defects"] = defects
        return []

    used = {mutation_key(line) for index, line in enumerate(selected) if index not in looping}
    blocked = {mutation_key(selected[index]) for index in looping}
    reserve = iter(candidates[requested:])
    for index in sorted(looping):
        original = selected[index]
        replacement = re.sub(r" -ctrlbit [0-9]+", "",
                             re.sub(r" -mode cnot[01] ", " -mode inv ", original))
        rewrite = {"original": original, "same_address_inv": replacement, "selector": index + 1,
                   "scc_report": f"original_scc_{index + 1}.log"}
        same_address = [replacement, replacement.replace(" -mode inv ", " -mode const0 "),
                        replacement.replace(" -mode inv ", " -mode const1 ")]
        replacement = next((item for item in same_address if mutation_key(item) not in used), None)
        if replacement is None:
            for item in reserve:
                key = mutation_key(item)
                if key in used or key in blocked:
                    continue
                check = cycle_counts(commands, work, design, config, top, [[item]], f"refill_scc_{index}")
                if check is None:
                    return []
                if check[0]:
                    if key[4] not in ("cnot0", "cnot1"):
                        result["mutation_invalid_reasons"]["nonconditional_tool_defect"] += 1
                        result.setdefault("mutation_tool_defects", []).append(item)
                        return []
                    continue
                replacement = item
                rewrite["refill"] = item
                break
            else:
                return []
        rewrite["replacement"] = replacement
        rewrites.append(rewrite)
        selected[index] = replacement
        used.add(mutation_key(replacement))

    if not rewrites or len(used) != requested:
        return []
    final = cycle_counts(commands, work, design, config, top, [selected], "repaired_scc")
    if final != [0]:
        return []
    result["legal_unique_mutations"] = len(used)
    result["unique_mutation_addresses"] = len({key[:4] for key in used})
    return selected


_SIG = re.compile(r"^(?P<name>\S+)(?:\s+\[(?P<hi>\d+)(?::(?P<lo>\d+))?\])?$")


def _rtlil_modules(text: str) -> dict:
    """{module: {"wires": {name: width}, "cells": [{type, name, attrs, conns}]}} of an RTLIL dump (pure)."""
    modules, module, cell, attrs = {}, None, None, {}
    twines, in_twines, twines_valid = {}, False, True
    twines_seen, module_seen = False, False
    interned_src_attrs = {}
    for raw in text.splitlines():
        # A compact dump names objects by alias and writes the readable name after `#`.
        if not raw.lstrip().startswith("attribute"):
            raw = re.sub(r"\s+#\s.*$", "", raw)
        words = raw.split()
        if not words:
            continue
        if words == ["twines"]:
            # A native table precedes modules and appears once. A second or
            # late table makes even previously expanded interned references
            # ambiguous; literal source attributes remain independent.
            if twines_seen or module_seen:
                twines_valid = False
            twines_seen = in_twines = True
        elif in_twines:
            # Resolve the native metadata, never the optional human-readable comment.
            if words == ["end"]:
                in_twines = False
            elif match := re.fullmatch(r'\s*(root|suffix) (\d+) (?:(\d+) )?"([^"\\]*)"\s*', raw):
                kind, index, parent, value = match.groups()
                prefix = "" if kind == "root" and parent is None else None
                if kind == "suffix":
                    prefix = twines.get(parent)
                if index in twines:
                    # Already expanded descendants of a duplicate can retain a
                    # stale prefix. An ambiguous metadata table cannot bind
                    # any interned source location.
                    twines_valid = False
                twines[index] = prefix + value if index not in twines and prefix is not None else None
            else:
                twines_valid = False
        elif words[0] == "attribute" and len(words) >= 3:
            value = raw.split(None, 2)[2].strip()
            if words[1] == "\\src" and (ref := re.fullmatch(r'"@(\d+)"(?:\s+#.*)?', value)):
                attrs[words[1]] = twines.get(ref[1]) if twines_valid else None
                interned_src_attrs[id(attrs)] = attrs
            else:
                attrs[words[1]] = value.strip('"')
                if words[1] == "\\src":
                    interned_src_attrs.pop(id(attrs), None)
        elif words[0] == "module":
            module_seen = True
            module = modules.setdefault(words[1], {"wires": {}, "cells": []})
            attrs = {}
        elif words[0] == "wire" and module is not None:
            width = int(words[words.index("width") + 1]) if "width" in words else 1
            module["wires"][words[-1]] = width
            attrs = {}
        elif words[0] == "cell" and module is not None and len(words) >= 3:
            cell = {"type": words[1], "name": words[2], "attrs": attrs, "conns": {}, "params": {}}
            module["cells"].append(cell)
            attrs = {}
        elif words[0] == "parameter" and cell is not None and len(words) >= 3:
            cell["params"][words[1]] = words[2]
        elif words[0] == "connect" and cell is not None and len(words) >= 3:
            cell["conns"][words[1]] = raw.split(None, 2)[2].strip()
        elif words[0] == "end":
            if cell is not None:
                cell = None
            else:
                module = None
    if not twines_valid or in_twines:
        for bound_attrs in interned_src_attrs.values():
            bound_attrs["\\src"] = None
    return modules


def _width(sig: str, wires: dict) -> int | None:
    sig = sig.strip()
    if sig.startswith("{") and sig.endswith("}"):
        parts = re.findall(r"\S+(?:\s+\[[^\]]+\])?", sig[1:-1])
        widths = [_width(part, wires) for part in parts]
        return None if None in widths else sum(widths)
    constant = re.fullmatch(r"(\d+)'[01xzm-]+", sig)
    if constant:
        return int(constant[1])
    match = _SIG.match(sig)
    if not match or match["name"] not in wires:
        return None
    if match["hi"] is None:
        return wires[match["name"]]
    return int(match["hi"]) - int(match["lo"] or match["hi"]) + 1


def antecedent_covers(design_il_text: str, src: str) -> tuple[str | None, dict]:
    """The model with one cover per disjunct of the bound assertion (see step 3), and a record (pure).

    Returns (None, record) when the bound assertion or its signals cannot be read from the model."""
    modules = _rtlil_modules(design_il_text)
    found = [(m, c) for m, body in modules.items() for c in body["cells"]
             if c["type"] in ("$check", "$assert") and c["attrs"].get("\\src") == src
             and (c["type"] == "$assert" or "assert" in c["params"].get("\\FLAVOR", "assert"))]
    if len(found) != 1:
        return None, {"reason": f"{len(found)} assertion cells with src {src} in the model"}
    module, check = found[0]
    wires, cells = modules[module]["wires"], modules[module]["cells"]
    drivers = {c["conns"].get("\\Y"): c for c in cells if "\\Y" in c["conns"]}
    true = {"1'1", "1'b1"}

    def bit(sig):
        return _width(sig, wires) == 1

    def terms(sig, positive=True, depth=0):
        """Disjuncts of `sig` (or of its negation) as (signal, polarity) literals."""
        cell = drivers.get(sig)
        kind = cell["type"] if cell is not None and depth <= 64 else None
        a, b = (cell["conns"].get("\\A"), cell["conns"].get("\\B")) if kind else (None, None)
        if positive and (kind == "$logic_or" or kind == "$or" and bit(sig)):
            return terms(a, True, depth + 1) + terms(b, True, depth + 1)
        if not positive and (kind == "$logic_and" or kind == "$and" and bit(sig)):
            # !(x && y) is !x || !y.
            return terms(a, False, depth + 1) + terms(b, False, depth + 1)
        if kind == "$logic_not" or kind == "$not" and bit(sig):
            inner = drivers.get(a)
            if inner is not None and inner["type"] in (("$logic_and", "$and") if positive else ("$logic_or", "$or")):
                return terms(a, not positive, depth + 1)
        if positive and kind == "$mux" and bit(sig):
            # S ? B : 1 is !S || B; S ? 1 : A is S || A.
            select = cell["conns"].get("\\S")
            if a in true:
                return [(select, False)] + terms(b, True, depth + 1)
            if b in true:
                return [(select, True)] + terms(a, True, depth + 1)
        return [(sig, positive)]

    def conditional(sig):
        """The cell type when `sig` is a shape that checks only under a condition this
        control does not split into disjuncts; None otherwise."""
        cell = drivers.get(sig)
        if cell is None:
            return None
        kind, conns = cell["type"], cell["conns"]
        if kind in ("$mux", "$pmux", "$bmux"):
            return kind
        if kind in ("$le", "$lt", "$ge", "$gt") and _width(conns.get("\\A", ""), wires) == 1 \
                and _width(conns.get("\\B", ""), wires) == 1:
            return kind
        if kind in ("$reduce_or", "$reduce_bool") and conns.get("\\A", "").strip().startswith("{"):
            return kind
        return None

    expression, enable = check["conns"].get("\\A"), check["conns"].get("\\EN", "1'1")
    literals = terms(expression) if expression else []
    parts = [sig for sig, _ in literals]
    widths = [_width(part, wires) for part in parts]
    if not parts or None in widths or _width(enable, wires) != 1:
        return None, {"reason": "the assertion's expression or enable is not readable from the model"}
    shape = next((kind for sig, positive in literals if positive for kind in [conditional(sig)] if kind), None)
    if shape:
        # A conditional check whose condition is not split here: an enable cover alone
        # would credit it even when the condition is never reached.
        return None, {"reason": f"the bound assertion's expression is a {shape} (a conditional shape whose "
                                "condition this control does not split into antecedent covers)", "shape": shape}
    added = []
    names = []
    for j, (part, positive) in enumerate(literals):
        if positive:
            names.append(part)
            continue
        # A negated literal gets its own wire: the disjunct is !part.
        literal = f"\\vibeic_ante_lit{j}"
        added += [f"  wire {literal}", f"  cell $logic_not $vibeic_ante_lit{j}", "    parameter \\A_SIGNED 0",
                  f"    parameter \\A_WIDTH {widths[j]}", "    parameter \\Y_WIDTH 1",
                  f"    connect \\A {part}", f"    connect \\Y {literal}", "  end"]
        names.append(literal)
    parts, widths = names, [width if positive else 1 for width, (_, positive) in zip(widths, literals)]
    for j, (part, width) in enumerate(zip(parts, widths)):
        added += [f"  wire \\vibeic_ante_not{j}",
                  f"  cell $logic_not $vibeic_ante_not{j}", "    parameter \\A_SIGNED 0",
                  f"    parameter \\A_WIDTH {width}", "    parameter \\Y_WIDTH 1",
                  f"    connect \\A {part}", f"    connect \\Y \\vibeic_ante_not{j}", "  end"]
    covers = []
    for i in range(len(parts) if len(parts) > 1 else 1):
        others = [f"\\vibeic_ante_not{j}" for j in range(len(parts)) if j != i] if len(parts) > 1 else []
        name = f"\\vibeic_ante_cover{i}"
        condition = "1'1"
        if others:
            condition = f"\\vibeic_ante_all{i}"
            added += [f"  wire {condition}", f"  cell $reduce_and $vibeic_ante_and{i}",
                      "    parameter \\A_SIGNED 0", f"    parameter \\A_WIDTH {len(others)}",
                      "    parameter \\Y_WIDTH 1", "    connect \\A { " + " ".join(reversed(others)) + " }",
                      f"    connect \\Y {condition}", "  end"]
        added += [f"  cell $cover {name}", f"    connect \\A {condition}", f"    connect \\EN {enable}", "  end"]
        covers.append({"cover": name.lstrip("\\"), "disjunct": parts[i] if len(parts) > 1 else "enable"})
    lines = design_il_text.splitlines()
    inside, out = False, []
    for line in lines:
        words = line.split()
        if words[:1] == ["module"]:
            inside = words[1] == module
        if inside and line.rstrip() == "end":   # the module's own end (cells' ends are indented)
            out += added
            inside = False
        out.append(line)
    return "\n".join(out) + "\n", {"module": module, "disjuncts": parts, "covers": covers,
                                    "literals": [("" if positive else "!") + sig for sig, positive in literals]}


def antecedent_deck(model: Path, config: str) -> str:
    """Cover deck of the antecedent covers: the proof task's depth and SMT engine (pure)."""
    options = sby_options(config)
    engine = next((line.strip() for line in config.partition("[engines]")[2].splitlines()
                   if line.strip().startswith("smtbmc")), "smtbmc yices")
    timeout = re.search(r"(?m)^timeout[ \t]+(\d+)", config)
    lines = ["[options]", "mode cover", f"depth {options['depth'] or 20}",
             *([f"timeout {timeout[1]}"] if timeout else [])]
    if re.search(r"(?m)^multiclock[ \t]+on", config):
        lines.append("multiclock on")
    lines += ["", "[engines]", engine, "", "[script]", f"read_rtlil {model.name}",
              "chformal -assert -remove", "select t:$check t:$cover %u c:vibeic_ante_cover* %d",
              "chformal -cover -remove", "select *", "", "[files]", str(model), ""]
    return "\n".join(lines)


def antecedent(commands, work: Path, design_il: Path, src: str, config: str) -> dict:
    """Run the antecedent covers of one bound assertion; `reached` only when every cover is reached."""
    text, record = antecedent_covers(design_il.read_text(errors="replace"), src)
    record["reached"] = False
    if text is None:
        record["detail"] = "antecedent not measured: " + record["reason"]
        return record
    model = work / "antecedent.il"
    model.write_text(text)
    deck = work / "antecedent.sby"
    deck.write_text(antecedent_deck(model, config))
    ran = commands.run(["sby", "-f", "-d", work / "antecedent", deck], cwd=work)
    status = (work / "antecedent/status").read_text().split() if (work / "antecedent/status").is_file() else []
    record["native_status"] = status[0] if status else None
    rows = {row["name"].rsplit(".", 1)[-1].lstrip("\\"): row["status"]
            for row in native_properties(work / "antecedent") if row["kind"] == "COVER"}
    for cover in record["covers"]:
        cover["status"] = rows.get(cover["cover"])
    record["reached"] = bool(ran is not None and status and status[0] == "PASS"
                             and all(cover["status"] == "PASS" for cover in record["covers"]))
    record["detail"] = (f"antecedent covers {sum(c['status'] == 'PASS' for c in record['covers'])}/"
                        f"{len(record['covers'])} reached (SBY {record['native_status']})")
    return record


def control(commands, directory: Path, task: dict, name: str, rtl_files, label: str) -> dict:
    """Run the control of assertion `name` proved by the accounted `task`."""
    output = Path(task["output"])
    design_il = output / "model/design.il"
    work = directory / f"nonvacuity_{label}"
    work.mkdir(parents=True, exist_ok=True)
    result = {"assertion": name, "deck": task.get("deck"), "task": task.get("task_name"),
              "falsified": False, "mutations": 0, "native_status": None, "records": []}
    target = [row for row in native_properties(output) if row["kind"] == "ASSERT" and row["name"] == name]
    selection = design_selection(rtl_files)
    if not design_il.is_file() or len(target) != 1 or not selection:
        result["detail"] = "No native model, bound assertion or design RTL to mutate."
        return result
    src = target[0]["src"]
    listings = [work / f"mutations_cone{tier}.txt" for tier in CONE_TIERS] + [work / "mutations_design.txt"]
    model = work / "model_connectivity.json"
    first = len(commands.records)
    listed = commands.run(["yosys", "-q", "-p", listing_script(design_il, selection, src, listings, model)],
                          cwd=work)
    result["listing"] = "assertion-cone tiers, then the whole design"
    if listed is None or listed.returncode != 0:
        # The whole-design listing alone, as before the cone tiers.
        listings = listings[-1:]
        result["listing"] = "whole design only (the assertion-cone listing failed)"
        listed = commands.run(["yosys", "-q", "-p", f"read_rtlil {design_il}; write_json {model}; "
                               f"mutate -list {MUTATIONS} -seed {SEED} -o {listings[0]} {selection}"], cwd=work)
    mutations, cone = (merge_listings(listings) if listed is not None and listed.returncode == 0 else ([], set()))
    try:
        checker = formal_only_cells(json.loads(model.read_text()))
    except (OSError, ValueError):
        checker = None
    if checker is None:
        # Without the model's connectivity no candidate can be told apart from property logic.
        mutations = []
        result["listing"] += "; no model connectivity, so no candidate is used"
    property_logic = [line for line in mutations if mutation_cell(line) in (checker or set())]
    mutations = [line for line in mutations if line not in property_logic]
    kept = drop_clock_mutations(mutations, clock_pins(design_il.read_text(errors="replace")))
    dropped = [line for line in mutations if line not in kept]
    mutations = kept[:MUTATIONS]
    (work / "mutations.txt").write_text("".join(line + "\n" for line in mutations))
    result["mutations"] = len(mutations)
    result["mutations_in_assertion_cone"] = sum(line in cone for line in mutations)
    result["property_logic_mutations_dropped"] = len(property_logic)
    result["clock_pin_mutations_dropped"] = len(dropped)
    result["clock_pin_mutations"] = dropped
    if not mutations:
        result["records"] = list(range(first, len(commands.records)))
        result["detail"] = ("Every listed mutation was on a clock pin; no design mutant is left to run."
                            if dropped else "Yosys listed no mutation of the design cells.")
        return result
    deck = work / "control.sby"
    config = task.get("config") or ""
    top = top_module(design_il.read_text(errors="replace"))
    deck.write_text(control_deck(design_il, src, mutations, config, top))
    native = work / "control"
    ran = commands.run(["sby", "-f", "-d", native, deck], cwd=work)
    smt_log = native / "model/design_smt2.log"
    if (ran is not None and ran.returncode and smt_log.is_file()
            and "ERROR: Found logic loop in module " in smt_log.read_text(errors="replace")):
        repaired = repair_cycles(commands, work, design_il, config, top, kept, result)
        if repaired:
            (work / "mutations_repaired.txt").write_text("".join(line + "\n" for line in repaired))
            result["mutations_in_assertion_cone"] = sum(line in cone for line in repaired)
            native = work / "control_repaired"
            deck = work / "control_repaired.sby"
            deck.write_text(control_deck(design_il, src, repaired, config, top))
            ran = commands.run(["sby", "-f", "-d", native, deck], cwd=work)
    result["records"] = list(range(first, len(commands.records)))
    word = (native / "status").read_text().split() if (native / "status").is_file() else []
    result["native_status"] = word[0] if word else None
    rows = [row for row in native_properties(native) if row["kind"] == "ASSERT"]
    kept = [row for row in rows if row["src"] == src]
    result["control_output"] = str(native)
    result["falsified"] = bool(ran is not None and word and word[0] == "FAIL" and len(rows) == len(kept) == 1
                               and kept[0]["status"] == "FAIL")
    if result["falsified"]:
        result["antecedent"] = antecedent(commands, work, design_il, src, task.get("config") or "")
        result["records"] = list(range(first, len(commands.records)))
    result["detail"] = ("The bound assertion FAILs on a design mutant." if result["falsified"] else
                        "No design mutant falsified the bound assertion within the control's depth and "
                        "run budget; the proof is not evidence about the design.") + f" Listing: {result['listing']}."
    result["report"] = str(work)
    return result


def run(commands, directory: Path, accounting: dict, accounted: list[dict], rtl_files) -> dict:
    """Controls for every assertion bound to a PROVEN must-prove requirement.

    Returns {(deck, task, name): control result}."""
    controls = {}
    for row in accounting.get("requirements", []):
        if not row.get("must_prove") or row.get("status") != "PROVEN":
            continue
        for binding in row.get("native_assertions", []):
            key = (binding["deck"], binding["task"], binding["name"])
            if key in controls:
                continue
            task = next((t for t in accounted if t.get("deck") == key[0] and t.get("task_name") == key[1]), None)
            if task is None:
                controls[key] = {"assertion": key[2], "falsified": False, "records": [],
                                 "detail": "The bound task was not run."}
                continue
            controls[key] = control(commands, directory, task, key[2], rtl_files, str(len(controls) + 1))
    return controls


def report(controls: dict, path: Path) -> Path:
    path.write_text(json.dumps([{**value, "key": list(key)} for key, value in controls.items()],
                               indent=2, default=str) + "\n")
    return path
