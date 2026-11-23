#!/usr/bin/env python3
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))


def _registry(prompt: str, ifc: str, top: str, *, contract=None) -> Tuple[Optional[str], Optional[str]]:
    """The canonical recognisers. Broad coverage, mutual-exclusion checked."""
    try:
        import spec_artifact_registry as _reg
    except ImportError:
        return None, None
    if contract is not None:
        return _reg.generate(prompt, top, contract=contract)
    from _specrtl_common import emission_spec_contract
    contract = emission_spec_contract(prompt, ifc, top)
    if ifc:
        import json
        try:
            interface = json.loads(ifc)
        except ValueError:
            interface = None
        if isinstance(interface, dict) and 'logic_obligations' in interface:
            return _reg.generate(prompt, top, contract=contract)
    return _reg.generate(prompt, top)


def _supplemental(prompt: str, ifc: str, top: str) -> Tuple[Optional[str], Optional[str]]:
    try:
        import fsm_vector_rtl_emit as _fve
    except ImportError:
        return None, None
    return _fve.emit({"prompt": prompt, "ifc": ifc})


def _bridged_ports(prompt: str):
    try:
        import prose_port_block_read as _bridge          # noqa: PLC0415
        import port_parser as _pp                        # noqa: PLC0415
    except ImportError:
        return None
    try:
        ins, outs = _pp.parse_ports(_bridge.bridge_prompt(prompt))
    except Exception:                                    # noqa: BLE001
        return None
    return ins or [], outs or []


def _moore_arrow(prompt: str, ifc: str, top: str) -> Tuple[Optional[str], Optional[str]]:
    """Moore FSM stated as a complete arrow transition diagram.

    Exact-envelope: SKIPs unless every transition of a single-1-bit-input /
    single-1-bit-Moore-output machine is present.
    """
    try:
        import moore_arrow_fsm_synth as _ma              # noqa: PLC0415
    except ImportError:
        return None, None
    return None, _ma.synth(prompt, top)


def _dff_primitive(prompt: str, ifc: str, top: str) -> Tuple[Optional[str], Optional[str]]:
    """The bare single-bit D-FF (optionally active-high sync reset-to-0).

    Exact-envelope: SKIPs on async reset, non-zero reset value, enables, or any
    FSM/combinational cue.
    """
    try:
        import dff_primitive_synth as _dp                # noqa: PLC0415
    except ImportError:
        return None, None
    return None, _dp.synth(prompt, top)


def _arith_ext(prompt: str, ifc: str, top: str) -> Tuple[Optional[str], Optional[str]]:
    try:
        import arith_ext_synth as _ax                    # noqa: PLC0415
    except ImportError:
        return None, None
    bridged = _bridged_ports(prompt)
    if bridged is None:                 # could not read the ports: SKIP, never
        return None, None               # synthesise an interface from silence
    ins, outs = bridged
    if not (ins and outs):
        return None, None
    return None, _ax.synth(prompt, ins, outs, top)


def _general(prompt: str, ifc: str, top: str) -> Tuple[Optional[str], Optional[str]]:
    """The structural bank: comparator / subtractor / BCD adder / multiplier /
    divider / up-down + Johnson counters / right + barrel shifters / edge +
    pulse detectors / pipelined adder."""
    try:
        import general_synth as _gs                      # noqa: PLC0415
    except ImportError:
        return None, None
    bridged = _bridged_ports(prompt)
    if bridged is None:                 # see `_bridged_ports`: an unread
        return None, None               # interface is not an empty one
    ins, outs = bridged
    return None, _gs.synth(prompt, ins, outs, top)


def _bit_mapping(prompt: str, ifc: str, top: str) -> Tuple[Optional[str], Optional[str]]:
    try:
        import bit_mapping_synth as _synth              # noqa: PLC0415
        import spec_numeric_pack_extract as _extract    # noqa: PLC0415
    except ImportError:
        return None, None
    made = _synth.plan(_extract.extract(prompt), module=top)
    if made.get("status") != "READY":
        return None, None
    return "bit_mapping_synth", _synth.emit_rtl(made)


