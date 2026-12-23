"""Run the existing ATPG programs on native State views."""
from __future__ import annotations

import fnmatch
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace

from native_stil_readback import read_expanded


def _coverage_number(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100


_FAULT_COVERAGE_MODELS = {
    "final_test_pattern_coverage": r"\bstuck[-_\s]*at\b|\bsa[01]\b",
    "early_fault_coverage": r"\btransition[-_\s]+faults?\b|\btransition[-_\s]+atpg\b|\btdf\b",
    "path_fault_coverage": r"\bpath[-_\s]+delay\b|\bpdf\b",
    "sdd_graded_fault_coverage": r"\bsmall[-_\s]+delay\b|\bsdd\b",
}


def _declared_coverage_checks(project, metric):
    from l_doc_consumer_contract import l_doc_fields
    import l22_coverage_goal_emit as producer

    path = project / "phase1/generated_docs/L22_VERIFICATION_PLAN.json"
    data = json.loads(path.read_text()) if path.is_file() else {}
    reconstructed = producer.reconstruct_canonical_goals(project)
    goals = reconstructed.get("goals", [])
    if reconstructed.get("skipped"):
        gate = producer._gate_module()
        for hit in producer.framed_hits(producer.input_doc_texts(project), gate._COVERAGE_TARGET_RE,
                                       include_non_normative=True):
            _, refusal = producer._hit_targets(hit)
            if refusal:
                text = hit.get("line_text") or hit.get("match", "")
                source, _ = producer.project_relative_source(hit.get("source"), project)
                goals.append({"name": text, "signoff_gate": False if producer.signoff_qualifier(text) else None,
                              "binding_refusal": refusal, "source": source, "line": hit.get("line"),
                              "extraction_strategy": producer.TOOL})
    for goal in l_doc_fields(data).get("coverage_goals", []) or []:
        if goal not in goals:
            goals.append(goal)
    tables = {(goal.get("source"), goal.get("line")) for goal in goals if isinstance(goal, dict)
              and goal.get("extraction_strategy") == producer.TOOL + ".acceptance_table"}
    checks = []
    for goal in goals:
        if not isinstance(goal, dict) or goal.get("signoff_gate") is False:
            continue
        if (goal.get("extraction_strategy") == producer.TOOL
                and (goal.get("source"), goal.get("line")) in tables):
            continue
        text = " ".join(str(goal.get(key) or "") for key in ("name", "evidence"))
        if not re.search(r"\bcoverage\b|覆蓋率|覆盖率", text, re.I):
            continue
        models = {name for name, pattern in _FAULT_COVERAGE_MODELS.items()
                  if re.search(pattern, text, re.I)}
        if models and metric not in models:
            continue
        if not models and not re.search(r"\bfaults?\b|\batpg\b|故障", text, re.I):
            functional = re.search(r"\bfsm\b|\bstate(?:[-_\s]+machine)?[-_\s]+transitions?\b|"
                                   r"\b(?:branch|line|toggle|statement|code|functional)\s+coverage\b", text, re.I)
            if (metric != "early_fault_coverage" or functional
                    or not re.search(r"\btransitions?\b", text, re.I)):
                continue
        target = goal.get("target_pct")
        issue = None
        if goal.get("binding_refusal"):
            issue = "Declared fault-coverage target could not be bound: " + goal["binding_refusal"]
        elif len(models) != 1:
            issue = "Declared fault-coverage target has an unresolved fault model."
        elif goal.get("signoff_gate") is not True:
            issue = "Declared fault-coverage target has an unsettled signoff role."
        elif not _coverage_number(target):
            issue = "Declared fault-coverage target has no valid numeric percentage."
        checks.append({"metric": metric, "operator": "within_declared_bounds",
                       "limit": None if issue else {"min": target},
                       "source": {"file": goal.get("source", str(path)), "line": goal.get("line")},
                       **({"missing": issue} if issue else {})})
    return checks


def declared_transition_checks(project, *, config=None, metrics=None):
    return _declared_coverage_checks(project, "early_fault_coverage")


def declared_path_delay_checks(project, *, config=None, metrics=None):
    return _declared_coverage_checks(project, "path_fault_coverage")


def declared_small_delay_checks(project, *, config=None, metrics=None):
    return _declared_coverage_checks(project, "sdd_graded_fault_coverage")


def declared_stuck_at_checks(project, *, config=None, metrics=None):
    return _declared_coverage_checks(project, "final_test_pattern_coverage")


def _standalone_coverage_checks(project, metric):
    from flow_engine import document_value
    checks = _declared_coverage_checks(project, metric)
    value = document_value(project, {"metric": metric})
    if value is not None:
        bounds = value.get("conflicting_bounds", [value]) if isinstance(value, dict) else [value]
        for bound in bounds or [value]:
            checks.append({"metric": metric, "operator": "within_declared_bounds",
                           "limit": {"min": bound} if _coverage_number(bound) else bound,
                           "source": {"metric": metric}})
    return checks


def coverage_target(project, metric):
    """Read every accepted coverage declaration; never erase unresolved limits."""
    checks = _standalone_coverage_checks(project, metric)
    targets = []
    for check in checks:
        bound = check.get("limit")
        target = bound.get("min") if isinstance(bound, dict) else None
        if check.get("missing") or not _coverage_number(target) or bound.get("max") is not None:
            raise ValueError(check.get("missing") or "Unresolved coverage target: " + repr(bound))
        targets.append(target)
    return max(targets) if targets else None


class _CaptureLevelUndeclared(ValueError):
    pass


def _liberty_scan_roles(libraries):
    """From the Liberty: {cell: (scan-enable pin, capture level at that pin)} of every scan
    cell whose test_cell names a test_scan_enable (capture at 0) or test_scan_enable_inverted
    (capture at 1) pin; and {cell: (input pin, output pin, inverts)} of every single-input
    buffer or inverter (its output function names exactly one input pin)."""
    import gzip
    from libparse import LibertyParser
    from lec_post_layout_check import _LibertyFn

    def value(node, name):
        found = [child for child in node.children if child.id == name]
        return str(found[0].value).strip('"') if found and getattr(found[0], "value", None) is not None else None

    scan, single = {}, {}
    for path in libraries:
        path = Path(str(path))
        with (gzip.open(path, "rt") if path.suffix == ".gz" else path.open(encoding="utf8")) as stream:
            library = LibertyParser(stream).ast
        for cell in ([library] if library.id == "cell" else library.children):
            if cell.id != "cell":
                continue
            name = str(cell.args[0]).strip('"')
            for test in (child for child in cell.children if child.id == "test_cell"):
                for pin in (child for child in test.children if child.id == "pin"):
                    role = value(pin, "signal_type")
                    if role in ("test_scan_enable", "test_scan_enable_inverted"):
                        scan.setdefault(name, set()).add(
                            (str(pin.args[0]).strip('"'), int(role == "test_scan_enable_inverted")))
            pins = [child for child in cell.children if child.id == "pin"]
            inputs = {str(pin.args[0]).strip('"') for pin in pins if value(pin, "direction") in ("input", "inout")}
            outputs = [(str(pin.args[0]).strip('"'), value(pin, "function")) for pin in pins
                       if value(pin, "direction") == "output" and value(pin, "function")]
            if len(outputs) != 1:
                continue
            output, function = outputs[0]
            named = set(re.findall(r"[A-Za-z_][\w\[\]]*", function))
            if len(named) != 1 or not named <= inputs:
                continue
            source = next(iter(named))
            try:
                low, high = (_LibertyFn(function)({source: bit}) for bit in (False, True))
            except (KeyError, ValueError, IndexError):
                continue
            if low != high:
                single[name] = (source, output, low)
    return {cell: next(iter(roles)) for cell, roles in scan.items() if len(roles) == 1}, single


def _derived_capture_level(netlist, libraries, port):
    """(capture level at `port`, reason): the native netlist from the scan-enable port through
    buffers and inverters to the scan-enable pins of the Liberty scan cells, each pin's capture
    level from its test_cell sense. None when no scan cell is reached or the paths disagree."""
    from lec_post_layout_check import _parse_netlist_instances

    if not netlist or not Path(str(netlist)).is_file() or not libraries:
        return None, "the native netlist or the corner Liberty is unavailable"
    try:
        scan, single = _liberty_scan_roles(libraries)
    except (OSError, RuntimeError, UnicodeError, ImportError) as exc:
        return None, f"the corner Liberty is unreadable: {exc}"
    readers = {}
    for instance, (cell, pins) in _parse_netlist_instances(Path(str(netlist)).read_text()).items():
        for pin, net in pins.items():
            readers.setdefault(net, []).append((instance, cell, pin, pins))
    levels, seen, frontier = {}, {(port, 0)}, [(port, 0)]
    while frontier:
        net, parity = frontier.pop()
        for instance, cell, pin, pins in readers.get(net, ()):
            if cell in scan and scan[cell][0] == pin:
                levels[instance] = scan[cell][1] ^ parity
            elif cell in single and single[cell][0] == pin and pins.get(single[cell][1]):
                step = (pins[single[cell][1]], parity ^ int(single[cell][2]))
                if step not in seen:
                    seen.add(step)
                    frontier.append(step)
    found = set(levels.values())
    if not levels:
        return None, f"no Liberty scan cell's scan-enable pin is reached from {port!r} through buffers and inverters"
    if len(found) != 1:
        return None, f"the scan-enable pins reached from {port!r} disagree on the capture level"
    return found.pop(), f"{len(levels)} scan cell(s) reached from {port!r} (Liberty test_cell sense and path inversions)"


def _capture_level(project, chain, netlist=None, libraries=()):
    """The functional (capture) level of the scan enable: derived from the native netlist and
    Liberty; L20 test_mode.functional_values when the netlist does not give it. A declared level
    that contradicts the netlist is refused naming both; neither source -> refused. Never assumed."""
    from flow_dft_steps import functional_level

    port = chain["scan_enable"]
    declared = functional_level(project, chain)
    derived, why = _derived_capture_level(netlist, libraries, port)
    if derived is not None and declared is not None and derived != declared:
        raise _CaptureLevelUndeclared(
            f"NOT_MEASURED: scan enable {port!r} captures at {derived} in the native netlist ({why}) but L20 "
            f"test_mode.functional_values declares {declared}; ATPG does not choose between them.")
    if derived is not None:
        return derived
    if declared is None:
        raise _CaptureLevelUndeclared(
            f"NOT_MEASURED: the functional (capture) level of scan enable {port!r} is not derived from the "
            f"native netlist ({why}) and L20 test_mode.functional_values does not declare it; ATPG does not "
            "assume one.")
    return declared


def _parallel_scan_controls(project, state, config):
    """The documented scan interface and its shift level for the parallel scan load: the opposite
    of the capture level (_capture_level: derived from the native netlist, else L20; refused when
    they disagree or neither gives it). None when no scan chain is documented."""
    from flow_dft_steps import scan_intent
    from librelane.steps import StepException

    try:
        controls, reset = scan_intent(project)
    except StepException:
        return None
    if not controls:
        return None
    try:
        libraries = _atpg_libraries(config, state.get("nl"))
    except _LibrarySelectionError:
        libraries = ()
    return {"controls": controls, "reset_port": reset["signal"],
            "shift_value": 1 - _capture_level(project, controls, state.get("nl"), libraries)}


def _capture_controls(project, clock=None, netlist=None, libraries=()):
    from flow_dft_steps import scan_intent
    from librelane.steps import StepException

    try:
        chain, reset = scan_intent(project)
    except StepException:
        return {}
    return {chain["scan_enable"]: _capture_level(project, chain, netlist, libraries), chain["scan_in"]: 0,
            reset["signal"]: reset["shift_value"], **({clock: 0} if clock else {})}


class _LibrarySelectionError(ValueError):
    pass


def _atpg_libraries(config, netlist) -> tuple[str, ...]:
    from sdf_gate_sim import netlist_used_cells

    corner = config.get("DEFAULT_CORNER") or ""

    def paths(value):
        unique = {}
        for path in value if isinstance(value, (list, tuple)) else [value]:
            if path:
                unique.setdefault(os.path.realpath(str(path)), str(path))
        return tuple(unique.values())

    def alternatives(value):
        if isinstance(value, dict):
            return [paths(group) for pattern, group in value.items()
                    if fnmatch.fnmatchcase(corner, pattern)]
        return [paths(value)]

    def choose(field, rosters):
        unique = {}
        for roster in rosters:
            unique.setdefault(frozenset(os.path.realpath(path) for path in roster), roster)
        if len(unique) > 1:
            raise _LibrarySelectionError(
                f"{field} has different matching library rosters for DEFAULT_CORNER {corner!r}: "
                + repr(list(unique.values())))
        return next(iter(unique.values()), ())

    main_field = "CELL_LIBS" if config.get("CELL_LIBS") else "LIB"
    main = choose(main_field, alternatives(config.get(main_field) or []))
    if not main:
        return ()

    try:
        used = netlist_used_cells(Path(netlist).read_text())
    except (OSError, TypeError):
        used = None
    facts_by_path = {}
    def facts(path):
        identity = os.path.realpath(path)
        if identity not in facts_by_path:
            from libparse import LibertyParser
            import gzip
            import shutil
            from contextlib import ExitStack
            from vibeic_temp import TemporaryFile
            try:
                with ExitStack() as stack:
                    file = Path(path)
                    if not file.stat().st_size:
                        facts_by_path[identity] = (None, None)
                        return facts_by_path[identity]
                    source = stack.enter_context(gzip.open(file, "rt") if file.suffix == ".gz"
                                                 else file.open(encoding="utf8"))
                    if file.suffix == ".gz":
                        stream = stack.enter_context(TemporaryFile(mode="w+"))
                        shutil.copyfileobj(source, stream)
                        stream.seek(0)
                    else:
                        stream = source
                    library = LibertyParser(stream).ast
            except (OSError, RuntimeError):
                facts_by_path[identity] = (None, None)
            else:
                masters, pads = set(), set()
                for cell in ([library] if library.id == "cell" else library.children):
                    if cell.id != "cell":
                        continue
                    master = str(cell.args[0]).strip('"')
                    masters.add(master)
                    stack = list(cell.children)
                    is_pad = any(attr.id == "pad_cell" and attr.value.strip('"') == "true"
                                 for attr in cell.children)
                    while stack:
                        node = stack.pop()
                        if node.id in ("pin", "pg_pin"):
                            is_pad |= any(attr.id == "is_pad" and attr.value.strip('"') == "true"
                                          for attr in node.children)
                        elif node.id in ("bus", "bundle"):
                            stack.extend(node.children)
                    if is_pad:
                        pads.add(master)
                facts_by_path[identity] = (
                    (frozenset(masters), frozenset(pads)) if masters else (None, None))
        return facts_by_path[identity]

    def cells(path):
        return facts(path)[0]

    def needed_after(roster):
        if used is None:
            return None
        owned = set().union(*(cells(path) or () for path in roster))
        return used - owned

    def relevant(roster, needed):
        return tuple(path for path in roster
                     if needed is None or cells(path) is None or needed.intersection(cells(path)))

    pad_value = config.get("PAD_LIBS") or []
    needed = needed_after(main)
    pad_rosters = [relevant(roster, needed) for roster in alternatives(pad_value)]
    if corner and not isinstance(pad_value, dict) and any(pad_rosters):
        raise _LibrarySelectionError(
            f"PAD_LIBS needs a corner-mapped library roster for DEFAULT_CORNER {corner!r}.")
    pad = choose("PAD_LIBS", pad_rosters)
    selected = paths((*main, *pad))

    needed = needed_after(selected)
    extra_value = config.get("EXTRA_LIBS") or []
    extra = choose("EXTRA_LIBS", [relevant(roster, needed)
                                  for roster in alternatives(extra_value)])
    if needed is not None:
        providers = {}
        for path in extra:
            for master in needed.intersection(cells(path) or ()):
                providers.setdefault(master, []).append(path)
        for master, providers_for_master in providers.items():
            if len(providers_for_master) > 1:
                raise _LibrarySelectionError(
                    f"EXTRA_LIBS has multiple providers for needed cell {master}: "
                    + ", ".join(providers_for_master))
    selected = paths((*selected, *extra))
    if corner and used is not None:
        rosters = ((main_field, config.get(main_field) or [], main),
                   ("PAD_LIBS", pad_value, pad), ("EXTRA_LIBS", extra_value, extra))
        mapped = {os.path.realpath(path) for _, value, roster in rosters
                  if isinstance(value, dict) for path in roster}
        for path in selected:
            identity = os.path.realpath(path)
            pads = used.intersection(facts(path)[1] or ())
            if not pads or identity in mapped:
                continue
            for field, value, _ in rosters:
                if not isinstance(value, dict):
                    continue
                authority = choose(field, [relevant(roster, pads)
                                           for roster in alternatives(value)])
                if identity in {os.path.realpath(provider) for provider in authority}:
                    break
            else:
                raise _LibrarySelectionError(
                    f"Pad library {path!r} for {sorted(pads)!r} needs a corner-mapped "
                    f"library roster for DEFAULT_CORNER {corner!r}.")
    return selected


SDD_GRADED_SELECTION = "reports/phase2/dft/sdd_graded_selection.json"


def _loc_selection(report):
    """The LOC set a transition report exports: the kind of compaction and each model's SHA-256 in order, as
    the report records them (the model files need not be present). A model without a digest makes no set."""
    compaction = report.get("loc_compaction")
    digests = [model.get("sha256") for model in (report.get("native_two_pattern_models") or {}).get("models") or []]
    return {"loc_compaction": compaction if isinstance(compaction, dict) else
                              "original models retained" if isinstance(compaction, str) else None,
            "models": digests if all(isinstance(digest, str) for digest in digests) else None}


def _loc_note(report):
    record, count = report.get("loc_compaction"), report.get("launch_capture_pattern_count")
    if isinstance(record, dict):
        return (f"LOC patterns: {record.get('original')} generated, {record.get('selected')} kept as an ordered "
                "cover of the SAT-detected targets. ")
    if isinstance(record, str):
        return f"LOC patterns: all {count} generated kept ({record}). "
    return f"LOC patterns: {count} generated, no compaction attempted. "


def _small_delay_claim(project, shipped):
    """Step 98's small-delay claim: Step 73's native grade status, and (when Step 98 exported a transition
    set) that set equals the one Step 73 exported and graded (a witness selection grades a subset of it)."""
    try:
        graded = json.loads((Path(project) / SDD_GRADED_SELECTION).read_text())
        status = graded["status"]
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [{"name": "small_delay native grading", "ran": False, "exit_code": None, "status": "NOT_MEASURED",
                 "detail": f"No readable record of Step 73's native small-delay grade ({type(exc).__name__})."}]
    steps = []
    if status != "PASS":
        failed = status in {"ERROR", "FAIL"}
        steps.append({"name": "small_delay native grading", "ran": failed, "exit_code": 1 if failed else None,
                      "status": "FAIL" if failed else "NOT_MEASURED",
                      "detail": f"Step 73 native small-delay grade status {status}."})
    selection = {key: graded.get(key) for key in ("loc_compaction", "models")}
    if shipped is not None and (shipped["models"] is None or selection != shipped):
        size = lambda record: (f"{len(record['models'])} models, compaction {record['loc_compaction']}"
                               if isinstance(record["models"], list) else "no model digests")
        steps.append({"name": "small_delay graded pattern set", "ran": False, "exit_code": None,
                      "status": "NOT_MEASURED",
                      "detail": "Small-delay coverage is not measured for the shipped set: the shipped transition "
                                f"patterns differ from the set Step 73 graded (graded: {size(selection)}; "
                                f"shipped: {size(shipped)})."})
    return steps


def _record_small_delay_grade(project, report, metrics, steps):
    """Step 73's native grade status and the transition set it graded, for Step 98 (_small_delay_claim)."""
    status = ("FAIL" if any(item["status"] == "FAIL" for item in steps) else
              "PASS" if steps and all(item["status"] == "PASS" for item in steps)
              and "sdd_graded_fault_coverage" in metrics else "NOT_MEASURED")
    record = Path(project) / SDD_GRADED_SELECTION
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"status": status, **_loc_selection(report)}, indent=1) + "\n")


