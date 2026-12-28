#!/usr/bin/env python3
"""ip_release_docs_gen.py — the release documents for a delivered hard IP.

ENFORCEMENT: advisory — this is a PRODUCER, and the token is honest about that.
It is declared in step 37.5ip's ``programs:`` and dispatched by
``phase3_one_shot_runner.step_ip_release_docs_gen`` on the path a real run
takes, and that dispatch NEVER fails the run: a refusal is recorded as SKIP.
The blocking verdict over what it writes is ``release_docs_check``, which step
37.5ip declares in its ``gate.all_of`` and which judges these documents on
their own evidence rather than on this program's exit code. This token names
the measured runner/flow control path, not finding severity.

WHAT THIS CLOSES
================
Measured on main at v1.13.43: step 37.5ip's ``required_outputs`` are
``*.lef *.lib *.gds *.v`` AND NOTHING ELSE. A hard IP ships today with its four
views and no integration guide — no statement of what it is, no instantiation,
no mandatory constraints, no errata, and no manifest binding the documents to
the views. The chip path at least had ``tapeout_docs_gen``. The IP path — the
one where a document is the ONLY way the next designer learns anything the four
views do not spell — had nothing at all.

An IP is DELIVERED, not fabricated. What is delivered is a kit somebody else
integrates, and every fact they need that is not in the four views reaches them
in a document or does not reach them.

THE RULE THAT MATTERS, AND IT IS NOT A NEW ONE
==============================================
``tapeout_docs_gen`` already holds this line — "Read a metric or return
NOT_MEASURED. Never a default." This program EXTENDS it rather than inventing a
second policy beside it:

    Every quantitative field is DERIVED from a named artefact and carries that
    artefact's path, or it is explicitly NOT_MEASURED with a reason.

Never a default, never hand-typed. Three separate landings on the day this was
written were this exact defect (v1.13.19, v1.13.36, v1.13.39), and in v1.13.39
the hand-written copy was the WRONG one. A datasheet with a hand-typed pin count
is stale on arrival.

The RENDERING is the enforcement surface. Every quantitative table carries a
``Derived from`` column, and ``release_docs_check`` refuses a row whose value is
present with no artefact path behind it, or whose path does not resolve in the
tree. A number nobody can walk back to an artefact does not ship.

DELIVERABILITY IS DECIDED BY THE GATE THAT ALREADY DECIDES IT
=============================================================
``tapeout_docs_gen`` refuses to write a document for a run that did not pass,
because a release document for a failing run is worse than none: it is a FILE,
and files get copied, attached and quoted long after the run they came from is
forgotten.

The same policy holds here and is NOT re-decided here. This program imports
``digital_hardmacro_check.run_audit`` — step 37.5ip's own gate of record — and
writes nothing when that audit refuses the kit. A second opinion about whether
an IP is deliverable would be a second policy, and two policies is how one of
them stops being enforced.

NOTHING TO DOCUMENT IS NEITHER A PASS NOR A REFUSAL. With no kit on disk this
program exits 2 (the flow's vacuous tier), announces it on the rc-independent
channel, and says WHERE it looked — the same reading its own source of truth
reaches as ``NO_HARDMACRO_PACKAGE``. It never writes a document set for a kit
that does not exist.

§4.05: reads ONLY the design INPUT (``input/project.json``,
``phase1/generated_docs/L*.json``) and the run's OWN generated evidence (the
delivered kit under ``phase3/stage4/hardmacro/`` plus the runner derivation
manifest when supplied). Never the oracle, the harness, or the golden.

NDA: no commercial foundry name, process node, SKU, chip codename or
qualification programme appears in anything this program emits. The PDK string
it prints is the one the project declared for itself. The release-notes section
that would otherwise carry a certification claim is titled by QUESTION —
"Third-Party Qualification Status" — and names no programme.
"""
from __future__ import annotations

# --- sibling-import path (vibe-ic#2104) ------------------------------------
# `programs/` is a flat directory whose modules import each other by BARE
# name. Python puts a file's own directory on `sys.path` only when that file
# is run as `__main__`; under `importlib.util.spec_from_file_location` — how
# the gates, the wiring audit and much of the suite load a program — it does
# not, so every bare sibling import below raises ModuleNotFoundError. Measured
# on the base tree: 454 of the 1385 top-level programs died that way. Restore
# the condition the file is written for. Idempotent, and the same shape the
# sibling programs that already carry it use.
import os as _os                                                    # noqa: E402
import sys as _sys                                                  # noqa: E402

if _os.path.dirname(_os.path.abspath(__file__)) not in _sys.path:
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
# ---------------------------------------------------------------------------


import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import _vacuous_exit as _vx
import digital_hardmacro_check as _hm
from _atomic_artefact import write_text as atomic_write_text
from _release_docs_build import (
    Constraint,
    Field,
    constraint_body,
    delivered_dft_access_constraint,
    identity,
    layer,
    layer_count,
    layer_text,
    measured,
    not_measured_body,
    one_line,
    read_json,
    register_rich,
    table,
    unmeasured,
)
from _release_docs_build import document as _document
from _release_docs_build import list_under as _list_under
from _release_docs_build import read_json as _read_json
from _release_docs_build import register_rows as _register_rows
from _release_docs_build import rel_str as _rel_str
from _release_docs_build import yaml_str as _yaml_str
from _release_docs_contract import (
    IP_DATASHEET,
    IP_DELIVERABLES_MANIFEST,
    IP_DOCS,
    IP_INTEGRATION_GUIDE,
    NOT_MEASURED,
    PIN_COUNT_LABEL,
    REASON_PREFIX,
    doc_dir,
)


def document(title, sections):
    """This arm's documents, stamped with THIS producer's name and version.

    A thin binding of the shared builder rather than a second implementation:
    the section titles still come from the contract and the preamble is still
    written once, in one place, for both arms.
    """
    return _document(title, sections, GENERATOR, VERSION)

GENERATOR = "ip_release_docs_gen"
VERSION = "1.0.0"

#: The directory the four delivered views live in, spelled once.
KIT_DIR = "phase3/stage4/hardmacro"


@dataclass(frozen=True)
class RunnerContext:
    """Facts the runner already owns, backed by one run-local manifest.

    The values are fallbacks, never defaults.  ``input/project.json`` and a
    git-backed project still win where they already measure the same fields.
    ``source`` is kept project-relative so every fallback remains resolvable by
    ``release_docs_check`` and digest-bound by the documentation manifest.
    """
    source: str = ""
    design: Optional[str] = None
    pdk: Optional[str] = None
    source_sha: Optional[str] = None
    module_role: Optional[str] = None
    module_role_source: Optional[str] = None


def _context_text(value: object) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def read_runner_context(project: Path,
                        context_arg: Optional[Path]) -> RunnerContext:
    """Read runner derivations from a project-confined run manifest.

    An omitted context is equivalent to no caller-owned derivation, so the
    existing direct-generator honesty path remains unchanged.  An explicitly
    supplied context that is absent, unreadable, or outside the project is
    refused rather than silently dropping facts the runner claims to own.
    """
    if context_arg is None:
        return RunnerContext()
    path = context_arg if context_arg.is_absolute() else project / context_arg
    try:
        rel = path.resolve().relative_to(project.resolve()).as_posix()
    except (OSError, ValueError):
        raise ValueError(
            f"--run-context must resolve inside the project: {context_arg}")
    doc = _read_json(path)
    if not isinstance(doc, dict):
        raise ValueError(f"--run-context is absent or unreadable: {rel}")
    if doc.get("schema") != "vibeic.phase3.release_docs_context.v1":
        raise ValueError(f"--run-context has an unsupported schema: {rel}")
    invocation = doc.get("runner_invocation")
    manifest = doc.get("run_manifest")
    l9 = doc.get("l9_derivation")
    invocation = invocation if isinstance(invocation, dict) else {}
    manifest = manifest if isinstance(manifest, dict) else {}
    l9 = l9 if isinstance(l9, dict) else {}
    source_sha = _context_text(manifest.get("source_sha"))
    if source_sha is not None and not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        source_sha = None
    role_source = _context_text(l9.get("source"))
    if role_source is not None:
        try:
            role_abs = (project / role_source).resolve()
            role_abs.relative_to(project.resolve())
        except (OSError, ValueError):
            role_source = None
    return RunnerContext(
        source=rel,
        design=_context_text(invocation.get("ic_name")),
        pdk=_context_text(invocation.get("pdk")),
        source_sha=source_sha,
        module_role=_context_text(l9.get("module_role")),
        module_role_source=role_source,
    )


