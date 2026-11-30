"""Run functional activity and native vector power on a captured State.

Native compile/simulation/OpenSTA failures are FAIL. Missing inputs, a missing
waveform, unannotated activity or an absent power report are NOT_MEASURED.
This measures the first matching functional scenario at the configured default
corner; it does not replace final post-route power analysis or its limits.
"""
from __future__ import annotations

import fnmatch
from decimal import Decimal, InvalidOperation
import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path
import re
import shutil


_POWER_JSON_START = "OPENSTA_DESIGN_POWER_JSON:"
_POWER_JSON_END = "OPENSTA_DESIGN_POWER_JSON_END:"
_POWER_COLUMNS = ("internal", "switching", "leakage", "total")
_POWER_GROUPS = ("Sequential", "Combinational", "Clock", "Macro", "Pad", "Total")
_POWER_NUMBER = r"[0-9]\.\d{9}e[+-]\d{2,3}"


class _PowerObject(dict):
    def __init__(self, pairs):
        super().__init__()
        self.duplicates = []
        for key, value in pairs:
            if key in self:
                self.duplicates.append((key, value))
            else:
                self[key] = value

    def values_for(self, key):
        if key in self:
            yield self[key]
        yield from (value for name, value in self.duplicates if name == key)


def _design_power_documents(sections, closing):
    decoder = json.JSONDecoder(object_pairs_hook=_PowerObject, parse_int=float)
    documents = []
    intact = len(sections) == 1
    for section in sections:
        payload, end, trailer = section.partition(closing)
        payload = payload.lstrip()
        intact = intact and bool(end)
        # A second design object in the same stdout cannot qualify a pass.
        # Keep its readable Total available to the original bounds.
        trailing_object = re.search(r"^[ \t]*\{", trailer, re.M)
        if trailing_object:
            payload += "\n" + trailer[trailing_object.start():]
            intact = False
        while payload:
            try:
                document, offset = decoder.raw_decode(payload)
            except json.JSONDecodeError as error:
                intact = False
                if error.pos != len(payload) or not payload.rstrip().endswith("}"):
                    break
                # A clipped outer brace leaves the last group's values intact.
                # Recover those values only, while keeping the report incomplete.
                try:
                    document = decoder.decode(payload + "}")
                except json.JSONDecodeError:
                    break
                offset = len(payload)
            payload = payload[offset:].lstrip()
            intact = intact and not payload
            if isinstance(document, _PowerObject):
                groups = document.keys()
                known_groups = set(_POWER_GROUPS)
                if groups <= known_groups or groups & (known_groups - {"Total"}):
                    documents.append(document)
                    intact = intact and groups <= known_groups
                    continue
            intact = False
    return documents, intact