def transition(project, directory, *, state, config, canonical_report=True, fault_dropping=False,
               require_full_population=False, compact_loc=False):
    from flow_native_adapters import Commands

    state, config = state or {}, config or {}
    netlist = state.get("nl")
    clock = config.get("CLOCK_PORT")
    clocks = [clock] if isinstance(clock, str) else clock or []
    try:
        libraries = _atpg_libraries(config, netlist)
    except _LibrarySelectionError as exc:
        return {"ran": False, "exit_code": None, "detail": str(exc)}
    if not netlist or len(clocks) != 1 or not libraries:
        return {"ran": False, "exit_code": None,
                "detail": "Transition ATPG needs the native netlist, one functional clock and corner Liberty."}
    commands = Commands(directory)
    report = directory / "transition_fault_atpg_run.json"
    relative = lambda path: os.path.relpath(path, project)
    argv = [sys.executable, Path(__file__).with_name("transition_fault_atpg_run.py"),
        project, "--netlist", relative(netlist), "--clock", clocks[0], "--top", config["DESIGN_NAME"],
        "--cut-netlist", relative(directory / "cut_netlist.v"),
        "--max-faults", "0", "--observe-only", "--json", report]
    if fault_dropping:
        # Only Step 73's pattern generation passes this (_native_small_delay, metrics discarded);
        # rows judged on this logic coverage (Step 40) never do: dropped faults are simulated, not proven.
        argv.append("--fault-dropping")
    elif compact_loc:
        # Both SDD and final replay generate the tester program. Explicit
        # witness spans address the original model ordinals.
        from sdd_report import read
        observations = read(project / "input/sdd_observations.json")
        if not observations.get("loc_witnesses"):
            argv.append("--compact-loc")
    for library in libraries:
        argv += ["--liberty", library]
    try:
        controls = _capture_controls(project, clocks[0], netlist, libraries)
    except _CaptureLevelUndeclared as exc:
        return {"ran": False, "exit_code": None, "detail": str(exc)}
    for name, level in controls.items():
        argv += ["--capture-control", f"{name}={level}"]
    process = commands.run(argv)
    data, raw_report = {}, None
    if report.is_file():
        try:
            raw_report = report.read_text()
            data = json.loads(raw_report)
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
        except (OSError, ValueError) as exc:
            result = commands.result(reports=[report],
                detail=f"The current transition ATPG report is unreadable: {exc}")
            result["native_steps"] = [{"name": "transition_fault_atpg_run", "ran": process is not None,
                                       "exit_code": process.returncode if process else None,
                                       "status": "NOT_MEASURED"}]
            return result
    if raw_report is not None and canonical_report:
        canonical = project / "reports/phase2/dft/transition_coverage.json"
        canonical.parent.mkdir(parents=True, exist_ok=True)
        canonical.write_text(raw_report)
    metrics = {key: data[key] for key in ("tdf_test_coverage_pct", "tdf_fault_coverage_pct",
               "tdf_faults_total", "tdf_faults_sampled", "tdf_faults_graded", "detected", "redundant", "aborted")
               if data.get(key) is not None}
    total, graded = data.get("tdf_faults_total"), data.get("tdf_faults_graded")
    complete = type(total) is int and type(graded) is int and total > 0 and graded == total
    if (complete or not require_full_population) and _coverage_number(data.get("tdf_test_coverage_pct")):
        metrics["early_fault_coverage"] = data["tdf_test_coverage_pct"]
    detail = "LOC logic test coverage excludes redundant faults; raw fault coverage is reported separately. "
    if require_full_population and not complete:
        detail += f"Full transition-fault coverage is unavailable (graded {graded} of {total}). "
    result = commands.result(metrics, [report] if report.is_file() else [],
                             detail + "; ".join(data.get("reasons", [])))
    missing = (process is None or process.returncode == 2 or data.get("verdict") in
               {"NOT_APPLICABLE", "NOT_MEASURED", "ENGINE_LIMITED", "BLOCKED"}
               or process.returncode == 0 and "early_fault_coverage" not in metrics)
    status = "NOT_MEASURED" if missing else "FAIL" if process.returncode else "PASS"
    result["native_steps"] = [{"name": "transition_fault_atpg_run", "ran": process is not None,
                               "exit_code": process.returncode if process else None, "status": status}]
    return result


# Run budget, not a limit: random vectors Fault may generate on the branch-wired
# cut before its compaction keeps the ones that detect something.
BRANCH_FAULT_VECTOR_BUDGET = 3000


def _stuck_at_status(returncode, data, valid):
    """Row-74 verdict of fault_atpg_run: a declared target only sets Fault's
    generation stop, so coverage below it is not a tool failure; a tool error is."""
    below_target = valid and returncode == 1 and data.get("stuck_at_ge_target") is False
    code = 0 if below_target else returncode
    if returncode is None or returncode == 2 or returncode == 0 and not valid:
        status = "NOT_MEASURED"
    else:
        status = "FAIL" if code else "PASS"
    if data.get("atpg_exit") not in (None, 0):
        status = "FAIL"
    return status, code


def stuck_at(project, directory, *, state, config):
    from flow_native_adapters import Commands
    from flow_dft_steps import replay, scan_intent
    from librelane.state import State
    from librelane.steps import StepError, StepException

    state, config = state or {}, config or {}
    clock = config.get("CLOCK_PORT")
    clocks = [clock] if isinstance(clock, str) else clock or []
    from sdf_gate_sim import netlist_used_cells, verilog_model_closure
    models = [Path(str(path)) for path in config.get("CELL_VERILOG_MODELS") or []]
    primitives = [path.parent / "primitives.v" for path in models if (path.parent / "primitives.v").is_file()]
    models = list(dict.fromkeys([*primitives, *models]))
    pads = [Path(str(path)) for path in config.get("PAD_VERILOG_MODELS") or []]
    if state.get("nl"):
        used = netlist_used_cells(Path(state["nl"]).read_text())
        closure = verilog_model_closure([*models, *pads], used)
        blackboxed = set(closure["blackboxed"]) & set(
            verilog_model_closure(pads, used)["blackboxed"]) if pads else set()
        if blackboxed:
            from atpg_pattern_replay import _native_chain, _pg_models_without_outputs
            pad_models = verilog_model_closure(pads, blackboxed)["files"]
            exempt = _pg_models_without_outputs(pad_models,
                blackboxed, directory / "pg_only_models", ["-Ttyp"])
            if exempt:
                try:
                    controls, reset = scan_intent(project)
                    controls = {key: controls[key] for key in ("scan_in", "scan_out", "scan_enable", "clock")}
                    native = _native_chain(state.get("odb"), config,
                                           {**controls, "reset": reset["signal"]})
                    exempt &= native.pg_only_masters
                except StepException:
                    exempt = set()
            blackboxed -= exempt
            if blackboxed:
                return {"ran": False, "exit_code": None,
                        "detail": "Final ATPG pad models are blackboxed: " + ", ".join(sorted(blackboxed))}
        models = list(map(Path, closure["files"])) or models
    if (not state.get("nl") or len(clocks) != 1 or not models
            or any(not path.is_file() for path in models)):
        return {"ran": False, "exit_code": None,
                "detail": "Final ATPG needs the native netlist, one functional clock and simulation models."}
    commands = Commands(directory)
    report = directory / "fault_atpg_run.json"
    try:
        chain, reset = scan_intent(project)
        try:
            capture_libraries = _atpg_libraries(config, state["nl"])
        except _LibrarySelectionError:
            capture_libraries = ()
        capture = _capture_level(project, chain, state["nl"], capture_libraries)
    except (StepException, _CaptureLevelUndeclared) as exc:
        return {"ran": False, "exit_code": None, "detail": str(exc)}
    targets = [check["limit"]["min"] for check in declared_stuck_at_checks(project)
               if not check.get("missing") and check.get("limit") is not None]
    argv = [sys.executable, Path(__file__).with_name("fault_atpg_run.py"), project,
        "--netlist", os.path.relpath(state["nl"], project), "--clock", clocks[0], "--pdk", "custom",
        "--reset", reset["signal"], "--capture-reset-level", str(reset["shift_value"]),
        "--cell-model-path", " ".join(map(str, models)), "--no-transition", "--json", report]
    argv += ["--min-coverage", str(max(targets))] if targets else ["--observe-only"]
    argv += ["--bypassing", f"{chain['scan_enable']}={capture}",
             "--bypassing", chain["scan_in"] + "=0"]
    if reset["shift_value"] == 1:
        argv.append("--reset-active-low")
    try:
        # Generate for branch faults (the production grading's fault model) and
        # free the reset in capture only where the netlist shows it is synchronous.
        for library in _atpg_libraries(config, state["nl"]):
            argv += ["--liberty", library]
        argv += ["--vector-budget", str(BRANCH_FAULT_VECTOR_BUDGET)]
    except _LibrarySelectionError:
        pass
    process = commands.run(argv)
    data = {}
    unreadable = False
    if report.is_file():
        try:
            raw_report = report.read_text()
            data = json.loads(raw_report)
        except (OSError, ValueError):
            unreadable = True
        if not isinstance(data, dict):
            unreadable = True
            data = {}
        if not unreadable:
            canonical = project / "reports/phase2/dft/coverage.json"
            canonical.parent.mkdir(parents=True, exist_ok=True)
            canonical.write_text(raw_report)
    metrics = {key: data[key] for key in ("coverage_pct", "test_coverage_pct", "faults_total", "faults_detected")
               if data.get(key) is not None}
    valid = (data.get("coverage_measured") is True and data.get("atpg_exit") == 0
             and data.get("faults_total", 0) > 0 and _coverage_number(data.get("coverage_pct")))
    if valid:
        metrics["final_test_pattern_coverage"] = data["coverage_pct"]
    result = commands.result(metrics, [report] if report.is_file() else [],
        "Raw stuck-at fault coverage on the cut model is observed; the declared test-coverage target is "
        "judged on the production test set by the final test-pattern replay row.")
    if unreadable:
        result["detail"] += " The current fault coverage report is unreadable."
    if "cell_model_zero_delay" in data:
        import cell_model_zero_delay
        disclosed = cell_model_zero_delay.disclosure(data["cell_model_zero_delay"])
        if disclosed:
            result["detail"] += " " + disclosed
    status, code = _stuck_at_status(process.returncode if process else None, data, valid)
    if process is not None and code != process.returncode:
        result["exit_code"] = code
    result["native_steps"] = [{"name": "fault_atpg_run", "ran": process is not None,
                               "exit_code": code, "status": status}]
    if valid:
        topup_detail = _deterministic_topup(project, directory, state, config, chain, capture, reset, data, clocks[0])
        if topup_detail:
            result["detail"] += " " + topup_detail
    before = time.perf_counter()
    try:
        if not state.get("odb") or not Path(str(state["odb"])).is_file():
            raise StepException("Native scan ODB is missing for protocol replay")
        metrics.update(replay(SimpleNamespace(config=config, step_dir=str(directory)),
                              State.load(dict(state)), "test_protocol_errors"))
        protocol = {"name": "Icarus scan protocol", "ran": True, "exit_code": 0, "status": "PASS"}
    except StepException as exc:
        protocol = {"name": "Icarus scan protocol", "ran": False, "exit_code": None,
                    "status": "NOT_MEASURED", "detail": str(exc)}
    except StepError as exc:
        protocol = {"name": "Icarus scan protocol", "ran": True, "exit_code": 1,
                    "status": "FAIL", "detail": str(exc)}
    result["tool_seconds"] += time.perf_counter() - before
    result["native_steps"].append(protocol)
    result["metrics"] = metrics
    result["reports"] += [str(path) for path in directory.glob("scan_*") if path.is_file()]
    return _with_reset_test(result, project, directory, state=state, config=config, reset=reset, capture=capture,
                            libraries=capture_libraries, valid=valid)


def _with_reset_test(result, project, directory, *, state, config, reset, capture, libraries, valid):
    """Step 74's last action, by construction: it runs after Fault and any top-up and is stuck_at's
    return (test_scan_reset_test checks that)."""
    if not valid:
        return result
    import scan_reset_test

    detail, step, reports = scan_reset_test.generate(project, directory, state=state, config=config, reset=reset,
                                                     capture_level=capture, libraries=libraries)
    result["detail"] += (" " + detail) if detail else ""
    result["native_steps"] += [step] if step else []
    result["reports"] += reports
    return result


def _deterministic_topup(project, directory, state, config, chain, capture, reset, data, clock):
    """When a declared stuck-at target exists and Fault's vectors miss it, target every fault they
    leave undetected (stuck_at_topup) and append the kept tests to Fault's TVInfo, but only after a
    native Icarus replay of exactly those vectors on the implementation netlist reproduces every
    expected response. Anything else, an error included, leaves Fault's tv.json byte for byte and
    Step 74's status and numbers as they are. Returns one detail sentence ("" when not run)."""
    if data.get("stuck_at_ge_target") is not False:
        return ""
    source = project / "phase2/stage2/dft/tv.json"
    folder = directory / "stuck_at_topup"
    report = {}
    try:
        original = source.read_bytes()
    except OSError as exc:
        return f"Deterministic top-up not run: Fault's TVInfo is unreadable ({exc})."
    try:
        import production_test_fault_grade as grader
        import stuck_at_topup

        folder.mkdir(parents=True, exist_ok=True)
        fixed = {chain["scan_enable"]: int(capture), chain["scan_in"]: 0}
        if str(data.get("reset_in_capture") or "").startswith("held"):
            fixed[reset["signal"]] = int(reset["shift_value"])
        netlist_text = Path(state["nl"]).read_text()
        input_ports = None
        ports, _ = grader.top_ports(netlist_text, config["DESIGN_NAME"])
        if any(port["direction"] == "inout" for port in ports):
            from sdf_gate_sim import declared_dut_binding
            input_ports = declared_dut_binding(project, None, netlist_text).get("input_ports") or {}
        document = json.loads(original)
        updated, report = stuck_at_topup.topup(netlist_text, config["DESIGN_NAME"], _atpg_libraries(config, state["nl"]),
                                               document, clock=clock, fixed=fixed, work=folder,
                                               input_ports=input_ports)
        appended = (updated or {}).get("coverageList", [])[len(document["coverageList"]):]
        if updated is not None and appended:
            replay = _native_topup_replay(project, folder, state, config, document, appended)
            report["native_replay"] = replay
            if replay.get("verdict") == "PASS" and replay.get("good_machine_errors") == 0 \
                    and replay.get("vector_count") == len(appended):
                (folder / "fault_tv.json").write_bytes(original)
                staged = source.with_name(".tv.json.topup")
                staged.write_text(json.dumps(updated) + "\n")
                os.replace(staged, source)
                report["applied"] = True
            else:
                report.update(status="NOT_APPLIED", detail="the native replay of the appended vectors did not "
                              f"reproduce their responses ({replay.get('detail') or replay.get('verdict')})")
        elif updated is not None:
            report.update(status="NOT_APPLIED", detail="no vector to append")
    except Exception as exc:   # the top-up never changes Step 74's own result
        report = {**report, "status": "NOT_MEASURED", "detail": f"{type(exc).__name__}: {exc}"}
    if not report.get("applied"):
        try:
            if source.read_bytes() != original:
                source.write_bytes(original)
            for leftover in (source.with_name(".tv.json.topup"), folder / "fault_tv.json"):
                leftover.unlink(missing_ok=True)
        except OSError as exc:
            report["restore_error"] = str(exc)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "stuck_at_topup.json").write_text(json.dumps(report, indent=1) + "\n")
    except (OSError, TypeError, ValueError):
        pass
    if not report.get("applied"):
        return f"Deterministic top-up not applied: {report.get('detail')}."
    return (f"Deterministic top-up: {report['kept_vectors']} vectors appended to Fault's "
            f"{report['fault_vectors']}, their responses reproduced by a native replay "
            f"({report['native_replay']['vector_count']} vectors, 0 mismatches). Generation bookkeeping, "
            f"not a coverage figure (the coverage above is Fault's; the production grade decides detection): "
            f"of {report['targeted']} faults Fault's vectors leave undetected, the top-up's own fault simulation "
            f"sees {report['newly_detected']} detected by the appended vectors, the solver finds no test under "
            f"the capture constraints for {report['untestable_under_frame_constraints']}, {report['aborted']} "
            f"were not decided; {report['undecided_unknown_source']} faults read an unknown source and were "
            f"not targeted.")