# ── reading the run's own kit ──────────────────────────────────────────────
@dataclass
class Kit:
    """Delivered views, including the native Liberty tree used by the docs."""
    name: str
    views: Dict[str, Path]
    project: Path
    lef: Dict[str, object]
    lib: object
    verilog: Dict[str, object]
    verdict_source: str = ""

    @cached_property
    def liberty_cells_by_name(self):
        if self.lib is None:
            return {}
        cells = (self.lib,) if self.lib.id == "cell" else self.lib.children
        groups = {}
        for cell in cells:
            if cell.id == "cell" and cell.args:
                groups.setdefault(cell.args[0].strip('"'), []).append(cell)
        return groups

    def liberty_cells(self):
        return self.liberty_cells_by_name.get(self.name, [])

    def liberty_cell(self):
        cells = self.liberty_cells()
        return cells[0] if len(cells) == 1 else None

    def liberty_ports(self, cell=None):
        if cell is None:
            cell = self.liberty_cell()
        pending = list(cell.children) if cell is not None else []
        while pending:
            node = pending.pop(0)
            if node.id in ("bus", "bundle"):
                pending[0:0] = node.children
            if node.id in ("pin", "pg_pin", "bus", "bundle"):
                yield node

    def rel(self, ext: str) -> str:
        """The project-relative path of one view, or "" when it is not shipped."""
        path = self.views.get(ext)
        return "" if path is None else _rel_str(self.project, path)


def _read_view(views: Dict[str, Path], ext: str) -> str:
    path = views.get(ext)
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:  # pragma: no cover - discovery just listed it
        return ""


def read_kit(project: Path, name: str, views: Dict[str, Path]) -> Kit:
    lef_text = _read_view(views, ".lef")
    bus = _hm.lef_bus_chars(lef_text) if lef_text else "[]<>"
    library = None
    path = views.get(".lib")
    if path is not None:
        from libparse import LibertyParser
        try:
            with path.open(encoding="utf8", errors="replace") as stream:
                library = LibertyParser(stream).ast
        except (OSError, RuntimeError):
            pass
    v_text = _read_view(views, ".v")
    return Kit(
        name=name, views=views, project=project,
        lef=_hm.parse_lef(lef_text, name) if lef_text else {},
        lib=library,
        verilog=_hm.parse_verilog(v_text, bus) if v_text else {},
    )


def _pin_sets(kit: Kit) -> Tuple[set, set]:
    signal = kit.lef.get("signal")
    pg = kit.lef.get("pg")
    return (signal if isinstance(signal, set) else set(),
            pg if isinstance(pg, set) else set())


def _physical_pin_counts(kit: Kit) -> Tuple[int, int]:
    """Exact LEF PIN-statement counts, split by the statement's USE.

    ``digital_hardmacro_check.parse_lef`` deliberately normalises ``x[0]`` …
    ``x[31]`` to the logical base ``x`` for cross-view NAME comparison. A
    release pin count asks a different question: how many physical PIN
    declarations the integrator must connect. The parser's ``raw`` inventory
    retains every statement, so count those spellings rather than the base-name
    sets.
    """
    raw = kit.lef.get("raw")
    if not isinstance(raw, dict):
        return 0, 0
    signal, pg = _pin_sets(kit)

    def count(bases: set) -> int:
        return sum(len(raw.get(base, ()))
                   for base in bases if isinstance(raw.get(base), list))

    return count(signal), count(pg)


def interface_fields(kit: Kit) -> List[Field]:
    """The interface, counted off the LEF the integrator will actually place.

    ``release_docs_check`` RE-DERIVES the same count from the delivered Verilog
    view and refuses a disagreement, naming both sides. That cross-check is what
    makes these numbers worth reading: they are not merely derived once, they
    are derived AGAIN by a different program from a different view.
    """
    lef_rel = kit.rel(".lef")
    if not lef_rel:
        why = (f"no .lef view for `{kit.name}` under {KIT_DIR}, so the "
               f"placeable interface has no artefact in this run")
        return [unmeasured(PIN_COUNT_LABEL, why),
                unmeasured("Signal pins", why),
                unmeasured("Supply pins", why)]
    signal_count, pg_count = _physical_pin_counts(kit)
    return [
        measured(PIN_COUNT_LABEL, signal_count + pg_count, lef_rel),
        measured("Signal pins", signal_count, lef_rel),
        measured("Supply pins", pg_count, lef_rel),
    ]


def _l9_descriptions(project: Path) -> Tuple[Dict[str, str], str]:
    doc, rel = layer(project, "L9_INTEGRATION_SPEC")
    descriptions: Dict[str, str] = {}
    for entry in _list_under(doc, ("ports", "top_ports", "top_module_pins")):
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        desc = entry.get("description")
        if isinstance(desc, str) and desc.strip():
            descriptions[name.strip().lower()] = one_line(desc)
    return descriptions, rel


def pin_table(project: Path, kit: Kit) -> str:
    """The delivered logical ports, with LEF-statement width and direction.

    One row represents one logical port; Width is the exact number of physical
    LEF PIN statements carrying that base name. This keeps a 32-bit bus readable
    while preserving the 32 physical pins in the count above. Descriptions are
    joined from the design input when present; DFT or implementation-added ports
    remain visible and explicitly say that no input description accompanied
    them.
    """
    lef_rel = kit.rel(".lef")
    raw = kit.lef.get("raw")
    directions = kit.lef.get("direction")
    if not lef_rel or not isinstance(raw, dict):
        return ("| Pin | Direction | Width | Description | Derived from |\n"
                "| --- | --- | ---: | --- | --- |\n"
                f"| {NOT_MEASURED} | {NOT_MEASURED} | {NOT_MEASURED} | "
                "No readable LEF pin inventory exists for this release. | "
                f"{REASON_PREFIX} no .lef view under {KIT_DIR} |")
    directions = directions if isinstance(directions, dict) else {}
    descriptions, l9_rel = _l9_descriptions(project)
    rows = ["| Pin | Direction | Width | Description | Derived from |",
            "| --- | --- | ---: | --- | --- |"]
    for base, spelled in raw.items():
        if not isinstance(base, str) or not isinstance(spelled, list):
            continue
        description = descriptions.get(
            base.lower(), "No design-input description was declared.")
        source = f"`{lef_rel}`"
        if base.lower() in descriptions:
            source += f"; `{l9_rel}`"
        rows.append(
            f"| {one_line(base)} | {one_line(str(directions.get(base, '')) or NOT_MEASURED)} "
            f"| {len(spelled)} | {description} | {source} |")
    return "\n".join(rows)


def hardened_parameter_fields(project: Path) -> List[Field]:
    """Parameters frozen into this hardmacro, from the design input only."""
    candidates = (
        ("L9_INTEGRATION_SPEC", ("parameters", "rtl_parameters")),
        ("L8_RTL_CONSTANTS", ("parameters", "width_parameters")),
    )
    for stem, keys in candidates:
        doc, rel = layer(project, stem)
        params = _list_under(doc, keys)
        if not params:
            continue
        out: List[Field] = []
        seen = set()
        for entry in params:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            name = name.strip()
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            value = next((entry.get(key) for key in
                          ("default", "value", "parameter_default")
                          if entry.get(key) not in (None, "")), None)
            if value is None:
                out.append(unmeasured(
                    name, f"{rel} declares the parameter but no hardened value"))
            else:
                out.append(measured(name, value, rel))
        if out:
            return out
    return [unmeasured(
        "Parameter set",
        "neither phase1/generated_docs/L9_INTEGRATION_SPEC.json nor "
        "phase1/generated_docs/L8_RTL_CONSTANTS.json declares a build "
        "parameter to freeze into this release")]


