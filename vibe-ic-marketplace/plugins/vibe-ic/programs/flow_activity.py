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


def _configured_pad_spacers(project, config, corner, candidates, commands):
    fillers = config.get("PAD_FILLERS")
    if not isinstance(fillers, (list, tuple)) or not (candidates := candidates.intersection(fillers)):
        return set()

    lefs = list(dict.fromkeys(path
        for key in ("TECH_LEFS", "CELL_LEFS", "PAD_LEFS", "EXTRA_LEFS")
        for path in _paths(config.get(key), project, corner) if path.is_file()))
    script = commands.directory / "activity_pad_masters.tcl"
    script.write_text("\n".join([
        *("read_lef " + _word(path) for path in lefs),
        "set candidates [list " + " ".join(_word(name) for name in sorted(candidates)) + "]",
        "foreach library [[ord::get_db] getLibs] {",
        "    foreach master [$library getMasters] {",
        "        set name [$master getName]",
        '        if {$name in $candidates} { puts "ACTIVITY_PAD_MASTER $name [$master getType]" }',
        "    }",
        "}",
    ]) + "\n")
    completed = commands.run(["openroad", "-no_init", "-exit", script])
    if completed is None or completed.returncode:
        return set()

    output = completed.stdout + "\n" + completed.stderr
    duplicates = set(re.findall(r"\bODB-0406\] duplicate MACRO \(([^)]+)\)", output))
    classes = {name: set() for name in candidates}
    for name, kind in re.findall(r"(?m)^ACTIVITY_PAD_MASTER (\S+) (\S+)$", output):
        if name in classes:
            classes[name].add(kind)
    return {name for name, kinds in classes.items() if kinds == {"PAD_SPACER"}} - duplicates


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



