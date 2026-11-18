#!/usr/bin/env python3
"""Compose supported circuits from explicit source contracts."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

PROGRAMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PROGRAMS_DIR))

from _prose_polarity import LINE_END_BREAKS, is_denied, sentence_scope  # noqa: E402
from _design_module_set import strip_comments  # noqa: E402 - vibe-ic#731


# ======================================================================== helpers
def module_name_of(desc_text: str) -> Optional[str]:
    m = re.search(r"Module\s*name\s*[:：]\s*\n?\s*([A-Za-z_]\w*)", desc_text, re.I)
    return m.group(1) if m else None



def stated_clock_edge(text: str, clock: str) -> Optional[str]:
    """Read the active edge of this clock without borrowing a reset edge."""
    events = re.findall(r"\b(posedge|negedge)\s+" + re.escape(clock) + r"\b", text, re.I)
    for pattern in (
        r"\b(rising|falling|positive|negative)[ -]+clock[ -]+edge\b",
        r"\b(rising|falling|positive|negative)[ -]+edge\s+of\s+(?:the\s+)?(?:clock|" + re.escape(clock) + r")\b",
        r"\b" + re.escape(clock) + r"\s*:\s*(rising|falling|positive|negative)[ -]+edge(?:[ -]+triggered)?\s+clock\b",
    ):
        events.extend(re.findall(pattern, text, re.I))
    edges = {"posedge" if e.lower() in {"posedge", "rising", "positive"} else "negedge" for e in events}
    return next(iter(edges)) if len(edges) == 1 else None


def _module_name_candidates(desc_text: str) -> List[str]:
    """Return every explicit Module name declaration in source order."""
    return re.findall(
        r"Module\s*name\s*[:：]\s*\n?\s*([A-Za-z_]\w*)",
        desc_text or "", re.I)


def _low(text: str) -> str:
    return text.lower()


def _has_all(text: str, *subs: str) -> bool:
    low = text.lower()
    return all(s.lower() in low for s in subs)


def _has_any(text: str, *subs: str) -> bool:
    low = text.lower()
    return any(s.lower() in low for s in subs)


_UNSIGNED_DIVISION_SHAPE = "unsigned_iterative_restoring_divider"
_UNSIGNED_DIVISION_ROLE_WORDS = {
    "dividend": ("dividend", "numerator"),
    "divisor": ("divisor", "denominator"),
    "quotient": ("quotient", "quot"),
    "remainder": ("remainder", "residue", "rem"),
}


def _source_port_records(desc_text: str) -> List[Dict[str, str]]:
    """Return source-declared input/output port records with their exact lines."""
    records: List[Dict[str, str]] = []
    direction: Optional[str] = None
    for raw in (desc_text or "").splitlines():
        stripped = raw.strip()
        low = stripped.lower()
        if re.match(r"^inputs?\s*(ports?|signals?)?\s*[:：]?\s*$", low):
            direction = "in"
            continue
        if re.match(r"^outputs?\s*(ports?|signals?)?\s*[:：]?\s*$", low):
            direction = "out"
            continue
        if re.match(r"^[A-Za-z][A-Za-z /]*[:：]\s*$", stripped):
            direction = None
            continue
        if not direction:
            continue
        m = re.match(r"^([A-Za-z_]\w*)\s*(\[[^\]]*\])?\s*[:：]\s*(.*)$",
                     stripped)
        if not m:
            continue
        records.append({"name": m.group(1), "vector": m.group(2) or "",
                        "text": m.group(3), "line": stripped,
                        "direction": direction})
    return records


def _unique_role_record(records: List[Dict[str, str]], role: str,
                        directions: Optional[set] = None) -> Optional[Dict[str, str]]:
    words = _UNSIGNED_DIVISION_ROLE_WORDS[role]
    matches = [r for r in records
               if (directions is None or r["direction"] in directions)
               and any(re.search(r"\b" + re.escape(word) + r"\b",
                                 (r["name"] + " " + r["text"]).lower())
                       for word in words)]
    return matches[0] if len(matches) == 1 else None


def _width_from_parameter(desc_text: str) -> Optional[int]:
    normalized = " ".join((desc_text or "").split())
    patterns = (
        r"(?i:\bparameter)\s+WIDTH\s+has\s+(?:a\s+)?default\s+(?:value\s+)?of\s+(\d+)\b",
        r"(?i:\bparameter)\s+WIDTH\s*(?:=|:)\s*(\d+)\b",
        r"\bWIDTH\s+(?i:defaults?|default(?:s)?\s+to)\s+(\d+)\b",
    )
    values = {int(m.group(1)) for p in patterns
              for m in re.finditer(p, normalized)}
    return next(iter(values)) if len(values) == 1 and next(iter(values)) > 0 else None


def _width_expression_matches(vector: str, width: int) -> bool:
    expr = re.sub(r"\s+", "", vector.strip("[]"))
    return expr in {"WIDTH-1:0", f"{width - 1}:0"}


def _contains_any(text: str, patterns: Tuple[str, ...]) -> bool:
    return any(re.search(pattern, text, re.I) for pattern in patterns)


class _DivisionProposition(NamedTuple):
    """A bounded source proposition, including its enclosing document frame."""
    text: str
    owner: str
    frame: str
    structural: bool
    port_role: Optional[str]


# Frame classification and operand recognition share this bounded grammar.
# Unknown target operand modalities cannot establish the restricted contract.
_DIVISION_MODAL_BE = (r"(?:may|might|could|can|cannot)\s+"
                      r"(?:(?:not|never)\s+)?"
                      r"(?:(?:possibly|sometimes|occasionally|well)\s+){0,2}be")
_DIVISION_ELIDED_START = (r"(?:(?:also|then|later|still|nevertheless)\s+){0,2}"
                          r"(?:is|are|was|were|has|have|had|does|do|did|not|no|"
                          r"waived|removed|obsolete|optional|retracted|cancelled|"
                          r"canceled|inapplicable|deprecated|superseded|belongs)\b")


def _division_frame(text: str) -> Tuple[str, str]:
    """Classify attribution and assertion framing, independently of polarity.

    This is a small grammar for the supported contract language, not general
    natural-language inference. Unrecognised positive qualifiers are refused
    by _division_target_assertion rather than added to a word blacklist.
    """
    owner = "external" if re.search(
        r"\b(?:reference|comparison|another|other)\s+"
        r"(?:model|implementation|design|unit|manual|divisor|denominator)\b|"
        r"\b(?:obsolete|old)\s+reference\b", text) else "target"
    if re.search(r"[?？]", text):
        return owner, "question"
    if re.search(r"\b(?:examples?|sample|hypothetical|hypothesis|consider|such\s+as)\b|"
                 r"\be\.g\.", text):
        return owner, "illustration"
    if re.search(r"\b(?:if|when|provided|assuming|suppose|unless|whether|in\s+case|"
                 r"as\s+long\s+as)\b|"
                 r"\bonly\s+(?:describes?|in)\b|"
                 r"\b(?:in|on)\s+(?:\w+\s+){0,3}(?:mode|channel)\b", text):
        return owner, "conditional"
    # A modal allowance remains a target assertion even when its possibility
    # is emphasized. Other qualified facts still cannot authorize a contract.
    qualification = re.sub(r"\b" + _DIVISION_MODAL_BE + r"\b", "can be", text)
    if re.search(r"\b(?:probably|presumably|possibly|likely|uncertain|unknown|"
                 r"previously|formerly|historically)\b|"
                 r"\b(?:previous|prior|old)\s+(?:rule|requirement)\b", qualification):
        return owner, "qualified"
    return owner, "assertion"


def _division_clauses(sentence: str) -> List[str]:
    """A requirement complement owns its coordinated operand predicates."""
    if re.match(r"^(?:(?:the|this|that)\s+)?(?:requirements?|guarantees?|"
                r"constraints?|statements?|rules?|property|properties)\s+that\b", sentence):
        return [sentence]
    return re.split(r"(?:;\s*|,\s*(?:and|but|yet|however)\s+)"
                    r"(?!\s*" + _DIVISION_ELIDED_START + r")", sentence)


def _division_propositions(desc_text: str,
                           records: List[Dict[str, str]]) -> List[_DivisionProposition]:
    """Keep list/section frames while separating propositions and quotations.

    Newlines are soft wraps unless they introduce a heading, list item or
    structural port record. The shared sentence_scope still owns punctuation.
    A colon heading governs its list; a Markdown heading governs its section
    until the next heading at that level. Quotes remain explicit excluded
    propositions, so positive and contradictory evidence share one scope.
    """
    text = (desc_text or "").lower().replace("\r\n", "\n").replace("\u2011", "-")
    quote_re = re.compile(
        r'```[\s\S]*?(?:```|\Z)|~~~[\s\S]*?(?:~~~|\Z)|'
        r'"[^"]*(?:"|\Z)|“[^”]*(?:”|\Z)|«[^»]*(?:»|\Z)|‘[^’]*(?:’|\Z)|'
        r"(?<!\w)'[^'\n]*'(?!\w)|`[^`\n]*(?:`|\Z)")
    quotes = list(quote_re.finditer(text))
    clean = quote_re.sub(lambda m: "".join("\n" if c == "\n" else " "
                                          for c in m.group()), text)
    propositions: List[_DivisionProposition] = []
    # Frames are inherited, not reconstructed from the sentence containing a
    # value. This is what prevents a list marker from erasing an Examples title.
    sections: List[Tuple[int, Tuple[str, str]]] = []
    colon_frames: List[Tuple[int, Tuple[str, str]]] = []
    bullet_frames: List[Tuple[int, Tuple[str, str]]] = []
    pending: List[str] = []
    pending_frame = ("target", "assertion")
    pending_structural = False
    pending_role: Optional[str] = None

    def flush() -> None:
        if not pending:
            return
        block = "\n".join(pending)
        scope = re.sub(r"\be\.g\.", "e_g_", block)
        scope = re.sub(r"\b\d+\.(?=\d)", lambda m: m.group().replace(".", "_"), scope)
        spans = set()
        for token in re.finditer(r"\w+|>=|≥|>", scope):
            spans.add(sentence_scope(scope, token.start(), token.end(),
                                     before=len(scope), after=len(scope),
                                     extra_breaks=LINE_END_BREAKS +
                                     ("。", "！", "？")))
        for lo, hi in sorted(spans):
            sentence = block[lo:hi].strip().rstrip(".!。！")
            question = scope[hi:hi + 1] in {"?", "？"}
            # Split independent clauses, retaining the enclosing sentence's
            # conditional framing. An unrelated output denial is its own
            # proposition and cannot retract an operand declaration.
            _, frame = _division_frame(sentence)
            if pending_frame[1] != "assertion":
                frame = pending_frame[1]
            if question:
                frame = "question"
            # Keep coordinated predicates with an elided subject together;
            # the withdrawal resolver supplies their common referent.
            clauses = _division_clauses(sentence)
            for clause in clauses:
                clause = clause.strip().removeprefix("and ")
                if not clause:
                    continue
                clause_owner, clause_frame = _division_frame(clause)
                # Attribution belongs to the proposition, not its neighbours.
                # Conditional/question/illustrative framing governs the sentence.
                propositions.append(_DivisionProposition(
                    clause, pending_frame[0] if pending_frame[0] != "target" else clause_owner,
                    frame if frame in {"conditional", "question", "illustration"}
                    else (pending_frame[1] if pending_frame[1] != "assertion" else clause_frame),
                    pending_structural, pending_role))
        pending.clear()

    for raw, line in zip(text.splitlines(), clean.splitlines()):
        stripped = line.strip()
        markdown = re.match(r"\s*(#{1,6})\s+(.+)", stripped)
        if markdown:
            flush()
            level = len(markdown.group(1))
            while sections and sections[-1][0] >= level:
                sections.pop()
            sections.append((level, _division_frame(markdown.group(2))))
            colon_frames.clear()
            bullet_frames.clear()
            continue
        bullet = re.match(r"\s*(?:[-*+]\s+|\d+[.)]\s+)(.*)", line)
        if not stripped:
            flush()
            continue
        indent = len(line.expandtabs()) - len(line.expandtabs().lstrip())
        while bullet_frames and bullet_frames[-1][0] >= indent:
            bullet_frames.pop()
        if stripped.endswith((":", "：", "?", "？")) and not bullet:
            flush()
            while colon_frames and colon_frames[-1][0] >= indent:
                colon_frames.pop()
            colon_frames.append((indent, _division_frame(stripped)))
            continue
        # An unindented bullet belongs to its colon heading. A sibling colon
        # heading or a prose paragraph closes that frame; a deeper heading
        # inherits it. Blanks and masked quotations never change ancestry.
        while colon_frames and colon_frames[-1][0] > indent:
            colon_frames.pop()
        structural = bool(re.match(r"(?: {4}|\t|\s*>)", raw)) and not bullet
        port = next((r for r in records if raw.strip() == r["line"].lower()), None)
        structural = structural or port is not None
        port_role = None
        if port is not None:
            for role in ("divisor", "dividend"):
                if any(re.search(r"\b" + word + r"\b", port["text"].lower())
                       for word in _UNSIGNED_DIVISION_ROLE_WORDS[role]):
                    port_role = role
                    break
        if not bullet and not line[:1].isspace():
            colon_frames.clear()
        frames = [frame for _, frame in sections]
        frames.extend(frame for _, frame in bullet_frames)
        frames.extend(frame for _, frame in colon_frames)
        enclosing = ("external" if any(owner != "target" for owner, _ in frames) else "target",
                     next((frame for _, frame in frames if frame != "assertion"), "assertion"))
        if (bullet or structural or pending_structural or enclosing != pending_frame):
            flush()
        pending_frame, pending_structural, pending_role = enclosing, structural, port_role
        pending.append(bullet.group(1) if bullet else stripped)
        if bullet or structural:
            flush()
        if bullet:
            # Blank lines do not close a list. Only a sibling, a dedent or a
            # new section closes an ancestor's attribution and framing.
            bullet_frames.append((indent, _division_frame(bullet.group(1))))
    flush()
    # Quotation content is represented for the same evidence filter as every
    # other proposition. It cannot authorize or contradict the target contract.
    for quote in quotes:
        content = quote.group().strip('"“”«»‘’\'`~').strip()
        propositions.append(_DivisionProposition(content, "external", "quotation", False, None))
    return propositions


def _division_target_evidence(proposition: _DivisionProposition) -> bool:
    """Apply identical owner and framing scope to positive and negative facts."""
    return (proposition.owner == "target" and proposition.frame == "assertion"
            and (not proposition.structural or proposition.port_role is not None))


def _division_target_assertion(proposition: _DivisionProposition,
                               match: re.Match, denied: Callable[[str], bool]) -> bool:
    if not _division_target_evidence(proposition) or proposition.structural:
        return False
    prefix, suffix = proposition.text[:match.start()].strip(), proposition.text[match.end():].strip()
    # Accept only an operand-subject assertion and supported target qualifiers.
    # Arbitrary suffixes cannot turn a reference/mode/sample into a contract.
    return (not prefix and not denied(proposition.text)
            and bool(re.fullmatch(r"(?:[.!]?|in\s+(?:this|the\s+target)\s+(?:design|unit)|"
                                  r"\((?:a\s+)?required\s+input\s+constraint\))", suffix)))


def _division_operand(role: str = "both") -> str:
    """One bounded operand grammar, including qualifiers on either operand."""
    word = {"dividend": r"(?:dividend|numerator)",
            "divisor": r"(?:divisor|denominator)",
            "both": r"(?:dividend|numerator|divisor|denominator)"}[role]
    return r"(?:the\s+)?" + word + r"(?:\s+(?:inputs?|values?))?\b"


_DIVISION_ORDERED = r"(?:at\s+least\s+|>=\s*|≥\s*)"
_DIVISION_SMALLER = r"(?:less|smaller)\s+than\s+"


def _division_invariants() -> Dict[str, re.Pattern]:
    dividend, divisor = _division_operand("dividend"), _division_operand("divisor")
    both = (r"(?:both\s+operands|the\s+operands|(?:both\s+)?" + dividend +
            r"\s+and\s+" + divisor + r"|(?:both\s+)?" + divisor +
            r"\s+and\s+" + dividend + r")")
    nonzero = r"(?:non[- ]?zero|positive|greater\s+than\s+(?:zero|0))\b"
    ordered = _DIVISION_ORDERED + divisor
    return {
        "nonzero": re.compile(r"\b(?:" + both + "|" + divisor + r")\s+"
                              r"(?:(?:is|are|must\s+be|shall\s+be)\s+" + nonzero +
                              r"|>\s*0\b)"),
        "ordering": re.compile(r"\b" + dividend +
                               r"\s*(?:(?:is|must\s+be|shall\s+be)\s*)?" + ordered),
    }


class _DivisionComparison(NamedTuple):
    match: re.Match
    relation: str
    mode: str


def _division_comparisons(text: str) -> List[_DivisionComparison]:
    """Normalize required, relaxed and possible comparisons with one grammar."""
    dividend, divisor = _division_operand("dividend"), _division_operand("divisor")
    link = (r"(?P<link>need\s+not\s+be|(?:is|are)\s+(?:no\s+longer|not)\s+"
            r"required\s+to\s+be|" + _DIVISION_MODAL_BE +
            r"|(?:is|are)(?:\s+not)?|must\s+be|shall\s+be)")
    pattern = re.compile(r"\b" + dividend + r"\s*(?:" + link + r"\s*)?"
                         r"(?P<comparison>" + _DIVISION_ORDERED + "|" +
                         _DIVISION_SMALLER + ")" + divisor)
    facts = []
    for match in pattern.finditer(text):
        predicate = match.group("comparison").strip()
        mode = match.group("link") or ""
        facts.append(_DivisionComparison(
            match, "less" if predicate.startswith(("less", "smaller")) else "ordered",
            "relaxed" if "required" in mode or mode.startswith("need") else
            "possible" if re.match(r"(?:may|might|could|can)\b", mode) else "required"))
    return facts


def _division_comparison_conflicts(fact: _DivisionComparison,
                                   denied: Callable[[re.Match], bool]) -> bool:
    return ((fact.relation == "ordered" and
             (fact.mode == "relaxed" or denied(fact.match))) or
            (fact.relation == "less" and not denied(fact.match)))


class _DivisionComplement(NamedTuple):
    domains: set
    withdrawal: str
    unknown: bool


def _division_complement_operand_subject(body: str) -> bool:
    """Bind predicate subjects; an operand on an output's RHS is not an input."""
    subjects = re.split(r"\s*,?\s*\b(?:and|but|yet)\b\s+|\s*[;,]\s*", body)
    return any(re.match(r"^(?:both\s+operands|the\s+operands|(?:both\s+)?" +
                        _division_operand() + r")", subject.strip()) for subject in subjects)