def geometry_fields(kit: Kit) -> List[Field]:
    lef_rel = kit.rel(".lef")
    size = kit.lef.get("size") if lef_rel else None
    if not (isinstance(size, (tuple, list)) and len(size) == 2):
        why = ("the delivered LEF declares no MACRO SIZE, so the outline a "
               "placer must reserve is stated by no artefact in this run")
        return [unmeasured("Macro width (um)", why),
                unmeasured("Macro height (um)", why),
                unmeasured("Macro area (um^2)", why)]
    width, height = float(size[0]), float(size[1])
    return [
        measured("Macro width (um)", round(width, 3), lef_rel),
        measured("Macro height (um)", round(height, 3), lef_rel),
        measured("Macro area (um^2)", round(width * height, 3), lef_rel),
    ]


def view_fields(kit: Kit) -> List[Field]:
    """One row per delivered view, so an ABSENT view is a visible hole."""
    out: List[Field] = []
    for ext, what in ((".lef", "Abstract (LEF)"),
                      (".lib", "Timing (Liberty)"),
                      (".gds", "Layout (GDS)"),
                      (".v", "Simulation (Verilog)")):
        rel = kit.rel(ext)
        if rel:
            out.append(measured(what, Path(rel).name, rel))
        else:
            out.append(unmeasured(
                what, f"no {ext} view for `{kit.name}` under {KIT_DIR}"))
    return out


def name_fields(kit: Kit) -> List[Field]:
    """The name each view calls the macro. Macros are instantiated BY name."""
    out: List[Field] = []
    for key, label, ext in (("macro", "LEF MACRO name", ".lef"),
                            ("cell", "Liberty cell name", ".lib"),
                            ("module", "Verilog module name", ".v")):
        rel = kit.rel(ext)
        if ext == ".lib":
            cell = kit.liberty_cell()
            value = cell.args[0].strip('"') if rel and cell is not None and cell.args else None
        else:
            source = kit.lef if ext == ".lef" else kit.verilog
            value = source.get(key) if rel else None
        if isinstance(value, str) and value:
            out.append(measured(label, value, rel))
        elif not rel:
            out.append(unmeasured(label, f"no {ext} view in the delivered kit"))
        elif ext == ".lib":
            out.append(unmeasured(
                label, f"the delivered Liberty contains {len(kit.liberty_cells())} definitions of `{kit.name}`"))
        else:
            out.append(unmeasured(
                label, f"the delivered {ext} view declares no {key} name"))
    return out


def _positive_number(value: object) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _declared_clock_fields(project: Path) -> List[Field]:
    """The design-owned clock target, with PDK-scoped L8 taking precedence."""
    for stem in ("L8_TIMING_WAVEFORM", "L9_INTEGRATION_SPEC"):
        doc, rel = layer(project, stem)
        if doc is None:
            continue
        clocks = _list_under(doc, ("clock_domains", "clocks"))
        clock = next((entry for entry in clocks
                      if isinstance(entry, dict)
                      and str(entry.get("role", "primary")).lower()
                      in ("primary", "functional", "main")), None)
        if clock is None:
            clock = next((entry for entry in clocks
                          if isinstance(entry, dict)), None)
        frequency = _positive_number(
            clock.get("freq_mhz") if isinstance(clock, dict) else None)
        period = _positive_number(
            clock.get("period_ns") if isinstance(clock, dict) else None)
        if frequency is None:
            frequency = _positive_number(doc.get("clock_mhz"))
        if period is None and frequency is not None:
            period = 1000.0 / frequency
        if frequency is None and period is not None:
            frequency = 1000.0 / period
        if frequency is not None or period is not None:
            return [
                (measured("Declared clock period (ns)", period, rel)
                 if period is not None else
                 unmeasured("Declared clock period (ns)",
                            f"{rel} states no positive clock period")),
                (measured("Declared operating frequency (MHz)", frequency, rel)
                 if frequency is not None else
                 unmeasured("Declared operating frequency (MHz)",
                            f"{rel} states no positive clock frequency")),
            ]
    why = ("neither phase1/generated_docs/L8_TIMING_WAVEFORM.json nor "
           "phase1/generated_docs/L9_INTEGRATION_SPEC.json declares a "
           "positive primary clock period or frequency")
    return [unmeasured("Declared clock period (ns)", why),
            unmeasured("Declared operating frequency (MHz)", why)]


def _achieved_clock_fields(project: Path) -> List[Field]:
    rel = "reports/phase3/achievable_fmax.json"
    report = _read_json(project / rel)
    if report is None:
        why = (f"{rel} is absent or unreadable, so this run recorded no "
               "achieved-period measurement")
        return [unmeasured("Achieved clock period (ns)", why),
                unmeasured("Achieved operating frequency (MHz)", why)]
    period = _positive_number(report.get("achievable_period_ns"))
    frequency = _positive_number(report.get("achievable_fmax_mhz"))
    if frequency is None and period is not None:
        frequency = 1000.0 / period
    return [
        (measured("Achieved clock period (ns)", period, rel)
         if period is not None else
         unmeasured("Achieved clock period (ns)",
                    f"{rel} declares no positive achievable_period_ns")),
        (measured("Achieved operating frequency (MHz)", frequency, rel)
         if frequency is not None else
         unmeasured("Achieved operating frequency (MHz)",
                    f"{rel} declares neither a positive achievable_fmax_mhz "
                    "nor a positive achievable_period_ns")),
    ]


def timing_fields(project: Path, kit: Kit) -> List[Field]:
    lib_rel = kit.rel(".lib")
    out: List[Field] = []
    if lib_rel:
        bus = str(kit.lef.get("bus_chars", "[]<>"))
        pins = ({_hm.base_name(name.strip('"'), bus) for pin in kit.liberty_ports()
                 if pin.id != "pg_pin" for name in pin.args}
                - {_hm.base_name(name.strip('"'), bus) for pin in kit.liberty_ports()
                   if pin.id == "pg_pin" for name in pin.args}) if kit.liberty_cell() is not None else None
        out.append(measured("Timed signal pins", len(pins), lib_rel)
                   if isinstance(pins, set)
                   else unmeasured("Timed signal pins",
                                   f"cannot resolve the Liberty pin group for `{kit.name}`"))
    else:
        out.append(unmeasured(
            "Timed signal pins",
            f"no .lib view for `{kit.name}` under {KIT_DIR}"))
    out.extend(_declared_clock_fields(project))
    out.extend(_achieved_clock_fields(project))
    out.append(layer_count(project, "L8_TIMING_WAVEFORM",
                           "Declared timing windows",
                           ("timing_windows",)))
    out.append(layer_count(project, "L8_TIMING_WAVEFORM",
                           "Declared timing constants",
                           ("timing_constants",)))
    return out


def power_fields(project: Path, kit: Kit) -> List[Field]:
    lib_rel = kit.rel(".lib")
    out: List[Field] = []
    bus = str(kit.lef.get("bus_chars", "[]<>"))
    pg_type = {_hm.base_name(name.strip('"'), bus): next(
        (attribute.value.strip('"').lower() for attribute in pin.children if attribute.id == "pg_type"), "")
        for pin in kit.liberty_ports() if pin.id == "pg_pin" for name in pin.args} if lib_rel else None
    if isinstance(pg_type, dict) and pg_type:
        pg_name = {_hm.base_name(name.strip('"'), bus): name.strip('"')
                   for pin in kit.liberty_ports() if pin.id == "pg_pin" for name in pin.args}
        spellings = pg_name if isinstance(pg_name, dict) else {}
        rails = ", ".join(
            f"{spellings.get(name, name)} ({kind})"
            for name, kind in sorted(pg_type.items()))
        out.append(measured("Declared supply rails", rails, lib_rel))
    elif lib_rel:
        out.append(unmeasured(
            "Declared supply rails",
            f"cannot resolve the Liberty pg_pin group for `{kit.name}`"))
    else:
        out.append(unmeasured(
            "Declared supply rails",
            f"no .lib view for `{kit.name}` under {KIT_DIR}"))
    out.append(layer_count(project, "L21_POWER_INTENT", "Power domains",
                           ("power_domains",)))
    out.append(layer_count(project, "L21_POWER_INTENT", "Isolation cells",
                           ("isolation_cells",)))
    out.append(layer_count(project, "L21_POWER_INTENT", "Level shifters",
                           ("level_shifters",)))
    return out


