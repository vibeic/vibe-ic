"""What a SymbiYosys run actually proved, read from the tool's own records.

Per task, SBY records every assertion and cover with its final status in
``status.sqlite``.  A ``prove`` task's PASS is an unbounded proof; a ``bmc``
task's PASS only says no counterexample exists within its depth; a ``cover``
task's FAIL only says the cover was not reached within its depth.  This module
counts those statuses without reinterpreting them, lists the assumptions the
model carried, and sets the documents' requirement rows (Phase 1 L22/L16, each
with its document and line) against the property traces the authors recorded.
A requirement the documents mark must-prove is decided only by an unbounded
proof or a refutation of a property traced to its document line; otherwise it
is NOT_MEASURED.

A native safety proof does not establish non-vacuity. Enable covers are recorded
with their engine and bound; separately identified antecedents are not inferred.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path


def sby_options(config: str) -> dict:
    """Mode, depth and engines of one resolved SBY task configuration."""
    def section(name):
        match = re.search(rf"(?ms)^\[{name}\]\s*\n(.*?)(?=^\[|\Z)", config)
        return [line.strip() for line in (match[1] if match else "").splitlines()
                if line.strip() and not line.strip().startswith("#")]
    options = dict((line.split(None, 1) + [""])[:2] for line in section("options"))
    depth = options.get("depth")
    return {"mode": options.get("mode", ""),
            "depth": int(depth) if depth and depth.isdigit() else None,
            "engines": section("engines")}


def proof_kind(options: dict) -> str:
    mode, depth = options["mode"], options["depth"]
    if mode == "prove":
        engines = " ".join(options["engines"])
        return ("unbounded (PDR)" if "pdr" in engines else
                "unbounded (k-induction" + (f", induction depth {depth})" if depth else ")"))
    if mode in {"bmc", "cover"}:
        # SBY's documented default depth when the task names none.
        return f"bounded to depth {depth or 20}"
    return mode or "unknown"


def native_properties(output: Path) -> list[dict]:
    """Final per-property status from SBY's own status database."""
    database = output / "status.sqlite"
    if not database.is_file():
        return []
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        props = connection.execute("SELECT id, hdlname, kind, src FROM task_property ORDER BY id").fetchall()
        statuses = connection.execute(
            "SELECT s.task_property, s.status, s.data, t.engine_case FROM task_property_status s "
            "LEFT JOIN task_trace t ON t.id = s.task_trace ORDER BY s.id").fetchall()
    except sqlite3.Error:
        return []
    finally:
        connection.close()
    seen: dict = {}
    for prop, status, data, case in statuses:
        seen.setdefault(prop, []).append((status, data, case))
    properties = []
    for prop, name, kind, src in props:
        rows = seen.get(prop, [])
        # A FAIL from k-induction's induction step comes with an induction
        # trace that need not start in a reachable state: it is not a
        # counterexample, only a proof that did not close.
        refuting = [(data, case) for status, data, case in rows if status == "FAIL" and case != "induction"]
        if refuting:
            status = "FAIL"
        elif any(status == "PASS" for status, _, _ in rows):
            status = "PASS"
        else:
            status = "UNKNOWN"
        row = {"name": name, "kind": kind, "src": src, "status": status}
        if refuting:
            try:
                step = json.loads(refuting[-1][0] or "{}").get("step")
            except ValueError:
                step = None
            row.update(counterexample_case=refuting[-1][1] or "engine", counterexample_frame=step)
        properties.append(row)
    # An ABC engine without an SMT replay (`aigsmt none`) records no per-property
    # status on FAIL; it names the failing AIGER output and its frame, and the
    # model's witness map names the assertion behind that output.
    log = output / "logfile.txt"
    failed = re.findall(r'Output (\d+) of miter "[^"]*" was asserted in frame (\d+)',
                        log.read_text(errors="replace")) if log.is_file() else []
    try:
        order = json.loads((output / "model/design_aiger.ywa").read_text()).get("asserts", [])
    except (OSError, ValueError):
        order = []
    for index, frame in failed:
        if int(index) < len(order):
            path = order[int(index)]
            if not isinstance(path, list) or not path or not all(isinstance(part, str) and part for part in path):
                continue
            target = ".".join(part.removeprefix("\\") for part in path)
            candidates = [(row, re.sub(r"(^|\.)\\", r"\1", row["name"]))
                          for row in properties if row["kind"] == "ASSERT"]
            matches = [row for row, name in candidates if name == target]
            if not matches:
                # AIGER paths are relative to the elaborated top; preserve
                # every instance component the witness provides.
                matches = [row for row, name in candidates if name.endswith("." + target)]
            if len(matches) == 1 and matches[0]["status"] != "FAIL":
                matches[0].update(status="FAIL", counterexample_frame=int(frame), status_source="abc output map")
    return properties