def _division_requirement_complement(body: str, invariants: Dict[str, re.Pattern]
                                     ) -> Optional[_DivisionComplement]:
    """Consume every coordinated domain predicate, keeping withdrawal polarity.

    An unparsed target operand complement cannot leave an earlier guarantee
    live. Unrelated output/reset complements do not borrow operand antecedents.
    """
    facts = sorted((match.start(), match.end(), domain)
                   for domain, pattern in invariants.items()
                   for match in pattern.finditer(body))
    if not _division_complement_operand_subject(body):
        return None
    domains, end = set(), 0
    for start, stop, domain in facts:
        if not re.fullmatch(r"\s*(?:(?:,\s*)?(?:and|but|yet)\s+)?", body[end:start]):
            return _DivisionComplement({"nonzero", "ordering"}, body, True)
        domains.add(domain)
        end = stop
    tail = body[end:].strip()
    if not domains or (tail and not re.match(_DIVISION_ELIDED_START, tail)):
        return _DivisionComplement({"nonzero", "ordering"}, body, True)
    return _DivisionComplement(domains, tail, False)


def _division_withdraws(tail: str, denied: Callable[[str], bool]) -> bool:
    """Each elided withdrawal predicate owns its polarity and common subject."""
    clauses = re.split(r"\s*,?\s*\b(?:but|yet|and|however)\b\s+|\s*[;,]\s*", tail)
    for clause in clauses:
        clause = clause.strip()
        if not re.match(_DIVISION_ELIDED_START, clause):
            continue
        for predicate in re.finditer(r"\b(?:waived|removed|obsolete|optional|retracted|"
                                     r"cancelled|canceled|inapplicable|deprecated|superseded)\b", clause):
            if not denied(clause[:predicate.start()]):
                return True
        if re.search(r"\b(?:does|do|did)\s+not\s+apply\b|"
                     r"\bno\s+longer\s+(?:apply|applies|required)\b", clause):
            return True
    return False


def _division_plural_requirement(text: str, antecedents: set
                                 ) -> Optional[Tuple[set, str]]:
    """Resolve a coordinated operand set or plural demonstrative requirement."""
    operand = _division_operand()
    operands = r"(?:both\s+)?" + operand + r"(?:\s+and\s+" + operand + r")+"
    kind = r"(?:requirements|guarantees|constraints|statements|rules|properties)\b"
    subject = re.match(r"^(?:" + operands + r"\s+" + kind +
                       r"|(?:the\s+)?" + kind + r"\s+for\s+" + operands +
                       r"|(?:all\s+of\s+)?(?:these|those)\s+" + kind + r")", text)
    if subject is None:
        return None
    names = subject.group()
    # An intervening output/timing requirement clears operand antecedents.
    # A demonstrative must not reinterpret that known unrelated subject.
    domains = ({"nonzero", "ordering"} if re.search(operand, names) else antecedents)
    return domains, text[subject.end():]


class _DivisionPermission(NamedTuple):
    match: re.Match
    direction: str


def _division_zero_permissions(text: str) -> List[_DivisionPermission]:
    """Normalize forward and reverse zero permissions on either operand."""
    operand, zero = _division_operand(), r"(?:zero|0)\b"
    forward = re.compile(r"\b" + operand + r"\s+(?:"
                         r"(?:is|are)\s+(?:not\s+)?(?:allowed|permitted)\s+to\s+"
                         r"(?:be|equal)\s+|(?:accepts?|permits?|allows?)\s+)" + zero)
    reverse = re.compile(r"\b" + zero + r"\s+is\s+(?:not\s+)?(?:also\s+)?"
                         r"(?:permitted|allowed|valid|accepted)\s+"
                         r"(?:(?:as|for)\s+)?(?:a\s+)?" + operand)
    return ([_DivisionPermission(m, "forward") for m in forward.finditer(text)] +
            [_DivisionPermission(m, "reverse") for m in reverse.finditer(text)])


def _division_permission_conflicts(fact: _DivisionPermission,
                                   denied: Callable[[re.Match], bool]) -> bool:
    return not denied(fact.match)


def _division_retracted_domains(propositions: List[_DivisionProposition],
                                events: List[set], denied: Callable[[str], bool],
                                invariants: Dict[str, re.Pattern]) -> set:
    """Resolve the subject and polarity of a target-domain withdrawal."""
    retracted = set()
    previous = set()
    antecedents = set()
    carried_subject = None
    operand_role = r"(?:dividend|numerator|divisor|denominator)"
    referent = re.compile(r"^(?:(?:that|this|these|those|all|both|the)"
                          r"(?:\s+(?:of\s+(?:the\s+)?)?(?:preceding|above))?\s+"
                          r"(?:(?P<domain>non[- ]?zero|divisor|denominator|ordering|"
                          + operand_role + r"\s+and\s+(?:the\s+)?" + operand_role + r"|"
                          r"dividend|numerator|(?:both\s+)?operands?)"
                          r"(?:\s+(?:input|value))?\s+)?"
                          r"(?P<kind>statements?|guarantees?|requirements?|"
                          r"property|properties|rules?|constraints?)|"
                          r"this\s+is|(?P<pronoun>they|it))\b")
    withdrawal = re.compile(r"\b(?:waived|removed|obsolete|optional|retracted|"
                            r"cancelled|canceled|inapplicable|deprecated|superseded)\b|"
                            r"\bbelongs\s+to\b")
    inapplicable = re.compile(r"\b(?:does|do|did)\s+not\s+apply\b|"
                              r"\bno\s+longer\s+(?:apply|applies|required)\b")
    for proposition, domains in zip(propositions, events):
        plural = _division_plural_requirement(proposition.text, antecedents)
        if plural is not None and _division_target_evidence(proposition):
            matching, tail = plural
            if _division_withdraws(tail, denied):
                retracted.update(matching)
        subject = referent.search(proposition.text)
        if (subject is None and carried_subject is not None
                and _division_target_evidence(proposition)
                and re.match(_DIVISION_ELIDED_START, proposition.text)):
            subject = carried_subject
        if not subject:
            carried_subject = None
            if _division_target_evidence(proposition) and domains:
                antecedents.update(domains)
                previous = domains
            elif (_division_target_evidence(proposition) and not re.search(
                    r"\b(?:statements?|guarantees?|requirements?|property|properties|"
                    r"rules?|constraints?)\b", proposition.text)):
                # An unrelated target observation is not a new requirement
                # subject. Preserve plural domains, but not a singular referent.
                previous = set()
            else:
                antecedents = set()
                previous = set()
            continue
        if proposition.frame != "assertion" or proposition.structural:
            carried_subject = None
            antecedents = set()
            previous = set()
            continue
        carried_subject = subject
        # Split the predicates after the subject, so a compound operand
        # referent is not mistaken for two independently owned clauses.
        tail = (proposition.text[subject.end():] if referent.search(proposition.text)
                else proposition.text)
        embedded_domains = None
        complement = re.match(r"\s+that\s+", tail)
        if complement:
            # Bind an explicit requirement complement to the SAME arithmetic
            # predicates used for admission. An unrelated output/property
            # complement must never borrow the preceding operand requirements.
            body = tail[complement.end():]
            resolved = _division_requirement_complement(body, invariants)
            if resolved is None:
                carried_subject = None
                continue
            embedded_domains, tail = resolved.domains, resolved.withdrawal
            # An active unknown operand constraint cannot be established by
            # this emitter. Negating its withdrawal does not resolve its intent.
            if resolved.unknown and _division_target_evidence(proposition):
                retracted.update(embedded_domains)
                continue
        clauses = re.split(r"\s*,?\s*\b(?:but|yet|and|however)\b\s+|"
                           r"\s*[;,]\s*", tail)
        for clause in clauses:
            explicit = referent.search(clause)
            if explicit:
                subject = explicit
            elif not re.match(_DIVISION_ELIDED_START, clause.strip()):
                carried_subject = None
                continue
            carried_subject = subject
            named, kind = subject.group("domain", "kind")
            matching = ({"nonzero", "ordering"} if named and (
                            "operand" in named or " and " in named) else
                        {"ordering" if named in {"ordering", "dividend", "numerator"} else "nonzero"}
                        if named else antecedents if (kind and kind.endswith("s"))
                        or subject.group("pronoun") == "they" else previous)
            if embedded_domains is not None:
                matching = embedded_domains
            for predicate in withdrawal.finditer(clause):
                retires = not denied(clause[:predicate.start()])
                reassigned = (predicate.group().startswith("belongs") and retires)
                if retires and (_division_target_evidence(proposition) or reassigned):
                    retracted.update(matching)
            if _division_target_evidence(proposition) and inapplicable.search(clause):
                retracted.update(matching)
        if not _division_target_evidence(proposition):
            # A following demonstrative must not borrow a target antecedent
            # through an intervening requirement owned by another design.
            antecedents = set()
            previous = set()
            carried_subject = None
    return retracted


def _division_domain_status(desc_text: str, records: List[Dict[str, str]],
                            denied: Callable[[str], bool]) -> Tuple[bool, bool, bool]:
    propositions = _division_propositions(desc_text, records)
    dividend, divisor = _division_operand("dividend"), _division_operand("divisor")
    both = (r"(?:both\s+operands|the\s+operands|(?:both\s+)?(?:the\s+)?" + dividend +
            r"\s+and\s+(?:the\s+)?" + divisor + r"|(?:both\s+)?(?:the\s+)?" + divisor +
            r"\s+and\s+(?:the\s+)?" + dividend + r")")
    value = r"(?:non[- ]?zero|positive|greater\s+than\s+(?:zero|0))\b"
    invariants = _division_invariants()
    positive, ordering = invariants["nonzero"], invariants["ordering"]
    operand = (r"\b(?:" + both + r"|(?:the\s+)?(?:divisor|denominator|dividend|numerator))"
               r"(?:\s+(?:inputs?|values?))?")
    allowance = re.compile(operand + r"\s+(?:" +
                           _DIVISION_MODAL_BE + r"\s+(?:zero|0|non[- ]?zero|positive)\b|"
                           r"(?:is|are)\s+(?:allowed|permitted)\s+to\s+be\s+(?:zero|0)\b|"
                           r"(?:is|are)\s+(?:zero|0)\b|"
                           r"(?:is|are|be|must\s+be|shall\s+be)\s+(?:\w+\s+){0,4}" + value + r")")
    relaxed = r"(?:need\s+not\s+be|(?:is|are)\s+(?:no\s+longer|not)\s+required\s+to\s+be)\s+"
    relaxed_invariants = {
        "nonzero": re.compile(operand + r"\s+" + relaxed + value),
    }
    positives, contradictions, events = set(), set(), []
    zero_allowed = False
    for proposition in propositions:
        current = set()
        for name, pattern in (("nonzero", positive), ("ordering", ordering)):
            for match in pattern.finditer(proposition.text):
                if _division_target_assertion(proposition, match, denied):
                    current.add(name)
                    positives.add(name)
        events.append(current)
        comparisons = _division_comparisons(proposition.text)
        unresolved_modal = re.search(operand + r"\s+(?:may|might|could|can)\b",
                                     proposition.text)
        if (unresolved_modal and proposition.owner == "target"
                and proposition.frame in {"assertion", "qualified"}
                and not any(match.start() == unresolved_modal.start()
                            for match in allowance.finditer(proposition.text))
                and not any(fact.match.start() == unresolved_modal.start()
                            for fact in comparisons)
                and not denied(proposition.text[unresolved_modal.start():])):
            # A target operand allowance outside the bounded grammar is
            # unresolved, never evidence that the restrictive domain survives.
            contradictions.update({"nonzero", "ordering"})
        if not _division_target_evidence(proposition):
            continue
        for domain, pattern in relaxed_invariants.items():
            for match in pattern.finditer(proposition.text):
                # The denial is inside the requirement predicate itself.
                # Do not spread it from another subject or quoted/reference prose.
                if not denied(proposition.text[:match.start()]):
                    contradictions.add(domain)
        def predicate_denied(match: re.Match) -> bool:
            # A denial of the requirement directly governs its complement;
            # a separate subject's output denial does not govern this operand.
            prefix = proposition.text[:match.start()]
            requirement_denied = re.search(
                r"\bno\s+(?:requirement|guarantee)\s+that\s+(?:the\s+)?$", prefix)
            return bool(requirement_denied) or denied(match.group())

        for fact in comparisons:
            if _division_comparison_conflicts(fact, predicate_denied):
                contradictions.add("ordering")
        for fact in _division_zero_permissions(proposition.text):
            if _division_permission_conflicts(fact, predicate_denied):
                contradictions.add("nonzero")
                zero_allowed = True

        for match in allowance.finditer(proposition.text):
            matched = match.group()
            is_denied_here = predicate_denied(match)
            has_zero = bool(re.search(r"\b(?:be|is|are)\s+(?:zero|0)\b", matched))
            # A denied zero allowance is a prohibition, not a contradiction.
            if (has_zero and not is_denied_here) or (not has_zero and (
                    is_denied_here or re.search(r"\b(?:may|might|could|can)\b", matched))):
                contradictions.add("nonzero")
                zero_allowed = zero_allowed or has_zero
        explicit_zero = re.search(
            r"\b(?:zero|0)\s+is\s+(?:also\s+)?(?:permitted|allowed|valid|accepted)"
            r"\s+(?:(?:as|for)\s+)?(?:(?:a|the)\s+)?(?:divisor|denominator)\b|"
            r"\b(?:zero|0)\s+is\s+(?:a\s+)?(?:valid|permitted|allowed|accepted)\s+"
            r"(?:divisor|denominator)\s+(?:input|value)\b|"
            r"\b(?:a\s+)?(?:divisor|denominator)\s+of\s+(?:zero|0)\s+is\s+"
            r"(?:a\s+)?(?:valid|permitted|allowed|accepted)\s+(?:input|value)\b", proposition.text)
        port_zero = re.search(
            r"\b(?:zero|0)\s+is\s+(?:a\s+)?(?:permitted|allowed|valid|accepted)\s+"
            r"(?:input|value)\b", proposition.text) if proposition.port_role in {"divisor", "dividend"} else None
        if any(match and not predicate_denied(match) for match in (explicit_zero, port_zero)):
            contradictions.add("nonzero")
            zero_allowed = True
    contradictions.update(_division_retracted_domains(
        propositions, events, denied, invariants))
    return ("nonzero" in positives and "nonzero" not in contradictions,
            "ordering" in positives and "ordering" not in contradictions, zero_allowed)


