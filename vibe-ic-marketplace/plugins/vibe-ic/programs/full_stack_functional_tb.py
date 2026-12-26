#!/usr/bin/env python3
"""full_stack_functional_tb.py — the FUNCTIONAL full-stack population (Step 5).

ENFORCEMENT: producer — writes evidence, decides no step. The Step-5 clause
`bit_level_full_stack_tb_check` reads the record this writes and is the only
reader that turns it into a verdict (R-0915-126: producer writes, gate reads).

WHY THIS EXISTS (FULLSTACKTB, 2026-09-29)
=========================================
Both benchmark ICs on the DIE route failed Step 5 for the same reason: the
full-stack testbench the flow generates is CONNECTIVITY-ONLY. Measured on the
source runs:

  spm          `tb_spm_full.v` binds the five ports, clocks the core for 2000
               cycles and checks that every output is not X. Zero L3 opcodes,
               zero golden compares; the step recorded `no_population`. A
               28-vector golden oracle existed -- against the bare CORE `spm`,
               not the pad-ring `chip_top` the die actually is.
  subservient  the same skeleton over the ten SRAM/GPIO ports; `results.json`
               `vectors_total: 0`, `functional_verified: false`.

and `bit_level_full_stack_tb_check` answered both with VACUOUS_PASS
(`DESIGN_DECLARED_NA`: "no command protocol") -- a design with no opcodes was
read as a design with no function.

WHAT IT DOES
============
For every L10 case the design's own input declares, the SAME real-oracle
ladder the Step-4 unit-TB producer uses (`testbench_gen.emit_unit_tbs` with the
substance-floor scaffold withheld:
delivered oracle, known-answer vector, stated vector over the declared bus,
declared-function golden, boot latency, reset invariants) is asked for a
self-checking testbench. Each family derives its expected value only from the
design INPUT -- the L-layer documents -- and is fail-closed: a case no family
can ground gets NO testbench, never a scaffold. The declared-function family is
handed the case itself (`case_stated=True`), so the population, the operand
corners and the reset-mid-computation scenario the case's OWN text states are
what it drives.

On a DIE route (`_tapeout_declaration.requests_pad_ring`, the one predicate the
phase-3 runner builds the ring on) the device under test is the PAD-RING chip
top that `io_pad_chip_top_gen` wrote, not the core: each testbench's core
instance is retargeted to the chip-top module (whose functional port surface
must be a superset of the core's -- refused otherwise), and it is compiled with
the PDK's own IO-cell and tie-cell simulation models (the closure
`sdf_gate_sim` already resolves for a routed chip top), staged into the run so
the simulator reads the bytes this record hashes. Before that chip top exists
(Phase 2 on a DIE route) nothing is run and the record says so.

Each testbench is compiled and run with iverilog (the pad models use switch
primitives) through the runner's ONE simulator dispatch site, and its transcript
is scored by `score_transcript`: PASS needs the case's own verdict marker, a
golden-count marker whose numerator equals its non-zero denominator, no FAIL
line and rc 0. A run that prints no marker is NOT_EXECUTED, never a pass.

THE STEP-5 BAR (R-0929-STEP5-BAR)
    PASS needs every declared case executed-and-passed through that top, or
    excluded by a named ruling, or declared not applicable by the design, or
    ISA-credited -- and ISA credit counts only when the CPU data-path program
    `cpu_datapath_program` builds from the design input (fetch, execute,
    store, load back over the DELIVERED memory) passed through the same top.
    See `unexecuted_disposition`.

OUTPUTS
    phase2/stage1/sim_full_stack/functional/<case>.v        the case testbench
    phase2/stage1/sim_full_stack/functional/run/cpu_datapath_program/
        cpu_datapath_program.hex                          the flow-built image
    phase2/stage1/sim_full_stack/functional/run/<case>/     build.log, run.log
    phase2/stage1/sim_full_stack/functional/models/         staged PDK models
    phase2/stage1/sim_full_stack/functional/functional_cases.json   the record

EXIT CODES (CLI)
    0  the record's verdict is PASS
    1  the record's verdict is FAIL (a case's oracle disagreed with the design)
    2  NOT_MEASURED (nothing executed, or the DIE's chip top is not built yet)

chip-AGNOSTIC: no design, PDK, cell or vendor literal. The module names come
from the design's RTL and the chip-top producer's record; the models from the
PDK tree that producer used.
"""
from __future__ import annotations

# --- sibling-import path (vibe-ic#2104) ------------------------------------
import os as _os                                                    # noqa: E402
import sys as _sys                                                  # noqa: E402

if _os.path.dirname(_os.path.abspath(__file__)) not in _sys.path:
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
# ---------------------------------------------------------------------------

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import _hdl_code_text as _hdl_text
import _path_layout as _pl
from _atomic_artefact import write_text as _atomic_write_text
from module_port_audit import extract_balanced, split_top_level

PROGRAM = "full_stack_functional_tb"
SCHEMA = "vibeic.full_stack_functional.v1"
FUNCTIONAL_SUBDIR = "functional"
RECORD_NAME = "functional_cases.json"
#: The chip-top producer's record — the SAME path the phase-3 runner and
#: `sdf_gate_sim` read.
CHIP_TOP_RECORD_REL = "reports/phase3/io_pad_chip_top.json"
#: The native flow's chip preparation (`flow_chip_inputs.prepare`): the pad
#: wrapper it wrote, and the report it writes after the wrapper.
NATIVE_CHIP_WRAPPER_REL = "work/flow/chip/wrapper.v"
NATIVE_CHIP_PREPARATION_REL = "work/flow/chip/preparation.json"
SIMULATOR = "iverilog"
#: The second simulation top that dumps the DUT's own scope (depth 1: its
#: ports and top-level nets) for Step 38's ATE patterns (`ate_pattern_gen`).
#: A second top, so the case testbench is never edited.
TRACE_TOP = "vibeic_ate_trace"
BUILD_TIMEOUT_S = 900
RUN_TIMEOUT_S = 3600

# Case states. EXECUTED = PASSED | FAILED; everything else executed nothing.
PASSED = "passed"
FAILED = "failed"
ERRORED = "errored"            # the simulator ran and could not build / gave no verdict
NO_ORACLE = "no_oracle"        # no oracle family grounds the case
EXCLUDED = "excluded"          # the case's acceptance is not a functional verdict
SHORT = "short_population"     # executed, but fewer vectors than the case states
EXECUTED_STATES = (PASSED, FAILED)

# Record verdict words (the five, R-0915-85) and the taxonomy classes the gate
# publishes for a non-verdict.
PASS, FAIL, NOT_MEASURED = "PASS", "FAIL", "NOT_MEASURED"
ZERO_DENOMINATOR = "ZERO_DENOMINATOR"
BLOCKED_BY_UPSTREAM = "BLOCKED_BY_UPSTREAM"
EXECUTION_ERROR = "EXECUTION_ERROR"
MISSING_OBSERVATION_CONTRACT = "MISSING_OBSERVATION_CONTRACT"

#: An acceptance that is a bare threshold PERCENTAGE ("≥ 95%") is a coverage
#: figure measured over a run, not a verdict a case oracle returns. "100% PASS"
#: is a verdict (every vector passes) and is NOT this shape.
_COVERAGE_FIGURE_RE = re.compile(
    r"^\s*(?:≥|>=|>|至少)?\s*\d+(?:\.\d+)?\s*%\s*$")


def functional_dir(project: Path) -> Path:
    return _pl.sim_full_stack_dir(project) / FUNCTIONAL_SUBDIR


def case_run_dir(project: Path) -> Path:
    """Per-case run directories: build/run logs, staged images and the
    `TRACE_TOP` dumper, a second simulation top that is not a testbench."""
    return functional_dir(project) / "run"


