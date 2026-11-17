"""Run functional activity and native vector power on a captured State.

Native compile/simulation/OpenSTA failures are FAIL. Missing inputs, a missing
waveform, unannotated activity or an absent power report are NOT_MEASURED.
This measures the first matching functional scenario at the configured default
corner; it does not replace final post-route power analysis or its limits.
"""
from __future__ import annotations

import fnmatch
import json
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


def _cocotb_activity(files, bench, top, directory, commands):
    from flow_native_adapters import cocotb_run
    from _sim_results_bridge import parse_junit
    import sim_activity_dump

    directory.mkdir(parents=True, exist_ok=True)
    files = list(map(Path, files))
    simulator = "icarus" if shutil.which("iverilog") and shutil.which("vvp") else "verilator"
    run = directory / simulator
    completed = cocotb_run(run, bench, files, top, commands, simulator,
                           sorted({Path(f).parent for f in files}), waves=True)
    summary = parse_junit(run / "results.xml")
    activity = {"status": "NOT_MEASURED", "tb": str(bench), "dut_module": top}
    if completed is None:
        activity["reason"] = "The native cocotb executable is unavailable."
    elif completed.returncode or summary and (summary["failures"] or summary["errors"]):
        activity.update(status="FAIL", reason="The native cocotb HDL scenario failed.")
    elif not summary or not summary["tests"] or summary["skipped"]:
        activity["reason"] = "The native cocotb HDL scenario has no complete passing test population."
    else:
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
            wrapped = sim_activity_dump.dut_instance((sizing.parent / "wrapper.v").read_text(), core["top"])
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
        activity = (_cocotb_activity(files, benches[0], simulation_top, directory / "activity", commands)
                    if python_scenario else sim_activity_dump.dump(files,
                        activity_benches, simulation_top, directory / "activity", simulate,
                        testbench_parameters=testbench_parameters))
        activity_reports = [directory / "activity" / sim_activity_dump.MANIFEST]
        if any(row["exit_code"] for row in commands.records) or python_scenario and activity.get("status") == "FAIL":
            return result("FAIL", activity.get("reason", "Native functional simulation failed."), reports=activity_reports)
        if activity.get("status") != "PASS":
            return result("NOT_MEASURED", activity.get("reason", "No DUT-scoped activity waveform."), reports=activity_reports)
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
                "foreach net [get_nets -hierarchical *] {dict set chip_nets [get_full_name $net] $net}",
                "foreach name [dict keys $core_activity] {",
                "  lassign [dict get $core_activity $name] density duty",
                '  foreach target [list "$core_scope/$name" "$core_scope.$name"] {',
                "    if {[dict exists $chip_nets $target]} {",
                '      set pins [get_pins -of_objects [dict get $chip_nets $target] -filter "direction==output"]',
                "      set_power_activity -pins $pins -density [expr {$density * [sta::time_ui_sta 1.0]}] -duty $duty",
                "    }",
                "  }",
                "}"]
        else:
            lines += ["read_vcd -scope " + _word(activity["scope"]) + " " + _word(activity["vcd"])]
        instance_report = directory / "instance-power.json"
        leaf_report = directory / "leaf-instances.txt"
        lines += ['puts "POWER_ANALYSIS_MODE: vector_vcd"',
                 "report_activity_annotation -report_annotated", "report_power -digits 9",
                 "set native_leaf_instances [sta::network_leaf_instances]",
                 "report_power -instances $native_leaf_instances -digits 12 -format json > "
                 + _word(instance_report),
                 "set native_leaf_report [open " + _word(leaf_report) + " w]",
                 "foreach inst $native_leaf_instances {puts $native_leaf_report [get_full_name $inst]}",
                 "close $native_leaf_report"]
        script.write_text("if {[catch {\n" + "\n".join(lines)
                          + "\n} error]} {puts stderr $error; exit 1}\n")
        completed = commands.run(["sta", "-no_init", "-exit", script])
        text = completed.stdout + completed.stderr
        report = directory / "power.rpt"
        report.write_text(text)
        reports = [script, report, directory / "activity" / sim_activity_dump.MANIFEST]
        if instance_report.is_file():
            reports.append(instance_report)
        if leaf_report.is_file():
            reports.append(leaf_report)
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