def _native_topup_replay(project, folder, state, config, document, rows):
    """Icarus replay (the final pattern replay's own bench and step) of `rows` only, before they are
    published: {"verdict", "vector_count", "good_machine_errors", "detail"}."""
    import atpg_pattern_replay as producer
    from librelane.state import DesignFormat
    from librelane_plugins.librelane_plugin_vibeic import TestPatternReplay

    work = folder / "native_replay"
    manifest = producer.prepare_stuck_at_replay(project, work, state=state, config=config,
                                                document={**document, "coverageList": rows},
                                                case_id="stuck_at_topup")
    step = SimpleNamespace(id=TestPatternReplay.id, step_dir=str(work / "run"),
                           config={"VIBEIC_PATTERN_MANIFEST": str(manifest)}, _run=TestPatternReplay._run)
    detail = None
    try:
        TestPatternReplay.run(step, {DesignFormat.NETLIST: state["nl"]})
    except Exception as exc:   # a FAIL or a missing input: the results file (if any) says which
        detail = f"{type(exc).__name__}: {exc}"
    results = work / "run" / "pattern_replay_results.json"
    if not results.is_file():
        return {"verdict": "NOT_MEASURED", "detail": detail or "no replay results"}
    data = json.loads(results.read_text())
    runs = data.get("runs") or []
    return {"verdict": data.get("verdict"), "good_machine_errors": data.get("good_machine_errors"),
            "vector_count": runs[0].get("vector_count") if len(runs) == 1 else None,
            "detail": detail, "results": str(results)}


def path_delay(project, directory, *, state, config):
    import path_delay_fault_atpg_run as producer
    canonical = project / "reports/phase2/dft/path_delay_coverage.json"
    canonical.unlink(missing_ok=True)
    state, config = state or {}, config or {}
    corner = config.get("DEFAULT_CORNER", "")
    clock = config.get("CLOCK_PORT")
    clocks = [clock] if isinstance(clock, str) else clock or []
    spef = state.get("spef") or {}
    if isinstance(spef, dict):
        spef = next((path for pattern, path in spef.items() if fnmatch.fnmatchcase(corner, pattern)), None)

    try:
        selected = _atpg_libraries(config, state.get("nl"))
    except _LibrarySelectionError as exc:
        return {"ran": False, "exit_code": None, "detail": str(exc)}
    if not state.get("nl") or not state.get("sdc") or not spef or not selected or len(clocks) != 1:
        return {"ran": False, "exit_code": None,
                "detail": "Path-delay ATPG needs native NL, SDC, SPEF, one clock and the selected corner's Liberty."}
    if any(not Path(path).is_file() for path in selected):
        return {"ran": False, "exit_code": None, "detail": "A selected native timing Liberty is missing."}
    try:
        controls = _capture_controls(project, clocks[0], state["nl"], selected)
    except _CaptureLevelUndeclared as exc:
        return {"ran": False, "exit_code": None, "detail": str(exc)}
    relative = lambda path: os.path.relpath(path, project)
    started = time.perf_counter()
    code, data = producer.run_pdf_atpg(project, netlist_rel=relative(state["nl"]),
        cut_rel=relative(directory / "cut_netlist.v"), flat_rel=relative(directory / "flat_core.v"),
        sta_netlist=relative(state["nl"]), sdc=relative(state["sdc"]), spef=relative(spef),
        liberty=selected[0], top=config["DESIGN_NAME"], clock=clocks[0], dff_cells=None,
        k=0, floor=None,
        timing_fraction=producer.TIMING_FRACTION_DEFAULT, pdk_dir=None,
        timing_source={"corner": corner, "liberties": list(selected)},
        capture_controls=controls)
    report = directory / "path_delay_coverage.json"
    report.write_text(json.dumps(data, indent=2) + "\n")
    canonical.parent.mkdir(parents=True, exist_ok=True)
    canonical.write_text(report.read_text())
    metrics = {key: data[key] for key in ("pdf_sensitised_coverage_pct", "pdf_robust_coverage_pct",
               "pdf_sensitised_fault_coverage_pct", "graded_paths", "testable_paths", "sensitised_paths",
               "robust_paths", "false_or_held_paths", "at_speed_meaningful_paths") if data.get(key) is not None}
    if _coverage_number(data.get("pdf_sensitised_coverage_pct")):
        metrics["path_fault_coverage"] = data["pdf_sensitised_coverage_pct"]
    missing = (code == 2 or data.get("verdict") in {"NOT_APPLICABLE", "NOT_MEASURED", "BLOCKED"}
               or code == 0 and "path_fault_coverage" not in metrics)
    status = "NOT_MEASURED" if missing else "FAIL" if code else "PASS"
    return {"ran": True, "exit_code": code, "metrics": metrics, "reports": [str(report)],
            "tool_seconds": time.perf_counter() - started,
            "native_steps": [{"name": "path_delay_fault_atpg_run", "ran": True, "exit_code": code, "status": status}],
            "detail": f"Native path sensitisation of the longest path into every endpoint at {corner}; "
                      f"at-speed meaningful paths={data.get('at_speed_meaningful_paths', 'NOT_MEASURED')}. "
                      + "; ".join(data.get("reasons", []))}


def small_delay(project, directory, *, config, state=None, sta_screen=True, fault_dropping=False,
                serial_supplement=False):
    import sdd_atpg_run as producer
    from flow_engine import document_value

    # Written again only by a native grade below: no return may leave an earlier run's record behind.
    (Path(project) / SDD_GRADED_SELECTION).unlink(missing_ok=True)
    source = project / "reports/phase2/dft/path_delay_coverage.json"
    clock = (config or {}).get("CLOCK_PORT")
    clocks = [clock] if isinstance(clock, str) else clock or []
    if not source.is_file() or len(clocks) != 1:
        detail = "Small-delay grading needs the native path-delay report and one functional clock."
        result = {"ran": False, "exit_code": None, "detail": detail}
        if serial_supplement:
            result["metrics"] = {"sdd_native_serial_supplement": {"status": "NOT_MEASURED", "detail": detail}}
        return result
    fraction = document_value(project, {"metric": "sdd_margin_fraction"})
    margin = document_value(project, {"metric": "sdd_margin_ns"})
    args = SimpleNamespace(clock=clocks[0], top=config["DESIGN_NAME"], dt2_json=str(source),
        dt1_json=None, no_run_dt1=True,
        margin_fraction=fraction if fraction is not None else producer.SDD_MARGIN_FRACTION_DEFAULT,
        margin_ns=margin)
    started = time.perf_counter()
    code, data = producer.run_sdd_atpg(project, args, None)
    report = directory / "sdd_coverage.json"
    report.write_text(json.dumps(data, indent=2) + "\n")
    canonical = project / "reports/phase2/dft/sdd_coverage.json"
    canonical.write_text(report.read_text())
    metrics = {key: data[key] for key in ("graded_faults", "strong", "weak", "undetected_at_speed",
               "sdd_binary_strong_coverage_pct", "sdd_slack_weighted_coverage_pct", "margin_ns", "clock_period_ns")
               if data.get(key) is not None}
    metrics["missing_document_targets"] = (["SDD defect margin"]
        if fraction is None and margin is None else [])
    metrics["sdd_model_scope"] = "plugin estimate only; margin/slack is not native fault coverage"
    missing = (code == 2 or data.get("verdict") in {"NOT_APPLICABLE", "NOT_MEASURED", "BLOCKED"}
               or code == 0 and not _coverage_number(data.get("sdd_slack_weighted_coverage_pct")))
    # The estimate step reports its own run; native SDD coverage is the Icarus step's.
    status = "NOT_MEASURED" if missing else "FAIL" if code else "PASS"
    estimate = "Plugin margin/slack estimate (diagnostic only). " + "; ".join(data.get("reasons", []))
    steps = [{"name": "sdd_atpg_run", "ran": True, "exit_code": code, "status": status}]
    origin = ("declared sdd_margin_ns" if margin is not None else
              "declared sdd_margin_fraction x clock period" if fraction is not None else
              f"plugin default {producer.SDD_MARGIN_FRACTION_DEFAULT} x clock period (no declared margin)")
    native, native_steps, native_detail = _native_small_delay(project, directory, state=state or {}, config=config,
                                                              margin_ns=float(data.get("margin_ns") or 0),
                                                              **({} if sta_screen else {"sta_screen": False}),
                                                              **({"fault_dropping": True} if fault_dropping else {}),
                                                              **({"serial_supplement": True} if serial_supplement else {}))
    if serial_supplement:
        native.setdefault("sdd_native_serial_supplement",
                          {"status": "NOT_MEASURED", "detail": native_detail})
    native["sdd_native_small_delay_source"] = origin
    native_detail = f"Small-delay size {data.get('margin_ns')} ns from the {origin}. " + native_detail
    metrics.update(native)
    if "sdd_graded_fault_coverage" not in native:
        # No native coverage number: the row cannot pass on the estimate.
        native_steps = native_steps or [{"name": "Icarus.SmallDelayFaultGrade", "ran": False, "exit_code": None,
                                         "status": "NOT_MEASURED", "detail": native_detail}]
        native_steps = [{**item, "status": "NOT_MEASURED"} if item["status"] == "PASS" else item
                        for item in native_steps]
    failed = status == "FAIL" or any(item["status"] == "FAIL" for item in native_steps)
    grades = list(Path(directory).rglob("production_test_grade.json"))
    linked = Path(directory) / "transition"
    if linked.is_symlink():  # a sharded grade's prepared directory (sdd_shards): its seal, plan and shards too
        from sdd_shards import SddShards

        grades += [linked / path.relative_to(linked.resolve())
                   for path in linked.resolve().rglob("production_test_grade.json")]
        grades += [linked / path.relative_to(linked.resolve())
                   for path in SddShards(linked.resolve()).disclosed() if path.is_file()]
    reports = [source, report, *dict.fromkeys(grades)]
    primary_grade = directory / "transition/serial/sdd_fault_grade"
    if primary_grade.is_symlink():
        serial = primary_grade.resolve().parent
        reports.extend((serial / "transition_serial.stil",
                        serial / "native_transition_serial_readback/stil_roundtrip.json"))
    return {"ran": True, "exit_code": 1 if failed else 0, "metrics": metrics,
            "reports": list(map(str, reports)),
            "tool_seconds": time.perf_counter() - started,
            "native_steps": [*steps, *native_steps],
            "detail": native_detail + " " + estimate}


def _native_small_delay(project, directory, *, state, config, margin_ns, sta_screen=True,
                        fault_dropping=False, serial_supplement=False):
    """Native SDD fault coverage: transition patterns generated on this implementation, written as
    the serial tester STIL, fault-simulated in Icarus with the default corner's SDF and a small
    delay of the disclosed margin at every transition fault site of the chip pins.

    `sta_screen` (default): a fault whose OpenSTA slack in every tester timing mode clears the
    delay plus a reserve is not simulated and stays undetected in the population
    (production_test_fault_grade.small_delay_screen; faults the program never excites are
    not_excited_faults'). If a declared floor is then missed, every slack-screened and held fault is
    simulated before the row can fail; the monitored not-excited rule still applies."""
    corner = config.get("DEFAULT_CORNER")
    sdfs = state.get("sdf") if isinstance(state.get("sdf"), dict) else {}
    mtm = {"min": "MINIMUM", "nom": "TYPICAL", "max": "MAXIMUM"}.get(str(corner).split("_")[0])
    step = {"name": "Icarus.SmallDelayFaultGrade", "ran": False, "exit_code": None, "status": "NOT_MEASURED"}
    if not state.get("nl") or corner not in sdfs or not Path(str(sdfs[corner])).is_file() or mtm is None or margin_ns <= 0:
        step["detail"] = (f"Native SDD fault simulation needs the implementation netlist, the default corner's "
                          f"({corner}) SDF and a positive small-delay margin; margin {margin_ns} ns, "
                          f"SDF corners {sorted(sdfs)}.")
        return {}, [step], step["detail"]
    from librelane.steps import StepException
    from sdd_shards import SCREEN_INPUT, SddShards

    folder = Path(directory) / "transition"
    delay_ps = round(margin_ns * 1000)
    try:
        # VIBEIC_SDD_SHARDS: prepare the grade there, or merge the spans graded from it.
        shards = SddShards.from_environment()
        if shards is not None:
            sealed = (state["nl"], sdfs[corner], delay_ps, _atpg_libraries(config, state["nl"]))
            shards.attach(folder)
            if shards.prepared():
                shards.check(*sealed)
            sta_screen = sta_screen and shards.screen
    except (OSError, ValueError) as exc:
        step["detail"] = f"Sharded small-delay grade refused: {exc}"
        return {}, [step], step["detail"]
    try:
        # Resolve the same scan inputs as export before the expensive SAT run.
        from atpg_pattern_replay import _context
        import sdf_gate_sim as native_sdf

        _context(project, state, config)
        cells = native_sdf.netlist_used_cells(Path(state["nl"]).read_text())
        if native_sdf.gf180_timing_families(cells):
            deck = Path(sdfs[corner])
            native_sdf._check_sdf_state_owner(project, deck, state["nl"], corner, deck.read_text())
        if shards is not None and shards.prepared():
            # Generated and exported by the preparation this directory holds (checked above).
            report = json.loads((folder / "atpg/transition_fault_atpg_run.json").read_text())
            serial_detail, serial_steps = "", []
        else:
            (folder / "atpg").mkdir(parents=True)
            generation = transition(project, folder / "atpg", state=state, config=config, canonical_report=False,
                                    compact_loc=True, **({"fault_dropping": True} if fault_dropping else {}))
            failed = [item for item in generation.get("native_steps", []) if item["status"] != "PASS"]
            report = json.loads((folder / "atpg/transition_fault_atpg_run.json").read_text())
            if failed or report.get("verdict") != "PASS":
                raise StepException(f"transition ATPG on this implementation: verdict {report.get('verdict')}")
            serial_detail, serial_steps = _serial_stil(project, folder, state=state, config=config,
                                                       model="transition", report=report)
        expanded = [path for path in sorted(folder.rglob("native_stil_expanded.json"))
                    if json.loads((path.parent / "stil_roundtrip.json").read_text()).get("form") == "serial_scan_protocol"]
        if serial_steps or len(expanded) != 1:
            raise StepException("serial transition STIL not produced and read back: " + serial_detail)
    except (StepException, OSError, ValueError, KeyError) as exc:
        step["detail"] = f"Native SDD fault simulation has no tester pattern set: {exc}"
        return {}, [step], step["detail"]
    chain = [cell for item in read_expanded(expanded[0]).get("scan_chains", [])
             for cell in item.get("cells", [])]
    # Faults are graded with the scan state set directly where the design allows it (the serial
    # program's fault-free replay still proves the tester file); otherwise on the serial program.
    try:
        parallel_scan = _parallel_scan_controls(project, state, config)
    except _CaptureLevelUndeclared as exc:
        step["detail"] = f"Native SDD fault simulation has no scan-enable shift level: {exc}"
        return {}, [step], step["detail"]
    sdf = {"path": sdfs[corner], "mtm": mtm, "corner": corner, "project": project, "netlist": state["nl"]}
    grade_options = {"state": state, "config": config, "chain": chain, "model": "transition",
                     "delay_ps": delay_ps, "sdf": sdf, "parallel_scan": parallel_scan, "sta_screen": sta_screen,
                     **({"sdd_serial_supplement": True} if serial_supplement else {})}
    original_grade = expanded[0].parent.parent / "sdd_fault_grade"
    selected, selection_detail = (None, "") if shards is not None else _compact_small_delay(
        project, folder, expanded[0], report, grade_options)
    if shards is not None:
        graded, steps, detail = _sharded_small_delay(project, shards, expanded[0], original_grade, grade_options,
                                                     inputs=sealed)
    elif selected is None:
        graded, steps, detail = _grade_production_set(expanded[0], original_grade, **grade_options)
    else:
        selected_grade, (graded, steps, detail) = selected
        original_grade.symlink_to(os.path.relpath(selected_grade, original_grade.parent), target_is_directory=True)
    if sta_screen and _screen_misses_floor(project, graded, original_grade):
        graded, steps, detail = _unscreened_small_delay(original_grade, shards, grade_options)
    detail = selection_detail + detail
    steps = [{**item, "name": "Icarus.SmallDelayFaultGrade", "corner": corner} for item in steps]
    metrics = {key.replace("production_test_transition_", "sdd_native_"): value for key, value in graded.items()}
    if _coverage_number(metrics.get("sdd_native_coverage_lower")):
        metrics["sdd_graded_fault_coverage"] = metrics["sdd_native_coverage_lower"]
    _record_small_delay_grade(project, report, metrics, steps)
    return metrics, steps, ("Native small-delay-defect fault simulation at " + str(corner) + ": " + _loc_note(report)
                            + detail.replace("Production transition set", "transition set"))


def _screen_misses_floor(project, graded, grade_dir):
    """Whether faults the static screen kept from simulation (slack-screened, or held by the program)
    left the native lower bound under a declared floor. The monitored not-excited faults do not
    count: that control runs with or without the screen, so a grade without the screen books them too."""
    from production_test_fault_grade import screen_kept
    from sdd_report import read

    if not screen_kept(read(Path(grade_dir) / "production_test_grade.json")):
        return False
    try:
        target = coverage_target(project, "sdd_graded_fault_coverage")
    except ValueError:
        return False   # an unresolved declaration is the row's own NOT_MEASURED, never a FAIL
    lower = graded.get("production_test_transition_coverage_lower")
    return target is not None and _coverage_number(lower) and lower < target


