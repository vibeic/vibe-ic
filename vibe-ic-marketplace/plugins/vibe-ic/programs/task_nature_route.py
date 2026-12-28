#!/usr/bin/env python3
r"""task_nature_route.py — WHICH ENTRY does an IC-design task come in at?

THE GENERAL FRONT DOOR. "Enter through Phase 1" is right for exactly one kind
of task — a pure text spec asking for brand-new RTL. It is WRONG for the other
four kinds, and saying it anyway is how a debug task gets pushed through a
spec→design-doc→RTL pipeline it has no business in.

    "我走任何的 benchmark 應該都是要走正常路徑嘛，只是說你要知道我正常路徑
     是從哪一個接口進來。比如說我是 debug，我 debug 就不是從 phase 1 進來嘛。"
                                              — owner directive 2026-08-25

FIVE NATURES, FIVE ENTRIES. Every one is a NORMAL plugin flow; none is a
benchmark-only path:

  spec_generation          → phase1_spec_to_rtl   (Phase 1 → Phase 2)
  completion               → completion_loop      (recover interface → Phase 2)
  functional_modification  → modify_loop          (RTL modification / rtl-repair)
  optimization             → optimize_loop        (synth-doctor / ppa)
  debug                    → debug_loop           (NOT Phase 1)

WHY THIS FILE EXISTS SEPARATELY FROM ANY BENCHMARK (§ 0 GENERAL-CORE /
THIN-ADAPTER). This routing is general IC-design knowledge — it is the same
decision whether the task arrives from a user prompt, a design doc, or a
benchmark record. A benchmark adapter must stage visible prompt/context and
must not choose or declare the nature. Benchmark labels, category ids, problem
names, hidden harnesses, and expected answers are never routing inputs.
Chip-AGNOSTIC and dataset-AGNOSTIC: no SKU, vendor, or dataset literal.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
import hashlib
import json
import bisect
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

# ONE stripper, not a fourth copy. `_design_module_set.strip_comments` is the
# tree's Verilog comment remover and already backs the module-set readers.
import _design_module_set as _dms  # noqa: E402

# ── The five natures → the normal plugin entry each one takes ────────────────
# `route` is coarse: `phase1_entry` (Phase-1 owns spec→RTL) vs `plugin_loop`
# (a different normal plugin loop owns the transform). `plugin_entry` carries
# the concrete step list for the caller to execute: deterministic PROGRAM
# first, AI skill as backup, then the verify gates that close the loop.
# ── The five natures → the STEP each enters the canonical flow at ────────────
# `entry_step` names a REAL id in flow/phase1_phase2_phase3.yaml. Not a label:
# a label cannot be executed, and cannot be checked against the flow.
#
# THIS TABLE WAS WRONG IN ITS FIRST DRAFT AND THE FLOW SAID SO. The draft read
# "completion/modify/optimize/debug all enter at P0 first, then their own step".
# Checked against the YAML, four of five rows were wrong:
#
#  * P0 declares `blocks_on: [1]` and reads `from: 1`. It comes AFTER step 1,
#    not before, and its verdict is emitted at AUDIT time by
#    flow_compliance_check._run_structural_rtl_gates. P0 is an ADMISSION GATE,
#    never an entry — "P0 then 1" inverts both the declared edge and the real
#    execution order. It is recorded as `admission_gates` instead.
#  * Step 1 declares `from: D1, outputs: all`, which fans out to all 19 of D1's
#    required_outputs. Entering at 1 without D1 is REFUSED on 19 absent files.
#    Worse, step 1's required_output IS the RTL glob the user supplied, so
#    entering there targets the very file being completed — the runner WAIVEs.
#  * Step 13 is "Equivalence check (RTL ≡ post-DFT netlist)", blocks_on [12].
#    It proves synthesis and DFT did NOT change the semantics of one design. A
#    functional modification deliberately DOES change semantics, so 13 cannot
#    verify it — a category error, not merely an unsatisfiable input. The
#    flow's artefact for "old RTL ≡ new RTL" is step 2's
#    reports/crosslayer/rewrite_equivalence_check.json.
#  * Step 4 reads `from: 1` (the RTL) AND two D1 artefacts —
#    L10_TEST_CASES.json and L12_BEHAVIORAL_SEQUENCES.json. A user-supplied
#    failing testbench has no declared input slot in step 4 at all.
#
# The owner's directive — "if I am debugging, I do not enter at Phase 1" — is
# right about debug and optimization, and the flow's own declarations say the
# other three need D1's output before their step can read anything. Where those
# disagree, the YAML wins and the disagreement is recorded, not smoothed over.
# ── WHERE THE RUN STOPS ──────────────────────────────────────────────────────
# Entry was only half the question. The task decides BOTH ends:
#
#   "怎麼可能為了回答一個 benchmark 的問題,都去跑 Phase 2、Phase 3 的整個流程呢?"
#                                                — owner directive 2026-08-25
#
# and stopping needs TWO fields, not one, because two different things end a run:
#
#   answer_step     the step that DECLARES the artefact handed back — a LOCATION
#                   in the flow, not an instruction to run that step
#   verify_through  how far the run must actually GO to trust that artefact
#
# The distinction in the first line is load-bearing and easy to read backwards.
# `optimization` enters at 2 and has answer_step 1: the deliverable is the
# modified RTL, which lives at step 1's declared path (`phase2/stage1/rtl/*`)
# because that is the step the flow says owns that path — but step 1 never runs,
# the file is edited in place. `debug` is the same shape. Reading answer_step as
# "run until here" would send both of them BACKWARDS through the flow.
# EXECUTION is [entry_step .. verify_through]. answer_step only says what to
# collect at the end.
#
# One field cannot express both, and collapsing them is wrong in both directions.
# Measured against the three open benchmarks' actual scorers:
#
#   * VerilogEval reads `samples/<Prob>_sample01.sv`, RTLLM reads each design's
#     RTL, CVDP reads a `{id, completion}` RTL string. ALL THREE hand back the
#     artefact of step 1 (`phase2/stage1/rtl/*.sv OR *.v`) and NONE of them ever
#     looks at a netlist or a GDS. A run that synthesises for VerilogEval has
#     burned 156 syntheses nobody reads.
#   * But CVDP cid007 hands back that same RTL and is GRADED ON AREA — which is
#     only measurable at step 9. Stopping at 1 ships an answer we cannot know is
#     good enough.
#
# So: same answer_step, different verify_through. A single exit_step would have
# to pick one of those two mistakes.
#
# The same shape appears at the far end of the flow, which is why it is not a
# benchmark quirk: step 37 emits the GDS you hand a foundry. Verification
# continues through tape-out precheck at 37.5ic and design release at 38.
# answer_step=37, verify_through=38 keeps the GDS as the returned artefact.

# What the requester wants HANDED BACK. Distinct from the task's nature: the same
# "design me this chip" nature ends at RTL, at a GDS, or at a foundry package
# depending on the ask, and the flow has a different artefact for each. Which one
# a given request means is a READING judgement — "做到 tapeout" alone does not
# say whether it means the GDS exists, that it is verified shippable, or that it
# has been handed over — so the skill asks; this table only records what each
# answer implies once it is known.
# ── WHAT KIND OF PROOF THE QUESTION DEMANDS ─────────────────────────────────
# The exit is chosen by EVIDENCE CLASS, not by nature. The same nature asks for
# different depths depending on the VERB of the demand: "write this module" ends
# when it lints; "write this module and prove it works" ends when it simulates;
# "...and prove it can't recur" ends at formal. One nature, three exits.
#
# Every step id and every artefact below is verbatim from the flow's own
# required_outputs, so this table cannot drift from what the steps actually
# produce without failing validate_entries().
EVIDENCE_EXIT: Dict[str, Dict[str, Any]] = {
    "existence":        {"exit_step": "1",
                         "proves": "the RTL exists",
                         "artefact": "phase2/stage1/rtl/*.sv OR phase2/stage1/rtl/*.v"},
    "lint_validated":   {"exit_step": "2",
                         "proves": "it elaborates and is hygiene-clean",
                         "artefact": "reports/phase2/lint/rtl_hygiene.json"},
    "behaviour":        {"exit_step": "4",
                         "proves": "it does what the spec says, on OUR testbench",
                         "artefact": "phase2/stage1/sim/*.log OR phase2/stage1/sim/results.xml"},
    "proof":            {"exit_step": "5",
                         "proves": "the property holds for all inputs, not just the vectors",
                         "artefact": "phase2/stage1/formal/results.json"},
    "area":             {"exit_step": "9",
                         "proves": "how big it is once mapped",
                         "artefact": "phase2/stage2/synth/area.rpt OR phase2/stage2/synth/stats.json"},
    "equivalence":      {"exit_step": "13",
                         "proves": "synthesis/DFT did not change the semantics",
                         "artefact": "reports/lec.json"},
    "timing":           {"exit_step": "23",
                         "proves": "it closes timing after routing",
                         "artefact": "reports/phase3/sta/post_route_summary.json"},
    "manufacturability":{"exit_step": "31",
                         "proves": "it is physically legal to build",
                         "artefact": "reports/phase3/drc_signoff.json"},
    "power":            {"exit_step": "33",
                         "proves": "what it costs to run",
                         "artefact": "reports/phase3/power.json"},
    "silicon":          {"exit_step": "37",
                         "proves": "there is a stream-out to hand over",
                         "artefact": "phase3/stage4/gds/*.gds"},
}


def is_rtl_only_evidence(requested_evidence: Optional[str] = None, *,
                         exit_step: Optional[str] = None) -> bool:
    """Whether the existing requested proof ends at standalone RTL evidence.

    This scopes orchestration, not acceptance: source integrity and the owning
    RTL Program/AI gates still apply. Step IDs come only from EVIDENCE_EXIT.
    """
    if requested_evidence is None:
        matches = [name for name, row in EVIDENCE_EXIT.items()
                   if exit_step is not None and row['exit_step'] == str(exit_step)]
        return len(matches) == 1 and is_rtl_only_evidence(matches[0])
    return (requested_evidence in ('existence', 'lint_validated', 'behaviour', 'proof')
            and requested_evidence in EVIDENCE_EXIT
            and (exit_step is None or
                 EVIDENCE_EXIT[requested_evidence]['exit_step'] == str(exit_step)))

# THE BLINDNESS CAP (§ 4.05). An exit may only demand evidence the run can
# produce WITHOUT the oracle. CVDP's record["harness"] and VerilogEval's
# `_test.sv` are the graders' own testbenches: a run exits at `behaviour` on ITS
# OWN bench under phase2/stage1/sim/, never on the hidden one. This is not a
# separate policy, it is blindness_audit's existing rule expressed as a ceiling
# on the span — and it is why "the scorer will run a testbench" never justifies
# raising the exit.
BLINDNESS_CAP_NOTE = (
    "evidence must come from the project's own artefacts; the grader's "
    "testbench and golden are never inputs to choosing or reaching an exit")


DELIVERY_TARGETS: Dict[str, Dict[str, Any]] = {
    "rtl": {
        "answer_step": "1",
        "artefact": "phase2/stage1/rtl/*.sv OR phase2/stage1/rtl/*.v",
        "note": "what every open RTL benchmark's scorer actually reads",
    },
    "gds": {
        "answer_step": "37",
        "artefact": "phase3/stage4/gds/*.gds",
        "note": "the stream-out exists; NOT a claim that it is shippable",
    },
    "shippable_gds": {
        "answer_step": "37",
        "verify_through": "38",
        "artefact": "phase3/stage4/gds/*.gds + reports/phase3/tapeout_precheck.json",
        "note": "verify the GDS through Tape-out Precheck at 37.5ic and "
                "Design Release at 38; return the GDS artefact from step 37",
    },
    "ip_hardmacro": {
        "answer_step": "37.5ip",
        "verify_through": "37.5ip",
        "artefact": "phase3/stage4/hardmacro/*.{lef,lib,gds,v}",
        "note": "the IP-delivery sibling of 37.5ic — both block on [37, 0.5ic]; "
                "delivering a block for someone else to integrate, not a die",
    },
    "foundry_handoff": {
        "answer_step": "38",
        "verify_through": "38",
        "artefact": "phase3/stage4/foundry_handoff/{mask_spec,wat_plan,"
                    "corner_test_vectors}.json + scribe_line_layout",
        "note": "only in scope when the run is actually shipping to a foundry",
    },
}

# Prompt-derived delivery is a deterministic lower bound.  It is deliberately
# a small vocabulary of explicit delivery phrases: category, mode and benchmark
# metadata never select a physical route, and vague prose must not silently
# upgrade or downgrade a run.
PROMPT_DELIVERY_REQUIREMENTS_SCHEMA = "vibeic.prompt_delivery_requirements.v1"
PROMPT_DELIVERY_RULES_VERSION = "r5"
_DELIVERY_ORDER = {
    "rtl": 0,
    "gds": 1,
    "shippable_gds": 2,
    "foundry_handoff": 3,
}
_PROMPT_DELIVERY_PATTERNS = (
    ("foundry_handoff", re.compile(
        r"\b(?:foundry\s+handoff|hand\s*off\s+to\s+(?:the\s+)?foundry)\b", re.I)),
    ("shippable_gds", re.compile(
        r"\b(?:shippable\s+gds|tape[- ]?out\s+precheck|tape[- ]?out\s+ready\s+gds)\b", re.I)),
    ("gds", re.compile(
        r"\b(?:stream[- ]?out\s+gds(?:ii)?|produce\s+(?:a\s+)?gds(?:ii)?|"
        r"deliver\s+(?:a\s+)?gds(?:ii)?|gds(?:ii)?\s+delivery|"
        r"generate\s+gds(?:ii)?|as\s+gds(?:ii)?)\b", re.I)),
)
_DIE_ROUTE = re.compile(
    r"\b(?:die|chip|integrated\s+circuit|ic|tape[- ]?out|shuttle|gdsii?)\b",
    re.I)
_HARDMACRO_ROUTE = re.compile(
    r"\b(?:ip\s+(?:hard[- ]?macro|path|deliverable|block)|"
    r"hard[- ]?macro|macro\s+deliverable)\b", re.I)
# Requested objects are independent of component and later use-site nouns.
_DIE_OBJECT = r"(?:die|chip|ic|integrated\s+circuit)"
_IP_OBJECT = r"(?:ip\s+)?hard[- ]?macro"
_REQUESTED_DIE = re.compile(
    r"\b(?:design|build|create|deliver|produce|complete|need|want|"
    r"output(?=\s+(?:is|a|an|the|complete|whole|full|standalone)\b|\s+"
    + _DIE_OBJECT + r"\b(?!\s*[,;)]))(?:\s+is)?)\s+"
    r"(?:(?:a|an|the)\s+)?(?:(?:complete|whole|full|standalone)\s+)?"
    + _DIE_OBJECT + r"\b", re.I)
_REQUESTED_RTL = re.compile(
    r"\b(?:implement|write|design|build|create|complete|finish|modify|update|"
    r"revise|fix|repair|debug|optimi[sz]e|need|want|deliver|produce)\s+"
    r"(?:(?:the\s+)?(?:bug|error)\s+in\s+)?"
    r"(?:(?:only|a|an|the|this|that|its|following|supplied|provided|existing|"
    r"partial|incomplete|internal|faulty|broken|synthesizable|verilog|"
    r"systemverilog|hdl|rtl)\s+)*(?:module|rtl|"
    r"(?:verilog|systemverilog|hdl)\s+(?:source|code)(?:\s+files?)?)\b|"
    r"\b(?:implement|write|design|build|create)\b[^.;]*\bas\s+"
    r"(?:(?:a|an|the|synthesizable|verilog|systemverilog|hdl|rtl)\s+)*"
    r"module\b", re.I)
_RTL_DIE_REFERENCE = re.compile(
    r"\b(?:model(?:s|ing|ling)?|describ(?:e|es|ing)|emulat(?:e|es|ing)|"
    r"reproduc(?:e|es|ing)|simulat(?:e|es|ing)|"
    r"(?:truth\s+table|behavio[u]?r)\s+of|(?:module|rtl)\s+for)\s+"
    r"(?:(?:a|an|the|this|that|small|simple|logic|digital)\s+)*"
    + _DIE_OBJECT + r"\b", re.I)
# A separate delivery act cannot disappear with its antecedent. Only an
# explicitly requested RTL artifact discharges it here; unknown objects stay
# conservative without enumerating pronouns or descriptions of the device.
_RTL_PHYSICAL_PACKAGE = re.compile(
    r"\b(?:in\s+(?:(?:a|the)\s+)?physical\s+package|"
    r"physically\s+packag(?:e|es|ed|ing))\b", re.I)
_RTL_DELIVERY_ACT = re.compile(
    r"\b(?:deliver(?:ed|ing|y)?|produc(?:e|es|ed|ing|tion))\b", re.I)
_RTL_PHYSICAL_CONTEXT = re.compile(
    r"\b(?:fabricat(?:e|es|ed|ing|ion)|manufactur(?:e|es|ed|ing)|"
    r"foundr(?:y|ies)|wafers?|silicon)\b", re.I)
_RTL_IO_FIELD = (
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"several|multiple|some|many)\s+(?:inputs?|outputs?)")
_RTL_IO_DESCRIPTION = re.compile(
    r"\s*it\s+has\s+" + _RTL_IO_FIELD + r"(?:\s+and\s+" + _RTL_IO_FIELD
    + r")?\s*[.!?;:]?\s*", re.I)
_RTL_FUNCTION_REFERENCE = re.compile(
    r"\bsame\s+(?:functionality|behavio[u]?r)\s+as\s+(?:the\s+)?"
    r"(?P<name>\w+)(?:\s+(?:device|" + _DIE_OBJECT + r"))?\b", re.I)
_NAMED_DIE_BACKGROUND = re.compile(
    r"\b(?:the\s+)?(?P<name>\w+)(?:\s+device)?\s+is\s+"
    r"(?:a|an)\s+" + _DIE_OBJECT + r"\b", re.I)
_DIE_INTERFACE_REFERENCE = re.compile(
    r"(?P<delivery>" + _REQUESTED_DIE.pattern + r")|"
    r"\b" + _DIE_OBJECT + r"[ \t]+(?="
    r"reset\b(?=[ \t]*(?:[.;,]|$)|[ \t]+and[ \t]+(?:0|1|zero|one)\b)|"
    r"(?:(?:input|output|inout)[ \t]+)?"
    r"(?:(?:clock|reset|enable|control|data|status|flag)[ \t]+)?(?:signal|port)\b)", re.I)
_PORT_DESCRIPTION_FIELD = re.compile(
    r"^(?P<label>[ \t]*(?:[-*][ \t]+)?[`*]*\w+[`*]*[ \t]*:)"
    r"(?P<description>[^\n]*)", re.M)
_REQUESTED_IP = re.compile(
    r"\b(?:deliver|produce|output(?:\s+is)?)\s+"
    r"(?:(?:a|an|the|separate)\s+)*(?:standalone\s+)?"
    + _IP_OBJECT + r"\b", re.I)
_STANDALONE_IP = re.compile(r"\bstandalone\s+" + _IP_OBJECT + r"\b", re.I)
_CHIP_CONTAINMENT = re.compile(
    _DIE_OBJECT + r"\b[^.;]*\b(?:contain(?:s|ing)?|incorporat(?:e|es|ing)|"
    r"includ(?:e|es|ing))\b[^.;]*" + _IP_OBJECT, re.I)
_CHIP_INTEGRATION = re.compile(
    r"\b(?:integrat(?:e|ed|ing)|inside|within|into)\b[^.;]*"
    + _DIE_OBJECT + r"\b", re.I)


def _physical_package_obligations(text: str) -> list[str]:
    """Positive package relations, with negation scoped to each relation.

    Nominal/prepositional and verbal relations share the same delivery floor.
    A model description is not delivery; neither is a denied requirement.
    Negation of another object/qualifier cannot erase a positive relation.
    """
    out = []
    for start, end, _kind in _clause_spans(_prose_view(text)):
        model_description = False
        for clause in re.split(r"\b(?:and|then|but|however)\b", text[start:end], flags=re.I):
            clause = clause.strip()
            if _REQUESTED_RTL.match(clause):
                model_description = True
                continue
            # A coordinated property continues the model description. An
            # independent action or modal requirement introduces an obligation.
            if model_description and not (
                    _RTL_DELIVERY_ACT.search(clause)
                    or _REQUIREMENT_SENTENCE.search(clause)
                    or re.match(r"(?:physically\s+package|ship|assemble|place)\b", clause, re.I)):
                continue
            relations = list(_RTL_PHYSICAL_PACKAGE.finditer(clause))
            for i, relation in enumerate(relations):
                left = clause[relations[i - 1].end() if i else 0:relation.start()]
                right = clause[relation.end():relations[i + 1].start()
                               if i + 1 < len(relations) else len(clause)]
                modal = _REQUIREMENT_SENTENCE.search(left)
                denied = (
                    re.match(r"\s*(?:(?:there\s+(?:is|are)\s+)?no\b|"
                             r"do\s+not\b|never\b|don['’]t\b)", left, re.I)
                    or re.search(r"\b(?:not|never)\s+(?:(?:be|to)\s+)?$", left, re.I)
                    or (modal and re.match(r"\s+not\b", left[modal.end():], re.I))
                    or re.match(r"\s*(?:is|are|was|were)\s+(?:not|never)\s+"
                                r"(?:required|needed|requested|mandatory|necessary)\b",
                                right, re.I))
                if not denied:
                    out.append(clause)
                    break
    return out


def _delivery_prose(text: str) -> str:
    """Remove HDL and identifier roles, retaining surrounding delivery prose."""
    ends = [match.end() for match in _ENDMODULE.finditer(text)]
    prose = []
    cursor = 0
    # Include unfinished interface headers. Their ports are identifiers even
    # when the requester has not yet supplied a closing parenthesis/semicolon.
    heads = {head.start(): head for head in re.finditer(
        r"^[ \t]*module\s+\w+\s*(?:#\s*)?\([^\n;]*", text, re.M)}
    for head in _MODULE_HEAD.finditer(text):
        header = _dms.strip_comments(head.group())
        if (re.match(r"\s*module\s+\w+\s*(?:#\s*\(|\(|;)", header)
                and header.count("(") == header.count(")")):
            heads[head.start()] = head
    for head in sorted(heads.values(), key=lambda match: match.start()):
        if head.start() < cursor:
            continue
        prose.append(text[cursor:head.start()])
        header_end = head.end()
        depth = 0
        for token in re.finditer(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|[()]',
                                 head.group(), re.S):
            if token.group() == "(":
                depth += 1
            elif token.group() == ")":
                depth -= 1
                if depth == 0:
                    tail = _dms.strip_comments(head.group()[token.end():])
                    if re.match(r"\s*\(", tail):
                        continue
                    if not re.fullmatch(r"\s*;", tail):
                        header_end = head.start() + token.end()
                    break
        end_index = bisect_right(ends, header_end)
        if header_end == head.end() and head.group().endswith(";") and end_index < len(ends):
            cursor = ends[end_index]
        else:
            cursor = header_end
    prose.append(text[cursor:])
    text = _PORT_DESCRIPTION_FIELD.sub(
        lambda field: field.group("label") + _DIE_INTERFACE_REFERENCE.sub(
            lambda role: role.group("delivery") or "", field.group("description")),
        " ".join(prose))
    text = " ".join(text.split())
    # Names remain in the original prompt/semantic payload. Only the delivery
    # noun scan excludes these explicitly declared identifier positions.
    return re.sub(
        r"\b(?P<artifact>module)\s+(?:named|called)\s+\w+\b|"
        r"\b\w+\s+(?:input|output|inout)\s+port\b",
        lambda match: match.group("artifact") or "", text, flags=re.I)


def _delivered_object_families(text: str) -> list[str]:
    """Conservative object selection; unresolved physical choices are blocking."""
    text = _delivery_prose(text)
    hardmacro = bool(_HARDMACRO_ROUTE.search(text))
    die = bool(_REQUESTED_DIE.search(text))
    ip = bool(_REQUESTED_IP.search(text))
    standalone = bool(_STANDALONE_IP.search(text))
    if hardmacro and re.search(r"\b(?:either|not\s+(?:yet\s+)?chosen|"
                              r"has\s+not\s+chosen)\b", text, re.I):
        return ["DIE", "HARDMACRO"]
    if hardmacro and re.search(
            r"\b(?:chip|die|ic)\b[^.;]*\bor\b[^.;]*hard[- ]?macro|"
            r"hard[- ]?macro\b[^.;]*\bor\b[^.;]*\b(?:chip|die|ic)\b",
            text, re.I):
        return ["DIE", "HARDMACRO"]
    if die:
        # A separately requested block is a second delivered object. A block
        # nested in the requested chip does not select a second route.
        if ip or re.search(r"\b(?:and\s+a\s+separate|separately\s+deliver)\b",
                           text, re.I) and standalone:
            return ["DIE", "HARDMACRO"]
        return ["DIE"]
    if standalone or ip:
        return ["HARDMACRO"]
    if hardmacro:
        if _CHIP_CONTAINMENT.search(text) or _CHIP_INTEGRATION.search(text):
            return ["DIE"]
        # GDS, LEF and Liberty describe block views, not a host chip. A bare
        # host noun without an object/use-site relationship stays unresolved.
        if re.search(r"\b" + _DIE_OBJECT + r"\b", text, re.I):
            return ["DIE", "HARDMACRO"]
        return ["HARDMACRO"]
    if _REQUESTED_RTL.search(text) and not any(
            rx.search(text) for _, rx in _PROMPT_DELIVERY_PATTERNS):
        unresolved_reference = any(
            re.search(r"\b(?:it|them|they)\b", clause, re.I)
            and not _RTL_IO_DESCRIPTION.fullmatch(clause)
            for clause in _SENTENCE_SPLIT.split(text))
        unresolved_delivery = any(
            not _REQUESTED_RTL.match(text, action.start())
            for action in _RTL_DELIVERY_ACT.finditer(text))
        if (not unresolved_reference and not unresolved_delivery
                and not _physical_package_obligations(text)
                and not _RTL_PHYSICAL_CONTEXT.search(text)):
            references = {match.group("name").casefold()
                          for match in _RTL_FUNCTION_REFERENCE.finditer(text)}
            # Descriptive subject/property clauses supply background, rather
            # than naming a delivered object. Unmatched named references and
            # statements of identity/obligation remain unresolved.
            clauses = []
            for start, end, kind in _clause_spans(text):
                clause = text[start:end]
                names = {match.group("name").casefold()
                         for match in _NAMED_DIE_BACKGROUND.finditer(clause)}
                if kind == "narration" and not (names - references):
                    clause = re.sub(r"\b" + _DIE_OBJECT +
                                    r"\b(?=\s+(?:has|contains)\b)",
                                    "", clause, flags=re.I)
                clauses.append(clause)
            text = " ".join(clauses)
            text = _NAMED_DIE_BACKGROUND.sub(
                lambda match: "" if match.group("name").casefold() in references
                else match.group(), text)
            text = _RTL_FUNCTION_REFERENCE.sub("", text)
            text = _RTL_DIE_REFERENCE.sub("", text)
    return ["DIE"] if _DIE_ROUTE.search(text) else []


def _positive_delivery_prose(text: str) -> str:
    """Mask denied delivery clauses without changing positive-source offsets."""
    metadata = re.compile(
        r"^[ \t]*_IC:[ \t]*\*\*[^*\n]+\*\*[ \t]*•[ \t]*"
        r"Class:[ \t]*`[^`\n]+`[ \t]*•[ \t]*"
        r"Source-of-truth:[ \t]*`[^`\n]+`_[ \t]*$|"
        r"^[ \t]*(?:class_path:[ \t]*[\w.-]+|ic:[ \t]*false)[ \t]*$",
        re.I | re.M)
    text = metadata.sub(lambda match: " " * len(match.group()), text)
    text = re.sub(
        r"\n[ \t]+(?=(?:is|are|was|were)\s+(?:not|never)\s+"
        r"(?:required|needed|requested|mandatory|necessary|specified)\b)",
        lambda match: " " * len(match.group()), text, flags=re.I)
    boundary = re.compile(
        r"[.;!?\n。；！？，]|\b(?:but|however)\b|"
        r"(?:\band\s+|,\s*)(?=(?:do\s+not|don['’]t|never|no\s+need|"
        r"deliver|produce|generate|provide|ship|output|supply)\b)", re.I)
    physical = re.compile(
        r"\b(?:die|chip|ic|integrated\s+circuit|hard[- ]?macro|gdsii?|lef|liberty|tape[- ]?out|"
        r"fabricat\w*|manufactur\w*|packag\w*|foundry|layout)\b|"
        r"晶片|芯片|積體電路|裸晶|硬巨集|硬宏|版圖|佈局|布局|投片|製造|封裝", re.I)
    denied_prefix = re.compile(
        r"\s*(?:(?:please|we|you)\s+)?(?:do\s+not\b|don['’]t\b|never\b|"
        r"no\b|without\b|(?:there\s+is\s+)?no\s+need\b|"
        r"(?:請)?(?:不要|不需要|不需|不用|不必|無需|毋須|勿|不得))", re.I)
    denied_suffix = re.compile(
        r"\b(?:is|are|was|were)\s+(?:not|never)\s+"
        r"(?:required|needed|requested|mandatory|necessary|specified)\b|"
        r"(?:並非|不是)(?:必要|需求)|(?:不需要|無需)(?:交付|提供|產出)", re.I)
    pieces = []
    start = 0
    for separator in [*boundary.finditer(text), None]:
        end = separator.start() if separator else len(text)
        clause = text[start:end]
        denied = physical.search(clause) and (denied_prefix.match(clause)
                                             or denied_suffix.search(clause))
        pieces.append(" " * len(clause) if denied else clause)
        if separator:
            pieces.append(separator.group())
            start = separator.end()
    return "".join(pieces)


def _additional_delivery_requirements(text: str) -> list[dict]:
    """Positive physical views and Chinese delivery acts use the same contract.

    A view requested as an output is distinct from a model's chip-function
    background. Negated clauses have already been masked by the owner reader.
    """
    prose = _delivery_prose(text)
    out = []
    views = re.compile(
        r"\b(?:deliver|produce|generate|provide|ship|output|supply)\s+"
        r"(?:(?:its|their|the|a|an|final|physical|abstract|timing)\s+)*"
        r"(?:LEF|Liberty)\b(?:\s+(?:and|or)\s+(?:LEF|Liberty)\b)?"
        r"(?:\s+(?:views?|models?|files?))?|"
        r"\b(?:LEF|Liberty)\b(?:\s+and\s+(?:LEF|Liberty)\b)?\s+"
        r"(?:views?|models?|files?)\s+(?:(?:must|shall|should)\s+)?"
        r"(?:(?:be\s+)?(?:delivered|provided|produced|generated)|"
        r"(?:are|is)\s+(?:required|needed|requested|mandatory|necessary))\b", re.I)
    for match in views.finditer(prose):
        out.append({"family": "HARDMACRO", "target": "ip_hardmacro",
                    "excerpt": match.group()})
    requested_object = re.compile(
        r"(?:設計|製作|打造|建立|交付|提供|完成|產出|輸出)\s*"
        r"(?:(?:一顆|一個|完整|可投片的?|實體的?)\s*)*"
        r"(?P<object>晶片|芯片|積體電路|裸晶|硬巨集|硬宏)")
    for match in requested_object.finditer(prose):
        tail = prose[match.end():]
        if re.match(r"(?:(?:的|(?:內部|中|內|裡)(?:的)?))?\s*"
                    r"(?:(?:數位|數字|可合成|組合|時序)\s*)*"
                    r"(?:RTL|Verilog|SystemVerilog|HDL|模組|模塊|功能|行為|模型|模擬)", tail, re.I):
            continue
        out.append({"family": ("HARDMACRO" if match.group("object") in ("硬巨集", "硬宏") else "DIE"),
                    "target": None, "excerpt": match.group()})
    physical_output = re.compile(
        r"(?:交付|提供|產出|輸出|完成|生成|製作)\s*"
        r"(?:(?:可投片的?|實體的?|製造用的?)\s*)*"
        r"(?:版圖|佈局|布局|GDS(?:II)?)|"
        r"(?:完成|進行|負責)\s*(?:晶片)?(?:製造|封裝|投片)", re.I)
    for match in physical_output.finditer(prose):
        out.append({"family": "DIE", "target": "shippable_gds" if "可投片" in match.group() else "gds",
                    "excerpt": match.group()})
    return out


def prompt_delivery_requirements(prompt: str) -> Dict[str, Any]:
    """Derive an immutable delivery floor from explicit user prompt language."""
    text = str(prompt or "")
    delivery_text = _positive_delivery_prose(text)
    route_hits = _delivered_object_families(delivery_text)
    matches = []
    for target, rx in _PROMPT_DELIVERY_PATTERNS:
        hit = rx.search(delivery_text)
        if hit:
            matches.append({"target": target, "excerpt": hit.group(0)})
    # A separately asserted physical delivery needs at least a physical
    # artifact; the existing GDS floor does not claim a fabricated package.
    # Reuse clause boundaries so this stays linear and an RTL modelling
    # request is not itself mistaken for an independent delivery command.
    for clause in _physical_package_obligations(delivery_text):
        matches.append({"target": "gds", "excerpt": clause})
    for requirement in _additional_delivery_requirements(delivery_text):
        if requirement["family"] not in route_hits:
            route_hits.append(requirement["family"])
        if requirement["target"] is not None:
            matches.append({"target": requirement["target"], "excerpt": requirement["excerpt"]})
    route_family = None
    status = "UNSPECIFIED"
    minimum_target = None
    reasons = []
    if len(set(route_hits)) > 1:
        status = "CONFLICT"
        reasons.append("prompt names both DIE and HARDMACRO delivery")
    elif route_hits:
        route_family = route_hits[0]
        status = "EXPLICIT_ROUTE"
    ordered_matches = [row for row in matches if row["target"] in _DELIVERY_ORDER]
    if ordered_matches:
        strongest = max(ordered_matches, key=lambda row: _DELIVERY_ORDER[row["target"]])
        minimum_target = strongest["target"]
        if status == "UNSPECIFIED":
            status = "DELIVERY_ONLY"
        if route_family == "HARDMACRO":
            # GDS/GDSII and similar tokens are valid hardmacro view names.
            # The family decision above already separated them from DIE.
            pass
        elif route_family == "DIE" and minimum_target == "ip_hardmacro":
            status = "CONFLICT"
            reasons.append("DIE prompt cannot request an IP delivery target")
    if route_family == "HARDMACRO":
        minimum_target = "ip_hardmacro"
    elif route_family == "DIE" and not minimum_target:
        # "for tapeout" is an owner-visible shippability request even when it
        # does not repeat the words GDS or precheck.
        if re.search(r"\btape[- ]?out\b", text, re.I):
            minimum_target = "shippable_gds"
    payload = {
        "schema": PROMPT_DELIVERY_REQUIREMENTS_SCHEMA,
        "rules_version": PROMPT_DELIVERY_RULES_VERSION,
        "prompt_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "status": status,
        "route_family": route_family,
        "minimum_target": minimum_target,
        "evidence": matches,
        "reasons": reasons,
    }
    payload["requirements_sha256"] = hashlib.sha256(json.dumps(
        {k: v for k, v in payload.items() if k != "requirements_sha256"},
        sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return payload


def resolve_prompt_delivery_target(requirements: Dict[str, Any],
                                   requested_target: Optional[str]) -> Dict[str, Any]:
    """Resolve an AI target without permitting a prompt-bound downgrade/flip."""
    if not isinstance(requirements, dict):
        return {"ok": False, "reason": "prompt delivery requirements missing"}
    if requirements.get("schema") != PROMPT_DELIVERY_REQUIREMENTS_SCHEMA:
        return {"ok": False, "reason": "prompt delivery requirements schema invalid"}
    if requirements.get("rules_version") != PROMPT_DELIVERY_RULES_VERSION:
        return {"ok": False, "reason": "prompt delivery requirements rules version invalid"}
    if requirements.get("requirements_sha256") != hashlib.sha256(json.dumps(
            {k: v for k, v in requirements.items() if k != "requirements_sha256"},
            sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest():
        return {"ok": False, "reason": "prompt delivery requirements digest invalid"}
    if requirements.get("status") == "CONFLICT":
        return {"ok": False, "reason": "prompt delivery requirements conflict"}
    target = requested_target
    if target is not None and not isinstance(target, str):
        return {"ok": False, "reason": "delivery_target must be a string"}
    if target is not None and target not in DELIVERY_TARGETS:
        return {"ok": False, "reason": "delivery_target is not a product target"}
    family = requirements.get("route_family")
    minimum = requirements.get("minimum_target")
    if family == "HARDMACRO":
        if target is not None and target != "ip_hardmacro":
            return {"ok": False, "reason": "AI target flips HARDMACRO to a DIE route"}
        return {"ok": True, "target": "ip_hardmacro", "route_family": "HARDMACRO",
                "source": "prompt_derived" if target is None else "ai_compatible"}
    if family == "DIE" and target == "ip_hardmacro":
        return {"ok": False, "reason": "AI target flips DIE to an IP route"}
    if minimum is not None:
        if minimum not in _DELIVERY_ORDER:
            return {"ok": False, "reason": "prompt delivery floor is invalid"}
        if target is None:
            target = minimum
            source = "prompt_derived"
        elif target != "ip_hardmacro" and _DELIVERY_ORDER[target] < _DELIVERY_ORDER[minimum]:
            return {"ok": False, "reason": "AI target downgrades prompt delivery floor"}
        else:
            source = "ai_compatible"
    else:
        target = target or "rtl"
        if requested_target is not None and target != "rtl":
            return {"ok": False,
                    "reason": "physical delivery requires owner-visible prompt evidence"}
        source = "ai_compatible" if requested_target is not None else "default"
    if family == "DIE" and target == "ip_hardmacro":
        return {"ok": False, "reason": "AI target flips DIE to an IP route"}
    return {"ok": True, "target": target,
            "route_family": family or ("DIE" if target in _DELIVERY_ORDER and target != "rtl" else None),
            "source": source}


def delivery_route_for_target(target: str, route_family: Optional[str] = None) -> str:
    """Map a fixed delivery target to the canonical IC/IP runner front door."""
    if route_family == "DIE" or target in {"gds", "shippable_gds", "foundry_handoff"}:
        return "ic"
    return "ip"

# `route` and `entry_step` answer DIFFERENT questions, and conflating them is how
# the first draft lost information: `route` says which loop OWNS the transform,
# `entry_step` says where in the flow the work STARTS. Completion and
# functional-modification are owned by their own loops — the work is a transform,
# not a spec-to-RTL pass — yet they must START at D1, because step 1 declares it
# reads ALL of D1's outputs. Owned-by and starts-at are simply not the same axis.
NATURE_ENTRY: Dict[str, Dict[str, Any]] = {
    # Pure text spec → brand-new RTL. D1 reads `from: external` (a staged
    # prompt / input doc), so it is satisfiable from the prompt alone.
    "spec_generation": {
        # the deliverable is step 1's RTL (see DELIVERY_TARGETS);
        # this says how deep the proof must go before handing it over
        "default_evidence": "lint_validated",
        "route": "phase1_entry",
        "entry_step": "D1",
        "then": ["1"],
        "verify_steps": ["2", "4"],
        "admission_gates": [],
        "plugin_entry": {
            "name": "phase1_spec_to_rtl",
            "deterministic_first": ["phase1_one_shot_runner.py",
                                    "deterministic_rtl_dispatcher.py"],
            "ai_backup": ["spec-to-rtl"],
            "verify": ["rtl_hygiene_lint.py", "spec_conformance_check.py",
                       "phase2-rtl-verify"],
        }},
    # Given a partial interface/RTL → complete the design. Enters at D1 because
    # step 1 declares it reads ALL of D1's outputs; the supplied RTL is a SEED
    # for that pass, not a substitute for the spec of what to complete.
    "completion": {
        # the deliverable is step 1's RTL (see DELIVERY_TARGETS);
        # this says how deep the proof must go before handing it over
        "default_evidence": "lint_validated",
        "route": "plugin_loop",
        "entry_step": "D1",
        "then": ["1"],
        "verify_steps": ["2", "4"],
        "admission_gates": ["P0"],
        "plugin_entry": {
            "name": "completion_loop",
            "deterministic_first": ["modify_complete_synth.py"],
            "ai_backup": ["spec-to-rtl"],
            "verify": ["rtl_hygiene_lint.py", "spec_conformance_check.py",
                       "phase2-rtl-verify"],
        }},
    # Given RTL → change its behaviour per a spec delta. This is an RTL
    # modification, not an ECO: there is no released physical implementation
    # or change-order boundary in this task.
    # Verified by 2 (rewrite fidelity) / 4 (simulation) / 5 (formal), NOT by 13.
    "functional_modification": {
        # the deliverable is step 1's RTL (see DELIVERY_TARGETS);
        # this says how deep the proof must go before handing it over
        "default_evidence": "behaviour",
        "route": "plugin_loop",
        "entry_step": "D1",
        "then": ["1"],
        "verify_steps": ["2", "4", "5"],
        "admission_gates": ["P0"],
        "plugin_entry": {
            "name": "modify_loop",
            "deterministic_first": ["modify_complete_synth.py"],
            "ai_backup": ["rtl-repair"],
            "verify": ["equivalence-check", "phase2-rtl-verify",
                       "rtl_hygiene_lint.py"],
        }},
    # Reduce area / pass lint thresholds. Step 2 declares exactly ONE input —
    # `from: 1`, the RTL glob — so it is the only stage-1 step fully satisfiable
    # from existing RTL alone, which is exactly what an optimization supplies.
    # Step 9 follows because area is only measurable after synthesis.
    "optimization": {
        # the deliverable is step 1's RTL (see DELIVERY_TARGETS);
        # this says how deep the proof must go before handing it over
        "default_evidence": "area",
        "route": "plugin_loop",
        "entry_step": "2",
        "then": ["9"],
        "verify_steps": ["2", "4"],
        "admission_gates": ["P0"],
        "plugin_entry": {
            "name": "optimize_loop",
            "deterministic_first": ["rtl_hygiene_lint.py"],
            "ai_backup": ["rtl-review", "synth-doctor", "ppa-predict"],
            "verify": ["equivalence-check", "phase2-rtl-verify"],
        }},
    # Given buggy RTL → fix it. Entry IS step 4, per the owner's directive, but
    # step 4 reads two D1 artefacts for its stimulus. They are named here so the
    # requirement is visible before the run, not discovered as a refusal; when
    # they cannot be staged, `fallback_entry_step` says where to go and why.
    "debug": {
        # the deliverable is step 1's RTL (see DELIVERY_TARGETS);
        # this says how deep the proof must go before handing it over
        "default_evidence": "behaviour",
        "route": "plugin_loop",
        "entry_step": "4",
        "then": [],
        "verify_steps": ["4", "5"],
        "admission_gates": ["P0"],
        "entry_requires": [
            "phase2/stage1/rtl/*.sv OR phase2/stage1/rtl/*.v",
            "phase1/generated_docs/L10_TEST_CASES.json",
            "phase1/generated_docs/L12_BEHAVIORAL_SEQUENCES.json",
        ],
        "fallback_entry_step": "D1",
        "fallback_reason": ("step 4 reads L10_TEST_CASES.json and "
                            "L12_BEHAVIORAL_SEQUENCES.json, which only D1 "
                            "produces; without them staged there is no "
                            "declared stimulus source to simulate against"),
        "plugin_entry": {
            "name": "debug_loop",
            "deterministic_first": ["debug_first_pass.py"],
            "ai_backup": ["rtl-repair"],
            "verify": ["phase2-rtl-verify", "equivalence-check",
                       "formal-verify", "rtl_hygiene_lint.py"],
        }},
}

# Every id above must exist in the flow. A table naming a step the flow does
# not declare is worse than no table: it reads as executable and is not.
_FLOW_YAML = Path(__file__).resolve().parents[1] / "flow" / "phase1_phase2_phase3.yaml"


def flow_step_ids(path: Optional[Path] = None) -> List[str]:
    """The flow's STEP ids, in DECLARATION ORDER. The single definition.

    Two properties, each of which was wrong in an earlier draft and each of
    which a caller depends on:

    ORDERED, not a set. Deciding "does this run stop after it starts" needs an
    order, and a set has none — an ordering built from one is arbitrary, so the
    check silently means nothing.

    STEPS ONLY. The YAML declares `stages:` (8 entities) and `steps:`. A bare
    `- id:` scan over the file returns all 76, so this validator ACCEPTED
    `stage1` as an entry step, and `upstream_of` put the eight stages at the
    head of every upstream list.

    `run_entry_manifest` imports this rather than keeping its own copy; the two
    had already diverged (set-of-76-with-stages vs list-of-68-without) while
    both claiming to answer the same question.
    """
    p = Path(path) if path else _FLOW_YAML
    try:
        text = p.read_text(errors="replace")
    except OSError:
        return []
    m = re.search(r"^steps:\s*$", text, re.M)
    if not m:
        return []
    return re.findall(r"^\s*-\s*id:\s*([\w.\-]+)\s*$", text[m.end():], re.M)


def validate_entries(path: Optional[Path] = None) -> List[str]:
    """Problems with the routing tables; empty when they are sound.

    Every step id named anywhere in this module must exist in the flow. A table
    naming a step the flow does not declare is worse than no table: it reads as
    executable and is not.
    """
    ids = set(flow_step_ids(path))
    if not ids:
        return ["flow YAML unreadable — cannot validate entry steps"]
    bad: List[str] = []

    def _check(owner: str, field: str, sid: Any, required: bool = True) -> None:
        # Name the FIELD that is wrong. An earlier version reported every
        # missing value as "entry_step is unset" regardless of which field it
        # came from, which sends the reader to the wrong line.
        if sid is None:
            if required:
                bad.append(f"{owner}: {field} is unset")
            return
        if str(sid) not in ids:
            bad.append(f"{owner}: {field}={sid!r} is not a step in the flow")

    for nature, e in NATURE_ENTRY.items():
        _check(nature, "entry_step", e.get("entry_step"))
        _check(nature, "fallback_entry_step", e.get("fallback_entry_step"),
               required=False)
        for i, sid in enumerate(e.get("then") or []):
            _check(nature, f"then[{i}]", sid)
        for i, sid in enumerate(e.get("verify_steps") or []):
            _check(nature, f"verify_steps[{i}]", sid)
        for i, sid in enumerate(e.get("admission_gates") or []):
            _check(nature, f"admission_gates[{i}]", sid)
        ev = e.get("default_evidence")
        if ev not in EVIDENCE_EXIT:
            bad.append(f"{nature}: default_evidence={ev!r} is not an evidence "
                       f"class (have: {sorted(EVIDENCE_EXIT)})")
        # A loop LABEL is not a step id — the regression this module exists to stop.
        if str(e.get("entry_step", "")).endswith("_loop"):
            bad.append(f"{nature}: entry_step is a loop label, not a step id")

    for ev, d in EVIDENCE_EXIT.items():
        _check(f"evidence {ev}", "exit_step", d.get("exit_step"))
    for tgt, d in DELIVERY_TARGETS.items():
        _check(f"delivery {tgt}", "answer_step", d.get("answer_step"))
        _check(f"delivery {tgt}", "verify_through", d.get("verify_through"),
               required=False)
    # Every unpinned transform routes its NATURE_ENTRY lookup through this
    # constant, so the two drifting apart is a routing miss on every such task.
    if _UNPINNED_TRANSFORM_ENTRY not in NATURE_ENTRY:
        bad.append(f"_UNPINNED_TRANSFORM_ENTRY={_UNPINNED_TRANSFORM_ENTRY!r} "
                   f"is not a key of NATURE_ENTRY")
    return bad

# `nature` on an unpinned transform is a DISCLOSING label — it says "existing
# RTL, verb unread" — and is deliberately NOT a NATURE_ENTRY key. The key a
# consumer may look up is `entry_nature`, which every classify branch sets and
# which is ALWAYS a NATURE_ENTRY key; looking the label up instead yields an
# empty row, a None exit_step, and a full-GDS run for an RTL deliverable.
_UNPINNED_TRANSFORM_NATURE = "transform_existing_rtl"
_UNPINNED_TRANSFORM_ENTRY = "functional_modification"

_PROSE_HINTS = (
    # `bug` not `bugs?` was a one-character blind spot with a measured cost:
    # `\bbug\b` cannot match "bugs", because the word boundary after `bug`
    # requires a non-word character and `s` is one. Every prompt whose author
    # wrote the plural fell through to spec_generation — a debug task pushed
    # into Phase 1, which is the single failure this file's own docstring says
    # it exists to prevent. Measured over all 664 prompts of the four open
    # benchmarks, widening it to `bugs?` gains exactly 4 matches and every one
    # is a genuine debug task ("Fix any and all bugs in this code",
    # "Identify and fix these RTL Bugs", "Identify and correct the bugs",
    # "resolving the identified bugs"). Zero false positives on that
    # population, so the alternative is admitted on its own evidence.
    ("debug", re.compile(
        r"\b(bugs?|buggy|fix(es|ed)?\s+the\s+\w+|incorrect(ly)?|"
        r"does\s?n[o']t\s+work|failing|regression"
        # An explicit lint review that requests repair is a transform, not
        # an optimization or a review-only request. Keep the same-clause
        # action requirement, including an optional named artifact.
        r"|(?:perform|conduct)\s+(?:an?\s+)?[*]{0,2}lint(?:\s+code)?"
        r"\s+review[*]{0,2}(?:\s+on\s+[^,.;\n]+)?\s*,?\s*"
        r"(?:addressing|fixing|correcting|resolving|to\s+(?:fix|correct|resolve)))\b", re.I)),
    # Optimization verbs need an object. A request to make a circuit smaller
    # is distinct from a comparison saying an output equals the smaller operand.
    # Do not route the latter as an optimization task.
    ("optimization", re.compile(
        r"\b(optimi[sz]e"
        r"|(?:perform|conduct)\s+(?:an?\s+)?[*]{0,2}(?:area|power|timing|performance|latency|resource)\s+optimi[sz]ation"
        r"|reduce\s+(?:the\s+)?(area|cells?|wires?|power)"
        r"|fewer\s+(cells?|wires?)"
        r"|smaller\s+(area|footprint|design|netlist|module|implementation"
        r"|cell\s+count|gate\s+count|die)"
        r"|(mak(e|es|ing)|get|getting|render)\s+(the\s+|this\s+|its\s+|your\s+|a\s+)?"
        r"(area|footprint|design|netlist|module|implementation|circuit|logic)\s+smaller"
        r"|lint\s+clean)\b", re.I)),
    ("completion", re.compile(
        r"\b((?:complete|finish)\s+(?:the|this)\s+"
        r"(?:(?:following|given|provided|partial|partially\s+written|parameteri[sz]ed|incomplete|missing|"
        r"system\s*verilog|verilog|sv|[*]{0,2}`[A-Za-z_][A-Za-z0-9_$]*`[*]{0,2}|[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_$]+)\s+)*"
        r"(?:code|rtl|module|implementation|function|task|stub|todo|logic|design)"
        r"|fill\s+in(?:\s+the)?\s+(?:missing\s+)?"
        r"(?:code|rtl|module|implementation|function|task|stub|todo|logic)"
        r"|implement\s+the\s+missing\s+"
        r"(?:code|rtl|module|implementation|function|task|stub|todo|logic))\b",
        re.I)),
    ("functional_modification", re.compile(
        r"\b(modif(y|ies|ied)|change\s+the\s+behaviou?r|add\s+support\s+for|"
        r"extend\s+the)\b", re.I)),
)


# ── WHICH HINT IS ABOUT THE ACTION BEING REQUESTED? ─────────────────────────
# ISSUE #2037. `next((n for n, rx in _PROSE_HINTS if rx.search(text)), None)`
# takes the FIRST tuple that matches anywhere in the prompt, and `debug` is
# declared first. So this prompt —
#
#   Complete the given partial SystemVerilog code for the register interface.
#   When the stored key format is incorrect, the error output must be high.
#
# — routed to `debug`, on the word `incorrect`, which is not a description of
# the task at all: it is part of the SPECIFICATION OF THE DESIRED ERROR
# BEHAVIOUR. The stated action, in the leading imperative, is completion. Both
# hints matched; tuple order decided, and tuple order knows nothing about what
# is being asked.
#
# The fix is a precedence, not a new route and not a suppression:
#
#   2  the hint matches inside an IMPERATIVE clause — a sentence that opens with
#      a verb addressed to the implementer ("Complete the …", "Fix the …").
#      That is what the requester is asking for.
#   1  the hint matches in ordinary narration ("The module below has an
#      incorrect implementation of the counter.") — evidence, but weaker than a
#      stated action.
#   0  the hint matches ONLY inside a REQUIREMENT clause — a `when`/`if` clause,
#      or a `must`/`shall`/`should` sentence. Prose of that shape describes how
#      the finished circuit has to behave, never what the requester wants done.
#
# Ties fall back to `_PROSE_HINTS` declaration order, so a prompt with a single
# matching hint — the overwhelming majority — routes EXACTLY as before. No
# debug word is ignored: a genuine "Fix the incorrect counter" still scores 2 on
# `debug` and still routes to `debug`. Nothing here keys off a benchmark, a
# design identifier or a prompt hash.
_FENCED_CODE = re.compile(r"```.*?(?:```|\Z)", re.S)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;:])\s+|\n+")

#: Verbs a requester uses to name the action. Generic engineering-request
#: vocabulary — no design, vendor or benchmark term appears here.
_IMPERATIVE_VERBS = frozenset("""
complete finish fill implement write design create build add append
modify change update extend refactor rewrite replace remove delete
fix debug correct repair resolve address
optimi optimize optimise reduce shrink minimise minimize
generate produce develop provide give make insert
""".split())

#: A clause that states how the finished design must BEHAVE, not what to do.
_REQUIREMENT_SENTENCE = re.compile(
    r"\b(must|shall|should|has\s+to|have\s+to|is\s+required|are\s+required)\b",
    re.I)
_SUBORDINATE_OPENER = re.compile(
    r"^\W*(when|whenever|if|unless|while|once|after|before|during|in\s+case)\b",
    re.I)


def _prose_view(text: str) -> str:
    """`text` with fenced code blanked to spaces, so offsets stay aligned.

    Scoring looks at PROSE only; candidacy still searches the whole prompt, so
    no hint that fires today stops firing.
    """
    return _FENCED_CODE.sub(lambda m: " " * (m.end() - m.start()), text)


def _clause_spans(prose: str):
    """[(start, end, kind)] over `prose`; kind in {imperative, narration,
    requirement}. Sorted by start, non-overlapping.

    LINEAR, and it has to be. This file already documents one hang in the front
    door: a 1.25 MB prompt carrying 3000 module headers once cost 12.7 SECONDS
    because a lazy span regex backtracked quadratically. The first version of
    THIS function reintroduced the same class of bug from a different direction
    — it located each sentence with `prose.find(piece, pos)` and, worse, the
    scorer then scanned every clause for every hint match. Measured before the
    repair, on a 1.2 MB prompt of 50 000 short sentences: 5.6 ms on the previous
    router became 60 918 ms here — 61 seconds, an order of magnitude worse than
    the hang this file was already hardened against. Offsets now come straight
    from the separator matches, and the scorer binary-searches this list.
    """
    out = []
    pos = 0
    n = len(prose)
    for sep in _SENTENCE_SPLIT.finditer(prose):
        if sep.start() > pos:
            out.append(_classify_clause(prose, pos, sep.start()))
        pos = sep.end()
    if pos < n:
        out.append(_classify_clause(prose, pos, n))
    return [c for c in out if c is not None]


def _classify_clause(prose: str, start: int, end: int):
    """One (start, end, kind) triple, or None for whitespace."""
    piece = prose[start:end]
    stripped = piece.strip()
    if not stripped:
        return None
    if _REQUIREMENT_SENTENCE.search(stripped) or \
            _SUBORDINATE_OPENER.match(stripped):
        kind = "requirement"
    else:
        first = re.match(r"\W*([A-Za-z]+)", stripped)
        word = first.group(1).lower() if first else ""
        kind = "imperative" if (
            word in _IMPERATIVE_VERBS
            or any(word.startswith(v) for v in ("optimi", "modif"))
        ) else "narration"
    return (start, end, kind)


_CLAUSE_WEIGHT = {"imperative": 2, "narration": 1, "requirement": 0}
_MAX_CLAUSE_WEIGHT = max(_CLAUSE_WEIGHT.values())


def _hint_action_scores(text: str):
    """{hint_name: best clause weight} for every hint that matches `text`.

    A hint that matches only inside fenced code (and so has no prose span at
    all) keeps weight 0 — it is still a candidate, just the weakest kind of
    evidence, exactly as a requirement clause is.

    The clause lookup is a BINARY SEARCH, not a scan, and the match loop stops
    at the first imperative hit. Scanning every clause for every match is what
    turned a 1.2 MB prompt into a 61-second hang (see `_clause_spans`).
    """
    prose = _prose_view(text)
    clauses = _clause_spans(prose)
    starts = [c[0] for c in clauses]
    scores = {}
    for name, rx in _PROSE_HINTS:
        if not rx.search(text):
            continue
        best = 0
        for m in rx.finditer(prose):
            i = bisect.bisect_right(starts, m.start()) - 1
            if i >= 0:
                start, end, kind = clauses[i]
                if m.start() < end:
                    w = _CLAUSE_WEIGHT[kind]
                    if w > best:
                        best = w
                        if best == _MAX_CLAUSE_WEIGHT:
                            break  # cannot be beaten; stop scanning
        scores[name] = best
    return scores


def resolve_prose_hint(text: str):
    """Return (hint_name | None, ambiguous: bool).

    `ambiguous` is True when two DIFFERENT categories are both stated as the
    action with equal force. The router raises `needs_ai_parse` for that case
    rather than emitting a confident hint it cannot justify.
    """
    scores = _hint_action_scores(text)
    if not scores:
        return None, False
    order = {name: i for i, (name, _rx) in enumerate(_PROSE_HINTS)}
    best = max(scores.values())
    winners = sorted((n for n, s in scores.items() if s == best),
                     key=lambda n: order[n])
    ambiguous = best >= 2 and len(winners) > 1
    return winners[0], ambiguous


# ── DOES THE PROMPT ITSELF CARRY THE RTL? ───────────────────────────────────
# `has_context` answers "did the caller hand me a FILE PATH". That is a question
# about the CALL, not about the TASK. Someone who pastes their module into the
# prompt has supplied the RTL just as surely as one who passes `--rtl`, and the
# four transform natures need the RTL, not the path. So the router had a
# structural fact in hand — the prompt text — and never looked at it.
#
# Measured 2026-08-27 over all 664 prompts of the four open benchmarks
# (VerilogEval-Human 156 + VerilogEval-v2 156 + RTLLM 50 + CVDP-open 302),
# classified with has_context=False, which is what a bare prompt gives:
#
#   * 94 of the 664 embed a complete `module … endmodule`. 86 of those are
#     CVDP — the very dataset whose 224 mis-entered records this file was
#     written for — so this is that dataset's DOMINANT shape, not an oddity.
#   * 153 verdicts carried the warning "prose reads as X but no existing RTL
#     was supplied". On 85 of those 153 the RTL is IN THE PROMPT. The warning
#     was therefore false more often than it was true (85 of 153, 55.6%).
#   * That warning is not inert: it is what makes a run abandon the hinted
#     entry for a degraded fallback, so 85 false statements become 85 wrong
#     routes the moment anything acts on them.
#
# The test is STRUCTURAL and language-level — a module header through its
# `endmodule` — never vendor-, SKU- or design-specific. The interface stub the
# open benchmarks append (`module TopModule ( … );`, no body) has no
# `endmodule`, so a bare specification is correctly NOT read as an
# implementation.
# TWO LINEAR SEARCHES, NOT ONE SPANNING MATCH. The obvious form of this test is
# a single regex spanning header→`endmodule`, and it backtracks quadratically:
# for every `module` in the text the lazy span rescans to the end looking for an
# `endmodule` that is not there. Measured on the finished detector before this
# was split — 664 real prompts cost 15 ms in total (23 us each), but one 1.25 MB
# input carrying 3000 module headers and no `endmodule` cost 12.7 SECONDS. The
# router takes a prompt string from whoever is calling, so a pathological input
# is a hang in the front door, not a benchmark curiosity.
#
# Asking the two questions separately is equivalent and linear. `endmodule` after
# the FIRST header is the same predicate as `endmodule` after ANY header: every
# position after a later header is also after the first one. The header scan is
# bounded so it cannot degenerate either — a port list running 4000 characters
# without a `;` is not a module header.
_MODULE_HEAD = re.compile(r"^[ \t]*module\b[^;]{0,4000};", re.M)
_ENDMODULE = re.compile(r"^[ \t]*endmodule\b", re.M)
_PARTIAL_BODY_SYNTAX = re.compile(
    r"(?:"
    r"\b(?:wire|reg|logic|bit|integer|time|genvar)\b"
    r"(?:\s+(?:signed|unsigned)\b)?(?:\s*\[[^\]\n;]+\])*\s+"
    r"(?:\\\S+|[A-Za-z_]\w*)(?:\s*\[[^\]\n;]+\])*"
    # An initializer may itself contain commas (concatenation, function call,
    # streaming expression).  The semicolon, not a comma, terminates the
    # declaration.  Requiring that semicolon is what keeps prose such as
    # ``logic should, where possible, be combinational.`` out.
    r"(?:\s*=\s*[^;\n]+)?"
    r"(?:\s*,\s*(?:\\\S+|[A-Za-z_]\w*)"
    r"(?:\s*\[[^\]\n;]+\])*(?:\s*=\s*[^;\n]+)?)*\s*;"
    r"|\b(?:localparam|parameter)\b[^;\n]{1,500};"
    r"|\bassign\s+(?:\{[^;{}\n]+\}|(?:\\\S+|[A-Za-z_]\w*)"
    r"(?:\s*\[[^\]\n;]+\])?)\s*=(?!=)"
    r"|\balways(?:_ff|_comb|_latch)?\b\s*"
    r"(?:@\s*(?:\*|\([^)]{0,1000}\))\s*)?"
    r"(?:begin\b|if\s*\(|for\s*\(|while\s*\(|case(?:x|z)?\s*\(|"
    r"(?:\\\S+|[A-Za-z_]\w*)(?:\s*\[[^\]\n;]+\])?\s*(?:<=|=(?!=)))"
    r"|\b(?:function|task)\b[^;\n]{1,500};"
    r")", re.M)


def prompt_embeds_rtl(prompt: str) -> bool:
    """True when the prompt text itself carries a complete HDL module body.

    EMBEDDED RTL IS A PRECONDITION, NOT A NATURE, and reading it as a nature is
    the mistake this function is deliberately too weak to make. It establishes
    that the artefact a transform would operate on is PRESENT; it says nothing
    about whether a transform is what was asked for. The measured
    counter-example is in the same corpus: a prompt that quotes a complete
    working module and then asks for a NEW sub-module to be written from a
    description ("factor this into a hierarchical design … create the submodule
    … you do not have to provide the revised module"). Eight of the 94
    embedding prompts carry no transform verb at all, and for every one of them
    the quoted RTL is reference material for a generation task.

    So this promotes a HINTED transform out of a warning that is false for it.
    It never turns an unhinted request into a transform.

    COMMENTS ARE NOT RTL. The question is whether the prompt CARRIES a module
    body, and a prompt that quotes one inside `/* ... */` to say "the old
    interface was this, do not reuse it" carries a description of RTL, not
    RTL -- `^[ \t]*module\b` matches a line inside the block just the same.
    Read the same way the flow reads every other HDL text: comments removed
    first. MEASURED over the 458 real prompts on this machine (302 CVDP, 156
    VerilogEval-Human) the verdict is unchanged for every one -- 86 and 4
    embed, before and after -- so this closes the class without narrowing what
    is still found.
    """
    clean = _dms.strip_comments(prompt or "")
    head = _MODULE_HEAD.search(clean)
    return head is not None and _ENDMODULE.search(clean, head.end()) is not None


def prompt_embeds_partial_rtl(prompt: str) -> bool:
    """True for a module header followed by actual HDL body structure.

    This is intentionally weaker than ``prompt_embeds_rtl`` only in the one
    dimension a code-completion artefact needs: it may not have an ``endmodule``
    yet.  A bare interface stub does not qualify.  The caller uses this signal
    only after an explicit completion verb, so a quoted partial module never
    invents a transform nature on its own.

    When the module is in a Markdown code fence, body recognition is bounded at
    that fence.  Otherwise it is bounded at the next module header.  Comments
    are stripped before either test and all searches remain linear.
    """
    text = prompt or ""
    clean = _dms.strip_comments(text)
    heads = list(_MODULE_HEAD.finditer(clean))
    if not heads:
        return False

    # Pre-index fences once. Re-counting the prefix for every module header is
    # quadratic on a hostile prompt with thousands of headers.
    fences = [m.start() for m in re.finditer(r"```", clean)]
    for index, head in enumerate(heads):
        body_end = heads[index + 1].start() if index + 1 < len(heads) else len(clean)
        preceding_fences = bisect_right(fences, head.start())
        if preceding_fences % 2 and preceding_fences < len(fences):
            body_end = min(body_end, fences[preceding_fences])
        if _PARTIAL_BODY_SYNTAX.search(clean, head.end(), body_end) is not None:
            return True
    return False


def classify_task_nature(prompt: str,
                         has_context: bool,
                         nature: Optional[str] = None) -> Dict[str, Any]:
    """Return {nature, entry_nature, route, plugin_entry, source, needs_ai_parse}.

    `entry_nature` — the NATURE_ENTRY key this verdict routes through, on EVERY
    branch. `nature` may instead be the disclosing unpinned-transform label,
    which is not a key; a consumer that indexes NATURE_ENTRY must use
    `entry_nature`, so the lookup cannot miss.

    `nature` — when the requester explicitly declared the nature (for example,
    "debug this"), pass it and the routing is deterministic. Benchmark metadata
    is not an explicit requester declaration and must not be passed here.

    Otherwise the structural signal decides:
      * existing RTL          ⇒ a transform on existing RTL;
      * no RTL anywhere       ⇒ a spec asking for new RTL ⇒ Phase 1.
    Prose hints refine WHICH transform, but never promote a context-bearing
    task to spec_generation — that is the mistake that pushes a debug task
    through Phase 1.

    `needs_ai_parse` — WHAT IT MUST MEAN, AND WHAT IT USED TO MEAN. It reads
    as a measurement of this verdict's reliability, and a caller acting on it
    is deciding whether to spend an AI confirmation pass. It was neither.
    Measured 2026-08-27 it was True on 664 of 664 real prompts across all four
    open benchmarks — a field that never varies over its entire input domain
    carries no information, and a consumer for it would not have made it a
    signal, it would have sent every design down the AI path.

    The mechanism was not a badly-tuned threshold, it was that the flag was
    never a condition at all. Every branch that CLASSIFIES returned True and
    the only branch returning False was the one where the caller passed
    `nature` — so the field restated its own argument (`nature is None`)
    while presenting itself as a verdict about the prompt.

    It is now a real condition, and it varies because it reports what was
    actually observed. False when the router holds a POSITIVE signal for both
    halves of the question — the RTL is present (a path, or embedded in the
    prompt) AND the prose names which transform. True whenever the verdict
    still rests on something not being there: no transform verb was found
    (and the hint set has finite recall — the one blind reading disagreement
    measured over VerilogEval-Human was exactly a debug task whose verb the
    regex missed), or the RTL the named transform needs is genuinely absent.
    """
    if nature and nature in NATURE_ENTRY:
        t = NATURE_ENTRY[nature]
        return {"nature": nature, "entry_nature": nature, "route": t["route"],
                "plugin_entry": t["plugin_entry"],
                "source": "declared", "needs_ai_parse": False}

    text = prompt or ""
    hinted, hint_ambiguous = resolve_prose_hint(text)
    embedded = prompt_embeds_rtl(text)
    if hinted == "completion" and not embedded:
        embedded = prompt_embeds_partial_rtl(text)

    if has_context:
        n = hinted or _UNPINNED_TRANSFORM_NATURE
        entry_nature = hinted or _UNPINNED_TRANSFORM_ENTRY
        t = NATURE_ENTRY[entry_nature]
        return {"nature": n, "entry_nature": entry_nature, "route": t["route"],
                "plugin_entry": t["plugin_entry"],
                "source": "context_prose_hint" if hinted else "context_heuristic",
                "needs_ai_parse": (not hinted) or hint_ambiguous}

    # No context supplied as a PATH. Only a hint that INHERENTLY needs existing
    # RTL would be wrong here — but "no path" is not "no RTL", so before saying
    # the RTL is missing, look for it where the task actually put it.
    if hinted in ("debug", "optimization", "completion"):
        t = NATURE_ENTRY[hinted]
        if embedded:
            # The RTL is in the prompt. The warning below would be FALSE here,
            # and a false warning is worse than a silent one once anything acts
            # on it: it is what diverts a run off the hinted entry onto a
            # degraded fallback. Measured, this branch is 85 of the 664.
            return {"nature": hinted, "entry_nature": hinted,
                    "route": t["route"],
                    "plugin_entry": t["plugin_entry"],
                    "source": "embedded_rtl_prose_hint",
                    "needs_ai_parse": hint_ambiguous}
        if hinted == "completion":
            # Completion is a transform of an existing artefact.  A prose
            # occurrence without a supplied path or embedded module cannot
            # establish that precondition.  Treat it as from-scratch
            # generation and leave the AI-confirmation flag raised instead of
            # routing an absent file into the completion loop.  This also
            # prevents runtime phrases such as "complete the concatenation"
            # and requests for "the complete code" from becoming code-
            # completion tasks.
            generated = NATURE_ENTRY["spec_generation"]
            return {
                "nature": "spec_generation",
                "entry_nature": "spec_generation",
                "route": "phase1_entry",
                "plugin_entry": generated["plugin_entry"],
                "source": "completion_hint_without_artifact",
                "needs_ai_parse": True,
            }
        return {"nature": hinted, "entry_nature": hinted, "route": t["route"],
                "plugin_entry": t["plugin_entry"],
                "source": "prose_hint_without_context",
                "needs_ai_parse": True,
                "warning": f"prose reads as {hinted!r} but no existing RTL was "
                           f"supplied — that entry needs the RTL to transform"}

    t = NATURE_ENTRY["spec_generation"]
    return {"nature": "spec_generation", "entry_nature": "spec_generation",
            "route": "phase1_entry",
            "plugin_entry": t["plugin_entry"],
            "source": "no_context_heuristic", "needs_ai_parse": True}


def route_task(prompt: str = "",
               rtl_paths: Optional[List[str]] = None,
               nature: Optional[str] = None) -> Dict[str, Any]:
    """Route ONE general IC-design task (not a benchmark record)."""
    return classify_task_nature(prompt, bool(rtl_paths), nature)


def semantic_routing_payload(prompt: str, *, context: Optional[Dict[str, Any]] = None,
                             requested_evidence: Optional[str] = None,
                             delivery_target: Optional[str] = None) -> Dict[str, Any]:
    """Return the identity-free payload a semantic route reviewer may read."""
    from route_decision import build_semantic_payload  # noqa: PLC0415
    return build_semantic_payload(
        prompt, context=context, requested_evidence=requested_evidence,
        delivery_target=delivery_target)


def lint_error_obligations(value, prompt: Optional[str] = None) -> List[dict]:
    """Normalize source-reviewed Verilator warning categories, not command text."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("lint_error_obligations must be a list")
    rows = []
    names = set()
    for row in value:
        if not isinstance(row, dict) or set(row) != {"category", "excerpt"}:
            raise ValueError("each lint obligation requires category and source excerpt")
        category, excerpt = row["category"], row["excerpt"]
        if (not isinstance(category, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", category)
                or category == "ALL" or category in names or not isinstance(excerpt, str)
                or len(excerpt.strip().encode()) < 8 or (prompt is not None and excerpt not in prompt)):
            raise ValueError("invalid native lint category or original source excerpt")
        names.add(category)
        rows.append({"category": category, "excerpt": excerpt})
    return rows


def route_decision_receipt(prompt: str, *, nature: str,
                           requested_evidence: Optional[str] = None,
                           delivery_target: str = "rtl",
                           source_sha256: Optional[str] = None,
                           context: Optional[Dict[str, Any]] = None,
                           explicit_user_evidence: Any = None,
                           lint_obligations=None) -> Dict[str, Any]:
    """Derive a typed route receipt from semantic facts, never AI step ids."""
    from route_decision import make_route_receipt  # noqa: PLC0415
    payload = semantic_routing_payload(
        prompt, context=context, requested_evidence=requested_evidence,
        delivery_target=delivery_target)
    evidence = requested_evidence or NATURE_ENTRY[nature]["default_evidence"]
    return make_route_receipt(
        nature=nature, requested_evidence=evidence,
        delivery_target=delivery_target,
        semantic_payload_sha256=payload["semantic_payload_sha256"],
        source_sha256=source_sha256 or payload["prompt_sha256"],
        nature_table=NATURE_ENTRY, evidence_table=EVIDENCE_EXIT,
        delivery_table=DELIVERY_TARGETS,
        explicit_user_evidence=explicit_user_evidence,
        lint_obligations=lint_error_obligations(lint_obligations, prompt))


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Which normal plugin entry does this IC task come in at?")
    ap.add_argument("--prompt", default=None, help="the task prompt text")
    ap.add_argument("--prompt-file", default=None, help="file holding it")
    ap.add_argument("--rtl", action="append", default=[],
                    help="existing RTL the task operates on (repeatable)")
    ap.add_argument("--nature", default=None, choices=sorted(NATURE_ENTRY),
                    help="declare the nature when you already know it")
    ap.add_argument("--list-entries", action="store_true",
                    help="print the nature→entry table and exit")
    ap.add_argument("--json", default=None, help="write the verdict here")
    a = ap.parse_args(argv)

    if a.list_entries:
        print(json.dumps(NATURE_ENTRY, indent=2))
        return 0

    text = a.prompt or ""
    if a.prompt_file:
        text = Path(a.prompt_file).read_text(errors="replace")
    if not text and not a.rtl and not a.nature:
        print("ERROR: give --prompt/--prompt-file, --rtl, or --nature",
              file=sys.stderr)
        return 2

    v = route_task(text, a.rtl, a.nature)
    out = json.dumps(v, indent=2, ensure_ascii=False)
    print(out)
    if a.json:
        # THE WRITE WAS DEDENTED OUT OF ITS OWN `if`. The import stayed inside
        # it, so every invocation WITHOUT `--json` — the documented default,
        # and the only form `--list-entries` aside that a person types — died
        # on `UnboundLocalError: local variable '_atomic' referenced before
        # assignment` after printing the verdict it had already computed.
        # Present since the file's first commit (fe27b28b7, v1.11.90), so the
        # CLI has never worked; the module's importers never noticed because
        # they call `route_task`, not `main`.
        import _atomic_artefact as _atomic  # noqa: PLC0415
        _atomic.write_text(Path(a.json), out + "\n")
    return 0



def flow109_product_window(manifest: dict, entry: str, exit_step: str,
                           delivery_route: str) -> tuple[str, str]:
    """Translate an already-selected native window through current owners.

    Features are explicit caller inputs, never guessed from a dataset or task
    name. This changes addresses only; resolve_execution_window still refuses
    unsupported crossings and unimplemented producers.
    """
    import flow109
    plan = flow109.resolve_plan(manifest.get("features"), manifest.get("step_profiles"))
    expected = "ic" if plan["features"]["ic"] else "ip"
    if delivery_route != expected:
        raise ValueError("FLOW109_ROUTE_CONFLICT: manifest and declared delivery differ")
    rows = plan["rows"]
    ids = {row["id"] for row in rows}
    entry, exit_step = str(entry or "D1"), str(exit_step)
    def identity(step):
        if step in ids:
            return step
        matches = [row["id"] for row in rows
                   if (row["profile"].get("dispatch") or {}).get("native_step_id") == step]
        if len(matches) != 1:
            raise ValueError("FLOW109_WINDOW_UNMAPPED: no unique producer for requested step")
        return matches[0]
    first, last = identity(entry), identity(exit_step)
    flow109.resolve_execution_window(plan, first, last)
    return first, last


if __name__ == "__main__":
    raise SystemExit(main())