def _workload_power(stdout, *, core_scope, corner):
    opening = r"^" + _POWER_JSON_START + "\n"
    closing = "\n" + _POWER_JSON_END + "\n"
    display, *sections = re.split(opening, stdout, flags=re.M)
    frame_lines = [line for line in stdout.splitlines()
                   if line.lstrip().startswith(_POWER_JSON_START.rstrip(":"))]
    framed = (len(sections) == 1 and closing in sections[0]
              and frame_lines == [_POWER_JSON_START, _POWER_JSON_END])
    if core_scope:
        count_lines = re.findall(r"^[ \t]*CORE_WORKLOAD_ANNOTATIONS\b[^\n]*$", stdout, re.M)
        counts = re.findall(r"^CORE_WORKLOAD_ANNOTATIONS: ([0-9]+)$", display, re.M)
    else:
        count_lines = re.findall(r"^[ \t]*Annotated[ \t]+(?:\S+[ \t]+)?pin\b[^\n]*$", stdout, re.M)
        counts = re.findall(r"^Annotated ([0-9]+) pin activit(?:y|ies)\.$", display, re.M)
    if len(count_lines) != 1:
        counts = []
    if counts == ["0"]:
        # A contradictory listing cannot qualify a pass, but its presence keeps
        # the numeric evidence available to the original bounds.
        origin = "user" if core_scope else "vcd"
        if not re.search(r"^[ \t]*" + origin + r"[ \t]+\S+[^\n]*$", display, re.M):
            return {}, False, []
    try:
        annotated = int(counts[0]) if len(counts) == 1 and re.fullmatch(r"[0-9]+", counts[0]) else 0
    except ValueError:
        annotated = 0

    # A repeated Total anywhere in the invocation can still establish a
    # violation. Only the single row before the JSON can qualify for PASS.
    display_rows = list(re.finditer(r"^[ \t]*Total(?:[ \t]+[^\n]*)?$", stdout, re.M))
    headings = list(re.finditer(
        r"^Group +Internal +Switching +Leakage +Total *\n"
        r" +Power +Power +Power +Power \(Watts\) *$", display, re.M))
    total_end = headings[0][0].index("\n") if len(headings) == 1 else 0
    display_totals = set()
    aligned_totals = set()
    for display_row in display_rows:
        row = display_row[0]
        # OpenSTA prints four distinct scientific-notation values and a share.
        fields = row.split()[1:]
        if len(fields) in {4, 5} and all(re.fullmatch(_POWER_NUMBER, field) for field in fields[:4]):
            powers = tuple(map(float, fields[:4]))
            if all(map(math.isfinite, powers)):
                display_totals.add(powers)
        elif total_end:
            # Native columns are right-aligned. When a neighbouring field is
            # damaged, the intact Total can still establish a violation.
            field = re.search(r"[ \t](" + _POWER_NUMBER + r")$", row[:total_end])
            if field and (len(row) == total_end or row[total_end:total_end + 1].isspace()):
                value = float(field[1])
                if math.isfinite(value):
                    aligned_totals.add(value)

    documents, intact_json = _design_power_documents(sections, closing)
    design = documents[0] if len(documents) == 1 else None
    complete = design is not None and not design.duplicates and set(design) == set(_POWER_GROUPS) and all(
        isinstance(group, _PowerObject) and not group.duplicates and set(group) == set(_POWER_COLUMNS) and all(
            type(value) is float and math.isfinite(value) and value >= 0
            for value in (group.get(column) for column in _POWER_COLUMNS))
        for group in (design.get(name) for name in _POWER_GROUPS))
    total = tuple(design["Total"][column] for column in _POWER_COLUMNS) if complete else None
    metrics = {"activity__annotated_pin_count": annotated} if annotated else {}
    total_key = f"power__total__corner:{corner}"
    # Keep every readable native Total for the original bounds, even when
    # incomplete or duplicate output prevents a pass.
    native_totals = {value for document in documents for group in document.values_for("Total")
                     if isinstance(group, _PowerObject) for value in group.values_for("total")
                     if type(value) is float and math.isfinite(value) and value >= 0}
    if not complete and len(native_totals) == 1:
        metrics[total_key] = next(iter(native_totals))
    if total is None and total_key not in metrics and len(aligned_totals) == 1:
        metrics[total_key] = next(iter(aligned_totals))
    if total is None and total_key not in metrics and len(display_totals) == 1:
        total = next(iter(display_totals))
    metrics.update({f"power__{column}__corner:{corner}": value
                    for column, value in zip(_POWER_COLUMNS, total or ())})
    observed_totals = native_totals | aligned_totals | {row[-1] for row in display_totals}
    conflicting = [{total_key: value} for value in sorted(observed_totals)
                   if value != metrics.get(total_key)]
    # The native Total row reports its share of itself, or zero at zero watts.
    display_complete = (total is not None and len(display_rows) == 1
                        and display_rows[0].end() <= len(display)
                        and display_totals == {total}
                        and display_rows[0][0].split()[-1] == ("100.0%" if total[-1] else "0.0%"))
    return metrics, bool(framed and intact_json and complete and annotated and display_complete), conflicting


def _paths(value, project, corner):
    if isinstance(value, dict):
        return [path for pattern, group in value.items()
                if fnmatch.fnmatchcase(corner, pattern)
                for path in _paths(group, project, corner)]
    if isinstance(value, (list, tuple)):
        return [path for item in value for path in _paths(item, project, corner)]
    if value is None:
        return []
    path = Path(str(value))
    return [path if path.is_absolute() else project / path]


def _word(value):
    return "{" + str(value).replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}") + "}"


def _native_environment(project, netlist, sdc, top, corner):
    producer = netlist.with_name("_env.tcl")
    if producer.is_file():
        return producer
    captures = []
    for metadata in [*(project / "steps").glob("*/*/config.json"),
                     *netlist.parent.parent.glob("*/config.json")]:
        native_config = json.loads(metadata.read_text())
        if native_config.get("DESIGN_NAME") != top:
            continue
        state = metadata.with_name("state_in.json")
        if not state.is_file():
            continue
        native_state = json.loads(state.read_text())
        constraints = (native_config.get("SIGNOFF_SDC_FILE") or native_config.get("PNR_SDC_FILE")
                       or native_state.get("sdc") or native_config.get("FALLBACK_SDC"))
        if (_paths(native_state.get("nl"), project, corner) != [netlist]
                or _paths(constraints, project, corner) != [sdc]):
            continue
        captures.extend((metadata.parent / corner).glob("_env*.tcl"))
        captures.extend(metadata.parent.glob("_env*.tcl"))
    return max(captures, key=lambda path: path.stat().st_mtime_ns) if captures else None


def _read_sdc(path, environment):
    from librelane.common import get_script_dir

    # Use the same capture and native compatibility reader as the producing flow.
    # In particular, the reader provides deprecated driving-cell pin variables.
    return ["set activity_environment [array get ::env]",
            "set ::env(_TCL_ENV_IN) " + _word(environment),
            "set ::env(SCRIPTS_DIR) " + _word(get_script_dir()),
            "source " + _word(Path(get_script_dir()) / "openroad/common/io.tcl"),
            "set ::env(_SDC_IN) " + _word(path), "read_current_sdc",
            "array unset ::env", "array set ::env $activity_environment", "unset activity_environment"]