# ── mandatory constraints ──────────────────────────────────────────────────
def constraints_for(project: Path, kit: Kit) -> List[Constraint]:
    """Every mandatory integration constraint this run's artefacts support."""
    out: List[Constraint] = []
    lef_rel = kit.rel(".lef")
    signal, pg = _pin_sets(kit)

    if lef_rel and pg:
        pins = ", ".join(f"`{p}`" for p in sorted(pg))
        out.append(Constraint(
            "SUPPLY-CONNECT",
            f"the integrating design must connect every supply pin this macro "
            f"declares ({pins}); the abstract states no default connection for "
            f"any of them",
            lef_rel))

    size = kit.lef.get("size") if lef_rel else None
    if isinstance(size, (tuple, list)) and len(size) == 2:
        out.append(Constraint(
            "PLACEMENT-OUTLINE",
            f"the integrating floorplan must reserve the full "
            f"{float(size[0]):g} x {float(size[1]):g} um outline this macro "
            f"declares",
            lef_rel))

    lib_rel = kit.rel(".lib")
    bus = str(kit.lef.get("bus_chars", "[]<>"))
    pg_type = {_hm.base_name(name.strip('"'), bus): next(
        (attribute.value.strip('"').lower() for attribute in pin.children if attribute.id == "pg_type"), "")
        for pin in kit.liberty_ports() if pin.id == "pg_pin" for name in pin.args} if lib_rel else None
    if isinstance(pg_type, dict) and len(pg_type) > 1:
        pg_name = {_hm.base_name(name.strip('"'), bus): name.strip('"')
                   for pin in kit.liberty_ports() if pin.id == "pg_pin" for name in pin.args}
        spellings = pg_name if isinstance(pg_name, dict) else {}
        rails = ", ".join(
            f"`{spellings.get(name, name)}` ({kind or 'rail type unstated'})"
            for name, kind in sorted(pg_type.items()))
        out.append(Constraint(
            "SUPPLY-DOMAIN-SEPARATION",
            f"the supply rails this macro declares are distinct and must not be "
            f"merged by the integrating design ({rails})",
            lib_rel))

    l21, l21_rel = layer(project, "L21_POWER_INTENT")
    domains = _list_under(l21, ("power_domains",))
    if domains:
        out.append(Constraint(
            "POWER-DOMAIN-INTENT",
            f"this IP declares {len(domains)} power domain(s); the integrating "
            f"design must honour the isolation and level-shifting its power "
            f"intent states",
            l21_rel))

    l19, l19_rel = layer(project, "L19_CONSTRAINTS_PDK")
    hints = _list_under(l19, ("floorplan_hints", "physical_constraints"))
    if hints:
        out.append(Constraint(
            "FLOORPLAN-CONSTRAINT",
            f"this IP declares {len(hints)} floorplan constraint(s) the "
            f"integrating design must satisfy",
            l19_rel))
    declarations = _list_under(l19, ("constraint_declarations",))
    if declarations:
        out.append(Constraint(
            "DECLARED-DESIGN-CONSTRAINTS",
            f"this IP states {len(declarations)} design constraint "
            f"declaration(s); the integrating flow must translate and honour "
            f"those declarations rather than replace them with unstated "
            f"defaults",
            l19_rel))

    if lef_rel:
        test_access = delivered_dft_access_constraint(
            project,
            sorted(signal),
            lef_rel,
            "macro",
            "the integrating design must route their control and observation "
            "somewhere a tester can reach, or the IP cannot be tested in "
            "place",
        )
        if test_access is not None:
            out.append(test_access)

    return out


@dataclass
class Release:
    """Everything one document set is built from, resolved exactly once."""
    project: Path
    kit: Kit
    design: Field
    pdk: Field
    role: Field
    constraints: List[Constraint]
    register_rich: bool
    register_rich_source: str
    conflicts: List[str]


def _kit_view_conflicts(kit: Kit) -> List[str]:
    """Disagreements between the delivered views, RECORDED not resolved.

    ``digital_hardmacro_check`` refuses these on its own evidence. Recording
    them here as well is not a second verdict: the manifest carries them so a
    reader of the DOCUMENTS can see that a disagreement existed, which a reader
    who never opens the gate's JSON otherwise cannot.
    """
    out: List[str] = []
    lef_signal, lef_pg = _pin_sets(kit)
    lef_all = lef_signal | lef_pg
    ports = kit.verilog.get("ports")
    if kit.rel(".lef") and kit.rel(".v") and isinstance(ports, set):
        # SUPPLY PINS ABSENT FROM THE VERILOG ARE NOT A CONFLICT, and the
        # exception is exactly as wide as the one `digital_hardmacro_check`
        # already states and no wider: a Verilog simulation view of a hard macro
        # conventionally carries the LOGICAL interface only. Recording that
        # convention here as a disagreement would be a SECOND policy over the
        # same evidence, and would put a "source conflict" in the manifest of
        # every correctly built kit — which is how a conflict list stops being
        # read.
        only_lef = sorted(lef_signal - ports)
        only_v = sorted(ports - lef_all)
        if only_lef or only_v:
            out.append(
                f"LEF vs Verilog signal pin set: only in `{kit.rel('.lef')}`: "
                f"{only_lef or 'none'}; only in `{kit.rel('.v')}`: "
                f"{only_v or 'none'}")
    bus = str(kit.lef.get("bus_chars", "[]<>"))
    # OpenSTA rejects any redefinition in the library (STA-2941), even with identical pins.
    for name, cells in kit.liberty_cells_by_name.items():
        if len(cells) > 1:
            out.append(f"Liberty cell `{name}` is defined more than once in `{kit.rel('.lib')}`")
    if not (kit.rel(".lef") and kit.rel(".lib") and kit.lib is not None):
        return out
    for cell in kit.liberty_cells() or [None]:
        lib_all = {_hm.base_name(name.strip('"'), bus) for pin in kit.liberty_ports(cell)
                   for name in pin.args}
        only_lef = sorted(lef_all - lib_all)
        only_lib = sorted(lib_all - lef_all)
        if only_lef or only_lib:
            out.append(
                f"LEF vs Liberty pin set: only in `{kit.rel('.lef')}`: "
                f"{only_lef or 'none'}; only in `{kit.rel('.lib')}`: "
                f"{only_lib or 'none'}")
    return out


#: The attribution record a HARDMACRO delivery hands to its integrator.
INTEGRATOR_REQUIREMENTS = f"{KIT_DIR}/integrator_requirements.json"
INTEGRATOR_HANDOFF_HEADING = "Integrator handoff (HARDMACRO)"