def _unscreened_small_delay(grade_dir, shards, options):
    """The screen may not decide a FAIL: grade the same pattern set again without it, so every
    slack-screened and held fault is simulated (the monitored not-excited rule still applies). The
    screened grade is kept beside it as `<grade directory>_screened`."""
    from sdd_shards import SCREEN_INPUT

    step = {"name": "Icarus.SmallDelayFaultGrade", "ran": False, "exit_code": None, "status": "NOT_MEASURED"}
    if shards is not None:
        step["detail"] = (f"The static screen left the native lower bound under the declared floor; prepare a new, "
                          f"empty VIBEIC_SDD_SHARDS directory with {SCREEN_INPUT}=off so every slack-screened and "
                          "held fault is simulated (the monitored not-excited rule still applies).")
        return {}, [step], step["detail"]
    grade_dir = Path(grade_dir).resolve()
    expanded = Path(json.loads((grade_dir / "production_test_grade.json").read_text())["pattern_set"])
    grade_dir.rename(grade_dir.with_name(grade_dir.name + "_screened"))
    graded, steps, detail = _grade_production_set(expanded, grade_dir, **{**options, "sta_screen": False})
    return graded, steps, ("The static screen left the native lower bound under the declared floor; every "
                           "slack-screened and held fault simulated; the monitored not-excited rule still applies. "
                           + detail)


def _sharded_small_delay(project, shards, expanded, work, options, *, inputs):
    """The same grade, prepared here and merged from spans graded elsewhere (sdd_shards).
    `inputs`: what the preparation is sealed with (SddShards.seal). A merged grade's detail names
    the plan and the shard count."""
    from sdd_report import read, _referenced_report

    step = {"name": "Icarus.SmallDelayFaultGrade", "ran": False, "exit_code": None, "status": "NOT_MEASURED"}
    if options["parallel_scan"] and _referenced_report(project, read(project / "input/sdd_observations.json"),
                                                       "loc_witnesses"):
        # The witness selection grades every candidate set in turn; it cannot wait for shards.
        step["detail"] = "Sharded small-delay grade refused: the LOC witness selection grades in this process."
        return {}, [step], step["detail"]
    if shards.prepared():
        graded, steps, detail = _grade_production_set(expanded, work, **options, fault_shards=shards.outputs())
        route = shards.merged_detail()
        return graded, [{**item, "detail": route + item.get("detail", "")} for item in steps], route + detail
    graded, steps, detail = _grade_production_set(expanded, work, **options, shard_spans=shards.spans)
    if not shards.prepared():  # the controls did not pass: the grade's own result stands
        return graded, steps, detail
    shards.seal(*inputs)
    detail = shards.prepared_detail()
    return {}, [{**item, "status": "NOT_MEASURED", "detail": detail} for item in steps], detail


def _compact_small_delay(project, folder, expanded, report, options):
    """Try the measured LOC witness pool before grading the unselected set."""
    from librelane.steps import StepException
    from sdd_pattern_select import compact
    from sdd_report import read, _referenced_report

    config, state = options["config"], options["state"]
    index = read(project / "input/sdd_observations.json")
    witnesses = _referenced_report(project, index, "loc_witnesses")
    if not witnesses or not options["parallel_scan"]:
        return None, ""
    try:
        current = None
        attempt = 0

        def replay(patterns):
            nonlocal current, attempt
            attempt += 1
            candidate = folder / "compacted" / str(attempt)
            detail, steps = _serial_stil(project, candidate, state=state, config=config, model="transition",
                                         report=report, pattern_ids=patterns)
            serial = candidate / "serial"
            decoded = serial / "native_transition_serial_readback/native_stil_expanded.json"
            if steps or not decoded.is_file():
                raise ValueError(detail)
            work = serial / "sdd_fault_grade"
            # Replay unscreened witness pools without dropping sites by default.
            replay_options = options if witnesses["screened"] else {**options, "sta_screen": False}
            current = work, _grade_production_set(decoded, work, **replay_options)
            if any(step["status"] != "PASS" for step in current[1][1]):
                raise ValueError(current[1][2])
            return read(work / "production_test_grade.json")

        count = read(expanded.parent / "stil_roundtrip.json")["readback_patterns"]
        result = compact(witnesses, replay, pattern_count=count)
        return current, f"Ordered LOC witnesses selected {len(result.patterns)} of {count} patterns. "
    except (StepException, KeyError, OSError, TypeError, ValueError) as exc:
        return None, f"LOC compaction unavailable, retained the original program: {exc}. "


def _stuck_at_stil_export(project, directory, *, state, config):
    from flow_dft_steps import scan_intent
    from flow_native_adapters import Commands
    from librelane.steps import StepException
    from sdc_constraints import bench_output_deadline

    output = directory / "stuck_at.stil"
    try:
        controls, _reset = scan_intent(project)
        timing = bench_output_deadline(Path(str(state["sdc"])).read_text(),
            controls["scan_out"], controls["clock"], float(config["CLOCK_PERIOD"]))
        logs = directory / "native_stil_export"
        logs.mkdir(exist_ok=True)
        process = Commands(logs).run(["fault", "export", project / "phase2/stage2/dft/tv.json",
            "--output-stil", output, "--period-ns", str(timing["clock_period_ns"]),
            "--sample-offset-ns", str(timing["sample_offset_ns"])])
        if process is not None and process.returncode == 0 and output.is_file():
            from native_stil_readback import measure
            readback = measure(project / "phase2/stage2/dft/tv.json", output,
                directory / "native_stil_readback", period_ns=timing["clock_period_ns"],
                sample_ns=timing["sample_offset_ns"])
            observation = (f"Native export readback errors: {readback['errors']} on {readback['vectors']} stuck-at vectors."
                           if readback["measured"] else "Native export readback not measured: " + readback["reason"] + ".")
            return "Native stuck-at STIL exported as cut parallel stimulus/response. " + observation
        reason = ("Fault executable unavailable" if process is None else
                  f"native command exited {process.returncode} without a completed STIL export")
        output.unlink(missing_ok=True)
    except (StepException, OSError, ValueError, TypeError, KeyError) as exc:
        reason = str(exc)
    return "STIL export not produced for stuck_at: " + reason + "."


def _serial_stil(project, directory, *, state, config, model="stuck_at", report=None, pattern_ids=None):
    """Serial scan-protocol STIL of one model: (detail, native steps that decide the row).

    Only an image STIL writer/reader without the scan-protocol modes leaves the
    row as it was; once they are there, a set that cannot be written or read
    back is a production test file that was not produced or verified.
    """
    import serial_scan_stil
    from librelane.steps import StepException

    capable, reason = serial_scan_stil.scan_tools_capable()
    if not capable:
        return f"Serial scan-protocol {model} STIL not produced: {reason}.", []
    pads, plan, note, untested = [], [], "", {}
    if model == "stuck_at" and state.get("nl"):
        import pad_parametric
        netlist_text = Path(str(state["nl"])).read_text()
        pads = pad_parametric.chip_pads(netlist_text, config)
        try:
            untested = pad_parametric.untested_pads(netlist_text, config)
        except OSError as exc:
            untested, note = {}, f" Pad cells without parametric data not identified: {exc}."
        if untested:
            note = (f" {sum(untested.values())} pad instances of cells {', '.join(untested)} have no "
                    "parametric data: not tested.")
        if pads and not pad_parametric.statements_capable():
            pads, note = [], note + " Pad parametric section not written: the image's openstil-write has no ParametricMeasure records."
        plan = pad_parametric.measurement_plan(pads)
    try:
        results = serial_scan_stil.export(project, directory / "serial", state=state, config=config,
                                          model=model, report=report, parametric=plan,
                                          **({"pattern_ids": pattern_ids} if pattern_ids is not None else {}))
    except (StepException, OSError, ValueError) as exc:
        detail = f"Serial scan-protocol {model} STIL not produced: {exc}."
        return detail, [{"name": f"Serial {model} STIL export (OpenSTIL)", "ran": True, "exit_code": None,
                         "status": "NOT_MEASURED", "detail": detail}]
    details, steps = [], []
    for output, readback, facts in results:
        if not readback["measured"]:
            details.append(f"{output.name} written; native read-back not measured: {readback['reason']}.")
            steps.append({"name": f"Serial STIL native read-back ({output.name})", "ran": True, "exit_code": None,
                          "status": "NOT_MEASURED", "detail": details[-1]})
            continue
        if readback["errors"]:
            steps.append({"name": f"Serial STIL native read-back ({output.name})", "ran": True, "exit_code": 1,
                          "status": "FAIL", "detail": f"{readback['errors']} mismatches against the native ATPG data."})
        details.append(f"{output.name} at the chip pins: a chain (flush) test of {facts['chain_patterns']} patterns "
                       f"({readback['chain_test_strobes']} scan-out strobes, {readback['chain_test_mismatches']} mismatches) "
                       + (f"then {facts['leading_patterns']} reset-test pattern(s) "
                          f"({readback.get('reset_test_patterns', 0)} read back as reset captures), "
                          if facts.get("leading_patterns") else "")
                       + f"then {facts['patterns']} patterns, {facts['cells']} scan cells, "
                       f"{facts['frames']} capture frame(s), {readback['iddq_points']} IDDQ strobe points, "
                       f"{readback['tester_cycles']} tester cycles of {facts['period_ns']} ns "
                       f"({readback['test_time_ns']} ns); native read-back rebuilt every flop's load/unload "
                       f"and every capture frame with {readback['errors']} mismatches.")
        if facts.get("parametric_measurements"):
            details.append(f"{facts['parametric_measurements']} pad parametric measurements written and "
                           f"{readback['parametric_statements']} read back"
                           + (f"; not produced: {facts['parametric_unproduced']}" if facts["parametric_unproduced"] else "")
                           + ".")
    if pads:
        detail, step = _pad_parametric_detections(directory / "serial", pads, results, state=state, config=config,
                                                  untested=untested)
        details.append(detail)
        steps.extend([step] if step else [])
    return " ".join(details) + note, steps


def _pad_parametric_detections(directory, pads, results, *, state, config, untested=None):
    """Grade the pad faults on the PDK pad cells and write the detections file the fault grading reads."""
    import pad_parametric

    stuck = [readback for output, readback, facts in results if output.name == "stuck_at_serial.stil"]
    expanded = directory / "native_stuck_at_serial_readback/native_stil_expanded.json"
    if not stuck or not stuck[0].get("measured") or not expanded.is_file():
        return "Pad parametric faults not graded: the stuck-at STIL was not read back.", None
    return _grade_pad_faults(directory, pads, expanded, state=state, config=config, untested=untested)


def _grade_pad_faults(directory, pads, expanded, *, state, config, untested=None):
    """Grade the pad faults on the PDK pad cells against the statements a read-back STIL carries."""
    import pad_parametric

    try:
        grading = pad_parametric.grade_cells(directory / "pad_parametric", pads, config)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        detail = f"Pad parametric grading (ngspice) not measured: {exc}."
        return detail, {"name": "Pad parametric grading (ngspice)", "ran": True, "exit_code": None,
                        "status": "NOT_MEASURED", "detail": detail}
    measured = pad_parametric.measured_statements(read_expanded(expanded))
    content = pad_parametric.classify(pads, grading, measured)
    content["iddq_fault_free_prediction"] = pad_parametric.design_leakage(Path(str(state["nl"])).read_text(), config)
    content["pad_cells_without_parametric_data"] = untested or {}
    (directory / "pad_parametric_detections.json").write_text(json.dumps(content, indent=2) + "\n")
    return (f"Pad parametric grading on the PDK pad cells: {len(content['detected'])} faults detected by "
            f"read-back measurements against PDK limits, {len(content['iddq_observations'])} visible only in the "
            f"quiescent supply current (not credited), {len(content['no_dc_effect'])} with no DC effect, "
            f"{len(content['undetected'])} undetected."), None


TIMED_REPLAY_OPTION = "VIBEIC_STEP98_TIMED_REPLAY"


def _serial_timed_replay(project, directory, *, state, config):
    """Each serial STIL at every SDF corner. The stuck-at program is replayed whole, as before. The
    transition (at-speed) program of a full-scan design, by default (convention
    flow/rtl_conventions.json#step98_timed_replay): the serial program's opening part (chain test,
    first load, capture and unload) replayed whole with SDF, plus a parallel scan-load timed replay of
    every pattern's last shift edge, scan-enable fall, launch and capture. `VIBEIC_STEP98_TIMED_REPLAY=
    whole` asks for the whole serial program; it is also the fallback whenever the split does not
    apply, fails in any way, or does not give a PASS or FAIL at every corner. The zero-delay serial
    replay of the whole program is the fault grade's fault-free control (counted by _final_patterns)."""
    import serial_scan_stil
    from atpg_pattern_replay import _context
    from librelane.steps import StepException

    expanded = []
    for path in sorted(directory.rglob("native_stil_expanded.json")):
        model = json.loads((path.parent / "stil_roundtrip.json").read_text()).get("model")
        if model in ("stuck_at", "transition"):
            expanded.append((model, path))
    metrics, steps, details = {}, [], []
    whole_asked = os.environ.get(TIMED_REPLAY_OPTION) == "whole"
    scan = None
    if expanded and not whole_asked:
        try:
            scan = _parallel_scan_controls(project, state, config)
        except Exception:
            scan = None
    for model, path in expanded:
        target = path.parent.parent / ("timed_replay_" + model)
        mode, why = "whole_serial", ("asked by " + TIMED_REPLAY_OPTION + "=whole" if whole_asked
                                     else "the stuck-at program is replayed whole" if model == "stuck_at"
                                     else "no documented scan-enable shift level" if scan is None else "")
        result, partial_split = None, None
        if not whole_asked and scan is not None and model == "transition":
            # The split has its own guard: any failure falls back to the whole serial replay below.
            try:
                result, why = _split_timed_replay(project, target, path, model, scan, state=state, config=config,
                                                  context=_context(project, state, config))
            except Exception as exc:
                result, why = None, f"split timed replay failed ({type(exc).__name__}: {exc})"
            if why:
                partial_split, result = result, None
            elif result is not None:
                mode = "opening_serial_plus_parallel_capture"
        split_applied = result is not None
        if model == "transition" and not split_applied:
            print(f"STIL transition replay: split_applied=false; {why}", flush=True)
        try:
            if result is None:
                result = serial_scan_stil.timed_replay(project, target, path, state=state, config=config,
                                                       context=_context(project, state, config),
                                                       # The stuck-at set is the one every die gets.
                                                       dump_activity=model == "stuck_at")
        except (StepException, OSError, ValueError, MemoryError) as exc:
            result = {"metrics": {}, "native_steps": [], "detail": str(exc)}
        rows = list(result.get("native_steps") or [])
        if model == "transition":
            if not split_applied:
                sdfs = state.get("sdf") or {}
                corners = sdfs if isinstance(sdfs, dict) else {"default": sdfs}
                reported_corners = {row.get("corner") for row in rows}
                rows.extend({"name": "Icarus.STILReplay", "corner": corner, "ran": False, "exit_code": None,
                             "status": "NOT_MEASURED", "detail": result.get("detail", "")}
                            for corner in corners if corner not in reported_corners)
            if partial_split:
                rows.extend(partial_split["native_steps"])
                serial_counts, capture_errors = {}, 0
                for row in rows:
                    timing_errors = row.get("timing_violations", 0)
                    sdf_errors = row.get("sdf_errors", 0)
                    fatals = row.get("fatal", 0)
                    if row["name"] == "Icarus.ParallelCaptureReplay":
                        capture_errors += timing_errors + sdf_errors + fatals
                        continue
                    mismatches = row.get("mismatches") or 0
                    counts = (timing_errors, sdf_errors, fatals, mismatches,
                              int(bool(row.get("exit_code")) and not mismatches))
                    # Opening is a serial prefix at this corner. The parallel
                    # capture uses a different waveform and contributes separately.
                    previous = serial_counts.get(row.get("corner"), (0,) * len(counts))
                    serial_counts[row.get("corner")] = tuple(map(max, previous, counts))
                error_count = capture_errors + sum(map(sum, serial_counts.values()))
                if error_count:
                    result.setdefault("metrics", {})["stil_timed_replay_errors"] = error_count
        if not rows:
            rows = [{"name": "Icarus.STILReplay", "ran": False, "exit_code": None,
                     "status": "NOT_MEASURED", "detail": result.get("detail", "")}]
        if model == "transition":
            rows = [{**row, "split_applied": split_applied, "split_reason": why} for row in rows]
        steps.extend({**row, "name": f"{row['name']} ({model})"} for row in rows)
        for key, value in result.get("metrics", {}).items():
            short = key.replace("stil_timed_replay_", "")
            if short in ("errors", "sdf_delays_applied", "sdf_annotation_errors"):
                metrics["stil_timed_replay_" + short] = metrics.get("stil_timed_replay_" + short, 0) + value
            metrics[f"stil_timed_replay_{model}_{short}"] = value
        metrics[f"stil_timed_replay_{model}_mode"] = mode
        details.append(f"{model} ({mode.replace('_', ' ')}" + (f"; {why}" if why else "") + "): "
                       + result.get("detail", ""))
    return metrics, steps, " ".join(details)


def _capture_memory_headroom():
    """Available bytes under the tightest visible cgroup v2 memory limit."""
    root = Path("/sys/fs/cgroup")
    try:
        membership = Path("/proc/self/cgroup").read_text().splitlines()
    except OSError:
        membership = ()
    relative = next((line[4:] for line in membership if line.startswith("0::/")), "")
    group = root / relative
    available = []
    for path in (group, *group.parents):
        if not path.is_relative_to(root):
            break
        try:
            limit = int((path / "memory.max").read_text())
        except (OSError, ValueError):
            continue
        try:
            available.append(max(0, limit - int((path / "memory.current").read_text())))
        except (OSError, ValueError):
            return 0
    return min(available, default=None)


