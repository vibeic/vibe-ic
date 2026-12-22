#!/usr/bin/env python3
"""Resolve the signoff inputs a physical delivery is judged against.

Operating voltage and temperature, package, ESD and latch-up targets, test
requirements, lifetime and power budget come from the design input. For each
input listed in ``flow/rtl_conventions.json#signoff_inputs`` this program
reports, in precedence order:

  ANSWERED    the owner answered the IC expert's question
              (input/step_0_5ic_answers.json answers.signoff_inputs.<name>)
  STATED      the design documents state it (cited by document and line)
  CONVENTION  the documents are silent and the table lists a recognized
              industry convention (reported with its source)
  QUESTION    nothing applies; the IC expert asks the table's question

Only physical delivery asks: inputs name the routes (ic, ip) they apply to.
A consumer step whose input is a QUESTION reports NOT_MEASURED naming the
missing declaration; nothing is defaulted.

    python3 signoff_inputs.py <project> --route ic|ip [--out FILE]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

TABLE = _HERE.parent / "flow" / "rtl_conventions.json"
ANSWERS_REL = "input/step_0_5ic_answers.json"
DECLARED = {"ANSWERED", "STATED", "CONVENTION"}
_DOC_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".adoc"}
_NUM = r"[+-]?\d+(?:\.\d+)?"

# Coverage rows: the fault model each consumer row grades.
_ROW_FAULT_MODEL = {
    "final_test_patterns_and_test_activity": "stuck_at",
    "early_transition_atpg": "transition",
    "path_delay_atpg": "path_delay",
    "small_delay_defect_atpg": "small_delay",
}
# An explicit statement that no budget applies is a declaration, not silence.
_NO_BUDGET = r"\bno\s+(?:[\w-]+\s+){0,2}budget\b|\bwithout\s+(?:a\s+)?budget\b|\bnot\s+budgeted\b"
# A stated range names its limits: minimum/maximum, a span or a tolerance.
_RANGE = r"\b(?:min(?:imum)?|max(?:imum)?|range|tolerance|between)\b|±|\+/-|\d\s*%|\d\s*V?\s*(?:to|–|—|\.\.)\s*\d"
_NEGATION = r"\b(?:no|not|without|none)\b|不(?:需|要求|指定)|無"
# A statement of an IO supply (and not of the core) declares those rails by name for the
# per-rail maximum; it is not the chip's operating supply range. A sentence that only mentions
# I/O in passing ("the I/O pads share VDD") stays an operating-range sentence.
_IO_SUPPLY = r"\bI/?O\s+suppl(?:y|ies)\b"
_CORE = r"\bcore\b"


def _io_only(text: str) -> bool:
    return bool(re.search(_IO_SUPPLY, text, re.I)) and not re.search(_CORE, text, re.I)


def table() -> dict:
    return json.loads(TABLE.read_text())["signoff_inputs"]


def _documents(project: Path) -> list[Path]:
    root = project / "input" / "docs"
    found = sorted(p for p in root.rglob("*") if p.is_file()
                   and p.suffix.lower() in _DOC_SUFFIXES) if root.is_dir() else []
    prompt = project / "input" / "phase1_prompt.md"
    if prompt.is_file() and not any(p.read_bytes() == prompt.read_bytes() for p in found):
        found.append(prompt)
    return found


def sentences(project: Path):
    """Yield (document, first line, sentence, paragraph): paragraphs joined, split at full stops."""
    for path in _documents(project):
        rel = path.relative_to(project).as_posix()
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        block, start = [], 0
        for number, line in enumerate([*lines, ""], 1):
            table_row = line.lstrip().startswith("|")
            if line.strip() and not table_row:
                if not block:
                    start = number
                block.append((number, line.strip()))
                continue
            if block:
                text, offsets = "", []
                for row, part in block:
                    offsets.append((len(text), row))
                    text += part + " "
                for match in re.finditer(r".+?(?:[.。!?](?=\s|$)|$)", text):
                    begin = match.start() + len(match.group(0)) - len(match.group(0).lstrip())
                    row = max(r for offset, r in offsets if offset <= begin)
                    if match.group(0).strip():
                        yield rel, row, match.group(0).strip(), text
                block = []
            if table_row:
                yield rel, number, line.strip(), line.strip()


def _cite(document, line, text):
    return {"document": document, "line": line, "text": text[:400]}


def _scan(project: Path, pattern: str, *, require: str | None = None,
          exclude: str | None = None, paragraph: bool = False) -> list[dict]:
    """Sentences matching ``pattern``; ``require`` is sought in the sentence or, with
    ``paragraph``, anywhere in its paragraph."""
    hits = []
    for document, line, text, block in sentences(project):
        if (re.search(pattern, text, re.I)
                and (require is None or re.search(require, block if paragraph else text, re.I))
                and (exclude is None or not re.search(exclude, text, re.I))):
            hits.append(_cite(document, line, text))
    return hits


def _electrical(project: Path, kind: str) -> list[dict]:
    from spec_electrical_extract import extract
    hits = []
    for document, line, text, _ in sentences(project):
        for item in extract(text):
            if item.get("kind") == kind:
                value = {key: item[key] for key in ("value", "lo", "hi", "unit") if item.get(key) is not None}
                hits.append({**_cite(document, line, text), "value": value})
    return hits


def _l_doc_field(project: Path, code: str, field: str, *, nested_only=False):
    from l_doc_consumer_contract import load_l_doc
    path, doc = load_l_doc(project, code)
    if not isinstance(doc, dict):
        return None, None
    fields = doc.get("fields")
    if not isinstance(fields, dict):
        if nested_only:
            return None, None
        fields = doc
    value = fields.get(field)
    if value in (None, "", [], {}):
        return None, None
    return value, f"{Path(path).relative_to(project).as_posix() if path else code}#/{field}"


def _stated(project: Path, name: str) -> tuple[object, list[dict]]:
    """Return (value, citations) the design documents state for one input."""
    if name == "operating_supply_voltage_range":
        hits = [hit for hit in _electrical(project, "supply_voltage") if not _io_only(hit["text"])]
        ranges = [hit for hit in hits if re.search(_RANGE, hit["text"], re.I)
                  and len({hit2["value"].get("value") for hit2 in hits if hit2["text"] == hit["text"]}) > 1]
        # A lone nominal supply is not an operating range: it is offered with the question.
        return ([hit["value"] for hit in ranges], ranges) if ranges else (None, hits)
    if name == "operating_temperature_range":
        value, where = _l_doc_field(project, "L25", "temp_range")
        if value is not None:
            return value, [{"document": where}]
        hits = _electrical(project, "temperature_range")
        return ([hit["value"] for hit in hits], hits) if hits else (None, [])
    if name == "package_type":
        value, where = _l_doc_field(project, "L1", "package_info")
        if isinstance(value, dict) and value.get("package_type"):
            return value, [{"document": where}]
        provider = project / "input/submission_template/provider_target.json"
        try:
            packaging = (json.loads(provider.read_text()).get("technical_target") or {}).get("packaging")
        except (OSError, ValueError, AttributeError):
            packaging = None
        if isinstance(packaging, str) and packaging.strip():
            return packaging, [{"document": "input/submission_template/provider_target.json",
                                "pointer": "#/technical_target/packaging"}]
        hits = _scan(project, r"\b(?:QFN|QFP|LQFP|TQFP|BGA|CSP|WLCSP|SOIC|SOP|TSSOP|DIP|PLCC|LGA|"
                              r"chip[- ]on[- ]board|bare[- ]die)\b|\bCoB\b",
                     exclude=_NEGATION)
        return (None, []) if not hits else ([hit["text"] for hit in hits], hits)
    if name == "package_pin_bond_map":
        hits = _scan(project, r"\bpackage\s+pins?\b", require=r"\bbonds?\b|\bbond\s+(?:map|pad)|\|")
        # A bare die has no package pins: "each ... bonds at its own pad on the bare die" is its bond map.
        hits = hits or _scan(
            project, r"\bbond\s+map\s*:(?=.*\bbare\s+die\b).*\beach\b.*\bbonds\s+(?:at|to)\s+its\s+own\s+(?:\w+\s+)?pad\b",
            exclude=r"\b(?:no|not|none|never|neither|nor|cannot|without|except|unless|if|may|might|could|should|"
                    r"TB[DCA]|open|undecided|undefined|unassigned|unknown|pending|later|to\s+be)\b|n't\b|\?")
        return (None, []) if not hits else ({"rows": len(hits)}, hits)
    if name == "esd_targets":
        value, hits = {}, []
        for key, model in (("hbm_v", r"\bHBM\b|human[- ]body"), ("cdm_v", r"\bCDM\b|charged[- ]device")):
            for hit in _scan(project, rf"(?:{model})[^|]{{0,80}}?(?:±\s*)?{_NUM}\s*k?V\b"):
                number = re.search(rf"(?:{model})[^|]{{0,80}}?(?:±\s*)?({_NUM})\s*(k?)V\b", hit["text"], re.I)
                if number and key not in value:
                    value[key] = float(number[1]) * (1000 if number[2] else 1)
                    hits.append(hit)
        return (value, hits) if value else (None, [])
    if name == "latch_up_target":
        hits = _scan(project, rf"latch[- ]?up[^|]{{0,80}}?{_NUM}\s*mA\b|\bJESD\s*78")
        return (None, []) if not hits else ([hit["text"] for hit in hits], hits)
    if name == "iddq_requirement":
        hits = _scan(project, r"\bI_?DDQ\b")
        return (None, []) if not hits else ([hit["text"] for hit in hits], hits)
    if name == "test_time_budget":
        hits = _scan(project, rf"(?:test(?:er)?[- ]time)[^|]{{0,60}}?{_NUM}\s*(?:ms|s|sec(?:onds?)?|us|µs)\b")
        if not hits:
            hits = _scan(project, _NO_BUDGET, require=r"test(?:er)?[- ]time")
            return (None, []) if not hits else ("no_budget_stated", hits)
        return [hit["text"] for hit in hits], hits
    if name == "lifetime_target":
        value, where = _l_doc_field(project, "L25", "mission_profile")
        if value is not None:
            return value, [{"document": where}]
        hits = _scan(project, rf"(?:lifetime|service\s+life|operating\s+life|mission\s+life|壽命)"
                              rf"[^|]{{0,60}}?{_NUM}\s*(?:years?|yrs?|hours?|h|年)\b")
        return (None, []) if not hits else ([hit["text"] for hit in hits], hits)
    if name == "dft_intent":
        from l20_dft_scan_topology_extract import extract_dft_scan_topology
        from l_doc_consumer_contract import load_l_doc
        _, l20 = load_l_doc(project, "L20")
        fields = (l20.get("fields") if isinstance((l20 or {}).get("fields"), dict) else l20) or {}
        where = [{"document": "phase1/generated_docs/L20#/fields"}]
        if fields.get("dft_intent_status") == "PLANNED_UNMEASURED":
            return "planned_unmeasured", where
        # The Phase-1 L20 layer is the typed declaration the flow selects DFT rows from.
        if fields.get("scan_required") is True or fields.get("scan_chains") or fields.get("dft_intent_status") == "REQUIRED":
            return "scan_required", where
        if fields.get("dft_intent_status") == "NOT_REQUIRED":
            return "no_dft", where
        found = extract_dft_scan_topology(project) or {}
        value = {"REQUIRED": "scan_required", "NOT_REQUIRED": "no_dft"}.get(found.get("dft_intent_status"))
        cited = [{**record["source"], "text": record["literal"][:400]} for record in found.get("dft_intent_evidence", [])]
        return (value, cited) if value else (None, cited)
    if name == "power_budget":
        from flow_config import declared_power_checks
        bounds = [check for check in declared_power_checks(project)
                  if isinstance(check.get("limit"), dict) and check["limit"]]
        if not bounds:
            hits = _scan(project, _NO_BUDGET, require=r"\bpower\b")
            return (None, []) if not hits else ("no_budget_stated", hits)
        return ([{key: str(value) for key, value in check["limit"].items()} for check in bounds],
                [check["source"] for check in bounds])
    raise KeyError(name)


_UNIT_V = {"v": 1.0, "mv": 0.001}
_MAX_TEXT = (
    # "maximum 5.50 V", "max: 1.98 V", "Vmax = 3.63 V"
    rf"\b(?:V_?)?max(?:imum)?\b[^\d;]{{0,12}}?({_NUM})\s*(mV|V)\b",
    # "4.50 V to 5.50 V", "1.62-1.98 V"
    rf"{_NUM}\s*(?:mV|V)?\s*(?:to|–|—|-|\.\.)\s*({_NUM})\s*(mV|V)\b",
)
_TOLERANCE = rf"({_NUM})\s*(mV|V)\s*(?:±|\+/-)\s*({_NUM})\s*(%|mV|V)"


def _explicit_maxima(text: str) -> set[float]:
    """Explicitly stated maximum supply voltages in one clause, in volts: a maximum,
    the upper end of a range, or a nominal with its tolerance. A nominal alone is none."""
    found = {round(float(m[1]) * _UNIT_V[m[2].lower()], 6)
             for pattern in _MAX_TEXT for m in re.finditer(pattern, text, re.I)}
    for m in re.finditer(_TOLERANCE, text, re.I):
        nominal = float(m[1]) * _UNIT_V[m[2].lower()]
        tol = float(m[3])
        found.add(round(nominal * (1 + tol / 100) if m[4] == "%" else nominal + tol * _UNIT_V[m[4].lower()], 6))
    return found


def _names(rail: str, text: str) -> bool:
    """True when the text names the complete native rail: one whole token equal to it.
    Tokens end only at spaces, commas, semicolons, brackets or quotes, or a sentence's
    final full stop or colon; VDD-IO, VDD.IO and VDDX are other rails than VDD."""
    tokens = {token.rstrip(".:") for token in re.findall(r"[^\s,;()'\"`*]+", text)}
    return rail in tokens or rail.lstrip("/") in tokens


def _names_pin(rail: str, text: str) -> bool:
    """True when the rail is an instance-pin net ("/u_pad/VDDIO_Q": the layout labels no
    net name, so the extractor names the net by an instance pin) and the text names that pin."""
    path = rail.strip("/")
    return "/" in path and _names(path.rsplit("/", 1)[1], text)


def _answer_bindings(value, rails) -> list[tuple[str, set[float], str]]:
    """(rail, explicit maxima, where) for each rail an owner answer names."""
    if isinstance(value, str):
        return [(rail, _explicit_maxima(clause), clause) for clause in re.split(r";|\n", value)
                for rail in rails if _names(rail, clause)]
    if isinstance(value, list):
        return [found for item in value for found in _answer_bindings(item, rails)]
    if not isinstance(value, dict):
        return []
    named = value.get("rail") or value.get("supply") or value.get("net") or value.get("name")
    if isinstance(named, str):
        scale = _UNIT_V.get(str(value.get("unit") or "V").lower())
        maxima = {round(float(value[key]) * scale, 6) for key in ("max", "maximum", "hi")
                  if scale and isinstance(value.get(key), (int, float))}
        return [(rail, maxima, f"answer rail {named}") for rail in rails if _names(rail, named)]
    found = []
    for key, item in value.items():
        for rail in rails:
            if _names(rail, str(key)):
                inner = item if not isinstance(item, dict) else {**item, "rail": str(key)}
                found += _answer_bindings(inner if isinstance(inner, dict) else f"{key} {inner}", [rail])
    return found


def declared_supply_maxima(project, rails: dict) -> tuple[dict | None, dict]:
    """Bind each supply rail, by the name the documents or the owner's answer give it, to
    its own explicitly declared maximum. Returns (maxima, record) or (None, record).
    A rail the extractor named by an instance pin is named in the documents by that pin.

    A rail no declaration names, or named without an explicit maximum, or named with two
    different maxima, is NOT_MEASURED, and so is the whole set. A nominal voltage is never
    taken as a maximum and no rail is matched by its voltage."""
    record = {"rails": {rail: {"nominal_v": volts} for rail, volts in rails.items()}}
    if project is None:
        return None, {**record, "not_measured": "no design directory"}
    if not rails:
        return None, {**record, "not_measured": "the CVC power file declares no supply rail"}
    declared = resolve(Path(project), "ic")["inputs"].get("operating_supply_voltage_range") or {}
    record["declaration"] = declared.get("status")
    if declared.get("status") not in ("STATED", "ANSWERED"):
        return None, {**record, "not_measured": "operating_supply_voltage_range is not declared"
                      + (f": {declared['question']}" if declared.get("question") else "")}
    bindings = []
    if declared["status"] == "STATED":
        seen = set()
        io_rails = [hit for hit in _electrical(Path(project), "supply_voltage") if _io_only(hit["text"])]
        for cited in [*declared.get("citations", []), *io_rails]:
            key = (cited.get("document"), cited.get("line"), cited.get("text"))
            if key in seen:
                continue
            seen.add(key)
            where = {"document": key[0], "line": key[1], "text": key[2]}
            for clause in (key[2] or "").split(";"):
                maxima = _explicit_maxima(clause)
                # An instance-pin net is bound by its pin name only to a maximum not below its own
                # nominal: a lower one would understate the rail rather than bound it.
                bindings += [(rail, maxima, where) for rail in rails if _names(rail, clause)
                             or (_names_pin(rail, clause) and maxima and min(maxima) >= rails[rail])]
    else:
        bindings = [(rail, maxima, {"answer": where}) for rail, maxima, where
                    in _answer_bindings(declared.get("value"), rails)]
    problems = []
    for rail, entry in record["rails"].items():
        mine = [(maxima, where) for name, maxima, where in bindings if name == rail]
        values = {value for maxima, _ in mine for value in maxima}
        if len(values) == 1:
            entry.update(declared_max_v=values.pop(),
                         citation=next(where for maxima, where in mine if maxima))
            continue
        entry["not_measured"] = ("no declaration names this rail" if not mine
                                 else "named without an explicit maximum" if not values
                                 else f"named with different maxima {sorted(values)}")
        entry["citations"] = [where for _, where in mine]
        problems.append(f"{rail}: {entry['not_measured']}")
    if problems:
        return None, {**record, "not_measured": "; ".join(problems)}
    return {rail: entry["declared_max_v"] for rail, entry in record["rails"].items()}, record


def _answer(project: Path, name: str):
    try:
        answers = json.loads((project / ANSWERS_REL).read_text())
    except (OSError, ValueError):
        return None
    value = ((answers.get("answers") or {}).get("signoff_inputs") or {}).get(name)
    who = (answers.get("answer_provenance") or {}).get("signoff_inputs." + name) or {}
    citation = who.get("citation")
    if (value is None or who.get("answered_by") not in {"owner", "user"}
            or not isinstance(citation, str) or not citation.strip()):
        return None
    return {"value": value, "answered_by": who["answered_by"], "citation": citation}


def answered_dft_intent(project: Path):
    """The owner's answered DFT intent, which decides DFT row selection over prose reading."""
    answer = _answer(Path(project), "dft_intent")
    value = answer["value"] if answer else None
    return value if value in table()["inputs"]["dft_intent"]["values"] else None