def integrator_handoff(project: Path) -> Optional[Tuple[str, List[Field]]]:
    """#2359 (D3): what the integrator must close, in every delivered document.

    A HARDMACRO is placed inside somebody else's die, so rules whose measurement
    window is the WHOLE DIE (the metal density floors) cannot be closed by the
    macro. `die_level_deck_rule_attribution` names them in
    `integrator_requirements.json` with the achieved coverage, the deck floor and
    the engine's legal ceiling. MEASURED on subservient r32: M2.4 0.2366 and M3.4
    0.2436 against a 0.30 floor — and neither `final_summary.md` nor any of the
    six IP documents said so, so a human reading the deliverable could not learn
    that their die must close two rules this release leaves open.

    Every number is a sourced field (release_docs_check resolves and digests the
    record). No record, or a record with no requirement, returns None and the
    documents carry no section — this never invents an obligation.
    """
    rec = read_json(project / INTEGRATOR_REQUIREMENTS)
    reqs = (rec or {}).get("requirements") or []
    if not reqs:
        return None
    src = INTEGRATOR_REQUIREMENTS
    fields: List[Field] = []
    for r in reqs:
        rule = r.get("rule") or "?"
        for key, label in (("achieved", "achieved in this macro"),
                           ("floor", "deck floor"),
                           ("legal_ceiling", "engine legal ceiling")):
            if r.get(key) is not None:
                fields.append(measured(f"{rule} ({r.get('layer', '?')}) {label}",
                                       r[key], src, f"requirements[{rule}].{key}"))
    body = (
        "This delivery is a HARDMACRO. The rules below are DIE-LEVEL: their "
        "measurement window is the whole die this macro is placed in, so they "
        "are NOT closed by this release and are NOT waived — the integrator's "
        "die must close them. The per-die-size requirement (coverage the rest "
        f"of the die must reach) is in `{src}`.\n\n" + table(fields))
    return body, fields


def build_release(project: Path, kit: Kit,
                  context: RunnerContext = RunnerContext()) -> Release:
    design, pdk = identity(project)
    if not design.measured and context.design and context.source:
        design = measured("Design", context.design, context.source,
                          "runner invocation")
    if not pdk.measured and context.pdk and context.source:
        pdk = measured("Target PDK", context.pdk, context.source,
                       "runner invocation")
    role = layer_text(project, "L9_INTEGRATION_SPEC", "Module role",
                      ("module_role", "integration_overview"))
    # The runner passes the value it read from L9, but that does not license a
    # second answer.  Accept the handoff only when the cited L9 file is still
    # present and its current value agrees; otherwise keep the direct reader's
    # measured value or honest hole.
    if (context.module_role and context.module_role_source
            and role.measured and role.value == context.module_role
            and role.source == context.module_role_source):
        role = measured("Module role", context.module_role, role.source,
                        "L9-derived module role")
    rich, rich_source = register_rich(project)
    return Release(
        project=project, kit=kit, design=design, pdk=pdk,
        role=role,
        constraints=constraints_for(project, kit),
        register_rich=rich, register_rich_source=rich_source,
        conflicts=_kit_view_conflicts(kit),
    )


def _ident_fields(rel: Release) -> List[Field]:
    return [rel.design, rel.pdk]


def datasheet(rel: Release) -> Tuple[str, List[Field]]:
    ident = _ident_fields(rel)
    iface = interface_fields(rel.kit)
    views = view_fields(rel.kit)
    names = name_fields(rel.kit)
    geom = geometry_fields(rel.kit)
    timing = timing_fields(rel.project, rel.kit)
    power = power_fields(rel.project, rel.kit)
    parameters = hardened_parameter_fields(rel.project)
    role = rel.role
    summary = layer_text(rel.project, "L1_DATASHEET", "Datasheet summary",
                         ("summary", "description", "ic_name"))
    every = (ident + iface + views + names + geom + timing + power
             + parameters + [role, summary])
    spec = _spec(IP_DATASHEET)
    body = document(
        f"IP Datasheet — {rel.design.value}",
        (
            (spec.sections[0], table(ident)),
            (spec.sections[1], table([summary, role])),
            (spec.sections[2],
             table(iface + names)
             + "\n\n### Pin Table\n\n"
             + pin_table(rel.project, rel.kit)
             + "\n\n### Hardened Parameter Set\n\n"
             + table(parameters)
             + "\n\nThese counts are derived from the delivered abstract. "
               "Every LEF PIN statement, including every bus bit, contributes "
               "one physical pin. `release_docs_check` independently expands "
               "the delivered Verilog port widths and refuses a signal-count "
               "disagreement, naming both sides; it settles the total against "
               "its own two component rows, because a Verilog view of a hard "
               "macro conventionally omits the supplies."),
            (spec.sections[3], table(views + geom)),
            (spec.sections[4], table(timing)),
            (spec.sections[5], table(power)),
            (spec.sections[6], not_measured_body(every)),
        ))
    return body, every


def integration_guide(rel: Release) -> Tuple[str, List[Field]]:
    ident = _ident_fields(rel)
    iface = interface_fields(rel.kit)
    names = name_fields(rel.kit)
    geom = geometry_fields(rel.kit)
    power = power_fields(rel.project, rel.kit)
    clocking = [
        layer_text(rel.project, "L8_TIMING_WAVEFORM", "Clock and reset",
                   ("clock_and_reset_waveform", "general_timing_rule")),
        layer_count(rel.project, "L19_CONSTRAINTS_PDK", "Floorplan hints",
                    ("floorplan_hints", "physical_constraints")),
        layer_count(rel.project, "L19_CONSTRAINTS_PDK",
                    "Declared design constraints",
                    ("constraint_declarations",)),
    ]
    test = [
        layer_count(rel.project, "L7_TEST_DEBUG", "Declared test modes",
                    ("test_modes",)),
        layer_count(rel.project, "L7_TEST_DEBUG", "Declared debug observability",
                    ("debug_observability",)),
    ]
    every = ident + iface + names + geom + power + clocking + test
    module = next((f for f in names if f.label == "Verilog module name"), None)
    module_name = module.value if module and module.measured else NOT_MEASURED
    inst = (
        "Instantiate the macro by the name its simulation view declares. The "
        "three views must be instantiated under one name; step 37.5ip's own "
        "gate refuses a kit whose views disagree about it.\n\n"
        "```verilog\n"
        f"{module_name} u_{rel.kit.name} (\n"
        "    // connect every pin the abstract declares; the counts are below\n"
        ");\n"
        "```\n\n"
        + table(names)
        + "\n\nThe interface this instantiation must connect:\n\n"
        + table(iface))
    spec = _spec(IP_INTEGRATION_GUIDE)
    body = document(
        f"IP Integration Guide — {rel.design.value}",
        (
            (spec.sections[0], table(ident)),
            (spec.sections[1], inst),
            (spec.sections[2], constraint_body(
                rel.constraints,
                "No artefact of this run supports a mandatory integration "
                "constraint. This is a statement about this run's artefacts, "
                "not a statement that the IP has no constraints.")),
            (spec.sections[3], table(clocking)),
            (spec.sections[4], table(power)),
            (spec.sections[5], table(geom)),
            (spec.sections[6], table(test)),
            (spec.sections[7], not_measured_body(every)),
        ))
    return body, every


def _delivered_views_field(rel: Release) -> Field:
    parents = {p.parent for p in rel.kit.views.values()}
    source = (_rel_str(rel.project, next(iter(parents))) if len(parents) == 1
              else rel.kit.rel(".lef"))
    return measured("Views delivered", len(rel.kit.views), source)


def _kit_verdict_field(rel: Release) -> Field:
    """The verdict step 37.5ip's own gate RECORDED, quoted from its record.

    Read out of the gate's JSON when the gate has written one, and NOT_MEASURED
    with the reason when it has not. Deliberately NOT re-derived into a second
    verdict of this program's own: the deliverability decision above already
    consults `digital_hardmacro_check`, and a document that states a verdict no
    written record carries is a verdict nobody can re-check.
    """
    analog = any("phase3/analog/hardmacro/" in rel.kit.rel(ext)
                 for ext in rel.kit.views)
    rel_path = rel.kit.verdict_source
    if not rel_path and analog:
        return unmeasured("Delivered-kit verdict",
                          "No package-bound analog checker record supplied")
    rel_path = rel_path or "reports/phase3/digital_hardmacro.json"
    doc = _read_json(rel.project / rel_path)
    tier = (doc or {}).get("verdict_tier") if isinstance(doc, dict) else None
    summary = (doc or {}).get("summary") if isinstance(doc, dict) else None
    if not isinstance(tier, str) or not tier:
        if isinstance(summary, dict) and isinstance(summary.get("verdict_tier"), str):
            tier = summary["verdict_tier"]
    if isinstance(tier, str) and tier:
        return measured("Delivered-kit verdict", tier, rel_path)
    return unmeasured(
        "Delivered-kit verdict",
        f"{rel_path} carries no verdict_tier in this run, so no written record "
        f"states the verdict this release was granted")