def _instance_port_nets(wrapper_text, module, instance):
    """{core port: chip net} for the simple named connections of one instance."""
    from _hdl_code_text import strip_hdl_comments_and_strings
    code = strip_hdl_comments_and_strings(wrapper_text)
    found = re.search(r"\b" + re.escape(module) + r"\s*(?:#\s*\((?:[^()]|\([^()]*\))*\)\s*)?"
                      + re.escape(instance) + r"\s*\(((?:[^()]|\([^()]*\))*)\)\s*;", code)
    if not found:
        return {}
    return {port: net for port, net in re.findall(r"\.\s*([A-Za-z_][\w$]*)\s*\(\s*([A-Za-z_][\w$]*)\s*\)",
                                                   found.group(1))}

def _cocotb_activity(files, bench, top, directory, commands):
    from flow_native_adapters import cocotb_run
    from _sim_results_bridge import parse_junit
    import sim_activity_dump

    directory.mkdir(parents=True, exist_ok=True)
    files = list(map(Path, files))
    simulator = "icarus" if shutil.which("iverilog") and shutil.which("vvp") else "verilator"
    run = directory / simulator
    comparison_report = sim_activity_dump.new_comparison_report(directory)
    completed = cocotb_run(run, bench, files, top, commands, simulator,
                           sorted({Path(f).parent for f in files}), waves=True,
                           comparison_report=comparison_report)
    junit = run / "results.xml"
    summary = parse_junit(junit)
    activity = {"status": "NOT_MEASURED", "tb": str(bench), "dut_module": top}
    if completed is None:
        activity["reason"] = "The native cocotb executable is unavailable."
    elif completed.returncode or summary and (summary["failures"] or summary["errors"]):
        activity.update(status="FAIL", reason="The native cocotb HDL scenario failed.")
    elif not summary or not summary["tests"] or summary["skipped"]:
        activity["reason"] = "The native cocotb HDL scenario has no complete passing test population."
    else:
        tests = list(ET.parse(junit).iter("testcase"))
        stops = []
        for test in tests:
            props = {prop.get("name"): prop.get("value") for prop in test.findall("properties/property")}
            try:
                # Current JUnit records absolute stops, including gaps between tests.
                if props.get("sim_time_unit") != "ns":
                    break
                stop = Decimal(props["sim_time_stop"]) * Decimal("1e-9")
                if not stop.is_finite():
                    break
                stops.append(stop)
            except (KeyError, InvalidOperation):
                break
        ended = max(stops) if stops and len(stops) == len(tests) else None
        activity.update(sim_activity_dump.comparison_record(comparison_report),
                        simulation_end_s=str(ended) if ended is not None else None,
                        simulation_end_source="cocotb_junit_sim_time_stop")
        for trace in [*sorted(run.rglob("*.vcd")), *sorted(run.rglob("*.fst"))]:
            scopes = sim_activity_dump.vcd_scopes(trace)
            matching = [s for s in scopes if s.split("/")[-1] == top]
            if not matching and simulator == "verilator" and "TOP" in scopes:
                matching = ["TOP"]
            if matching:
                scope = min(matching, key=lambda s: s.count("/"))
                waveform = directory / "activity.vcd"
                trace.replace(waveform)
                activity.update(status="PASS", vcd=str(waveform), scope=scope, scope_verified=True)
                break
        else:
            activity["reason"] = "The native cocotb simulator wrote no readable DUT-scoped VCD."
    sim_activity_dump.write_json(directory / sim_activity_dump.MANIFEST, activity)
    return activity