def _instance_port_nets(wrapper_text, module, instance, core_text):
    """{core port: chip net} for the simple named connections of one instance."""
    from _hdl_code_text import strip_hdl_comments_and_strings
    code = strip_hdl_comments_and_strings(wrapper_text)
    # Only the generated single-module wrapper has one unambiguous net scope.
    if len(re.findall(r"\b(?:module|macromodule)\b", code)) != 1:
        return {}
    from collections import Counter
    from module_port_audit import lexical_mask, parse_modules

    wrappers = parse_modules(wrapper_text, "<activity wrapper>")
    cores = [entry for entry in parse_modules(core_text, "<activity netlist>") if entry.name == module]
    if len(wrappers) != 1 or len(cores) != 1:
        return {}
    wrapper, core = wrappers[0], cores[0]
    matches = [entry for entry in wrapper.instances if entry.instance_name == instance]
    if len(matches) != 1:
        return {}
    target = matches[0]
    if (target.module_name != module or target.malformed_connections or target.is_implicit
            or target.positional_actuals):
        return {}

    def module_scope_body(body):
        # Reuse the port parser's offset-preserving lexical mask. A nested
        # wire is not evidence for an equally named module-scope net.
        body = lexical_mask(body, attributes=True)
        pairs = {"generate": {"endgenerate"}, "begin": {"end"},
                 "case": {"endcase"}, "casex": {"endcase"}, "casez": {"endcase"},
                 "function": {"endfunction"}, "task": {"endtask"},
                 "class": {"endclass"}, "clocking": {"endclocking"},
                 "covergroup": {"endgroup"}, "property": {"endproperty"},
                 "sequence": {"endsequence"}, "checker": {"endchecker"},
                 "fork": {"join", "join_any", "join_none"}}
        closes = set().union(*pairs.values())
        tokens = r"\\[^\s]+|\b(?:" + "|".join(sorted(set(pairs) | closes)) + r")\b"
        out = list(body)
        stack = []
        for token in re.finditer(tokens, body):
            word = token.group()
            if word.startswith("\\"):
                continue
            if word in pairs:
                # A complete implicit generate/procedural block owns its
                # header too; don't leave "if (...)" in front of the next
                # genuine module item after masking its begin/end body.
                start = token.start()
                if not stack and word in {"begin", "case", "casex", "casez", "fork"}:
                    start = body.rfind(";", 0, start) + 1
                stack.append((word, start))
            elif not stack or word not in pairs[stack[-1][0]]:
                return ""
            else:
                _, start = stack.pop()
                if not stack:
                    end = token.end()
                    label = re.match(r"\s*:\s*[A-Za-z_][\w$]*", body[end:])
                    if label:
                        end += label.end()
                    out[start:end] = ["\n" if c == "\n" else " " for c in body[start:end]]
        if stack:
            return ""
        # The generated wrapper's conditional supply connections are
        # preprocessor lines, not lexical generate scopes.
        return re.sub(r"(?m)^[ \t]*`(?:ifdef|ifndef|elsif|else|endif)\b[^\n]*",
                      lambda m: " " * len(m.group()), "".join(out))

    def port_ranges(design):
        result = {}
        for port in design.ports.values():
            compact = re.sub(r"\s+", "", port.width_expr)
            if (port.direction in ("input", "output", "inout") and not port.unpacked_dims
                    and not port.data_type and (not compact or re.fullmatch(r"\[\d+:\d+\]", compact))):
                result[port.name] = compact
        # A wire redeclaration cannot resolve an unknown or conflicting port shape.
        body = module_scope_body(design.body)
        for declaration in re.finditer(
                r"\bwire\s+((?:\[[^;\]]*\]\s*)*)([A-Za-z_][\w$]*)\s*;", body):
            before = body[:declaration.start()]
            # Implicit generate branches without begin/end and qualified or
            # aggregate declarations are not the simple module items we model.
            if (before.rsplit(";", 1)[-1].strip()
                    or any(before.count(a) != before.count(b) for a, b in ("()", "[]", "{}"))):
                continue
            bounds, name = declaration.groups()
            width = re.sub(r"\s+", "", bounds)
            if name in design.ports or name in result:
                if result.get(name) != width:
                    result[name] = None
            elif design is wrapper:
                result[name] = width
        return result

    ports, nets = port_ranges(core), port_ranges(wrapper)
    uses = Counter(conn.wire_expr for conn in target.connections)
    return {conn.port_name: conn.wire_expr for conn in target.connections
            if uses[conn.wire_expr] == 1 and ports.get(conn.port_name) is not None
            and core.ports[conn.port_name].direction in ("input", "output")
            and (conn.wire_expr not in wrapper.ports or wrapper.ports[conn.wire_expr].direction
                 in (core.ports[conn.port_name].direction, "inout"))
            and ports[conn.port_name] == nets.get(conn.wire_expr)}


# A three-state output is a potential driver even when currently high-Z.
_ACTIVITY_DRIVER = """
proc activity_driver {net} {
    set driver {}
    foreach pin [get_pins -quiet -of_objects $net] {
        set dir [get_property $pin direction]
        if {$dir eq "input"} {continue}
        if {$dir ni {output tristate} || $driver ne ""} {return {}}
        set driver $pin
    }
    return $driver
}
"""


def _cocotb_activity(files, bench, top, directory, commands):
    from flow_native_adapters import cocotb_run
    from _sim_results_bridge import parse_junit
    import sim_activity_dump

    directory.mkdir(parents=True, exist_ok=True)
    files = list(map(Path, files))
    simulator = "icarus" if shutil.which("iverilog") and shutil.which("vvp") else "verilator"
    run = directory / simulator
    activity = {"status": "NOT_MEASURED", "tb": str(bench), "dut_module": top}
    import _sim_inout_harness as inout
    try:
        harness_requested = inout.requested(bench)
        if harness_requested and simulator != "icarus":
            raise ValueError("Explicit tri-net activity requires the four-state Icarus simulator")
        comparison_report = sim_activity_dump.new_comparison_report(directory)
        completed = cocotb_run(run, bench, files, top, commands, simulator,
                               sorted({Path(f).parent for f in files}), waves=True,
                               comparison_report=comparison_report, full_suite=True)
    except (OSError, ValueError) as exc:
        activity["reason"] = str(exc)
        sim_activity_dump.write_json(directory / sim_activity_dump.MANIFEST, activity)
        return activity
    junit = run / "results.xml"
    summary = parse_junit(junit)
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
            if harness_requested:
                matching = [s for s in matching if s == f"{inout.TOP}/{top}"]
            if not harness_requested and not matching and simulator == "verilator" and "TOP" in scopes:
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