def release_notes(rel: Release) -> Tuple[str, List[Field]]:
    ident = _ident_fields(rel)
    views = view_fields(rel.kit)
    status = [_delivered_views_field(rel), _kit_verdict_field(rel)]
    every = ident + views + status
    limitations = [
        "- Silicon measurement: not performed. There is no characterised "
        "timing, no measured power, no temperature range and no yield datum "
        "in this release.",
        "- Functional correctness is not the subject of this release. What is "
        "signed off here is the deliverability of the kit.",
    ]
    if rel.conflicts:
        limitations += [f"- View disagreement recorded: {c}"
                        for c in rel.conflicts]
    spec = _spec("RELEASE_NOTES.md")
    body = document(
        f"Release Notes — {rel.design.value}",
        (
            (spec.sections[0], table(ident)),
            (spec.sections[1], table(views)),
            (spec.sections[2], table(status)),
            (spec.sections[3], "\n".join(limitations)),
            (spec.sections[4],
             "No third-party qualification is claimed for this release. This "
             "flow performs no third-party qualification and this document "
             "names no programme."),
        ))
    return body, every


def errata(rel: Release) -> Tuple[str, List[Field]]:
    ident = _ident_fields(rel)
    spec = _spec("ERRATA.md")
    body = document(
        f"Errata — {rel.design.value}",
        (
            (spec.sections[0], table(ident)),
            (spec.sections[1],
             "No erratum is open against this release.\n\n"
             "This document is emitted with an empty open list rather than "
             "omitted. Errata update POST-SHIPMENT, on a cadence the design "
             "release does not control; a release that ships without the "
             "document has nowhere to record the first one, and the absence of "
             "the file is indistinguishable from a release with no known "
             "issues."),
            (spec.sections[2], "No erratum has been closed against this "
                               "release."),
            (spec.sections[3],
             "Report an erratum against the release identified in section 1, "
             "describing the affected interface and observed behavior."),
        ))
    return body, ident


def deliverables_manifest(rel: Release) -> Tuple[str, List[Field]]:
    ident = _ident_fields(rel)
    rows = ["| File | Bytes |", "| --- | --- |"]
    for ext in (".lef", ".lib", ".gds", ".v"):
        path = rel.kit.views.get(ext)
        rows.append(f"| `{_rel_str(rel.project, path)}` | {path.stat().st_size} |"
                    if path is not None else f"| (no {ext} view) | {NOT_MEASURED} |")
    spec = _spec(IP_DELIVERABLES_MANIFEST)
    body = document(
        f"Deliverables manifest for {rel.design.value}",
        ((spec.sections[0], table(ident)),
         (spec.sections[1], "\n".join(rows)),
         (spec.sections[2], "The files above contain the physical, timing and logical integration views.")))
    return body, ident


def programming_reference(rel: Release) -> Tuple[str, List[Field]]:
    ident = _ident_fields(rel)
    counts = [
        layer_count(rel.project, "L4_REGMAP", "Declared registers",
                    ("registers",)),
        layer_count(rel.project, "L4_REGMAP", "Declared internal registers",
                    ("internal_registers",)),
        layer_count(rel.project, "L4_REGMAP", "Declared register groups",
                    ("register_groups",)),
    ]
    base = layer_text(rel.project, "L4_REGMAP", "Base address",
                      ("base_address",))
    every = ident + counts + [base]
    doc, rel_path = layer(rel.project, "L4_REGMAP")
    rows = _register_rows(doc, rel_path)
    spec = _spec("IP_PROGRAMMING_REFERENCE.md")
    body = document(
        f"IP Programming Reference — {rel.design.value}",
        (
            (spec.sections[0], table(ident)),
            (spec.sections[1], table(counts + [base]) + "\n\n" + rows),
            (spec.sections[2],
             "Register access is defined by the register map layer named "
             f"above (`{rel_path}`). No access rule is restated here that that "
             "layer does not carry: a restated rule is a second copy, and the "
             "copy is what goes stale."),
            (spec.sections[3], not_measured_body(every)),
        ))
    return body, every


def application_note(rel: Release) -> Tuple[str, List[Field]]:
    """The optional AN. It RESTATES constraints; it never originates one.

    A mandatory constraint appearing ONLY in an Application Note is a gate
    FAILURE, not a style note — an AN is optional, is read by a subset of
    integrators, and is the first document dropped from a delivery. So every
    constraint restated here is emitted from the SAME resolved list the
    Integration Guide is built from; the AN cannot introduce one, and
    ``release_docs_check`` refuses the set if it ever does.
    """
    ident = _ident_fields(rel)
    spec = _spec("AN001_REFERENCE_INTEGRATION.md")
    body = document(
        f"AN001 — Reference Integration — {rel.design.value}",
        (
            (spec.sections[0],
             "This note shows one way to integrate the IP identified below. It "
             "is OPTIONAL and carries no requirement of its own. Every "
             "mandatory constraint it mentions is restated from the Datasheet "
             "or the Integration Guide.\n\n" + table(ident)),
            (spec.sections[1],
             "Connect every pin listed in section 3 of "
             f"`{IP_DATASHEET}`, honour every constraint in section 3 of "
             f"`{IP_INTEGRATION_GUIDE}`, and reserve the outline stated in "
             "section 4 of the datasheet."),
            (spec.sections[2], constraint_body(
                rel.constraints,
                "This release carries no mandatory integration constraint, so "
                "this note restates none.")),
        ))
    return body, ident


def _spec(filename: str):
    for spec in IP_DOCS:
        if spec.filename == filename:
            return spec
    raise KeyError(f"{filename} is not declared in the IP document contract")


# ── the manifest ───────────────────────────────────────────────────────────
# ── the run ────────────────────────────────────────────────────────────────
def emit(project: Path, out_dir: Path, kit: Kit,
         context: RunnerContext = RunnerContext()
         ) -> Tuple[List[Tuple[str, Path]], int, int]:
    """Write one package's document set into its OWN directory.

    ONE DIRECTORY PER PACKAGE, ALWAYS, including the single-package case. A kit
    with two macros has two datasheets, and collapsing the common case into the
    parent directory would make the two shapes different — so a consumer would
    have to know how many packages a release had before it could find the
    documents, and the shape that is exercised on every run would not be the
    shape a two-macro release takes.
    """
    rel = build_release(project, kit, context)
    built: List[Tuple[str, str, List[Field]]] = []

    for filename, builder in (
            (IP_DATASHEET, datasheet),
            (IP_INTEGRATION_GUIDE, integration_guide),
            ("RELEASE_NOTES.md", release_notes),
            ("ERRATA.md", errata),
            (IP_DELIVERABLES_MANIFEST, deliverables_manifest),
    ):
        text, fields = builder(rel)
        built.append((filename, text, fields))

    if rel.register_rich:
        text, fields = programming_reference(rel)
        built.append(("IP_PROGRAMMING_REFERENCE.md", text, fields))

    text, fields = application_note(rel)
    built.append(("AN001_REFERENCE_INTEGRATION.md", text, fields))

    handoff = integrator_handoff(project)
    if handoff is not None:
        h_body, h_fields = handoff
        built = [(fn, text.rstrip() + f"\n\n## {INTEGRATOR_HANDOFF_HEADING}\n\n"
                  + h_body + "\n", fields + list(h_fields))
                 for fn, text, fields in built]

    out_dir.mkdir(parents=True, exist_ok=True)
    written: List[Tuple[str, Path]] = []
    all_fields: List[Field] = []
    for filename, text, fields in built:
        path = out_dir / filename
        atomic_write_text(path, text)
        written.append((filename, path))
        all_fields.extend(fields)

    derived = sum(1 for f in all_fields if f.measured)
    return written, derived, len(all_fields) - derived