_AUTOMOTIVE = r"\bautomotive\b|\bAEC-?Q100\b(?!-\d)"


def _coverage_convention(project, entry):
    """The listed convention for silent fault models: (values, record) or (None, reason)."""
    convention = entry.get("convention")
    if not isinstance(convention, dict):
        return None, None
    answer = _answer(project, "dft_intent")
    intent = answer["value"] if answer else _stated(project, "dft_intent")[0]
    if intent == "scan_required" and _scan(project, _AUTOMOTIVE, exclude=_NEGATION):
        intent = "scan_required_automotive"
    values = (convention.get("value") or {}).get(intent)
    if not isinstance(values, dict):
        return None, None
    record = {"dft_intent": intent, "condition": convention.get("condition"), "source": convention.get("source"),
              "table": "flow/rtl_conventions.json#signoff_inputs/inputs/fault_coverage_targets/convention"}
    note = (convention.get("release_note") or {}).get(intent)
    if note:
        record["release_note"] = note
    return values, record


def _production_coverage(project, entry):
    answer = _answer(project, "fault_coverage_targets")
    owner = answer["value"] if answer and isinstance(answer["value"], dict) else {}
    typed, source = _l_doc_field(project, "L24", "fault_coverage_targets", nested_only=True)
    typed = typed if isinstance(typed, dict) else {}
    values, citations, pending, conventional = {}, [], {}, {}
    silent = convention = None
    for model in _ROW_FAULT_MODEL.values():
        declaration = typed.get(model)
        if model in owner:
            declaration = owner[model]
            if not isinstance(declaration, dict):
                declaration = ({"declaration": "EXPLICIT_NONE"} if declaration == "none_stated"
                               else {"declaration": "STATED", "value": declaration})
            evidence = [{"document": ANSWERS_REL, "text": answer["citation"]}]
        else:
            evidence = (declaration.get("citations", [{"document": source}])
                        if isinstance(declaration, dict) else [])
        item = declaration if isinstance(declaration, dict) else {}
        status, value = item.get("declaration"), item.get("value")
        if status in ("EXPLICIT_NONE", "NOT_THIS_DELIVERY"):
            values[model] = "none_stated"
        elif status == "STATED" and type(value) in (int, float) and 0 <= value <= 100:
            values[model] = value
        else:
            from l24_fault_coverage import DEFAULT_QUESTION, mentioned_models
            # Only a model the Phase-1 reader recorded as an open, uncited question with its own
            # default wording (no expert question) can be silent.
            unread = (status == "QUESTION" and not item.get("citations")
                      and item.get("question") == DEFAULT_QUESTION.format(model=model) and model not in owner)
            if unread and silent is None:
                silent = set(_ROW_FAULT_MODEL.values()) - mentioned_models(project)
                convention = _coverage_convention(project, entry)
            if unread and model in silent and convention[0] and model in convention[0]:
                values[model] = convention[0][model]
                observation = ((entry.get("convention") or {}).get("observations") or {}).get(model)
                conventional[model] = {**convention[1], **({"observation": observation} if observation else {})}
                continue
            pending[model] = {
                "question": item.get("question") or f"production coverage declaration not recorded for {model}",
                "citations": evidence,
            }
            continue
        citations.extend({**cite, "model": model, "declaration": status} for cite in evidence)

    status = ("QUESTION" if pending else "ANSWERED" if owner else "CONVENTION" if conventional
              and not citations else "STATED")
    record = {"status": status, "value": values, "citations": citations, "pending_models": pending}
    if conventional:
        record["convention_models"] = conventional
    if answer:
        record.update({key: value for key, value in answer.items() if key != "value"})
    if pending:
        record["question"] = entry["question"]
    return record