EMITTERS: List[Tuple[str, Callable[..., Tuple[Optional[str], Optional[str]]]]] = [
    ("bit_mapping_synth", _bit_mapping),
    ("spec_artifact_registry", _registry),
    ("fsm_vector_rtl_emit", _supplemental),
    ("moore_arrow_fsm_synth", _moore_arrow),
    ("dff_primitive_synth", _dff_primitive),
    ("arith_ext_synth", _arith_ext),
    ("general_synth", _general),
]


def try_emit_ex(prompt_text: str, ifc_text: str = "", top: str = "TopModule",
                verify: Optional[Callable[[str], bool]] = None,
                check: bool = True):
    """(kind, rtl, rejected) — the first ACCEPTED emit, plus what was refused.

    `rejected` is [(emitter_name, [reason, ...])] for every emitter that produced
    RTL the chain would not stand behind. It is the diagnostic half: a run that
    waives to the AI backup after three emitters were refused is a very different
    event from one where no emitter recognised the prompt at all, and a 2-tuple
    cannot tell those apart. Reporting both as a bare handover hides the one that
    says a deterministic emitter is WRONG.
    """
    rejected: List[Tuple[str, List[str]]] = []
    if not (prompt_text or "").strip() and not (ifc_text or "").strip():
        return None, None, rejected
    from _specrtl_common import (DECLARED_LOGIC_OBLIGATION_UNSUPPORTED,
                                 emission_spec_contract, unsupported_logic_obligations)
    try:
        contract = emission_spec_contract(prompt_text, ifc_text, top)
    except ValueError as exc:
        return None, None, [('DECLARED_LOGIC_OBLIGATION_INVALID', [str(exc)])]
    obligations = unsupported_logic_obligations(contract)
    if obligations:
        rejected.append((DECLARED_LOGIC_OBLIGATION_UNSUPPORTED,
                         [f"{o.kind}: {o.clause}" for o in obligations]))
    if rejected:
        return None, None, rejected
    # With no prose, only the interface's declared obligations were read: no emitter
    # has a function to produce, but an obligation is still reported above.
    if contract.source == 'json' or not (prompt_text or "").strip():
        return None, None, rejected
    return _try_emitters(prompt_text, ifc_text, top, verify, check, registry_contract=contract)


def _try_emitters(prompt_text, ifc_text, top, verify, check, registry_contract=None):
    """Run the ordinary producer order and its existing acceptance checks."""
    rejected: List[Tuple[str, List[str]]] = []
    for name, fn in EMITTERS:
        try:
            if registry_contract is not None and fn is _registry:
                kind, rtl = _registry(prompt_text, ifc_text, top, contract=registry_contract)
            else:
                kind, rtl = fn(prompt_text, ifc_text, top)
        except Exception as exc:                       # noqa: BLE001
            # An emitter that raises must not take the chain down; the next one
            # and ultimately the AI backup are the designed fallbacks. But a
            # BARE `continue` made "this emitter crashed" and "this emitter
            # declined" the same observable, so a chain with three broken
            # emitters produced the same waive as a chain that simply did not
            # recognise the prompt — the distinction `rejected` exists to carry.
            rejected.append((name, [f"emitter raised "
                                    f"({type(exc).__name__}): {exc}"]))
            continue
        if not rtl:
            continue
        why = _refusals(prompt_text, rtl, verify, check)
        if why:
            rejected.append((kind or name, why))
            continue
        return (kind or name), rtl, rejected
    return None, None, rejected


def functional_applicability(prompt_text, ifc_text, top, contract):
    """Probe the same chain for an author handoff; never return publishable RTL.

    The caller retains the strict contract. Only this probe omits implementation
    obligations, so a functional match can route that contract to its author.
    """
    if not (prompt_text or "").strip():
        return None, []
    from dataclasses import replace
    kind, rtl, rejected = _try_emitters(
        prompt_text, ifc_text, top, None, True,
        registry_contract=replace(contract, logic_obligations=[]))
    return (kind if rtl else None), rejected


def try_emit(prompt_text: str, ifc_text: str = "",
             top: str = "TopModule",
             verify: Optional[Callable[[str], bool]] = None,
             check: bool = True) -> Tuple[Optional[str], Optional[str]]:
    kind, rtl, _rejected = try_emit_ex(prompt_text, ifc_text, top, verify, check)
    return kind, rtl


# Direction / net-type keywords that can precede an ANSI port name inside the
# module-header parens — never themselves a port name.
_PORT_DECL_KW = frozenset({
    "input", "output", "inout", "wire", "reg", "logic", "signed", "unsigned",
})


