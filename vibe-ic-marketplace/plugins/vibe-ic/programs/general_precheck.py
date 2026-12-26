#!/usr/bin/env python3
"""general_precheck.py — the tape-out precheck for a design with NO operator.

ENFORCEMENT: advisory here — this gate is not in
``phase3_one_shot_runner._DECLARED_SIGNOFF_GATES``; no one-shot runner invokes it
inline at all. It runs as the FIRST ARM of step 37.5ic, invoked by
``tapeout_precheck``, whose rc IS that step's verdict — so a refusal here refuses
the step. (Until 2026-08-20 it was step 37.5self's own ``program_exit_zero``
clause; the step was retired and this ladder became an arm rather than a route,
which STRENGTHENS the channel: it now runs on every design reaching 37.5ic
instead of only on the ones carrying a self-tape-out marker.) "advisory" names
the RUNNER channel it is absent from, not a verdict this gate cannot reach. The
same words its sibling ``tapeout_readiness_check`` carries, for the same reason
and about the same channel: wiring a new gate into the runner changes what a real
run blocks on, which is the flow owner's call and is recorded here rather than
taken. Declared because vibe-ic#886 counts an undeclared AUDIT_ONLY gate as an
enforcement decision nobody made — and declaring `blocking` instead was MEASURED
to be worse: the audit reads it against the wiring and reports
``contradiction::general_precheck``, because a gate no runner invokes cannot
block in the venue the word names. Kept in the first 4 kB: `declared_intent`
reads only `text[:4000]`.

WHY THIS EXISTS
===============
The only tape-out precheck this tree had was `tapeout_readiness_check`, which
runs the SHUTTLE OPERATOR's own container. That is the right design for a
design going to that shuttle — an outside party's refusal is the verdict, and a
gate we wrote can be made to pass by editing it. But it is specific to ONE
operator and ONE PDK, and a design doing its own tape-out has nothing to run.

MEASURED, on the flow as it stood (`flow/phase1_phase2_phase3.yaml`, v1.10.98):
step 0.5ic wrote two router files for what are actually THREE routes —
`slots/*.yaml` selected the operator's container (37.5ic) and `NO_TEMPLATE.txt`
selected the IP/hardmacro terminal (37.5ip). A CHIP doing its own tape-out has
no operator template, so 37.5ic's condition excluded it, and it is a die rather
than an IP, so 37.5ip was the wrong terminal for it. Such a design reached
tape-out having passed NO submission check of any kind.

THIS IS ~450 LINES OF ASSEMBLY, NOT A NEW ENGINE
================================================
The operator's precheck is itself a LibreLane `SequentialFlow`: 8 custom step
classes, of which 6 are general and only 2 are operator-specific
(`KLayout.GenerateID`, whose ID ENCODING is theirs, and `KLayout.CheckPadMask`,
whose PAD MASK is theirs). Everything else — DRC, density, antenna, Magic DRC —
is stock. So the general precheck is not a reimplementation of their engine. It
is the same ladder with their two steps removed and the general ones sourced
from where they can be sourced without them.

THREE CLASSES OF CHECK, AND WHERE THE TRUTH COMES FROM
======================================================
    OWN_GEOMETRY   Needs no PDK data and no tool. Read straight out of the
                   GDSII record stream by `_gds_geometry`: origin, top cell,
                   zero-area polygons, database unit.
    DELEGATED      The PDK's own rules. DRC deck, density, antenna, Magic DRC.
                   We CALL the in-tree checker that calls the deck. We never
                   reimplement a rule, a window or a ratio — a copy of one
                   here would be OURS, editable, and able to drift into
                   passing, which is precisely the property that makes the
                   operator's container stronger than anything we write.
    DECLARED       Needs something a human wrote down: the die size, whether a
                   seal ring is required, which layers are forbidden. Compared
                   against `_tapeout_declaration`'s 20 questions. An
                   unanswered question is NOT_DETERMINED here — never a pass,
                   and never a default.

THE ORIGIN CHECK IS THE ONE ADDITION, AND IT IS JUSTIFIED BY MEASUREMENT
========================================================================
The operator's container has no standalone origin check of its own — origin is
folded into their `KLayout.CheckSize`, which also needs their slot table, so a
design with no slot cannot run it. `resolve_in_tree_coverage` recomputed on
this tree reported `KLayout.CheckSize` UNCOVERED: none of
`die_slot_dimension_check`, `seal_ring_check`, `frame_dimension_check` existed.

It is the gate a negative control caught, and the known positive is real and
published. MEASURED on `u_hawaii_adc` sky130A,
`phase3/stage4/gds/ldo.gds` (sha256 369719cf…):

    top cells                 ['ldo']            declared top: u_hawaii_adc
    flattened bbox (um)       (-4.5, -223.305) .. (328.08, 240.11)
    width x height (um)       332.580 x 463.415

and that file is BYTE-IDENTICAL to `phase3/analog/hardmacro/ldo/ldo.gds`. The
negative origin is not corruption and not a GDS-writer defect: every device
cell in it is origin-CENTRED by its generator's convention, and the macro's own
LEF DECLARES the offset — `ORIGIN 4.500 223.305 ; SIZE 332.580 BY 463.415 ;`,
matching the measured box to the micron. It is legal for a HARDMACRO and it is
not legal for a DIE, and what happened is that an analog hardmacro was copied
into the chip-GDS position. So the origin check fires there, and firing there
is correct — the thing in the chip position is not a chip. That is why
`deliverable` is the first question the declaration asks and the first answer
this program reads.

THE TWO OPERATOR-SPECIFIC STEPS ARE EXCLUDED, AND SAID SO
=========================================================
`KLayout.CheckPadMask` and `KLayout.GenerateID` are NOT in this ladder, because
there is no operator, so there is no pad mask and no id encoding to check
against. They are listed in the report under `operator_specific_excluded` with
that reason. Silently dropping them would make this ladder look shorter than
the operator's for no stated cause, and a reader comparing the two reports side
by side has to be able to see that the difference is deliberate.

THE THREE VERDICTS, AND WHY THERE ARE ONLY THREE
================================================
Identical to `tapeout_readiness_check`, on purpose, so the two reports read the
same way:

    PASS            every ladder step ran and carries passing evidence.
    FAIL            a step refused, against the layout or the declaration.
    NOT_DETERMINED  no verdict was obtained: no layout, an unreadable layout,
                    a question left unanswered, or a delegated checker that
                    could not run. "NOT DETERMINED" beats a guess.
    NOT_APPLICABLE  the technology has no such facility, or the validated IP
                    deliverable is outside the declaration schema's required
                    scope and has no explicit ring requirement. Does not block
                    a PASS; it is not evidence that a ring was measured.

No `SKIPPED` or `BLOCKED`. The three-verdict rule above was written because `SKIPPED` / `N/A` /
`BLOCKED` all read as "nothing to worry about here" in an aggregate, and
nothing-to-worry-about is exactly what a design nobody checked is not entitled
to. That reasoning is intact and is what the derivation requirement enforces:

    DECLARED not-applicable   REFUSED. `seal_ring_required: false` is a design
                              saying "do not check this". It stays
                              NOT_DETERMINED and the evidence says why.
    DERIVED  not-applicable   ADMITTED. The PDK volume ships no seal-ring
                              generator at all, so there is no facility to
                              exercise and nothing was skipped — there was
                              nothing there. The report names the volume and
                              the path that was absent, so a reader can check
                              the derivation instead of taking the word.

The declaration schema also owns deliverable applicability: section 2C is a
DIE obligation, not an unconditional HARDMACRO obligation. Only a validated
declaration selecting the IP route may use this scope. Retained catalogue
slots are informational only when `submission_template_check` confirms the
existing non-obligation and validates their records and hashes. An affirmative
operator binding retains the SHUTTLE route even for HARDMACRO.
An explicit `seal_ring_required: true` always reaches the
physical checker, including when no PDK generator was found. A malformed or
unanswered deliverable never earns contract-based NOT_APPLICABLE.

MEASURED over the six PDK volumes the pinned image carries (image label
0.3.46, `_pdk_layer_authority`): two ship the generator, three do not, and one
name resolves to no volume at all and stays NOT_DETERMINED. A tier nothing can
reach would be decoration; a tier every design can reach would be the hole.

`INFO` IS THE FIFTH, AND IT IS NOT A VERDICT ABOUT THE LAYOUT. `General.
FlowMarkerLayers` reports which layers in this GDS THIS FLOW put there — a fact
no design can pass or fail, and one a reader of a tape-out report must have.
It is a row rather than a sentence inside another rung's prose for the reason
`_check_drc` gives about its own waiver disclosure: the number of things set
aside is the single most review-relevant fact a sign-off carries, and burying it
makes the report quieter than the run it describes.

EXIT CODES
==========
    0  PASS
    1  FAIL **and** NOT_DETERMINED — every non-pass
    2  usage / unreadable input

rc 3 is NOT used (`flow_compliance_check` reads it as PASS_WITH_WAIVERS and
promotes the step to WAIVED-DEFERRED). rc 2 is not used for NOT_DETERMINED
either: this repo credits a rc-2 `VACUOUS_PASS` as a pass repo-wide. Either
would route "we did not find out" back into a green light.

DENOMINATOR
===========
Every verdict line states how many ladder steps were required, how many carry
evidence, how many declaration questions were answered out of 18, and which
layout was examined. A run that examined no layout says `layouts_found=0` and
refuses rather than passing over an empty set.

chip-AGNOSTIC: no vendor, foundry, process node, SKU, chip codename or design
literal. Every layer number, dimension, top-cell name and PDK path is read from
the layout or from the declaration.

USAGE
-----
    python3 general_precheck.py <project>
        [--gds PATH]            # default: discovered under the project
        [--declaration PATH]    # default: <project>/input/submission_template/
                                #          tapeout_declaration.json
        [--json OUT]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import _gds_geometry as _geom                                   # noqa: E402
import _pdk_layer_authority as _pdkauth                         # noqa: E402
import _tapeout_declaration as _decl                            # noqa: E402
import _submission_template as _template                       # noqa: E402
import submission_template_check as _template_check            # noqa: E402
import plugin_manifest_discovery as _pmd                        # noqa: E402
from _atomic_artefact import write_text as atomic_write_text    # noqa: E402

ATTRIBUTION = "general_precheck"

PASS = "PASS"
FAIL = "FAIL"
NOT_DETERMINED = "NOT_DETERMINED"
#: Admitted ONLY for a fact about the process — see the four-verdict note in
#: the module docstring. Never reachable from a declaration.
NOT_APPLICABLE = "NOT_APPLICABLE"
#: A DISCLOSURE, not a verdict about the layout. A rung that reports something a
#: reader must see and that no design can pass or fail — see the note in the
#: module docstring. Carries evidence, and never blocks.
INFO = "INFO"

#: Where the truth for a step comes from. Recorded per step in the report,
#: because "we measured this" and "we asked the PDK" and "we compared it to
#: what you told us" are three different strengths of claim.
OWN_GEOMETRY = "OWN_GEOMETRY"
DELEGATED = "DELEGATED"
DECLARED = "DECLARED"

#: Where this gate's verdict belongs. Named once so the producer and any
#: consumer cannot drift onto different paths.
PRECHECK_ARTEFACT = "reports/phase3/general_precheck.json"

#: Layout discovery. Identical to `tapeout_readiness_check._LAYOUT_GLOBS` so a
#: design cannot be judged on one file by one gate and a different file by the
#: other. Nothing here is chip-specific.
_LAYOUT_GLOBS: Tuple[str, ...] = (
    "phase3/stage4/gds/*.gds",
    "phase3/stage4/gds/*.gds.gz",
    "phase3/stage4/gds/*.oas",
    "**/stage4/gds/*.gds",
)

#: The operator's ladder steps that this route CANNOT and MUST NOT run, with
#: the reason each one is out. Reported, never silently dropped.
OPERATOR_SPECIFIC_EXCLUDED: Tuple[Tuple[str, str], ...] = (
    ("KLayout.CheckPadMask",
     "the pad mask is the OPERATOR's, published per purchasable slot. With no "
     "operator there is no mask to check the pad openings against, and a mask "
     "of our own invention would be a rule we wrote pretending to be theirs."),
    ("KLayout.GenerateID",
     "the die-identification cells and their ID ENCODING are the OPERATOR's, "
     "shipped as pre-built fixtures in their project template. With no "
     "template there are no fixtures and no encoding to conform to."),
)

#: Where a DELEGATED checker's artefact goes. THIS LADDER'S OWN DIRECTORY, with
#: basenames of its own, and both halves of that are load-bearing.
#:
#: Until this constant existed, the five delegates wrote to the FLOW'S canonical
#: report paths — `reports/phase3/{die_finishing,antenna_signoff,drc_router,
#: drc_signoff,density_signoff}.json` — four of which the flow itself produces
#: from a step gate, and three of which a step declares as a `required_output`.
#: This ladder therefore OVERWROTE four sign-off artefacts it does not own, with
#: the output of a WEAKER invocation. MEASURED on `reports/phase3/drc_signoff.json`,
#: the two argv forms aimed at that one path:
#:
#:     step 31   drc_report_check . --mode drc --signoff \
#:                   --under reports/phase3/drc_signoff.rpt --json <path>
#:               -> 811 B, findings [DRC_REPORT_EXISTS, SCOPE_NOT_FOUND],
#:                  summary.scoped_under = ['reports/phase3/drc_signoff.rpt']
#:     here      drc_report_check . --mode drc --json <path>
#:               -> 308 B, findings [DRC_REPORT_EXISTS], no scope keys at all
#:
#: `--signoff` is a WRAPPER flag adding two independent refusals (a producer
#: that is a rule deck applied to a layout, and evidence of a streamed layout);
#: `--under` scopes discovery to the artefact step 31 declares. This ladder
#: passes neither, so what it left behind was a strictly weaker verdict wearing
#: the sign-off's filename — and `signoff_ladder_run.check_tier_1_drc` grades
#: release-gating tier T1 off that file while `final_report_generate` echoes it
#: into the sign-off summary a reader treats as the deliverable.
#:
#: THE BASENAMES ARE DIFFERENT TOO, not just the directory. Discovery in this
#: tree is by recursive glob — `reports/**/drc_signoff.json`,
#: `reports/**/antenna.json`, `reports/**/metal_density*.json` — so a copy of
#: ours under a private directory keeping the canonical NAME would still be
#: found and could still be graded as the sign-off. `test_general_precheck`
#: asserts no delegate report path collides with anything the flow declares or
#: designates, so the next delegate added cannot reintroduce this.
DELEGATE_REPORT_DIR = "reports/phase3/general_precheck"

#: How a delegated checker is invoked and what its rc means. `argv_tail` is
#: appended after the project directory. `report_rel` is where the checker's
#: own artefact goes, so the evidence quoted is the checker's, not ours.
#:
#: rc MAPPING, and the one that matters: rc 2 is NOT_DETERMINED here. Repo-wide
#: a rc-2 is credited as `VACUOUS_PASS`; a checker that could not find its
#: input has not cleared the design, and crediting it would put the exact state
#: this program exists to publish back into a green light.
@dataclass(frozen=True)
class Delegate:
    program: str
    argv_tail: Tuple[str, ...]
    report_rel: str
    positional: str = "project"      # "project" | "reports_dir"


#: Delegates that judge against a PDK's OWN stated rules and therefore cannot
#: reach a verdict without being told which PDK. Named as a set so that adding
#: one is a decision a reader can see, not a flag buried in an argv tuple.
_PDK_AWARE_DELEGATES = frozenset({"metal_layer_density_check"})


@dataclass(frozen=True)
class Step:
    step_id: str
    label: str
    order: int
    source: str
    refuses_on: str
    delegate: Optional[Delegate] = None
    note: str = ""


# --------------------------------------------------------------------------- #
# THE LADDER — the operator's own step order, minus their two steps, plus ours.
#
# Stated in SUBMISSION-FAILURE ORDER, which is upstream's own sequence: a
# reader going top to bottom hits the refusals where a real submission would,
# so the first FAIL is the first thing that would actually stop a hand-off.
#
# `General.*` ids are OURS and are prefixed so they cannot be mistaken for a
# step the operator's tool emits. Two of them are additions with no upstream
# analogue and each says why below.
# --------------------------------------------------------------------------- #
LADDER: Tuple[Step, ...] = (
    Step("KLayout.ReadLayout", "Read the Layout", 1, OWN_GEOMETRY,
         "the layout file cannot be read as GDSII"),
    Step("General.DatabaseUnit", "Database Unit vs the Tech File", 2,
         DECLARED,
         "the stream's UNITS record disagrees with the declared database unit",
         note="OURS; upstream folds this into its reader. Separated because a "
              "stream written at a different grid than the tech file declares "
              "is off-grid everywhere at once and nothing downstream says so."),
    Step("KLayout.CheckTopLevel", "Check Top-Level Name", 3, DECLARED,
         "more than one top-level cell, or its name is not the declared top"),
    Step("KLayout.CheckSize", "Check Origin and Die Size", 4, DECLARED,
         "the origin is not where it was declared, or the die dimensions do "
         "not match the declared die area",
         note="THE ORIGIN CHECK. Upstream folds origin into this step and "
              "needs its slot table to run it; this compares against the "
              "DECLARATION instead, which is the only source a design with no "
              "operator has."),
    Step("General.SealRing", "Seal Ring Present", 5, DELEGATED,
         "a seal ring was declared as required and the layout does not carry "
         "one",
         delegate=Delegate("die_finishing_check", (),
                           f"{DELEGATE_REPORT_DIR}/precheck_seal_ring.json"),
         note="Placed here because this is where the live operator tool "
              "MEASURABLY refused a published layout (2026-08-18, ladder step "
              "3 of 16, 'requires a seal ring (guard ring) around the die')."),
    Step("General.ForbiddenLayers", "No Forbidden Layers Used", 6, DECLARED,
         "the layout draws on a layer the declaration forbids"),
    Step("Checker.KLayoutDensity", "Density Checker", 7, DELEGATED,
         "layer density outside the accepted window",
         delegate=Delegate("metal_layer_density_check", (),
                           f"{DELEGATE_REPORT_DIR}/precheck_density.json",
                           positional="reports_dir")),
    Step("Checker.KLayoutZeroAreaPolygons", "Zero Area Polygons Checker", 8,
         OWN_GEOMETRY, "the layout contains zero-area polygons"),
    Step("Checker.KLayoutAntenna", "Antenna Checker", 9, DELEGATED,
         "antenna ratio violations",
         delegate=Delegate("antenna_report_check",
                           ("--under", "reports/phase3/antenna.rpt"),
                           f"{DELEGATE_REPORT_DIR}/precheck_antenna.json")),
    Step("Checker.MagicDRC", "Magic DRC Checker", 10, DELEGATED,
         "Magic DRC violations",
         delegate=Delegate("drc_report_check", ("--mode", "drc"),
                           f"{DELEGATE_REPORT_DIR}/precheck_magic_drc.json")),
    Step("Checker.KLayoutDRC", "KLayout DRC Checker", 11, DELEGATED,
         "KLayout DRC violations",
         delegate=Delegate("drc_report_check", ("--mode", "drc"),
                           f"{DELEGATE_REPORT_DIR}/precheck_klayout_drc.json")),
    Step("General.FlowMarkerLayers", "Layers THIS FLOW Wrote", 12,
         OWN_GEOMETRY,
         "nothing — this rung refuses no layout; it DISCLOSES which layers in "
         "the stream came from our own flow rather than from the design",
         note="OURS, and INFO by construction. `def_gds_port_power_restore` "
              "writes port-label text and power-rail markers into the streamed "
              "GDS so `klayout_pdk_lvs` can name the power nets. No PDK layer "
              "table defines them, so without this row they read as unknown "
              "layers to `General.ForbiddenLayers` and as nothing at all to a "
              "human. A FOUNDRY-BOUND GDS MUST NOT CARRY THEM — stripping them "
              "from the deliverable is a separate step, and this row is what "
              "makes their presence visible enough to ask for."),
)


@dataclass
class StepEvidence:
    step_id: str
    label: str
    order: int
    source: str
    verdict: str
    refuses_on: str
    evidence: str = ""
    measured: Optional[Dict[str, Any]] = None
    delegated_to: Optional[str] = None
    returncode: Optional[int] = None
    note: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PrecheckReport:
    project: str
    verdict: str
    reason: str
    layouts_found: int
    layout: Optional[str] = None
    layout_sha256: Optional[str] = None
    layout_binding: Dict[str, Any] = field(default_factory=dict)
    declaration: Optional[str] = None
    declaration_present: bool = False
    declaration_refusals: List[Dict[str, Any]] = field(default_factory=list)
    declaration_audit: Dict[str, Any] = field(default_factory=dict)
    deliverable: str = NOT_DETERMINED
    required_steps: int = 0
    steps_with_evidence: int = 0
    steps: List[StepEvidence] = field(default_factory=list)
    failed_steps: List[str] = field(default_factory=list)
    undetermined_steps: List[str] = field(default_factory=list)
    #: Rungs the TECHNOLOGY has no facility for. Named, never merely absent.
    not_applicable_steps: List[str] = field(default_factory=list)
    #: Rungs that DISCLOSE rather than judge. Named for the same reason.
    info_steps: List[str] = field(default_factory=list)
    #: What THIS FLOW declares it writes into a stream, and where that was read.
    flow_marker_declaration: Dict[str, Any] = field(default_factory=dict)
    #: What the PDK volume answered, and how it was found. Published whether or
    #: not a rung used it, so "the technology was not asked" is visible as a
    #: fact instead of being inferred from a rung's prose.
    technology: Dict[str, Any] = field(default_factory=dict)
    operator_specific_excluded: List[Dict[str, str]] = field(
        default_factory=lambda: [{"step_id": s, "reason": r}
                                 for s, r in OPERATOR_SPECIFIC_EXCLUDED])
    geometry: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["steps"] = [s.as_dict() for s in self.steps]
        d["emitted_by"] = _pmd.emitted_by(ATTRIBUTION)
        return d

    def summary_line(self) -> str:
        """One line that ALWAYS states the denominator."""
        a = self.declaration_audit or {}
        return (
            f"{self.verdict}: general_precheck (no operator) — "
            f"layouts_found={self.layouts_found}, "
            f"ladder_steps_required={self.required_steps}, "
            f"steps_with_evidence={self.steps_with_evidence}, "
            f"failed={len(self.failed_steps)}, "
            f"undetermined={len(self.undetermined_steps)}, "
            f"not_applicable={len(self.not_applicable_steps)}, "
            f"info={len(self.info_steps)}, "
            f"declaration_answered={a.get('answered', 0)}/"
            f"{a.get('questions_total', len(_decl.QUESTIONS))} — {self.reason}")


#: Injectable seam so the delegation is testable with NO EDA tool present.
Runner = Callable[[List[str], Optional[float]], Tuple[int, str, str]]


try:  # sibling module; programs/ is on sys.path when run as a script
    import _watchdog as _wd
except ImportError:  # pragma: no cover - packaged/flattened layouts
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _watchdog as _wd  # type: ignore
def _evidence_tail(text: str, limit: int = 400) -> str:
    """The tail of a delegate's output as WHOLE LINES, never mid-token.

    #2061 R-04: this was `[-400:]`, so a published refusal's evidence began at
    whatever byte fell 400 back from the end -- a point set by the LENGTH OF THE
    PROJECT PATH the delegate happened to echo. Two runs of one tree, differing
    only in where the project lived, published evidence that started in the
    middle of a different token. The cut is advanced to the next line boundary,
    so the window carries whole lines; when the final line alone is longer than
    the budget it is advanced to the next whitespace instead, so it still begins
    on a token. Evidence already inside the budget comes back byte-identical.
    """
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    nl = cut.find("\n")
    if nl != -1:
        return cut[nl + 1:]
    ws = next((i for i, ch in enumerate(cut) if ch.isspace()), -1)
    return cut[ws + 1:] if ws != -1 else cut


#: How many of a delegate's own findings the precheck quotes, and how much of
#: one finding. Whatever is NOT quoted is COUNTED and the report that holds it
#: is named -- see `_delegate_reason`.
_DELEGATE_REASON_MAX_PARTS = 6
_DELEGATE_REASON_PART_CHARS = 200


def _undouble(program: str, text: str) -> str:
    """Drop a leading `"<program>: "` so the caller may prefix it once.

    R-icgate3 — MEASURED on spm run15
    (`reports/phase3/tapeout_precheck.json`, findings[2].message):

        drc_report_check refused: drc_report_check: audit re-emitted to ...

    The delegate names itself at the head of its own stderr and the ladder
    names it again. Two spellings of one fact in eight words is the reader's
    first impression of the refusal.
    """
    text = (text or "").lstrip()
    for lead in (f"{program}: ", f"{program}:"):
        if text.startswith(lead):
            return text[len(lead):].lstrip()
    return text


def _delegate_reason(out: Path, program: str, tail: str) -> str:
    """The delegate's OWN findings, read back from the report it just wrote.

    R-icgate3 — THE REASON IS ALREADY ON DISK; THE LADDER WAS QUOTING CHATTER.
    MEASURED on spm run15, `reports/phase3/tapeout_precheck.json`
    findings[1].message, in full:

        antenna_report_check refused:         "sha256": "c9dc6e...",
                "is_file": true
              },
              ...

    `antenna_report_check` prints its whole report to STDOUT, so
    `stderr.strip() or stdout.strip()` selected the report text and
    `_evidence_tail` returned its closing lines -- a JSON fragment, published as
    the reason a die was refused. The report the delegate had just written to
    `reports/phase3/general_precheck/precheck_antenna.json` said, on the same
    bytes:

        ANTENNA_VIOLATIONS_ZERO: Antenna violations present: 4 (net+pin);
        insert diode or re-route

    and three `ANTENNA_NO_TOOL_SIGNATURE` findings beside it. The same run's
    two DRC rungs published a housekeeping note about the WRAPPER ("audit
    re-emitted to ... by the wrapper") while
    `precheck_magic_drc.json` held `DRC_REAL_VIOLATIONS_FOUND: 10 real DRC
    violation(s) found across 2 report(s) with a determinable count`.

    A REFUSAL NAMES ITS WHOLE SET. Every finding the delegate recorded is
    quoted, in its own order; if there are more than the budget above, the
    number NOT quoted is stated and the report that holds them is named. The
    console tail survives only as the LAST resort, and then it says it is a
    tail -- `tail` is chatter whenever the delegate wrote a verdict, and a
    reader cannot act on chatter.
    """
    doc: object = None
    try:
        doc = json.loads(out.read_text())
    except (OSError, ValueError):
        doc = None
    parts: List[str] = []
    unrendered = 0
    if isinstance(doc, dict):
        findings = [f for f in (doc.get("findings") or [])]
        for f in findings[:_DELEGATE_REASON_MAX_PARTS]:
            if isinstance(f, dict):
                msg = str(f.get("message", "")).strip()
                rule = str(f.get("rule", "?"))
                where = str(f.get("file", "")).strip()
                part = f"{rule}: {msg[:_DELEGATE_REASON_PART_CHARS]}"
                if where:
                    part += f" [{where}]"
                parts.append(part)
            else:
                parts.append(str(f)[:_DELEGATE_REASON_PART_CHARS])
        unrendered += max(0, len(findings) - _DELEGATE_REASON_MAX_PARTS)
        if not parts:
            for key in ("reasons", "reason"):
                val = doc.get(key)
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip()[:_DELEGATE_REASON_PART_CHARS])
                elif isinstance(val, (list, tuple)):
                    vals = list(val)
                    parts.extend(str(r)[:_DELEGATE_REASON_PART_CHARS]
                                 for r in vals[:_DELEGATE_REASON_MAX_PARTS])
                    unrendered += max(0, len(vals) - _DELEGATE_REASON_MAX_PARTS)
                if parts:
                    break
    if not parts:
        # NOT_MEASURED, said as such. The delegate left no readable verdict, so
        # what follows is its console output and is labelled as that, never as
        # a reason.
        cleaned = _undouble(program, tail)
        if not cleaned:
            return (f"no reason could be read: {out.name} holds no readable "
                    f"verdict and the delegate printed nothing")
        return (f"no verdict readable in {out.name}; its console output ended: "
                f"{cleaned}")
    line = "; ".join(parts)
    if unrendered:
        line += (f" [+{unrendered} more finding(s) not quoted here \u2014 all of "
                 f"them in {out.name}]")
    return line


def default_runner(cmd: List[str], timeout: Optional[float]
                   ) -> Tuple[int, str, str]:
    """PROGRESS-supervised delegation to a checker.

    `timeout` is the STALL GRACE, not a runtime bound. As
    `subprocess.run(timeout=)` its expiry returned rc 124 with "[timeout]",
    which the precheck ladder reads as the delegated checker having FAILED —
    a verdict about the design derived from a number that describes this host.
    A checker on a large layout, or on a machine running four other jobs, is
    slow for reasons that say nothing about whether it would have passed. The
    watchdog kills only a delegate whose CPU, I/O and output have ALL sat flat
    for the grace, and says so under its own rc. `None` keeps its meaning of
    "no bound at all"; the supervisor is then given the module default grace,
    which still cannot end a job that is working."""
    grace = (float(timeout) if timeout is not None
             else _wd.DEFAULT_STALL_GRACE_S)
    try:
        res = _wd.run_host_supervised([str(c) for c in cmd],
                                      stall_grace_s=grace)
    except (OSError, subprocess.SubprocessError) as exc:
        return 125, "", f"[runner error] {exc!r}"
    if res.outcome == "launch_error":
        return 125, "", f"[runner error] {res.err}"
    return res.rc, res.out or "", res.err or ""


def discover_layouts(project: Path) -> List[Path]:
    """Every finished layout under `project`, in a stable order.

    Returns [] for a project that has none — a refusal, not a pass over an
    empty set.
    """
    for pattern in _LAYOUT_GLOBS:
        hits = sorted(p for p in project.glob(pattern) if p.is_file())
        if hits:
            return hits
    return []


def _sha256(path: Path) -> Optional[str]:
    import hashlib
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _blank(step: Step) -> StepEvidence:
    return StepEvidence(
        step_id=step.step_id, label=step.label, order=step.order,
        source=step.source, verdict=NOT_DETERMINED,
        refuses_on=step.refuses_on, note=step.note,
        delegated_to=step.delegate.program if step.delegate else None)


def _close(v: float, w: float, dbu_um: Optional[float]) -> bool:
    """Equal to within HALF a database unit.

    The tolerance is the LAYOUT'S OWN GRID, not a constant of ours. A GDSII
    coordinate is an integer count of database units, so a declared micron
    value that lands between two grid points cannot be hit exactly and the
    nearest representable answer is half a unit away. Anything looser would be
    a threshold somebody could widen; anything tighter would refuse a layout
    that is exactly right.

    With no database unit known, falls back to exact equality — the strict
    direction, because guessing a grid is guessing.
    """
    if dbu_um is None or dbu_um <= 0:
        return v == w
    return abs(v - w) <= dbu_um / 2.0


# --------------------------------------------------------------------------- #
# The three OWN_GEOMETRY / DECLARED steps that read the layout directly
# --------------------------------------------------------------------------- #
def _step_read_layout(ev: StepEvidence, geom: Optional[Dict[str, Any]],
                      read_error: Optional[str]) -> None:
    if read_error:
        ev.verdict, ev.evidence = FAIL, read_error
        return
    assert geom is not None
    if geom["truncated"]:
        ev.verdict = FAIL
        ev.evidence = f"the stream is truncated: {geom['truncated_reason']}"
        return
    if geom["cell_count"] == 0:
        ev.verdict = FAIL
        ev.evidence = "the stream carries 0 structures; it is not a layout"
        return
    ev.verdict = PASS
    ev.evidence = (f"read {geom['cell_count']} structure(s), "
                   f"{geom['polygon_count']} polygon(s)")
    ev.measured = {"cell_count": geom["cell_count"],
                   "polygon_count": geom["polygon_count"],
                   "dangling_references": geom["dangling_references"]}


def _step_database_unit(ev: StepEvidence, geom: Optional[Dict[str, Any]],
                        declared: Any) -> None:
    if geom is None:
        ev.evidence = "the layout was not read, so its UNITS record is unknown"
        return
    measured = geom.get("dbu_um")
    ev.measured = {"measured_dbu_um": measured, "declared_dbu_um": declared}
    if measured is None:
        ev.evidence = "the stream carries no UNITS record"
        return
    if declared == _decl.NOT_DETERMINED:
        ev.evidence = (
            "the layout's database unit is "
            f"{measured} um, and `database_unit_um` was not declared, so "
            "there is nothing to compare it against")
        return
    # Relative comparison: a database unit is a ratio, and two ratios that
    # differ in the 12th decimal are the same grid expressed differently.
    if abs(measured - declared) <= abs(declared) * 1e-9:
        ev.verdict = PASS
        ev.evidence = f"UNITS declares {measured} um, matching the tech file"
    else:
        ev.verdict = FAIL
        ev.evidence = (f"UNITS declares {measured} um; the tech file declares "
                       f"{declared} um. Every coordinate in this stream is on "
                       "the wrong grid")


#: Step 15.5ic's own record of the pad-carrying top it built (io_pad_chip_top_gen).
DERIVED_CHIP_TOP_REL = "reports/phase3/io_pad_chip_top.json"


def _recorded_physical_top(project: Any) -> Optional[Dict[str, str]]:
    """{chip_top, core, record} when this run BUILT a pad ring, else None.

    On the die path step 15.5ic wraps the declared core in a pad-carrying top
    and the stream's top cell is that wrapper, so comparing the layout against
    `top_cell` alone reports "this layout is not this design" about the design's
    own ring. The substitution is not inferred from the name: it is read from
    the producer's record, which names both modules.
    """
    try:
        rec = json.loads((Path(project) / DERIVED_CHIP_TOP_REL)
                         .read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, TypeError):
        return None
    chip_top, core = rec.get("chip_top_module"), rec.get("core_module")
    if not isinstance(chip_top, str) or not isinstance(core, str):
        return None
    if not chip_top or not core or chip_top == core:
        return None
    return {"chip_top": chip_top, "core": core,
            "record": DERIVED_CHIP_TOP_REL}


def _chosen_floorplan_expectations(project: Path) -> Tuple[Dict[str, Any], str]:
    """Existing pre-GDS Floorplan identity, never the layout being judged."""
    import librelane_contract as contract
    try:
        die, _core, source = contract.settled_floorplan_geometry(project)
        config = contract._load(project / 'phase3/librelane/15-config/OpenROAD.Floorplan.json')
        record = contract._load(project / 'reports/phase3/floorplan_rectangles.json')
        if record.get('program') != 'phase3_one_shot_runner.step_pnr':
            raise ValueError('floorplan record names no existing PnR producer')
        return {'top_cell': config['DESIGN_NAME'], 'die_origin_um': die[:2],
                'die_area_um': die, 'source': source,
                'seal_ring_margin': record.get('seal_ring_margin') or {}}, ''
    except (contract.Refusal, OSError, ValueError, TypeError, KeyError) as exc:
        return {}, f'current chosen Floorplan expectation unavailable: {exc}'


def _step_top_level(ev: StepEvidence, geom: Optional[Dict[str, Any]],
                    declared_top: Any,
                    physical_top: Optional[Dict[str, str]] = None,
                    *, chosen_top: Optional[str] = None,
                    expected_source: str = '') -> None:
    if geom is None:
        ev.evidence = "the layout was not read, so its top cell is unknown"
        return
    tops = geom["top_cells"]
    ev.measured = {"top_cells": tops, "top_cell_count": len(tops),
                   "declared_top_cell": declared_top}
    compared_top = declared_top
    authority = 'declared'
    if declared_top == _decl.NOT_DETERMINED and chosen_top:
        compared_top = chosen_top
        authority = 'producer-chosen'
        ev.measured.update(expected_top_cell=chosen_top,
                           expected_source=expected_source)
    if physical_top:
        ev.measured["physical_top"] = dict(physical_top)
    if len(tops) != 1:
        ev.verdict = FAIL
        ev.evidence = (
            f"the stream carries {len(tops)} top-level cell(s) {tops}; a "
            "submission carries exactly one")
        return
    if compared_top == _decl.NOT_DETERMINED:
        ev.evidence = (f"the top cell is {tops[0]!r} and `top_cell` was not "
                       "declared, so there is nothing to compare it against")
        return
    if tops[0] == compared_top:
        ev.verdict = PASS
        ev.evidence = f"the single top-level cell is {tops[0]!r}, as {authority}"
    elif (physical_top and tops[0] == physical_top["chip_top"]
            and physical_top["core"] == compared_top):
        # THE RING IS PART OF THIS DESIGN. The declared `top_cell` names the
        # core; this run's own step-15.5ic record says it wrapped that core in
        # `chip_top` to carry the pads, and the stream's top cell is exactly
        # that wrapper. MEASURED on subservient x gf180mcuD as a DIE (r37): the
        # precheck REFUSED its own die with "this layout is not this design".
        # Any other name still fails, and a run with no such record is judged
        # exactly as before.
        ev.verdict = PASS
        ev.evidence = (
            f"the single top-level cell is {tops[0]!r}: the pad-carrying top "
            f"this run built around the declared core {declared_top!r}, per "
            f"{physical_top['record']}")
    else:
        ev.verdict = FAIL
        owner = 'the declaration' if authority == 'declared' else 'the floorplan producer'
        ev.evidence = (f"the top-level cell is {tops[0]!r}; {owner} "
                       f"names {compared_top!r}. This layout is not this "
                       "design")


def _seal_die_frame(project: Path, lay, geom: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The die extent of a DIE whose PDK seal ring is drawn inside it.

    The die is the frame the PDK's seal generator drew, as the native seal step
    measured it, not the bounding box of every layer: a generator may draw its
    own identification marker beyond the frame (the SKY130 corner area marker
    is an octagon centred on each die corner). Only the generator's own cells
    may reach outside; they are the cells the seal step added to the top cell.
    When those cannot be read, nothing is excused.
    """
    import _seal_ring_frame as frames
    measured = frames.measured_inside_frame(project)
    top, dbu = geom.get("examined_top_cell"), geom.get("dbu_um")
    if not measured or not top or not dbu:
        return None
    generator: Set[str] = set()
    basis = "the seal step's layouts could not be read, so no cell is excused"
    try:
        before = _geom.read_layout(Path(measured['input']))
        after = _geom.read_layout(Path(measured['output']))
        generator = ({ref.sname for ref in after.cells[top].refs()}
                     - {ref.sname for ref in before.cells[top].refs()})
        basis = "cells the seal step added to the top cell"
    except (_geom.GdsError, OSError, KeyError, TypeError):
        pass
    frame = measured['frame_um']
    scan = _geom.outside_frame(lay, top, tuple(v / dbu for v in frame), generator)
    in_um = lambda b: [v * dbu for v in b] if b else None   # noqa: E731
    return {'frame_um': frame, 'ring_layers': measured['ring_layers'],
            'report': measured['report'], 'generator_cells': sorted(generator),
            'generator_basis': basis,
            'generator_bbox_um': in_um(scan['skipped_bbox']),
            'design_bbox_um': in_um(scan['rest_bbox']),
            'outside': [{**{k: v for k, v in item.items() if k != 'bbox_dbu'},
                         'bbox_um': in_um(item['bbox_dbu'])} for item in scan['outside']],
            'outside_count': scan['outside_count']}


def _step_size(ev: StepEvidence, geom: Optional[Dict[str, Any]],
               deliverable: Any, origin: Any, die_area: Any,
               macro_origin: Any = None, macro_area: Any = None,
               *, chosen_origin=None, chosen_area=None,
               expected_source: str = '', finished_frame=None,
               seal_frame=None) -> None:
    """THE ORIGIN CHECK, and the declared-size check beside it.

    TWO NAMES FOR THE SIZE, AND WHICH ONE APPLIES IS THE DELIVERABLE'S TO SAY
    (vibe-ic#2118). `die_area_um`/`die_origin_um` are `required_for=(DIE,)` in
    the declaration's own schema; a HARDMACRO is placed inside somebody else's
    die and states `macro_area_um`/`macro_origin_um` instead. This rung reads
    the pair that belongs to the delivery in hand, so it still reaches a
    verdict on a macro — against the MACRO's box, which is what was declared —
    and a `die_*` answer is never silently consumed as if a macro had a die.
    """
    if deliverable == _decl.DELIVERABLE_HARDMACRO:
        origin, die_area = macro_origin, macro_area
        _origin_key, _area_key = "macro_origin_um", "macro_area_um"
    else:
        _origin_key, _area_key = "die_origin_um", "die_area_um"
    declared_origin, declared_area = origin, die_area
    origin_authority = area_authority = 'declared'
    if (finished_frame is not None and deliverable == _decl.DELIVERABLE_DIE
            and origin != _decl.NOT_DETERMINED and die_area != _decl.NOT_DETERMINED):
        origin, die_area = finished_frame[:2], finished_frame
        origin_authority = area_authority = 'finished-frame'
    if deliverable == _decl.DELIVERABLE_DIE:
        if origin == _decl.NOT_DETERMINED and chosen_origin is not None:
            origin, origin_authority = chosen_origin, 'producer-chosen'
        if die_area == _decl.NOT_DETERMINED and chosen_area is not None:
            die_area, area_authority = chosen_area, 'producer-chosen'
    if geom is None:
        ev.evidence = "the layout was not read, so its extent is unknown"
        return
    bbox = geom.get("bbox_um")
    dbu = geom.get("dbu_um")
    ev.measured = {"bbox_um": bbox, "declared_origin_um": declared_origin,
                   "declared_area_um": declared_area,
                   "declared_origin_key": _origin_key,
                   "declared_area_key": _area_key,
                   "deliverable": deliverable,
                   "bbox_complete": geom.get("bbox_complete"),
                   "bbox_cycles": geom.get("bbox_cycles"),
                   "bbox_missing_cells": geom.get("bbox_missing_cells")}
    if 'producer-chosen' in (origin_authority, area_authority) or finished_frame is not None:
        ev.measured.update(expected_origin_um=origin, expected_area_um=die_area,
                           expected_source=expected_source)
    if bbox is None:
        ev.evidence = ("no bounding box could be computed: the examined top "
                       "cell holds no geometry, or the database unit is "
                       "unknown")
        return
    if not geom.get("bbox_complete"):
        ev.evidence = (
            "the bounding box is INCOMPLETE — the hierarchy walk hit "
            f"cycles={geom.get('bbox_cycles')} "
            f"missing={geom.get('bbox_missing_cells')} — so the measured "
            "extent may be smaller than the real one and cannot be compared")
        return
    if deliverable == _decl.NOT_DETERMINED:
        ev.evidence = (
            f"the layout's extent is {bbox}, and `deliverable` was not "
            "declared. A DIE must start at the declared origin; a HARDMACRO "
            "need not, because its LEF declares the offset. Which rule "
            "applies is not knowable, so nothing is concluded")
        return

    problems: List[str] = []
    checked: List[str] = []

    if origin_authority == 'finished-frame':
        # The harness ring changes the expected extent, not the die coordinates.
        if not all(_close(declared_origin[i], declared_area[i], dbu) for i in (0, 1)):
            problems.append(f"die_origin_um {declared_origin} disagrees with the "
                            f"die_area_um lower-left {declared_area[:2]}")

    extent, corner = "layout", "lower-left"
    if seal_frame is not None and deliverable == _decl.DELIVERABLE_DIE:
        # The die is the PDK seal frame; the generator's own marker cells may
        # reach beyond it, nothing else may.
        bbox = list(seal_frame['frame_um'])
        geom = {**geom, "width_um": bbox[2] - bbox[0], "height_um": bbox[3] - bbox[1]}
        extent, corner = "PDK seal frame", "PDK seal frame lower-left"
        ev.measured.update(
            die_frame_um=bbox, die_frame_ring_layers=seal_frame['ring_layers'],
            die_frame_source=seal_frame['report'],
            seal_generator_cells=seal_frame['generator_cells'],
            seal_generator_basis=seal_frame['generator_basis'],
            seal_generator_bbox_um=seal_frame['generator_bbox_um'],
            design_bbox_um=seal_frame['design_bbox_um'],
            outside_die_frame=seal_frame['outside'],
            outside_die_frame_count=seal_frame['outside_count'])
        if seal_frame['outside_count']:
            named = ", ".join(
                f"{item.get('cell') or 'layer ' + item['layer']} {item['bbox_um']}"
                for item in seal_frame['outside'])
            problems.append(
                f"{seal_frame['outside_count']} top-level item(s) that are not the "
                f"seal generator's own cells reach outside the die frame {bbox}: {named}")

    if deliverable == _decl.DELIVERABLE_DIE:
        if origin == _decl.NOT_DETERMINED:
            ev.evidence = (
                f"the layout's lower-left is ({bbox[0]}, {bbox[1]}) um and "
                "`die_origin_um` was not declared, so there is nothing to "
                "compare it against")
            return
        if _close(bbox[0], origin[0], dbu) and _close(bbox[1], origin[1], dbu):
            checked.append(
                f"{corner} ({bbox[0]}, {bbox[1]}) um is the {origin_authority} origin")
        else:
            problems.append(
                f"the {extent}'s lower-left is ({bbox[0]}, {bbox[1]}) um; the "
                f"{'declaration' if origin_authority == 'declared' else 'floorplan producer'} "
                f"requires ({origin[0]}, {origin[1]}) um. A die is "
                "fabricated at the coordinates it is drawn at")
    else:
        checked.append(
            "origin not checked: a HARDMACRO's geometry may sit off the cell "
            "origin because its LEF ORIGIN declares the offset"
            + (f" (declared `macro_origin_um` {origin})"
               if origin != _decl.NOT_DETERMINED else ""))

    if die_area == _decl.NOT_DETERMINED:
        if deliverable == _decl.DELIVERABLE_DIE:
            # An unanswered `die_area_um` stops this step from reaching a PASS.
            # It must NOT stop it from reaching a FAIL: a refusal already found
            # is a fact, and discarding it because a LATER question went
            # unanswered would let one missing answer suppress a real one. That
            # is the bug this branch was written with and a test caught.
            if problems:
                ev.verdict = FAIL
                ev.evidence = ("; ".join(problems)
                               + f"; `{_area_key}` was additionally not "
                                 "declared, so the dimensions were not checked "
                                 "at all")
            else:
                ev.evidence = ("; ".join(checked) +
                               f"; `{_area_key}` was not declared, so the "
                               "dimensions have nothing to be compared against")
            return
    else:
        want_w = die_area[2] - die_area[0]
        want_h = die_area[3] - die_area[1]
        got_w, got_h = geom["width_um"], geom["height_um"]
        if _close(got_w, want_w, dbu) and _close(got_h, want_h, dbu):
            checked.append(f"the extent is {got_w} x {got_h} um, as {area_authority}")
        else:
            problems.append(
                f"the {extent} measures {got_w} x {got_h} um; "
                f"{'the declaration' if area_authority == 'declared' else 'the floorplan producer'} "
                f"pins {want_w} x {want_h} um")

    if problems:
        ev.verdict, ev.evidence = FAIL, "; ".join(problems)
    elif checked:
        ev.verdict, ev.evidence = PASS, "; ".join(checked)


def _step_zero_area(ev: StepEvidence, geom: Optional[Dict[str, Any]]) -> None:
    if geom is None:
        ev.evidence = "the layout was not read, so its polygons were not counted"
        return
    total = geom["polygon_count"]
    bad = geom["zero_area_polygon_count"]
    ev.measured = {"polygon_count": total, "zero_area_polygon_count": bad,
                   "examples": geom["zero_area_polygons"][:10]}
    if total == 0:
        # NOT a pass. Zero violations over zero polygons is an empty layout,
        # not a clean one, and the denominator is the only thing that tells
        # them apart.
        ev.evidence = ("the layout carries 0 polygons, so 0 zero-area "
                       "polygons is an empty result and not a clean one")
        return
    if bad == 0:
        ev.verdict = PASS
        ev.evidence = f"0 zero-area polygons out of {total} examined"
    else:
        ev.verdict = FAIL
        ev.evidence = (f"{bad} zero-area polygon(s) out of {total}; first: "
                       f"{geom['zero_area_polygons'][0]}")


def _native_library_text_pairs(project: Path, layout: Path):
    """Read TEXT purposes from the native stream step's configured libraries."""
    import shlex
    import librelane_contract as lc
    import _prestream_native as native
    try:
        state_path = native.final_state(project, streamed=True)
        if state_path is None:
            raise ValueError('no native stream State was found')
        folder = state_path.parent
        config = lc._load(folder / 'config.json')
        paths = []
        commands = folder / 'COMMANDS'
        if commands.is_file():
            for line in commands.read_text().splitlines():
                argv = shlex.split(line)
                paths.extend(argv[i + 1] for i, arg in enumerate(argv[:-1])
                             if arg == '--with-gds-file')
        if not paths:
            for key in ('CELL_GDS', 'EXTRA_GDS'):
                value = config.get(key) or []
                paths.extend([value] if isinstance(value, str) else value)
        if not paths:
            raise ValueError('native stream configuration names no GDS libraries')
        pairs, sources = set(), []
        for value in dict.fromkeys(paths):
            source = lc.resolve_state_pdk_asset(value, pdk=config.get('PDK'))
            if source is None or source.resolve() == layout.resolve():
                raise ValueError(f'native GDS library is absent: {value}')
            library = _geom.read_layout(source)
            text = {(el.layer, el.datatype) for cell in library.cells.values()
                    for el in cell.elements if el.kind == 'TEXT'
                    and el.layer is not None and el.datatype is not None}
            pairs.update(text)
            sources.append({'path': str(source), 'native_path': value,
                            'text_pairs': sorted(f'{l}/{d}' for l, d in text)})
        return pairs, sources, ''
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
            lc.Refusal, _geom.GdsError) as exc:
        return set(), [], str(exc)