def resolve(project: Path, route: str, *, only=None) -> dict:
    """Resolve every signoff input for one physical route (``ic`` or ``ip``)."""
    project = Path(project)
    spec = table()
    records = {}
    for name, entry in spec["inputs"].items():
        if only is not None and name not in only:
            continue
        if route not in entry["routes"]:
            records[name] = {"status": "NOT_APPLICABLE",
                             "reason": f"Not an input of the {route} route; routes: {', '.join(entry['routes'])}."}
            continue
        if name == "fault_coverage_targets":
            records[name] = {**_production_coverage(project, entry), "consumers": entry["consumers"]}
            continue
        answer = _answer(project, name)
        if answer:
            records[name] = {"status": "ANSWERED", **answer}
            continue
        value, citations = _stated(project, name)
        if value is not None:
            records[name] = {"status": "STATED", "value": value, "citations": citations}
        elif entry.get("convention"):
            convention = entry["convention"]
            records[name] = {"status": "CONVENTION", "value": convention["value"],
                             "condition": convention["condition"], "source": convention["source"],
                             "table": "flow/rtl_conventions.json#signoff_inputs/inputs/" + name}
        else:
            records[name] = {"status": "QUESTION", "question": entry["question"]}
            if citations:
                records[name]["offered"] = citations
        records[name]["consumers"] = entry["consumers"]
    counts = {status: sum(1 for record in records.values() if record["status"] == status)
              for status in ("ANSWERED", "STATED", "CONVENTION", "QUESTION", "NOT_APPLICABLE")}
    return {"schema": "vibe-ic/signoff_inputs/1", "route": route, "inputs": records, "counts": counts,
            "questions": [{"input": name, "question": record["question"]}
                          for name, record in records.items() if record["status"] == "QUESTION"]}