def model_assumptions(model_json: Path) -> list[str]:
    if not model_json.is_file():
        return []
    try:
        modules = json.loads(model_json.read_text()).get("modules", {})
    except (OSError, ValueError):
        return []
    found = []
    for module, body in modules.items():
        for name, cell in body.get("cells", {}).items():
            flavor = cell.get("parameters", {}).get("FLAVOR") if cell["type"] == "$check" else cell["type"][1:]
            if flavor == "assume":
                found.append(f"{module}/{cell.get('attributes', {}).get('src', name)}")
    return found


def _stem(source) -> str:
    return Path(str(source or "")).stem.lower()


def _line(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def document_requirements(project: Path) -> list[dict]:
    """Requirement rows Phase 1 lifted from the documents, with their lines."""
    docs = project / "phase1/generated_docs"
    rows, seen = [], set()

    def fields(name):
        path = docs / name
        try:
            doc = json.loads(path.read_text()) if path.is_file() else {}
        except (OSError, ValueError):
            return {}
        return doc.get("fields") if isinstance(doc.get("fields"), dict) else doc

    def add(layer, item, text, must_prove, method):
        source, line = item.get("source"), _line(item.get("line") or item.get("source_line"))
        key = (_stem(source), line, text)
        if not source or line is None or key in seen:
            return
        seen.add(key)
        rows.append({"id": f"{layer}:{Path(str(source)).name}:{line}", "layer": layer,
                     "source": source, "line": line, "text": text, "must_prove": must_prove,
                     "stated_method": method})
    l22 = fields("L22_VERIFICATION_PLAN.json")
    for item in l22.get("formal_properties") or []:
        if isinstance(item, dict):
            add("L22", item, str(item.get("statement") or item.get("property") or item.get("text") or ""),
                item.get("must_prove") is not False, "formal proof")
    for item in l22.get("coverage_goals") or []:
        if isinstance(item, dict) and item.get("signoff_gate"):
            add("L22", item, str(item.get("evidence") or item.get("name") or ""), False, "simulation")
    l10 = fields("L10_TEST_CASES.json")
    for item in [*(l10.get("test_cases") or []), *(l10.get("verification_intent_refusals") or [])]:
        if isinstance(item, dict):
            add("L10", item, str(item.get("description") or item.get("expected") or item.get("name") or ""),
                False, "simulation")
    try:
        crossings = json.loads((project / "phase2/stage1/formal/cdc_protocol_obligations.json").read_text())
    except (OSError, ValueError):
        crossings = {}
    for item in crossings.get("obligations") or []:
        add("CDC", {"source": "phase2/stage1/formal/cdc_protocol_obligations.json", "line": item["line"]},
            item["text"], True, "formal proof")
    for item in fields("L16_COMPLIANCE_PROPERTIES.json").get("properties") or []:
        if isinstance(item, dict):
            item = {"source": item.get("source") or item.get("evidence_source"), **item}
            add("L16", item, str(item.get("english_form") or item.get("text") or ""), False, "not stated")
    return rows


def property_traces(project: Path) -> list[dict]:
    """Authored traces; native_assertion is {deck (project-relative), task, name (SBY HDL name)}."""
    formal = project / "phase2/stage1/formal"
    traces = []

    def load(name):
        try:
            return json.loads((formal / name).read_text())
        except (OSError, ValueError):
            return {}
    def binding(row):
        value = row.get("native_assertion")
        if (isinstance(value, dict) and all(isinstance(value.get(key), str) for key in ("deck", "task", "name"))
                and value["deck"] and value["name"]):
            return {key: value[key] for key in ("deck", "task", "name")}
        return None

    for row in load("property_contract.json").get("covered_obligations") or []:
        # Expert closures mirrored into the contract are already read from
        # their original authored disposition below, with its native binding.
        if isinstance(row, dict) and row.get("property") and row.get("receipt") != "formal_expert_review.json":
            traces.append({"property": row["property"], "source": row.get("source"),
                           "line": _line(row.get("line")), "author": row.get("author"), "native_assertion": binding(row)})
    for row in load("cdc_protocol_obligations.json").get("obligations") or []:
        if isinstance(row, dict) and row.get("property") and not row.get("refused"):
            traces.append({"property": row["property"], "source": "phase2/stage1/formal/cdc_protocol_obligations.json",
                           "line": _line(row.get("line")), "author": "cdc_signoff", "native_assertion": binding(row)})
    for row in load("formal_expert_review.json").get("dispositions") or []:
        if isinstance(row, dict) and row.get("status") == "AUTHORED" and row.get("property"):
            traces.append({"property": row["property"], "source": row.get("source"),
                           "line": _line(row.get("line")), "author": "formal-verify", "native_assertion": binding(row)})
    return traces


def _short(name: str) -> str:
    return re.sub(r"^\\", "", str(name).rsplit(".", 1)[-1])


def _enable_cover_parents(cover_dir: Path) -> dict[str, str]:
    """Recover assertion/cover links copied by Yosys into SBY's native model."""
    try:
        model = json.loads((cover_dir / "model/design.json").read_text())
    except (OSError, ValueError):
        return {}
    tagged = {}
    for module in model.get("modules", []):
        for sort in module.get("cell_sorts", []):
            for cell in sort["cells"]:
                tag = cell.get("attributes", {}).get("vibeic_enable_parent")
                if tag is None:
                    continue
                flavor = cell.get("parameters", {}).get("FLAVOR")
                group = tagged.setdefault(tag, {})
                group.setdefault(flavor, []).append(f"{module['name']}.{cell['name']}")
    return {group["cover"][0]: group["assert"][0] for group in tagged.values()
            if len(group.get("assert", [])) == len(group.get("cover", [])) == 1}


def account(project: Path, tasks: list[dict], controls: dict | None = None) -> dict:
    """tasks: [{"task", "output" (Path), "config" (text), "model" (Path)}].

    controls: {(deck, task, name): formal_nonvacuity result}. When given, a
    bound assertion is PROVEN for a requirement only if its control found a
    design mutant that falsifies it."""
    per_task, verdicts, covers, assumptions = [], {}, {}, set()
    enables, sources, counterexamples, enable_checks = {}, {}, {}, {}
    # Task variants can report the same assertion. A short HDL label is not
    # its identity: unrelated decks can reuse it, even under the same top.
    evidence = [(task, native_properties(task["output"])) for task in tasks]
    labels = {}
    def identity(task, row):
        deck = task["task"].rsplit(":", 1)[0]
        return deck, row["name"], row["src"]

    for task, properties in evidence:
        for row in properties:
            if row["kind"] == "ASSERT":
                labels.setdefault(_short(row["name"]), set()).add(identity(task, row))

    def property_key(task, row):
        short = _short(row["name"])
        if len(labels[short]) == 1:
            return short
        deck, name, source = identity(task, row)
        return f"{deck}: {name} @ {source}"

    identities, exact = {}, {}
    for task, properties in evidence:
        options = sby_options(task.get("config") or "")
        kind = proof_kind(options)
        cover_dir = task["output"] / "cover"
        cover_properties = native_properties(cover_dir)
        parents = _enable_cover_parents(cover_dir) if cover_properties else {}
        native_assertions = {row["name"] for row in properties if row["kind"] == "ASSERT"}
        cover_options = (sby_options((cover_dir / "config.sby").read_text())
                         if (cover_dir / "config.sby").is_file() else options)
        assumed = model_assumptions(task["model"])
        try:
            terminal = (task["output"] / "status").read_text().split()[0]
        except (OSError, IndexError, UnicodeError):
            terminal = None
        qualified = task.get("qualified_status", terminal)
        for row in properties:
            if row["kind"] != "ASSERT" or not isinstance(task.get("deck"), str) or not isinstance(task.get("task_name"), str):
                continue
            key = (task["deck"], task["task_name"], row["name"])
            verdict = "UNKNOWN"
            if terminal == qualified == "FAIL" and row["status"] == "FAIL":
                verdict = "REFUTED"
            elif terminal == qualified == "PASS" and row["status"] == "PASS" and options["mode"] == "prove":
                checks = [item["status"] for item in cover_properties if parents.get(item["name"]) == row["name"]]
                verdict = "ENABLE_NOT_REACHED" if "FAIL" in checks and "PASS" not in checks else "PROVEN"
            exact.setdefault(key, []).append(verdict)
        assumptions.update(assumed)
        per_task.append({"task": task["task"], "mode": options["mode"], "depth": options["depth"],
                         "engines": options["engines"], "proof_kind": kind,
                         "assumptions": assumed, "properties": properties + [
                             {**row, "companion": "cover"} for row in cover_properties]})
        for row in properties:
            name = _short(row["name"])
            if row["kind"] == "ASSERT":
                name = property_key(task, row)
                identities.setdefault(name, set()).add(row["name"])
                state = verdicts.setdefault(name, {"proven": False, "refuted": False, "bounded": []})
                if row["status"] == "FAIL":
                    state["refuted"] = True
                elif row["status"] == "PASS" and options["mode"] == "prove":
                    state["proven"] = True
                elif row["status"] == "PASS" and options["mode"] == "bmc":
                    state["bounded"].append(options["depth"] or 20)
            elif row["kind"] == "COVER":
                covers.setdefault(name, []).append((row["status"], options["depth"] or 20))
        for row in cover_properties:
            if row["kind"] == "COVER":
                covers.setdefault(_short(row["name"]), []).append(
                    (row["status"], cover_options["depth"] or 20))
                # The companion cover of an assertion's own enable shares its source.
                enables.setdefault(row["src"], []).append(row["status"])
                parent = parents.get(row["name"])
                if parent in native_assertions:
                    enable_checks.setdefault(parent, []).append({
                        "task": task["task"], "cover": row["name"], "status": row["status"],
                        "depth": cover_options["depth"] or 20, "engines": cover_options["engines"]})
        for row in properties:
            if row["kind"] == "ASSERT" and row["status"] == "FAIL":
                counterexamples[property_key(task, row)] = row.get("counterexample_frame")
            if row["kind"] == "ASSERT":
                sources.setdefault(property_key(task, row), row["src"])

    def assertion_status(state):
        if state["refuted"]:
            return "REFUTED"
        if state["proven"]:
            return "PROVEN"
        if state["bounded"]:
            return f"BOUNDED_{max(state['bounded'])}"
        return "UNKNOWN"
    assertions = {name: assertion_status(state) for name, state in sorted(verdicts.items())}
    # An assertion whose enable is not reached within the cover depth may be
    # vacuous; within a bounded cover search that is an observation only.
    vacuous = sorted(name for name, src in sources.items()
                     if enables.get(src) and "PASS" not in enables[src] and "FAIL" in enables[src])
    cover_status = {}
    for name, seen in sorted(covers.items()):
        statuses = {status for status, _ in seen}
        cover_status[name] = ("REACHED" if "PASS" in statuses else
                              f"NOT_REACHED_WITHIN_{max(depth for _, depth in seen)}" if "FAIL" in statuses
                              else "UNKNOWN")

    # Covering a check's EN is not a reachability test for an implication
    # encoded in A. Preserve the safety verdict and qualify non-vacuity.
    attributed = {name: enable_checks.get(next(iter(native_names)), [])
                  for name, native_names in identities.items() if len(native_names) == 1}
    non_vacuity = {name: {
        "status": "NOT_MEASURED",
        "reason": ("Native enable covers are bounded observations; no separate implication-antecedent "
                   "reachability result is associated with this predicate. Enable coverage alone "
                   "does not establish non-vacuity."
                   + ("" if attributed.get(name) else " No enable cover is uniquely linked to this predicate.")),
        "enable_covers": attributed.get(name, []),
    } for name, status in assertions.items() if status == "PROVEN"}

    traces = property_traces(project)
    try:
        contract = json.loads((project / "phase2/stage1/formal/property_contract.json").read_text())
    except (OSError, ValueError):
        contract = {}
    authoring = {key: contract.get(key) for key in ("verdict", "property_denominator", "authored_property_count")}
    authoring["unresolved_obligations"] = [row.get("id") for row in contract.get("unresolved_obligations") or []
                                           if isinstance(row, dict)]
    requirements = []
    for row in document_requirements(project):
        matches = [trace for trace in traces
                   if _stem(trace["source"]) == _stem(row["source"]) and trace["line"] == row["line"]]
        linked = sorted({trace["property"] for trace in matches})
        # A label is only a display name. A trace without an exact assertion
        # binding has no authority to pick a deck or task, even if it is unique,
        # and a binding to an assertion other than the traced property is no proof of it.
        states, bound, checked = [], [], {}
        for trace in matches:
            binding = trace["native_assertion"]
            if binding and _short(binding["name"]) != _short(trace["property"]):
                binding = None
            key = tuple(binding[k] for k in ("deck", "task", "name")) if binding else None
            values = exact.get(key, ()) if binding else ()
            state = values[0] if len(values) == 1 else "UNKNOWN"
            if state == "PROVEN":
                bound.append(binding)
                if controls is not None and row["must_prove"]:
                    checked[binding["name"]] = controls.get(key) or {"falsified": False}
                    control = checked[binding["name"]]
                    if not control.get("falsified") or not (control.get("antecedent") or {}).get("reached"):
                        # No design mutant falsifies it, or its antecedent is never reached:
                        # the proof says nothing about the design.
                        state = "UNKNOWN"
            states.append(state)
        if not linked:
            status = "NO_PROPERTY"
        elif "REFUTED" in states:
            status = "REFUTED"
        elif "ENABLE_NOT_REACHED" in states:
            status = "ENABLE_NOT_REACHED"
        elif all(state == "PROVEN" for state in states):
            status = "PROVEN"
        else:
            status = "BOUNDED_OR_UNKNOWN"
        requirements.append({**row, "properties": linked, "status": status, "native_assertions": bound,
                             **({"mutation_control": {name: {k: v for k, v in result.items() if k != "records"}
                                                      for name, result in checked.items()}} if checked else {}),
                             "non_vacuity": {name: non_vacuity[name] for name in linked if name in non_vacuity},
                             "verdict": (status if status in {"PROVEN", "REFUTED"} else
                                         "NOT_MEASURED" if row["must_prove"] else "OBSERVED")})
    counts = lambda values, word: sum(value == word or value.startswith(word + "_") for value in values)
    must = [row for row in requirements if row["must_prove"]]
    return {
        "source": "SymbiYosys status.sqlite per task; model assumptions from the native RTLIL model",
        "assertions": {"proven_unbounded": counts(assertions.values(), "PROVEN"),
                       "refuted": counts(assertions.values(), "REFUTED"),
                       "bounded_only": counts(assertions.values(), "BOUNDED"),
                       "unknown": counts(assertions.values(), "UNKNOWN"),
                       "per_property": assertions,
                       "enable_not_reached": vacuous, "counterexample_frames": counterexamples,
                       "non_vacuity": non_vacuity},
        "covers": {"reached": counts(cover_status.values(), "REACHED"),
                   "not_reached": counts(cover_status.values(), "NOT_REACHED"),
                   "unknown": counts(cover_status.values(), "UNKNOWN"),
                   "per_cover": cover_status},
        "assumptions": sorted(assumptions),
        "tasks": per_task,
        "requirements": requirements,
        "property_traces": traces,
        "authoring_contract": authoring,
        "requirements_with_property": sum(bool(row["properties"]) for row in requirements),
        "requirements_without_property": [row["id"] for row in requirements if not row["properties"]],
        "must_prove_not_measured": [row["id"] for row in must if row["verdict"] == "NOT_MEASURED"],
        "must_prove_coverage": ({"required": [row["id"] for row in must],
                                 "observed": [row["id"] for row in must if row["verdict"] == "PROVEN"]}
                                if all(row["verdict"] != "NOT_MEASURED" for row in must) else None),
    }


def metrics(accounting: dict) -> dict:
    values = {
        "formal_assertions_proven_unbounded": accounting["assertions"]["proven_unbounded"],
        "formal_assertions_refuted": accounting["assertions"]["refuted"],
        "formal_assertions_bounded_only": accounting["assertions"]["bounded_only"],
        "formal_assertions_unknown": accounting["assertions"]["unknown"],
        "formal_assertions_enable_not_reached": len(accounting["assertions"]["enable_not_reached"]),
        "formal_covers_reached": accounting["covers"]["reached"],
        "formal_covers_not_reached": accounting["covers"]["not_reached"],
        "formal_assumptions": len(accounting["assumptions"]),
        "formal_requirements_with_property": accounting["requirements_with_property"],
        "formal_requirements_without_property": len(accounting["requirements_without_property"]),
    }
    if accounting["must_prove_coverage"] is not None:
        values["must_prove_requirement_coverage"] = accounting["must_prove_coverage"]
    return values


def summary(accounting: dict) -> str:
    a, c = accounting["assertions"], accounting["covers"]
    text = (f"Native SBY per-property status: {a['proven_unbounded']} assertions proven unbounded, "
            f"{a['refuted']} refuted, {a['bounded_only']} bounded only, {a['unknown']} unknown; "
            f"{c['reached']} covers reached, {c['not_reached']} not reached; "
            f"{len(accounting['assumptions'])} assumptions. "
            f"Document requirements with a property: {accounting['requirements_with_property']} of "
            f"{len(accounting['requirements'])}.")
    if a.get("non_vacuity"):
        text += (f" Non-vacuity NOT_MEASURED for {len(a['non_vacuity'])} proven predicates; "
                 "per-property native enable-cover engines and bounds are in formal_accounting.json. "
                 "No implication-antecedent reachability is inferred from enable coverage.")
    if accounting["must_prove_not_measured"]:
        text += " Must-prove requirements NOT_MEASURED: " + ", ".join(accounting["must_prove_not_measured"]) + "."
    return text