def _hold_declared_functional_inputs(project, benches, top, netlist_text, directory):
    """Hold the declared functional-mode inputs the authored bench leaves unconnected.

    A scan-inserted core carries scan-enable / scan-in ports the functional bench never
    names; left floating, the scan muxes read X and the replay runs in no defined mode.
    L20 test_mode.functional_values declares the level that selects functional mode;
    the same declared binding the gate-level replay applies. Authored connections are kept."""
    import sim_activity_dump
    from sdf_gate_sim import connect_missing_functional_inputs, declared_functional_values

    values = declared_functional_values(project)
    if not values:
        return [str(bench) for bench in benches], []
    staged, held = [], []
    for index, bench in enumerate(benches):
        text = Path(bench).read_text()
        instance = sim_activity_dump.dut_instance(text, top)
        tied = connect_missing_functional_inputs(text, top, instance[1], netlist_text, values) if instance else text
        if tied == text:
            staged.append(str(bench))
            continue
        path = directory / f"activity_functional_{index}.v"
        path.write_text(tied)
        staged.append(str(path))
        held.append(str(path))
    return staged, held


def execute(project, directory, tool, route, *, state=None, config=None):
    from flow_native_adapters import Commands, simulation_sources, testbenches
    from sdf_gate_sim import library_cell_ports, netlist_used_cells, verilog_model_closure
    import sim_activity_dump
    from _ppa.power import parse_power_report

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
        benches = [bench for bench in candidates if sim_activity_dump.dut_instance(bench.read_text(), top)]
        sizing = project / "work/flow/chip/sizing.json"
        if not benches and sizing.is_file():
            core = json.loads(sizing.read_text())
            wrapper = (sizing.parent / "wrapper.v").read_text()
            wrapped = sim_activity_dump.dut_instance(wrapper, core["top"])
            if wrapped and wrapped[0] == top:
                simulation_top, core_scope = core["top"], wrapped[1]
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
        simulation_config = core_config if core_scope else config
        simulated = hierarchy_netlist(directory, simulation_netlist[0], simulation_netlist[0].read_text(),
                                      simulation_config)[0]
        closure = verilog_model_closure(models, netlist_used_cells(simulated.read_text()))
        if closure["unresolved"] or closure["clashes"]:
            return result("NOT_MEASURED", "Activity functional cell models are incomplete: " + str(closure))
        if closure["blackboxed"]:
            spacers = _configured_pad_spacers(project, simulation_config, corner,
                                              set(closure["blackboxed"]), commands)
            ports, port_reports = library_cell_ports(directory, libraries, commands,
                models=[simulated, *closure["files"]], cells=closure["blackboxed"], verify_models=spacers)
            model_reports.extend(port_reports)
            if ports is None:
                return result("FAIL" if any(row["exit_code"] for row in commands.records) else "NOT_MEASURED",
                              "Native Liberty reader did not produce functional pin directions.")
            directions = {name: set(ports[name].values()) for name in closure["blackboxed"] if name in ports}
            active = [name for name in closure["blackboxed"] if name not in directions
                      or "output" in directions[name] or ("inout" in directions[name] and name not in spacers)]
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
        if not python_scenario:
            activity_benches, functional_inputs = _hold_declared_functional_inputs(
                project, activity_benches, simulation_top, simulated.read_text(), directory)
            model_reports.extend(Path(path) for path in functional_inputs)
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
                _ACTIVITY_DRIVER,
                "set core_activity {}",
                "set core_drivers {}",
                "set core_sinks {}",
                "set core_ports {}",
                "set core_outputs {}",
                "foreach port [get_ports *] {",
                "  lassign [get_property $port activity] density duty origin",
                '  if {[get_property $port direction] in {output tristate}} {',
                "    dict set core_outputs [get_full_name $port] 1",
                '  } elseif {$origin eq "vcd" && [get_property $port direction] eq "input"} {',
                "    dict set core_ports [get_full_name $port] [list $density $duty]",
                # A top-level Port is not a Pin in OpenSTA. The exact top Pin's
                # terminal connects to the internal net; the pin's own net is NULL.
                "    set port_pin [[sta::top_instance] find_pin [get_name $port]]",
                '    if {$port_pin eq "NULL" || $port_pin eq ""} {continue}',
                "    set term [$port_pin term]",
                '    if {$term eq "NULL" || $term eq ""} {continue}',
                "    set net [$term net]",
                '    if {$net eq "NULL" || $net eq ""} {continue}',
                '    foreach sink [get_pins -quiet -of_objects $net -filter "direction==input"] {',
                "      dict lappend core_sinks [get_full_name $port] [get_full_name $sink]",
                "    }",
                "  }",
                "}",
                "foreach pin [get_pins -hierarchical *] {",
                "  lassign [get_property $pin activity] density duty origin",
                '  if {$origin eq "vcd"} {',
                "    foreach net [get_nets -of_objects $pin] {",
                "      set name [get_full_name $net]",
                "      set sample [list $density $duty]",
                "      if {[dict exists $core_activity $name]} {",
                # A disagreement invalidates the net even if a later pin agrees.
                "        if {[dict get $core_activity $name] ne $sample} {dict unset core_drivers $name}",
                "        continue",
                "      }",
                "      dict set core_activity $name $sample",
                "      set driver [activity_driver $net]",
                '      if {$driver ne ""} {dict set core_drivers $name [get_full_name $driver]}',
                "    }",
                "  }",
                "}"]
        lines += ["read_verilog " + _word(netlist[0]), "link_design " + _word(top),
                 *_read_sdc(sdc[0], environment),
                 *("read_spef " + _word(path) for path in spef)]
        if core_scope:
            core_port_nets = _instance_port_nets(wrapper, simulation_top, core_scope, simulation_netlist[0].read_text())
            lines += ["set core_scope " + _word(core_scope),
                "set port_nets {" + " ".join(f"{_word(port)} {_word(net)}" for port, net in sorted(core_port_nets.items())) + "}",
                "set linked_core 0",
                "set chip_nets {}",
                "foreach net [get_nets -hierarchical *] {dict set chip_nets [get_full_name $net] $net}",
                # A wrapper connection alone cannot identify the linked core.
                "foreach name [concat [dict keys $core_drivers] [dict keys $core_ports]] {",
                '  if {[dict exists $chip_nets "$core_scope/$name"] != [dict exists $chip_nets "$core_scope.$name"]} {',
                "    set linked_core 1",
                "    break",
                "  }",
                "}",
                "dict for {name old_driver} $core_drivers {",
                "  lassign [dict get $core_activity $name] density duty",
                '  set slash "$core_scope/$name"',
                '  set dot "$core_scope.$name"',
                "  if {[dict exists $chip_nets $slash]} {",
                "    if {[dict exists $chip_nets $dot]} {continue}",
                "    set target $slash",
                "  } elseif {[dict exists $chip_nets $dot]} {",
                "    set target $dot",
                "  } else {",
                # Only an output can fall back to its wrapper alias.
                "    if {![dict exists $core_outputs $name] || ![regexp {^([^\\[]+)(.*)$} $name -> base index]",
                "        || ![dict exists $port_nets $base]} {continue}",
                '    set target "[dict get $port_nets $base]$index"',
                "    if {![dict exists $chip_nets $target]} {continue}",
                "  }",
                "  set driver [activity_driver [dict get $chip_nets $target]]",
                '  if {$driver eq ""} {continue}',
                # A renamed cell can rely on surviving scope, but a retained
                # scoped driver contradicting the source cannot.
                "  set actual [get_full_name $driver]",
                '  if {(!$linked_core || [string first "$core_scope/" $actual] == 0 || [string first "$core_scope." $actual] == 0)',
                '      && $actual ne "$core_scope/$old_driver" && $actual ne "$core_scope.$old_driver"} {continue}',
                "  set_power_activity -pins $driver -density [expr {$density * [sta::time_ui_sta 1.0]}] -duty $duty",
                "}",
                # A chip input pad takes the scenario's activity of the core input it drives
                # (core port -> wrapper net -> its driving cell -> that cell's pin on a chip-port
                # net; found by connectivity, not by pin name). Clock pads keep their SDC activity.
                'puts "CORE_INPUT_PORTS_FROM_VCD: [dict size $core_ports]"',
                "set chip_input_pads 0",
                "foreach name [dict keys $core_ports] {",
                "  lassign [dict get $core_ports $name] density duty",
                "  if {![regexp {^([^\\[]+)(.*)$} $name -> base index] || ![dict exists $port_nets $base]} {continue}",
                '  set alias "[dict get $port_nets $base]$index"',
                "  if {![dict exists $chip_nets $alias]} {continue}",
                "  set net [dict get $chip_nets $alias]",
                # A flattened wrapper input alias must still lead to an exact
                # native core sink if no original scoped net survives.
                "  if {!$linked_core} {",
                "    if {![dict exists $core_sinks $name]} {continue}",
                "    set proven 0",
                '    foreach sink [get_pins -quiet -of_objects $net -filter "direction==input"] {',
                "      set actual [get_full_name $sink]",
                "      foreach expected [dict get $core_sinks $name] {",
                '        if {$actual eq "$core_scope/$expected" || $actual eq "$core_scope.$expected"} {set proven 1; break}',
                "      }",
                "      if {$proven} {break}",
                "    }",
                "    if {!$proven} {continue}",
                "  }",
                "  set driver [activity_driver $net]",
                '  if {$driver eq ""} {continue}',
                "  set pads {}",
                "  foreach pad [get_pins -quiet -of_objects [get_cells -of_objects $driver]] {",
                '    if {[get_property $pad direction] ni {input inout bidirect}} {continue}',
                "    set external [get_ports -quiet -of_objects [get_nets -quiet -of_objects $pad]]",
                '    if {[llength $external] == 1 && [get_property [lindex $external 0] direction] in {input inout bidirect}} {lappend pads $pad}',
                "  }",
                "  if {[llength $pads] != 1} {continue}",
                "  set pad [lindex $pads 0]",
                '  if {[lindex [get_property $pad activity] 2] eq "clock"} {continue}',
                "  set_power_activity -pins $pad -density [expr {$density * [sta::time_ui_sta 1.0]}] -duty $duty",
                "  incr chip_input_pads",
                "}",
                'puts "CHIP_INPUT_PADS_FROM_VCD: $chip_input_pads"']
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
                 *power_blocks.tcl(blocks_tsv)]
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
        parsed = parse_power_report(text)
        annotated = parsed["activity"]["annotated_pin_activities"]
        if core_scope:
            annotated = len(re.findall(r"^\s*user\s+\S+/\S+", text, re.M))
        total = parsed.get("total_row")
        if not annotated or total is None:
            return result("NOT_MEASURED", "OpenSTA left no annotated activity or power Total row.", reports=reports)
        metrics = {"activity__annotated_pin_count": annotated,
                   **{f"power__{category}__corner:{corner}": total[category + "_w"]
                      for category in ("internal", "switching", "leakage", "total")}}
        return result("PASS", f"Vector activity from {activity['tb']} at {corner}; "
                      f"VCD scope {activity['scope']}; native scope {core_scope or top}. Other mission scenarios are not measured; "
                      "final post-route power remains a separate analysis.", metrics, reports)
    except (OSError, ValueError, KeyError) as exc:
        return result("NOT_MEASURED", str(exc))