def _duplicate_header_port_names(rtl: str) -> List[str]:
    txt = re.sub(r"//[^\n]*", "", rtl or "")
    txt = re.sub(r"/\*.*?\*/", " ", txt, flags=re.S)
    m = re.search(r"\bmodule\s+\w+\s*(?:#\s*\([^)]*\)\s*)?\((.*?)\)\s*;",
                  txt, re.S)
    if not m:
        return []
    names: List[str] = []
    for piece in m.group(1).split(","):
        piece = re.sub(r"\[[^\]]*\]", " ", piece)
        idents = [t for t in re.findall(r"[A-Za-z_]\w*", piece)
                  if t.lower() not in _PORT_DECL_KW]
        if idents:
            names.append(idents[-1])
    seen, dups = set(), []
    for n in names:
        if n in seen and n not in dups:
            dups.append(n)
        seen.add(n)
    return dups


def _refusals(prompt_text: str, rtl: str,
              verify: Optional[Callable[[str], bool]],
              check: bool = True) -> List[str]:
    dups = _duplicate_header_port_names(rtl)
    if dups:
        return ["duplicate-header-port: the module header declares "
                + ", ".join(sorted(dups))
                + " more than once — not legal Verilog, no compiler accepts it"]
    if verify is not None:
        try:
            if not verify(rtl):
                return ["verify: candidate failed the caller's oracle"]
        except Exception as exc:                       # noqa: BLE001
            return [f"verify raised ({type(exc).__name__}): treated as a failure"]
    if not check:
        return []
    look = emit_block_report(prompt_text, rtl)
    if not look.measured:
        return [f"{NOT_MEASURED}: {look.why_not} — an emit that nothing "
                f"examined is not an emit this chain will stand behind"]
    return list(look.rules)


NOT_MEASURED = "conformance-not-measured"
"""The marker a NOT-MEASURED look carries. NEVER a conformance rule name.

It has to be distinguishable from both of the other two answers and it must not
be mistakable for one. A rule name would be a FABRICATED FINDING — a claim about
the RTL that no checker made — which is the failure `#1437` names as worse than
the traceback it replaced ("turning an absent compiler into a finding about the
design"). This marker makes the opposite claim: that nothing was examined.
"""


class ConformanceLook(NamedTuple):
    """What a look at the conformance gate ACTUALLY produced. Three states.

    `measured` is the load-bearing field. `rules` is meaningful only when it is
    True; `why_not` is populated only when it is False. Reading `rules` without
    reading `measured` reproduces the exact defect this type exists to end —
    an empty tuple then means "clean" whether or not anything looked.
    """
    measured: bool
    rules: Tuple[str, ...]
    why_not: str