def _step_forbidden_layers(ev: StepEvidence, layers: Optional[Dict[Any, int]],
                           forbidden: Any,
                           allowed: Optional[set] = None,
                           authority: Optional[str] = None,
                           authority_tried: Optional[List[str]] = None,
                           authority_why: str = "",
                           flow_markers: Optional[Tuple] = None,
                           text_pairs: Optional[set] = None,
                           physical_pairs: Optional[set] = None,
                           annotation_authority: Optional[Tuple] = None) -> None:
    """FORBIDDEN IS THE COMPLEMENT OF THE PROCESS, NOT A LIST SOMEBODY TYPED.

    Owner ruling, 2026-09-06 (vibe-ic#2058): this rung is DERIVED, never
    declared. The allowed set is the installed technology's own layer tables,
    maps and Magic declarations, with reference-library TEXT purposes accounted
    for separately. Every layer/datatype the
    GDS draws on that the table does not define is a layer the process does not
    know.

    THE MEASUREMENT THAT MADE IT A RULING. spm x gf180mcuD, image label 0.3.46,
    lane czspmfp: `General.ForbiddenLayers` = NOT_DETERMINED, evidence "the
    layout draws on 32 layer/datatype pair(s), and `forbidden_layers` was not
    declared, so no layer can be called forbidden". Nobody had typed a list, so
    a finished die went to a foundry with the question unasked. Derived
    instead: 29 of those 32 pairs are in the technology's table and THREE are
    not.

    A DECLARED LIST STILL BINDS, IN THE ONE DIRECTION THAT CANNOT LAUNDER
    ANYTHING. The declaration may forbid MORE than the process does — a taking
    party's own prohibition on a layer the technology defines perfectly well.
    It may never widen what is allowed, so no `forbidden_layers` value can turn
    an unmapped layer into an acceptable one, and an empty list buys nothing.

    A technology whose table could not be read is NOT_DETERMINED and names the
    authority it went without. It is never an empty allowed set, which would
    make every layer in every GDS forbidden at once.
    """
    if layers is None:
        ev.evidence = "the layout was not read, so its layers are unknown"
        return
    used = sorted(f"{l}/{d}" for (l, d) in layers)
    declared = ([str(f).strip() for f in forbidden]
                if isinstance(forbidden, (list, tuple)) else [])
    ev.measured = {"layers_used": used[:200],
                   "layers_used_count": len(used),
                   "declared_forbidden": forbidden,
                   "layer_authority": authority,
                   "layer_authority_tried": list(authority_tried or []),
                   "allowed_pairs": len(allowed) if allowed else None}
    declared_hits = sorted(set(declared) & set(used))
    if allowed is None:
        # A DECLARED PROHIBITION STILL REFUSES WITH NO TABLE TO READ. The
        # derivation replaces the declaration as the source of what is
        # ALLOWED; it does not cancel a prohibition somebody wrote down. Losing
        # this refusal because the volume was unreachable would be a check
        # weakened by an absence, which is the opposite of the ruling.
        if declared_hits:
            ev.verdict = FAIL
            ev.evidence = (
                f"the declaration forbids {', '.join(declared_hits)} and they "
                f"are in use. The technology's own layer table could not be "
                f"read ({authority_why or 'no PDK layer table'}), so this "
                f"refusal is the declaration's alone and no statement is made "
                f"about the other {len(used) - len(declared_hits)} pair(s)")
            return
        ev.evidence = (
            f"the layout draws on {len(used)} layer/datatype pair(s), and the "
            f"technology's own layer table could not be read, so the allowed "
            f"set is unknown and no further layer can be called forbidden "
            f"({authority_why or 'no PDK layer table'})")
        return
    def _key(t):
        return tuple(int(x) for x in t.split("/"))

    # WHAT THIS FLOW PUT THERE IS NOT AN UNKNOWN LAYER (owner ruling,
    # 2026-09-06). `def_gds_port_power_restore` writes port-label text and
    # power-rail markers so `klayout_pdk_lvs` can name the power nets, and no
    # PDK layer table defines them. They are DERIVED from that writer's own
    # constants — never a list typed here — and they are DISCLOSED by
    # `General.FlowMarkerLayers`, not silently forgiven: a reader still sees
    # every one of them, in its own row.
    #
    # ANYTHING IN NEITHER SET STILL FAILS. The complement that matters is of
    # (the technology's table) UNION (what this flow declares it writes); a
    # layer neither of them accounts for is a layer nobody can explain, which
    # is the state this rung exists to refuse.
    _flow_exact, _flow_base, _flow_why, _flow_tried = flow_markers or (
        set(), None, "the flow's marker declaration was not consulted", [])
    _outside = [(l, d) for (l, d) in layers if (l, d) not in allowed]
    _annotation, _annotation_sources, _annotation_why = annotation_authority or (set(), [], '')
    _library_text = {pair for pair in _outside if pair in (text_pairs or set())
                     and pair not in (physical_pairs or set()) and pair in _annotation
                     and not _pdkauth.is_flow_marker(pair[0], pair[1], _flow_exact, _flow_base)}
    if annotation_authority is not None:
        ev.measured['annotation_authority'] = _annotation_sources
        ev.measured['annotation_authority_refusal'] = _annotation_why
        ev.measured['library_text_layers'] = sorted(f'{l}/{d}' for l, d in _library_text)
    _mine = sorted((f"{l}/{d}" for (l, d) in _outside
                    if _pdkauth.is_flow_marker(l, d, _flow_exact, _flow_base)),
                   key=_key)
    unmapped = sorted((f"{l}/{d}" for (l, d) in _outside
                       if not _pdkauth.is_flow_marker(l, d, _flow_exact,
                                                      _flow_base)
                       and (l, d) not in _library_text),
                      key=_key)
    ev.measured["unmapped_layers"] = unmapped
    ev.measured["flow_marker_layers"] = _mine
    ev.measured["flow_marker_basis"] = _flow_why
    if unmapped or declared_hits:
        ev.verdict = FAIL
        parts = []
        if unmapped:
            parts.append(
                f"{len(unmapped)} of the {len(used)} layer/datatype pair(s) in "
                f"this layout are defined by NEITHER the technology's own layer "
                f"table ({authority}, {len(allowed)} pair(s)) NOR this flow's "
                f"own marker declaration: {', '.join(unmapped)}")
        if declared_hits:
            parts.append(f"the declaration forbids {', '.join(declared_hits)} "
                         f"and they are in use")
        ev.evidence = "; ".join(parts)
    else:
        ev.verdict = PASS
        ev.evidence = (f"every one of the {len(used)} layer/datatype pair(s) "
                       f"in this layout is accounted for: "
                       f"{len(used) - len(_mine) - len(_library_text)} by the technology's own "
                       f"layer table ({authority}, {len(allowed)} pair(s))"
                       + (f" and {len(_mine)} by this flow's own marker "
                          f"declaration ({', '.join(_mine)}), which "
                          f"General.FlowMarkerLayers reports in full"
                          if _mine else "")
                       + (f" and {len(_library_text)} TEXT purpose(s) by installed "
                          "or producer-bound PDK library views (sources and digests disclosed)"
                          if _library_text else "")
                       + (f". None of the {len(declared)} additionally "
                          f"declared forbidden layer(s) is in use"
                          if declared else ""))