def record_path(project: Path) -> Path:
    return functional_dir(project) / RECORD_NAME


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rel(project: Path, path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(project).resolve()))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------------------
# WHICH TOP A FUNCTIONAL FULL-STACK CASE MUST DRIVE
# ---------------------------------------------------------------------------
def _read_json(path: Path) -> Optional[dict]:
    try:
        doc = json.loads(Path(path).read_text(errors="replace"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def pad_ring_requested(project: Path, route: Optional[str] = None
                       ) -> Tuple[bool, str]:
    """(does this delivery carry a pad ring, basis).

    An explicit route wins (DIE carries one, HARDMACRO does not); otherwise the
    phase-3 runner's own predicate answers, so this cannot disagree with the
    run about whether a ring exists."""
    if route:
        r = str(route).strip().upper()
        if r not in ("DIE", "HARDMACRO"):
            raise ValueError(f"route must be DIE or HARDMACRO, got {route!r}")
        return r == "DIE", f"explicit route {r}"
    import _tapeout_declaration as _td
    ring = bool(_td.requests_pad_ring(project))
    return ring, ("_tapeout_declaration.requests_pad_ring: "
                  + ("a self-tape-out / taken slot that is not a HARDMACRO"
                     if ring else "no pad ring is requested for this delivery"))


def required_full_stack_top(project: Path, route: Optional[str] = None
                            ) -> Dict[str, Any]:
    """The top a functional full-stack case must instantiate.

    On a pad-ring route: the chip-top module `io_pad_chip_top_gen` recorded, in
    the file it recorded, hashed now. Absent / not WROTE -> `refusal` is set and
    NOTHING may be measured through it yet. Off the pad-ring route: the core,
    resolved from the RTL by the Step-4 unit-TB producer's own resolver."""
    ring, basis = pad_ring_requested(project, route)
    out: Dict[str, Any] = {"pad_ring": ring, "route_basis": basis,
                           "module": None, "source": None,
                           "source_sha256": None, "core_module": None,
                           "refusal": None, "refusal_class": None}
    if ring:
        rec = chip_top_record(project)
        if rec is None:
            out["refusal"] = (
                f"this delivery carries a pad ring ({basis}), so the full-stack "
                f"top is the pad-ring chip top; neither {CHIP_TOP_RECORD_REL} "
                f"nor the native chip preparation ({NATIVE_CHIP_WRAPPER_REL}) "
                f"records a written chip top yet, so no functional case can be "
                f"executed through it")
            out["refusal_class"] = BLOCKED_BY_UPSTREAM
            return out
        src = Path(project) / str(rec["chip_top_verilog"])
        if not src.is_file():
            out["refusal"] = (f"the chip-top record names {src} and that file "
                              f"is not on disk")
            out["refusal_class"] = EXECUTION_ERROR
            return out
        out.update(module=str(rec["chip_top_module"]),
                   source=str(rec["chip_top_verilog"]),
                   source_sha256=sha256_file(src),
                   core_module=str(rec["core_module"]))
        return out
    import testbench_gen as _tbg
    hint = _l9_top_module(project) or "chip_top"
    mod, _ports, why = _tbg.resolve_dut(project, hint)
    if mod is None:
        out["refusal"] = f"no core top resolves from the RTL: {why}"
        out["refusal_class"] = EXECUTION_ERROR
        return out
    out.update(module=mod, core_module=mod)
    return out


def chip_top_record(project: Path) -> Optional[Dict[str, str]]:
    """The written pad-ring chip top: {chip_top_verilog, chip_top_module,
    core_module}, or None.

    The `io_pad_chip_top_gen` record when it says WROTE; otherwise the native
    flow's chip preparation, read from what it wrote: the wrapper's one module
    and the one RTL module that wrapper instantiates."""
    project = Path(project)
    rec = _read_json(project / CHIP_TOP_RECORD_REL)
    if rec and rec.get("verdict") == "WROTE" and rec.get("chip_top_verilog") \
            and rec.get("chip_top_module") and rec.get("core_module"):
        return {k: str(rec[k]) for k in
                ("chip_top_verilog", "chip_top_module", "core_module")}
    wrapper = project / NATIVE_CHIP_WRAPPER_REL
    if not wrapper.is_file() \
            or not (project / NATIVE_CHIP_PREPARATION_REL).is_file():
        return None
    text = wrapper.read_text(errors="replace")
    tops = _MODULE_DEF_RE.findall(_hdl_text.strip_hdl_comments_and_strings(text))
    rtl_defined = set()
    for f in _rtl_sources(project):
        rtl_defined.update(_MODULE_DEF_RE.findall(
            _hdl_text.strip_hdl_comments_and_strings(
                f.read_text(errors="replace"))))
    cores = [m for m in masters_instantiated(text) if m in rtl_defined]
    if len(tops) != 1 or len(cores) != 1:
        return None
    return {"chip_top_verilog": NATIVE_CHIP_WRAPPER_REL,
            "chip_top_module": tops[0], "core_module": cores[0]}


def _l9_top_module(project: Path) -> Optional[str]:
    d = _read_json(_pl.generated_docs_dir(project) / "L9_INTEGRATION_SPEC.json")
    if not d:
        return None
    v = d.get("top_module") or (d.get("fields") or {}).get("top_module")
    return str(v).strip() if isinstance(v, str) and v.strip() else None


def _instances(blank: str, module: str) -> List[Tuple[int, str, int]]:
    """(module offset, instance name, connection opener) in blanked HDL.

    Use the shared balanced reader for parameter expressions and array ranges;
    their nesting must not change whether the retargeter or tracer sees a DUT.
    """
    hits = []
    for match in re.finditer(r"\b" + re.escape(module) + r"\b", blank):
        index = match.end()
        while index < len(blank) and blank[index].isspace():
            index += 1
        if index < len(blank) and blank[index] == '#':
            index += 1
            while index < len(blank) and blank[index].isspace():
                index += 1
            params = extract_balanced(blank, index)
            if params is None:
                continue
            index = params[1] + 1
        inst = re.match(r"\s*([A-Za-z_][A-Za-z0-9_$]*)\s*", blank[index:])
        if inst is None:
            continue
        index += inst.end()
        while index < len(blank) and blank[index] == '[':
            dimension = extract_balanced(blank, index, opener='[', closer=']')
            if dimension is None:
                break
            index = dimension[1] + 1
            while index < len(blank) and blank[index].isspace():
                index += 1
        if index < len(blank) and blank[index] == '(':
            hits.append((match.start(), inst.group(1), index))
    return hits


def instance_count(text: str, module: str) -> int:
    """How many instances of `module` the HDL `text` makes (comments and
    strings blanked first, so a commented-out instance is not one)."""
    return len(_instances(
        _hdl_text.strip_hdl_comments_and_strings(text), module))


def retarget_instance(text: str, core: str, top: str,
                      core_ports: Optional[List[Tuple[str, str, str]]] = None
                      ) -> Tuple[Optional[str], str]:
    """Swap the testbench's ONE `core` instance for `top`, offsets from the
    comment-blanked text so a comment can neither be rewritten nor count.

    Wildcards bind only the original core ports resolved by the caller. Explicit
    authored connections win; no auxiliary port or supply value is invented.
    Without that context the three-argument API must request authored bindings.
    """
    blank = _hdl_text.strip_hdl_comments_and_strings(text)
    hits = _instances(blank, core)
    if len(hits) != 1:
        return None, (f"the testbench makes {len(hits)} instance(s) of the core "
                      f"`{core}`; exactly one is retargetable to `{top}`")
    start, _name, opener = hits[0]
    conns = extract_balanced(blank, opener)
    if conns is None or not blank[conns[1] + 1:].lstrip().startswith(';'):
        return None, ("AMBIGUOUS_ORIGINAL_PORT_BINDINGS: require one complete "
                      "authored instance, not a partial or multi-instance declaration")
    parts = split_top_level(conns[0])
    wildcard = [i for i, part in enumerate(parts) if part.strip() == '.*']
    edits = [(start, start + len(core), top)]
    if wildcard:
        names = [n for _d, _w, n in core_ports or []]
        if (len(wildcard) != 1 or not names or len(set(names)) != len(names)
                or any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_$]*', n) for n in names)):
            return None, ("MISSING_ORIGINAL_PORT_BINDINGS: wildcard retargeting "
                          "requires unambiguous parsed original core ports; "
                          "author explicit named connections")
        explicit = set()
        for i, part in enumerate(parts):
            if i == wildcard[0]:
                continue
            named = re.fullmatch(r'\s*\.\s*([A-Za-z_][A-Za-z0-9_$]*)\s*(.*)',
                                 part, re.DOTALL)
            if named is None:
                return None, "AMBIGUOUS_ORIGINAL_PORT_BINDINGS: author named connections beside .*"
            tail = named.group(2).strip()
            actual = extract_balanced(tail, 0) if tail else None
            if (tail and (actual is None or tail[actual[1] + 1:].strip())) or named.group(1) in explicit:
                return None, "AMBIGUOUS_ORIGINAL_PORT_BINDINGS: malformed or duplicate named connection"
            explicit.add(named.group(1))
        i = wildcard[0]
        offset = opener + 1 + sum(len(part) + 1 for part in parts[:i])
        token = re.search(r'\.\s*\*', parts[i])
        # Per-port SystemVerilog .name keeps .*'s requirement that the signal
        # already exists. .name(name) would silently create an implicit wire
        # for a missing binding, changing a native elaboration error into X/Z.
        expansion = ', '.join(f'.{n}' for n in names if n not in explicit)
        edits.append((offset + token.start(), offset + token.end(), expansion))
        if not expansion:
            # All original ports already have authored overrides. Remove one
            # separator, preserving comments and whitespace around the wildcard.
            comma = offset - 1 if i else offset + len(parts[i])
            edits.append((comma, comma + 1, ''))
    for begin, end, replacement in sorted(edits, reverse=True):
        text = text[:begin] + replacement + text[end:]
    return (text,
            f"core `{core}` instance retargeted to the full-stack top `{top}`")


def drive_inout_inputs(text: str, top: str, top_text: str,
                       core_ports: List[Tuple[str, str, str]]) -> str:
    """Drive the chip's inout pads of core inputs through nets.

    A pad ring declares an input pad as inout, and Verilog refuses a testbench
    variable on an inout port. The gate-level replay's bridge puts a net that
    follows the variable between them; stimulus and checks stay as authored."""
    from _specrtl_common import parse_rtl_ports
    from sdf_gate_sim import bridge_bench_inputs, _INSTANCE_STMT_RE, _CONN_RE
    inputs = {name for direction, _width, name in core_ports if direction == "input"}
    _module, ports = parse_rtl_ports(top_text, top)
    pads = {port.name: port.width for port in ports
            if port.direction == "inout" and port.name in inputs}
    instance = dut_instance_name(text, top)
    if not pads or not instance:
        return text
    blank = _hdl_text.strip_hdl_comments_and_strings(text)
    match = next((m for m in _INSTANCE_STMT_RE.finditer(blank)
                  if m[1] == top and m[2].lstrip("\\") == instance), None)
    if match is None:
        return text
    # Only an explicitly declared bench variable needs conversion. Open ports,
    # resolved nets and ambiguous bindings must remain as authored.
    header = list(re.finditer(r"\bmodule\s+\w+\s*;", blank[:match.start()]))
    if not header:
        return text
    prefix = blank[header[-1].end():match.start()]
    if re.search(r"`|\b(?:endmodule|begin|generate|function|task|fork|class|interface|checker|covergroup|property|sequence)\b", prefix):
        return text  # do not guess at preprocessed or nested-scope declarations
    variables = {}
    for decl in re.finditer(r"(?:^|(?<=;))\s*(?:reg|logic|bit)\s+"
                            r"(?:(?:signed|unsigned)\s+)?(?:\[[^;]+?\]\s*)*([^;]+);",
                            prefix):
        for item in split_top_level(decl[1]):
            name = re.fullmatch(r"\s*([A-Za-z_][\w$]*)(?:\s*=(.*))?\s*", item, re.DOTALL)
            if name:
                variables[name[1]] = (decl.span(), name[2] is not None)
    # A commented-out connection must not be selected by the shared bridge.
    raw = next((m for m in _INSTANCE_STMT_RE.finditer(text)
                if m[1] == top and m[2].lstrip("\\") == instance), None)
    if (raw is None or raw.span() != match.span()
            or raw[3] != match[3]):
        return text
    body_end = re.search(r"\bendmodule\b", blank[match.end():])
    if body_end is None:
        return text
    suffix = blank[match.end():match.end() + body_end.start()]
    if "`" in suffix:
        return text
    connections = _CONN_RE.findall(match[3])

    def drives_variable(actual: str) -> bool:
        if actual not in variables:
            return False
        (start, end), initialized = variables[actual]
        token = r"(?<![\w$])" + re.escape(actual) + r"(?![\w$])"
        # An initialization must be the variable's sole occurrence in its
        # declaration; repeated or additional uses might be output/ref bindings.
        if len(re.findall(token, prefix[start:end])) != 1:
            return False
        if sum(a.strip() == actual for _, a in connections) != 1:
            return False
        # Exclude just the declared variable and its one named DUT actual. All
        # remaining uses must be recognizable procedural drives or clock reads.
        # Continuous assigns, primitive/module pins, alias/ref, force and
        # unrecognized expressions cannot authorize a one-way bridge.
        other = (prefix[:start] + ";" + prefix[end:] + ";" + suffix)
        remaining_conns = re.sub(r"\.\s*[\w$]+\s*\(\s*" + token
                                 + r"\s*\)", "", match[3], count=1)
        if re.search(token, remaining_conns):
            return False
        # A procedural assignment may contain a simple intra-assignment delay
        # (numeric delay or a parenthesized numeric/identifier expression).
        # It still drives the declared variable; preserve the exact timing text.
        # Nested expressions/event controls remain ambiguous and are not rewritten.
        delay = r"(?:#\s*(?:\d+(?:\.\d+)?|\(\s*(?:[A-Za-z_][\w$]*|\d+(?:\.\d+)?)\s*\))\s*)?"
        drive = re.compile(r"(?:\b(?:initial|always|always_ff|always_comb|always_latch|begin)\b|(?<=;))"
                           r"\s*(?:#\s*\d+\s*)?" + token
                           + r"\s*(?:<=|=(?!=))\s*" + delay + r"[^;()]*;")
        other, count = drive.subn(";", other)
        other = re.sub(r"@\s*\(\s*(?:posedge|negedge)\s+" + token + r"\s*\)", "", other)
        other = re.sub(r"(?<![\w$.])" + re.escape(instance) + r"\s*\.\s*" + token, "", other)
        return (initialized or count > 0) and not re.search(token, other)

    pads = {pin: pads[pin] for pin, actual in connections
            if pin in pads and drives_variable(actual.strip())}
    try:
        return bridge_bench_inputs(text, top, instance, pads, top_text)[0] if pads else text
    except ValueError:  # an instance or a width it cannot read: the simulator judges the bench as authored
        return text


# ---------------------------------------------------------------------------
# TRANSCRIPT SCORING — shared with the gate, which re-scores the logs
# ---------------------------------------------------------------------------
_TB_VERDICT_RE = re.compile(
    r"(?m)^\s*\[TB\s+([A-Za-z_][A-Za-z0-9_$]*)\]\s+(PASS|FAIL)\b")
# Canonical authored Step-4 tests may name their verdict as ``PASS <case>``.
# Bind the complete first token pair to the requested L10 case; a generic
# PASS, substring or another case receives no credit, while FAIL, mismatch and
# nonzero-return controls below still dominate.
_AUTHORED_VERDICT_RE = re.compile(
    r"(?m)^\s*(PASS|FAIL)\s+([A-Za-z_][A-Za-z0-9_$]*)\b")
_ORACLE_DONE_LINE_RE = re.compile(r"(?m)^[ \t]*ORACLE_TB_DONE\b[^\r\n]*")
_ARITH_DONE_LINE_RE = re.compile(r"(?m)^[ \t]*ARITH_SCENARIO_DONE\b[^\r\n]*")
_ARITH_DONE_RE = re.compile(
    r"ARITH_SCENARIO_DONE transactions=(\d+) comparisons=(\d+) errors=(\d+) held_edges=(\d+)")
_ORACLE_DONE_RE = re.compile(r"ORACLE_TB_DONE[ \t]+pass=(\d+)/(\d+)")
_FAIL_LINE_RE = re.compile(r"(?m)^\s*(?:\[[^\]]*\]\s*)?FAIL\b")
_MISMATCH_RE = re.compile(r"(?m)^\s*ORACLE_MISMATCH\b")
#: R-0929-X-QUALIFIED — a cycle on which an output was X/Z and the oracle let
#: it pass because every qualifier the design input declares for it was known
#: and inactive. Carried into the record so the exemption is visible.
_X_EXEMPT_RE = re.compile(r"(?m)^\s*\[TB\s+[A-Za-z_][A-Za-z0-9_$]*\]\s+"
                          r"X_EXEMPT:\s*(.*)$")


def x_exemptions(text: str) -> List[str]:
    return [m.group(1).strip() for m in _X_EXEMPT_RE.finditer(text or "")]


def population_shortfall(want: Optional[int], checks: Optional[dict]
                         ) -> Optional[str]:
    """Why an executed-and-matched case did NOT measure the population its own
    text states, or None. A transcript that prints no golden count (a property
    oracle's bare `[TB x] PASS`) measured ONE scenario, so a stated population
    above one is short -- never assumed met."""
    if not want or want <= 1:
        return None
    got = (checks or {}).get("total")
    if not isinstance(got, int):
        return (f"the transcript states no executed vector count (one "
                f"scenario), but the case's own text states a population of "
                f"{want}")
    if got < want:
        return (f"{got} vector(s) executed and passed, but the case's own text "
                f"states a population of {want}")
    return None


def score_transcript(case: str, rc: Optional[int], text: str
                     ) -> Dict[str, Any]:
    """The case's verdict from ITS OWN simulation transcript.

    PASSED  rc 0, no FAIL / ORACLE_MISMATCH line, and either the case's own
            `[TB <case>] PASS` / `PASS <case>` marker or an
            `ORACLE_TB_DONE pass=n/n`, n > 0.
    FAILED  the transcript carries the case's FAIL marker, any FAIL line, an
            ORACLE_MISMATCH, or a golden count below its denominator.
    ERRORED anything else — including a clean exit that printed no verdict,
            which is a testbench that judged nothing and is never a pass."""
    text = text or ""
    res = _score_transcript(case, rc, text)
    ex = x_exemptions(text)
    if ex:
        res["x_exemptions"] = ex
    return res


def _score_transcript(case: str, rc: Optional[int], text: str
                      ) -> Dict[str, Any]:
    done = _ORACLE_DONE_LINE_RE.findall(text)
    counts = [tuple(map(int, match.groups())) for line in done
              if (match := _ORACLE_DONE_RE.fullmatch(line.strip()))]
    words = [m.group(2) for m in _TB_VERDICT_RE.finditer(text)
             if m.group(1) == case]
    words += [m.group(1) for m in _AUTHORED_VERDICT_RE.finditer(text)
              if m.group(2) == case]
    fail_line = bool(_FAIL_LINE_RE.search(text) or _MISMATCH_RE.search(text))
    checks = None
    failed_count = next(((a, b) for a, b in counts if b > 0 and a != b), None)
    scenario_lines = _ARITH_DONE_LINE_RE.findall(text)
    if scenario_lines:
        scenario = [tuple(map(int, match.groups())) for line in scenario_lines
                    if (match := _ARITH_DONE_RE.fullmatch(line.strip()))]
        failed_scenario = next((record for record in scenario if record[2] > 0), None)
        if failed_scenario:
            tx, comparisons, errors, _held = failed_scenario
            checks = {'total': tx, 'comparisons': comparisons, 'errors': errors}
        elif failed_count:
            checks = {'passed': failed_count[0], 'total': failed_count[1]}
        if failed_scenario or failed_count or fail_line or 'FAIL' in words or rc not in (0, None):
            return {'state': FAILED, 'checks': checks,
                    'message': f'Scenario reported a failure (checks={checks}; rc={rc})'}
        if (len(scenario_lines) != 1 or len(scenario) != 1
                or done and (len(done) != 1 or len(counts) != 1 or counts[0][1] == 0)):
            return {'state': ERRORED, 'checks': None,
                    'message': 'Scenario population is missing, damaged or ambiguous'}
        tx, comparisons, errors, _held = scenario[0]
        checks = {'total': tx, 'comparisons': comparisons, 'errors': errors}
        if tx == 0 or comparisons == 0:
            return {'state': ERRORED, 'checks': checks,
                    'message': 'ARITH_SCENARIO_DONE population is empty'}
        if 'PASS' in words and rc == 0:
            checks['passed'] = tx
            return {'state': PASSED, 'checks': checks,
                    'message': f'ARITH_SCENARIO_DONE measured {tx} transactions / {comparisons} comparisons'}
        return {'state': ERRORED, 'checks': checks,
                'message': f'ARITH_SCENARIO_DONE has no case verdict for `{case}` (rc={rc})'}
    if done:
        if failed_count or fail_line or "FAIL" in words or rc not in (0, None):
            failed = failed_count or (counts[0] if len(counts) == 1 else None)
            checks = {"passed": failed[0], "total": failed[1]} if failed else None
            return {"state": FAILED, "checks": checks,
                    "message": f"Scenario reported a failure (counts={failed}; rc={rc})"}
        if len(done) != 1 or len(counts) != 1 or counts[0][1] == 0:
            return {"state": ERRORED, "checks": None,
                    "message": "ORACLE_TB_DONE population is missing, empty or ambiguous"}
        a, b = counts[0]
        checks = {"passed": a, "total": b}
        if rc == 0:
            return {"state": PASSED, "checks": checks,
                    "message": f"{a}/{b} golden-scored vectors matched"}
        return {"state": ERRORED, "checks": checks,
                "message": "ORACLE_TB_DONE has no simulator exit status"}
    if "FAIL" in words or fail_line:
        return {"state": FAILED, "checks": checks,
                "message": "the case's oracle reported FAIL"}
    if "PASS" in words and rc == 0:
        return {"state": PASSED, "checks": checks,
                "message": "the case's oracle reported PASS"}
    return {"state": ERRORED, "checks": checks,
            "message": (f"no verdict marker for `{case}` in the transcript "
                        f"(rc={rc}) — the testbench judged nothing")}


def acceptance_is_coverage_figure(case: dict) -> bool:
    return bool(_COVERAGE_FIGURE_RE.match(str(case.get("expected") or "")))


#: The row's OWN text naming a coverage measure. A bare percentage alone is
#: not enough: "100%" is also how a functional pass rate is written.
_COVERAGE_WORD_RE = re.compile(r"coverage|覆蓋", re.IGNORECASE)
DISP_COVERAGE_FIGURE = "coverage_figure_not_a_case"


def coverage_figure_exemption(case: dict) -> Optional[Dict[str, Any]]:
    """The Step-5 disposition of a coverage-FIGURE row, or None.

    Review wave 58 (S5DP, MAJOR): the shape reader alone exempted any row
    whose acceptance is a bare percentage, so an ISA-suite row written "100%"
    that never ran and was never credited left Step 5 PASS -- a fourth
    exemption R-0929-STEP5-BAR does not name. A row leaves the functional
    population only when its acceptance is a bare percentage AND its own text
    (name, stimulus or acceptance) names coverage; it is then LISTED with that
    basis. Every other row stays a case and meets (a)-(c) or is NOT_MEASURED."""
    if not acceptance_is_coverage_figure(case):
        return None
    for field in ("name", "stimulus", "expected"):
        text = str(case.get(field) or "")
        m = _COVERAGE_WORD_RE.search(text)
        if m:
            return {"case": str(case.get("name") or case.get("id") or ""),
                    "disposition": DISP_COVERAGE_FIGURE, "blocking": False,
                    "basis": {"acceptance": case.get("expected"),
                              "names_coverage_in": field,
                              "text": text[:160]},
                    "note": ("a coverage figure measured over a run, not a "
                             "verdict a case oracle returns; not counted as "
                             "passed")}
    return None


# ---------------------------------------------------------------------------
# MODELS FOR THE PAD-RING TOP
# ---------------------------------------------------------------------------
_INST_TOKEN_RE = re.compile(
    r"(?m)^\s*([A-Za-z_][A-Za-z0-9_$]*)\s+(?:#\s*\([^;]*?\)\s*)?"
    r"([A-Za-z_][A-Za-z0-9_$]*)\s*\(")
_KEYWORDS = frozenset("""module endmodule input output inout wire reg assign
always initial begin end if else for case endcase function task generate
localparam parameter integer supply0 supply1 tri""".split())
_MODULE_DEF_RE = re.compile(r"(?m)^\s*module\s+([A-Za-z_][A-Za-z0-9_$]*)")


def masters_instantiated(text: str) -> List[str]:
    blank = _hdl_text.strip_hdl_comments_and_strings(text)
    out = []
    for m in _INST_TOKEN_RE.finditer(blank):
        mod = m.group(1)
        if mod in _KEYWORDS or m.group(2) in _KEYWORDS:
            continue
        if mod not in out:
            out.append(mod)
    return out


def default_model_resolver(project: Path, used_cells: set,
                           container: Optional[str]
                           ) -> Tuple[Optional[Dict[str, str]], str]:
    """{source path: model text} for `used_cells`, from the PDK tree the
    chip-top producer used (via `sdf_gate_sim`'s resolver), or (None, why)."""
    import _container_exec as _ce
    # The shared resolver already reads this image's files on the LOCAL
    # route; only an actual container attachment needs a container label.
    if not _ce.no_container_route():
        if not container:
            return None, "no EDA container to read the PDK models from"
    import sdf_gate_sim as _sgs
    models = _sgs.resolve_cell_models(project, used_cells, container)
    if models is None:
        return None, "no PDK cell Verilog model resolves for the chip top's cells"
    models = _sgs.declared_io_models(project, container, used_cells, models)
    files = {p: models.files.get(p) or "" for p in models.paths}
    if not all(files.values()):
        return None, "a resolved PDK model file could not be read"
    return files, f"PDK models via sdf_gate_sim ({models.source})"


def stage_models(project: Path, out_dir: Path, used_cells: set,
                 container: Optional[str],
                 resolver: Optional[Callable] = None
                 ) -> Tuple[Optional[List[Dict[str, str]]], str]:
    """Stage the models the chip top needs into the run, or refuse by name."""
    files, why = (resolver or default_model_resolver)(project, used_cells,
                                                     container)
    if not files:
        return None, why
    defined = set()
    for text in files.values():
        defined.update(_MODULE_DEF_RE.findall(
            _hdl_text.strip_hdl_comments_and_strings(text)))
    missing = sorted(set(used_cells) - defined)
    if missing:
        return None, (f"no simulation model defines {missing[:8]} — the chip "
                      f"top cannot be elaborated")
    mdir = out_dir / "models"
    mdir.mkdir(parents=True, exist_ok=True)
    staged = []
    for i, (src, text) in enumerate(files.items()):
        dst = mdir / f"{i:02d}_{Path(str(src)).name}"
        dst.write_text(text)
        staged.append({"source": str(src), "path": _rel(project, dst),
                       "sha256": sha256_file(dst)})
    return staged, why


# ---------------------------------------------------------------------------
# DISPATCH
# ---------------------------------------------------------------------------
def dut_instance_name(text: str, module: str) -> Optional[str]:
    """The name of the testbench's ONE instance of `module`, or None."""
    blank = _hdl_text.strip_hdl_comments_and_strings(text)
    hits = _instances(blank, module)
    if len(hits) != 1:
        return None
    if blank[:hits[0][2]].rstrip().endswith(']'):
        # An array has indexed scopes, not the scalar scope `<tb>.<instance>`.
        # Decline that trace without breaking the authored functional run.
        return None
    return hits[0][1]


def trace_dumper(text: str, tb_top: str, dut_module: str, wd: Path
                 ) -> Tuple[Optional[Path], Dict[str, Any]]:
    """(dumper source or None, trace intent) for one case run.

    The dumper is a second simulation top that `$dumpvars(1, <tb>.<inst>)` the
    DUT scope into `<wd>/<tb>.vcd` (a name relative to the run directory, so
    the same deck works in a container that mounts the tree elsewhere). No
    unique DUT instance -> no dumper, and the trace says why."""
    inst = dut_instance_name(text, dut_module)
    vcd = wd / f"{tb_top}.vcd"
    vcd.unlink(missing_ok=True)
    if inst is None:
        return None, {"vcd": None, "reason": (
            f"the testbench makes no single instance of `{dut_module}`; its "
            f"pins cannot be traced")}
    src = wd / f"{TRACE_TOP}.v"
    src.write_text(f"module {TRACE_TOP};\n  initial begin\n"
                   f"    $dumpfile(\"{vcd.name}\");\n"
                   f"    $dumpvars(1, {tb_top}.{inst});\n  end\nendmodule\n")
    return src, {"vcd": vcd, "scope": f"{tb_top}/{inst}",
                 "dut_module": dut_module}


def record_trace(project: Path, trace: Dict[str, Any]) -> Dict[str, Any]:
    """The record's trace entry: the VCD path, its hash and whether its header
    declares the DUT scope the dumper named."""
    vcd = trace.get("vcd")
    if vcd is None:
        return {"scope_verified": False, "reason": trace.get("reason")}
    vcd = Path(vcd)
    out: Dict[str, Any] = {"vcd": _rel(project, vcd),
                           "scope": trace["scope"],
                           "dut_module": trace["dut_module"],
                           "scope_verified": False}
    if not vcd.is_file() or vcd.stat().st_size == 0:
        out["reason"] = "the simulation wrote no VCD"
        return out
    import sim_activity_dump as _sad
    out["scope_verified"] = trace["scope"] in _sad.vcd_scopes(vcd)
    out["sha256"] = sha256_file(vcd)
    if not out["scope_verified"]:
        out["reason"] = f"the VCD header declares no scope {trace['scope']}"
    return out


def default_dispatch(argv: List[str], run_dir: Path, container: Optional[str],
                     tool: str, timeout: int) -> Tuple[int, str]:
    """The runner's ONE simulator dispatch site (via testbench_gen)."""
    import testbench_gen as _tbg
    return _tbg.default_dispatch(argv, run_dir, container, tool, timeout)


def _rtl_sources(project: Path) -> List[Path]:
    import testbench_gen as _tbg
    rtl = _pl.rtl_dir(project)
    if not rtl.is_dir():
        return []
    return _tbg.package_first_order(sorted(rtl.glob("*.sv"))
                                    + sorted(rtl.glob("*.v")))


# ---------------------------------------------------------------------------
# THE PRODUCER
# ---------------------------------------------------------------------------
def _design_input_digest(project: Path) -> Dict[str, Optional[str]]:
    gd = _pl.generated_docs_dir(project)
    out: Dict[str, Optional[str]] = {}
    for name in ("L10_TEST_CASES.json", "L2_FRS.json", "L9_INTEGRATION_SPEC.json",
                 "L8_RTL_CONSTANTS.json", "L8_TIMING_WAVEFORM.json"):
        f = gd / name
        out[name] = sha256_file(f) if f.is_file() else None
    return out


def _family_of(text: str) -> str:
    import testbench_gen as _tbg
    m = re.search(re.escape(_tbg.ORACLE_GENERATED_MARKER) + r"(\w+)", text)
    if m:
        return _tbg.ORACLE_FAMILY_BY_EMITTER.get(m.group(1), m.group(1))
    return "authored_or_delivered"


def arithmetic_plan_for_top(project: Path, case: dict, ic_class: str,
                            top: dict, models: list, request: dict) -> Optional[dict]:
    """Re-use the normal producer with the actual selected observation surface.

    Model resolution already supplies source identities and staged bytes. Bind
    those exact bytes into the existing scenario plan; do not infer delays from
    a cell name, retime cycles, or fall back to a core when a wrapper is selected.
    This is also the consumer's re-derivation of the measured plan.
    """
    import arith_oracle_tb_gen as arith
    identities = {}; compiled = {}
    if top['pad_ring']:
        src = project / top['source']
        identities[str(src.resolve())] = sha256_file(src)
        compiled[str(src.resolve())] = sha256_file(src)
        for model in models:
            staged = project / model['path']
            digest = sha256_file(staged)
            if digest != model['sha256']:
                request.update(reason_class=MISSING_OBSERVATION_CONTRACT,
                               unsupported_requirements=[f'selected staged model bytes changed: {staged}'])
                return None
            identities[model['source']] = digest
            compiled[str(staged.resolve())] = digest
    plan = arith.arithmetic_scenario_plan(
        project, ic_class, case, request=request,
        observation_top=top['module'], observation_sources=identities)
    if plan is not None:
        plan['binding'].update(compiled)
        if top['pad_ring'] and plan.get('reset_observation'):
            spec_top = plan['spec']['top']
            instance = dut_instance_name(src.read_text(), spec_top)
            if instance is None:
                request.update(reason_class=MISSING_OBSERVATION_CONTRACT,
                               unsupported_requirements=[
                                   f'reset observation requires one scalar {spec_top} instance in the selected wrapper'])
                return None
            plan['observation']['reset_state_targets'] = {
                row['state']: f"dut.{instance}.{row['state']}"
                for row in plan['reset_observation']['required_observations']}
    return plan


def _refresh_stale_observation_binding(project: Path, top: dict, models: list,
                                       ic_class: str) -> Dict[str, Any]:
    """Resolve one stale carrier-local wrapper locator without author writes.

    The observation schedule is author input.  The binding is generated
    provenance: on a retained carrier it can still name the prior carrier's
    absolute path even though the ordinary pad producer has written the same
    canonical project-relative wrapper in this carrier.  Refresh only that
    locator, after the normal producer and model resolver have proved the whole
    current source population.  The arithmetic consumer below still rechecks
    exact equality and owns every functional verdict.
    """
    result: Dict[str, Any] = {"state": "NOT_APPLICABLE",
                              "provenance": "generated"}
    if not top.get("pad_ring"):
        return result

    import arith_oracle_tb_gen as arith
    spec, _why = arith.extract_serial_arith_spec(project, ic_class)
    if spec is None:
        return result

    project_root = project.resolve()
    declaration_path = project / "plugin_output" / "declaration.json"

    def refuse(reason: str) -> Dict[str, Any]:
        return {"state": "REFUSED", "provenance": "generated",
                "reason": reason}

    if (declaration_path.is_symlink()
            or not declaration_path.resolve().is_relative_to(project_root)):
        return refuse("observation declaration is a symlink or outside the project")
    try:
        original = declaration_path.read_bytes()
        declaration = json.loads(original)
        pad_record = chip_top_record(project)
    except (OSError, ValueError, TypeError) as exc:
        return refuse(f"observation declaration is unavailable: {type(exc).__name__}: {exc}")
    if not isinstance(declaration, dict):
        return refuse("observation declaration is not a JSON object")
    if not pad_record:
        return refuse("canonical pad producer record is absent or not WROTE")
    if (pad_record.get("chip_top_module") != top.get("module")
            or pad_record.get("chip_top_verilog") != top.get("source")):
        return refuse("selected full-stack top differs from the canonical pad producer record")

    wrapper_rel = Path(str(pad_record["chip_top_verilog"]))
    if wrapper_rel.is_absolute() or ".." in wrapper_rel.parts:
        return refuse("canonical pad producer wrapper locator is not project-relative")
    wrapper = (project / wrapper_rel).resolve()
    if (not wrapper.is_file() or not wrapper.is_relative_to(project_root)
            or sha256_file(wrapper) != top.get("source_sha256")):
        return refuse("canonical pad producer wrapper is absent, uncontained, or changed")

    stimuli = declaration.get("verification_stimuli")
    choices = stimuli.get("arithmetic_observation") if isinstance(stimuli, dict) else None
    choice = choices.get(top["module"]) if isinstance(choices, dict) else None
    if not isinstance(choice, dict):
        return refuse("selected top has no mapping-shaped author observation choice")
    binding = choice.get("binding")
    if not isinstance(binding, dict) or not binding:
        return refuse("author observation binding is missing or not a non-empty mapping")
    # Reuse the ordinary consumer for clock/output/schedule and binding-shape
    # validation. Current wrapper/model equality is proved below because the
    # declared map intentionally still contains the old carrier locator here.
    _observation, why = arith.arithmetic_observation(
        project, spec, top=top["module"], sources=binding)
    if _observation is None:
        return refuse(why)

    normalized: Dict[str, Tuple[str, str]] = {}
    for raw, digest in binding.items():
        try:
            resolved = str((project / raw).resolve())
        except (TypeError, ValueError):
            return refuse("observation binding contains an unsupported path")
        if resolved in normalized:
            return refuse("observation binding contains duplicate locators for one source")
        normalized[resolved] = (raw, str(digest))

    model_actual: Dict[str, Tuple[str, str]] = {}
    for model in models:
        if not isinstance(model, dict):
            return refuse("selected model record is malformed")
        source, staged_rel, digest = (model.get("source"), model.get("path"),
                                      model.get("sha256"))
        if not isinstance(source, str) or not isinstance(staged_rel, str) \
                or not re.fullmatch(r"[0-9a-f]{64}", str(digest)):
            return refuse("selected model record lacks source, staged path, or digest")
        staged = (project / staged_rel).resolve()
        if (not staged.is_file() or not staged.is_relative_to(project_root)
                or sha256_file(staged) != digest):
            return refuse("selected staged model is absent, uncontained, or changed")
        resolved = str((project / source).resolve())
        if resolved in model_actual:
            return refuse("selected model population contains duplicate source locators")
        model_actual[resolved] = (source, str(digest))
    if not model_actual:
        return refuse("selected wrapper has no resolved model population")

    normalized = {source: (source, digest) for source, digest in
                  arith._relocated_pdk_model_bindings(
                      {source: item[1] for source, item in normalized.items()},
                      {source: item[1] for source, item in model_actual.items()}).items()}
    for resolved, (_source, digest) in model_actual.items():
        if resolved not in normalized or normalized[resolved][1] != digest:
            return refuse("declared model binding differs from the selected current model bytes")
    extras = [(resolved, raw, digest)
              for resolved, (raw, digest) in normalized.items()
              if resolved not in model_actual]
    if len(extras) != 1:
        return refuse("wrapper binding is missing, duplicated, or mixed with extra sources")

    resolved_wrapper, stale_raw, stale_digest = extras[0]
    if resolved_wrapper == str(wrapper) and stale_digest == sha256_file(wrapper):
        return {"state": "CURRENT", "provenance": "generated",
                "wrapper": str(wrapper_rel)}
    stale_path = Path(stale_raw)
    suffix = wrapper_rel.parts
    if (not stale_path.is_absolute() or len(stale_path.parts) < len(suffix)
            or stale_path.parts[-len(suffix):] != suffix
            or stale_digest != sha256_file(wrapper)):
        return refuse("sole extra binding is not the same-byte canonical wrapper at a stale carrier locator")

    replacement = {source: digest for source, digest in normalized.values()}
    replacement.pop(stale_raw)
    replacement[str(wrapper_rel)] = sha256_file(wrapper)
    expected = {str(wrapper): sha256_file(wrapper),
                **{resolved: digest for resolved, (_source, digest) in model_actual.items()}}
    actual = {str((project / raw).resolve()): str(digest)
              for raw, digest in replacement.items()}
    if actual != expected:
        return refuse("replacement binding does not equal the current wrapper/model population")

    updated = json.loads(json.dumps(declaration))
    updated["verification_stimuli"]["arithmetic_observation"][top["module"]][
        "binding"] = replacement
    unchanged = json.loads(json.dumps(updated))
    unchanged["verification_stimuli"]["arithmetic_observation"][top["module"]][
        "binding"] = binding
    if unchanged != declaration:
        return refuse("provenance refresh would change an author or unrelated declaration value")
    if declaration_path.read_bytes() != original:
        return refuse("declaration changed while provenance refresh was being prepared")

    return {"state": "RESOLVED", "provenance": "generated",
            "wrapper": str(wrapper_rel),
            "previous_wrapper": stale_raw,
            "binding": replacement}


def recover_observation_declaration(project: Path) -> Dict[str, Any]:
    """Undo only this producer's recorded same-byte locator write.

    The normal publisher's original byte claim is the authority. Neither a
    history filename nor a generated refresh record can authorize other edits.
    No D01/D26 report, publication claim, sidecar or functional verdict changes.
    """
    import spec_declaration_emit as declaration
    project = Path(project).resolve()
    report = project / 'reports/phase3/observation_declaration_recovery.json'
    result = {'program': PROGRAM, 'check': 'observation_declaration_recovery',
              'state': 'REFUSED'}

    def owned(raw: str) -> Path:
        rel = Path(raw)
        path = project / rel
        if (rel.is_absolute() or '..' in rel.parts
                or not path.resolve().is_relative_to(project)
                or any(p.is_symlink() for p in (path, *path.parents) if p != project)
                or not path.is_file()):
            raise ValueError('missing, symlinked or foreign recovery input: ' + str(raw))
        return path

    def same(a, b):
        return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)

    try:
        path = owned('plugin_output/declaration.json')
        current = path.read_bytes()
        sidecar = owned('plugin_output/declaration.provenance.json')
        provenance = owned('provenance.jsonl')
        claims = [json.loads(line) for line in provenance.read_text().splitlines() if line.strip()]
        claims = [r for r in claims if r.get('tool') == 'spec_declaration_emit'
                  and 'plugin_output/declaration.json' in r.get('outputs', {})
                  and r.get('exit_code') == 0]
        if not claims:
            raise ValueError('original normal declaration publication claim missing')
        claim = claims[-1]
        contract, _, _ = declaration.select_contract(project)
        if not contract or contract['source'] not in claim.get('inputs', {}):
            raise ValueError('normal publication specification input is unbound')
        if (claim.get('source_sha256') != 'sha256:' + sha256_file(Path(declaration.__file__))
                or claim['outputs'].get('plugin_output/declaration.provenance.json')
                != 'sha256:' + sha256_file(sidecar)):
            raise ValueError('normal publication source or sidecar differs')
        for rel, digest in claim.get('inputs', {}).items():
            if rel not in ('plugin_output/declaration.json', 'plugin_output/declaration.provenance.json'):
                if 'sha256:' + sha256_file(owned(rel)) != digest:
                    raise ValueError('normal publication input changed: ' + rel)
        owner = json.loads(owned('reports/orchestrator/phase1_one_shot.json').read_text())
        d01 = owner.get('dft_intent_output') or {}
        sources = {p: d for p, d in claim['inputs'].items()
                   if p not in ('plugin_output/declaration.json', 'plugin_output/declaration.provenance.json')
                   and not p.startswith('phase1/generated_docs/')}
        authority = claim['outputs']['plugin_output/declaration.json']
        if (owner.get('project') != str(project) or d01.get('producer') != 'D01'
                or d01.get('path') != 'plugin_output/declaration.json'
                or not same(d01.get('sources'), sources)
                or authority != 'sha256:' + str(d01.get('sha256'))):
            raise ValueError('original declaration claim is not bound by D01')
        functional = owned(str(record_path(project).relative_to(project)))
        rec = json.loads(functional.read_text())
        gate_path = owned('reports/phase3/gates/full_stack_functional.json')
        gate = json.loads(gate_path.read_text())
        post = gate.get('post_padring') or {}
        pad = owned(CHIP_TOP_RECORD_REL)
        if (rec.get('program') != PROGRAM or rec.get('schema') != SCHEMA
                or json.loads(pad.read_text()).get('program') != 'io_pad_chip_top_gen'
                or post.get('project') != str(project)
                or (project / str(gate.get('functional_record', ''))).resolve() != functional
                or post.get('functional_record_sha256') != sha256_file(functional)
                or post.get('chip_top_record_sha256') != sha256_file(pad)
                or not same(rec.get('design_input'), _design_input_digest(project))):
            raise ValueError('current generated record, producer or input binding differs')
        refresh = rec.get('observation_provenance_refresh') or {}
        if refresh.get('state') != 'UPDATED' or refresh.get('provenance') != 'generated':
            raise ValueError('no recorded generated locator write to recover')
        prior_rel = Path(str(refresh.get('previous_declaration', '')))
        if (prior_rel.parts[:2] != ('plugin_output', 'declaration_history')
                or len(prior_rel.parts) != 4 or prior_rel.name != 'declaration.json'):
            raise ValueError('archive is not the exact producer-recorded declaration history')
        prior = owned(str(prior_rel))
        original = prior.read_bytes()
        if 'sha256:' + hashlib.sha256(original).hexdigest() != authority:
            raise ValueError('original archive differs from the normal publication/D01 claim')
        old = json.loads(original)
        top = required_full_stack_top(project)
        if any(rec.get('full_stack_top', {}).get(k) != top[k]
               for k in ('pad_ring', 'module', 'source', 'source_sha256', 'core_module')):
            raise ValueError('selected current wrapper differs from the recorded native producer')
        if top.get('refusal') or not top.get('pad_ring') or refresh.get('wrapper') != top['source']:
            raise ValueError('native wrapper publication is absent or changed')
        choice = old['verification_stimuli']['arithmetic_observation'][top['module']]
        stale = refresh['previous_wrapper']
        suffix = Path(top['source']).parts
        if (not Path(stale).is_absolute() or not suffix
                or Path(stale).parts[-len(suffix):] != suffix
                or choice['binding'].get(stale) != top['source_sha256']
                or top['source'] in choice['binding']):
            raise ValueError('archive does not contain the sole same-byte stale wrapper locator')
        expected = json.loads(original)
        replacement = expected['verification_stimuli']['arithmetic_observation'][top['module']]['binding']
        replacement.pop(stale)
        replacement[top['source']] = top['source_sha256']
        if not same(replacement, refresh.get('binding')):
            raise ValueError('recorded generated binding differs from the sole locator replacement')
        restored = current == original
        expected_bytes = (json.dumps(expected, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
        if not restored and current != expected_bytes:
            raise ValueError('current declaration differs beyond the sole generated locator')
        resolved = _refresh_stale_observation_binding(project, top, rec['models'], rec['ic_class'])
        if resolved.get('state') != ('RESOLVED' if restored else 'CURRENT'):
            raise ValueError('current wrapper/model/author proof refused: ' + str(resolved))
        result.update(authority_sha256=authority.removeprefix('sha256:'),
                      previous_declaration=str(prior_rel),
                      generated_record_sha256=sha256_file(functional))
        saved = _read_json(report)
        if restored:
            if saved and all(saved.get(k) == v for k, v in result.items() if k != 'state'):
                polluted = owned(saved['polluted_declaration'])
                if sha256_file(polluted) != saved['polluted_sha256']:
                    raise ValueError('saved polluted declaration archive changed')
                saved['state'] = 'RECOVERED'
                text = json.dumps(saved, indent=2) + '\n'
                if report.read_text() != text:
                    _atomic_write_text(report, text)
                return saved
            return {**result, 'state': 'CURRENT'}
        if path.read_bytes() != current:
            raise ValueError('declaration changed during recovery proof')
        if (saved and saved.get('state') == 'PREPARED'
                and all(saved.get(k) == v for k, v in result.items() if k != 'state')
                and saved.get('polluted_sha256') == hashlib.sha256(current).hexdigest()):
            if owned(saved['polluted_declaration']).read_bytes() != current:
                raise ValueError('prepared polluted declaration archive changed')
            _atomic_write_text(path, original.decode('utf-8'))
            saved['state'] = 'RECOVERED'
            _atomic_write_text(report, json.dumps(saved, indent=2) + '\n')
            return saved
        history = project / 'plugin_output/declaration_history' / str(time.time_ns())
        history.mkdir(parents=True, exist_ok=False)
        polluted = history / 'polluted_declaration.json'
        polluted.write_bytes(current)
        for source, name in ((functional, 'functional_cases.json'), (gate_path, 'functional_gate.json'),
                             (pad, 'io_pad_chip_top.json'), (provenance, 'provenance.jsonl')):
            shutil.copyfile(source, history / name)
        result.update(state='PREPARED', polluted_declaration=str(polluted.relative_to(project)),
                      polluted_sha256=sha256_file(polluted))
        _atomic_write_text(report, json.dumps(result, indent=2) + '\n')
        _atomic_write_text(path, original.decode('utf-8'))
        result['state'] = 'RECOVERED'
        _atomic_write_text(report, json.dumps(result, indent=2) + '\n')
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {**result, 'state': 'REFUSED', 'reason': str(exc)}


def arithmetic_case_evidence(project: Path, case: dict, ic_class: str, top: dict,
                             models: list, entry: dict, sources: list) -> Tuple[Optional[dict], str]:
    """Actual nonzero scenario population, current plan and consumed sources.

    A bare PASS marker cannot credit this family. Native FAIL keeps precedence;
    this helper determines whether an otherwise successful case was measured.
    """
    import arith_oracle_tb_gen as arith
    tb = project / entry['tb']; log = project / entry['run_log']
    try:
        expected = arithmetic_plan_for_top(project, case, ic_class, top, models, {})
        # The emitter serializes tuple operand pairs as JSON arrays.
        if expected is None or arith._scenario_header(tb) != json.loads(json.dumps(expected)):
            return None, f'NOT_MEASURED: {tb} arithmetic scenario header differs from current selected declaration/L9/input plan'
        compiled = {str((project / s['path']).resolve()): s['sha256'] for s in sources}
        measured, why = arith.capture_arithmetic_scenario_execution(project, tb, log, compiled)
        if measured is None or not measured['complete']:
            return None, f'NOT_MEASURED: {log} ARITH_SCENARIO_DONE/population records incomplete for {tb}'
        state, why = arith.arithmetic_scenario_case_state(
            {'tb_file': str(tb), 'arithmetic_scenario': measured})
        if state not in ('PASS', 'FAIL'):
            return None, why
        return measured, why
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return None, f'NOT_MEASURED: arithmetic scenario evidence unavailable at {tb} / {log}: {exc}'


def _not_run_detail(project: Path, case: dict, ic_class: Optional[str],
                    report: dict, step4: Dict[str, Any]) -> Dict[str, Any]:
    """What is known about a case no oracle family grounds -- disclosure only."""
    import testbench_gen as _tbg
    name = str(case.get("name") or "")
    out: Dict[str, Any] = {}
    try:
        gap = _tbg.case_input_gap(project, case, ic_class)
    except Exception as exc:  # noqa: BLE001 — disclosure never breaks the run
        gap = {"error": repr(exc)}
    if gap:
        out["input_gap"] = gap
    if isinstance(case.get("applies_when"), dict):
        out["applies_when"] = case["applies_when"]
    for key in ("known_answer_vector_unbound", "stated_vector_unbound",
                "delivered_oracle_refusals", "oracle_errors",
                "arithmetic_scenario_requests"):
        rows = [r for r in (report.get(key) or [])
                if isinstance(r, dict) and str(r.get("case")) == name]
        if rows:
            out[key] = rows
    if step4:
        try:
            import _l10_execution as _l10x
            st, why = _l10x.case_state(name, step4)
            out["step4_execution"] = {"state": st, "detail": why}
        except Exception:  # noqa: BLE001
            pass
    return out


# ---------------------------------------------------------------------------
# R-0929-STEP5-BAR — what every declared case must be for Step 5 to PASS
# ---------------------------------------------------------------------------
# Root ruling (IC expert, 2026-09-29), found by FULLSTACKTB: the PASS bar
# counted only EXECUTED cases (subservient: 3 executed, 7 no_oracle including
# every CPU data-path case, and the record read PASS over them). Every L10 case
# must now be (a) executed and passed through the required full-stack top, or
# (b) excluded by a named ruling -- a firmware row whose named image the input
# lacks (R-0929-OWNER-SUB-ACCEPT (2)) -- or (c) credited by the ISA-suite rule
# (R-0929-OWNER-SUB-ACCEPT (1)), and (c) counts here ONLY when a CPU data-path
# case (`cpu_datapath_program`: fetch, execute, load/store over the delivered
# memory) executed and passed through that same top. Anything else is
# NOT_MEASURED: no case passes by construction.
#
# Two further dispositions were already landed contracts and are kept, each
# re-derived from the design input, never read off a record label: a case
# whose acceptance is a coverage FIGURE is not a functional case (FULLSTACKTB),
# and a case conditional on an option the design declares it does not have
# (`applies_when` against the declaration's selection, the reader the Step-4
# gate uses) is not a case of the delivered configuration.
DISP_EXCLUDED = "excluded_by_ruling"
DISP_NOT_APPLICABLE = "design_declared_na"
DISP_ISA_CREDITED = "isa_credited"
DISP_UNMEASURED = "not_measured"
DISP_PROCESS_MILESTONE = "process_milestone_not_a_functional_case"
DATAPATH_KEY = "cpu_datapath"


def process_milestone_disposition(case: dict) -> Optional[Dict[str, Any]]:
    """Keep a DV process milestone outside the functional denominator.

    Reuse the L10 consumer's kind and digital-signal guard. The row stays
    visible and its status remains owned by that checklist consumer; this only
    states that a project milestone is not a circuit stimulus/oracle pair.
    """
    import l10_tb_conformance_check as _l10
    category = str(case.get("category", case.get("type", case.get("kind", "")))
                   or "").strip().lower()
    is_cmd_rsp = category in ("cmd_response", "cmd_rsp", "happy", "happy_path")
    if (not _l10.is_verification_checklist(case)
            or _l10._has_digital_signal(case, is_cmd_rsp)):
        return None
    name = str(case.get("name") or case.get("id") or "")
    return {
        "case": name,
        "disposition": DISP_PROCESS_MILESTONE,
        "blocking": False,
        "ruling": "ORGANIC #808 / v1.15.80",
        "source_status": _l10.checklist_status(case) or None,
        "note": ("declared verification-checklist process milestone; excluded "
                 "from the executable functional denominator, not claimed "
                 "executed or functionally verified; status remains owned by "
                 "l10_tb_conformance_check"),
    }


def unexecuted_disposition(project: Path, case: dict, ic_class: Optional[str],
                           datapath_passed: bool,
                           top_module: Optional[str] = None) -> Dict[str, Any]:
    """How a declared case that did not execute stands against the Step-5 bar.

    Asked of the design input every time (the producer AND the gate call it);
    `blocking` is True unless a named ruling or a landed declared-NA contract
    places the case outside the verdict."""
    name = str(case.get("name") or case.get("id") or "")
    import testbench_gen as _tbg
    ex = _tbg.input_absent_exclusion(project, case, ic_class)
    if ex:
        return {"case": name, "disposition": DISP_EXCLUDED, "blocking": False,
                "ruling": "R-0929-OWNER-SUB-ACCEPT (2)", "record": ex}
    import cpu_functional_oracle_waiver_check as _cfw
    selection_issue: Dict[str, Any] = {}
    selected = _cfw.design_selected_options(project, selection_issue)
    _app, na = _cfw.split_design_declared_na(
        [case], selected)
    if na:
        aw = case.get("applies_when") or {}
        return {"case": name, "disposition": DISP_NOT_APPLICABLE,
                "blocking": False,
                "basis": {"option": aw.get("option"), "stated": aw.get("stated"),
                          "design_selected": sorted(selected or [])},
                "note": ("the case is conditional on an option the design "
                         "declares it does not have; not a case of the "
                         "delivered configuration, and not claimed verified")}
    import _l10_execution as _l10x
    credit, refusal = _l10x.isa_conformance_credit(project, name, case)
    if credit:
        if datapath_passed:
            return {"case": name, "disposition": DISP_ISA_CREDITED,
                    "blocking": False,
                    "ruling": ("R-0929-OWNER-SUB-ACCEPT (1), counted at Step 5 "
                               "by R-0929-STEP5-BAR (c)"),
                    "sentence": credit.get("sentence")}
        return {"case": name, "disposition": DISP_UNMEASURED, "blocking": True,
                "reason": (
                    f"ISA-suite credit exists ({credit.get('sentence')}), but "
                    f"R-0929-STEP5-BAR counts it at Step 5 only when a CPU "
                    f"data-path case executed and passed through "
                    f"`{top_module}` at the delivered memory size, and none "
                    f"did")}
    return {"case": name, "disposition": DISP_UNMEASURED, "blocking": True,
            **({"selection_issue": selection_issue}
               if selection_issue and case.get("applies_when") else {}),
            "reason": (
                "not executed through the full-stack top, not excluded by a "
                "named ruling and not credited"
                + (f" (ISA credit refused: {refusal})" if refusal else ""))}


def generate(project: Path, container: Optional[str] = None,
             route: Optional[str] = None,
             dispatch: Optional[Callable] = None,
             model_resolver: Optional[Callable] = None) -> Dict[str, Any]:
    """Emit, run and score the functional full-stack population; write the
    record; return it. Never raises for a design reason — the record says."""
    t0 = time.time()
    project = Path(project)
    import testbench_gen as _tbg
    fdir = functional_dir(project)
    # A new invocation must not erase an earlier measured failure or its logs.
    # Generated cases are regenerated in a fresh directory; authored cases are
    # copied below through the unit producer's existing provenance predicate.
    previous = None
    if fdir.exists():
        history = fdir.with_name(FUNCTIONAL_SUBDIR + "_history")
        history.mkdir(parents=True, exist_ok=True)
        previous = history / str(time.time_ns())
        fdir.rename(previous)
    fdir.mkdir(parents=True, exist_ok=True)
    rec: Dict[str, Any] = {
        "program": PROGRAM, "schema": SCHEMA,
        "generated_at_unix": time.time(),
        "simulator": SIMULATOR,
        "design_input": _design_input_digest(project),
        "cases": [], "sources": [], "models": [],
    }
    if previous is not None:
        rec["previous_output"] = _rel(project, previous)

    def _finish(verdict: str, reason_class: Optional[str], why: str
                ) -> Dict[str, Any]:
        cases = rec["cases"]
        counts = {s: sum(1 for c in cases if c.get("state") == s)
                  for s in (PASSED, FAILED, ERRORED, NO_ORACLE, EXCLUDED, SHORT)}
        counts["rows"] = len(cases)
        counts["executed"] = counts[PASSED] + counts[FAILED]
        rec.update(verdict=verdict, reason_class=reason_class, reason=why,
                   counts=counts, elapsed_s=round(time.time() - t0, 1))
        _atomic_write_text(record_path(project),
                           json.dumps(rec, indent=2, ensure_ascii=False) + "\n")
        return rec

    try:
        top = required_full_stack_top(project, route)
    except ValueError as exc:
        return _finish(NOT_MEASURED, EXECUTION_ERROR, str(exc))
    rec["full_stack_top"] = top
    if top.get("refusal"):
        return _finish(NOT_MEASURED, top.get("refusal_class") or EXECUTION_ERROR,
                       top["refusal"])
    try:
        cases = _tbg.load_l10_cases(project)
    except (OSError, ValueError) as exc:
        return _finish(NOT_MEASURED, EXECUTION_ERROR,
                       f"L10_TEST_CASES.json is unreadable: {exc}")
    if not cases:
        return _finish(NOT_MEASURED, ZERO_DENOMINATOR,
                       "the design input declares no L10 test case, so there "
                       "is no functional case to run through the full stack")
    core = str(top["core_module"])
    core_mod, core_ports, why = _tbg.resolve_dut(project, core)
    if core_mod is None:
        return _finish(NOT_MEASURED, EXECUTION_ERROR,
                       f"the core `{core}` does not resolve from the RTL: {why}")
    sources: List[Path] = []
    if top["pad_ring"]:
        top_src = project / top["source"]
        top_text = top_src.read_text(errors="replace")
        top_ports = {n for _d, _w, n in _tbg._parse_ports(top_text,
                                                          top["module"])}
        missing = sorted({n for _d, _w, n in core_ports} - top_ports)
        if not top_ports or missing:
            return _finish(NOT_MEASURED, EXECUTION_ERROR, (
                f"the pad-ring top `{top['module']}` does not expose the core's "
                f"port(s) {missing[:8]} — a case written against the core "
                f"cannot be driven through it"))
        rtl_defined = set()
        for f in _rtl_sources(project):
            rtl_defined.update(_MODULE_DEF_RE.findall(
                _hdl_text.strip_hdl_comments_and_strings(
                    f.read_text(errors="replace"))))
        used = {m for m in masters_instantiated(top_text)
                if m not in rtl_defined and m != top["module"]}
        staged, mwhy = stage_models(project, fdir, used, container,
                                    model_resolver)
        rec["model_resolution"] = mwhy
        if staged is None:
            return _finish(NOT_MEASURED, EXECUTION_ERROR,
                           f"the pad-ring top's cell models: {mwhy}")
        rec["models"] = staged
        sources += [project / s["path"] for s in staged]
        sources.append(top_src)
    rtl_files = _rtl_sources(project)
    sources += rtl_files
    # The DUT's pin surface as its own source declares it (direction + name),
    # so a trace of this run can be read as pins by `ate_pattern_gen`.
    dut_mod = top["module"] if top["pad_ring"] else core_mod
    _dut_ports = (_tbg._parse_ports(top_text, top["module"])
                  if top["pad_ring"] else core_ports)
    # The inout pad of a core input is driven by the bench, as `drive_inout_inputs` does.
    driven = {n for d, _w, n in core_ports if d == "input"} if top["pad_ring"] else set()
    rec["dut_ports"] = [{"name": n, "direction": "input" if d == "inout" and n in driven else d}
                        for d, _w, n in _dut_ports or []]
    rec["sources"] = [{"path": _rel(project, s), "sha256": sha256_file(s)}
                      for s in sources]

    ic_class = _tbg._detect_ic_class(project)
    rec["ic_class"] = ic_class
    observation_refresh = _refresh_stale_observation_binding(
        project, top, rec["models"], ic_class)
    if observation_refresh["state"] != "NOT_APPLICABLE":
        # This is producer provenance, not a stage verdict.  The scenario plan
        # below rereads the declaration and remains the exact-map authority.
        rec["observation_provenance_refresh"] = observation_refresh
    report: Dict[str, Any] = {}
    step4: Dict[str, Any] = {}
    try:
        import _l10_execution as _l10x
        step4 = _l10x.load_record(project)
    except Exception:  # noqa: BLE001
        step4 = {}
    disp = dispatch or default_dispatch
    run_root = case_run_dir(project)

    declared_names = {
        str(case.get("name") or case.get("id") or "") for case in cases
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*",
                        str(case.get("name") or case.get("id") or ""))
    }
    seeded_names = set()
    try:
        canonical_authored = _tbg.authored_unit_tb_paths(project)
    except (OSError, ValueError) as exc:
        return _finish(NOT_MEASURED, EXECUTION_ERROR,
                       f"canonical Step-4 authored TBs are ambiguous: {exc}")
    for authored in canonical_authored:
        if authored.stem not in declared_names or _tbg.installed_delivered_copy(project, authored):
            continue  # an installed copy of a delivered bench is installed again from the input below
        target = fdir / authored.name
        shutil.copy2(authored, target)
        digest = sha256_file(authored)
        copied_digest = sha256_file(target)
        if copied_digest != digest:
            return _finish(NOT_MEASURED, EXECUTION_ERROR,
                           f"canonical Step-4 authored TB copy changed bytes: "
                           f"{_rel(project, authored)}")
        seeded_names.add(authored.stem)
        rec.setdefault("preserved_authored", []).append({
            "case": authored.stem,
            "source": _rel(project, authored),
            "sha256": digest,
            "path": _rel(project, target),
            "copied_sha256": copied_digest,
            "origin": "canonical_step4",
        })
    if previous is not None:
        for case in cases:
            name = str(case.get("name") or case.get("id") or "")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name):
                continue
            if name in seeded_names:
                continue
            try:
                authored = _tbg.authored_oracle_preserved(previous, name, None)
            except ValueError as exc:
                return _finish(NOT_MEASURED, EXECUTION_ERROR,
                               f"previous full-stack authored TBs are "
                               f"ambiguous: {exc}")
            if authored is not None and not _tbg.installed_delivered_copy(project, authored):
                target = fdir / authored.name
                shutil.copy2(authored, target)
                rec.setdefault("preserved_authored", []).append({
                    "case": name, "source": _rel(project, authored),
                    "sha256": sha256_file(authored),
                    "path": _rel(project, target),
                    "origin": "previous_full_stack"})
    # ONE call into the Step-4 unit-TB producer's own ladder, into this
    # producer's directory, with the substance-floor scaffold withheld: a case
    # no real oracle grounds gets no file here, never a connectivity stand-in.
    try:
        n_emitted = _tbg.emit_unit_tbs(project, core_mod, None, report,
                                       out_dir=fdir, scaffold=False,
                                       case_stated=True)
    except ValueError as exc:
        return _finish(NOT_MEASURED, EXECUTION_ERROR,
                       f"functional authored TBs are ambiguous: {exc}")
    rec["ladder"] = {"emitted": n_emitted,
                     "dut_resolution": report.get("dut_resolution"),
                     "reason": report.get("reason")}
    for case in cases:
        name = str(case.get("name") or case.get("id") or "")
        entry: Dict[str, Any] = {
            "name": name,
            "l10_row": {k: case.get(k) for k in
                        ("kind", "stimulus", "expected", "evidence")
                        if case.get(k) is not None},
        }
        rec["cases"].append(entry)
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_$]*$", name):
            entry.update(state=NO_ORACLE,
                         reason=f"case name {name!r} is not a legal identifier")
            continue
        process = process_milestone_disposition(case)
        if process:
            for suffix in (".v", ".sv"):
                (fdir / f"{name}{suffix}").unlink(missing_ok=True)
            entry.update(state=EXCLUDED, step5_disposition=process, reason=(
                "verification-checklist process milestone; no functional "
                "testbench is required or credited by Step 5"))
            continue
        cov = coverage_figure_exemption(case)
        if cov:
            # The ladder may have grounded it; a testbench for a case that is
            # not counted must not sit beside the ones that are.
            for suffix in (".v", ".sv"):
                (fdir / f"{name}{suffix}").unlink(missing_ok=True)
            entry.update(state=EXCLUDED, step5_disposition=cov, reason=(
                f"the case's acceptance `{case.get('expected')}` is a coverage "
                f"FIGURE its own text names ({cov['basis']['names_coverage_in']}"
                f"), measured over a run, not a verdict a case oracle returns; "
                f"it is not a functional full-stack case and is not counted "
                f"as one"))
            continue
        variants = [path for suffix in (".v", ".sv")
                    if (path := fdir / f"{name}{suffix}").is_file()]
        if len(variants) > 1:
            return _finish(NOT_MEASURED, EXECUTION_ERROR,
                           f"duplicate functional TB case {name}: "
                           + ", ".join(_rel(project, path)
                                       for path in variants))
        if not variants:
            entry.update(state=NO_ORACLE, reason=(
                "no oracle family grounds this case from the design input"),
                **_not_run_detail(project, case, ic_class, report, step4))
            continue
        path = variants[0]
        text = path.read_text(errors="replace")
        entry["family"] = _family_of(text)
        if entry["family"] == "declared_arithmetic_scenario":
            request = {}
            plan = arithmetic_plan_for_top(project, case, ic_class, top,
                                           rec['models'], request)
            if plan is None:
                reason = (f"{MISSING_OBSERVATION_CONTRACT}: " + '; '.join(
                    request.get('unsupported_requirements') or ['selected arithmetic observation is unsupported']))
                request.update(case=name, verdict=NOT_MEASURED,
                               reason_class=MISSING_OBSERVATION_CONTRACT,
                               fallback_skill='testbench-gen', required_choices={},
                               required_population=None, authored_tb=_rel(project, path))
                report.setdefault('arithmetic_scenario_requests', []).append(request)
                entry.update(state=NO_ORACLE, reason=reason,
                             reason_class=MISSING_OBSERVATION_CONTRACT,
                             tb=_rel(project, path), tb_sha256=sha256_file(path),
                             **_not_run_detail(project, case, ic_class, report, step4))
                continue
            import arith_oracle_tb_gen as arith
            text = _tbg.stamp_generated(arith.emit_arithmetic_scenario_module(name, plan),
                                        '_emit_case_arithmetic_scenario')
            path.write_text(text)
            entry['observation'] = plan['observation']
        if top["pad_ring"]:
            if (entry["family"] in ('authored_or_delivered', 'declared_arithmetic_scenario')
                    and instance_count(text, core_mod) == 0
                    and instance_count(text, top["module"]) == 1):
                new, rwhy = text, "authored testbench already instantiates the required full-stack top"
            else:
                new, rwhy = retarget_instance(text, core_mod, top["module"], core_ports)
            if new is None:
                entry.update(state=NO_ORACLE, reason=rwhy,
                             tb=_rel(project, path))
                continue
            text = drive_inout_inputs(new, top["module"], (project / top["source"]).read_text(errors="replace"), core_ports)
            path.write_text(text)
            entry["retarget"] = rwhy
        entry["tb"] = _rel(project, path)
        entry["tb_sha256"] = sha256_file(path)
        entry["instantiates"] = top["module"]
        try:
            import arith_oracle_tb_gen as _aog
            entry["declared_population"] = _aog.declared_vector_population(case)
        except Exception:  # noqa: BLE001
            entry["declared_population"] = None
        wd = run_root / name
        wd.mkdir(parents=True, exist_ok=True)
        vvp = wd / f"{name}.vvp"
        trace_top, trace = trace_dumper(text, name, dut_mod, wd)
        argv = ([SIMULATOR, "-g2012", "-s", name]
                + (["-s", TRACE_TOP] if trace_top else [])
                + ["-o", str(vvp)]
                + [str(s) for s in sources]
                + ([str(trace_top)] if trace_top else [])
                + [str(path)])
        brc, blog = disp(argv, wd, container, SIMULATOR, BUILD_TIMEOUT_S)
        (wd / "build.log").write_text(" ".join(argv) + "\n\n" + (blog or ""))
        entry["build_log"] = _rel(project, wd / "build.log")
        entry["build_rc"] = brc
        if brc != 0:
            entry.update(state=ERRORED, reason=(
                f"the simulator could not build this case (rc={brc}); nothing "
                f"about the design was judged"))
            continue
        rrc, rlog = disp(["vvp", "-n", str(vvp)], wd, container, SIMULATOR,
                         RUN_TIMEOUT_S)
        run_log = wd / "run.log"
        run_log.write_text(rlog or "")
        entry["run_log"] = _rel(project, run_log)
        entry["run_log_sha256"] = sha256_file(run_log)
        entry["run_rc"] = rrc
        entry["trace"] = record_trace(project, trace)
        score = score_transcript(name, rrc, rlog or "")
        entry.update(state=score["state"], checks=score["checks"],
                     reason=score["message"])
        if entry['family'] == 'declared_arithmetic_scenario' and score['state'] in EXECUTED_STATES:
            measured, why = arithmetic_case_evidence(
                project, case, ic_class, top, rec['models'], entry, rec['sources'])
            if measured is None and score['state'] == PASSED:
                entry.update(state=SHORT, reason=why)
            elif measured is not None:
                entry['arithmetic_scenario'] = measured
                entry['checks'] = {'total': measured['transactions'],
                                   'comparisons': measured['comparisons'],
                                   'errors': measured['errors']}
                if score['state'] == PASSED:
                    entry['checks']['passed'] = measured['transactions']
        if score.get("x_exemptions"):
            entry["x_exemptions"] = score["x_exemptions"]
        short = population_shortfall(entry.get("declared_population"),
                                     entry["checks"])
        if score["state"] == PASSED and short:
            entry.update(state=SHORT, reason=short)
    if report.get("arithmetic_scenario_requests"):
        rec["arithmetic_scenario_requests"] = report["arithmetic_scenario_requests"]
    dp = _datapath_case(project, core_mod, core_ports, top, sources, fdir,
                        run_root, disp, container,
                        {c["name"] for c in rec["cases"]})
    rec[DATAPATH_KEY] = dp
    dp_passed = dp.get("state") == PASSED
    bar = {"datapath": dp.get("state"), "dispositions": []}
    for case, entry in zip(cases, rec["cases"]):
        if entry.get("state") == EXCLUDED and entry.get("step5_disposition"):
            bar["dispositions"].append(entry["step5_disposition"])
            continue
        if entry.get("state") != NO_ORACLE:
            continue
        if entry.get("reason_class") == MISSING_OBSERVATION_CONTRACT:
            d = {"case": entry["name"], "disposition": DISP_UNMEASURED,
                 "blocking": True, "reason": entry["reason"]}
        else:
            d = unexecuted_disposition(project, case, ic_class, dp_passed,
                                       top["module"])
        entry["step5_disposition"] = d
        bar["dispositions"].append(d)
    rec["step5_bar"] = bar
    blocking = [d["case"] for d in bar["dispositions"] if d["blocking"]]
    executed = sum(1 for c in rec["cases"] if c.get("state") in EXECUTED_STATES)
    failed = sum(1 for c in rec["cases"] if c.get("state") == FAILED)
    short = sum(1 for c in rec["cases"] if c.get("state") == SHORT)
    errored = sum(1 for c in rec["cases"] if c.get("state") == ERRORED)
    if failed or dp.get("state") == FAILED:
        return _finish(FAIL, None, (
            f"{failed} functional case(s)"
            + (" and the CPU data-path program" if dp.get("state") == FAILED
               else "")
            + f" through `{top['module']}` disagreed with the oracle their "
              f"design input states"))
    if short:
        return _finish(NOT_MEASURED, ZERO_DENOMINATOR, (
            f"{short} case(s) executed fewer vectors than their own text "
            f"states; that population was not measured"))
    if errored and executed:
        # A case with an oracle and a testbench that was built or run and gave
        # no verdict (build failure, simulator crash, a timeout with no marker
        # -- a reset scenario that never finishes is exactly that) is part of
        # the population and was not measured. Dropping it from the
        # denominator would let a design-caused hang read green.
        return _finish(NOT_MEASURED, EXECUTION_ERROR, (
            f"{errored} case(s) with an emitted testbench could not be built or "
            f"gave no verdict; {executed} executed — the population was not "
            f"fully measured"))
    observation_gaps = [c["name"] for c in rec["cases"]
                        if c.get("reason_class") == MISSING_OBSERVATION_CONTRACT]
    if observation_gaps:
        return _finish(NOT_MEASURED, MISSING_OBSERVATION_CONTRACT, (
            f"{len(observation_gaps)} generated arithmetic case(s) "
            f"{observation_gaps[:8]} were not dispatched through "
            f"`{top['module']}`: the changed observation contract is missing; "
            "the existing testbench-gen author request must be resolved"))
    if executed == 0:
        return _finish(NOT_MEASURED,
                       EXECUTION_ERROR if errored else ZERO_DENOMINATOR, (
            f"no functional case executed through `{top['module']}` "
            f"({errored} could not be built or gave no verdict; "
            f"{len(rec['cases']) - errored} were not grounded by any oracle "
            f"family or are not functional cases)"))
    if blocking:
        return _finish(NOT_MEASURED, ZERO_DENOMINATOR, (
            f"R-0929-STEP5-BAR: {len(blocking)} declared case(s) "
            f"{blocking[:8]} were neither executed through `{top['module']}`, "
            f"nor excluded by a named ruling, nor credited; {executed} "
            f"executed and passed"))
    kinds = {k: sum(1 for d in bar["dispositions"] if d["disposition"] == k)
             for k in (DISP_EXCLUDED, DISP_NOT_APPLICABLE, DISP_ISA_CREDITED,
                       DISP_COVERAGE_FIGURE, DISP_PROCESS_MILESTONE)}
    return _finish(PASS, None, (
        f"{executed} functional case(s) executed through `{top['module']}` and "
        f"every one matched the oracle its design input states"
        + (f"; CPU data-path program PASSED" if dp_passed else "")
        + "".join(f"; {n} {k}" for k, n in kinds.items() if n)))