def _unsigned_division_observation(desc_text: str) -> Tuple[Optional[Dict], List[str]]:
    """Parse the complete unsigned iterative-divider source contract.

    The returned quotes are verbatim source lines, and the hash covers the
    complete description.  A non-empty unresolved list is an explicit AI
    backup route, never permission to guess.
    """
    low = " ".join((desc_text or "").lower().split())
    if not (re.search(r"\brestoring\b", low)
            and re.search(r"\bdivision\b", low)
            and re.search(r"\biterative\b", low)):
        return None, []
    records = _source_port_records(desc_text)
    unresolved: List[str] = []
    module_candidates = _module_name_candidates(desc_text)
    module = module_candidates[0] if module_candidates else None
    if not module:
        unresolved.append("module name")
    elif len(set(module_candidates)) != 1:
        unresolved.append("conflicting module name declarations")
    width = _width_from_parameter(desc_text)
    if width is None:
        unresolved.append("uppercase WIDTH default")
    if not re.search(r"\bunsigned\b", low):
        unresolved.append("explicit unsigned operand domain")
    if (_contains_any(low, (
            r"\bnot\s+unsigned\b", r"\bunsigned\s+is\s+not\b",
            r"\b(?:signed|signedness)\b"))):
        unresolved.append("unsigned operand domain (signed is unsupported)")
    def domain_denied(text: str) -> bool:
        # The extraction boundary owns its polarity consult. Pass this exact
        # predicate to assertion, contradiction and retraction analysis; never
        # apply a whole-document denial to unrelated propositions.
        text = re.sub(r"\bcannot\b", "can not", text)
        return is_denied(re.sub(r"\bnon[- ]zero\b", "nonzero", text),
                         ignore_bracketed=False) is not None

    nonzero, ordered, zero_allowed = _division_domain_status(desc_text, records, domain_denied)
    if not nonzero:
        unresolved.append("nonzero operand domain")
    if not ordered:
        unresolved.append("dividend >= divisor domain")
    if zero_allowed:
        unresolved.append("zero divisor is unsupported")

    clock_candidates = [r for r in records if r["direction"] == "in"
                        and re.search(r"\b(?:posedge|rising[- ]edge)\b", r["text"], re.I)
                        and re.search(r"\bclock\b", r["text"], re.I)]
    reset_candidates = [r for r in records if r["direction"] == "in"
                        and re.search(r"\bactive[- ]low\b", r["text"], re.I)
                        and re.search(r"\b(?:async|asynchronous)\b", r["text"], re.I)
                        and re.search(r"\breset\b", r["text"], re.I)]
    request_candidates = [r for r in records if r["direction"] == "in"
                          and re.search(r"\bone[- ]cycle\b", r["text"], re.I)
                          and re.search(r"\b(?:start|request|launch|go)\b",
                                        r["name"] + " " + r["text"], re.I)]
    if len(clock_candidates) != 1:
        unresolved.append("one posedge clock port")
    if len(reset_candidates) != 1:
        unresolved.append("one active-low asynchronous reset port")
    if len(request_candidates) != 1:
        unresolved.append("one one-cycle request port")

    selected: Dict[str, Dict[str, str]] = {}
    if len(clock_candidates) == 1:
        selected["clock"] = clock_candidates[0]
    if len(reset_candidates) == 1:
        selected["reset"] = reset_candidates[0]
    if len(request_candidates) == 1:
        selected["start"] = request_candidates[0]
    for role, directions in (("dividend", {"in"}), ("divisor", {"in"}),
                             ("quotient", {"out"}), ("remainder", {"out"})):
        record = _unique_role_record(records, role, directions)
        if record is None:
            unresolved.append(f"one unambiguous {role} port")
        else:
            selected[role] = record
    valid_candidates = [r for r in records if r["direction"] == "out"
                        and re.search(r"\b(?:valid|done|completion|complete)\b",
                                      r["name"] + " " + r["text"], re.I)]
    if len(valid_candidates) != 1:
        unresolved.append("one completion-valid output port")
    else:
        selected["valid"] = valid_candidates[0]

    # Every declared port must have one and only one contract role.  This
    # prevents an unconsumed enable, a duplicate operand record, and an
    # ambiguous role from being silently dropped by the emitter.
    selected_ids = {id(record) for record in selected.values()}
    if len(records) != len(selected_ids) or any(id(record) not in selected_ids
                                                for record in records):
        unresolved.append("unsupported extra declared port/control")
    if len({record["name"] for record in selected.values()}) != len(selected):
        unresolved.append("interface roles must bind to distinct ports")

    for role in ("clock", "reset", "start", "valid"):
        record = selected.get(role)
        if record is not None and record["vector"]:
            unresolved.append(f"{role} control must be scalar")

    selected_valid = selected.get("valid")
    if (selected_valid is not None
            and not re.search(r"\bone[- ]cycle\b", selected_valid["text"], re.I)):
        unresolved.append("one-cycle valid output semantics")

    reset_text = " ".join(record["text"] for record in records
                            if re.search(r"\b(?:reset|rst)\w*\b",
                                         record["name"] + " " + record["text"], re.I))
    request_text = " ".join(record["text"] for record in records
                              if re.search(r"\b(?:start|request|launch|go)\w*\b",
                                           record["name"] + " " + record["text"], re.I))
    valid_text = " ".join(record["text"] for record in records
                            if re.search(r"\b(?:valid|done|completion|complete)\w*\b",
                                         record["name"] + " " + record["text"], re.I))
    if _contains_any(reset_text, (
            r"\b(?:not|isn't|is\s+not)\s+active[- ]low\b",
            r"\bactive[- ]high\b",
            r"\b(?:not|isn't|is\s+not)\s+(?:async|asynchronous)\b",
            r"\bsynchronous\s+reset\b")):
        unresolved.append("reset polarity/edge semantics are contradictory")
    if _contains_any(request_text, (
            r"\b(?:not|isn't|is\s+not)\s+one[- ]cycle\b",
            r"\b(?:may|can|could|might)\s+remain\s+asserted\b",
            r"\b(?:level[- ]sensitive|held\s+until)\b")):
        unresolved.append("one-cycle request semantics are contradictory")
    if _contains_any(valid_text, (
            r"\bremains?\s+asserted\b",
            r"\bstays?\s+(?:high|asserted)\b",
            r"\buntil\s+(?:the\s+)?next\s+request\b",
            r"\b(?:not|isn't|is\s+not)\s+one[- ]cycle\b",
            r"\b(?:multiple|more\s+than\s+one)\s+cycles?\b")):
        unresolved.append("one-cycle valid semantics are contradictory")
    if _contains_any(low, (
            r"\bcompletion\b[^.\n]{0,80}\bWIDTH\s*\+\s*2\b",
            r"\blatency\b[^.\n]{0,80}\bWIDTH\s*\+\s*2\b",
            r"\b(?:an|one|the|this)\s+extra\s+input[- ]only\s+cycle\b")):
        unresolved.append("source-declared latency is contradictory")

    if width is not None:
        for role in ("dividend", "divisor", "quotient", "remainder"):
            record = selected.get(role)
            if record is None or not _width_expression_matches(record["vector"], width):
                unresolved.append(f"{role} width WIDTH")

    required_phrases = (
        (r"restoring\s+division", "restoring division algorithm"),
        (r"shifted\s+partial\s+remainder", "shifted partial remainder"),
        (r"negative\s+trial\s+restores?\s+the\s+shifted\s+partial\s+remainder",
         "negative trial restoration"),
        (r"on\s+reset\s+all\s+outputs\s+clear", "reset output clearing"),
        (r"new\s+inputs\s+are\s+accepted\s+after\s+the\s+previous\s+result",
         "post-result request acceptance"),
        (r"completion\s+takes\s+width\s+cycles\s+for\s+power[- ]of[- ]two\s+width\s+and\s+width\s*\+\s*1\s+cycles\s+otherwise",
         "source-declared completion latency"),
        (r"no\s+extra\s+input[- ]only\s+cycle", "no input-only cycle"),
    )
    for pattern, label in required_phrases:
        if not re.search(pattern, low):
            unresolved.append(label)

    if unresolved:
        return None, sorted(set(unresolved))
    assert width is not None
    assert len(clock_candidates) == len(reset_candidates) == len(request_candidates) == 1
    assert len(valid_candidates) == 1
    latency = width if (width & (width - 1)) == 0 else width + 1
    quote_records = {role: selected[role]["line"]
                     for role in ("dividend", "divisor", "quotient", "remainder", "valid")}
    quote_records.update(clock=clock_candidates[0]["line"],
                         reset=reset_candidates[0]["line"],
                         request=request_candidates[0]["line"])
    return {
        "module": module,
        "clock": clock_candidates[0]["name"],
        "reset": reset_candidates[0]["name"],
        "start": request_candidates[0]["name"],
        "dividend": selected["dividend"]["name"],
        "divisor": selected["divisor"]["name"],
        "quotient": selected["quotient"]["name"],
        "remainder": selected["remainder"]["name"],
        "valid": selected["valid"]["name"],
        "width": width,
        "latency": latency,
        "source_sha256": hashlib.sha256(desc_text.encode("utf-8")).hexdigest(),
        "quotes": quote_records,
    }, []


def _is_unsigned_iterative_divider(desc: str, mod: Optional[str], ports: set) -> bool:
    if not desc or not mod:
        return False
    contract, unresolved = _unsigned_division_observation(desc)
    return contract is not None and not unresolved


def _port_tokens(desc_text: str) -> set:
    """Collect declared port identifiers from the Input/Output port blocks.

    Chip-agnostic: we scan lines that look like port declarations of the form
    ``name:`` / ``name[hi:lo]:`` / ``name (input ...)`` inside/after the
    'Input ports'/'Output ports' headers, plus inline widths like '[7:0]freq'.
    We return the lowercased identifier SET; detectors then require the exact
    role set to be a subset. This reads the STRUCTURE the spec declares, never a
    hard-coded table.
    """
    toks: set = set()
    # Declaration lines: process line-by-line (linear, no backtracking). A port
    # declaration is a short head "name[, name...]" (each optionally with a
    # [hi:lo] vector suffix) followed by a colon and a description. We first blank
    # out [..] vector suffixes so their inner ':' cannot be mistaken for the
    # terminator, then take the text before the first remaining ':' as the head
    # and split it into identifiers. Captures:
    #   "red, yellow, green: Output signals ..."
    #   "clock[7:0]: An 8-bit output ..."
    #   "clk: Clock signal."
    for raw in desc_text.splitlines():
        line = re.sub(r"\[[^\]]*\]", " ", raw)  # blank vector brackets
        idx = line.find(":")
        if idx < 0:
            idx = line.find("：")
        if idx <= 0:
            continue
        head = line[:idx]
        # a port head is short and made only of identifiers/commas/spaces
        if len(head) > 80:
            continue
        parts = re.split(r"[,\s]+", head.strip())
        if not parts or not all(re.fullmatch(r"[A-Za-z_]\w*", p or "x") for p in parts):
            continue
        for tok in parts:
            if re.fullmatch(r"[A-Za-z_]\w*", tok):
                toks.add(tok.lower())
    # name (input ...)  /  name (output ...)
    for m in re.finditer(r"([A-Za-z_]\w*)\s*\(\s*(?:input|output)", desc_text, re.I):
        toks.add(m.group(1).lower())
    # inline "[hi:lo]name" decls, e.g. "[7:0]freq"
    for m in re.finditer(r"\]\s*([A-Za-z_]\w*)\b", desc_text):
        toks.add(m.group(1).lower())
    return toks


# Words that appear in port blocks as prose headers, not port names — never a role.
_NOISE = {
    "input", "output", "inputs", "outputs", "signal", "ports",
    "port", "module", "name", "parameter", "parameters", "implementation",
    "registers", "wires", "internal", "signals",
}


# ======================================================================== shapes
# Each detector returns True only when module-name AND port-signature AND a
# distinctive prose phrase all match. Otherwise it declines (fail-closed).

def _odd_declared_phase(desc: str) -> Optional[str]:
    """Only source-declared edge phases; period/duty alone never select one."""
    for clause in re.split(r"[.\n]", desc):
        if (re.search(r"\bwrap\w*\b|\bcurrent\s+counter\b|\bfirst\s+half\b", clause, re.I)
                and re.search(r"\b(?:not|never|without)\b", clause, re.I)):
            return "unsupported"  # a negated phase is not a positive declaration
    high_at_wrap = bool(re.search(
        r"\bwrap\w*[^.\n]*\bto\s+0\b[^.\n]*\bhigh\b", desc, re.I))
    current_decode = bool(re.search(
        r"\bcurrent\s+counter\s+value\b|\bpre[- ]increment", desc, re.I))
    low_at_wrap = bool(re.search(
        r"\blow\b[^.\n]*\bwrap\b|\bwrap\b[^.\n]*\blow\b", desc, re.I))
    if high_at_wrap and (current_decode or low_at_wrap):
        return "conflict"
    if high_at_wrap:
        return "post"
    if current_decode and low_at_wrap:
        return "pre"
    return None