def observe_clocks(trace, scope, clocks, simulation_end_s):
    from ate_pattern_gen import vcd_changes

    stack, names, timescale, in_scale = [], {}, [], False
    with Path(trace).open() as stream:
        for line in stream:
            words = line.split()
            if not words:
                continue
            if in_scale or words[0] == "$timescale":
                timescale += [v for v in words if v not in ("$timescale", "$end")]
                in_scale = "$end" not in words
            elif words[0] == "$scope":
                stack.append(words[2])
            elif words[0] == "$upscope":
                stack.pop()
            elif words[0] == "$var" and stack[:len(scope.split('/'))] == scope.split('/'):
                name = '/'.join([*stack[len(scope.split('/')):], words[4].lstrip('\\')])
                names[name] = (words[3], int(words[2]))
            elif words[0] == "$enddefinitions":
                break
    unit = re.fullmatch(r"(\d+)\s*(s|ms|us|ns|ps|fs)", ''.join(timescale))
    if not unit:
        raise ValueError("Native activity VCD has no readable time unit.")
    tick = Decimal(unit[1]) * Decimal({'s':'1', 'ms':'1e-3', 'us':'1e-6',
                                     'ns':'1e-9', 'ps':'1e-12', 'fs':'1e-15'}[unit[2]])
    observations = []
    for clock in clocks:
        row = {**clock, 'observed_periods_s': [], 'rising_edges': 0, 'falling_edges': 0,
               'qualified': False}
        if not clock['pin']:
            row['reason'] = 'Virtual clock has no physical source pin to observe.'
        elif clock['pin'] not in names or names[clock['pin']][1] != 1:
            row['reason'] = 'Clock source pin has no scalar VCD observation.'
        else:
            row['_id'] = names[clock['pin']][0]
            row['_value'], row['_last'], row['_periods'], row['_first_edge'] = None, {}, set(), None
        observations.append(row)
    ids = {row['_id'] for row in observations if '_id' in row}
    start = end = None
    for timestamp, updates in vcd_changes(trace, ids):
        if start is None:
            start = timestamp
        end = timestamp
        for row in observations:
            value = updates.get(row.get('_id'))
            if '_id' not in row:
                continue
            previous = row['_value']
            if timestamp == start and value not in ('0', '1'):
                row['reason'] = 'Clock is unknown at the start of the measurement window.'
            if value is None:
                continue
            row['_value'] = value
            if value not in ('0', '1'):
                if previous in ('0', '1'):
                    row['reason'] = 'Clock becomes unknown after known activity.'
                continue
            if previous not in ('0', '1') or value == previous:
                continue
            edge = 'rising' if value == '1' else 'falling'
            row[edge + '_edges'] += 1
            if row['_first_edge'] is None:
                row['_first_edge'] = timestamp
            if edge in row['_last']:
                row['_periods'].add((timestamp - row['_last'][edge]) * tick)
            row['_last'][edge] = timestamp
    measured_end = Decimal(simulation_end_s) if simulation_end_s is not None else None
    window = {"vcd_start_s": float(start * tick) if start is not None else None,
              "vcd_end_s": float(end * tick) if end is not None else None,
              "simulation_end_s": simulation_end_s}
    if start != 0 or end is None or end <= start:
        window["reason"] = "The VCD does not cover a nonempty window from simulation start."
    elif measured_end is None or not measured_end.is_finite() or measured_end <= 0:
        window["reason"] = "Simulation end time is unavailable."
    elif end * tick + min(tick / 4, Decimal("1e-15") * measured_end) < measured_end:
        window["reason"] = "The VCD ends before the measured simulation window ends."
    for row in observations:
        if '_id' not in row:
            continue
        periods = row.pop('_periods')
        first_edge = row.pop('_first_edge')
        last_edge = max(row.pop('_last').values(), default=None)
        declared = Decimal(str(row['period_s']))
        # STA stores time in binary32. Allow its conversion noise, independent of
        # VCD tick size, so a coarse trace never rounds a declaration to the grid.
        tolerance = Decimal(2) ** (math.frexp(float(declared))[1] - 23)
        row.update(observed_periods_s=[float(v) for v in sorted(periods)], vcd_tick_s=float(tick),
                   first_edge_s=float(first_edge * tick) if first_edge is not None else None,
                   last_edge_s=float(last_edge * tick) if last_edge is not None else None)
        if not row.get('reason'):
            if not periods or any(abs(v - declared) > tolerance for v in periods):
                row['reason'] = 'The VCD resolution does not establish the declared period.'
            elif ((first_edge - start) * tick > declared + tolerance
                  or (end - last_edge) * tick > declared + tolerance):
                row['reason'] = 'Clock edges do not cover the whole measurement window.'
        row['qualified'] = not row.get('reason') and not window.get('reason')
        row.pop('_id')
        row.pop('_value')
    return observations, window