def emit_block_report(prompt_text: str, rtl: str,
                      timeout: int = 60) -> ConformanceLook:
    """MEASURED + the rules tripped, or NOT MEASURED + why nothing was examined.

    THE PRIMITIVE, AND WHY IT REPLACED A BARE LIST. Every error path in this
    function used to `return []`, and `[]` is also the answer for RTL the gate
    read and cleared. So an absent `spec_conformance_check`, a checker that
    wrote no report, a report that would not parse, and a spawn that timed out
    were all INDISTINGUISHABLE from a clean bill of health — and indistinguishable
    in the PERMISSIVE direction, because `_refusals` accepts an empty list.
    "The checker broke" and "the tree is clean" were one observable.

    That is the same defect the landing gate states as a rule (rc=2 "could not
    measure" must never reach the stamp as "I measured and it was clean") and
    the same one `_gate_dispatch.sh` encodes as a distinct NOT_CHECKED state
    rather than folding it into PASS. This module was on the wrong side of both.

    WHAT THE OLD BEHAVIOUR WAS PROTECTING, AND HOW THAT IS KEPT. The docstring's
    stated reason was "a missing checker must never manufacture a block and
    demote a real solve" — do not invent a FINDING ABOUT THE DESIGN out of a
    tool failure. That invariant is kept exactly: this never puts a rule name in
    `rules` that no checker produced. What it stops doing is inventing a CLEAN
    BILL out of the same tool failure, which was the other half of the same
    mistake and the dangerous half, because acceptance is the permissive
    direction and a demoted solve is merely a waive to the AI backup.

    A caller that genuinely wants the old fail-open behaviour still has one
    line for it — `look.measured or not look.rules` — but it now has to write
    that line, and a reader can see it.
    """
    if not (rtl or "").strip():
        return ConformanceLook(False, (), "no RTL was supplied to examine")
    if not (prompt_text or "").strip():
        return ConformanceLook(
            False, (), "no spec text was supplied, so no rule could be applied")
    try:
        from spec_conformance_check import (                # noqa: PLC0415
            EMIT_BLOCKING_CONFORMANCE_RULES as _BLOCK)
    except Exception as exc:                                # noqa: BLE001
        return ConformanceLook(
            False, (), f"spec_conformance_check is not importable "
                       f"({type(exc).__name__}): {exc}")
    import json as _json                                    # noqa: PLC0415
    import subprocess as _sp                                # noqa: PLC0415
    import vibeic_temp as _tf                                  # noqa: PLC0415
    with _tf.TemporaryDirectory() as td:
        tdp = Path(td)
        (tdp / "TopModule.sv").write_text(rtl)
        spec = tdp / "spec.txt"
        spec.write_text(prompt_text)
        outj = tdp / "conf.json"
        try:
            # ADVISORY spawn: the checker's verdict is read from `--json`, never
            # from its exit code — a rule that FIRED and a checker that DIED
            # both leave a non-zero status, so the status cannot separate them.
            # The report can: it exists and parses, or it does not.
            import _progress_run as _pr  # no clock (vibe-ic#2051)
            proc = _pr.run(
                [sys.executable, str(_HERE / "spec_conformance_check.py"),
                 "--rtl-dir", str(tdp), "--spec", str(spec),
                 "--top", "TopModule", "--json", str(outj)],
                capture_output=True, text=True, hard_ceiling_s=float(timeout))
        except Exception as exc:                            # noqa: BLE001
            # TimeoutExpired, FileNotFoundError, OSError — the checker never
            # reached a verdict, which is not a verdict of "clean".
            return ConformanceLook(
                False, (), f"the conformance checker could not be run "
                           f"({type(exc).__name__}): {exc}")
        if not outj.is_file():
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            return ConformanceLook(
                False, (), f"the conformance checker wrote no --json report "
                           f"(rc={proc.returncode})"
                           + (f": {tail[-1][:160]}" if tail else ""))
        try:
            # The checker writes a LIST of finding dicts. (Read off the working
            # implementation rather than guessed — the guessed shape,
            # `data.get("findings")`, raised AttributeError on the first call.)
            findings = _json.loads(outj.read_text(errors="replace"))
        except Exception as exc:                            # noqa: BLE001
            return ConformanceLook(
                False, (), f"the conformance report did not parse "
                           f"({type(exc).__name__}): {exc}")
    if not isinstance(findings, list):
        return ConformanceLook(
            False, (), f"the conformance report is a {type(findings).__name__}, "
                       f"not the list of findings this reads")
    return ConformanceLook(True, tuple(sorted(
        {f.get("rule") for f in findings
         if isinstance(f, dict) and f.get("rule") in _BLOCK})), "")


def emit_would_be_blocked(prompt_text: str, rtl: str,
                          timeout: int = 60) -> List[str]:
    look = emit_block_report(prompt_text, rtl, timeout=timeout)
    if not look.measured:
        return [f"{NOT_MEASURED}: {look.why_not}"]
    return list(look.rules)


def which_emitters() -> List[str]:
    """The chain, in order. For tests that pin the order rather than assume it."""
    return [n for n, _ in EMITTERS]


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        description="Run the deterministic emit chain on a prompt.")
    ap.add_argument("--prompt-file", required=True)
    ap.add_argument("--ifc-file", default=None)
    ap.add_argument("--top", default="TopModule")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    prompt = Path(a.prompt_file).read_text(errors="replace")
    ifc = Path(a.ifc_file).read_text(errors="replace") if a.ifc_file else ""
    kind, rtl = try_emit(prompt, ifc, a.top)
    if not rtl:
        print("no deterministic emitter fired — this is a WAIVE to the AI backup")
        return 1
    print(f"fired: {kind}")
    if a.out:
        import _atomic_artefact as _atomic  # noqa: PLC0415
        _atomic.write_text(Path(a.out), rtl)
        print(f"wrote {a.out}")
    else:
        print(rtl)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