def _odd_clock_contract(desc: str) -> Optional[Dict]:
    module = module_name_of(desc)
    phase = _odd_declared_phase(desc)
    if (not module or not re.fullmatch(r"[A-Za-z_]\w*", module)
            or phase not in {"pre", "post"}):
        return None
    import port_parser
    from prose_port_block_read import bridge_prompt
    inputs, outputs = port_parser.parse_ports(bridge_prompt(desc))
    if (len(inputs) != 2 or len(outputs) != 1
            or any(width != 1 for _, width in inputs + outputs)):
        return None  # no unused enable/status ports or silently narrowed vectors
    records = _source_port_records(desc)
    clock = [r for r in records if r["direction"] == "in"
             and re.search(r"\bclock\b", r["text"], re.I)]
    reset = [r for r in records if r["direction"] == "in"
             and re.search(r"\breset\b", r["text"], re.I)]
    if len(clock) != 1 or len(reset) != 1 or clock[0]["name"] == reset[0]["name"]:
        return None
    roles = {"clock": clock[0]["name"], "reset": reset[0]["name"],
             "output": outputs[0][0]}
    if ({name for name, _ in inputs} != {roles["clock"], roles["reset"]}
            or len(set(roles.values())) != 3):
        return None
    low = _low(desc)
    if re.search(r"\b(?:not|never|without)\b[^.\n]*\bodd\b", low):
        return None
    # This bounded architecture has no conditional/negated reset or combine
    # policy. Hand such source back instead of treating keywords as assertions.
    for clause in re.split(r"[.\n]", low):
        if (re.search(r"\b(?:not|never|without|unless|except)\b", clause)
                and re.search(r"\b(?:reset|initializ\w*|or|counter\w*|output\w*)\b", clause)):
            return None
    if (re.search(r"active[-\s]+high", low)
            or re.search(r"\bsynchronous\b|\bsynchronously\b", low)):
        return None
    required = (
        re.search(r"\bodd\b", low),
        re.search(r"\brising\b|\bposedge\b", low),
        re.search(r"\bfalling\b|\bnegedge\b", low),
        "first half" in low,
        "remaining" in low,
        "integer truncation" in low,
        re.search(r"\bor\b", low),
        re.search(r"active[-\s]+low", low),
        re.search(r"\basynchron", low),
        re.search(r"\bcounters?\s+to\s+0\b", low),
        re.search(r"\boutputs?\s+to\s+1\b", low),
    )
    defaults = {(m.group(1), int(m.group(2))) for m in re.finditer(
        r"\bparameter\s+([A-Za-z_]\w*)[^.\n]{0,60}?"
        r"(?:defaults?\s+to|=)\s*(\d+)\b", desc, re.I)}
    if not all(required) or len(defaults) != 1:
        return None
    parameter, divisor = next(iter(defaults))
    if (parameter in roles.values() or not re.search(
            r"\bcounts?\b[^.\n]*\b0\b[^.\n]*\b" + re.escape(parameter)
            + r"\s*-\s*1\b", desc, re.I)):
        return None
    counter_widths = {int(m.group(1)) for pattern in (
        r"\b(?:with\s+the\s+|uses?\s+(?:a\s+)?)?(\d+)\s*[- ]\s*bit\s+counter\b",
        r"\bcounter\b[^.\n]{0,48}?\b(?:is|width(?:\s+is)?|of)\s+(\d+)\s*bits?\b",
    ) for m in re.finditer(pattern, desc, re.I)}
    if len(counter_widths) > 1:
        return None
    counter_width = next(iter(counter_widths), 32)
    if (not 1 <= counter_width <= 4096 or divisor < 3
            or divisor > 2**counter_width or divisor % 2 == 0):
        return None
    return {"module": module, "phase": phase, "default_divisor": divisor,
            "counter_width": counter_width,
            "ports": roles, "parameter": parameter,
            "source_sha256": hashlib.sha256(desc.encode("utf-8")).hexdigest()}


def _is_odd_divider(desc: str, mod: Optional[str], ports: set) -> bool:
    return _odd_clock_contract(desc) is not None


def _is_barrel_shifter(desc: str, mod: Optional[str], ports: set) -> bool:
    """Identify the stated circuit class without inferring a direction or width."""
    return ({"in", "ctrl", "out"}.issubset(ports)
            and _has_all(desc, "barrel shifter", "ctrl", "shift"))


def _combinational_divider_contract(desc: str) -> Optional[Dict]:
    if not re.search(r"\bcombinational\b", desc, re.I) or not re.search(r"\bdivid", desc, re.I):
        return None
    if re.search(r"(?<!un)\bsigned\b|two[’']?s[-\s]+complement|sign[-\s]+magnitude", desc, re.I) or extract_architecture_directives(desc):
        return None
    records = _source_port_records(desc)
    statements = _division_propositions(desc, records)
    unsigned = any(p.owner == "target" and p.frame == "assertion" and not p.structural
                   and re.search(r"\bunsigned\b", p.text)
                   and re.search(r"\b(?:divid\w*|operands?)\b", p.text)
                   and not is_denied(p.text) for p in statements)
    if not unsigned:
        operands = [r for r in records if r["direction"] == "in"]
        if len(operands) != 2 or not all(re.search(r"\bunsigned\b", r["text"], re.I)
                                         and not is_denied(r["text"]) for r in operands):
            return None
    roles = {}
    for role, direction in (("dividend", "in"), ("divisor", "in"), ("quotient", "out"), ("remainder", "out")):
        record = _unique_role_record(records, role, {direction})
        if record is None:
            return None
        width = _port_width(desc, record["name"])
        if width is None or width < 1:
            return None
        roles[role] = (record["name"], width)
    if len(records) != 4 or len({name for name, _ in roles.values()}) != 4 or not module_name_of(desc):
        return None
    return {"module": module_name_of(desc), "roles": roles}


def _is_combinational_divider(desc: str, mod: Optional[str], ports: set) -> bool:
    return "combinational" in desc.lower() and _combinational_divider_contract(desc) is not None


def _emit_combinational_divider(contract: Dict) -> str:
    roles = contract["roles"]
    ports = [f"    {direction} [{roles[role][1]-1}:0] {roles[role][0]}"
             for direction, role in (("input", "dividend"), ("input", "divisor"),
                                     ("output", "quotient"), ("output", "remainder"))]
    a, b = roles["dividend"][0], roles["divisor"][0]
    return (f"module {contract['module']}(\n" + ",\n".join(ports) + "\n);\n"
            + f"    assign {roles['quotient'][0]} = {a} / {b};\n"
            + f"    assign {roles['remainder'][0]} = {a} % {b};\nendmodule\n")


# Ordered list: (shape_key, detector). Order is stable; each detector is tight
# enough that at most one fires, but the loop returns the first match.
_DETECTORS: List[Tuple[str, object]] = [
    ("odd_clock_divider", _is_odd_divider),
    ("combinational_long_divider", _is_combinational_divider),
    (_UNSIGNED_DIVISION_SHAPE, _is_unsigned_iterative_divider),
]


def detect_shape(desc_text: str) -> Optional[str]:
    """Return one of the canonical template shape keys, a source-bound composed shape,
    key, or None (FAIL-CLOSED) if the input states no shape tightly.

    Detection reads the STRUCTURE: module-name token + port role set +
    distinctive prose phrase - never the directory/leaf name.

    A template shape is additionally WITHDRAWN when the input states a
    structural implementation directive the fixed topology for that shape
    contradicts (`architecture_conflict`): detection is not the same thing as
    topology, and a design that matches the shape words while being legitimately
    built another way must reach the AI author untouched rather than be
    overwritten. `route_to_ai_reason` names the conflict.
    """
    if not desc_text or not desc_text.strip():
        return None
    mod = module_name_of(desc_text)
    ports = _port_tokens(desc_text) - _NOISE
    matched = [key for key, det in _DETECTORS if det(desc_text, mod, ports)]
    if len(matched) == 1:
        if architecture_conflict(desc_text, matched[0]) is not None:
            return None  # stated architecture contradicts the topology -> AI
        return matched[0]
    if not matched:
        # No fixed topology claims this input; it may still fully STATE a
        # handshake/acceptance contract we can compose.
        return _contract_shape(desc_text)
    # >1 (should not happen given tightness) -> ambiguous DEFER
    return None


def route_to_ai_reason(desc_text: str) -> Optional[Dict]:
    """Why this input was DEFERRED, when the program can say so by name.

    Returns None when nothing was deferred or when there is nothing specific to
    say. Never guesses a value: it names what the input did not state, or the
    stated directive that made a fixed topology inapplicable.
    """
    if detect_shape(desc_text) is not None:
        return None
    _, unsigned_unresolved = _unsigned_division_observation(desc_text or "")
    if unsigned_unresolved:
        return {"route": "ai_author",
                "kind": "unsupported_unsigned_iterative_divider",
                "unresolved": unsigned_unresolved}
    mod = module_name_of(desc_text or "")
    ports = _port_tokens(desc_text or "") - _NOISE
    matched = [key for key, det in _DETECTORS if det(desc_text or "", mod, ports)]
    if len(matched) == 1:
        conflict = architecture_conflict(desc_text, matched[0])
        if conflict is not None:
            return {"route": "ai_author", "kind": "architecture_conflict",
                    **conflict}
    try:
        c = extract_handshake_contract(desc_text or "")
    except Exception:
        c = None
    if c is not None and c.kind is not None and c.unresolved:
        return {"route": "ai_author", "kind": "unstated_contract_fields",
                "contract_kind": c.kind, "unresolved": list(c.unresolved)}
    return None


_TPL_ODD = r'''// odd_divider: Frequency divider that divides the input clock by an odd
// number NUM_DIV (default 5), producing a ~50% duty-cycle divided clock.
//
// Two counters track the two clock edges:
//   cnt1 increments on posedge clk, cnt2 increments on negedge clk;
//   each counts 0..NUM_DIV-1 and wraps.
// Two half-clocks are derived:
//   clk_div1 is high while cnt1 is in the first half of the period,
//   clk_div2 is high while cnt2 is in the first half of the period.
// Because cnt2 is driven on the falling edge, clk_div2 is the same waveform
// shifted by half a clock. OR-ing the two yields a clk/NUM_DIV clock whose
// high time is floor(NUM_DIV/2)+0.5 cycles -> ~50% duty for odd NUM_DIV.
//
// rst_n (active low) asynchronously initializes the counters and outputs.
module odd_divider #(
    parameter NUM_DIV = 5
) (
    input  clk,
    input  rst_n,
    output clk_div
);

    reg [31:0] cnt1, cnt2;
    reg        clk_div1, clk_div2;

    // Decode the CURRENT counter value.  Nonblocking assignment semantics then
    // advance the counter and register the matching level on the same edge.
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt1 <= 32'd0;
            clk_div1 <= 1'b1;
        end else if (cnt1 == NUM_DIV - 1) begin
            cnt1 <= 32'd0;
            clk_div1 <= 1'b0;
        end else begin
            cnt1 <= cnt1 + 32'd1;
            clk_div1 <= (cnt1 < (NUM_DIV / 2));
        end
    end

    // The falling-edge phase follows the identical current-state rule.
    always @(negedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt2 <= 32'd0;
            clk_div2 <= 1'b1;
        end else if (cnt2 == NUM_DIV - 1) begin
            cnt2 <= 32'd0;
            clk_div2 <= 1'b0;
        end else begin
            cnt2 <= cnt2 + 32'd1;
            clk_div2 <= (cnt2 < (NUM_DIV / 2));
        end
    end

    // OR the posedge- and negedge-derived (half-cycle-shifted) clocks
    assign clk_div = clk_div1 | clk_div2;

endmodule
'''


_TEMPLATES: Dict[str, str] = {"odd_clock_divider": _TPL_ODD}


def _emit_unsigned_iterative_divider(contract: Dict) -> str:
    """Emit the source-bound WIDTH-bit unsigned restoring divider.

    The first trial is performed on the request edge, so the request does not
    create an input-only bubble.  Non-power-of-two WIDTHs use the source's
    declared WIDTH+1 completion convention by publishing the already-computed
    result on the following edge; all arithmetic still takes exactly WIDTH
    restoring trials.
    """
    m = contract["module"]
    clk, rst, start = contract["clock"], contract["reset"], contract["start"]
    dividend, divisor = contract["dividend"], contract["divisor"]
    quotient, remainder, valid = (contract["quotient"], contract["remainder"],
                                   contract["valid"])
    width = contract["width"]
    digest = contract["source_sha256"]
    # Reserve the complete declared interface before allocating any local.
    # A collision changes only the internal identifier, never a source port.
    taken = {m, clk, rst, start, dividend, divisor, quotient, remainder, valid}

    def allocate(wanted: str) -> str:
        name, index = wanted, 1
        while name in taken:
            index += 1
            name = f"{wanted}_{index}"
        taken.add(name)
        return name

    WIDTH = allocate("WIDTH")
    (COUNT_WIDTH, EXTRA_FINAL_CYCLE, dividend_reg, divisor_reg, quotient_reg,
     partial_remainder, count, busy, finish_pending, shifted_remainder,
     trial_ge_divisor, iteration_remainder, start_shifted_remainder,
     start_ge_divisor, start_remainder) = (allocate(name) for name in (
         "COUNT_WIDTH", "EXTRA_FINAL_CYCLE", "dividend_reg", "divisor_reg",
         "quotient_reg", "partial_remainder", "count", "busy", "finish_pending",
         "shifted_remainder", "trial_ge_divisor", "iteration_remainder",
         "start_shifted_remainder", "start_ge_divisor", "start_remainder"))
    return f'''// Source-bound unsigned restoring divider.
// Input contract SHA-256: {digest}
// {WIDTH}={width}; completion is {WIDTH} cycles for power-of-two {WIDTH} and
// {WIDTH}+1 otherwise. The first restoring trial occurs on the request edge.
module {m} #(
    parameter {WIDTH} = {width}
) (
    input  wire                   {clk},
    input  wire                   {rst},
    input  wire                   {start},
    input  wire [{WIDTH}-1:0]       {dividend},
    input  wire [{WIDTH}-1:0]       {divisor},
    output reg  [{WIDTH}-1:0]       {quotient},
    output reg  [{WIDTH}-1:0]       {remainder},
    output reg                    {valid}
);
    localparam integer {COUNT_WIDTH} = ({WIDTH} < 2) ? 1 : $clog2({WIDTH} + 1);
    localparam integer {EXTRA_FINAL_CYCLE} = (({WIDTH} & ({WIDTH} - 1)) != 0);

    reg [{WIDTH}-1:0] {dividend_reg};
    reg [{WIDTH}-1:0] {divisor_reg};
    reg [{WIDTH}-1:0] {quotient_reg};
    reg [{WIDTH}:0]   {partial_remainder};
    reg [{COUNT_WIDTH}-1:0] {count};
    reg {busy};
    reg {finish_pending};

    // Every negative trial keeps the SHIFTED remainder. This is the restoring
    // operation; restoring the previous (unshifted) state is incorrect on the
    // final trial and changes the mathematical remainder.
    wire [{WIDTH}:0] {shifted_remainder} =
        {{{partial_remainder}[{WIDTH}-1:0], {dividend_reg}[{WIDTH}-1]}};
    wire {trial_ge_divisor} = {shifted_remainder} >= {{1'b0, {divisor_reg}}};
    wire [{WIDTH}:0] {iteration_remainder} = {trial_ge_divisor}
        ? {shifted_remainder} - {{1'b0, {divisor_reg}}}
        : {shifted_remainder};

    // The request edge is also iteration zero: no input-only cycle is inserted.
    wire [{WIDTH}:0] {start_shifted_remainder} = {dividend}[{WIDTH}-1];
    wire {start_ge_divisor} = {start_shifted_remainder} >= {{1'b0, {divisor}}};
    wire [{WIDTH}:0] {start_remainder} = {start_ge_divisor}
        ? {start_shifted_remainder} - {{1'b0, {divisor}}}
        : {start_shifted_remainder};

    always @(posedge {clk} or negedge {rst}) begin
        if (!{rst}) begin
            {dividend_reg}     <= {{{WIDTH}{{1'b0}}}};
            {divisor_reg}      <= {{{WIDTH}{{1'b0}}}};
            {quotient_reg}     <= {{{WIDTH}{{1'b0}}}};
            {partial_remainder} <= {{({WIDTH} + 1){{1'b0}}}};
            {count}            <= {{{COUNT_WIDTH}{{1'b0}}}};
            {busy}             <= 1'b0;
            {finish_pending}   <= 1'b0;
            {quotient}       <= {{{WIDTH}{{1'b0}}}};
            {remainder}      <= {{{WIDTH}{{1'b0}}}};
            {valid}          <= 1'b0;
        end else begin
            {valid} <= 1'b0;
            if ({finish_pending}) begin
                // {WIDTH}+1 convention: the result was computed on the last
                // trial, and this edge is the single-cycle valid pulse.
                {valid} <= 1'b1;
                {finish_pending} <= 1'b0;
            end else if ({busy}) begin
                {dividend_reg}      <= {dividend_reg} << 1;
                {partial_remainder} <= {iteration_remainder};
                {quotient_reg}      <= ({quotient_reg} << 1) | {trial_ge_divisor};
                // The request edge already consumed the first trial, so the
                // remaining {busy} iterations end at {WIDTH}-2.
                if ({count} == {WIDTH} - 2) begin
                    {quotient}  <= ({quotient_reg} << 1) | {trial_ge_divisor};
                    {remainder} <= {iteration_remainder}[{WIDTH}-1:0];
                    {busy} <= 1'b0;
                    if ({EXTRA_FINAL_CYCLE})
                        {finish_pending} <= 1'b1;
                    else
                        {valid} <= 1'b1;
                end else begin
                    {count} <= {count} + 1'b1;
                end
            end else if ({start}) begin
                // Latch the legal request and perform its first trial now.
                {dividend_reg}      <= {dividend} << 1;
                {divisor_reg}       <= {divisor};
                {quotient_reg}      <= {start_ge_divisor};
                {partial_remainder} <= {start_remainder};
                // The request edge already performed iteration zero; the next
                // {busy} edge is therefore counted from zero through {WIDTH}-1.
                {count}             <= {{{COUNT_WIDTH}{{1'b0}}}};
                if ({WIDTH} == 1) begin
                    {quotient}  <= {start_ge_divisor};
                    {remainder} <= {start_remainder}[{WIDTH}-1:0];
                    {busy} <= 1'b0;
                    if ({EXTRA_FINAL_CYCLE})
                        {finish_pending} <= 1'b1;
                    else
                        {valid} <= 1'b1;
                end else begin
                    {busy} <= 1'b1;
                end
            end
        end
    end
endmodule
'''