def execute(project, directory, tool, route, *, state=None, config=None):
    from flow_native_adapters import Commands, simulation_sources, testbenches
    from sdf_gate_sim import library_cell_ports, netlist_used_cells, verilog_model_closure
    import sim_activity_dump

    project, directory = Path(project).resolve(), Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    config, state = config or {}, state or {}
    commands = Commands(directory)
    model_reports = []

    def result(status, detail, metrics=None, reports=()):
        value = commands.result(metrics, [*model_reports, *reports], detail)
        value["native_steps"] = [{"name": Path(row["command"][0]).name,
            "ran": True, "exit_code": row["exit_code"],
            "status": "FAIL" if row["exit_code"] else "PASS"}
            for row in commands.records]
        if status != "PASS":
            value["native_steps"].append({"name": "functional_activity", "ran": False,
                "exit_code": None, "status": status, "detail": detail})
        return value

    try:
        top, corner = config.get("DESIGN_NAME"), config.get("DEFAULT_CORNER", "")
        netlist = _paths(state.get("nl"), project, corner)
        libraries = list(dict.fromkeys(path
            for key in ("CELL_LIBS" if config.get("CELL_LIBS") else "LIB", "PAD_LIBS", "EXTRA_LIBS")
            for path in _paths(config.get(key), project, corner)))
        sdc = _paths(config.get("SIGNOFF_SDC_FILE") or config.get("PNR_SDC_FILE")
                     or state.get("sdc") or config.get("FALLBACK_SDC"), project, corner)
        models = [path for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS", "EXTRA_VERILOG_MODELS")
                  for path in _paths(config.get(key), project, corner)]
        if (not top or not corner or len(netlist) != 1 or not libraries or len(sdc) != 1
                or any(not path.is_file() for path in [*netlist, *libraries, *sdc, *models])):
            return result("NOT_MEASURED", "Activity needs the State netlist, configured top/default corner, "
                          "Liberty libraries, SDC and declared functional cell models.")
        scenarios = [bench for bench in testbenches(project, tool) if bench.is_file()]
        candidates = [bench for bench in scenarios if bench.suffix in {".v", ".sv"}]
        simulation_top, simulation_netlist, simulation_sdc, core_scope = top, netlist, sdc, ""
        core_port_nets = {}
        benches = [bench for bench in candidates if sim_activity_dump.dut_instance(bench.read_text(), top)]
        sizing = project / "work/flow/chip/sizing.json"
        if not benches and sizing.is_file():
            core = json.loads(sizing.read_text())
            wrapped = sim_activity_dump.dut_instance((sizing.parent / "wrapper.v").read_text(), core["top"])
            if wrapped and wrapped[0] == top:
                simulation_top, core_scope = core["top"], wrapped[1]
                core_port_nets = _instance_port_nets((sizing.parent / "wrapper.v").read_text(), core["top"], wrapped[1])
                core_state_path = Path(core["state_out"])
                core_state = json.loads(core_state_path.read_text())
                core_config_path = core_state_path.with_name("config.json")
                core_config = json.loads(core_config_path.read_text()) if core_config_path.is_file() else {}
                simulation_netlist = _paths(core_state.get("nl"), project, corner)
                simulation_sdc = _paths(core_config.get("SIGNOFF_SDC_FILE") or core_config.get("PNR_SDC_FILE")
                    or core_state.get("sdc") or core_config.get("FALLBACK_SDC"), project, corner)
                benches = [bench for bench in candidates
                           if sim_activity_dump.dut_instance(bench.read_text(), simulation_top)]
        if not benches:
            benches = [bench for bench in scenarios if bench.suffix == ".py"]
        if not benches:
            return result("NOT_MEASURED", f"No functional HDL scenario instantiates {simulation_top}.")
        if len(simulation_netlist) != 1 or not simulation_netlist[0].is_file():
            return result("NOT_MEASURED", "No native netlist for the functional scenario.")
        if core_scope and (len(simulation_sdc) != 1 or not simulation_sdc[0].is_file()):
            return result("NOT_MEASURED", "Core activity needs its native core SDC from the captured State/config.")
        environment = _native_environment(project, netlist[0], sdc[0], top, corner)
        core_environment = (_native_environment(project, simulation_netlist[0], simulation_sdc[0], simulation_top, corner)
                            if core_scope else environment)
        if environment is None or core_environment is None:
            return result("NOT_MEASURED", "Activity needs the producing native step's captured _env.tcl "
                          "for each linked design's SDC.")
        model_reports.extend(dict.fromkeys([environment, core_environment]))
        python_scenario = benches[0].suffix == ".py"
        required = ("cocotb-config", "make", "sta") if python_scenario else ("iverilog", "vvp", "sta")
        absent = [name for name in required if not shutil.which(name)]
        if python_scenario and not (shutil.which("iverilog") and shutil.which("vvp")) and not shutil.which("verilator"):
            absent.append("Icarus or Verilator")
        if absent:
            return result("NOT_MEASURED", "Activity executables unavailable: " + ", ".join(absent))
        from flow_native_verification import hierarchy_netlist
        simulated = hierarchy_netlist(directory, simulation_netlist[0], simulation_netlist[0].read_text(),
                                      core_config if core_scope else config)[0]
        closure = verilog_model_closure(models, netlist_used_cells(simulated.read_text()))
        if closure["unresolved"] or closure["clashes"]:
            return result("NOT_MEASURED", "Activity functional cell models are incomplete: " + str(closure))
        if closure["blackboxed"]:
            ports, model_reports = library_cell_ports(directory, libraries, commands,
                models=[simulated, *closure["files"]], cells=closure["blackboxed"])
            if ports is None:
                return result("FAIL" if any(row["exit_code"] for row in commands.records) else "NOT_MEASURED",
                              "Native Liberty reader did not produce functional pin directions.")
            active = [name for name in closure["blackboxed"] if name not in ports
                      or any(direction in {"output", "inout"} for direction in ports[name].values())]
            if active:
                return result("NOT_MEASURED", "Activity functional cell models are incomplete: "
                              + str({**closure, "blackboxed": active}))

        include_dirs = []
        def simulate(argv, cwd):
            if argv[0] == "iverilog":
                argv = [argv[0], *["-I" + str(path) for path in include_dirs], *argv[1:]]
            completed = commands.run(argv, cwd=cwd)
            return completed.returncode, completed.stdout, completed.stderr

        files = [str(simulated), *closure["files"]]
        activity_benches = list(map(str, benches))
        testbench_parameters = {}
        if not python_scenario:
            sources, include_dirs = simulation_sources(project, list(map(Path, files)),
                                                       simulation_top, [benches[0]])
            native_files = {Path(path).resolve() for path in files}
            support = [path for path in sources if path not in native_files]
            bench_source = benches[0]
            if sim_activity_dump.parameter_instances(bench_source.read_text(), simulation_top):
                binding = sim_activity_dump.gate_parameters(project, simulation_top,
                    core_config if core_scope else config, directory / "gate_parameters", commands)
                prepared, testbench_parameters = sim_activity_dump.prepare_gate_testbench(
                    bench_source, binding, directory / "gate_testbench", commands, "iverilog", ["-g2012"])
                bench_source = directory / (bench_source.stem + ".gate.v")
                bench_source.write_text(prepared)
                activity_benches = [str(bench_source)]
            if support:
                converted = directory / "bench_support"
                converted.mkdir()
                completed = commands.run(["sv2v", "--exclude=SeverityTask",
                                          *["-I" + str(path) for path in include_dirs],
                                          "--write", converted, *support, bench_source])
                if completed is None:
                    return result("NOT_MEASURED", "Native sv2v is unavailable for authored testbench support.")
                if completed.returncode:
                    return result("FAIL", "Native sv2v could not compile authored testbench support.")
                bench_top, _ = sim_activity_dump.dut_instance(bench_source.read_text(), simulation_top)
                lowered = converted / f"{bench_top}.v"
                if not lowered.is_file():
                    return result("NOT_MEASURED", "Native sv2v wrote no converted functional testbench.")
                timescale = re.search(r"`timescale[^\n]+", bench_source.read_text())
                if timescale:
                    lowered.write_text(timescale[0] + "\n" + lowered.read_text())
                emitted = sorted(converted.glob("*.v"))
                files.extend(str(path) for path in emitted if path != lowered)
                activity_benches = [str(lowered)]
                model_reports.extend(emitted)
        clock_bindings, clocks, before_activity = [], [], None
        original_benches = list(activity_benches)
        clock_sdc, clock_rows = directory / "activity.sdc", directory / "clocks.tsv"
        script = directory / "activity_clock.tcl"
        script.write_text("\n".join([
            *("read_liberty " + _word(path) for path in libraries),
            "read_verilog " + _word(simulation_netlist[0]), "link_design " + _word(simulation_top),
            *_read_sdc(simulation_sdc[0], core_environment), "report_clock_properties", "write_sdc " + _word(clock_sdc),
            "set unit_s [format %.15f [sta::time_ui_sta 1.0]]",
            "set clock_sdc [open " + _word(clock_sdc) + " a]",
            'puts $clock_sdc "set_units -time [format %.15f $unit_s]s"', "close $clock_sdc",
            "set clock_rows [open " + _word(clock_rows) + " w]",
            "foreach clock [all_clocks] {",
            "  set name [binary encode hex [get_full_name $clock]]",
            "  set period [get_property $clock period]",
            "  set virtual [get_property $clock is_virtual]",
            "  set sources [get_property $clock sources]",
            '  if {![llength $sources]} {puts $clock_rows "$name\t$period\t$unit_s\t\t$virtual"}',
            "  foreach pin $sources {",
            '    puts $clock_rows "$name\t$period\t$unit_s\t[binary encode hex [get_full_name $pin]]\t$virtual"',
            "  }", "}", "close $clock_rows"]) + "\n")
        completed = commands.run(["sta", "-no_init", "-exit", script])
        model_reports.extend([script, clock_sdc, clock_rows])
        if completed.returncode or re.search(r"^Error(?:\s+\d+)?:", completed.stdout + completed.stderr, re.M):
            return result("NOT_MEASURED", "Native OpenSTA could not resolve the activity SDC clocks.")
        for line in clock_rows.read_text().splitlines():
            name, period, unit, pin, virtual = line.split("\t")
            clocks.append({"name": bytes.fromhex(name).decode(), "pin": bytes.fromhex(pin).decode(),
                           "period_s": float(Decimal(period) * Decimal(unit)),
                           "is_virtual": virtual.lower() in ("1", "true")})
        if not python_scenario:
            from sdf_gate_sim import declared_sdc_clocks, bind_bench_clock
            for index, bench in enumerate(activity_benches):
                text = Path(bench).read_text()
                instance = sim_activity_dump.dut_instance(text, simulation_top)
                if instance is None:
                    raise ValueError(f"No DUT instance for {simulation_top} in {bench}.")
                binding = {"source_sdc": str(simulation_sdc[0]), "sdc": str(clock_sdc), "source_bench": bench}
                try:
                    rebound, info = bind_bench_clock(text, instance[1], declared_sdc_clocks(clock_sdc, []))
                    binding.update(info, rewritten=rebound != text)
                except ValueError as exc:
                    rebound = text
                    binding.update(rewritten=False, rewrite_reason=str(exc))
                staged = directory / f"activity_clock_{index}.v"
                staged.write_text(rebound)
                binding["bench"] = str(staged)
                clock_bindings.append(binding)
                activity_benches[index] = str(staged)
            if clock_bindings[0]["rewritten"]:
                before_activity = sim_activity_dump.dump(files, original_benches, simulation_top,
                    directory / "activity_before", simulate,
                    testbench_parameters=testbench_parameters, observe_checks=True)
        activity = (_cocotb_activity(files, benches[0], simulation_top, directory / "activity", commands)
                    if python_scenario else sim_activity_dump.dump(files,
                        activity_benches, simulation_top, directory / "activity", simulate,
                        testbench_parameters=testbench_parameters, observe_checks=True))
        activity_reports = [directory / "activity" / sim_activity_dump.MANIFEST]
        for observation in (activity, before_activity or {}):
            if observation.get("comparison_report"):
                activity_reports.append(Path(observation["comparison_report"]))
        if any(row["exit_code"] for row in commands.records) or python_scenario and activity.get("status") == "FAIL":
            return result("FAIL", activity.get("reason", "Native functional simulation failed."), reports=activity_reports)
        if activity.get("status") != "PASS":
            return result("NOT_MEASURED", activity.get("reason", "No DUT-scoped activity waveform."), reports=activity_reports)
        after_clocks, window = observe_clocks(activity["vcd"], activity["scope"], clocks,
                                              activity.get("simulation_end_s"))
        before_activity = before_activity or activity
        before_clocks, before_window = after_clocks, window
        if before_activity is not activity and before_activity.get("vcd"):
            before_clocks, before_window = observe_clocks(before_activity["vcd"], before_activity["scope"],
                                                          clocks, before_activity.get("simulation_end_s"))
        activity.update(measurement_window=window, clock_bindings=clock_bindings, clocks=after_clocks,
            workload={"before": {"completed_checks": before_activity.get("completed_checks"),
                                 "check_count_source": before_activity.get("check_count_source"),
                                 "comparison_report": before_activity.get("comparison_report"),
                                 "vcd": before_activity.get("vcd"),
                                 "clocks": before_clocks, "window": before_window},
                      "after": {"completed_checks": activity.get("completed_checks"),
                                "check_count_source": activity.get("check_count_source"),
                                "comparison_report": activity.get("comparison_report"),
                                "vcd": activity.get("vcd"),
                                "clocks": after_clocks, "window": window}})
        missing = [f"Clock {row['name']} at {row['pin']}: declared {row['period_s']:g} s, "
                   f"observed {row['observed_periods_s']} s. {row.get('reason', '')}"
                   for row in after_clocks if not row['qualified'] and not row['is_virtual']]
        if window.get("reason"):
            missing.append(window["reason"])
        if activity.get("dump_limit_exceeded"):
            missing.append("The simulator exceeded the VCD dump limit.")
        if python_scenario and not activity.get("completed_checks"):
            missing.append("workload reports no completed checks")
        elif before_activity.get("completed_checks") is None or activity.get("completed_checks") is None:
            missing.append("Completed-check observation is unavailable.")
        elif activity.get("completed_checks") == 0:
            missing.append(f"Completed checks: before={before_activity.get('completed_checks')}, after=0; "
                           "the bench checked nothing.")
        if missing:
            activity.update(status="NOT_MEASURED", reason=" ".join(missing))
        sim_activity_dump.write_json(directory / "activity" / sim_activity_dump.MANIFEST, activity)
        if missing:
            return result("NOT_MEASURED", activity["reason"], reports=activity_reports)
        spef = _paths(state.get("spef"), project, corner)
        if len(spef) > 1 or any(not path.is_file() for path in spef):
            return result("NOT_MEASURED", "The State has no unique readable SPEF for the default corner.")
        script = directory / "power.tcl"
        lines = [*("read_liberty " + _word(path) for path in libraries)]
        if core_scope:
            lines += ["read_verilog " + _word(simulation_netlist[0]), "link_design " + _word(simulation_top),
                *_read_sdc(simulation_sdc[0], core_environment),
                "read_vcd -scope " + _word(activity["scope"]) + " " + _word(activity["vcd"]),
                "set core_activity {}",
                "set core_ports {}",
                "foreach port [get_ports *] {",
                "  lassign [get_property $port activity] density duty origin",
                '  if {$origin eq "vcd" && [get_property $port direction] ne "output"} {',
                "    dict set core_ports [get_full_name $port] [list $density $duty]",
                "  }",
                "}",
                "foreach pin [get_pins -hierarchical *] {",
                "  lassign [get_property $pin activity] density duty origin",
                '  if {$origin eq "vcd"} {',
                "    foreach net [get_nets -of_objects $pin] {",
                "      dict set core_activity [get_full_name $net] [list $density $duty]",
                "    }",
                "  }",
                "}"]
        lines += ["read_verilog " + _word(netlist[0]), "link_design " + _word(top),
                 *_read_sdc(sdc[0], environment),
                 *("read_spef " + _word(path) for path in spef)]
        if core_scope:
            lines += ["set core_scope " + _word(core_scope),
                "set chip_nets {}",
                "set workload_pins {}",
                "foreach net [get_nets -hierarchical *] {dict set chip_nets [get_full_name $net] $net}",
                "foreach name [dict keys $core_activity] {",
                "  lassign [dict get $core_activity $name] density duty",
                '  foreach target [list "$core_scope/$name" "$core_scope.$name"] {',
                "    if {[dict exists $chip_nets $target]} {",
                '      set pins [get_pins -of_objects [dict get $chip_nets $target] -filter "direction==output"]',
                "      set_power_activity -pins $pins -density [expr {$density * [sta::time_ui_sta 1.0]}] -duty $duty",
                "      foreach pin $pins {dict set workload_pins [get_full_name $pin] $pin}",
                "    }",
                "  }",
                "}",
                # A chip input pad takes the scenario's activity of the core input it drives
                # (core port -> wrapper net -> its driving cell -> that cell's pin on a chip-port
                # net; found by connectivity, not by pin name). Clock pads keep their SDC activity.
                'puts "CORE_INPUT_PORTS_FROM_VCD: [dict size $core_ports]"',
                "set port_nets {" + " ".join(f"{_word(port)} {_word(net)}" for port, net in sorted(core_port_nets.items())) + "}",
                "set chip_input_pads 0",
                "foreach name [dict keys $core_ports] {",
                "  lassign [dict get $core_ports $name] density duty",
                "  if {![regexp {^([^\\[]+)(.*)$} $name -> base index] || ![dict exists $port_nets $base]} {continue}",
                '  set net [get_nets -quiet "[dict get $port_nets $base]$index"]',
                "  if {![llength $net]} {continue}",
                '  foreach driver [get_pins -quiet -of_objects $net -filter "direction==output"] {',
                '    foreach pad [get_pins -quiet -of_objects [get_cells -of_objects $driver] -filter "direction!=output"] {',
                "      if {![llength [get_ports -quiet -of_objects [get_nets -quiet -of_objects $pad]]]} {continue}",
                "      if {[lindex [get_property $pad activity] 2] eq \"clock\"} {continue}",
                "      set_power_activity -pins $pad -density [expr {$density * [sta::time_ui_sta 1.0]}] -duty $duty",
                "      dict set workload_pins [get_full_name $pad] $pad",
                "      incr chip_input_pads",
                "    }",
                "  }",
                "}",
                'puts "CHIP_INPUT_PADS_FROM_VCD: $chip_input_pads"',
                # Read the activity origin from the current linked objects. The
                # human listing can also include unrelated annotations from SDC.
                "set workload_annotations 0",
                "dict for {name pin} $workload_pins {",
                '  if {[lindex [get_property $pin activity] 2] eq "user"} {incr workload_annotations}',
                "}",
                'puts "CORE_WORKLOAD_ANNOTATIONS: $workload_annotations"']
        else:
            lines += ["read_vcd -scope " + _word(activity["scope"]) + " " + _word(activity["vcd"])]
        instance_report = directory / "instance-power.json"
        leaf_report = directory / "leaf-instances.txt"
        import power_blocks
        blocks_tsv = directory / "power-block-instances.tsv"
        lines += ['puts "POWER_ANALYSIS_MODE: vector_vcd"',
                 "report_activity_annotation -report_annotated", "report_power -digits 9",
                 "set native_leaf_instances [sta::network_leaf_instances]",
                 "report_power -instances $native_leaf_instances -digits 12 -format json > "
                 + _word(instance_report),
                 "set native_leaf_report [open " + _word(leaf_report) + " w]",
                 "foreach inst $native_leaf_instances {puts $native_leaf_report [get_full_name $inst]}",
                 "close $native_leaf_report",
                 *power_blocks.tcl(blocks_tsv),
                 f'puts "{_POWER_JSON_START}"',
                 "report_power -digits 9 -format json",
                 f'puts "{_POWER_JSON_END}"']
        script.write_text("if {[catch {\n" + "\n".join(lines)
                          + "\n} error]} {puts stderr $error; exit 1}\n")
        completed = commands.run(["sta", "-no_init", "-exit", script])
        text = completed.stdout + completed.stderr
        report = directory / "power.rpt"
        report.write_text(text)
        reports = [script, report, *activity_reports]
        if instance_report.is_file():
            reports.append(instance_report)
        if leaf_report.is_file():
            reports.append(leaf_report)
        try:  # where the power goes, per block; a report only, never part of the verdict
            reports += power_blocks.write(directory, instance_report, blocks_tsv)
        except (OSError, ValueError, KeyError):
            pass
        if completed.returncode or re.search(r"^Error(?:\s+\d+)?:", text, re.M):
            return result("FAIL", "Native OpenSTA activity/power command failed.", reports=reports)
        metrics, complete, conflicting = _workload_power(completed.stdout, core_scope=core_scope, corner=corner)
        if not complete:
            value = result("NOT_MEASURED", "OpenSTA left incomplete or conflicting workload power evidence.",
                           metrics, reports)
            value["native_steps"] += [{"name": "OpenSTA alternate Total", "ran": True,
                                       "exit_code": 0, "metrics": item} for item in conflicting]
            return value
        return result("PASS", f"Vector activity from {activity['tb']} at {corner}; "
                      f"VCD scope {activity['scope']}; native scope {core_scope or top}. Other mission scenarios are not measured; "
                      "final post-route power remains a separate analysis.", metrics, reports)
    except (OSError, ValueError, KeyError) as exc:
        return result("NOT_MEASURED", str(exc))