def _run_case(name: str, path: Path, sources: List[Path], wd: Path,
              disp: Callable, container: Optional[str], project: Path,
              *, include_dirs: Tuple[Path, ...] = ()
              ) -> Dict[str, Any]:
    """Build and run one case testbench; the transcript scored, nothing else."""
    wd.mkdir(parents=True, exist_ok=True)
    vvp = wd / f"{name}.vvp"
    argv = ([SIMULATOR, "-g2012", "-s", name, "-o", str(vvp)]
            + ["-I" + str(directory) for directory in include_dirs]
            + [str(s) for s in sources] + [str(path)])
    brc, blog = disp(argv, wd, container, SIMULATOR, BUILD_TIMEOUT_S)
    (wd / "build.log").write_text(" ".join(argv) + "\n\n" + (blog or ""))
    out: Dict[str, Any] = {"build_log": _rel(project, wd / "build.log"),
                           "build_rc": brc}
    if brc != 0:
        out.update(state=ERRORED, reason=(
            f"the simulator could not build this case (rc={brc}); nothing "
            f"about the design was judged"))
        return out
    rrc, rlog = disp(["vvp", "-n", str(vvp)], wd, container, SIMULATOR,
                     RUN_TIMEOUT_S)
    run_log = wd / "run.log"
    run_log.write_text(rlog or "")
    score = score_transcript(name, rrc, rlog or "")
    out.update(run_log=_rel(project, run_log),
               run_log_sha256=sha256_file(run_log),
               run_rc=rrc,
               state=score["state"], checks=score["checks"],
               reason=score["message"])
    return out