def _step_flow_marker_layers(ev: StepEvidence,
                             layers: Optional[Dict[Any, int]],
                             flow_markers: Optional[Tuple] = None) -> None:
    """WHICH LAYERS IN THIS STREAM DID WE PUT THERE? (owner ruling 2026-09-06)

    A DISCLOSURE, never a verdict about the layout: `INFO` whatever it finds,
    including nothing. `def_gds_port_power_restore` writes port-label text on
    `TEXT_LAYER[0]` and power-rail markers from `RAIL_MARKER` into the streamed
    GDS so `klayout_pdk_lvs` can name the power nets geometrically. No PDK
    layer table defines them — MEASURED on spm x gf180mcuD, they are the three
    pairs `General.ForbiddenLayers` reported as unmapped: 100/0, 901/0, 902/0.

    A FOUNDRY-BOUND GDS MUST NOT CARRY THEM. This row does not strip them and
    does not pretend they are harmless; it makes them VISIBLE in the tape-out
    report, which is the precondition for anyone deciding to remove them.
    """
    exact, base, why, tried = flow_markers or (
        set(), None, "the flow's marker declaration was not consulted", [])
    ev.measured = {"declaration_basis": why, "declaration_tried": list(tried),
                   "declared_exact_pairs": sorted(f"{l}/{d}" for l, d in exact),
                   "declared_label_layer": base}
    if layers is None:
        ev.evidence = "the layout was not read, so its layers are unknown"
        return
    if not exact and base is None:
        # The writer could not be read. NOT_DETERMINED, never "the flow writes
        # nothing" — that answer would report our own markers as unknown layers
        # in the rung above.
        ev.evidence = (f"this flow's own marker layers could not be derived, so "
                       f"nothing can be said about which layers here are ours: "
                       f"{why}")
        return
    mine = sorted((f"{l}/{d}" for (l, d) in layers
                   if _pdkauth.is_flow_marker(l, d, exact, base)),
                  key=lambda t: tuple(int(x) for x in t.split("/")))
    ev.verdict = INFO
    ev.measured["flow_marker_layers"] = mine
    ev.measured["layers_used_count"] = len(layers)
    if mine:
        ev.evidence = (
            f"{len(mine)} of the {len(layers)} layer/datatype pair(s) in this "
            f"stream were written by THIS FLOW, not by the design: "
            f"{', '.join(mine)} ({why}). They exist so the geometric extractor "
            f"can name the power nets. A GDS bound for a foundry must not carry "
            f"them — no PDK layer table defines them, so a taking party sees "
            f"layers its own process does not have")
    else:
        ev.evidence = (f"none of the {len(layers)} layer/datatype pair(s) in "
                       f"this stream is one this flow declares it writes "
                       f"({why})")


