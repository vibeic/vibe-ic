"""Call the existing power-intent tools without initializing the physical chain."""
import errno
from pathlib import Path
import sys


def intent(project, directory, tool):
    from flow_native_adapters import Commands
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    _, document = load_l_doc(project, "L9")
    top = tool.get("top")
    if not top and (project / "phase2/stage1/rtl").is_dir():
        from flow_config import resolve_rtl_inputs
        try:
            _, top, _ = resolve_rtl_inputs(project)
        except FileNotFoundError as exc:
            return {"ran": False, "exit_code": None, "detail": str(exc)}
    top = top or l_doc_fields(document).get("top_module")
    commands = Commands(directory)
    report = directory / "upf_emit.json"
    arguments = [sys.executable, Path(__file__).with_name("l21_to_upf_emit.py"), project]
    if top:
        arguments.extend(("--top", top))
    process = commands.run([*arguments, "--json", report])
    import power_sequencing_states as sequencing
    states_report = directory / "power_sequencing_states.json"
    states = {"program": "power_sequencing_states", **sequencing.analyse(*sequencing.design_inputs(project), project=project)}
    states_report.write_text(__import__("json").dumps(states, indent=2) + "\n")
    measured = states["status"] == "MEASURED"
    detail = (f"Supply sequencing: {states['illegal_power_states']} of {states['states_analysed']} intermediate "
              "supply states have unprotected domain crossings." if measured
              else "Supply sequencing NOT_MEASURED: " + states["reason"] + ".")
    result = commands.result(metrics={"illegal_power_states": states["illegal_power_states"]} if measured else {},
        reports=[*([report] if report.is_file() else []), states_report], detail=detail)
    status = "NOT_MEASURED" if process is None or process.returncode == 2 else "FAIL" if process.returncode else "PASS"
    result["native_steps"] = [{"name": "l21_to_upf_emit", "ran": process is not None,
                               "exit_code": process.returncode if process else None, "status": status},
                              {"name": "power_sequencing_states", "ran": True,
                               "status": ("FAIL" if states["illegal_power_states"] else "PASS") if measured
                               else "NOT_MEASURED"}]
    return result


def simulation(project, directory, tool):
    from flow_native_adapters import Commands, inputs, simulation_sources, testbenches
    from formal_property_run import resolve_include_headers
    from l_doc_consumer_contract import load_l_doc, l_doc_fields
    from sdf_gate_sim import parse_l10_case_stdout
    from verilator_coverage_measure import _tb_top_module

    commands = Commands(directory)
    try:
        files, top, parameters = inputs(project, tool)
    except FileNotFoundError as exc:
        return commands.result(detail=str(exc))
    _, document = load_l_doc(project, "L21")
    upf = project / (l_doc_fields(document).get("upf_path") or f"phase2/stage2/constraints/{top}.upf")
    benches = [path for path in testbenches(project, tool) if path.suffix in {".v", ".sv"}]
    if not upf.is_file() or not benches:
        return commands.result(detail="Power simulation needs UPF and a produced HDL power testbench.")
    files, includes = simulation_sources(project, files, top, benches)
    failures, steps = [], []
    reports = [upf]
    for bench in benches:
        from flow_config import parameter_args
        # IEEE 1801 supply tasks belong only in the power-aware simulation.
        sources = [bench]
        reports.append(bench)
        stimulus = bench.with_name(bench.name + ".upf.svh")
        try:
            supplied = stimulus.is_file()
        except OSError as exc:
            if exc.errno != errno.ENAMETOOLONG:
                raise
            supplied = False  # A valid bench name may leave no room for the suffix.
        if supplied:
            target = stimulus.resolve()
            if target.is_relative_to(project.resolve()) or (
                    tool.get("testbenches") and target.parent == bench.parent.resolve()):
                reports.append(stimulus)
                # An included header belongs in its original scope, not a second compilation unit.
                roots = [bench, *files]
                headers = resolve_include_headers(roots, [bench.parent, *includes])
                if all(path.resolve() != target for path in [*roots, *headers]):
                    sources.append(stimulus)
        process = commands.run(["xezim", "--simulate", "--no-cache", "--error-exit",
            *parameter_args(parameters, "xezim", top),
            "-s", _tb_top_module(bench), "--upf", upf,
            *[arg for path in includes for arg in ("-I", path)], *files, *sources], cwd=bench.parent)
        parsed = parse_l10_case_stdout(process.stdout + process.stderr) if process else {}
        measured = parsed.get("verdict") is not None and parsed.get("total", 0) > 0
        if measured:
            failures.append(parsed["total"] - parsed["passed"])
        status = ("NOT_MEASURED" if process is None else "FAIL" if process.returncode or parsed.get("verdict") == "FAIL"
                  else "PASS" if measured else "NOT_MEASURED")
        steps.append({"name": "xezim " + bench.name, "ran": process is not None,
                      "exit_code": process.returncode if process else None, "status": status})
    metrics = {"isolation_retention_behavior_errors": sum(failures)} if len(failures) == len(benches) else {}
    result = commands.result(metrics, reports,
        "Power-aware RTL simulation covers the assertions in the supplied benches; no implemented supply or timing signoff.")
    result["native_steps"] = steps
    return result


def implemented(project, directory, *, state, config):
    from flow_chip_inputs import _tcl_word
    from flow_native_adapters import Commands
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    commands = Commands(directory)
    database = (state or {}).get("odb")
    _, document = load_l_doc(project, "L21")
    top = (config or {}).get("DESIGN_NAME")
    upf = project / (l_doc_fields(document).get("upf_path") or f"phase2/stage2/constraints/{top}.upf")
    if not database or not Path(database).is_file() or not upf.is_file():
        return commands.result(detail="Implemented power intent needs the current native ODB and UPF.")
    script, report = directory / "power_intent.tcl", directory / "native.upf"
    script.write_text(f"read_db {_tcl_word(database)}\nread_upf -file {_tcl_word(upf)}\n"
                      f"write_upf {_tcl_word(report)}\n")
    process = commands.run(["openroad", "-no_init", "-exit", script])
    output = process.stdout + process.stderr if process else ""
    unsupported = next((command for command in ("upf_version", "set_design_top", "create_supply_net")
                        if 'invalid command name "' + command + '"' in output), None)
    status = ("NOT_MEASURED" if process is None or unsupported else "FAIL" if process.returncode else "PASS")
    result = commands.result(reports=[script, upf, *([report] if report.is_file() else [])],
        detail=(f"OpenROAD read_upf does not implement {unsupported}. " if unsupported else "")
        + "Native UPF reading does not measure always-on supply errors, power-sequence behavior or multivoltage timing.")
    result["native_steps"] = [{"name": "OpenROAD.read_upf", "ran": process is not None,
                               "exit_code": process.returncode if process else None, "status": status}]
    return result


def declared_checks(project, *, config=None, metrics=None):
    """Compare existing document bounds using the supplied State's configuration."""
    from flow_config import declared_power_checks
    if not config:
        from flow_native_analog_die import _earlier_state
        _, config = _earlier_state(project, 'candidate_power_analysis')
    return declared_power_checks(project, config=config, metrics=metrics)