# Structural implementation properties an input can demand or forbid, and the
# input phrases that name them. Chip-agnostic: no design, PDK or vendor word.
_ARCH_TAG_PHRASES: Dict[str, Tuple[str, ...]] = {
    "submodule_instantiation": ("submodule", "sub-module", "sub module",
                                "child module", "module instantiation",
                                "instantiated module", "hierarchy",
                                "hierarchical"),
    "generate_block": ("generate block", "generate loop", "generate statement",
                       "genvar"),
    "multiplexer_stages": ("mux", "muxes", "multiplexer", "multiplexers"),
    "sequential_logic": ("flip-flop", "flipflop", "flip flop", "sequential logic",
                         "clocked storage", "pipeline register",
                         "pipeline registers"),
    "case_statement": ("case statement", "case block"),
    "for_loop": ("for loop", "for-loop"),
    "gray_code": ("gray code", "gray-code"),
}

# Polarity markers. A directive is recognised only when a marker AND a tag phrase
# occur in the SAME clause — a bare mention of "mux" is not a directive.
_FORBID_MARKERS = ("must not", "shall not", "may not", "cannot", "can not",
                   "must never", "without using", "without any", "do not use",
                   "does not permit", "is not permitted", "are not permitted",
                   "is not allowed", "are not allowed", "forbids", "forbidden",
                   "no use of", "avoid using")
_REQUIRE_MARKERS = ("must use", "must be implemented", "must be built",
                    "must instantiate", "must contain", "shall use",
                    "shall be implemented", "shall be built", "using only",
                    "implemented using", "built from", "required to use",
                    "is required to")

# Clauses are SENTENCES, not lines. Splitting on newlines was measured
# 2026-09-06 to defeat the whole layer with nothing but reformatting: "the
# implementation must not\ninstantiate any submodule" put the marker in one
# clause and the tag in the next, no directive was recorded, and the fixed
# template was emitted over the stated prohibition -- the original defect,
# reachable from any description wrapped at a column width. The lane's own
# exposure fixture had the phrase on one line, which is why the layer looked
# like it worked.
_CLAUSE_SPLIT = re.compile(r"[.;]+")


def _names(phrase: str, text: str) -> bool:
    """Whether `text` NAMES `phrase`, on word boundaries.

    A plain substring test is wrong here for the same reason it was wrong for
    "asynchronous reset": measured 2026-09-06, `must not use a demux` tagged
    multiplexer_stages, `a premuxed input` did too, and `a genvariable name`
    tagged generate_block -- each of which silently WITHDREW a template that the
    input never objected to.
    """
    return re.search(r"\b" + re.escape(phrase) + r"\b", text) is not None


def extract_architecture_directives(desc_text: str) -> List[Tuple[str, str, str]]:
    """Structural implementation directives STATED in the description.

    Returns a list of ``(polarity, tag, evidence_clause)`` where polarity is
    ``"forbid"`` or ``"require"`` and tag is a key of ``_ARCH_TAG_PHRASES``.
    Reads the design INPUT only. A clause carries a directive only when it holds
    both a polarity marker and a tag phrase, so ordinary prose that merely
    mentions a mux or a register produces nothing.
    """
    out: List[Tuple[str, str, str]] = []
    flowed = re.sub(r"\s*\n\s*", " ", desc_text or "")
    for clause in _CLAUSE_SPLIT.split(flowed):
        low = clause.lower()
        if not low.strip():
            continue
        forbid = any(m in low for m in _FORBID_MARKERS)
        require = any(m in low for m in _REQUIRE_MARKERS)
        if not (forbid or require):
            continue
        # A clause that carries both markers is ambiguous about which property is
        # negated; record nothing rather than guess a polarity.
        if forbid and require:
            continue
        pol = "forbid" if forbid else "require"
        for tag, phrases in _ARCH_TAG_PHRASES.items():
            if any(_names(p, low) for p in phrases):
                out.append((pol, tag, clause.strip()))
    return out


# Reset behaviour a template's CODE commits to, and the opposite of each. These
# are not architecture directives -- an input states them as plain fact ("rst_n:
# Active low reset") rather than as a "must not" -- but they are decidable on
# both sides: the input states one pole, and the template's own always-block and
# reset test show which pole it implements. Measured on the base: 11 of the 16
# templates reset asynchronously and 3 synchronously, and nothing checked that
# against what the input said.
_OPPOSITE_POLE = {
    "async_reset": "sync_reset",
    "sync_reset": "async_reset",
    "active_low_reset": "active_high_reset",
    "active_high_reset": "active_low_reset",
    # Behavioural, not structural: the input states which way the block shifts
    # and the template's own code shows which way it shifts. Same shape as the
    # reset pair -- the VOCABULARY is declared, the per-shape ANSWER is derived.
    "shift_left": "shift_right",
    "shift_right": "shift_left",
}

_RESET_TOKEN = re.compile(r"\b\w*(?:rst|reset)\w*\b", re.I)


def extract_stated_reset_poles(desc_text: str) -> set:
    """Reset timing/polarity poles the INPUT states, as a set of pole tags.

    A pole counts only when the phrase sits on a line that also names a reset
    signal, so an "active low" said about some other pin is not read as a
    statement about reset. When a text states BOTH poles of a pair it is
    ambiguous and neither is recorded.
    """
    poles = set()
    for line in (desc_text or "").splitlines():
        low = line.lower()
        if not _RESET_TOKEN.search(low):
            continue
        if re.search(r"(?<![a-z])async(?:hronous)?\s+reset", low):
            poles.add("async_reset")
        if re.search(r"(?<![a-z])sync(?:hronous)?\s+reset", low):
            poles.add("sync_reset")
        if "active low" in low or "active-low" in low:
            poles.add("active_low_reset")
        if "active high" in low or "active-high" in low:
            poles.add("active_high_reset")
    for a, b in (("async_reset", "sync_reset"),
                 ("active_low_reset", "active_high_reset")):
        if a in poles and b in poles:
            poles -= {a, b}
    return poles


# "shift left" / "shifts the data to the right" / "left-shift" / "right shift".
# The direction word only counts when it is SHIFTING that is being described, so
# a right-justified field or a left-hand operand states nothing here.
_SHIFT_DIR_PATTERNS = (
    re.compile(r"\bshift(?:s|ed|ing)?\b(?:\s+the\s+\w+)?"
               r"(?:\s+to\s+the)?\s+(left|right)\b", re.I),
    re.compile(r"\b(left|right)[-\s]shift(?:s|ed|ing)?\b", re.I),
)


def extract_stated_shift_direction(desc_text: str) -> set:
    """Shift-direction poles the INPUT states, as a set of pole tags.

    Same discipline as `extract_stated_reset_poles`: word boundaries, and a text
    that states BOTH directions is ambiguous, so neither is recorded rather than
    one being picked.
    """
    poles = set()
    for pat in _SHIFT_DIR_PATTERNS:
        for m in pat.finditer(desc_text or ""):
            poles.add("shift_" + m.group(1).lower())
    if {"shift_left", "shift_right"} <= poles:
        poles -= {"shift_left", "shift_right"}
    return poles


def _stated_poles(desc_text: str) -> set:
    """Every decidable pole the input states, across all pole pairs."""
    return (extract_stated_reset_poles(desc_text)
            | extract_stated_shift_direction(desc_text))


_PORT_DECL = re.compile(
    r"\b(input|output|inout)\b\s*(?:wire|reg|logic)?\s*"
    r"(?:\[\s*([^\]]*?)\s*:\s*([^\]]*?)\s*\])?", re.I)
_IDENT = re.compile(r"[A-Za-z_]\w*")
_HDR = re.compile(r"\bmodule\s+\w+\s*(?:#\s*\([^;]*?\))?\s*\((.*?)\)\s*;",
                  re.S)


def _rtl_input_port_widths(rtl: str) -> Dict[str, Optional[int]]:
    """Declared input ports of every module in `rtl`, mapped to integer width.

    A width the source writes parametrically maps to ``None`` -- unknown, never
    a default. A name declared with two different widths in two modules is
    dropped: ambiguous is not a width either.
    """
    # vibe-ic#731: a commented-out `input [7:0] foo,` declares nothing. Strip
    # here rather than trusting the caller — `entry` below is sliced out of
    # `hdr`, so both scans inherit this one strip and neither can be reached by
    # a sentence. Offsets are not used, so the delete-style stripper is right.
    rtl = strip_comments(rtl)
    seen: Dict[str, set] = {}
    for hdr in _HDR.finditer(rtl):
        direction = None
        width: Optional[int] = None
        for entry in hdr.group(1).split(","):
            d = _PORT_DECL.search(entry)
            if d is not None:
                direction = d.group(1).lower()
                hi, lo = d.group(2), d.group(3)
                if hi is None:
                    width = 1
                elif hi.strip().isdigit() and lo.strip().isdigit():
                    width = int(hi) - int(lo) + 1
                else:
                    width = None
                entry = entry[d.end():]
            if direction != "input":
                continue
            names = _IDENT.findall(entry)
            if names:
                seen.setdefault(names[-1], set()).add(width)
    return {n: (w.pop() if len(w) == 1 else None) for n, w in seen.items()}


_FILL = re.compile(r"^\s*(\d+)\s*'\s*[bBhHdDoO][0-9a-fA-FxXzZ_]+\s*$")
_SLICE = r"(\w+)\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]"
_CONCAT_R = re.compile(r"\{\s*([^,{}]+?)\s*,\s*" + _SLICE + r"\s*\}")
_CONCAT_L = re.compile(r"\{\s*" + _SLICE + r"\s*,\s*([^,{}]+?)\s*\}")


def _rtl_shift_poles(rtl: str) -> set:
    """Which way, if any, this RTL shifts one of its own INPUT PORTS.

    Derived from the code, like every other commitment here. Silence is the
    answer whenever the width test does not hold, so a design that merely
    concatenates is never read as a shifter, and a template that shifts only its
    internal state contributes nothing.
    """
    widths = _rtl_input_port_widths(rtl)
    poles = set()

    def _fill(tok: str) -> Optional[int]:
        m = _FILL.match(tok)
        return int(m.group(1)) if m else None

    # A shift is ANCHORED AT BOTH ENDS: shifting `X[W-1:0]` right by k keeps
    # exactly `X[W-1:k]` and fills k bits, so the surviving slice starts at the
    # operand's own MSB and stops at exactly the fill width. Width preservation
    # FOLLOWS from those two -- it is not a third test, and writing it as one
    # would be a clause that can never fail. Both anchors are needed and neither
    # is redundant: `{2'b00, x[7:4]}` satisfies the msb anchor alone and
    # `{2'b00, x[5:2]}` the fill-width anchor alone, and neither is a shift.
    for m in _CONCAT_R.finditer(rtl):
        k = _fill(m.group(1))
        name, hi, lo = m.group(2), int(m.group(3)), int(m.group(4))
        w = widths.get(name)
        if k is None or w is None:
            continue
        if hi == w - 1 and lo == k:
            poles.add("shift_right")
    for m in _CONCAT_L.finditer(rtl):
        name, hi, lo = m.group(1), int(m.group(2)), int(m.group(3))
        k = _fill(m.group(4))
        w = widths.get(name)
        if k is None or w is None:
            continue
        if lo == 0 and hi == w - 1 - k:
            poles.add("shift_left")
    if {"shift_left", "shift_right"} <= poles:
        poles -= {"shift_left", "shift_right"}
    return poles


def _rtl_commitments(rtl: str) -> set:
    """Which structural properties a piece of emitted RTL actually commits to.

    DERIVED from the RTL text, never hand-declared per shape: if a template is
    ever re-authored its commitments move with it, and no second list can go
    stale the way the shape-count docstring did.
    """
    tags = set()
    low = rtl.lower()
    if re.search(r"^\s*generate\b", rtl, re.M) or "genvar" in low:
        tags.add("generate_block")
    n_modules = len(re.findall(r"^\s*module\s+\w+", rtl, re.M))
    if n_modules > 1 or re.search(r"^\s*[A-Za-z_]\w*\s+u_\w+\s*\(", rtl, re.M):
        tags.add("submodule_instantiation")
    if "mux" in low:
        tags.add("multiplexer_stages")
    if re.search(r"always\s*@\s*\(\s*(posedge|negedge)", rtl):
        tags.add("sequential_logic")
    if re.search(r"\bcase\s*\(", rtl):
        tags.add("case_statement")
    if re.search(r"\bfor\s*\(", rtl):
        tags.add("for_loop")
    if "gray" in low:
        tags.add("gray_code")
    # reset poles, read from the code: the sensitivity list says whether reset is
    # asynchronous, and the reset test says which level asserts it.
    sens = re.findall(r"always\s*@\s*\(([^)]*)\)", rtl)
    seq = [e for e in sens if "edge" in e]
    if seq:
        if any(re.search(r"edge\s+\w*(?:rst|reset)\w*", e, re.I) for e in seq):
            tags.add("async_reset")
        else:
            tags.add("sync_reset")
        tests = re.findall(r"if\s*\(\s*(!?)\s*(\w*(?:rst|reset)\w*)\s*\)",
                           rtl, re.I)
        levels = {("active_low_reset" if bang else "active_high_reset")
                  for bang, _ in tests}
        if len(levels) == 1:
            tags |= levels
    # which way, if any, this RTL shifts one of its own input ports
    tags |= _rtl_shift_poles(rtl)
    return tags


def template_commitments(shape: str) -> set:
    """The structural properties the fixed template for `shape` commits to."""
    return _rtl_commitments(_TEMPLATES[shape])


def architecture_conflict(desc_text: str, shape: str) -> Optional[Dict[str, str]]:
    if shape not in _TEMPLATES:
        return None
    have = template_commitments(shape)
    for pole in sorted(_stated_poles(desc_text)):
        # `.get`, not `[]`: a pole pair that is ever retired from the vocabulary
        # must switch the check OFF, not raise on every description that states
        # it. Measured by mutation -- deleting the pair crashed eight tests
        # including pre-existing ones, which reports a KeyError where it should
        # report a capability that is simply gone.
        if _OPPOSITE_POLE.get(pole) in have and pole not in have:
            return {"shape_declined": shape, "polarity": "stated",
                    "property": pole,
                    "stated": f"the input states {pole.replace('_', ' ')}",
                    "reason": "the input states a behaviour that the canonical "
                              "topology for this shape implements the other way"}
    for pol, tag, clause in extract_architecture_directives(desc_text):
        if pol == "forbid" and tag in have:
            return {"shape_declined": shape, "polarity": "forbid",
                    "property": tag, "stated": clause,
                    "reason": "the input forbids a structural property the "
                              "canonical topology for this shape is built from"}
        if pol == "require" and tag not in have:
            return {"shape_declined": shape, "polarity": "require",
                    "property": tag, "stated": clause,
                    "reason": "the input requires a structural property the "
                              "canonical topology for this shape does not have"}
    return None


