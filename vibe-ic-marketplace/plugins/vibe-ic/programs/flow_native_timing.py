"""Read OpenSTA's existing reports for the native flow selector."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import shutil
import time

import librelane_prelayout as native


_SDC_READ = re.compile(r"^Reading design constraints file at '([^']+)'", re.M)


def pad_direction_facts(directory: Path, config: dict, state: dict, declarations: dict):
    """Read constant pad controls with OpenSTA; Liberty names their roles.

    STAPrePNR's verbose lists do not report the pad control values. This
    Boolean-only query loads its input netlist and libraries without SDC or
    changing a constraint, then records the native constant observations.
    """
    from flow_activity import _paths, _word
    from flow_native_adapters import Commands
    from _pad_ring import _product_literals
    from vibeic_temp import TemporaryFile
    import shutil
    import gzip

    corner = config.get("DEFAULT_CORNER", "")
    netlists = _paths(state.get("nl"), directory, corner)
    libraries = list(dict.fromkeys(path for key in ("LIB", "PAD_LIBS", "EXTRA_LIBS")
                                  for path in _paths(config.get(key), directory, corner)))
    if (not config.get("DESIGN_NAME") or len(netlists) != 1 or not netlists[0].is_file()
            or not libraries or any(not path.is_file() for path in libraries)):
        return {}, {}
    from libparse import LibertyParser

    plans, ambiguous = {}, set()
    for path in libraries:
        try:
            if path.suffix == ".gz":
                with gzip.open(path, "rt") as source, TemporaryFile(mode="w+") as stream:
                    shutil.copyfileobj(source, stream)
                    stream.seek(0)
                    library = LibertyParser(stream).ast
            else:
                with path.open() as stream:
                    library = LibertyParser(stream).ast
        except (OSError, UnicodeError, RuntimeError):
            continue
        for cell in library.children:
            if cell.id != "cell":
                continue
            master = cell.args[0].strip('"')
            pin_nodes = list(cell.children)
            pins = {}
            for node in pin_nodes:
                if node.id in {"bus", "bundle"}:
                    pin_nodes.extend(node.children)
                if node.id == "pin":
                    for argument in node.args:
                        pins[argument.strip('"')] = {attr.id: attr.value.strip('"')
                                                     for attr in node.children}
            terminals = [p for p, value in pins.items() if str(value.get("is_pad") or "").lower() == "true"]
            if len(terminals) != 1:
                continue
            terminal = terminals[0]
            if pins[terminal].get("direction") != "inout":
                continue
            tri = _product_literals(pins[terminal].get("three_state"))
            receivers = [lits for value in pins.values() if value.get("direction") == "output"
                         and (lits := _product_literals(value.get("function")))
                         and any(pin == terminal for _, pin in lits)]
            controls = sorted({pin for _, pin in (tri or [])}
                              | {pin for lits in receivers for _, pin in lits if pin != terminal})
            plan = {"terminal": terminal, "tri": tri, "receivers": receivers,
                    "controls": controls, "liberty": str(path)}
            if master in plans and any(plans[master][key] != plan[key] for key in ("terminal", "tri", "receivers")):
                plans.pop(master)
                ambiguous.add(master)
            if master not in ambiguous:
                plans.setdefault(master, plan)
    plans = {master: plan for master, plan in plans.items() if plan["controls"]}
    if not plans:
        return {}, {}
    work = directory / "pad_direction"
    work.mkdir(exist_ok=True)
    script = work / "controls.tcl"
    lines = [*("read_liberty " + _word(path) for path in libraries),
             "read_verilog " + _word(netlists[0]), "link_design " + _word(config["DESIGN_NAME"]),
             "set models [dict create]"]
    for master, plan in plans.items():
        lines.append("dict set models " + _word(master) + " [list " + _word(plan["terminal"])
                     + " [list " + " ".join(map(_word, plan["controls"])) + "]]")
    lines.append(r'''
set ports_by_net [dict create]
foreach port [get_ports *] {
  set net [[[sta::get_port_pin $port] term] net]
  if {$net ne "NULL"} {dict lappend ports_by_net [get_full_name $net] [get_full_name $port]}
}
foreach cell [get_cells -hierarchical *] {
  set master [get_property $cell ref_name]
  if {![dict exists $models $master]} {continue}
  lassign [dict get $models $master] terminal controls
  set instance [get_full_name $cell]
  set bond [sta::find_pin "$instance/$terminal"]
  if {$bond eq "NULL"} {continue}
  foreach net [get_nets -of_objects $bond] {
    set name [get_full_name $net]
    if {![dict exists $ports_by_net $name]} {continue}
    foreach port [dict get $ports_by_net $name] {
      foreach control $controls {
        set pin [sta::find_pin "$instance/$control"]
        if {$pin ne "NULL"} {
          puts [join [list PAD_CONTROL $port $instance $master $control [sta::pin_sim_logic_value $pin]] "\t"]
        }
      }
    }
  }
}
exit
''')
    script.write_text("\n".join(lines) + "\n")
    commands = Commands(work)
    run = commands.run(["sta", "-no_init", "-no_splash", "-exit", str(script)])
    measurement = commands.result(reports=[script], detail="Native pad-direction control query.")
    groups = {}
    if run is not None and run.returncode == 0:
        for line in run.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) == 6 and fields[0] == "PAD_CONTROL":
                _, port, instance, master, control, value = fields
                groups.setdefault(port, {}).setdefault((instance, master), {})[control] = value
    facts = {}
    for port, pads in groups.items():
        base = re.fullmatch(r"([A-Za-z_]\w*)(?:\[-?\d+\])*", port)
        declared = declarations.get(base[1]) if base else None
        if declared is None:
            continue
        sources, disabled = [], []
        for (instance, master), values in pads.items():
            plan = plans[master]
            def literal(neg, pin):
                value = values.get(pin)
                return None if value not in {"0", "1"} else (value == "1") != neg
            if declared["direction"] == "input":
                inactive = bool(plan["tri"]) and all(literal(neg, pin) is True for neg, pin in plan["tri"])
            else:
                inactive = bool(plan["receivers"]) and all(
                    any(pin != plan["terminal"] and literal(neg, pin) is False for neg, pin in lits)
                    for lits in plan["receivers"])
            disabled.append(inactive)
            sources.append({"file": str(netlists[0]), "instance": instance, "master": master,
                            "controls": values, "liberty": plan["liberty"],
                            "three_state": plan["tri"], "receiver_functions": plan["receivers"],
                            "report": commands.records[0]["log"]})
        if disabled and all(disabled):
            facts[port] = {"direction": declared["direction"],
                           "sources": [*declared["sources"], *sources]}
    return facts, measurement


def _sdc_findings(log: str, configured: set[str]):
    sources = set(_SDC_READ.findall(log))
    if not sources or not sources <= configured:
        return None
    selected = {Path(source) for source in sources}
    names = {source.name for source in selected}
    lines = []
    for match in native._FILE_DIAG_RE.finditer(log):
        path = Path(match.group(3))
        if path in selected or (path.parent == Path(".") and path.name in names):
            lines.append(match.group(0))
    filtered = "\n".join(lines)
    return [item for name in sorted(names)
            for item in native.sdc_diagnostics(filtered, Path(name), calibrate=False)]


_STA_CHECKS_REPORT = re.compile(
    r"^%OL_CREATE_REPORT checks\.rpt\r?\n"
    r"((?:(?!^%OL_(?:CREATE_REPORT |END_REPORT\b)).)*?)^%OL_END_REPORT[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)


def read_sta_reports(directory: Path, config: dict, *, project: Path | None = None,
                     chip_ports: bool = True) -> dict:
    """Sum native corner diagnostics, omitting metrics whose reports are missing."""
    directory = Path(directory)
    reports, details = [], []
    ports, declarations, observations = {}, {}, []
    mode_facts, mode_measurement = None, {}
    if project is not None:
        path = Path(project) / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
        if path.is_file():
            from _specrtl_common import _norm_dir
            reports.append(str(path))
            body = json.loads(path.read_text())
            hierarchy = body["fields"] if isinstance(body.get("fields"), dict) else {}
            locations = [("top_ports", body.get("top_ports")), ("fields.top_ports", hierarchy.get("top_ports")),
                         ("ports", body.get("ports")), ("fields.ports", hierarchy.get("ports"))]
            location, rows = next(((key, value) for key, value in locations if value), ("top_ports", []))
            ports = {p["name"]: p for p in rows
                     if p.get("timing_class") in {"asynchronous", "unused"}
                     and p.get("timing_class_sources")}
            for index, port in enumerate(rows):
                values = {key: value for key in ("direction", "mode", "dir")
                          if isinstance(port.get(key), str) and (value := _norm_dir(port[key]))}
                if len(set(values.values())) == 1 and next(iter(values.values())) in {"input", "output"}:
                    declarations[port["name"]] = {"direction": next(iter(values.values())), "sources": [
                        {"file": str(path), "field": f"{location}[{index}].{key}", "value": port[key]}
                        for key in values]}
            from _specrtl_common import Port
            from spec_conformance_check import _selected_interface_ports
            sources = {name: record["sources"] for name, record in declarations.items()}
            selected = _selected_interface_ports(Path(project),
                [Port(port["name"], declarations[port["name"]]["direction"], port.get("width"))
                 for port in rows if port["name"] in declarations],
                body.get("top_module") or hierarchy.get("top_module"), port_sources=sources)
            declarations = {port.name: {"direction": port.direction, "sources": sources[port.name]}
                            for port in selected}
        path = Path(project) / "work/flow/chip/preparation.json"
        if chip_ports and path.is_file():
            reports.append(str(path))
            prepared = json.loads(path.read_text())
            release = prepared.get("reset_release") or {}
            if "port" in release:
                window = " and ".join(f"-{side} {release[side + '_ns']:g} ns" for side in ("max", "min")
                                      if side + "_ns" in release)
                details.append(f"Input delay {window} on {release['port']} ({release['edge']}) is the documents' reset "
                               f"release window: reset_release in {path}.")
            for index, port in enumerate(prepared["ports"]):
                if port["direction"] in {"input", "output"}:
                    declarations.setdefault(port["name"], {"direction": port["direction"], "sources": [
                        {"file": str(path), "field": f"ports[{index}].direction", "value": port["direction"]}]})
    resolved = dict(config)
    state = {}
    output = {}
    metadata_complete = True
    for filename in ("config.json", "state_in.json", "state_out.json"):
        path = directory / filename
        if not path.is_file():
            continue
        reports.append(str(path))
        try:
            body = json.loads(path.read_text())
            if not isinstance(body, dict):
                raise ValueError("native metadata is not an object")
            if filename == "config.json":
                resolved.update(body)
            elif filename == "state_in.json":
                state = body
            else:
                output = body
        except (OSError, ValueError, TypeError) as exc:
            metadata_complete = False
            details.append(f"Native {filename} could not be read: {exc}")
    configured = {str(value) for value in (
        resolved.get("PNR_SDC_FILE"), resolved.get("SIGNOFF_SDC_FILE"),
        resolved.get("FALLBACK_SDC"), state.get("sdc")) if value}
    reported_corners = {key.split("__corner:", 1)[1] for key in output.get("metrics", {})
                        if key.startswith("timing__setup__ws__corner:")}
    population_known = metadata_complete and (bool(reported_corners) or not resolved.get("STA_CORNERS"))
    if not population_known:
        details.append("Native output has not reported its deduplicated timing-corner population.")
    corners = sorted({path.parent for pattern in ("*/checks.rpt", "*/sta.log")
                      for path in directory.glob(pattern)} | {directory / name for name in reported_corners})
    counts, diagnostics = [], []
    for corner in corners:
        texts = {}
        for filename in ("checks.rpt", "sta.log"):
            path = corner / filename
            if path.is_file():
                reports.append(str(path))
                texts[filename] = path.read_text(errors="replace")
        if "sta.log" in texts:
            # LibreLane's stdout delimits the report after check_setup returns.
            # A split checks.rpt alone cannot distinguish a clean section from
            # one cut off before OpenSTA emitted its warnings.
            sections = _STA_CHECKS_REPORT.findall(texts["sta.log"])
            checks_report = sections[0] if len(sections) == 1 else ""
        else:
            checks_report = texts.get("checks.rpt", "")
        found = native.check_setup_counts(checks_report, native.supply_names(resolved),
                                          calibrate=False)
        if found is not None:
            for kind, count, listed in native.check_setup_sections(checks_report):
                if kind not in {"no_input_delay", "no_output_delay", "unconstrained_endpoints"}:
                    continue
                removed = []
                for name in listed:
                    base = re.fullmatch(r"([A-Za-z_]\w*)(?:\[-?\d+\])*", name)
                    port = ports.get(base[1]) if base else None
                    if port is not None and name not in native.supply_names(resolved):
                        removed.append(name)
                        observations.append({"kind": "documented_port_timing", "port": name,
                            "timing_class": port["timing_class"], "sources": port["timing_class_sources"],
                            "corner": corner.name, "finding": kind, "status": "NOT_APPLICABLE"})
                    elif base and base[1] in declarations:
                        direction = declarations[base[1]]["direction"]
                        reverse = ((kind == "no_input_delay" and direction == "output")
                                   or (kind in {"no_output_delay", "unconstrained_endpoints"}
                                       and direction == "input"))
                        if reverse:
                            if mode_facts is None:
                                mode_facts, mode_measurement = pad_direction_facts(
                                    directory, resolved, state, declarations)
                            if name in mode_facts:
                                removed.append(name)
                                observations.append({"kind": "inactive_pad_direction", "port": name,
                                    **mode_facts[name], "corner": corner.name, "finding": kind,
                                    "status": "NOT_APPLICABLE"})
                found[kind] -= min(count, len(removed))
        if found is None:
            details.append(f"{corner.name}: native check_setup section is missing.")
        else:
            counts.append(found)
        findings = (_sdc_findings(texts["sta.log"], configured)
                    if "sta.log" in texts and metadata_complete else None)
        # A later incomplete check_setup cannot erase an earlier read_sdc violation.
        if findings is None or (not findings and found is None):
            details.append(f"{corner.name}: complete diagnostics for the native SDC source are missing.")
        else:
            diagnostics.append(findings)
    metrics = {}
    # A partial population can establish a violation, but cannot establish zero.
    for key, value, complete in (
        ("unconstrained_endpoints", sum(c.get("unconstrained_endpoints", 0) for c in counts),
         len(counts) == len(corners)),
        ("unconstrained_required_paths", sum(sum(c.values()) for c in counts),
         len(counts) == len(corners)),
        ("invalid_timing_exceptions", sum(map(len, diagnostics)), len(diagnostics) == len(corners)),
    ):
        if value > 0 or (population_known and corners and complete):
            metrics[key] = value
    if not corners:
        details.append("No native STA corner reports exist.")
    details.insert(0, f"Read {len(corners)} native STA corners; check_setup {len(counts)}/{len(corners)}, "
                      f"SDC diagnostics {len(diagnostics)}/{len(corners)}.")
    return {"metrics": metrics, "reports": reports + mode_measurement.get("reports", []),
            "detail": " ".join(details), "observations": observations,
            "tool_seconds": mode_measurement.get("tool_seconds", 0),
            "native_steps": [{"name": "sta", "ran": mode_measurement.get("ran", False),
                              "exit_code": mode_measurement.get("exit_code"),
                              "status": ("PASS" if mode_measurement.get("exit_code") == 0 else
                                         "FAIL" if mode_measurement.get("ran") else "NOT_MEASURED")}]
                             if mode_measurement else []}



TEST_MODE_METRICS = ("timing__", "design__max_slew_violation__count", "design__max_cap_violation__count",
                     "design__max_fanout_violation__count")


def _sdc_word(name):
    if not isinstance(name, str) or not name.strip() or any(ch in name for ch in "{}\\\n\r"):
        return None
    return "{" + name.strip() + "}"


def documented_test_modes(project: Path):
    """Functional, scan-shift and scan-capture terminal values the L20 documents declare."""
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    path, document = load_l_doc(Path(project), "L20")
    fields = l_doc_fields(document) if isinstance(document, dict) else {}
    chains = fields.get("scan_chains")
    if not chains:
        return None, "L20 requires scan but names no scan chain." if fields.get("scan_required") else ""
    mode = fields.get("test_mode") if isinstance(fields.get("test_mode"), dict) else {}
    functional = mode.get("functional_values") if isinstance(mode.get("functional_values"), dict) else {}
    enables, clocks = {}, {}
    for chain in chains if isinstance(chains, list) else [None]:
        if not isinstance(chain, dict) or any(_sdc_word(chain.get(key)) is None for key in ("scan_enable", "clock")):
            return None, "L20 scan chain lacks a usable scan-enable or clock terminal."
        value = functional.get(chain["scan_enable"])
        if type(value) is not int or value not in (0, 1):
            return None, f"L20 does not declare the functional level of {chain['scan_enable']}."
        enables[chain["scan_enable"]] = value
        if chain.get("frequency_mhz") is not None:
            clocks.setdefault(chain["clock"], set()).add(str(chain["frequency_mhz"]))
    if any(len(values) != 1 for values in clocks.values()):
        return None, "L20 declares conflicting shift frequencies for one clock."
    shift = [(port, 1 - value) for port, value in enables.items()]
    reset = mode.get("reset")
    if reset is not None:
        if (not isinstance(reset, dict) or reset.get("shift_value") not in (0, 1)
                or _sdc_word(reset.get("signal")) is None):
            return None, "L20 reset level during scan shift is malformed."
        shift.append((reset["signal"], reset["shift_value"]))
    from scan_mode_constraint import frequency_period
    periods = {clock: frequency_period(next(iter(values)))[1] for clock, values in clocks.items()}
    if any(period is None for period in periods.values()):
        return None, "L20 declares an unusable shift frequency."
    capture = list(enables.items())
    return {"source": str(path),
            "modes": {"functional": {"case": capture, "clocks": {}},
                      "scan_shift": {"case": shift, "clocks": periods},
                      "scan_capture": {"case": capture, "clocks": {}}}}, ""


def _mode_sdc(base: str, name: str, mode: dict, source: str) -> str:
    lines = [base.rstrip("\n"), "", f"# Vibe-IC test mode {name}: terminal values declared in {source}"]
    for port, value in mode["case"]:
        lines += [f"set _vibeic_ports [get_ports -quiet {_sdc_word(port)}]",
                  "if {[llength $_vibeic_ports] != 1} {error " + _sdc_word(f"test mode {name}: port {port} is not a timed top port") + "}",
                  f"set_case_analysis {value} $_vibeic_ports"]
    for port, period in sorted(mode["clocks"].items()):
        lines += [f"set _vibeic_source [get_ports -quiet {_sdc_word(port)}]",
                  "set _vibeic_names {}",
                  "foreach _vibeic_clock [all_clocks] {",
                  "  foreach _vibeic_pin [get_property $_vibeic_clock sources] {",
                  "    if {[llength $_vibeic_source] == 1 && [get_full_name $_vibeic_pin] eq [get_full_name $_vibeic_source]} {",
                  "      lappend _vibeic_names [get_property $_vibeic_clock name]}}}",
                  "if {[llength $_vibeic_names] != 1} {error " + _sdc_word(f"test mode {name}: no single clock on {port}") + "}",
                  f"create_clock -name [lindex $_vibeic_names 0] -period {period} $_vibeic_source"]
    return "\n".join(lines) + "\n"


def signoff_sdc(config: dict):
    """The constraints the signoff STA itself read: LibreLane's own order, signoff, then PNR, then its fallback.

    An IP run sets neither explicit SDC and is timed on the fallback `base.sdc`, which
    builds its constraints from the same config values the test-mode scenes receive."""
    return config.get("SIGNOFF_SDC_FILE") or config.get("PNR_SDC_FILE") or config.get("FALLBACK_SDC")


def test_mode_scenes(directory: Path, config: dict, *, project: Path | None = None) -> dict:
    """Time each documented test mode as its own scene set with LibreLane's native STA.

    One merged SDC times functional and scan paths together without the test
    controls. The documents name the scan enable, its functional level and the
    reset level during shift, so each mode is the signoff SDC plus those case
    values, timed at every STA corner by the same native step and counted by
    the same LibreLane metrics the step-94 checkers read.
    """
    directory = Path(directory)
    if project is None or not (directory / "state_in.json").is_file():
        return {}
    declared, problem = documented_test_modes(project)
    if declared is None and not problem:
        return {}
    resolved = dict(config)
    try:
        resolved.update(json.loads((directory / "config.json").read_text()))
        state_in = json.loads((directory / "state_in.json").read_text())
        reported = json.loads((directory / "state_out.json").read_text()).get("metrics", {})
    except (OSError, ValueError) as exc:
        problem = problem or f"Native STA metadata could not be read: {exc}"
        state_in, reported = {}, {}
    corners = sorted(key.split("__corner:", 1)[1] for key in reported
                     if key.startswith("timing__setup__ws__corner:"))
    base_path = signoff_sdc(resolved)
    if not problem and (not corners or not base_path or not Path(base_path).is_file()):
        problem = "The signoff STA left no corner population or SDC to derive the test modes from."
    names = ("functional", "scan_shift", "scan_capture")
    gated = ("timing__setup_vio__count", "timing__hold_vio__count",
             "design__max_slew_violation__count", "design__max_cap_violation__count")
    metrics = {f"{metric}__mode:{name}__corner:{corner}": None
               for name in names for corner in corners for metric in gated}
    if problem:
        return {"metrics": metrics, "detail": f"Test-mode scenes NOT_MEASURED: {problem}",
                "native_steps": [{"name": "OpenROAD.STAPostPNR[test modes]", "ran": False,
                                  "exit_code": None, "status": "NOT_MEASURED", "detail": problem}]}
    from librelane.config import Config
    from librelane.state import State
    from librelane.steps import Step, StepError, StepException

    base = Path(base_path).read_text()
    root = directory.parent / "test_mode_scenes"
    root.mkdir(exist_ok=True)
    reports, steps, details, seconds, timed = [], [], [], 0.0, {}
    for name in names:
        mode = declared["modes"][name]
        same = next((other for other, value in timed.items() if value == mode), None)
        timed[name] = mode
        if same is not None:
            metrics.update({key.replace(f"__mode:{same}__", f"__mode:{name}__", 1): value
                            for key, value in list(metrics.items()) if f"__mode:{same}__" in key})
            details.append(f"{name} has the same documented constraints as {same}; timed once.")
            continue
        target = root / name
        target.mkdir(exist_ok=True)
        sdc = target / f"{name}.sdc"
        sdc.write_text(_mode_sdc(base, name, mode, declared["source"]))
        reports.append(str(sdc))
        emitted = {}

        class Scene(Step.factory.get("OpenROAD.STAPostPNR")):
            def run(self, *args, **kwargs):
                views, values = super().run(*args, **kwargs)
                emitted.update(values)
                return views, values

        started = time.perf_counter()
        record = {"name": f"OpenROAD.STAPostPNR[{name}]", "ran": True, "exit_code": 0, "status": "PASS",
                  "sdc": str(sdc), "reports": str(target)}
        try:
            Scene(Config(resolved).copy(SIGNOFF_SDC_FILE=str(sdc)),
                  State.load(state_in, validate_path=False)).start(step_dir=str(target))
        except (StepError, StepException, FileNotFoundError) as exc:
            record.update(ran=isinstance(exc, StepError), exit_code=1 if isinstance(exc, StepError) else None,
                          status="NOT_MEASURED", detail=str(exc))
            details.append(f"{name}: native STA did not complete: {exc}")
        seconds += time.perf_counter() - started
        steps.append(record)
        reports.extend(str(path) for path in sorted(target.glob("*/*.rpt")))
        metrics.update({key.replace("__corner:", f"__mode:{name}__corner:", 1): value
                        for key, value in emitted.items()
                        if "__corner:" in key and key.startswith(TEST_MODE_METRICS)})
    measured = sum(metrics[f"{metric}__mode:{name}__corner:{corner}"] is not None
                   for name in names for corner in corners for metric in gated)
    details.insert(0, f"Test-mode scenes from {declared['source']}: {len(names)} modes x {len(corners)} corners, "
                      f"{measured}/{len(names) * len(corners) * len(gated)} native violation counts.")
    return {"metrics": metrics, "reports": reports, "detail": " ".join(details),
            "tool_seconds": seconds, "native_steps": steps}


_HCI_QUERY = r"""@PRIOR@
set hci_out [open "@OUT@/$corner_name.tsv" w]
foreach net [get_nets -hierarchical *] {
  set loads [get_pins -quiet -of_objects $net -filter "direction == input"]
  set worst ""
  set where ""
  foreach pin $loads {
    if {[catch {set slew [get_property $pin slew_max]}] || ![string is double -strict $slew]} { continue }
    if {$worst eq "" || $slew > $worst} { set worst $slew; set where [get_full_name $pin] }
  }
  puts $hci_out "[get_full_name $net]\t[llength $loads]\t$worst\t$where"
}
close $hci_out
"""


def _liberty_condition(path):
    import gzip
    opener = gzip.open if str(path).endswith(".gz") else open
    found = {}
    with opener(path, "rt", errors="ignore") as stream:
        for number, line in enumerate(stream):
            match = re.match(r"\s*nom_(voltage|temperature)\s*:\s*([-0-9.eE+]+)", line)
            if match:
                found[match[1]] = float(match[2])
            if len(found) == 2 or number > 2000:
                break
    return found


def hot_carrier_observation(directory: Path, config: dict, *, project: Path | None = None) -> dict:
    """Hot-carrier screen data at the fastest, highest-voltage corner, as an observation.

    The open PDKs publish no hot-carrier lifetime model. The judged slew limit stays the
    library's own max_transition (Checker.MaxSlewViolations, every corner). This reruns
    the same native STAPostPNR on the corners with the highest Liberty voltage and, among
    them, the lowest temperature, and records OpenSTA's own worst load slew per net and
    each net's fanout: the slew x supply ranking and the nets above the fanout the GF180
    design manual 14.1.4.1(c) names for review.
    """
    import fnmatch
    directory = Path(directory)
    if not (directory / "state_in.json").is_file():
        return {}
    resolved = dict(config)
    try:
        resolved.update(json.loads((directory / "config.json").read_text()))
        state_in = json.loads((directory / "state_in.json").read_text())
    except (OSError, ValueError) as exc:
        return {"detail": f"Hot-carrier observation NOT_MEASURED: native STA metadata unreadable: {exc}"}
    libs = resolved.get("LIB") or {}
    conditions = {}
    for corner in resolved.get("STA_CORNERS") or []:
        paths = [path for pattern, values in (libs.items() if isinstance(libs, dict) else [])
                 if fnmatch.fnmatchcase(corner, pattern) for path in values]
        if paths and Path(paths[0]).is_file():
            try:
                found = _liberty_condition(paths[0])
            except (OSError, EOFError, ValueError):
                continue
            if {"voltage", "temperature"} <= found.keys():
                conditions[corner] = found
    if not conditions:
        return {"detail": "Hot-carrier observation NOT_MEASURED: no STA corner names a Liberty voltage and temperature."}
    top = max(item["voltage"] for item in conditions.values())
    cold = min(item["temperature"] for item in conditions.values() if item["voltage"] == top)
    corners = sorted(c for c, item in conditions.items() if item["voltage"] == top and item["temperature"] == cold)
    from librelane.config import Config
    from librelane.state import State
    from librelane.steps import Step, StepError

    root = directory.parent / "hot_carrier_observation"
    shutil.rmtree(root, ignore_errors=True)  # never read a table an earlier run left behind
    (root / "sta").mkdir(parents=True, exist_ok=True)
    prior = resolved.get("STA_EXTRA_CORNER_TCL_FILE")
    hook = root / "hot_carrier_query.tcl"
    hook.write_text(_HCI_QUERY.replace("@PRIOR@", f"source {{{prior}}}" if prior else "")
                    .replace("@OUT@", str(root)))
    record = {"name": "OpenROAD.STAPostPNR[hot-carrier corners]", "ran": True, "exit_code": 0,
              "status": "PASS", "reports": str(root), "corners": corners}
    started = time.perf_counter()
    try:
        Step.factory.get("OpenROAD.STAPostPNR")(
            Config(resolved).copy(STA_CORNERS=corners, STA_EXTRA_CORNER_TCL_FILE=str(hook)),
            State.load(state_in, validate_path=False)).start(step_dir=str(root / "sta"))
    except Exception as exc:  # the observation never stops the row's own native checks
        record.update(ran=isinstance(exc, StepError), exit_code=1 if isinstance(exc, StepError) else None,
                      status="NOT_MEASURED", detail=str(exc))
    seconds = time.perf_counter() - started
    metrics, summary = {}, {"supply_v": top, "temperature_c": cold, "corners": {}}
    for corner in corners if record["status"] == "PASS" else []:
        table = root / f"{corner}.tsv"
        if not table.is_file():
            continue
        nets, malformed = [], 0
        for line in table.read_text().splitlines():
            fields = line.split("\t")
            # Four columns: a net name, a non-negative integer fanout, an empty or finite
            # non-negative slew, and the load pin; anything else makes the table unusable.
            try:
                name, fanout, slew, pin = fields
                value = float(slew) if slew else None
            except ValueError:
                malformed += 1
                continue
            if not name or not re.fullmatch(r"[0-9]+", fanout) or (value is not None and not (math.isfinite(value) and value >= 0)):
                malformed += 1
                continue
            nets.append({"net": name, "fanout": int(fanout), "slew_ns": value, "load": pin})
        if malformed:
            record.update(status="NOT_MEASURED", detail=f"{table.name}: {malformed} malformed row(s)")
            summary["corners"] = {}
            metrics.clear()
            break
        timed = sorted((net for net in nets if net["slew_ns"] is not None), key=lambda net: -net["slew_ns"])
        wide = sorted((net for net in nets if net["fanout"] > 10), key=lambda net: -net["fanout"])
        if timed:
            metrics[f"hci_observation_worst_load_slew_ns__corner:{corner}"] = timed[0]["slew_ns"]
        metrics[f"hci_observation_nets_fanout_above_10__corner:{corner}"] = len(wide)
        summary["corners"][corner] = {
            "nets": len(nets), "timed_nets": len(timed),
            "slew_x_supply_ranking": [{**net, "slew_x_supply_ns_v": round(net["slew_ns"] * top, 6)} for net in timed[:25]],
            "fanout_above_10": wide[:200], "fanout_above_10_count": len(wide)}
    if not summary["corners"]:
        record.update(status="NOT_MEASURED", detail=record.get("detail") or "OpenSTA wrote no hot-carrier table")
    # An observation: its own STA run is recorded here and never changes the row's verdict.
    summary["native_step"] = record
    (root / "hot_carrier_observation.json").write_text(json.dumps(summary, indent=1) + "\n")
    return {"metrics": metrics, "reports": [str(root / "hot_carrier_observation.json")], "tool_seconds": seconds,
            "detail": f"Hot-carrier observation at {', '.join(corners)} ({top} V, {cold} C): {record['status']}."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--project", type=Path)
    args = parser.parse_args()
    result = read_sta_reports(args.directory, json.loads(args.config.read_text()) if args.config else {},
                              project=args.project)
    print(json.dumps(result, indent=2))