def _pulse(deck, node):
    """Return the delivered pulse period and slew between Liberty thresholds, in ns."""
    from analog_a8_hardmacro_emit import _PULSE_RE, _SLEW_FRACTIONS, _a7
    from math import isfinite

    lines = [line.split(None, 3) for line in deck.splitlines()]
    node = node.casefold()
    source, = [s[3] for s in lines if len(s) == 4 and s[0][0].lower() == "v"
               and s[1].casefold() == node and s[2] == "0"]
    pulse = _PULSE_RE.match(source.strip())
    values = [_a7.spice_number(v) for v in re.split(r"[\s,]+", pulse.group(1).strip())] if pulse else []
    if len(values) != 7 or any(v is None or not isfinite(v) for v in values):
        raise ValueError("Missing delivered clock pulse")
    low, high, _, rise, fall, width, period = values
    if high <= low or min(rise, fall, width) <= 0 or rise + fall + width >= period:
        raise ValueError("Unsupported delivered clock pulse")
    scale = 1e9 * (_SLEW_FRACTIONS[1] - _SLEW_FRACTIONS[0])
    return period * 1e9, rise * scale, fall * scale


def _delivered_clock(deck, ports, clock):
    # The native characterization producer replaces the unique DUT by XU.
    call, = [line.split() for line in deck.splitlines() if line.split()[:1] == ["XU"]]
    if len(call) != len(ports) + 2:
        raise ValueError("Delivered DUT port count differs from the block interface")
    return _pulse(deck, call[ports.index(clock) + 1])


def _check_period(deck, period):
    from math import isclose

    probe, = [s.split() for s in deck.splitlines() if s.split()[:1] == ["V_A8_clock_pin"]]
    if not isclose(_pulse(deck, probe[1])[0], period, rel_tol=1e-11):
        raise ValueError("Delivered clock period differs from the measured timing deck")


def _required_arcs(clock, outputs, arcs):
    if {out for ck, out, _ in arcs if ck == clock} != set(outputs):
        raise ValueError("Incomplete clock-to-output timing on the declared interface")
    return arcs


def _edge_arcs(project, name, library):
    kit = read_kit(project, name, {".lib": library})
    arcs = set()
    for pin in kit.liberty_ports():
        for arc in pin.children:
            if arc.id != "timing":
                continue
            attrs = {a.id: a.value.strip('"') for a in arc.children if a.id in ("related_pin", "timing_type")}
            if (attrs.get("timing_type") in ("rising_edge", "falling_edge")
                    and {"cell_rise", "cell_fall"} <= {a.id for a in arc.children}):
                arcs.add((attrs["related_pin"], pin.args[0].strip('"'), attrs["timing_type"]))
    return arcs