# ==================================================== handshake/acceptance layer
# The composable layer issue #2035 asks for in its two canonical_primitive_synth
# rows. Neither row wants a seventeenth fixed topology: both name a COMPOSITION —
# "acceptance-qualified storage composition" and "simultaneous consume/new-input
# count". So what is extracted from the input is a CONTRACT — what a transfer is,
# when it is accepted, what storage is legal under backpressure, what must never
# be captured, dropped or reordered, and at what ratio and latency — and the
# emitter is driven by that contract. Anything the input does not structurally
# state lands in `unresolved` and is routed to AI BY NAME; it is never guessed.

_VALID_SUF = re.compile(r"^(.*?)_?(valid|vld)$", re.I)
_READY_SUF = re.compile(r"^(.*?)_?(ready|rdy)$", re.I)
_DIRECTIONAL_HANDSHAKE = re.compile(r"^(valid|vld|ready|rdy)_([io])$", re.I)


def _directional_handshake_channels(dirs: Dict[str, str]) -> Tuple[
        Dict[str, Dict[str, str]], List[str]]:
    """Resolve bare role_i/role_o names from their declared port directions.

    This is an ADVISORY authoring recognizer, not an acceptance gate: ambiguity
    produces named DEFER-to-AI reasons and emits no RTL. It does not bypass any
    downstream verification. Named/multiple channels remain outside this alias
    rule; mixing them with bare roles is deliberately not guessed.
    """
    channels: Dict[str, Dict[str, str]] = {}
    unresolved: List[str] = []
    for name, direction in dirs.items():
        match = _DIRECTIONAL_HANDSHAKE.fullmatch(name)
        if not match:
            continue
        role = "valid" if match[1].lower() in {"valid", "vld"} else "ready"
        stated = "in" if match[2].lower() == "i" else "out"
        if direction != stated:
            unresolved.append(f"handshake direction conflict for {name}: "
                              f"suffix states {stated}, declaration {direction}")
            continue
        side = "up" if (role == "valid") == (direction == "in") else "down"
        channel = channels.setdefault(side, {})
        if role in channel:
            unresolved.append(f"ambiguous {side}stream {role}: "
                              f"{channel[role]} and {name}")
            continue
        channel[role] = name
        channel[role + "_dir"] = direction
    for side in ("up", "down"):
        for role in ("valid", "ready"):
            if role not in channels.get(side, {}):
                unresolved.append(f"incomplete {side}stream {role} channel")
    if any(_VALID_SUF.match(p) or _READY_SUF.match(p) for p in dirs):
        unresolved.append("mixed bare direction-suffix and named handshake "
                          "channels (pairing not unambiguous)")
    return channels, unresolved


def _port_directions(desc_text: str) -> Dict[str, str]:
    """Declared port name -> "in"/"out", read from the Input/Output port blocks."""
    dirs: Dict[str, str] = {}
    cur: Optional[str] = None
    for line in (desc_text or "").splitlines():
        stripped = line.strip()
        low = stripped.lower()
        # Heading forms seen in real descriptions: "Input ports:", "Inputs:",
        # "Input Signals:", "INPUT PORTS:". Measured 2026-09-06: the plural
        # "Inputs:" was NOT matched, so every port under it had no direction, the
        # contract could not be built, and the layer silently never fired on such
        # a description -- fail-closed, but invisible, and only because every
        # fixture in this lane happened to use "Input ports:".
        if re.match(r"^inputs?\s*(ports?|signals?)?\s*[:：]?\s*$", low):
            cur = "in"
            continue
        if re.match(r"^outputs?\s*(ports?|signals?)?\s*[:：]?\s*$", low):
            cur = "out"
            continue
        # Any OTHER section heading ends the port block. Without this, a line in
        # the prose that happens to look like "count: the internal counter" is
        # registered as a port -- with the direction of whichever block was open
        # last -- and can then be chosen as the channel's data port and land in
        # the emitted module. Measured 2026-09-06.
        if re.match(r"^[A-Za-z][A-Za-z /]*[:：]\s*$", stripped):
            cur = None
            continue
        m = re.match(r"^([A-Za-z_]\w*)\s*(\[[^\]]*\])?\s*[:：(]", stripped)
        if not m:
            continue
        name = m.group(1)
        if name.lower() in _NOISE:
            continue
        inline = None
        if re.search(r"\(\s*input\b", low):
            inline = "in"
        elif re.search(r"\(\s*output\b", low):
            inline = "out"
        d = inline or cur
        if d:
            dirs[name] = d
    return dirs


def _port_width(desc_text: str, name: str) -> Optional[int]:
    """Declared width of `name`, from `name [hi:lo]:` or an "N-bit" phrase on its
    own declaration line. None when the input does not state one."""
    for line in (desc_text or "").splitlines():
        m = re.match(r"^\s*" + re.escape(name) + r"\s*(\[([^\]]*)\])?\s*[:：(]",
                     line)
        if not m:
            continue
        if m.group(2):
            b = re.match(r"\s*(\d+)\s*:\s*(\d+)\s*$", m.group(2))
            if b:
                return abs(int(b.group(1)) - int(b.group(2))) + 1
        # Two DIFFERENT widths stated in prose on the port's own line ("the
        # 8-bit word, packed into a 32-bit beat") is not a stated width: taking
        # the first would be a guess, and the layer's rule is to name what the
        # input did not settle. An explicit [hi:lo] above always wins.
        widths = {int(m) for m in re.findall(r"(\d+)[- ]bits?\b", line, re.I)}
        if re.search(r"\b(?:one|single)[- ]bit\b", line, re.I):
            widths.add(1)
        if len(widths) == 1:
            return widths.pop()
        return None
    return None


# ONE recogniser for clock and reset names, used both to FIND them and to keep
# them out of the data-port candidates. They were two different lists before, and
# they disagreed: measured 2026-09-06, a stage whose clock is named `i_clk` had
# that clock CHOSEN as its upstream data port. It did not reach emission only
# because an unrelated field (the width) was also unstated -- the layer was saved
# by a check that knows nothing about clocks.
_CLOCKISH = re.compile(r"^\w*(?:clk|clock)\w*$", re.I)
_RESETISH = re.compile(r"^\w*(?:rst|reset)\w*$", re.I)


def _is_clock_or_reset(name: str) -> bool:
    return bool(_CLOCKISH.match(name) or _RESETISH.match(name))


def _clock_and_reset(desc_text: str, dirs: Dict[str, str]) -> Tuple[
        Optional[str], Optional[str], Optional[bool], Optional[bool]]:
    """(clock, reset, reset_active_low, reset_synchronous) as STATED, else None."""
    clk = next((p for p in dirs if _CLOCKISH.match(p)), None)
    rst = next((p for p in dirs if _RESETISH.match(p)), None)
    low = (desc_text or "").lower()
    active_low: Optional[bool] = None
    if rst:
        if rst.lower().endswith("n") or "active low" in low or "active-low" in low:
            active_low = True
        elif "active high" in low or "active-high" in low:
            active_low = False
    sync: Optional[bool] = None
    if "asynchronous reset" in low or "async reset" in low:
        sync = False
    elif "synchronous reset" in low or "sync reset" in low:
        sync = True
    return clk, rst, active_low, sync


class HandshakeContract:
    """What the input structurally states about transfers and their acceptance.

    Fields are only ever filled from the design INPUT. `unresolved` names each
    load-bearing thing the input did NOT state; a non-empty `unresolved` means
    the program declines and hands those names to the AI author.
    """

    def __init__(self, module: Optional[str]) -> None:
        self.module = module
        self.kind: Optional[str] = None      # "elastic_stage" | "ratio_divider"
        self.clock: Optional[str] = None
        self.reset: Optional[str] = None
        self.reset_active_low: Optional[bool] = None
        self.reset_sync: Optional[bool] = None
        self.up: Dict[str, Optional[str]] = {}
        self.down: Dict[str, Optional[str]] = {}
        self.width: Optional[int] = None
        self.storage: Optional[str] = None   # "skid" | "passthrough"
        self.ordering = "fifo"
        self.ratio: Optional[int] = None
        self.latency: Optional[int] = None
        self.unresolved: List[str] = []

    INVARIANTS = (
        "a transfer occurs on a channel if and only if valid && ready",
        "data is captured only on an accepted transfer",
        "an accepted transfer is never dropped",
        "accepted transfers leave in the order they arrived",
    )

    def as_dict(self) -> Dict:
        return {k: v for k, v in self.__dict__.items()}


def _channel_pairs(dirs: Dict[str, str]) -> Dict[str, Dict[str, str]]:
    """Group declared ports into handshake channels keyed by their name prefix."""
    chans: Dict[str, Dict[str, str]] = {}
    for p, d in dirs.items():
        m = _VALID_SUF.match(p)
        if m:
            chans.setdefault(m.group(1).lower(), {})["valid"] = p
            chans[m.group(1).lower()]["valid_dir"] = d
            continue
        m = _READY_SUF.match(p)
        if m:
            chans.setdefault(m.group(1).lower(), {})["ready"] = p
            chans[m.group(1).lower()]["ready_dir"] = d
    return chans


def _data_port_for(prefix: str, dirs: Dict[str, str], want_dir: str,
                   taken: set) -> Optional[str]:
    cands = [p for p, d in dirs.items()
             if d == want_dir and p not in taken
             and not _VALID_SUF.match(p) and not _READY_SUF.match(p)
             and not _DIRECTIONAL_HANDSHAKE.fullmatch(p)
             and not _is_clock_or_reset(p)]
    if not cands:
        return None
    pref = [p for p in cands if p.lower().startswith(prefix) and prefix]
    if len(pref) == 1:
        return pref[0]
    if len(cands) == 1:
        return cands[0]
    return None


def extract_handshake_contract(desc_text: str) -> Optional[HandshakeContract]:
    """Build the contract the input states, or None when it states no handshake.

    Returning a contract does NOT mean the program will emit: a contract with a
    non-empty `unresolved` is the route-to-AI path, carrying the names.
    """
    if not desc_text or not desc_text.strip():
        return None
    dirs = _port_directions(desc_text)
    if not dirs:
        return None
    low = desc_text.lower()
    c = HandshakeContract(module_name_of(desc_text))
    c.clock, c.reset, c.reset_active_low, c.reset_sync = _clock_and_reset(
        desc_text, dirs)
    directional = any(_DIRECTIONAL_HANDSHAKE.fullmatch(p) for p in dirs)
    if directional:
        chans, unresolved = _directional_handshake_channels(dirs)
        if unresolved:
            c.kind = "elastic_stage"
            c.unresolved.extend(unresolved)
            return c
    else:
        chans = _channel_pairs(dirs)
    up_pref = [k for k, v in chans.items()
               if v.get("valid_dir") == "in" and v.get("ready_dir") == "out"]
    dn_pref = [k for k, v in chans.items()
               if v.get("valid_dir") == "out" and v.get("ready_dir") == "in"]

    if len(up_pref) == 1 and len(dn_pref) == 1:
        c.kind = "elastic_stage"
        up, dn = chans[up_pref[0]], chans[dn_pref[0]]
        taken = {up["valid"], up["ready"], dn["valid"], dn["ready"]}
        c.up = {"valid": up["valid"], "ready": up["ready"],
                "data": _data_port_for("" if directional else up_pref[0],
                                       dirs, "in", taken)}
        taken.add(c.up["data"] or "")
        c.down = {"valid": dn["valid"], "ready": dn["ready"],
                  "data": _data_port_for("" if directional else dn_pref[0],
                                         dirs, "out", taken)}
        for side, name in (("up", c.up), ("down", c.down)):
            if not name["data"]:
                c.unresolved.append(f"{side}stream data port (not stated "
                                    f"unambiguously)")
        if c.up.get("data"):
            c.width = _port_width(desc_text, c.up["data"])
        if c.width is None:
            c.unresolved.append("data width (not stated)")
        # legal storage under backpressure, as STATED
        if _has_any(desc_text, "must not add latency", "no additional latency",
                    "zero latency", "zero-latency", "purely combinational path",
                    "same cycle"):
            c.storage = "passthrough"
        elif _has_any(desc_text, "skid", "elastic buffer", "register the output",
                      "registered output", "buffer one transfer",
                      "one additional transfer", "registered handshake",
                      "pipeline the handshake"):
            c.storage = "skid"
        else:
            c.unresolved.append("storage under backpressure (the input states "
                                "neither a registered/skid stage nor a "
                                "zero-latency pass-through)")
    else:
        # ratio shape: an input event stream and an output event stream, no ready
        in_ev = [p for p, d in dirs.items()
                 if d == "in" and (_VALID_SUF.match(p)
                                   or re.search(r"(^|_)(pulse|tick|strobe|en)$",
                                                p, re.I))]
        out_ev = [p for p, d in dirs.items()
                  if d == "out" and (_VALID_SUF.match(p)
                                     or re.search(r"(^|_)(pulse|tick|strobe|en)$",
                                                  p, re.I))]
        ratio_stated = bool(re.search(
            r"\bratio\b|\bfor\s+every\b|\bone\s+output\s+for\b|\bper\s+input\b|"
            r"\b(?:clock|frequency)[ -]+divider\b|"
            r"\bdivide[sd]?\s+(?:the\s+)?(?:input\s+)?(?:clock|frequency|event\s+stream)\b",
            desc_text, re.I))
        if len(in_ev) == 1 and len(out_ev) == 1 and ratio_stated:
            c.kind = "ratio_divider"
            taken = {in_ev[0], out_ev[0]}
            c.up = {"valid": in_ev[0],
                    "data": _data_port_for("", dirs, "in", taken)}
            c.down = {"valid": out_ev[0],
                      "data": _data_port_for("", dirs, "out", taken)}
            if c.up.get("data"):
                c.width = _port_width(desc_text, c.up["data"])
            m = re.search(r"(?:one\s+output\s+(?:event\s+)?(?:pulse\s+)?"
                          r"for\s+every|for\s+every|ratio\s+of|divide[sd]?\s+by)"
                          r"\s+(\d+)", low)
            if m:
                c.ratio = int(m.group(1))
            elif re.search(r"unit\s+ratio|ratio\s+of\s+one|one[- ]to[- ]one", low):
                c.ratio = 1
            else:
                c.unresolved.append("input-to-output ratio (not stated as a "
                                    "number)")
        else:
            return None

    if not c.module:
        c.unresolved.append("module name (no 'Module name:' token)")
    if not c.clock:
        c.unresolved.append("clock port (not stated)")
    if not c.reset:
        c.unresolved.append("reset port (not stated)")
    elif c.reset_active_low is None:
        c.unresolved.append("reset polarity (not stated)")
    return c


def _reserved_names(c: HandshakeContract) -> set:
    """Every identifier the emitted module already owes to the INPUT."""
    names = {c.module, c.clock, c.reset}
    for side in (c.up, c.down):
        names |= {v for v in side.values() if v}
    return {n for n in names if n}


def _internals(c: HandshakeContract, *wanted: str) -> Dict[str, str]:
    """Internal signal names that cannot collide with the design's own ports.

    Measured 2026-09-06: a divider whose payload port is named `count` and a
    stage whose data port is named `held_data` both emitted RTL that DOES NOT
    COMPILE -- "'count' has already been declared in this scope" -- because the
    internal names were fixed literals. Ports come from the input, so the
    internals must give way, deterministically and in the same order every time.
    """
    taken = {n.lower() for n in _reserved_names(c)}
    out: Dict[str, str] = {}
    for want in wanted:
        name = want
        n = 1
        while name.lower() in taken:
            n += 1
            name = f"{want}_{n}"
        taken.add(name.lower())
        out[want] = name
    return out