# --------------------------------------------------------------------------- #
# DELEGATED steps — call the in-tree checker, report its rc. Never its rules.
# --------------------------------------------------------------------------- #
def _bound_drc_scope(project: Path, layout: Optional[Path],
                     engine: str = "klayout"):
    """Use a canonical pair only when its measured run checked this layout.

    Legacy ledgers without input bindings retain discovery. Once a producer
    records a binding, missing/stale artifacts cannot silently revert to an
    unrelated historical PASS. Publication aliases must be byte-identical.
    """
    current_path = project / "reports/phase3/direct_current_drc.json"
    if engine != "magic" and (current_path.exists() or current_path.is_symlink()):
        # The Default owner retains the native invocation separately from its
        # later immutable canonical publication. Consume that existing strict
        # subject instead of mistaking the publication for a new native run.
        # Magic has its own independent report/invocation below.
        import _physical_current as current
        failure = "the measured DRC input/output binding is stale or incomplete"
        try:
            receipt = current.read_direct_half(project, "drc")
            if receipt.get("verdict") != "CURRENT":
                return [], failure + ": " + receipt.get("reason", "CURRENT_NATIVE_REFUSED")
            if (receipt["tool"] != "klayout" or layout is None
                    or not layout.is_file()
                    or _sha256(layout) != receipt["inputs"]["gds"]["sha256"]
                    or layout.stat().st_size != receipt["inputs"]["gds"]["bytes"]):
                return [], failure
            outputs = receipt["outputs"]
            report_rel = "reports/phase3/drc_signoff.rpt"
            log_rel = "reports/phase3/drc_signoff.log"
            canonical_log = current.entry(project, project / log_rel)
            if (outputs["report"] != current.entry(project, project / report_rel)
                    or outputs["report"]["sha256"] != outputs["native_report"]["sha256"]
                    or outputs["report"]["bytes"] != outputs["native_report"]["bytes"]
                    or any(canonical_log[key] != outputs["log"][key]
                           for key in ("sha256", "bytes"))):
                return [], failure
            return [report_rel, log_rel], ""
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            return [], failure + ": " + str(exc)
    ledger = project / "provenance.jsonl"
    if not ledger.is_file():
        return [], ""
    records = []
    for line in ledger.read_text(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            records.append(entry)
    if engine == "magic":
        report_rel = "reports/phase3/drc_signoff_magic.rpt"
        expected_tool = "magic"
    else:
        report_rel = "reports/phase3/drc_signoff.rpt"
        expected_tool = "klayout"
    log_rel = "reports/phase3/drc_signoff.log"
    sources = ((report_rel,) if engine == "magic" else
               (report_rel, "phase3/reports/drc.rpt"))
    def ledger_key(rel):
        # The producer hashes resolved paths, including ordinary Step-31
        # publication aliases. Reports and transcripts may resolve to
        # different directories and stems; resolve each declared path itself.
        try:
            return (project / rel).resolve().relative_to(project.resolve()).as_posix()
        except (ValueError, OSError):
            return None
    for entry in reversed(records):
        outputs = entry.get("outputs")
        inputs = entry.get("inputs")
        if not isinstance(outputs, dict) or not isinstance(inputs, dict):
            continue
        source = next((p for p in sources if ledger_key(p) in outputs), None)
        if source is None or not inputs:
            continue
        failure = "the measured DRC input/output binding is stale or incomplete"
        if (entry.get("record") != "invocation" or
                entry.get("measured") is not True or
                type(entry.get("exit_code")) is not int or
                entry["exit_code"] != 0 or entry.get("tool") != expected_tool):
            return [], failure
        def digest(path):
            sha = _sha256(path) if path.is_file() else None
            return "sha256:" + sha if sha else None
        if layout is None or not layout.is_file():
            return [], failure
        # Hash equality allows the normal stage3 -> stage4 publication alias,
        # but the originally measured input must also remain unchanged.
        current = digest(layout)
        matched_input = False
        for name, sha in inputs.items():
            if not isinstance(name, str):
                continue
            path = project / name
            try:
                path.resolve().relative_to(project.resolve())
            except (ValueError, OSError):
                continue
            if path.suffix.lower() == ".gds" and sha == current and digest(path) == sha:
                matched_input = True
        source_log = str(Path(source).with_suffix(".log"))
        if not matched_input:
            return [], failure
        aliases = ((source, report_rel),) if engine == "magic" else (
            (source, report_rel), (source_log, log_rel))
        for origin, alias in aliases:
            expected = outputs.get(ledger_key(origin))
            if (not expected or digest(project / origin) != expected or
                    digest(project / alias) != expected):
                return [], failure
        return list(dict.fromkeys(
            [source, report_rel] if engine == "magic" else
            [source, source_log, report_rel, log_rel])), ""
    return [], ""


def _step_delegate(ev: StepEvidence, step: Step, project: Path,
                   runner: Runner, programs_dir: Path,
                   timeout: Optional[float],
                   seal_required: Any = None,
                   pdk: Optional[str] = None,
                   seal_facility: Optional[bool] = None,
                   seal_facility_path: Optional[str] = None,
                   seal_invocation_supported: Optional[bool] = None,
                   seal_facility_tried: Optional[List[str]] = None,
                   volume_why: str = "",
                   layout: Optional[Path] = None,
                   seal_deliverable: Any = _decl.NOT_DETERMINED,
                   seal_route: str = _decl.NOT_DETERMINED,
                   report_dir: Optional[Path] = None) -> None:
    import librelane_signoff_evidence as native
    physical = {'Checker.MagicDRC': ('drc', 'magic__drc_error__count'),
                'Checker.KLayoutDRC': ('drc', 'klayout__drc_error__count'),
                'Checker.KLayoutAntenna': ('antenna', 'klayout__antenna_error__count'),
                'Checker.KLayoutDensity': ('density', 'klayout__density_error__count')}
    density_native = None
    if step.step_id in physical:
        kind, key = physical[step.step_id]
        measured = native.obligation(project, kind, layout)
        if measured is not None:
            row = measured.get('rows', {}).get(key, {})
            value = row.get('value', native.NM)
            ev.verdict = (FAIL if type(value) is int and value > 0 else
                          PASS if type(value) is int and value == 0 else NOT_DETERMINED)
            if measured['verdict'] == native.NM and ev.verdict == PASS:
                ev.verdict = NOT_DETERMINED
            if kind == 'antenna':
                # This ladder has ONE antenna rung; the existing producer
                # requires both independent models, including disagreement.
                ev.verdict = (NOT_DETERMINED if measured['verdict'] == native.NM
                              else measured['verdict'])
            ev.measured = dict(row, selected_gds=measured.get('gds'),
                               selected_gds_sha256=measured.get('gds_sha256'))
            ev.evidence = row.get('reason') or measured['reason']
            ev.note = 'producer State receipt; no delegate or operator verdict is substituted'
            if kind != 'density':
                return
            # The producer's count and the per-layer density rules are
            # independent obligations. Keep the current State authority and
            # run the original report delegate before combining their verdicts.
            density_native = (ev.verdict, ev.evidence, dict(ev.measured))
            ev.verdict = NOT_DETERMINED
    d = step.delegate
    assert d is not None
    if step.step_id == "General.SealRing":
        # A NOT_APPLICABLE THE TECHNOLOGY EARNS, NOT ONE THE DESIGN DECLARES
        # (vibe-ic#2058 FP-10). `seal_ring_required: false` used to reach this
        # rung as a NOT_DETERMINED and reach `die_finishing_gen` as a decided
        # not-applicable — one declaration, two consumers, opposite meanings,
        # and no value of it able to produce a PASS.
        #
        # The question is answered from the PROCESS: does this PDK volume ship
        # a seal-ring generator at all? MEASURED over the six volumes in the
        # pinned image (label 0.3.46): three ship none, two ship one, and one
        # name resolves to no volume. Where there is no facility there is
        # nothing to exercise and nothing was skipped, so NOT_APPLICABLE is a
        # statement rather than a shrug — and the report names the volume and
        # the absent path so the derivation can be checked.
        ev.measured = {"seal_ring_required_declared": seal_required,
                       "deliverable": seal_deliverable,
                       "route": seal_route,
                       "technology_seal_ring_facility": seal_facility,
                       "seal_ring_facility_path": seal_facility_path,
                       "seal_ring_invocation_supported": seal_invocation_supported,
                       "seal_ring_facility_tried": list(seal_facility_tried
                                                        or [])}
        seal_question = _decl.question("seal_ring_required")
        if (seal_route == _decl.ROUTE_IP and seal_required is not True
                and seal_question is not None
                and not _decl.applicable(seal_question, seal_deliverable)):
            ev.verdict = NOT_APPLICABLE
            ev.evidence = (
                "the validated declaration selects the IP route with no "
                "operator slot obligation; the declaration schema does not require "
                "seal_ring_required for this deliverable. No explicit ring "
                "requirement was supplied. This is contract applicability, "
                "not a measurement of a seal ring")
            return
        if seal_facility is False and seal_required is not True:
            ev.verdict = NOT_APPLICABLE
            _absent = ", ".join(seal_facility_tried or []) or "the PDK volume"
            ev.evidence = (
                "this technology has no seal-ring facility: its PDK volume "
                f"ships no seal-ring generator ({_absent}). A seal ring is "
                "not applicable to a process that cannot build one — DERIVED "
                "from the volume, not taken from the declaration")
            return
        if seal_required is _decl.NOT_DETERMINED:
            ev.evidence = ("`seal_ring_required` was not declared. Whether "
                           "this layout owes a seal ring is the taking "
                           "party's rule, and with no party named there is no "
                           "rule to apply")
            if seal_facility is None:
                ev.evidence += (f". The technology could not be asked either "
                                f"({volume_why or 'no PDK volume resolved'})")
            return
        if seal_required is False:
            if seal_facility is None:
                ev.evidence = (
                    "the declaration states no seal ring is required, and the "
                    "technology could not be asked whether it has the "
                    f"facility ({volume_why or 'no PDK volume resolved'}). "
                    "Declared-away is not the same as checked-and-clean, and "
                    "a not-applicable nobody derived is not one")
                return
            ev.evidence = (
                "the declaration states no seal ring is required, but this "
                f"technology HAS the facility ({seal_facility_path}) — so a "
                "seal ring is applicable to it and the layout was still not "
                "measured for one. A declared not-applicable is refused; only "
                "a technology with no seal-ring facility at all earns "
                "NOT_APPLICABLE"
                + (". This provider is not supported by the current "
                   "die-finishing caller" if seal_invocation_supported is False
                   else ""))
            return

    prog = programs_dir / f"{d.program}.py"
    if not prog.is_file():
        ev.evidence = (f"the in-tree checker {d.program!r} does not exist in "
                       f"{programs_dir}; this step was never run. A rule of "
                       "our own invented in its place would be worse than not "
                       "knowing")
        if density_native is not None:
            if density_native[0] == FAIL:
                ev.verdict = FAIL
            ev.evidence = density_native[1] + '; ' + ev.evidence
        return
    positional = (str(project) if d.positional == "project"
                  else str(project / "reports" / "phase3"))
    out = (report_dir / Path(d.report_rel).name if report_dir is not None
           else project / d.report_rel)
    out.parent.mkdir(parents=True, exist_ok=True)
    # `--pdk` IS NOT COSMETIC FOR THIS DELEGATE. MEASURED: with no PDK named,
    # `metal_layer_density_check` has no per-layer windows, every metal layer
    # comes back UNCHECKED and the step FAILs — on a die whose densities were
    # measured and are comfortably inside the foundry's own rule. The delegate
    # declared an EMPTY argv_tail, so the one argument that lets a PDK-aware
    # gate reach a verdict was never passed. Forwarded here rather than frozen
    # into `argv_tail` because the PDK is resolved per RUN, not per step.
    extra: List[str] = []
    if d.program in _PDK_AWARE_DELEGATES and pdk:
        extra = ["--pdk", pdk]
    if d.program == "drc_report_check":
        engine = ("magic" if step.step_id == "Checker.MagicDRC"
                  else "klayout")
        scope, refusal = _bound_drc_scope(project, layout, engine)
        if refusal:
            ev.evidence = refusal
            return
        for path in scope:
            extra.extend(["--under", path, "--require-report", path])
        if scope:
            extra.extend(["--subject", scope[0]])
    cmd = [sys.executable, str(prog), positional, *d.argv_tail, *extra,
           "--json", str(out)]
    rc, stdout, stderr = runner(cmd, timeout)
    ev.returncode = rc
    # BOTH SIDES (#2061 R-04 x #2058). R-04's token-aligned tail replaces the
    # raw `[-400:]`: that cut began at whatever byte fell 400 back from the end,
    # a point set by the LENGTH OF THE PROJECT PATH the delegate echoed, so two
    # runs of one tree differing only in where the project lived published
    # evidence starting mid-token. Nothing about this lane's change touches that
    # window — it changes what `ev.measured` CARRIES, not what the tail SAYS.
    tail = _evidence_tail(stderr.strip() or stdout.strip())
    # UPDATE, never replace: the seal-ring rung above records what the
    # TECHNOLOGY answered before this delegate runs, and that derivation is
    # part of the evidence for the delegate's verdict too.
    ev.measured = dict(ev.measured or {},
                       **{"command": cmd, "report": str(out),
                          "report_written": out.is_file()})
    if rc == 0:
        ev.verdict = PASS
        _clean = _undouble(d.program, tail)
        ev.evidence = f"{d.program} exited 0: {_clean}" if _clean else \
            f"{d.program} exited 0"
    elif rc == 1:
        ev.verdict = FAIL
        # R-icgate3 — the REASON, read back from the report this delegate just
        # wrote, not the tail of whatever it happened to echo. See
        # `_delegate_reason`.
        ev.evidence = f"{d.program} refused: {_delegate_reason(out, d.program, tail)}"
    else:
        ev.evidence = (f"{d.program} exited rc={rc}, which is neither a pass "
                       f"nor a refusal: {_undouble(d.program, tail)}")
    if density_native is not None:
        state_verdict, state_evidence, state_measurement = density_native
        ev.measured['native_state'] = state_measurement
        ev.evidence = state_evidence + '; ' + ev.evidence
        ev.verdict = (FAIL if FAIL in (state_verdict, ev.verdict) else
                      PASS if state_verdict == ev.verdict == PASS else
                      NOT_DETERMINED)


# --------------------------------------------------------------------------- #
# Evaluation
# --------------------------------------------------------------------------- #
def pdk_reader_for(project: Path, pdk_container: Optional[str]):
    """(reader, why) for the filesystem this run's PDK volume lives on.

    `--pdk-container` is how a caller names it, and the flow's own clause for
    37.5ic carries none: the completion audit re-runs `tapeout_precheck` on the
    HOST, so `container_reader(None)` read the host filesystem. MEASURED on spm
    run19, from this program's own `technology` block:

        volume_read_through   "local"
        volume_tried          ["/foss/pdks/gf180mcuD", "/foss/pdks/gf180mcuD"]
        volume_resolution     "no volume for 'gf180mcuD' in the registry ..."

    That directory exists in the image the run recorded and on no host, so the
    technology's layer table was unreadable, `General.ForbiddenLayers` was
    NOT_DETERMINED, the arm was NOT_DETERMINED and step 37.5ic FAILed -- over a
    layout whose 38 layer/datatype pairs the rung above had read successfully.
    An unread layer table is not a forbidden layer.

    A NAMED FUNCTION rather than three lines inside `evaluate`, because
    `evaluate` returns before this point when the project has no layout: the
    decision has to be reachable on its own to be tested at all.
    """
    if pdk_container:
        return _pdkauth.container_reader(pdk_container), "the --pdk-container given"
    recorded, why = _pdkauth.reader_the_run_recorded(project)
    if recorded is not None:
        return recorded, why
    return _pdkauth.container_reader(None), why


def evaluate(project: Path,
             layout: Optional[Path] = None,
             declaration_path: Optional[Path] = None,
             runner: Optional[Runner] = None,
             programs_dir: Optional[Path] = None,
             timeout: Optional[float] = 3600.0,
             pdk: Optional[str] = None,
             pdk_container: Optional[str] = None,
             report_dir: Optional[Path] = None) -> PrecheckReport:
    """Run the general ladder and report what came back — including nothing.

    `pdk` is forwarded to the delegates in `_PDK_AWARE_DELEGATES`, which judge
    against a PDK's OWN stated rules and cannot reach a verdict without being
    told which one. None is a legitimate state and stays honest: the delegate
    is invoked without `--pdk`, has no windows, and the step reports that it
    could not be judged — it is never credited as a pass.

    `pdk_container` names the container whose filesystem holds the PDK volume.
    The registry's paths are CONTAINER paths and this program runs on the HOST:
    MEASURED on spm x gf180mcuD (v1.22.10, run5) the volume resolution tried
    `/foss/pdks/gf180mcuD` twice, found no directory because the host has no
    `/foss`, and `General.ForbiddenLayers` reported NOT_DETERMINED over 37
    layer/datatype pairs — on every host-side run, for every PDK. With a
    container named, the same three readings are taken through it. None keeps
    the local filesystem and the previous behaviour exactly.
    """
    run = runner or default_runner
    pdir = programs_dir or _HERE
    steps = [_blank(s) for s in LADDER]

    decl_path = declaration_path or (project / _decl.DECLARATION_REL)
    doc, decl_error = _decl.load(decl_path) if decl_path.is_file() else (None, None)
    readable_declaration = doc is not None and not decl_error
    refusals: List[Dict[str, Any]] = []
    if doc is None:
        # No declaration is NOT a refusal of the layout. It is the reason
        # every DECLARED step below reports NOT_DETERMINED, one by one, naming
        # the question it went without — which is a far more useful artefact
        # than a single "no declaration" line at the top.
        doc = _decl.blank_declaration()
        if decl_error:
            refusals.append({"rule": "DECLARATION_UNREADABLE",
                             "message": decl_error})
    else:
        refusals = _decl.validate(doc)
        if refusals:
            # A MALFORMED declaration cannot be read, so it must not be half
            # read. Fall back to a blank one: every DECLARED step then reports
            # NOT_DETERMINED, and the refusals say why.
            doc = _decl.blank_declaration()

    ans = doc.get("answers") or {}
    audit = _decl.audit(doc)
    deliverable = _decl.answer(doc, "deliverable")
    expected: Dict[str, Any] = {}
    if readable_declaration and not refusals and deliverable == _decl.DELIVERABLE_DIE:
        if any(_decl.answer(doc, key) == _decl.NOT_DETERMINED for key in
               ('top_cell', 'die_origin_um', 'die_area_um', 'seal_ring_required')):
            expected, _expectation_problem = _chosen_floorplan_expectations(project)
    slots_dir = project / _template.SLOTS_DIR_REL
    has_slots = bool(list(slots_dir.glob("*.yaml"))
                     + list(slots_dir.glob("*.yml")))
    catalogue_ip, _catalogue_why = (
        _template_check.catalogue_selects_ip(project) if has_slots
        else (False, ""))
    catalogue_self = (has_slots and _decl.owner_self_tapeout(project, doc) and
                      _template_check.catalogue_selects_self_tapeout(project)[0])
    seal_route = _decl.route_of(doc, has_slots and not (catalogue_ip or catalogue_self))
    if (seal_route == _decl.ROUTE_IP
            and _template_check.slot_rules_are_owed(project, None)[0]):
        # Missing slot files do not cancel an affirmative or unreadable
        # operator binding in the design's own input.
        seal_route = _decl.NOT_DETERMINED

    rep = PrecheckReport(
        project=str(project), verdict=NOT_DETERMINED, reason="",
        layouts_found=0, declaration=str(decl_path),
        declaration_present=decl_path.is_file(),
        declaration_refusals=refusals, declaration_audit=audit,
        deliverable=deliverable, required_steps=len(LADDER), steps=steps)

    hits = ([layout] if (layout and layout.is_file())
            else ([] if layout else discover_layouts(project)))
    rep.layouts_found = len(hits)
    if not hits:
        rep.reason = (
            "no finished layout found under the project (searched "
            f"{len(_LAYOUT_GLOBS)} layout location(s) below {project}); "
            "nothing was examined, so nothing was determined")
        rep.undetermined_steps = [s.step_id for s in steps]
        return rep
    chosen = hits[0]
    rep.layout = str(chosen)
    rep.layout_sha256 = _sha256(chosen)

    import librelane_signoff_evidence as native
    binding_failure = ''
    if any(native.tool_selected(project, s) for s in ('26', '31', '34', '37')):
        try:
            selected = native.finished_layout(project, chosen)
            rep.layout_binding = {'verdict': PASS, 'selected': str(selected),
                                  'sha256': _sha256(selected)}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            binding_failure = str(exc)
            rep.layout_binding = {'verdict': NOT_DETERMINED, 'reason': binding_failure}

    geom: Optional[Dict[str, Any]] = None
    layers: Optional[Dict[Any, int]] = None
    text_pairs, physical_pairs = set(), set()
    read_error: Optional[str] = None
    try:
        lay = _geom.read_layout(chosen)
        declared_top = _decl.answer(doc, "top_cell")
        top = (declared_top if declared_top != _decl.NOT_DETERMINED
               and declared_top in lay.cells else None)
        geom = _geom.summarise(lay, top)
        layers = _geom.layers_used(lay)
        for cell in lay.cells.values():
            for el in cell.elements:
                if el.layer is not None:
                    pair = (el.layer, el.datatype if el.datatype is not None else 0)
                    (text_pairs if el.kind == 'TEXT' and el.datatype is not None
                     else physical_pairs).add(pair)
        rep.geometry = geom
    except _geom.GdsError as exc:
        read_error = str(exc)
        rep.geometry = {"read_error": read_error}

    # THE TECHNOLOGY, ASKED ONCE. Both derived rungs below — the seal-ring
    # tier and the forbidden-layer complement — are statements about the
    # PROCESS, so the volume is resolved a single time and every attempt is
    # carried into the evidence of whichever rung needed it.
    # WHERE THIS RUN'S PDK IS. `--pdk-container` is how a caller names it, and
    # the flow's own clause for 37.5ic carries none: the completion audit re-runs
    # `tapeout_precheck` on the HOST, so `container_reader(None)` read the host
    # filesystem. MEASURED on spm run19, this report's own `technology` block:
    #     volume_read_through  "local"
    #     volume_tried         ["/foss/pdks/gf180mcuD", "/foss/pdks/gf180mcuD"]
    #     volume_resolution    "no volume for 'gf180mcuD' in the registry ..."
    # That directory exists in the image the run recorded and on no host, so the
    # layer table was unreadable, `General.ForbiddenLayers` was NOT_DETERMINED,
    # the arm was NOT_DETERMINED and step 37.5ic FAILed -- over a layout whose
    # 38 layer/datatype pairs had been read successfully by the rung above.
    # An unread layer table is not a forbidden layer.
    _pdk_reader, _pdk_reader_why = pdk_reader_for(project, pdk_container)
    volume, volume_why, _volume_tried = _pdkauth.resolve_volume(
        pdk, reader=_pdk_reader)
    allowed, layer_authority, layer_tried = _pdkauth.layer_table(
        volume, reader=_pdk_reader, include_technology=True)
    seal_facility, seal_path, seal_tried = _pdkauth.seal_ring_facility(
        volume, reader=_pdk_reader)
    seal_invocation_supported = _pdkauth.seal_ring_invocation_supported(
        volume, seal_path, reader=_pdk_reader)
    # What THIS FLOW declares it writes into a stream. Derived from the writer's
    # own constants, asked once, consumed by two rungs.
    flow_markers = _pdkauth.flow_marker_layers()
    annotation_authority = None
    unmapped_text = {pair for pair in text_pairs - physical_pairs
                     if allowed is not None and pair not in allowed and not _pdkauth.is_flow_marker(
                         pair[0], pair[1], flow_markers[0], flow_markers[1])}
    if unmapped_text:
        pairs, sources, why = _pdkauth.library_text_layers(
            volume, unmapped_text, reader=_pdk_reader, exclude_layout=chosen)
        if unmapped_text - pairs:
            native_pairs, native_sources, native_why = _native_library_text_pairs(
                project, chosen)
            pairs.update(native_pairs)
            sources.extend(native_sources)
            why = '; '.join(filter(None, (why, native_why)))
        annotation_authority = pairs, sources, why
    rep.flow_marker_declaration = {
        "basis": flow_markers[2],
        "exact_pairs": sorted(f"{l}/{d}" for l, d in flow_markers[0]),
        "label_layer": flow_markers[1], "tried": list(flow_markers[3])}
    rep.technology = {"pdk": pdk, "volume": str(volume) if volume else None,
                      "volume_read_through": _pdk_reader.name,
                      "volume_read_through_why": _pdk_reader_why,
                      "volume_resolution": volume_why,
                      "volume_tried": _volume_tried,
                      "layer_table": layer_authority,
                      "layer_table_pairs": len(allowed) if allowed else None,
                      "seal_ring_facility": seal_facility,
                      "seal_ring_facility_path": seal_path,
                      "seal_ring_invocation_supported": seal_invocation_supported}

    by_id = {s.step_id: s for s in steps}
    for step in LADDER:
        ev = by_id[step.step_id]
        if step.step_id == "KLayout.ReadLayout":
            _step_read_layout(ev, geom, read_error)
        elif step.step_id == "General.DatabaseUnit":
            _step_database_unit(ev, geom, _decl.answer(doc, "database_unit_um"))
        elif step.step_id == "KLayout.CheckTopLevel":
            _step_top_level(ev, geom, _decl.answer(doc, "top_cell"),
                            _recorded_physical_top(project),
                            chosen_top=expected.get('top_cell'),
                            expected_source=expected.get('source', ''))
        elif step.step_id == "KLayout.CheckSize":
            import _seal_ring_frame as frames
            try:
                outside_box = (frames.completed_frame(project, doc=doc)
                               if frames.placement(project, doc) == 'outside' else None)
            except frames.Refusal as exc:
                ev.evidence = str(exc)
                continue
            seal_frame = (None if outside_box or geom is None or read_error
                          else _seal_die_frame(project, lay, geom))
            _step_size(ev, geom, deliverable,
                       _decl.answer(doc, "die_origin_um"),
                       _decl.answer(doc, "die_area_um"),
                       _decl.answer(doc, "macro_origin_um"),
                       _decl.answer(doc, "macro_area_um"),
                       chosen_origin=expected.get('die_origin_um'),
                       chosen_area=expected.get('die_area_um'),
                       expected_source=expected.get('source', ''),
                       **({'finished_frame': outside_box} if outside_box else {}),
                       **({'seal_frame': seal_frame} if seal_frame else {}))
        elif step.step_id == "Checker.KLayoutZeroAreaPolygons":
            _step_zero_area(ev, geom)
        elif step.step_id == "General.ForbiddenLayers":
            _step_forbidden_layers(
                ev, layers, _decl.answer(doc, _decl.FORBIDDEN_LAYERS_KEY),
                allowed=allowed, authority=layer_authority,
                authority_tried=(layer_tried or _volume_tried),
                authority_why=volume_why, flow_markers=flow_markers,
                text_pairs=text_pairs, physical_pairs=physical_pairs,
                annotation_authority=annotation_authority)
        elif step.step_id == "General.FlowMarkerLayers":
            _step_flow_marker_layers(ev, layers, flow_markers)
        elif step.delegate is not None:
            seal = ans.get("seal_ring_required")
            declared_seal = seal
            seal_expected_source = ''
            policy = expected.get('seal_ring_margin')
            if (step.step_id == 'General.SealRing' and not _decl.is_answered(seal)
                    and isinstance(policy, dict) and policy.get('applies') is True
                    and policy.get('deliverable') == _decl.DELIVERABLE_DIE
                    and policy.get('seal_ring_required') is True
                    and isinstance(policy.get('seal_ring_basis'), str)
                    and policy['seal_ring_basis'].strip()
                    and isinstance(policy.get('pdk_dir'), str) and policy['pdk_dir']
                    and volume is not None and seal_facility is True
                    and Path(policy['pdk_dir']).resolve() == volume.resolve()):
                seal = True
                seal_expected_source = (expected['source']
                    + '; reports/phase3/floorplan_rectangles.json.seal_ring_margin: '
                    + policy['seal_ring_basis'])
            _step_delegate(ev, step, project, run, pdir, timeout,
                           seal_required=(seal if _decl.is_answered(seal)
                                          else _decl.NOT_DETERMINED),
                           pdk=pdk, seal_facility=seal_facility,
                           seal_facility_path=seal_path,
                           seal_invocation_supported=seal_invocation_supported,
                           seal_facility_tried=seal_tried,
                           volume_why=volume_why, layout=chosen,
                           seal_deliverable=deliverable, seal_route=seal_route,
                           report_dir=report_dir)
            if seal_expected_source:
                ev.measured = dict(ev.measured or {},
                    seal_ring_required_declared=declared_seal,
                    seal_ring_required_expected=True,
                    expected_source=seal_expected_source)
                ev.evidence += '; independent chosen expectation: ' + seal_expected_source

    with_evidence = sum(1 for s in steps if s.verdict != NOT_DETERMINED)
    failed = [s.step_id for s in steps if s.verdict == FAIL]
    undet = [s.step_id for s in steps if s.verdict == NOT_DETERMINED]
    # NAMED, ALWAYS. A rung that did not apply is disclosed as its own list, so
    # a PASS states which of its steps was answered by the technology rather
    # than by the layout — and cannot be read as "every step measured
    # something".
    n_a = [s.step_id for s in steps if s.verdict == NOT_APPLICABLE]
    info = [s.step_id for s in steps if s.verdict == INFO]
    rep.steps_with_evidence = with_evidence
    rep.failed_steps = failed
    rep.undetermined_steps = undet
    rep.not_applicable_steps = n_a
    rep.info_steps = info

    if failed:
        rep.verdict = FAIL
        rep.reason = ("the general precheck refused: " + ", ".join(failed)
                      + " — each refusal is quoted from the measurement or the "
                        "checker that produced it"
                      + (f'; selected finished layout is not bound: {binding_failure}'
                         if binding_failure else ''))
    elif binding_failure:
        rep.verdict = NOT_DETERMINED
        rep.reason = f'the selected finished layout is not bound: {binding_failure}'
    elif undet:
        rep.verdict = NOT_DETERMINED
        rep.reason = ("ladder step(s) produced no verdict: "
                      + ", ".join(undet)
                      + ". A step that could not be evaluated is not a pass"
                      + (f" ({audit['unanswered']} of "
                         f"{audit['questions_total']} declaration question(s) "
                         "unanswered)" if audit["unanswered"] else ""))
    else:
        rep.verdict = PASS
        rep.reason = (f"every one of the {len(LADDER)} general ladder step(s) "
                      "carries passing evidence; the "
                      f"{len(OPERATOR_SPECIFIC_EXCLUDED)} operator-specific "
                      "step(s) are excluded and named"
                      + (f"; {len(n_a)} step(s) do not apply to this "
                         f"technology and say from what that was derived: "
                         + ", ".join(n_a) if n_a else "")
                      + (f"; {len(info)} step(s) DISCLOSE rather than judge and "
                         f"are not a pass anything earned: " + ", ".join(info)
                         if info else ""))
    return rep


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(
        description="The general tape-out precheck, for a design with no "
                    "shuttle operator. PASS only when every general ladder "
                    "step carries passing evidence; NOT_DETERMINED whenever a "
                    "question was left unanswered or a checker could not run "
                    "(rc 1, same as a refusal, because a silence credited as "
                    "a pass is the defect this gate exists for).")
    p.add_argument("project", type=Path,
                   help="Project directory holding the finished layout.")
    p.add_argument("--gds", type=Path, default=None, dest="layout",
                   help="Explicit layout file; default is discovered under "
                        "the project.")
    p.add_argument("--declaration", type=Path, default=None,
                   help="The tape-out declaration (default: <project>/"
                        + _decl.DECLARATION_REL + ").")
    p.add_argument("--pdk", default=None,
                   help="The PDK whose OWN stated per-layer rules the density "
                        "delegate should judge against. Without it that gate "
                        "has no windows, every layer is UNCHECKED and the step "
                        "cannot reach a verdict — so an absent --pdk is "
                        "reported, never treated as a clean result.")
    p.add_argument("--pdk-container", default=None, dest="pdk_container",
                   help="Container whose filesystem holds the PDK volume. The "
                        "registry's paths are container paths; without this "
                        "the technology's layer table and seal-ring facility "
                        "are unreadable from the host and both rungs report "
                        "NOT_DETERMINED.")
    p.add_argument("--timeout", type=float, default=3600.0,
                   help="Seconds to allow each delegated checker "
                        "(default: %(default)s).")
    p.add_argument("--json", type=Path, dest="out_json", default=None,
                   help="Write the verdict JSON here (default: <project>/"
                        + PRECHECK_ARTEFACT + ").")
    args = p.parse_args(argv)

    if not args.project.is_dir():
        print(f"ERROR: project directory not found: {args.project}",
              file=sys.stderr)
        return 2

    out_json = args.out_json or (args.project / PRECHECK_ARTEFACT)
    rep = evaluate(project=args.project, layout=args.layout, pdk=args.pdk,
                   declaration_path=args.declaration, timeout=args.timeout,
                   pdk_container=args.pdk_container)
    payload = rep.as_dict()
    out_json.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_json, json.dumps(payload, indent=2) + "\n",
                      encoding="utf-8")
    print(json.dumps(payload, indent=2))
    print(rep.summary_line())
    return 0 if rep.verdict == PASS else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