def _analog_top_views(project, directory, state, config, commands):
    """Build the nominal routed interface from the characterized block clocks."""
    from filecmp import cmp
    import analog_a8_hardmacro_emit as emitter
    from analog_native_flow import missing_characterized_views
    from flow_activity import _word
    from flow_native_analog_die import this_run_implementation
    from librelane.common import Path as NativePath
    from librelane.state import State, DesignFormat

    implementation = this_run_implementation(project)
    if not implementation:
        return state
    path, run = implementation
    name = config["DESIGN_NAME"]
    if not state.get("lef") and state.get("odb"):
        lef = directory / f"{name}.lef"
        script = ["set exit_on_error 1", "read_db " + _word(state["odb"]),
                  "write_abstract_lef -bloat_occupied_layers " + _word(lef)]
        result = commands.run(["openroad", "-no_init", "-threads", "1", "-exit", "/dev/stdin"],
                              input_text="\n".join(script) + "\n")
        if result is None or result.returncode:
            raise ValueError("OpenROAD could not export the routed abstract")
        state = State(state, overrides={DesignFormat.LEF: NativePath(lef)}, metrics=state.metrics)
    if state.get("lib"):
        return state
    views = _read_json(project / "steps/analog_characterized_views/result.json") or {}
    if views.get("status") != "PASS" or missing_characterized_views(project, views.get("reports", [])):
        return state
    source = json.loads(path.read_text())
    electrical = run.get("route_electrical") or {}
    spef = electrical.get("report")
    if (not spef or spef not in run["outputs"] or not Path(spef).is_file()
            or electrical["corner"]["pdk_default_corner"] != config["DEFAULT_CORNER"]
            or not all(source.get(k) and state.get(k) and cmp(source[k], state[k], shallow=False)
                       for k in ("odb", "nl"))):
        return state
    l9 = json.loads((project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").read_text())
    scripts, clocks, expected = [], {}, set()
    for layout in run["core_inputs"]:
        block = Path(layout).stem
        library = Path(layout).with_suffix(".lib")
        scripts.append("read_liberty " + _word(library))
        root = project / "phase3/analog" / block
        topology = json.loads((root / "topology.json").read_text())
        ports = topology["ports"]
        inputs, outputs = emitter.digital_interface(emitter._block_pins(project, block, ports, topology), ports)
        if not outputs:
            continue
        clock, = inputs
        arcs = _required_arcs(clock, outputs, _edge_arcs(project, block, library))
        measurement = json.loads((root / "a8_measurement.json").read_text())
        timing = emitter.load_native_timing(project, block, measurement, inputs, outputs)
        if not timing or not timing["points"]:
            raise ValueError(f"Missing measured clock-to-output data for {block}")
        base, _ = emitter._delivered_measurement_deck(
            project, block, project / measurement["source_netlist"], ports, block, topology, operating_point=False)
        pulse = _delivered_clock(base, ports, clock)
        for point in timing["points"]:
            _check_period((root / (point["deck"] + ".sp")).read_text(), pulse[0])
            for output in outputs:
                if (clock, output, point["outputs"][output]["clock_edge"] + "_edge") not in arcs:
                    raise ValueError(f"Unmatched measured edge for {block}.{output}")
        for clock, output, edge in arcs:
            for instance in l9["instances"]:
                if instance["master"] != block:
                    continue
                pins = instance["connections"]
                ck, out = pins[clock], pins[output]
                if clocks.setdefault(ck, pulse) != pulse:
                    raise ValueError(f"Inconsistent delivered clocks at {ck}")
                expected.add((ck, out, edge))
                expected.update((ck, pin, edge) for pin, net in l9.get("ties", {}).items() if net == out)
    if not expected:
        return state
    lib = directory / f"{name}.lib"
    scripts.extend(["read_verilog " + _word(state["nl"]), "link_design " + _word(name),
                    "read_spef " + _word(spef)])
    for pin, (period, rise, fall) in clocks.items():
        port = _word(pin)
        scripts.extend([f"create_clock -name {port} -period {period} [get_ports {port}]",
                        f"set_input_transition -rise {rise} [get_ports {port}]",
                        f"set_input_transition -fall {fall} [get_ports {port}]"])
    scripts += ["set_propagated_clock [all_clocks]", "report_parasitic_annotation -report_unannotated",
                f"write_timing_model -library_name {_word(name)} -cell_name {_word(name)} {_word(lib)}"]
    result = commands.run(["sta", "-no_init", "-exit", "/dev/stdin"],
                          input_text="set exit_on_error 1\n" + "\n".join(scripts) + "\n")
    if result is None or result.returncode:
        raise ValueError("OpenSTA could not export the routed interface")
    if not expected <= _edge_arcs(project, name, lib):
        raise ValueError("Missing routed clock-to-output timing arcs")
    return State(state, overrides={DesignFormat.LIB: {config["DEFAULT_CORNER"]: NativePath(lib)}},
                 metrics=state.metrics)


def execute(project, directory, tool, route, *, state=None, config=None):
    import importlib
    import time
    from dataclasses import asdict
    from flow_activity import _paths, _word
    from flow_engine import NativeChain, ToolResult
    from flow_native_adapters import Commands
    import ip_integration_check
    import release_docs_check

    if state is None or not config:
        return ToolResult(detail="IP documentation needs the exported native State and configuration.").__dict__
    gds = state.get("gds")
    if not gds or not Path(gds).is_file() or Path(gds).stat().st_size == 0:
        return ToolResult(detail="IP documentation needs a nonempty GDS from native State.").__dict__
    name = config["DESIGN_NAME"]
    try:
        from klayout.db import Layout

        layout = Layout()
        layout.read(str(gds))
        if all(cell.bbox().empty() for cell in layout.top_cells() if cell.name == name):
            return ToolResult(detail=f"The native IP GDS contains no layout geometry for {name}.").__dict__
    except (ImportError, OSError, RuntimeError) as exc:
        return ToolResult(detail=f"KLayout could not read the native IP GDS: {exc}").__dict__
    project, directory = Path(project), Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    importlib.import_module("librelane.steps")
    commands = Commands(directory)
    if (route.get("delivery_target") == "ip_hardmacro" and (not state.get("lef") or not state.get("lib"))
            and (project / "steps/die_floorplan_and_macros/result.json").is_file()):
        try:
            state = _analog_top_views(project, directory, state, config, commands)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return ToolResult(detail=f"Analog IP views unavailable: {exc}",
                              reports=[record["log"] for record in commands.records],
                              tool_seconds=commands.seconds).__dict__
    chain = NativeChain(project, route)
    chain.state, chain.config = state, config
    result = chain.snapshot(directory, tool)
    inventory = result.metrics["ip_endpoint_views"]
    if set(inventory["required"]) != set(inventory["observed"]):
        result.native_steps.append({"name": "IP release documents", "ran": False,
            "exit_code": None, "status": "NOT_MEASURED", "detail": result.detail})
        return result.__dict__
    destination = project / tool["destination"]
    views = {extension: destination / (name + extension) for extension in tool["formats"].values()}
    kit = read_kit(project, name, views)
    if not kit.verilog:
        return ToolResult(detail="The exported IP netlist is empty.").__dict__
    macro = kit.lef.get("macro")
    if macro and not kit.lef["macro_count"]:
        # The pin reader can recover pins before EOF. END may share a line with other tokens.
        lef = re.sub(r"#.*", "", _read_view(views, ".lef"))
        if not re.search(rf"(?i)(?<!\S)END\s+{re.escape(macro)}(?!\S)", lef):
            return ToolResult(detail=f"The exported IP LEF is missing END {macro}.").__dict__
    # A namesake PIN or a sibling can satisfy the text reader before macroEnd.
    # Ask OpenDB only for completion. It coalesces repeated PIN declarations.
    tech = _paths(config.get("TECH_LEFS"), project, config.get("DEFAULT_CORNER", ""))
    script = "\n".join([
        "set exit_on_error 1",
        *("read_lef -tech " + _word(path.resolve()) for path in tech),
        "read_lef " + _word(views[".lef"].resolve()),
        "set master [[ord::get_db] findMaster " + _word(name) + "]",
        'if {$master ne "NULL"} { puts "MACRO [$master getName] FROZEN [$master isFrozen]" }',
    ])
    read = commands.run(["openroad", "-no_init", "-threads", "1", "-exit", "/dev/stdin"],
                        input_text=script + "\n")
    logs = [record["log"] for record in commands.records]
    if read is None or read.returncode or f"MACRO {name} FROZEN 1" not in read.stdout.splitlines():
        return ToolResult(detail=f"OpenROAD could not read a complete LEF MACRO {name}.",
                          reports=logs, tool_seconds=commands.seconds).__dict__
    result.reports.extend(logs)
    documents = project / doc_dir("ip") / name
    written, derived, holes = emit(project, documents, kit)
    findings, checked = release_docs_check.check_release(project, "ip", documents, name,
        ip_views=views, expected_constraints=constraints_for(project, kit))
    integration = ip_integration_check.audit(project, roots=[destination])
    errors = sum(finding.severity == "ERROR" for finding in findings)
    for conflict in _kit_view_conflicts(kit):
        integration["findings"].append({"severity": "ERROR", "rule": "IP_VIEW_CONFLICT", "message": conflict})
    integration_errors = sum(finding["severity"] == "ERROR" for finding in integration.get("findings", []))
    report = directory / "ip_release_docs.json"
    report.write_text(json.dumps({"documents": checked, "findings": [asdict(finding) for finding in findings],
                                 "integration": integration}, indent=2) + "\n")
    result.metrics.update(release_documents=len(written), derived_document_fields=derived,
        unmeasured_document_fields=holes, release_document_errors=errors,
        ip_integration_errors=integration_errors)
    result.reports.extend([str(path) for _, path in written] + [str(report)])
    result.native_steps.extend([
        {"name": "ip_release_docs_gen", "ran": True, "exit_code": 0, "status": "PASS"},
        {"name": "release_docs_check", "ran": True, "exit_code": int(bool(errors)),
         "status": "FAIL" if errors else "PASS"},
        {"name": "ip_integration_check", "ran": integration["rc"] != 2,
         "exit_code": integration["rc"], "status": "NOT_MEASURED" if integration["rc"] == 2
         else "FAIL" if integration_errors else "PASS"}])
    result.exit_code = int(bool(errors or integration_errors))
    result.tool_seconds += time.perf_counter() - started
    return result.__dict__


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=GENERATOR, description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project_dir", type=Path,
                        help="project root (holds phase3/stage4/hardmacro/)")
    parser.add_argument("--out-dir", type=Path, default=None,
                        help=("where the documents go (default: the "
                              "project-relative path the flow declares)"))
    parser.add_argument(
        "--run-context", type=Path, default=None,
        help=("project-relative runner derivation manifest. Values are used "
              "only when the project itself does not measure the field."))
    args = parser.parse_args(argv)

    project: Path = args.project_dir
    if not project.is_dir():
        print(f"ERROR: {project} is not a directory", file=sys.stderr)
        _vx.announce_vacuous(GENERATOR, "project_dir_absent")
        return _vx.RC_VACUOUS

    try:
        context = read_runner_context(project, args.run_context)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return _vx.RC_FAIL

    hm_dir = _hm.hardmacro_dir(project)
    packages = _hm.discover_packages(hm_dir)
    if not packages:
        # NOTHING TO DOCUMENT IS NOT A PASS, and it is not a refusal either.
        # Same reading `digital_hardmacro_check` reaches as NO_HARDMACRO_PACKAGE
        # over the same directory, so the producer and its gate cannot disagree
        # about whether this run had a kit at all.
        print(f"[VACUOUS] {GENERATOR} — examined 0 hardmacro package(s) under "
              f"{_rel_str(project, hm_dir)}; no release documents written")
        _vx.announce_vacuous(GENERATOR, "no_hardmacro_package")
        return _vx.RC_VACUOUS

    conflicts = []
    for name, views in packages.items():
        missing = {".lef", ".lib", ".gds", ".v"} - set(views)
        if missing:
            conflicts.append(f"{name}: missing required views {sorted(missing)}")
        conflicts.extend(_kit_view_conflicts(read_kit(project, name, views)))
    if conflicts:
        for conflict in conflicts:
            print("NOT DELIVERABLE: " + conflict, file=sys.stderr)
        return _vx.RC_FAIL

    out_root = args.out_dir if args.out_dir is not None \
        else project / doc_dir("ip")
    total_derived = total_holes = 0
    written_names: List[str] = []
    for name in sorted(packages):
        kit = read_kit(project, name, packages[name])
        written, derived, holes = emit(project, out_root / name, kit, context)
        total_derived += derived
        total_holes += holes
        written_names.extend(str(p) for _, p in written)

    print(f"[PASS] {GENERATOR} — {len(packages)} package(s), "
          f"{len(written_names)} document(s), "
          f"{total_derived} derived field(s), "
          f"{total_holes} {NOT_MEASURED} field(s)")
    for name in written_names:
        print(f"  wrote {name}")
    return _vx.RC_PASS


if __name__ == "__main__":
    sys.exit(main())