def _rst_edge(c: HandshakeContract) -> str:
    if c.reset_sync:
        return f"@(posedge {c.clock})"
    edge = "negedge" if c.reset_active_low else "posedge"
    return f"@(posedge {c.clock} or {edge} {c.reset})"


def _rst_test(c: HandshakeContract) -> str:
    return f"!{c.reset}" if c.reset_active_low else f"{c.reset}"


def _emit_elastic_stage(c: HandshakeContract) -> str:
    """Compose an elastic (backpressure-tolerant) stage from the contract.

    Every write to storage is qualified by an ACCEPTED transfer, so unaccepted
    data is never captured; upstream is back-pressured while no slot is free, so
    an accepted transfer is never dropped; and the held slot always drains before
    the skid slot, so accepted transfers never reorder.
    """
    w = c.width or 1
    rng = f"[{w - 1}:0] " if w > 1 else ""
    uv, ur, ud = c.up["valid"], c.up["ready"], c.up["data"]
    dv, dr, dd = c.down["valid"], c.down["ready"], c.down["data"]
    nm = _internals(c, "held_data", "held_valid", "skid_data", "skid_valid",
                    "up_fire", "dn_fire")
    hd, hv, sd, sv = (nm["held_data"], nm["held_valid"],
                      nm["skid_data"], nm["skid_valid"])
    uf, df = nm["up_fire"], nm["dn_fire"]
    hdr = (f"// {c.module}: elastic handshake stage composed from the stated\n"
           f"// acceptance contract (issue #2035, F6). Invariants held:\n"
           + "".join(f"//   - {i}\n" for i in HandshakeContract.INVARIANTS))
    if c.storage == "passthrough":
        return (hdr + f"// Storage: NONE - the input states a zero-latency path,\n"
                      f"// so no transfer may be captured at all.\n"
                f"module {c.module} (\n"
                f"    input  wire {rng}{ud},\n"
                f"    input  wire {uv},\n"
                f"    output wire {ur},\n"
                f"    output wire {rng}{dd},\n"
                f"    output wire {dv},\n"
                f"    input  wire {dr}\n"
                f");\n"
                f"    assign {dv} = {uv};\n"
                f"    assign {ur} = {dr};\n"
                f"    assign {dd} = {ud};\n"
                f"endmodule\n")
    return (hdr + f"// Storage: one held slot + one skid slot, so upstream is only\n"
                  f"// stalled when both are occupied.\n"
            f"module {c.module} (\n"
            f"    input  wire {c.clock},\n"
            f"    input  wire {c.reset},\n"
            f"    input  wire {rng}{ud},\n"
            f"    input  wire {uv},\n"
            f"    output wire {ur},\n"
            f"    output wire {rng}{dd},\n"
            f"    output wire {dv},\n"
            f"    input  wire {dr}\n"
            f");\n"
            f"    reg  {rng}{hd};\n"
            f"    reg        {hv};\n"
            f"    reg  {rng}{sd};\n"
            f"    reg        {sv};\n\n"
            f"    // ACCEPTANCE: a transfer happens iff valid && ready.\n"
            f"    wire {uf} = {uv} && {ur};\n"
            f"    wire {df} = {dv} && {dr};\n\n"
            f"    assign {ur} = !{sv};\n"
            f"    assign {dv} = {hv};\n"
            f"    assign {dd} = {hd};\n\n"
            f"    always {_rst_edge(c)} begin\n"
            f"        if ({_rst_test(c)}) begin\n"
            f"            {hv} <= 1'b0;\n"
            f"            {sv} <= 1'b0;\n"
            f"            {hd}  <= {w}'d0;\n"
            f"            {sd}  <= {w}'d0;\n"
            f"        end else if ({df} || !{hv}) begin\n"
            f"            if ({sv}) begin\n"
            f"                // ORDERING: the older skid entry drains first.\n"
            f"                {hd}  <= {sd};\n"
            f"                {hv} <= 1'b1;\n"
            f"                {sv} <= 1'b0;\n"
            f"            end else begin\n"
            f"                {hv} <= {uf};\n"
            f"                if ({uf}) {hd} <= {ud};\n"
            f"            end\n"
            f"        end else if ({uf}) begin\n"
            f"            // Stalled downstream: an ACCEPTED transfer still has a\n"
            f"            // slot, so it is never lost.\n"
            f"            {sd}  <= {ud};\n"
            f"            {sv} <= 1'b1;\n"
            f"        end\n"
            f"    end\n"
            f"endmodule\n")


def _emit_ratio_divider(c: HandshakeContract) -> str:
    """Compose an event-ratio divider from the contract.

    Consuming the current unit and counting a NEW input are the SAME cycle's
    work, never exclusive alternatives — which is why a unit ratio emits on
    every input instead of on every other one (issue #2035, F7).
    """
    n = c.ratio or 1
    cw = max(1, (n - 1).bit_length()) if n > 1 else 1
    iv, ov = c.up["valid"], c.down["valid"]
    idat, odat = c.up.get("data"), c.down.get("data")
    nm = _internals(c, "count", "consume", "emit_now")
    cnt, consume, emit_now = nm["count"], nm["consume"], nm["emit_now"]
    w = c.width or 1
    rng = f"[{w - 1}:0] " if w > 1 else ""
    ports = [f"    input  wire {c.clock},", f"    input  wire {c.reset},"]
    if idat:
        ports.append(f"    input  wire {rng}{idat},")
    ports.append(f"    input  wire {iv},")
    if odat:
        ports.append(f"    output reg  {rng}{odat},")
    ports.append(f"    output reg  {ov}")
    body_data_rst = f"            {odat}  <= {w}'d0;\n" if odat else ""
    body_data = (f"            if ({iv}) {odat} <= {idat};\n"
                 if (idat and odat) else "")
    return (f"// {c.module}: event-ratio divider composed from the stated\n"
            f"// contract (issue #2035, F7): one output event per {n} input\n"
            f"// event(s). Consume and capture are SIMULTANEOUS, so no input is\n"
            f"// skipped at a unit ratio.\n"
            f"module {c.module} #(\n"
            f"    parameter RATIO = {n}\n"
            f") (\n" + "\n".join(ports) + "\n);\n"
            f"    // Sized from RATIO itself: a counter sized from the ratio\n"
            f"    // stated in the description would silently wrap the moment a\n"
            f"    // caller overrode the parameter it is declared with.\n"
            f"    reg [$clog2(RATIO + 1) - 1:0] {cnt};\n\n"
            f"    // Both happen on the same cycle; neither excludes the other.\n"
            f"    wire {consume}  = {iv};\n"
            f"    wire {emit_now} = {iv} && ({cnt} == RATIO - 1);\n\n"
            f"    always {_rst_edge(c)} begin\n"
            f"        if ({_rst_test(c)}) begin\n"
            f"            {cnt} <= 0;\n"
            f"            {ov} <= 1'b0;\n" + body_data_rst +
            f"        end else begin\n"
            f"            {ov} <= {emit_now};\n" + body_data +
            f"            if ({consume})\n"
            f"                {cnt} <= {emit_now} ? 0 : ({cnt} + 1'b1);\n"
            f"        end\n"
            f"    end\n"
            f"endmodule\n")


def emit_from_contract(c: HandshakeContract) -> str:
    """The composed RTL for a fully resolved contract."""
    if c.unresolved:
        raise ValueError("contract is not fully stated: "
                         + "; ".join(c.unresolved))
    if c.kind == "elastic_stage":
        return _emit_elastic_stage(c)
    if c.kind == "ratio_divider":
        return _emit_ratio_divider(c)
    raise KeyError(f"unknown contract kind: {c.kind!r}")


def emit_scoreboard_tb(c: HandshakeContract) -> str:
    if c.kind == "elastic_stage" and c.storage == "skid":
        uv, ur, ud = c.up["valid"], c.up["ready"], c.up["data"]
        dv, dr, dd = c.down["valid"], c.down["ready"], c.down["data"]
        w = c.width or 1
        rng = f"[{w - 1}:0] " if w > 1 else ""
        rst_on = "1'b0" if c.reset_active_low else "1'b1"
        rst_off = "1'b1" if c.reset_active_low else "1'b0"
        tn = _internals(c, "q", "wr", "rd", "errors", "i")
        q, wr, rd, errors, i = (tn["q"], tn["wr"], tn["rd"], tn["errors"],
                                tn["i"])
        return (f"// Scoreboard TB for {c.module}: pushes a stream through random\n"
                f"// backpressure and checks the contract's four invariants.\n"
                f"`timescale 1ns/1ps\n"
                f"module tb_{c.module};\n"
                f"    reg {c.clock} = 1'b0; always #5 {c.clock} = ~{c.clock};\n"
                f"    reg {c.reset};\n"
                f"    reg {rng}{ud}; reg {uv}; wire {ur};\n"
                f"    wire {rng}{dd}; wire {dv}; reg {dr};\n"
                f"    {c.module} dut (.{c.clock}({c.clock}), .{c.reset}({c.reset}),\n"
                f"        .{ud}({ud}), .{uv}({uv}), .{ur}({ur}),\n"
                f"        .{dd}({dd}), .{dv}({dv}), .{dr}({dr}));\n"
                f"    reg [{w - 1}:0] {q} [0:1023];\n"
                f"    integer {wr} = 0, {rd} = 0, {errors} = 0, {i};\n"
                f"    always @(posedge {c.clock}) if ({rst_off} == {c.reset}) begin\n"
                f"        if ({uv} && {ur}) begin {q}[{wr}] = {ud}; {wr} = {wr} + 1; end\n"
                f"        if ({dv} && {dr}) begin\n"
                f"            if ({rd} >= {wr}) begin\n"
                f"                {errors} = {errors} + 1;\n"
                f"                $display(\"FAIL: output with no accepted input\");\n"
                f"            end else if ({dd} !== {q}[{rd}]) begin\n"
                f"                {errors} = {errors} + 1;\n"
                f"                $display(\"FAIL: got %0d expected %0d (order)\",\n"
                f"                         {dd}, {q}[{rd}]);\n"
                f"            end\n"
                f"            {rd} = {rd} + 1;\n"
                f"        end\n"
                f"    end\n"
                f"    initial begin\n"
                f"        {c.reset} = {rst_on}; {uv} = 0; {dr} = 0; {ud} = 0;\n"
                f"        @(posedge {c.clock}); @(posedge {c.clock});\n"
                f"        {c.reset} = {rst_off};\n"
                f"        for ({i} = 0; {i} < 200; {i} = {i} + 1) begin\n"
                f"            @(negedge {c.clock});\n"
                f"            {uv} = ($random % 3) != 0;\n"
                f"            {ud} = {i}[{w - 1}:0];\n"
                f"            {dr} = ($random % 2) != 0;\n"
                f"            @(posedge {c.clock});\n"
                f"            if ({uv} && {ur}) {ud} = {ud};\n"
                f"        end\n"
                f"        @(negedge {c.clock}); {uv} = 0; {dr} = 1;\n"
                f"        for ({i} = 0; {i} < 20; {i} = {i} + 1) @(posedge {c.clock});\n"
                f"        if ({wr} - {rd} != 0) begin\n"
                f"            {errors} = {errors} + 1;\n"
                f"            $display(\"FAIL: %0d accepted transfers lost\", {wr} - {rd});\n"
                f"        end\n"
                f"        // The contract says the producer is stalled only when no\n"
                f"        // slot is free, so with the consumer always ready every\n"
                f"        // offered word must be accepted on the cycle it is offered.\n"
                f"        {dr} = 1;\n"
                f"        for ({i} = 0; {i} < 32; {i} = {i} + 1) begin\n"
                f"            @(negedge {c.clock}); {uv} = 1; {ud} = {i}[{w - 1}:0];\n"
                f"            @(posedge {c.clock});\n"
                f"            if (!{ur}) begin\n"
                f"                {errors} = {errors} + 1;\n"
                f"                $display(\"FAIL: stalled at cycle %0d with a free slot\", {i});\n"
                f"            end\n"
                f"        end\n"
                f"        @(negedge {c.clock}); {uv} = 0;\n"
                f"        for ({i} = 0; {i} < 8; {i} = {i} + 1) @(posedge {c.clock});\n"
                f"        // A run that observed nothing is not a pass.\n"
                f"        if ({rd} < 32) begin\n"
                f"            {errors} = {errors} + 1;\n"
                f"            $display(\"FAIL: only %0d transfers observed\", {rd});\n"
                f"        end\n"
                f"        if ({errors} == 0) $display(\"PASS %0d transfers\", {rd});\n"
                f"        else $display(\"ERRORS %0d\", {errors});\n"
                f"        $finish;\n"
                f"    end\n"
                f"endmodule\n")
    if c.kind == "ratio_divider":
        iv, ov = c.up["valid"], c.down["valid"]
        n = c.ratio or 1
        rst_on = "1'b0" if c.reset_active_low else "1'b1"
        rst_off = "1'b1" if c.reset_active_low else "1'b0"
        idat, odat = c.up.get("data"), c.down.get("data")
        w = c.width or 1
        rng = f"[{w - 1}:0] " if w > 1 else ""
        tn = _internals(c, "n_in", "n_out", "i", "grp", "g_n", "g_i",
                        "seen", "data_errs")
        n_in, n_out, i = tn["n_in"], tn["n_out"], tn["i"]
        grp, g_n, g_i = tn["grp"], tn["g_n"], tn["g_i"]
        seen, data_errs = tn["seen"], tn["data_errs"]
        decl = f"    reg {rng}{idat}; wire {rng}{odat};\n" if (idat and odat) else ""
        conn = (f", .{idat}({idat}), .{odat}({odat})" if (idat and odat) else "")
        drive = f"        {idat} = {i}[{w - 1}:0];\n" if idat else ""
        pay_decl = ""
        pay_check = ""
        pay_record = ""
        pay_verdict = ""
        if idat and odat:
            pay_decl = (f"    reg [{w - 1}:0] {grp} [0:{max(n - 1, 0)}];\n"
                        f"    integer {g_n} = 0, {g_i}, {data_errs} = 0;\n"
                        f"    reg {seen};\n")
            pay_check = (
                f"        if ({ov}) begin\n"
                f"            {seen} = 1'b0;\n"
                f"            for ({g_i} = 0; {g_i} < {g_n}; {g_i} = {g_i} + 1)\n"
                f"                if ({odat} === {grp}[{g_i}]) {seen} = 1'b1;\n"
                f"            if (!{seen}) begin\n"
                f"                {data_errs} = {data_errs} + 1;\n"
                f"                $display(\"FAIL: output event carried %0d,"
                f" which no input of its group offered\", {odat});\n"
                f"            end\n"
                f"            {g_n} = 0;\n"
                f"        end\n")
            pay_record = (f"        if ({iv}) begin\n"
                          f"            if ({g_n} < {n}) {grp}[{g_n}] = {idat};\n"
                          f"            {g_n} = {g_n} + 1;\n"
                          f"        end\n")
            pay_verdict = (
                f"        else if ({data_errs} != 0)\n"
                f"            $display(\"FAIL: %0d output event(s) carried a"
                f" payload no input offered\", {data_errs});\n")
        return (f"// Ratio/latency TB for {c.module}: counts input events and\n"
                f"// output events and checks the stated {n}:1 ratio - the check\n"
                f"// that catches every-other-input being dropped - and checks\n"
                f"// that each output event carries a payload its own group of\n"
                f"// input events actually offered.\n"
                f"`timescale 1ns/1ps\n"
                f"module tb_{c.module};\n"
                f"    reg {c.clock} = 1'b0; always #5 {c.clock} = ~{c.clock};\n"
                f"    reg {c.reset}; reg {iv}; wire {ov};\n" + decl +
                f"    {c.module} dut (.{c.clock}({c.clock}), .{c.reset}({c.reset}),\n"
                f"        .{iv}({iv}), .{ov}({ov}){conn});\n"
                f"    integer {n_in} = 0, {n_out} = 0, {i};\n" + pay_decl +
                f"    always @(posedge {c.clock}) if ({c.reset} == {rst_off}) begin\n"
                f"        if ({iv}) {n_in}  = {n_in}  + 1;\n"
                f"        if ({ov}) {n_out} = {n_out} + 1;\n"
                # the group that produced THIS output is the inputs BEFORE this
                # cycle, so the check runs before this cycle's input is recorded
                + pay_check + pay_record +
                f"    end\n"
                f"    initial begin\n"
                f"        {c.reset} = {rst_on}; {iv} = 0;\n"
                f"        @(posedge {c.clock}); @(posedge {c.clock});\n"
                f"        {c.reset} = {rst_off};\n"
                f"        for ({i} = 0; {i} < 64; {i} = {i} + 1) begin\n"
                f"            @(negedge {c.clock}); {iv} = 1;\n" + drive +
                f"            @(posedge {c.clock});\n"
                f"        end\n"
                f"        @(negedge {c.clock}); {iv} = 0;\n"
                f"        for ({i} = 0; {i} < 4; {i} = {i} + 1) @(posedge {c.clock});\n"
                f"        if ({n_in} == 0) begin\n"
                f"            $display(\"FAIL: no input events were driven - vacuous\");\n"
                f"        end else if ({n_out} != {n_in} / {n})\n"
                f"            $display(\"FAIL: %0d in %0d out, expected %0d\","
                f" {n_in}, {n_out}, {n_in} / {n});\n" + pay_verdict +
                f"        else $display(\"PASS %0d in %0d out\", {n_in}, {n_out});\n"
                f"        $finish;\n"
                f"    end\n"
                f"endmodule\n")
    raise KeyError(f"no scoreboard for contract kind {c.kind!r}"
                   f"/storage {c.storage!r}")