def _datapath_case(project: Path, core_mod: str, core_ports: list,
                   top: Dict[str, Any], sources: List[Path], fdir: Path,
                   run_root: Path, disp: Callable, container: Optional[str],
                   taken: set) -> Dict[str, Any]:
    """Build (from the design input), retarget and run the CPU data-path
    program — R-0929-STEP5-BAR's case (c) precondition. Never raises."""
    import cpu_datapath_program as _cdp
    name = _cdp.CASE_NAME
    entry: Dict[str, Any] = {"name": name, "schema": _cdp.SCHEMA}
    if name in taken:
        entry.update(state=NO_ORACLE, reason=(
            f"a declared L10 case is already named `{name}`"))
        return entry
    try:
        top_text = ((project / top["source"]).read_text(errors="replace")
                    if top["pad_ring"] and top.get("source") else None)
        built, why = _cdp.build(project, core_mod, core_ports, name,
                                top_text=top_text)
    except Exception as exc:  # noqa: BLE001 — a builder crash is not a pass
        built, why = None, f"the data-path builder raised {exc!r}"
    if built is None:
        entry.update(state=NO_ORACLE, reason=(
            f"no CPU data-path program is built from the design input: {why}"))
        return entry
    entry.update({k: built[k] for k in ("program", "data_address",
                                        "expected_words", "facts",
                                        "delivered_memsize_bytes")})
    text = built["tb_text"]
    if top["pad_ring"]:
        text, rwhy = retarget_instance(text, core_mod, top["module"], core_ports)
        if text is None:
            entry.update(state=NO_ORACLE, reason=rwhy)
            return entry
        text = drive_inout_inputs(text, top["module"], top_text, core_ports)
        entry["retarget"] = rwhy
    path = fdir / f"{name}.v"
    path.write_text(text)
    wd = run_root / name
    wd.mkdir(parents=True, exist_ok=True)
    hexp = wd / built["hex_name"]
    hexp.write_text(built["hex_text"])
    entry.update(tb=_rel(project, path), tb_sha256=sha256_file(path),
                 hex=_rel(project, hexp), hex_sha256=sha256_file(hexp),
                 instantiates=top["module"])
    entry.update(_run_case(name, path, sources, wd, disp, container, project))
    return entry


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("project", type=Path)
    ap.add_argument("--container", default=None)
    ap.add_argument("--route", default=None, choices=["DIE", "HARDMACRO"])
    ap.add_argument("--json", default=None)
    ap.add_argument("--recover-observation-declaration", action="store_true",
                    help="recover only a proven prior generated locator write; run no simulation")
    args = ap.parse_args(argv)
    if args.recover_observation_declaration:
        import _runner_lock
        lock = _runner_lock.acquire_or_reenter(args.project.resolve(), PROGRAM)
        if lock is None:
            return 2
        try:
            rec = recover_observation_declaration(args.project)
        finally:
            lock.release()
        text = json.dumps(rec, indent=2)
        if args.json:
            _atomic_write_text(args.json, text + '\n')
        print(text)
        return 0 if rec['state'] in ('RECOVERED', 'CURRENT') else 2
    container = args.container
    if container is None:
        import _eda_pin as _pin
        container = _pin.default_container_name()
    rec = generate(args.project.resolve(), container, args.route)
    text = json.dumps({k: rec.get(k) for k in
                       ("verdict", "reason_class", "reason", "counts",
                        "full_stack_top", "arithmetic_scenario_requests",
                        "previous_output")}, indent=2, ensure_ascii=False)
    if args.json:
        _atomic_write_text(args.json, text + "\n")
    print(text)
    return {PASS: 0, FAIL: 1}.get(rec.get("verdict"), 2)


if __name__ == "__main__":
    sys.exit(main())