def missing_declaration_checks(project: Path, row: str, route: str | None) -> tuple[list, list]:
    """Checks (NOT_MEASURED) for unresolved inputs of one consumer row, and observations.

    Declared inputs are returned as observations with their status and source,
    so a convention is disclosed on every step that uses it.
    """
    if route not in {"ic", "ip"}:
        return [], []
    spec = table()["inputs"]
    if not any(row in entry["consumers"] for entry in spec.values()):
        return [], []
    record = resolve(project, route)["inputs"]
    checks, observations = [], []
    for name, entry in spec.items():
        if row not in entry["consumers"] or record[name]["status"] == "NOT_APPLICABLE":
            continue
        item = record[name]
        if name == "fault_coverage_targets":
            model = _ROW_FAULT_MODEL[row]
            if model in item.get("convention_models", {}):
                applied = item["convention_models"][model]
                item = {"status": "CONVENTION", "value": {model: item["value"][model]},
                        **{key: applied[key] for key in ("source", "condition", "release_note", "observation", "dft_intent")
                           if key in applied}}
            elif model in item["value"]:
                item = {**item, "status": "ANSWERED" if item.get("answered_by") else "STATED"}
            else:
                item = {"status": "QUESTION", "question": item["pending_models"][model]["question"]}
        if item["status"] in DECLARED:
            observations.append({"metric": "signoff_input:" + name, "status": "OBSERVED",
                                 "declaration_status": item["status"], "value": item.get("value"),
                                 **{key: item[key] for key in ("citations", "source", "citation", "condition",
                                                                "release_note", "observation", "dft_intent")
                                    if key in item}})
            continue
        if entry.get("absent_observation"):
            # The consumer judges native results against the PDK's own limits; silence is reported.
            observations.append({"metric": "signoff_input:" + name, "status": "OBSERVED",
                                 "declaration_status": "NOT_STATED", "value": None,
                                 "reason": entry["absent_observation"]})
            continue
        checks.append({"metric": "signoff_input:" + name, "operator": "within_declared_bounds",
                       "limit": None, "when": "always",
                       "source": {"file": "flow/rtl_conventions.json", "pointer": "#/signoff_inputs/inputs/" + name},
                       "missing": (f"Missing declaration {name}: the design documents do not state it, "
                                   f"no recognized convention applies and no answer is recorded. "
                                   f"Question: {item['question']}")})
    return checks, observations


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("project", type=Path)
    parser.add_argument("--route", choices=("ic", "ip"), required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    report = resolve(args.project.resolve(), args.route)
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