# The two contract-composed families are shapes like any other, but they own no
# template: `emit_rtl` composes them from the contract the input states.
_CONTRACT_SHAPES = {
    "elastic_handshake_stage": "elastic_stage",
    "event_ratio_divider": "ratio_divider",
}


def _contract_shape(desc_text: str) -> Optional[str]:
    """The contract-composed shape this input fully states, or None.

    Fail-closed exactly like the template detectors: an input that states a
    handshake but leaves anything load-bearing unstated returns None, and the
    unstated names are available from `route_to_ai_reason`.
    """
    try:
        c = extract_handshake_contract(desc_text)
    except Exception:
        return None
    if c is None or c.kind is None or c.unresolved:
        return None
    for key, kind in _CONTRACT_SHAPES.items():
        if kind == c.kind:
            return key
    return None


def emit_rtl(shape: str, desc_text: str = "") -> str:
    if shape == "combinational_long_divider":
        contract = _combinational_divider_contract(desc_text)
        if contract is None:
            raise ValueError("combinational divider needs its input widths and quotient/remainder roles")
        return _emit_combinational_divider(contract)
    if shape == "odd_clock_divider" and desc_text:
        contract = _odd_clock_contract(desc_text)
        if contract is not None:
            # Reuse the topology; the public contract supplies identity/default
            # and which counter value the registered output describes.
            rtl = _TPL_ODD[re.search(r"(?m)^module\b", _TPL_ODD).start():]
            rtl = re.sub(r"(parameter\s+NUM_DIV\s*=\s*)\d+",
                         lambda m: m.group(1) + str(contract["default_divisor"]), rtl, count=1)
            width = contract["counter_width"]
            rtl = rtl.replace("[31:0] cnt1, cnt2", f"[{width - 1}:0] cnt1, cnt2")
            if contract["phase"] == "post":
                for counter, output in (("cnt1", "clk_div1"), ("cnt2", "clk_div2")):
                    rtl = rtl.replace(f"{output} <= 1'b0;", f"{output} <= 1'b1;")
                    rtl = rtl.replace(f"({counter} < (NUM_DIV / 2))",
                                      f"(({counter} + 32'd1) < (NUM_DIV / 2))")
                rtl = rtl.replace("Decode the CURRENT counter value.",
                                  "Decode the incremented or wrapped counter value.")
                rtl = rtl.replace("identical current-state rule", "identical source-declared phase")
            rtl = rtl.replace("32'd", f"{width}'d")
            names = {"clk": contract["ports"]["clock"],
                     "rst_n": contract["ports"]["reset"],
                     "clk_div": contract["ports"]["output"],
                     "NUM_DIV": contract["parameter"]}
            occupied = set(names.values()) | {contract["module"]}
            for internal in ("cnt1", "cnt2", "clk_div1", "clk_div2"):
                target = internal
                while target in occupied:
                    target = "_" + target
                names[internal] = target
                occupied.add(target)
            # One substitution pass also handles public names that happen to
            # equal a template's private register or another template port.
            rtl = re.sub(r"\b(?:" + "|".join(map(re.escape, names)) + r")\b",
                         lambda m: names[m.group(0)], rtl)
            rtl = re.sub(r"(?m)^module\s+\w+", "module " + contract["module"], rtl, count=1)
            return "// Source-declared dual-edge odd divider.\n" + rtl
        if _odd_declared_phase(desc_text) is not None:
            raise ValueError("odd divider phase contract is conflicting or incomplete")
    if shape == _UNSIGNED_DIVISION_SHAPE:
        contract, unresolved = _unsigned_division_observation(desc_text or "")
        if contract is None or unresolved:
            raise ValueError(f"{shape!r} needs its complete source contract: "
                             + ", ".join(unresolved))
        return _emit_unsigned_iterative_divider(contract)
    if shape in _CONTRACT_SHAPES:
        c = extract_handshake_contract(desc_text or "")
        if c is None or c.kind != _CONTRACT_SHAPES[shape]:
            raise ValueError(f"{shape!r} needs the design description it was "
                             f"detected from; none was supplied")
        return emit_from_contract(c)
    raise KeyError(f"unknown shape: {shape!r}")


def module_of_shape(shape: str, desc_text: str = "") -> str:
    stated = module_name_of(desc_text)
    if stated:
        return stated
    if shape == "odd_clock_divider" and desc_text:
        contract = _odd_clock_contract(desc_text)
        if contract is not None:
            return contract["module"]
    if shape == _UNSIGNED_DIVISION_SHAPE:
        contract, unresolved = _unsigned_division_observation(desc_text or "")
        if contract is None or unresolved:
            raise ValueError(f"{shape!r} needs its complete source contract")
        return contract["module"]
    if shape in _CONTRACT_SHAPES:
        return module_name_of(desc_text or "") or "chip_top"
    raise KeyError(f"unknown shape: {shape!r}")


# ======================================================================== desc I/O
def _read_project_desc(project_dir: Path) -> Tuple[str, str]:
    """Locate and return (desc_text, source). Search order per the CLI contract."""
    p = project_dir
    # 1) input/design_description.txt
    cand = p / "input" / "design_description.txt"
    if cand.exists():
        return cand.read_text(encoding="utf-8"), str(cand)
    # 2) input/*.txt
    idir = p / "input"
    if idir.is_dir():
        for f in sorted(idir.glob("*.txt")):
            return f.read_text(encoding="utf-8"), str(f)
    # also a top-level design_description.txt (common layout)
    cand = p / "design_description.txt"
    if cand.exists():
        return cand.read_text(encoding="utf-8"), str(cand)
    # 3) phase1/generated_docs/L*.json prose
    gd = p / "phase1" / "generated_docs"
    if gd.is_dir():
        blob = ""
        for f in sorted(gd.glob("L*.json")):
            text = f.read_text(encoding="utf-8")
            try:
                blob += json.dumps(json.loads(text), ensure_ascii=False) + "\n"
            except json.JSONDecodeError:
                blob += text + "\n"
        if blob.strip():
            return blob, str(gd)
    # 4) input_prompt/*
    ip = p / "input_prompt"
    if ip.is_dir():
        for f in sorted(ip.glob("*")):
            if f.is_file():
                return f.read_text(encoding="utf-8"), str(f)
    return "", ""


# ======================================================================== CLI
def declared_watchdog(project: Path) -> Optional[Dict]:
    """Explicit source-bound mapping only; never infer watchdog policy from prose.

    A bad present declaration is BLOCKING, not permission to guess a template.
    """
    from in_order_watchdog_synth import load_declared
    return load_declared(project)


def _emit_and_write(shape: str, out_path: Path, desc_text: str = "") -> str:
    rtl = emit_rtl(shape, desc_text)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if shape == _UNSIGNED_DIVISION_SHAPE:
        # Exclusive creation protects both CLI paths, including dangling
        # symlinks and an output created after detection. Never follow or
        # truncate an occupied source-bound candidate destination.
        with out_path.open("x", encoding="utf-8") as output:
            output.write(rtl)
    else:
        out_path.write_text(rtl)
    return str(out_path)


def _source_contract_metadata(shape: str, desc_text: str) -> Dict:
    """JSON-safe provenance for a composed source-bound shape."""
    if shape == "odd_clock_divider":
        contract = _odd_clock_contract(desc_text)
        if contract is not None:
            return {"source_sha256": contract["source_sha256"],
                    "clock_phase_contract": {key: contract[key] for key in (
                        "phase", "default_divisor", "module", "ports", "parameter")}}
        return {}
    if shape != _UNSIGNED_DIVISION_SHAPE:
        return {}
    contract, unresolved = _unsigned_division_observation(desc_text)
    if contract is None or unresolved:
        raise ValueError("unsigned divider source contract is incomplete")
    return {
        "source_sha256": contract["source_sha256"],
        "contract": {
            "interface": {k: contract[k] for k in (
                "clock", "reset", "start", "dividend", "divisor",
                "quotient", "remainder", "valid")},
            "width": contract["width"],
            "domain": "unsigned_nonzero_dividend_ge_divisor",
            "reset": "active_low_asynchronous_clears_outputs",
            "request": "one_cycle_start_latched_operands",
            "latency": {"power_of_two_cycles": "WIDTH",
                        "otherwise_cycles": "WIDTH+1",
                        "resolved_cycles": contract["latency"],
                        "no_input_only_cycle": True},
            "quotes": contract["quotes"],
        },
    }


def _write_project_candidate(project: Path, module: str, rtl: str) -> Path:
    # Open each component relative to its held parent, never through a link.
    # O_EXCL preserves occupied destinations, including dangling links.
    out = project / "phase2/stage1/rtl" / (module + ".v")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = os.open(project, flags)
        stack.callback(os.close, parent)
        for name in ("phase2", "stage1", "rtl"):
            try:
                child = os.open(name, flags, dir_fd=parent)
            except FileNotFoundError:
                try:
                    os.mkdir(name, dir_fd=parent)
                except FileExistsError:
                    pass
                child = os.open(name, flags, dir_fd=parent)
            stack.callback(os.close, child)
            parent = child
        try:
            fd = os.open(out.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                         0o666, dir_fd=parent)
        except FileExistsError as exc:
            raise FileExistsError(exc.errno, exc.strerror, str(out)) from exc
        with os.fdopen(fd, "w", encoding="utf-8") as destination:
            destination.write(rtl)
    return out


def _publish_source_bound_project(project: Path, desc: str, source: str) -> Dict:
    shape = _UNSIGNED_DIVISION_SHAPE
    module = module_of_shape(shape, desc)
    rtl = emit_rtl(shape, desc)
    metadata = _source_contract_metadata(shape, desc)
    if _read_project_desc(project) != (desc, source):
        raise ValueError("held project description changed before publication")
    out = _write_project_candidate(project, module, rtl)
    return {"verdict": "EMIT", "shape": shape, "module": module,
            "written": str(out), **metadata}


def _publish_declared_watchdog(project: Path) -> Dict:
    from in_order_watchdog_synth import load_declared

    input_dir = project / "input"
    population = set(input_dir.rglob("*"))
    watchdog = declared_watchdog(project)
    if (watchdog is None or set(input_dir.rglob("*")) != population
            or load_declared(project) != watchdog):
        raise ValueError("watchdog input changed before publication")
    out = _write_project_candidate(project, watchdog["module"], watchdog["rtl"])
    return {"verdict": "EMIT", "written": str(out),
            **{key: value for key, value in watchdog.items() if key != "rtl"}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("project", nargs="?", help="project directory")
    ap.add_argument("--emit", action="store_true",
                    help="write phase2/stage1/rtl/<module>.v on EMIT")
    ap.add_argument("--from-desc", dest="from_desc",
                    help="direct mode: detect from this design_description.txt")
    ap.add_argument("--out", dest="out",
                    help="direct mode: RTL output file")
    a = ap.parse_args(argv)

    # ---- direct mode -------------------------------------------------------
    if a.from_desc:
        try:
            desc = Path(a.from_desc).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            print(json.dumps({"verdict": "REFUSED", "reason": "DESCRIPTION_INVALID_UTF8",
                              "source": a.from_desc}))
            return 2
        shape = detect_shape(desc)
        if shape is None:
            print(json.dumps({"verdict": "DEFER", "shape": None,
                              "module": module_name_of(desc),
                              "defer_reason": route_to_ai_reason(desc)}))
            return 2
        module = module_of_shape(shape, desc)
        written = None
        if a.out:
            try:
                written = _emit_and_write(shape, Path(a.out), desc)
            except FileExistsError:
                print(json.dumps({"verdict": "REFUSED", "shape": shape,
                                  "module": module,
                                  "reason": "occupied output preserved"}))
                return 2
        result = {"verdict": "EMIT", "shape": shape,
                  "module": module, "written": written}
        result.update(_source_contract_metadata(shape, desc))
        print(json.dumps(result))
        return 0

    # ---- project mode ------------------------------------------------------
    if not a.project:
        ap.error("either <project_dir> or --from-desc is required")
    proj = Path(a.project).resolve()
    try:
        contract = proj / "input/in_order_watchdog.json"
        if a.emit and (contract.exists() or contract.is_symlink()):
            print(json.dumps(_publish_declared_watchdog(proj)))
            return 0
        watchdog = declared_watchdog(proj)
        if watchdog is not None:
            written = None
            print(json.dumps({"verdict": "EMIT", "written": written,
                              **{k: v for k, v in watchdog.items() if k != "rtl"}}))
            return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(json.dumps({"verdict": "REFUSED", "shape": "in_order_watchdog",
                          "reason": "WATCHDOG_CONTRACT_REFUSED: " + str(exc)}))
        return 2
    try:
        desc, _src = _read_project_desc(proj)
    except UnicodeDecodeError:
        print(json.dumps({"verdict": "REFUSED", "reason": "DESCRIPTION_INVALID_UTF8"}))
        return 2
    shape = detect_shape(desc)
    if shape is None:
        print(json.dumps({"verdict": "DEFER", "shape": None,
                          "module": module_name_of(desc),
                          "defer_reason": route_to_ai_reason(desc)}))
        return 2
    if a.emit and shape == _UNSIGNED_DIVISION_SHAPE:
        try:
            print(json.dumps(_publish_source_bound_project(proj, desc, _src)))
            return 0
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            reason = "SOURCE_BOUND_PROJECT_REFUSED: " + str(exc)
            print(json.dumps({"verdict": "REFUSED", "shape": shape,
                              "module": module_name_of(desc),
                              "reason": reason}))
            return 2
    module = module_of_shape(shape, desc)
    written = None
    if a.emit:
        try:
            written = _emit_and_write(
                shape, proj / "phase2" / "stage1" / "rtl" / f"{module}.v", desc)
        except FileExistsError:
            print(json.dumps({"verdict": "REFUSED", "shape": shape,
                              "module": module,
                              "reason": "occupied output preserved"}))
            return 2
    result = {"verdict": "EMIT", "shape": shape,
              "module": module, "written": written}
    result.update(_source_contract_metadata(shape, desc))
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