def _capture_worker_group(registry):
    os.setsid()
    (registry / str(os.getpid())).touch()


def _measured_capture_control(job):
    import resource

    row, report = _parallel_capture_control(job)
    # The simulator and its worker can hold their memory at the same time.
    peak = sum(resource.getrusage(kind).ru_maxrss for kind in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    return {**row, "worker_peak_rss_bytes": peak * 1024}, report


def _capture_pool(jobs, workers):
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool
    import ctypes
    import signal
    from vibeic_temp import TemporaryDirectory

    # Adopt orphaned Icarus processes so the parent can stop and reap them
    # before another worker writes to the same corner directory.
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    previous = ctypes.c_int()
    set_subreaper, get_subreaper = 36, 37
    if (prctl(get_subreaper, ctypes.byref(previous), 0, 0, 0)
            or prctl(set_subreaper, 1, 0, 0, 0)):
        raise OSError(ctypes.get_errno(), "Could not enable child subreaping for timed replay")
    completed, retry, errors = {}, [], []
    try:
        with TemporaryDirectory(prefix="timed-capture-groups-") as tmp:
            registry = Path(tmp)
            try:
                with ProcessPoolExecutor(max_workers=workers, initializer=_capture_worker_group,
                                         initargs=(registry,)) as pool:
                    futures = {}
                    for job in jobs:
                        try:
                            futures[job[0]] = (job, pool.submit(_measured_capture_control, job))
                        except (BrokenProcessPool, MemoryError):
                            retry.append(job)
                    for index, (job, future) in futures.items():
                        try:
                            completed[index] = future.result()
                        except (BrokenProcessPool, MemoryError):
                            retry.append(job)
                        except Exception as exc:
                            errors.append(f"{job[1]}: {type(exc).__name__}: {exc}")
            finally:
                for marker in registry.iterdir():
                    group = int(marker.name)
                    try:
                        os.killpg(group, signal.SIGKILL)
                    except ProcessLookupError:
                        continue
                    while True:
                        try:
                            os.waitpid(-group, 0)
                        except ChildProcessError:
                            break
    finally:
        prctl(set_subreaper, previous.value, 0, 0, 0)
    return completed, retry, errors


def _timed_capture_controls(jobs, cpu_workers):
    completed = {}
    peak = 0
    reason = ""
    # Run one actual corner first; its result is also the first completed row.
    for batch, limit in ((jobs[:1], 1), (jobs[1:], cpu_workers)):
        for attempt in range(2):
            if not batch:
                break
            available = _capture_memory_headroom()
            workers = min(limit, len(batch))
            if peak and available is not None:
                workers = min(workers, available // peak)
            corners = ", ".join(str(job[1]) for job in batch)
            if not workers or available == 0:
                reason = f"insufficient cgroup memory for parallel capture at {corners} ({available} bytes free)"
                break
            print(f"STIL parallel capture at {corners}: {workers} worker(s), cgroup free bytes={available}, "
                  f"measured peak bytes={peak}, attempt={attempt + 1}", flush=True)
            try:
                results, batch, errors = _capture_pool(batch, workers)
            except (OSError, MemoryError) as exc:
                reason = f"parallel capture worker setup failed: {exc}"
                break
            completed.update(results)
            peak = max((row["worker_peak_rss_bytes"] for row, _ in completed.values()), default=0)
            if errors:
                reason = "parallel capture failed at " + "; ".join(errors)
                break
            if batch and attempt:
                reason = "parallel capture retry failed at " + ", ".join(str(job[1]) for job in batch)
            limit = max(1, workers // 2)
        if reason:
            break
    return [completed[index] for index in sorted(completed)], reason


def _split_timed_replay(project, directory, native_path, model, scan, *, state, config, context):
    """(result, why): the opening part replayed whole with SDF plus every pattern's capture window by
    the parallel scan-load bench with SDF at every corner. A nonempty reason requests whole replay;
    the result can still carry completed native observations."""
    import production_test_fault_grade as grader
    import sdf_gate_sim as native
    import serial_scan_stil
    from flow_native_adapters import container_cpus
    from flow_native_verification import hierarchy_netlist
    from native_stil_readback import read_expanded

    program = read_expanded(native_path)
    try:
        cut = grader.serial_prefix_cycles(program, scan["controls"], scan["shift_value"])
    except (ValueError, KeyError) as exc:
        return None, f"no opening part: {exc}"
    total = len(program["cycles"])
    if cut >= total:
        return None, "the opening part is the whole program (one capture)"
    seen = {_cycle_timing(cycle) for cycle in program["cycles"][:cut]}
    unseen = next((index for index in range(cut, total) if _cycle_timing(program["cycles"][index]) not in seen), None)
    if unseen is not None:
        return None, f"cycle {unseen} has a period or event timing the opening part does not have"
    try:
        orphans = _compares_outside_capture_windows(program, scan, cut)
    except (ValueError, KeyError) as exc:
        return None, f"no parallel scan-load plan: {exc}"
    if orphans:
        return None, (f"{orphans} compares after the opening part are neither in a pattern's timed capture window "
                      "nor an unload strobe compared at the scan cells, so the parallel replay would not check them")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    # Not named native_stil_expanded.json: Step 98's own discovery (timed replay, fault grade) must
    # keep finding exactly one serial program per model in this run folder.
    opening_path = directory / "opening" / "opening_program.json"
    opening_path.parent.mkdir(parents=True, exist_ok=True)
    opening_path.write_text(json.dumps({**program, "cycles": program["cycles"][:cut]}, separators=(",", ":")) + "\n")
    del program
    sdfs = state.get("sdf") or {}
    sdfs = sdfs if isinstance(sdfs, dict) else {"default": sdfs}
    netlist = Path(str(state.get("nl") or ""))
    try:
        libraries = _atpg_libraries(config, str(netlist))
    except _LibrarySelectionError as exc:
        return None, str(exc)
    work = directory / "parallel"
    work.mkdir(parents=True, exist_ok=True)
    simulated, _ = hierarchy_netlist(work, netlist, netlist.read_text(), config)
    declared = [Path(str(path)) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS") for path in config.get(key) or []]
    used = native.netlist_used_cells(simulated.read_text())
    closure = native.verilog_model_closure(declared, used)
    stubs = native.missing_empty_cell_stubs(simulated.read_text(), used,
                                            "\n".join(Path(path).read_text() for path in closure["files"]))
    stub_file = work / "physical_cells.v"
    stub_file.write_text("\n".join(f"module {name} (); endmodule" for name in stubs) + "\n")
    logic = grader.liberty_logic(libraries)

    if not sdfs:
        return None, "no SDF corner"
    jobs = [(index, corner, sdf_path, native.corner_mtm(corner), simulated, [*closure["files"], stub_file], native_path,
             work / f"corner_{index + 1}", logic, scan, project, state["nl"], config["DESIGN_NAME"],
             _pad_binding_project(simulated, config)) for index, (corner, sdf_path) in enumerate(sdfs.items())]
    # Each corner builds its own bench in its own process (the bench preparation is Python-bound).
    controls, reason = _timed_capture_controls(jobs, max(1, container_cpus(thread_budget=False)))
    capture_rows = [row for row, _ in controls]
    capture_errors = sum(row.get("timing_violations", 0) + row.get("sdf_errors", 0)
                         + row.get("fatal", 0) for row in capture_rows)

    def fallback(reason, opening_rows=(), opening_errors=0):
        measured = [row for row in (*opening_rows, *capture_rows) if row["status"] in ("PASS", "FAIL")]
        return ({"native_steps": measured, "metrics": {"stil_timed_replay_errors": opening_errors + capture_errors}}
                if measured else None), reason

    if reason:
        return fallback(reason)
    refused = [(row["corner"], row.get("detail")) for row, report in controls
               if report is None or report.get("status") != "PASS"]
    if refused:
        return fallback("parallel capture replay refused at " + "; ".join(f"{corner}: {why}" for corner, why in refused))
    try:
        opening = serial_scan_stil.timed_replay(project, directory / "opening" / "replay", opening_path, state=state,
                                                config=config, context=context, dump_activity=model == "stuck_at")
    except Exception as exc:
        return fallback(f"opening replay failed ({type(exc).__name__}: {exc})")
    opening_rows = [{**row, "name": row["name"] + " opening part"} for row in opening.get("native_steps") or []]
    opening_errors = opening.get("metrics", {}).get("stil_timed_replay_errors", 0)
    if sorted(str(row.get("corner")) for row in opening_rows) != sorted(map(str, sdfs)):
        return fallback("the opening part was not replayed at every corner: " + str(opening.get("detail", "")),
                        opening_rows, opening_errors)
    rows = [*opening_rows, *capture_rows]
    undecided = [(row["name"], row.get("corner")) for row in rows if row["status"] not in ("PASS", "FAIL")]
    if undecided:
        # A result that is neither PASS nor FAIL somewhere is less than the whole replay gives.
        return fallback(f"no PASS or FAIL at {undecided}", opening_rows, opening_errors)
    patterns = controls[0][0].get("patterns")
    metrics = {}
    if rows and (any(row["status"] == "FAIL" for row in rows) or all(row["status"] == "PASS" for row in rows)):
        metrics["stil_timed_replay_errors"] = opening_errors + capture_errors
        metrics["sdf_delays_applied"] = (opening.get("metrics", {}).get("sdf_delays_applied", 0)
                                         + sum(row.get("sdf_delays_applied") or 0 for row, _ in controls))
        metrics["sdf_annotation_errors"] = (opening.get("metrics", {}).get("sdf_annotation_errors", 0)
                                            + sum(row.get("sdf_errors", 0) for row, _ in controls))
    metrics.update(stil_timed_replay_opening_cycles=cut, stil_timed_replay_program_cycles=total,
                   stil_timed_replay_parallel_patterns=patterns)
    detail = (f"Timed with SDF at {len(sdfs)} corners: the opening part of the serial program ({cut} of {total} cycles: "
              "chain test, first load, capture and unload, scan-out at the pad), and every pattern's last shift edge, "
              f"scan-enable fall, launch and capture ({patterns} patterns, parallel scan load, captured values "
              "compared at the scan cells). Not replayed with timing: the shift cycles of every later load and unload, "
              "every output strobe in them (the unload's scan-out strobes are compared as values at the scan cells; "
              "any other compare outside a capture window refuses the split), scan enable rising back into shift, "
              "and the transition from the real pre-shift state into the last shift edge (the parallel load sets the "
              "scan inputs across that edge); the whole program is replayed without delays by the fault grade's "
              "fault-free control. Every cycle after the opening part has a period and event timing the opening "
              "part replays; other events after it outside the windows are matched by that timing only. A parallel "
              "FAIL is not re-checked by a whole replay (the stricter side: the bench can fail where the whole "
              "replay passes, never the reverse). SDF delays applied counts the opening part plus every corner's "
              "parallel bench, not comparable with a whole replay's count. Scan-mode power and IR come from the "
              "stuck-at program's whole timed replay, not from this split. "
              + opening.get("detail", "") + " Parallel capture replay: "
              + ", ".join(f"{row['corner']} {row['status']} ({row.get('checks')} compares, "
                          f"{row.get('timing_violations', 0)} violations)" for row, _ in controls) + ".")
    return {"metrics": metrics, "native_steps": rows, "detail": detail,
            "reports": [*opening.get("reports", []), *(row.get("log") for row, _ in controls if row.get("log"))]}, ""


def _compares_outside_capture_windows(program, scan, start):
    """How many output compares from cycle `start` on the parallel capture replay makes no check of,
    counted from the rows its bench actually runs (parallel_scan_plan): a compare counts unless it lies
    in a pattern's timed window (from the clock fall after the load's last shift edge up to the next
    shift edge) or is an unload strobe whose cell value the bench compares at the scan cell. ValueError
    when the plan does not apply."""
    import production_test_fault_grade as grader

    return len(grader.parallel_plan_unchecked_compares(program, scan["controls"], scan["shift_value"], start))


def _cycle_timing(cycle):
    """A cycle's timing, whatever its data: its period and each pin's event times by kind (drive,
    compare, no compare). Statements without pins keep their own keys."""
    if "pins" not in cycle:
        return ("statement", tuple(sorted(cycle)))
    kinds = {"D": "drive", "U": "drive", "N": "drive", "Z": "drive", "P": "drive",
             "L": "compare", "H": "compare", "T": "compare", "X": "none"}
    return (str(cycle.get("period")), tuple(sorted(
        (pin["name"], kinds.get(event["event"], event["event"]), str(event["time"]))
        for pin in cycle["pins"] for event in pin["events"])))


def _parallel_capture_control(job):
    """One corner of the parallel scan-load timed capture replay: (row, grader report or None)."""
    import production_test_fault_grade as grader

    (index, corner, sdf_path, mtm, simulated, models, native_path, work, logic, scan, project, nl, top, pads) = job
    row = {"name": "Icarus.ParallelCaptureReplay", "corner": corner, "ran": False, "exit_code": None,
           "status": "NOT_MEASURED"}
    if mtm is None:
        return {**row, "detail": f"Native SDF delay selection is unknown for corner {corner!r}."}, None
    report = grader.grade(simulated, top, models, native_path, work, jobs=1, logic=logic, model="stuck_at",
                          sdf={"path": sdf_path, "mtm": mtm, "corner": corner, "project": project, "netlist": nl},
                          project=pads, parallel_scan=scan, parallel_control_only=True)
    control = report.get("parallel_control") or {}
    accepted = report.get("status") == "PASS"
    violations = len(control.get("timing_violation_lines") or ())
    errors = control.get("sdf_errors", 0) + control.get("fatal", 0)
    # A refused control requests whole replay. Keep its observed errors in the fallback rows.
    if not accepted and not (violations or errors):
        return {**row, "ran": bool(control), "detail": report.get("detail")}, {"status": report.get("status")}
    mismatches = 0 if accepted else (report.get("fault_simulation") or {}).get("control_errors")
    status = ("FAIL" if violations or errors else
              "PASS" if control.get("checks") and control.get("sdf_nonzero_delays") else "NOT_MEASURED")
    return {**row, "ran": True, "exit_code": 0 if accepted else None,
            "status": status, "mtm": mtm, "patterns": control.get("patterns"),
            "checks": control.get("checks"), "mismatches": mismatches, "timing_violations": violations,
            "timing_violation_lines": (control.get("timing_violation_lines") or [])[:200],
            "sdf_delays_applied": control.get("sdf_delays_applied"), "sdf_errors": control.get("sdf_errors", 0),
            "fatal": control.get("fatal", 0), "log": control.get("log"),
            "skipped_conditioned_timing_checks": control.get("skipped_conditioned_timing_checks"),
            "detail": f"{control.get('patterns')} patterns, {control.get('checks')} compares at the scan cells, "
                      f"{violations} timing violation(s), {control.get('sdf_errors', 0)} SDF error(s)."}, \
        {"status": report.get("status")}


def _scan_mode_power(project, directory, timed_steps, *, state, config, metrics):
    """Shift and capture power and the worst test-mode droop, from the replay's own switching."""
    traces = [row["activity"] for row in timed_steps
              if (row.get("activity") or {}).get("status") == "PASS" and row["activity"].get("scope_verified")]
    if not traces:
        return " Scan-shift and capture power: NOT_MEASURED (no replay switching trace at the default corner)."
    from scan_mode_power import scan_mode_ir
    found = scan_mode_ir(project, directory / "scan_mode_power", state=state, config=config, activity=traces[0])
    if found["status"] != "MEASURED":
        return " Scan-shift and capture power: NOT_MEASURED (" + found["detail"] + ")."
    for mode, row in found["power"].items():
        metrics[f"scan_{mode}_power_average_w"] = row["average_w"]
        metrics[f"scan_{mode}_power_peak_window_w"] = row["peak_window_w"]
    metrics["scan_test_dynamic_ir_worst_v"] = found["worst_drop_v"]
    metrics["scan_test_dynamic_ir_worst_pct"] = found["worst_drop_v"] / found["supply_v"] * 100
    return (f" Test mode at {found['corner']}: "
            + ", ".join(f"{mode} power {row['average_w'] * 1e3:.3g} mW average, {row['peak_window_w'] * 1e3:.3g} mW "
                        f"peak window" for mode, row in found["power"].items())
            + f"; worst dynamic IR {found['worst_drop_v'] * 1e3:.3g} mV on {found['worst_net']}"
            + (f" during {found['worst_mode']}" if found.get("worst_mode") else "") + ".")


def _pad_binding_project(netlist, config):
    """The design directory, for a chip whose top has inout pins: the grading bench then drives
    the receiver pads the declared DUT binding names as inputs. None otherwise (no binding read)."""
    import production_test_fault_grade as grader
    try:
        ports, _ = grader.top_ports(Path(netlist).read_text(), config["DESIGN_NAME"])
    except (OSError, ValueError):
        return None
    if any(port["direction"] == "inout" for port in ports) and config.get("DESIGN_DIR"):
        return Path(config["DESIGN_DIR"])
    return None


_FUNCTIONAL_PATTERNS_MISSING = ("The functional production pattern set was not fault-graded natively; "
                                "see the Icarus.ProductionTestFaultGrade step.")


def _functional_production(project):
    from signoff_inputs import resolve
    return resolve(project, "ic", only=("dft_intent",))["inputs"]["dft_intent"].get("value") == "no_dft"


def _functional_pattern_replay(project, directory, *, state, config):
    """Without scan the production test set is the delivered functional suite; its
    good-machine errors are the native Icarus gate-level replay counts at the chip pins
    on the final netlist at every native SDF corner (the same GLS bench binding and SDC timing).
    The same replay at the default corner is traced at the chip pins; that waveform, as a
    tester program, is fault-graded on the final netlist like the scan route's STIL."""
    import production_test_fault_grade as grader
    import sdf_gate_sim as native
    from flow_native_adapters import Commands
    from flow_native_verification import gls

    sdfs = state.get("sdf") if isinstance(state.get("sdf"), dict) else {"default": state.get("sdf")}
    traced = config.get("DEFAULT_CORNER") if config.get("DEFAULT_CORNER") in sdfs else next(iter(sdfs), None)
    result = gls(project, directory, {"simulator": "icarus", "metric": "final_pattern_good_machine_errors",
                                    "corners": "all", "trace_ports": traced},
                 Commands(directory), state=state, config=config)
    result["metrics"] = {key: value for key, value in result["metrics"].items()
                         if key in ("final_pattern_good_machine_errors", "sdf_delays_applied", "sdf_annotation_errors")}
    step = {"name": "Icarus.ProductionTestFaultGrade", "ran": False, "exit_code": None, "status": "NOT_MEASURED"}
    rows = [row for row in result.get("native_steps", []) if row.get("corner") == traced]
    traces = [row.get("port_trace") for row in rows]
    work = directory / "functional_production_grade"
    replay_errors = result["metrics"].get("final_pattern_good_machine_errors")
    if replay_errors != 0 or not rows or not all(traces):
        if replay_errors is None:
            reason = "the all-corner good-machine replay is unmeasured"
        elif replay_errors:
            reason = f"the all-corner good-machine replay reported {replay_errors} errors"
        else:
            reason = f"corner {traced} is missing a chip-pin trace for at least one bench"
        step["detail"] = f"Functional pattern set not graded: {reason}."
        graded, steps, detail = {}, [step], step["detail"]
    else:
        try:
            netlist_text = Path(str(state["nl"])).read_text()
            ports, _ = grader.top_ports(netlist_text, config["DESIGN_NAME"])
            if any(port["direction"] == "inout" for port in ports):
                ports = grader.logical_ports(ports, native.declared_dut_binding(
                    Path(project), None, netlist_text).get("input_ports") or {})
            if not traces[0].get("sdc"):
                raise ValueError("the replay has no declared SDC tester timing")
            sdc = Path(traces[0]["sdc"])
            clocks = native.declared_sdc_clocks(sdc, [Path(traces[0]["sdf"]).read_text()])["clocks_s"]
            program, facts = grader.functional_program(traces, ports, sdc.read_text(), clocks)
            work.mkdir(parents=True, exist_ok=True)
            expanded = work / "functional_program_expanded.json"
            expanded.write_text(json.dumps(program) + "\n")
            (work / "functional_program.json").write_text(json.dumps(facts, indent=1) + "\n")
        except (OSError, ValueError, KeyError) as exc:
            step["detail"] = f"Functional pattern set not converted to a tester program: {exc}"
            graded, steps, detail = {}, [step], step["detail"]
        else:
            parametric_detail, parametric_steps, parametric_file = _functional_pad_parametric(
                work, traces, ports, sdc, clocks, state=state, config=config)
            graded, steps, detail = _grade_production_set(expanded, work, state=state, config=config,
                                                          chain=[], fresh=True, parametric_file=parametric_file,
                                                          clock=facts["clock"])
            steps, detail = [*parametric_steps, *steps], parametric_detail + " " + detail
            detail = (f"Functional tester program: {len(traces)} benches at corner {traced}, "
                      f"{facts['strobes']} output strobes at the SDC deadline after each {facts['clock']} rise "
                      f"({facts['masked_strobes']} not compared: output X/Z or changing at the strobe). " + detail)
    result["metrics"].update(graded)
    result["native_steps"] = [*result.get("native_steps", []), *steps]
    result["reports"] = [*result.get("reports", []), *map(str, work.rglob("*.json"))] if work.is_dir() else result.get("reports", [])
    result["detail"] = ("No scan: the functional suite is the production pattern set. " + result["detail"]
                        + " " + detail)
    return result


def _functional_pad_parametric(work, traces, ports, sdc, clocks, *, state, config):
    """No scan: the scan route's pad parametric plan, written as clocked tester frames
    (`openstil-write --frames`), read back natively, replayed fault-free on the final
    netlist, and graded on the PDK pad cells exactly as the scan route grades it.
    Returns (detail, native steps, detections file or None)."""
    import shutil
    import pad_parametric
    import production_test_fault_grade as grader
    from flow_native_adapters import Commands

    netlist_text = Path(str(state["nl"])).read_text()
    pads = pad_parametric.chip_pads(netlist_text, config)
    if not pads:
        return "No pad cell with PDK parametric data: no pad parametric section.", [], None
    try:
        untested = pad_parametric.untested_pads(netlist_text, config)
    except OSError:
        untested = {}
    folder = work / "pad_parametric_frames"
    folder.mkdir(parents=True, exist_ok=True)
    step = {"name": "OpenSTIL.PadParametricFrames", "ran": False, "exit_code": None, "status": "NOT_MEASURED"}
    try:
        from sdc_constraints import without_reset_window
        data, facts = grader.functional_parametric_frames(traces, ports, without_reset_window(
                                                              sdc.read_text(), config.get("DESIGN_DIR")), clocks,
                                                          pad_parametric.measurement_plan(pads))
    except (OSError, ValueError) as exc:
        step["detail"] = f"Pad parametric frames not written: {exc}"
        return step["detail"], [step], None
    source, stil, expanded = folder / "pad_parametric.data", folder / "pad_parametric.stil", folder / "native_stil_expanded.json"
    source.write_text(data)
    writer, reader = shutil.which("openstil-write"), shutil.which("openstil-read")
    commands = Commands(folder)
    written = commands.run([writer, "--frames", "--input", source, "--output", stil]) if writer else None
    read = (commands.run([reader, "--expand", "--input", stil, "--output", expanded])
            if reader and written is not None and not written.returncode and stil.is_file() else None)
    if read is None or read.returncode or not expanded.is_file():
        step["detail"] = "Pad parametric frames not written or not read back natively (openstil-write --frames / openstil-read --expand); see the command logs."
        return step["detail"], [step], None
    back = pad_parametric.measured_statements(read_expanded(expanded))
    if len(back) != len(set(facts["parametric_statements"])):
        step.update(ran=True, exit_code=1, status="FAIL",
                    detail=f"{len(facts['parametric_statements'])} parametric statements written, {len(back)} read back.")
        return step["detail"], [step], None
    from flow_native_verification import hierarchy_netlist
    import sdf_gate_sim as native
    netlist = Path(str(state["nl"]))
    simulated, _ = hierarchy_netlist(folder, netlist, netlist_text, config)
    declared = [Path(str(path)) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS") for path in config.get(key) or []]
    used = native.netlist_used_cells(simulated.read_text())
    closure = native.verilog_model_closure(declared, used)
    stubs = native.missing_empty_cell_stubs(simulated.read_text(), used,
                                            "\n".join(Path(path).read_text() for path in closure["files"]))
    stub_file = folder / "physical_cells.v"
    stub_file.write_text("\n".join(f"module {name} (); endmodule" for name in stubs) + "\n")
    replay = grader.grade(simulated, config["DESIGN_NAME"], [*closure["files"], stub_file], expanded,
                          folder / "replay", golden_only=True, project=_pad_binding_project(simulated, config))
    free = replay.get("fault_free") or {}
    if replay.get("status") != "PASS" or free.get("mismatches") or not free.get("checks"):
        step.update(ran=True, exit_code=1 if replay.get("status") == "FAIL" else None,
                    status="FAIL" if replay.get("status") == "FAIL" else "NOT_MEASURED",
                    detail="Pad parametric frames did not replay fault-free on the final netlist: "
                           + (replay.get("detail") or json.dumps(free)))
        return step["detail"], [step], None
    detail, grading_step = _grade_pad_faults(folder, pads, expanded, state=state, config=config, untested=untested)
    step.update(ran=True, exit_code=0, status="PASS",
                detail=(f"Pad parametric frames: {facts['frames']} functional frames, "
                        f"{facts['parametric_measurements']} measurements written and {len(back)} read back"
                        + (f"; not produced: {facts['parametric_unproduced']}" if facts["parametric_unproduced"] else "")
                        + f"; fault-free replay {free['checks']} compares, 0 mismatches."))
    detections = folder / "pad_parametric_detections.json"
    return step["detail"] + " " + detail, [step, *([grading_step] if grading_step else [])], (
        detections if detections.is_file() else None)


def _native_pattern_manifest(project, directory, *, state, config):
    import atpg_pattern_replay as producer
    from l_doc_consumer_contract import l_doc_fields
    from librelane.steps import StepException

    l20 = project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"
    fields = l_doc_fields(json.loads(l20.read_text())) if l20.is_file() else {}
    required = set(fields.get("fault_models") or ["stuck_at"])
    plans = [("stuck_at", "coverage.json"), ("transition", "transition_coverage.json"),
             ("path_delay", "path_delay_coverage.json")]
    if "small_delay" in required:
        required.add("path_delay")
    cases, models, missing, details = [], [], [], []
    shipped = None
    for model, report_name in plans:
        if model not in required:
            continue
        try:
            folder = directory / model
            folder.mkdir(parents=True, exist_ok=True)
            if model == "transition":
                producer._context(project, state, config)
                # Physical stitching can move scan_out to a different state bit.
                native_folder = folder / "atpg"
                details.append("Transition patterns generated on the final implementation; early coverage retained.")
                native_folder.mkdir()
                generation = transition(project, native_folder, state=state, config=config,
                                        canonical_report=False, compact_loc="small_delay" in required)
                missing.extend(step for step in generation.get("native_steps", []) if step["status"] != "PASS")
                source = native_folder / "transition_fault_atpg_run.json"
            else:
                source = project / "reports/phase2/dft" / report_name
            report = json.loads(source.read_text())
            if model == "transition":
                details.append(_loc_note(report))
                if "small_delay" in required and report.get("verdict") == "PASS":
                    shipped = _loc_selection(report)
            if model == "stuck_at":
                verdict = ("ERROR" if report.get("atpg_exit") not in (None, 0) else
                           "PASS" if report.get("atpg_exit") == 0 and report.get("coverage_measured") is True
                           else "NOT_MEASURED")
            else:
                verdict = report.get("verdict")
            if verdict != "PASS":
                failed = verdict in {"ERROR", "FAIL"}
                missing.append({"name": model + " native generation", "ran": failed,
                    "exit_code": 1 if failed else None, "status": "FAIL" if failed else "NOT_MEASURED",
                    "detail": "Native ATPG generation verdict " + str(verdict)})
            if model == "stuck_at":
                path = producer.prepare_stuck_at_replay(project, folder, state=state, config=config)
                details.append(_stuck_at_stil_export(project, folder, state=state, config=config))
                serial_detail, serial_steps = _serial_stil(project, folder, state=state, config=config)
                details.append(serial_detail)
                missing.extend(serial_steps)
            else:
                path = producer.prepare_two_pattern_replay(project, folder, state=state, config=config,
                                                          report=report, model_name=model)
                if model == "transition":
                    serial_detail, serial_steps = _serial_stil(project, folder, state=state, config=config,
                                                               model=model, report=report)
                    details.append(serial_detail)
                    missing.extend(serial_steps)
            manifest = json.loads(path.read_text())
            cases.extend(manifest["cases"])
            models.extend(manifest.get("models") or [])
        except (StepException, OSError, ValueError) as exc:
            missing.append({"name": model + " native patterns", "ran": False, "exit_code": None,
                            "status": "NOT_MEASURED", "detail": str(exc)})
    if "small_delay" in required:
        missing.extend(_small_delay_claim(project, shipped))
    for model in sorted(required - {"stuck_at", "transition", "path_delay", "small_delay"}):
        missing.append({"name": str(model) + " native patterns", "ran": False, "exit_code": None,
                        "status": "NOT_MEASURED", "detail": "No native pattern importer for this fault model."})
    path = directory / "pattern_replay.json"
    if cases:
        path.write_text(json.dumps({"compile_flags": "-g2012 -DFUNCTIONAL",
            "models": list(dict.fromkeys(models)), "cases": cases}, indent=2) + "\n")
    return path, missing, " ".join(details)


def _production_test_grading(project, directory, *, state, config):
    """Fault-grade the serial stuck-at STIL (chain test and capture patterns
    together) at the chip pins, and classify what it leaves undetected; the
    serial transition STIL likewise on the transition faults of the same pins.

    Set VIBEIC_SECOND_FAULT_SIMULATOR=xezim to request the additional, costly
    comparison. It is an observation and never changes the first verdict.
    """
    import production_test_fault_grade as grader

    def serial(model):
        return [path for path in sorted(directory.rglob("native_stil_expanded.json"))
                if json.loads((path.parent / "stil_roundtrip.json").read_text()).get("model") == model
                and json.loads((path.parent / "stil_roundtrip.json").read_text()).get("form") == "serial_scan_protocol"]

    # Nothing to grade; a declared target then reads as NOT_MEASURED through its missing metric.
    metrics, steps, detail = {}, [], ""
    if not Path(str(state.get("nl") or "")).is_file():
        return metrics, steps, detail
    sets = {model: serial(model) for model in ("stuck_at", "transition")}
    parallel_scan = None
    if any(len(expanded) == 1 for expanded in sets.values()):
        # As Step 73: faults are graded with the scan state set directly where the grader finds
        # that applies (it checks the design and the parallel fault-free run); otherwise, and when
        # the scan-enable shift level is not known, on the serial program as before.
        try:
            parallel_scan = _parallel_scan_controls(project, state, config)
        except _CaptureLevelUndeclared:
            pass
    for model, expanded in sets.items():
        if len(expanded) != 1:
            continue
        chain = [cell for item in read_expanded(expanded[0]).get("scan_chains", [])
                 for cell in item.get("cells", [])]
        graded = _grade_production_set(expanded[0], expanded[0].parent.parent / "production_test_grade", state=state,
                                       config=config, chain=chain, model=model, parallel_scan=parallel_scan,
                                       serial_prefix=True, parametric_file=expanded[0].parent.parent / grader.PAD_PARAMETRIC_FILE,
                                       coverage_target=_declared_coverage_target(project, model))
        metrics.update(graded[0])
        # The grade's fault-free control is the zero-delay serial replay of the whole program at the pins.
        record = expanded[0].parent.parent / "production_test_grade" / "production_test_grade.json"
        fault_free = (json.loads(record.read_text()).get("fault_free") or {}) if record.is_file() else {}
        if type(fault_free.get("mismatches")) is int and (fault_free.get("checks") or fault_free["mismatches"]):
            metrics[f"production_test_{'' if model == 'stuck_at' else model + '_'}fault_free_mismatches"] = \
                fault_free["mismatches"]
        steps += graded[1]
        detail = (detail + " " + graded[2]).strip()
    return metrics, steps, detail


def _grade_production_set(expanded, work, *, state, config, chain, fresh=False, parametric_file=None,
                          model="stuck_at", delay_ps=None, sdf=None, clock=None, parallel_scan=None,
                          shard_spans=None, fault_shards=None, sta_screen=False, serial_prefix=False,
                          sdd_serial_supplement=False, coverage_target=None):
    """Fault-grade one production pattern set (`openstil-read --expand` form) at the chip pins on
    the final netlist, then classify what it leaves undetected by the netlist rule.

    `serial_prefix`: when the grader took the parallel scan load, re-grade what it left without a
    hard detection on the serial opening and run the remaining shift faults on the full program."""
    import production_test_fault_grade as grader
    import sdf_gate_sim as native
    from flow_native_adapters import container_cpus
    from flow_native_verification import hierarchy_netlist

    started = time.monotonic()
    step = {"name": "Icarus.ProductionTestFaultGrade" + (" (transition)" if model == "transition" else ""),
            "ran": False, "exit_code": None, "status": "NOT_MEASURED"}
    netlist = Path(str(state.get("nl") or ""))
    jobs = container_cpus(thread_budget=False)  # one single-threaded vvp per span, the job's own grant
    try:
        libraries = _atpg_libraries(config, str(netlist))
    except _LibrarySelectionError as exc:
        step["detail"] = str(exc)
        return {}, [step], step["detail"]
    work.mkdir(parents=True, exist_ok=True)
    simulated, _ = hierarchy_netlist(work, netlist, netlist.read_text(), config)
    declared = [Path(str(path)) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS")
                for path in config.get(key) or []]
    used = native.netlist_used_cells(simulated.read_text())
    closure = native.verilog_model_closure(declared, used)
    stubs = native.missing_empty_cell_stubs(simulated.read_text(), used,
                                            "\n".join(Path(path).read_text() for path in closure["files"]))
    stub_file = work / "physical_cells.v"
    stub_file.write_text("\n".join(f"module {name} (); endmodule" for name in stubs) + "\n")
    logic = grader.liberty_logic(libraries)
    screen = {}
    if sta_screen and parallel_scan and sdf:
        from flow_dft_steps import scan_intent

        _, reset = scan_intent(sdf["project"])
        screen = {"sta_screen": {"libraries": libraries, "reset": reset["signal"]}}
    if fault_shards is None:
        report = grader.grade(simulated, config["DESIGN_NAME"], [*closure["files"], stub_file], expanded, work,
                              jobs=jobs, logic=logic, fresh=fresh, model=model, delay_ps=delay_ps, sdf=sdf,
                              project=_pad_binding_project(simulated, config), parallel_scan=parallel_scan,
                              **({"prepare_shards": shard_spans} if shard_spans is not None else {}), **screen)
    else:
        report = grader.merge_fault_shards(work, fault_shards)
    if (serial_prefix and report.get("status") == "PASS"
            and (report.get("fault_simulation") or {}).get("mode") == "parallel_scan_load"):
        report = grader.serial_prefix_regrade(
            report, simulated, config["DESIGN_NAME"], [*closure["files"], stub_file], expanded,
            work / "serial_prefix", parallel_scan, whole_directory=work / "serial_whole",
            jobs=jobs, logic=logic, model=model,
            delay_ps=delay_ps if delay_ps is not None else report.get("gross_delay_ps"), sdf=sdf,
            project=_pad_binding_project(simulated, config),
            **({"whole_decided": _whole_replay_decided(coverage_target, report["faults"], simulated.read_text(),
                                                       config["DESIGN_NAME"], logic, chain)}
               if model == "transition" and _coverage_number(coverage_target) else {}))
    if report.get("status") != "PASS":
        failed = report.get("status") == "FAIL"
        step.update(ran=True, exit_code=1 if failed else None, status="FAIL" if failed else "NOT_MEASURED",
                    detail=f"Production {model} test grading did not complete: "
                           + (report.get("detail") or "no reason recorded."))
        (work / "production_test_grade.json").write_text(json.dumps(report, indent=1) + "\n")
        prefix = "production_test_" + ("" if model == "stuck_at" else model + "_")
        return {prefix + "grading_failed": 1}, [step], step["detail"]
    if model == "transition":
        netlist_text = simulated.read_text()
        metrics, steps, detail = _transition_coverage(
            report, netlist_text, work, step, top=config["DESIGN_NAME"], logic=logic, chain=chain)
        if sdd_serial_supplement and "production_test_transition_coverage_lower" in metrics:
            from librelane.steps import StepException

            from flow_dft_steps import scan_intent
            from sdd_serial_supplement import serial_supplement

            def grade_serial(ids):
                serial_work = work / "serial_supplement"
                replay = grader.grade(
                    simulated, config["DESIGN_NAME"], [*closure["files"], stub_file], expanded,
                    serial_work, jobs=jobs, logic=logic, fresh=fresh, model=model, delay_ps=delay_ps,
                    sdf=sdf, project=_pad_binding_project(simulated, config), fault_subset=ids)
                (serial_work / "production_test_grade.json").write_text(json.dumps(replay, indent=1) + "\n")
                return replay

            try:
                top = config["DESIGN_NAME"]
                if (report.get("fault_simulation") or {}).get("mode") == "parallel_scan_load":
                    _, sites = grader.fault_sites(netlist_text, top)
                    controls, reset = scan_intent(sdf["project"])
                    scan_chains = read_expanded(expanded)["scan_chains"]
                    site_classes = grader.transition_fault_classes(
                        netlist_text, top, logic, scan_chains,
                        control_ports=(controls["scan_enable"], reset["signal"]))
                else:
                    sites, site_classes = (), {}
                supplement = serial_supplement(report, sites, site_classes, serial_grade=grade_serial)
            except (OSError, ValueError, KeyError, MemoryError, StepException, subprocess.SubprocessError) as exc:
                supplement = {"status": "NOT_MEASURED", "detail": str(exc)}
            metrics["production_test_transition_serial_supplement"] = supplement
        return metrics, steps, detail
    if not chain and report["classes"]["possibly_detected"]:
        # No scan state: a fault that holds every clock of a strobed pin's cone is a certain mismatch.
        upgraded = grader.clock_blocked_detections(simulated.read_text(), config["DESIGN_NAME"],
                                                   report["classes"]["possibly_detected"], logic,
                                                   read_expanded(expanded))
        report["clock_blocked_detections"] = upgraded
        report["classes"]["possibly_detected"] = [f for f in report["classes"]["possibly_detected"] if f not in upgraded]
        report["classes"]["detected"] += sorted(upgraded)
        report["detected"], report["possibly_detected"] = (len(report["classes"]["detected"]),
                                                           len(report["classes"]["possibly_detected"]))
        report["fault_coverage_pct"] = 100.0 * report["detected"] / report["faults"]
        # A flip-flop whose clock the fault holds keeps its power-up value: grade every such value.
        frozen = grader.held_clock_flops(simulated.read_text(), config["DESIGN_NAME"],
                                         report["classes"]["possibly_detected"], logic)
        # A fault on a set/reset pin can keep its flip-flop out of reset: its power-up value, until the
        # first clock edge captures from it, is enumerated the same way.
        held = {fault: flops for fault, flops in grader.reset_held_flops(
            simulated.read_text(), config["DESIGN_NAME"], report["classes"]["possibly_detected"], logic).items()
            if fault not in frozen}
        frozen = {**frozen, **held}
        upgraded, refused = grader.power_up_state_detections(
            simulated, config["DESIGN_NAME"], [*closure["files"], stub_file], expanded, work / "power_up", frozen,
            report, logic=logic, jobs=jobs)
        report["power_up_state_detections"], report["power_up_state_not_upgraded"] = upgraded, refused
        report["power_up_reset_held_upgraded"] = sorted(fault for fault in upgraded if fault in held)
        report["power_up_state_over_search_size"] = sorted(
            fault for fault, flops in frozen.items() if len(flops) > grader.POWER_UP_FLOPS_ENUMERATED)
        report["classes"]["possibly_detected"] = [f for f in report["classes"]["possibly_detected"] if f not in upgraded]
        report["classes"]["detected"] += sorted(upgraded)
        report["detected"], report["possibly_detected"] = (len(report["classes"]["detected"]),
                                                           len(report["classes"]["possibly_detected"]))
        report["fault_coverage_pct"] = 100.0 * report["detected"] / report["faults"]
    left = report["classes"]["undetected"] + report["classes"]["possibly_detected"]
    everything = [fault for name in ("detected", "possibly_detected", "undetected") for fault in report["classes"][name]]
    every_class = grader.structural_classes(simulated.read_text(), config["DESIGN_NAME"], everything, logic, chain)
    if chain and model == "stuck_at":
        # Scan: a fault the netlist rule leaves unclassified, detected ones included (the control below),
        # is asked of a SAT miter with every input and cell state free. Only UNSAT excludes it.
        every_class.update(_proven_redundant(report, simulated, config, libraries, every_class, work))
    report["structural_cross_table"] = grader.cross_table(every_class, report["classes"])
    covered, ignored, parametric_contradictions = grader.pad_parametric_detections(
        parametric_file or work / grader.PAD_PARAMETRIC_FILE, report["classes"]["detected"], every_class)
    contradictions = [fault for fault in report["classes"]["detected"]
                      if every_class[fault] in ("tied", "unobservable", "redundant")] + parametric_contradictions
    if contradictions:
        # Built-in control: the netlist rule and a detection disagree; neither number can be trusted.
        report["contradictions"] = contradictions
        (work / "production_test_grade.json").write_text(json.dumps(report, indent=1) + "\n")
        step.update(ran=True, exit_code=None, status="NOT_MEASURED",
                    detail=f"{len(contradictions)} faults are detected (by the scan set or a pad parametric test) "
                           f"but classified undetectable in the design: {', '.join(contradictions[:10])}.")
        return {"production_test_contradictions": len(contradictions)}, [step], step["detail"]
    classes = {fault: every_class[fault] for fault in left}
    proof = None
    if clock and not chain and model == "stuck_at":
        # No scan: what the patterns leave unclassified is asked of a sequential model checker.
        # Only a completed proof excludes a fault; undecided stays unclassified.
        import sequential_untestable_proof as prover
        todo = [fault for fault, verdict in classes.items() if verdict is None and fault not in covered]
        try:
            proof = prover.run(simulated, config["DESIGN_NAME"], list(libraries), expanded, clock, todo,
                               prover.controls(report), work / "untestable_proof", jobs=jobs, logic=logic)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            proof = {"status": "NOT_MEASURED", "untestable": [], "undecided": todo,
                     "detail": f"the proof could not run: {type(exc).__name__}: {exc}"}
        report["sequential_untestable_proof"] = {key: proof.get(key) for key in (
            "status", "engine", "detail", "held_first_cycle", "controls", "untestable", "undecided", "testable")}
        if proof["status"] == "PASS":
            for fault in proof["untestable"]:
                classes[fault] = "sequentially_untestable"
    design = sum(1 for verdict in classes.values()
                 if verdict in ("tied", "unobservable", "redundant", "sequentially_untestable"))
    parametric = [fault for fault, verdict in classes.items() if verdict == "needs_pad_parametric_test"]
    not_proven = sum(1 for fault, verdict in classes.items() if verdict is None and fault not in covered)
    lower, upper = grader.coverage_bounds(report["faults"], report["detected"] + len(covered), design, not_proven)
    if "not_graded_faults" in report:
        upper = _shift_upper(report, classes, covered, design, not_proven)
    report["structural_classes"] = classes
    report["pad_parametric"] = {"covered": covered, "ignored_already_detected_by_scan": ignored}
    (work / "production_test_grade.json").write_text(json.dumps(report, indent=1) + "\n")
    first_seconds = time.monotonic() - started
    if os.environ.get("VIBEIC_SECOND_FAULT_SIMULATOR") == "xezim":
        try:
            report["second_simulator"] = grader.second_simulator(report, [*closure["files"], stub_file], work,
                                                               jobs=jobs)
        except Exception as exc:
            report["second_simulator"] = {"tool": "Xezim", "status": "NOT_MEASURED", "observation_only": True,
                                          "qualified": False, "detail": f"Second engine failed: {type(exc).__name__}: {exc}"}
        total_seconds = time.monotonic() - started
        report["runtime_seconds"] = {"first_grading": first_seconds, "with_second_comparison": total_seconds,
                                     "added_comparison": total_seconds - first_seconds}
    else:
        report["second_simulator"] = {"tool": "Xezim", "status": "NOT_MEASURED", "observation_only": True,
                                      "qualified": False, "detail": "Second comparison not requested; opt in with "
                                      "VIBEIC_SECOND_FAULT_SIMULATOR=xezim."}
    (work / "production_test_grade.json").write_text(json.dumps(report, indent=1) + "\n")
    metrics = {"production_test_faults": report["faults"], "production_test_detected": report["detected"],
               **({"production_test_clock_blocked_detected": len(report["clock_blocked_detections"])}
                  if "clock_blocked_detections" in report else {}),
               **({"production_test_power_up_state_detected": len(report["power_up_state_detections"])}
                  if "power_up_state_detections" in report else {}),
               "production_test_possibly_detected": report["possibly_detected"],
               "production_test_fault_coverage": report["fault_coverage_pct"],
               "production_test_undetectable_in_design": design,
               **({"production_test_proven_redundant": sum(1 for verdict in classes.values() if verdict == "redundant")}
                  if "redundancy_proof" in report else {}),
               "production_test_not_classified": not_proven,
               **({"production_test_proven_untestable": len(proof.get("untestable") or ()),
                   "production_test_proof_undecided": len(proof.get("undecided") or ())}
                  if proof and proof.get("status") == "PASS" else {}),
               "production_test_needs_pad_parametric_test": len(parametric),
               "production_test_pad_parametric_covered": len(covered),
               "production_test_pad_parametric_remaining": len(set(parametric) - set(covered)),
               "production_test_pad_parametric_ignored": len(ignored),
               "production_test_coverage_lower": lower, "production_test_coverage_upper": upper}
    step.update(ran=True, exit_code=0, status="PASS")
    pins = sorted({fault.rsplit(" sa", 1)[0].rsplit(".", 1)[-1] for fault in parametric})
    detail = (f"Production test set graded at the chip pins: {report['detected']} of {report['faults']} stuck-at "
              f"faults detected ({report['possibly_detected']} possibly"
              + (f"; {len(report['clock_blocked_detections'])} of the detected by a constant response under a held "
                 "clock against strobes expecting both 0 and 1" if report.get("clock_blocked_detections") else "")
              + (f"; {len(report['power_up_state_detections'])} of the detected under every power-up value of the "
                 "flip-flops their held clock freezes" + (
                     f" ({len(report['power_up_reset_held_upgraded'])} of them flip-flops the fault keeps out of "
                     "reset until their first clock edge)" if report.get("power_up_reset_held_upgraded") else "")
                 if report.get("power_up_state_detections") else "")
              + (f"; {len(report['power_up_state_over_search_size'])} of the possibly detected freeze more than "
                 f"{grader.POWER_UP_FLOPS_ENUMERATED} flip-flop outputs, so their power-up values were not enumerated"
                 if report.get("power_up_state_over_search_size") else "")
              + f"); undetectable in the design {design}; "
              f"needs a pad parametric test {len(parametric)} (pins {', '.join(pins) or 'none'}), "
              f"pad parametric vectors detect {len(covered)} faults the scan set does not "
              f"({len(ignored)} reported detections already detected by the scan set); "
              f"not classified {not_proven}; test coverage {lower} to {upper} %."
              + _redundancy_detail(report.get("redundancy_proof"), classes)
              + (f" Of the undetectable in the design, {len(proof['untestable'])} are proven untestable by a "
                 f"sequential proof ({proof['engine']}: fault-free and faulty netlist from the test set's first "
                 f"reset {proof['held_first_cycle']}, inputs free, every observed output compared; "
                 f"{len(proof['controls'])} detected control faults came back testable); "
                 f"{len(proof['undecided'])} undecided stay not classified."
                 if proof and proof.get("status") == "PASS" else
                 f" Sequential untestability proof not used: {proof.get('detail')}" if proof else "")
              + (f" The simulator died by a signal {len(report['vvp_crashes'])} time(s) and the span was re-run: "
                 + "; ".join(f"faults {item['faults'][0]}-{item['faults'][1]} exit {item['exit']}"
                             for item in report["vvp_crashes"]) + "." if report.get("vvp_crashes") else ""))
    simulation = report.get("fault_simulation") or {}
    if simulation:
        metrics["production_test_fault_simulation"] = simulation.get("mode")
        detail += (" Faults graded with the scan state set directly, pattern by pattern, at the serial program's "
                   "own capture cycles; the serial program's fault-free replay proves the tester file. It does not "
                   "see detections the serial program makes only while shifting."
                   if simulation.get("mode") == "parallel_scan_load"
                   else f" Faults graded on the serial program ({simulation.get('why')}).")
        detail += _serial_prefix_note(report, "production_test_", metrics)
    second = report["second_simulator"]
    detail += f" Second simulator comparison: {second['status']}. {second['detail']}"
    if "runtime_seconds" in report:
        runtime = report["runtime_seconds"]
        detail += (f" First grading -> grading with comparison: {runtime['first_grading']:.2f} s -> "
                   f"{runtime['with_second_comparison']:.2f} s "
                   f"(added {runtime['added_comparison']:.2f} s).")
    return metrics, [step], detail


def _transition_verdicts(classes, netlist_text, top, logic, chain):
    """Per transition fault: tied or unobservable in the design by the stuck-at rule, else None."""
    import production_test_fault_grade as grader

    every = [fault for name in ("detected", "possibly_detected", "undetected", "not_modeled") for fault in classes[name]]
    sites = sorted({fault.rsplit(" ", 1)[0] for fault in every})
    stuck = grader.structural_classes(netlist_text, top, [f"{site} sa{value}" for site in sites for value in (0, 1)],
                                      logic, chain)

    def verdict(fault):
        found = {stuck[fault.rsplit(" ", 1)[0] + suffix] for suffix in (" sa0", " sa1")}
        return "tied" if "tied" in found else "unobservable" if "unobservable" in found else None
    return verdict


def _declared_coverage_target(project, model):
    """The design documents' production coverage target of one fault model, else None."""
    from signoff_inputs import resolve

    try:
        record = resolve(project, "ic", only=("fault_coverage_targets",))["inputs"]["fault_coverage_targets"]
        target = record["value"].get(model)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return target if model not in record.get("pending_models", {}) and _coverage_number(target) else None


def _whole_replay_decided(target, total, netlist_text, top, logic, chain):
    """Which shift faults need no whole-program replay: those whose outcome cannot change the
    declared-target verdict. A replay only adds detections, so a lower bound already at the target
    stays there, and an upper bound below it with every such fault detected stays below. Only
    unclassified faults are skipped; a replayed fault the netlist rule calls undetectable still
    shows a contradiction exactly as a full replay would."""
    import production_test_fault_grade as grader
    from flow_engine import decimal_number

    def decide(classes, not_graded):
        verdict = _transition_verdicts(classes, netlist_text, top, logic, chain)
        left = [fault for name in ("possibly_detected", "undetected", "not_modeled") for fault in classes.get(name, [])]
        design = sum(1 for fault in left if verdict(fault))
        not_proven = len(left) - design
        detected = len(classes["detected"])
        open_faults = [fault for fault in not_graded if verdict(fault) is None]
        lower = grader.coverage_bounds(total, detected, design, not_proven)[0]
        best = grader.coverage_bounds(total, detected + len(open_faults), design, not_proven - len(open_faults))[1]
        if not open_faults or any(bound is None for bound in (lower, best)):
            return [], None
        if decimal_number(lower) >= decimal_number(target):
            return open_faults, f"the lower bound {lower} % already meets the declared {target} % target"
        if decimal_number(best) < decimal_number(target):
            return open_faults, (f"with all {len(open_faults)} of them detected the upper bound {best} % is still "
                                 f"below the declared {target} % target")
        return [], None
    return decide


def _transition_coverage(report, netlist_text, work, step, *, top, logic, chain):
    """Transition coverage bounds of a graded production set. A site's transition
    faults are undetectable in the design when one of its stuck-at faults is
    tied (the net never changes) or both are unobservable, by the stuck-at rule."""
    import production_test_fault_grade as grader

    classes = report["classes"]
    verdict = _transition_verdicts(classes, netlist_text, top, logic, chain)
    contradictions = [fault for fault in classes["detected"] if verdict(fault)]
    if contradictions:
        report["contradictions"] = contradictions
        (work / "production_test_grade.json").write_text(json.dumps(report, indent=1) + "\n")
        step.update(ran=True, exit_code=None, status="NOT_MEASURED",
                    detail=f"{len(contradictions)} transition faults are detected but classified undetectable in "
                           f"the design: {', '.join(contradictions[:10])}.")
        return {"production_test_transition_contradictions": len(contradictions)}, [step], step["detail"]
    left = {fault: verdict(fault) for name in ("possibly_detected", "undetected", "not_modeled")
            for fault in classes[name]}
    design = sum(1 for value in left.values() if value)
    not_proven = sum(1 for value in left.values() if value is None)
    lower, upper = grader.coverage_bounds(report["faults"], report["detected"], design, not_proven)
    if "not_graded_faults" in report:
        upper = _shift_upper(report, left, (), design, not_proven)
    report["structural_classes"] = left
    (work / "production_test_grade.json").write_text(json.dumps(report, indent=1) + "\n")
    step.update(ran=True, exit_code=0, status="PASS")
    gross = "gross_delay_ps" in report
    delay_ns = report["gross_delay_ps" if gross else "small_delay_ps"] / 1000
    metrics = {"production_test_transition_faults": report["faults"],
               "production_test_transition_detected": report["detected"],
               "production_test_transition_possibly_detected": report["possibly_detected"],
               "production_test_transition_not_modeled": len(classes["not_modeled"]),
               "production_test_transition_fault_coverage": report["fault_coverage_pct"],
               "production_test_transition_undetectable_in_design": design,
               "production_test_transition_not_classified": not_proven,
               "production_test_transition_" + ("gross" if gross else "small") + "_delay_ns": delay_ns,
               "production_test_transition_coverage_lower": lower,
               "production_test_transition_coverage_upper": upper}
    detail = (f"Production transition set graded at the chip pins: {report['detected']} of {report['faults']} "
              f"slow-to-rise/slow-to-fall faults ({'gross' if gross else 'small'} delay {delay_ns} ns"
              + (f", SDF {report['sdf']['mtm']} delays" if report.get("sdf") else "") + ") detected "
              f"({report['possibly_detected']} possibly); undetectable in the design {design}; "
              f"sites without a delay element {len(report['not_modeled_sites'])} (their faults not credited); "
              f"not classified {not_proven}; test coverage {lower} to {upper} %.")
    simulation = report.get("fault_simulation") or {}
    if simulation:
        metrics["production_test_transition_fault_simulation"] = simulation.get("mode")
        detail += (" Faults graded with the scan state set directly, pattern by pattern, launch/capture at the "
                   f"serial program's own capture cycles ({simulation.get('launch_capture_ps')} ps); the serial "
                   "program's fault-free replay proves the tester file. "
                   + ("It does not see detections the serial program makes only while shifting."
                      if "serial_prefix_regrade" in report else
                      "Detections the serial program makes only while shifting are not credited: the coverage is a "
                      "lower bound of the serial program's.")
                   if simulation.get("mode") == "parallel_scan_load"
                   else f" Faults graded on the serial program ({simulation.get('why')}).")
        detail += _serial_prefix_note(report, "production_test_transition_", metrics)
    return metrics, [step], detail


def _serial_prefix_note(report, prefix, metrics):
    """The serial-prefix re-grade of a parallel scan-load grade: its metrics and row text."""
    record = report.get("serial_prefix_regrade")
    if record is None:
        return ""
    left = report["not_graded_on_serial_program"]
    metrics[prefix + "serial_prefix_detected"] = record["detected"]
    metrics[prefix + "not_graded_on_serial_program"] = left
    metrics[prefix + "serial_prefix_regraded"] = record.get("regraded", record["faults"])
    if not record["faults"]:
        return ""
    part = ("the whole serial program, which has one capture" if record.get("whole_program") else
            "the opening part of the serial program (chain test, first load, capture and unload)")
    regraded = record.get("regraded", record["faults"])
    text = (f" Of the {record['faults']} faults the parallel grade left without a hard detection, {regraded}"
            + (" (those inside the shift cone; the others can only be caught at a capture, which the parallel grade "
               "replays for every pattern)" if regraded != record["faults"] else "")
            + f" were re-graded on {part}, {record.get('cycles')} cycles, each to its first hard mismatch: "
              f"{record['detected']} detected "
            "and added" + (f" (re-grade {record['status']}: {record.get('detail')})" if record.get("status") != "PASS"
                           else "") + ".")
    if full := report.get("serial_whole_regrade"):
        if full["faults"]:
            text += (f" The original serial program detected {full['detected']} more of the {full['faults']} "
                     "remaining shift faults.")
        if full.get("skipped"):
            metrics[prefix + "serial_whole_skipped"] = full["skipped"]
            text += (f" {full['skipped']} unclassified shift faults were not replayed on the original serial program "
                     f"because the declared target is already decided: {full['skipped_why']}. They stay unresolved: "
                     "the lower bound counts them undetected, the upper bound detected.")
    elif left:
        text += (f" {left} undetected faults can change what the program loads or observes while shifting "
                 f"({record.get('not_graded_why')}) and were not graded on the whole serial program: the lower bound "
                 "counts them undetected, the upper bound detected.")
    elif record["faults"]:
        text += f" Every fault left is graded on the whole serial program: {record.get('not_graded_why')}."
    return text


def _proven_redundant(report, simulated, config, libraries, every_class, work):
    """{fault: "redundant"} for the structurally unclassified faults a complete SAT proof shows no test
    exists for (stuck_at_topup.redundancy_proof); the proof record goes into the report."""
    import production_test_fault_grade as grader
    import stuck_at_topup

    todo = [fault for fault, verdict in every_class.items() if verdict is None]
    text = simulated.read_text()
    try:
        input_ports = None
        project = _pad_binding_project(simulated, config)
        if project is not None:
            from sdf_gate_sim import declared_dut_binding
            input_ports = declared_dut_binding(project, None, text).get("input_ports") or {}
        proof = stuck_at_topup.redundancy_proof(text, config["DESIGN_NAME"], libraries, todo, work=work,
                                                input_ports=input_ports)
    except Exception as exc:   # an unfinished proof excludes nothing
        proof = {"status": "NOT_MEASURED", "detail": f"{type(exc).__name__}: {exc}", "redundant": {}}
    report["redundancy_proof"] = {**proof, "candidates": len(todo)}
    return {fault: "redundant" for fault in (proof.get("redundant") or {}) if proof.get("status") == "PASS"}


def _redundancy_detail(proof, classes):
    if not proof:
        return ""
    if proof.get("status") != "PASS":
        return f" Redundancy proof not used: {proof.get('detail')}"
    left = sum(1 for verdict in classes.values() if verdict == "redundant")
    return (f" Of the undetectable in the design, {left} are proven redundant ({proof.get('solver')}: no test with every "
            f"input and scan state free; {len(proof['redundant'])} of {proof['candidates']} unclassified faults proven, "
            f"{proof['testable']} testable, {len(proof['refused'])} outside the model stay in).")


def _shift_upper(report, verdicts, covered, design, not_proven):
    """Upper coverage bound when faults were not graded on the whole serial program: each counts
    as detected unless the netlist rule already makes it undetectable in the design."""
    import production_test_fault_grade as grader

    covered = set(covered)
    open_faults = [fault for fault in report["not_graded_faults"]
                   if verdicts.get(fault) not in ("tied", "unobservable", "redundant", "sequentially_untestable")
                   and fault not in covered]
    unclassified = sum(1 for fault in open_faults if verdicts.get(fault) is None)
    return grader.coverage_bounds(report["faults"], report["detected"] + len(covered) + len(open_faults),
                                  design, not_proven - unclassified)[1]


def _ungraded_reason(metrics, project=None):
    """Why the declared stuck-at target has no production test coverage to judge."""
    if metrics.get("production_test_grading_failed"):
        return ("The production test set was graded, but the grading did not complete; see the "
                "Icarus.ProductionTestFaultGrade step for the failing sub-step.")
    if metrics.get("production_test_contradictions"):
        return ("The production test set was graded, but detections contradict the netlist's undetectable "
                "classes; no coverage is reported (see the grading step).")
    if project is not None and _functional_production(project):
        return _FUNCTIONAL_PATTERNS_MISSING
    import serial_scan_stil
    capable, reason = serial_scan_stil.scan_tools_capable()
    if not capable:
        return f"The production test set could not be graded: {reason}."
    return ("The production test set could not be graded: no serial scan-protocol stuck-at STIL with native "
            "read-back was produced on this row.")


def declared_production_test_checks(project, *, config=None, metrics=None):
    """Judge each resolved fault model on its own production coverage bounds."""
    from signoff_inputs import resolve

    record = resolve(project, "ic", only=("fault_coverage_targets",))["inputs"]["fault_coverage_targets"]
    metrics = metrics or {}
    checks = [{"metric": f"signoff_input:fault_coverage_targets:{model}", "limit": None,
               "operator": "within_declared_bounds", "source": {"citations": pending["citations"]},
               "missing": pending["question"]}
              for model, pending in record["pending_models"].items()]
    for model, target in record["value"].items():
        if target == "none_stated":
            continue
        prefix = "production_test_" + ("" if model == "stuck_at" else model + "_")
        low_key, high_key = prefix + "coverage_lower", prefix + "coverage_upper"
        lower, upper = metrics.get(low_key), metrics.get(high_key)
        check = {"metric": low_key, "operator": "within_declared_bounds", "limit": {"min": target},
                 "source": {"citations": [cite for cite in record["citations"] if cite["model"] == model],
                            "fault_model": model,
                            **({"convention": record["convention_models"][model]}
                               if model in record.get("convention_models", {}) else {})}}
        if not (_coverage_number(lower) and _coverage_number(upper)):
            check.update(limit=None, missing=_ungraded_reason(metrics, project) if model == "stuck_at"
                         else f"Production {model} pattern fault grading did not complete; see the "
                              f"Icarus.ProductionTestFaultGrade ({model}) step." if metrics.get(prefix + "grading_failed")
                              or metrics.get(prefix + "contradictions")
                         else f"Production {model} pattern fault grading is missing.")
        elif upper < target:
            # The upper bound counts every fault not graded on the whole serial program as detected.
            check["metric"] = high_key
        elif metrics.get(prefix + "not_graded_on_serial_program") and lower < target:
            check.update(limit=None, missing=(
                f"{metrics[prefix + 'not_graded_on_serial_program']} {model} faults that can change what the serial "
                "tester program loads or observes while shifting were not graded on the whole serial tester program; "
                "the coverage bounds straddle the declared target."))
        elif lower < target:
            check.update(limit=None, missing="Test coverage bounds straddle the declared target; the unclassified faults decide it.")
        checks.append(check)
    return checks


def final_patterns(project, directory, *, state, config, route=None):
    """The final test-pattern replay, plus a replay of the functional ATE patterns
    this flow ships (ate_pattern_replay): their good-machine mismatches on the
    final netlist with SDF add to final_pattern_good_machine_errors. A missing
    replay prevents a measured zero, while observed mismatches still fail.

    The functional patterns are converted first: one without tester vectors keeps the row from
    being measured, so it ends there instead of after the hours of replay and fault grading."""
    import ate_pattern_replay
    from flow_native_adapters import Commands

    if not state or not state.get("nl"):
        return _final_patterns(project, directory, state=state, config=config)
    converted, reason = ate_pattern_replay.convert(project, directory, state=state, config=config, route=route)
    if reason is not None:
        result = Commands(directory).result(detail=f"Shipped ATE patterns not replayed: {reason}. The manufacturing "
                                            "pattern replay and the fault grading were not started.")
        result.update(native_steps=converted[1], ran=any(step.get("ran") for step in converted[1]))
        return result
    result = _final_patterns(project, directory, state=state, config=config)
    shipped = ate_pattern_replay.run(project, directory, state=state, config=config, route=route, converted=converted)
    if shipped["status"] == "NONE":
        return result
    metrics = result.setdefault("metrics", {})
    metrics.update(shipped["metrics"])
    base_errors = metrics.pop("final_pattern_good_machine_errors", None)
    shipped_errors = shipped["metrics"].get("shipped_pattern_replay_mismatches")
    timing_errors = shipped["metrics"].get("shipped_pattern_replay_timing_violations", 0)
    observed = sum(count for count in (base_errors, shipped_errors, timing_errors)
                   if type(count) is int and count > 0)
    result["ran"] = result.get("ran", False) or any(step.get("ran") for step in shipped["native_steps"])
    if observed or (shipped["status"] == "MEASURED"
                    and type(base_errors) is int and base_errors == 0
                    and type(shipped_errors) is int and shipped_errors == 0
                    and type(timing_errors) is int and timing_errors == 0):
        metrics["final_pattern_good_machine_errors"] = observed
    result["native_steps"] = [*result.get("native_steps", []), *shipped["native_steps"]]
    result["reports"] = [*result.get("reports", []), *shipped["reports"]]
    result["detail"] = (result.get("detail") or "") + " " + shipped["detail"]
    return result


def _good_machine_errors(metrics, timed, timed_steps):
    """Add the timed replay's errors to final_pattern_good_machine_errors. With the split timed
    replay, the zero-delay serial replay of each whole program (the grade's fault-free control) is
    part of the good-machine replay: its mismatches count, and without it no clean zero is reported."""
    # A timing fallback cannot erase a mismatch already seen during grading.
    whole_program = [metrics.get(f"production_test_{prefix}fault_free_mismatches")
                     for model, prefix in (("stuck_at", ""), ("transition", "transition_"))
                     if timed.get(f"stil_timed_replay_{model}_mode") == "opening_serial_plus_parallel_capture"
                     or metrics.get(f"production_test_{prefix}grading_failed")]
    whole_errors = sum(count for count in whole_program if type(count) is int)
    if timed.get("stil_timed_replay_errors") or whole_errors:
        # An observed STIL failure stands when another good-machine replay is incomplete.
        metrics["final_pattern_good_machine_errors"] = (
            (metrics.get("final_pattern_good_machine_errors") or 0) + (timed.get("stil_timed_replay_errors") or 0)
            + whole_errors)
    elif ((timed_steps and any(item["status"] == "NOT_MEASURED" for item in timed_steps))
          or any(type(count) is not int for count in whole_program)):
        if metrics.get("final_pattern_good_machine_errors") == 0:
            metrics.pop("final_pattern_good_machine_errors")


def _final_patterns(project, directory, *, state, config):
    from flow_native_adapters import Commands
    from librelane.state import DesignFormat
    from librelane.steps import StepError, StepException
    from librelane_plugins.librelane_plugin_vibeic import TestPatternReplay
    from uuid import uuid4

    config, state = config or {}, state or {}
    started = time.perf_counter()
    if not state.get("nl"):
        return Commands(directory).result(detail="Final pattern replay needs the implementation netlist.")
    directory = project / "phase2/stage2/dft/replay" / ("run-" + uuid4().hex)
    directory.mkdir(parents=True, exist_ok=True)
    if _functional_production(project):
        return _functional_pattern_replay(project, directory, state=state, config=config)
    manifest, missing, preparation = _native_pattern_manifest(project, directory, state=state, config=config)
    if not manifest.is_file():
        result = Commands(directory).result(detail="Final pattern replay needs native manufacturing patterns. " + preparation)
        if missing:
            result["native_steps"] = missing
            if any(step["status"] == "FAIL" for step in missing):
                result.update(ran=True, exit_code=1)
        result["tool_seconds"] = time.perf_counter() - started
        return result
    step = SimpleNamespace(id=TestPatternReplay.id, step_dir=str(directory),
        config={"VIBEIC_PATTERN_MANIFEST": str(manifest)}, _run=TestPatternReplay._run)
    metrics, code, status, detail = {}, 0, "PASS", preparation
    try:
        _, metrics = TestPatternReplay.run(step, {DesignFormat.NETLIST: state["nl"]})
    except (StepException, FileNotFoundError) as exc:
        code, status, detail = None, "NOT_MEASURED", str(exc)
    except StepError as exc:
        code, status, detail = 1, "FAIL", str(exc)
    report = directory / "pattern_replay_results.json"
    if report.is_file():
        data = json.loads(report.read_text())
        if data.get("good_machine_errors") is not None:
            metrics["final_pattern_good_machine_errors"] = data["good_machine_errors"]
    ran = report.is_file()
    timed, timed_steps, timed_detail = _serial_timed_replay(project, directory, state=state, config=config)
    metrics.update(timed)
    scan_detail = _scan_mode_power(project, directory, timed_steps, state=state, config=config, metrics=metrics)
    graded, graded_steps, graded_detail = _production_test_grading(project, directory, state=state, config=config)
    metrics.update(graded)
    _good_machine_errors(metrics, timed, timed_steps)
    exports = {str(path) for path in directory.rglob("*.stil")}
    readbacks = [json.loads(path.read_text()) for path in directory.rglob("stil_roundtrip.json")]
    measured = {item["stil"]: item for item in readbacks if item.get("measured") is True}
    if exports and exports <= measured.keys():
        metrics["export_roundtrip_errors"] = sum(measured[path]["errors"] for path in exports)
        metrics["export_roundtrip_models"] = sorted({measured[path]["model"] for path in exports})
        metrics["export_roundtrip_vectors"] = sum(measured[path]["vectors"] for path in exports)
        metrics["export_roundtrip_forms"] = sorted({measured[path].get("form", "cut_parallel") for path in exports})
        for item in measured.values():
            if item.get("form") == "serial_scan_protocol":
                # Test-time model: the tester cycles the native read-back counted, times the STIL period.
                metrics[f"stil_{item['model']}_tester_cycles"] = item["tester_cycles"]
                metrics[f"stil_{item['model']}_test_time_ns"] = item["test_time_ns"]
                if item["iddq_points"]:
                    metrics["stil_iddq_strobe_points"] = item["iddq_points"]
        export_detail = " Native export roundtrip covers only actual produced STIL artifacts: " + ", ".join(metrics["export_roundtrip_models"]) + ". Other fault models are not exported."
    else:
        export_detail = " export roundtrip errors have no native measurement."
    return {"ran": ran or any(step.get("ran") for step in timed_steps), "exit_code": code, "metrics": metrics,
            "reports": [str(manifest), *map(str, directory.rglob("*.json")),
                        *map(str, directory.rglob("*.log")), *map(str, directory.rglob("*.stil"))],
            "tool_seconds": time.perf_counter() - started,
            "native_steps": [{"name": TestPatternReplay.id, "ran": ran, "exit_code": code, "status": status},
                             *timed_steps, *graded_steps, *missing],
            "detail": detail + " Native pattern-bench results only;" + export_detail
                      + (" Serial STIL timed replay: " + timed_detail if timed_steps else "")
                      + scan_detail
                      + " " + graded_detail}
