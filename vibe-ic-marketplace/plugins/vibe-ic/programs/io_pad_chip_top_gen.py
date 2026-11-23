#!/usr/bin/env python3
"""io_pad_chip_top_gen — the PRODUCER of the chip-top that carries IO pads.

ENFORCEMENT: blocking — ``phase3_one_shot_runner`` invokes this program inline
BEFORE ``step_pad_ring_gen``. Its record is what makes the instance-keyed half
of declaration section 2B derivable; a refusal here leaves those questions
owed and step 15.5ic refuses exactly as it did before. This token names the
measured runner control path, not finding severity.

WHY THIS PROGRAM EXISTS
=======================
The chip path asked every design for a pad ring over instances NOTHING BUILT.
Measured on spm x gf180mcuD at plugin 1.15.67 (2026-09-02), with all eight
section-2B questions answered by hand::

    PAD_INSTANCE_NOT_IN_BLOCK: 36 ordered pad instance(s) are not COMPONENTS
    of phase3/stage3/pnr/floorplan.def -- the side variables name instances
    the netlist must already carry, and this step does not create them

`pad_assignment_gen`'s own docstring had already localised it: PAD_SOUTH /
PAD_EAST / PAD_NORTH / PAD_WEST and SIGNAL_MAP "are lists of NETLIST
INSTANCES", a document "partitions PORTS", and writing instance names for a
netlist that does not contain them "would be inventing the one thing this step
exists to refuse to invent". Both statements were correct and neither could be
acted on, because no step in the flow instantiated an IO cell. A grep over the
tree found the pad-cell masters named in exactly two places -- `bsdl_emit`'s
recogniser and a comment in `foundry_handoff_pack_gen` -- and in no producer.

So the SELF_TAPEOUT route could not be completed by ANY design arriving with
L-documents and a declaration. This program closes that, and it closes it by
DERIVING the instances rather than by relaxing the refusal: the instances it
names exist because it created them.

WHAT IT READS -- four sources, none of them a guessed design value
=================================================================
1. THE DESIGN'S OWN PARTITION, via `_l_doc_pad_placement`: which top-level
   PORT sits on which die edge, one entry per bus bit, in the document's own
   order. This is the same reader `pad_assignment_gen` already uses, so the
   partition this producer instantiates and the partition that program reports
   cannot disagree.
2. THE DESIGN'S PORT LIST AND DIRECTIONS, from `L9_INTEGRATION_SPEC.json`
   `top_ports`. Directions decide the pad CLASS; nothing here guesses a
   direction from a name.
3. THE IO CELL LIBRARY, via `_pad_ring.IoLibrary` and
   `_pad_ring.PdkDeclarations`: the masters and their LEF CLASS, the site
   names, the corner master, the fillers and the edge spacing. Read from the
   PDK the RUN selected -- a named tree that does not resolve is NOT RESOLVED,
   never a scan that would draw masters from an unrelated process.
4. THE PROJECT'S TAPE-OUT DECLARATION, only for a pad-edge-spacing override.
   The value is resolved through `pad_assignment_gen.compose`, so geometry
   and assignment use its one authority order: declaration over the selected
   IO library. The library's raw value and file:line remain in the record.

When a multi-rail library needs engineering choices, the same agent may write
``phase3/stage3/pnr/io_power_ring_plan.json`` with ``supply_masters`` and
``connector_masters`` lists. These are implementation choices, not original
input facts. Each named master must be in the selected PDK. Bond terminals,
resistor paths, passive connector models and compatible rail voltages are
verified from that PDK; every claimed connector is instantiated in the wrapper.

MASTER SELECTION -- a stated rule, and it is recorded per port
==============================================================
An `input` port prefers ``CLASS PAD INPUT``; an `output` port prefers
``CLASS PAD OUTPUT``. Both fall back to ``CLASS PAD INOUT``, which an `inout`
port requires. Within a class, the narrowest master wins, then its name. Where
a library ships no ``PAD INPUT`` at all -- sky130's does not, measured: its
IO LEFs carry 2 ``PAD INOUT`` and 0 ``PAD INPUT`` -- inputs fall back to
``PAD INOUT`` and the fallback is NAMED in the record, per port.

This is a choice, and it is legitimate here only because the design DELEGATED
it: `_l_doc_pad_placement` sets `delegates_io_library_to_pdk` when the design's
own document says the IO cell type is the PDK's to pick. A design that does
NOT delegate is refused rather than chosen for.

ROTATIONS -- library first, geometry second, basis always recorded
=================================================================
Where the IO library declares PAD_ROTATION_HORIZONTAL / _VERTICAL / _CORNER
they are adopted verbatim and the basis is `pdk_declaration` with the
`<file>:<line>` the declaration came from -- sky130_ef_io declares all three.
Where it does not -- gf180mcu_fd_io declares none, measured -- they are
derived from SIDE GEOMETRY by the rule this flow already states in
`_tapeout_declaration`: a pad row along a horizontal edge and a pad row along
a vertical edge differ by a quarter turn, "NORTH is SOUTH's half turn and each
corner is a further quarter turn". The basis is then `side_geometry` and the
rule is written into the record. A derived value is never reported as a
declared one.

WHAT IT WILL NOT DO
===================
* It will not invent a partition. No pad-placement section, an unresolved bus
  token, or a port the partition does not mention: REFUSE, naming it.
* It will not place a port twice, and it will not leave a top-level port
  padless -- both are refusals, because a chip-top that drops a port is a
  different design.
* It will not choose an IO library for a design that did not delegate one.
* It will not guess named power-pad masters or silently assume separate IO and
  core voltage domains.  When the caller supplies the PDN's already-derived
  power and ground rail names, it may derive the minimum electrically complete
  SAME-DOMAIN pair from ``CLASS PAD POWER`` and the LEF pins' ``USE`` roles.
  Every connection, source LEF and selection refusal is then recorded.  If the
  library cannot prove such a pair, it refuses instead of emitting a cosmetic
  ring whose supply is open.
* It will not leave an auxiliary IO control floating or disguise a signal pin
  as a power-grid terminal.  Liberty-derived 1/0 controls are driven by the
  active standard-cell library's own tie cells, supplied with their
  Liberty-derived output pins.  If a required tie cell is absent, the producer
  refuses instead of writing a wrapper whose logical record and routed
  connectivity disagree.

OUTPUTS
=======
``phase3/stage3/pnr/chip_top_io.v``   the chip-top: core instance, one pad
                                      instance per top-level port, ports
                                      renamed to the pad-side nets
``reports/phase3/io_pad_chip_top.json`` the record: per-port master and why,
                                      the per-side instance ORDER, the
                                      SIGNAL_MAP, the rotations with their
                                      basis, and every refusal

EXIT CODES
    0 = a chip-top and a complete derived record were written
    1 = refused; the record names the rule and nothing was written
    2 = the inputs this producer needs are absent (no partition, no port list,
        no IO library) -- NOT a defect in the design, and not a pass either

chip-AGNOSTIC: no design name, no PDK name and no master name appears in this
file. Every one is read from the project or the PDK tree the run selected.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _atomic_artefact as _aa  # noqa: E402 — vibe-ic#1082
import _l_doc_pad_placement as LPP          # noqa: E402
import _pad_ring as PR                      # noqa: E402
import _source_record_merge as _srm     # noqa: E402
import pad_assignment_gen as PAG            # noqa: E402

PROGRAM = "io_pad_chip_top_gen"

#: The four sides, in the order a ring is walked. Used only to give the record
#: a stable key order; the ORDER WITHIN a side is always the document's.
SIDES = ("S", "E", "N", "W")

#: LEF classes, by what a port direction needs. First match wins; the fallback
#: is recorded per port when it is taken.
CLASS_PREFERENCE: Dict[str, Tuple[str, ...]] = {
    "input": ("PAD INPUT", "PAD INOUT"),
    "output": ("PAD OUTPUT", "PAD INOUT"),
    "inout": ("PAD INOUT",),
}

#: The sides whose pad row runs horizontally, and the ones where it runs
#: vertically. This is geometry, not a convention: it is the same north/south
#: vs east/west split `_pad_ring.nearest_side` already uses.
HORIZONTAL_SIDES = ("N", "S")
VERTICAL_SIDES = ("E", "W")

#: The quarter-turn between a horizontal pad row and a vertical one, used only
#: when the IO library declares no rotation of its own.
GEOMETRIC_VERTICAL_QUARTERS = 1


class Refusal(Exception):
    def __init__(self, rule: str, message: str,
                 evidence: Optional[Dict[str, object]] = None) -> None:
        super().__init__(message)
        self.rule = rule
        self.message = message
        self.evidence = evidence or {}


class Unavailable(Exception):
    def __init__(self, rule: str, message: str) -> None:
        super().__init__(message)
        self.rule = rule
        self.message = message


def _effective_pad_edge_spacing(
        project: Path, decls: "PR.PdkDeclarations") -> Tuple[float, str]:
    """Resolve the value geometry shares with ``pad_assignment_gen``.

    The assignment author owns source precedence.  For this variable a slot
    cannot speak, so its ``compose`` contract reduces to project declaration
    over the selected IO library.  Keep the library value in the caller's raw
    PDK record; this returns only the effective numeric value and provenance.
    """
    declaration, unreadable = PAG.read_declaration(project)
    if unreadable:
        raise Refusal(
            "PAD_EDGE_SPACING_SOURCE_UNREADABLE",
            "the tape-out declaration could not be read, so its higher-"
            f"precedence pad-edge spacing is unknown: {unreadable}")

    if declaration is not None:
        answers = declaration.get("answers")
        if not isinstance(answers, dict):
            raise Refusal(
                "PAD_EDGE_SPACING_SOURCE_UNREADABLE",
                "the tape-out declaration's `answers` is not a mapping, so "
                "its higher-precedence pad-edge spacing is unknown")
        invalid = [
            finding for finding in PAG.TD.validate(declaration)
            if finding.get("key") == "pad_edge_spacing_um"
        ]
        if invalid:
            raise Refusal("PAD_EDGE_SPACING_INVALID",
                          str(invalid[0].get("message")))

    pdk_raw = decls.values.get("PAD_EDGE_SPACING")
    library_value = {}
    if pdk_raw is not None and pdk_raw != "":
        library_value["PAD_EDGE_SPACING"] = {
            "value": pdk_raw,
            "source": ("pdk io library "
                       f"{decls.sources.get('PAD_EDGE_SPACING', '?')}"),
        }
    config, provenance, _answered, _owed = PAG.compose(
        {}, declaration, library_value)
    raw = config.get("PAD_EDGE_SPACING", 0.0)
    source = provenance.get(
        "PAD_EDGE_SPACING",
        "selected IO library declares no PAD_EDGE_SPACING; upstream default 0")
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise Refusal(
            "PAD_EDGE_SPACING_INVALID",
            f"effective PAD_EDGE_SPACING from {source} must be a finite "
            f"non-negative number, got {raw!r}") from exc
    if not math.isfinite(value) or value < 0:
        raise Refusal(
            "PAD_EDGE_SPACING_INVALID",
            f"effective PAD_EDGE_SPACING from {source} must be a finite "
            f"non-negative number, got {raw!r}")
    return value, source


def instance_name(port: str) -> str:
    """A netlist-legal instance name for the pad that brings `port` out.

    One rule, applied to every port: bus subscripts become underscores. It has
    to be a pure function of the port name, because the SIGNAL_MAP this
    producer writes and the COMPONENTS the DEF later carries are compared by
    string.
    """
    return "u_pad_" + re.sub(r"[^A-Za-z0-9_]", "_", port).strip("_")


def _read_top_ports(project: Path) -> List[Dict[str, object]]:
    spec = project / "phase1" / "generated_docs" / "L9_INTEGRATION_SPEC.json"
    if not spec.is_file():
        raise Unavailable("NO_INTEGRATION_SPEC",
                          f"{spec.relative_to(project)} is absent, so the "
                          "top-level port list and its directions are not "
                          "readable")
    try:
        doc = json.loads(spec.read_text(errors="replace"))
    except (OSError, ValueError) as exc:
        raise Unavailable("INTEGRATION_SPEC_UNREADABLE", str(exc))
    from _staged_top_module import refresh_selected_interface
    try:
        doc = refresh_selected_interface(project, spec, doc)
    except ValueError as exc:
        raise Refusal("SELECTED_INTERFACE_BINDING_REFUSED", str(exc))
    ports = doc.get("top_ports") or doc.get("ports") or []
    if not isinstance(ports, list) or not ports:
        raise Unavailable("NO_TOP_PORTS",
                          "the integration spec declares no top_ports")
    return [p for p in ports if isinstance(p, dict)]


def _chip_top_input_netlist(project: Path, core: str, *,
                            refusal_rule: str = "DFT_CONTROL_UNCONNECTED"
                            ) -> Tuple[Path, str, bool]:
    from phase3_one_shot_runner import pnr_input_netlist
    from _path_layout import synth_dir
    from lec_run import netlist_top_ports

    selected = pnr_input_netlist(project, core)
    if selected[2]:
        return selected
    meta_path = project / "reports/phase2/dft/scan_chain.json"
    try:
        meta = json.loads(meta_path.read_text())
    except FileNotFoundError:
        return selected
    except (OSError, ValueError) as exc:
        detail = LPP.pathless_os_error(exc) if isinstance(exc, OSError) else str(exc)
        raise Refusal(refusal_rule, f"scan metadata is unreadable: {detail}") from exc
    if not isinstance(meta, dict):
        raise Refusal(refusal_rule, "scan metadata must be an object")
    if meta.get("published") is not True:
        return selected
    if (meta.get("chain_length_matches_flop_count") is not True
            or meta.get("authorized_by_l20_contract") is not True):
        raise Refusal(refusal_rule, "published scan interface lacks measured L20 authorization")
    dft_ports = meta.get("dft_ports")
    if (not isinstance(dft_ports, list) or not dft_ports
            or any(not isinstance(name, str) or not name for name in dft_ports)):
        raise Refusal(refusal_rule, "published scan interface has no valid dft_ports")
    netlist = synth_dir(project) / "post_dft_netlist.v"
    try:
        actual = {name for _, _, name in netlist_top_ports(netlist.read_text(), core)}
    except (OSError, ValueError) as exc:
        detail = LPP.pathless_os_error(exc) if isinstance(exc, OSError) else str(exc)
        raise Refusal(refusal_rule, "published scan netlist is unreadable: "
                      + detail) from exc
    missing = sorted(set(dft_ports) - actual)
    if missing:
        raise Refusal(refusal_rule,
                      f"published scan netlist does not carry declared DFT ports: {missing}")
    return (netlist, "published post-DFT interface for chip-top test access only; "
            "routing selection remains: " + selected[1], True)


def _implemented_core_ports(project: Path
                            ) -> Optional[Tuple[Path, List[Dict[str, object]]]]:
    """(selected netlist, its core's ports as {name, direction, width}), or
    None when the netlist cannot be read or declares no port. `width` is None
    when the range is not a literal."""
    try:
        from lec_run import netlist_top_ports
        spec = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
        core = str(json.loads(spec.read_text()).get("top_module") or "core")
        netlist, _note, _scan = _chip_top_input_netlist(project, core)
        header = netlist_top_ports(netlist.read_text(), core)
    except Exception:  # noqa: BLE001 — unreadable: the caller decides
        return None
    out: List[Dict[str, object]] = []
    for direction, rng, name in header:
        m = re.fullmatch(r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]", rng.strip())
        width = (abs(int(m.group(1)) - int(m.group(2))) + 1 if m
                 else (1 if not rng.strip() else None))
        out.append({"name": name, "direction": direction, "width": width})
    return (netlist, out) if out else None


def _drop_unimplemented_optional_ports(
        project: Path, ports: Sequence[Dict[str, object]]
) -> Tuple[List[Dict[str, object]], List[Dict[str, object]]]:
    """An OPTIONAL L9 port the implemented core does not carry gets no pad.

    L9 records `optional: true` when the input marks a port optional
    (`(optional) i_gpio` in the interface table). Whether the design built it
    is the IMPLEMENTED core's answer, not the document's. MEASURED on
    subservient x gf180mcuD r34 (a DIE): the wrapper gave `i_gpio` a pad and
    wired `.i_gpio(...)` into a core whose synthesised netlist has no such
    port, and routing refused with PADRING_CORE_PORT_CONNECTION_MISMATCH
    unknown=['i_gpio'].

    Only `optional is True` ports that are ABSENT from the selected netlist are
    dropped, and each is recorded. A required port that is absent stays, so
    the runner's connection check still refuses it; when the netlist cannot be
    read nothing is dropped, for the same reason.

    L9's OWN RECONCILIATION LABEL COUNTS THE SAME WAY (D2). L9 top_ports is
    the document's ports UNION the staged top's, and it labels the doc-only
    ones `declared_by_staged_top: false` rather than deleting them. MEASURED
    on subservient x gf180mcuD (v1.25.64): the L3 illustrative
    `o_sram_data`/`o_sram_addr`/... kept their group sides while the core's
    real `o_sram_wdata`/`o_sram_waddr`/... got none, and 15.5ic refused
    PORT_WITHOUT_A_SIDE. An entry L9 itself says the staged top does not
    declare, and which the netlist does not carry either, is a document port
    the implemented core does not have: it is dropped and recorded, carrying
    `declared_by_staged_top: false` where an optional one carries
    `optional: true`. An UNLABELLED absent port still stays.
    """
    selected = _implemented_core_ports(project)
    if not selected:
        return list(ports), []
    netlist, implemented_ports = selected
    implemented = {p["name"] for p in implemented_ports}
    kept, dropped = [], []
    for p in ports:
        absent = str(p.get("name")) not in implemented
        if absent and p.get("optional") is True:
            dropped.append({"name": p.get("name"), "optional": True,
                            "evidence": p.get("evidence"),
                            "netlist": LPP.project_relative(netlist, project)})
        elif absent and p.get("declared_by_staged_top") is False:
            dropped.append({"name": p.get("name"),
                            "declared_by_staged_top": False,
                            "evidence": p.get("evidence"),
                            "netlist": LPP.project_relative(netlist, project)})
        else:
            kept.append(p)
    return kept, dropped


def _check_scan_interface(project: Path,
                          ports: Sequence[Dict[str, object]], *,
                          test_access=None) -> Dict[str, object]:
    from lec_run import netlist_top_ports, scan_mode_from_meta

    spec = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    core = str(json.loads(spec.read_text()).get("top_module") or "core")
    refusal_rule = "DFT_TEST_ACCESS_INVALID" if test_access is not None else "DFT_CONTROL_UNCONNECTED"
    netlist, note, is_scan = _chip_top_input_netlist(
        project, core, refusal_rule=refusal_rule)
    if not is_scan:
        return {"selected_scan_netlist": False, "selection": note}
    meta_path = project / "reports/phase2/dft/scan_chain.json"
    meta = json.loads(meta_path.read_text())
    try:
        mode = scan_mode_from_meta(meta)
    except (ValueError, TypeError) as exc:
        raise Refusal(refusal_rule, f"scan functional-mode metadata is invalid: {exc}") from exc
    actual = {name: direction for direction, _, name in
              netlist_top_ports(netlist.read_text(), core)}
    declared = {str(p.get("name")): str(p.get("direction") or p.get("mode") or "")
                for p in ports}
    controls = sorted((mode or {}).get("tieoff", {}))
    missing = [name for name in controls
               if actual.get(name) != "input" or declared.get(name) != "input"]
    evidence = {"selected_scan_netlist": True, "selection": note,
                "scan_chain_qualification": "NOT_MEASURED",
                "netlist": LPP.project_relative(netlist, project),
                "netlist_sha256": _sha256(netlist),
                "scan_metadata": LPP.project_relative(meta_path, project),
                "scan_metadata_sha256": _sha256(meta_path),
                "integration_spec": LPP.project_relative(spec, project),
                "integration_spec_sha256": _sha256(spec),
                "functional_mode": mode, "unconnected_controls": missing,
                "unconnected_scan_outputs": [name for name in
                    [str((mode or {}).get("scan_out_port") or "")]
                    if name and declared.get(name) != "output"],
                "physical_tieoff_authorized": False}
    if test_access is None or mode is None or missing or evidence["unconnected_scan_outputs"]:
        raise Refusal(
            "DFT_CONTROL_UNCONNECTED",
            "selected post-DFT core requires an approved config/dft_test_access.json "
            "and chip-top connections for "
            f"scan controls {missing} / outputs {evidence['unconnected_scan_outputs']}; "
            "functional-mode proof tie-offs are not "
            "physical interface authority. Declare test access in the approved "
            "integration/pad plan before emitting a wrapper; no pads, pin mux "
            "or permanent tie-off were invented.", {"scan_interface": evidence})
    return evidence





def _declared_test_access(project: Path, ports: Sequence[Dict[str, object]]):
    """Extend the physical interface only through an explicit, source-bound plan.

    config/dft_test_access.json is an integration choice, never a rewrite of L9.
    The supported mapping is a dedicated pad per scalar scan port, preserving
    the core's names and polarities. No implicit mux, constant or protocol is
    synthesized. Absence keeps the existing DFT_CONTROL_UNCONNECTED refusal.
    All pad masters and connections still come from the usual LEF/Liberty path.
    """
    path = project / "config/dft_test_access.json"
    if not path.exists():
        return [], {}, None
    from lec_run import netlist_top_ports, scan_mode_from_meta

    def refuse(message):
        raise Refusal("DFT_TEST_ACCESS_INVALID", message)

    try:
        plan = json.loads(path.read_text())
    except OSError as exc:
        refuse(f"cannot read {LPP.project_relative(path, project)}: "
               f"{LPP.pathless_os_error(exc)}")
    except ValueError as exc:
        refuse(f"cannot read {LPP.project_relative(path, project)}: {exc}")
    if not isinstance(plan, dict) or plan.get("schema") != "vibeic.dft-test-access.v1":
        refuse("test access needs schema vibeic.dft-test-access.v1")
    if plan.get("mapping") != "dedicated_pads" or not plan.get("authority"):
        refuse("test access needs an explicit authority and dedicated_pads mapping")
    spec = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    core = str(json.loads(spec.read_text()).get("top_module") or "core")
    netlist, note, is_scan = _chip_top_input_netlist(
        project, core, refusal_rule="DFT_TEST_ACCESS_INVALID")
    meta_path = project / "reports/phase2/dft/scan_chain.json"
    if not is_scan:
        refuse("a test-access plan requires the selected published scan netlist")
    try:
        mode = scan_mode_from_meta(json.loads(meta_path.read_text()))
    except (OSError, ValueError, TypeError) as exc:
        refuse(f"scan functional-mode metadata is invalid: {exc}")
    if not mode or any(v not in (0, 1) for v in mode["tieoff"].values()):
        refuse("scan metadata needs binary functional control levels")
    if plan.get("functional_mode") != mode["tieoff"]:
        refuse("declared external functional-mode levels disagree with scan metadata")
    actual = {n: (d, rng.strip()) for d, rng, n in
              netlist_top_ports(netlist.read_text(), core)}
    functional = {str(p.get("name")) for p in ports}
    expected = dict.fromkeys(mode["tieoff"], "input")
    sout = mode["scan_out_port"]
    if not sout or sout in expected:
        refuse("scan output is absent or conflicts with a control")
    expected[sout] = "output"
    if functional & expected.keys():
        refuse("dedicated test access cannot replace an existing functional port")
    if set(actual) != functional | expected.keys():
        refuse("selected netlist ports disagree with the functional and scan interfaces")
    for name, direction in expected.items():
        if actual.get(name) != (direction, ""):
            refuse(f"scan port {name!r} must be an actual scalar {direction}")
    rows = plan.get("ports")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        refuse("test access ports must be explicit per-port records")
    names = [r.get("name") for r in rows]
    if any(not isinstance(n, str) or not re.fullmatch(r"[A-Za-z_]\w*", n) for n in names):
        refuse("test-access port names must be simple Verilog identifiers")
    if len(names) != len(set(names)) or set(names) != set(expected):
        refuse("test-access plan must map every scan port exactly once")
    additions, sides = [], {s: [] for s in SIDES}
    for row in rows:
        name, side = row["name"], row.get("side")
        if side not in SIDES or row.get("direction") != expected[name]:
            refuse(f"invalid direction or side for scan port {name!r}")
        additions.append({"name": name, "direction": expected[name], "width": 1})
        sides[side].append(name)
    record = {"declaration": LPP.project_relative(path, project),
              "declaration_sha256": _sha256(path),
              "authority": plan["authority"], "mapping": plan["mapping"],
              "netlist_sha256": _sha256(netlist),
              "scan_metadata_sha256": _sha256(meta_path),
              "ports": rows, "functional_mode": mode["tieoff"],
              "functional_mode_source": "external tester or board drives these levels",
              "permanent_control_tieoffs": False, "selection": note}
    return additions, sides, record


#: MOVED TO `_l_doc_pad_placement` (R-0915-101), for the reason the PDK
#: terminal reader below was moved to `_pad_ring`: BOTH consumers need the
#: same answer out of the same document. This one derives the ring at step
#: 15.5ic; `slot_pad_budget_check` budgets a DIE against that same ring at
#: step 2. Two readers of one pad-placement section is one reader too many --
#: they would drift, and the pad they disagreed about would be the pad the
#: budget did not refuse. Re-exported under their old private names so every
#: existing caller and test in this module is unchanged.
_GROUP_CARRIER_WORDS = LPP.GROUP_CARRIER_WORDS
_GROUP_ATOM_ALIASES = LPP.GROUP_ATOM_ALIASES
_group_atoms = LPP.group_atoms
_bit_names = LPP.bit_names
_resolve_declared_pad_groups = LPP.resolve_declared_pad_groups


#: The PDK's own `PAD_PLACE_IO_TERMINALS` reader now lives in `_pad_ring`,
#: because BOTH producers need the same answer from it: this one wires the
#: port to the pad's terminal, and `pad_ring_gen` places the die's BTerm ON
#: that terminal. Two readers of one PDK variable is one reader too many —
#: they would drift, and the pin they disagreed about would be the pin the
#: router could not reach. Re-exported under its old name so every existing
#: caller and test is unchanged.
io_terminals = PR.io_terminals


def library_prefix(decls: "PR.PdkDeclarations") -> Optional[str]:
    """The IO library the PDK itself names, as the prefix its masters share.

    A PDK tree ships more than one IO library in one directory: gf180mcuD's
    `libs.ref/gf180mcu_fd_io/lef/` carries a `gf180mcu_ef_io__bi_t` alongside
    the `gf180mcu_fd_io__*` masters, and the two are DIFFERENT libraries with
    the same footprint. MEASURED: selecting on (width, name) alone picked the
    `ef` master for the one output port and the `fd` masters for the other 35,
    which is a ring built from two libraries and nobody asked for either.

    So the prefix is taken from a master the PDK's own config NAMES -- the
    corner cell -- and read as everything before the `__` separator the
    libraries use. Derived from the declaration, not a literal: a PDK that
    names no corner master yields None and selection stays as it was.
    """
    corner = decls.values.get("PAD_CORNER")
    if not isinstance(corner, str) or "__" not in corner:
        return None
    return corner.split("__", 1)[0] + "__"


def _select_master(direction: str,
                   classes: Dict[str, str],
                   sizes: Dict[str, Tuple[float, float]],
                   prefix: Optional[str] = None,
                   terminals: Optional[Dict[str, str]] = None,
                   declines: Optional[List[str]] = None
                   ) -> Tuple[str, str, bool]:
    """(master, the LEF class it was chosen for, whether it is a fallback).

    `declines` collects, BY NAME, every narrowing this selection wanted and
    could not have. MEASURED on live main 7903c1972305 (2026-09-03):
    `silent_decline_audit programs --ratchet` took the shipped residual from
    15 to 16 on `io_pad_chip_top_gen.py:263  library_prefix() -> prefix: no
    else branch — the refusal is silent`. The caller already records
    `io_library_prefix_basis` when the PDK names no corner master, but the
    SELECTION itself then silently searched every library on the machine and
    the port record said nothing about it. A pad master chosen out of an
    unscoped pool is a different artefact from one chosen out of the design's
    own IO library, and the difference belongs on the record that names the
    master, not only in a field a reader has to correlate.
    """
    # The sink is a plain list and the branches append to it INLINE rather
    # than through a helper: `silent_decline_audit` reads the branch body, and
    # a disclosure hidden one call deep reads to it — correctly — as a branch
    # that says nothing. MEASURED: routing these through a `_declined()`
    # helper moved the finding from "no else branch" to "else branch present
    # but discloses nothing", which is the same silence with an else on it.
    if declines is None:
        declines = []
    wanted = CLASS_PREFERENCE.get(direction)
    if wanted is None:
        raise Refusal("PORT_DIRECTION_UNKNOWN",
                      f"port direction {direction!r} is not one of "
                      f"{sorted(CLASS_PREFERENCE)}")
    pool = classes
    if prefix:
        scoped = {m: c for m, c in classes.items() if m.startswith(prefix)}
        if scoped:
            pool = scoped
        else:
            declines.append(
                f"library scoping declined: no master under the declared IO "
                f"library prefix {prefix!r}; the pool is every master read, "
                f"unscoped")
    else:
        declines.append(
            "library scoping declined: the PDK declares no IO library prefix, "
            "so the pool is every master read, unscoped")
    if terminals:
        # ONLY MASTERS THE PDK SAYS BRING A SIGNAL OUT. `PAD_PLACE_IO_TERMINALS`
        # is the library's own list of pad masters and the pin each one
        # presents; a master absent from it is not a signal pad.
        listed = {m: c for m, c in pool.items() if m in terminals}
        if listed:
            pool = listed
        # AND, WHERE THE LIBRARY MAKES THE DISTINCTION, ONLY THE DIGITAL ONES.
        # A library's INPUT-class masters are digital by construction, so the
        # terminal THEY present is that library's digital signal terminal.
        # MEASURED on gf180mcuD: in_c and in_s (CLASS PAD INPUT) present
        # `PAD`, and `asig_5p0` -- also CLASS PAD INOUT, also 75 um wide, and
        # alphabetically first -- presents `ASIG5V`. Without this the design's
        # one output port was given an ANALOG pad, silently, because class and
        # width could not tell them apart.
        #
        # A library with no INPUT-class master makes no such distinction, and
        # then this filter does nothing: sky130's IO LEFs carry 0 PAD INPUT
        # and exactly 1 listed PAD INOUT, so the list above has already
        # decided. An earlier attempt used the MODAL terminal instead and was
        # measured picking sky130's five analog entries over its one gpio.
        digital = {t for m, t in terminals.items()
                   if classes.get(m) == "PAD INPUT"}
        if digital:
            narrowed = {m: c for m, c in pool.items()
                        if terminals.get(m) in digital}
            if narrowed:
                pool = narrowed
    for rank, cls in enumerate(wanted):
        cands = sorted((m for m, c in pool.items() if c == cls),
                       key=lambda m: (sizes.get(m, (float('inf'), 0.0))[0], m))
        if cands:
            return cands[0], cls, rank > 0
    raise Refusal("NO_PAD_MASTER_FOR_DIRECTION",
                  f"the IO cell library ships no master of class "
                  f"{' or '.join(wanted)}, so a {direction} port cannot be "
                  "brought out")


def declared_rotations(configs: Sequence[Path], context: Optional[dict] = None) -> Dict[str, Tuple[str, str]]:
    """`{var: (value, "<file>:<line>")}` for the three PAD_ROTATION_* vars.

    READ HERE AND NOT FROM `PdkDeclarations`, on that class's own grounds:
    `_pad_ring.PDK_DECLARED_VARS` deliberately excludes the rotations, because
    that tuple answers "what may the RING STEP adopt into a config somebody
    else wrote". This producer is asking the other question -- what does the
    library declare -- which `pad_assignment_gen.PDK_DELEGATED_VARS` already
    treats as delegable. Native Tcl supplies the evaluated value and its source line.

    sky130's `sky130_ef_io/config.tcl` declares all three; gf180mcuD's
    `gf180mcu_fd_io/config.tcl` declares none. Both measured.
    """
    want = ("PAD_ROTATION_HORIZONTAL", "PAD_ROTATION_VERTICAL",
            "PAD_ROTATION_CORNER")
    out: Dict[str, Tuple[str, str]] = {}
    for cfg in configs:
        try:
            declarations = PR.pad_config(cfg, context)
        except OSError:
            continue
        for var, (value, line) in declarations["values"].items():
            if var in want and var not in out:
                out[var] = (value, f"{declarations['sources'][var]}:{line}")
    return out


def _rotations(configs: Sequence[Path], context: Optional[dict] = None) -> Tuple[Dict[str, str], Dict[str, str]]:
    """(the three rotations, the basis of each)."""
    out: Dict[str, str] = {}
    basis: Dict[str, str] = {}
    found = declared_rotations(configs, context)
    names = {"horizontal": "PAD_ROTATION_HORIZONTAL",
             "vertical": "PAD_ROTATION_VERTICAL",
             "corner": "PAD_ROTATION_CORNER"}
    for key, var in names.items():
        rec = found.get(var)
        if rec is not None and PR.normalise_orient(rec[0]) is not None:
            out[key] = rec[0]
            basis[key] = f"pdk_declaration {rec[1]}"
    if len(out) == 3:
        return out, basis
    # THE LIBRARY DID NOT DECLARE THEM — take librelane's own default for all
    # three, and say why it is not a quarter-turn derivation.
    #
    # AN EARLIER VERSION OF THIS FUNCTION DERIVED THE VERTICAL SIDES BY
    # ROTATING THE HORIZONTAL ONE, and it was wrong: the ring builder does not
    # read a per-side rotation out of this answer at all. `_pad_ring.
    # SIDE_ORIENT` holds what the placer ACTUALLY orients each side to —
    # S=N, N=FS, W=FW, E=W in DEF spelling — measured against OpenROAD across
    # three builds and re-derived by `test_the_shipped_orientations_are_what_
    # the_placer_produces`. The three PAD_ROTATION_* values are the REFERENCE
    # the placer starts from, and `_pad_ring` records that the step "has
    # measured it cannot honour a non-default one".
    #
    # So deriving a turn here would have written a value the consumer cannot
    # act on, dressed as an answer. The geometry per side is the ring
    # builder's, it is already measured, and this producer must not
    # re-derive it.
    for key in ("horizontal", "vertical", "corner"):
        out.setdefault(key, PR.ROTATION_DEFAULT)
        basis.setdefault(key, (
            "librelane_default: the IO cell library declares no "
            f"PAD_ROTATION_{key.upper()}, and the per-side orientation is not "
            "this answer's to give — the ring builder derives it from its own "
            "measured _pad_ring.SIDE_ORIENT, which is defined at this default"))
    return out, basis


#: The design's own statement about a pad's AUXILIARY pins, if it makes one.
#: BY PIN AND LEVEL, deliberately. A document saying "pull-up" names an
#: intention; mapping that word onto a pin requires a library statement that
#: the pin is a pull-up enable, and the Liberty of the library in this image
#: gives its `PU` no function at all. So a design that wants a pull states the
#: PIN, which is a fact this program can carry, and one that states a word
#: this program cannot map gets a refusal instead of a guess.
_AUX_SECTION_RE = re.compile(
    r"(?ims)^#{1,6}[^\n]*pad[^\n]*auxiliary[^\n]*$(?P<body>.*?)(?=^#{1,6}\s|\Z)")
_AUX_PIN_REF = r"[A-Za-z_]\w*(?:\[\d+\])?"
_AUX_ENTRY_RE = re.compile(
    r"(?m)^\s*[-*|]?\s*(?P<port>[A-Za-z_][\w$]*(?:\[\d+\])?)\s*[:|]\s*"
    rf"(?P<pins>(?:{_AUX_PIN_REF}\s*=\s*[01](?!\d)\s*,?\s*)+)")


def declared_aux_levels(sources: Sequence[Path]
                        ) -> Dict[str, Dict[str, int]]:
    """`{port: {pin: level}}` the DESIGN declares for its pads' aux pins."""
    out: Dict[str, Dict[str, int]] = {}
    for src in sources:
        try:
            text = src.read_text(errors="replace")
        except OSError:
            continue
        for sec in _AUX_SECTION_RE.finditer(text):
            for e in _AUX_ENTRY_RE.finditer(sec.group("body")):
                levels = dict(
                    (m.group(1), int(m.group(2))) for m in
                    re.finditer(rf"({_AUX_PIN_REF})\s*=\s*([01])(?!\d)",
                                e.group("pins")))
                if levels:
                    out.setdefault(e.group("port"), {}).update(levels)
    return out


def merge_liberty_pad_cells(paths: Sequence[Path]
                            ) -> Tuple[Dict[str, Dict[str, Dict[str, object]]],
                                       Dict[str, str]]:
    """One role table from every corner Liberty, and the masters they disagree on.

    A pin's DIRECTION, FUNCTION, THREE_STATE and IS_PAD are properties of the
    cell, not of the corner, so every corner file must say the same thing.
    Reading one file and ignoring the rest would hide a library that does not
    — so all are read and a master whose role fields differ between corners is
    REFUSED by name rather than resolved by file order.
    """
    from libparse import LibertyParser

    fields = ("direction", "function", "three_state", "is_pad",
              "input_signal_level", "related_power_pin")
    seen: Dict[str, Dict[str, Dict[str, set]]] = {}
    for path in paths:
        try:
            with path.open(encoding="utf8", errors="replace") as stream:
                library = LibertyParser(stream).ast
        except OSError:
            continue
        except RuntimeError as exc:
            raise Refusal("IO_TIMING_MODEL_UNREADABLE",
                          f"cannot read selected Liberty {path}: {exc}") from exc
        for cell in ([library] if library.id == "cell" else library.children):
            if cell.id != "cell":
                continue
            pending = list(cell.children)
            while pending:
                pin = pending.pop(0)
                if pin.id in ("bus", "bundle"):
                    pending[0:0] = pin.children
                if pin.id != "pin":
                    continue
                attributes = {attribute.id: attribute.value.strip().strip('"')
                              for attribute in pin.children if attribute.id in fields}
                for name in pin.args:
                    for key in fields:
                        (seen.setdefault(cell.args[0].strip('"'), {})
                         .setdefault(name.strip('"'), {})
                         .setdefault(key, set()).add(attributes.get(key)))
    table: Dict[str, Dict[str, Dict[str, object]]] = {}
    conflicts: Dict[str, str] = {}
    for cell, pins in seen.items():
        bad = [f"{pin}.{key}={sorted(str(v) for v in values)}"
               for pin, keys in sorted(pins.items())
               for key, values in sorted(keys.items()) if len(values) > 1]
        if bad:
            conflicts[cell] = ("the corner Liberty views disagree about this "
                               "master's pin roles: " + "; ".join(bad[:4]))
            continue
        table[cell] = {pin: {k: next(iter(v)) for k, v in keys.items()}
                       for pin, keys in pins.items()}
    return table, conflicts


def _core_bit(port_bit: str) -> str:
    """`x[31]` -> `x__core[31]`, `clk` -> `clk__core`.

    One pad drives one BIT; the core takes the whole vector, so the internal
    net is declared once per PORT and indexed here exactly as the port was.
    """
    if port_bit.endswith("]") and "[" in port_bit:
        base, idx = port_bit[:-1].split("[", 1)
        return f"{_core_net(base)}[{idx}]"
    return _core_net(port_bit)


def _core_net(port: str) -> str:
    """The internal net a padded port's CORE side sits on.

    Named from the port, so a reader of the emitted module can see which pad
    it came through, and suffixed so it cannot collide with the port itself.
    """
    return f"{port}__core"


def _sha256(path: Path) -> Optional[str]:
    """Hash one readable authority file; unreadable remains explicit None."""
    try:
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _derive_supply_pad_pair(
        classes: Dict[str, str],
        sizes: Dict[str, Tuple[float, float]],
        pin_roles: Dict[str, Dict[str, Tuple[str, str]]],
        prefix: Optional[str], power_net: str, ground_net: str,
        macro_sources: Dict[str, List[Path]],
        ) -> Tuple[List[Dict[str, object]], Dict[str, object]]:
    """Derive one external POWER pad and one external GROUND pad.

    This is deliberately electrical, not name-based.  For a same-domain ring,
    the external POWER pad is the ``CLASS PAD POWER`` macro which exposes a
    POWER-use pin other than the core rail while omitting the core POWER pin;
    the ground pad is the symmetric case.  That missing core-side pin is what
    distinguishes the two ESD supply cells in libraries where both macros also
    carry the opposite rail.  All USE POWER pins bind to ``power_net`` and all
    USE GROUND pins bind to ``ground_net``.

    One cell per polarity is the minimum complete pair.  Current capacity is a
    separate sign-off measurement: no LEF syntax carries an ampere rating, so
    this helper records that it is not determined rather than fabricating one.
    """
    rails = {power_net, ground_net}
    uses = (("power", "POWER", power_net),
            ("ground", "GROUND", ground_net))
    pair: List[Dict[str, object]] = []
    declined: Dict[str, List[str]] = {"power": [], "ground": []}
    for kind, use, core_rail in uses:
        eligible: List[Tuple[float, str, str, Dict[str, str]]] = []
        for master, cls in sorted(classes.items()):
            if cls.upper() != "PAD POWER":
                continue
            if prefix and not master.startswith(prefix):
                declined[kind].append(
                    f"{master}: outside selected IO-library prefix {prefix}")
                continue
            roles = pin_roles.get(master, {})
            by_use = {pin: role_use for pin, (_direction, role_use)
                      in roles.items() if role_use in ("POWER", "GROUND")}
            same_use = sorted(pin for pin, role_use in by_use.items()
                              if role_use == use)
            external = [pin for pin in same_use if pin not in rails]
            opposite = "GROUND" if use == "POWER" else "POWER"
            if core_rail in by_use:
                declined[kind].append(
                    f"{master}: carries core {kind} rail {core_rail}; not the "
                    f"external {kind} bridge cell")
                continue
            if len(external) != 1:
                declined[kind].append(
                    f"{master}: expected one non-core {use} terminal, found "
                    f"{external}")
                continue
            if not any(role_use == opposite for role_use in by_use.values()):
                declined[kind].append(
                    f"{master}: no {opposite}-use pin for the ESD return")
                continue
            connections = {
                pin: power_net if role_use == "POWER" else ground_net
                for pin, role_use in sorted(by_use.items())
            }
            eligible.append((float(sizes.get(master, (float("inf"), 0.0))[0]),
                             master, external[0], connections))
        if not eligible:
            raise Refusal(
                "SUPPLY_PAD_PAIR_UNRESOLVED",
                f"the selected IO library proves no external {kind} bridge "
                f"cell for same-domain rails {power_net}/{ground_net}; "
                + "; ".join(declined[kind][:8]))
        _width, master, terminal, connections = sorted(eligible)[0]
        source_records = []
        for source in sorted(set(macro_sources.get(master, []))):
            source_records.append({"path": str(source),
                                   "sha256": _sha256(source)})
        pair.append({
            "kind": kind,
            "port": power_net if kind == "power" else ground_net,
            "master": master,
            "terminal": terminal,
            "supply_connections": connections,
            "chosen_for_class": "PAD POWER",
            "direction": "inout",
            "class_fallback": False,
            "selection_declines": declined[kind],
            "source_lefs": source_records,
            "is_supply_pad": True,
        })
    return pair, {
        "domain_topology": "single_domain",
        "power_net": power_net,
        "ground_net": ground_net,
        "minimum_pair_count": 1,
        "capacity_from_lef": "NOT_DETERMINED",
        "capacity_reason": (
            "LEF proves pin roles and geometry but carries no current rating; "
            "the final project must bind the installed-library revision to a "
            "public PDK current rating and measured worst-case current"),
        "selection_rule": (
            "one PAD POWER macro per polarity, scoped to the PDK-selected IO "
            "library; the external terminal is the sole same-USE pin outside "
            "the core rails on the macro which omits that core-side rail"),
    }


def _faces_core(rect: Tuple[float, float, float, float], side: str,
                placed_size: Tuple[float, float]) -> bool:
    """Does a placed pin rectangle reach the pad edge that faces the core?

    The same test pdngen's `PadDirectConnectionStraps::getPinsFacingCore`
    applies: a pad in the south row faces the core with its top edge, the
    north row with its bottom edge, the west column with its right edge and
    the east column with its left edge.
    """
    w, h = placed_size
    eps = 1e-6
    return {"S": rect[3] >= h - eps, "N": rect[1] <= eps,
            "W": rect[2] >= w - eps, "E": rect[0] <= eps}[side]


def _supply_pad_strap_reach(pair: Sequence[Dict[str, object]],
                            pin_ports: Dict[str, Dict[str, List[Tuple[str, Tuple[
                                float, float, float, float]]]]],
                            sizes: Dict[str, Tuple[float, float]],
                            connect_layers: Optional[Sequence[str]],
                            pad_rotations: Optional[Dict[str, str]] = None,
                            ) -> Dict[str, object]:
    """How far from the pad edge the PDN ring must lie for pdngen to strap
    each supply cell to it.

    pdngen (`add_pdn_ring -connect_to_pads`) connects a supply pad with one
    strap per core-facing pin of the net the pad supplies: from the pin's far
    end, across the pad edge, to the far edge of that net's ring. The strap is
    as wide as the pin. MEASURED (subservient x gf180mcuD, OpenROAD
    26Q3-3002): pdngen keeps such a strap only when it is LONGER THAN IT IS
    WIDE. It reads a strap's direction from its aspect ratio, so a shorter
    strap counts as running along the edge, the pad's own obstruction at its
    pad end is stretched over all of it, and it is cut away (vibeic/OpenROAD
    #33). The ground cell's pins are 1.0 um deep and 9.5-10.25 um wide; its
    straps were 8.82 um (west) and 8.9 um (north, a 2412 um die) long and the
    core's ground grid was left without a source (PSM-0069). With the ring
    8 um further out the same cell connected on every edge, and the power
    cell (4.655 um pins) connected on every edge either way. The routing
    direction of the pin's layer does not decide it.

    So a strap needs `pin depth + pad-edge-to-ring-far-edge > pin width`, and
    this returns, per cell and per edge, `reach_um = pin width - pin depth`:
    the distance the ring's far edge must lie beyond the pad edge. Only the
    pins on the net the cell supplies count (pdngen builds its straps per
    ITerm, so an opposite-polarity ESD pin never sources this net), and only
    on the declared pad-connect layers when they are given. `reach_um` is
    the largest over the pair; the runner reserves it in the core inset.
    Pin geometry and cell size come from the IO LEF; nothing is named.
    """
    layers = set(connect_layers or [])
    cells: Dict[str, Dict[str, object]] = {}
    worst: Optional[float] = None
    undetermined = []
    for entry in pair:
        master = str(entry["master"])
        net = entry.get("grid_net", entry.get("port"))
        size = sizes.get(master)
        pins = sorted(pin for pin, pin_net in dict(
            entry.get("supply_connections") or {}).items() if pin_net == net)
        ports = pin_ports.get(master) or {}
        if not size or not any(ports.get(pin) for pin in pins):
            cells[master] = {"verdict": "NOT_DETERMINED", "net": net,
                             "reason": "the IO LEF gives this cell no size or "
                                       "no pin geometry on the net it supplies"}
            undetermined.append(master)
            continue
        by_side: Dict[str, object] = {}
        for side in SIDES:
            orient = PR.SIDE_ORIENT[side]
            # Native row-axis rotations: vertical controls S/N, horizontal
            # controls W/E. Apply the PDK reference rotation before the
            # placer's measured per-side transform, just as make_io_sites does.
            axis = "vertical" if side in ("S", "N") else "horizontal"
            reference = PR.normalise_orient((pad_rotations or {}).get(axis, "R0"))
            rotated = PR.orient_rect((0.0, 0.0, size[0], size[1]), reference, size)
            rotated_size = (rotated[2] - rotated[0], rotated[3] - rotated[1])
            outline = PR.orient_rect(rotated, orient, rotated_size)
            placed_size = (outline[2] - outline[0], outline[3] - outline[1])
            straps = []
            for pin in pins:
                for layer, rect in ports.get(pin) or []:
                    if layers and layer not in layers:
                        continue
                    placed = PR.orient_rect(PR.orient_rect(rect, reference, size),
                                            orient, rotated_size)
                    if not _faces_core(placed, side, placed_size):
                        continue
                    across_x = side in ("E", "W")
                    width = (placed[3] - placed[1]) if across_x else (placed[2] - placed[0])
                    depth = (placed[2] - placed[0]) if across_x else (placed[3] - placed[1])
                    straps.append({"pin": pin, "layer": layer,
                                   "width_um": round(width, 6),
                                   "depth_um": round(depth, 6),
                                   "reach_um": round(width - depth, 6)})
            by_side[side] = {"straps": straps,
                             "reach_um": (max(s["reach_um"] for s in straps)
                                          if straps else None)}
        side_reach = [v["reach_um"] for v in by_side.values()
                      if v["reach_um"] is not None]
        if not side_reach:
            cells[master] = {"verdict": "NOT_DETERMINED", "net": net,
                             "reason": "no pin of the net this cell supplies "
                                       "reaches its core-facing edge on a "
                                       "pad-connect layer",
                             "sides": by_side}
            undetermined.append(master)
            continue
        cell_reach = max(side_reach)
        worst = cell_reach if worst is None else max(worst, cell_reach)
        cells[master] = {"verdict": "MEASURED", "net": net,
                         "reach_um": cell_reach, "sides": by_side}
    return {
        "verdict": "NOT_DETERMINED" if undetermined or worst is None else "MEASURED",
        "reach_um": None if undetermined else worst,
        "connect_layers": sorted(layers) if layers else None,
        "rule": ("pdngen keeps a pad strap only when it is longer than it is "
                 "wide: pin depth + (pad edge to the net's ring far edge) > "
                 "pin width. reach_um = pin width - pin depth, the distance "
                 "the ring's far edge must lie beyond the pad edge"),
        "reason": ("" if not undetermined else
                   f"no strap geometry for {sorted(undetermined)}; the core "
                   f"inset keeps the PDK's own clearance and the PDN run "
                   f"judges the connection"),
        "cells": cells,
    }


def _number_literal(value):
    if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", value.strip()):
        return None
    return float(value)


def core_rail_voltage(library, power_net: str
                      ) -> Tuple[Optional[float], str]:
    """The core power rail's voltage from the ACTIVE standard-cell Liberty:
    its `voltage_map` entry for `power_net`, else the library `nom_voltage`."""
    vmap = {node.args[0].strip('"'): value
            for node in library.children if node.id == "voltage_map" and len(node.args) == 2
            and (value := _number_literal(node.args[1])) is not None}
    if power_net in vmap:
        return vmap[power_net], f"voltage_map({power_net})"
    nominal = next((value for node in library.children if node.id == "nom_voltage"
                    and (value := _number_literal(node.value)) is not None), None)
    if nominal is not None:
        return nominal, "nom_voltage"
    return None, f"the Liberty maps no voltage for {power_net} and states no nom_voltage"


def netlist_bond_terminals(subckts, master: str,
                           roles: Dict[str, Tuple[str, str]],
                           ring_rails) -> Dict[str, str]:
    """`{port: fed ring rail}` for each POWER/GROUND port of `master` that is
    not itself a ring rail and that the PDK netlist joins, through one series
    resistor, to exactly one ring rail of the same LEF use."""
    proofs: Dict[str, str] = {}
    for port, (_d, use) in sorted(roles.items()):
        if port in ring_rails or use not in ("POWER", "GROUND"):
            continue
        fed, _how = PR.bond_fed_rails(subckts, master, port)
        fed = [f for f in fed if f in ring_rails and roles.get(f, (None, None))[1] == use]
        if len(fed) == 1:
            proofs[port] = fed[0]
    return proofs


def agreed_netlist_bond_terminals(views, master, roles, ring_rails):
    """Check every pad definition with its immediate PDK subcircuits."""
    def usable(view):
        ports, body = view
        if not ports or len(ports) != len({port.casefold() for port in ports}):
            return False
        resistors = [line for line in body if line[0][0].lower() == "r"]
        names = {line[0].casefold() for line in resistors}
        return len(names) == len(resistors) and all(
            len(line) >= 4 and not any(
                re.fullmatch(r"[+-]?(?:nan|inf(?:inity)?)", arg.rsplit("=", 1)[-1], re.I)
                for arg in line[3:])
            for line in resistors)

    possible_bonds = {port for port, (_, use) in roles.items()
                      if port not in ring_rails and use in ("POWER", "GROUND")}
    proofs = []
    for view in views.get(master.casefold(), []):
        if not usable(view):
            return {}
        _, body = view
        circuits = {master: view}
        for line in body:
            if line[0][0].lower() != "x":
                continue
            nodes = [token for token in line[1:] if "=" not in token]
            if not nodes:
                return {}
            child = nodes[-1]
            definitions = views.get(child.casefold(), [])
            if not definitions or child.casefold() == master.casefold():
                if possible_bonds.intersection(nodes[:-1]):
                    return {}
                continue
            child_ports, _ = definitions[0]
            if (len(child_ports) != len(nodes) - 1 or not usable(definitions[0])
                    or any(definition != definitions[0] for definition in definitions)):
                return {}
            circuits[child] = definitions[0]
        proofs.append(netlist_bond_terminals(circuits, master, roles, ring_rails))
    if proofs and all(proof == proofs[0] for proof in proofs):
        return proofs[0]
    return {}


def _derive_multi_rail_supply_pair(
        classes: Dict[str, str],
        sizes: Dict[str, Tuple[float, float]],
        pin_roles: Dict[str, Dict[str, Tuple[str, str]]],
        prefix: Optional[str], power_net: str, ground_net: str,
        macro_sources: Dict[str, List[Path]],
        terminals: Dict[str, str],
        lib_views,
        subckts: Dict[str, Tuple[List[str], List[List[str]]]],
        core_voltage: Optional[float],
        extra_supply_masters: Sequence[str] = (),
        library_cells: Optional[Dict[str, object]] = None,
        ring_fillers: Sequence[str] = (),
        bond_netlist_views: Optional[dict] = None,
        ) -> Tuple[List[Dict[str, object]], Dict[str, object]]:
    """The supply pair for an IO library whose supply cells carry SEVERAL
    ring rails, so no pin is "the one non-core terminal".

    Every fact is read from the PDK, never from a pin or cell name:
      * the BOND terminal: the PDK's own PAD_PLACE_IO_TERMINALS entry, else
        the Liberty pin or pg_pin marked `is_pad`;
      * the rail it FEEDS: the bond itself when it is a `pg_pin` (a ring rail
        bonded directly), else the cell port the PDK netlist joins to it
        through one series resistor;
      * the CORE power rail: a fed rail the Liberty characterises at the core
        voltage the active standard-cell Liberty states;
      * the CORE ground rail: the `related_ground_pin` the IO library pairs
        with that power rail.
    Candidates are the PDK-declared supply masters when the PDK declares any,
    else every PAD POWER master of the selected library. Zero or several
    bridges for a polarity REFUSE with the candidates named: nothing is picked
    by order. Ring rails other than the core pair stay ring rails.

    `library_cells`, when given, receives the same bond/fed-rail proof for
    every PAD POWER master of the selected library (`cells`) and the primary
    pool (`primary`), for the ring-track step (`_join_ring_tracks`).

    A supply cell with neither a declared terminal nor a Liberty view (no
    `is_pad`) gets its bond from the PDK netlist alone: the single cell port
    that is not a ring rail (not a pin of the `ring_fillers`) and that one
    series resistor joins to exactly one same-use ring rail, which is the fed
    rail. Zero or several such ports leave the cell unproved."""
    why: List[str] = []
    pool = sorted(m for m, cls in classes.items()
                  if cls.upper() == "PAD POWER"
                  and (not prefix or m.startswith(prefix)))
    declared = [m for m in pool if m in terminals]
    basis = ("the PDK's PAD_PLACE_IO_TERMINALS" if declared
             else "every PAD POWER master of the selected library")
    primary_pool = declared or pool
    unknown = sorted(set(extra_supply_masters) - set(pool))
    if unknown:
        raise Refusal("RING_SUPPLY_MASTER_UNPROVED",
                      f"implementation supply masters are not selected-library PAD POWER cells: {unknown}")
    pool = sorted(set(primary_pool) | set(extra_supply_masters))

    def views_of(master):
        return [(library, cell) for library in lib_views for cell in library.children
                if cell.id == "cell" and cell.args[0].strip('"') == master]

    def volts(master: str, rail: str) -> List[float]:
        out = set()
        for library, cell in views_of(master):
            pg = next((pin for pin in cell.children
                       if pin.id == "pg_pin" and rail in [name.strip('"') for name in pin.args]), None)
            name = next((attribute.value.strip('"') for attribute in pg.children
                         if attribute.id == "voltage_name"), rail) if pg is not None else rail
            out.update(value for node in library.children
                       if node.id == "voltage_map" and len(node.args) == 2
                       and node.args[0].strip('"') == name
                       and (value := _number_literal(node.args[1])) is not None)
        return sorted(out)

    library_pool = sorted(m for m, cls in classes.items()
                          if cls.upper() == "PAD POWER"
                          and (not prefix or m.startswith(prefix)))
    ring_rails = {pin for filler in ring_fillers
                  for pin, (_d, use) in pin_roles.get(filler, {}).items()
                  if use in ("POWER", "GROUND")}

    def prove(m: str, why: List[str]) -> Optional[Dict[str, object]]:
        roles = pin_roles.get(m, {})
        uses = {pin: u for pin, (_d, u) in roles.items()
                if u in ("POWER", "GROUND")}
        bond = terminals.get(m)
        if not bond:
            pads = sorted({name.strip('"') for _, cell in views_of(m)
                           for pin in cell.children if pin.id in ("pin", "pg_pin")
                           for name in pin.args
                           if any(attribute.id == "is_pad" and attribute.value.strip('"').lower() == "true"
                                  for attribute in pin.children)})
            if not pads and not views_of(m) and ring_rails:
                proofs = agreed_netlist_bond_terminals(
                    bond_netlist_views or {}, m, roles, ring_rails)
                if len(proofs) == 1:
                    (bond, rail), = proofs.items()
                    return {"bond": bond, "use": uses[bond], "fed": rail,
                            "how": "netlist series resistor; no Liberty view",
                            "uses": uses}
                why.append(f"{m}: no Liberty view; {len(proofs)} non-ring port(s) "
                           f"reach the same ring rail through a series resistor "
                           f"in every PDK netlist definition: {proofs}")
                return None
            if len(pads) != 1:
                why.append(f"{m}: bond terminal not determined (is_pad on "
                           f"{pads or 'no pin'})")
                return None
            bond = pads[0]
        use = uses.get(bond)
        if use is None:
            why.append(f"{m}: bond {bond} is not a POWER/GROUND pin in the LEF")
            return None
        is_pg = any(bond in [name.strip('"') for name in pin.args]
                    for _, cell in views_of(m) for pin in cell.children if pin.id == "pg_pin")
        if is_pg:
            fed, how = [bond], "the bond terminal is itself the ring rail (pg_pin)"
        else:
            fed, how = PR.bond_fed_rails(subckts, m, bond)
            fed = [f for f in fed if uses.get(f) == use]
        if len(fed) != 1:
            why.append(f"{m}: bond {bond} feeds {fed or 'no'} {use} rail "
                       f"({how})")
            return None
        return {"bond": bond, "use": use, "fed": fed[0], "how": how,
                "uses": uses}

    cells: Dict[str, Dict[str, object]] = {}
    for m in pool:
        proved = prove(m, why)
        if proved is not None:
            cells[m] = proved
    if library_cells is not None:
        library_cells["primary"] = list(primary_pool)
        library_cells["pool"] = list(library_pool)
        library_cells["cells"] = {}
        library_cells["declines"] = {}
        for m in library_pool:
            reasons: List[str] = []
            proved = cells.get(m) or prove(m, reasons)
            if proved is not None:
                library_cells["cells"][m] = proved
            else:
                library_cells["declines"][m] = "; ".join(reasons) or "bond/fed rail not proved"

    def refuse(kind: str, detail: str) -> Refusal:
        return Refusal(
            "SUPPLY_PAD_PAIR_UNRESOLVED",
            f"the selected IO library proves no external {kind} bridge cell "
            f"for rails {power_net}/{ground_net}: {detail}; candidates from "
            f"{basis}; " + "; ".join(why[:8]))

    if core_voltage is None:
        raise refuse("power", "the core rail's voltage is not stated by the "
                     "active standard-cell Liberty, so no fed rail can be "
                     "matched to it")
    power = sorted(m for m, c in cells.items() if m in primary_pool and c["use"] == "POWER"
                   and core_voltage in volts(m, str(c["fed"])))
    if len(power) != 1:
        raise refuse("power", f"{len(power)} candidate(s) feed a rail "
                     f"characterised at the core voltage {core_voltage:g} V: "
                     f"{power or [(m, c['fed'], volts(m, str(c['fed']))) for m, c in cells.items() if c['use'] == 'POWER']}")
    p_master = power[0]
    p_rail = str(cells[p_master]["fed"])
    grounds = set()
    for library in lib_views:
        for cell in library.children:
            if cell.id != "cell":
                continue
            pending = list(cell.children)
            while pending:
                pin = pending.pop(0)
                if pin.id in ("bus", "bundle"):
                    pending[0:0] = pin.children
                if pin.id != "pin":
                    continue
                attributes = {attribute.id: attribute.value.strip('"') for attribute in pin.children}
                if attributes.get("related_power_pin") == p_rail and attributes.get("related_ground_pin"):
                    grounds.add(attributes["related_ground_pin"])
    grounds = sorted(grounds)
    if len(grounds) != 1:
        raise refuse("ground", f"the IO library pairs power rail {p_rail} "
                     f"with {grounds or 'no'} ground rail(s)")
    g_rail = grounds[0]
    ground = sorted(m for m, c in cells.items()
                    if m in primary_pool and c["use"] == "GROUND" and c["fed"] == g_rail)
    if len(ground) != 1:
        raise refuse("ground", f"{len(ground)} candidate(s) feed the core "
                     f"ground rail {g_rail}: {ground}")
    pair: List[Dict[str, object]] = []
    unbound: Dict[str, List[str]] = {}
    for kind, master, net in (("power", p_master, power_net),
                              ("ground", ground[0], ground_net)):
        c = cells[master]
        connections = {str(c["bond"]): net, str(c["fed"]): net}
        uses = c["uses"]
        if uses.get(p_rail) == "POWER":
            connections[p_rail] = power_net
        if uses.get(g_rail) == "GROUND":
            connections[g_rail] = ground_net
        unbound[master] = sorted(p for p in uses if p not in connections)
        pair.append({
            "kind": kind,
            "port": net,
            "master": master,
            "terminal": c["bond"],
            "supply_connections": dict(sorted(connections.items())),
            "chosen_for_class": "PAD POWER",
            "direction": "inout",
            "class_fallback": False,
            "selection_declines": list(why),
            "source_lefs": [{"path": str(src), "sha256": _sha256(src)}
                            for src in sorted(set(macro_sources.get(master, [])))],
            "is_supply_pad": True,
            "derivation": {"bond": c["bond"], "fed_rail": c["fed"],
                           "fed_rail_basis": c["how"],
                           "fed_rail_volts": volts(master, str(c["fed"])),
                           "candidates_from": basis},
        })
    # A core bridge cell carries every ring rail, but only bonds the one its
    # own pad terminal feeds. Resolve the other rails against ALL PDK-declared
    # supply cells. A declared cell is a usable path only when its bond and
    # fed rail are proved by the Liberty/netlist above; it must also be put in
    # the wrapper below, since a catalogue cell alone is not a bond.
    needed = sorted({r for rails in unbound.values() for r in rails})
    auxiliary: List[Dict[str, object]] = []
    bond_paths: Dict[str, Dict[str, str]] = {}
    selected_uses: Dict[str, set] = {}
    for master in (p_master, ground[0]):
        for rail, (_direction, use) in pin_roles[master].items():
            if use in ("POWER", "GROUND"):
                selected_uses.setdefault(rail, set()).add(use)
    for rail in needed:
        if len(selected_uses.get(rail, set())) != 1:
            continue
        required_use = next(iter(selected_uses[rail]))
        candidates = sorted(m for m, c in cells.items()
                            if c["fed"] == rail and
                            c["use"] == required_use
                            and m not in (p_master, ground[0]))
        if len(candidates) != 1:
            continue
        master = candidates[0]
        c = cells[master]
        bond_paths[rail] = {"master": master, "bond": str(c["bond"]),
                            "basis": str(c["how"])}
        auxiliary.append({
            "kind": f"ring_{len(auxiliary)}", "port": rail,
            "master": master, "terminal": c["bond"],
            "supply_connections": {str(c["bond"]): rail, rail: rail},
            "chosen_for_class": "PAD POWER", "direction": "inout",
            "class_fallback": False, "selection_declines": list(why),
            "source_lefs": [{"path": str(src), "sha256": _sha256(src)}
                            for src in sorted(set(macro_sources.get(master, [])))],
            "is_supply_pad": True,
            "derivation": {"bond": c["bond"], "fed_rail": rail,
                           "fed_rail_basis": c["how"],
                           "candidates_from": (
                               "engineering implementation master; PDK Liberty is_pad and netlist"
                               if master in extra_supply_masters and master not in primary_pool else basis)},
        })
    return pair, {
        "domain_topology": "single_domain",
        "power_net": power_net,
        "ground_net": ground_net,
        "minimum_pair_count": 1,
        "capacity_from_lef": "NOT_DETERMINED",
        "capacity_reason": (
            "LEF proves pin roles and geometry but carries no current rating"),
        "core_rails_on_ring": {"power": p_rail, "ground": g_rail,
                               "core_voltage": core_voltage},
        "ring_rails_unbound": unbound,
        "ring_rails_without_bond": sorted(set(needed) - set(bond_paths)),
        "ring_rail_bond_paths": bond_paths,
        "core_supply_pads": pair,
        "supplemental_supply_pads": auxiliary,
        "selection_rule": (
            "multi-rail IO library: the bond terminal's fed rail at the core "
            "voltage (Liberty) is the power bridge; the ground rail the "
            "library pairs with it is the ground bridge; other ring rails are "
            "left to the ring"),
    }


def _complete_ring_supply_paths(pair, plan, classes, pin_roles, prefix,
                                macro_sources, lib_views, subckts,
                                connector_masters, verilog_models, verilog_defines, verilog_include_dirs):
    """Resolve proved passive paths for scheduled supply pads and connectors.

    Engineering choices name existing PDK masters, never rail aliases. The
    actual resistor/model connections and voltages come from the PDK. No
    supply is tied to another merely because both are POWER pins.
    """
    paths = plan["ring_rail_bond_paths"]
    core = plan["core_rails_on_ring"]
    roots = {core["power"]: pair[0], core["ground"]: pair[1]}
    scheduled = pair + list(plan["supplemental_supply_pads"])
    needed = {rail for rails in plan["ring_rails_unbound"].values() for rail in rails}

    def volts(rail):
        values = set()
        for library in lib_views:
            names = {next((attribute.value.strip('"') for attribute in pin.children
                           if attribute.id == "voltage_name"), rail)
                     for cell in library.children if cell.id == "cell"
                     for pin in cell.children if pin.id == "pg_pin"
                     and rail in [name.strip('"') for name in pin.args]}
            values.update(value for node in library.children
                          if node.id == "voltage_map" and len(node.args) == 2
                          and node.args[0].strip('"') in names
                          and (value := _number_literal(node.args[1])) is not None)
        return values

    for entry in scheduled:
        master, bond = str(entry["master"]), str(entry["terminal"])
        source_rail = str(entry["derivation"]["fed_rail"])
        roles = pin_roles[master]
        for rail, nodes in PR.bond_resistor_paths(subckts, master, bond).items():
            if (rail not in needed or rail in paths or len(nodes) < 3
                    or nodes[1] != source_rail
                    or roles.get(rail, (None, None))[1] != roles[source_rail][1]
                    or not volts(rail) or volts(rail) != volts(source_rail)):
                continue
            paths[rail] = {"master": master, "bond": bond,
                           "source_rail": source_rail, "resistor_path": nodes,
                           "basis": "same-polarity, same-voltage resistor path in the PDK supply-pad netlist"}

    bridges = {}
    for master in connector_masters:
        pairs = PR.rail_model_connections(verilog_models, master, defines=verilog_defines,
                                          include_dirs=verilog_include_dirs,
                                          options=("--no-synthesis-define", "--single-unit"))
        if pairs:
            bridges[master] = pairs
    connectors = []
    for master in connector_masters:
        pairs = bridges.get(master)
        roles = pin_roles.get(master, {})
        if (classes.get(master, "").upper() not in ("PAD AREAIO", "PAD SPACER")
                or (prefix and not master.startswith(prefix)) or not pairs):
            raise Refusal("RING_CONNECTOR_UNPROVED", f"no selected-library passive connector model and LEF for {master}")
        for a, b in pairs:
            if (a == b or roles.get(a, (None, None))[1] not in ("POWER", "GROUND")
                    or roles.get(a, (None, None))[1] != roles.get(b, (None, None))[1]
                    or not volts(a) or volts(a) != volts(b)):
                raise Refusal("RING_CONNECTOR_UNPROVED", f"connector {master} does not prove compatible supply rails {a}/{b}")
        connectors.append({
            "kind": f"connector_{len(connectors)}", "port": master,
            "master": master, "terminal": "", "direction": "inout",
            "is_ring_connector": True, "is_supply_pad": False,
            "class_fallback": False, "selection_declines": [],
            "rail_bridges": [list(p) for p in pairs],
            "supply_connections": {rail: rail for pair_ in pairs for rail in pair_},
            "chosen_for_class": classes[master],
            "source_lefs": [{"path": str(p), "sha256": _sha256(p)}
                            for p in sorted(set(macro_sources.get(master, [])))]})
    # Resolve only connectors reaching an already bonded rail; the PDK model
    # alone, without a reachable source and a scheduled instance, is not a bond.
    changed = True
    while changed:
        changed = False
        for entry in connectors:
            for a, b in entry["rail_bridges"]:
                for rail, source in ((a, b), (b, a)):
                    if rail not in needed or rail in paths or (source not in roots and source not in paths):
                        continue
                    if source in roots:
                        root = roots[source]
                        path = {"master": root["master"], "bond": root["terminal"], "source_rail": source}
                    else:
                        path = dict(paths[source])
                        path.setdefault("source_rail", source)
                    path.update({"connector_master": entry["master"], "via_rail": source,
                                 "basis": "declared PDK connector model joining a compatible, bond-reachable rail"})
                    paths[rail] = path
                    changed = True
    plan["ring_connectors"] = connectors
    plan["ring_rails_without_bond"] = sorted(needed - set(paths))


def _track_components(count: int, groups) -> List[List[int]]:
    """Connected components of ring tracks `0..count-1` under the joins `groups`."""
    parent = list(range(count))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for group in groups:
        members = [i for i in group if 0 <= i < count]
        for i in members[1:]:
            parent[find(i)] = find(members[0])
    out: Dict[int, List[int]] = {}
    for i in range(count):
        out.setdefault(find(i), []).append(i)
    return sorted(out.values())


def measure_ring_track_joins(gds_paths: Sequence[Path], layer_map_text: str,
                             tech_lef_text: str, filler: str,
                             filler_ports: Dict[str, List[Tuple[str, Tuple[float, float, float, float]]]],
                             sizes: Dict[str, Tuple[float, float]],
                             masters: Sequence[str], *,
                             filler_signal_pins: Sequence[str] = ()) -> Dict[str, object]:
    """Which ring tracks of each supply rail one PDK IO master joins in metal.

    A ring rail may be drawn as several parallel TRACKS that are one LEF pin
    (several PORTs) and one model pin, yet separate metal in the abutting ring
    cells. Tracks are the groups of the ring filler's LEF ports of a rail that
    its own GDS connects. A master joins tracks when probes at the filler
    port positions, at both abutment edges of the master, land on one metal
    net. Connectivity is the PDK's routing stack (tech LEF ROUTING/CUT order)
    on the GDS numbers of the PDK's KLayout LEF/DEF layer map; no device
    layers, so only metal joins count. KLayout is imported here, not at module
    import, so the planner stays importable without it."""
    from analog_native_route import layer_numbers, lef_stack  # noqa: PLC0415
    routing, cuts, _pitch = lef_stack(tech_lef_text)
    stack = (*routing, *cuts)
    if len(cuts) != len(routing) - 1 or len(set(stack)) != len(stack):
        raise Refusal("RING_TRACKS_UNMEASURED",
                      f"the technology LEF does not interleave its {len(routing)} routing "
                      f"and {len(cuts)} cut layers, so no metal stack can be built")
    try:
        numbers = layer_numbers(layer_map_text, unique_layers=stack)
    except ValueError as exc:
        raise Refusal("RING_TRACKS_UNMEASURED", f"invalid GDS layer map: {exc}") from exc
    mapped_stack = [numbers[layer] for layer in stack if layer in numbers]
    if len(set(mapped_stack)) != len(mapped_stack):
        raise Refusal("RING_TRACKS_UNMEASURED", "routing and cut layers share a GDS layer mapping")
    port_layers = {layer for ports in filler_ports.values() for layer, _ in ports}
    unmapped = sorted(port_layers - (set(routing) & numbers.keys()))
    if not port_layers or unmapped:
        raise Refusal("RING_TRACKS_UNMEASURED",
                      f"{filler} has no supply port stack or unmapped supply layers: {unmapped}")
    for rail, ports in filler_ports.items():
        if not ports or any(not all(math.isfinite(value) for value in rect) for _, rect in ports):
            raise Refusal("RING_TRACKS_UNMEASURED", f"{filler}.{rail} has empty or non-finite LEF geometry")
        if len(set(ports)) != len(ports):
            raise Refusal("RING_TRACKS_UNMEASURED", f"{filler}.{rail} has duplicate LEF port geometry")
    if filler not in sizes or not math.isfinite(sizes[filler][0]) or sizes[filler][0] <= 0:
        raise Refusal("RING_TRACKS_UNMEASURED", f"{filler} has no valid LEF width")
    if not gds_paths:
        raise Refusal("RING_TRACKS_UNMEASURED", "no IO GDS input")
    if len(set(gds_paths)) != len(gds_paths):
        raise Refusal("RING_TRACKS_UNMEASURED", "duplicate IO GDS input")
    try:
        import klayout.db as kdb                        # noqa: PLC0415
    except ImportError:                                 # pragma: no cover - image dependent
        import pya as kdb                               # noqa: PLC0415
    layout = kdb.Layout()
    for path in gds_paths:
        try:
            layout.read(str(path))
        except RuntimeError as exc:
            raise Refusal("RING_TRACKS_UNMEASURED", f"cannot read IO GDS {path}: {exc}") from exc

    def extractor(name: str):
        if not layout.has_cell(name):
            return None
        l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, layout.cell(name), []))
        regions = {}
        for layer in (*routing, *cuts):
            if layer in numbers:
                regions[layer] = l2n.make_layer(layout.layer(*numbers[layer]), layer)
                l2n.connect(regions[layer])
        if not any(not regions[layer].is_empty() for layer in routing if layer in regions):
            return None
        for lower, cut, upper in zip(routing, cuts, routing[1:]):
            if lower in regions and cut in regions and upper in regions:
                l2n.connect(regions[lower], regions[cut])
                l2n.connect(regions[cut], regions[upper])
        l2n.extract_netlist()

        def probe(layer: str, x: float, y: float):
            if layer not in regions:
                return None
            net = l2n.probe_net(regions[layer], kdb.DPoint(x, y))
            return None if net is None else (net.circuit().name, net.expanded_name())
        return probe

    probe = extractor(filler)
    if probe is None:
        raise Refusal("RING_TRACKS_UNMEASURED", f"ring filler {filler} has no GDS view in {list(map(str, gds_paths))}")
    tracks: Dict[str, List[List[Tuple[str, Tuple[float, float, float, float]]]]] = {}
    lef_conductors = set()
    for rail, ports in sorted(filler_ports.items()):
        groups: Dict[object, list] = {}
        for layer, rect in ports:
            key = probe(layer, (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
            if key is None:
                raise Refusal("RING_TRACKS_UNMEASURED",
                              f"{filler}.{rail} LEF port {rect} has no GDS metal on {layer}")
            lef_conductors.add((rail, layer, key))
            groups.setdefault(key, []).append((layer, rect))
        tracks[rail] = sorted((sorted(g, key=lambda p: (min(p[1][1], p[1][3]), p[0])) for g in groups.values()),
                              key=lambda g: (min(g[0][1][1], g[0][1][3]), g[0][0]))
    # The filler's GDS labels name conductors independently of its LEF.
    # Check native net identity on the labelled metal layer, so repeated
    # labels on one conductor do not inflate the coverage population.
    gds_conductors = set()
    filler_cell = layout.cell(filler)
    routing_layers = {numbers[layer][0]: layer for layer in routing if layer in numbers}
    for index in layout.layer_indexes():
        layer = routing_layers.get(layout.get_info(index).layer)
        if layer is None:
            continue
        shapes = filler_cell.begin_shapes_rec(index)
        while not shapes.at_end():
            if shapes.shape().is_text():
                label = shapes.trans() * shapes.shape().text
                if label.string not in filler_signal_pins:
                    key = probe(layer, label.x * layout.dbu, label.y * layout.dbu)
                    gds_conductors.add((label.string, layer, key))
            shapes.next()
    if gds_conductors != lef_conductors:
        missing = sorted(f"{rail} on {layer}" for rail, layer, _ in gds_conductors - lef_conductors)
        unlabeled = sorted(f"{rail} on {layer}" for rail, layer, _ in lef_conductors - gds_conductors)
        raise Refusal("RING_TRACKS_UNMEASURED",
                      f"{filler} LEF/GDS conductor disagreement: "
                      f"not represented by LEF {missing}, not labelled in GDS {unlabeled}")
    filler_width = sizes[filler][0]
    joins: Dict[str, Dict[str, List[List[int]]]] = {}
    missing: List[str] = []
    for master in masters:
        probe = extractor(master)
        if (probe is None or master not in sizes or not math.isfinite(sizes[master][0])
                or sizes[master][0] <= 0):
            missing.append(master)
            continue
        width = sizes[master][0]
        joins[master] = {}
        for rail, rail_tracks in tracks.items():
            nets: Dict[object, List[int]] = {}
            touched = set()
            for index, track in enumerate(rail_tracks):
                left_nets, right_nets = set(), set()
                for layer, rect in track:
                    x, y = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
                    left_nets.add(probe(layer, x, y))
                    right_nets.add(probe(layer, width - filler_width + x, y))
                left_nets.discard(None)
                right_nets.discard(None)
                if left_nets or right_nets:
                    touched.add(index)
                # Count one-sided metal as present, but only a conductor that
                # reaches both abutments can prove this master joins tracks.
                for key in left_nets & right_nets:
                    nets.setdefault(key, []).append(index)
            joins[master][rail] = [group for group in _track_components(len(rail_tracks), nets.values())
                                   if group[0] in touched]
    return {"filler": filler,
            "tracks": {rail: [[[layer, round(min(r[1], r[3]), 4), round(max(r[1], r[3]), 4)]
                               for layer, r in track] for track in rail_tracks]
                       for rail, rail_tracks in tracks.items()},
            "joins": joins, "masters_without_gds": missing,
            "layer_stack": [*routing], "method": (
                "KLayout LayoutToNetlist over the PDK routing/cut stack; filler LEF "
                "port centres define tracks; each master is probed at those "
                "positions at both abutment edges")}


def ring_track_measurer(*, gds_paths: Sequence[Path], layer_map: Optional[Path],
                        tech_lefs: Sequence[Path], fillers: Sequence[str],
                        sizes: Dict[str, Tuple[float, float]],
                        pin_ports: Dict[str, Dict[str, list]],
                        pin_roles: Dict[str, Dict[str, Tuple[str, str]]]):
    """`(measure, None)` for `resolve_supply_pad_pair(ring_track_joins=...)`,
    or `(None, reason)` when an input the measurement needs is absent.

    The ring filler is the narrowest PAD_FILLERS master with LEF supply ports:
    every ring slice abuts the same tracks, and the narrowest one puts the
    abutment-edge probes closest to the edge where the ring metal joins."""
    usable = [f for f in fillers if f in sizes and pin_ports.get(f)]
    missing = [name for name, ok in (("IO GDS", bool(gds_paths)),
                                     ("KLayout LEF/DEF layer map", bool(layer_map) and Path(str(layer_map)).is_file()),
                                     ("technology LEF", bool(tech_lefs)),
                                     ("PAD_FILLERS master with LEF ports", bool(usable))) if not ok]
    if missing:
        return None, "ring tracks not measured: no " + ", ".join(missing)
    filler = min(usable, key=lambda f: (sizes[f][0], fillers.index(f)))
    ports = {pin: shapes for pin, shapes in pin_ports[filler].items()
             if pin_roles.get(filler, {}).get(pin, (None, None))[1] in ("POWER", "GROUND")}

    def measure(masters: Sequence[str]) -> Dict[str, object]:
        result = measure_ring_track_joins(
            list(gds_paths), Path(str(layer_map)).read_text(errors="replace"),
            Path(str(tech_lefs[0])).read_text(errors="replace"),
            filler, ports, sizes, masters,
            filler_signal_pins=pin_ports[filler].keys() - ports.keys())
        result["sources"] = {"gds": [str(p) for p in gds_paths], "layer_map": str(layer_map),
                             "tech_lef": str(tech_lefs[0])}
        return result
    return measure, None


def klayout_layer_map(native: Optional[Dict[str, object]], pdk_root: Optional[str],
                      pdk: Optional[str]) -> Optional[Path]:
    """The run's KLAYOUT_DEF_LAYER_MAP, else the PDK's one KLayout `*.map`."""
    declared = (native or {}).get("KLAYOUT_DEF_LAYER_MAP")
    if declared:
        return Path(str(declared))
    if not pdk_root or not pdk:
        return None
    maps = sorted((Path(pdk_root) / pdk / "libs.tech/klayout/tech").glob("*.map"))
    return maps[0] if len(maps) == 1 else None


def _join_ring_tracks(pair, plan, pin_roles, library_cells, macro_sources, measure,
                      ring_members: Sequence[str] = ()):
    """A ring rail is bonded only when every one of its ring tracks is joined
    to the bond.

    Tracks a scheduled supply pad or connector already joins (in its GDS
    metal) need nothing. Otherwise the PDK supply cell that feeds that rail
    from its own bond, carries no supply pin the plan does not already bind,
    and whose GDS joins every remaining track is scheduled as a supplemental
    supply pad. Only tracks a scheduled member carries count: a filler port
    every scheduled cell cuts is not a ring track. `ring_members` are the
    other masters placed on the ring (signal pads): their metal joins tracks
    too, so it counts for `have`, but they are never bonds. A cell that
    joins every track by its own metal is preferred over one that needs the
    ring members' help. Then, among several, the PDK-declared pool (PAD_PLACE_IO_TERMINALS,
    the same preference the core pair uses) wins; still several, or none,
    leaves the rail in `ring_rails_split` -- nothing is picked by order."""
    core = plan["core_rails_on_ring"]
    rails = sorted({str(core["power"]), str(core["ground"])}
                   | {r for rs in plan["ring_rails_unbound"].values() for r in rs})
    cells = library_cells.get("cells") or {}
    primary = set(library_cells.get("primary") or [])
    scheduled = list(dict.fromkeys(
        str(e["master"]) for e in (list(pair) + list(plan["supplemental_supply_pads"])
                                   + list(plan.get("ring_connectors") or []))))
    allowed = {pin for e in pair for pin, (_d, use) in pin_roles[str(e["master"])].items()
               if use in ("POWER", "GROUND")}
    members = list(dict.fromkeys([*scheduled, *map(str, ring_members)]))
    declines = library_cells.get("declines") or {}
    pool = [m for m in (library_cells.get("pool") or sorted(cells)) if m not in scheduled]
    candidates = sorted(m for m, c in cells.items() if c["fed"] in rails and m not in scheduled)
    measured = measure(sorted(set(members) | set(pool) | set(candidates)))
    joins = measured["joins"]
    missing_members = sorted(set(members) - joins.keys())
    if missing_members:
        raise Refusal("RING_TRACKS_UNMEASURED",
                      f"missing physical views of scheduled ring masters: {missing_members}")
    records: Dict[str, Dict[str, object]] = {}
    for rail in rails:
        tracks = measured["tracks"].get(rail) or []
        if len(tracks) < 2:
            continue
        have = [g for m in members for g in joins.get(m, {}).get(rail, [])]
        # A track no scheduled ring member carries at its abutment edges is
        # cut at every such cell: it is filler metal, not a ring track.
        carried = {i for g in have for i in g}

        def split(groups):
            return [c for c in _track_components(len(tracks), groups) if carried & set(c)]
        if len(carried) < 2:
            continue
        record = {"filler": measured["filler"], "tracks": tracks,
                  "carried_tracks": sorted(carried),
                  "member_joins": {m: joins[m].get(rail, []) for m in members if m in joins}}
        records[rail] = record
        if len(split(have)) == 1:
            record.update(joined=True, basis="the scheduled ring members join every track")
            continue
        use = next((pin_roles[str(e["master"])][rail][1] for e in pair
                    if rail in pin_roles[str(e["master"])]), None)
        considered, qualified = {}, []
        for m in sorted(set(pool) | set(candidates)):
            if rail not in pin_roles.get(m, {}):
                continue
            groups = joins.get(m, {}).get(rail, [])
            left = split(have + groups)
            c = cells.get(m)
            if c is None:
                considered[m] = (f"bond/fed rail not proved ({declines.get(m, 'no proof')}); "
                                 f"GDS joins {groups}" if m in joins else
                                 f"bond/fed rail not proved ({declines.get(m, 'no proof')}); no GDS cell")
                continue
            if c["fed"] != rail or c["use"] != use:
                considered[m] = f"feeds {c['fed']} ({c['use']}), not {rail} ({use})"
                continue
            extra = sorted(set(c["uses"]) - allowed - {c["bond"]})
            if m not in joins:
                considered[m] = "no GDS cell to measure"
            elif extra:
                considered[m] = f"adds supply pin(s) the plan does not bind: {extra}"
            elif len(left) != 1:
                considered[m] = f"joins {groups}; tracks stay split as {left}"
            else:
                alone = len(split(groups)) == 1
                considered[m] = (f"joins {groups}; every track joined"
                                 + (" by this cell alone" if alone else " with the ring members"))
                qualified.append((not alone, m))
        # A cell whose own metal ties every track at its bond does not depend
        # on how many signal pads the ring happens to carry; prefer it, then
        # the PDK-declared pool.
        qualified = [m for rank, m in sorted(qualified) if rank == min(r for r, _ in qualified)]
        preferred = [m for m in qualified if m in primary] or qualified
        record["candidates"] = considered
        if len(preferred) != 1:
            record.update(joined=False, reason=(
                f"{len(preferred)} PDK supply cell(s) feed {rail} and join all "
                f"{len(carried)} carried ring tracks: {preferred}; candidates: "
                + "; ".join(f"{m}: {why}" for m, why in considered.items()
                            if not why.startswith("feeds "))))
            continue
        master = preferred[0]
        c = cells[master]
        record.update(joined=True, added=master, basis=(
            "the only PDK supply cell feeding this rail from its bond whose GDS "
            "joins every ring track" + (" (PDK-declared pool)" if master in primary else "")))
        plan["supplemental_supply_pads"].append({
            "kind": f"ring_{len(plan['supplemental_supply_pads'])}", "port": rail,
            "master": master, "terminal": c["bond"],
            "supply_connections": {str(c["bond"]): rail, rail: rail},
            "chosen_for_class": "PAD POWER", "direction": "inout",
            "class_fallback": False, "selection_declines": [],
            "source_lefs": [{"path": str(src), "sha256": _sha256(src)}
                            for src in sorted(set(macro_sources.get(master, [])))],
            "is_supply_pad": True,
            "derivation": {"bond": c["bond"], "fed_rail": rail,
                           "fed_rail_basis": c["how"],
                           "candidates_from": "every PAD POWER master of the selected library",
                           "ring_track_join": {"rail": rail, "tracks": tracks,
                                               "joins": joins[master].get(rail, []),
                                               "filler": measured["filler"]}},
        })
        scheduled.append(master)
        paths = plan["ring_rail_bond_paths"]
        if rail not in paths:
            paths[rail] = {"master": master, "bond": str(c["bond"]), "basis": str(c["how"])}
            plan["ring_rails_without_bond"] = sorted(set(plan["ring_rails_without_bond"]) - {rail})
    plan["ring_track_joins"] = records
    plan["ring_track_measurement"] = {k: measured[k] for k in ("filler", "method", "masters_without_gds", "sources")
                                      if k in measured}
    plan["ring_rails_split"] = sorted(r for r, rec in records.items() if not rec["joined"])


def require_joined_ring_tracks(plan: Dict[str, object]) -> None:
    """Refuse a plan that leaves a ring rail's tracks separate metal: the
    unjoined track floats even though the LEF and models call it one pin."""
    split = plan.get("ring_rails_split") or []
    if split:
        joins = plan.get("ring_track_joins") or {}
        raise Refusal(
            "RING_RAIL_TRACKS_SPLIT",
            "ring rail(s) whose ring tracks no scheduled or PDK supply cell joins "
            "to the bond: " + "; ".join(f"{r}: {joins.get(r, {}).get('reason', '')}" for r in split))


def resolve_supply_pad_pair(
        classes: Dict[str, str],
        sizes: Dict[str, Tuple[float, float]],
        pin_roles: Dict[str, Dict[str, Tuple[str, str]]],
        prefix: Optional[str], power_net: str, ground_net: str,
        macro_sources: Dict[str, List[Path]],
        terminals: Dict[str, str],
        liberty_libraries,
        netlist_texts,
        core_library,
        core_liberty: str = "",
        ring_implementation: Optional[Dict[str, object]] = None,
        verilog_models=(), verilog_defines=(), verilog_include_dirs=(),
        ring_track_joins=None, ring_members: Sequence[str] = (),
        ring_fillers: Sequence[str] = (),
        ) -> Tuple[List[Dict[str, object]], Dict[str, object],
                   Optional[Dict[str, object]]]:
    """`(pair, plan, core_voltage_record)` for the chip's supply pads.

    The same-domain rule first (one non-core terminal per supply cell). An IO
    library whose supply cells carry several ring rails has no such terminal,
    and is resolved from its own Liberty and netlist instead
    (`_derive_multi_rail_supply_pair`). When neither rule proves a pair the
    refusal carries both rules' reasons. The three PDK inputs may be given
    as values or as zero-argument loaders; loaders run only when the
    same-domain rule cannot decide. `ring_track_joins`, when given, is the
    GDS measurement (`ring_track_measurer`) that `_join_ring_tracks` uses to
    require every ring track of a multi-rail ring to be joined to its bond."""
    def _value(x):
        return x() if callable(x) else x

    choices = {} if ring_implementation is None else ring_implementation
    if not isinstance(choices, dict):
        raise Refusal("RING_IMPLEMENTATION_INVALID", "ring implementation must be an object")
    for key in ("supply_masters", "connector_masters"):
        names = choices.get(key, [])
        if (not isinstance(names, list) or any(not isinstance(n, str) or not n for n in names)
                or len(names) != len(set(names))):
            raise Refusal("RING_IMPLEMENTATION_INVALID", f"{key} must be a list of distinct PDK masters")
    try:
        pair, plan = _derive_supply_pad_pair(
            classes, sizes, pin_roles, prefix, power_net, ground_net,
            macro_sources)
        return pair, plan, None
    except Refusal as same_domain:
        if same_domain.rule != "SUPPLY_PAD_PAIR_UNRESOLVED":
            raise
        core_v, core_v_basis = (None, "no active standard-cell Liberty was "
                                "supplied (--tie-liberty)")
        active_library = _value(core_library)
        if active_library is not None:
            core_v, core_v_basis = core_rail_voltage(active_library, power_net)
        views = _value(liberty_libraries)
        subckts: Dict[str, Tuple[List[str], List[List[str]]]] = {}
        bond_netlist_views: dict = {}
        for text in _value(netlist_texts):
            for k, v in PR.parse_spice_subckts(
                    text, views=bond_netlist_views if ring_track_joins is not None else None).items():
                subckts.setdefault(k, v)
        record = {"volts": core_v, "basis": core_v_basis,
                  "liberty": core_liberty}
        library_cells: Dict[str, object] = {}
        try:
            pair, plan = _derive_multi_rail_supply_pair(
                classes, sizes, pin_roles, prefix, power_net, ground_net,
                macro_sources, terminals, views, subckts, core_v,
                extra_supply_masters=choices.get("supply_masters", []),
                library_cells=library_cells,
                ring_fillers=ring_fillers if ring_track_joins is not None else (),
                bond_netlist_views=bond_netlist_views)
            _complete_ring_supply_paths(
                pair, plan, classes, pin_roles, prefix, macro_sources, views,
                subckts, choices.get("connector_masters", []),
                _value(verilog_models) if choices.get("connector_masters") else (),
                verilog_defines, verilog_include_dirs)
            if ring_track_joins is not None:
                _join_ring_tracks(pair, plan, pin_roles, library_cells,
                                  macro_sources, ring_track_joins,
                                  ring_members=ring_members)
        except Refusal as multi_rail:
            raise Refusal(
                "SUPPLY_PAD_PAIR_UNRESOLVED",
                f"same-domain rule: {same_domain.message} || multi-rail "
                f"rule: {multi_rail.message}") from multi_rail
        return pair, plan, record


def require_bonded_ring_rails(plan: Dict[str, object]) -> None:
    """Refuse a chip top whose PDK-derived supply plan leaves a ring rail
    without a bond-reachable supply pad or declared connector.

    A multi-rail pad can prove the core pair while still carrying additional
    rail pins.  Reporting that condition but writing the wrapper creates a
    die with an electrically floating ring. Engineering implementation choices
    may name actual PDK connectors; their models must prove the compatible
    connection and their instances must be scheduled. No rail alias is invented.
    """
    require_joined_ring_tracks(plan)
    raw = plan.get("ring_rails_unbound")
    if not isinstance(raw, dict):
        return
    rails = sorted({str(rail) for values in raw.values()
                    if isinstance(values, list) for rail in values})
    paths = plan.get("ring_rail_bond_paths") or {}
    scheduled = list(plan.get("core_supply_pads") or []) + list(plan.get("supplemental_supply_pads") or [])
    bonded = {str(item["derivation"]["fed_rail"])
              for item in plan.get("core_supply_pads", []) if item.get("is_supply_pad")}
    connectors = {item["master"]: item for item in plan.get("ring_connectors", [])
                  if item.get("is_ring_connector")}
    changed = True
    while changed:
        changed = False
        for rail, path in paths.items():
            if rail in bonded or not isinstance(path, dict):
                continue
            entries = [item for item in scheduled if item.get("is_supply_pad")
                       and item.get("master") == path.get("master")
                       and item.get("terminal") == path.get("bond")]
            if not entries:
                continue
            source = path.get("source_rail", rail)
            if not any(item.get("derivation", {}).get("fed_rail") == source for item in entries):
                continue
            connector = path.get("connector_master")
            resistor_path = path.get("resistor_path")
            if connector:
                item = connectors.get(connector, {})
                via = path.get("via_rail")
                if via not in bonded or not any(set(pair_) == {rail, via}
                                                for pair_ in item.get("rail_bridges", [])):
                    continue
            elif resistor_path:
                if (not isinstance(resistor_path, list) or len(resistor_path) < 3
                        or resistor_path[:2] != [path["bond"], source]
                        or resistor_path[-1] != rail):
                    continue
            elif not any(item.get("grid_net", item.get("port")) == rail for item in entries):
                continue
            bonded.add(rail)
            changed = True
    rails = [rail for rail in rails if rail not in bonded]
    if rails:
        raise Refusal(
            "RING_RAIL_BOND_UNDECLARED",
            "the selected IO library's PDK supply-cell/netlist evidence leaves "
            "ring rail(s) without a scheduled bond-reachable supply pad or a "
            "declared connector: " + ", ".join(rails) + "; this producer will not "
            "invent a rail short or choose an undeclared connector")


def connect_bonded_ring_rails(
        supply_group: Sequence[Dict[str, object]], plan: Dict[str, object],
        pin_roles: Dict[str, Dict[str, Tuple[str, str]]],
        power_net: str, ground_net: str,
        signal_pads: Sequence[Dict[str, object]] = ()) -> None:
    """Put every scheduled bonded rail on every pad's matching LEF pin.

    The selected core pair and the supplemental PDK pads share ring rails.
    Leaving their non-core pins open would turn catalogue reachability into a
    false physical claim, even though a bridge cell exists in the PDK.
    """
    core_ring = plan.get("core_rails_on_ring") or {}
    net_for_rail = {str(core_ring["power"]): power_net,
                    str(core_ring["ground"]): ground_net} if core_ring else {}
    net_for_rail.update({str(rail): str(rail) for rail in
                         (plan.get("ring_rail_bond_paths") or {})})
    for entry in supply_group:
        for rail, net in entry["supply_connections"].items():
            if pin_roles[str(entry["master"])].get(rail, (None, None))[1] in ("POWER", "GROUND"):
                net_for_rail.setdefault(rail, net)
    # A proved hard-short connector needs one electrical net in the wrapper
    # and ODB. Separate names on physically touching connector pins make
    # OpenROAD correctly refuse PAD-0002. Resistor-fed quiet rails stay separate.
    paths = plan.get("ring_rail_bond_paths") or {}
    for _ in range(len(paths)):
        for rail, path in paths.items():
            if path.get("connector_master") and path.get("via_rail") in net_for_rail:
                net_for_rail[rail] = net_for_rail[path["via_rail"]]
    plan["ring_net_bindings"] = dict(sorted(net_for_rail.items()))
    for entry in supply_group:
        roles = pin_roles[str(entry["master"])]
        connections = dict(entry["supply_connections"])
        for rail, net in net_for_rail.items():
            if rail in roles and (not entry.get("is_ring_connector") or rail in connections):
                connections[rail] = net
        entry["supply_connections"] = dict(sorted(connections.items()))
    # A PDK series resistor separates the external bond from the core/ring
    # rail. Putting its two terminals on one wrapper net shorts that resistor
    # and makes the bond's metal look like an unconnected part of the core PDN.
    # Keep the already resolved grid name; expose the PDK bond terminal as
    # the external supply port. Hard-short connectors above still share nets.
    for entry in supply_group:
        bond = entry.get("terminal")
        fed = (entry.get("derivation") or {}).get("fed_rail")
        if entry.get("is_supply_pad") and bond and fed and bond != fed:
            entry["grid_net"] = entry["supply_connections"][fed]
            entry["port"] = str(bond)
            entry["supply_connections"][bond] = str(bond)
            plan["ring_net_bindings"][str(bond)] = str(bond)
    # Signal-pad PG pins must use these same bindings. Matching rails only by
    # nominal voltage loses the distinction between IO, quiet and switched
    # supplies and can disagree with adjacent supply/connector instances.
    for entry in signal_pads:
        roles = pin_roles.get(str(entry["master"]), {})
        entry["power_connections"] = {
            rail: net for rail, net in sorted(net_for_rail.items())
            if roles.get(rail, (None, None))[1] in ("POWER", "GROUND")}


_BIT_PIN_RE = re.compile(r"^([A-Za-z_]\w*)\[(-?\d+)\]$")


def _named_connections(inst: str, master: str,
                       pairs: Sequence[Tuple[str, str]],
                       bus_ports: Optional[Dict[str, Dict[str, Tuple[int, int]]]]
                       ) -> List[str]:
    """`.pin(net)` for each pair; the bits of one BUS become ONE connection.

    A named port connection cannot select a bit (`.DM[0](x)` is not Verilog).
    Bits of the same pin are grouped and emitted as a concatenation ordered by
    the range the IO library's own Verilog declares (`.DM({b2,b1,b0})` for
    `[2:0]`). A bit whose bus the PDK Verilog does not declare, or a bus only
    partly connected, is REFUSED by name: no order is assumed and no fill
    value is invented (this producer reads no PDK-stated default)."""
    items: List[Tuple[str, str, str]] = []
    groups: Dict[str, Dict[int, str]] = {}
    for pin, net in pairs:
        m = _BIT_PIN_RE.match(str(pin))
        if m is None:
            items.append(("pin", str(pin), str(net)))
            continue
        base, idx = m.group(1), int(m.group(2))
        if base not in groups:
            items.append(("bus", base, ""))
            groups[base] = {}
        if idx in groups[base]:
            raise Refusal("PAD_BUS_BIT_CONNECTED_TWICE",
                          f"{inst} ({master}): bit {pin} is connected twice")
        groups[base][idx] = str(net)
    out: List[str] = []
    for kind, name, net in items:
        if kind == "pin":
            out.append(".%s(%s)" % (name, net))
            continue
        decl = (bus_ports or {}).get(master, {}).get(name)
        if decl is None:
            raise Refusal(
                "PAD_BUS_PIN_UNDECLARED",
                f"{inst} ({master}): bits {sorted(groups[name])} of pin "
                f"{name!r} are connected, but the IO library's Verilog "
                f"declares no range for {master}.{name}, so neither the "
                f"width nor the bit order of the concatenation is known")
        msb, lsb = decl
        step = -1 if msb >= lsb else 1
        want = list(range(msb, lsb + step, step))
        missing = [i for i in want if i not in groups[name]]
        extra = sorted(set(groups[name]) - set(want))
        if missing or extra:
            raise Refusal(
                "PAD_BUS_PARTIALLY_CONNECTED",
                f"{inst} ({master}): pin {name}[{msb}:{lsb}] has bits "
                f"{sorted(groups[name])} connected; missing {missing}, outside "
                f"the declared range {extra}. No PDK-stated default fill is "
                f"read by this producer, so none is invented")
        out.append(".%s({%s})" % (name, ", ".join(groups[name][i]
                                                   for i in want)))
    return out


def io_model_context(config, *, pdk_root=None, pdk=None):
    """Use the configured pad model files and LibreLane JsonHeader defines."""
    if config is None:
        root = pdk_root or os.environ.get("PDK_ROOT")
        name = pdk or os.environ.get("PDK")
        technology = Path(root) / name / "libs.tech" if root and name else None
        if technology and any((technology / flow / "config.tcl").is_file()
                              for flow in ("librelane", "openlane")):
            from librelane.config import Config
            from librelane.config.flow import pad_variables
            from librelane.steps.yosys import JsonHeader
            names = {"VERILOG_DEFINES", "VERILOG_POWER_DEFINE", "VERILOG_INCLUDE_DIRS"}
            variables = list(pad_variables) + [v for v in JsonHeader.config_vars
                                               if v.name in names and v not in pad_variables]
            resolved, _, scl, _ = Config._Config__get_pdk_config(
                name, None, None, str(root), flow_pdk_vars=variables)
            config = dict(resolved)
            config["STD_CELL_LIBRARY"] = scl
        else:
            return PR.discover_io_verilog(pdk_root, pdk), [], []
    models = [Path(path) for path in config.get("PAD_VERILOG_MODELS") or []]
    includes = [Path(path) for path in config.get("VERILOG_INCLUDE_DIRS") or []]
    if not models:
        return models, [], includes
    defines = list(config.get("VERILOG_DEFINES") or []) + [
        f"PDK_{config['PDK'].replace('-', '_')}",
        f"SCL_{config['STD_CELL_LIBRARY']}", "__librelane__", "__pnr__",
    ]
    if config.get("VERILOG_POWER_DEFINE") is not None:
        defines.append(config["VERILOG_POWER_DEFINE"])
    return models, defines, includes


def io_bus_ports(verilog_models: Sequence[Path], *, defines=(), include_dirs=()
                 ) -> Dict[str, Dict[str, Tuple[int, int]]]:
    """Connection ranges from native ports; conflicting library views refuse."""
    import subprocess
    import sys
    import vibeic_temp as temporary

    merged: Dict[str, Dict[str, Tuple[int, int]]] = {}
    code = """import json, sys
from pathlib import Path
from pyosys import libyosys as ys
from librelane.scripts.pyosys import ys_common
sources, includes, defines, folder = sys.argv[1:]
design = ys.Design()
for index, source in enumerate(json.loads(sources)):
    design.add_blackbox_models([source], includes=json.loads(includes), defines=json.loads(defines))
    ys.Pass.call(design, ["write_json", str(Path(folder) / (str(index) + ".json"))])
"""
    if not verilog_models:
        return merged
    for path in verilog_models:
        with Path(path).open("rb"):
            pass
    with temporary.TemporaryDirectory(prefix="pad_header_") as folder:
        subprocess.run([sys.executable, "-c", code,
                        json.dumps([str(p) for p in verilog_models]),
                        json.dumps([str(p) for p in include_dirs]),
                        json.dumps(list(defines)), folder], check=True)
        for index in range(len(verilog_models)):
            design = json.loads((Path(folder) / (str(index) + ".json")).read_text())
            for name, module in design["modules"].items():
                for port, wire in module.get("ports", {}).items():
                    width = len(wire["bits"])
                    offset = wire.get("offset", 0)
                    attrs = module.get("netnames", {}).get(port, {}).get("attributes", {})
                    vector = attrs.get("single_bit_vector", "0")
                    if width == 1 and offset == 0 and not int(vector, 2):
                        continue
                    rng = ((offset, offset + width - 1) if wire.get("upto")
                           else (offset + width - 1, offset))
                    have = merged.setdefault(name, {}).get(port)
                    if have is not None and have != rng:
                        raise Refusal(
                            "PAD_BUS_DECLARATION_CONFLICT",
                            f"the IO library's Verilog declares {name}.{port} "
                            f"as both [{have[0]}:{have[1]}] and [{rng[0]}:{rng[1]}]")
                    merged[name][port] = rng
    return merged


def liberty_less_blackbox(masters: Sequence[str], verilog_models: Sequence[Path], destination: Path,
                           *, defines=(), include_dirs=()) -> Optional[Path]:
    """Port-only Verilog of the ring masters that no pad Liberty carries.

    Synthesis knows a pad master only from its Liberty (LibreLane reads PAD_LIBS as
    black boxes); a master proved from the PDK netlist alone (a supply pad with no
    Liberty view) is otherwise "not part of the design". The ports come from the
    PDK's own Verilog model, nothing is invented. A master the model does not
    declare either is left to synthesis, which names it itself. Keep the
    model like a pad Liberty cell so it survives netlist resynthesis after
    the original instance attributes have been stripped.
    """
    import subprocess
    import sys

    masters = sorted(set(masters))
    if not masters or not verilog_models:
        return None
    code = """import json, sys
from pyosys import libyosys as ys
from librelane.scripts.pyosys import ys_common
sources, includes, defines, names, out = sys.argv[1:]
design = ys.Design()
design.add_blackbox_models(json.loads(sources), includes=json.loads(includes), defines=json.loads(defines))
names = json.loads(names)
names = [name for name in names if design.module("\\\\" + name) is not None]
if not names:
    sys.exit(3)
ys.Pass.call(design, ["select", *("=" + name for name in names)])
ys.Pass.call(design, ["setattr", "-mod", "-set", "keep", "1"])
ys.Pass.call(design, ["write_verilog", "-selected", "-blackboxes", out])
"""
    destination.parent.mkdir(parents=True, exist_ok=True)
    run = subprocess.run([sys.executable, "-c", code,
                          json.dumps([str(p) for p in verilog_models]),
                          json.dumps([str(p) for p in include_dirs]),
                          json.dumps(list(defines)), json.dumps(masters), str(destination)],
                         capture_output=True, text=True)
    if run.returncode == 3:
        return None
    if run.returncode:
        raise RuntimeError(f"pad black-box extraction failed: {run.stderr[-2000:]}")
    return destination


def _emit_verilog(top: str, core: str,
                  ordered: Dict[str, List[str]],
                  chosen: Dict[str, Dict[str, object]],
                  ports: Sequence[Dict[str, object]],
                  supply_ports: Sequence[str] = (),
                  tie_cells: Optional[Dict[int, Dict[str, str]]] = None,
                  tie_liberty: str = "",
                  bus_ports: Optional[Dict[str, Dict[str, Tuple[int, int]]]] = None,
                  ) -> str:
    """The chip-top: core instance plus one pad instance per top-level port.

    Every connection is POSITIONAL-FREE and named from the IO library.  The
    bond terminal takes the chip port, the core-facing pin takes the internal
    net, and every Liberty-derived auxiliary control takes a routed signal net
    driven by the active PDK's tie cell for its required logic level.  Thus the
    wrapper PnR consumes and the producer's decision record describe the same
    electrical circuit without placing SIGNAL pins in DEF SPECIALNETS.
    """
    auxiliary_signals, used_ties = _auxiliary_pin_signal_connections(
        chosen, tie_cells or {}, liberty=tie_liberty or "")
    lines: List[str] = []
    lines.append("// GENERATED by %s. Do not edit." % PROGRAM)
    lines.append("// One pad instance per top-level port, on the side the "
                 "design's own")
    lines.append("// pad-placement section puts it. See "
                 "reports/phase3/io_pad_chip_top.json")
    lines.append("// for the master chosen for each port and why.")
    decl: List[str] = []
    for p in ports:
        name = str(p.get("name") or "")
        direction = str(p.get("direction") or p.get("mode") or "")
        try:
            width = int(p.get("width") or 1)
        except (TypeError, ValueError):
            width = 1
        rng = ""
        if width > 1:
            rng = " [%s:%s]" % (p.get("msb", width - 1), p.get("lsb", 0))
        decl.append("    %s%s %s" % (direction, rng, name))
    for name in supply_ports:
        decl.append("    inout %s" % name)
    lines.append("module %s (" % top)
    lines.append(",\n".join(decl))
    lines.append(");")
    lines.append("")
    internal_supplies = sorted({str(net) for entry in chosen.values()
                               for key in ("supply_connections", "power_connections")
                               for net in (entry.get(key) or {}).values()}
                              - set(supply_ports) - {str(p.get("name")) for p in ports})
    for net in internal_supplies:
        lines.append(f"    wire {net};")
    if internal_supplies:
        lines.append("")

    # A PORT WHOSE PAD FACES BOTH WAYS GETS TWO NETS. The port net terminates
    # on the pad's bond terminal and NOWHERE else; the core sits on the pad's
    # core-side pin, through `<port>__core`. A port whose faces could not be
    # resolved keeps the single-net shape it had, so a refusal changes
    # nothing but the record.
    faced = {inst: r for inst, r in chosen.items() if r.get("core_pin")}
    by_port = {str(r["port"]): r for r in faced.values()}
    for p in ports:
        name = str(p.get("name") or "")
        bits = _bit_names(p)
        if not all(b in by_port for b in bits):
            continue
        try:
            width = int(p.get("width") or 1)
        except (TypeError, ValueError):
            width = 1
        rng = ""
        if width > 1:
            rng = " [%s:%s]" % (p.get("msb", width - 1), p.get("lsb", 0))
        lines.append("    wire%s %s;" % (rng, _core_net(name)))
    if faced:
        lines.append("")

    for net in sorted({str(tie["net"]) for tie in used_ties.values()}):
        lines.append("    wire %s;" % net)
    if used_ties:
        lines.append("")
        for _endpoint, tie in sorted(used_ties.items()):
            if tie.get("source") == "pad":
                continue  # The driver is already the selected pad instance.
            lines.append("    %s %s (.%s(%s));"
                         % (tie["master"], tie["instance"], tie["pin"],
                            tie["net"]))
        lines.append("")

    for side in SIDES:
        for inst in ordered.get(side, []):
            rec = chosen[inst]
            lines.append("    // %s edge -- %s" % (side, rec["port"]))
            if rec.get("supply_connections"):
                pairs = sorted(dict(rec["supply_connections"]).items())
            else:
                pairs = [(rec["terminal"], rec["port"])]
                pairs.extend(sorted((rec.get("power_connections") or {}).items()))
            if rec.get("core_pin"):
                pairs.append((rec["core_pin"], _core_bit(str(rec["port"]))))
            # Never use Verilog constants or direct POWER/GROUND nets for IO
            # control SIGNAL pins.  Constants once materialised unrouted
            # zero_/one_ nets; direct rails put these signal ITerms into
            # regular VDD/VSS NETS that neither PDN nor detailed routing
            # completed.  A PDK tie-cell output is an ordinary routed signal.
            for pin, (net, invert) in rec.get("enable_connections", {}).items():
                signal = _core_bit(net) if net in by_port else net
                pairs.append((pin, "~" + signal if invert else signal))
            pairs.extend(sorted(auxiliary_signals.get(inst, {}).items()))
            pairs.extend(sorted({(str(tie["pin"]), str(tie["net"]))
                                 for tie in used_ties.values()
                                 if tie.get("source") == "pad"
                                 and tie["instance"] == inst}))
            conn = _named_connections(inst, str(rec["master"]), pairs,
                                      bus_ports)
            lines.append("    %s %s (%s);"
                         % (rec["master"], inst, ", ".join(conn)))
    lines.append("")
    conns = []
    for p in ports:
        name = str(p.get('name'))
        bits = _bit_names(p)
        on_pad = bits and all(b in by_port for b in bits)
        conns.append(".%s(%s)" % (name, _core_net(name) if on_pad else name))
    lines.append("    %s u_core (%s);" % (core, ", ".join(conns)))
    lines.append("")
    lines.append("endmodule")
    lines.append("")
    return "\n".join(lines)


def _auxiliary_pin_signal_connections(
        chosen: Dict[str, Dict[str, object]],
        tie_cells: Dict[int, Dict[str, str]],
        liberty: str = "",
        ) -> Tuple[Dict[str, Dict[str, str]],
                   Dict[Tuple[str, str], Dict[str, object]]]:
    """Resolve every IO control onto an ordinary tie-driven signal net.

    ``pad_cell_faces`` owns the Boolean decision.  This helper owns its
    physical representation. A pad's own constant output drives controls in
    its IO voltage domain; remaining controls use the active core tie cell. Each
    control gets its own tie-cell driver/net: that is the smallest bounded
    legal topology (fanout one), lets placement co-locate the driver with the
    pad load, and avoids asking the resizer to construct a chip-spanning tree
    from one minimum-drive tie cell.
    """
    tied = {inst: dict(rec.get("ties") or {})
            for inst, rec in chosen.items() if rec.get("ties")}
    if not tied:
        return {}, {}
    endpoints: List[Tuple[str, str, int]] = []
    for inst, ties in sorted(tied.items()):
        for pin, level in sorted(ties.items()):
            if level not in (0, 1, False, True):
                raise Refusal(
                    "AUXILIARY_PAD_LEVEL_NOT_BOOLEAN",
                    f"{inst}/{pin} requests level {level!r}; only 0 or 1 can "
                    "be represented by a derived tie-cell output")
            endpoints.append((inst, str(pin), int(level)))
    used: Dict[Tuple[str, str], Dict[str, object]] = {}
    occupied_instances = set(chosen)
    occupied_nets = {str(rec.get("port") or "") for rec in chosen.values()}
    resolved: Dict[str, Dict[str, str]] = {}
    local_nets: Dict[Tuple[str, str], str] = {}
    for index, (inst, control_pin, level) in enumerate(endpoints):
        local_pin = (chosen[inst].get("local_tie_sources") or {}).get(control_pin)
        if local_pin:
            driver = (inst, str(local_pin))
            net = local_nets.setdefault(driver, f"_vibeic_aux_tie_{index:04d}")
            if net in occupied_nets:
                raise Refusal("AUXILIARY_PAD_TIE_NAME_COLLISION",
                              f"reserved local tie net {net} collides with a port")
            used[(inst, control_pin)] = {
                "level": level, "master": chosen[inst]["master"],
                "pin": str(local_pin), "instance": inst, "net": net,
                "source": "pad"}
            resolved.setdefault(inst, {})[control_pin] = net
            continue
        raw = tie_cells.get(level) or {}
        master = str(raw.get("master") or "")
        tie_pin = str(raw.get("pin") or "")
        if not master or not tie_pin:
            # NAMES ITS SEARCH SPACE. "no tie cell for this level" and "no
            # Liberty was consulted at all" are different facts, and a reader
            # who cannot tell them apart cannot tell a real library gap from a
            # mis-wired producer. So the refusal states the Liberty it read,
            # and says so explicitly when it was handed none.
            _looked = (f"the active standard-cell Liberty {liberty!r}"
                       if liberty else
                       "NO standard-cell Liberty path was supplied to this "
                       "producer (tie_liberty was empty), so nothing was read")
            raise Refusal(
                "AUXILIARY_PAD_TIE_CELL_ABSENT",
                f"one or more IO pads require logic level {level}, but "
                f"{_looked} resolved no tie-cell master and output pin for "
                f"that level (master={master!r}, pin={tie_pin!r})")
        instance = f"_vibeic_aux_tie_cell_{index:04d}"
        net = f"_vibeic_aux_tie_{index:04d}"
        if instance in occupied_instances or net in occupied_nets:
            raise Refusal(
                "AUXILIARY_PAD_TIE_NAME_COLLISION",
                f"reserved tie identity {instance}/{net} collides with a "
                "design or pad identity")
        key = (inst, control_pin)
        used[key] = {"level": level, "master": master, "pin": tie_pin,
                     "instance": instance, "net": net}
        resolved.setdefault(inst, {})[control_pin] = net
    return resolved, used


def _local_pad_tie_sources(pins, ties, power_connections):
    """Constant outputs with the control's own Liberty power domain.

    A core tie-high at 1.8 V cannot drive a 3.3 V IO control. The pad's
    TIE_HI_ESD/TIE_LO_ESD are ordinary routable signal outputs. Compare actual
    connected rails as well as pin identities (VSWITCH may share VDDIO).
    """
    result = {}
    for control, level in ties.items():
        rail = pins[control].get("related_power_pin")
        if not rail:
            continue
        candidates = []
        for name, rec in pins.items():
            other_rail = rec.get("related_power_pin")
            same_domain = bool(other_rail and (other_rail == rail or
                               (power_connections.get(rail) and
                                power_connections.get(rail) ==
                                power_connections.get(other_rail))))
            if (rec.get("direction") == "output" and same_domain
                    and rec.get("function") == str(int(level))):
                candidates.append(name)
        if len(candidates) == 1:
            result[control] = candidates[0]
    return result


def _pdk_relative_identity(path: Path, pdk_tree: Path) -> Optional[str]:
    """Lexical PDK-relative identity; staged/non-PDK inputs stay explicit."""
    try:
        return str(path.relative_to(pdk_tree))
    except ValueError:
        return None


def _timing_model_record(path: Path, pdk_tree: Path) -> Dict[str, object]:
    """Exact bytes plus content declarations for one Liberty input."""
    from libparse import LibertyParser

    try:
        raw = path.read_bytes()
        if not raw.strip():
            raise Refusal("IO_TIMING_MODEL_UNDECLARED",
                          f"selected Liberty {path} declares no library name")
        with path.open(encoding="utf8", errors="replace") as stream:
            library = LibertyParser(stream).ast
    except OSError as exc:
        raise Refusal("IO_TIMING_MODEL_UNREADABLE",
                      f"cannot read selected Liberty {path}: {exc}") from exc
    except RuntimeError as exc:
        raise Refusal("IO_TIMING_MODEL_UNREADABLE",
                      f"cannot read selected Liberty {path}: {exc}") from exc
    header = {node.id: node.value.strip().strip('"') for node in library.children
              if node.value}
    conditions = []
    for node in library.children:
        if node.id != "operating_conditions":
            continue
        attributes = {attribute.id: attribute.value.strip('"') for attribute in node.children
                      if attribute.id in ("process", "voltage", "temperature")}
        conditions.append({
            "name": node.args[0].strip('"'),
            **{key: _number_literal(attributes[key]) if key in attributes else None
               for key in ("process", "voltage", "temperature")},
            "power_rails": dict(sorted((rail.args[0].strip('"'), value)
                                       for rail in node.children if rail.id == "power_rail" and len(rail.args) == 2
                                       and (value := _number_literal(rail.args[1])) is not None)),
        })
    default = header.get("default_operating_conditions")
    matches = [condition for condition in conditions if condition["name"] == default]
    selected = (matches[0] if len(matches) == 1 else None) if default else (
        conditions[0] if len(conditions) == 1 else None)
    effective = dict(selected or {"name": None, "process": None, "voltage": None,
                                 "temperature": None, "power_rails": {}})
    rails = {node.args[0].strip('"'): value
             for node in library.children if node.id == "voltage_map" and len(node.args) == 2
             and (value := _number_literal(node.args[1])) is not None}
    rails.update(effective["power_rails"])
    time = header.get("time_unit", "").lower()
    time_unit = next(({"value": value, "unit": unit}
                      for unit in ("fs", "ps", "ns", "us", "ms", "s")
                      if time.endswith(unit) and (value := _number_literal(time[:-len(unit)])) is not None), None)
    cap = next((node for node in library.children if node.id == "capacitive_load_unit"), None)
    cap_unit = None
    if (cap is not None and len(cap.args) == 2
            and cap.args[1].strip('"').lower() in {"af", "ff", "pf", "nf", "uf"}
            and (value := _number_literal(cap.args[0])) is not None):
        cap_unit = {"value": value, "unit": cap.args[1].strip('"').lower()}
    metadata = {
        "library": library.args[0].strip('"') if library.id == "library" and library.args else None,
        "time_unit": time_unit,
        "capacitive_load_unit": cap_unit,
        "default_operating_conditions": default,
        "operating_conditions": conditions,
        "nominal_header": {"name": None,
                           **{key: _number_literal(header["nom_" + key]) if "nom_" + key in header else None
                              for key in ("process", "voltage", "temperature")},
                           "power_rails": {}},
        "selected_condition": effective,
        "named_rails": dict(sorted(rails.items())),
        "cell_masters": sorted({node.args[0].strip('"') for node in library.children if node.id == "cell"}),
    }
    if not metadata.get("library"):
        raise Refusal("IO_TIMING_MODEL_UNDECLARED",
                      f"selected Liberty {path} declares no library name")
    if not metadata.get("time_unit") or not metadata.get("capacitive_load_unit"):
        raise Refusal(
            "IO_TIMING_MODEL_UNIT_UNDECLARED",
            f"selected Liberty {path} does not declare both time_unit and "
            "capacitive_load_unit")
    return {"path": str(path),
            "pdk_relative_path": _pdk_relative_identity(path, pdk_tree),
            "sha256": hashlib.sha256(raw).hexdigest(),
            **metadata}


def _pad_rail_voltages(path: Path) -> Dict[str, Dict[str, float]]:
    """{cell: {pg_pin: volts}} from one Liberty view's own voltage_map."""
    from libparse import LibertyParser

    with Path(path).open(encoding="utf8", errors="replace") as stream:
        library = LibertyParser(stream).ast
    vmap = {node.args[0].strip('"'): value
            for node in library.children if node.id == "voltage_map" and len(node.args) == 2
            and (value := _number_literal(node.args[1])) is not None}
    cells: Dict[str, Dict[str, float]] = {}
    for cell in library.children:
        if cell.id != "cell" or not cell.args:
            continue
        rails = {}
        for pin in cell.children:
            if pin.id != "pg_pin" or not pin.args:
                continue
            name = pin.args[0].strip('"')
            voltage = next((attribute.value.strip('"') for attribute in pin.children
                            if attribute.id == "voltage_name"), name)
            if voltage in vmap:
                rails[name] = vmap[voltage]
        cells[cell.args[0].strip('"')] = rails
    return cells


def io_supply_characterization(pdk_root: str, pdk: str,
                               pad_instances: Sequence[Dict[str, object]],
                               declared_rails: Dict[str, Dict[str, object]], *,
                               context: Optional[dict] = None) -> Dict[str, object]:
    """Whether the PDK's pad timing views characterize the declared pad supplies.

    `pad_instances` are the declared pads ({"master", "connections": {pin: net}}).
    `declared_rails` maps a net (case-folded) to the rail the design documents
    state for it ({"rail", "voltage_v"}). The views are the PDK's own PAD_LIBS
    roster, so an auxiliary or dummy Liberty is never taken as a corner. A pad
    supply voltage that no roster view characterizes is NOT_MEASURED: the
    vendor ships no model for it, and no other corner is substituted.
    """
    rows = [row for row in PR.discover_pad_liberty_rosters(pdk_root, pdk, context=context)
            if not row.get("refusal")]
    paths = sorted({str(path) for row in rows for path in row.get("paths") or []})
    if not paths:
        return {"status": "NOT_MEASURED", "views": [], "rails": [],
                "reason": "the selected PDK declares no pad timing views (PAD_LIBS)"}
    views = {path: _pad_rail_voltages(Path(path)) for path in paths}
    checked: Dict[Tuple[str, str], Dict[str, object]] = {}
    unmatched_instances = []
    for instance in pad_instances:
        master = str(instance.get("master") or "")
        connections = instance.get("connections") or {}
        bound = {}
        for pin, net in sorted(connections.items()):
            rail = declared_rails.get(str(net).casefold())
            if rail is None or not any(pin in cells.get(master, {}) for cells in views.values()):
                continue
            bound[pin] = float(rail["voltage_v"])
            entry = checked.setdefault((str(rail["rail"]), master + "/" + pin), {
                "rail": rail["rail"], "net": net, "master": master, "pin": pin,
                "declared_v": float(rail["voltage_v"]),
                "characterized_v": sorted({cells[master][pin] for cells in views.values()
                                           if pin in cells.get(master, {})})})
            entry["characterized"] = any(math.isclose(value, entry["declared_v"], rel_tol=0, abs_tol=1e-9)
                                         for value in entry["characterized_v"])
        if bound and not any(all(math.isclose(cells.get(master, {}).get(pin, math.nan), volts,
                                              rel_tol=0, abs_tol=1e-9)
                                 for pin, volts in bound.items()) for cells in views.values()):
            unmatched_instances.append({"instance": instance.get("name"), "master": master, "declared": bound})
    rails = sorted(checked.values(), key=lambda row: (str(row["rail"]), str(row["master"]), str(row["pin"])))
    missing = sorted({(row["declared_v"], str(row["rail"])) for row in rails if not row["characterized"]})
    if missing:
        reason = "; ".join(f"PDK ships no {volts:g} V {rail} characterization" for volts, rail in missing)
    elif unmatched_instances:
        reason = "PDK ships no pad view characterizing the declared supply combination " + ", ".join(
            sorted({f"{row['master']} {row['declared']}" for row in unmatched_instances}))
    else:
        reason = ""
    return {"status": "NOT_MEASURED" if reason else "PASS" if rails else "NOT_APPLICABLE",
            "reason": reason or ("" if rails else "no declared supply rail reaches a pad supply pin"),
            "views": paths, "rails": rails, "uncharacterized_instances": unmatched_instances}


def _condition_tuple(model: Dict[str, object]
                     ) -> Optional[Tuple[float, float, float]]:
    condition = model.get("selected_condition")
    if not isinstance(condition, dict):
        return None
    values = tuple(condition.get(key) for key in
                   ("process", "voltage", "temperature"))
    if all(isinstance(value, (int, float)) and not isinstance(value, bool)
           for value in values):
        return tuple(float(value) for value in values)  # type: ignore[arg-type]
    return None


def bind_io_timing_scenes(
        pdk_root: str, pdk: str, timing_scenes: Dict[str, str],
        required_masters: Sequence[str], discovered: Sequence[Path], *, context: Optional[dict] = None
        ) -> Dict[str, object]:
    """Bind each active core scene to the PDK-declared PAD_LIBS roster.

    The PDK's mapping pattern elects the roster. Liberty CONTENT then proves
    that every PVT-bearing IO model agrees with the active core condition and
    that every wrapper-reachable master has exactly one model owner. A
    scene-invariant stub may omit PVT, but it remains byte- and unit-bound.
    """
    rows = PR.discover_pad_liberty_rosters(pdk_root, pdk, context=context)
    if not rows:
        raise Refusal(
            "IO_TIMING_SCENE_UNDECLARED",
            "the selected PDK declares no PAD_LIBS corner-to-model roster")
    discovered_set = {str(path) for path in discovered}
    pdk_tree = Path(pdk_root) / pdk
    required = sorted(set(str(master) for master in required_masters if master))
    scenes: Dict[str, object] = {}
    for label, core_raw in sorted(timing_scenes.items()):
        core_path = Path(str(core_raw))
        core = _timing_model_record(core_path, pdk_tree)
        core_pvt = _condition_tuple(core)
        if core_pvt is None:
            raise Refusal(
                "IO_TIMING_CORE_PVT_UNDECLARED",
                f"active core scene {label} ({core_path}) does not declare "
                "one complete process/voltage/temperature condition")
        accepted: List[Dict[str, object]] = []
        declines: List[str] = []
        for row in rows:
            if row.get("refusal") or not PR.pad_liberty_pattern_matches(
                    str(row.get("pattern") or ""), str(core_path)):
                continue
            paths = [Path(str(value)) for value in (row.get("paths") or [])]
            if not paths:
                declines.append(f"{row.get('config')}:{row.get('line')}: empty roster")
                continue
            outside = sorted(str(path) for path in paths
                             if str(path) not in discovered_set)
            if outside:
                declines.append(
                    f"{row.get('config')}:{row.get('line')}: roster paths are "
                    f"outside discovered selected-library views: {outside}")
                continue
            try:
                models = [_timing_model_record(path, pdk_tree) for path in paths]
            except Refusal as exc:
                declines.append(str(exc))
                continue
            bad_pvt = []
            partial_pvt = []
            for model in models:
                condition = model.get("selected_condition") or {}
                stated = [condition.get(key) for key in
                          ("process", "voltage", "temperature")]
                model_pvt = _condition_tuple(model)
                if model_pvt is not None and model_pvt != core_pvt:
                    bad_pvt.append((model["path"], model_pvt))
                elif model_pvt is None and any(value is not None for value in stated):
                    partial_pvt.append(model["path"])
            if bad_pvt or partial_pvt:
                declines.append(
                    f"{row.get('config')}:{row.get('line')}: incompatible "
                    f"PVT models={bad_pvt}, partial={partial_pvt}")
                continue
            owners = {master: [str(model["path"]) for model in models
                               if master in (model.get("cell_masters") or [])]
                      for master in required}
            wrong_population = {master: paths for master, paths in owners.items()
                                if len(paths) != 1}
            if wrong_population:
                declines.append(
                    f"{row.get('config')}:{row.get('line')}: reachable master "
                    f"population is not exactly one model each: {wrong_population}")
                continue
            config_path = Path(str(row["config"]))
            accepted.append({
                "selection_pattern": row["pattern"],
                "selection_source": {
                    "path": str(config_path), "line": row["line"],
                    "pdk_relative_path": _pdk_relative_identity(
                        config_path, pdk_tree),
                    "sha256": _sha256(config_path),
                },
                "core": core,
                "models": models,
                "reachable_master_owners": owners,
            })
        unique: Dict[Tuple[str, ...], Dict[str, object]] = {}
        for candidate in accepted:
            key = tuple(str(model["path"]) for model in candidate["models"])
            unique.setdefault(key, candidate)
        if len(unique) != 1:
            raise Refusal(
                "IO_TIMING_SCENE_AMBIGUOUS" if unique else
                "IO_TIMING_SCENE_UNRESOLVED",
                f"active core scene {label} selected {len(unique)} compatible "
                f"PAD_LIBS roster(s); declines: {'; '.join(declines[:8])}")
        scenes[str(label)] = next(iter(unique.values()))
    return {
        "schema": "io-timing-scene-receipt-v1",
        "producer": PROGRAM,
        "pdk": str(pdk),
        "pdk_tree": str(pdk_tree),
        "required_masters": required,
        "scenes": scenes,
    }


def output_enable_bindings(project: Path, directions: Dict[str, str],
                           pin_roles: dict, cells: dict) -> dict:
    """Read pin-to-net bindings from the existing L9 pad instance table."""
    from l_doc_consumer_contract import l_doc_fields, load_l_doc

    _, document = load_l_doc(project, "L9")
    bindings = {}
    for row in l_doc_fields(document).get("pad_instances") or []:
        connections = row.get("connections") or {}
        terminal = row.get("terminal")
        port = connections.get(terminal)
        if directions.get(port) != "output":
            continue
        master = row.get("master")
        roles = pin_roles.get(master, {})
        pins = cells.get(master, {})
        driver = PR._product_literals(pins.get(terminal, {}).get("function"))
        controls = {pin: net for pin, net in connections.items()
                    if pin != terminal and not (net == port and driver == [(False, pin)]
                                                and pins.get(pin, {}).get("direction") == "input")
                    and roles.get(pin, ("", ""))[1] not in {"POWER", "GROUND"}}
        if not controls:
            continue
        if port in controls.values():
            raise Refusal("EXPOSED_OUTPUT_SPLIT_INVALID",
                          f"{port}: output enable aliases the pad data port")
        if port in bindings or any(directions.get(net) != "output" for net in controls.values()):
            raise Refusal("EXPOSED_OUTPUT_SPLIT_INVALID",
                          f"{port}: enable binding must name a unique pad and an RTL output")
        sense = row.get("output_enable_sense")
        if sense not in ("release-high", "enable-high"):
            raise Refusal("EXPOSED_OUTPUT_SPLIT_INVALID",
                          f"{port}: L9 output_enable_sense must declare release-high or enable-high")
        bindings[port] = (master, terminal, connections, controls, sense)
    return bindings


def bind_output_enable(port: str, pins: dict, faces: PR.PadFaces, binding: tuple) -> dict:
    _, terminal, connections, controls, sense = binding
    tri = PR._product_literals(pins.get(terminal, {}).get("three_state"))
    if (faces.refused or faces.terminal != terminal
            or connections.get(faces.core_pin) != port or not tri
            or len(tri) != 1 or set(controls) != {tri[0][1]}
            or tri[0][1] in {terminal, faces.core_pin}
            or pins.get(tri[0][1], {}).get("direction") != "input"):
        raise Refusal("NO_PAD_MASTER_FOR_DIRECTION",
                      f"{port}: L9 pad binding needs a compatible Liberty enable input")
    negated, pin = tri[0]
    faces.ties.pop(pin)
    faces.reasons.pop(pin)
    # Liberty says when the pad is high impedance, so compare release senses.
    return {pin: (controls[pin], negated != (sense == "enable-high"))}


def _declared_pad_masters(project: Path, nets: List[str]) -> Dict[str, str]:
    """Port -> master from L1 tables stating "Signal" and "Required master"."""
    path = project / "phase1/generated_docs/L1_DATASHEET.json"
    try:
        tables = json.loads(path.read_text()).get("comparison_tables") or []
    except (OSError, ValueError):
        return {}
    rows = [row for table in tables if isinstance(table, dict)
            and {"Signal", "Required master"} <= set(table.get("headers") or [])
            for row in table.get("rows") or [] if isinstance(row, dict)]
    masters: Dict[str, str] = {}
    for row in rows:
        signal, master = str(row.get("Signal", "")), str(row.get("Required master", ""))
        net = _bind_side_names(project, {"": [signal]}, nets)[""][0]
        if net not in nets or not master or masters.get(net, master) != master:
            raise Refusal("DECLARED_PAD_MASTER_UNRESOLVED",
                          f"L1 requires master {master!r} for signal {signal!r}, "
                          "which does not resolve to one port and one master")
        masters[net] = master
    return masters


def _bind_side_names(project: Path, side_ports: Dict[str, List[str]],
                     nets: List[str]) -> Dict[str, List[str]]:
    """Name each placed pad by its port: exact, declared pad_signal_map, then case."""
    import _submission_template as st
    import _tapeout_declaration as declaration

    declared: Dict[str, str] = {}
    path = project / st.DESIGN_ANSWERS_REL
    if path.is_file():
        doc, error = declaration.load(path)
        value = declaration.answer(doc, "pad_signal_map") if doc and not error else None
        declared = value if isinstance(value, dict) else {}
    folded: Dict[str, List[str]] = {}
    for net in nets:
        folded.setdefault(net.casefold(), []).append(net)

    def bind(name: str) -> str:
        if name in nets:
            return name
        if name in declared:
            if declared[name] not in nets:
                raise Refusal("SIDE_NAMES_UNKNOWN_PORT",
                              f"answers.pad_signal_map binds {name} to "
                              f"{declared[name]!r}, which the port list does not declare")
            return declared[name]
        same = folded.get(name.casefold(), [])
        return same[0] if len(same) == 1 else name

    return {side: [bind(name) for name in names] for side, names in side_ports.items()}


def run(project: Path, pdk_root: Optional[str], pdk: Optional[str],
        power_net: Optional[str] = None, ground_net: Optional[str] = None,
        tie_high_cell: Optional[str] = None,
        tie_high_pin: Optional[str] = None,
        tie_low_cell: Optional[str] = None,
        tie_low_pin: Optional[str] = None,
        tie_liberty: Optional[str] = None,
        supply_plan: Optional[Dict[str, object]] = None,
        pad_connect_layers: Optional[Sequence[str]] = None,
        timing_scenes: Optional[Dict[str, str]] = None,
        *, floorplan_odb: Optional[Path] = None,
        native_config: Optional[Dict[str, object]] = None,
        tech_lefs: Sequence[Path] = (),
        ) -> Tuple[int, Dict[str, object]]:
    # Name the run and its files independently of the container's bind mount.
    rec: Dict[str, object] = {"program": PROGRAM, "verdict": "REFUSE",
                              "findings": [], "project": project.name}

    placement, params, unreadable, scanned = LPP.read_project_placement(project)
    rec["documents_scanned"] = scanned
    rec["documents_unreadable"] = unreadable
    if unreadable:
        raise Refusal("L_DOC_UNREADABLE",
                      "a design document could not be read, and 'I could not "
                      "read it' must not be reported as 'it said nothing': "
                      + "; ".join(f"{u['file']}: {u['reason']}"
                                  for u in unreadable))
    if placement is None:
        raise Unavailable("NO_PAD_PLACEMENT",
                          "no design document states a pad placement, so "
                          "there is no partition to instantiate")
    rec["pad_placement"] = placement.as_dict()
    def model_inputs():
        return io_model_context(native_config, pdk_root=pdk_root, pdk=pdk)

    if not placement.delegates_io_library_to_pdk:
        raise Refusal("IO_LIBRARY_NOT_DELEGATED",
                      "the design's pad-placement section does not delegate "
                      "the IO cell type to the PDK, so this producer will not "
                      "choose one on its behalf")

    ports, not_implemented = _drop_unimplemented_optional_ports(
        project, _read_top_ports(project))
    selected_core = _implemented_core_ports(project)
    splits, rejected_splits = LPP.accepted_exposed_output_splits(
        project, selected_core[1] if selected_core else None)
    if rejected_splits:
        rec["exposed_output_splits_rejected"] = rejected_splits
        raise Refusal("EXPOSED_OUTPUT_SPLIT_INVALID",
                      "a declared extra output is not a same-width output "
                      "of the selected core and L9 carrier: "
                      + json.dumps(rejected_splits, sort_keys=True))
    if splits:
        implemented_by_name = {str(p["name"]): p for p in selected_core[1]}
        for _carrier, targets in splits:
            for name in sorted(targets):
                width = int(implemented_by_name[name]["width"])
                ports.append({"name": name, "direction": "output",
                              "mode": "output", "width": width,
                              "msb": width - 1, "lsb": 0,
                              "evidence": "phase2/stage1/rtl/SOURCE_MANIFEST.json",
                              "extraction_strategy": "authored_manifest_exposed_output"})
        rec["exposed_output_splits"] = [
            {"l9": sorted(carrier), "rtl": sorted(targets)}
            for carrier, targets in splits]
    optional_absent = [d for d in not_implemented if d.get("optional") is True]
    doc_only_absent = [d for d in not_implemented if d not in optional_absent]
    if optional_absent:
        rec["optional_ports_not_implemented"] = optional_absent
    if doc_only_absent:
        rec["doc_ports_not_implemented"] = doc_only_absent
    rec["functional_top_port_count"] = len(ports)
    test_ports, test_sides, test_record = _declared_test_access(project, ports)
    functional_ports = ports
    ports = ports + test_ports
    rec["top_port_count"] = len(ports)
    if test_record is not None:
        rec["test_access"] = test_record
    rec["scan_interface"] = _check_scan_interface(project, ports, test_access=test_record)

    side_ports, unresolved = LPP.expand_side_ports(placement, params)
    if unresolved:
        raise Refusal("PARTITION_UNRESOLVED",
                      "the pad placement names signal token(s) whose bit "
                      f"range does not resolve from a declared parameter: "
                      f"{sorted(unresolved)}")

    # A DECLARED RENAME CARRIES ITS GROUP'S SIDE (D2): the hand-authored
    # SOURCE_MANIFEST pairs, read by the same function step 2 reads them with.
    # Only a pair phase 2's spec_conformance_check would accept counts
    # (`accept_renames`); a rejected one is recorded with its reasons.
    renames, rejected_renames = LPP.accepted_renames(
        project, selected_core[1] if selected_core else None)
    side_ports, unresolved = LPP.expand_renamed_side_ports(
        placement, params, functional_ports, renames + splits,
        exact_carriers=LPP.input_delegated_rename_names(project, renames + splits))
    if renames:
        rec["renamed_interfaces"] = [
            {"l9": sorted(l9), "rtl": sorted(rtl)} for l9, rtl in renames]
    # A refusal below names the rejected pairs too: they are why a group or
    # a port the author meant to place has no side.
    rename_evidence = ({"renamed_interfaces_rejected": rejected_renames}
                       if rejected_renames else None)
    if rejected_renames:
        rec["renamed_interfaces_rejected"] = rejected_renames
    grouped, group_records = _resolve_declared_pad_groups(
        placement, functional_ports, renames=renames + splits, params=params)
    if group_records:
        rec["pad_group_resolution"] = group_records
    unresolved_groups = [r for r in group_records if not r["resolved_nets"]]
    if unresolved_groups:
        raise Refusal(
            "PAD_GROUP_UNRESOLVED",
            "the pad placement names group(s) which match no complete "
            "identifier in the design's own top-level port list: "
            + "; ".join(
                f"{r['side']}={r['statement']!r}" for r in unresolved_groups),
            rename_evidence)
    for side, group_nets in grouped.items():
        side_ports.setdefault(side, []).extend(group_nets)

    for side, test_nets in test_sides.items():
        side_ports.setdefault(side, []).extend(test_nets)

    implemented_directions = {p["name"]: p["direction"]
                              for p in selected_core[1]} if selected_core else {}
    nets: List[str] = []
    direction_of: Dict[str, str] = {}
    for p in ports:
        d = implemented_directions.get(p["name"]) or str(p.get("direction") or p.get("mode") or "").lower()
        for net in _bit_names(p):
            nets.append(net)
            direction_of[net] = d

    side_ports = _bind_side_names(project, side_ports, nets)
    placed = [n for side in side_ports.values() for n in side]
    dupes = sorted({n for n in placed if placed.count(n) > 1})
    if dupes:
        raise Refusal("PORT_ON_TWO_SIDES",
                      f"the pad placement puts {dupes} on more than one edge")
    missing = [n for n in nets if n not in placed]
    if missing:
        raise Refusal("PORT_WITHOUT_A_SIDE",
                      f"{len(missing)} top-level net(s) are on no edge, and a "
                      f"chip-top that drops a port is a different design: "
                      f"{missing[:8]}", rename_evidence)
    stray = [n for n in placed if n not in direction_of]
    if stray:
        raise Refusal("SIDE_NAMES_UNKNOWN_PORT",
                      f"the pad placement names net(s) the design's port list "
                      f"does not declare: {stray[:8]}")

    lefs = PR.discover_io_lefs(pdk_root, pdk)
    if not lefs:
        raise Unavailable("NO_IO_LIBRARY",
                          "the selected PDK tree ships no IO cell LEF, so no "
                          "pad master exists to instantiate")
    macro_sources: Dict[str, List[Path]] = {}
    pin_roles: Dict[str, Dict[str, Tuple[str, str]]] = {}
    pin_role_conflicts: Dict[str, List[str]] = {}
    pin_ports: Dict[str, Dict[str, List[Tuple[str, Tuple[
        float, float, float, float]]]]] = {}
    source_classes, source_sizes = [], []
    for lef in lefs:
        classes, sizes = {}, {}
        with PR.lef_database([lef], tech_lefs) as database:
            for library in database.getLibs():
                units = database.getTech().getDbUnitsPerMicron()
                for master in library.getMasters():
                    name = master.getName()
                    macro_sources.setdefault(name, []).append(lef)
                    classes[name] = master.getType().replace("_", " ", 1)
                    sizes[name] = (master.getWidth() / units, master.getHeight() / units)
                    roles = {terminal.getName(): (
                        terminal.getIoType(), terminal.getSigType())
                        for terminal in master.getMTerms()}
                    if name in pin_roles and pin_roles[name] != roles:
                        pin_role_conflicts.setdefault(name, []).extend(
                            str(x) for x in macro_sources[name])
                    else:
                        pin_roles[name] = roles
                    if tech_lefs:
                        master_ports = {terminal.getName(): [
                            (shape.getTechLayer().getName(), (
                                shape.xMin() / units, shape.yMin() / units,
                                shape.xMax() / units, shape.yMax() / units))
                            for pin in terminal.getMPins() for shape in pin.getGeometry()
                            if shape.getTechLayer() is not None]
                            for terminal in master.getMTerms()}
                        master_ports = {pin: shapes for pin, shapes in master_ports.items() if shapes}
                        if master_ports:
                            pin_ports.setdefault(name, master_ports)
        source_classes.append(classes)
        source_sizes.append(sizes)
    classes, class_conflicts = _srm.merge_source_records(source_classes, on_conflict="richer")
    sizes, size_conflicts = _srm.merge_source_records(source_sizes, on_conflict="richer")
    if class_conflicts or size_conflicts:
        rec["io_library_lef_conflicts"] = {
            "macro_class": class_conflicts, "macro_size": size_conflicts,
            "policy": "richer",
            "note": ("two IO LEFs describe the same macro differently; the "
                     "fuller description is kept and the disagreement is "
                     "reported rather than decided by discovery order")}
    if pin_role_conflicts:
        rec["io_library_pin_role_conflicts"] = {
            master: sorted(set(paths))
            for master, paths in sorted(pin_role_conflicts.items())}
    rec["io_library_lefs"] = [str(p) for p in lefs]
    rec["io_master_count"] = len(classes)

    cfgs = PR.discover_io_library_configs(pdk_root, pdk, context=native_config)
    decls = PR.PdkDeclarations(cfgs, masters=sizes, context=native_config)
    rec["pdk_declared"] = {k: v for k, v in decls.values.items()}
    rec["pdk_declared_sources"] = dict(decls.sources)
    edge_um, edge_source = _effective_pad_edge_spacing(project, decls)
    rec["effective_pad_edge_spacing"] = {
        "value_um": edge_um,
        "source": edge_source,
    }

    prefix = library_prefix(decls)
    rec["io_library_prefix"] = prefix
    rec["io_library_prefix_basis"] = (
        "the library of the corner master the PDK's own config names "
        f"({decls.values.get('PAD_CORNER')!r} from "
        f"{decls.sources.get('PAD_CORNER', '?')})"
        if prefix else
        "the PDK names no corner master, so master selection is not scoped "
        "to one library")

    terminals = io_terminals(cfgs, prefix, context=native_config)
    rec["io_terminals"] = terminals

    chosen: Dict[str, Dict[str, object]] = {}
    ordered: Dict[str, List[str]] = {}
    declared_masters = _declared_pad_masters(project, nets)
    lib_paths = PR.discover_io_liberty(pdk_root, pdk)
    lib_cells, lib_conflicts = merge_liberty_pad_cells(lib_paths)
    switched = output_enable_bindings(project, direction_of, pin_roles, lib_cells)
    for side in SIDES:
        ordered[side] = []
        for net in side_ports.get(side, []):
            inst = instance_name(net)
            if inst in chosen:
                raise Refusal("INSTANCE_NAME_COLLISION",
                              f"two ports map to instance {inst!r}")
            declines: List[str] = []
            if net in switched:
                master = switched[net][0]
                cls, fallback = classes.get(master), False
                if cls != "PAD INOUT" or declared_masters.get(net, master) != master:
                    raise Refusal("DECLARED_PAD_MASTER_UNRESOLVED",
                                  f"{net}: L9 output-enable binding requires its PAD INOUT master")
            elif net in declared_masters:
                master, cls, fallback = declared_masters[net], classes.get(declared_masters[net]), False
                if cls is None:
                    raise Refusal("DECLARED_PAD_MASTER_UNKNOWN",
                                  f"{net} requires {master}, which the IO library does not define")
            else:
                master, cls, fallback = _select_master(
                    direction_of[net], classes, sizes, prefix,
                    terminals, declines)
            chosen[inst] = {"port": net, "master": master,
                            "chosen_for_class": cls,
                            "terminal": terminals.get(master, "PAD"),
                            "terminal_from_pdk": master in terminals,
                            "direction": direction_of[net],
                            "class_fallback": fallback,
                            "selection_declines": declines}
            ordered[side].append(inst)

    # Supply cells are PHYSICAL-DESIGN freedom, not logical input ports.  The
    # runner opts in only after it has derived exactly one power and one ground
    # rail from the same PDK used by PDN generation.  Both must be present: a
    # one-polarity supply plan is an electrical open and is refused.
    supply_ports: List[str] = []
    if bool(power_net) != bool(ground_net):
        raise Refusal("SUPPLY_RAIL_PAIR_INCOMPLETE",
                      "power_net and ground_net must be supplied together")
    if power_net and ground_net:
        if power_net == ground_net:
            raise Refusal("SUPPLY_RAILS_COLLIDE",
                          "the derived power and ground rail have one name")
        conflicted = sorted(set(pin_role_conflicts) & {
            m for m, cls in classes.items() if cls.upper() == "PAD POWER"})
        if conflicted:
            raise Refusal(
                "SUPPLY_PAD_PIN_ROLE_CONFLICT",
                "the supply candidates disagree across LEFs: "
                + ", ".join(conflicted))
        ring_file = project / "phase3/stage3/pnr/io_power_ring_plan.json"
        ring_implementation = None
        if ring_file.is_file():
            try:
                ring_implementation = json.loads(ring_file.read_text())
            except (OSError, ValueError) as exc:
                raise Refusal("RING_IMPLEMENTATION_INVALID", f"cannot read {ring_file}: {exc}") from exc
            rec["ring_implementation_source"] = {"path": str(ring_file), "sha256": _sha256(ring_file)}
        model_context = (model_inputs() if (ring_implementation or {}).get("connector_masters")
                         else ([], [], []))

        def io_libraries():
            from libparse import LibertyParser
            libraries = []
            for path in PR.discover_io_liberty(pdk_root, pdk):
                with path.open(encoding="utf8", errors="replace") as stream:
                    libraries.append(LibertyParser(stream).ast)
            return libraries

        def active_core_library():
            from libparse import LibertyParser
            if tie_liberty and Path(str(tie_liberty)).is_file():
                with Path(str(tie_liberty)).open(encoding="utf8", errors="replace") as stream:
                    return LibertyParser(stream).ast
            return None

        track_measure, track_gap = ring_track_measurer(
            gds_paths=[Path(str(p)) for p in ((native_config or {}).get("PAD_GDS")
                                              or PR.discover_io_gds(pdk_root, pdk))],
            layer_map=klayout_layer_map(native_config, pdk_root, pdk),
            tech_lefs=list(tech_lefs), fillers=list(decls.values.get("PAD_FILLERS") or []),
            sizes=sizes, pin_ports=pin_ports, pin_roles=pin_roles)
        if track_gap:
            rec["ring_tracks_not_measured"] = track_gap
        pair, plan, _core_v = resolve_supply_pad_pair(
            classes, sizes, pin_roles, prefix, power_net, ground_net,
            macro_sources, terminals,
            liberty_libraries=io_libraries,
            netlist_texts=lambda: [x.read_text(errors="replace") for x in
                                   PR.discover_io_netlists(pdk_root, pdk)],
            core_library=active_core_library,
            core_liberty=str(tie_liberty or ""),
            ring_implementation=ring_implementation,
            verilog_models=model_context[0],
            verilog_defines=model_context[1],
            verilog_include_dirs=model_context[2],
            ring_track_joins=track_measure,
            ring_members=sorted({str(entry["master"]) for entry in chosen.values()}),
            ring_fillers=list(decls.values.get("PAD_FILLERS") or []))
        if _core_v is not None:
            rec["supply_core_voltage"] = _core_v
        if track_gap and "core_rails_on_ring" in plan and "ring_track_joins" not in plan:
            plan["ring_tracks_not_measured"] = track_gap
        require_bonded_ring_rails(plan)
        supply_group = (pair + list(plan.get("supplemental_supply_pads") or [])
                       + list(plan.get("ring_connectors") or []))
        connect_bonded_ring_rails(supply_group, plan, pin_roles,
                                  power_net, ground_net, signal_pads=list(chosen.values()))
        rotations, rotation_basis = _rotations(cfgs, native_config)
        strap_reach = _supply_pad_strap_reach(pair, pin_ports, sizes,
                                              pad_connect_layers, rotations)
        # Without a measured current, one pair is the exploration baseline.
        # A same-run PSM plan may request more; it is never an input-side pad
        # assignment and it never changes the signal instances or their order.
        side_widths = {
            side: sum(sizes.get(str(chosen[i]["master"]), (0.0, 0.0))[0]
                      for i in ordered[side])
            for side in SIDES}
        pair_count = 1
        if supply_plan is not None:
            if (supply_plan.get("verdict") != "PLANNED"
                    or not isinstance(supply_plan.get("pair_count"), int)
                    or supply_plan["pair_count"] < 1
                    or not supply_plan.get("subject_def_sha256")):
                raise Refusal("SUPPLY_ENTRY_PLAN_INVALID",
                              "the measured-current supply plan lacks a positive count or subject")
            pair_count = int(supply_plan["pair_count"])
        pair_width = sum(sizes[str(entry["master"])][0]
                         for entry in supply_group)
        supply_placement: Dict[str, List[List[str]]] = {s: [] for s in SIDES}
        if supply_plan is None:
            side = min(SIDES, key=lambda s: (side_widths[s], SIDES.index(s)))
            allocation = [side]
        else:
            die = float(supply_plan.get("die_side_um") or 0)
            corner_size = sizes.get(str(decls.values.get("PAD_CORNER")), (0, 0))
            edge = edge_um
            if not (die > 2 * (max(corner_size) + edge) and pair_width > 0):
                raise Refusal("SUPPLY_ENTRY_NO_LEGAL_SITE",
                              "die, corner, edge, or supply-master geometry is absent")
            # The first pass has already written the floorplan DEF. Reuse its
            # DBU scale, and the ring producer's site-grid/filler rules, when
            # the measured-current plan changes the supply population.
            floorplan = project / PR.FLOORPLAN_DEF_REL
            if not floorplan.is_file():
                raise Refusal("SUPPLY_ENTRY_FLOORPLAN_MISSING",
                              f"requested_pairs={pair_count}, die_side_um={die:g}; "
                              "the preceding PnR pass wrote no floorplan DEF at "
                              f"{PR.FLOORPLAN_DEF_REL} in this run")
            current = native_config or {}
            corner = current.get("DEFAULT_CORNER", "")
            technology = [Path(path) for pattern, path in (current.get("TECH_LEFS") or {}).items()
                          if fnmatch.fnmatchcase(corner, pattern)]
            libraries = [Path(path) for key in ("CELL_LEFS", "PAD_LEFS", "EXTRA_LEFS", "MACRO_LEFS")
                         for path in current.get(key) or []]
            for macro in (current.get("MACROS") or {}).values():
                libraries.extend(Path(path) for path in (
                    macro.get("lef") if isinstance(macro, dict) else macro.lef) or [])
            try:
                with PR.def_block(floorplan, odb_path=floorplan_odb,
                                  tech_lefs=technology, lefs=libraries) as block:
                    units = block.getDefUnits()
                    scale = units / block.getDbUnitsPerMicron()
                    box = block.getDieArea()
                    prior_box = tuple(round(coordinate * scale) for coordinate in (
                        box.xMin(), box.yMin(), box.xMax(), box.yMax()))
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                raise Refusal("SUPPLY_ENTRY_FLOORPLAN_UNREADABLE",
                              f"{PR.FLOORPLAN_DEF_REL}: {exc}") from exc
            if any(abs(span - round(die * units)) > 1 for span in
                   (prior_box[2] - prior_box[0],
                    prior_box[3] - prior_box[1])):
                raise Refusal("SUPPLY_ENTRY_DIE_MISMATCH",
                              f"requested_pairs={pair_count}, plan_die_um={die:g}, "
                              f"prior_floorplan_die_um={[(prior_box[2] - prior_box[0]) / units, (prior_box[3] - prior_box[1]) / units]}")
            library = PR.IoLibrary(
                lefs, cfgs, tech_lefs=tech_lefs, context=native_config)
            site = library.resolve_site(str(decls.values.get("PAD_SITE_NAME") or ""))
            if not site or not site.get("size") or site.get("class") != "PAD":
                raise Refusal("SUPPLY_ENTRY_SITE_UNRESOLVED",
                              f"PAD_SITE_NAME={decls.values.get('PAD_SITE_NAME')!r} "
                              "has no PAD-class site width in the selected IO library")
            site_w = int(round(float(site["size"][0]) * units))
            filler_names = decls.values.get("PAD_FILLERS") or []
            filler_widths = [int(round(sizes[name][0] * units))
                             for name in filler_names if name in sizes]
            legal: Dict[str, List[int]] = {}
            final_widths: Dict[str, Dict[int, int]] = {}
            uniform_site_counts: Dict[str, Dict[int, bool]] = {}
            for side in SIDES:
                corner = corner_size[0] if side in ("S", "N") else corner_size[1]
                available = int(round((die - 2 * (corner + edge)) * units))
                base_widths = [int(round(sizes[str(chosen[i]["master"])][0] * units))
                               for i in ordered[side]]
                supply_widths = [int(round(sizes[str(entry["master"])][0] * units))
                                 for entry in supply_group]
                legal[side] = []
                final_widths[side] = {}
                uniform_site_counts[side] = {}
                for count in range(pair_count + 1):
                    widths = base_widths + supply_widths * count
                    total = sum(widths)
                    centered = True
                    if not widths:
                        good = PR.gap_is_fillable(available, filler_widths)
                    else:
                        spacing = PR.side_spacing(total, len(widths),
                                                  available, site_w, units=units)
                        good = False
                        if spacing is not None:
                            between, start = spacing
                            end = available - total - between * (len(widths) - 1) - start
                            site_between = ((available - total) // (len(widths) + 1) // site_w) * site_w
                            site_remainder = available - total - site_between * (len(widths) - 1)
                            centered = site_remainder % (2 * site_w) == 0
                            good = all(PR.gap_is_fillable(gap, filler_widths)
                                       for gap in (between, start, end))
                    if good:
                        legal[side].append(count)
                        final_widths[side][count] = total
                        uniform_site_counts[side][count] = centered
            # Search complete legal side counts; a greedy pair-at-a-time move
            # can get stuck when count+1 is illegal but count+2 is legal.
            states = {0: ()}
            for side in SIDES:
                next_states = {}
                for used, counts in states.items():
                    for count in legal[side]:
                        total = used + count
                        if total > pair_count:
                            continue
                        candidate = counts + (count,)
                        old = next_states.get(total)
                        def rank(values):
                            widths = [final_widths[s][n]
                                      for s, n in zip(SIDES[:len(values)], values)]
                            # Preserve populations that can divide the site
                            # budget evenly before native micron truncation.
                            # This only ranks choices; every native choice stays legal.
                            asymmetric = sum(not uniform_site_counts[s][n]
                                             for s, n in zip(SIDES[:len(values)], values))
                            return (asymmetric, max(widths), sum(w * w for w in widths), values)
                        if old is None or rank(candidate) < rank(old):
                            next_states[total] = candidate
                states = next_states
            selected = states.get(pair_count)
            if selected is None:
                raise Refusal(
                    "SUPPLY_ENTRY_RING_GEOMETRY_INFEASIBLE",
                    f"requested_pairs={pair_count}, die_side_um={die:g}, "
                    f"pair_width_um={pair_width:g}, site_width_um="
                    f"{site_w / units:g}, legal_pair_counts_by_side={legal}; "
                    "no assignment passes pad-ring width, corner-site and "
                    "declared-filler rules")
            allocation = [side for side, count in zip(SIDES, selected)
                          for _ in range(count)]
        supply_instances: List[str] = []
        for index, side in enumerate(allocation):
            group = []
            for entry in supply_group:
                suffix = "" if pair_count == 1 else f"_{index}"
                inst = f"u_pad_supply_{entry['kind']}{suffix}"
                if inst in chosen:
                    raise Refusal("INSTANCE_NAME_COLLISION",
                                  f"supply pad maps to existing {inst!r}")
                chosen[inst] = dict(entry)
                supply_instances.append(inst)
                group.append(inst)
            supply_placement[side].append(group)
        for side in SIDES:
            signals = ordered[side]
            groups = supply_placement[side]
            if not groups:
                continue
            # Preserve the relative signal order while distributing entries.
            buckets = [[] for _ in range(len(signals) + 1)]
            for n, group in enumerate(groups):
                buckets[(n * len(buckets)) // len(groups)].extend(group)
            ordered[side] = [item for n, signal in enumerate(signals)
                             for item in [*buckets[n], signal]] + buckets[-1]
        supply_ports = list(dict.fromkeys(
            str(entry["port"]) for entry in supply_group if entry.get("is_supply_pad")))
        source_file = (Path(pdk_root) / str(pdk) / "SOURCES"
                       if pdk_root and pdk else None)
        plan.update({
            "placement_side": allocation[0] if pair_count == 1 else None,
            "placement_basis": ("minimum pair on shortest signal edge" if pair_count == 1
                                else "measured-current pairs balanced across legal sides; signal order retained"),
            "pad_strap_reach": strap_reach,
            "pair_count": pair_count,
            "pairs_by_side": {s: len(supply_placement[s]) for s in SIDES},
            "measured_supply_entry_plan": supply_plan,
            "signal_width_before_um": side_widths,
            "instances": supply_instances,
            "pdk_sources": ({"path": str(source_file),
                             "sha256": _sha256(source_file),
                             "text": source_file.read_text(errors="replace").strip()}
                            if source_file and source_file.is_file() else None),
        })
        rec["power_pad_plan"] = plan

    # ── THE PAD CELL'S TWO FACES ──────────────────────────────────────────
    # The core connects to the pad's CORE-SIDE pin and the port net terminates
    # on the bond terminal alone. Both faces, and every auxiliary tie, are
    # derived from the IO library's own Liberty — see `PR.pad_cell_faces`.
    # A master whose faces cannot be derived keeps the shape it had, and the
    # reason is recorded against the port BY NAME.
    declared_aux = declared_aux_levels(
        [project / f for f in (rec.get("documents_scanned") or [])])
    rec["io_library_liberty"] = [str(x) for x in lib_paths]
    if timing_scenes is not None:
        if not pdk_root or not pdk:
            raise Refusal("IO_TIMING_PDK_UNRESOLVED",
                          "timing scenes were supplied without a selected PDK tree")
        rec["io_timing_scene_receipt"] = bind_io_timing_scenes(
            str(pdk_root), str(pdk), timing_scenes,
            [str(value.get("master") or "") for value in chosen.values()],
            lib_paths, context=native_config)
    faces_refused: Dict[str, str] = {}
    aux_defaulted: List[Dict[str, object]] = []
    aux_declared: List[Dict[str, object]] = []
    for inst, rc in chosen.items():
        if rc.get("is_supply_pad") or rc.get("is_ring_connector"):
            continue
        port = str(rc["port"])
        master = str(rc["master"])
        if rc["direction"] == "inout":
            raise Refusal("EXPOSED_OUTPUT_SPLIT_INVALID",
                          f"{port}: RTL inout needs a split data and enable binding")
        if port in switched and (master not in lib_cells or master in lib_conflicts):
            raise Refusal("NO_PAD_MASTER_FOR_DIRECTION",
                          f"{port}: no unambiguous pad Liberty for the enable binding")
        if not lib_paths:
            faces_refused[inst] = (
                "the PDK ships no Liberty view for this IO library, so which "
                "pin faces the core is not readable and is not guessed")
            continue
        if master in lib_conflicts:
            faces_refused[inst] = lib_conflicts[master]
            continue
        if master not in lib_cells:
            faces_refused[inst] = (
                f"the IO library's Liberty declares no cell {master!r}, so "
                f"its faces are unknown")
            continue
        core_power_pins = sorted(pin for pin, net in
                                 (rc.get('power_connections') or {}).items()
                                 if net == (rec.get('power_pad_plan') or {}).get('power_net'))
        faces = PR.pad_cell_faces(lib_cells[master], str(rc["direction"]),
                                  declared_aux.get(str(rc["port"])),
                                  master=master,
                                  **({'core_power_pins': core_power_pins}
                                     if core_power_pins else {}))
        if port in switched:
            rc["enable_connections"] = bind_output_enable(port, lib_cells[master], faces, switched[port])
        if faces.refused:
            faces_refused[inst] = faces.refused
            continue
        rc["terminal"] = faces.terminal
        rc["core_pin"] = faces.core_pin
        rc["ties"] = dict(faces.ties)
        rc["tie_reasons"] = dict(faces.reasons)
        rc["local_tie_sources"] = _local_pad_tie_sources(
            lib_cells[master], faces.ties, rc.get("power_connections") or {})
        for pin, level in sorted(faces.ties.items()):
            entry = {"instance": inst, "port": rc["port"], "pin": pin,
                     "level": level, "reason": faces.reasons.get(pin, "")}
            (aux_defaulted if faces.reasons.get(pin, "").startswith("DEFAULTED")
             else aux_declared).append(entry)
    rec["core_side_refusals"] = faces_refused
    rec["aux_pins_defaulted"] = aux_defaulted
    rec["aux_pins_tied_by_derivation"] = aux_declared
    rec["aux_pins_declared_by_design"] = sorted(declared_aux)
    tie_cells = {
        1: {"master": str(tie_high_cell or ""),
            "pin": str(tie_high_pin or "")},
        0: {"master": str(tie_low_cell or ""),
            "pin": str(tie_low_pin or "")},
    }
    aux_signals, used_ties = _auxiliary_pin_signal_connections(
        chosen, tie_cells, liberty=str(tie_liberty or ""))
    rec["aux_pin_signal_connections"] = [
        {"instance": inst, "port": chosen[inst].get("port"), "pin": pin,
         "level": int(dict(chosen[inst].get("ties") or {})[pin]),
         "net": net,
         "tie_instance": used_ties[(inst, pin)]["instance"],
         "tie_master": used_ties[(inst, pin)]["master"],
         "tie_pin": used_ties[(inst, pin)]["pin"]}
        for inst, pins in sorted(aux_signals.items())
        for pin, net in sorted(pins.items())
    ]
    rec["aux_tie_cells"] = [
        dict(tie) for _endpoint, tie in sorted(used_ties.items())
        if tie.get("source") != "pad"]
    rec["aux_pad_local_tie_sources"] = [
        dict(tie) for _endpoint, tie in sorted(used_ties.items())
        if tie.get("source") == "pad"]
    if used_ties:
        liberty_path = Path(str(tie_liberty or ""))
        rec["aux_tie_cell_provenance"] = {
            "derivation": (
                "cell master and output pin discovered from the active "
                "standard-cell Liberty by phase3_one_shot_runner"),
            "liberty": str(tie_liberty or ""),
            "liberty_sha256": (_sha256(liberty_path)
                               if liberty_path.is_file() else None),
        }

    rotations, rotation_basis = _rotations(cfgs, native_config)

    top = str(placement.source and "chip_top" or "chip_top")
    core_doc = project / "phase1" / "generated_docs" / "L9_INTEGRATION_SPEC.json"
    core = "core"
    try:
        core = str(json.loads(core_doc.read_text(errors="replace")
                              ).get("top_module") or core)
    except (OSError, ValueError):
        pass

    out_v = project / "phase3" / "stage3" / "pnr" / "chip_top_io.v"
    out_v.parent.mkdir(parents=True, exist_ok=True)
    # A bussed pad pin is connected as one concatenation ordered by the IO
    # library's own Verilog; read it only when some connection selects a bit.
    _pins = [str(p) for r in chosen.values()
             for p in (list((r.get("ties") or {}).keys())
                       + list((r.get("supply_connections") or {}).keys())
                       + [r.get("terminal") or "", r.get("core_pin") or ""])]
    bus_ports = None
    if any(_BIT_PIN_RE.match(p) for p in _pins):
        model_paths, model_defines, model_includes = model_inputs()
        bus_ports = io_bus_ports(model_paths, defines=model_defines, include_dirs=model_includes)
    if bus_ports is not None:
        rec["io_bus_ports"] = {m: {p: list(r) for p, r in b.items()}
                               for m, b in sorted(bus_ports.items())
                               if m in {str(c.get("master")) for c in
                                        chosen.values()}}
    out_v.write_text(_emit_verilog(top, core, ordered, chosen, ports,
                                   supply_ports, tie_cells,
                                   str(tie_liberty or ""), bus_ports))

    rec["verdict"] = "WROTE"
    rec["port_map"] = {port["name"]: port["name"] for port in ports}
    rec["chip_top_module"] = top
    rec["core_module"] = core
    rec["chip_top_verilog"] = str(out_v.relative_to(project))
    rec["pad_instances"] = chosen
    rec["derived_answers"] = {
        "pad_order_by_side": {"south": ordered["S"], "east": ordered["E"],
                              "north": ordered["N"], "west": ordered["W"]},
        "pad_signal_map": {i: r["port"] for i, r in chosen.items()},
        "pad_rotations": rotations,
        "pad_corner_master": (decls.values.get("PAD_CORNER")
                              if decls.values.get("PAD_CORNER") in classes
                              else None),
        "pad_fillers": [f for f in (decls.values.get("PAD_FILLERS") or [])
                        if f in classes] or None,
    }
    rec["derivation_basis"] = {
        "pad_order_by_side": (
            "the design's own pad-placement section, expanded one entry per "
            f"bus bit in the document's order: {placement.source}"),
        "pad_signal_map": (
            "one pad instance per top-level net, named by `instance_name`; "
            "the instances exist because this producer created them in "
            f"{out_v.name}"),
        "pad_rotations": rotation_basis,
        "pad_corner_master": (
            f"the PDK's own IO-library config, "
            f"{decls.sources.get('PAD_CORNER', '?')}, with its one "
            f"`$::env(PAD_CELL_LIBRARY)` substitution resolved to the library "
            f"the LEFs were read from and the result confirmed to be a MACRO "
            f"that library carries"),
        "pad_fillers": (
            f"the PDK's own IO-library config, "
            f"{decls.sources.get('PAD_FILLERS', '?')}, resolved and confirmed "
            f"the same way; a name the LEF does not carry is dropped rather "
            f"than published"),
    }
    # THE DIE THE RING NEEDS, which the design ITSELF says is derived.
    # L9-style pad-placement documents leave the die unspecified and instruct
    # that it follows "from FP_CORE_UTIL and the pad ring"; this is the pad-ring
    # half, and without it the ring is built against a core-sized die and every
    # side comes out NEGATIVE -- measured on spm x gf180mcuD: a 111 um die, two
    # 355 um corners, `PAD_RING_DOES_NOT_FIT` on all four sides at once.
    #
    # Per side: the two corner cells plus every pad on that side, at the
    # master's own LEF width. The die is the LARGEST side, so the ring closes
    # on all four; the remainder on the shorter sides is what the declared
    # fillers exist to close. Rounded UP to a whole micron -- never down,
    # because a die that is 0.4 um short is a ring that does not abut.
    # THE EDGE SPACING IS PART OF THE DIE AND WAS MISSING FROM THIS SUM.
    # `pad_ring_gen` computes the usable side as
    #     side = (die extent) - 2 * PAD_EDGE_SPACING - 2 * (corner extent)
    # (`side_width`, one expression per side, all four the same shape). A die
    # sized without the edge term is therefore short by exactly twice it, and
    # the refusal that produced reads like a pad-ring defect. MEASURED on
    # spm x gf180mcuD after the corner term was added and before this one:
    #     PAD_NORTH: the sum of cell widths is 4800000 DEF unit(s) and the
    #     side is 4696000 -- 104000 unit(s) wider than the declared die
    # 104000 units at 2000 units/um is 52 um, which is 2 x the library's own
    # declared PAD_EDGE_SPACING of 26. The effective term is resolved through
    # the same `pad_assignment_gen.compose` precedence that writes the config,
    # so the two cannot disagree; the raw library value remains recorded, and
    # a library that declares none contributes upstream's own default of 0.
    corner_master = decls.values.get("PAD_CORNER")
    corner_w = sizes.get(str(corner_master), (0.0, 0.0))[0]
    side_um: Dict[str, float] = {}
    for side in SIDES:
        pads = sum(sizes.get(str(chosen[i]["master"]), (0.0, 0.0))[0]
                   for i in ordered[side])
        side_um[side] = 2.0 * edge_um + 2.0 * corner_w + pads
    need = max(side_um.values()) if side_um else 0.0
    die_um = float(int(need) + (1 if need > int(need) else 0))
    # ── HOW DEEP THE RING IS, and why the core must be told ──────────────
    # MEASURED on spm x gf180mcuD (v1.16.38): the floorplan inset the runner
    # used was a flat 10 um, so `CORE 20160 23520 -> 6283200 6279840` inside a
    # `DIEAREA 0 0 6324000 6324000` — the core overlapped the pad ring by
    # ~366 um on every side. Placement and routing therefore ran UNDER the
    # pads, where the pads' own obstruction fills M1 and M2, and the first
    # detailed_route reported 3515 violations of which 3112 were Shorts and
    # 3104 of those lay inside that band, 2054 of them naming an IO instance.
    #
    # The band is the IO ROW's depth plus the effective edge spacing, and both
    # terms are read: spacing from the shared declaration-over-library
    # authority and depth from each PLACED master's own LEF SIZE — its HEIGHT
    # for a pad on a horizontal side, and a corner cell counted at its larger
    # dimension because it occupies both. A master whose
    # SIZE the LEF does not carry contributes NOTHING and is NAMED, so an
    # unreadable library yields no depth rather than a default one.
    depth_terms: Dict[str, float] = {}
    unsized: List[str] = []
    for inst, r in sorted(chosen.items()):
        master = str(r["master"])
        size = sizes.get(master)
        if not size:
            unsized.append(master)
            continue
        depth_terms[master] = max(depth_terms.get(master, 0.0), float(size[1]))
    if corner_master:
        csize = sizes.get(str(corner_master))
        if csize:
            depth_terms[str(corner_master)] = max(
                depth_terms.get(str(corner_master), 0.0),
                float(max(csize)))
        else:
            unsized.append(str(corner_master))
    ring_depth = (max(depth_terms.values()) + edge_um) if depth_terms else None
    strap = (rec.get("power_pad_plan") or {}).get("pad_strap_reach") or {}
    rec["die_required_um"] = {
        "ring_depth_um": ring_depth,
        # How far beyond the pad edge the PDN ring's far edge must lie for
        # pdngen to keep the supply pads' straps (`_supply_pad_strap_reach`).
        # None when there is no supply pair or its geometry is not measured.
        "pad_strap_reach_um": strap.get("reach_um"),
        "ring_depth_terms_um": depth_terms,
        "ring_depth_masters_without_a_lef_size": sorted(set(unsized)),
        "ring_depth_basis": (
            "the deepest PLACED ring master (each pad at its own LEF SIZE "
            "height, the corner cell at its larger dimension because it "
            "occupies both sides) plus the effective PAD_EDGE_SPACING whose "
            "source is recorded beside this field. This is how far a "
            "placeable core must stay "
            "back from the die edge; a master with no LEF SIZE contributes "
            "nothing and is named in "
            "`ring_depth_masters_without_a_lef_size`, so a consumer can "
            "refuse rather than inset by a default"),
        "per_side": side_um,
        "corner_master": corner_master,
        "corner_width_um": corner_w,
        "edge_spacing_um": edge_um,
        "edge_spacing_source": edge_source,
        "die_side_um": die_um,
        "basis": ("twice the effective PAD_EDGE_SPACING, plus two "
                  "corner cells, plus the pads on the longest side, at each "
                  "master's own LEF width, rounded up to a whole micron -- the "
                  "same three terms `pad_ring_gen.side_width` subtracts, in "
                  "the same order; the shorter sides are closed by the "
                  "declared fillers"),
    }

    rec["not_written"] = {}
    if not supply_ports:
        rec["not_written"]["power_pads"] = (
            "the caller supplied no PDK-derived power/ground rail pair; no "
            "supply pad is written and this absence is not a PASS")
    rec["fallback_masters"] = sorted(
        i for i, r in chosen.items() if r["class_fallback"])
    return 0, rec


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project", nargs="?", default=".")
    ap.add_argument("--pdk-root", default=None)
    ap.add_argument("--pdk", default=None)
    ap.add_argument("--tech-lef", action="append", default=[], type=Path,
                    help="selected technology LEF for native supply-pin geometry")
    ap.add_argument("--power-net", default=None)
    ap.add_argument("--ground-net", default=None)
    ap.add_argument("--supply-plan", default=None)
    ap.add_argument("--floorplan-odb", type=Path, default=None,
                    help="the preceding floorplan State's native ODB")
    ap.add_argument("--native-config", type=Path, default=None,
                    help="resolved native configuration for full DEF ingestion")
    ap.add_argument("--tie-high-cell", default=None)
    ap.add_argument("--tie-high-pin", default=None)
    ap.add_argument("--tie-low-cell", default=None)
    ap.add_argument("--tie-low-pin", default=None)
    ap.add_argument("--tie-liberty", default=None)
    ap.add_argument("--pad-connect-layers", default=None,
                    help="JSON list of the layers the PDN connects pads on "
                         "(the PDK's pdn_ring.connect_to_pad_layers); only "
                         "supply-pad pins on them are measured for strap reach")
    ap.add_argument("--timing-scenes", default=None,
                    help="JSON object mapping active core scene labels to "
                         "their exact Liberty paths")
    ap.add_argument("--json", dest="out_json", default=None)
    args = ap.parse_args(list(argv) if argv is not None else None)

    project = Path(args.project).resolve()
    pdk_root = args.pdk_root or os.environ.get("PDK_ROOT")
    pdk = args.pdk or os.environ.get("PDK")

    import importlib.util
    import _container_exec as cex
    container = os.environ.get("EDA_CONTAINER") or os.environ.get("VIBEIC_EDA_CONTAINER")
    if (importlib.util.find_spec("odb") is None or importlib.util.find_spec("pyosys") is None
            or importlib.util.find_spec("tkinter") is None
            or importlib.util.find_spec("librelane") is None
            or importlib.util.find_spec("libparse") is None
            or (container and not cex.no_container_route())):
        import librelane_contract as native
        import vibeic_temp

        plugin = Path(__file__).resolve().parent.parent
        options = {
            "pdk-root": pdk_root, "pdk": pdk,
            "power-net": args.power_net, "ground-net": args.ground_net,
            "supply-plan": args.supply_plan, "floorplan-odb": args.floorplan_odb,
            "native-config": args.native_config, "tie-high-cell": args.tie_high_cell,
            "tie-high-pin": args.tie_high_pin, "tie-low-cell": args.tie_low_cell,
            "tie-low-pin": args.tie_low_pin, "tie-liberty": args.tie_liberty,
            "pad-connect-layers": args.pad_connect_layers,
            "timing-scenes": args.timing_scenes, "json": args.out_json,
        }
        selected = bool(container and not cex.no_container_route())
        path_options = {"pdk-root", "supply-plan", "floorplan-odb", "native-config",
                        "tie-liberty", "json"}
        def selected_path(value):
            path = Path(value)
            return path if path.is_absolute() else path.resolve()

        forwarded = [str(Path(__file__).resolve()), str(project)]
        for key, value in options.items():
            if value is not None:
                if selected and key in path_options:
                    value = selected_path(value)
                forwarded.extend(["--" + key, str(value)])
        for lef in args.tech_lef:
            forwarded.extend(["--tech-lef", str(selected_path(lef) if selected else lef)])
        code = "import odb,pyosys,tkinter,librelane,libparse,runpy,sys; sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name='__main__')"
        if selected:
            import shutil
            import subprocess
            def resolve_paths(value):
                if isinstance(value, dict):
                    return {key: resolve_paths(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [resolve_paths(item) for item in value]
                return str(selected_path(value)) if isinstance(value, str) else value

            rewritten_config = None
            opts = ()
            try:
                if args.native_config:
                    config = json.loads(args.native_config.read_text())
                    for key in ("PAD_VERILOG_MODELS", "VERILOG_INCLUDE_DIRS", "PAD_LEFS",
                                "CELL_LEFS", "EXTRA_LEFS", "MACRO_LEFS", "TECH_LEFS"):
                        if key in config:
                            config[key] = resolve_paths(config[key])
                    for macro in (config.get("MACROS") or {}).values():
                        if isinstance(macro, dict) and "lef" in macro:
                            macro["lef"] = resolve_paths(macro["lef"])
                    rewritten_config = config
                if args.timing_scenes:
                    scenes = resolve_paths(json.loads(args.timing_scenes))
                    forwarded[forwarded.index("--timing-scenes") + 1] = json.dumps(scenes)
            except (OSError, ValueError, AttributeError, TypeError):
                rewritten_config = None
                opts = ("-w", str(Path.cwd()))
            with vibeic_temp.TemporaryDirectory(prefix="io_pad_native_") as folder:
                staged = Path(folder) / "vibe-ic"
                shutil.copytree(plugin, staged, symlinks=True)
                forwarded[0] = str(staged / "programs" / Path(__file__).name)
                if rewritten_config is not None:
                    config_path = Path(folder) / "native-config.json"
                    config_path.write_text(json.dumps(rewritten_config))
                    forwarded[forwarded.index("--native-config") + 1] = str(config_path)
                result = subprocess.run(cex.docker_exec_argv(
                    container, "python3", "-c", code, *forwarded, opts=opts),
                    capture_output=True, text=True)
            sys.stdout.write(result.stdout or "")
            sys.stderr.write(result.stderr or "")
            return result.returncode
        image = native.resolve_image(project)
        mounts = {str(plugin): "ro", str(project): "rw"}
        for lef in args.tech_lef:
            if lef.exists():
                mounts.setdefault(str(lef.absolute()), "ro")
        if pdk_root and Path(pdk_root).exists():
            mounts.setdefault(str(Path(pdk_root).absolute()), "ro")
        for value in (args.supply_plan, args.floorplan_odb, args.native_config,
                      args.tie_liberty):
            if value and Path(value).exists():
                mounts.setdefault(str(Path(value).absolute()), "ro")
        if args.native_config:
            config = json.loads(Path(args.native_config).read_text())
            pending = [config.get(key) for key in (
                "PAD_VERILOG_MODELS", "VERILOG_INCLUDE_DIRS", "PAD_LEFS",
                "CELL_LEFS", "EXTRA_LEFS", "MACRO_LEFS", "TECH_LEFS")]
            pending.extend(macro.get("lef") for macro in (config.get("MACROS") or {}).values()
                           if isinstance(macro, dict))
            while pending:
                value = pending.pop()
                if isinstance(value, dict):
                    pending.extend(value.values())
                elif isinstance(value, list):
                    pending.extend(value)
                elif isinstance(value, str) and Path(value).exists():
                    mounts.setdefault(str(Path(value).absolute()), "ro")
        if args.timing_scenes:
            for value in json.loads(args.timing_scenes).values():
                if value and Path(value).exists():
                    mounts.setdefault(str(Path(value).absolute()), "ro")
        if args.out_json:
            parent = Path(args.out_json).absolute().parent
            while not parent.exists() and parent != parent.parent:
                parent = parent.parent
            mounts[str(parent)] = "rw"
        network, command = native.native_tool_command(image, ["python3", "-c", code, *forwarded])
        argv = ["docker", "run", *vibeic_temp.docker_mounts(), "--rm",
                "--network", network, "--workdir", str(Path.cwd()),
                "-e", "PYTHONDONTWRITEBYTECODE=1"]
        for path, mode in mounts.items():
            argv.extend(["-v", f"{path}:{path}:{mode}"])
        result = native.run_container([*argv, "--entrypoint", command[0], image,
                                       *command[1:]], supervised=True)
        sys.stdout.write(result.stdout or "")
        sys.stderr.write(result.stderr or "")
        return result.returncode

    try:
        plan = json.loads(Path(args.supply_plan).read_text()) if args.supply_plan else None
        rc, rec = run(
            project, pdk_root, pdk, args.power_net, args.ground_net,
            args.tie_high_cell, args.tie_high_pin,
            args.tie_low_cell, args.tie_low_pin, args.tie_liberty, plan,
            json.loads(args.pad_connect_layers)
            if args.pad_connect_layers else None,
            json.loads(args.timing_scenes) if args.timing_scenes else None,
            floorplan_odb=args.floorplan_odb,
            native_config=json.loads(args.native_config.read_text()) if args.native_config else None,
            tech_lefs=args.tech_lef)
    except Unavailable as exc:
        rc, rec = 2, {"program": PROGRAM, "verdict": "NOT_AVAILABLE",
                      "rule": exc.rule, "findings": [exc.message]}
    except PR.AssignmentError as exc:
        rc, rec = 1, {"program": PROGRAM, "verdict": "REFUSE",
                      "rule": exc.rule, "findings": [str(exc)]}
    except Refusal as exc:
        rc, rec = 1, {"program": PROGRAM, "verdict": "REFUSE",
                      "rule": exc.rule, "findings": [exc.message],
                      **exc.evidence}

    print(f"=== {PROGRAM} ({project.name}) ===")
    print(f"  verdict: {rec.get('verdict')}")
    if rec.get("verdict") == "WROTE":
        d = rec["derived_answers"]
        n = sum(len(v) for v in d["pad_order_by_side"].values())
        print(f"  {n} pad instance(s) over 4 side(s) -> "
              f"{rec['chip_top_verilog']}")
        print(f"  derived: pad_order_by_side, pad_signal_map, pad_rotations "
              f"({', '.join(sorted(set(v.split(':')[0].split(' ')[0] for v in (rec['derivation_basis']['pad_rotations'].values())))) })")
        if rec.get("fallback_masters"):
            print(f"  class fallback used for "
                  f"{len(rec['fallback_masters'])} instance(s)")
    else:
        for f in rec.get("findings", []):
            print(f"  {rec.get('rule')}: {f}")

    target = Path(args.out_json) if args.out_json else (
        project / "reports" / "phase3" / "io_pad_chip_top.json")
    _aa.write_text(target,
                   json.dumps(rec, indent=2, ensure_ascii=False) + "\n")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
